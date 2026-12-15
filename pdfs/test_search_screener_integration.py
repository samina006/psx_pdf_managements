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


class SearchScreenerIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="screener-staff",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("search-screener")

    def add_pdf(self, market_date, symbol, *, company=None, price="10",
                change="1", volume=100, sector="CEMENT"):
        pdf = PDFDocument.objects.create(
            name=f"Screener PDF {market_date} {symbol}",
            file=f"pdfs/screener-{market_date}-{symbol}.pdf",
            report_date=market_date,
            is_processed=True,
        )
        return ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            company_name=company or f"{symbol} PDF Company",
            symbol=symbol,
            sector=sector,
            price=Decimal(price) if price is not None else None,
            change_percent=Decimal(change) if change is not None else None,
            volume=volume,
        )

    def add_psx(self, market_date, symbol, *, close="10", previous="9",
                volume=100, classification="0807", eligibility="VERIFIED",
                validated=True):
        snapshot, _ = MarketSnapshot.objects.get_or_create(
            source_key=f"psx:{market_date}",
            defaults={
                "market_date": market_date,
                "source": "PSX",
                "source_url": source_url(market_date),
                "checksum": "a" * 64,
                "preparation_id": "b" * 64,
                "publication_policy": PUBLICATION_POLICY,
                "publication_status": "FULLY_VERIFIED",
                "import_status": "COMPLETE",
                "coverage": {
                    "source_rows": 1,
                    "numeric_ready_rows": 1,
                    "numeric_holds": {},
                    "quarantined_rows": [],
                    "missing_symbols": [],
                    "fully_verified": True,
                    "blockers": [],
                },
            },
        )
        verified = ["company_name", "sector"]
        if (validated and eligibility == "VERIFIED") or (
            not validated and eligibility == "PENDING"
        ):
            verified.extend(("close_price", "volume"))
        parsed = {
            "raw_fields": ["", symbol, classification],
            "verified_fields": ["previous_close"] if previous is not None else [],
            "previous_close": previous,
        }
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=f"{symbol} PSX Company",
            close_price=Decimal(close) if close is not None else None,
            volume=volume,
            is_validated=validated,
            eligibility_status=eligibility,
            verified_fields=verified,
            units={"price": "PKR_per_security_unit", "volume": "security_units"},
            instrument_type="cash",
            source_payload={"parsed_record": parsed},
        )

    def set_priority(self, priority):
        MarketDataSourcePriority.objects.update_or_create(
            pk=1,
            defaults={"priority": priority},
        )

    def test_pdf_and_psx_dates_default_latest_and_preserve_historical_selection(self):
        pdf_day = date(2026, 10, 6)
        psx_day = date(2026, 10, 9)
        self.add_pdf(pdf_day, "PDF")
        self.add_psx(psx_day, "PSX")

        latest = self.client.get(self.url)
        historical = self.client.get(self.url, {"date": pdf_day.isoformat()})

        self.assertEqual(latest.context["available_dates"], [psx_day, pdf_day])
        self.assertEqual(latest.context["selected_date"], psx_day)
        self.assertEqual(historical.context["selected_date"], pdf_day)
        self.assertEqual(historical.context["records"][0].source_label, "PDF")

    def test_source_priority_deduplicates_and_maps_psx_sector(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(market_date, "ABC", price="99", sector="PDF SECTOR")
        self.add_psx(market_date, "ABC", close="120", previous="100")

        psx_first = self.client.get(self.url, {"date": market_date.isoformat()})
        self.assertEqual(psx_first.context["result_count"], 1)
        self.assertEqual(psx_first.context["records"][0].price, Decimal("120"))
        self.assertEqual(psx_first.context["records"][0].sector, "Commercial Banks")

        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        pdf_first = self.client.get(self.url, {"date": market_date.isoformat()})
        self.assertEqual(pdf_first.context["records"][0].price, Decimal("99"))
        self.assertEqual(pdf_first.context["records"][0].source_label, "PDF")

    def test_live_search_is_one_character_ranked_and_permission_protected(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(market_date, "ABC", company="Exact Alpha")
        self.add_pdf(market_date, "AXY", company="Alpha Group")
        self.add_pdf(market_date, "ZZZ", company="Alpha Ventures")

        response = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "a", "live": "1"},
        )
        symbols = [item["symbol"] for item in response.json()["suggestions"]]
        self.assertEqual(symbols[:2], ["ABC", "AXY"])

        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

        restricted = get_user_model().objects.create_user(
            username="screener-restricted",
        )
        self.client.force_login(restricted)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_combined_filters_use_real_numeric_values_and_missing_is_not_zero(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(
            market_date,
            "UP",
            price="25",
            change="2",
            volume=1500,
            sector="CEMENT",
        )
        self.add_pdf(
            market_date,
            "DOWN",
            price="10",
            change="-2",
            volume=500,
            sector="BANKS",
        )
        self.add_pdf(
            market_date,
            "MISSING",
            price=None,
            change=None,
            volume=None,
            sector="CEMENT",
        )

        response = self.client.get(
            self.url,
            {
                "date": market_date.isoformat(),
                "sector": "cement",
                "min_price": "20",
                "min_change": "1",
                "min_volume": "1000",
            },
        )
        self.assertEqual(response.context["result_count"], 1)
        self.assertEqual(response.context["records"][0].symbol, "UP")

        missing = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "MISSING"},
        )
        self.assertIsNone(missing.context["records"][0].price)
        self.assertIsNone(missing.context["records"][0].change_percent)

    def test_page_sizes_reset_and_preserve_date_filters(self):
        market_date = date(2026, 10, 9)
        for index in range(25):
            self.add_pdf(market_date, f"S{index:02}", sector="CEMENT")

        default = self.client.get(self.url, {"date": market_date.isoformat()})
        twenty = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "sector": "CEMENT", "page_size": "20"},
        )
        fifty = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "sector": "CEMENT", "page_size": "50"},
        )

        self.assertEqual(len(default.context["records"]), 10)
        self.assertEqual(len(twenty.context["records"]), 20)
        self.assertEqual(len(fifty.context["records"]), 25)
        self.assertIn("date=2026-10-09", fifty.context["pagination_querystring"])

    def test_unavailable_explicit_date_and_held_psx_values_are_not_replaced(self):
        available = date(2026, 10, 9)
        unavailable = date(2026, 10, 8)
        self.add_pdf(available, "GOOD")
        self.add_psx(
            available,
            "HELD",
            close="50",
            volume=None,
            eligibility="PENDING",
            validated=False,
        )

        unavailable_response = self.client.get(
            self.url,
            {"date": unavailable.isoformat()},
        )
        held_response = self.client.get(
            self.url,
            {"date": available.isoformat(), "q": "HELD"},
        )

        self.assertEqual(unavailable_response.context["selected_date"], unavailable)
        self.assertFalse(unavailable_response.context["market_available"])
        self.assertEqual(unavailable_response.context["result_count"], 0)
        self.assertEqual(held_response.context["result_count"], 0)
