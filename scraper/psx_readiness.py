"""Read-only PSX preparation policy. No Django, networking or persistence.

Parser-valid is not synonymous with unit-verified or complete. Reusable row
verification is limited to the evidence-backed cash-symbol set; unknown
instruments remain held. Date-specific evidence is still required to claim
completeness, and an altered payload for a reviewed date remains blocked.
"""
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .psx_downloader import (PSXError, PSXParseError, decompress, market_date,
                             parse_summary, source_url)

POLICY_VERSION = "session03a-v1"
AUDIT = Path(__file__).parent / "fixtures" / "psx_evidence" / "session03a_audit.json"
AUDIT_SHA256 = "9d8fa6d33e9460a9e7a27a1e9a8128305554bdd7eb6c5469199a6e5b681b19a7"
UNIT_SOURCES_SHA256 = "f105e59b3b14206efa5dcb9fc9388fb6fdc5b5cc2e6a5cc9aa996804ee277784"
PROFILE = Path(__file__).parent / "fixtures" / "psx_evidence" / "2026-10-08_readiness_profile.json"
PROFILE_SHA256 = "9cc79873d9a01d8c2a975f1e02b86c4ec20cbaa2595f5d1d7f3391f3b0f6bd91"
VALUE_FIELDS = ("company_name", "sector", "price", "change_value", "change_percent",
                "volume", "open_price", "high_price", "low_price", "close_price")
PRICE_FIELDS = ("open_price", "high_price", "low_price", "close_price")


@dataclass
class ReadinessReport:
    market_date: str
    source_url: str
    checksum: str
    preparation_id: str
    policy_mode: str
    status: str = "BLOCKED"
    staging_eligible: bool = False
    canonical_publication_eligible: bool = False
    fully_verified: bool = False
    date_reference_verified: bool = False
    recommended_snapshot_status: str = "PENDING"
    source_rows: int = 0
    valid_rows: int = 0
    numeric_ready_rows: int = 0
    prepared_records: list = field(default_factory=list)
    quarantined_rows: list = field(default_factory=list)
    missing_symbols: list = field(default_factory=list)
    duplicate_symbols: dict = field(default_factory=dict)
    numeric_holds: dict = field(default_factory=dict)
    blockers: list = field(default_factory=list)

    def summary(self):
        return {key: value for key, value in vars(self).items() if key != "prepared_records"}


def _load_evidence():
    data = PROFILE.read_bytes()
    if hashlib.sha256(data).hexdigest() != PROFILE_SHA256:
        raise PSXError("Readiness profile integrity mismatch")
    profile = json.loads(data)
    for artifact in profile["artifacts"]:
        data = (PROFILE.parent / artifact["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != artifact["sha256"]:
            raise PSXError(f"Evidence integrity mismatch: {artifact['file']}")
    return profile


def _model_compatible(row):
    if len(row["symbol"]) > 50 or len(row["company_name"]) > 255:
        return "Identity exceeds common model length"
    for name in PRICE_FIELDS:
        value = row[name]
        if value is not None and (not value.is_finite() or value < 0 or value >= Decimal("1000000000000") or
                                  value.as_tuple().exponent < -6):
            return f"{name} exceeds common Decimal(18,6) precision or range"
    if not isinstance(row["volume"], int) or not 0 <= row["volume"] <= 9223372036854775807:
        return "Volume exceeds common signed big-integer range"
    return None


def _known_cash_security(row, profile):
    """Reuse cash-unit evidence only for known symbols with the observed class shape."""
    return (row["symbol"] in profile["cash_symbols"] and
            len(row["classification_code"]) == 4 and
            row["classification_code"].startswith("08") and
            "-" not in row["symbol"])


def _load_numeric_review():
    manifest = AUDIT.with_name('session03a_sources.json').read_bytes()
    if hashlib.sha256(manifest).hexdigest() != UNIT_SOURCES_SHA256:
        raise PSXError("Unit source manifest integrity mismatch")
    for artifact in json.loads(manifest)['artifacts']:
        if hashlib.sha256(AUDIT.with_name(artifact['file']).read_bytes()).hexdigest() != artifact['sha256']:
            raise PSXError("Unit source artifact integrity mismatch")
    data = AUDIT.read_bytes()
    if hashlib.sha256(data).hexdigest() != AUDIT_SHA256:
        raise PSXError("Numeric review integrity mismatch")
    return {row['symbol']: row for row in json.loads(data)['rows']}


def assess_readiness(payload, requested_date, *, allow_partial=False):
    """Build an auditable, deterministic staging plan; never execute an import.

    Quarantines are retained, missing symbols are not fabricated, and unresolved
    unit-dependent values are null in common fields while original raw values
    remain in source_payload. STRICT is the default. Partial staging remains
    PENDING and is not a fully verified or canonically publishable snapshot.
    """
    day = market_date(requested_date)
    checksum = hashlib.sha256(payload).hexdigest()
    mode = "EXPLICIT_PARTIAL" if allow_partial else "STRICT"
    identity = f"{day}|{checksum}|{PROFILE_SHA256}|{AUDIT_SHA256}|{UNIT_SOURCES_SHA256}|{POLICY_VERSION}|{mode}"
    result = ReadinessReport(str(day), source_url(day), checksum,
                             hashlib.sha256(identity.encode()).hexdigest(), mode)
    try:
        profile = _load_evidence()
        review = _load_numeric_review()
        same_date_reference = profile["market_date"] == str(day)
        trusted = same_date_reference and profile["archive_sha256"] == checksum
        result.date_reference_verified = trusted
        if not trusted:
            message = ("Archive checksum differs from the reviewed payload for this date"
                       if same_date_reference else
                       "No date-specific completeness reference; market coverage remains partial")
            result.blockers.append(message)
        _, data = decompress(payload)
        try:
            parsed = parse_summary(data, day)
        except PSXParseError as exc:
            parsed = exc.result
    except (PSXError, OSError, ValueError) as exc:
        result.blockers.append(str(exc))
        return result
    result.source_rows = parsed.total_rows
    result.valid_rows = len(parsed.records)
    result.quarantined_rows = [dict(row) for row in parsed.invalid_rows]
    result.duplicate_symbols = parsed.duplicate_symbols
    present = {row["symbol"] for row in parsed.records}
    present.update(row["raw_fields"][1].upper() for row in parsed.invalid_rows if len(row["raw_fields"]) > 1)
    if trusted:
        result.missing_symbols = sorted(set(profile["expected_symbols"]) - present)
    for row in parsed.records:
        problem = _model_compatible(row)
        if problem:
            result.quarantined_rows.append({"line": row["source_line"], "reason": problem,
                                           "raw_fields": list(row["raw_fields"])})
            continue
        fields = {name: None for name in VALUE_FIELDS}
        fields["company_name"] = row["company_name"]
        verified = ["company_name"]
        units = {"price": None, "volume": None}
        known_cash = _known_cash_security(row, profile)
        reviewed = review.get(row['symbol']) if trusted else None
        future_ready = bool(reviewed and reviewed['numeric_ready'] and
                            reviewed['raw_fields'] == row['raw_fields'])
        zero_volume_close_unverified = (known_cash and row["volume"] == 0 and
            row["close_price"] is not None and
            (row["previous_close"] is None or row["close_price"] != row["previous_close"]))
        numeric_ready = known_cash and not zero_volume_close_unverified
        if future_ready:
            numeric_ready = True
            hold = None
        elif zero_volume_close_unverified:
            numeric_ready = False
            hold = "ZERO_VOLUME_CHANGED_CLOSE: no-trade close differs from LDCP or LDCP is missing"
        elif reviewed:
            hold = "Reviewed numeric raw fields mismatch" if reviewed['numeric_ready'] else reviewed['reason']
            numeric_ready = False
        elif trusted and row["symbol"] in profile["numeric_holds"]:
            hold = profile["numeric_holds"][row["symbol"]]
            numeric_ready = False
        elif not numeric_ready:
            hold = "Derivative/index/debt units or contract multipliers not verified for common cash-price fields"
        else:
            hold = None
        if numeric_ready:
            for name in (*PRICE_FIELDS, "volume"):
                fields[name] = row[name]
                if row[name] is not None:
                    verified.append(name)
            units = dict(profile["cash_units"])
            if future_ready:
                units = {"price": "PKR_per_underlying_security_unit", "volume": "underlying_security_units"}
            result.numeric_ready_rows += 1
        else:
            result.numeric_holds[row["symbol"]] = hold
        result.prepared_records.append({"market_date": day, "symbol": row["symbol"],
            **fields, "verified_fields": verified, "numeric_ready": numeric_ready,
            "source": "PSX", "units": units,
            "source_payload": {"parsed_record": row, "archive_checksum": checksum,
                "policy_version": POLICY_VERSION, "profile_checksum": PROFILE_SHA256,
                "numeric_review_checksum": AUDIT_SHA256,
                "instrument_type": "stock_future" if future_ready else "cash" if numeric_ready else None,
                "verified_contracts": reviewed['contracts'] if future_ready else None,
                "quantity_conversion": {"operation": "archive_volume / 500", "multiplier": 500,
                    "output_unit": "contracts", "evidence": "closing_rates PDF page " + reviewed['pdf']['page']}
                    if future_ready else None,
                "numeric_hold": hold, "batch_fully_verified": False}})
    if result.quarantined_rows:
        result.blockers.append(f"{len(result.quarantined_rows)} source/model-invalid rows quarantined")
    if result.missing_symbols:
        result.blockers.append("Source omits expected symbols: " + ", ".join(result.missing_symbols))
    if result.numeric_holds:
        result.blockers.append(f"{len(result.numeric_holds)} valid rows have unverified or held numeric fields")
    if result.duplicate_symbols:
        result.blockers.append("Duplicate symbols block the batch even in partial mode")
    result.fully_verified = trusted and not result.blockers and bool(result.prepared_records)
    reference_conflict = same_date_reference and not trusted
    result.staging_eligible = (not reference_conflict and bool(result.prepared_records) and
        not result.duplicate_symbols and (result.fully_verified or allow_partial))
    result.status = "FULLY_VERIFIED" if result.fully_verified else "PARTIAL_VALIDATED" if result.staging_eligible else "BLOCKED"
    # Publication requires a future integration with a reviewed partial-state
    # contract; existing COMPLETE-only canonical selection must not be bypassed.
    result.canonical_publication_eligible = result.fully_verified
    result.recommended_snapshot_status = "COMPLETE" if result.fully_verified else "PENDING"
    for row in result.prepared_records:
        row["source_payload"]["batch_fully_verified"] = result.fully_verified
    return result
