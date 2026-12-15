from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

from django.contrib.auth import get_user_model
from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from scraper.models import ExtractedCompanyRecord, MarketRecord, MarketSnapshot, PDFDocument
from scraper.psx_downloader import source_url
from scraper.psx_import import PUBLICATION_POLICY

from .models import MarketDataSourcePriority


class PriceHistoryTableRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self._in_body = False
        self._body_seen = False
        self._in_row = False
        self._in_symbol = False
        self._symbol_parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "tbody" and not self._body_seen:
            self._in_body = True
            self._body_seen = True
        elif self._in_body and tag == "tr":
            self._in_row = True
            self._symbol_parts = []
        elif self._in_row and tag == "strong":
            self._in_symbol = True

    def handle_endtag(self, tag):
        if tag == "strong":
            self._in_symbol = False
        elif tag == "tr" and self._in_body:
            symbol = "".join(self._symbol_parts).strip()
            self.rows.append(symbol or None)
            self._in_row = False
        elif tag == "tbody" and self._in_body:
            self._in_body = False

    def handle_data(self, data):
        if self._in_symbol:
            self._symbol_parts.append(data)


class PriceHistoryScrollStructure(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__()
        self.stack = []
        self.price_history_table_scroll_states = []
        self.pagination_inside_scroll = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        in_scroll = any(is_scroll for _, is_scroll in self.stack)

        if tag == "table" and "price-history-table" in classes:
            self.price_history_table_scroll_states.append(in_scroll)
        if tag == "nav" and "pagination-controls" in classes and in_scroll:
            self.pagination_inside_scroll.append(True)

        if tag not in self.VOID_TAGS:
            self.stack.append((tag, tag == "div" and "market-table-scroll" in classes))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


class CombinedPriceHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="combined-price-history-staff",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("price-history")

    def add_pdf(self, market_date, symbol="ABC", price="10", *, volume=100,
                change_percent="1", report_time=None, name=None):
        pdf = PDFDocument.objects.create(
            name=name or f"PDF {market_date}",
            file=f"pdfs/price-history-{market_date}-{symbol}-{report_time or 'default'}.pdf",
            report_date=market_date,
            report_time=report_time,
            is_processed=True,
        )
        return ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            company_name=f"{symbol} Company",
            symbol=symbol,
            price=Decimal(price) if price is not None else None,
            change_percent=Decimal(change_percent) if change_percent is not None else None,
            volume=volume,
            sector="Test sector",
        )

    def psx_snapshot(self, market_date, *, publication_status="PARTIALLY_VERIFIED"):
        import_status = (
            "COMPLETE" if publication_status == "FULLY_VERIFIED"
            else "PENDING" if publication_status == "PARTIALLY_VERIFIED"
            else "FAILED" if publication_status == "FAILED"
            else "PENDING"
        )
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
                "import_status": import_status,
            },
        )
        return snapshot

    def add_psx(self, market_date, symbol="ABC", close="10", *, volume=100,
                verified_close=True, verified_volume=True, classification="0823",
                eligibility_status="VERIFIED", is_validated=True,
                publication_status="PARTIALLY_VERIFIED", price_unit="PKR_per_security_unit",
                volume_unit="security_units"):
        snapshot = self.psx_snapshot(market_date, publication_status=publication_status)
        fields = ["company_name"]
        if verified_close and close is not None:
            fields.append("close_price")
        if verified_volume and volume is not None:
            fields.append("volume")
        saved_close = Decimal(close) if verified_close and close is not None else None
        saved_volume = volume if verified_volume else None
        return MarketRecord.objects.create(
            snapshot=snapshot,
            symbol=symbol,
            company_name=f"{symbol} Company",
            close_price=saved_close,
            volume=saved_volume,
            is_validated=is_validated,
            eligibility_status=eligibility_status,
            verified_fields=fields,
            units={"price": price_unit, "volume": volume_unit},
            instrument_type="cash",
            source_payload={
                "parsed_record": {
                    "raw_fields": ["", symbol, classification, f"{symbol} Company"],
                },
            },
        )

    def set_priority(self, priority):
        MarketDataSourcePriority.objects.update_or_create(
            pk=1,
            defaults={"priority": priority},
        )

    def get_page(self, params=None):
        response = self.client.get(self.url, params or {})
        self.assertEqual(response.status_code, 200)
        return response

    def row(self, response, symbol="ABC"):
        return next(row for row in response.context["rows"] if row["symbol"] == symbol)

    def rendered_symbols(self, response):
        parser = PriceHistoryTableRows()
        parser.feed(response.content.decode())
        return [symbol for symbol in parser.rows if symbol]

    def test_pdf_only_dates_default_to_latest_and_preserve_saved_values(self):
        older = date(2026, 10, 6)
        latest = date(2026, 10, 8)
        self.add_pdf(older, price="10", volume=120, change_percent="2.5")
        self.add_pdf(latest, price="12", volume=150, change_percent="3.5")

        response = self.get_page()
        row = self.row(response)

        self.assertEqual(response.context["available_dates"], [latest, older])
        self.assertEqual(response.context["selected_date"], latest)
        self.assertEqual(response.context["report_dates"], [latest, older])
        self.assertEqual(row["metrics"][0]["price"], Decimal("12"))
        self.assertEqual(row["metrics"][0]["volume"], 150)
        self.assertEqual(row["metrics"][0]["change_percent"], Decimal("20"))
        self.assertEqual(row["metrics"][1]["change_percent"], Decimal("2.5"))
        self.assertEqual(row["metrics"][0]["source"], "PDF")
        self.assertEqual(response.context["momentum_scores"][0]["score"], Decimal("11.25"))

    def test_published_partial_psx_dates_are_available_and_selected_by_market_date(self):
        older = date(2026, 10, 8)
        latest = date(2026, 10, 9)
        self.add_psx(older, close="10")
        self.add_psx(latest, close="11")

        response = self.get_page({"date": older.isoformat()})

        self.assertEqual(response.context["available_dates"], [latest, older])
        self.assertEqual(response.context["selected_date"], older)
        self.assertEqual(response.context["report_dates"], [older])
        self.assertEqual(self.row(response)["metrics"][0]["price"], Decimal("10"))
        self.assertEqual(self.row(response)["metrics"][0]["source"], "PSX")
        self.assertContains(response, "PSX price")

    def test_date_deduplication_priority_and_source_fallback(self):
        market_date = date(2026, 10, 8)
        self.add_pdf(market_date, symbol="BOTH", price="100", volume=20)
        self.add_pdf(market_date, symbol="PDFONLY", price="30", volume=10)
        self.add_psx(market_date, symbol="BOTH", close="110", volume=25)
        self.add_psx(market_date, symbol="PSXONLY", close="40", volume=15)

        psx_first = self.get_page({"date": market_date.isoformat()})
        self.assertEqual(psx_first.context["available_dates"], [market_date])
        self.assertEqual(psx_first.context["total_symbols"], 3)
        self.assertEqual(self.row(psx_first, "BOTH")["metrics"][0]["price"], Decimal("110"))
        self.assertEqual(self.row(psx_first, "BOTH")["metrics"][0]["source"], "PSX")
        self.assertEqual(self.row(psx_first, "PDFONLY")["metrics"][0]["source"], "PDF")

        self.set_priority(MarketDataSourcePriority.Priority.PDF_FIRST)
        pdf_first = self.get_page({"date": market_date.isoformat()})
        self.assertEqual(self.row(pdf_first, "BOTH")["metrics"][0]["price"], Decimal("100"))
        self.assertEqual(self.row(pdf_first, "BOTH")["metrics"][0]["source"], "PDF")
        self.assertEqual(self.row(pdf_first, "PSXONLY")["metrics"][0]["source"], "PSX")

    def test_pending_failed_unknown_and_unverified_psx_values_do_not_supply_dates(self):
        available = date(2026, 10, 8)
        pending = date(2026, 10, 9)
        failed = date(2026, 10, 12)
        unknown = date(2026, 10, 13)
        unverified = date(2026, 10, 14)
        self.add_psx(available, close="10")
        self.add_psx(pending, close="11", publication_status="PENDING")
        self.add_psx(failed, close="12", publication_status="FAILED")
        self.add_psx(unknown, close="13", classification="40")
        held = self.add_psx(unverified, close="14", verified_close=False)
        MarketRecord.objects.filter(pk=held.pk).update(
            close_price=Decimal("14"),
            verified_fields=["company_name"],
        )

        response = self.get_page()

        self.assertEqual(response.context["available_dates"], [available])
        self.assertEqual(self.row(response)["metrics"][0]["price"], Decimal("10"))

    def test_window_uses_five_previous_available_dates_and_not_a_future_date(self):
        dates = [
            date(2026, 10, 1),
            date(2026, 10, 5),
            date(2026, 10, 8),
            date(2026, 10, 12),
            date(2026, 10, 13),
            date(2026, 10, 14),
        ]
        for index, market_date in enumerate(dates):
            self.add_pdf(market_date, price=str(index + 1), change_percent=None)

        response = self.get_page({"date": dates[-2].isoformat()})

        self.assertEqual(
            response.context["report_dates"],
            [dates[4], dates[3], dates[2], dates[1], dates[0]],
        )
        self.assertNotIn(dates[-1], response.context["report_dates"])
        self.assertEqual(len(self.row(response)["metrics"]), 5)

    def test_changes_use_comparable_close_values_and_missing_values_stay_empty(self):
        older = date(2026, 10, 6)
        middle = date(2026, 10, 8)
        latest = date(2026, 10, 9)
        self.add_psx(older, symbol="ABC", close="100")
        self.add_pdf(middle, symbol="OTHER", price="8", change_percent=None)
        self.add_pdf(latest, symbol="ABC", price="110", change_percent="99")
        self.add_psx(older, symbol="ZERO", close="0")
        self.add_pdf(latest, symbol="ZERO", price="5", change_percent="99")

        response = self.get_page({"date": latest.isoformat()})
        abc = self.row(response, "ABC")["metrics"]
        zero = self.row(response, "ZERO")["metrics"]

        self.assertEqual(abc[0]["change_value"], Decimal("10"))
        self.assertEqual(abc[0]["change_percent"], Decimal("10"))
        self.assertEqual(abc[0]["change_basis"], f"Compared with {older.isoformat()} close")
        self.assertIsNone(abc[1]["price"])
        self.assertIsNone(abc[1]["change_percent"])
        self.assertEqual(zero[0]["change_value"], Decimal("5"))
        self.assertIsNone(zero[0]["change_percent"])
        self.assertNotEqual(zero[0]["change_percent"], Decimal("0"))

    def test_psx_volume_requires_verified_security_units_and_pagination_keeps_date(self):
        older = date(2026, 10, 6)
        selected = date(2026, 10, 8)
        self.add_pdf(selected, symbol="ABC", price="12", volume=500)
        psx = self.add_psx(
            selected,
            symbol="ABC",
            close="13",
            verified_volume=False,
        )
        MarketRecord.objects.filter(pk=psx.pk).update(volume=999)
        self.add_psx(selected, symbol="HELD", close="14", verified_volume=False)
        self.add_psx(
            selected,
            symbol="BADUNIT",
            close="15",
            volume_unit="shares",
        )
        for index in range(11):
            self.add_pdf(selected, symbol=f"S{index:02}", price="10", volume=100)
        self.add_pdf(older, symbol="ABC", price="11", volume=450)

        first_page = self.get_page({"date": selected.isoformat()})
        self.assertIsNone(self.row(first_page)["metrics"][0]["volume"])
        self.assertEqual(self.row(first_page, "S00")["metrics"][0]["volume"], 100)
        self.assertIsNone(self.row(first_page, "HELD")["metrics"][0]["volume"])
        self.assertIsNone(self.row(first_page, "BADUNIT")["metrics"][0]["volume"])
        response = self.get_page({"date": selected.isoformat(), "page": "2"})

        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertContains(response, f"date={selected.isoformat()}&amp;page=1&amp;page_size=10")
        self.assertContains(response, 'aria-label="Page 2, current page"')

    def test_selected_page_size_controls_rendered_price_history_rows(self):
        market_date = date(2026, 10, 8)
        expected_symbols = [f"S{index:03}" for index in range(65)]
        for symbol in expected_symbols:
            self.add_pdf(market_date, symbol=symbol)

        params = {"date": market_date.isoformat()}
        first_page = self.get_page(params)
        second_page = self.get_page({**params, "page": 2})
        last_page = self.get_page({**params, "page": 7})
        twenty_per_page = self.get_page({**params, "page_size": 20})
        fifty_per_page = self.get_page({**params, "page_size": 50})

        self.assertEqual(first_page.context["pagination_page_size"], 10)
        self.assertEqual(len(self.rendered_symbols(first_page)), 10)
        self.assertEqual(self.rendered_symbols(first_page), expected_symbols[:10])
        self.assertEqual(len(self.rendered_symbols(second_page)), 10)
        self.assertEqual(self.rendered_symbols(second_page), expected_symbols[10:20])
        self.assertContains(second_page, "Showing <strong>11–20</strong> of <strong>65</strong> records", html=True)
        self.assertEqual(self.rendered_symbols(last_page), expected_symbols[60:])
        self.assertContains(last_page, "Showing <strong>61–65</strong> of <strong>65</strong> records", html=True)

        collected_symbols = []
        for page_number in range(1, 8):
            page = self.get_page({**params, "page": page_number})
            collected_symbols.extend(self.rendered_symbols(page))
        self.assertEqual(collected_symbols, expected_symbols)

        self.assertEqual(len(self.rendered_symbols(twenty_per_page)), 20)
        self.assertEqual(self.rendered_symbols(twenty_per_page), expected_symbols[:20])
        self.assertEqual(twenty_per_page.context["pagination_page_size"], 20)
        self.assertEqual(twenty_per_page.context["page_obj"].number, 1)
        self.assertContains(twenty_per_page, 'name="page" value="1"')
        self.assertEqual(len(self.rendered_symbols(fifty_per_page)), 50)
        self.assertEqual(self.rendered_symbols(fifty_per_page), expected_symbols[:50])
        self.assertEqual(fifty_per_page.context["pagination_page_size"], 50)
        self.assertEqual(fifty_per_page.context["page_obj"].number, 1)
        layout = PriceHistoryScrollStructure()
        layout.feed(fifty_per_page.content.decode())
        self.assertEqual(layout.price_history_table_scroll_states, [True])
        self.assertFalse(layout.pagination_inside_scroll)
        self.assertContains(
            fifty_per_page,
            'href="/static/css/market-table-scroll.v1.css"',
        )

        empty_page = self.get_page({"date": "2026-10-09"})
        self.assertEqual(self.rendered_symbols(empty_page), [])
        self.assertEqual(empty_page.context["paginator"].count, 0)
        self.assertContains(empty_page, "Showing <strong>0–0</strong> of <strong>0</strong> records", html=True)

    def test_live_search_suggests_eligible_pdf_and_psx_companies_and_filters_exact_selection(self):
        market_date = date(2026, 10, 8)
        symbols = ["A", "AB", "AC", "AD", "AE", "AF", "AG", "AH", "AI", "AJ"]
        for index, symbol in enumerate(symbols):
            if index % 2:
                record = self.add_psx(market_date, symbol=symbol)
            else:
                record = self.add_pdf(market_date, symbol=symbol)
            if symbol == "AB":
                record.company_name = "Alpha Prefix PSX"
                record.save(update_fields=["company_name"])

        pdf_name_match = self.add_pdf(market_date, symbol="XA")
        pdf_name_match.company_name = "Alpha Industries PDF"
        pdf_name_match.save(update_fields=["company_name"])
        pdf_alias = self.add_pdf(market_date, symbol="AB")
        pdf_alias.company_name = "Legacy PDF Alias"
        pdf_alias.save(update_fields=["company_name"])
        psx_name_match = self.add_psx(market_date, symbol="BX")
        psx_name_match.company_name = "Mega Alpha Holdings PSX"
        psx_name_match.save(update_fields=["company_name"])
        held = self.add_psx(
            market_date,
            symbol="HOLD",
            eligibility_status="PENDING",
        )
        held.company_name = "Alpha Pending"
        held.save(update_fields=["company_name"])
        derivative = self.add_psx(market_date, symbol="FUTURE", classification="40")
        derivative.company_name = "Alpha Futures"
        derivative.save(update_fields=["company_name"])

        one_character = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "a", "live": "1"},
            HTTP_ACCEPT="application/json",
        )
        suggestions = one_character.json()["suggestions"]
        self.assertEqual(len(suggestions), 8)
        self.assertEqual(
            [item["symbol"] for item in suggestions],
            ["A", "AB", "AC", "AD", "AE", "AF", "AG", "AH"],
        )

        company_matches = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "aLpH", "live": "1"},
            HTTP_ACCEPT="application/json",
        ).json()["suggestions"]
        self.assertEqual(
            [(item["symbol"], item["company_name"]) for item in company_matches],
            [
                ("AB", "Alpha Prefix PSX"),
                ("XA", "Alpha Industries PDF"),
                ("BX", "Mega Alpha Holdings PSX"),
            ],
        )
        legacy_name_match = self.client.get(
            self.url,
            {"date": market_date.isoformat(), "q": "legacy", "live": "1"},
            HTTP_ACCEPT="application/json",
        ).json()["suggestions"]
        self.assertEqual(
            legacy_name_match,
            [{"symbol": "AB", "company_name": "Alpha Prefix PSX"}],
        )

        selected = self.get_page({
            "date": market_date.isoformat(),
            "q": "AB",
            "selected_symbol": "AB",
        })
        self.assertEqual(self.rendered_symbols(selected), ["AB"])
        self.assertEqual(selected.context["selected_date"], market_date)
        self.assertEqual(selected.context["paginator"].count, 1)
        search_form = selected.content.decode().split(
            'id="price-history-search-form"', 1
        )[1].split("</form>", 1)[0]
        self.assertNotIn('name="page"', search_form)
        self.assertIn('name="selected_symbol" value="AB"', search_form)
        self.assertIn('name="page_size" value="10"', search_form)

        cleared = self.get_page({
            "date": market_date.isoformat(),
            "page_size": 20,
        })
        self.assertEqual(cleared.context["paginator"].count, 12)
        self.assertEqual(len(self.rendered_symbols(cleared)), 12)
        self.assertContains(selected, 'src="/static/js/price-history-search.js"')
        self.assertContains(selected, 'aria-controls="price-history-suggestions"')
        self.assertContains(selected, 'name="date" value="2026-10-08"')

    def test_search_template_and_external_script_keep_accessible_interactions(self):
        response = self.get_page()
        self.assertContains(response, 'src="/static/js/price-history-search.js"')
        self.assertContains(response, 'aria-autocomplete="list"')
        self.assertContains(response, 'aria-haspopup="listbox"')

        script = Path(settings.BASE_DIR, "static", "js", "price-history-search.js").read_text(
            encoding="utf-8"
        )
        for expected in (
            "setTimeout(() => loadSuggestions(query), 300)",
            "currentRequest !== requestSequence",
            'event.key === "ArrowDown"',
            'event.key === "ArrowUp"',
            'event.key === "Escape"',
            'event.key === "Enter"',
            'suggestionList.addEventListener("click"',
            "form.requestSubmit()",
            'credentials: "same-origin"',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, script)

    def test_valid_unavailable_date_is_not_replaced_by_a_newer_date(self):
        latest = date(2026, 10, 9)
        unavailable = date(2026, 10, 8)
        self.add_pdf(latest, price="10")

        response = self.get_page({"date": unavailable.isoformat()})

        self.assertEqual(response.context["selected_date"], unavailable)
        self.assertFalse(response.context["selected_date_available"])
        self.assertEqual(response.context["report_dates"], [])
        self.assertContains(response, "No eligible data")
