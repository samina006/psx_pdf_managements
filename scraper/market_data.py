"""Explicit persistence services and field-aware canonical market selection."""
import json
from dataclasses import dataclass, field
from datetime import time as day_time
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q

from .models import (MARKET_VALUE_FIELDS, MarketRecord, MarketSnapshot,
                     PDFDocument)
from .psx_downloader import market_date


@dataclass
class BackfillReport:
    dry_run: bool
    records_migrated: int = 0
    records_skipped: int = 0
    snapshots_created: int = 0
    reasons: list = field(default_factory=list)


def _pdf_record(snapshot, original):
    return MarketRecord(snapshot=snapshot, symbol=original.symbol.strip().upper(),
        original_pdf_record=original, is_validated=True,
        verified_fields=list(MARKET_VALUE_FIELDS),
        source_payload={"original_record_id": original.pk, "original_symbol": original.symbol,
            "pdf_report_time": original.pdf_document.report_time.isoformat() if original.pdf_document.report_time else None,
            "original_fields": json.loads(json.dumps({name: getattr(original, name)
                for name in MARKET_VALUE_FIELDS if hasattr(original, name)}, cls=DjangoJSONEncoder))},
        **{name: getattr(original, name) for name in MARKET_VALUE_FIELDS if hasattr(original, name)})


def backfill_processed_pdfs(*, dry_run=True):
    """Copy valid historical rows, never update originals or existing common rows.

    One transaction per PDF; repeat runs skip rows already copied. Dry run issues
    no writes. Counts in dry run mean would-migrate/would-create.
    """
    report = BackfillReport(dry_run=dry_run)
    for pk in PDFDocument.objects.order_by("pk").values_list("pk", flat=True).iterator():
        with transaction.atomic():
            pdf = PDFDocument.objects.select_for_update().get(pk=pk)
            originals = list(pdf.extracted_companies.order_by("pk"))
            if not pdf.is_processed or pdf.report_date is None:
                report.records_skipped += len(originals)
                report.reasons.append({"pdf_id": pk, "reason": "PDF unprocessed or missing date", "rows": len(originals)})
                continue
            key = f"pdf:{pk}"
            snapshot = MarketSnapshot.objects.filter(source_key=key).first()
            if snapshot is None:
                snapshot = MarketSnapshot(market_date=pdf.report_date, source="PDF", source_key=key,
                    original_pdf=pdf, source_file=pdf.file.name, checksum=pdf.file_hash or "",
                    source_timestamp=pdf.uploaded_at)
                # Validate metadata even for a dry run, without inserting a row.
                try:
                    snapshot.full_clean()
                except ValidationError as exc:
                    report.records_skipped += len(originals)
                    report.reasons.append({"pdf_id": pk, "reason": str(exc)})
                    continue
                report.snapshots_created += 1
                if not dry_run:
                    snapshot.save()
            elif snapshot.market_date != pdf.report_date or snapshot.original_pdf_id != pk:
                report.records_skipped += len(originals)
                report.reasons.append({"pdf_id": pk, "reason": "Existing snapshot provenance differs; review required"})
                continue
            seen = set(snapshot.records.values_list("symbol", flat=True)) if snapshot.pk else set()
            for original in originals:
                record = _pdf_record(snapshot, original)
                if record.symbol in seen:
                    report.records_skipped += 1
                    report.reasons.append({"record_id": original.pk, "reason": "Symbol already copied or normalization collision"})
                    continue
                try:
                    record.full_clean(exclude=["snapshot"] if snapshot.pk is None else [])
                except ValidationError as exc:
                    report.records_skipped += 1
                    report.reasons.append({"record_id": original.pk, "reason": str(exc)})
                    continue
                if not dry_run:
                    record.save()
                seen.add(record.symbol)
                report.records_migrated += 1
            if not dry_run:
                snapshot.import_status = MarketSnapshot.Status.COMPLETE
                snapshot.save()
    return report


def prepare_psx_snapshot(payload, requested_date):
    """Compatibility entry point for strict, fully verified imports only.

    Explicit caller only; no network access. Reject partial/duplicate input.
    One immutable payload per PSX date; corrections require a future version policy.
    """
    # Validate before entering a database transaction. A filtered source file
    # cannot evade completeness checks or manufacture a COMPLETE snapshot.
    from .psx_readiness import assess_readiness
    readiness = assess_readiness(payload, requested_date)
    if not readiness.fully_verified:
        raise ValidationError("PSX publication blocked by readiness policy: " + "; ".join(readiness.blockers))
    return _persist_psx_snapshot(payload, requested_date)


def _persist_psx_snapshot(payload, requested_date):
    from .psx_import import import_psx_market_summary
    result = import_psx_market_summary(requested_date, payload=payload, commit=True)
    if not result.success:
        raise ValidationError(result.limitations)
    return MarketSnapshot.objects.get(pk=result.snapshot_id)


def canonical_eligibility(*, include_pdf=True):
    """Shared published snapshot and eligible row predicate for all readers."""
    from .psx_import import PUBLICATION_POLICY
    eligible = Q(snapshot__source='PSX', eligibility_status='VERIFIED') & (
        Q(snapshot__publication_status='FULLY_VERIFIED', snapshot__import_status='COMPLETE') |
        Q(snapshot__publication_status='PARTIALLY_VERIFIED', snapshot__import_status='PENDING',
          snapshot__publication_policy=PUBLICATION_POLICY))
    if include_pdf:
        eligible |= Q(snapshot__source='PDF', snapshot__import_status='COMPLETE')
    return eligible


def canonical_records(requested_date, *, include_pdf=True, instrument_type=None):
    """Return one composite per symbol, with per-field record/snapshot provenance.

    No import timestamps participate in ranking. PDF ties: report time, original
    upload time, original PDF pk. PSX has one snapshot per market date. Null/blank
    fields fall through; zero is a real value. No derived prices/changes.
    """
    day = market_date(requested_date)
    from .psx_import import PUBLICATION_POLICY
    eligible = canonical_eligibility(include_pdf=include_pdf)
    candidates = list(MarketRecord.objects.filter(eligible, snapshot__market_date=day,
        is_validated=True).select_related("snapshot__original_pdf").defer('snapshot__source_archive', 'snapshot__coverage'))
    # Defensive checks also protect callers substituting a preloaded queryset.
    candidates = [r for r in candidates if r.is_validated and ((r.snapshot.source == 'PDF' and include_pdf and r.snapshot.import_status == 'COMPLETE') or
        (r.snapshot.source == 'PSX' and r.eligibility_status == 'VERIFIED' and
         ((r.snapshot.publication_status == 'FULLY_VERIFIED' and r.snapshot.import_status == 'COMPLETE') or
          (r.snapshot.publication_status == 'PARTIALLY_VERIFIED' and r.snapshot.import_status == 'PENDING' and
           r.snapshot.publication_policy == PUBLICATION_POLICY))))]
    if instrument_type is not None:
        candidates = [r for r in candidates if r.instrument_type == instrument_type]

    def rank(record):
        pdf = record.snapshot.original_pdf
        # Use captured source metadata even if the original PDF is later removed.
        report_time = record.source_payload.get("pdf_report_time")
        if report_time is None and pdf:
            report_time = pdf.report_time.isoformat() if pdf.report_time else None
        timestamp = record.snapshot.source_timestamp
        original_pk = int(record.snapshot.source_key.split(":")[1]) if record.snapshot.source_key.startswith("pdf:") else 0
        return (record.snapshot.source == "PSX", day_time.fromisoformat(report_time) if report_time else day_time.min,
                timestamp.isoformat() if timestamp else "", original_pk)

    candidates.sort(key=rank, reverse=True)
    selected = {}
    for record in candidates:
        result = selected.setdefault(record.symbol, {"market_date": day, "symbol": record.symbol,
            **{name: None for name in MARKET_VALUE_FIELDS}, "field_sources": {},
            "instrument_type": record.instrument_type or None,
            "units": dict(record.units),
            "publication_status": record.snapshot.publication_status if record.snapshot.source == 'PSX' else 'HISTORICAL_PDF'})
        if result['instrument_type'] == 'stock_future' and (record.instrument_type != 'stock_future' or record.units != result['units']):
            continue  # Legacy PDF rows have no verified derivative unit profile.
        for name in MARKET_VALUE_FIELDS:
            value = getattr(record, name)
            if name in record.verified_fields and value not in (None, "") and name not in result["field_sources"]:
                result[name] = value
                result["field_sources"][name] = {"source": record.snapshot.source,
                    "snapshot_id": record.snapshot_id, "record_id": record.pk,
                    "checksum": record.snapshot.checksum, "source_url": record.snapshot.source_url,
                    "preparation_id": record.snapshot.preparation_id,
                    "source_file": record.snapshot.source_file or (
                        record.snapshot.original_pdf.file.name if record.snapshot.original_pdf else None),
                    "policy_version": record.source_payload.get('policy_version'),
                    "publication_status": record.snapshot.publication_status,
                    "unit": record.units.get('volume' if name == 'volume' else 'price')
                        if name in ('price', 'open_price', 'high_price', 'low_price', 'close_price', 'volume') else None}
    return [selected[symbol] for symbol in sorted(selected)]


def canonical_market_dataset(requested_date, *, include_pdf=True, instrument_type=None):
    """Consumer envelope: partial records always travel with coverage limitations.

    This is not an aggregation API. Filter instruments/units before calculations;
    no market-wide complete statistics can be inferred from partial coverage.
    """
    day = market_date(requested_date)
    snapshots = list(MarketSnapshot.objects.filter(market_date=day, source='PSX').defer('source_archive'))
    psx = snapshots[0] if snapshots else None
    return {'market_date': day,
            'records': canonical_records(day, include_pdf=include_pdf, instrument_type=instrument_type),
            'psx_publication_status': psx.publication_status if psx else 'PENDING',
            'psx_coverage': psx.coverage if psx else {},
            'market_wide_statistics_complete': bool(psx and psx.import_status == 'COMPLETE' and
                psx.publication_status == 'FULLY_VERIFIED' and psx.coverage.get('fully_verified')),
            'pdf_fallback_enabled': include_pdf}
