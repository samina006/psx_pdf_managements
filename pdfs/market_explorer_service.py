"""Read-only table assembly for the Market Explorer page."""
from decimal import Decimal, InvalidOperation

from scraper.market_queries import parse_date

from .authz import get_client_company
from .market_analytics_service import (
    _priority,
    _rows_for_date,
    available_market_analytics_dates,
)
from .models import WatchlistEntry
from .pagination import paginate


QUICK_FILTERS = ("all", "gainers", "losers", "watchlist")


def _decimal(raw):
    try:
        value = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return value if value.is_finite() and value >= 0 else None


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


def build_market_explorer(request):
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
    rows = (
        _rows_for_date(selected_date, _priority())
        if selected_date_available else []
    )
    for row in rows:
        if row.source_label == "PDF" and row.raw_sector:
            row.sector = row.raw_sector

    values = {
        "q": (request.GET.get("q") or "").strip(),
        "sector": (request.GET.get("sector") or "").strip(),
        "min_volume": (request.GET.get("min_volume") or "").strip(),
    }
    quick = (request.GET.get("quick") or "all").lower()
    if quick not in QUICK_FILTERS:
        quick = "all"

    if request.GET.get("live") == "1":
        return {
            "live_search": True,
            "suggestions": _suggestions(rows, values["q"]),
        }

    errors = []
    minimum_volume = None
    if values["min_volume"]:
        minimum_volume = _decimal(values["min_volume"])
        if minimum_volume is None:
            errors.append("Minimum Volume must be a valid non-negative number.")

    company = get_client_company(request.user)
    watchlist_symbols = set()
    if company:
        watchlist_symbols = {
            symbol.strip().upper()
            for symbol in WatchlistEntry.objects.filter(company=company)
            .values_list("symbol", flat=True)
        }
    watchlist_available = bool(company and watchlist_symbols)

    filtered = []
    for row in rows:
        if values["q"]:
            haystack = f"{row.symbol} {row.company_name}".casefold()
            if values["q"].casefold() not in haystack:
                continue
        if values["sector"]:
            if values["sector"].casefold() not in (row.sector or "").casefold():
                continue
        if minimum_volume is not None:
            volume_source = row.field_sources.get("volume", {})
            if (
                row.volume is None
                or volume_source.get("unit") != "security_units"
                or row.volume < minimum_volume
            ):
                continue
        if quick == "gainers":
            if row.change_percent is None or row.change_percent <= 0:
                continue
        elif quick == "losers":
            if row.change_percent is None or row.change_percent >= 0:
                continue
        elif quick == "watchlist":
            if row.symbol not in watchlist_symbols:
                continue
        filtered.append(row)

    if errors:
        filtered = []
    if quick == "gainers":
        filtered.sort(key=lambda row: row.change_percent, reverse=True)
        filtered = filtered[:20]
    elif quick == "losers":
        filtered.sort(key=lambda row: row.change_percent)
        filtered = filtered[:20]
    else:
        filtered.sort(key=lambda row: row.symbol)

    pagination = paginate(request, filtered)
    quick_params = request.GET.copy()
    for parameter in ("quick", "page", "page_size", "live"):
        quick_params.pop(parameter, None)
    sectors = sorted(
        {row.sector for row in rows if row.sector},
        key=str.casefold,
    )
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
        "source_priority": _priority(),
        "filters": values,
        "quick": quick,
        "sectors": sectors,
        "filter_errors": errors,
        "result_count": len(filtered),
        "records": pagination["page_obj"].object_list,
        "quick_querystring": quick_params.urlencode().replace("+", "%20"),
        "watchlist_available": watchlist_available,
        "dividend_available": False,
        **pagination,
    }
