"""Read-only combined data assembly for Search & Screener."""
from decimal import Decimal, InvalidOperation

from scraper.market_queries import parse_date

from .market_analytics_service import (
    _priority,
    _rows_for_date,
    available_market_analytics_dates,
)
from .pagination import paginate


FILTER_FIELDS = (
    "q",
    "sector",
    "min_price",
    "max_price",
    "min_change",
    "max_change",
    "min_volume",
)
NUMERIC_FILTERS = (
    ("min_price", "price", True),
    ("max_price", "price", True),
    ("min_change", "change_percent", False),
    ("max_change", "change_percent", False),
    ("min_volume", "volume", True),
)


def _decimal(raw, *, allow_negative=False):
    try:
        value = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not value.is_finite() or (not allow_negative and value < 0):
        return None
    return value


def _filters(request):
    values = {
        field: (request.GET.get(field) or "").strip()
        for field in FILTER_FIELDS
    }
    errors = []
    bounds = {}
    for field, attribute, non_negative in NUMERIC_FILTERS:
        raw = values[field]
        if not raw:
            continue
        value = _decimal(raw, allow_negative=not non_negative)
        if value is None:
            errors.append(
                f"{field.replace('_', ' ').title()} must be a valid "
                f"{'non-negative ' if non_negative else ''}number."
            )
        else:
            bounds[field] = (attribute, value)
    for field in ("price", "change_percent", "volume"):
        minimum = bounds.get(f"min_{field if field != 'change_percent' else 'change'}")
        maximum = bounds.get(f"max_{field if field != 'change_percent' else 'change'}")
        if minimum and maximum and minimum[1] > maximum[1]:
            errors.append(
                f"Minimum {field.replace('_percent', ' %')} must not exceed maximum."
            )
    return values, bounds, errors


def _matches(row, values, bounds):
    query = values["q"].casefold()
    if query and query not in f"{row.symbol} {row.company_name}".casefold():
        return False
    sector = values["sector"].casefold()
    if sector and sector not in (row.sector or "").casefold():
        return False
    for field, (attribute, bound) in bounds.items():
        actual = getattr(row, attribute)
        if actual is None:
            return False
        if field.startswith("min_") and actual < bound:
            return False
        if field.startswith("max_") and actual > bound:
            return False
    return True


def _suggestions(rows, query):
    term = query.casefold()
    ranked = []
    if not term:
        return []
    for row in rows:
        symbol = row.symbol.casefold()
        company = row.company_name.casefold()
        if symbol == term:
            rank = 0
        elif symbol.startswith(term):
            rank = 1
        elif company.startswith(term):
            rank = 2
        elif term in symbol:
            rank = 3
        elif term in company:
            rank = 4
        else:
            continue
        ranked.append((rank, row.symbol, row))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [
        {"symbol": row.symbol, "company_name": row.company_name}
        for _, _, row in ranked[:8]
    ]


def build_search_screener(request):
    raw_date = (request.GET.get("date") or "").strip()
    requested_date = parse_date(raw_date)
    invalid_date = bool(raw_date and requested_date is None)
    available_dates = available_market_analytics_dates()
    selected_date = (
        requested_date
        if raw_date
        else available_dates[0] if available_dates else None
    )
    selected_date_available = (
        not invalid_date and selected_date in available_dates
    )
    priority = _priority()
    rows = (
        _rows_for_date(selected_date, priority)
        if selected_date_available else []
    )
    values, bounds, errors = _filters(request)

    if request.GET.get("live") == "1":
        return {
            "live_search": True,
            "suggestions": _suggestions(rows, values["q"]),
        }

    filtered = (
        [row for row in rows if _matches(row, values, bounds)]
        if not errors else []
    )
    filtered.sort(key=lambda row: row.symbol)
    pagination = paginate(request, filtered)
    return {
        "available_dates": available_dates,
        "selected_date": selected_date,
        "requested_date_raw": raw_date,
        "selected_date_available": selected_date_available,
        "invalid_date": invalid_date,
        "unavailable_date": bool(
            raw_date and not invalid_date and not selected_date_available
        ),
        "market_available": selected_date_available,
        "market_source": (
            "PDF + PSX"
            if any(
                source.get("source") == "PDF"
                for row in rows
                for source in row.field_sources.values()
                if isinstance(source, dict)
            ) and any(
                source.get("source") == "PSX"
                for row in rows
                for source in row.field_sources.values()
                if isinstance(source, dict)
            )
            else "PSX"
            if any(row.source_label == "PSX" for row in rows)
            else "PDF historical"
            if rows
            else "No published data"
        ),
        "source_priority": priority,
        "filters": values,
        "filter_errors": errors,
        "result_count": len(filtered),
        "records": pagination["page_obj"].object_list,
        "filter_querystring": pagination["pagination_querystring"],
        **pagination,
    }
