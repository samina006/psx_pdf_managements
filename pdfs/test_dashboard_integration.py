from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from scraper.models import (
    ExtractedCompanyRecord,
    MarketRecord,
    MarketSnapshot,
    PDFDocument,
)
from scraper.psx_downloader import source_url
from scraper.psx_import import PUBLICATION_POLICY

from .models import MarketDataSourcePriority


class DashboardIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="dashboard-market-staff",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("home")

    def add_pdf(
        self,
        market_date,
        symbol,
        *,
        price="10",
        change="1",
        volume=100,
        sector="",
    ):
        pdf = PDFDocument.objects.create(
            name=f"Dashboard PDF {market_date} {symbol}",
            file=f"pdfs/dashboard-{market_date}-{symbol}.pdf",
            report_date=market_date,
            is_processed=True,
        )
        return ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            company_name=f"{symbol} PDF Company",
            symbol=symbol,
            sector=sector,
            price=Decimal(price) if price is not None else None,
            change_percent=Decimal(change) if change is not None else None,
            volume=volume,
        )

    def psx_snapshot(self, market_date, *, status="PARTIALLY_VERIFIED"):
        full = status == "FULLY_VERIFIED"
        publication_status = status if status != "FAILED" else "PENDING"
        snapshot, _ = MarketSnapshot.objects.get_or_create(
            source_key=f"psx:{market_date}",
            defaults={
                "market_date": market_date,
                "source": "PSX",
                "source_url": source_url(market_date),
                "checksum": "a" * 64,
                "preparation_id": "b" * 64,
                "publication_policy": PUBLICATION_POLICY,
                "publication_status": publication_status,
                "import_status": (
                    "COMPLETE" if full else
                    "FAILED" if status == "FAILED" else
                    "PENDING"
                ),
                "coverage": {
                    "source_rows": 1,
                    "numeric_ready_rows": 1,
                    "numeric_holds": {},
                    "quarantined_rows": [],
                    "missing_symbols": [],
                    "fully_verified": full,
                    "blockers": [],
                },
            },
        )
        return snapshot

    def add_psx(
        self,
        market_date,
        symbol,
        *,
        close="10",
        previous_close="9",
        volume=100,
        classification="0823",
        instrument_type="cash",
        eligibility="VERIFIED",
        validated=True,
        snapshot_status="PARTIALLY_VERIFIED",
    ):
        snapshot = self.psx_snapshot(market_date, status=snapshot_status)
        verified_fields = ["company_name"]
        if classification:
            verified_fields.append("sector")
        if validated and eligibility == "VERIFIED":
            verified_fields.extend(("close_price", "volume"))
        parsed = {
            "raw_fields": ["", symbol, classification],
            "classification_code": classification,
            "verified_fields": ["previous_close"] if previous_close is not None else [],
            "previous_close": previous_close,
        }
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol.upper(),
            company_name=f"{symbol} PSX Company",
            close_price=Decimal(close) if "close_price" in verified_fields else None,
            volume=volume if "volume" in verified_fields else None,
            is_validated=validated,
            eligibility_status=eligibility,
            verified_fields=verified_fields,
            units={"price": "PKR_per_security_unit", "volume": "security_units"},
            instrument_type=instrument_type,
            source_payload={"parsed_record": parsed},
        )

    def get_dashboard(self, params=None):
        response = self.client.get(self.url, params or {})
        self.assertEqual(response.status_code, 200)
        return response

    def set_priority(self, priority):
        MarketDataSourcePriority.objects.update_or_create(
            pk=1,
            defaults={"priority": priority},
        )

    def test_pdf_only_dates_default_to_latest_and_keep_dashboard_metrics(self):
        self.add_pdf(date(2026, 10, 6), "OLD", price="8", volume=50)
        self.add_pdf(date(2026, 10, 8), "ABC", price="12.35", change="3.25", volume=150)

        response = self.get_dashboard()

        self.assertEqual(response.context["available_dates"], [date(2026, 10, 8), date(2026, 10, 6)])
        self.assertEqual(response.context["selected_date"], date(2026, 10, 8))
        self.assertEqual(response.context["market_rows"][0].source_label, "PDF")
        self.assertEqual(response.context["total_stocks"], 1)
        self.assertIsNone(response.context["total_volume"])
        self.assertTrue(response.context["market_partial"])
        self.assertContains(response, "3.25%")
        self.assertContains(response, "Price 12.35")
        self.assertContains(response, "Unavailable: PDF volume units are not verified")

    def test_psx_only_records_resolve_sector_and_use_verified_daily_change(self):
        market_date = date(2026, 10, 9)
        self.add_psx(
            market_date,
            "ABC",
            close="120.5",
            previous_close="100",
            volume=12345,
            classification="0807",
            snapshot_status="FULLY_VERIFIED",
        )

        response = self.get_dashboard()
        row = response.context["market_rows"][0]

        self.assertEqual(response.context["selected_date"], market_date)
        self.assertEqual(response.context["total_stocks"], 1)
        self.assertEqual(row.price, Decimal("120.500000"))
        self.assertEqual(row.change_percent, Decimal("20.5"))
        self.assertEqual(row.classification_code, "0807")
        self.assertEqual(row.sector, "Commercial Banks")
        self.assertEqual(response.context["sector_performance"][0]["name"], "Commercial Banks")
        self.assertEqual(response.context["total_volume"], 12345)
        self.assertFalse(response.context["market_partial"])
        self.assertContains(response, "Price 120.50")
        self.assertContains(response, "12.34K")

    def test_both_sources_deduplicate_and_source_priority_does_not_change_daily_change_basis(self):
        older = date(2026, 10, 6)
        selected = date(2026, 10, 8)
        self.add_psx(older, "ABC", close="5", previous_close="4")
        self.add_psx(older, "OLD", close="7", previous_close="6")
        self.add_psx(selected, "ABC", close="12", previous_close="11")
        self.add_psx(selected, "NEW", close="8", previous_close="7")
        self.add_pdf(selected, "abc", price="99", change="3.456", volume=75)

        psx_first = self.get_dashboard({"date": selected.isoformat()})
        self.assertEqual(len(psx_first.context["market_rows"]), 2)
        self.assertEqual(psx_first.context["market_rows"][0].price, Decimal("12"))
        self.assertEqual(psx_first.context["market_rows"][0].change_percent, Decimal("9.090909090909090909090909091"))
        self.assertEqual(psx_first.context["new_count"], 1)
        self.assertEqual(psx_first.context["removed_count"], 1)
        self.assertEqual(psx_first.context["existing_count"], 1)

        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        pdf_first = self.get_dashboard({"date": selected.isoformat()})
        abc = next(row for row in pdf_first.context["market_rows"] if row.symbol == "ABC")
        self.assertEqual(abc.price, Decimal("99.00"))
        self.assertEqual(abc.change_percent, Decimal("3.46"))
        self.assertEqual(abc.source_label, "PDF")
        self.assertEqual(pdf_first.context["source_priority"], MarketDataSourcePriority.Priority.PDF_FIRST)
        self.assertNotContains(pdf_first, "PDF Scraper First")
        self.assertNotContains(pdf_first, "Selected market coverage")
        self.assertNotContains(pdf_first, "Partial-market statistics")

    def test_unavailable_or_invalid_selected_date_is_not_replaced(self):
        available = date(2026, 10, 8)
        unavailable = date(2026, 10, 7)
        self.add_pdf(available, "ABC")

        response = self.get_dashboard({"date": unavailable.isoformat()})
        self.assertEqual(response.context["selected_date"], unavailable)
        self.assertFalse(response.context["market_available"])
        self.assertEqual(response.context["market_rows"], [])
        self.assertContains(response, "No eligible data")

        invalid = self.get_dashboard({"date": "not-a-date"})
        self.assertTrue(invalid.context["invalid_date"])
        self.assertEqual(invalid.context["market_rows"], [])
        self.assertContains(invalid, 'value="not-a-date" selected')

    def test_failed_snapshots_unsupported_instruments_and_held_values_are_excluded(self):
        market_date = date(2026, 10, 9)
        self.add_psx(market_date, "GOOD", close="10", classification="0823")
        self.add_psx(
            market_date,
            "FUT",
            close="900",
            classification="40",
            instrument_type="stock_future",
        )
        self.add_psx(market_date, "UNKNOWN", close="50", classification="9999")
        self.add_psx(
            market_date,
            "HELD",
            eligibility="PENDING",
            validated=False,
        )
        failed_day = date(2026, 10, 12)
        self.psx_snapshot(failed_day, status="FAILED")

        response = self.get_dashboard()

        self.assertEqual(response.context["available_dates"], [market_date])
        self.assertEqual([row.symbol for row in response.context["market_rows"]], ["GOOD"])
        self.assertEqual(response.context["total_stocks"], 1)
        self.assertEqual(response.context["total_volume"], 100)

    def test_daily_movement_counts_do_not_treat_missing_change_as_unchanged(self):
        market_date = date(2026, 10, 8)
        self.add_pdf(market_date, "UP", change="2")
        self.add_pdf(market_date, "DOWN", change="-1")
        self.add_pdf(market_date, "FLAT", change="0")
        self.add_pdf(market_date, "UNKNOWN", change=None)

        response = self.get_dashboard()

        self.assertEqual(response.context["total_stocks"], 4)
        self.assertEqual(response.context["price_up_count"], 1)
        self.assertEqual(response.context["price_down_count"], 1)
        self.assertEqual(response.context["unchanged_count"], 1)
        self.assertEqual(response.context["unknown_change_count"], 1)
        self.assertEqual([row.symbol for row in response.context["gainers"]], ["UP"])
        self.assertEqual([row.symbol for row in response.context["losers"]], ["DOWN"])

    def test_market_date_switch_refreshes_breadth_and_sector_charts(self):
        earlier = date(2026, 10, 6)
        selected = date(2026, 10, 8)
        self.add_pdf(earlier, "ABC", change="2", sector="CEMENT")
        self.add_pdf(selected, "ABC", change="-1", sector="CEMENT")

        earlier_response = self.get_dashboard({"date": earlier.isoformat()})
        selected_response = self.get_dashboard({"date": selected.isoformat()})

        self.assertEqual(earlier_response.context["breadth"][0]["height"], 100)
        self.assertEqual(earlier_response.context["sector_performance"][0]["average"], Decimal("2"))
        self.assertEqual(selected_response.context["breadth"][1]["height"], 100)
        self.assertEqual(selected_response.context["sector_performance"][0]["average"], Decimal("-1"))

    def test_volume_is_not_summed_across_different_source_units(self):
        market_date = date(2026, 10, 8)
        self.add_pdf(market_date, "PDF")
        self.add_psx(market_date, "PSX")

        response = self.get_dashboard()

        self.assertIsNone(response.context["total_volume"])
        self.assertTrue(response.context["volume_units_mixed"])
        self.assertEqual(response.context["volume_leaders"], [])
        self.assertContains(response, "Source volume units differ")

    def test_dashboard_authentication_and_module_permissions_remain_enforced(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

        restricted = get_user_model().objects.create_user(username="dashboard-restricted")
        self.client.force_login(restricted)
        self.assertEqual(self.client.get(self.url).status_code, 403)
