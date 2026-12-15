"""Read-only, source-priority-aware data assembly for the Price History page."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from scraper.market_data import canonical_eligibility
from scraper.models import ExtractedCompanyRecord, MarketRecord

from .models import MarketDataSourcePriority
from .psx_import_views import REGULAR_EQUITY_CLASSIFICATION_CODES

PSX_PRICE_UNIT = "PKR_per_security_unit"
PSX_VOLUME_UNIT = "security_units"
PRICE_HISTORY_SUGGESTION_LIMIT = 8


def _symbol_identity(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _decimal_value(value):
    if value is None:
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def _usable_price(value):
    decimal_value = _decimal_value(value)
    return decimal_value if decimal_value is not None and decimal_value >= 0 else None


def _eligible_psx_closes():
    return MarketRecord.objects.filter(
        canonical_eligibility(include_pdf=False),
        is_validated=True,
        eligibility_status="VERIFIED",
        close_price__isnull=False,
        close_price__gte=0,
        source_payload__parsed_record__raw_fields__2__in=REGULAR_EQUITY_CLASSIFICATION_CODES,
    )


def available_price_history_dates():
    """Dates with at least one usable PDF price or verified regular-equity PSX close."""
    dates = set()
    pdf_records = (
        ExtractedCompanyRecord.objects.filter(
            pdf_document__is_processed=True,
            pdf_document__report_date__isnull=False,
            price__isnull=False,
            price__gte=0,
        )
        .exclude(symbol="")
        .values_list("pdf_document__report_date", "symbol")
        .distinct()
    )
    for market_date, symbol in pdf_records:
        if _symbol_identity(symbol):
            dates.add(market_date)

    psx_records = _eligible_psx_closes().values_list(
        "snapshot__market_date", "symbol", "verified_fields", "units",
    )
    for market_date, symbol, verified_fields, units in psx_records:
        units = units if isinstance(units, dict) else {}
        if (
            _symbol_identity(symbol)
            and "close_price" in (verified_fields or ())
            and units.get("price") == PSX_PRICE_UNIT
        ):
            dates.add(market_date)
    return sorted(dates, reverse=True)


def _pdf_prices(report_dates):
    values = defaultdict(dict)
    if not report_dates:
        return values
    records = (
        ExtractedCompanyRecord.objects.filter(
            pdf_document__is_processed=True,
            pdf_document__report_date__in=report_dates,
            price__isnull=False,
            price__gte=0,
        )
        .exclude(symbol="")
        .select_related("pdf_document")
        .order_by(
            "pdf_document__report_date",
            "-pdf_document__report_time",
            "-pdf_document__uploaded_at",
            "-pdf_document_id",
            "pk",
        )
    )
    for record in records:
        symbol = _symbol_identity(record.symbol)
        price = _usable_price(record.price)
        if not symbol or price is None:
            continue
        values[record.pdf_document.report_date].setdefault(symbol, {
            "price": price,
            "company_name": record.company_name,
            "volume": record.volume,
            "reported_change_percent": _decimal_value(record.change_percent),
            "price_unit": PSX_PRICE_UNIT,
            "volume_unit": "pdf_reported_volume",
            "source": "PDF",
            "source_record_id": record.pk,
            "source_document_id": record.pdf_document_id,
        })
    return values


def _psx_prices(report_dates):
    values = defaultdict(dict)
    if not report_dates:
        return values
    records = (
        _eligible_psx_closes()
        .filter(snapshot__market_date__in=report_dates)
        .select_related("snapshot")
        .only(
            "pk", "symbol", "company_name", "close_price", "volume", "verified_fields", "units",
            "snapshot__market_date",
        )
        .order_by("snapshot__market_date", "symbol", "pk")
    )
    for record in records:
        fields = set(record.verified_fields or ())
        units = record.units if isinstance(record.units, dict) else {}
        symbol = _symbol_identity(record.symbol)
        price = _usable_price(record.close_price)
        if (
            not symbol
            or price is None
            or "close_price" not in fields
            or units.get("price") != PSX_PRICE_UNIT
        ):
            continue
        volume = record.volume
        if (
            "volume" not in fields
            or units.get("volume") != PSX_VOLUME_UNIT
            or isinstance(volume, bool)
            or not isinstance(volume, int)
        ):
            volume = None
        values[record.snapshot.market_date].setdefault(symbol, {
            "price": price,
            "company_name": record.company_name,
            "volume": volume,
            "reported_change_percent": None,
            "price_unit": units["price"],
            "volume_unit": units.get("volume") if volume is not None else None,
            "source": "PSX",
            "source_record_id": record.pk,
            "source_snapshot_id": record.snapshot_id,
        })
    return values


def _select_prices(report_dates, priority):
    pdf_prices = _pdf_prices(report_dates)
    psx_prices = _psx_prices(report_dates)
    selected = {}
    for market_date in report_dates:
        symbols = pdf_prices[market_date].keys() | psx_prices[market_date].keys()
        selected[market_date] = {}
        for symbol in symbols:
            pdf_value = pdf_prices[market_date].get(symbol)
            psx_value = psx_prices[market_date].get(symbol)
            preferred, fallback = (
                (pdf_value, psx_value)
                if priority == MarketDataSourcePriority.Priority.PDF_FIRST
                else (psx_value, pdf_value)
            )
            value = preferred or fallback
            if value is not None:
                selected_value = dict(value)
                company_names = {
                    candidate["company_name"]
                    for candidate in (pdf_value, psx_value)
                    if candidate and candidate.get("company_name")
                }
                selected_value["company_names"] = tuple(sorted(company_names))
                selected[market_date][symbol] = selected_value
    return selected


def _metric(symbol, index, report_dates, values_by_date):
    market_date = report_dates[index]
    current = values_by_date.get(market_date, {}).get(symbol)
    if current is None:
        return {
            "price": None, "volume": None, "change_value": None,
            "change_percent": None, "trend": "", "source": "",
            "change_basis": "",
        }

    previous = None
    for previous_date in report_dates[index + 1:]:
        candidate = values_by_date.get(previous_date, {}).get(symbol)
        if candidate and candidate["price_unit"] == current["price_unit"]:
            previous = (previous_date, candidate)
            break

    change_value = None
    change_percent = None
    change_basis = ""
    if previous is not None:
        previous_date, previous_value = previous
        change_value = current["price"] - previous_value["price"]
        if previous_value["price"] != 0:
            change_percent = change_value / previous_value["price"] * Decimal("100")
            change_basis = f"Compared with {previous_date.isoformat()} close"
        else:
            change_basis = f"Previous close on {previous_date.isoformat()} is zero"
    elif current["source"] == "PDF" and current["reported_change_percent"] is not None:
        change_percent = current["reported_change_percent"]
        change_basis = "PDF-reported change"

    trend = (
        "up" if change_percent is not None and change_percent > 0
        else "down" if change_percent is not None and change_percent < 0
        else "flat" if change_percent is not None
        else ""
    )
    return {
        "price": current["price"],
        "volume": current["volume"],
        "change_value": change_value,
        "change_percent": change_percent,
        "trend": trend,
        "source": current["source"],
        "change_basis": change_basis,
        "source_record_id": current["source_record_id"],
        "source_document_id": current.get("source_document_id"),
        "source_snapshot_id": current.get("source_snapshot_id"),
    }


def _rows(report_dates, values_by_date):
    if not report_dates:
        return []
    symbols = sorted(values_by_date.get(report_dates[0], {}))
    return [
        {
            "symbol": symbol,
            "company_name": values_by_date[report_dates[0]][symbol].get("company_name", ""),
            "company_names": values_by_date[report_dates[0]][symbol].get(
                "company_names", ()
            ),
            "metrics": [
                _metric(symbol, index, report_dates, values_by_date)
                for index in range(len(report_dates))
            ],
        }
        for symbol in symbols
    ]


def price_history_suggestions(rows, query):
    normalized_query = query.strip().casefold()
    if not normalized_query:
        return []

    ranked = []
    for row in rows:
        symbol = row["symbol"]
        company_name = row.get("company_name", "")
        normalized_symbol = symbol.casefold()
        normalized_names = [
            name.casefold()
            for name in row.get("company_names", (company_name,))
            if name
        ]

        if normalized_symbol == normalized_query:
            rank = 0
        elif normalized_symbol.startswith(normalized_query):
            rank = 1
        elif any(name.startswith(normalized_query) for name in normalized_names):
            rank = 2
        elif normalized_query in normalized_symbol:
            rank = 3
        elif any(normalized_query in name for name in normalized_names):
            rank = 4
        else:
            continue
        ranked.append((
            rank,
            normalized_symbol,
            company_name.casefold(),
            symbol,
            company_name,
        ))

    ranked.sort()
    return [
        {"symbol": symbol, "company_name": company_name}
        for _, _, _, symbol, company_name in ranked[:PRICE_HISTORY_SUGGESTION_LIMIT]
    ]


def _momentum_scores(rows):
    scores = []
    for row in rows:
        changes = [
            metric["change_percent"]
            for metric in row["metrics"]
            if metric["change_percent"] is not None
        ]
        if changes:
            score = sum(changes, Decimal("0")) / len(changes)
            scores.append({"symbol": row["symbol"], "score": score})
    scores.sort(key=lambda item: item["score"], reverse=True)
    maximum = max((abs(item["score"]) for item in scores), default=Decimal("0"))
    for item in scores:
        item["height"] = (
            max(12, min(100, round(abs(item["score"]) / maximum * 100)))
            if maximum else 12
        )
        item["direction"] = (
            "up" if item["score"] > 0
            else "down" if item["score"] < 0
            else "flat"
        )
    return scores


def build_price_history(requested_date=None, *, default_to_latest=True):
    available_dates = available_price_history_dates()
    selected_date = requested_date
    if selected_date is None and default_to_latest and available_dates:
        selected_date = available_dates[0]
    report_dates = (
        [day for day in available_dates if day <= selected_date][:5]
        if selected_date in available_dates else []
    )
    priority = (
        MarketDataSourcePriority.objects.filter(pk=1)
        .values_list("priority", flat=True)
        .first()
        or MarketDataSourcePriority.Priority.PSX_FIRST
    )
    values_by_date = _select_prices(report_dates, priority)
    rows = _rows(report_dates, values_by_date)
    return {
        "available_dates": available_dates,
        "selected_date": selected_date,
        "selected_date_available": selected_date in available_dates,
        "report_dates": report_dates,
        "source_priority": priority,
        "rows": rows,
        "total_symbols": len(rows),
        "total_report_days": len(report_dates),
        "momentum_scores": _momentum_scores(rows),
    }
