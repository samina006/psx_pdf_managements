"""Readiness tests without test databases, migrations, imports or PDF backfills."""
import gzip
import hashlib
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from .psx_downloader import decompress
from .psx_readiness import assess_readiness, PROFILE

ARCHIVE = Path(__file__).parent / "fixtures" / "psx_2026-10-08.Z"
OFFICIAL_FIXTURE_AVAILABLE = ARCHIVE.exists()


class ReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if OFFICIAL_FIXTURE_AVAILABLE:
            cls.payload = ARCHIVE.read_bytes()
            cls.partial = assess_readiness(cls.payload, "2026-10-08", allow_partial=True)

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_strict_default_and_partial_staging(self):
        strict = assess_readiness(self.payload, "2026-10-08")
        self.assertFalse(strict.staging_eligible)
        self.assertTrue(self.partial.staging_eligible)
        self.assertEqual(self.partial.status, "PARTIAL_VALIDATED")
        self.assertFalse(self.partial.fully_verified)
        self.assertFalse(self.partial.canonical_publication_eligible)
        self.assertEqual(self.partial.recommended_snapshot_status, "PENDING")

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_counts_and_independent_valid_records(self):
        r = self.partial
        self.assertEqual((r.source_rows, r.valid_rows, len(r.prepared_records)), (1028, 1024, 1024))
        self.assertEqual(r.numeric_ready_rows, 580)
        self.assertEqual(len(r.numeric_holds), 444)
        self.assertEqual(len(r.quarantined_rows), 4)
        self.assertEqual(len({row["symbol"] for row in r.prepared_records}), 1024)

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_quarantines_preserve_exact_raw_zero_values(self):
        self.assertEqual({row["raw_fields"][1] for row in self.partial.quarantined_rows},
                         {"BOP-NOV", "DCL-NOV", "ILP-NOVB", "KEL-NOV"})
        for row in self.partial.quarantined_rows:
            self.assertEqual(row["raw_fields"][4:7], ["0.0", "0", "0"])
            self.assertEqual(row["reason"], "Positive volume with all-zero Open/High/Low; missing trading range")

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_missing_symbols_are_not_fabricated(self):
        self.assertEqual(self.partial.missing_symbols, ["CJPL", "SUHJ"])
        self.assertFalse({"CJPL", "SUHJ"} & {r["symbol"] for r in self.partial.prepared_records})

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_cash_units_and_decimal_precision(self):
        row = next(r for r in self.partial.prepared_records if r["symbol"] == "786")
        self.assertEqual(row["close_price"], Decimal("20.64"))
        self.assertEqual(row["volume"], 7325)
        self.assertEqual(row["units"], {"price": "PKR_per_security_unit", "volume": "security_units"})
        self.assertIsNone(row["price"])
        self.assertIsNone(row["change_value"])
        self.assertIsNone(row["sector"])
        from .psx_readiness import _model_compatible
        parsed = dict(row["source_payload"]["parsed_record"])
        for value in (Decimal("1.0000001"), Decimal("1000000000000")):
            parsed["close_price"] = value
            self.assertIn("precision or range", _model_compatible(parsed))
        parsed["close_price"] = Decimal("20.64")
        parsed["volume"] = 9223372036854775808
        self.assertIn("big-integer", _model_compatible(parsed))

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_unit_unverified_fields_cannot_win_canonical_priority(self):
        row = next(r for r in self.partial.prepared_records if r["symbol"] == "AGP-CDEC")
        self.assertEqual(row["verified_fields"], ["company_name"])
        self.assertIsNone(row["close_price"])
        self.assertIsNone(row["volume"])
        self.assertEqual(row["source_payload"]["parsed_record"]["close_price"], Decimal("161.65"))
        self.assertEqual(row["source_payload"]["parsed_record"]["raw_fields"][4:7], ["0.0", "0", "0"])

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_zero_volume_changed_cash_close_is_held(self):
        row = next(r for r in self.partial.prepared_records if r["symbol"] == "GIL")
        self.assertIsNone(row["close_price"])
        self.assertIsNone(row["volume"])
        self.assertEqual(row["source_payload"]["parsed_record"]["close_price"], Decimal("2649.3"))
        self.assertIn("ZERO_VOLUME_CHANGED_CLOSE", self.partial.numeric_holds["GIL"])

    def test_other_dates_reuse_only_evidence_backed_cash_mapping(self):
        fields = ["09OCT2026", "786", "0813", "786 Invest Ltd",
                  "21.14", "21.15", "20.05", "20.64", "7325", "20.61", "", "", ""]
        payload = gzip.compress("|".join(fields).encode("ascii") + b"\n")
        profile = dict(
            market_date="2026-10-08",
            archive_sha256=hashlib.sha256(payload).hexdigest(),
            expected_symbols=["786"],
            cash_symbols=["786"],
            numeric_holds={},
            cash_units={
                "price": "PKR_per_security_unit",
                "volume": "security_units",
            },
        )
        with patch("scraper.psx_readiness._load_evidence", return_value=profile), \
             patch("scraper.psx_readiness._load_numeric_review", return_value={}):
            result = assess_readiness(payload, "2026-10-09", allow_partial=True)

        self.assertTrue(result.staging_eligible)
        self.assertFalse(result.fully_verified)
        self.assertFalse(result.date_reference_verified)
        self.assertEqual(result.numeric_ready_rows, 1)
        self.assertEqual(result.missing_symbols, [])
        self.assertIn("No date-specific completeness reference", result.blockers[0])
        row = result.prepared_records[0]
        self.assertEqual(row["verified_fields"],
                         ["company_name", "open_price", "high_price", "low_price", "close_price", "volume"])
        self.assertEqual(row["units"], {"price": "PKR_per_security_unit", "volume": "security_units"})
        self.assertEqual(row["source_payload"]["parsed_record"]["raw_fields"], fields)

    def test_unknown_symbols_and_security_categories_remain_held(self):
        fields = ["09OCT2026", "NEWLIST", "0813", "New Listing",
                  "21.14", "21.15", "20.05", "20.64", "7325", "20.61", "", "", ""]
        payload = gzip.compress("|".join(fields).encode("ascii") + b"\n")
        profile = dict(
            market_date="2026-10-09",
            archive_sha256=hashlib.sha256(payload).hexdigest(),
            expected_symbols=["786"],
            cash_symbols=["786"],
            numeric_holds={},
            cash_units={
                "price": "PKR_per_security_unit",
                "volume": "security_units",
            },
        )
        with patch("scraper.psx_readiness._load_evidence", return_value=profile), \
             patch("scraper.psx_readiness._load_numeric_review", return_value={}):
            result = assess_readiness(payload, "2026-10-09", allow_partial=True)

        self.assertTrue(result.staging_eligible)
        self.assertEqual(result.numeric_ready_rows, 0)
        self.assertIn("NEWLIST", result.numeric_holds)
        row = result.prepared_records[0]
        self.assertEqual(row["verified_fields"], ["company_name"])
        self.assertIsNone(row["close_price"])
        self.assertEqual(row["source_payload"]["parsed_record"]["raw_fields"], fields)

        known_symbol_wrong_category = fields.copy()
        known_symbol_wrong_category[1:3] = ["786", "40"]
        mismatched = gzip.compress("|".join(known_symbol_wrong_category).encode("ascii") + b"\n")
        profile["archive_sha256"] = hashlib.sha256(mismatched).hexdigest()
        with patch("scraper.psx_readiness._load_evidence", return_value=profile), \
             patch("scraper.psx_readiness._load_numeric_review", return_value={}):
            held = assess_readiness(mismatched, "2026-10-09", allow_partial=True)
        self.assertEqual(held.numeric_ready_rows, 0)
        self.assertIn("786", held.numeric_holds)

    def test_changed_zero_volume_close_is_held_without_date_specific_rule(self):
        fields = ["09OCT2026", "GIL", "0801", "Ghani Global Holdings",
                  "0", "0", "0", "2649.3", "0", "2408.45", "", "", ""]
        payload = gzip.compress("|".join(fields).encode("ascii") + b"\n")
        profile = dict(
            market_date="2026-10-09",
            archive_sha256=hashlib.sha256(payload).hexdigest(),
            expected_symbols=["GIL"],
            cash_symbols=["GIL"],
            numeric_holds={},
            cash_units={
                "price": "PKR_per_security_unit",
                "volume": "security_units",
            },
        )
        with patch("scraper.psx_readiness._load_evidence", return_value=profile), \
             patch("scraper.psx_readiness._load_numeric_review", return_value={}):
            result = assess_readiness(payload, "2026-10-09", allow_partial=True)

        self.assertTrue(result.staging_eligible)
        self.assertEqual(result.numeric_ready_rows, 0)
        self.assertIn("ZERO_VOLUME_CHANGED_CLOSE", result.numeric_holds["GIL"])
        self.assertIsNone(result.prepared_records[0]["close_price"])
        self.assertEqual(result.quarantined_rows, [])

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_duplicate_and_modified_payload_block_partial_preparation(self):
        _, data = decompress(self.payload)
        modified = gzip.compress(data + data.splitlines()[0] + b"\n")
        result = assess_readiness(modified, "2026-10-08", allow_partial=True)
        self.assertFalse(result.staging_eligible)
        self.assertIn("786", result.duplicate_symbols)
        self.assertNotIn("786", {row["symbol"] for row in result.prepared_records})
        filtered = gzip.compress(b"\n".join(row for row in data.splitlines() if b"|BOP-NOV|" not in row))
        self.assertFalse(assess_readiness(filtered, "2026-10-08", allow_partial=True).staging_eligible)

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_repeated_preparation_is_deterministic_and_preserves_payload(self):
        repeated = assess_readiness(self.payload, "2026-10-08", allow_partial=True)
        self.assertEqual(repeated, self.partial)
        self.assertEqual(self.payload, ARCHIVE.read_bytes())
        self.assertNotEqual(repeated.preparation_id, assess_readiness(self.payload, "2026-10-08").preparation_id)

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_evidence_missing_or_tampered_is_closed(self):
        with patch.object(Path, "read_bytes", side_effect=FileNotFoundError("evidence absent")):
            result = assess_readiness(self.payload, "2026-10-08", allow_partial=True)
        self.assertFalse(result.staging_eligible)
        original = Path.read_bytes
        with patch.object(Path, "read_bytes", lambda path: b"{}" if path == PROFILE else original(path)):
            result = assess_readiness(self.payload, "2026-10-08", allow_partial=True)
        self.assertFalse(result.staging_eligible)
        self.assertIn("integrity", result.blockers[0])

    def test_strict_mode_and_corrupt_files_block(self):
        fields = ["09OCT2026", "786", "0813", "786 Invest Ltd",
                  "21.14", "21.15", "20.05", "20.64", "7325", "20.61", "", "", ""]
        payload = gzip.compress("|".join(fields).encode("ascii") + b"\n")
        self.assertFalse(assess_readiness(payload, "2026-10-09").staging_eligible)
        self.assertFalse(assess_readiness(b"broken", "2026-10-08", allow_partial=True).staging_eligible)


class CanonicalAndWriterSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "pdf_managements.session02_test_settings")
        import django
        django.setup()

    def setUp(self):
        from django.db import connection
        def reject_sql(execute, sql, params, many, context):
            raise AssertionError("Session 02C tests must not execute SQL")
        self.guard = connection.execute_wrapper(reject_sql)
        self.guard.__enter__()

    def tearDown(self):
        self.guard.__exit__(None, None, None)

    @unittest.skipUnless(OFFICIAL_FIXTURE_AVAILABLE, "Official PSX fixture is optional")
    def test_actual_writer_rejects_before_any_transaction_or_insert(self):
        from django.core.exceptions import ValidationError
        from .market_data import prepare_psx_snapshot
        with patch("scraper.market_data._persist_psx_snapshot") as writer:
            with self.assertRaises(ValidationError):
                prepare_psx_snapshot(ARCHIVE.read_bytes(), "2026-10-08")
            writer.assert_not_called()

    def test_actual_canonical_selector_priority_missing_fields_and_history(self):
        from .market_data import canonical_records
        from .models import MarketSnapshot, MarketRecord, PDFDocument
        day = date(2026, 10, 8)
        pdf = PDFDocument(pk=1, report_date=day, report_time=None,
                          uploaded_at=datetime(2026, 10, 8, tzinfo=timezone.utc))
        pdf_snapshot = MarketSnapshot(pk=1, source="PDF", source_key="pdf:1", market_date=day,
            original_pdf=pdf, source_timestamp=pdf.uploaded_at, import_status="COMPLETE")
        psx_snapshot = MarketSnapshot(pk=2, source="PSX", source_key="psx:2026-10-08", market_date=day,
            original_pdf=None, import_status="COMPLETE", publication_status="FULLY_VERIFIED")
        pdf_row = MarketRecord(pk=1, snapshot=pdf_snapshot, symbol="786", company_name="PDF", sector="PDF sector",
            price=Decimal("21"), close_price=Decimal("21"), volume=99, is_validated=True,
            verified_fields=["company_name", "sector", "price", "close_price", "volume"])
        psx_row = MarketRecord(pk=2, snapshot=psx_snapshot, symbol="786", company_name="PSX",
            close_price=Decimal("20.64"), price=None, volume=None, is_validated=True,
            verified_fields=["company_name", "close_price"], eligibility_status="VERIFIED")
        for rows in ([pdf_row, psx_row], [psx_row, pdf_row]):
            with patch("scraper.market_data.MarketRecord.objects.filter") as query:
                query.return_value.select_related.return_value.defer.return_value = rows
                result = canonical_records(day)[0]
                self.assertEqual(result["close_price"], Decimal("20.64"))
                self.assertEqual(result["price"], Decimal("21"))
                self.assertEqual(result["volume"], 99)
                self.assertEqual(result["sector"], "PDF sector")
                self.assertTrue(query.call_args.args)  # explicit publication/record eligibility predicate
                self.assertTrue(query.call_args.kwargs["is_validated"])
        psx_row.close_price = None
        with patch("scraper.market_data.MarketRecord.objects.filter") as query:
            query.return_value.select_related.return_value.defer.return_value = [psx_row, pdf_row]
            self.assertEqual(canonical_records(day)[0]["close_price"], Decimal("21"))
        psx_row.close_price = Decimal("0")
        with patch("scraper.market_data.MarketRecord.objects.filter") as query:
            query.return_value.select_related.return_value.defer.return_value = [psx_row, pdf_row]
            self.assertEqual(canonical_records(day)[0]["close_price"], Decimal("0"))
        old_day = date(2026, 10, 7)
        with patch("scraper.market_data.MarketRecord.objects.filter") as query:
            query.return_value.select_related.return_value.defer.return_value = []
            self.assertEqual(canonical_records(old_day), [])
            self.assertEqual(query.call_args.kwargs["snapshot__market_date"], old_day)


if __name__ == "__main__":
    unittest.main()
