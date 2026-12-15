"""Session 03A regression checks: no SQL, imports, or publication."""
import hashlib
import unittest
from unittest.mock import patch

from scripts.audit_psx03a import build_audit
from scraper.psx_readiness import AUDIT, AUDIT_SHA256, assess_readiness
from scraper.test_psx_readiness import ARCHIVE


class NumericReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audit = build_audit()
        cls.report = assess_readiness(ARCHIVE.read_bytes(), '2026-10-08', allow_partial=True)

    def test_exhaustive_audit_is_reproducible(self):
        import json
        self.assertEqual(self.audit, json.loads(AUDIT.read_bytes()))
        self.assertEqual(hashlib.sha256(AUDIT.read_bytes()).hexdigest(), AUDIT_SHA256)
        self.assertEqual(len(self.audit['rows']), 531)
        self.assertEqual(sum(r['numeric_ready'] for r in self.audit['rows']), 87)

    def test_exact_conversion_and_unchanged_prices_for_every_promoted_record(self):
        reviewed = {r['symbol']: r for r in self.audit['rows'] if r['numeric_ready']}
        for row in self.report.prepared_records:
            if row['symbol'] not in reviewed:
                continue
            audit = reviewed[row['symbol']]
            original = row['source_payload']['parsed_record']
            self.assertEqual(row['volume'], original['volume'])
            self.assertEqual(row['volume'], audit['contracts'] * 500)
            self.assertEqual(row['source_payload']['verified_contracts'], audit['contracts'])
            for name in ('open_price', 'high_price', 'low_price', 'close_price'):
                self.assertEqual(row[name], original[name])
            self.assertLessEqual(row['low_price'], row['open_price'])
            self.assertLessEqual(row['open_price'], row['high_price'])
            self.assertLessEqual(row['low_price'], row['close_price'])
            self.assertLessEqual(row['close_price'], row['high_price'])
            self.assertEqual(row['units']['volume'], 'underlying_security_units')

    def test_remaining_holds_are_null_and_batch_stays_incomplete(self):
        for row in self.report.prepared_records:
            if row['symbol'] in self.report.numeric_holds:
                for name in ('open_price', 'high_price', 'low_price', 'close_price', 'volume'):
                    self.assertIsNone(row[name])
                    self.assertNotIn(name, row['verified_fields'])
        self.assertEqual(self.report.numeric_ready_rows, 580)
        self.assertFalse(self.report.fully_verified)
        self.assertFalse(self.report.canonical_publication_eligible)

    def test_tampered_review_fails_closed(self):
        original = type(AUDIT).read_bytes
        with patch.object(type(AUDIT), 'read_bytes', lambda p: b'{}' if p == AUDIT else original(p)):
            result = assess_readiness(ARCHIVE.read_bytes(), '2026-10-08', allow_partial=True)
        self.assertFalse(result.staging_eligible)
        self.assertIn('integrity', result.blockers[0])

    def test_missing_range_and_no_trade_remain_distinct(self):
        self.assertEqual(len(self.report.quarantined_rows), 4)
        untraded = [r for r in self.audit['rows'] if r['reason'].startswith('UNTRADED_FUTURE')]
        self.assertEqual(len(untraded), 413)
        self.assertTrue(all(r['contracts'] is None for r in untraded))

    def test_conversion_cannot_promote_a_mismatched_raw_record(self):
        from scraper.psx_readiness import _load_numeric_review
        review = _load_numeric_review()
        review['AGHA-OCT']['raw_fields'] = ['unreviewed']
        with patch('scraper.psx_readiness._load_numeric_review', return_value=review):
            report = assess_readiness(ARCHIVE.read_bytes(), '2026-10-08', allow_partial=True)
        row = next(r for r in report.prepared_records if r['symbol'] == 'AGHA-OCT')
        self.assertFalse(row['numeric_ready'])
        self.assertIsNone(row['volume'])
        self.assertIsNone(row['source_payload']['verified_contracts'])
