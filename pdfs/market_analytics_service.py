"""Read-only combined data assembly for the Market Analytics page."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from scraper.market_data import canonical_eligibility
from scraper.models import (
    ComparisonResult,
    ExtractedCompanyRecord,
    MarketRecord,
    MarketSnapshot,
    PDFDocument,
)

from .models import MarketDataSourcePriority
from .pagination import paginate
from .psx_import_views import REGULAR_EQUITY_CLASSIFICATION_CODES
from .sector_mapping import classification_code, resolve_sector_name, sector_identity


PSX_PRICE_UNIT = "PKR_per_security_unit"
PSX_VOLUME_UNIT = "security_units"
KPI_FILTERS = ("all", "up", "down", "unchanged", "new")


def _decimal(value):
    if value is None:
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() and result >= 0 else None


def _symbol(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _classification(record):
    return classification_code(record)


def _psx_regular(record):
    if record.instrument_type not in ("", "cash"):
        return False
    code = _classification(record)
    if code:
        return code in REGULAR_EQUITY_CLASSIFICATION_CODES
    # Preserve legacy cash fixtures that predate classification-field capture.
    return record.instrument_type == "cash"


def _psx_usable(record):
    if not _psx_regular(record):
        return False
    fields = set(record.verified_fields or ())
    units = record.units if isinstance(record.units, dict) else {}
    if "close_price" in fields and getattr(record, "close_price", None) is not None:
        if units.get("price") == PSX_PRICE_UNIT:
            return True
    if "volume" in fields and getattr(record, "volume", None) is not None:
        if units.get("volume") == PSX_VOLUME_UNIT:
            return True
    for field in ("open_price", "high_price", "low_price", "price"):
        if field in fields and getattr(record, field, None) is not None:
            if units.get("price") == PSX_PRICE_UNIT:
                return True
    return False


def _verified(record, field):
    fields = set(record.verified_fields or ())
    units = record.units if isinstance(record.units, dict) else {}
    value = getattr(record, field, None)
    if field not in fields or value is None:
        return None
    if field in ("open_price", "high_price", "low_price", "close_price"):
        return value if units.get("price") == PSX_PRICE_UNIT else None
    if field == "volume":
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if units.get("volume") == PSX_VOLUME_UNIT else None
    return value


def _priority():
    setting = MarketDataSourcePriority.objects.filter(pk=1).first()
    return setting.priority if setting else MarketDataSourcePriority.Priority.PSX_FIRST


def available_market_analytics_dates():
    dates = set()
    pdf_dates = (
        ExtractedCompanyRecord.objects.filter(
            pdf_document__is_processed=True,
            pdf_document__report_date__isnull=False,
            price__isnull=False,
            price__gte=0,
        )
        .exclude(symbol="")
        .values_list("pdf_document__report_date", flat=True)
        .distinct()
    )
    dates.update(day for day in pdf_dates if day is not None)

    psx_records = (
        MarketRecord.objects.filter(
            canonical_eligibility(include_pdf=False),
            is_validated=True,
        )
        .select_related("snapshot")
        .only(
            "pk", "symbol", "snapshot", "instrument_type", "source_payload",
            "verified_fields", "units", "close_price", "open_price",
            "high_price", "low_price", "volume",
        )
    )
    for record in psx_records:
        if _psx_usable(record):
            dates.add(record.snapshot.market_date)
    return sorted(dates, reverse=True)


def _pdf_for_date(market_date):
    return (
        ExtractedCompanyRecord.objects.filter(
            pdf_document__is_processed=True,
            pdf_document__report_date=market_date,
        )
        .exclude(symbol="")
        .select_related("pdf_document")
        .order_by("symbol", "-pdf_document__uploaded_at", "-pk")
    )


def _psx_for_date(market_date):
    records = (
        MarketRecord.objects.filter(
            canonical_eligibility(include_pdf=False),
            snapshot__market_date=market_date,
            is_validated=True,
        )
        .select_related("snapshot")
        .only(
            "pk", "symbol", "company_name", "sector", "snapshot",
            "instrument_type", "source_payload", "verified_fields", "units",
            "price", "change_value", "change_percent", "volume",
            "open_price", "high_price", "low_price", "close_price",
        )
    )
    result = {}
    for record in records:
        if not _psx_usable(record):
            continue
        symbol = _symbol(record.symbol)
        if symbol:
            result.setdefault(symbol, record)
    return result


def _pdf_row(record, market_date):
    symbol = _symbol(record.symbol)
    if not symbol:
        return None
    price = _decimal(record.price)
    change = None
    if record.change_percent is not None:
        try:
            change = record.change_percent if isinstance(record.change_percent, Decimal) else Decimal(str(record.change_percent))
            if not change.is_finite():
                change = None
        except (InvalidOperation, ValueError, TypeError):
            change = None
    return SimpleNamespace(
        market_date=market_date,
        symbol=symbol,
        company_name=record.company_name,
        sector=(record.sector or "").strip(),
        raw_sector=(record.sector or "").strip(),
        classification_code="",
        instrument_type="cash",
        price=price,
        reported_price=price,
        close_price=price,
        open_price=None,
        high_price=None,
        low_price=None,
        change_value=record.change_value,
        change_percent=change,
        volume=record.volume,
        price_kind="reported_price",
        price_unit="PDF_reported_price",
        price_source={"source": "PDF", "unit": "PDF_reported_price", "record_id": record.pk},
        source_label="PDF",
        pdf_document=record.pdf_document,
        market_status="",
        field_sources={
            "company_name": {"source": "PDF", "record_id": record.pk},
            "sector": {"source": "PDF", "record_id": record.pk},
            "raw_sector": {"source": "PDF", "record_id": record.pk}
            if record.sector else {},
            "price": {"source": "PDF", "unit": "PDF_reported_price", "record_id": record.pk},
            "reported_price": {"source": "PDF", "unit": "PDF_reported_price", "record_id": record.pk},
            "volume": {"source": "PDF", "unit": "PDF_reported_volume", "record_id": record.pk}
            if record.volume is not None else {},
            "change_percent": {"source": "PDF", "record_id": record.pk}
            if change is not None else {},
        },
    )


def _psx_previous_close(record, close):
    payload = record.source_payload if isinstance(record.source_payload, dict) else {}
    parsed = payload.get("parsed_record") if isinstance(payload.get("parsed_record"), dict) else {}
    verified = set(parsed.get("verified_fields") or ())
    if "previous_close" not in verified:
        return None
    previous = _decimal(parsed.get("previous_close"))
    if previous is None:
        return None
    return previous


def _psx_row(record, market_date):
    symbol = _symbol(record.symbol)
    if not symbol:
        return None
    close = _verified(record, "close_price")
    price = close
    if price is None:
        price = _verified(record, "price")
    volume = _verified(record, "volume")
    previous = _psx_previous_close(record, close)
    change_value = None
    change_percent = None
    if close is not None and previous is not None:
        change_value = close - previous
        change_percent = (
            change_value / previous * Decimal("100") if previous != 0 else None
        )
    code = _classification(record)
    raw_sector = (record.sector or "").strip()
    sector = resolve_sector_name(sector_code=code) or raw_sector
    provenance = {
        "source": "PSX",
        "unit": PSX_PRICE_UNIT,
        "record_id": record.pk,
        "snapshot_id": record.snapshot_id,
        "checksum": record.snapshot.checksum,
    }
    return SimpleNamespace(
        market_date=market_date,
        symbol=symbol,
        company_name=record.company_name,
        sector=sector,
        raw_sector=raw_sector,
        classification_code=code,
        instrument_type="cash",
        price=price,
        reported_price=_verified(record, "price"),
        close_price=close,
        open_price=_verified(record, "open_price"),
        high_price=_verified(record, "high_price"),
        low_price=_verified(record, "low_price"),
        change_value=change_value,
        change_percent=change_percent,
        volume=volume,
        price_kind="official_close" if close is not None else "reported_price",
        price_unit=PSX_PRICE_UNIT if price is not None else None,
        price_source=provenance if price is not None else {},
        source_label="PSX",
        pdf_document=record.snapshot.original_pdf,
        market_status="",
        field_sources={
            "company_name": dict(provenance),
            "sector": dict(provenance) if sector else {},
            "raw_sector": dict(provenance) if raw_sector else {},
            "classification_code": dict(provenance) if code else {},
            "price": dict(provenance) if price is not None else {},
            "close_price": dict(provenance) if close is not None else {},
            "open_price": dict(provenance, unit=PSX_PRICE_UNIT) if _verified(record, "open_price") is not None else {},
            "high_price": dict(provenance, unit=PSX_PRICE_UNIT) if _verified(record, "high_price") is not None else {},
            "low_price": dict(provenance, unit=PSX_PRICE_UNIT) if _verified(record, "low_price") is not None else {},
            "volume": dict(provenance, unit=PSX_VOLUME_UNIT) if volume is not None else {},
            "change_percent": dict(provenance, derived=True, input_field="previous_close")
            if change_percent is not None else {},
        },
    )


def _merge_row(pdf_record, psx_record, priority):
    if psx_record is None:
        return _pdf_row(pdf_record, pdf_record.pdf_document.report_date)
    if pdf_record is None:
        return _psx_row(psx_record, psx_record.snapshot.market_date)

    pdf_row = _pdf_row(pdf_record, pdf_record.pdf_document.report_date)
    psx_row = _psx_row(psx_record, psx_record.snapshot.market_date)
    preferred, fallback = (
        (pdf_row, psx_row) if priority == MarketDataSourcePriority.Priority.PDF_FIRST
        else (psx_row, pdf_row)
    )
    if preferred is None:
        preferred = fallback
    if preferred is None:
        return None

    row = SimpleNamespace(**vars(preferred))
    price_source_row = preferred if preferred.price is not None else fallback
    row.reported_price = pdf_row.reported_price if pdf_row else psx_row.reported_price
    row.close_price = preferred.close_price
    row.price = price_source_row.price
    row.price_kind = price_source_row.price_kind
    row.price_unit = price_source_row.price_unit
    row.price_source = price_source_row.price_source
    row.field_sources["price"] = price_source_row.field_sources.get("price", {})
    if not row.company_name:
        row.company_name = fallback.company_name
    if not row.sector:
        row.sector = fallback.sector
    row.raw_sector = preferred.raw_sector or fallback.raw_sector
    row.classification_code = psx_row.classification_code
    row.field_sources["classification_code"] = psx_row.field_sources.get("classification_code", {})
    mapped_psx_sector = resolve_sector_name(sector_code=psx_row.classification_code)
    if mapped_psx_sector:
        row.sector = mapped_psx_sector
        row.field_sources["sector"] = psx_row.field_sources.get("classification_code", {})
    row.field_sources["raw_sector"] = preferred.field_sources.get("raw_sector") or fallback.field_sources.get("raw_sector", {})
    if row.volume is None:
        row.volume = fallback.volume
        row.field_sources["volume"] = fallback.field_sources.get("volume", {})
    if psx_row.open_price is not None:
        row.open_price = psx_row.open_price
        row.field_sources["open_price"] = psx_row.field_sources["open_price"]
    if psx_row.high_price is not None:
        row.high_price = psx_row.high_price
        row.field_sources["high_price"] = psx_row.field_sources["high_price"]
    if psx_row.low_price is not None:
        row.low_price = psx_row.low_price
        row.field_sources["low_price"] = psx_row.field_sources["low_price"]
    if psx_row.close_price is not None:
        row.field_sources["close_price"] = psx_row.field_sources["close_price"]

    if price_source_row is psx_row:
        row.source_label = "PSX"
        row.change_value = psx_row.change_value
        row.change_percent = psx_row.change_percent
    else:
        row.source_label = "PDF"
        row.change_value = pdf_row.change_value
        row.change_percent = pdf_row.change_percent
    row.pdf_document = price_source_row.pdf_document
    row.field_sources["reported_price"] = {
        "source": "PDF",
        "unit": "PDF_reported_price",
        "record_id": pdf_row.field_sources["reported_price"].get("record_id"),
    } if pdf_row else {}
    return row


def _rows_for_date(market_date, priority):
    pdf_map = {}
    for record in _pdf_for_date(market_date):
        pdf_map.setdefault(_symbol(record.symbol), record)
    psx_map = _psx_for_date(market_date)
    rows = []
    for symbol in sorted(pdf_map.keys() | psx_map.keys()):
        row = _merge_row(pdf_map.get(symbol), psx_map.get(symbol), priority)
        if row is not None:
            rows.append(row)
    return rows


def _previous_verified_change(rows, previous_rows, symbol):
    current = next((row for row in rows if row.symbol == symbol), None)
    previous = next((row for row in previous_rows if row.symbol == symbol), None)
    if not current or not previous:
        return None, None
    if (
        current.price_kind == "official_close"
        and previous.price_kind == "official_close"
        and current.price_unit == previous.price_unit
        and previous.price not in (None, 0)
    ):
        change_value = current.price - previous.price
        return change_value, change_value / previous.price * Decimal("100")
    return None, None


def _apply_comparisons(rows, previous_rows):
    current_symbols = {row.symbol for row in rows}
    previous_symbols = {row.symbol for row in previous_rows}
    for row in rows:
        if row.symbol in previous_symbols:
            row.market_status = "EXISTING"
        else:
            row.market_status = "NEW"
        if getattr(row, "price_kind", "") == "official_close":
            change_value, change_percent = _previous_verified_change(rows, previous_rows, row.symbol)
            if change_percent is not None:
                row.change_value = change_value
                row.change_percent = change_percent
    for symbol in sorted(previous_symbols - current_symbols):
        previous = next(row for row in previous_rows if row.symbol == symbol)
        removed = SimpleNamespace(**vars(previous))
        removed.market_status = "REMOVED"
        rows.append(removed)
    return rows


def _parse_number(value, name, filters, errors):
    if not value:
        return None
    try:
        number = Decimal(value)
        if not number.is_finite():
            raise InvalidOperation
        if "volume" in name and number < 0:
            raise InvalidOperation
        return number
    except (InvalidOperation, ValueError, TypeError):
        errors.append(f"{name.replace('_', ' ').title()} must be a valid non-negative number.")
        return None


def _filter_rows(request, rows):
    names = (
        "q", "symbol", "sector", "status", "trend",
        "min_price", "max_price", "min_change", "max_change",
        "min_volume", "max_volume", "date_from", "date_to",
    )
    filters = {name: (request.GET.get(name) or "").strip() for name in names}
    filters["status"] = filters["status"].upper()
    filters["trend"] = filters["trend"].lower()
    errors = []
    bounds = {}
    for name in ("min_price", "max_price", "min_change", "max_change", "min_volume", "max_volume"):
        bounds[name] = _parse_number(filters[name], name, filters, errors)
    if filters["trend"] and filters["trend"] not in ("up", "down", "neutral"):
        errors.append("Trend must be Up, Down, or Neutral.")
    if filters["status"] and filters["status"] not in ("NEW", "REMOVED", "EXISTING"):
        errors.append("Status must be New, Removed, or Existing.")

    def matches(row):
        haystack = f"{row.symbol} {row.company_name}".lower()
        if filters["q"] and filters["q"].lower() not in haystack:
            return False
        if filters["symbol"]:
            allowed = {value.strip().upper() for value in filters["symbol"].split(",") if value.strip()}
            if row.symbol.upper() not in allowed:
                return False
        if filters["sector"]:
            allowed = {value.strip().lower() for value in filters["sector"].split(",") if value.strip()}
            row_sectors = {
                (getattr(row, "sector", "") or "").casefold(),
                _sector_group(row)[1].casefold(),
            }
            if not row_sectors.intersection(allowed):
                return False
        if filters["status"] and row.market_status != filters["status"]:
            return False
        values = {
            "price": row.price,
            "change": row.change_percent,
            "volume": row.volume,
        }
        for name, bound in bounds.items():
            if bound is None:
                continue
            field = "change" if "change" in name else "volume" if "volume" in name else "price"
            actual = values[field]
            if actual is None:
                return False
            if name.startswith("min") and actual < bound:
                return False
            if name.startswith("max") and actual > bound:
                return False
        if filters["trend"]:
            change = row.change_percent
            if change is None:
                return False
            if filters["trend"] == "up" and change <= 0:
                return False
            if filters["trend"] == "down" and change >= 0:
                return False
            if filters["trend"] == "neutral" and change != 0:
                return False
        return True

    return ([] if errors else [row for row in rows if matches(row)]), filters, errors


def _percentage(count, total):
    return round(count / total * 100) if total else 0


def _sector_group(row):
    key, label = sector_identity(
        sector_code=getattr(row, "classification_code", ""),
        sector_name=getattr(row, "raw_sector", "") or getattr(row, "sector", ""),
    )
    return key or "missing-sector", label or "Unclassified / missing"


def _filter_kpi_rows(rows, kpi):
    if kpi == "up":
        return [row for row in rows if row.change_percent is not None and row.change_percent > 0]
    if kpi == "down":
        return [row for row in rows if row.change_percent is not None and row.change_percent < 0]
    if kpi == "unchanged":
        return [row for row in rows if row.change_percent is not None and row.change_percent == 0]
    if kpi == "new":
        return [row for row in rows if row.market_status == "NEW"]
    return list(rows)


def _stats(records):
    stocks = [row for row in records if row.instrument_type in ("", "cash")]
    movements = [row for row in stocks if row.change_percent is not None]
    up = sorted((row for row in movements if row.change_percent > 0), key=lambda row: row.change_percent, reverse=True)
    down = sorted((row for row in movements if row.change_percent < 0), key=lambda row: row.change_percent)
    flat = [row for row in movements if row.change_percent == 0]
    groups = {}
    for row in stocks:
        key, label = _sector_group(row)
        group = groups.setdefault(key, {"name": label, "rows": []})
        group["rows"].append(row)
    maximum_count = max((len(group["rows"]) for group in groups.values()), default=1)
    sector_data = []
    for identity, group in groups.items():
        sector_rows = group["rows"]
        changes = [row.change_percent for row in sector_rows if row.change_percent is not None]
        average = (
            sum(changes, Decimal("0")) / len(changes)
            if changes else None
        )
        ratio = Decimal(len(sector_rows)) / Decimal(maximum_count)
        height = max(12, min(100, round(ratio * 100)))
        direction = (
            "positive" if average is not None and average > 0
            else "negative" if average is not None and average < 0
            else "neutral"
        )
        sector_data.append({
            "identity": identity,
            "name": group["name"],
            "change_percent": average,
            "avg_change": average,
            "count": len(sector_rows),
            "intensity": height,
            "direction": direction,
            "height": height,
            "color": "16,185,129" if direction == "positive" else "239,68,68" if direction == "negative" else "148,163,184",
            "opacity": str(max(Decimal("0.12"), min(Decimal("0.72"), ratio * Decimal("0.72")))),
        })
    sector_data.sort(key=lambda item: (-item["count"], item["name"].casefold()))
    volume_rows = sorted(
        (row for row in stocks if row.volume is not None),
        key=lambda row: row.volume,
        reverse=True,
    )
    biggest_gainer = up[0] if up else None
    biggest_loser = down[0] if down else None
    sector_company_data = []
    for item in sector_data[:6]:
        group = groups[item["identity"]]
        sector_rows = group["rows"]
        sector_company_data.append({
            "name": item["name"],
            "count": item["count"],
            "top_companies": [
                f"{row.company_name} ({row.change_percent:+.2f}%)"
                for row in sorted(
                    (row for row in sector_rows if row.change_percent is not None),
                    key=lambda row: row.change_percent,
                    reverse=True,
                )[:3]
            ],
        })
    for item in sector_data:
        item.pop("identity")
    return {
        "total_stocks": len(stocks),
        "price_up_count": len(up),
        "price_down_count": len(down),
        "unchanged_count": len(flat),
        "movement_count": len(movements),
        "unknown_change_count": len(stocks) - len(movements),
        "price_up_percentage": _percentage(len(up), len(movements)),
        "price_down_percentage": _percentage(len(down), len(movements)),
        "unchanged_percentage": _percentage(len(flat), len(movements)),
        "breadth_bars": [
            {"label": "Advancers", "height": _percentage(len(up), len(movements))},
            {"label": "Decliners", "height": _percentage(len(down), len(movements))},
            {"label": "Unchanged", "height": _percentage(len(flat), len(movements))},
        ],
        "sector_data": sector_data,
        "sector_counts": sector_data,
        "sector_company_data": sector_company_data,
        "top_momentum": volume_rows[:10],
        "biggest_gainer": biggest_gainer,
        "biggest_loser": biggest_loser,
    }


def build_market_analytics(request):
    raw_date = (request.GET.get("date") or "").strip()
    raw_from = (request.GET.get("date_from") or "").strip()
    raw_to = (request.GET.get("date_to") or "").strip()
    active_kpi = (request.GET.get("kpi") or "all").strip().lower()
    if active_kpi not in KPI_FILTERS:
        active_kpi = "all"
    available = available_market_analytics_dates()
    from datetime import datetime

    def parse(raw):
        if not raw:
            return None
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(raw.strip(), fmt).date()
            except (ValueError, AttributeError):
                pass
        return None

    selected_date = parse(raw_date)
    date_from = parse(raw_from)
    date_to = parse(raw_to)
    invalid_date = bool(
        (raw_date and selected_date is None)
        or (raw_from and date_from is None)
        or (raw_to and date_to is None)
        or (date_from and date_to and date_from > date_to)
    )
    range_requested = bool(raw_from or raw_to)
    if not raw_date:
        selected_date = available[0] if available else None

    priority = _priority()
    selected_available = not invalid_date and selected_date in available
    market_available = selected_available
    base_rows = (
        _rows_for_date(selected_date, priority)
        if selected_available
        else []
    )

    if range_requested and not invalid_date:
        range_dates = [
            day for day in available
            if (not date_from or day >= date_from)
            and (not date_to or day <= date_to)
            and (not selected_available or day <= selected_date)
        ]
        latest_by_symbol = {}
        for day in sorted(range_dates, reverse=True):
            rows = _rows_for_date(day, priority)
            previous = next((previous_day for previous_day in available if previous_day < day), None)
            previous_rows = _rows_for_date(previous, priority) if previous else []
            rows = _apply_comparisons(rows, previous_rows)
            for row in rows:
                if row.market_status != "REMOVED":
                    latest_by_symbol.setdefault(row.symbol, row)
        base_rows = list(latest_by_symbol.values())
        market_available = bool(range_dates)
        base_rows.sort(key=lambda row: (row.market_date, row.symbol), reverse=True)

    previous_date = None
    if selected_available:
        previous_date = next(
            (day for day in available if day < selected_date),
            None,
        )
        previous_rows = _rows_for_date(previous_date, priority) if previous_date else []
        base_rows = _apply_comparisons(base_rows, previous_rows)

    filtered_rows, filters, filter_errors = _filter_rows(request, base_rows)
    if filters["status"] == "REMOVED" and not filtered_rows:
        removed_rows = []
        if previous_date is not None:
            previous_rows = _rows_for_date(previous_date, priority)
            current_symbols = {row.symbol for row in base_rows}
            for previous in previous_rows:
                if previous.symbol not in current_symbols:
                    removed = SimpleNamespace(**vars(previous))
                    removed.market_status = "REMOVED"
                    removed_rows.append(removed)
        if selected_date is not None:
            selected_pdf = (
                PDFDocument.objects.filter(
                    is_processed=True,
                    report_date=selected_date,
                )
                .order_by("-uploaded_at")
                .first()
            )
            if selected_pdf is not None:
                removed_symbols = set(
                    ComparisonResult.objects.filter(
                        current_pdf=selected_pdf,
                        status="REMOVED",
                    ).values_list("symbol", flat=True)
                )
                for record in ExtractedCompanyRecord.objects.filter(
                    pdf_document__in=PDFDocument.objects.filter(
                        is_processed=True,
                        report_date__lt=selected_date,
                    ).order_by("-report_date", "-uploaded_at")[:1],
                    symbol__in=removed_symbols,
                ).select_related("pdf_document").order_by("-volume", "symbol"):
                    removed = _pdf_row(record, record.pdf_document.report_date)
                    removed.market_status = "REMOVED"
                    removed_rows.append(removed)
        filtered_rows, _, status_errors = _filter_rows(request, removed_rows)
        filter_errors.extend(status_errors)
    if date_from and date_to and date_from > date_to:
        filter_errors.append("Start date must be on or before end date.")
    elif raw_from and date_from is None:
        filter_errors.append("Start date is invalid.")
    elif raw_to and date_to is None:
        filter_errors.append("End date is invalid.")
    if invalid_date:
        filtered_rows = []
        base_rows = []
        market_available = False

    kpi_rows = _filter_kpi_rows(filtered_rows, active_kpi)
    pagination = paginate(request, kpi_rows)
    stats = _stats(filtered_rows)
    chart_stats = _stats(kpi_rows)
    query_params = request.GET.copy()
    query_params.pop("page", None)
    query_params.pop("page_size", None)
    if selected_date is not None:
        query_params["date"] = selected_date.isoformat()
    link_params = query_params.copy()
    link_params.pop("kpi", None)
    link_params["page_size"] = str(pagination["pagination_page_size"])
    kpi_querystrings = {}
    for kpi in KPI_FILTERS:
        link_params["kpi"] = kpi
        kpi_querystrings[kpi] = link_params.urlencode().replace("+", "%20")
    active_filters = [
        {"label": key.replace("_", " ").title(), "value": value}
        for key, value in filters.items() if value
    ]
    if raw_date:
        active_filters.insert(0, {"label": "Date", "value": raw_date})
    if active_kpi != "all":
        active_filters.append({
            "label": "KPI",
            "value": {
                "up": "Price Up",
                "down": "Price Down",
                "unchanged": "Unchanged",
                "new": "New Entries",
            }[active_kpi],
        })
    pdf_document = None
    if selected_available:
        pdf_document = (
            ExtractedCompanyRecord.objects.filter(
                pdf_document__is_processed=True,
                pdf_document__report_date=selected_date,
            )
            .select_related("pdf_document")
            .values_list("pdf_document", flat=True)
            .first()
        )
        if pdf_document is not None:
            pdf_document = PDFDocument.objects.filter(pk=pdf_document).first()
    previous_pdf = None
    if pdf_document is not None:
        previous_pdf = (
            PDFDocument.objects.filter(
                is_processed=True,
                report_date__lt=pdf_document.report_date,
            )
            .order_by("-report_date", "-uploaded_at")
            .first()
        )

    partial = bool(
        MarketSnapshot.objects.filter(
            market_date=selected_date if selected_available else None,
            source="PSX",
            publication_status="PARTIALLY_VERIFIED",
        ).exists()
    ) if selected_available else False

    context = {
        "selected_pdf": pdf_document,
        "previous_pdf": previous_pdf,
        "available_dates": available,
        "available_sectors": sorted(
            {_sector_group(row)[1] for row in base_rows}
        ),
        "filters": filters,
        "filter_errors": filter_errors,
        "invalid_date": invalid_date,
        "active_filters": active_filters,
        "analytics_records": pagination["page_obj"].object_list,
        "kpi_rows": kpi_rows,
        "filtered_record_count": len(kpi_rows),
        "active_kpi": active_kpi,
        "kpi_querystrings": kpi_querystrings,
        "market_rows": base_rows,
        "market_available": market_available,
        "selected_date": selected_date,
        "previous_date": previous_date,
        "market_partial": partial,
        "market_limitations": ["Statistics describe available eligible records, not complete PSX market coverage."]
        if partial else [],
        "range_dates": [
            day for day in available
            if range_requested
            and (not date_from or day >= date_from)
            and (not date_to or day <= date_to)
            and (not selected_available or day <= selected_date)
        ],
        "range_limitations": [
            {"market_date": day, "status": "AVAILABLE", "limitations": []}
            for day in available
            if range_requested
        ],
        "filter_querystring": query_params.urlencode(),
        "selector_preserved_filters": [
            {"name": name, "value": value}
            for name, value in filters.items()
            if name not in ("date", "date_from", "date_to") and value
        ] + [
            {"name": name, "value": filters[name]}
            for name in ("date_from", "date_to") if filters[name]
        ] + [{"name": "kpi", "value": active_kpi}],
        **pagination,
        "new_entry_count": sum(row.market_status == "NEW" for row in filtered_rows),
        **stats,
        "sector_data": chart_stats["sector_data"],
        "sector_counts": chart_stats["sector_counts"],
        "sector_company_data": chart_stats["sector_company_data"],
    }
    return context
