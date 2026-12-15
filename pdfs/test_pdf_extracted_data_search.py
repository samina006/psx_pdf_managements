from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from scraper.models import ExtractedCompanyRecord, PDFDocument


class PDFExtractedDataLiveSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="pdf-detail-search-staff",
            is_staff=True,
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.pdf = self.create_pdf("Selected report")
        self.url = reverse("extracted-data", args=[self.pdf.pk])

    def create_pdf(self, name):
        return PDFDocument.objects.create(
            name=name,
            file=f"pdfs/{name.replace(' ', '_')}.pdf",
            report_date=date(2026, 10, 8),
            is_processed=True,
        )

    def add_record(self, pdf, symbol, company_name, sector, **values):
        return ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            symbol=symbol,
            company_name=company_name,
            sector=sector,
            **values,
        )

    def test_one_character_symbol_company_sector_and_case_insensitive_search(self):
        self.add_record(self.pdf, "AGP", "Alpha Industries", "Banking")
        self.add_record(self.pdf, "AGHA", "Alpha Holdings", "Pharmaceuticals")
        self.add_record(self.pdf, "GLOB", "Global Ventures", "Energy")
        self.add_record(self.pdf, "BETA", "Beta Bank", "Finance")
        self.add_record(self.pdf, "MNO", "No Letters", "Other")

        one_character = self.client.get(self.url, {"live": "1", "q": "a"}).json()
        partial_symbol = self.client.get(self.url, {"live": "1", "q": "ag"}).json()
        company = self.client.get(self.url, {"live": "1", "q": "gLoBaL"}).json()
        sector_and_company = self.client.get(self.url, {"live": "1", "q": "bank"}).json()

        self.assertEqual(one_character["count"], 4)
        self.assertEqual(
            {item["symbol"] for item in one_character["suggestions"]},
            {"AGP", "AGHA", "GLOB", "BETA"},
        )
        self.assertEqual(
            {item["symbol"] for item in partial_symbol["suggestions"]},
            {"AGP", "AGHA"},
        )
        self.assertEqual(company["suggestions"][0]["company_name"], "Global Ventures")
        self.assertEqual(
            {item["symbol"] for item in sector_and_company["suggestions"]},
            {"AGP", "BETA"},
        )

    def test_live_suggestions_are_bounded_and_results_are_pdf_scoped(self):
        for number in range(12):
            self.add_record(self.pdf, f"SER{number:02d}", f"Search Company {number}", "Test")
        other_pdf = self.create_pdf("Other report")
        self.add_record(other_pdf, "SER99", "Search Company Outside", "Test")

        response = self.client.get(self.url, {
            "live": "1",
            "q": "Search Company",
            "page": "2",
        })
        payload = response.json()

        self.assertEqual(payload["count"], 12)
        self.assertEqual(payload["page"], 1)
        self.assertEqual(payload["num_pages"], 2)
        self.assertEqual(len(payload["suggestions"]), 8)
        self.assertNotContains(response, "Search Company Outside")
        self.assertIn("page=2", payload["html"])
        self.assertIn("q=Search%20Company", payload["html"])
        self.assertIn('name="page" value="1"', payload["html"])

        twenty = self.client.get(self.url, {"q": "Search Company", "page_size": "20"})
        self.assertEqual(len(twenty.context["page_obj"].object_list), 12)
        self.assertEqual(twenty.context["paginator"].num_pages, 1)
        self.assertContains(twenty, 'name="page" value="1"')
        self.assertContains(twenty, '<option value="20" selected>20 / page</option>')

    def test_live_search_updates_existing_table_values_and_empty_state(self):
        self.add_record(
            self.pdf,
            "AGP",
            "Alpha Industries",
            "Banking",
            price=Decimal("12.34"),
            change_value=Decimal("-1.25"),
            change_percent=Decimal("-9.20"),
            volume=123456,
        )
        found = self.client.get(self.url, {"live": "1", "q": "AGP"})
        empty = self.client.get(self.url, {"live": "1", "q": "NoSuchCompany"})

        self.assertEqual(found.json()["count"], 1)
        self.assertContains(found, "12.34")
        self.assertContains(found, "-1.25")
        self.assertContains(found, "-9.20")
        self.assertContains(found, "123456")
        self.assertEqual(empty.json()["count"], 0)
        self.assertEqual(empty.json()["suggestions"], [])
        self.assertContains(empty, "No extracted records match your search.")

    def test_live_search_get_is_read_only_and_preserves_combined_return_context(self):
        for number in range(12):
            self.add_record(self.pdf, f"HIS{number:02d}", f"History Match {number}", "Records")
        params = {
            "live": "1",
            "q": "History Match",
            "from": "market-data-scraper",
            "source": "pdf",
            "q_history": "Annual",
            "date": "2026-10-08",
            "history_page": "2",
        }
        before_count = ExtractedCompanyRecord.objects.count()

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url, params)
        regular_page = self.client.get(self.url, {key: value for key, value in params.items() if key != "live"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 12)
        self.assertContains(regular_page, "Back to Market Data Scraper")
        self.assertIn("from=market-data-scraper", response.json()["html"])
        self.assertIn("q_history=Annual", response.json()["html"])
        self.assertIn("date=2026-10-08", response.json()["html"])
        self.assertIn("history_page=2", response.json()["html"])
        self.assertEqual(ExtractedCompanyRecord.objects.count(), before_count)
        writes = [
            query["sql"]
            for query in queries
            if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))
        ]
        self.assertEqual(writes, [])

    def test_live_search_requires_existing_pdf_detail_permission(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url, {"live": "1", "q": "AG"}).status_code, 302)

        stranger = get_user_model().objects.create_user(username="pdf-detail-search-stranger")
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(self.url, {"live": "1", "q": "AG"}).status_code, 403)

    def test_search_template_loads_live_search_script_compatible_with_csp(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'aria-autocomplete="list"')
        self.assertContains(response, 'aria-controls="extracted-record-suggestions"')
        self.assertContains(response, 'src="/static/js/extracted-data-search.js"')
        self.assertEqual(response.headers["Content-Security-Policy"].split(";")[1].strip(), "script-src 'self'")
        self.assertNotContains(response, '<button class="sr-only" type="submit">Apply search</button>')
        self.assertContains(response, "id=\"clear-extracted-search\"")
        self.assertContains(response, "width:340px; max-width:360px; min-width:280px")
