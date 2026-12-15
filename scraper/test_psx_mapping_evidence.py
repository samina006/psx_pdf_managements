"""Offline mapping assertions against captured authoritative PSX evidence."""
import unittest
from decimal import Decimal

from scripts.verify_psx_mapping import (compare_evidence, read_closing_pdf,
                                      read_source_rows, HistoricalTable, EVIDENCE)


@unittest.skipUnless(
    (EVIDENCE / "manifest.json").exists(),
    "Official PSX evidence is optional and excluded from public source",
)
class MappingEvidenceTests(unittest.TestCase):
    def test_captured_evidence_hashes_and_request_provenance(self):
        import hashlib
        import json
        manifest = json.loads((EVIDENCE / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["market_date"], "2026-10-08")
        for artifact in manifest["artifacts"]:
            data = (EVIDENCE / artifact["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), artifact["sha256"])
            self.assertEqual(len(data), artifact["bytes"])
            self.assertEqual(artifact["http_status"], 200)
            self.assertTrue(artifact["url"].startswith("https://dps.psx.com.pk/"))

    def test_entire_archive_prices_match_labeled_closing_pdf(self):
        result = compare_evidence()
        self.assertEqual(result["source_rows"], 1028)
        self.assertEqual(result["closing_pdf_rows"], 1030)
        self.assertFalse(result["pdf_price_differences"])
        self.assertFalse(result["pdf_volume_differences"])
        self.assertFalse(result["source_symbols_absent_from_pdf"])
        self.assertEqual(len(result["pdf_futures_volume_factor_500"]), 91)
        self.assertEqual(result["reference_symbols_missing_from_source"], ["CJPL", "SUHJ"])
        self.assertEqual(result["historical_common_symbols"], 605)
        self.assertEqual(result["historical_exact_symbols"], 590)
        self.assertEqual(len(result["historical_precision_differences"]), 55)
        self.assertFalse(result["historical_unexplained_differences"])

    def test_historical_labels_determine_fields(self):
        table = HistoricalTable()
        table.feed((EVIDENCE / "2026-10-08_historical.html").read_text(encoding="utf-8"))
        row = table.rows["786"]
        expected = {"open": "21.14", "high": "21.15", "low": "20.05",
                    "close": "20.64", "ldcp": "20.61", "volume": "7325"}
        for name, value in expected.items():
            self.assertEqual(Decimal(row[name]), Decimal(value))

    def test_carry_forward_profile_has_equity_evidence(self):
        from scraper.psx_downloader import decompress, parse_summary
        from scripts.verify_psx_mapping import FIXTURES
        _, data = decompress((FIXTURES / "psx_2026-10-08.Z").read_bytes())
        result = parse_summary(data, "2026-10-08")
        exceptions = [row for row in result.records if any("carry-forward" in note for note in row["validation_notes"])]
        self.assertEqual(len(exceptions), 19)
        table = HistoricalTable()
        table.feed((EVIDENCE / "2026-10-08_historical.html").read_text(encoding="utf-8"))
        for row in exceptions:
            self.assertEqual(table.rows[row["symbol"]]["security_type"], "equity")
            self.assertEqual(Decimal(table.rows[row["symbol"]]["close"]), row["close_price"])

if __name__ == "__main__":
    unittest.main()
