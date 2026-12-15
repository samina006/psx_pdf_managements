"""Market screens: read-only consumers of the canonical market query service."""
import csv
from collections import Counter
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import render

from scraper.market_queries import MarketQuery, market_statistics, parse_date
from .authz import get_client_company, has_module_permission, module_permission_required
from .models import WatchlistEntry


class CompanyCollection(list):
    def values_list(self, field, flat=False):
        return [getattr(r, field) if flat else (getattr(r, field),) for r in self]


def _context(request):
    query = MarketQuery()
    raw = request.GET.get('date') or request.GET.get('report_date') or request.GET.get('selected_date')
    context = query.context(raw)
    _comparison_context(query, context)
    return query, context


def _comparison_context(query, context):
    comparisons = query.comparisons(context['selected_date']) if context['market_available'] else []
    lookup = {r['symbol']: r['status'] for r in comparisons}
    for row in context['market_rows']:
        row.status = row.market_status = lookup.get(row.symbol, '')
    context.update(comparison_results=comparisons, new_count=sum(r['status'] == 'NEW' for r in comparisons),
                   removed_count=sum(r['status'] == 'REMOVED' for r in comparisons),
                   existing_count=sum(r['status'] == 'EXISTING' for r in comparisons))


def _paginate(request, records, context, size=10):
    paginator = Paginator(records, size)
    page = paginator.get_page(request.GET.get('page', 1))
    params = request.GET.copy()
    params.pop('page', None)
    if context['selected_date']:
        params['date'] = context['selected_date'].isoformat()
    context.update(page_obj=page, paginator=paginator, is_paginated=paginator.num_pages > 1,
                   filter_querystring=params.urlencode())
    return CompanyCollection(page.object_list)


def _filtered(request, records, *, screener=False, ignore_status=False):
    fields = ('q', 'symbol', 'sector', 'status', 'trend', 'min_price', 'max_price', 'min_change',
              'max_change', 'min_volume', 'max_volume', 'date_from', 'date_to')
    filters = {k: (request.GET.get(k) or '').strip() for k in fields}
    filters['status'] = filters['status'].upper()
    filters['trend'] = filters['trend'].lower()
    if ignore_status:
        filters['status'] = ''
    errors, bounds = [], {}
    for key in ('min_price', 'max_price', 'min_change', 'max_change', 'min_volume', 'max_volume'):
        if filters[key]:
            try:
                value = Decimal(filters[key])
                if not value.is_finite() or ('volume' in key and value < 0):
                    raise InvalidOperation
                bounds[key] = value
            except (ValueError, InvalidOperation):
                errors.append(f'{key.replace("_", " ").title()} must be a valid number.')
    if filters['trend'] and filters['trend'].lower() not in ('up', 'down', 'neutral'):
        errors.append('Trend must be Up, Down, or Neutral.')
    if filters['status'] and filters['status'].upper() not in ('NEW', 'REMOVED', 'EXISTING'):
        errors.append('Status must be New, Removed, or Existing.')
    for field in ('price', 'change', 'volume'):
        if 'min_' + field in bounds and 'max_' + field in bounds and bounds['min_' + field] > bounds['max_' + field]:
            errors.append(f'Minimum {field} must not exceed maximum {field}.')
    def matches(row):
        if filters['q'].lower() not in f'{row.symbol} {row.company_name}'.lower():
            return False
        if filters['symbol'] and row.symbol.upper() not in {s.strip().upper() for s in filters['symbol'].split(',')}:
            return False
        if filters['sector']:
            sector = (row.sector or '').lower()
            if screener:
                if filters['sector'].lower() not in sector:
                    return False
            elif sector not in {s.strip().lower() for s in filters['sector'].split(',')}:
                return False
        if filters['status'] and row.market_status != filters['status'].upper():
            return False
        for key, bound in bounds.items():
            name = 'change_percent' if 'change' in key else 'volume' if 'volume' in key else 'price'
            actual = getattr(row, name)
            if actual is None or (key.startswith('min') and actual < bound) or (key.startswith('max') and actual > bound):
                return False
        trend = filters['trend'].lower()
        change = row.change_percent
        return not trend or (change is not None and ((trend == 'up' and change > 0) or (trend == 'down' and change < 0) or (trend == 'neutral' and change == 0)))
    return ([] if errors else [r for r in records if matches(r)]), filters, errors


@module_permission_required('dashboard')
def home(request):
    query, context = _context(request)
    context.update(market_statistics(context['market_rows']))
    context['insights'] = [f"{context['movement_count']} stock records have verified change data; {context['unknown_change_count']} have unavailable changes."] if context['market_available'] else []
    context['dashboard_rows'] = context['market_rows'][:10]
    return render(request, 'index.html', context)


@module_permission_required('daily_market_explorer')
def daily_market_explorer(request):
    query, context = _context(request)
    status = (request.GET.get('status') or request.GET.get('filter') or 'all').lower()
    if status not in ('all', 'top50', 'new', 'removed', 'existing', 'history'):
        status = 'all'
    records = sorted(context['market_rows'], key=lambda r: (-(r.volume or 0), r.symbol))
    volume_records = [r for r in records if r.volume is not None and r.instrument_type == 'cash' and
                      r.field_sources.get('volume', {}).get('unit') == 'security_units']
    context.update(selected_status=status, total_companies=len(records), top50_count=min(50, len(volume_records)), history_rows=[])
    if status == 'history':
        history = []
        for day in query.dates:
            data = query.day(day)
            pdf = next((r.pdf_document for r in data['records'] if r.pdf_document), None)
            stats = market_statistics(data['records'])
            history.append(SimpleNamespace(report_date=day, name=pdf.name if pdf and not data['psx_rows'] else data['source_label'],
                company_count=len(data['records']), total_volume=stats['total_volume'],
                uploaded_at=None, publication_status=data['status']))
        context['history_rows'] = _paginate(request, history, context)
        context['companies'] = []
    else:
        if status == 'top50':
            # Rank each compatible instrument/unit sample separately; do not compare cash to contracts.
            records = volume_records[:50]
        elif status in ('new', 'removed', 'existing'):
            records = [row['record'] for row in context['comparison_results'] if row['status'] == status.upper()]
            for record in records:
                record.status = record.market_status = status.upper()
        records, filters, errors = _filtered(request, records, ignore_status=True)
        context.update(filter_errors=errors, filters=filters)
        context['companies'] = _paginate(request, records, context)
    return render(request, 'pages/daily-market-explorer.html', context)


@module_permission_required('market_analytics')
def market_analysis(request):
    query, context = _context(request)
    start, end = parse_date(request.GET.get('date_from')), parse_date(request.GET.get('date_to'))
    range_requested = bool(request.GET.get('date_from') or request.GET.get('date_to'))
    errors = []
    if start and end and start > end:
        errors.append('Start date must be on or before end date.')
    for key, value in (('date_from', start), ('date_to', end)):
        if request.GET.get(key) and value is None:
            errors.append('Start date is invalid.' if key == 'date_from' else 'End date is invalid.')
    records = context['market_rows']
    if range_requested:
        dates = [d for d in query.dates if (not start or d >= start) and (not end or d <= end)]
        if request.GET.get('date'):
            dates = [d for d in dates if context['selected_date'] and d <= context['selected_date']] if context['market_available'] else []
        elif dates:
            context.update(query.context(dates[0].isoformat()))
            _comparison_context(query, context)
        records_by_symbol = {}
        for day in dates:
            statuses = {r['symbol']: r['status'] for r in query.comparisons(day)}
            for row in query.day(day)['records']:
                row.market_status = row.status = statuses.get(row.symbol, '')
                records_by_symbol.setdefault(row.symbol, row)
        records = list(records_by_symbol.values())
        context['range_dates'] = dates
        context['range_limitations'] = [dict(market_date=d, status=query.day(d)['status'], limitations=query.day(d)['limitations']) for d in dates]
        context['market_partial'] = any(query.day(d)['partial'] for d in dates) or not dates
        if not dates:
            context['market_available'] = False
            context['market_rows'] = []
            context['available_record_count'] = 0
            context['selected_date'] = None if not request.GET.get('date') else context['selected_date']
    if errors:
        context['invalid_date'] = True
    if context['invalid_date'] or errors:
        records = []
        context['market_rows'] = []
        context['market_available'] = False
        context['available_record_count'] = 0
    status = (request.GET.get('status') or '').upper()
    if status == 'REMOVED' and context['market_available'] and not range_requested:
        records = [r['record'] for r in context['comparison_results'] if r['status'] == 'REMOVED']
        for row in records:
            row.market_status = 'REMOVED'
    records, filters, filter_errors = _filtered(request, records)
    context.update(market_statistics(records), filters=filters, filter_errors=errors + filter_errors,
                   new_entry_count=sum(r.market_status == 'NEW' for r in records),
                   active_filters=[dict(label=k.replace('_', ' ').title(), value=v) for k,v in filters.items() if v])
    context['analytics_records'] = _paginate(request, records, context)
    return render(request, 'pages/market-analytics.html', context)


@module_permission_required('market_comparison')
def market_comparison(request):
    query, context = _context(request)
    compared = [r for r in context['comparison_results'] if r['change_percent'] is not None and r['record'].instrument_type in ('cash', None, '')]
    up = [r for r in compared if r['change_percent'] > 0]
    down = [r for r in compared if r['change_percent'] < 0]
    flat = [r for r in compared if r['change_percent'] == 0]
    now = Counter(r.sector for r in context['market_rows'] if r.sector and r.instrument_type in ('cash', None, ''))
    old = Counter(r.sector for r in query.day(context['previous_date'])['records'] if r.sector and r.instrument_type in ('cash', None, ''))
    maximum = max([*now.values(), *old.values(), 1])
    sectors = [dict(label=s, current_count=now[s], previous_count=old[s], height=now[s]/maximum*100,
                    previous_height=old[s]/maximum*100) for s in sorted(now.keys() | old.keys())]
    context.update(total_stocks=len(context['market_rows']), new_entries=[r for r in context['comparison_results'] if r['status']=='NEW'],
        removed_entries=[r for r in context['comparison_results'] if r['status']=='REMOVED'], new_entry_count=context['new_count'],
        top_price_changes=sorted(compared, key=lambda r:r['change_percent'], reverse=True)[:10],
        biggest_gainers=sorted(up, key=lambda r:r['change_percent'], reverse=True)[:3], sector_rows=sectors,
        price_up_count=len(up), price_down_count=len(down), unchanged_count=len(flat),
        price_up_percentage=round(len(up)/len(compared)*100) if compared else 0,
        price_down_percentage=round(len(down)/len(compared)*100) if compared else 0,
        unchanged_percentage=round(len(flat)/len(compared)*100) if compared else 0,
        comparison_partial=bool(context['previous_date'] and query.day(context['previous_date'])['partial']))
    if context['comparison_partial']:
        context['market_partial'] = True
        context['market_complete'] = False
    return render(request, 'pages/market-comparison.html', context)


@module_permission_required('company_analysis')
def company_analysis(request):
    query, context = _context(request)
    search = (request.GET.get('q') or '').strip()
    rows = sorted(context['market_rows'], key=lambda r: (-(r.volume or 0), r.symbol))
    selected = next((r for r in rows if r.symbol.lower() == search.lower()), None) if search else next(iter(rows), None)
    if search and selected is None:
        selected = next((r for r in rows if search.lower() in f'{r.symbol} {r.company_name}'.lower()), None)
    history = query.history(selected.symbol, context['selected_date']) if selected else []
    previous = next((r for r in history if r.market_date == context['previous_date']), None)
    if request.GET.get('download') == 'csv' and selected:
        if not has_module_permission(request.user, 'company_analysis', 'export'):
            raise PermissionDenied('You do not have permission to export company analysis data.')
        response = HttpResponse(content_type='text/csv')
        safe = ''.join(c for c in selected.symbol if c.isalnum() or c in '_-')
        response['Content-Disposition'] = f'attachment; filename="{safe}-analysis.csv"'
        writer = csv.writer(response)
        writer.writerow(['Symbol', 'Company', 'Market Date', 'Price', 'Change Value', 'Change Percent', 'Volume', 'Source', 'Price Basis'])
        for r in history:
            writer.writerow([r.symbol, r.company_name, r.market_date, r.price, r.change_value, r.change_percent, r.volume, r.source_label, r.price_kind])
        return response
    paginator = Paginator(history, 5)
    page = paginator.get_page(request.GET.get('page', 1))
    chart_records = [r for r in reversed(history[:6]) if r.price is not None]
    maximum = max((r.price for r in chart_records), default=Decimal(1)) or Decimal(1)
    company = get_client_company(request.user)
    context.update(company=selected, search_query=search, symbol_options=sorted(r.symbol for r in rows),
        company_detail_rows=[selected] if selected else [],
        previous_record=previous, history_count=len(history), history=list(page.object_list), history_page_obj=page, history_paginator=paginator,
        chart_points=[dict(label=r.market_date.strftime('%d-%b'), height=max(1, int(r.price/maximum*100)), price=r.price) for r in chart_records],
        result_not_found=bool(search and not selected), is_watchlisted=bool(company and selected and WatchlistEntry.objects.filter(company=company, symbol=selected.symbol).exists()))
    return render(request, 'pages/company-analysis.html', context)


@module_permission_required('market_comparison')
def price_history(request):
    query, context = _context(request)
    dates = [d for d in query.dates if context['selected_date'] and d <= context['selected_date']][:5] if context['market_available'] else []
    lookups = [{r.symbol:r for r in query.day(d)['records']} for d in dates]
    rows = []
    search = (request.GET.get('q') or '').lower()
    for record in context['market_rows']:
        if search not in f'{record.symbol} {record.company_name}'.lower():
            continue
        metrics = []
        for lookup in lookups:
            item = lookup.get(record.symbol)
            metrics.append(dict(price=item.price if item else None, change_percent=item.change_percent if item else None,
                volume=item.volume if item else None, sector=item.sector if item else '', source=item.source_label if item else '',
                trend='up' if item and item.change_percent is not None and item.change_percent > 0 else
                      'down' if item and item.change_percent is not None and item.change_percent < 0 else
                      'flat' if item and item.change_percent == 0 else ''))
        rows.append(dict(symbol=record.symbol, metrics=metrics))
    momentum = []
    for record in context['market_rows']:
        samples = [lookup[record.symbol] for lookup in lookups if record.symbol in lookup and lookup[record.symbol].change_percent is not None]
        if record.instrument_type not in ('cash', None, '') or not samples:
            continue
        if len({(r.price_kind, r.price_unit, r.instrument_type) for r in samples}) != 1:
            continue
        score = sum((r.change_percent for r in samples), Decimal(0)) / len(samples)
        momentum.append(dict(symbol=record.symbol, score=score, sample_count=len(samples)))
    maximum = max((abs(r['score']) for r in momentum), default=Decimal(1)) or Decimal(1)
    for row in momentum:
        row.update(height=abs(row['score'])/maximum*100, direction='down' if row['score'] < 0 else 'up' if row['score'] > 0 else 'flat')
    momentum.sort(key=lambda r:r['score'], reverse=True)
    context.update(report_dates=dates, total_symbols=len(rows), total_report_days=len(dates), momentum_scores=momentum,
                   historical_coverage=[dict(market_date=d, status=query.day(d)['status']) for d in dates])
    if any(query.day(d)['partial'] for d in dates):
        context['market_partial'] = True
        context['market_complete'] = False
    context['rows'] = _paginate(request, rows, context)
    return render(request, 'pages/price-history.html', context)


@module_permission_required('search_screener')
def search_screener(request):
    query, context = _context(request)
    rows, filters, errors = _filtered(request, context['market_rows'], screener=True)
    context.update(filters=filters, filter_errors=errors, result_count=len(rows))
    context['records'] = _paginate(request, sorted(rows, key=lambda r:r.symbol), context)
    return render(request, 'pages/search-screener.html', context)
