from datetime import date
from decimal import Decimal
import re
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from scraper.models import MarketRecord, MarketSnapshot, PDFDocument, ExtractedCompanyRecord
from scraper.psx_downloader import source_url
from scraper.psx_import import PUBLICATION_POLICY

from .market_comparison_service import build_market_comparison
from .models import MarketDataSourcePriority
from .psx_import_views import REGULAR_EQUITY_CLASSIFICATION_CODES
from .sector_mapping import (
    PSX_SECTOR_CODE_TO_NAME,
    classification_code,
    resolve_sector_name,
    sector_identity,
)


class VerifiedSectorMappingTests(SimpleTestCase):
    def test_all_observed_regular_codes_have_official_string_mappings(self):
        observed_regular = REGULAR_EQUITY_CLASSIFICATION_CODES

        self.assertEqual(len(PSX_SECTOR_CODE_TO_NAME), 38)
        self.assertTrue(observed_regular.issubset(PSX_SECTOR_CODE_TO_NAME))
        self.assertEqual(PSX_SECTOR_CODE_TO_NAME["0803"], "Cable & Electrical Goods")
        self.assertEqual(PSX_SECTOR_CODE_TO_NAME["0807"], "Commercial Banks")
        self.assertEqual(PSX_SECTOR_CODE_TO_NAME["0820"], "Oil & Gas Exploration Companies")
        self.assertEqual(PSX_SECTOR_CODE_TO_NAME["0826"], "Sugar & Allied Industries")
        self.assertEqual(PSX_SECTOR_CODE_TO_NAME["0837"], "Exchange Traded Funds")
        self.assertEqual(PSX_SECTOR_CODE_TO_NAME["0814"], "Jute")
        self.assertTrue(all(isinstance(code, str) and len(code) == 4 for code in PSX_SECTOR_CODE_TO_NAME))

    def test_pdf_names_normalize_only_exact_or_explicitly_unambiguous_names(self):
        self.assertEqual(resolve_sector_name(sector_name="COMMERCIAL BANKS"), "Commercial Banks")
        self.assertEqual(resolve_sector_name(sector_name="B.ANKS COMMERCIAL"), "Commercial Banks")
        self.assertEqual(resolve_sector_name(sector_name="COMP.OSITE TEXTILE"), "Textile Composite")
        self.assertEqual(resolve_sector_name(sector_name="PAPER, BOARD & PACKAGING."), "Paper, Board & Packaging")
        self.assertIsNone(resolve_sector_name(sector_name="& CERAMICS"))
        self.assertIsNone(resolve_sector_name(sector_code="0999", sector_name="Commercial Banks"))

    def test_unknown_codes_remain_explicit_and_raw_leading_zero_is_preserved(self):
        record = SimpleNamespace(source_payload={
            "parsed_record": {"raw_fields": ["", "ABC", "0803", "Company"]}
        })

        self.assertEqual(classification_code(record), "0803")
        self.assertIsNone(resolve_sector_name(sector_code="0999"))
        self.assertEqual(
            sector_identity(sector_code="0999"),
            ("unmapped-code:0999", "Unmapped sector code 0999"),
        )
        self.assertNotIn("36", PSX_SECTOR_CODE_TO_NAME)
        self.assertNotIn("40", PSX_SECTOR_CODE_TO_NAME)
        self.assertNotIn("41", PSX_SECTOR_CODE_TO_NAME)


class MarketComparisonSectorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="sector-comparison-tests",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("market-comparison")

    def add_psx(self, market_date, symbol, code, close, previous_close, *, instrument_type="cash"):
        snapshot, _ = MarketSnapshot.objects.get_or_create(
            source_key=f"psx:{market_date}",
            defaults={
                "market_date": market_date,
                "source": "PSX",
                "source_url": source_url(market_date),
                "checksum": "a" * 64,
                "preparation_id": "b" * 64,
                "publication_policy": PUBLICATION_POLICY,
                "publication_status": "PARTIALLY_VERIFIED",
                "import_status": "PENDING",
            },
        )
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=f"{symbol} Company",
            instrument_type=instrument_type,
            price=Decimal(close),
            close_price=Decimal(close),
            change_value=None,
            change_percent=None,
            is_validated=True,
            eligibility_status="VERIFIED",
            verified_fields=["company_name", "price", "close_price"],
            units={"price": "PKR_per_security_unit"},
            source_payload={
                "parsed_record": {
                    "raw_fields": ["", symbol, code, f"{symbol} Company"],
                    "previous_close": str(previous_close),
                    "verified_fields": ["previous_close"],
                }
            },
        )

    def add_pdf(self, market_date, symbol, price, sector):
        pdf = PDFDocument.objects.create(
            name=f"PDF {market_date} {symbol}",
            file=f"pdfs/sector-comparison-{market_date}-{symbol}.pdf",
            report_date=market_date,
            is_processed=True,
        )
        return ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            symbol=symbol,
            company_name=f"{symbol} PDF",
            sector=sector,
            price=Decimal(price),
            change_percent=Decimal("3"),
            volume=100,
        )

    def test_combined_date_comparison_groups_pdf_and_psx_sector_identity_once(self):
        older = date(2026, 12, 10)
        selected = date(2026, 12, 11)
        self.add_psx(older, "BANK1", "0807", "10", "9")
        self.add_psx(selected, "BANK1", "0807", "12", "10")
        self.add_psx(selected, "BANK2", "0807", "30", "30")
        self.add_psx(selected, "CEMENT", "0804", "50", "40")
        self.add_psx(selected, "FUT", "40", "100", "90", instrument_type="stock_future")
        self.add_pdf(selected, "BANK1", "12", "COMMERCIAL BANKS")
        self.add_pdf(selected, "BANKPDF", "10", "B.ANKS COMMERCIAL")

        response = self.client.get(self.url, {"date": selected.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_date"], selected)
        self.assertEqual(response.context["previous_date"], older)
        self.assertEqual(response.context["total_stocks"], 4)
        bank_rows = [row for row in response.context["sector_rows"] if row["label"] == "Commercial Banks"]
        self.assertEqual(len(bank_rows), 1)
        self.assertEqual(bank_rows[0]["current_count"], 3)
        self.assertEqual(bank_rows[0]["compare_count"], 1)
        self.assertEqual(response.context["chart_current_date"], selected)
        self.assertEqual(response.context["chart_compare_date"], older)
        self.assertTrue(response.context["chart_current_date_available"])
        self.assertTrue(response.context["chart_compare_date_available"])
        self.assertNotIn("FUT", {row["symbol"] for row in response.context["top_price_changes"]})
        self.assertContains(response, "Current 11-Dec-2026")
        self.assertContains(response, "Compare With 10-Dec-2026")
        self.assertContains(response, "Commercial Banks: 3 saved eligible stock records")
        self.assertContains(response, "Metric: saved eligible stock records per sector (count)")
        self.assertContains(response, 'class="sector-comparison-filters"')
        chart_form = response.content.decode().split('data-comparison-filters', 1)[1].split("</form>", 1)[0]
        self.assertEqual(len(re.findall(r"<select\b", chart_form)), 2)
        self.assertNotContains(response, 'name="chart_mode"')
        self.assertNotContains(response, 'name="sector_a"')
        self.assertNotContains(response, 'name="sector_b"')
        self.assertNotContains(response, "Sector vs Sector")
        self.assertNotContains(response, "Sector A vs Sector B</h2>")
        self.assertEqual(response.content.decode().count('class="card chart-card"'), 1)

    def test_chart_dates_are_independent_and_update_only_chart_values(self):
        older = date(2026, 12, 10)
        chart_date = date(2026, 12, 11)
        latest = date(2026, 12, 12)
        self.add_psx(older, "BANK", "0807", "10", "9")
        self.add_psx(chart_date, "BANK", "0807", "12", "10")
        self.add_psx(chart_date, "CEM", "0804", "20", "10")
        self.add_psx(latest, "BANK", "0807", "14", "12")

        response = self.client.get(self.url, {
            "date": latest.isoformat(),
            "chart_current_date": chart_date.isoformat(),
            "chart_compare_date": older.isoformat(),
        })

        self.assertEqual(response.context["selected_date"], latest)
        self.assertEqual(response.context["chart_current_date"], chart_date)
        self.assertEqual(response.context["chart_compare_date"], older)
        bank = next(row for row in response.context["date_chart_rows"] if row["label"] == "Commercial Banks")
        self.assertEqual(bank["current_count"], 1)
        self.assertEqual(bank["compare_count"], 1)
        cement = next(row for row in response.context["date_chart_rows"] if row["label"] == "Cement")
        self.assertEqual(cement["current_count"], 1)
        self.assertEqual(cement["compare_count"], 0)
        self.assertContains(response, 'name="date" value="2026-12-12"')

    def test_unavailable_explicit_chart_date_is_preserved_without_substitution(self):
        available = date(2026, 12, 11)
        self.add_psx(available, "BANK", "0807", "12", "10")

        response = self.client.get(self.url, {
            "chart_current_date": "2026-12-09",
            "chart_compare_date": available.isoformat(),
        })

        self.assertEqual(response.context["chart_current_date"], date(2026, 12, 9))
        self.assertEqual(response.context["chart_current_date_value"], "2026-12-09")
        self.assertFalse(response.context["chart_current_date_available"])
        self.assertEqual(response.context["chart_compare_date"], available)
        self.assertContains(response, "2026-12-09 (Unavailable)")
        self.assertContains(response, "No chart data shown because a selected comparison date is unavailable.")
        self.assertIsNone(response.context["date_chart_rows"][0]["current_count"])
        self.assertEqual(response.context["date_chart_rows"][0]["compare_count"], 1)
        self.assertEqual(response.content.decode().count('class="card chart-card"'), 1)

    def test_pdf_first_priority_and_unavailable_explicit_date_are_respected(self):
        selected = date(2026, 12, 11)
        self.add_psx(selected, "BANK", "0807", "12", "10")
        self.add_pdf(selected, "BANK", "11", "Commercial Banks")
        MarketDataSourcePriority.objects.update_or_create(
            pk=1,
            defaults={"priority": MarketDataSourcePriority.Priority.PDF_FIRST},
        )
        selected_response = self.client.get(self.url, {"date": selected.isoformat()})
        missing = self.client.get(self.url, {"date": "2026-12-09"})

        self.assertEqual(selected_response.context["top_price_changes"], [])
        bank_row = next(row for row in selected_response.context["market_rows"] if row.symbol == "BANK")
        self.assertEqual(bank_row.price, Decimal("11"))
        self.assertEqual(bank_row.source_label, "PDF")
        self.assertEqual(selected_response.context["sector_rows"][0]["label"], "Commercial Banks")
        self.assertFalse(missing.context["selected_date_available"])
        self.assertEqual(missing.context["selected_date"], date(2026, 12, 9))
        self.assertContains(missing, "No eligible market data is available for the selected date.")
