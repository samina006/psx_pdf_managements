# PSX Trading Django Project — Technical Documentation

## 1. Project overview

This is a Django server-rendered application for storing PSX market reports uploaded as PDFs and presenting extracted market data through dashboards, comparisons, company history, analytics, watchlists, alerts, and downloadable reports. The project also has client-account and module-permission features.

The implementation is **PDF-driven**: the principal market data models are attached to a `PDFDocument`, and the dashboard and analytics views query processed PDF records. The code does not currently download market data from PSX, expose a general-purpose REST API, or schedule daily imports.

### Current end-to-end flow

1. A signed-in user opens PDF Management and submits a PDF.
2. `PDFDocumentForm.clean_file()` checks basic file validity and safety conditions.
3. `pdf_management()` calculates a SHA-256 hash, rejects an already-uploaded file, saves the PDF under media storage, and calls `process_pdf_document()`.
4. The scraper reads date/time and market rows from the PDF using `pdfplumber`.
5. In a database transaction, the processor saves the extracted rows, compares them with the latest earlier-dated processed PDF, and marks the PDF processed.
6. Market alerts are dispatched after the transaction; alert-delivery failures are logged separately and do not undo the saved extraction.
7. Dashboard and market pages select processed PDFs and render their associated `ExtractedCompanyRecord` rows.

Primary implementation references: `pdfs/views.py:1158` (`pdf_management`), `scraper/forms.py:42` (`PDFDocumentForm`), `scraper/utils.py:423` (`process_pdf_document`), `pdfs/services.py:16` (`dispatch_market_alerts`), and `pdfs/views.py:94` (`home`).

### Implemented feature areas

- PDF upload, validation, duplicate-file detection, processing status, extraction details, and deletion.
- Dashboard metrics, gainers/losers, volume leaders, market breadth, sector performance, and market insights.
- Daily market explorer with date selection, volume ranking, new/existing/removed symbols, history, and pagination.
- Company analysis with report-date selection, saved price history, a simple history chart, and CSV export.
- Market analytics with date/range, company, symbol, sector, status, trend, price, percentage-change, and volume filters.
- Market comparison, company price history across up to five dates, and a search screener.
- PDF report generation and report downloads.
- Client profiles, per-module permissions, watchlists, configurable alerts, and alert history/email attempts.
- Login/logout/password change, Django admin, liveness/readiness checks, and production configuration checks.

These features operate on the saved PDF extraction records; they are not evidence of a live PSX feed.

## 2. Project structure

### Django applications and project package

| Directory | Responsibility |
|---|---|
| `pdf_managements/` | Django project configuration: settings, root URL routing, ASGI and WSGI entry points. |
| `pdfs/` | Main application UI and business views; tenant/client, permission, watchlist, and alert models; alert service; navigation, authorization, health, and production-check helpers. Despite its name, this app imports its main market-document models and PDF parser from `scraper`. |
| `scraper/` | PDF upload form, PDF/document/extracted-record/comparison/report models, PDF extraction and persistence utilities. `scraper/views.py` is currently only a placeholder and is not included in the URL configuration. |

Both `pdfs` and `scraper` are in `INSTALLED_APPS` (`pdf_managements/settings.py:62`). Django's built-in auth, sessions, messages, static-files and admin apps are also enabled; `axes` provides login-attempt protection.

### Important files and folders

| Path | Purpose |
|---|---|
| `manage.py` | Django management-command entry point. |
| `pdf_managements/settings.py` | Runtime settings, installed apps, middleware, database selection, storage paths, limits, authentication, and logging configuration. |
| `pdf_managements/urls.py` | Root URL configuration, account/admin/health routes, inclusion of `pdfs.urls`, error handlers, and development/optional media serving. |
| `pdf_managements/wsgi.py`, `pdf_managements/asgi.py` | WSGI and ASGI application objects. |
| `pdfs/views.py` | Dashboard, analysis, upload orchestration, report, watchlist, profile, and other page request handlers. |
| `pdfs/urls.py` | Named application routes. |
| `pdfs/models.py` | Client account, permissions, settings, alerts, watchlist, and legacy `ScrapedRecord` models. |
| `pdfs/authz.py`, `pdfs/context_processors.py` | Permission checks and navigation permissions exposed to templates. |
| `pdfs/services.py` | Market alert creation and email dispatch after processing. |
| `pdfs/forms.py` | Client/profile/settings forms. |
| `pdfs/health.py`, `pdfs/middleware.py`, `pdfs/error_views.py` | Health endpoints, security headers, and custom error pages. |
| `pdfs/management/commands/verify_production.py` | Validates production configuration; invoked as a Django management command. |
| `pdfs/migrations/`, `scraper/migrations/` | Database schema history. The scraper app migrations include a cleanup migration and unique constraints for extracted records and comparisons. |
| `pdfs/tests.py`, `pdfs/test_*.py` | Unit, end-to-end, security, and production-readiness tests. |
| `scraper/models.py` | `PDFDocument`, `ExtractedCompanyRecord`, `ComparisonResult`, and `GeneratedReport`. |
| `scraper/forms.py` | `PDFDocumentForm` and uploaded-PDF checks. |
| `scraper/utils.py` | PDF text/table/date parsing, record normalization, hashing, persistence, comparison, and table-display formatting. |
| `templates/base.html`, `templates/index.html`, `templates/pages/` | Shared shell, dashboard, and current page templates. |
| `templates/registration/`, `templates/errors/` | Login/password-change and error templates. |
| `templates/` root-level page-name templates | Additional copies of page templates exist alongside `templates/pages/`; the current views generally render the `pages/` versions. |
| `static/css/styles.css`, `static/js/main.js` | Shared styling and browser-side navigation, theme, filtering/selection, and form interactions. |
| `media/pdfs/`, `media/reports/` | Runtime file-storage locations configured through Django media storage. Media contents are user/application data, not source code. |
| `scripts/generate_report.py` | Standalone HTTP/cookie-based report-page exercise script; it is not an application route or scheduled importer. |
| `Dockerfile`, `Procfile`, `requirements.txt` | Container and process startup configuration and Python dependencies. |
| `docs/` | Existing operational, compliance, security, and project overview documents. |

### Application entry points

- Local development/management: `python manage.py ...` (the Python executable/virtual environment is deployment-specific).
- WSGI production target: `pdf_managements.wsgi:application`; the `Dockerfile` starts Gunicorn with this target.
- ASGI target: `pdf_managements.asgi:application`.
- Root page routes are mounted by `pdf_managements/urls.py` through `include('pdfs.urls')`.

The active container command uses Gunicorn with multiple workers and threads. No scheduled-import process is declared in the `Dockerfile` or `Procfile`.

## 3. Database and models

### Database and file storage

`pdf_managements/settings.py` reads a database URL from the environment when configured; otherwise it uses SQLite at the project-root `db.sqlite3` in non-production configuration. Production settings require a database URL unless the explicit SQLite-in-production option is enabled. PostgreSQL support is included in the dependencies.

Uploaded documents use Django's default filesystem storage and `MEDIA_ROOT`; `PDFDocument.file` stores its path, while document metadata and extracted records are stored in the relational database. `MEDIA_ROOT` is configurable. The code configures static files separately from media files.

### Market-data models (`scraper/models.py`)

#### `PDFDocument`

Represents one uploaded market-report PDF and its processing lifecycle:

- `name`: display name derived from the uploaded filename (without extension in the upload view).
- `file`: source file, stored under `pdfs/`.
- `uploaded_at`: creation timestamp.
- `report_date`, `report_time`: nullable date/time read from report contents.
- `is_processed`: whether extraction and comparison completed.
- `processing_error`: nullable processing failure detail.
- `processed_at`: nullable processing timestamp.
- `file_hash`: nullable SHA-256 digest of the source file.

There is an index on `(report_date, report_time)` and a conditional unique constraint on non-null/non-empty `file_hash`. The upload view also checks for an existing hash before saving, and handles a concurrent uniqueness conflict.

#### `ExtractedCompanyRecord`

One parsed company/market row belonging to one PDF via `pdf_document` (foreign key with `CASCADE`, reverse name `extracted_companies`):

- `company_name`, `symbol`, `sector`
- `price`: a single price value; the code does not name it “close”.
- `change_value`, `change_percent`
- `volume`
- `created_at`

The schema has no open, high, low, or close columns. It indexes `symbol`, `sector`, and `(pdf_document, symbol)`, and enforces uniqueness of `(pdf_document, symbol)`. Rows are ordered by company name.

#### `ComparisonResult`

Stores one symbol's comparison for a current PDF:

- `previous_pdf`: optional foreign key to the prior document (`CASCADE`).
- `current_pdf`: required foreign key to the compared document (`CASCADE`).
- `symbol`, `company_name`
- `status`: `NEW`, `REMOVED`, or `EXISTING`.
- `previous_price`, `current_price`: nullable decimals.
- `created_at`

It has a unique constraint on `(current_pdf, symbol)`. A first report with no earlier-dated processed PDF has no comparison rows. The comparison logic keys records by symbol.

#### `GeneratedReport`

Stores a generated report artifact and its metadata:

- `report_type`: daily, weekly, monthly, or quarterly.
- `name`, `date_from`, `date_to`
- `file`: generated PDF under `reports/`.
- `created_by`: optional user foreign key (`SET_NULL`).
- `created_at`

Reports are ordered newest first.

### Client, access, and user-feature models (`pdfs/models.py`)

#### `ScrapedRecord` (legacy/separate record shape)

Fields: `symbol`, `company`, `sector`, nullable `price`, string `change_percent`, nullable `volume`, string `trend`, nullable `date`, and `created_at`. It has no declared unique constraint and is not the model used by current dashboard queries. `import_data_from_folder()` in `pdfs/views.py:1703` can create records in it from JSON, but that helper is not wired to a URL. Do not confuse this model with `scraper.ExtractedCompanyRecord`.

#### `ClientCompany`

Represents a client account, not a PSX-listed company. It has a one-to-one link to Django's configured user model, `company_name`, optional `contact_name` and `phone`, and created/updated timestamps. Its `is_active` property reflects the linked user's active state.

#### `ModulePermission`

Belongs to a client company and stores a module code plus `can_view`, `can_create`, `can_edit`, `can_delete`, and `can_export` flags. `(company, module)` is unique. Module choices include dashboard, PDF management/upload/processing, analytics, reports, watchlist, alerts, and settings.

#### `CompanySettings`

One-to-one with `ClientCompany`. Stores `email_notifications`, `watchlist_alerts`, `default_market`, `timezone`, and `updated_at`. Its timezone preference defaults to Asia/Karachi, while the Django project timezone itself is UTC; the code does not use the client preference as the global project timezone.

#### `AlertSetting`

Belongs to a client company; stores alert type (`price_change`, `watchlist_movement`, or `volume_movement`), enabled state, and a decimal threshold validated as non-negative. `(company, alert_type)` is unique.

#### `WatchlistEntry`

Belongs to a client company; stores `symbol`, optional notes, and creation timestamp. Its `save()` strips whitespace and uppercases the symbol. `(company, symbol)` is unique and indexed.

#### `AlertHistory`

Belongs to a client company; stores alert type, symbol, message, optional triggered value and threshold, email status (`pending`, `sent`, `failed`, `skipped`), error text, creation time, and optional sent time. It is indexed by company/time and symbol.

### Relationships and duplicate prevention

- One `PDFDocument` has many extracted company records and comparison rows; deleting the PDF cascades to these database records. The delete view also deletes the stored PDF file.
- A comparison references the current and optionally previous PDF.
- A generated report may be associated with its creating user; deleting the user leaves the report and sets that relationship to null.
- A client company is tied one-to-one to an auth user and owns permissions, settings, alert settings, watchlist entries, and alert history.
- Duplicate **files** are prevented by SHA-256 hash at upload and a conditional database uniqueness constraint.
- Duplicate **symbols within the same PDF** and duplicate **comparison symbols for a current PDF** are prevented by database constraints.
- There is no unique constraint for a market date plus symbol across all documents/import sources. Multiple different PDF files with the same report date can be saved; the latest selection logic generally chooses one of them by report date/time/upload time.
- In `save_extracted_data()`, symbols are trimmed and uppercased and repeated symbols in the same parser result are collapsed to the last record encountered before insertion.

## 4. PDF upload and data extraction

### Exact upload and processing code

The upload UI and orchestration are in `pdfs/views.py:1158` (`pdf_management`). The upload form is `PDFDocumentForm` in `scraper/forms.py:42`, with checks in `clean_file()` at line 47. Parsing, saving, and comparison are in `scraper/utils.py`.

### Upload validation

The form requires a non-empty upload, enforces `PDF_UPLOAD_MAX_BYTES` (default 15 MiB) and `PDF_UPLOAD_MAX_PAGES` (default 500), requires a `.pdf` filename and `%PDF-` header, and uses `pypdf.PdfReader` in strict mode to reject encrypted, empty-page, over-page-limit, malformed, and active-content PDFs. It also checks the PDF object tree for script/launch/form/embedded-file indicators and normalizes the filename. These checks are implemented in `scraper/forms.py:16-60`; the limits are configured in `pdf_managements/settings.py:209-210`.

### Libraries used

- `pdfplumber` (declared in `requirements.txt`) opens the PDF, extracts page text, and extracts words with their positions for table parsing (`scraper/utils.py:58`, `:103`).
- `pypdf` (declared in `requirements.txt`) validates the uploaded PDF and inspects its object structure (`scraper/forms.py`).
- Django models/forms, transactions, and file storage handle persistence and upload processing.

### Extraction logic and data shape

1. `extract_report_datetime()` (`scraper/utils.py:225`) scans extracted text for a labelled date if present, otherwise the first date matching supported patterns; it separately searches for a time.
2. `extract_company_information()` (`scraper/utils.py:363`) tries `_parse_pdf_table()` first. If that finds no rows, it extracts flattened page text and calls `parse_pdf_text()`.
3. `_parse_pdf_table()` (`scraper/utils.py:103`) uses `page.extract_words()` and groups rows using numeric tokens near the left page margin. It assigns fields by fixed horizontal coordinates:
   - symbol: x 60–108
   - company name: x 108–200
   - sector: x 200–315
   - price: x 315–355
   - change value: x 355–415
   - percentage change: x 415–475
   - volume: x 475–523
4. `_number_from_text()` (`scraper/utils.py:84`) extracts decimal or integer values from cells, allowing some stray characters. Sector normalization and recovery helpers use a hard-coded list of known sectors (`scraper/utils.py:21`, `:187-223`).
5. If positional parsing returns no rows, `parse_pdf_text()` (`scraper/utils.py:301`) splits text into lines, skips some headers/page links, treats the first token as symbol, takes `parts[-5]` through `parts[-2]` as price, change, percentage change, and volume, ignores the final token, and treats `parts[1:-5]` as the company/sector prefix. Invalid numeric rows are skipped.
6. Parsed records have the shape `{company_name, symbol, sector, price, change_value, change_percent, volume}`. No OHLC extraction or persistence is present.
7. `get_file_hash()` (`scraper/utils.py:377`) computes SHA-256. `save_extracted_data()` (`:396`) normalizes and de-duplicates symbols, then creates `ExtractedCompanyRecord` rows.
8. `process_pdf_document()` (`scraper/utils.py:423`) extracts metadata and records; it fails if there are no valid records or the report date cannot be read. It then performs document locking and, inside `transaction.atomic()`, saves date/time/hash, extracted records, comparisons, processing timestamp, and processed status.
9. `compare_with_previous_pdf()` (`scraper/utils.py:516`) selects the most recent processed PDF whose report date is strictly earlier and creates NEW/REMOVED/EXISTING results by symbol.
10. After the transaction, the processor attempts alert dispatch. Alert failures are logged and do not roll back the market rows.

### Sources of inaccurate or missing extracted values

- The positional parser assumes a stable page geometry, coordinate system, column boundaries, row alignment, and a leading numeric row marker. A revised PSX layout, different page size/rotation, wrapped cells, font/word grouping, or shifted columns can place values in the wrong fields or cause rows to be skipped.
- The text fallback runs only when positional parsing returns no records. If positional parsing returns some rows but misses others, the fallback does not supplement those missing rows.
- The fallback parser assumes a stable flattened text order and a fixed number/order of trailing numeric tokens. It can misidentify fields when company names, sectors, or values wrap or contain additional tokens.
- Date parsing uses a regex and may select the first date in report text when no labelled report date is recognized; a publication date, footer date, or other date could be mistaken for the market date.
- OCR-like glyph cleanup and fuzzy sector matching are heuristic. `_number_from_text()` can still misread unexpected watermark digits, separators, or malformed values; integer volume parsing removes non-digits.
- The parser silently skips malformed lines/rows and does not validate extracted values against market-domain bounds or reconcile row totals. A row that passes syntax checks can still be semantically wrong.
- The company/sector split and the list of recognized sectors are format-specific; newly introduced sectors or changed wording may be misclassified.
- Text extraction depends on a text-bearing PDF. A scanned/image-only PDF may yield no rows; no OCR engine is declared in `requirements.txt`.
- The schema stores `price`, not explicit open/high/low/close. **Not confirmed:** whether the PDF's single “price” column is intended to mean closing price.

## 5. Views, APIs, and URLs

### Root routes

Configured in `pdf_managements/urls.py`:

| Route | Handler | Behavior |
|---|---|---|
| `/health/live/` | `pdfs.health.live` | GET JSON liveness response. |
| `/health/ready/` | `pdfs.health.ready` | GET JSON readiness check for database and cache; returns 503 if unavailable. |
| `/admin/` | Django admin | Admin interface. |
| `/accounts/login/` | Django `LoginView` | Login page. |
| `/accounts/logout/` | Django `LogoutView` | Logout. |
| `/accounts/password-change/` | Django `PasswordChangeView` | Password change; redirects to settings on success. |
| `/` and `/pages/...` | `pdfs.urls` | Server-rendered market and account pages. |

`pdfs/urls.py:22-36` defines the following application routes:

| Route | View | Main behavior |
|---|---|---|
| `/` | `home` | Date-selected dashboard for processed PDF data. |
| `/pages/company-analysis/` | `company_analysis` | Symbol/company lookup, report history, chart, CSV export when `?download=csv`. |
| `/pages/settings/companies/<pk>/` | `client_company_detail` | Staff/admin client-account and permission management. |
| `/pages/daily-market-explorer/` | `daily_market_explorer` | Date/status selection, company rows, history, and pagination. |
| `/pages/market-analytics/` | `market_analysis` | Filtered market analytics and calculated aggregates. |
| `/pages/market-comparison/` | `market_comparison` | Current vs prior report comparisons. |
| `/pages/price-history/` | `price_history` | Symbol measurements across up to five report dates. |
| `/pages/pdf-management/` | `pdf_management` | GET upload/library page; POST validates, saves, and processes a PDF. |
| `/pages/extracted-data/<pk>/` | `pdf_details` | Paginated extracted rows for one PDF. |
| `/pages/pdf-management/<pk>/delete/` | `delete_pdf` | POST deletes a PDF and cascaded database data. |
| `/pages/reports/` | `reports` | GET generated-report library; POST creates a report PDF. |
| `/pages/reports/<pk>/download/` | `download_report` | Downloads a generated report. |
| `/pages/search-screener/` | `search_screener` | Searches and filters the latest saved market rows. |
| `/pages/settings/` | `settings` | Client preferences/alerts or staff client creation. |
| `/pages/watchlist/` | `watchlist` | Reads a client's watchlist; POST adds/removes symbols. |

The page views generally return rendered HTML and use Django messages/redirects for form outcomes. `company_analysis` can return CSV, and `health.live`/`health.ready` return JSON. **No general market-data REST/JSON API or scraper download endpoint is defined in the inspected URL configuration.** Module-level authorization is implemented by `pdfs/authz.py`; staff/superusers bypass module permissions, while client users are checked against their company's `ModulePermission`.

### Market-data selection and responses

- `_get_latest_pdf_for_date()` (`pdfs/views.py:343`) chooses the latest processed document, optionally for one report date, ordered by report date, report time, and upload timestamp.
- `_get_previous_pdf()` (`:353`) only considers documents with an earlier report date; other PDFs for the same date are not considered “previous.”
- `_build_comparison_results()` (`:364`) prefers saved `ComparisonResult` rows and can construct a comparison in memory if no saved rows exist.
- The dashboard, explorer, analytics, comparison, price-history, company-analysis, and screener views all query the PDF-related models in `scraper.models`.

## 6. Frontend and dashboard

### Templates and browser behavior

- Dashboard: `templates/index.html`.
- PDF upload and library: `templates/pages/pdf-management.html`.
- Explorer: `templates/pages/daily-market-explorer.html`.
- Analytics: `templates/pages/market-analytics.html`.
- Comparison: `templates/pages/market-comparison.html`.
- Company detail/history: `templates/pages/company-analysis.html`.
- Multi-date history: `templates/pages/price-history.html`.
- Additional active pages include `templates/pages/extracted-data.html`, `reports.html`, `search-screener.html`, `watchlist.html`, `settings.html`, and `client-company-detail.html`.
- `templates/base.html` provides shared navigation/layout; `static/css/styles.css` supplies styling; `static/js/main.js` handles theme and mobile-menu controls and small form/selection interactions. The market calculations are performed in Django views, not in a separate charting API.

### Dashboard and market calculations

`home()` (`pdfs/views.py:94`) uses the selected report's unique-symbol records and calculates:

- Total stocks, total volume, and NEW/REMOVED/EXISTING counts.
- Top three gainers and losers ranked by extracted `change_percent`.
- Top three volume leaders.
- Advancers, decliners, and unchanged counts and percentages.
- Average `change_percent` grouped by sector, plus generated text insights.

The dashboard renders these in `templates/index.html` with a date selector, metric cards, ranked lists, breadth/sector bar displays, and insight text. The “Top Gainers/Losers” lists are by percentage change, not by absolute share price. There is not a separate highest-price/lowest-price dashboard ranking in `home()`.

`daily_market_explorer()` supports available report dates and `all`, `top50`, `new`, `removed`, `existing`, and `history` views. The top 50 is based on volume; the history tab shows the latest processed document for each report date.

`market_analysis()` applies filters to saved records, calculates up/down/unchanged counts and percentages, sector aggregates, top volume-ranked records, and biggest gain/loss by percentage. It accepts single or comma-separated symbols/sectors and date/range filters. For date ranges it iterates records from those dates and keeps the first record per symbol according to its ordering; this is not a daily time-series aggregation.

`market_comparison()` derives percentage movement as `(current_price - previous_price) / previous_price * 100` for existing symbols where the previous price is non-null and non-zero. It reports new and removed entries separately, counts price rises/falls/unchanged, and summarizes sector counts.

`price_history()` selects up to five distinct report dates ending at the selected date and builds per-symbol price/change/volume/sector measurements. Its momentum score is the mean of available extracted percentage changes across those report rows; it is not calculated from OHLC candles.

`company_analysis()` finds a symbol in the selected PDF, displays saved rows by date, and builds a small price-history bar display from up to six saved rows. CSV export contains symbol, company, report date, price, change value, change percent, and volume.

Other calculation points include `search_screener()` for query/sector/price/change/volume filtering and `dispatch_market_alerts()` (`pdfs/services.py:16`) for percentage-change and volume-change thresholds. No view calculates or displays OHLC-based highs/lows because the model does not provide those fields.

## 7. Current problems and limitations

### Extraction and market data

- The extractor is tightly coupled to positional PDF coordinates and to one flattened-text fallback layout.
- The exact input layout and parser assumptions are embedded in code; there is no per-format detection/version selection or parser-quality report.
- There is no OCR fallback, quality threshold, operator review workflow, or row-level provenance indicating which parser path produced a value.
- Invalid or unparseable rows are skipped; when all rows fail, the processor raises a single “No valid market records” error rather than identifying each row's cause.
- No explicit Open/High/Low/Close fields are stored. The actual meaning and granularity of the PDF `price` are **Not confirmed** by the model/parser naming.
- The scraper and dashboard do not currently ingest or select records independently of `PDFDocument`.

### Validation, failures, and retry behavior

- Upload validation is comparatively thorough at the file boundary, but market-row validation is largely syntactic and layout-based; plausible-but-wrong numbers are not detected.
- A report date is mandatory for successful processing, while report time may be missing. The broad unlabelled-date fallback can select the wrong date.
- A failed PDF is retained with `is_processed=False` and a processing error, but the duplicate-hash check means the same exact file cannot be uploaded again while its document record remains. The existing UI offers deletion, not an explicit retry/reprocess action.
- A PDF can be successfully saved while extraction fails; the user is told processing failed and the document remains in the library.
- `PDFDocument` and `ExtractedCompanyRecord` support multiple files and dates, but only one exact file hash can exist. Different PDFs for the same date are allowed. Dashboard selection generally uses one latest PDF per date, and same-date documents are excluded from prior-report comparisons.
- The PDF report generator in `pdfs/views.py:1274` creates a minimal one-page PDF summary (period, processed-file count, unique-company count), not a detailed row-by-row market report.

### Import and operating limits

- `ScrapedRecord` is not the dashboard's market model and has no database duplicate protection; the JSON folder import helper simply creates rows and is not exposed by a URL.
- No PSX downloader/parser, task queue, periodic scheduler, retry policy, or import-run tracking model is present.
- `TIME_ZONE` is UTC (`pdf_managements/settings.py:169`); a client-company timezone preference exists but is not used as an application-wide timezone. A future “current date” import should define whether that means Asia/Karachi market date.
- Cache state is local-memory without a configured Redis URL; settings support optional Redis, and production verification expects shared Redis.
- The HTTP health endpoints are not market-data APIs. Most business pages require an authenticated user and appropriate module permission.

## 8. Future PSX market-summary downloader/parser integration

**Not implemented.** This section describes an integration design for the requested URL pattern:
`https://dps.psx.com.pk/download/mkt_summary/YYYY-MM-DD.Z`.

### Recommended separation of responsibilities

Keep the PDF path intact and add a distinct importer. Do not replace the PDF upload form or route the compressed download through `PDFDocumentForm`, which is specifically a PDF validator.

1. **UI and request handling:** Add a separate “Download PSX data” form/section, ideally on a clearly distinct import page or as a separate panel in PDF Management. Provide a date input, initialize it to the current PSX-local date, and submit to a new POST-only view. Keep the PDF form and its POST behavior unchanged. Enforce the same authentication/module-permission pattern and rate-limit network-triggering POSTs.
2. **Downloader service:** Add a focused service (for example, `scraper/psx_download.py` or a market-data service module) that accepts a validated `date`, constructs the URL from `YYYY-MM-DD`, performs a bounded-time HTTPS request, checks the status/content length/content type as appropriate, and records useful download/parse errors. Keep network access out of templates and model methods.
3. **Compressed payload parsing:** Confirm the actual `.Z` payload encoding and market-summary layout before implementing decompression or parsing. A `.Z` suffix alone does not establish which library/decoder or record format is required. Verify representative success, missing-date, malformed, and changed-layout files. **Payload encoding, headers, and exact field schema are Not confirmed from the current repository.**
4. **Shared normalization/validation:** Have both the PDF parser and the new parser produce a common typed market-row structure before persistence. The currently supported shape is symbol, company name, sector, price, change value, change percentage, and volume. Extend that shape with open/high/low/close only if the downloaded source actually provides them. Validate dates, normalized symbol, numeric precision/ranges, required identity fields, and source provenance in one reusable boundary. Do not invent missing values.
5. **Persistence and dashboard compatibility:** Existing `ExtractedCompanyRecord` is useful as a guide for the fields the UI consumes, but it requires a `PDFDocument` foreign key, which a `.Z` import is not. Avoid manufacturing a dummy PDF record or writing downloaded text into the PDF file field. Prefer a generic market-snapshot/import parent (date, source, status, checksum/source URL, timestamps, error metadata) with uniquely keyed market rows, then update market queries through a common repository/query layer. An alternative is to add an explicit nullable import relationship to extracted rows and refactor all selectors consistently; do not leave two independently queried datasets.
6. **Idempotency:** Add a database constraint matching the chosen model, typically unique `(snapshot, symbol)` and unique `(source, market_date)` (or a deliberate source/date/version key). Use a transaction and a documented policy for re-imports, corrected upstream files, and partial failures. File hash alone is not enough because the same logical date can be represented by different bytes. Enforce uniqueness in the database as well as checking in code.
7. **Scheduled operation:** Make the same import service callable from a Django management command, e.g. `manage.py import_psx_market_summary --date YYYY-MM-DD`; let the command default to the current Asia/Karachi market date. Schedule it outside the web request process using the deployment's scheduler (Windows Task Scheduler, cron, or a separately operated task runner). No scheduler/Celery package is currently declared; Redis alone does not schedule jobs. Persist run status and logs, make reruns safe, and account for PSX publication delays with bounded retries/backoff.
8. **Keep features working:** Update date selection, “latest/previous” report selection, explorer, analytics, comparison, price history, company analysis, reports, and alerts to query the common market snapshots/rows. Preserve existing templates' expected fields and status semantics or adapt them in one shared row adapter. Keep source labels/provenance available so users can distinguish PDF- and download-derived data. Preserve permission checks and existing PDF processing behavior.

### Files likely to change when implementation is approved

- `pdfs/urls.py` and `pdfs/views.py` (or a dedicated import view module) for the date form and POST result flow.
- `templates/pages/pdf-management.html` or a new import template for a separate download form; potentially navigation in `templates/base.html`.
- `scraper/utils.py` or a new downloader/parser service module for a shared normalization interface and PSX-specific download/decompression/parsing.
- `scraper/models.py` and new migration(s), or a dedicated market-data app, for generic import/snapshot and source-aware record constraints.
- Market queries and report/alert services in `pdfs/views.py` and `pdfs/services.py` so both sources feed the same user-visible features.
- `requirements.txt` only if the verified `.Z` format requires a new library; the current dependencies do not include a general-purpose HTTP client or a scheduler such as Celery.
- Tests for network success/failure, parser fixtures, validation, idempotency/concurrency, manual date selection, scheduled-command reruns, permissions, and unchanged PDF-upload/dashboard behavior.

### Main compatibility risks

- Changing the `PDFDocument` assumptions in view filters can silently hide imported rows from the dashboard or from generated reports.
- Mapping an upstream “last/close” value to existing `price` without confirming semantics can change comparisons and alerts.
- Precision, signs, separators, zero-volume rows, missing company metadata, and symbol formatting may differ between the PDF and the compressed feed.
- Same-day duplicate/corrected imports need a clear policy; report-date comparisons currently require strictly earlier dates.
- Downloader timeouts, upstream publication delay, HTTP errors, `.Z` decompression limits, unexpected content, and upstream layout changes must be visible and observable rather than treated as empty successful imports.
- Current permissions and tenant isolation must continue to apply even though the market snapshot itself may be global/shared market data.

## 9. Recommendations

### Reuse

- Reuse the output fields and display formatting in `scraper.utils.get_table_data()` and the existing `ExtractedCompanyRecord` consumers as a compatibility reference.
- Reuse `PDFDocument` processing lessons: SHA-256 hashing, uniqueness enforced at the database, transactional persistence, processing status/error fields, and structured logs.
- Reuse `_get_latest_pdf_for_date()`, `_get_previous_pdf()`, and `_build_comparison_results()` conceptually, but generalize them to source-neutral snapshots rather than adding special-case date lookups to each page.
- Reuse `pdfs.authz` permission helpers, Django messages, pagination, and existing market templates where possible.
- Reuse `pdfs.services.dispatch_market_alerts()` only after alert data access is generalized beyond PDF foreign keys.

### Common validated data structure

Define a typed, source-neutral normalized row (for example a dataclass or equivalent project-standard type) with at least:

`symbol`, `company_name`, `sector`, `market_date`, `price`, `change_value`, `change_percent`, `volume`, and `source`.

Add nullable `open`, `high`, `low`, and `close` only when supplied and confirmed by a source. A single normalization/validation function should trim and canonicalize symbols, parse decimals without floating-point conversion, validate non-negative integer volume and date, reject invalid required fields with an explicit error, and preserve source/import-run provenance. Make both `extract_company_information()` and the PSX parser return this shape (or adapt their output immediately before persistence). The database remains the final guard for duplicate snapshot/symbol rows.

### Documentation caveats / not confirmed

- The downloaded `.Z` file's actual compression format, payload schema, field meaning, publication timing, and error response behavior are **Not confirmed** by the checked-in source.
- Whether the existing PDF `price` field denotes close, last-traded price, or another PSX column is **Not confirmed**.
- The project has a local SQLite database file, but this document does not infer its current contents or production database state.
- No scheduled importer, PSX market-summary downloader, OHLC schema, or market-data REST API was found in the application code.
