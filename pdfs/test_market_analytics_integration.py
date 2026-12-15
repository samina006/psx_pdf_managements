from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from scraper.models import ExtractedCompanyRecord, MarketRecord, MarketSnapshot, PDFDocument
from scraper.psx_downloader import source_url
from scraper.psx_import import PUBLICATION_POLICY

from .models import MarketDataSourcePriority


class CombinedMarketAnalyticsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="market-analytics-integration",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("market-analytics")

    def add_pdf(
        self,
        market_date,
        symbol="ABC",
        price="10",
        sector="CEMENT",
        volume=100,
        change_percent="2",
    ):
        pdf = PDFDocument.objects.create(
            name=f"PDF {market_date}",
            file=f"pdfs/analytics-{market_date}-{symbol}.pdf",
            report_date=market_date,
            is_processed=True,
        )
        ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            symbol=symbol,
            company_name=f"{symbol} PDF",
            sector=sector,
            price=Decimal(price) if price is not None else None,
            change_percent=Decimal(change_percent),
            volume=volume,
        )
        return pdf

    def add_psx(self, market_date, symbol="ABC", close="12", *, volume=150,
                classification="0823", instrument_type="cash", verified_close=True,
                verified_volume=True, publication_status="PARTIALLY_VERIFIED",
                sector=""):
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
                    "import_status": "COMPLETE" if publication_status == "FULLY_VERIFIED" else "PENDING",
            },
        )
        snapshot.publication_status = publication_status
        snapshot.import_status = "COMPLETE" if publication_status == "FULLY_VERIFIED" else "PENDING"
        snapshot.save()
        fields = ["company_name"]
        if verified_close:
            fields.append("close_price")
        if verified_volume:
            fields.append("volume")
        parsed = {
            "raw_fields": ["", symbol, classification, f"{symbol} PSX"],
            "verified_fields": ["previous_close"],
            "previous_close": "10",
        }
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=f"{symbol} PSX",
            sector=sector,
            close_price=Decimal(close) if verified_close else None,
            volume=volume if verified_volume else None,
            is_validated=verified_close or verified_volume,
            eligibility_status="VERIFIED",
            verified_fields=fields,
            units={
                "price": "PKR_per_security_unit",
                "volume": "security_units",
            },
            instrument_type=instrument_type,
            source_payload={"parsed_record": parsed},
        )

    def set_priority(self, priority):
        MarketDataSourcePriority.objects.update_or_create(
            pk=1,
            defaults={"priority": priority},
        )

    def test_pdf_only_date_defaults_to_latest(self):
        older = date(2026, 10, 6)
        latest = date(2026, 10, 8)
        self.add_pdf(older)
        self.add_pdf(latest, price="12")

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_date"], latest)
        self.assertTrue(response.context["market_available"])
        row = response.context["market_rows"][0]
        self.assertEqual(row.symbol, "ABC")
        self.assertEqual(row.price, Decimal("12"))
        self.assertEqual(row.source_label, "PDF")

    def test_header_selector_has_combined_dates_and_keeps_selected_date(self):
        pdf_date = date(2026, 10, 6)
        psx_date = date(2026, 10, 8)
        self.add_pdf(pdf_date)
        self.add_psx(psx_date)

        response = self.client.get(self.url, {"date": psx_date.isoformat(), "q": "ABC"})

        self.assertEqual(response.context["available_dates"], [psx_date, pdf_date])
        self.assertEqual(response.context["selected_date"], psx_date)
        self.assertContains(response, f'<option value="{psx_date.isoformat()}" selected>')
        self.assertContains(response, '<input type="hidden" name="q" value="ABC">')
        self.assertIn(f"date={psx_date.isoformat()}", response.context["filter_querystring"])

    def test_top_selector_date_switch_updates_market_analytics(self):
        earlier = date(2026, 10, 8)
        latest = date(2026, 10, 9)
        self.add_psx(earlier, close="12")
        self.add_psx(latest, close="9")

        earlier_response = self.client.get(self.url, {"date": earlier.isoformat()})
        latest_response = self.client.get(self.url, {"date": latest.isoformat()})

        self.assertEqual(earlier_response.context["selected_date"], earlier)
        self.assertEqual(latest_response.context["selected_date"], latest)
        self.assertEqual(earlier_response.context["market_rows"][0].change_percent, Decimal("20"))
        self.assertEqual(latest_response.context["market_rows"][0].change_percent, Decimal("-25"))
        self.assertNotEqual(
            earlier_response.context["breadth_bars"],
            latest_response.context["breadth_bars"],
        )

    def test_explicit_unavailable_date_remains_selected_in_selector(self):
        available = date(2026, 10, 8)
        unavailable = date(2026, 10, 7)
        self.add_pdf(available)

        response = self.client.get(self.url, {"date": unavailable.isoformat()})

        self.assertEqual(response.context["selected_date"], unavailable)
        self.assertFalse(response.context["market_available"])
        self.assertContains(response, "(No eligible data)")

    def test_psx_only_regular_equity_and_classification_code(self):
        market_date = date(2026, 10, 9)
        self.add_psx(market_date, close="12", classification="0823")

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        row = response.context["market_rows"][0]
        self.assertEqual(row.price, Decimal("12"))
        self.assertEqual(row.change_percent, Decimal("20"))
        self.assertEqual(row.classification_code, "0823")
        self.assertEqual(row.source_label, "PSX")
        self.assertTrue(response.context["market_partial"])

    def test_source_priority_changes_preferred_price(self):
        market_date = date(2026, 10, 8)
        self.add_pdf(market_date, price="100")
        self.add_psx(market_date, close="110")

        psx_first = self.client.get(self.url, {"date": market_date.isoformat()})
        psx_row = psx_first.context["market_rows"][0]
        self.assertEqual(psx_row.price, Decimal("110"))
        self.assertEqual(psx_row.source_label, "PSX")

        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        pdf_first = self.client.get(self.url, {"date": market_date.isoformat()})
        pdf_row = pdf_first.context["market_rows"][0]
        self.assertEqual(pdf_row.price, Decimal("100"))
        self.assertEqual(pdf_row.source_label, "PDF")

    def test_priority_falls_back_to_other_source_when_preferred_price_is_missing(self):
        market_date = date(2026, 10, 8)
        self.add_pdf(market_date, price=None)
        self.add_psx(market_date, close="110")
        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        row = response.context["market_rows"][0]
        self.assertEqual(row.price, Decimal("110"))
        self.assertEqual(row.source_label, "PSX")
        self.assertEqual(row.price_source["source"], "PSX")

    def test_futures_unknown_and_held_close_are_excluded(self):
        market_date = date(2026, 10, 8)
        self.add_psx(market_date, symbol="FUT", close="900", classification="40", instrument_type="stock_future")
        self.add_psx(market_date, symbol="UNK", close="50", classification="9999")
        self.add_psx(
            market_date,
            symbol="HELD",
            close="14",
            verified_close=False,
            verified_volume=False,
        )

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        symbols = {row.symbol for row in response.context["market_rows"]}
        self.assertNotIn("FUT", symbols)
        self.assertNotIn("UNK", symbols)
        self.assertNotIn("HELD", symbols)

    def test_partial_coverage_warning_and_empty_held_market_state(self):
        market_date = date(2026, 10, 9)
        self.add_psx(market_date, symbol="HELD", close="14", verified_close=False, verified_volume=False)
        self.add_psx(market_date, symbol="VALID", close="15")

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        self.assertTrue(response.context["market_available"])
        self.assertEqual(
            [row.symbol for row in response.context["market_rows"]],
            ["VALID"],
        )
        self.assertContains(response, "Partial-market statistics")

    def test_sector_charts_resolve_verified_codes_and_merge_pdf_and_psx_stocks(self):
        market_date = date(2026, 10, 9)
        self.add_pdf(market_date, symbol="PDF-BANK", sector="Commercial Banks")
        self.add_pdf(market_date, symbol="PDF-CEMENT", sector="Cement")
        self.add_psx(market_date, symbol="BANK-A", classification="0807")
        self.add_psx(market_date, symbol="BANK-B", classification="0807")
        self.add_psx(market_date, symbol="CEMENT-A", classification="0804")
        self.add_pdf(market_date, symbol="MERGED", sector="Cement")
        self.add_psx(market_date, symbol="MERGED", classification="0804")

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        counts = {sector["name"]: sector["count"] for sector in response.context["sector_data"]}
        self.assertEqual(counts["Commercial Banks"], 3)
        self.assertEqual(counts["Cement"], 3)
        self.assertEqual(response.context["sector_counts"], response.context["sector_data"])
        merged = next(row for row in response.context["market_rows"] if row.symbol == "MERGED")
        self.assertEqual(merged.sector, "Cement")
        self.assertEqual(merged.raw_sector, "Cement")
        self.assertEqual(merged.classification_code, "0804")
        self.assertContains(response, "Sector Frequency Map")
        self.assertContains(response, "Sector Frequency Heatmap")
        self.assertContains(response, "Commercial Banks")
        self.assertContains(response, "PSX code 0807")
        self.assertNotContains(response, "No sector data available.")

    def test_sector_charts_include_missing_change_rows_and_update_by_date(self):
        first_date = date(2026, 10, 8)
        second_date = date(2026, 10, 9)
        no_change = self.add_psx(first_date, symbol="NOCHANGE", classification="0826")
        payload = dict(no_change.source_payload)
        parsed = dict(payload["parsed_record"])
        parsed["verified_fields"] = []
        payload["parsed_record"] = parsed
        no_change.source_payload = payload
        no_change.save(update_fields=["source_payload"])
        self.add_psx(second_date, symbol="BANK", classification="0807")

        first_response = self.client.get(self.url, {"date": first_date.isoformat()})
        second_response = self.client.get(self.url, {"date": second_date.isoformat()})

        self.assertEqual(first_response.context["sector_data"][0]["name"], "Sugar & Allied Industries")
        self.assertIsNone(first_response.context["sector_data"][0]["avg_change"])
        self.assertEqual(second_response.context["sector_data"][0]["name"], "Commercial Banks")
        self.assertNotEqual(first_response.context["sector_data"], second_response.context["sector_data"])

    def test_missing_sector_is_explicitly_grouped_without_inventing_a_sector(self):
        market_date = date(2026, 10, 9)
        self.add_psx(market_date, symbol="NOSECTOR", classification="")

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        self.assertEqual(response.context["sector_data"][0]["name"], "Unclassified / missing")
        self.assertEqual(response.context["sector_data"][0]["count"], 1)

    def test_each_kpi_filters_the_table_using_summary_classifications(self):
        previous_date = date(2026, 10, 8)
        market_date = date(2026, 10, 9)
        self.add_psx(previous_date, symbol="EXISTING", close="10")
        self.add_psx(market_date, symbol="EXISTING", close="12")
        self.add_psx(market_date, symbol="UP", close="13")
        self.add_psx(market_date, symbol="DOWN", close="8")
        self.add_psx(market_date, symbol="FLAT", close="10")

        base_params = {"date": market_date.isoformat(), "page_size": "20", "page": "2"}
        cases = {
            "all": ({"DOWN", "EXISTING", "FLAT", "UP"}, 4),
            "up": ({"EXISTING", "UP"}, 2),
            "down": ({"DOWN"}, 1),
            "unchanged": ({"FLAT"}, 1),
            "new": ({"DOWN", "FLAT", "UP"}, 3),
        }
        for kpi, (symbols, count) in cases.items():
            with self.subTest(kpi=kpi):
                response = self.client.get(self.url, {**base_params, "kpi": kpi})
                self.assertEqual(response.context["active_kpi"], kpi)
                self.assertEqual(
                    {row.symbol for row in response.context["analytics_records"]},
                    symbols,
                )
                self.assertEqual(response.context["paginator"].count, count)
                self.assertEqual(response.context["total_stocks"], 4)
                self.assertEqual(response.context["new_entry_count"], 3)

        response = self.client.get(
            self.url,
            {
                **base_params,
                "q": "UP",
                "status": "NEW",
                "kpi": "up",
            },
        )
        up_url = response.context["kpi_querystrings"]["up"]
        self.assertIn(f"date={market_date.isoformat()}", up_url)
        self.assertIn("q=UP", up_url)
        self.assertIn("status=NEW", up_url)
        self.assertIn("page_size=20", up_url)
        self.assertNotIn("page=", up_url)
        self.assertContains(response, 'class="stat-card kpi-card is-active"')

    def test_market_analytics_pagination_and_decimal_presentation(self):
        market_date = date(2026, 10, 9)
        for index in range(55):
            self.add_psx(
                market_date,
                symbol=f"STK{index:02}",
                close="23.08",
                classification="0823",
            )

        for page_size, expected_rows in ((10, 10), (20, 20), (50, 50)):
            with self.subTest(page_size=page_size):
                response = self.client.get(
                    self.url,
                    {"date": market_date.isoformat(), "page_size": page_size},
                )
                self.assertEqual(len(response.context["analytics_records"]), expected_rows)
                self.assertEqual(response.context["paginator"].count, 55)

        self.add_pdf(
            market_date,
            symbol="FORMAT",
            price="23.08",
            change_percent="-5.371053710571",
            volume=1_234_567,
        )
        formatted = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "FORMAT"},
        )
        self.assertContains(formatted, "<td>23.08</td>")
        self.assertContains(formatted, "<td>-5.37%</td>")
        self.assertContains(formatted, ">1.23M</td>")

    def test_kpi_cards_are_accessible_links_and_load_scoped_styles(self):
        response = self.client.get(self.url)
        html = response.content.decode()

        self.assertContains(response, 'href="/static/css/market-analytics.css"')
        self.assertContains(response, 'id="overview"')
        for kpi in ("all", "up", "down", "unchanged", "new"):
            with self.subTest(kpi=kpi):
                self.assertIn(
                    f'href="{self.url}?{response.context["kpi_querystrings"][kpi]}"',
                    html.replace("&amp;", "&"),
                )
        self.assertIn('aria-current="true"', html)
