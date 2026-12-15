from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from scraper.models import ExtractedCompanyRecord, MarketRecord, MarketSnapshot, PDFDocument
from scraper.psx_downloader import source_url
from scraper.psx_import import PUBLICATION_POLICY

from .models import MarketDataSourcePriority


class CombinedCompanyAnalysisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="company-analysis-integration",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("company-analysis")

    def add_pdf(self, market_date, symbol="ABC", company_name="ABC PDF",
                price="10", sector="CEMENT", volume=100, report_time=None):
        pdf = PDFDocument.objects.create(
            name=f"PDF {market_date} {report_time or ''}",
            file=f"pdfs/company-analysis-{market_date}-{symbol}-{report_time or 'default'}.pdf",
            report_date=market_date,
            report_time=report_time,
            is_processed=True,
        )
        return ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            symbol=symbol,
            company_name=company_name,
            sector=sector,
            price=Decimal(price) if price is not None else None,
            change_value=Decimal("1"),
            change_percent=Decimal("2"),
            volume=volume,
        )

    def add_psx(self, market_date, symbol="ABC", close="12", *, company_name="ABC PSX",
                classification="0823", instrument_type="cash", verified_fields=None,
                volume=150, sector="", publication_status="PARTIALLY_VERIFIED",
                previous_close="10", units=None):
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
        fields = verified_fields or [
            "company_name", "open_price", "high_price", "low_price", "close_price", "volume",
        ]
        parsed = {
            "raw_fields": ["", symbol, classification, company_name],
            "verified_fields": ["previous_close"] if previous_close is not None else [],
            "previous_close": previous_close,
        }
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=company_name,
            sector=sector,
            open_price=Decimal("11") if "open_price" in fields else None,
            high_price=Decimal("13") if "high_price" in fields else None,
            low_price=Decimal("9") if "low_price" in fields else None,
            close_price=Decimal(close) if close is not None and "close_price" in fields else None,
            price=Decimal(close) if close is not None and "price" in fields else None,
            change_value=None,
            change_percent=None,
            volume=volume if "volume" in fields else None,
            is_validated=True,
            eligibility_status="VERIFIED",
            verified_fields=fields,
            units=units or {"price": "PKR_per_security_unit", "volume": "security_units"},
            instrument_type=instrument_type,
            source_payload={"parsed_record": parsed},
        )

    def set_priority(self, priority):
        MarketDataSourcePriority.objects.update_or_create(pk=1, defaults={"priority": priority})

    def test_pdf_only_company_keeps_existing_record_contract(self):
        market_date = date(2026, 10, 8)
        original = self.add_pdf(market_date, price="14")

        response = self.client.get(self.url)

        self.assertEqual(response.context["selected_date"], market_date)
        self.assertEqual(response.context["company"].pk, original.pk)
        self.assertEqual(response.context["company"].source_label, "PDF")
        self.assertIsNone(response.context["company"].open_price)
        self.assertIsNone(response.context["company"].close_price)

    def test_psx_only_company_exposes_verified_ohlc_volume_and_classification(self):
        market_date = date(2026, 10, 9)
        self.add_psx(market_date)

        response = self.client.get(self.url, {"q": "abc"})

        company = response.context["company"]
        self.assertEqual(company.source_label, "PSX")
        self.assertEqual(company.price, Decimal("12"))
        self.assertEqual(company.open_price, Decimal("11"))
        self.assertEqual(company.high_price, Decimal("13"))
        self.assertEqual(company.low_price, Decimal("9"))
        self.assertEqual(company.close_price, Decimal("12"))
        self.assertEqual(company.volume, 150)
        self.assertEqual(company.classification_code, "0823")
        self.assertContains(response, "<th>Open</th>")
        self.assertContains(response, "Code 0823")

    def test_source_priority_selects_one_price_and_keeps_fallback_provenance(self):
        market_date = date(2026, 10, 8)
        pdf = self.add_pdf(market_date, price="100")
        self.add_psx(market_date, close="110")

        psx_first = self.client.get(self.url, {"date": market_date.isoformat(), "q": "ABC"})
        self.assertEqual(psx_first.context["company"].price, Decimal("110"))
        self.assertEqual(psx_first.context["company"].source_label, "PSX")
        self.assertEqual(psx_first.context["company"].reported_price, Decimal("100"))
        self.assertEqual(psx_first.context["company"].field_sources["reported_price"]["source"], "PDF")

        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        pdf_first = self.client.get(self.url, {"date": market_date.isoformat(), "q": "ABC"})
        self.assertEqual(pdf_first.context["company"].price, Decimal("100"))
        self.assertEqual(pdf_first.context["company"].source_label, "PDF")
        self.assertEqual(pdf_first.context["company"].close_price, Decimal("110"))
        self.assertEqual(ExtractedCompanyRecord.objects.get(pk=pdf.pk).price, Decimal("100"))

    def test_company_and_date_switches_preserve_selection_and_exclude_future_history(self):
        older = date(2026, 10, 6)
        selected = date(2026, 10, 8)
        future = date(2026, 10, 9)
        self.add_pdf(older, price="8")
        self.add_pdf(selected, price="10")
        self.add_pdf(future, price="99")

        response = self.client.get(self.url, {"date": selected.isoformat(), "q": "ABC"})

        self.assertEqual(response.context["selected_date"], selected)
        self.assertEqual([row.market_date for row in response.context["history"]], [selected, older])
        self.assertEqual(
            [point["market_date"] for point in response.context["chart_points"]],
            [older, selected],
        )
        self.assertContains(response, f'<option value="{selected.isoformat()}" selected>')
        self.assertContains(response, f'name="date" value="{selected.isoformat()}"')

    def test_company_switch_keeps_date_and_history_pagination_keeps_context(self):
        selected = date(2026, 10, 9)
        for day in (
            date(2026, 10, 1),
            date(2026, 10, 2),
            date(2026, 10, 5),
            date(2026, 10, 6),
            date(2026, 10, 8),
            selected,
        ):
            self.add_pdf(day, symbol="ABC", price="10")
        for day in (
            date(2026, 9, 25),
            date(2026, 9, 26),
            date(2026, 9, 27),
            date(2026, 9, 28),
            date(2026, 9, 29),
            date(2026, 9, 30),
        ):
            self.add_pdf(day, symbol="ABC", price="10")
        self.add_pdf(selected, symbol="XYZ", company_name="Other Company", price="20")

        switched = self.client.get(self.url, {"date": selected.isoformat(), "q": "Other Company"})
        page_two = self.client.get(
            self.url,
            {"date": selected.isoformat(), "q": "ABC", "page": "2"},
        )

        self.assertEqual(switched.context["company"].symbol, "XYZ")
        self.assertEqual(switched.context["selected_date"], selected)
        self.assertEqual(page_two.context["history_page_obj"].number, 2)
        self.assertContains(page_two, f"date={selected.isoformat()}")
        self.assertContains(page_two, "q=ABC")
        twenty = self.client.get(
            self.url,
            {"date": selected.isoformat(), "q": "ABC", "page_size": "20"},
        )
        self.assertEqual(len(twenty.context["history_page_obj"].object_list), 12)
        self.assertEqual(twenty.context["history_paginator"].num_pages, 1)

    def test_held_unknown_and_derivative_records_do_not_enter_companies(self):
        market_date = date(2026, 10, 8)
        self.add_psx(market_date, symbol="VALID")
        self.add_psx(market_date, symbol="HELD", verified_fields=["company_name"])
        self.add_psx(market_date, symbol="UNKNOWN", classification="9999")
        self.add_psx(market_date, symbol="FUT", classification="40", instrument_type="stock_future")

        response = self.client.get(self.url, {"date": market_date.isoformat()})

        self.assertEqual(response.context["symbol_options"], ["VALID"])
        self.assertEqual(response.context["history_count"], 1)

    def test_live_suggestions_match_one_character_case_insensitively_on_selected_date(self):
        selected = date(2026, 10, 8)
        other_date = date(2026, 10, 9)
        self.add_pdf(selected, symbol="PDFCO", company_name="Cedar PDF Holdings")
        self.add_psx(selected, symbol="PSXCO", company_name="Crescent PSX Bank")
        self.add_pdf(selected, symbol="BOTH", company_name="Cedar PDF Duplicate")
        self.add_psx(selected, symbol="BOTH", company_name="Crescent PSX Duplicate")
        self.add_pdf(other_date, symbol="LATER", company_name="Cedar Later")
        self.add_psx(selected, symbol="FUTURE", company_name="Cedar Future",
                     classification="40", instrument_type="stock_future")
        self.add_psx(selected, symbol="HELD", company_name="Cedar Held",
                     verified_fields=["company_name"])

        response = self.client.get(self.url, {
            "live": "1",
            "q": "c",
            "date": selected.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        suggestions = response.json()["suggestions"]
        by_symbol = {item["symbol"]: item for item in suggestions}
        self.assertEqual(set(by_symbol), {"PDFCO", "PSXCO", "BOTH"})
        self.assertEqual(by_symbol["BOTH"]["company_name"], "Crescent PSX Duplicate")
        self.assertNotIn("LATER", by_symbol)
        self.assertNotIn("FUTURE", by_symbol)
        self.assertNotIn("HELD", by_symbol)

        partial = self.client.get(self.url, {
            "live": "1",
            "q": "rEsCeNt",
            "date": selected.isoformat(),
        })
        self.assertEqual(
            [item["symbol"] for item in partial.json()["suggestions"]],
            ["BOTH", "PSXCO"],
        )
        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        alternate_source_name = self.client.get(self.url, {
            "live": "1",
            "q": "cReScEnT",
            "date": selected.isoformat(),
        })
        self.assertEqual(
            [item["symbol"] for item in alternate_source_name.json()["suggestions"]],
            ["BOTH", "PSXCO"],
        )
        self.assertEqual(
            alternate_source_name.json()["suggestions"][0]["company_name"],
            "Cedar PDF Duplicate",
        )

    def test_live_suggestions_are_bounded_and_empty_query_has_no_results(self):
        market_date = date(2026, 10, 8)
        for number in range(10):
            self.add_pdf(
                market_date,
                symbol=f"CO{number:02}",
                company_name=f"Company {number}",
            )

        response = self.client.get(self.url, {
            "live": "1",
            "q": "co",
            "date": market_date.isoformat(),
        })
        empty = self.client.get(self.url, {
            "live": "1",
            "q": "",
            "date": market_date.isoformat(),
        })

        self.assertEqual(len(response.json()["suggestions"]), 8)
        self.assertEqual(empty.json()["suggestions"], [])

    def test_live_suggestions_are_ranked_by_symbol_and_company_name_match(self):
        market_date = date(2026, 10, 8)
        self.add_pdf(market_date, symbol="XXAB", company_name="Other company")
        self.add_pdf(market_date, symbol="NAME", company_name="Abacus industries")
        self.add_pdf(market_date, symbol="ABX", company_name="Other prefix company")
        self.add_pdf(market_date, symbol="AB", company_name="Exact symbol")
        self.add_psx(market_date, symbol="BOTH", company_name="Other company")
        self.add_pdf(market_date, symbol="OTHER", company_name="Company with AB inside")

        response = self.client.get(self.url, {
            "live": "1",
            "q": "ab",
            "date": market_date.isoformat(),
        })

        self.assertEqual(
            [item["symbol"] for item in response.json()["suggestions"]],
            ["AB", "ABX", "NAME", "XXAB", "OTHER"],
        )

    def test_live_suggestions_remain_permission_protected_and_template_uses_local_script(self):
        self.client.logout()
        self.assertEqual(
            self.client.get(self.url, {"live": "1", "q": "C"}).status_code,
            302,
        )

        self.client.force_login(self.staff)
        page = self.client.get(self.url)
        self.assertContains(page, 'id="company-analysis-search-form"')
        self.assertContains(page, 'aria-controls="company-analysis-suggestions"')
        self.assertContains(page, 'src="/static/js/company-analysis-search.js"')
        self.assertNotContains(page, "data-symbol-picker")
        self.assertContains(page, "max-height:16rem; overflow-y:auto")
        self.assertContains(page, "min-height:2.4rem")
        self.assertEqual(
            page.headers["Content-Security-Policy"].split(";")[1].strip(),
            "script-src 'self'",
        )

    def test_unavailable_explicit_date_is_not_replaced_by_latest(self):
        available = date(2026, 10, 8)
        unavailable = date(2026, 10, 7)
        self.add_pdf(available)

        response = self.client.get(self.url, {"date": unavailable.isoformat()})

        self.assertEqual(response.context["selected_date"], unavailable)
        self.assertFalse(response.context["selected_date_available"])
        self.assertContains(response, "No company data is available for the selected date.")
        self.assertContains(response, "(No eligible data)")

    def test_volume_only_psx_record_does_not_invent_a_price(self):
        market_date = date(2026, 10, 8)
        self.add_psx(
            market_date,
            symbol="VOL",
            close=None,
            verified_fields=["company_name", "volume"],
        )

        response = self.client.get(self.url, {"date": market_date.isoformat(), "q": "VOL"})

        self.assertIsNone(response.context["company"].price)
        self.assertIsNone(response.context["company"].close_price)
        self.assertEqual(response.context["company"].volume, 150)
        self.assertContains(response, ">-</div>")

    def test_company_analysis_remains_login_protected(self):
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
