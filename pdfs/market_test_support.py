"""Explicit common-data sample fixtures for legacy PDF screen regression tests.

No production adapter/backfill: tests now create both the original reference and
its already-migrated common copy, as required by the new read architecture.
"""
from scraper.market_data import _pdf_record
from scraper.models import ExtractedCompanyRecord, MarketSnapshot


def create_pdf_market_fixture(**kwargs):
    original = ExtractedCompanyRecord.objects.create(**kwargs)
    pdf = original.pdf_document
    if pdf.is_processed and pdf.report_date:
        snapshot, _ = MarketSnapshot.objects.get_or_create(source_key=f'pdf:{pdf.pk}', defaults=dict(
            market_date=pdf.report_date, source='PDF', import_status='COMPLETE', original_pdf=pdf,
            source_file=pdf.file.name, source_timestamp=pdf.uploaded_at))
        _pdf_record(snapshot, original).save()
    return original
