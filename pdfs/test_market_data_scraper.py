"""Focused tests for the separate Market Data Scraper landing page."""
from datetime import date, datetime, timezone
from html.parser import HTMLParser
import unittest

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from .models import ClientCompany, MarketDataSourcePriority, ModulePermission
from scraper.models import (
    ExtractedCompanyRecord,
    MarketRecord,
    MarketSnapshot,
    PDFDocument,
)
from scraper.psx_downloader import source_url
from scraper import psx_downloader
from scraper.psx_service import scrape_and_import_psx


class FormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.upload_form_count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "form":
            if dict(attrs).get("enctype") == "multipart/form-data":
                self.upload_form_count += 1


class MarketDataScraperPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("scraper-hub-staff", is_staff=True)
        cls.allowed_user = get_user_model().objects.create_user("scraper-hub-allowed")
        company = ClientCompany.objects.create(user=cls.allowed_user, company_name="Allowed")
        ModulePermission.objects.create(company=company, module="pdf_management", can_view=True)
        cls.denied_user = get_user_model().objects.create_user("scraper-hub-denied")

    def test_page_shows_two_independent_existing_workflows(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("market-data-scraper"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Market Data Scraper")
        self.assertContains(response, "PSX Scraper")
        self.assertContains(response, "PDF Scraper")
        self.assertContains(response, "Scrape &amp; Import")
        self.assertContains(response, "Market date")
        self.assertContains(response, "duplicate-file protection")
        self.assertContains(response, 'class="grid grid-2"')

        forms = FormParser()
        forms.feed(response.content.decode())
        self.assertEqual(forms.upload_form_count, 2)

    def test_sidebar_keeps_only_combined_market_data_scraper_item(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("market-data-scraper"))

        self.assertContains(response, "Market Data Scraper")
        self.assertContains(
            response,
            'class="nav-link active" href="' + reverse("market-data-scraper") + '"',
        )
        self.assertNotContains(response, ">PDF Management</span>")
        self.assertNotContains(response, ">PSX Scraper</span>")
        self.assertNotContains(response, 'href="' + reverse("pdf-management") + '"')

    def test_detail_back_navigation_uses_combined_history_and_preserves_filters(self):
        self.client.force_login(self.staff)
        pdf = PDFDocument.objects.create(
            name="October Report",
            file="pdfs/october-report.pdf",
            report_date=date(2026, 10, 8),
            is_processed=True,
        )
        snapshot = MarketSnapshot.objects.create(
            market_date=date(2026, 10, 8),
            source=MarketSnapshot.Source.PSX,
            source_key="psx:2026-10-08",
            source_url=source_url(date(2026, 10, 8)),
            checksum="a" * 64,
            publication_status="PARTIALLY_VERIFIED",
            import_status="COMPLETE",
        )
        params = "from=market-data-scraper&source=pdf&q_history=October&date=2026-10-08&history_page=2"

        pdf_response = self.client.get(reverse("extracted-data", args=[pdf.pk]) + "?" + params)
        psx_params = params.replace("source=pdf", "source=psx")
        psx_response = self.client.get(reverse("psx-scraped-data", args=[snapshot.pk]) + "?" + psx_params)

        combined_url = reverse("market-data-scraper") + "?source=pdf&q=October&date=2026-10-08&history_page=2#import-history"
        psx_url = combined_url.replace("source=pdf", "source=psx")
        self.assertContains(pdf_response, "Back to Market Data Scraper")
        self.assertEqual(pdf_response.context["back_url"], combined_url)
        self.assertContains(psx_response, "Back to Market Data Scraper")
        self.assertEqual(psx_response.context["back_url"], psx_url)

    def test_direct_detail_urls_keep_original_back_behavior(self):
        self.client.force_login(self.staff)
        pdf = PDFDocument.objects.create(
            name="Direct PDF",
            file="pdfs/direct.pdf",
            is_processed=True,
        )
        snapshot = MarketSnapshot.objects.create(
            market_date=date(2026, 10, 9),
            source=MarketSnapshot.Source.PSX,
            source_key="psx:2026-10-09",
            source_url=source_url(date(2026, 10, 9)),
            checksum="b" * 64,
            publication_status="PARTIALLY_VERIFIED",
            import_status="COMPLETE",
        )

        pdf_response = self.client.get(reverse("extracted-data", args=[pdf.pk]))
        psx_response = self.client.get(reverse("psx-scraped-data", args=[snapshot.pk]))

        self.assertContains(pdf_response, "Back to uploads")
        self.assertContains(pdf_response, reverse("pdf-management"))
        self.assertContains(psx_response, "Back to scraper")
        self.assertContains(psx_response, reverse("psx-market-import"))

    def test_external_or_untrusted_return_marker_is_rejected(self):
        self.client.force_login(self.staff)
        pdf = PDFDocument.objects.create(
            name="External Test",
            file="pdfs/external.pdf",
            is_processed=True,
        )

        response = self.client.get(
            reverse("extracted-data", args=[pdf.pk])
            + "?from=https://evil.example&return_to=https://evil.example"
        )

        self.assertContains(response, reverse("pdf-management"))
        self.assertNotContains(response, "evil.example")

    def test_hub_requires_existing_pdf_management_view_permission(self):
        url = reverse("market-data-scraper")
        self.assertEqual(self.client.get(url).status_code, 302)

        self.client.force_login(self.denied_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(self.allowed_user)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_existing_scraper_routes_and_navigation_remain_available(self):
        self.client.force_login(self.staff)
        hub = self.client.get(reverse("market-data-scraper"))
        self.assertContains(hub, 'href="' + reverse("market-data-scraper") + '"')
        self.assertNotContains(hub, ">PDF Management</span>")
        self.assertNotContains(hub, ">PSX Scraper</span>")

        self.assertEqual(self.client.get(reverse("psx-market-import")).status_code, 200)
        self.assertEqual(self.client.get(reverse("pdf-management")).status_code, 200)


class PSXScheduledServiceCompatibilityTests(TestCase):
    def test_service_downloads_once_and_passes_exact_payload_to_importer(self):
        payload = b"exact-source-bytes"
        importer = SimpleNamespace(success=True)
        download = patch("scraper.psx_service.psx_downloader.download",
                         return_value=payload)

        with download as download_mock, patch(
            "scraper.psx_service.import_psx_market_summary",
            return_value=importer,
        ) as import_mock:
            result = scrape_and_import_psx(date(2026, 11, 1))

        self.assertIs(result, importer)
        download_mock.assert_called_once()
        import_mock.assert_called_once_with(
            date(2026, 11, 1),
            payload=payload,
            commit=True,
            publish_partial=True,
            include_preview=True,
        )


class InlinePSXWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("inline-psx-staff", is_staff=True)
        cls.viewer = get_user_model().objects.create_user("inline-psx-viewer")
        cls.allowed = get_user_model().objects.create_user("inline-psx-allowed")
        company = ClientCompany.objects.create(user=cls.allowed, company_name="Inline Allowed")
        ModulePermission.objects.create(company=company, module="pdf_management", can_view=True)

    def setUp(self):
        cache.clear()
        self.url = reverse("market-data-scraper")
        self.day = date(2026, 11, 1)
        self.import_result = SimpleNamespace(
            success=True,
            status="PARTIALLY_VERIFIED",
            reason_codes=[],
            summary=lambda: {
                "success": True,
                "status": "PARTIALLY_VERIFIED",
                "market_date": "2026-11-01",
            },
        )
        self.failed_result = SimpleNamespace(
            success=False,
            status="FAILED",
            reason_codes=["UNSUPPORTED_OR_INVALID_SOURCE"],
            summary=lambda: {
                "success": False,
                "status": "FAILED",
                "reason_codes": ["UNSUPPORTED_OR_INVALID_SOURCE"],
            },
        )

    def test_single_click_scrape_import_redirects_to_history(self):
        self.client.force_login(self.staff)
        with patch("pdfs.market_data_scraper_views.scrape_and_import_psx",
                   return_value=self.import_result) as run:
            response = self.client.post(self.url, {
                "action": "psx_import",
                "market_date": str(self.day),
            })

        self.assertEqual(response.status_code, 302)
        self.assertIn("#import-history", response["Location"])
        self.assertIn("source=psx", response["Location"])
        run.assert_called_once()

    def test_single_click_failure_returns_clear_message(self):
        self.client.force_login(self.staff)
        with patch("pdfs.market_data_scraper_views.scrape_and_import_psx",
                   return_value=self.failed_result):
            response = self.client.post(self.url, {
                "action": "psx_import",
                "market_date": str(self.day),
            }, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "UNSUPPORTED_OR_INVALID_SOURCE")

    def test_download_failure_is_reported_without_writes(self):
        self.client.force_login(self.staff)
        with patch("pdfs.market_data_scraper_views.scrape_and_import_psx",
                   side_effect=psx_downloader.PSXError("HTTP 404: market date unavailable")):
            response = self.client.post(self.url, {
                "action": "psx_import",
                "market_date": str(self.day),
            })

        self.assertEqual(response.status_code, 502)
        self.assertEqual(MarketSnapshot.objects.count(), 0)

    def test_403_download_failure_is_friendly_and_does_not_write(self):
        self.client.force_login(self.staff)
        denied = psx_downloader.PSXError(
            "PSX denied direct download (HTTP 403). No market data was changed; "
            "upload an officially obtained .Z archive instead.",
            reason_code="PSX_ACCESS_DENIED",
        )
        with patch("pdfs.market_data_scraper_views.scrape_and_import_psx", side_effect=denied):
            response = self.client.post(self.url, {
                "action": "psx_import",
                "market_date": str(self.day),
            })

        self.assertEqual(response.status_code, 502)
        self.assertContains(response, "No market data was changed", status_code=502)
        self.assertEqual(MarketSnapshot.objects.count(), 0)

    def test_official_archive_upload_reuses_import_validation(self):
        self.client.force_login(self.staff)
        archive = SimpleUploadedFile("official.Z", b"PK\x03\x04test", content_type="application/octet-stream")
        with patch("pdfs.market_data_scraper_views.scrape_and_import_psx",
                   return_value=self.import_result) as run:
            response = self.client.post(self.url, {
                "action": "psx_archive_upload",
                "market_date": str(self.day),
                "archive": archive,
            })

        self.assertEqual(response.status_code, 200)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["payload"][:4], b"PK\x03\x04")

    def test_single_click_authorization_and_csrf(self):
        self.client.force_login(self.allowed)
        response = self.client.post(self.url, {
            "action": "psx_import",
            "market_date": str(self.day),
        })
        self.assertEqual(response.status_code, 403)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        rejected = csrf_client.post(self.url, {
            "action": "psx_import",
            "market_date": str(self.day),
        })
        self.assertEqual(rejected.status_code, 403)


class MarketDataSourcePriorityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("priority-staff", is_staff=True)
        cls.viewer = get_user_model().objects.create_user("priority-viewer")
        company = ClientCompany.objects.create(user=cls.viewer, company_name="Priority Viewer")
        ModulePermission.objects.create(company=company, module="pdf_management", can_view=True)

    def setUp(self):
        self.url = reverse("market-data-scraper")

    def test_default_is_psx_first_without_creating_a_setting(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current_priority"],
                         MarketDataSourcePriority.Priority.PSX_FIRST)
        self.assertEqual(response.context["current_priority_label"], "PSX Scraper First")
        self.assertEqual(response.context["priority_form"].initial["priority"],
                         MarketDataSourcePriority.Priority.PSX_FIRST)
        self.assertContains(response, "Default Data Source Priority")
        self.assertContains(response, "Save Priority")
        self.assertEqual(MarketDataSourcePriority.objects.count(), 0)

    def test_priority_saves_across_requests_and_can_be_changed_back(self):
        self.client.force_login(self.staff)
        for value, label in (
            (MarketDataSourcePriority.Priority.PDF_FIRST, "PDF Scraper First"),
            (MarketDataSourcePriority.Priority.PSX_FIRST, "PSX Scraper First"),
            (MarketDataSourcePriority.Priority.PDF_FIRST, "PDF Scraper First"),
        ):
            response = self.client.post(self.url, {"priority": value}, follow=True)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Default data source priority saved.")
            self.assertEqual(MarketDataSourcePriority.objects.count(), 1)
            saved = MarketDataSourcePriority.objects.get(pk=1)
            self.assertEqual(saved.priority, value)
            self.assertContains(response, label)

        self.client.logout()
        self.client.force_login(self.viewer)
        response = self.client.get(self.url)
        self.assertEqual(response.context["current_priority"],
                         MarketDataSourcePriority.Priority.PDF_FIRST)
        self.assertContains(response, "Current priority:")
        self.assertContains(response, "PDF Scraper First")
        self.assertNotContains(response, "Save Priority")
        self.assertNotContains(response, 'type="radio"')

    def test_invalid_priority_is_rejected_without_changing_saved_value(self):
        self.client.force_login(self.staff)
        MarketDataSourcePriority.objects.create(
            priority=MarketDataSourcePriority.Priority.PDF_FIRST,
        )

        response = self.client.post(self.url, {"priority": "NOT_A_SOURCE"})

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Choose a valid data source priority.", status_code=400)
        self.assertEqual(MarketDataSourcePriority.objects.get(pk=1).priority,
                         MarketDataSourcePriority.Priority.PDF_FIRST)
        self.assertEqual(MarketDataSourcePriority.objects.count(), 1)

    def test_viewer_cannot_change_priority(self):
        MarketDataSourcePriority.objects.create(
            priority=MarketDataSourcePriority.Priority.PDF_FIRST,
        )
        self.client.force_login(self.viewer)

        response = self.client.post(
            self.url,
            {"priority": MarketDataSourcePriority.Priority.PSX_FIRST},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(MarketDataSourcePriority.objects.get(pk=1).priority,
                         MarketDataSourcePriority.Priority.PDF_FIRST)
        self.assertEqual(MarketDataSourcePriority.objects.count(), 1)

    def test_admin_priority_post_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        client.get(self.url)
        csrf_token = client.cookies["csrftoken"].value

        rejected = client.post(self.url, {
            "priority": MarketDataSourcePriority.Priority.PDF_FIRST,
        })
        accepted = client.post(self.url, {
            "priority": MarketDataSourcePriority.Priority.PDF_FIRST,
            "csrfmiddlewaretoken": csrf_token,
        })

        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(MarketDataSourcePriority.objects.get(pk=1).priority,
                         MarketDataSourcePriority.Priority.PDF_FIRST)

    def test_database_enforces_one_setting_and_valid_values(self):
        MarketDataSourcePriority.objects.create(
            priority=MarketDataSourcePriority.Priority.PSX_FIRST,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketDataSourcePriority.objects.create(
                id=2,
                priority=MarketDataSourcePriority.Priority.PDF_FIRST,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketDataSourcePriority.objects.filter(pk=1).update(priority="INVALID")
        self.assertEqual(MarketDataSourcePriority.objects.count(), 1)


OFFICIAL_PDF_FIXTURE_AVAILABLE = (
    Path(__file__).resolve().parents[1]
    / "scraper"
    / "fixtures"
    / "psx_evidence"
    / "session03a_gis_guide.pdf"
).exists()


@unittest.skipUnless(
    OFFICIAL_PDF_FIXTURE_AVAILABLE,
    "Official PSX PDF fixture is optional",
)
class InlinePDFUploadTests(TestCase):
    fixture_path = (
        Path(__file__).resolve().parents[1]
        / "scraper"
        / "fixtures"
        / "psx_evidence"
        / "session03a_gis_guide.pdf"
    )

    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("inline-pdf-staff", is_staff=True)
        cls.viewer = get_user_model().objects.create_user("inline-pdf-viewer")
        cls.allowed = get_user_model().objects.create_user("inline-pdf-allowed")
        company = ClientCompany.objects.create(user=cls.allowed, company_name="Inline PDF Allowed")
        ModulePermission.objects.create(company=company, module="pdf_management", can_view=True)
        ModulePermission.objects.create(
            company=company,
            module="pdf_upload",
            can_create=True,
        )
        ModulePermission.objects.create(
            company=company,
            module="pdf_processing",
            can_create=True,
        )

    def setUp(self):
        self.url = reverse("market-data-scraper")
        MarketDataSourcePriority.objects.create(
            priority=MarketDataSourcePriority.Priority.PDF_FIRST,
        )

    def pdf_upload(self, name="market.pdf"):
        return SimpleUploadedFile(
            name,
            self.fixture_path.read_bytes(),
            content_type="application/pdf",
        )

    def successful_process(self, pdf_document):
        pdf_document.report_date = date(2026, 10, 8)
        pdf_document.is_processed = True
        pdf_document.save(update_fields=["report_date", "is_processed"])
        ExtractedCompanyRecord.objects.create(
            pdf_document=pdf_document,
            company_name="Inline PDF Company",
            symbol="INLINE",
            sector="Regular",
            price="101.00",
        )
        return [object()]

    def test_combined_pdf_upload_extracts_and_refreshes_history(self):
        self.client.force_login(self.allowed)
        with patch(
            "pdfs.pdf_upload_service.process_pdf_document",
            side_effect=self.successful_process,
        ):
            response = self.client.post(self.url, {
                "action": "pdf_upload",
                "source": "all",
                "history_page": "1",
                "file": self.pdf_upload(),
            })

        self.assertEqual(response.status_code, 302)
        pdf = PDFDocument.objects.get()
        self.assertTrue(pdf.is_processed)
        self.assertEqual(pdf.report_date, date(2026, 10, 8))
        self.assertEqual(MarketDataSourcePriority.objects.get(pk=1).priority,
                         MarketDataSourcePriority.Priority.PDF_FIRST)

        page = self.client.get(self.url)
        self.assertContains(page, "PDF Scraper")
        self.assertContains(page, reverse("extracted-data", args=[pdf.pk]))
        rows = list(page.context["history_page"].object_list)
        pdf_row = next(row for row in rows if row["source"] == "pdf")
        self.assertEqual(pdf_row["records_count"], 1)
        self.assertIsNone(pdf_row["verified_count"])
        self.assertIsNone(pdf_row["held_count"])

    def test_invalid_pdf_is_rejected_without_database_write(self):
        self.client.force_login(self.allowed)
        before = PDFDocument.objects.count()
        response = self.client.post(self.url, {
            "action": "pdf_upload",
            "file": SimpleUploadedFile(
                "bad.pdf",
                b"not-a-pdf",
                content_type="application/pdf",
            ),
        })

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "not a valid PDF", status_code=400)
        self.assertEqual(PDFDocument.objects.count(), before)

    def test_duplicate_pdf_is_rejected_without_second_history_entry(self):
        self.client.force_login(self.allowed)
        upload = self.pdf_upload("duplicate.pdf")
        with patch(
            "pdfs.pdf_upload_service.process_pdf_document",
            side_effect=self.successful_process,
        ):
            first = self.client.post(self.url, {
                "action": "pdf_upload",
                "file": upload,
            })
            second = self.client.post(self.url, {
                "action": "pdf_upload",
                "file": self.pdf_upload("duplicate.pdf"),
            })

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 409)
        self.assertContains(second, "already been uploaded", status_code=409)
        self.assertEqual(PDFDocument.objects.count(), 1)

    def test_combined_pdf_upload_requires_permissions_and_csrf(self):
        self.client.force_login(self.viewer)
        response = self.client.post(self.url, {
            "action": "pdf_upload",
            "file": self.pdf_upload(),
        })
        self.assertEqual(response.status_code, 403)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.allowed)
        rejected = csrf_client.post(self.url, {
            "action": "pdf_upload",
            "file": self.pdf_upload(),
        })
        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(PDFDocument.objects.count(), 0)


class MarketDataImportHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("history-staff", is_staff=True)

    def setUp(self):
        self.url = reverse("market-data-scraper")
        MarketDataSourcePriority.objects.create(
            priority=MarketDataSourcePriority.Priority.PDF_FIRST,
        )

    def create_pdf(self, name, uploaded_at, processed=True, report_date=None):
        pdf = PDFDocument.objects.create(
            name=name,
            file=f"pdfs/{name}.pdf",
            report_date=report_date or date(2026, 11, 1),
            is_processed=processed,
        )
        PDFDocument.objects.filter(pk=pdf.pk).update(uploaded_at=uploaded_at)
        pdf.refresh_from_db()
        ExtractedCompanyRecord.objects.create(
            pdf_document=pdf,
            company_name=f"{name} Company",
            symbol=name[:20],
            price="100.00",
        )
        return pdf

    def create_psx(self, market_date, imported_at, status="COMPLETE"):
        snapshot = MarketSnapshot.objects.create(
            market_date=market_date,
            source=MarketSnapshot.Source.PSX,
            source_key=f"psx:{market_date}",
            source_url=source_url(market_date),
            checksum="a" * 64,
            import_status=status,
            publication_status="PARTIALLY_VERIFIED",
        )
        MarketSnapshot.objects.filter(pk=snapshot.pk).update(imported_at=imported_at)
        snapshot.refresh_from_db()
        MarketRecord.objects.create(
            snapshot=snapshot,
            symbol="TEST",
            company_name="Test Company",
            close_price="105.000000",
            is_validated=True,
            verified_fields=["company_name", "close_price"],
            eligibility_status="VERIFIED",
        )
        MarketRecord.objects.create(
            snapshot=snapshot,
            symbol="HELD",
            company_name="Held Company",
            close_price=None,
            is_validated=False,
            verified_fields=["company_name"],
            eligibility_status="PENDING",
        )
        return snapshot

    def test_combined_history_shows_sources_timestamps_counts_and_na_fields(self):
        pdf = self.create_pdf(
            "PDFLATE",
            datetime(2026, 11, 5, 10, 30, tzinfo=timezone.utc),
            report_date=date(2026, 11, 5),
        )
        psx = self.create_psx(
            date(2026, 11, 4),
            datetime(2026, 11, 4, 9, 15, tzinfo=timezone.utc),
        )

        self.client.force_login(self.staff)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Market Data Import History")
        self.assertContains(response, "PDF Scraper")
        self.assertContains(response, "PSX Scraper")
        self.assertContains(response, "2026-11-05")
        self.assertContains(response, "2026-11-05 10:30:00")
        self.assertContains(response, "2026-11-04")
        self.assertContains(response, "2026-11-04 09:15:00")
        self.assertContains(response, "Processed")
        self.assertContains(response, "Complete")
        self.assertContains(response, reverse("extracted-data", args=[pdf.pk]))
        self.assertContains(response, reverse("psx-scraped-data", args=[psx.pk]))

        rows = list(response.context["history_page"].object_list)
        pdf_row = next(row for row in rows if row["source"] == "pdf")
        psx_row = next(row for row in rows if row["source"] == "psx")
        self.assertEqual(pdf_row["records_count"], 1)
        self.assertIsNone(pdf_row["verified_count"])
        self.assertIsNone(pdf_row["held_count"])
        self.assertEqual(psx_row["records_count"], 2)
        self.assertEqual(psx_row["verified_count"], 1)
        self.assertEqual(psx_row["held_count"], 1)

    def test_source_filters_preserve_selection_and_show_only_requested_source(self):
        self.create_pdf(
            "PDFFILTER",
            datetime(2026, 11, 3, tzinfo=timezone.utc),
        )
        self.create_psx(
            date(2026, 11, 2),
            datetime(2026, 11, 2, tzinfo=timezone.utc),
        )
        self.client.force_login(self.staff)

        for source, expected, excluded in (
            ("pdf", "PDF Scraper", "PSX Scraper"),
            ("psx", "PSX Scraper", "PDF Scraper"),
        ):
            response = self.client.get(self.url, {"source": source})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["source_filter"], source)
            history_rows = list(response.context["history_page"].object_list)
            self.assertTrue(history_rows)
            self.assertEqual({row["source"] for row in history_rows}, {source})

        response = self.client.get(self.url, {"source": "invalid"})
        self.assertEqual(response.context["source_filter"], "all")

    def test_history_pagination_and_filter_links(self):
        for index in range(12):
            self.create_pdf(
                f"PDF{index}",
                datetime(2026, 10, index + 1, tzinfo=timezone.utc),
            )
        self.client.force_login(self.staff)

        first = self.client.get(self.url, {"source": "pdf", "history_page": 1})
        second = self.client.get(self.url, {"source": "pdf", "history_page": 2})
        twenty = self.client.get(
            self.url,
            {"source": "pdf", "history_page_size": 20},
        )

        self.assertEqual(first.context["history_page"].number, 1)
        self.assertEqual(second.context["history_page"].number, 2)
        self.assertEqual(len(first.context["history_page"].object_list), 10)
        self.assertEqual(len(second.context["history_page"].object_list), 2)
        self.assertContains(second, "source=pdf&amp;history_page=1&amp;history_page_size=10")
        self.assertEqual(len(twenty.context["history_page"].object_list), 12)
        self.assertEqual(twenty.context["history_paginator"].per_page, 20)
        self.assertContains(twenty, 'name="history_page" value="1"')

    def test_history_searches_date_filename_and_source(self):
        pdf = self.create_pdf(
            "AnnualSummary",
            datetime(2026, 11, 6, tzinfo=timezone.utc),
            report_date=date(2026, 11, 6),
        )
        pdf.file = "pdfs/AnnualSummary.pdf"
        pdf.name = "Quarterly Report"
        pdf.save(update_fields=["file", "name"])
        self.create_psx(
            date(2026, 11, 5),
            datetime(2026, 11, 5, tzinfo=timezone.utc),
        )
        self.client.force_login(self.staff)

        date_response = self.client.get(self.url, {"q": "2026-11-05"})
        pdf_response = self.client.get(self.url, {"q": "annualsummary"})
        source_response = self.client.get(self.url, {"q": "PSX Scraper"})

        date_rows = list(date_response.context["history_page"].object_list)
        pdf_rows = list(pdf_response.context["history_page"].object_list)
        psx_rows = list(source_response.context["history_page"].object_list)
        self.assertEqual({row["source"] for row in date_rows}, {"psx"})
        self.assertEqual({row["source"] for row in pdf_rows}, {"pdf"})
        self.assertEqual({row["source"] for row in psx_rows}, {"psx"})

    def test_stock_search_matches_pdf_and_psx_records_without_duplicate_history_rows(self):
        matching_pdf = self.create_pdf(
            "DOC1",
            datetime(2026, 11, 6, tzinfo=timezone.utc),
            report_date=date(2026, 11, 6),
        )
        matching_pdf.extracted_companies.all().delete()
        for symbol in ("AGHA", "AGP"):
            ExtractedCompanyRecord.objects.create(
                pdf_document=matching_pdf,
                symbol=symbol,
                company_name="Alpha Bank Limited",
            )

        unrelated_pdf = self.create_pdf(
            "DOC2",
            datetime(2026, 11, 5, tzinfo=timezone.utc),
            report_date=date(2026, 11, 5),
        )
        unrelated_pdf.extracted_companies.all().delete()
        ExtractedCompanyRecord.objects.create(
            pdf_document=unrelated_pdf,
            symbol="XYZ",
            company_name="Zed Limited",
        )

        matching_snapshot = self.create_psx(
            date(2026, 11, 6),
            datetime(2026, 11, 6, 9, tzinfo=timezone.utc),
        )
        matching_snapshot.records.all().delete()
        for symbol in ("AGP", "AGHA"):
            MarketRecord.objects.create(
                snapshot=matching_snapshot,
                symbol=symbol,
                company_name="Alpha Bank Limited",
                is_validated=True,
                eligibility_status="VERIFIED",
                verified_fields=["company_name"],
            )

        unrelated_snapshot = self.create_psx(
            date(2026, 11, 5),
            datetime(2026, 11, 5, 9, tzinfo=timezone.utc),
        )
        unrelated_snapshot.records.all().delete()
        MarketRecord.objects.create(
            snapshot=unrelated_snapshot,
            symbol="XYZ",
            company_name="Zed Limited",
            is_validated=True,
            eligibility_status="VERIFIED",
            verified_fields=["company_name"],
        )

        self.client.force_login(self.staff)
        one_character = self.client.get(self.url, {"q": "a"})
        symbol_match = self.client.get(self.url, {"q": "AG"})
        company_match = self.client.get(self.url, {"q": "bank"})
        filtered = self.client.get(self.url, {
            "q": "BANK",
            "source": "pdf",
            "date": "2026-11-06",
        })

        one_character_rows = list(one_character.context["history_page"].object_list)
        symbol_rows = list(symbol_match.context["history_page"].object_list)
        company_rows = list(company_match.context["history_page"].object_list)
        filtered_rows = list(filtered.context["history_page"].object_list)
        expected = {
            ("pdf", matching_pdf.pk),
            ("psx", matching_snapshot.pk),
        }
        self.assertEqual(
            {(row["source"], row["view_pk"]) for row in one_character_rows},
            expected,
        )
        self.assertEqual(
            {(row["source"], row["view_pk"]) for row in symbol_rows},
            expected,
        )
        self.assertEqual(
            {(row["source"], row["view_pk"]) for row in company_rows},
            expected,
        )
        self.assertEqual(
            [(row["source"], row["view_pk"]) for row in filtered_rows],
            [("pdf", matching_pdf.pk)],
        )

    def test_live_search_updates_for_incremental_queries_and_preserves_filters(self):
        self.create_pdf(
            "LiveSearchAnnual",
            datetime(2026, 11, 6, tzinfo=timezone.utc),
            report_date=date(2026, 11, 6),
        )
        self.create_pdf(
            "UnrelatedReport",
            datetime(2026, 11, 5, tzinfo=timezone.utc),
            report_date=date(2026, 11, 5),
        )
        self.client.force_login(self.staff)

        for search in ("l", "li", "liv", "live", "liveS"):
            response = self.client.get(self.url, {
                "source": "pdf",
                "q": search,
                "date": "2026-11-06",
                "history_page": 2,
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["history_page"].number, 1)
            rows = list(response.context["history_page"].object_list)
            self.assertEqual([row["document_name"] for row in rows], ["LiveSearchAnnual"])
            self.assertEqual(response.context["source_filter"], "pdf")
            self.assertEqual(response.context["history_date"], "2026-11-06")

    def test_history_toolbar_has_automatic_date_source_filters_and_no_text_search(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url, {
            "source": "pdf",
            "date": "2026-11-06",
        })

        self.assertNotContains(response, 'id="history-search"')
        self.assertNotContains(response, 'name="q"')
        self.assertContains(response, 'id="history-date"')
        self.assertContains(response, 'aria-label="Filter import history"')
        self.assertContains(response, 'src="/static/js/market-data-history-filters.js"')
        self.assertEqual(response.headers["Content-Security-Policy"].split(";")[1].strip(), "script-src 'self'")
        self.assertContains(response, 'data-history-url="/pages/market-data-scraper/"')
        self.assertContains(response, "Clear Date / Reset Filters")
        self.assertContains(response, "@media (max-width: 760px)")
        self.assertContains(response, ".history-filters { flex:1 1 100%;")
        self.assertContains(response, 'aria-label="All Sources"')
        self.assertContains(response, 'aria-label="PSX Scraper"')
        self.assertContains(response, 'aria-label="PDF Scraper"')
        self.assertContains(response, "All Sources</a>")
        self.assertContains(response, "PSX Scraper</a>")
        self.assertContains(response, "PDF Scraper</a>")

    def test_history_search_input_is_bounded_and_ignores_control_characters(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url, {"q": "A" * 105 + "\n"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["history_search"], "A" * 100)

    def test_combined_search_source_and_exact_date_filters(self):
        self.create_pdf(
            "MarketNov",
            datetime(2026, 11, 8, tzinfo=timezone.utc),
            report_date=date(2026, 11, 8),
        )
        self.create_pdf(
            "MarketOct",
            datetime(2026, 11, 7, tzinfo=timezone.utc),
            report_date=date(2026, 11, 7),
        )
        self.create_psx(
            date(2026, 11, 8),
            datetime(2026, 11, 8, tzinfo=timezone.utc),
        )
        self.client.force_login(self.staff)

        response = self.client.get(self.url, {
            "source": "all",
            "q": "Market",
            "date": "2026-11-08",
        })
        rows = list(response.context["history_page"].object_list)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "pdf")
        self.assertEqual(rows[0]["market_date"], date(2026, 11, 8))

    def test_history_pagination_preserves_search_source_and_date(self):
        for index in range(12):
            self.create_pdf(
                f"FilteredMarket{index}",
                datetime(2026, 11, 8, tzinfo=timezone.utc),
                report_date=date(2026, 11, 8),
            )
        self.client.force_login(self.staff)

        first = self.client.get(self.url, {
            "source": "pdf",
            "q": "FilteredMarket",
            "date": "2026-11-08",
            "history_page": 1,
        })
        second = self.client.get(self.url, {
            "source": "pdf",
            "q": "FilteredMarket",
            "date": "2026-11-08",
            "history_page": 2,
        })

        self.assertEqual(first.context["history_paginator"].count, 12)
        self.assertEqual(len(first.context["history_page"].object_list), 10)
        self.assertEqual(len(second.context["history_page"].object_list), 2)
        self.assertContains(second, "q=FilteredMarket")
        self.assertContains(second, "date=2026-11-08")
        self.assertContains(second, "source=pdf")

    def test_history_empty_state_and_reset_filter_link(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url, {
            "source": "pdf",
            "q": "NoSuchDocument",
            "date": "2026-01-01",
        })

        self.assertContains(response, "matching results")
        self.assertContains(response, "No import history found")
        self.assertContains(response, "Reset Filters")
        self.assertContains(response, "?source=all")
        self.assertContains(response, reverse("market-data-scraper"))

    def test_get_history_does_not_write_data_or_change_priority(self):
        before_pdf = PDFDocument.objects.count()
        before_psx = MarketSnapshot.objects.count()
        before_priority = MarketDataSourcePriority.objects.get(pk=1).priority
        self.client.force_login(self.staff)

        response = self.client.get(self.url, {
            "source": "pdf",
            "q": "annual",
            "date": "2026-11-06",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(PDFDocument.objects.count(), before_pdf)
        self.assertEqual(MarketSnapshot.objects.count(), before_psx)
        self.assertEqual(MarketDataSourcePriority.objects.get(pk=1).priority, before_priority)
