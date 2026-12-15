"""Combined, read-only data assembly for Market Comparison."""
from datetime import datetime
from decimal import Decimal

from .market_analytics_service import (
    _priority,
    _psx_for_date,
    _rows_for_date,
    available_market_analytics_dates,
)
from .psx_import_views import REGULAR_EQUITY_CLASSIFICATION_CODES
from .sector_mapping import classification_code, sector_identity
from scraper.models import MarketSnapshot


def _parse_date(value):
    if not value:
        return None
    for date_format in ("%Y-%m-%d", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value.strip(), date_format).date()
        except (ValueError, AttributeError):
            continue
    return None


def _decorate_sectors(rows, market_date):
    psx_records = _psx_for_date(market_date)
    for row in rows:
        record = psx_records.get(row.symbol)
        code = classification_code(record) if record else ""
        if code and code not in REGULAR_EQUITY_CLASSIFICATION_CODES:
            code = ""
        key, label = sector_identity(sector_code=code, sector_name=row.sector)
        row.classification_code = code
        row.sector_key = key
        row.sector = label
    return rows


def _sector_counts(rows):
    counts = {}
    labels = {}
    for row in rows:
        if not row.sector_key:
            continue
        counts[row.sector_key] = counts.get(row.sector_key, 0) + 1
        labels[row.sector_key] = row.sector
    return counts, labels


def _compare_prices(current, previous):
    if not current or not previous or current.price is None or previous.price in (None, 0):
        return None
    if current.price_kind != previous.price_kind or current.price_unit != previous.price_unit:
        return None
    delta = current.price - previous.price
    return delta / previous.price * Decimal("100")


def _chart_date(raw_value, available_dates, default_date):
    if raw_value is None:
        return default_date, default_date is not None, (
            default_date.isoformat() if default_date else ""
        )
    requested_date = _parse_date(raw_value)
    if requested_date is None:
        return None, False, raw_value
    return requested_date, requested_date in available_dates, raw_value


def _chart_sector_rows(first_rows, second_rows, first_available, second_available):
    first_counts, first_labels = _sector_counts(first_rows)
    second_counts, second_labels = _sector_counts(second_rows)
    keys = first_counts.keys() | second_counts.keys()
    values = []
    for key in keys:
        first_count = first_counts.get(key, 0) if first_available else None
        second_count = second_counts.get(key, 0) if second_available else None
        values.extend(value for value in (first_count, second_count) if value is not None)
    maximum = max([*values, 1])
    rows = [
        {
            "key": key,
            "label": first_labels.get(key, second_labels.get(key, "")),
            "current_count": first_counts.get(key, 0) if first_available else None,
            "compare_count": second_counts.get(key, 0) if second_available else None,
            "height": round(first_counts.get(key, 0) / maximum * 100) if first_available else 0,
            "compare_height": round(second_counts.get(key, 0) / maximum * 100) if second_available else 0,
        }
        for key in keys
    ]
    return sorted(rows, key=lambda row: (
        -((row["current_count"] or 0) + (row["compare_count"] or 0)),
        row["label"].casefold(),
    ))


def build_market_comparison(request):
    raw_date = (request.GET.get("date") or "").strip()
    requested_date = _parse_date(raw_date)
    invalid_date = bool(raw_date and requested_date is None)
    available_dates = available_market_analytics_dates()
    selected_date = requested_date if raw_date else (available_dates[0] if available_dates else None)
    selected_date_available = selected_date in available_dates if selected_date else False
    priority = _priority()

    current_rows = (
        _decorate_sectors(_rows_for_date(selected_date, priority), selected_date)
        if selected_date_available else []
    )
    previous_date = next(
        (day for day in available_dates if selected_date and day < selected_date),
        None,
    ) if selected_date_available else None
    previous_rows = (
        _decorate_sectors(_rows_for_date(previous_date, priority), previous_date)
        if previous_date else []
    )
    chart_current_date, chart_current_date_available, chart_current_date_value = _chart_date(
        request.GET.get("chart_current_date"),
        available_dates,
        available_dates[0] if available_dates else None,
    )
    chart_compare_date, chart_compare_date_available, chart_compare_date_value = _chart_date(
        request.GET.get("chart_compare_date"),
        available_dates,
        available_dates[1] if len(available_dates) > 1 else None,
    )

    chart_current_rows = (
        _decorate_sectors(_rows_for_date(chart_current_date, priority), chart_current_date)
        if chart_current_date_available else []
    )
    chart_compare_rows = (
        _decorate_sectors(_rows_for_date(chart_compare_date, priority), chart_compare_date)
        if chart_compare_date_available else []
    )
    date_chart_rows = _chart_sector_rows(
        chart_current_rows,
        chart_compare_rows,
        chart_current_date_available,
        chart_compare_date_available,
    )
    comparison_partial = (
        MarketSnapshot.objects.filter(
            source="PSX",
            market_date__in=[day for day in (selected_date, previous_date) if day],
            publication_status="PARTIALLY_VERIFIED",
        ).exists()
        if selected_date_available else False
    )
    current_by_symbol = {row.symbol: row for row in current_rows}
    previous_by_symbol = {row.symbol: row for row in previous_rows}

    price_changes = []
    new_entries = []
    removed_entries = []
    for symbol in sorted(current_by_symbol.keys() | previous_by_symbol.keys()):
        current = current_by_symbol.get(symbol)
        previous = previous_by_symbol.get(symbol)
        row = current or previous
        change_percent = _compare_prices(current, previous)
        if current and previous:
            if change_percent is not None:
                price_changes.append({
                    "symbol": symbol,
                    "company_name": current.company_name,
                    "sector": current.sector,
                    "current_price": current.price,
                    "previous_price": previous.price,
                    "change_percent": change_percent,
                    "source_label": current.source_label,
                })
        elif current:
            new_entries.append(row)
        else:
            removed_entries.append(row)

    gainers = sorted(
        (row for row in price_changes if row["change_percent"] > 0),
        key=lambda row: row["change_percent"],
        reverse=True,
    )
    losers = sorted(
        (row for row in price_changes if row["change_percent"] < 0),
        key=lambda row: row["change_percent"],
    )
    unchanged_count = sum(row["change_percent"] == 0 for row in price_changes)
    comparable_count = len(price_changes)

    return {
        "available_dates": available_dates,
        "selected_date": selected_date,
        "selected_date_available": selected_date_available,
        "invalid_date": invalid_date,
        "previous_date": previous_date,
        "comparison_partial": comparison_partial,
        "market_rows": current_rows,
        "total_stocks": len(current_rows),
        "new_entries": new_entries[:3],
        "removed_entries": removed_entries[:3],
        "new_entry_count": len(new_entries),
        "top_price_changes": sorted(
            price_changes, key=lambda row: row["change_percent"], reverse=True
        )[:10],
        "biggest_gainers": gainers[:3],
        "price_up_count": len(gainers),
        "price_down_count": len(losers),
        "unchanged_count": unchanged_count,
        "price_up_percentage": round(len(gainers) / comparable_count * 100) if comparable_count else 0,
        "price_down_percentage": round(len(losers) / comparable_count * 100) if comparable_count else 0,
        "unchanged_percentage": round(unchanged_count / comparable_count * 100) if comparable_count else 0,
        "sector_rows": date_chart_rows,
        "chart_current_date": chart_current_date,
        "chart_current_date_value": chart_current_date_value,
        "chart_current_date_available": chart_current_date_available,
        "chart_compare_date": chart_compare_date,
        "chart_compare_date_value": chart_compare_date_value,
        "chart_compare_date_available": chart_compare_date_available,
        "date_chart_rows": date_chart_rows,
    }
