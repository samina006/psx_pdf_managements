import logging
import os

from django.conf import settings
from django.db import IntegrityError, transaction

from scraper.models import PDFDocument
from scraper.utils import get_file_hash, process_pdf_document


logger = logging.getLogger(__name__)


class PDFUploadResult:
    def __init__(self, *, status, pdf_document=None, records=None):
        self.status = status
        self.pdf_document = pdf_document
        self.records = records or []


def upload_pdf_document(form, uploaded_file, processor=None):
    """Reuse the established PDF form, hash, save and extraction sequence."""
    if processor is None:
        processor = process_pdf_document
    file_hash = get_file_hash(uploaded_file)
    if PDFDocument.objects.filter(file_hash=file_hash).exists():
        logger.info("Duplicate PDF upload rejected")
        return PDFUploadResult(status="duplicate")

    pdf_document = form.save(commit=False)
    pdf_document.name = os.path.splitext(uploaded_file.name)[0]
    pdf_document.file_hash = file_hash
    try:
        with transaction.atomic():
            pdf_document.save()
    except IntegrityError:
        pdf_document.file.delete(save=False)
        logger.info("Concurrent duplicate PDF upload rejected")
        return PDFUploadResult(status="duplicate")

    logger.info("PDF uploaded successfully and saved to database: %s", pdf_document.name)
    try:
        records = processor(pdf_document)
        logger.info("Scraping completed. Parsed %s records.", len(records))
        return PDFUploadResult(
            status="success",
            pdf_document=pdf_document,
            records=records,
        )
    except Exception as exc:
        logger.exception("PDF processing failed for %s", pdf_document.name)
        pdf_document.processing_error = (
            str(exc)
            if settings.DEBUG
            else "Processing failed. Review server logs for details."
        )
        pdf_document.is_processed = False
        pdf_document.save(update_fields=["processing_error", "is_processed"])
        return PDFUploadResult(
            status="processing_error",
            pdf_document=pdf_document,
        )
