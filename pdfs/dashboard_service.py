"""Read-only combined data assembly for the existing Dashboard."""
from decimal import Decimal

from scraper.market_queries import parse_date
from scraper.models import MarketPublicationStatus, MarketSnapshot

from .market_analytics_service import (
    _priority,
    _rows_for_date,
    _stats,
    available_market_analytics_dates,
)
from .models import MarketDataSourcePriority


def _volume_summary(rows):
    units = set()
    security_unit_total = 0
    security_unit_rows = []
    missing_count = 0
    unverified_unit_count = 0
    for row in rows:
        volume = row.volume
        source = row.field_sources.get("volume", {})
        unit = source.get("unit") if isinstance(source, dict) else None
        if volume is None or not unit:
            missing_count += 1
            continue
        units.add(unit)
        if unit == "security_units":
            security_unit_total += volume
            security_unit_rows.append(row)
        else:
            unverified_unit_count += 1

    compatible_units = len(units) == 1 and units == {"security_units"}
    total = security_unit_total if compatible_units else None
    leaders = sorted(
        security_unit_rows if compatible_units else [],
        key=lambda row: row.volume,
        reverse=True,
    )[:3]
    return {
        "total_volume": total,
        "volume_available": total is not None,
        "volume_unit": "security_units" if compatible_units else None,
        "volume_partial": bool(total is not None and (missing_count or unverified_unit_count)),
        "volume_units_mixed": len(units) > 1,
        "volume_leaders": leaders,
        "volume_unavailable_reason": (
            "Source volume units differ; totals and rankings are unavailable."
            if len(units) > 1 else
            "Unavailable: PDF volume units are not verified."
            if unverified_unit_count else
            "No verified cash-security volume data is available."
            if total is None else ""
        ),
    }


def build_dashboard(request):
    raw_date = (request.GET.get("date") or "").strip()
    parsed_date = parse_date(raw_date)
    invalid_date = bool(raw_date and parsed_date is None)
    available_dates = available_market_analytics_dates()
    selected_date = parsed_date if raw_date else (available_dates[0] if available_dates else None)
    date_available = not invalid_date and selected_date in available_dates
    priority = _priority()

    rows = _rows_for_date(selected_date, priority) if date_available else []
    previous_date = (
        next((day for day in available_dates if day < selected_date), None)
        if date_available else None
    )
    previous_rows = _rows_for_date(previous_date, priority) if previous_date else []
    current_symbols = {row.symbol for row in rows}
    previous_symbols = {row.symbol for row in previous_rows}
    for row in rows:
        row.market_status = "EXISTING" if row.symbol in previous_symbols else "NEW"

    stats = _stats(rows)
    gainers = sorted(
        (row for row in rows if row.change_percent is not None and row.change_percent > 0),
        key=lambda row: row.change_percent,
        reverse=True,
    )[:3]
    losers = sorted(
        (row for row in rows if row.change_percent is not None and row.change_percent < 0),
        key=lambda row: row.change_percent,
    )[:3]
    breadth_counts = {
        "Advancers": stats["price_up_count"],
        "Decliners": stats["price_down_count"],
        "Unchanged": stats["unchanged_count"],
    }
    breadth = [
        {
            "label": label,
            "count": count,
            "height": round(count / stats["movement_count"] * 100)
            if stats["movement_count"] else 0,
        }
        for label, count in breadth_counts.items()
    ]

    sector_performance = [
        {"name": item["name"], "average": item["change_percent"]}
        for item in stats["sector_data"]
        if item["change_percent"] is not None
    ]
    sector_performance.sort(
        key=lambda item: abs(item["average"]),
        reverse=True,
    )
    max_sector_change = max(
        (abs(item["average"]) for item in sector_performance),
        default=Decimal("0"),
    ) or Decimal("1")
    for item in sector_performance:
        item["height"] = max(
            10,
            round(abs(item["average"]) / max_sector_change * 100),
        )

    volume = _volume_summary(rows)
    psx_data_used = any(
        source.get("source") == "PSX"
        for row in rows
        for source in row.field_sources.values()
        if isinstance(source, dict)
    )
    pdf_data_used = any(
        source.get("source") == "PDF"
        for row in rows
        for source in row.field_sources.values()
        if isinstance(source, dict)
    )
    psx_snapshot = (
        MarketSnapshot.objects.filter(source="PSX", market_date=selected_date).first()
        if date_available and psx_data_used else None
    )
    market_status = (
        psx_snapshot.publication_status if psx_snapshot else
        "HISTORICAL_PDF" if pdf_data_used else "UNAVAILABLE"
    )
    market_source = (
        "PDF + PSX" if pdf_data_used and psx_data_used else
        "PSX" if psx_data_used else
        "PDF historical" if pdf_data_used else
        "No published data"
    )
    market_complete = bool(
        psx_snapshot
        and psx_snapshot.publication_status == MarketPublicationStatus.FULLY_VERIFIED
        and psx_snapshot.import_status == MarketSnapshot.Status.COMPLETE
        and psx_snapshot.coverage.get("fully_verified")
        and not pdf_data_used
    )
    market_partial = bool(
        (psx_snapshot and not market_complete)
        or pdf_data_used
    )
    limitations = []
    if market_partial:
        limitations.append(
            "Statistics describe eligible records for the selected date, not guaranteed full-market coverage."
        )
    if volume["volume_units_mixed"]:
        limitations.append(volume["volume_unavailable_reason"])

    insights = []
    if rows:
        positive = stats["price_up_count"]
        negative = stats["price_down_count"]
        breadth_label = (
            "positive" if positive > negative else
            "negative" if negative > positive else
            "balanced"
        )
        insights.append(
            f"Market breadth is {breadth_label}: {breadth[0]['height']}% advancers "
            f"and {breadth[1]['height']}% decliners."
        )
        if sector_performance:
            leader = max(sector_performance, key=lambda item: item["average"])
            insights.append(
                f"{leader['name']} leads sector performance at "
                f"{leader['average']:+.2f}% average change."
            )
        if volume["volume_leaders"]:
            leader = volume["volume_leaders"][0]
            insights.append(
                f"{leader.symbol} has the highest comparable volume at "
                f"{leader.volume:,}."
            )

    priority_labels = dict(MarketDataSourcePriority.Priority.choices)
    return {
        "available_dates": available_dates,
        "selected_date": selected_date,
        "requested_date_raw": raw_date,
        "selected_date_available": date_available,
        "invalid_date": invalid_date,
        "unavailable_date": bool(raw_date and not invalid_date and not date_available),
        "market_available": date_available,
        "market_rows": rows,
        "dashboard_rows": rows[:10],
        "selected_pdf": next((row.pdf_document for row in rows if row.pdf_document), None),
        "previous_date": previous_date,
        "market_source": market_source,
        "market_status": market_status,
        "market_coverage": psx_snapshot.coverage if psx_snapshot else {},
        "market_partial": market_partial,
        "market_complete": market_complete,
        "market_limitations": limitations,
        "market_psx_count": sum(
            row.source_label == "PSX" and row.price is not None for row in rows
        ),
        "market_pdf_count": sum(
            row.source_label == "PDF" and row.price is not None for row in rows
        ),
        "available_record_count": len(rows),
        "source_priority": priority,
        "source_priority_label": priority_labels.get(priority, priority),
        "total_stocks": stats["total_stocks"],
        "new_count": len(current_symbols - previous_symbols) if previous_date else None,
        "removed_count": len(previous_symbols - current_symbols) if previous_date else None,
        "existing_count": len(current_symbols & previous_symbols) if previous_date else None,
        "comparison_available": previous_date is not None,
        "total_volume": volume["total_volume"],
        "volume_available": volume["volume_available"],
        "volume_unit": volume["volume_unit"],
        "volume_partial": volume["volume_partial"],
        "volume_units_mixed": volume["volume_units_mixed"],
        "volume_unavailable_reason": volume["volume_unavailable_reason"],
        "gainers": gainers,
        "losers": losers,
        "volume_leaders": volume["volume_leaders"],
        "breadth": breadth,
        "sector_performance": sector_performance[:6],
        "insights": insights,
        **stats,
    }
