"""Read-only market presentation contract shared by every market screen.

PSX official Close is the end-of-day display price, not PDF's generic price.
Original common fields and provenance remain available and are never rewritten.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from django.db import connection

from .market_data import canonical_eligibility, canonical_market_dataset
from .models import MarketRecord, MarketSnapshot


def parse_date(raw):
    if not raw:
        return None
    for fmt in ('%Y-%m-%d', '%d-%b-%Y', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except (ValueError, AttributeError):
            pass
    return None


def schema_ready():
    """Do not query an unapplied common schema or attempt to migrate it."""
    tables = connection.introspection.table_names()
    with connection.cursor() as cursor:
        for model in (MarketSnapshot, MarketRecord):
            if model._meta.db_table not in tables:
                return False
            columns = {c.name for c in connection.introspection.get_table_description(cursor, model._meta.db_table)}
            if not {f.column for f in model._meta.local_fields} <= columns:
                return False
    return True


def compatible_prices(current, previous):
    return bool(current and previous and current.price is not None and previous.price is not None and
                current.price_kind == previous.price_kind and current.price_unit == previous.price_unit and
                current.instrument_type == previous.instrument_type)


class MarketQuery:
    """Request-local cache; reads only MarketSnapshot/MarketRecord market values."""
    def __init__(self):
        self.ready = schema_ready()
        self._days = {}
        self.dates = list(MarketRecord.objects.filter(canonical_eligibility(), is_validated=True)
                          .values_list('snapshot__market_date', flat=True).order_by('-snapshot__market_date')
                          .distinct()) if self.ready else []

    def day(self, day):
        if day not in self.dates:
            return dict(records=[], coverage={}, source_label='No published data', status='UNAVAILABLE',
                        partial=True, limitations=[], complete=False, psx_rows=0, pdf_rows=0)
        if day in self._days:
            return self._days[day]
        dataset = canonical_market_dataset(day)
        records = dataset['records']
        source_ids = {p['record_id'] for row in records for p in row['field_sources'].values()}
        originals = {r.pk: r for r in MarketRecord.objects.filter(pk__in=source_ids).select_related('snapshot__original_pdf')
                     .defer('snapshot__source_archive', 'snapshot__coverage')}
        rows = []
        for original in records:
            row = dict(original)
            sources = dict(row['field_sources'])
            # Prefer PSX's verified official close even when generic PDF price is populated.
            close_source = sources.get('close_price', {})
            price_source = sources.get('price', {})
            if close_source.get('source') == 'PSX':
                value, provenance, kind = row['close_price'], close_source, 'official_close'
            elif price_source.get('source') == 'PSX':
                value, provenance, kind = row['price'], price_source, 'reported_price'
            elif row['close_price'] is not None:
                value, provenance, kind = row['close_price'], close_source, 'official_close'
            else:
                value, provenance, kind = row['price'], price_source, 'reported_price'
            row.update(reported_price=row['price'], price=value, display_price=value, price_kind=kind,
                       price_source=provenance, price_unit=provenance.get('unit'),
                       source_label=(provenance or sources.get('company_name', {})).get('source', 'Unavailable'), status='', market_status='',
                       previous_close=None, change_basis=None, pdf_document=None)
            row['field_sources'] = sources
            if 'price' in sources:
                sources['reported_price'] = sources['price']
            if provenance:
                sources['price'] = provenance
            else:
                sources.pop('price', None)
            row['field_sources']['display_price'] = provenance
            if provenance.get('source') == 'PSX':
                row['field_sources'].pop('change_value', None)
                row['field_sources'].pop('change_percent', None)
            source_record = originals.get(provenance.get('record_id'))
            if source_record:
                row['pdf_document'] = source_record.snapshot.original_pdf
            if provenance.get('source') == 'PSX':
                # PDF change fields cannot describe a newer PSX closing price.
                row['change_value'] = row['change_percent'] = None
                parsed = source_record.source_payload.get('parsed_record', {}) if source_record else {}
                if kind == 'official_close' and 'previous_close' in parsed.get('verified_fields', []):
                    try:
                        previous = Decimal(str(parsed.get('previous_close')))
                        if previous.is_finite() and previous >= 0 and value is not None:
                            row['previous_close'] = previous
                            row['field_sources']['previous_close'] = dict(provenance, input_field='previous_close')
                            row['change_value'] = value - previous
                            row['change_percent'] = (value - previous) / previous * 100 if previous else None
                            row['change_basis'] = 'official_close_minus_verified_LDCP'
                            row['field_sources']['change_value'] = dict(provenance, derived=True, input_field='previous_close')
                            if previous:
                                row['field_sources']['change_percent'] = dict(provenance, derived=True, input_field='previous_close')
                    except (InvalidOperation, ValueError):
                        pass
            else:
                row['change_basis'] = 'verified_PDF_reported_change'
            # Expose the actual numeric source for each row; nulls remain null.
            rows.append(SimpleNamespace(**row))
        coverage = dataset['psx_coverage']
        psx_count = sum(r.source_label == 'PSX' and r.price is not None for r in rows)
        pdf_count = sum(r.source_label == 'PDF' and r.price is not None for r in rows)
        has_psx_fields = any(p.get('source') == 'PSX' for r in rows for p in r.field_sources.values())
        has_pdf_fields = any(p.get('source') == 'PDF' for r in rows for p in r.field_sources.values())
        status = dataset['psx_publication_status'] if has_psx_fields else 'HISTORICAL_PDF'
        limitations = list(coverage.get('blockers', []))
        if has_pdf_fields:
            limitations.append('PDF fallback is historical reference data; instrument/volume units may be unverified.')
        complete = bool(dataset['market_wide_statistics_complete'] and not pdf_count)
        result = dict(records=rows, coverage=coverage, status=status, complete=complete,
                      partial=not complete, limitations=limitations, psx_rows=psx_count, pdf_rows=pdf_count,
                      source_label='PSX + PDF fallback' if has_psx_fields and has_pdf_fields else 'PSX' if has_psx_fields else 'PDF historical')
        self._days[day] = result
        return result

    def previous_date(self, day):
        return next((d for d in self.dates if day and d < day), None)

    def comparisons(self, day):
        previous = self.previous_date(day)
        if day not in self.dates or previous is None:
            return []
        now = {r.symbol: r for r in self.day(day)['records']}
        old = {r.symbol: r for r in self.day(previous)['records']}
        result = []
        for symbol in sorted(now.keys() | old.keys()):
            current, prior = now.get(symbol), old.get(symbol)
            record = current or prior
            comparable = compatible_prices(current, prior)
            delta = current.price - prior.price if comparable else None
            result.append(dict(symbol=symbol, company_name=record.company_name, sector=record.sector,
                status='EXISTING' if current and prior else 'NEW' if current else 'REMOVED',
                previous_price=prior.price if prior else None, current_price=current.price if current else None,
                change_value=delta, change_percent=delta / prior.price * 100 if comparable and prior.price else None,
                previous_date=previous, market_date=day, record=record,
                coverage_limited=self.day(day)['partial'] or self.day(previous)['partial']))
        return result

    def history(self, symbol, upto):
        return [r for d in self.dates if upto and d <= upto for r in self.day(d)['records'] if r.symbol == symbol]

    def context(self, raw_date=None):
        requested = parse_date(raw_date)
        invalid = bool(raw_date and requested is None)
        selected = requested if raw_date else (self.dates[0] if self.dates else None)
        available = not invalid and selected in self.dates
        data = self.day(selected) if available else self.day(None)
        previous = self.previous_date(selected) if available else None
        # Compatibility PDF context is a genuine optional reference, never a prerequisite.
        def pdf_for(day):
            return next((r.pdf_document for r in self.day(day)['records'] if r.pdf_document), None) if day else None
        return dict(available_dates=self.dates, selected_date=selected, invalid_date=invalid,
                    unavailable_date=bool(raw_date and not invalid and not available),
                    market_available=available, activation_required=not self.ready,
                    market_rows=data['records'], market_source=data['source_label'],
                    market_status=data['status'], market_coverage=data['coverage'],
                    market_partial=data['partial'], market_limitations=data['limitations'],
                    market_complete=data['complete'], market_psx_count=data['psx_rows'], market_pdf_count=data['pdf_rows'],
                    available_record_count=len(data['records']), previous_date=previous,
                    selected_pdf=pdf_for(selected) if available else None, current_pdf=pdf_for(selected) if available else None,
                    latest_pdf=pdf_for(self.dates[0]) if self.dates else None, previous_pdf=pdf_for(previous))


def market_statistics(records):
    """Price movement sample; volumes grouped by confirmed instrument/unit only."""
    # Derivatives remain available in tables but never enter stock-market ranks/breadth.
    stocks = [r for r in records if r.instrument_type in ('cash', None, '')]
    movements = [r for r in stocks if r.price is not None and r.change_percent is not None]
    up = sorted((r for r in movements if r.change_percent > 0), key=lambda r: r.change_percent, reverse=True)
    down = sorted((r for r in movements if r.change_percent < 0), key=lambda r: r.change_percent)
    flat = [r for r in movements if r.change_percent == 0]
    counts = [('Advancers', len(up)), ('Decliners', len(down)), ('Unchanged', len(flat))]
    breadth = [dict(label=label, count=count, height=round(count / len(movements) * 100) if movements else 0) for label, count in counts]
    groups = {}
    for r in records:
        unit = r.field_sources.get('volume', {}).get('unit')
        if r.volume is not None and unit and r.instrument_type:
            key = (r.instrument_type, unit)
            groups[key] = groups.get(key, 0) + r.volume
    sectors = {}
    for r in movements:
        if r.sector:
            sectors.setdefault(r.sector, []).append(r.change_percent)
    maximum = max((abs(sum(v) / len(v)) for v in sectors.values()), default=Decimal(1)) or Decimal(1)
    sector_rows = [dict(name=k, average=sum(v) / len(v), change_percent=sum(v) / len(v), avg_change=sum(v) / len(v),
                        count=len(v), height=round(abs(sum(v) / len(v)) / maximum * 100),
                        intensity=round(len(v) / max(map(len, sectors.values())) * 100), color='37,99,235', opacity='0.6')
                   for k, v in sectors.items()]
    sector_rows.sort(key=lambda r: r['average'], reverse=True)
    volumes = sorted((r for r in stocks if r.volume is not None and r.field_sources.get('volume', {}).get('unit') == 'security_units'),
                     key=lambda r: r.volume, reverse=True)
    return dict(gainers=up[:3], losers=down[:3], volume_leaders=volumes[:3], top_momentum=volumes[:10],
                biggest_gainer=up[0] if up else None, biggest_loser=down[0] if down else None,
                total_stocks=len(records), breadth=breadth, breadth_bars=breadth, movement_count=len(movements),
                unknown_change_count=len(stocks) - len(movements), excluded_derivative_count=len(records) - len(stocks),
                price_up_count=len(up), price_down_count=len(down), unchanged_count=len(flat),
                price_up_percentage=breadth[0]['height'], price_down_percentage=breadth[1]['height'], unchanged_percentage=breadth[2]['height'],
                total_volume=groups.get(('cash', 'security_units')), volume_groups=[dict(instrument_type=k[0], unit=k[1], total=v) for k,v in groups.items()],
                sector_performance=sector_rows, sector_data=sector_rows, sector_counts=sector_rows)
