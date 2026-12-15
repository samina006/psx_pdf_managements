"""Read-only combined PDF and verified PSX data for Company Analysis."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from scraper.market_data import canonical_eligibility
from scraper.models import ExtractedCompanyRecord, MarketRecord, PDFDocument

from .models import MarketDataSourcePriority
from .pagination import paginate
from .psx_import_views import REGULAR_EQUITY_CLASSIFICATION_CODES

PSX_PRICE_UNIT = "PKR_per_security_unit"
PSX_VOLUME_UNIT = "security_units"


def _parse_date(raw):
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except (ValueError, AttributeError):
            pass
    return None


def _symbol(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _decimal(value, *, allow_negative=False):
    if value is None:
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not result.is_finite() or (not allow_negative and result < 0):
        return None
    return result


def _priority():
    return (
        MarketDataSourcePriority.objects.filter(pk=1).values_list("priority", flat=True).first()
        or MarketDataSourcePriority.Priority.PSX_FIRST
    )


def _raw_classification(record):
    payload = record.source_payload if isinstance(record.source_payload, dict) else {}
    parsed = payload.get("parsed_record") if isinstance(payload.get("parsed_record"), dict) else {}
    fields = parsed.get("raw_fields")
    if isinstance(fields, (list, tuple)) and len(fields) > 2:
        return str(fields[2]).strip()
    return ""


def _eligible_psx_records():
    return MarketRecord.objects.filter(
        canonical_eligibility(include_pdf=False),
        is_validated=True,
        eligibility_status="VERIFIED",
    ).select_related("snapshot")


def _regular_equity(record):
    if record.instrument_type not in ("", "cash"):
        return False
    code = _raw_classification(record)
    if code:
        return code in REGULAR_EQUITY_CLASSIFICATION_CODES
    return record.instrument_type == "cash"


def _verified_value(record, field):
    if field not in set(record.verified_fields or ()):
        return None
    value = getattr(record, field, None)
    if value is None:
        return None
    units = record.units if isinstance(record.units, dict) else {}
    if field in ("price", "open_price", "high_price", "low_price", "close_price"):
        if units.get("price") != PSX_PRICE_UNIT:
            return None
        return _decimal(value)
    if field == "volume":
        if units.get("volume") != PSX_VOLUME_UNIT:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value
    if field in ("change_value", "change_percent"):
        return _decimal(value, allow_negative=True)
    return value


def _psx_has_usable_data(record):
    return any(
        _verified_value(record, field) is not None
        for field in ("close_price", "price", "open_price", "high_price", "low_price", "volume")
    )


def available_company_analysis_dates():
    dates = set(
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
    for record in _eligible_psx_records().only(
        "pk", "symbol", "snapshot", "instrument_type", "source_payload",
        "verified_fields", "units", "price", "open_price", "high_price",
        "low_price", "close_price", "volume",
    ):
        if _regular_equity(record) and _psx_has_usable_data(record) and _symbol(record.symbol):
            dates.add(record.snapshot.market_date)
    return sorted(dates, reverse=True)


def _pdf_records(market_date):
    records = (
        ExtractedCompanyRecord.objects.filter(
            pdf_document__is_processed=True,
            pdf_document__report_date=market_date,
        )
        .exclude(symbol="")
        .select_related("pdf_document")
        .order_by("symbol", "-pdf_document__report_time", "-pdf_document__uploaded_at", "-pk")
    )
    result = {}
    for record in records:
        symbol = _symbol(record.symbol)
        if symbol:
            result.setdefault(symbol, record)
    return result


def _psx_records(market_date):
    records = _eligible_psx_records().filter(snapshot__market_date=market_date).only(
        "pk", "symbol", "company_name", "sector", "snapshot",
        "instrument_type", "source_payload", "verified_fields", "units",
        "price", "change_value", "change_percent", "volume",
        "open_price", "high_price", "low_price", "close_price",
    )
    result = {}
    for record in records:
        symbol = _symbol(record.symbol)
        if symbol and _regular_equity(record) and _psx_has_usable_data(record):
            result.setdefault(symbol, record)
    return result


def _pdf_row(record, market_date):
    row = record
    row.symbol = _symbol(record.symbol)
    row.market_date = market_date
    row.price = _decimal(record.price)
    row.close_price = None
    row.open_price = row.high_price = row.low_price = None
    row.price_kind = "reported_price"
    row.price_unit = PSX_PRICE_UNIT if row.price is not None else None
    row.reported_price = row.price
    row.source_label = "PDF"
    row.classification_code = ""
    row.instrument_type = "cash"
    row.field_sources = {
        "price": {"source": "PDF", "record_id": record.pk},
        "sector": {"source": "PDF", "record_id": record.pk},
        "volume": {"source": "PDF", "record_id": record.pk} if record.volume is not None else {},
    }
    return row


def _psx_row(record, market_date):
    code = _raw_classification(record)
    close = _verified_value(record, "close_price")
    price = close if close is not None else _verified_value(record, "price")
    volume = _verified_value(record, "volume")
    sources = {}
    for field in ("price", "open_price", "high_price", "low_price", "close_price", "volume"):
        value = _verified_value(record, field)
        if value is not None:
            sources[field] = {
                "source": "PSX",
                "record_id": record.pk,
                "snapshot_id": record.snapshot_id,
                "unit": PSX_VOLUME_UNIT if field == "volume" else PSX_PRICE_UNIT,
            }

    parsed = record.source_payload.get("parsed_record", {}) if isinstance(record.source_payload, dict) else {}
    parsed = parsed if isinstance(parsed, dict) else {}
    parsed_verified = set(parsed.get("verified_fields") or ())
    previous_close = None
    if close is not None and "previous_close" in parsed_verified:
        previous_close = _decimal(parsed.get("previous_close"))
    change_value = _verified_value(record, "change_value")
    change_percent = _verified_value(record, "change_percent")
    if close is not None and previous_close is not None:
        change_value = close - previous_close
        change_percent = change_value / previous_close * Decimal("100") if previous_close else None
        sources["change_percent"] = {
            "source": "PSX", "record_id": record.pk, "snapshot_id": record.snapshot_id,
            "derived": True, "input_field": "previous_close",
        }

    return SimpleNamespace(
        symbol=_symbol(record.symbol),
        company_name=record.company_name,
        sector=(record.sector or "").strip(),
        price=price,
        reported_price=_verified_value(record, "price"),
        change_value=change_value,
        change_percent=change_percent,
        volume=volume,
        open_price=_verified_value(record, "open_price"),
        high_price=_verified_value(record, "high_price"),
        low_price=_verified_value(record, "low_price"),
        close_price=close,
        market_date=market_date,
        pdf_document=record.snapshot.original_pdf,
        price_kind="official_close" if close is not None else "reported_price",
        price_unit=PSX_PRICE_UNIT if price is not None else None,
        source_label="PSX",
        classification_code=code,
        instrument_type="cash",
        field_sources=sources,
        source_record_id=record.pk,
        source_snapshot_id=record.snapshot_id,
    )


def _selected_rows(market_date, priority):
    pdf_records = _pdf_records(market_date)
    psx_records = _psx_records(market_date)
    result = {}
    for symbol in sorted(pdf_records.keys() | psx_records.keys()):
        pdf_record = pdf_records.get(symbol)
        psx_record = psx_records.get(symbol)
        pdf_row = _pdf_row(pdf_record, market_date) if pdf_record else None
        psx_row = _psx_row(psx_record, market_date) if psx_record else None
        preferred, fallback = (
            (pdf_row, psx_row)
            if priority == MarketDataSourcePriority.Priority.PDF_FIRST
            else (psx_row, pdf_row)
        )
        selected = preferred if preferred and preferred.price is not None else fallback
        selected = selected or preferred
        if selected is None:
            continue
        if selected is not preferred:
            # The preferred source had no usable price. Use the actual price
            # source's identity and reported fields, but keep safe PSX OHLC.
            if preferred and fallback:
                for field in ("open_price", "high_price", "low_price", "close_price"):
                    if getattr(preferred, field, None) is not None:
                        setattr(selected, field, getattr(preferred, field))
                        selected.field_sources[field] = preferred.field_sources.get(field, {})
        if pdf_row and psx_row:
            selected.reported_price = pdf_row.price
            selected.field_sources["reported_price"] = {
                "source": "PDF",
                "record_id": pdf_row.pk,
            }
            for field in ("open_price", "high_price", "low_price", "close_price"):
                value = getattr(psx_row, field, None)
                if value is not None:
                    setattr(selected, field, value)
                    selected.field_sources[field] = psx_row.field_sources.get(field, {})
            if not selected.sector:
                selected.sector = pdf_row.sector
                selected.field_sources["sector"] = pdf_row.field_sources.get("sector", {})
            if not selected.company_name:
                selected.company_name = pdf_row.company_name
            if selected.volume is None and psx_row.volume is not None:
                selected.volume = psx_row.volume
                selected.field_sources["volume"] = psx_row.field_sources.get("volume", {})
            if not getattr(selected, "classification_code", ""):
                selected.classification_code = psx_row.classification_code
            selected.pdf_document = pdf_row.pdf_document
        result[symbol] = selected
    return result


def _history_for_symbol(symbol, selected_date, available_dates, priority):
    history = []
    for market_date in [day for day in available_dates if day <= selected_date]:
        row = _selected_rows(market_date, priority).get(symbol)
        if row is not None:
            history.append(row)
    history.sort(key=lambda row: row.market_date, reverse=True)
    for index, row in enumerate(history):
        if row.change_percent is not None:
            continue
        if row.price is None:
            continue
        previous = next(
            (
                prior for prior in history[index + 1:]
                if prior.price is not None
                and prior.price_unit == row.price_unit
                and prior.price_kind == row.price_kind
            ),
            None,
        )
        if previous is not None and previous.price != 0:
            row.change_value = row.price - previous.price
            row.change_percent = row.change_value / previous.price * Decimal("100")
            row.change_basis = f"Compared with {previous.market_date.isoformat()}"
    return history


def build_company_analysis(request):
    query = request.GET
    search_query = (query.get("q") or "").strip()
    raw_date = (query.get("date") or query.get("report_date") or query.get("selected_date") or "").strip()
    requested_date = _parse_date(raw_date)
    invalid_date = bool(raw_date and requested_date is None)
    available_dates = available_company_analysis_dates()
    selected_date = requested_date if raw_date else (available_dates[0] if available_dates else None)
    selected_date_available = selected_date in available_dates if selected_date else False
    priority = _priority()
    rows_by_symbol = _selected_rows(selected_date, priority) if selected_date_available else {}

    symbol_options = sorted(rows_by_symbol)
    if query.get("live") == "1":
        search_term = search_query.casefold()
        ranked_suggestions = []
        if search_term and selected_date_available:
            pdf_records = _pdf_records(selected_date)
            psx_records = _psx_records(selected_date)
            for symbol, row in rows_by_symbol.items():
                symbol_match = symbol.casefold()
                company_names = [
                    record.company_name.casefold()
                    for record in (pdf_records.get(symbol), psx_records.get(symbol))
                    if record is not None and record.company_name
                ]
                if symbol_match == search_term:
                    rank = 0
                elif symbol_match.startswith(search_term):
                    rank = 1
                elif any(name.startswith(search_term) for name in company_names):
                    rank = 2
                elif search_term in symbol_match:
                    rank = 3
                elif any(search_term in name for name in company_names):
                    rank = 4
                else:
                    continue
                ranked_suggestions.append((rank, symbol, row))
        ranked_suggestions.sort(key=lambda item: (item[0], item[1]))
        suggestions = [
            {"symbol": symbol, "company_name": row.company_name}
            for _, symbol, row in ranked_suggestions[:8]
        ]
        return {"live_search": True, "suggestions": suggestions}

    selected_row = None
    if search_query:
        normalized_query = _symbol(search_query)
        selected_row = rows_by_symbol.get(normalized_query)
        if selected_row is None:
            selected_row = next(
                (row for row in rows_by_symbol.values()
                 if normalized_query in row.symbol),
                None,
            )
        if selected_row is None:
            selected_row = next(
                (row for row in rows_by_symbol.values()
                 if search_query.casefold() in row.company_name.casefold()),
                None,
            )
    elif rows_by_symbol:
        selected_row = max(
            rows_by_symbol.values(),
            key=lambda row: (row.volume if row.volume is not None else -1, row.symbol),
        )

    history = []
    previous_record = None
    chart_points = []
    pagination = paginate(request, [])
    history_page_obj = pagination["page_obj"]
    history_paginator = pagination["paginator"]
    if selected_row is not None and selected_date is not None:
        history = _history_for_symbol(
            selected_row.symbol, selected_date, available_dates, priority
        )
        previous_record = next(
            (row for row in history if row.market_date < selected_date),
            None,
        )
        selected_row = history[0]
        pagination = paginate(request, history)
        history_page_obj = pagination["page_obj"]
        history_paginator = pagination["paginator"]
        visible_history = list(history_page_obj.object_list)
        chart_records = list(reversed(history[:6]))
        highest_price = max(
            (row.price for row in chart_records if row.price is not None),
            default=None,
        )
        for row in chart_records:
            height = 10
            if highest_price and row.price is not None:
                height = max(10, int(row.price / highest_price * 100))
            chart_points.append({
                "label": row.market_date.strftime("%d-%b"),
                "height": height,
                "price": row.price,
                "source": row.source_label,
                "market_date": row.market_date,
            })
    else:
        visible_history = []

    if query.get("download") == "csv" and selected_row is not None:
        return {
            "download": True,
            "company": selected_row,
            "history": history,
            "selected_date": selected_date,
            "available_dates": available_dates,
            "priority": priority,
        }

    query_params = query.copy()
    query_params.pop("page", None)
    query_params.pop("page_size", None)
    if selected_date:
        query_params["date"] = selected_date.isoformat()

    return {
        "search_query": search_query,
        "company": selected_row,
        "previous_record": previous_record,
        "history": visible_history,
        "history_count": len(history),
        "history_page_obj": history_page_obj,
        "history_paginator": history_paginator,
        "chart_points": chart_points,
        "result_not_found": bool(search_query and selected_row is None),
        "invalid_date": invalid_date,
        "selected_date": selected_date,
        "selected_date_available": selected_date_available,
        "available_dates": available_dates,
        "symbol_options": symbol_options,
        "market_available": selected_date_available,
        "market_rows": list(rows_by_symbol.values()),
        "source_priority": priority,
        "filter_querystring": query_params.urlencode(),
        "is_watchlisted": False,
        **pagination,
    }
