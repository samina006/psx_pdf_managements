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

from .models import (
    ClientCompany,
    MarketDataSourcePriority,
    ModulePermission,
    WatchlistEntry,
)


class MarketExplorerIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="explorer-staff",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("daily-market-explorer")

    def add_pdf(self, market_date, symbol, *, company=None, price="10",
                change="1", volume=100, sector="CEMENT"):
        pdf = PDFDocument.objects.create(
            name=f"Explorer PDF {market_date} {symbol}",
            file=f"pdfs/explorer-{market_date}-{symbol}.pdf",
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
                volume=100, classification="0807"):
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
        parsed = {
            "raw_fields": ["", symbol, classification],
            "verified_fields": ["previous_close"] if previous is not None else [],
            "previous_close": previous,
        }
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=f"{symbol} PSX Company",
            close_price=Decimal(close),
            volume=volume,
            is_validated=True,
            eligibility_status="VERIFIED",
            verified_fields=["company_name", "sector", "close_price", "volume"],
            units={"price": "PKR_per_security_unit", "volume": "security_units"},
            instrument_type="cash",
            source_payload={"parsed_record": parsed},
        )

    def set_priority(self, priority):
        MarketDataSourcePriority.objects.update_or_create(
            pk=1,
            defaults={"priority": priority},
        )

    def test_latest_date_source_priority_sector_and_table_values(self):
        pdf_day = date(2026, 10, 6)
        selected = date(2026, 10, 9)
        self.add_pdf(pdf_day, "OLD", price="8")
        self.add_pdf(selected, "ABC", price="99", change="3", sector="PDF SECTOR")
        self.add_psx(selected, "ABC", close="120", previous="100")

        response = self.client.get(self.url)
        self.assertEqual(response.context["selected_date"], selected)
        self.assertEqual(response.context["available_dates"], [selected, pdf_day])
        self.assertEqual(response.context["records"][0].price, Decimal("120"))
        self.assertEqual(response.context["records"][0].sector, "Commercial Banks")
        self.assertContains(response, "120.00")
        self.assertContains(response, "20.00%")
        self.assertContains(response, "Analyze")
        self.assertContains(response, "market-table-scroll")

        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        pdf_first = self.client.get(self.url, {"date": selected.isoformat()})
        self.assertEqual(pdf_first.context["records"][0].price, Decimal("99"))
        self.assertEqual(pdf_first.context["records"][0].source_label, "PDF")
        self.assertEqual(pdf_first.context["records"][0].sector, "PDF SECTOR")

    def test_gainers_losers_and_combined_filters(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(market_date, "UP", price="25", change="5", volume=1500, sector="CEMENT")
        self.add_psx(market_date, "UP", close="25", previous="20", volume=1500)
        self.add_pdf(market_date, "UP2", price="30", change="10", volume=1200, sector="CEMENT")
        self.add_pdf(market_date, "DOWN", price="10", change="-4", volume=500, sector="BANKS")
        self.add_pdf(market_date, "DOWN2", price="8", change="-10", volume=400, sector="BANKS")
        self.add_pdf(market_date, "FLAT", price="15", change="0", volume=1000, sector="CEMENT")

        gainers = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "quick": "gainers"},
        )
        losers = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "quick": "losers"},
        )
        combined = self.client.get(
            self.url,
            {
                "date": market_date.isoformat(),
                "sector": "commercial",
                "min_volume": "1000",
                "q": "UP",
            },
        )

        self.assertEqual(
            [row.symbol for row in gainers.context["records"]],
            ["UP", "UP2"],
        )
        self.assertEqual(
            [row.symbol for row in losers.context["records"]],
            ["DOWN2", "DOWN"],
        )
        self.assertEqual(combined.context["result_count"], 1)
        self.assertEqual(combined.context["records"][0].symbol, "UP")
        self.assertContains(combined, "sector=commercial")
        self.assertContains(combined, "min_volume=1000")

    def test_live_search_one_character_and_analyze_link(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(market_date, "ABC", company="Alpha Company")
        self.add_pdf(market_date, "AXY", company="Alpha Group")

        response = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "a", "live": "1"},
        )
        self.assertEqual(
            [item["symbol"] for item in response.json()["suggestions"]],
            ["ABC", "AXY"],
        )

        page = self.client.get(self.url, {"date": market_date.isoformat()})
        self.assertContains(
            page,
            f"{reverse('company-analysis')}?date={market_date.isoformat()}&amp;q=ABC",
        )
        self.assertContains(page, "market-explorer-search.js")
        self.assertNotContains(page, "prediction")

    def test_watchlist_and_dividend_unavailable(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(market_date, "WATCH", price="12")
        self.add_pdf(market_date, "OTHER", price="14")

        user = get_user_model().objects.create_user(username="explorer-company")
        company = ClientCompany.objects.create(
            user=user,
            company_name="Explorer Company",
        )
        ModulePermission.objects.create(
            company=company,
            module="daily_market_explorer",
            can_view=True,
        )
        WatchlistEntry.objects.create(company=company, symbol="WATCH")
        self.client.force_login(user)

        response = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "quick": "watchlist"},
        )
        self.assertEqual(response.context["result_count"], 1)
        self.assertEqual(response.context["records"][0].symbol, "WATCH")
        self.assertContains(response, "PSX Dividend 20")
        self.assertContains(response, "disabled")

    def test_pagination_page_sizes_and_explicit_unavailable_date(self):
        market_date = date(2026, 10, 9)
        unavailable = date(2026, 10, 8)
        for index in range(25):
            self.add_pdf(market_date, f"S{index:02}", sector="CEMENT")

        default = self.client.get(self.url, {"date": market_date.isoformat()})
        twenty = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "page_size": "20"},
        )
        fifty = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "page_size": "50"},
        )
        unavailable_response = self.client.get(
            self.url,
            {"date": unavailable.isoformat()},
        )

        self.assertEqual(len(default.context["records"]), 10)
        self.assertEqual(len(twenty.context["records"]), 20)
        self.assertEqual(len(fifty.context["records"]), 25)
        self.assertEqual(unavailable_response.context["selected_date"], unavailable)
        self.assertFalse(unavailable_response.context["market_available"])

    def test_authentication_and_permissions(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

        restricted = get_user_model().objects.create_user(
            username="explorer-restricted",
        )
        self.client.force_login(restricted)
        self.assertEqual(self.client.get(self.url).status_code, 403)
