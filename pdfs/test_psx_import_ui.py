"""Manual workflow tests: fixture downloads, in-memory DB and temporary media only."""
import gzip
import hashlib
import unittest
from datetime import date
from datetime import timedelta
from html.parser import HTMLParser
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection, DatabaseError
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from scraper.models import MarketSnapshot, MarketRecord, PSXImportAttempt, PDFDocument
from scraper.psx_downloader import PSXError
from scraper.psx_import import import_psx_market_summary
from .psx_import_views import REGULAR_EQUITY_CLASSIFICATION_CODES
from scraper.psx_downloader import source_url
from .models import ClientCompany, ModulePermission, AlertHistory
from .market_test_support import create_pdf_market_fixture
from .psx_import_forms import PSXImportDateForm

DAY = date(2026, 10, 8)
ARCHIVE = Path(__file__).resolve().parents[1] / 'scraper/fixtures/psx_2026-10-08.Z'
OFFICIAL_FIXTURE_AVAILABLE = ARCHIVE.exists()


class SubmittedFormInputs(HTMLParser):
    """Successful input controls after main.js disables the submit buttons."""

    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.current = {}
            self.forms.append(self.current)
        elif tag == 'input' and self.current is not None and attrs.get('name'):
            if 'disabled' in attrs or (attrs.get('type') in ('checkbox', 'radio') and 'checked' not in attrs):
                return
            self.current[attrs['name']] = attrs.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = None


@unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
class ManualPSXImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user('psx-staff', is_staff=True)
        cls.operator = get_user_model().objects.create_user('psx-operator')
        cls.company = ClientCompany.objects.create(user=cls.operator, company_name='Operator')
        ModulePermission.objects.create(company=cls.company, module='pdf_management', can_view=True)
        cls.payload = ARCHIVE.read_bytes()

    def setUp(self):
        cache.clear()
        self.url = reverse('psx-market-import')
        self.client.force_login(self.staff)
        self.downloader = patch('scraper.psx_downloader.download', return_value=self.payload)
        self.download = self.downloader.start()
        self.addCleanup(self.downloader.stop)

    def post(self, data, client=None, **kwargs):
        return (client or self.client).post(self.url, urlencode(data),
            content_type='application/x-www-form-urlencoded', **kwargs)

    def preview(self, day=DAY):
        return self.post({'action': 'preview', 'market_date': str(day)})

    def confirmation(self):
        response = self.preview()
        self.assertEqual(response.status_code, 200)
        return dict(action='confirm', market_date=str(DAY), accept_partial='on',
                    preview_token=response.context['confirmation'].initial['preview_token'])

    def confirm(self):
        return self.post(self.confirmation(), follow=True)

    def assert_no_market_writes(self):
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        self.assertEqual(MarketRecord.objects.count(), 0)
        self.assertEqual(PSXImportAttempt.objects.count(), 0)

    def saved_snapshot(self, day, *, imported_at=None):
        snapshot = MarketSnapshot.objects.create(
            market_date=day, source='PSX', source_key=f'psx:{day}', source_url=source_url(day),
            checksum='a' * 64, preparation_id='b' * 64,
            publication_status='PARTIALLY_VERIFIED', publication_policy='test-policy',
            coverage={'quarantined_rows': [{'line': 1, 'reason': 'Test quarantine'}]},
        )
        MarketRecord.objects.create(snapshot=snapshot, symbol=f'T{day.day:02d}', company_name='Verified Test',
            open_price=Decimal('10'), high_price=Decimal('12'), low_price=Decimal('9'), close_price=Decimal('11'),
            volume=100, is_validated=True, eligibility_status='VERIFIED',
            verified_fields=['company_name', 'open_price', 'high_price', 'low_price', 'close_price', 'volume'],
            units={'price': 'PKR_per_security_unit', 'volume': 'security_units'},
            source_payload={'parsed_record': {'raw_fields': ['', f'T{day.day:02d}', '0823', 'Verified Test']}})
        MarketRecord.objects.create(snapshot=snapshot, symbol=f'H{day.day:02d}', company_name='Held Test',
            is_validated=False, eligibility_status='PENDING', verified_fields=['company_name'],
            source_payload={'parsed_record': {'open_price': '999',
                'raw_fields': ['', f'H{day.day:02d}', '0818', 'Held Test']}})
        if imported_at:
            MarketSnapshot.objects.filter(pk=snapshot.pk).update(imported_at=imported_at)
            snapshot.refresh_from_db()
        return snapshot

    def add_search_record(self, snapshot, symbol, company_name, classification_code, *, sector=''):
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=company_name,
            sector=sector,
            is_validated=True,
            eligibility_status='VERIFIED',
            verified_fields=['company_name'] + (['sector'] if sector else []),
            source_payload={'parsed_record': {'raw_fields': [
                '', symbol, classification_code, company_name,
            ]}},
        )

    def test_default_date_is_karachi_today_and_past_allowed(self):
        with patch('pdfs.psx_import_forms.market_date', return_value=date(2026, 10, 15)):
            response = self.client.get(self.url)
            self.assertContains(response, 'type="date"')
            self.assertContains(response, 'value="2026-10-15"')
            self.assertContains(response, 'max="2026-10-15"')
            self.assertTrue(PSXImportDateForm({'market_date': '2026-10-08'}).is_valid())
        self.download.assert_not_called()

    def test_rendered_preview_submits_action_with_submit_button_disabled(self):
        page = self.client.get(self.url)
        forms = SubmittedFormInputs(page.content.decode()).forms
        data = next(form for form in forms if 'market_date' in form)
        data['market_date'] = '2026-10-08'
        self.assertEqual(data.get('action'), 'preview')
        with CaptureQueriesContext(connection) as queries:
            response = self.post(data)
        self.assertEqual(response.status_code, 200)
        self.download.assert_called_once_with(DAY)
        self.assertNotContains(response, 'Choose Preview Import or Confirm Import.')
        summary = response.context['preview']
        self.assertEqual(summary['market_date'], '2026-10-08')
        self.assertEqual((summary['verified'], summary['held'], summary['quarantined']), (580,444,4))
        self.assertContains(response, '580')
        self.assertContains(response, '444')
        self.assertEqual([q['sql'] for q in queries if q['sql'].lstrip().upper().startswith(
            ('INSERT', 'UPDATE', 'DELETE', 'REPLACE'))], [])
        self.assert_no_market_writes()

    def test_rendered_confirmation_keeps_action_but_requires_explicit_acceptance(self):
        response = self.preview()
        forms = SubmittedFormInputs(response.content.decode()).forms
        data = next(form for form in forms if 'preview_token' in form)
        self.assertEqual(data.get('action'), 'confirm')
        self.assertEqual(data['market_date'], '2026-10-08')
        self.assertNotIn('accept_partial', data)
        self.assertEqual(self.post(data).status_code, 400)
        self.assert_no_market_writes()
        data['accept_partial'] = 'on'
        result = self.post(data, follow=True)
        self.assertTrue(result.context['result']['success'])

    def test_invalid_and_future_dates_never_download(self):
        for value in ('2026-02-30', 'invalid', '', '2099-01-01'):
            with self.subTest(value=value):
                self.assertEqual(self.post({'action':'preview', 'market_date':value}).status_code, 400)
        self.download.assert_not_called()
        self.assert_no_market_writes()

    def test_preview_zero_market_writes_counts_units_and_warnings(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.preview()
        self.assertEqual(response.status_code, 200)
        summary = response.context['preview']
        self.assertEqual([summary[k] for k in ('verified','held','quarantined','missing','eligible')], [580,444,4,2,580])
        self.assertContains(response, 'CJPL, SUHJ')
        self.assertContains(response, 'PKR_per_security_unit')
        self.assertContains(response, 'close_price')
        self.assertContains(response, 'Partial coverage')
        writes = [q['sql'] for q in queries if q['sql'].lstrip().upper().startswith(('UPDATE','INSERT','DELETE'))]
        self.assertEqual(writes, [])
        self.assert_no_market_writes()

    def test_other_date_preview_uses_verified_cash_mapping_and_marks_coverage_partial(self):
        fields = ["09OCT2026", "786", "0813", "786 Invest Ltd",
                  "21.14", "21.15", "20.05", "20.64", "7325", "20.61", "", "", ""]
        self.download.return_value = gzip.compress("|".join(fields).encode("ascii") + b"\n")

        response = self.preview(date(2026, 10, 9))

        self.assertEqual(response.status_code, 200)
        summary = response.context["preview"]
        self.assertTrue(summary["success"])
        self.assertEqual((summary["verified"], summary["held"], summary["quarantined"]), (1, 0, 0))
        self.assertFalse(summary["preview"]["date_reference_verified"])
        self.assertContains(response, "Missing (not assessed)")
        self.assertContains(response, "No date-specific completeness reference")
        self.assertIn("confirmation", response.context)
        self.assert_no_market_writes()

    def test_explicit_confirmation_partial_and_no_alerts(self):
        with patch('pdfs.services.dispatch_market_alerts') as alerts:
            response = self.confirm()
        self.assertEqual(response.status_code, 200)
        summary = response.context['result']
        self.assertTrue(summary['success'])
        self.assertEqual(summary['status'], 'PARTIALLY_VERIFIED')
        self.assertEqual((summary['records_created'], summary['records_updated']), (1024, 0))
        self.assertEqual(summary['checksum'], hashlib.sha256(self.payload).hexdigest())
        self.assertContains(response, 'CJPL, SUHJ')
        self.assertEqual(MarketRecord.objects.filter(eligibility_status='PENDING').count(), 444)
        self.assertEqual(MarketRecord.objects.filter(eligibility_status='VERIFIED').count(), 580)
        snapshot = MarketSnapshot.objects.get()
        self.assertEqual(len(snapshot.coverage['quarantined_rows']), 4)
        self.assertEqual(bytes(snapshot.source_archive), self.payload)
        self.assertFalse(MarketRecord.objects.filter(symbol__in=['CJPL','SUHJ','BOP-NOV']).exists())
        self.assertEqual(PDFDocument.objects.count(), 0)
        self.assertEqual(AlertHistory.objects.count(), 0)
        alerts.assert_not_called()

    def test_acceptance_required(self):
        data = self.confirmation()
        del data['accept_partial']
        self.assertEqual(self.post(data).status_code, 400)
        self.assert_no_market_writes()

    def test_missing_preview_rejected(self):
        response = self.post(dict(action='confirm', market_date=str(DAY), accept_partial='on'))
        self.assertEqual(response.status_code, 400)
        self.assert_no_market_writes()

    def test_source_checksum_change_requires_new_preview(self):
        data = self.confirmation()
        self.download.return_value = self.payload + b'changed'
        response = self.post(data, follow=True)
        self.assertContains(response, 'PREVIEW_CHANGED')
        self.assert_no_market_writes()

    def test_evidence_change_requires_new_preview(self):
        data = self.confirmation()
        from scraper.psx_readiness import assess_readiness
        readiness = assess_readiness(self.payload, DAY, allow_partial=True)
        readiness.preparation_id = 'changed'
        with patch('scraper.psx_import.assess_readiness', return_value=readiness):
            response = self.post(data, follow=True)
        self.assertContains(response, 'PREVIEW_CHANGED')
        self.assert_no_market_writes()

    def test_token_tampering_date_change_expiry_and_eviction(self):
        for mutation in ('token', 'date', 'expired', 'evicted'):
            with self.subTest(mutation=mutation):
                data = self.confirmation()
                if mutation == 'token':
                    data['preview_token'] += 'tampered'
                elif mutation == 'date':
                    data['market_date'] = '2026-10-07'
                elif mutation == 'evicted':
                    cache.clear()
                if mutation == 'expired':
                    with patch('django.core.signing.time.time', return_value=9999999999):
                        response = self.post(data)
                else:
                    response = self.post(data)
                self.assertEqual(response.status_code, 409)
        self.assert_no_market_writes()

    def test_double_submission_and_refresh_do_not_reimport(self):
        data = self.confirmation()
        first = self.post(data)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(self.post(data).status_code, 409)
        self.client.get(first.url)
        self.client.get(first.url)
        self.assertEqual(PSXImportAttempt.objects.count(), 1)
        self.assertEqual(MarketRecord.objects.count(), 1024)

    def test_fresh_preview_repeated_import_is_idempotent(self):
        self.confirm()
        response = self.confirm()
        self.assertEqual(response.context['result']['action'], 'UNCHANGED')
        self.assertEqual(response.context['result']['records_created'], 0)
        self.assertEqual(MarketSnapshot.objects.count(), 1)
        self.assertEqual(MarketRecord.objects.count(), 1024)
        self.assertEqual(PSXImportAttempt.objects.count(), 2)

    def test_unauthenticated_and_no_module_permission(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        stranger = get_user_model().objects.create_user('stranger')
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.preview().status_code, 403)
        self.download.assert_not_called()

    def test_pdf_viewer_can_preview_but_cannot_confirm(self):
        data = self.confirmation()
        self.client.force_login(self.operator)
        response = self.preview()
        self.assertTrue(response.context['preview']['success'])
        self.assertNotIn('confirmation', response.context)
        self.assertEqual(self.post(data).status_code, 403)
        self.assert_no_market_writes()

    def grant_operator(self):
        self.operator.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='scraper', codename__in=['add_marketsnapshot','add_marketrecord']))

    def test_explicit_operator_permissions_allow_import(self):
        self.grant_operator()
        self.client.force_login(self.operator)
        self.assertTrue(self.confirm().context['result']['success'])

    def test_preview_bound_to_user(self):
        data = self.confirmation()
        self.grant_operator()
        self.client.force_login(self.operator)
        self.assertEqual(self.post(data).status_code, 409)
        self.assert_no_market_writes()

    def test_csrf_required_for_preview_and_confirmation(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.staff)
        self.assertEqual(self.post(dict(action='preview', market_date=str(DAY)), client=protected).status_code, 403)
        protected.get(self.url)
        # HttpOnly CSRF cookie is available in the test client, never JS.
        token = protected.cookies['csrftoken'].value
        response = self.post(dict(action='preview', market_date=str(DAY), csrfmiddlewaretoken=token), client=protected)
        self.assertEqual(response.status_code, 200)
        data = dict(action='confirm', market_date=str(DAY), accept_partial='on',
                    preview_token=response.context['confirmation'].initial['preview_token'])
        self.assertEqual(self.post(data, client=protected).status_code, 403)
        data['csrfmiddlewaretoken'] = token
        self.assertEqual(self.post(data, client=protected).status_code, 302)

    def test_unavailable_invalid_and_unreviewed_archives(self):
        self.download.side_effect = PSXError('HTTP 404: market date unavailable')
        response = self.preview()
        self.assertContains(response, 'ARCHIVE_UNAVAILABLE')
        self.assertNotIn('confirmation', response.context)
        self.download.side_effect = None
        self.download.return_value = b'bad archive'
        self.assertNotIn('confirmation', self.preview().context)
        self.download.return_value = self.payload
        self.assertNotIn('confirmation', self.preview(date(2026,10,7)).context)
        self.assert_no_market_writes()

    def test_timeout_on_confirmation_no_market_or_attempt_writes(self):
        data = self.confirmation()
        self.download.side_effect = PSXError('timeout secret infrastructure detail')
        response = self.post(data, follow=True)
        self.assertContains(response, 'ARCHIVE_UNAVAILABLE')
        self.assertNotContains(response, 'secret infrastructure detail')
        self.assert_no_market_writes()

    def test_transaction_failure_reports_zero_insertions(self):
        data = self.confirmation()
        with patch.object(MarketRecord.objects, 'bulk_create', side_effect=DatabaseError('private SQL detail')):
            response = self.post(data, follow=True)
        self.assertContains(response, 'DATABASE_ERROR')
        self.assertNotContains(response, 'private SQL detail')
        self.assertEqual(response.context['result']['records_created'], 0)
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        self.assertEqual(MarketRecord.objects.count(), 0)
        self.assertEqual(PSXImportAttempt.objects.get().outcome, 'FAILED')

    def test_oversized_and_wrong_content_type(self):
        self.assertEqual(self.post({'action':'preview', 'market_date':str(DAY), 'junk':'x'*16384}).status_code, 413)
        self.assertEqual(self.client.post(self.url, {'action':'preview'}).status_code, 400)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.staff)
        self.assertEqual(self.post({'junk':'x'*16384}, client=protected).status_code, 413)
        self.download.assert_not_called()

    def test_get_cannot_confirm_and_pdf_management_link(self):
        self.client.get(self.url, {'action':'confirm', 'market_date':str(DAY)})
        self.download.assert_not_called()
        self.assertContains(self.client.get(self.url), 'PDF Management and historical files')
        self.assert_no_market_writes()

    def test_scraper_only_import_stays_out_of_original_pdf_pages(self):
        self.confirm()
        for name in ('home','daily-market-explorer','market-analytics','market-comparison',
                     'company-analysis','price-history','search-screener','watchlist'):
            with self.subTest(page=name):
                response = self.client.get(reverse(name), {'date':str(DAY),'q':'786','symbol':'786'})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, '786 Invest Ltd')
                self.assertFalse(any('market_rows' in context for context in response.context))

    def test_pdf_history_preserved_and_historical_date_selection(self):
        historical = date(2026,10,6)
        pdf = PDFDocument.objects.create(name='Untouched historical PDF', file='pdfs/original.pdf',
                                         report_date=historical, is_processed=True)
        original = create_pdf_market_fixture(pdf_document=pdf, symbol='786', company_name='Historical',
                                             price=Decimal('10'))
        self.confirm()
        original.refresh_from_db()
        self.assertEqual(original.price, Decimal('10'))
        pdf.refresh_from_db()
        self.assertEqual(pdf.file.name, 'pdfs/original.pdf')
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['selected_pdf'].report_date, historical)
        self.assertEqual(response.context['available_dates'], [historical])
        response = self.client.get(reverse('home'), {'date':str(historical)})
        self.assertEqual(response.context['selected_pdf'].report_date, historical)
        self.assertEqual(response.context['total_stocks'], 1)

    def test_preview_rate_limit(self):
        result = import_psx_market_summary(DAY, payload=self.payload, publish_partial=True)
        with patch('pdfs.psx_import_views.import_psx_market_summary', return_value=result) as importer:
            for _ in range(20):
                self.assertEqual(self.preview().status_code, 200)
            self.assertEqual(self.preview().status_code, 403)
            self.assertEqual(importer.call_count, 20)
        self.assert_no_market_writes()

    def test_expected_checksum_guard_is_sql_free(self):
        with self.assertNumQueries(0):
            result = import_psx_market_summary(DAY, payload=self.payload, commit=True,
                publish_partial=True, expected_checksum='incorrect')
        self.assertEqual(result.reason_codes, ['PREVIEW_CHANGED'])

    def test_scraper_management_empty_history_and_navigation(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url)
        self.assertContains(response, 'PSX Scraper Management')
        self.assertContains(response, 'Scrape Market Data')
        self.assertContains(response, 'data-loading-label="Downloading and validating…"')
        self.assertContains(response, 'No published PSX scraper imports yet')
        self.assertContains(response, 'PSX Scraper')
        writes = [q['sql'] for q in queries if q['sql'].lstrip().upper().startswith(
            ('INSERT', 'UPDATE', 'DELETE', 'REPLACE'))]
        self.assertEqual(writes, [])
        self.assert_no_market_writes()

    def test_history_uses_persisted_timestamp_and_paginates_latest_first(self):
        start = timezone.now()
        first = self.saved_snapshot(date(2026, 9, 1), imported_at=start)
        latest = self.saved_snapshot(date(2026, 10, 8), imported_at=start + timedelta(minutes=1))
        # Pending/staged snapshots are not published history entries.
        staged = MarketSnapshot.objects.create(market_date=date(2026, 10, 9), source='PSX',
            source_key='psx:2026-10-09', source_url=source_url(date(2026, 10, 9)), checksum='c' * 64)
        for offset in range(2, 12):
            self.saved_snapshot(date(2026, 8, offset), imported_at=start - timedelta(minutes=offset))
        response = self.client.get(self.url)
        rows = response.context['history_page'].object_list
        self.assertEqual(rows[0].pk, latest.pk)
        self.assertNotContains(response, '2026-10-09')
        self.assertContains(response, latest.imported_at.strftime('%Y-%m-%d %H:%M:%S'))
        self.assertContains(response, reverse('psx-scraped-data', args=[latest.pk]))
        self.assertEqual(response.context['history_paginator'].count, 12)
        second = self.client.get(self.url, {'history_page': 2})
        self.assertEqual(second.context['history_page'].number, 2)
        twenty = self.client.get(self.url, {'history_page_size': 20})
        self.assertEqual(len(twenty.context['history_page'].object_list), 12)
        self.assertEqual(twenty.context['history_paginator'].per_page, 20)
        self.assertContains(twenty, 'name="history_page" value="1"')
        self.assertEqual(staged.publication_status, 'PENDING')
        self.assertTrue(MarketSnapshot.objects.filter(pk=first.pk).exists())

    def test_read_only_detail_search_pagination_and_verified_field_masking(self):
        snapshot = self.saved_snapshot(DAY)
        for number in range(55):
            MarketRecord.objects.create(snapshot=snapshot, symbol=f'Z{number:03d}', company_name=f'Company {number}',
                is_validated=False, eligibility_status='PENDING', verified_fields=['company_name'],
                source_payload={'parsed_record': {'close_price': '999',
                    'raw_fields': ['', f'Z{number:03d}', '0818', f'Company {number}']}})
        url = reverse('psx-scraped-data', args=[snapshot.pk])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'PSX Scraped Data')
        self.assertContains(response, 'Source checksum')
        self.assertContains(response, 'Verified Test')
        self.assertContains(response, 'Held Test')
        self.assertNotContains(response, '999')
        self.assertContains(response, '&mdash;', html=False)
        self.assertEqual(response.context['page_obj'].paginator.count, 57)
        self.assertEqual(response.context['page_obj'].number, 1)
        self.assertEqual(self.client.get(url, {'page': 2}).context['page_obj'].number, 2)
        searched = self.client.get(url, {'q': 'Verified'})
        self.assertEqual([row.symbol for row in searched.context['record_rows']], [f'T{DAY.day:02d}'])
        self.assertContains(self.client.get(url, {'page': 2}), 'instrument_filter=regular')
        twenty = self.client.get(url, {'page_size': 20})
        fifty = self.client.get(url, {'page_size': 50})
        self.assertEqual(len(twenty.context['page_obj'].object_list), 20)
        self.assertEqual(len(fifty.context['page_obj'].object_list), 50)
        self.assertEqual(twenty.context['paginator'].num_pages, 3)
        self.assertContains(twenty, 'name="page" value="1"')
        writes = [q['sql'] for q in queries if q['sql'].lstrip().upper().startswith(
            ('INSERT', 'UPDATE', 'DELETE', 'REPLACE'))]
        self.assertEqual(writes, [])

    def test_live_search_matches_symbols_companies_and_classification_codes(self):
        snapshot = self.saved_snapshot(DAY)
        self.add_search_record(snapshot, 'AGP', 'Alpha Bank Limited', '0807', sector='Banking')
        self.add_search_record(snapshot, 'AGHA', 'Alpha Holdings', '0818', sector='Pharmaceuticals')
        self.add_search_record(snapshot, 'AGL', 'Alpha Leasing', '0823')
        other_snapshot = self.saved_snapshot(date(2026, 10, 7))
        self.add_search_record(other_snapshot, 'AGX', 'Alpha Bank Other', '0807')
        url = reverse('psx-scraped-data', args=[snapshot.pk])

        one_character = self.client.get(url, {'live': '1', 'q': 'a'})
        partial_symbol = self.client.get(url, {'live': '1', 'q': 'AG'})
        company_name = self.client.get(url, {'live': '1', 'q': 'bank'})
        sector = self.client.get(url, {'live': '1', 'q': 'pharma'})
        classification = self.client.get(url, {'live': '1', 'q': '0807'})
        held = self.client.get(url, {'live': '1', 'q': 'Held'}).json()
        no_match = self.client.get(url, {'live': '1', 'q': 'NoSuchStock'}).json()

        self.assertEqual(one_character.json()['count'], 3)
        self.assertEqual(
            {item['symbol'] for item in partial_symbol.json()['suggestions']},
            {'AGP', 'AGHA', 'AGL'},
        )
        self.assertEqual(company_name.json()['count'], 1)
        self.assertEqual(company_name.json()['suggestions'][0]['symbol'], 'AGP')
        self.assertEqual(sector.json()['count'], 1)
        self.assertEqual(sector.json()['suggestions'][0]['symbol'], 'AGHA')
        self.assertEqual(classification.json()['count'], 1)
        self.assertEqual(classification.json()['suggestions'][0]['classification_code'], '0807')
        self.assertEqual(classification.json()['suggestions'][0]['sector'], 'Banking')
        self.assertNotIn('999', held['html'])
        self.assertIn('&mdash;', held['html'])
        self.assertEqual(no_match['suggestions'], [])
        self.assertEqual(no_match['count'], 0)

    def test_live_search_is_instrument_scoped_bounded_and_paginated(self):
        snapshot = self.saved_snapshot(DAY)
        self.add_search_record(snapshot, 'FUTURE', 'Bank Futures', '40')
        for number in range(9):
            self.add_search_record(snapshot, f'AA{number:02d}', f'Alpha Search {number}', '0807')
        for number in range(51):
            self.add_search_record(snapshot, f'PAG{number:02d}', f'Pagination Company {number}', '0807')
        url = reverse('psx-scraped-data', args=[snapshot.pk])

        regular_future = self.client.get(url, {
            'live': '1', 'q': 'FUTURE', 'instrument_filter': 'regular',
        }).json()
        all_future = self.client.get(url, {
            'live': '1', 'q': 'FUTURE', 'instrument_filter': 'all',
        }).json()
        limited_suggestions = self.client.get(url, {
            'live': '1', 'q': 'AA', 'instrument_filter': 'all',
        }).json()
        paginated = self.client.get(url, {
            'live': '1', 'q': 'Pagination', 'instrument_filter': 'all',
            'page': '2', 'page_size': '50',
        }).json()

        self.assertEqual(
            regular_future['count'],
            0,
            [item['symbol'] for item in regular_future['suggestions']],
        )
        self.assertEqual(all_future['count'], 1)
        self.assertEqual(all_future['suggestions'][0]['symbol'], 'FUTURE')
        self.assertEqual(limited_suggestions['count'], 9)
        self.assertEqual(len(limited_suggestions['suggestions']), 8)
        self.assertEqual(paginated['count'], 51)
        self.assertEqual(paginated['page'], 1)
        self.assertEqual(paginated['num_pages'], 2)
        self.assertIn('page=2', paginated['html'])

    def test_live_search_is_read_only_permission_checked_and_preserves_return_context(self):
        snapshot = self.saved_snapshot(DAY)
        url = reverse('psx-scraped-data', args=[snapshot.pk])
        request_params = {
            'live': '1',
            'q': 'Verified',
            'instrument_filter': 'regular',
            'from': 'market-data-scraper',
            'source': 'psx',
            'q_history': '2026-10',
            'date': '2026-10-08',
            'history_page': '2',
        }
        for number in range(50):
            self.add_search_record(
                snapshot, f'V{number:03d}', f'Verified Search {number}', '0807',
            )
        before_records = MarketRecord.objects.count()
        direct_response = self.client.get(url)
        self.assertContains(direct_response, 'Back to scraper')
        detail_response = self.client.get(url, {
            key: value for key, value in request_params.items() if key != 'live'
        })
        self.assertContains(detail_response, 'Back to Market Data Scraper')
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, request_params)

        self.assertEqual(response.status_code, 200)
        self.assertIn('history_page=2', detail_response.context['back_url'])
        payload = response.json()
        self.assertIn('page=2', payload['html'])
        self.assertIn('from=market-data-scraper', payload['html'])
        self.assertIn('2026-10-08', payload['html'])
        self.assertEqual(MarketRecord.objects.count(), before_records)
        writes = [query['sql'] for query in queries if query['sql'].lstrip().upper().startswith(
            ('INSERT', 'UPDATE', 'DELETE', 'REPLACE'))]
        self.assertEqual(writes, [])

        stranger = get_user_model().objects.create_user('psx-live-search-stranger')
        self.client.force_login(stranger)
        denied = self.client.get(url, {'live': '1', 'q': 'AG'})
        self.assertEqual(denied.status_code, 403)

    def test_live_search_template_supports_dropdown_keyboard_and_stale_request_guard(self):
        snapshot = self.saved_snapshot(DAY)
        response = self.client.get(reverse('psx-scraped-data', args=[snapshot.pk]))

        self.assertContains(response, 'aria-autocomplete="list"')
        self.assertContains(response, 'aria-controls="record-suggestions"')
        self.assertContains(response, 'src="/static/js/psx-scraped-data-search.js"')
        self.assertEqual(response.headers['Content-Security-Policy'].split(';')[1].strip(), "script-src 'self'")
        self.assertNotContains(response, '<button class="sr-only" type="submit">Apply search</button>')
        self.assertContains(response, 'id="clear-record-search"')

    def test_regular_equity_filter_uses_raw_code_and_all_instruments_labels_unknown(self):
        snapshot = self.saved_snapshot(DAY)
        MarketRecord.objects.create(snapshot=snapshot, symbol='FUTURE', company_name='Future Contract',
            is_validated=True, eligibility_status='VERIFIED', verified_fields=['company_name'],
            source_payload={'parsed_record': {'classification_code': '40',
                'raw_fields': ['', 'FUTURE', '40', 'Future Contract']}})
        MarketRecord.objects.create(snapshot=snapshot, symbol='DEBT', company_name='Debt Instrument',
            is_validated=False, eligibility_status='PENDING', verified_fields=['company_name'],
            source_payload={'parsed_record': {'classification_code': '36',
                'raw_fields': ['', 'DEBT', '36', 'Debt Instrument']}})
        MarketRecord.objects.create(snapshot=snapshot, symbol='UNKNOWN', company_name='Unknown Instrument',
            is_validated=False, eligibility_status='PENDING', verified_fields=['company_name'],
            source_payload={'parsed_record': {'classification_code': '0823',
                'raw_fields': ['', 'UNKNOWN', '0999', 'Unknown Instrument']}})

        url = reverse('psx-scraped-data', args=[snapshot.pk])
        regular = self.client.get(url)
        self.assertEqual(regular.context['paginator'].count, 2)
        self.assertEqual({row.symbol for row in regular.context['record_rows']}, {'T08', 'H08'})
        self.assertContains(regular, 'Regular equities')
        self.assertNotContains(regular, 'Future Contract')
        self.assertNotContains(regular, 'Unknown Instrument')
        held = next(row for row in regular.context['record_rows'] if row.symbol == 'H08')
        self.assertEqual(held.classification_code, '0818')
        self.assertEqual(held.verification_status, 'PENDING')

        all_instruments = self.client.get(url, {'instrument_filter': 'all'})
        self.assertEqual(all_instruments.context['paginator'].count, 5)
        self.assertContains(all_instruments, 'All Instruments')
        self.assertContains(all_instruments, 'Futures contract')
        self.assertContains(all_instruments, 'Fixed income / debt')
        self.assertContains(all_instruments, 'Unknown classification')
        self.assertContains(all_instruments, '0999')
        self.assertContains(all_instruments, 'PENDING')
        searched = self.client.get(url, {'instrument_filter': 'all', 'q': 'Unknown'})
        self.assertEqual([row.symbol for row in searched.context['record_rows']], ['UNKNOWN'])

    def test_supported_equity_codes_are_explicit_and_unknown_codes_stay_out(self):
        self.assertIn('0823', REGULAR_EQUITY_CLASSIFICATION_CODES)
        self.assertIn('0818', REGULAR_EQUITY_CLASSIFICATION_CODES)
        self.assertNotIn('40', REGULAR_EQUITY_CLASSIFICATION_CODES)
        self.assertNotIn('41', REGULAR_EQUITY_CLASSIFICATION_CODES)
        self.assertNotIn('36', REGULAR_EQUITY_CLASSIFICATION_CODES)
        self.assertNotIn('0840', REGULAR_EQUITY_CLASSIFICATION_CODES)

    def test_supported_codes_match_captured_psx_equity_references(self):
        import re
        from scripts.verify_psx_mapping import (EVIDENCE, HistoricalTable,
            read_closing_pdf, read_source_rows)

        source = read_source_rows()
        observed_codes = {fields[2] for fields in source.values()
                          if re.fullmatch(r'08\d{2}', fields[2])}
        self.assertEqual(observed_codes, REGULAR_EQUITY_CLASSIFICATION_CODES)

        historical = HistoricalTable()
        historical.feed((EVIDENCE / '2026-10-08_historical.html').read_text(encoding='utf-8'))
        closing_pdf = read_closing_pdf(set(source))
        for symbol, fields in source.items():
            if fields[2] not in REGULAR_EQUITY_CLASSIFICATION_CODES:
                continue
            with self.subTest(symbol=symbol, code=fields[2]):
                row = historical.rows.get(symbol)
                if row is not None:
                    self.assertEqual(row['security_type'], 'equity')
                else:
                    self.assertIn(symbol, closing_pdf)
                    self.assertNotIn('FUTURE', closing_pdf[symbol]['section'])
                    self.assertNotIn('DEBT', closing_pdf[symbol]['section'])

    def test_scraper_history_and_data_detail_keep_existing_permissions(self):
        snapshot = self.saved_snapshot(DAY)
        detail = reverse('psx-scraped-data', args=[snapshot.pk])
        self.client.logout()
        self.assertEqual(self.client.get(detail).status_code, 302)
        stranger = get_user_model().objects.create_user('scraper-detail-stranger')
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(detail).status_code, 200)
