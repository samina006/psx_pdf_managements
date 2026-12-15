"""Commit-path tests run only on Django's isolated test database."""
import gzip
import hashlib
import io
import json
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from .market_data import canonical_market_dataset, canonical_records
from .models import MarketRecord, MarketSnapshot, PSXImportAttempt, PDFDocument, ExtractedCompanyRecord
from .psx_downloader import PSXError, decompress
from .psx_import import import_psx_market_summary
from .test_psx_downloader import ROW

DAY = date(2026, 10, 8)
ARCHIVE = Path(__file__).parent / 'fixtures/psx_2026-10-08.Z'
OFFICIAL_FIXTURE_AVAILABLE = ARCHIVE.exists()


class SyntheticPSXImportTests(TestCase):
    def test_fully_verified_small_historical_fixture_uses_dynamic_counts(self):
        historical = gzip.compress(ROW.replace(b'08OCT2026', b'07OCT2026'))
        profile = dict(
            market_date='2026-10-07',
            archive_sha256=hashlib.sha256(historical).hexdigest(),
            expected_symbols=['786'],
            cash_symbols=['786'],
            numeric_holds={},
            cash_units={
                'price': 'PKR_per_security_unit',
                'volume': 'security_units',
            },
        )
        with patch('scraper.psx_readiness._load_evidence', return_value=profile), \
             patch('scraper.psx_readiness._load_numeric_review', return_value={}):
            result = import_psx_market_summary(
                '2026-10-07',
                payload=historical,
                commit=True,
            )
        self.assertTrue(result.success, result.limitations)
        self.assertEqual((result.parsed, result.verified, result.held), (1, 1, 0))
        self.assertEqual(result.status, 'FULLY_VERIFIED')
        self.assertTrue(
            canonical_market_dataset('2026-10-07')['market_wide_statistics_complete']
        )
        self.assertEqual(canonical_records(DAY), [])


@unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
class PSXImportTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.payload = ARCHIVE.read_bytes()

    def run_import(self, **kwargs):
        return import_psx_market_summary(DAY, payload=self.payload, **kwargs)

    def commit_partial(self):
        result = self.run_import(commit=True, publish_partial=True)
        self.assertTrue(result.success, result.limitations)
        return result

    def pdf_common(self, symbol='786', price='19', close='19'):
        """An existing historical common record; never execute a PDF backfill."""
        pdf = PDFDocument.objects.create(name='historical', file='pdfs/untouched.pdf', report_date=DAY)
        original = ExtractedCompanyRecord.objects.create(pdf_document=pdf, symbol=symbol,
            company_name='Historical', price=Decimal(price))
        snapshot = MarketSnapshot.objects.create(market_date=DAY, source='PDF', source_key=f'pdf:{pdf.pk}',
            original_pdf=pdf, import_status='COMPLETE')
        record = MarketRecord.objects.create(snapshot=snapshot, symbol=symbol, company_name='Historical',
            original_pdf_record=original, price=Decimal(price), close_price=Decimal(close), volume=99,
            is_validated=True, verified_fields=['company_name', 'price', 'close_price', 'volume'])
        return pdf, original, record

    def test_default_dry_run_issues_no_sql(self):
        with self.assertNumQueries(0):
            result = self.run_import()
        self.assertTrue(result.success)
        self.assertTrue(result.dry_run)
        self.assertEqual(result.status, 'PENDING')
        self.assertEqual((result.source_rows, result.parsed, result.verified, result.held,
                          result.quarantined, result.missing, result.eligible), (1028, 1024, 580, 444, 4, 2, 0))
        self.assertEqual(PSXImportAttempt.objects.count(), 0)

    def test_psx_only_partial_commit(self):
        result = self.commit_partial()
        snapshot = MarketSnapshot.objects.get()
        self.assertEqual(snapshot.publication_status, 'PARTIALLY_VERIFIED')
        self.assertEqual(snapshot.import_status, 'PENDING')
        self.assertEqual(bytes(snapshot.source_archive), self.payload)
        self.assertFalse(snapshot.coverage['fully_verified'])
        self.assertTrue(snapshot.coverage['canonical_publication_eligible'])
        self.assertEqual(snapshot.coverage['active_numeric_rows'], 580)
        self.assertEqual(MarketRecord.objects.count(), 1024)
        self.assertEqual(MarketRecord.objects.filter(eligibility_status='VERIFIED').count(), 580)
        self.assertEqual(MarketRecord.objects.filter(eligibility_status='PENDING', is_validated=False).count(), 444)
        self.assertEqual(len(canonical_records(DAY, include_pdf=False)), 580)
        self.assertEqual(PDFDocument.objects.count(), 0)
        self.assertEqual(PSXImportAttempt.objects.get().outcome, 'SUCCEEDED')

    def test_staging_requires_explicit_publication_and_cannot_downgrade(self):
        result = self.run_import(commit=True)
        self.assertTrue(result.success)
        self.assertEqual(result.status, 'PENDING')
        self.assertEqual(canonical_records(DAY), [])
        self.assertEqual(self.commit_partial().action, 'PUBLISHED_EXISTING')
        result = self.run_import(commit=True)
        self.assertEqual(result.status, 'PARTIALLY_VERIFIED')
        self.assertEqual(result.action, 'UNCHANGED')
        self.assertEqual(len(canonical_records(DAY)), 580)

    def test_repeated_import_is_idempotent(self):
        self.commit_partial()
        before = list(MarketRecord.objects.order_by('pk').values())
        result = self.commit_partial()
        self.assertEqual(result.action, 'UNCHANGED')
        self.assertEqual(list(MarketRecord.objects.order_by('pk').values()), before)
        self.assertEqual(MarketSnapshot.objects.count(), 1)
        self.assertEqual(PSXImportAttempt.objects.count(), 2)  # audit events, not market duplicates

    def test_numeric_ready_provenance_and_futures_units(self):
        self.commit_partial()
        cash = MarketRecord.objects.get(symbol='786')
        self.assertEqual(cash.close_price, Decimal('20.64'))
        self.assertIsNone(cash.price)
        self.assertIsNone(cash.change_value)
        self.assertEqual(cash.source_payload['parsed_record']['raw_fields'][4], '21.14')
        future = MarketRecord.objects.get(symbol='AGHA-OCT')
        self.assertEqual(future.volume, 7000)
        self.assertEqual(future.source_payload['verified_contracts'], 14)
        self.assertEqual(future.instrument_type, 'stock_future')
        self.assertEqual(future.units['volume'], 'underlying_security_units')
        row = next(r for r in canonical_records(DAY) if r['symbol'] == '786')
        provenance = row['field_sources']['close_price']
        self.assertEqual(provenance['source'], 'PSX')
        self.assertEqual(provenance['unit'], 'PKR_per_security_unit')
        self.assertEqual(provenance['checksum'], hashlib.sha256(self.payload).hexdigest())

    def test_held_quarantined_and_missing_never_enter_active_psx_data(self):
        self.commit_partial()
        held = MarketRecord.objects.get(symbol='GIL')
        self.assertEqual(held.eligibility_status, 'PENDING')
        self.assertFalse(held.is_validated)
        for name in ('price', 'close_price', 'volume', 'open_price', 'high_price', 'low_price'):
            self.assertIsNone(getattr(held, name))
            self.assertNotIn(name, held.verified_fields)
        self.assertEqual(held.source_payload['parsed_record']['close_price'], '2649.3')
        self.assertFalse(MarketRecord.objects.filter(symbol__in=['BOP-NOV', 'DCL-NOV', 'ILP-NOVB', 'KEL-NOV', 'CJPL', 'SUHJ']).exists())
        coverage = MarketSnapshot.objects.get().coverage
        self.assertEqual(coverage['missing_symbols'], ['CJPL', 'SUHJ'])
        self.assertEqual(len(coverage['quarantined_rows']), 4)
        self.assertIn('missing trading range', coverage['quarantined_rows'][0]['reason'])
        self.assertNotIn('GIL', {r['symbol'] for r in canonical_records(DAY)})

    def test_partial_dataset_envelope_cannot_claim_complete_statistics(self):
        self.commit_partial()
        result = canonical_market_dataset(DAY, include_pdf=False, instrument_type='cash')
        self.assertEqual(len(result['records']), 493)
        self.assertFalse(result['market_wide_statistics_complete'])
        self.assertEqual(result['psx_publication_status'], 'PARTIALLY_VERIFIED')
        self.assertEqual(result['psx_coverage']['numeric_ready_rows'], 580)
        self.assertEqual(len(canonical_records(DAY, instrument_type='stock_future')), 87)

    def test_pdf_only_history_untouched(self):
        pdf, original, record = self.pdf_common()
        before = ExtractedCompanyRecord.objects.values().get(pk=original.pk)
        self.assertEqual(canonical_records(DAY)[0]['price'], Decimal('19'))
        self.assertEqual(canonical_records(DAY, include_pdf=False), [])
        self.run_import()  # dry-run must not alter historical rows
        self.assertEqual(before, ExtractedCompanyRecord.objects.values().get(pk=original.pk))
        pdf.refresh_from_db()
        self.assertEqual(pdf.file.name, 'pdfs/untouched.pdf')

    def test_pdf_then_psx_priority_and_optional_fallback(self):
        self.pdf_common()
        self.commit_partial()
        self.assert_priority()

    def test_psx_then_pdf_priority_and_optional_fallback(self):
        self.commit_partial()
        self.pdf_common()
        self.assert_priority()

    def assert_priority(self):
        row = next(r for r in canonical_records(DAY) if r['symbol'] == '786')
        self.assertEqual(row['close_price'], Decimal('20.64'))
        self.assertEqual(row['price'], Decimal('19'))  # missing PSX generic price does not erase historical value
        self.assertEqual(row['field_sources']['price']['source'], 'PDF')
        self.assertEqual(row['field_sources']['close_price']['source'], 'PSX')
        row = next(r for r in canonical_records(DAY, include_pdf=False) if r['symbol'] == '786')
        self.assertIsNone(row['price'])

    def test_legacy_pdf_does_not_fill_futures_with_unknown_units(self):
        self.pdf_common(symbol='AGHA-OCT')
        self.commit_partial()
        row = next(r for r in canonical_records(DAY) if r['symbol'] == 'AGHA-OCT')
        self.assertIsNone(row['price'])
        self.assertEqual(row['close_price'], Decimal('6.68'))

    def test_duplicate_database_constraints(self):
        self.commit_partial()
        snapshot = MarketSnapshot.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketRecord.objects.bulk_create([MarketRecord(snapshot=snapshot, symbol='786', company_name='Duplicate')])
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketSnapshot.objects.bulk_create([MarketSnapshot(market_date=DAY, source='PSX', source_key='duplicate')])

    def test_transaction_rollback_after_record_insert_and_retry(self):
        original_save = MarketSnapshot.save
        def fail_finalization(snapshot, *args, **kwargs):
            if snapshot.publication_status == 'PARTIALLY_VERIFIED':
                raise IntegrityError('injected finalization failure')
            return original_save(snapshot, *args, **kwargs)
        with patch.object(MarketSnapshot, 'save', fail_finalization):
            result = self.run_import(commit=True, publish_partial=True)
        self.assertFalse(result.success)
        self.assertEqual(result.status, 'FAILED')
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        self.assertEqual(MarketRecord.objects.count(), 0)
        self.assertEqual(PSXImportAttempt.objects.get().outcome, 'FAILED')
        self.assertEqual(bytes(PSXImportAttempt.objects.get().source_archive), self.payload)
        self.commit_partial()
        self.assertEqual(MarketRecord.objects.count(), 1024)

    def test_changed_source_retained_but_never_replaces_verified_data(self):
        self.commit_partial()
        _, data = decompress(self.payload)
        corrected = gzip.compress(data.replace(b'|21.14|', b'|21.13|', 1))
        before = list(MarketRecord.objects.order_by('pk').values())
        result = import_psx_market_summary(DAY, payload=corrected, commit=True, publish_partial=True)
        self.assertFalse(result.success)
        self.assertIn('CHECKSUM_CHANGED', result.reason_codes)
        self.assertEqual(list(MarketRecord.objects.order_by('pk').values()), before)
        self.assertEqual(bytes(MarketSnapshot.objects.get().source_archive), self.payload)
        attempt = PSXImportAttempt.objects.latest('pk')
        self.assertEqual(bytes(attempt.source_archive), corrected)
        self.assertEqual(attempt.outcome, 'FAILED')

    def test_even_reviewed_checksum_change_requires_correction_workflow(self):
        self.commit_partial()
        from .psx_readiness import assess_readiness
        corrected = gzip.compress(decompress(self.payload)[1])
        fake_review = assess_readiness(self.payload, DAY, allow_partial=True)
        fake_review.checksum = hashlib.sha256(corrected).hexdigest()
        with patch('scraper.psx_import.assess_readiness', return_value=fake_review):
            result = import_psx_market_summary(DAY, payload=corrected, commit=True)
        self.assertIn('CHECKSUM_CHANGED', result.reason_codes)
        self.assertEqual(bytes(MarketSnapshot.objects.get().source_archive), self.payload)

    def test_existing_values_cannot_be_silently_repaired_or_downgraded(self):
        self.commit_partial()
        MarketRecord.objects.filter(symbol='786').update(close_price=Decimal('21'))
        result = self.run_import(commit=True, publish_partial=True)
        self.assertFalse(result.success)
        self.assertIn('EXISTING_RECORDS_DIFFER', result.reason_codes)
        self.assertEqual(MarketRecord.objects.get(symbol='786').close_price, Decimal('21'))

    def test_interrupted_attempt_has_no_market_effect_and_retry_succeeds(self):
        PSXImportAttempt.objects.create(market_date=DAY, source_url='https://dps.psx.com.pk/',
            checksum=hashlib.sha256(self.payload).hexdigest(), source_archive=self.payload)
        self.assertEqual(canonical_records(DAY), [])
        self.commit_partial()
        self.assertEqual(PSXImportAttempt.objects.filter(outcome='RUNNING').count(), 1)
        self.assertEqual(MarketRecord.objects.count(), 1024)

    def test_duplicate_source_payload_blocks_all_publication(self):
        _, data = decompress(self.payload)
        duplicate = gzip.compress(data + data.splitlines()[0] + b'\n')
        result = import_psx_market_summary(DAY, payload=duplicate, commit=True, publish_partial=True)
        self.assertFalse(result.success)
        self.assertIn('UNSUPPORTED_OR_INVALID_SOURCE', result.reason_codes)
        self.assertFalse(MarketSnapshot.objects.exists())
        self.assertEqual(PSXImportAttempt.objects.get().outcome, 'FAILED')

    def test_unreviewed_historical_date_is_not_assumed_supported(self):
        result = import_psx_market_summary('2026-10-07', payload=self.payload, commit=True, publish_partial=True)
        self.assertFalse(result.success)
        self.assertEqual(result.status, 'FAILED')
        self.assertEqual(MarketRecord.objects.count(), 0)

    def test_missing_archive_dry_run_and_commit_failure_audit(self):
        with patch('scraper.psx_import.psx_downloader.download', side_effect=PSXError('HTTP 404: market date unavailable')):
            with self.assertNumQueries(0):
                result = import_psx_market_summary(DAY)
            self.assertFalse(result.success)
            result = import_psx_market_summary(DAY, commit=True)
        self.assertIn('ARCHIVE_UNAVAILABLE', result.reason_codes)
        self.assertEqual(PSXImportAttempt.objects.get().outcome, 'FAILED')
        self.assertFalse(MarketSnapshot.objects.exists())

    def test_downloader_called_for_selected_date(self):
        with patch('scraper.psx_import.psx_downloader.download', return_value=self.payload) as download:
            result = import_psx_market_summary(DAY)
        download.assert_called_once_with(DAY)
        self.assertTrue(result.success)

    def test_command_dry_run_and_explicit_commit(self):
        output = io.StringIO()
        call_command('import_psx_market_summary', date='2026-10-08', fixture=ARCHIVE, stdout=output)
        self.assertTrue(json.loads(output.getvalue())['dry_run'])
        self.assertFalse(MarketRecord.objects.exists())
        output = io.StringIO()
        call_command('import_psx_market_summary', date='2026-10-08', fixture=ARCHIVE,
                     commit=True, publish_partial=True, stdout=output)
        self.assertEqual(json.loads(output.getvalue())['status'], 'PARTIALLY_VERIFIED')
        self.assertEqual(MarketRecord.objects.count(), 1024)

    def test_command_reports_missing_archive_clearly(self):
        with patch('scraper.psx_import.psx_downloader.download', side_effect=PSXError('HTTP 404: market date unavailable')):
            with self.assertRaisesMessage(CommandError, 'ARCHIVE_UNAVAILABLE'):
                call_command('import_psx_market_summary', date='2026-10-08', stdout=io.StringIO())

    def test_fully_verified_small_historical_fixture_uses_dynamic_counts(self):
        # Test-only evidence provider: exercises the real parser/readiness path,
        # never registers synthetic evidence for a production date or payload.
        historical = gzip.compress(ROW.replace(b'08OCT2026', b'07OCT2026'))
        profile = dict(market_date='2026-10-07', archive_sha256=hashlib.sha256(historical).hexdigest(),
            expected_symbols=['786'], cash_symbols=['786'], numeric_holds={},
            cash_units={'price': 'PKR_per_security_unit', 'volume': 'security_units'})
        with patch('scraper.psx_readiness._load_evidence', return_value=profile), \
             patch('scraper.psx_readiness._load_numeric_review', return_value={}):
            result = import_psx_market_summary('2026-10-07', payload=historical, commit=True)
        self.assertTrue(result.success, result.limitations)
        self.assertEqual((result.parsed, result.verified, result.held), (1, 1, 0))
        self.assertEqual(result.status, 'FULLY_VERIFIED')
        self.assertTrue(canonical_market_dataset('2026-10-07')['market_wide_statistics_complete'])
        self.assertEqual(canonical_records(DAY), [])

    def test_no_record_save_signals_or_alerts_on_commit(self):
        from django.db.models.signals import post_save
        events = []
        def record_saved(**kwargs):
            events.append(kwargs)
        post_save.connect(record_saved, sender=MarketRecord)
        try:
            self.commit_partial()
        finally:
            post_save.disconnect(record_saved, sender=MarketRecord)
        self.assertEqual(events, [])

    def test_pending_and_failed_snapshots_cannot_win_by_record_flags_alone(self):
        self.run_import(commit=True)
        self.assertTrue(MarketRecord.objects.filter(eligibility_status='VERIFIED').exists())
        self.assertEqual(canonical_records(DAY), [])
        self.commit_partial()
        MarketSnapshot.objects.update(import_status='FAILED', publication_status='FAILED')
        self.assertEqual(canonical_records(DAY), [])
        self.assertFalse(canonical_market_dataset(DAY)['market_wide_statistics_complete'])

    def test_pending_record_with_forged_validation_flag_is_still_excluded(self):
        self.commit_partial()
        MarketRecord.objects.filter(symbol='GIL').update(is_validated=True, close_price=Decimal('2649.3'),
                                                      verified_fields=['company_name', 'close_price'])
        self.assertNotIn('GIL', {row['symbol'] for row in canonical_records(DAY)})

    def test_partial_policy_stamp_is_required_and_units_filter_is_explicit(self):
        self.commit_partial()
        MarketSnapshot.objects.update(publication_policy='unreviewed-policy')
        self.assertEqual(canonical_records(DAY), [])

    def test_dry_run_and_commit_flags_are_mutually_exclusive(self):
        from .management.commands.import_psx_market_summary import Command
        parser = Command().create_parser('manage.py', 'import_psx_market_summary')
        with self.assertRaises((CommandError, SystemExit)):
            parser.parse_args(['--date', '2026-10-08', '--dry-run', '--commit'])
