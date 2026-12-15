"""Synthetic common-market fixtures; no downloads, imports or PDF backfills."""
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from scraper.market_queries import MarketQuery
from scraper.models import MarketRecord, MarketSnapshot, PDFDocument, ExtractedCompanyRecord, PSXImportAttempt
from scraper.psx_import import PUBLICATION_POLICY
from .market_test_support import create_pdf_market_fixture
from .models import ClientCompany, ModulePermission, WatchlistEntry

D6, D8, D9 = date(2026, 10, 6), date(2026, 10, 8), date(2026, 10, 9)
PAGES = ('home', 'daily-market-explorer', 'market-analytics', 'market-comparison',
         'company-analysis', 'price-history', 'search-screener')


class CanonicalMarketScreenTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username='market-admin', is_staff=True)

    def setUp(self):
        self.client.force_login(self.user)

    def psx(self, day=D9, symbol='ABC', close='12', previous='10', *, state='PARTIALLY_VERIFIED',
            volume=100, instrument='cash', pending=False, verified_close=True):
        full = state == 'FULLY_VERIFIED'
        snapshot, _ = MarketSnapshot.objects.get_or_create(source_key=f'psx:{day}', defaults=dict(
            market_date=day, source='PSX', source_url=f'https://dps.psx.com.pk/download/mkt_summary/{day}.Z',
            checksum='a'*64, preparation_id='b'*64, publication_policy=PUBLICATION_POLICY,
            publication_status=state, import_status='COMPLETE' if full else 'FAILED' if state == 'FAILED' else 'PENDING',
            coverage=dict(source_rows=3, numeric_ready_rows=1, numeric_holds={} if full else {'HELD':'Units unresolved'},
                          quarantined_rows=[] if full else [dict(line=3, reason='Missing trading range')],
                          missing_symbols=[] if full else ['MISSING'], fully_verified=full,
                          blockers=[] if full else ['Held numeric fields; missing source coverage'])))
        prices = dict(close_price=Decimal(close) if close is not None else None,
                      open_price=Decimal('11'), high_price=Decimal('13'), low_price=Decimal('9'))
        verified = ['company_name', 'volume', 'open_price', 'high_price', 'low_price']
        if verified_close and close is not None:
            verified.append('close_price')
        if pending:
            prices = {k:None for k in prices}
            volume = None
            verified = ['company_name']
        parsed = dict(previous_close=previous, verified_fields=['previous_close'] if previous is not None else [],
                      raw_fields=['synthetic test record'])
        return MarketRecord.objects.create(snapshot=snapshot, symbol=symbol, company_name=symbol+' Limited',
            **prices, volume=volume, is_validated=not pending, eligibility_status='PENDING' if pending else 'VERIFIED',
            verified_fields=verified, units={'price':'PKR_per_security_unit' if instrument == 'cash' else 'PKR_per_underlying_security_unit',
                'volume':'security_units' if instrument == 'cash' else 'underlying_security_units'}, instrument_type=instrument,
            source_payload=dict(parsed_record=parsed, policy_version='synthetic-test-only'))

    def pdf(self, day=D6, symbol='ABC', price='7', **kwargs):
        pdf = PDFDocument.objects.create(name=f'Historical {day}', file='pdfs/original-reference.pdf',
                                         report_date=day, is_processed=True)
        record = create_pdf_market_fixture(pdf_document=pdf, symbol=symbol, company_name='Historical '+symbol,
            price=Decimal(price), change_percent=Decimal('1'), volume=50, sector='CEMENT', **kwargs)
        return pdf, record

    def get(self, name, params=None):
        response = self.client.get(reverse(name), params or {})
        self.assertEqual(response.status_code, 200, name)
        return response

    def test_scraper_only_dashboard_needs_no_pdf(self):
        self.psx()
        response = self.get('home')
        self.assertEqual(response.context['selected_date'], D9)
        self.assertTrue(response.context['market_available'])
        self.assertIsNone(response.context['selected_pdf'])
        self.assertEqual(response.context['total_stocks'], 1)
        self.assertEqual(response.context['dashboard_rows'][0].price, Decimal('12'))
        self.assertEqual(PDFDocument.objects.count(), 0)
        self.assertContains(response, 'ABC')

    def test_latest_is_market_date_not_import_order_or_today(self):
        self.psx(D9)
        self.psx(D6)
        MarketSnapshot.objects.filter(market_date=D6).update(imported_at=datetime(2099, 1, 1, tzinfo=timezone.utc))
        self.psx(date(2026,10,12), state='PENDING')
        self.psx(date(2026,10,13), state='FAILED')
        response = self.get('home')
        self.assertEqual(response.context['available_dates'], [D9,D6])
        self.assertEqual(response.context['selected_date'], D9)

    def test_manual_historical_selection_across_all_pages(self):
        self.psx(D8, close='10')
        self.psx(D9, close='12')
        for name in PAGES:
            with self.subTest(page=name):
                response = self.get(name, {'date':D8.isoformat(), 'q':'ABC'})
                self.assertEqual(response.context['selected_date'], D8)
                self.assertEqual(response.context['market_rows'][0].price, Decimal('10'))
                self.assertContains(response, '08-Oct-2026')

    def test_empty_invalid_and_unavailable_dates_never_substitute_prices(self):
        self.psx()
        for name in PAGES:
            for value in ('2026-10-07', 'not-a-date'):
                with self.subTest(page=name, date=value):
                    response = self.get(name, {'date':value})
                    self.assertFalse(response.context['market_available'])
                    self.assertEqual(response.context['market_rows'], [])
                    self.assertEqual(response.context['invalid_date'], value == 'not-a-date')

    def test_empty_database_all_pages_have_safe_empty_state(self):
        for name in PAGES:
            response = self.get(name)
            self.assertEqual(response.context['available_dates'], [])
            self.assertFalse(response.context['market_available'])
            self.assertContains(response, 'No published market data is available')

    def test_comparison_uses_previous_available_published_date(self):
        self.psx(D6, close='8')
        self.psx(D9, close='12')
        self.psx(D8, close='999', state='PENDING')
        response = self.get('market-comparison', {'date':D9.isoformat()})
        self.assertEqual(response.context['previous_date'], D6)
        self.assertEqual(response.context['top_price_changes'][0]['change_percent'], Decimal('50'))
        self.assertEqual(response.context['top_price_changes'][0]['previous_price'], Decimal('8'))

    def test_psx_close_wins_pdf_generic_price_on_every_page(self):
        pdf, original = self.pdf(D9, price='999')
        self.psx(D9, close='12', previous='10')
        before = ExtractedCompanyRecord.objects.values().get(pk=original.pk)
        for name in PAGES:
            response = self.get(name, {'date':D9.isoformat(), 'q':'ABC'})
            row = response.context['market_rows'][0]
            self.assertEqual(row.price, Decimal('12'))
            self.assertEqual(row.reported_price, Decimal('999'))
            self.assertEqual(row.price_kind, 'official_close')
            self.assertEqual(row.price_source['source'], 'PSX')
            self.assertEqual(row.field_sources['price']['source'], 'PSX')
            self.assertEqual(row.field_sources['reported_price']['source'], 'PDF')
            self.assertEqual(row.change_percent, Decimal('20'))
        self.assertEqual(before, ExtractedCompanyRecord.objects.values().get(pk=original.pk))

    def test_pdf_only_historical_dates_accessible_through_common_records(self):
        pdf, original = self.pdf()
        for name in PAGES:
            response = self.get(name)
            self.assertEqual(response.context['selected_date'], D6)
            row = response.context['market_rows'][0]
            self.assertEqual(row.price, Decimal('7'))
            self.assertEqual(row.price_kind, 'reported_price')
            self.assertEqual(row.pdf_document, pdf)
            self.assertTrue(response.context['market_partial'])

    def test_raw_pdf_without_common_copy_does_not_silently_supply_market_prices(self):
        pdf = PDFDocument.objects.create(name='Unmigrated reference', file='pdfs/original.pdf', report_date=D9, is_processed=True)
        ExtractedCompanyRecord.objects.create(pdf_document=pdf, symbol='RAW', company_name='Raw', price=Decimal('99'))
        response = self.get('home')
        self.assertFalse(response.context['market_available'])
        self.assertEqual(MarketRecord.objects.count(), 0)
        self.assertEqual(self.client.get(reverse('extracted-data',args=[pdf.pk])).status_code, 200)

    def test_pending_numeric_rows_and_unknown_changes_are_excluded(self):
        self.psx(symbol='ABC', previous=None)
        held = self.psx(symbol='HELD', pending=True)
        MarketRecord.objects.filter(pk=held.pk).update(is_validated=True, close_price=99999, verified_fields=['close_price','company_name'])
        response = self.get('home')
        self.assertEqual(response.context['total_stocks'], 1)
        self.assertEqual(response.context['unchanged_count'], 0)
        self.assertEqual(response.context['unknown_change_count'], 1)
        self.assertEqual(response.context['gainers'], [])
        self.assertEqual(response.context['losers'], [])
        self.assertNotContains(response, '99999')

    def test_unverified_stored_close_never_becomes_final_price(self):
        record = self.psx()
        MarketRecord.objects.filter(pk=record.pk).update(verified_fields=['company_name','volume'])
        response = self.get('home')
        self.assertIsNone(response.context['market_rows'][0].price)
        self.assertEqual(response.context['movement_count'], 0)

    def test_derived_changes_require_verified_ldcp_and_handle_zero(self):
        record = self.psx(previous='10')
        row = MarketQuery().day(D9)['records'][0]
        self.assertEqual(row.change_value, Decimal('2'))
        self.assertEqual(row.change_percent, Decimal('20'))
        self.assertTrue(row.field_sources['change_percent']['derived'])
        record.source_payload['parsed_record']['previous_close'] = '0'
        record.save()
        row = MarketQuery().day(D9)['records'][0]
        self.assertEqual(row.change_value, Decimal('12'))
        self.assertIsNone(row.change_percent)
        record.source_payload['parsed_record']['verified_fields'] = []
        record.save()
        row = MarketQuery().day(D9)['records'][0]
        self.assertIsNone(row.change_value)

    def test_partial_coverage_and_issues_are_visible(self):
        self.psx()
        response = self.get('home')
        self.assertContains(response, 'Partial-market statistics')
        self.assertContains(response, 'PARTIALLY_VERIFIED')
        self.assertContains(response, 'Units unresolved')
        self.assertContains(response, 'Missing trading range')
        self.assertContains(response, 'MISSING: absent from source archive')
        self.assertFalse(response.context['market_complete'])

    def test_fully_verified_status_is_shown_when_coverage_complete(self):
        self.psx(state='FULLY_VERIFIED')
        response = self.get('home')
        self.assertTrue(response.context['market_complete'])
        self.assertContains(response, 'FULLY_VERIFIED')
        self.assertNotContains(response, '<strong>Partial-market statistics.</strong>')

    def test_ohlc_and_zero_volume_display_without_placeholder_invention(self):
        self.psx(volume=0)
        for name in ('home','daily-market-explorer','company-analysis'):
            response = self.get(name, {'q':'ABC'})
            self.assertContains(response, '<th>Open</th>')
            self.assertContains(response, '<th>High</th>')
            self.assertContains(response, '<th>Low</th>')
            self.assertContains(response, '<th>Close</th>')
            self.assertEqual(response.context['market_rows'][0].volume, 0)

    def test_dashboard_stock_kpis_exclude_futures(self):
        self.psx(volume=100)
        self.psx(symbol='ABC-OCT', instrument='stock_future', close='1000', previous='1', volume=1000000)
        response = self.get('home')
        self.assertEqual(response.context['total_stocks'], 1)
        self.assertEqual(response.context['total_volume'], 100)
        self.assertEqual([row.symbol for row in response.context['market_rows']], ['ABC'])
        self.assertEqual([r.symbol for r in response.context['gainers']], ['ABC'])

    def test_pdf_unknown_volume_units_not_summed(self):
        self.pdf()
        response = self.get('home')
        self.assertIsNone(response.context['total_volume'])
        self.assertContains(response, 'Unavailable')

    def test_price_history_and_company_history_never_look_ahead(self):
        records = [
            self.psx(D6, close='6'),
            self.psx(D8, close='8'),
            self.psx(D9, close='9'),
        ]
        for record in records:
            record.source_payload['parsed_record']['raw_fields'] = [
                '', record.symbol, '0823', record.company_name,
            ]
            record.save(update_fields=['source_payload'])
        self.pdf(D6, price='6')
        self.pdf(D8, price='8')
        response = self.get('price-history', {'date':D8.isoformat()})
        self.assertEqual(response.context['report_dates'], [D8,D6])
        self.assertEqual(response.context['rows'][0]['metrics'][0]['price'], Decimal('8'))
        response = self.get('company-analysis', {'date':D8.isoformat(), 'q':'ABC'})
        self.assertEqual(
            [r.pdf_document.report_date for r in response.context['history']],
            [D8, D6],
        )
        self.assertEqual(response.context['previous_record'].pdf_document.report_date, D6)

    def test_mixed_price_bases_are_not_comparable(self):
        self.pdf(D8, price='10')
        self.psx(D9, close='12')
        response = self.get('market-comparison')
        self.assertEqual(response.context['previous_date'], D8)
        self.assertEqual(response.context['top_price_changes'], [])

    def test_search_filters_and_pagination_preserve_historical_date(self):
        for index in range(12):
            self.psx(D8, symbol=f'S{index:02}', close='12')
        self.psx(D9, close='99')
        response = self.get('search-screener', {'date':D8.isoformat(), 'q':'S', 'min_price':'11', 'page':2})
        self.assertEqual(response.context['result_count'], 12)
        self.assertEqual(len(response.context['records']), 2)
        self.assertIn('date=2026-10-08', response.context['filter_querystring'])
        self.assertIn('min_price=11', response.context['filter_querystring'])
        self.assertContains(response, 'date=2026-10-08')

    def test_nonfinite_numeric_filters_fail_safely(self):
        self.psx()
        for name in ('market-analytics','search-screener'):
            response = self.get(name, {'min_price':'NaN'})
            self.assertTrue(response.context['filter_errors'])
            key = 'result_count' if name == 'search-screener' else 'total_stocks'
            self.assertEqual(response.context[key], 0)

    def test_csv_exports_same_canonical_price_and_dated_provenance(self):
        self.psx()
        self.pdf(D9, price='999')
        response = self.get('company-analysis', {'date':D9.isoformat(), 'q':'ABC', 'download':'csv'})
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertIn('12.000000', response.content.decode())
        self.assertIn('official_close', response.content.decode())
        self.assertNotIn('999', response.content.decode())

    def test_missing_schema_shows_activation_without_auto_migration(self):
        with patch('scraper.market_queries.schema_ready', return_value=False), \
             patch('scraper.market_queries.canonical_market_dataset', side_effect=AssertionError('Must not read missing schema')):
            response = self.get('home')
        self.assertTrue(response.context['activation_required'])
        self.assertContains(response, 'Market database activation is required')
        self.assertEqual(PSXImportAttempt.objects.count(), 0)

    def test_market_get_requests_are_read_only_and_do_not_send_alerts(self):
        self.psx()
        before = list(MarketRecord.objects.values())
        with patch('pdfs.services.send_mail') as mail:
            for name in PAGES:
                self.get(name)
        mail.assert_not_called()
        self.assertEqual(before, list(MarketRecord.objects.values()))
        self.assertEqual(PSXImportAttempt.objects.count(), 0)

    def test_login_and_module_permissions_remain_enforced(self):
        self.client.logout()
        for name in PAGES:
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)
        user = get_user_model().objects.create_user(username='no-market-access')
        company = ClientCompany.objects.create(user=user, company_name='Restricted')
        self.client.force_login(user)
        with patch('pdfs.market_views.MarketQuery') as query:
            for name in PAGES:
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)
            query.assert_not_called()
        ModulePermission.objects.create(company=company, module='dashboard', can_view=True)
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)

    def test_export_permission_not_bypassed_by_common_service(self):
        self.psx()
        user = get_user_model().objects.create_user(username='read-only-market')
        company = ClientCompany.objects.create(user=user, company_name='Read only')
        ModulePermission.objects.create(company=company, module='company_analysis', can_view=True, can_export=False)
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('company-analysis'), {'q':'ABC','download':'csv'}).status_code, 403)

    def test_watchlist_scraper_only_prices_match_dashboard_and_keep_date(self):
        self.psx(D8, close='10')
        self.psx(D9, close='12')
        user = get_user_model().objects.create_user(username='watchlist-market')
        company = ClientCompany.objects.create(user=user, company_name='Watchlist market')
        ModulePermission.objects.create(company=company, module='watchlist', can_view=True)
        ModulePermission.objects.create(company=company, module='watchlist_management', can_view=True, can_create=True)
        self.client.force_login(user)
        response = self.client.post(reverse('watchlist'), {'action':'add','symbol':'ABC','date':D8.isoformat()})
        self.assertEqual(response.status_code, 302)
        self.assertIn('date=2026-10-08', response['Location'])
        response = self.get('watchlist', {'date':D8.isoformat()})
        self.assertEqual(response.context['watchlist_rows'][0]['record'].price, Decimal('10'))
        self.assertEqual(response.context['selected_date'], D8)
        self.assertEqual(WatchlistEntry.objects.filter(company=company).count(), 1)

    def test_comparison_warns_when_only_previous_date_is_partial(self):
        self.psx(D8, close='10')
        self.psx(D9, close='12', state='FULLY_VERIFIED')
        response = self.get('market-comparison')
        self.assertTrue(response.context['comparison_partial'])
        self.assertContains(response, 'Partial-market statistics')

    def test_analytics_empty_and_invalid_ranges_have_no_fallback_rows(self):
        self.psx()
        for params in ({'date_from':'2099-01-01'}, {'date_from':'2026-10-10','date_to':'2026-10-01'}):
            response = self.get('market-analytics', params)
            self.assertEqual(response.context['analytics_records'], [])
            self.assertEqual(response.context['market_rows'], [])
            self.assertFalse(response.context['market_available'])

    def test_range_deduplicates_symbols_and_retains_actual_row_dates(self):
        self.psx(D8, close='10')
        self.psx(D8, symbol='OLD', close='8')
        self.psx(D9, close='12')
        response = self.get('market-analytics', {'date_from':D8.isoformat(), 'date_to':D9.isoformat()})
        rows = {r.symbol:r for r in response.context['analytics_records']}
        self.assertEqual(set(rows), {'ABC','OLD'})
        self.assertEqual(rows['ABC'].price, Decimal('12'))
        self.assertEqual(rows['ABC'].market_date, D9)
        self.assertEqual(rows['OLD'].market_date, D8)
        self.assertContains(response, 'Coverage for each date in the selected range')

    def test_no_trade_ohlc_nulls_stay_unavailable_and_zero_is_real(self):
        record = self.psx(volume=0)
        MarketRecord.objects.filter(pk=record.pk).update(open_price=None, high_price=None, low_price=None)
        response = self.get('home')
        row = response.context['market_rows'][0]
        self.assertIsNone(row.open_price)
        self.assertIsNone(row.high_price)
        self.assertIsNone(row.low_price)
        self.assertEqual(row.close_price, Decimal('12'))
        self.assertEqual(response.context['total_volume'], 0)
        self.assertContains(response, '—')
