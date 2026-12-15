from datetime import date, time
from decimal import Decimal
from pathlib import Path
from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from .market_data import backfill_processed_pdfs, canonical_records, prepare_psx_snapshot
from .models import MarketRecord, MarketSnapshot, PDFDocument, ExtractedCompanyRecord

DAY = date(2026, 10, 8)
OFFICIAL_FIXTURE_AVAILABLE = (
    Path(__file__).parent / "fixtures" / "psx_2026-10-08.Z"
).exists()


class MarketDataTests(TestCase):
    def pdf(self, day=DAY, **values):
        pdf = PDFDocument.objects.create(name="original", file="pdfs/untouched.pdf",
            report_date=day, report_time=time(15), is_processed=True)
        row = ExtractedCompanyRecord.objects.create(pdf_document=pdf, symbol="ABC", company_name="PDF company",
            sector="Cement", price=Decimal("10.25"), change_value=Decimal("-0.25"),
            change_percent=Decimal("-2.38"), volume=25, **values)
        return pdf, row

    def psx(self, day=DAY, **values):
        snapshot = MarketSnapshot.objects.create(market_date=day, source="PSX", source_key=f"psx:{day}",
            source_url=f"https://dps.psx.com.pk/download/mkt_summary/{day}.Z", checksum="a" * 64,
            import_status="COMPLETE", publication_status="FULLY_VERIFIED")
        fields = {"company_name": "PSX company", **values}
        return MarketRecord.objects.create(snapshot=snapshot, symbol="ABC", is_validated=True,
            verified_fields=list(fields), eligibility_status="VERIFIED", **fields)

    def test_pdf_only_and_original_unchanged(self):
        pdf, original = self.pdf()
        before = ExtractedCompanyRecord.objects.filter(pk=original.pk).values().get()
        report = backfill_processed_pdfs(dry_run=False)
        self.assertEqual(report.records_migrated, 1)
        selected = canonical_records(DAY)[0]
        self.assertEqual(selected["price"], Decimal("10.25"))
        self.assertIsNone(selected["close_price"])
        self.assertEqual(selected["field_sources"]["price"]["source"], "PDF")
        self.assertEqual(before, ExtractedCompanyRecord.objects.filter(pk=original.pk).values().get())
        pdf.refresh_from_db()
        self.assertEqual(pdf.file.name, "pdfs/untouched.pdf")

    def test_psx_only_no_invented_prices(self):
        self.psx()
        row = canonical_records(DAY)[0]
        self.assertEqual(row["company_name"], "PSX company")
        self.assertIsNone(row["price"])
        self.assertIsNone(row["volume"])

    def test_priority_in_both_import_orders(self):
        for psx_first in (True, False):
            day = date(2026, 10, 8 if psx_first else 9)
            if psx_first:
                self.psx(day, price=Decimal("11.123456"))
            self.pdf(day)
            backfill_processed_pdfs(dry_run=False)
            if not psx_first:
                self.psx(day, price=Decimal("11.123456"))
            rows = canonical_records(day)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["price"], Decimal("11.123456"))
            self.assertEqual(rows[0]["field_sources"]["price"]["source"], "PSX")

    def test_missing_psx_values_fall_back_and_zero_wins(self):
        self.pdf()
        backfill_processed_pdfs(dry_run=False)
        self.psx(price=Decimal("0"), volume=0)
        row = canonical_records(DAY)[0]
        self.assertEqual(row["price"], Decimal("0"))
        self.assertEqual(row["volume"], 0)
        self.assertEqual(row["sector"], "Cement")
        self.assertEqual(row["change_value"], Decimal("-0.25"))
        self.assertEqual(row["field_sources"]["sector"]["source"], "PDF")

    def test_multiple_dates(self):
        self.pdf(DAY)
        other = date(2026, 10, 7)
        self.pdf(other)
        backfill_processed_pdfs(dry_run=False)
        self.psx(DAY, price=Decimal("20"))
        self.assertEqual(canonical_records(other)[0]["price"], Decimal("10.25"))
        self.assertEqual(canonical_records(DAY)[0]["price"], Decimal("20"))

    def test_repeated_backfill_and_dry_run(self):
        self.pdf()
        dry = backfill_processed_pdfs()
        self.assertEqual(dry.records_migrated, 1)
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        self.assertEqual(MarketRecord.objects.count(), 0)
        self.assertEqual(backfill_processed_pdfs(dry_run=False).records_migrated, 1)
        second = backfill_processed_pdfs(dry_run=False)
        self.assertEqual(second.records_migrated, 0)
        self.assertEqual(second.records_skipped, 1)
        self.assertEqual(MarketRecord.objects.count(), 1)

    def test_unprocessed_missing_date_and_invalid_rows_skipped(self):
        pdf, original = self.pdf()
        original.symbol = ""
        original.save()
        unprocessed, _ = self.pdf(date(2026, 10, 7))
        unprocessed.is_processed = False
        unprocessed.save()
        result = backfill_processed_pdfs(dry_run=False)
        self.assertEqual(result.records_migrated, 0)
        self.assertEqual(result.records_skipped, 2)
        self.assertEqual(len(result.reasons), 2)
        self.assertEqual(ExtractedCompanyRecord.objects.count(), 2)

    def test_duplicates_blocked_at_database_level(self):
        record = self.psx()
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketRecord.objects.bulk_create([MarketRecord(snapshot=record.snapshot, symbol="ABC", company_name="copy")])
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketSnapshot.objects.bulk_create([MarketSnapshot(market_date=DAY, source="PSX", source_key="other")])

    def test_validation_and_decimal_precision(self):
        row = self.psx(price=Decimal("12.123456"))
        row.refresh_from_db()
        self.assertEqual(row.price, Decimal("12.123456"))
        for value in (Decimal("-1"), Decimal("1.1234567"), Decimal("NaN"), 1.25):
            row.price = value
            with self.subTest(value=value), self.assertRaises(ValidationError):
                row.save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketRecord.objects.filter(pk=row.pk).update(price=-1)

    def test_failed_and_unvalidated_sources_not_selected(self):
        self.pdf()
        backfill_processed_pdfs(dry_run=False)
        row = self.psx(price=Decimal("20"))
        row.is_validated = False
        row.save()
        self.assertEqual(canonical_records(DAY)[0]["price"], Decimal("10.25"))
        row.is_validated = True
        row.save()
        row.snapshot.import_status = "FAILED"
        row.snapshot.publication_status = "FAILED"
        row.snapshot.save()
        self.assertEqual(canonical_records(DAY)[0]["price"], Decimal("10.25"))

    def test_unverified_psx_field_rejected(self):
        row = self.psx()
        row.price = Decimal("15")
        with self.assertRaises(ValidationError):
            row.save()

    def test_fractional_volume_rejected(self):
        row = self.psx(volume=10)
        for value in (1.5, Decimal("1.5"), True, "1.5", -1):
            row.volume = value
            with self.subTest(value=value), self.assertRaises(ValidationError):
                row.save()

    @skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_psx_replacement_and_partial_input_are_rejected(self):
        import gzip
        from .psx_downloader import decompress
        payload = (Path(__file__).parent / "fixtures" / "psx_2026-10-08.Z").read_bytes()
        _, data = decompress(payload)
        with self.assertRaises(ValidationError):
            prepare_psx_snapshot(gzip.compress(data + b"invalid\n"), DAY)
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        # Build a deliberately filtered test-only payload. The original archive
        # is now rejected under Session 02B validation (four inconsistent rows).
        from .psx_downloader import parse_summary
        import io
        import zipfile
        approved = parse_summary(data, DAY)
        valid_data = ("\n".join("|".join(row["raw_fields"]) for row in approved.records) + "\n").encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("closing11.lis", valid_data)
        # Session 02C also refuses filtered files without date/checksum-specific
        # completeness evidence; removing invalid rows must not imply COMPLETE.
        with self.assertRaises(ValidationError):
            prepare_psx_snapshot(buffer.getvalue(), DAY)
        with self.assertRaises(ValidationError):
            prepare_psx_snapshot(gzip.compress(valid_data), DAY)
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        self.assertEqual(MarketRecord.objects.count(), 0)

    @skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_real_psx_fixture_rejected_before_persistence(self):
        payload = (Path(__file__).parent / "fixtures" / "psx_2026-10-08.Z").read_bytes()
        for _ in range(2):
            with self.assertRaises(ValidationError):
                prepare_psx_snapshot(payload, DAY)
        self.assertEqual(MarketSnapshot.objects.count(), 0)
        self.assertEqual(MarketRecord.objects.count(), 0)

    def test_same_source_pdf_ties_do_not_use_backfill_order(self):
        first, _ = self.pdf()
        second, original = self.pdf()
        original.price = Decimal("30")
        original.save()
        second.report_time = time(16)
        second.save()
        backfill_processed_pdfs(dry_run=False)
        self.assertEqual(canonical_records(DAY)[0]["price"], Decimal("30"))

    def test_provenance_set_null_preserves_existing_delete_behavior(self):
        pdf, original = self.pdf()
        backfill_processed_pdfs(dry_run=False)
        pdf.delete()
        row = MarketRecord.objects.get()
        self.assertIsNone(row.original_pdf_record_id)
        self.assertIsNone(row.snapshot.original_pdf_id)
        self.assertEqual(row.price, Decimal("10.25"))


class AdditiveMigrationTests(TransactionTestCase):
    def test_upgrade_preserves_legacy_rows(self):
        executor = MigrationExecutor(connection)
        before = [("scraper", "0009_comparisonresult_unique_comparison_current_pdf_symbol_and_more")]
        after = [("scraper", "0011_psx_import_publication")]
        executor.migrate(before)
        from .market_queries import MarketQuery
        unmigrated = MarketQuery()
        self.assertFalse(unmigrated.ready)
        self.assertEqual(unmigrated.dates, [])
        apps = executor.loader.project_state(before).apps
        pdf = apps.get_model("scraper", "PDFDocument").objects.create(name="historical", file="pdfs/original.pdf", report_date=DAY, is_processed=True)
        apps.get_model("scraper", "ExtractedCompanyRecord").objects.create(pdf_document=pdf, symbol="ABC", company_name="Historical", price=Decimal("12.34"))
        apps.get_model("scraper", "ComparisonResult").objects.create(current_pdf=pdf, symbol="ABC", company_name="Historical", status="NEW", current_price=Decimal("12.34"))
        apps.get_model("scraper", "GeneratedReport").objects.create(report_type="daily", name="history", date_from=DAY, date_to=DAY, file="reports/original.pdf")
        names = ("PDFDocument", "ExtractedCompanyRecord", "ComparisonResult", "GeneratedReport")
        rows = {name: list(apps.get_model("scraper", name).objects.values()) for name in names}
        executor = MigrationExecutor(connection)
        executor.migrate(after)
        self.assertTrue(MarketQuery().ready)
        apps = executor.loader.project_state(after).apps
        for name in names:
            self.assertEqual(rows[name], list(apps.get_model("scraper", name).objects.values()))
        self.assertEqual(apps.get_model("scraper", "MarketSnapshot").objects.count(), 0)
        self.assertEqual(apps.get_model("scraper", "MarketRecord").objects.count(), 0)
