"""Landing page linking to the existing, independently secured scraper workflows."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.db.models import CharField, Count, Exists, OuterRef, Q
from django.db.models.functions import Cast
from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit
from django.utils import timezone
from datetime import date, datetime
from urllib.parse import urlencode

from .authz import has_module_permission, module_permission_required
from .market_data_scraper_forms import MarketDataSourcePriorityForm, PSXArchiveUploadForm
from .pdf_upload_service import upload_pdf_document
from .models import MarketDataSourcePriority
from .pagination import paginate
from scraper.forms import PDFDocumentForm
from .psx_import_forms import PSXImportDateForm
from .psx_import_views import _public_result, can_commit_import
from scraper.models import (
    ExtractedCompanyRecord,
    MarketRecord,
    MarketSnapshot,
    PDFDocument,
)
from scraper import psx_downloader
from scraper.psx_service import scrape_and_import_psx


MAX_HISTORY_QUERY_LENGTH = 100


def _combined_import_history(source_filter, search="", market_date=None):
    rows = []
    search_text = (search or "").strip()

    if source_filter in ("all", "pdf"):
        pdf_queryset = PDFDocument.objects.annotate(
            extracted_record_count=Count("extracted_companies")
        ).only(
            "pk", "name", "file", "uploaded_at", "report_date", "is_processed", "processing_error"
        ).order_by("-uploaded_at", "-pk")
        if market_date is not None:
            pdf_queryset = pdf_queryset.filter(report_date=market_date)
        if search_text:
            matching_pdf_stock = ExtractedCompanyRecord.objects.filter(
                pdf_document_id=OuterRef("pk"),
            ).filter(
                Q(symbol__icontains=search_text) | Q(company_name__icontains=search_text),
            )
            pdf_search = (
                Q(history_date_text__icontains=search_text)
                | Q(name__icontains=search_text)
                | Q(file__icontains=search_text)
                | Q(has_matching_stock=True)
            )
            if len(search_text) >= 3 and search_text.casefold() in "pdf scraper":
                pdf_search |= Q(pk__isnull=False)
            pdf_queryset = pdf_queryset.annotate(
                history_date_text=Cast("report_date", output_field=CharField()),
                has_matching_stock=Exists(matching_pdf_stock),
            ).filter(pdf_search)
        for pdf in pdf_queryset:
            if pdf.is_processed:
                status = "Processed"
            elif pdf.processing_error:
                status = "Failed"
            else:
                status = "Pending"
            rows.append({
                "market_date": pdf.report_date,
                "document_name": pdf.name,
                "file_name": pdf.file.name.rsplit("/", 1)[-1] if pdf.file else "",
                "source": "pdf",
                "source_label": "PDF Scraper",
                "timestamp": pdf.uploaded_at,
                "status": status,
                "records_count": pdf.extracted_record_count,
                "verified_count": None,
                "held_count": None,
                "view_url_name": "extracted-data",
                "view_pk": pdf.pk,
            })

    if source_filter in ("all", "psx"):
        psx_queryset = (
            MarketSnapshot.objects.filter(
                source=MarketSnapshot.Source.PSX,
                publication_status__in=("FULLY_VERIFIED", "PARTIALLY_VERIFIED"),
            )
            .defer("source_archive")
            .annotate(
                records_count=Count("records"),
                verified_count=Count(
                    "records",
                    filter=Q(records__eligibility_status="VERIFIED", records__is_validated=True),
                ),
                held_count=Count(
                    "records",
                    filter=Q(records__eligibility_status="PENDING"),
                ),
            )
            .order_by("-imported_at", "-pk")
        )
        if market_date is not None:
            psx_queryset = psx_queryset.filter(market_date=market_date)
        if search_text:
            matching_psx_stock = MarketRecord.objects.filter(
                snapshot_id=OuterRef("pk"),
            ).filter(
                Q(symbol__icontains=search_text) | Q(company_name__icontains=search_text),
            )
            psx_search = (
                Q(history_date_text__icontains=search_text)
                | Q(has_matching_stock=True)
            )
            if len(search_text) >= 3 and search_text.casefold() in "psx scraper":
                psx_search |= Q(pk__isnull=False)
            psx_queryset = psx_queryset.annotate(
                history_date_text=Cast("market_date", output_field=CharField()),
                has_matching_stock=Exists(matching_psx_stock),
            ).filter(psx_search)
        for snapshot in psx_queryset:
            quarantined = snapshot.coverage.get("quarantined_rows", []) if isinstance(snapshot.coverage, dict) else []
            if isinstance(quarantined, (list, tuple, dict)):
                quarantined_count = len(quarantined)
            else:
                quarantined_count = quarantined
            rows.append({
                "market_date": snapshot.market_date,
                "source": "psx",
                "source_label": "PSX Scraper",
                "timestamp": snapshot.imported_at,
                "status": snapshot.get_import_status_display(),
                "records_count": snapshot.records_count,
                "verified_count": snapshot.verified_count,
                "held_count": snapshot.held_count,
                "quarantined_count": quarantined_count,
                "view_url_name": "psx-scraped-data",
                "view_pk": snapshot.pk,
            })

    rows.sort(key=lambda row: (row["timestamp"], row["source"] == "pdf"), reverse=True)
    return rows


@module_permission_required("pdf_management")
@ratelimit(key="user", rate="20/h", method="POST", block=True)
@require_http_methods(["GET", "POST"])
def market_data_scraper(request):
    setting = MarketDataSourcePriority.objects.filter(pk=1).first()
    current_priority = (setting.priority if setting
                        else MarketDataSourcePriority.Priority.PSX_FIRST)
    can_manage_priority = request.user.is_staff or request.user.is_superuser
    can_commit_psx = can_commit_import(request.user)
    psx_form = PSXImportDateForm()
    psx_error = None
    psx_selected_date = None
    psx_archive_form = PSXArchiveUploadForm()
    psx_archive_error = None
    psx_archive_success = None
    pdf_form = PDFDocumentForm()
    pdf_error = None
    pdf_success = None
    response_status = 200
    source_filter = (request.GET.get("source") or "all").strip().lower()
    if source_filter not in ("all", "psx", "pdf"):
        source_filter = "all"
    raw_search = request.GET.get("q") or request.POST.get("q") or ""
    search_text = "".join(character for character in raw_search if character.isprintable()).strip()
    search_text = search_text[:MAX_HISTORY_QUERY_LENGTH]
    date_text = (request.GET.get("date") or request.POST.get("date") or "").strip()
    market_date_filter = None
    if date_text:
        try:
            market_date_filter = datetime.strptime(date_text, "%Y-%m-%d").date()
        except ValueError:
            date_text = ""

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "psx_import":
            if not can_commit_psx:
                raise PermissionDenied("PSX import operator permissions are required.")
            psx_form = PSXImportDateForm(request.POST)
            if psx_form.is_valid():
                day = psx_form.cleaned_data["market_date"]
                try:
                    result = scrape_and_import_psx(day)
                    public_result = _public_result(result)
                    if result.success:
                        messages.success(request, "PSX scrape and import completed.")
                        if public_result.get("status") == "PARTIALLY_VERIFIED":
                            messages.warning(request, "PSX data imported with partial coverage.")
                    else:
                        messages.error(request, "PSX import failed safely: " + ", ".join(result.reason_codes))
                    params = {"source": "psx", "history_page": request.POST.get("history_page", 1),
                              "history_page_size": request.POST.get("history_page_size", 10),
                              "psx_message": "1"}
                    if search_text:
                        params["q"] = search_text
                    if date_text:
                        params["date"] = date_text
                    return redirect(f'{reverse("market-data-scraper")}?{urlencode(params)}#import-history')
                except DatabaseError:
                    psx_error = "Database operation failed. No accepted market data was published."
                    response_status = 503
                except (psx_downloader.PSXError, OSError, ValueError) as exc:
                    psx_error = str(exc)
                    response_status = 502
            else:
                response_status = 400
        elif action == "psx_archive_upload":
            if not can_commit_psx:
                raise PermissionDenied("PSX import operator permissions are required.")
            psx_archive_form = PSXArchiveUploadForm(request.POST, request.FILES)
            if psx_archive_form.is_valid():
                day = psx_archive_form.cleaned_data["market_date"]
                archive = psx_archive_form.cleaned_data["archive"]
                try:
                    payload = archive.read(psx_downloader.MAX_DOWNLOAD_BYTES + 1)
                    if len(payload) > psx_downloader.MAX_DOWNLOAD_BYTES:
                        psx_archive_error = "The PSX archive exceeds the 5 MB size limit."
                        response_status = 400
                    else:
                        result = scrape_and_import_psx(day, payload=payload)
                        public_result = _public_result(result)
                        if result.success:
                            psx_archive_success = "Official PSX .Z archive validated and imported."
                            messages.success(request, psx_archive_success)
                            if public_result.get("status") == "PARTIALLY_VERIFIED":
                                messages.warning(request, "PSX data imported with partial coverage.")
                        else:
                            psx_archive_error = "PSX archive import blocked safely: " + ", ".join(result.reason_codes)
                            response_status = 422
                except DatabaseError:
                    psx_archive_error = "Database operation failed. No accepted market data was published."
                    response_status = 503
                except (psx_downloader.PSXError, OSError, ValueError) as exc:
                    psx_archive_error = str(exc)
                    response_status = 422
            else:
                psx_archive_error = "Please correct the PSX archive upload."
                response_status = 400
        else:
            if action == "pdf_upload":
                if (not has_module_permission(request.user, "pdf_upload", "create")
                        or not has_module_permission(request.user, "pdf_processing", "create")):
                    raise PermissionDenied("PDF upload and processing permissions are required.")
                pdf_form = PDFDocumentForm(request.POST, request.FILES)
                if pdf_form.is_valid():
                    uploaded_file = request.FILES.get("file")
                    if not uploaded_file:
                        pdf_error = "Please select a PDF file before uploading."
                        response_status = 400
                    else:
                        result = upload_pdf_document(pdf_form, uploaded_file)
                        if result.status == "duplicate":
                            pdf_error = "This PDF has already been uploaded."
                            response_status = 409
                        elif result.status == "success":
                            pdf_success = "PDF uploaded and processed successfully."
                            messages.success(request, pdf_success)
                            params = {"source": source_filter,
                                      "history_page": request.POST.get("history_page", 1),
                                      "history_page_size": request.POST.get("history_page_size", 10)}
                            if search_text:
                                params["q"] = search_text
                            if date_text:
                                params["date"] = date_text
                            return redirect(f'{reverse("market-data-scraper")}?{urlencode(params)}')
                        else:
                            pdf_error = "PDF upload completed, but processing failed. The error was logged for an administrator."
                            response_status = 502
                else:
                    pdf_error = "Please correct the PDF upload validation errors."
                    response_status = 400
            elif action in (None, "priority"):
                if not can_manage_priority:
                    raise PermissionDenied("Administrator access is required to change source priority.")
                form = MarketDataSourcePriorityForm(request.POST)
                if form.is_valid():
                    priority = form.cleaned_data["priority"]
                    with transaction.atomic():
                        setting, _ = MarketDataSourcePriority.objects.select_for_update().get_or_create(
                            pk=1,
                            defaults={"priority": priority},
                        )
                        if setting.priority != priority:
                            setting.priority = priority
                            setting.save(update_fields=["priority", "updated_at"])
                    messages.success(request, "Default data source priority saved.")
                    redirect_source = (request.POST.get("source") or "all").strip().lower()
                    if redirect_source not in ("all", "psx", "pdf"):
                        redirect_source = "all"
                    redirect_page = request.POST.get("history_page") or "1"
                    params = {
                        "source": redirect_source,
                        "history_page": redirect_page,
                        "history_page_size": request.POST.get("history_page_size", 10),
                    }
                    if search_text:
                        params["q"] = search_text
                    if date_text:
                        params["date"] = date_text
                    return redirect(f'{reverse("market-data-scraper")}?{urlencode(params)}')

                messages.error(request, "Choose a valid data source priority.")
                response_status = 400
            else:
                return HttpResponseBadRequest("Unknown market data scraper action.")
    else:
        form = MarketDataSourcePriorityForm(initial={"priority": current_priority})

    if "form" not in locals() or isinstance(locals().get("form"), PSXImportDateForm):
        form = MarketDataSourcePriorityForm(initial={"priority": current_priority})

    history = _combined_import_history(source_filter, search_text, market_date_filter)
    pagination = paginate(
        request,
        history,
        page_param="history_page",
        page_size_param="history_page_size",
    )
    history_page = pagination["page_obj"]
    history_paginator = pagination["paginator"]

    context = {
        "priority_form": form,
        "current_priority": current_priority,
        "current_priority_label": dict(MarketDataSourcePriority.Priority.choices)[current_priority],
        "can_manage_priority": can_manage_priority,
        "source_filter": source_filter,
        "history_search": search_text,
        "history_date": date_text,
        "history_page": history_page,
        "history_paginator": history_paginator,
        "psx_form": psx_form,
        "psx_error": psx_error,
        "psx_selected_date": psx_selected_date,
        "can_commit_psx": can_commit_psx,
        "psx_archive_form": psx_archive_form,
        "psx_archive_error": psx_archive_error,
        "psx_archive_success": psx_archive_success,
        "pdf_form": pdf_form,
        "pdf_error": pdf_error,
        "pdf_success": pdf_success,
        **pagination,
    }
    return render(request, "pages/market-data-scraper.html", context, status=response_status)
