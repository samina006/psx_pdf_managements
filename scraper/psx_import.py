"""Explicit PSX import boundary. Dry runs issue no SQL; no alerts or scheduling.

Correction policy: immutable accepted payload per date. Retain changed submissions
in the attempt log and reject replacement, even if newly reviewed. A future
versioned correction workflow must explicitly authorize individual replacements.
"""
import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, transaction
from django.utils import timezone

from . import psx_downloader
from .models import (MARKET_VALUE_FIELDS, MarketPublicationStatus, MarketRecord,
                     MarketSnapshot, PSXImportAttempt)
from .psx_readiness import assess_readiness

PUBLICATION_POLICY = "session03b-explicit-partial-v1"


def _json(value):
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


@dataclass
class ImportResult:
    market_date: str
    dry_run: bool
    status: str = "FAILED"
    success: bool = False
    checksum: str = ""
    preparation_id: str = ""
    source_rows: int = 0
    parsed: int = 0
    verified: int = 0
    held: int = 0
    quarantined: int = 0
    missing: int = 0
    eligible: int = 0
    fully_verified: bool = False
    market_wide_statistics_complete: bool = False
    reason_codes: list = field(default_factory=list)
    limitations: list = field(default_factory=list)
    snapshot_id: int | None = None
    attempt_id: int | None = None
    action: str = "NONE"
    records_created: int = 0
    records_updated: int = 0
    preview: dict = field(default_factory=dict)

    def summary(self):
        return vars(self).copy()


class ImportBlocked(ValidationError):
    def __init__(self, code, message):
        self.reason_code = code
        super().__init__(message)


def _record_values(row):
    """Only copy fields explicitly verified by the freshly executed assessment."""
    verified = list(row['verified_fields'])
    values = {name: row[name] if name in verified else None for name in MARKET_VALUE_FIELDS}
    values['sector'] = values['sector'] or ''
    return dict(symbol=row['symbol'], **values, verified_fields=verified,
                is_validated=row['numeric_ready'],
                eligibility_status='VERIFIED' if row['numeric_ready'] else 'PENDING',
                units=row['units'], instrument_type=row['source_payload']['instrument_type'] or '',
                source_payload=_json(row['source_payload']))


def _coverage(readiness, result):
    return _json(dict(readiness.summary(), market_wide_statistics_complete=readiness.fully_verified,
                      expected_reference_rows=(readiness.source_rows + len(readiness.missing_symbols)
                          if readiness.date_reference_verified else None),
                      publication_policy=PUBLICATION_POLICY, publication_status=result.status,
                      active_numeric_rows=result.eligible,
                      canonical_publication_eligible=result.status in ('FULLY_VERIFIED', 'PARTIALLY_VERIFIED')))


def _persist(readiness, payload, result, attempt):
    """All snapshot/record changes and success audit finalize in one transaction."""
    with transaction.atomic():
        snapshot = MarketSnapshot.objects.select_for_update().filter(
            source='PSX', market_date=readiness.market_date).first()
        if snapshot and snapshot.checksum != readiness.checksum:
            raise ImportBlocked('CHECKSUM_CHANGED', 'Accepted date is immutable; changed source retained for review, replacement refused')
        if not readiness.staging_eligible:
            raise ImportBlocked('UNSUPPORTED_OR_INVALID_SOURCE', '; '.join(readiness.blockers))
        expected = [_record_values(row) for row in readiness.prepared_records]
        if snapshot:
            if (snapshot.preparation_id != readiness.preparation_id or
                    bytes(snapshot.source_archive or b'') != payload or
                    snapshot.publication_policy != PUBLICATION_POLICY):
                raise ImportBlocked('EXISTING_SNAPSHOT_REQUIRES_REVIEW', 'Existing snapshot has different preparation/provenance; no automatic overwrite')
            existing = {row.symbol: row for row in snapshot.records.all()}
            if set(existing) != {row['symbol'] for row in expected}:
                raise ImportBlocked('EXISTING_RECORDS_DIFFER', 'Existing record set differs; no automatic repair or downgrade')
            for values in expected:
                if any(getattr(existing[values['symbol']], name) != value for name, value in values.items()):
                    raise ImportBlocked('EXISTING_RECORDS_DIFFER', 'Existing field values/provenance differ; no automatic replacement')
            # Revalidation cannot downgrade an already published snapshot.
            if snapshot.publication_status in ('FULLY_VERIFIED', 'PARTIALLY_VERIFIED'):
                result.status = snapshot.publication_status
                result.eligible = readiness.numeric_ready_rows
                result.reason_codes = [c for c in result.reason_codes if c != 'PARTIAL_PUBLICATION_NOT_REQUESTED']
            result.action = 'UNCHANGED'
        else:
            snapshot = MarketSnapshot.objects.create(market_date=readiness.market_date,
                source='PSX', source_key=f'psx:{readiness.market_date}', source_url=readiness.source_url,
                checksum=readiness.checksum, preparation_id=readiness.preparation_id,
                source_archive=payload, publication_policy=PUBLICATION_POLICY)
            records = [MarketRecord(snapshot=snapshot, **values) for values in expected]
            for record in records:
                # No bypass of field/model semantic validation. Database uniqueness
                # and check constraints execute on the transactional bulk insert.
                record.full_clean(exclude=['snapshot'], validate_unique=False, validate_constraints=False)
            MarketRecord.objects.bulk_create(records)
            result.action = 'CREATED'
            result.records_created = len(records)
        if snapshot.publication_status == 'PENDING' and result.status != 'PENDING' and result.action == 'UNCHANGED':
            result.action = 'PUBLISHED_EXISTING'
        snapshot.publication_status = result.status
        snapshot.import_status = 'COMPLETE' if readiness.fully_verified else 'PENDING'
        snapshot.coverage = _coverage(readiness, result)
        snapshot.save()
        result.snapshot_id = snapshot.pk
        result.success = True
        attempt.snapshot = snapshot
        attempt.outcome = 'SUCCEEDED'
        attempt.finished_at = timezone.now()
        attempt.report = _json(result.summary())
        attempt.save(update_fields=['snapshot', 'outcome', 'finished_at', 'report'])


def import_psx_market_summary(requested_date, *, payload=None, commit=False, publish_partial=False,
                              include_preview=False, expected_checksum=None, expected_preparation_id=None):
    """Download or accept exact archive bytes, reassess, then plan or commit.

    No readiness counts are hardcoded. Other dates/checksums need reviewed evidence.
    An explicit commit records a durable submission, including failures. Raw bytes
    are bounded by the downloader limit. Failed attempts never modify accepted data.
    """
    day = psx_downloader.market_date(requested_date)
    result = ImportResult(str(day), dry_run=not commit)
    readiness = None
    error = None
    try:
        if payload is None:
            payload = psx_downloader.download(day)
        if not isinstance(payload, bytes) or len(payload) > psx_downloader.MAX_DOWNLOAD_BYTES:
            raise ImportBlocked('INVALID_PAYLOAD', 'Use archive bytes within the download size limit')
        result.checksum = hashlib.sha256(payload).hexdigest()
        if expected_checksum is not None and result.checksum != expected_checksum:
            raise ImportBlocked('PREVIEW_CHANGED', 'Source changed; a new preview is required')
        readiness = assess_readiness(payload, day, allow_partial=True)
        result.preparation_id = readiness.preparation_id
        if expected_preparation_id is not None and result.preparation_id != expected_preparation_id:
            raise ImportBlocked('PREVIEW_CHANGED', 'Validation evidence changed; a new preview is required')
        if include_preview:
            result.preview = _json(dict(
                missing_symbols=readiness.missing_symbols,
                date_reference_verified=readiness.date_reference_verified,
                quarantines=[dict(line=q['line'], reason=q['reason'],
                    symbol=q['raw_fields'][1] if len(q.get('raw_fields', [])) > 1 else '')
                    for q in readiness.quarantined_rows],
                hold_reasons=dict(Counter(readiness.numeric_holds.values())),
                available_fields=sorted({name for row in readiness.prepared_records
                    if row['numeric_ready'] for name in row['verified_fields']}),
                units=[dict(zip(('price', 'volume'), pair)) for pair in sorted({
                    (row['units'].get('price', ''), row['units'].get('volume', ''))
                    for row in readiness.prepared_records if row['numeric_ready']})]))
        result.source_rows = readiness.source_rows
        result.parsed = readiness.valid_rows
        result.verified = readiness.numeric_ready_rows
        result.held = len(readiness.numeric_holds)
        result.quarantined = len(readiness.quarantined_rows)
        result.missing = len(readiness.missing_symbols)
        result.limitations = list(readiness.blockers)
        for count, code in [(result.held, 'NUMERIC_HELD'), (result.quarantined, 'QUARANTINED_ROWS'),
                            (result.missing, 'MISSING_SYMBOLS')]:
            if count:
                result.reason_codes.append(code)
        if readiness.fully_verified:
            result.status = MarketPublicationStatus.FULLY_VERIFIED
        elif readiness.staging_eligible:
            result.status = MarketPublicationStatus.PARTIALLY_VERIFIED if publish_partial and result.verified else MarketPublicationStatus.PENDING
            if not publish_partial:
                result.reason_codes.append('PARTIAL_PUBLICATION_NOT_REQUESTED')
        else:
            result.reason_codes.append('UNSUPPORTED_OR_INVALID_SOURCE')
        result.fully_verified = readiness.fully_verified
        result.market_wide_statistics_complete = readiness.fully_verified
        result.eligible = result.verified if result.status in ('FULLY_VERIFIED', 'PARTIALLY_VERIFIED') else 0
    except (psx_downloader.PSXError, ValidationError, OSError) as exc:
        error = exc
        result.reason_codes.append(getattr(exc, 'reason_code', 'ARCHIVE_UNAVAILABLE'))
        result.limitations.append(str(exc))
    # A changed preview is not authorization to submit a different archive.
    # Reject before even creating a durable attempt.
    if error is not None and expected_checksum is not None:
        result.status = 'FAILED'
        return result
    if not commit:
        result.success = error is None and readiness is not None and readiness.staging_eligible
        result.action = 'WOULD_IMPORT' if result.success else 'NONE'
        return result

    # This event survives transaction rollback. An interrupted RUNNING event is
    # not market data; a retry revalidates independently and uses the same unique
    # date/symbol constraints. Never infer success from a prior attempt log.
    attempt = PSXImportAttempt.objects.create(market_date=day, source_url=psx_downloader.source_url(day),
        checksum=result.checksum, preparation_id=result.preparation_id, publish_partial=publish_partial,
        source_archive=payload if isinstance(payload, bytes) and len(payload) <= psx_downloader.MAX_DOWNLOAD_BYTES else None,
        report=_json(result.summary()))
    result.attempt_id = attempt.pk
    try:
        if error:
            raise error
        _persist(readiness, payload, result, attempt)
    except Exception as exc:
        result.status = 'FAILED'
        result.success = False
        result.action = 'ROLLED_BACK'
        result.snapshot_id = None
        result.records_created = 0
        result.records_updated = 0
        result.eligible = 0
        result.fully_verified = False
        result.market_wide_statistics_complete = False
        code = getattr(exc, 'reason_code', 'DATABASE_ERROR' if isinstance(exc, DatabaseError) else 'IMPORT_FAILED')
        if code not in result.reason_codes:
            result.reason_codes.append(code)
        if str(exc) not in result.limitations:
            result.limitations.append(str(exc))
        attempt.outcome = 'FAILED'
        attempt.finished_at = timezone.now()
        attempt.report = _json(result.summary())
        attempt.save(update_fields=['outcome', 'finished_at', 'report'])
        # Programming errors must remain visible while preserving rollback/audit.
        if not isinstance(exc, (ValidationError, DatabaseError, psx_downloader.PSXError, OSError)):
            raise
    return result
