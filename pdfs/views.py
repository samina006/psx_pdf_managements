import json
import logging
import os
import csv
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.auth.password_validation import validate_password
from django.core.files.base import ContentFile
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST
from django_ratelimit.decorators import ratelimit
from django.utils import timezone

from scraper.forms import PDFDocumentForm
from scraper.models import ComparisonResult, ExtractedCompanyRecord, GeneratedReport, PDFDocument
from scraper.utils import get_file_hash, get_table_data, process_pdf_document
from .pdf_upload_service import upload_pdf_document
from .market_data_navigation import combined_history_return_url, combined_history_query
from .price_history_service import build_price_history, price_history_suggestions
from .market_analytics_service import build_market_analytics
from .market_comparison_service import build_market_comparison
from .company_analysis_service import build_company_analysis
from .dashboard_service import build_dashboard
from .market_explorer_service import build_market_explorer
from .search_screener_service import build_search_screener
from .pagination import DEFAULT_PAGE_SIZE, normalize_page_size, paginate

PDF_DETAIL_SEARCH_LENGTH = 100
PDF_DETAIL_SUGGESTION_LIMIT = 8
PRICE_HISTORY_SEARCH_LENGTH = 100

from .authz import admin_required, get_client_company, has_module_permission, module_permission_required
from .forms import (
    ClientCompanyCreateForm,
    ClientCompanyUpdateForm,
    ClientProfileUpdateForm,
    CompanySettingsForm,
)
from .models import (
    AlertHistory,
    AlertSetting,
    ClientCompany,
    CompanySettings,
    MODULE_CHOICES,
    ModulePermission,
    ScrapedRecord,
    WatchlistEntry,
)

logger = logging.getLogger(__name__)


class CompanyCollection(list):
    def values_list(self, *fields, flat=False):
        if not fields:
            return []

        field_name = fields[0]
        if flat:
            return [getattr(item, field_name, None) for item in self]

        return [tuple(getattr(item, field_name, None) for field_name in fields) for item in self]


def _as_company_row(record, status=""):
    if isinstance(record, dict):
        payload = dict(record)
    else:
        payload = {
            "company_name": getattr(record, "company_name", ""),
            "symbol": getattr(record, "symbol", ""),
            "sector": getattr(record, "sector", ""),
            "price": getattr(record, "price", None),
            "change_value": getattr(record, "change_value", None),
            "change_percent": getattr(record, "change_percent", None),
            "volume": getattr(record, "volume", None),
        }

    row = SimpleNamespace(**payload)
    row.status = status
    return row


@module_permission_required("dashboard")
def home(request):
    context = build_dashboard(request)
    company = get_client_company(request.user)
    alerts = company.alert_history.select_related("company")[:5] if company else AlertHistory.objects.select_related("company")[:5]
    context["alerts"] = alerts
    return render(request, "index.html", context)


@module_permission_required("company_analysis")
def company_analysis(request):
    """Analyze the selected company from eligible saved PDF and PSX market data."""
    context = build_company_analysis(request)
    if context.get("live_search"):
        return JsonResponse({"suggestions": context["suggestions"]})
    if context.get("download") and context["company"] is not None:
        if not has_module_permission(request.user, "company_analysis", "export"):
            raise PermissionDenied("You do not have permission to export company analysis data.")
        response = HttpResponse(content_type="text/csv")
        selected_record = context["company"]
        safe_symbol = "".join(char for char in selected_record.symbol if char.isalnum() or char in ("_", "-"))
        response["Content-Disposition"] = f'attachment; filename="{safe_symbol or "company"}-analysis.csv"'
        writer = csv.writer(response)
        writer.writerow([
            "Symbol", "Company", "Report Date", "Price", "Open", "High", "Low",
            "Close", "Change Value", "Change Percent", "Volume", "Source",
            "Price Type", "Classification Code",
        ])
        for record in context["history"]:
            writer.writerow([
                record.symbol,
                record.company_name,
                record.market_date,
                record.price,
                record.open_price,
                record.high_price,
                record.low_price,
                record.close_price,
                record.change_value,
                record.change_percent,
                record.volume,
                record.source_label,
                record.price_kind,
                record.classification_code,
            ])
        return response
    client_company = get_client_company(request.user)
    context["is_watchlisted"] = bool(
        context["company"]
        and client_company
        and WatchlistEntry.objects.filter(
            company=client_company, symbol=context["company"].symbol
        ).exists()
    )
    return render(request, "pages/company-analysis.html", context)


def _parse_report_date(raw_value):
    if not raw_value:
        return None

    if hasattr(raw_value, "date"):
        return raw_value.date()

    if isinstance(raw_value, str):
        value = raw_value.strip()
        if not value:
            return None

        for date_format in ("%Y-%m-%d", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(value, date_format).date()  # noqa: DTZ007
            except ValueError:
                continue

    return None


def _get_latest_pdf_for_date(report_date=None):
    queryset = PDFDocument.objects.filter(
        is_processed=True, report_date__isnull=False
    ).prefetch_related("extracted_companies")
    if report_date is not None:
        queryset = queryset.filter(report_date=report_date)

    return queryset.order_by("-report_date", "-report_time", "-uploaded_at").first()


def _get_previous_pdf(current_pdf):
    return (
        PDFDocument.objects.filter(
            is_processed=True, report_date__lt=current_pdf.report_date
        )
        .prefetch_related("extracted_companies")
        .order_by("-report_date", "-uploaded_at")
        .first()
    )


def _build_comparison_results(current_pdf):
    stored_results = (
        ComparisonResult.objects.filter(current_pdf=current_pdf)
        .select_related("previous_pdf", "current_pdf")
        .only(
            "id",
            "previous_pdf_id",
            "current_pdf_id",
            "symbol",
            "company_name",
            "status",
            "previous_price",
            "current_price",
        )
        .order_by("status", "company_name")
    )

    if stored_results.exists():
        return list(stored_results.values("symbol", "company_name", "status", "previous_price", "current_price"))

    previous_pdf = _get_previous_pdf(current_pdf)
    if previous_pdf is None:
        return []

    previous_records = {
        item.symbol: item
        for item in previous_pdf.extracted_companies.only(
            "id",
            "pdf_document_id",
            "symbol",
            "company_name",
            "price",
        )
    }
    current_records = {
        item.symbol: item
        for item in current_pdf.extracted_companies.only(
            "id",
            "pdf_document_id",
            "symbol",
            "company_name",
            "price",
        )
    }

    comparison_rows = []
    for symbol in sorted(previous_records.keys() & current_records.keys()):
        old_record = previous_records[symbol]
        new_record = current_records[symbol]
        comparison_rows.append(
            {
                "symbol": symbol,
                "company_name": new_record.company_name,
                "status": "EXISTING",
                "previous_price": old_record.price,
                "current_price": new_record.price,
            }
        )

    for symbol in sorted(current_records.keys() - previous_records.keys()):
        new_record = current_records[symbol]
        comparison_rows.append(
            {
                "symbol": symbol,
                "company_name": new_record.company_name,
                "status": "NEW",
                "previous_price": None,
                "current_price": new_record.price,
            }
        )

    for symbol in sorted(previous_records.keys() - current_records.keys()):
        old_record = previous_records[symbol]
        comparison_rows.append(
            {
                "symbol": symbol,
                "company_name": old_record.company_name,
                "status": "REMOVED",
                "previous_price": old_record.price,
                "current_price": None,
            }
        )

    return comparison_rows


@module_permission_required("daily_market_explorer")
def daily_market_explorer(request):
    context = build_market_explorer(request)
    if context.get("live_search"):
        return JsonResponse({"suggestions": context["suggestions"]})
    return render(request, "pages/daily-market-explorer.html", context)


@module_permission_required("market_analytics")
def market_analysis(request):
    """Combine PDF and verified PSX data for the Market Analytics view only."""
    return render(request, "pages/market-analytics.html", build_market_analytics(request))


@module_permission_required("market_comparison")
def market_comparison(request):
    return render(request, "pages/market-comparison.html", build_market_comparison(request))


@module_permission_required("market_comparison")
def price_history(request):
    """Compare PDF values and verified PSX closes across the available trading dates."""
    raw_date = request.GET.get("date") or ""
    requested_date = _parse_report_date(raw_date)
    history = build_price_history(
        requested_date,
        default_to_latest=not bool(raw_date),
    )
    raw_search = request.GET.get("q") or ""
    search_query = "".join(character for character in raw_search if character.isprintable())
    search_query = search_query.strip()[:PRICE_HISTORY_SEARCH_LENGTH]
    if request.GET.get("live") == "1":
        return JsonResponse({
            "suggestions": price_history_suggestions(history["rows"], search_query),
        })

    raw_selected_symbol = request.GET.get("selected_symbol") or ""
    selected_symbol = "".join(
        character for character in raw_selected_symbol if character.isprintable()
    ).strip().upper()[:PRICE_HISTORY_SEARCH_LENGTH]
    if selected_symbol:
        filtered_rows = [
            row for row in history["rows"]
            if row["symbol"].casefold() == selected_symbol.casefold()
        ]
    elif search_query:
        normalized_query = search_query.casefold()
        filtered_rows = [
            row for row in history["rows"]
            if normalized_query in row["symbol"].casefold()
            or any(
                normalized_query in name.casefold()
                for name in row.get("company_names", (row["company_name"],))
            )
        ]
    else:
        filtered_rows = history["rows"]

    history["rows"] = filtered_rows
    history["total_symbols"] = len(filtered_rows)
    pagination = paginate(request, filtered_rows)
    context = {
        **history,
        "search_query": search_query,
        "selected_symbol": selected_symbol,
        "invalid_date": bool(raw_date and requested_date is None),
        **pagination,
    }
    return render(request, "pages/price-history.html", context)


@ratelimit(key="user", rate="5/h", method="POST", block=True)
@module_permission_required("pdf_management")
def pdf_management(request):
    form = PDFDocumentForm()

    if request.method == "POST":
        if not has_module_permission(request.user, "pdf_upload", "create"):
            raise PermissionDenied("You do not have permission to upload PDFs.")
        if not has_module_permission(request.user, "pdf_processing", "create"):
            raise PermissionDenied("You do not have permission to process PDFs.")
        form = PDFDocumentForm(request.POST, request.FILES)
        if form.is_valid():
            uploaded_file = request.FILES.get("file")
            if not uploaded_file:
                messages.error(request, "Please select a PDF file before uploading.")
            else:
                logger.info("PDF upload started for file: %s", uploaded_file.name)
                result = upload_pdf_document(form, uploaded_file, processor=process_pdf_document)
                if result.status == "duplicate":
                    messages.info(request, "This PDF has already been uploaded.")
                    return _pdf_management_pagination_redirect(request)
                if result.status == "success":
                    messages.success(request, "PDF uploaded and processed successfully.")
                else:
                    messages.error(request, "PDF upload completed, but processing failed. The error was logged for an administrator.")

                return _pdf_management_pagination_redirect(request)

    pdf_documents = PDFDocument.objects.order_by("-uploaded_at")
    pagination = paginate(request, pdf_documents)
    return render(
        request,
        "pages/pdf-management.html",
        {
            "form": form,
            "pdf_documents": pagination["page_obj"].object_list,
            **pagination,
        },
    )


def _pdf_management_pagination_redirect(request):
    params = {}
    try:
        page_number = int(request.POST.get("page", 1))
    except (TypeError, ValueError):
        page_number = 1
    if page_number > 1:
        params["page"] = page_number
    page_size = normalize_page_size(request.POST.get("page_size", DEFAULT_PAGE_SIZE))
    if page_size != DEFAULT_PAGE_SIZE:
        params["page_size"] = page_size
    if not params:
        return redirect("pdf-management")
    return redirect(f"{reverse('pdf-management')}?{urlencode(params)}")


@module_permission_required("pdf_management")
def pdf_details(request, pk):
    pdf_document = get_object_or_404(PDFDocument, pk=pk)
    raw_search = request.GET.get("q") or ""
    search = "".join(character for character in raw_search if character.isprintable()).strip()
    search = search[:PDF_DETAIL_SEARCH_LENGTH]
    rows = pdf_document.extracted_companies.all()
    if search:
        rows = rows.filter(
            Q(company_name__icontains=search)
            | Q(symbol__icontains=search)
            | Q(sector__icontains=search)
        )
    live_search = request.GET.get("live") == "1"
    pagination = paginate(request, rows, page_number="1" if live_search else None)
    page_obj = pagination["page_obj"]
    table_rows = get_table_data(page_obj.object_list)
    combined_return_url = combined_history_return_url(request)
    detail_extra_query = combined_history_query(request)
    context = {
        "pdf_document": pdf_document,
        "table_rows": table_rows,
        "page_obj": page_obj,
        "search_query": search,
        "back_url": combined_return_url or reverse("pdf-management"),
        "back_label": "Back to Market Data Scraper" if combined_return_url else "Back to uploads",
        "detail_extra_query": detail_extra_query,
        **pagination,
    }
    if live_search:
        suggestions = list(
            rows.values("symbol", "company_name", "sector")[:PDF_DETAIL_SUGGESTION_LIMIT]
        ) if search else []
        results_html = render_to_string(
            "includes/extracted-data-results.html",
            context,
            request=request,
        )
        return JsonResponse({
            "count": pagination["paginator"].count,
            "page": page_obj.number,
            "num_pages": pagination["paginator"].num_pages,
            "html": results_html,
            "suggestions": suggestions,
        })
    return render(request, "pages/extracted-data.html", context)


@require_POST
@ratelimit(key="user", rate="30/h", method="POST", block=True)
@module_permission_required("pdf_management", "delete")
def delete_pdf(request, pk):
    pdf_document = get_object_or_404(PDFDocument, pk=pk)
    pdf_name = pdf_document.name
    if pdf_document.file:
        pdf_document.file.delete(save=False)
    pdf_document.delete()

    messages.success(request, f"{pdf_name} was deleted. You can upload it again.")
    return _pdf_management_pagination_redirect(request)


REPORT_PERIODS = {
    "daily": ("Daily Report", 0),
    "weekly": ("Weekly Report", 6),
    "monthly": ("Monthly Report", 29),
    "quarterly": ("Quarterly Report", 89),
}


def _pdf_text(value):
    """Escape plain text for a minimal, dependency-free PDF document."""
    return str(value).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_report_pdf(title, date_from, date_to, documents):
    total_companies = ExtractedCompanyRecord.objects.filter(
        pdf_document__in=documents
    ).values("symbol").distinct().count()
    # Keep the report useful even when no files have been processed yet.
    lines = [
        "PSX Daily Market Intelligence Engine",
        title,
        f"Period: {date_from:%d-%b-%Y} to {date_to:%d-%b-%Y}",
        f"Processed market files: {documents.count()}",
        f"Unique companies: {total_companies}",
        "Generated from the market data currently available in the system.",
    ]
    stream_lines = ["BT", "/F1 16 Tf", "72 760 Td"]
    for index, line in enumerate(lines):
        if index:
            stream_lines.append("0 -28 Td")
        stream_lines.append(f"({_pdf_text(line)}) Tj")
    stream_lines.append("ET")
    stream = "\n".join(stream_lines).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF".encode())
    return bytes(output)


@ratelimit(key="user", rate="20/h", method="POST", block=True)
@module_permission_required("reports")
def reports(request):
    selected_type = (request.GET.get("type") or "daily").lower()
    if selected_type not in REPORT_PERIODS:
        selected_type = "daily"

    if request.method == "POST":
        if not has_module_permission(request.user, "reports", "create"):
            raise PermissionDenied("You do not have permission to generate reports.")
        report_type = (request.POST.get("report_type") or selected_type).lower()
        if report_type not in REPORT_PERIODS:
            messages.error(request, "Please select a valid report type.")
            return redirect("reports")

        report_name, days_back = REPORT_PERIODS[report_type]
        raw_report_date = request.POST.get("date")
        requested_report_date = _parse_report_date(raw_report_date)
        if raw_report_date and requested_report_date is None:
            messages.error(request, "Please select a valid report date.")
            return redirect(f"{request.path}?type={report_type}")
        latest_pdf = _get_latest_pdf_for_date(requested_report_date) if requested_report_date else _get_latest_pdf_for_date()
        date_to = latest_pdf.report_date if latest_pdf and latest_pdf.report_date else timezone.localdate()
        date_from = date_to - timedelta(days=days_back)
        documents = PDFDocument.objects.filter(
            is_processed=True, report_date__range=(date_from, date_to)
        )
        if not documents.exists():
            messages.error(request, "No processed market data is available for the selected report period.")
            return redirect(f"{request.path}?type={report_type}")
        report = GeneratedReport(
            report_type=report_type,
            name=report_name,
            date_from=date_from,
            date_to=date_to,
            created_by=request.user,
        )
        filename = f"{report_type}-market-report-{date_to:%Y%m%d}.pdf"
        report.file.save(filename, ContentFile(_make_report_pdf(report_name, date_from, date_to, documents)), save=False)
        report.save()
        messages.success(request, f"{report_name} generated successfully.")
        return redirect(f"{request.path}?type={report_type}")

    # Build available dates for the topbar date selector from scraped PDF data
    available_dates = list(
        PDFDocument.objects.filter(is_processed=True, report_date__isnull=False)
        .values_list("report_date", flat=True)
        .order_by("-report_date")
        .distinct()
    )

    # Handle selected date from GET parameter
    raw_selected_date = request.GET.get("date")
    selected_date = _parse_report_date(raw_selected_date)
    invalid_date = bool(raw_selected_date and selected_date is None)
    if selected_date is None and available_dates and not raw_selected_date:
        selected_date = available_dates[0]

    selected_iso = selected_date.isoformat() if selected_date else None

    # Filter recent reports by selected date if provided
    recent_reports = GeneratedReport.objects.all()
    if not (request.user.is_staff or request.user.is_superuser):
        recent_reports = recent_reports.filter(created_by=request.user)
    if selected_date is not None:
        recent_reports = recent_reports.filter(date_to=selected_date)
    recent_reports = recent_reports[:10]

    context = {
        "selected_type": selected_type,
        "report_types": REPORT_PERIODS,
        "recent_reports": recent_reports,
        "latest_pdf": _get_latest_pdf_for_date(),
        "available_dates": [
            {"iso": d.isoformat(), "display": d.strftime("%d-%b-%Y")}
            for d in available_dates
        ],
        "selected_iso": selected_iso,
        "invalid_date": invalid_date,
    }
    return render(request, "pages/reports.html", context)


@module_permission_required("reports", "export")
def download_report(request, pk):
    reports = GeneratedReport.objects.all()
    if not (request.user.is_staff or request.user.is_superuser):
        reports = reports.filter(created_by=request.user)
    report = get_object_or_404(reports, pk=pk)
    try:
        return FileResponse(report.file.open("rb"), as_attachment=True, filename=Path(report.file.name).name)
    except (FileNotFoundError, OSError):
        messages.error(request, "The generated report file is no longer available. Please generate it again.")
        return redirect("reports")


@module_permission_required("search_screener")
def search_screener(request):
    """Run the existing screener against eligible combined market data."""
    context = build_search_screener(request)
    if context.get("live_search"):
        return JsonResponse({"suggestions": context["suggestions"]})
    return render(request, "pages/search-screener.html", context)


def _validated_alert_updates(alerts, post_data):
    """Parse every threshold before saving any alert setting."""
    updates = []
    max_threshold = Decimal("9999999999.99")
    for alert in alerts:
        try:
            threshold = Decimal(post_data.get(f"alert_{alert.alert_type}_threshold", "0"))
            if not threshold.is_finite() or threshold < 0 or threshold > max_threshold:
                return None
        except (ValueError, ArithmeticError):
            return None
        updates.append(
            (
                alert,
                post_data.get(f"alert_{alert.alert_type}_enabled") == "on",
                threshold,
            )
        )
    return updates


@ratelimit(key="user", rate="30/h", method="POST", block=True)
@module_permission_required("settings_profile")
def settings(request):
    create_form = ClientCompanyCreateForm()
    client_company = get_client_company(request.user)
    company_settings = None
    alert_settings = []

    if request.user.is_staff or request.user.is_superuser:
        if request.method == "POST" and request.POST.get("action") == "create_company":
            create_form = ClientCompanyCreateForm(request.POST)
            if create_form.is_valid():
                user = create_form.save()
                messages.success(request, f"Client company {user.client_company.company_name} was created.")
                return redirect("client-company-detail", pk=user.client_company.pk)
            messages.error(request, "Please correct the company registration errors below.")
        companies = ClientCompany.objects.select_related("user").all()
    else:
        companies = ClientCompany.objects.none()
        if client_company is None:
            raise PermissionDenied("This account is not linked to a client company.")
        company_settings, _created = CompanySettings.objects.get_or_create(company=client_company)
        for alert_type, _label in AlertSetting.ALERT_TYPES:
            AlertSetting.objects.get_or_create(company=client_company, alert_type=alert_type)
        alert_settings = client_company.alert_settings.all()
        if request.method == "POST":
            action = request.POST.get("action")
            if action == "update_profile":
                profile_form = ClientProfileUpdateForm(request.POST)
                if profile_form.is_valid():
                    with transaction.atomic():
                        client_company.company_name = profile_form.cleaned_data["company_name"]
                        client_company.contact_name = profile_form.cleaned_data["contact_name"]
                        client_company.phone = profile_form.cleaned_data["phone"]
                        client_company.save(update_fields=["company_name", "contact_name", "phone"])
                        request.user.email = profile_form.cleaned_data["email"]
                        request.user.save(update_fields=["email"])
                    messages.success(request, "Profile information updated.")
                    return redirect("settings")
                messages.error(request, "Please enter valid profile information.")
            elif action == "update_preferences":
                form = CompanySettingsForm(request.POST, instance=company_settings)
                if form.is_valid():
                    form.save()
                    messages.success(request, "Preferences updated.")
                    return redirect("settings")
                messages.error(request, "Please correct the preference values.")
            elif action == "update_alerts":
                updates = _validated_alert_updates(alert_settings, request.POST)
                if updates is not None:
                    with transaction.atomic():
                        for alert, enabled, threshold in updates:
                            alert.enabled = enabled
                            alert.threshold = threshold
                            alert.save(update_fields=["enabled", "threshold"])
                    messages.success(request, "Alert settings updated.")
                    return redirect("settings")
                messages.error(request, "Alert thresholds must be finite non-negative numbers.")

    return render(request, "pages/settings.html", {
        "companies": companies,
        "create_form": create_form,
        "client_company": client_company,
        "company_settings": company_settings,
        "alert_settings": alert_settings,
    })


@ratelimit(key="user", rate="60/h", method="POST", block=True)
@admin_required
def client_company_detail(request, pk):
    client_company = get_object_or_404(ClientCompany.objects.select_related("user"), pk=pk)
    company_settings, _created = CompanySettings.objects.get_or_create(company=client_company)
    for module, _label in MODULE_CHOICES:
        ModulePermission.objects.get_or_create(company=client_company, module=module)
    for alert_type, _label in AlertSetting.ALERT_TYPES:
        AlertSetting.objects.get_or_create(company=client_company, alert_type=alert_type)

    update_form = ClientCompanyUpdateForm(initial={
        "company_name": client_company.company_name,
        "contact_name": client_company.contact_name,
        "email": client_company.user.email,
        "phone": client_company.phone,
        "is_active": client_company.user.is_active,
    })
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update_company":
            update_form = ClientCompanyUpdateForm(request.POST)
            if update_form.is_valid():
                data = update_form.cleaned_data
                new_password = (request.POST.get("new_password") or "").strip()
                if new_password:
                    try:
                        validate_password(new_password, user=client_company.user)
                    except ValidationError as exc:
                        messages.error(request, " ".join(exc.messages))
                        return redirect("client-company-detail", pk=pk)
                with transaction.atomic():
                    client_company.company_name = data["company_name"]
                    client_company.contact_name = data["contact_name"]
                    client_company.phone = data["phone"]
                    client_company.save(update_fields=["company_name", "contact_name", "phone"])
                    client_company.user.email = data["email"]
                    client_company.user.is_active = data["is_active"]
                    if new_password:
                        client_company.user.set_password(new_password)
                    client_company.user.save()
                messages.success(request, "Company account updated.")
                return redirect("client-company-detail", pk=pk)
        elif action == "update_permissions":
            with transaction.atomic():
                for permission in client_company.module_permissions.all():
                    prefix = f"permission_{permission.module}_"
                    permission.can_view = request.POST.get(prefix + "view") == "on"
                    permission.can_create = request.POST.get(prefix + "create") == "on"
                    permission.can_edit = request.POST.get(prefix + "edit") == "on"
                    permission.can_delete = request.POST.get(prefix + "delete") == "on"
                    permission.can_export = request.POST.get(prefix + "export") == "on"
                    permission.save()
            messages.success(request, "Company permissions updated.")
            return redirect("client-company-detail", pk=pk)
        elif action == "update_alerts":
            alerts = client_company.alert_settings.all()
            updates = _validated_alert_updates(alerts, request.POST)
            if updates is None:
                messages.error(request, "Alert thresholds must be finite non-negative numbers.")
                return redirect("client-company-detail", pk=pk)
            with transaction.atomic():
                company_settings.email_notifications = request.POST.get("email_notifications") == "on"
                company_settings.watchlist_alerts = request.POST.get("watchlist_alerts") == "on"
                company_settings.save(update_fields=["email_notifications", "watchlist_alerts"])
                for alert, enabled, threshold in updates:
                    alert.enabled = enabled
                    alert.threshold = threshold
                    alert.save(update_fields=["enabled", "threshold"])
            messages.success(request, "Company alert settings updated.")
            return redirect("client-company-detail", pk=pk)

    return render(request, "pages/client-company-detail.html", {
        "client_company": client_company,
        "update_form": update_form,
        "permissions": client_company.module_permissions.all(),
        "company_settings": company_settings,
        "alert_settings": client_company.alert_settings.all(),
        "alerts": client_company.alert_history.all()[:20],
        "watchlist_count": client_company.watchlist_entries.count(),
    })


@ratelimit(key="user", rate="60/h", method="POST", block=True)
@module_permission_required("watchlist")
def watchlist(request):
    client_company = get_client_company(request.user)
    if client_company is None:
        return render(request, "pages/watchlist.html", {"admin_without_company": True, "watchlist_rows": []})

    if request.method == "POST":
        action = request.POST.get("action")
        required_action = "delete" if action == "remove" else "create"
        if not has_module_permission(request.user, "watchlist_management", required_action):
            raise PermissionDenied("You do not have permission to manage the watchlist.")
        symbol = (request.POST.get("symbol") or "").strip().upper()
        if action == "add":
            exists = ExtractedCompanyRecord.objects.filter(
                symbol__iexact=symbol, pdf_document__is_processed=True
            ).exists()
            if not symbol or not exists:
                messages.error(request, "Enter a valid symbol found in saved market data.")
            else:
                _entry, created = WatchlistEntry.objects.get_or_create(company=client_company, symbol=symbol)
                messages.success(request, f"{symbol} added to your watchlist.") if created else messages.info(request, f"{symbol} is already on your watchlist.")
        elif action == "remove":
            deleted, _details = WatchlistEntry.objects.filter(company=client_company, symbol=symbol).delete()
            messages.success(request, f"{symbol} removed from your watchlist.") if deleted else messages.info(request, f"{symbol} was not on your watchlist.")
        return redirect("watchlist")

    entries = list(client_company.watchlist_entries.all())
    symbols = [entry.symbol for entry in entries]
    latest_by_symbol = {}
    for record in ExtractedCompanyRecord.objects.filter(
        symbol__in=symbols, pdf_document__is_processed=True
    ).select_related("pdf_document").order_by("symbol", "-pdf_document__report_date", "-pdf_document__uploaded_at"):
        latest_by_symbol.setdefault(record.symbol, record)
    watchlist_rows = [{"entry": entry, "record": latest_by_symbol.get(entry.symbol)} for entry in entries]
    valid_records = [row["record"] for row in watchlist_rows if row["record"]]
    up_count = sum(1 for record in valid_records if (record.change_percent or 0) > 0)
    down_count = sum(1 for record in valid_records if (record.change_percent or 0) < 0)
    unchanged_count = len(valid_records) - up_count - down_count
    return render(request, "pages/watchlist.html", {
        "watchlist_rows": watchlist_rows,
        "total_count": len(entries),
        "up_count": up_count,
        "down_count": down_count,
        "unchanged_count": unchanged_count,
        "alerts": client_company.alert_history.all()[:10],
    })


def import_data_from_folder(folder):
    folder_path = Path(folder)
    if not folder_path.exists():
        return 0

    imported_count = 0
    for json_file in sorted(folder_path.glob("*.json")):
        payload = json.loads(json_file.read_text(encoding="utf-8"))
        for item in payload:
            ScrapedRecord.objects.create(
                symbol=item.get("symbol", ""),
                company=item.get("company", ""),
                sector=item.get("sector", ""),
                price=Decimal(str(item.get("price", "0"))) if item.get("price") is not None else None,
                change_percent=item.get("change_percent", ""),
                volume=int(item.get("volume", 0)) if item.get("volume") is not None else None,
                trend=item.get("trend", ""),
                date=None if not item.get("date") else item.get("date"),
            )
            imported_count += 1

    return imported_count
