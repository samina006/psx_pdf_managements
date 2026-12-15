from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from decimal import Decimal


class PDFDocument(models.Model):
    name = models.CharField(max_length=255)
    file = models.FileField(upload_to="pdfs/")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    report_date = models.DateField(null=True, blank=True)
    report_time = models.TimeField(null=True, blank=True)

    is_processed = models.BooleanField(default=False)
    processing_error = models.TextField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    file_hash = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["report_date", "report_time"])]
        constraints = [
            models.UniqueConstraint(
                fields=["file_hash"],
                condition=models.Q(file_hash__isnull=False) & ~models.Q(file_hash=""),
                name="unique_nonempty_pdf_file_hash",
            ),
        ]

    def __str__(self):
        return self.name


class ExtractedCompanyRecord(models.Model):
    pdf_document = models.ForeignKey(
        PDFDocument,
        on_delete=models.CASCADE,
        related_name="extracted_companies",
    )
    company_name = models.CharField(max_length=255)
    symbol = models.CharField(max_length=50, blank=True)
    sector = models.CharField(max_length=255, blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    change_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    change_percent = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    volume = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["company_name"]
        indexes = [
            models.Index(fields=["symbol"]),
            models.Index(fields=["sector"]),
            models.Index(fields=["pdf_document", "symbol"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pdf_document", "symbol"],
                name="unique_pdf_company_symbol",
            ),
        ]

    def __str__(self):
        return self.company_name


class ComparisonResult(models.Model):
    previous_pdf = models.ForeignKey(
        PDFDocument,
        on_delete=models.CASCADE,
        related_name="previous_comparisons",
        null=True,
        blank=True,
    )

    current_pdf = models.ForeignKey(
        PDFDocument,
        on_delete=models.CASCADE,
        related_name="current_comparisons",
    )

    symbol = models.CharField(max_length=50)
    company_name = models.CharField(max_length=255)

    status = models.CharField(
        max_length=20,
        choices=[
            ("NEW", "NEW"),
            ("REMOVED", "REMOVED"),
            ("EXISTING", "EXISTING"),
        ],
    )

    previous_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    current_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["current_pdf", "symbol"],
                name="unique_comparison_current_pdf_symbol",
            ),
        ]

    def __str__(self):
        return f"{self.symbol} - {self.status}"


class GeneratedReport(models.Model):
    REPORT_TYPES = [
        ("daily", "Daily Report"),
        ("weekly", "Weekly Report"),
        ("monthly", "Monthly Report"),
        ("quarterly", "Quarterly Report"),
    ]

    report_type = models.CharField(max_length=20, choices=REPORT_TYPES)
    name = models.CharField(max_length=255)
    date_from = models.DateField()
    date_to = models.DateField()
    file = models.FileField(upload_to="reports/")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_market_reports",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


MARKET_VALUE_FIELDS = ("company_name", "sector", "price", "change_value",
                       "change_percent", "volume", "open_price", "high_price",
                       "low_price", "close_price")
MARKET_PRICE_FIELDS = ("price", "open_price", "high_price", "low_price", "close_price")


class MarketPublicationStatus(models.TextChoices):
    FULLY_VERIFIED = "FULLY_VERIFIED", "Fully verified"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED", "Partially verified"
    PENDING = "PENDING", "Pending"
    FAILED = "FAILED", "Failed"


class MarketSnapshot(models.Model):
    class Source(models.TextChoices):
        PDF = "PDF", "PDF"
        PSX = "PSX", "PSX"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        COMPLETE = "COMPLETE", "Complete"
        FAILED = "FAILED", "Failed"

    market_date = models.DateField(db_index=True)
    source = models.CharField(max_length=3, choices=Source.choices)
    import_status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    # Stable identity independent of backfill/import order: pdf:<original pk> or psx:<date>.
    source_key = models.CharField(max_length=100, unique=True)
    source_file = models.CharField(max_length=500, blank=True)  # reference only; no file copying
    source_url = models.URLField(max_length=500, blank=True)
    checksum = models.CharField(max_length=64, blank=True, validators=[
        RegexValidator(r"\A[0-9a-f]{64}\Z", "Expected lowercase SHA-256")])
    imported_at = models.DateTimeField(auto_now_add=True)
    source_timestamp = models.DateTimeField(null=True, blank=True)
    processing_error = models.TextField(blank=True)
    # Publication is independent of the legacy processing status. A partial
    # PSX snapshot keeps import_status=PENDING and never implies full coverage.
    publication_status = models.CharField(max_length=20, choices=MarketPublicationStatus.choices,
                                          default=MarketPublicationStatus.PENDING)
    publication_policy = models.CharField(max_length=100, blank=True)
    preparation_id = models.CharField(max_length=64, blank=True)
    coverage = models.JSONField(default=dict, blank=True)
    source_archive = models.BinaryField(null=True, blank=True)
    original_pdf = models.OneToOneField(PDFDocument, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="market_snapshot")

    class Meta:
        indexes = [models.Index(fields=["market_date", "source", "import_status"], name="market_date_source_status")]
        constraints = [
            models.UniqueConstraint(fields=["market_date"], condition=models.Q(source="PSX"), name="one_psx_snapshot_per_date"),
            models.CheckConstraint(condition=models.Q(source__in=["PDF", "PSX"]), name="market_snapshot_source_valid"),
            models.CheckConstraint(condition=models.Q(import_status__in=["PENDING", "COMPLETE", "FAILED"]), name="market_snapshot_status_valid"),
            models.CheckConstraint(condition=models.Q(source="PDF") | models.Q(original_pdf__isnull=True), name="psx_snapshot_no_pdf"),
            models.CheckConstraint(condition=models.Q(publication_status__in=MarketPublicationStatus.values), name="market_publication_status_valid"),
            models.CheckConstraint(condition=~models.Q(publication_status="FULLY_VERIFIED") | models.Q(import_status="COMPLETE"), name="market_full_requires_complete"),
        ]

    def clean(self):
        super().clean()
        if self.original_pdf_id and self.original_pdf.report_date != self.market_date:
            raise ValidationError("Snapshot date must match the original PDF date")
        if self.source == self.Source.PSX:
            from .psx_downloader import source_url
            if self.source_key != f"psx:{self.market_date}" or self.source_url != source_url(self.market_date):
                raise ValidationError("PSX identity and URL must match the official date endpoint")
            if not self.checksum:
                raise ValidationError("PSX snapshots require a checksum")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class MarketRecord(models.Model):
    snapshot = models.ForeignKey(MarketSnapshot, on_delete=models.CASCADE, related_name="records")
    symbol = models.CharField(max_length=50, db_index=True, validators=[
        RegexValidator(r"\A[A-Z0-9][A-Z0-9.-]*\Z", "Invalid canonical symbol")])
    company_name = models.CharField(max_length=255)
    sector = models.CharField(max_length=255, blank=True)
    price = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(Decimal("0"))])
    change_value = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    change_percent = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    volume = models.PositiveBigIntegerField(null=True, blank=True)
    open_price = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(Decimal("0"))])
    high_price = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(Decimal("0"))])
    low_price = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(Decimal("0"))])
    close_price = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(Decimal("0"))])
    is_validated = models.BooleanField(default=False)
    # Semantic verification per field. Positional PSX numerics remain in payload only.
    verified_fields = models.JSONField(default=list, blank=True)
    source_payload = models.JSONField(default=dict, blank=True)
    eligibility_status = models.CharField(max_length=8, choices=[("PENDING", "Pending"), ("VERIFIED", "Verified")], default="PENDING")
    units = models.JSONField(default=dict, blank=True)
    instrument_type = models.CharField(max_length=40, blank=True)
    original_pdf_record = models.OneToOneField(ExtractedCompanyRecord, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="market_record")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "symbol"], name="unique_market_snapshot_symbol"),
            models.CheckConstraint(condition=~models.Q(symbol=""), name="market_symbol_nonempty"),
            models.CheckConstraint(condition=models.Q(eligibility_status__in=["PENDING", "VERIFIED"]), name="market_record_eligibility_valid"),
            *[models.CheckConstraint(condition=models.Q(**{f"{name}__isnull": True}) | models.Q(**{f"{name}__gte": 0}), name=f"market_{name}_nonnegative") for name in (*MARKET_PRICE_FIELDS, "volume")],
        ]

    def clean(self):
        super().clean()
        if not isinstance(self.verified_fields, list) or any(name not in MARKET_VALUE_FIELDS for name in self.verified_fields):
            raise ValidationError({"verified_fields": "Expected a list of common field names"})
        if self.original_pdf_record_id:
            original = self.original_pdf_record
            if self.snapshot.source != "PDF" or original.pdf_document_id != self.snapshot.original_pdf_id:
                raise ValidationError("Original record must belong to the snapshot PDF")
        if self.snapshot.source == "PSX":
            for name in MARKET_VALUE_FIELDS:
                if getattr(self, name) not in (None, "") and name not in self.verified_fields:
                    raise ValidationError(f"PSX field {name} requires confirmed semantics")

    def save(self, *args, **kwargs):
        self.symbol = self.symbol.strip().upper()
        if self.volume is not None and (isinstance(self.volume, bool) or
                not isinstance(self.volume, (int, str)) or
                (isinstance(self.volume, str) and not self.volume.isascii()) or
                (isinstance(self.volume, str) and not self.volume.isdigit())):
            raise ValidationError({"volume": "Use a nonnegative integer, not a fractional quantity"})
        # Reject binary floating-point input rather than silently converting it.
        for name in (*MARKET_PRICE_FIELDS, "change_value", "change_percent"):
            if isinstance(getattr(self, name), float):
                raise ValidationError({name: "Use Decimal or decimal strings, not float"})
        self.full_clean()
        return super().save(*args, **kwargs)


class PSXImportAttempt(models.Model):
    """Durable submissions, including rejected corrections; never canonical data."""
    market_date = models.DateField(db_index=True)
    source_url = models.URLField(max_length=500)
    checksum = models.CharField(max_length=64, blank=True)
    source_archive = models.BinaryField(null=True, blank=True)
    preparation_id = models.CharField(max_length=64, blank=True)
    publish_partial = models.BooleanField(default=False)
    outcome = models.CharField(max_length=9, choices=[("RUNNING", "Running"), ("SUCCEEDED", "Succeeded"), ("FAILED", "Failed")], default="RUNNING")
    report = models.JSONField(default=dict, blank=True)
    snapshot = models.ForeignKey(MarketSnapshot, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="psx_import_attempts")
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(outcome__in=["RUNNING", "SUCCEEDED", "FAILED"]), name="psx_attempt_outcome_valid")]
