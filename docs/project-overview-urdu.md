# PSX PDF Management System - Project Documentation

Yeh document is project mein istemal hone wali libraries, PDF processing, database management, application features, security aur deployment setup ko explain karta hai.

## 1. Project ka maqsad

Yeh Django-based web application Pakistan Stock Exchange (PSX) ki market report PDFs ko process karne ke liye banayi gayi hai. Is mein:

1. PSX market report PDFs upload hoti hain.
2. Uploaded files validate hoti hain.
3. Company, symbol, sector, price, change aur volume ka data extract hota hai.
4. Extracted data database mein save hota hai.
5. Current report ka previous report ke sath comparison hota hai.
6. Dashboard, analytics, search, watchlist, alerts aur generated reports provide kiye jate hain.

### Important wazahat

Current implementation PSX website ke live HTML pages ko `requests` ya Selenium ke zariye scrape nahi karti. Is ka main data source uploaded PSX PDF files hain. Is liye is project ko sab se behtar taur par is tarah describe kiya ja sakta hai:

> **PSX PDF ingestion, parsing, comparison aur analytics application**

Code mein kuch jagah “scraping” lafz istemal hua hai, lekin asal implemented process PDF extraction/parsing hai.

## 2. Technology stack

### Backend

- **Python 3.12**: Main programming language.
- **Django 5.2.17**: Web framework, URL routing, views, forms, authentication, ORM, templates aur admin panel ke liye.
- **SQLite**: Local development ke liye default database (`db.sqlite3`).
- **PostgreSQL**: Production mein `DATABASE_URL` ke zariye supported hai.
- **Gunicorn**: Production WSGI server.

### Frontend

- **Django Templates**: Server-rendered HTML pages.
- **CSS**: Application styling `static/css/styles.css` mein.
- **JavaScript**: Browser-side interactions `static/js/main.js` mein.
- **HTML templates**: `templates/` directory mein stored hain.

## 3. `requirements.txt` mein libraries

| Library | Kis kaam ke liye |
|---|---|
| `Django==5.2.17` | Web application, models, forms, authentication, sessions, admin, templates aur routing |
| `pdfplumber==0.11.10` | PDF pages, text, words aur table column positions read karne ke liye |
| `pypdf==6.15.0` | PDF structure, page count, encryption aur unsafe active content validate karne ke liye |
| `psycopg[binary]==3.2.10` | Production mein PostgreSQL se connection ke liye |
| `dj-database-url==3.0.1` | `DATABASE_URL` ko Django database settings mein convert karne ke liye |
| `argon2-cffi==25.1.0` | Argon2 password hashing support |
| `django-axes==8.0.0` | Repeated login failures ke baad brute-force protection aur login lockout |
| `django-ratelimit==4.1.0` | Upload, report generation, deletion aur settings updates ki rate limiting |
| `redis==6.4.0` | Production mein shared cache aur rate-limit state |
| `whitenoise==6.9.0` | Production mein static files serve aur compress karne ke liye |
| `gunicorn==23.0.0` | Production mein Django application run karne ke liye |

### Python ke built-in modules

Project mein Python ke standard-library modules bhi use hue hain:

- `hashlib`: PDF files ka SHA-256 hash banata hai.
- `re`: Text, dates, numbers aur symbols parse karta hai.
- `decimal`: Price aur percentage calculations accurately karta hai.
- `datetime`: Report dates aur times parse karta hai.
- `json`: Test ya legacy JSON data import karta hai.
- `csv`: Market data exports ke liye support.
- `pathlib` aur `os`: Files, folders aur environment settings handle karte hain.
- `logging`: Processing activity aur errors server logs mein record karta hai.

## 4. Project structure

### Main directories

- `pdf_managements/`: Django project configuration, settings, WSGI/ASGI aur root URLs.
- `scraper/`: PDF models, upload validation, parsing utilities aur migrations.
- `pdfs/`: Views, dashboards, permissions, alerts, reports aur business logic.
- `templates/`: HTML templates.
- `static/`: CSS aur JavaScript files.
- `media/pdfs/`: Local setup mein uploaded PDF files.
- `docs/`: Documentation aur operational/security notes.
- `scripts/`: Helper scripts, jin mein report-generation checks bhi shamil hain.

### Important files

- `scraper/utils.py`: Main PDF extraction, saving aur comparison pipeline.
- `scraper/forms.py`: PDF upload aur security validation.
- `scraper/models.py`: PDF, extracted rows, comparison aur generated report models.
- `pdfs/views.py`: Upload, dashboard, search, analytics, watchlist aur report views.
- `pdfs/models.py`: Client companies, permissions, settings, watchlists aur alerts.
- `pdfs/services.py`: Market alerts aur email notifications ki logic.
- `pdf_managements/settings.py`: Installed apps, database, media, cache aur security settings.

## 5. PDF se database tak complete flow

### Step 1: PDF upload

User PDF Management page se file upload karta hai. User ke paas yeh permissions honi chahiye:

- `pdf_management` module ki view permission.
- `pdf_upload` ki create permission.
- `pdf_processing` ki create permission.

### Step 2: PDF validation

`PDFDocumentForm.clean_file()` yeh checks karta hai:

- File empty na ho.
- File size configured limit ke andar ho.
- Filename `.pdf` par end hota ho.
- File header real PDF header (`%PDF-`) ho.
- PDF encrypted ya password protected na ho.
- PDF mein kam az kam aik page ho.
- Page count configured maximum se zyada na ho.
- PDF mein JavaScript, launch actions, embedded files, forms ya doosra active content na ho.

Is validation ke liye `pypdf` use hota hai.

### Step 3: Duplicate PDF detection

`get_file_hash()` uploaded file ka SHA-256 hash banata hai aur usay `PDFDocument.file_hash` mein save karta hai.

- Agar same PDF pehle upload ho chuki ho to new upload reject ho jati hai.
- Non-empty hashes par database unique constraint bhi maujood hai.
- Concurrent duplicate uploads se bachne ke liye `IntegrityError` handling bhi hai.

### Step 4: Report date aur time nikalna

`extract_report_datetime()` PDF se text extract karta hai aur regular expressions se:

- Report date.
- Report time.

read karta hai. Supported formats mein `15-Aug-2026`, `15/08/2026` aur `2026-08-15` shamil hain.

### Step 5: Market rows extract karna

`extract_company_information()` sab se pehle column-aware parser `_parse_pdf_table()` use karta hai:

- `pdfplumber` PDF words aur unki x/y positions read karta hai.
- Symbol, company name, sector, price, change value, change percentage aur volume alag columns se read hote hain.
- Wrapped company aur sector names ko column positions ki madad se alag kiya jata hai.
- Sector names ko known PSX sectors ke mutabiq normalize kiya jata hai.
- Watermark aur OCR noise clean kiya jata hai.
- Headings aur incomplete rows ignore ki jati hain.

Agar PDF ka column structure read na ho sake to text-only fallback use hota hai:

1. `extract_pdf_text()` har page se text extract karta hai.
2. `parse_pdf_text()` lines clean karke fields separate karta hai.
3. Prices aur percentages `Decimal` mein aur volume integer mein convert hota hai.

### Step 6: Extracted data save karna

`save_extracted_data()`:

- Usi PDF ke purane extracted rows delete karta hai.
- Symbols ko trim karke uppercase karta hai.
- Aik PDF ke andar har symbol ki sirf aik row rakhta hai.
- `ExtractedCompanyRecord` rows create karta hai.

Har extracted market row mein yeh data save hota hai:

- Company name.
- PSX symbol.
- Sector.
- Price.
- Absolute change value.
- Change percentage.
- Trading volume.

### Step 7: Reports ka comparison

`compare_with_previous_pdf()` current processed PDF ko previous processed report ke sath compare karta hai:

- `EXISTING`: Symbol dono reports mein mojood ho.
- `NEW`: Symbol current report mein ho lekin previous report mein na ho.
- `REMOVED`: Symbol previous report mein tha lekin current report mein na ho.

Previous aur current prices bhi comparison ke liye save ki jati hain.

### Step 8: Atomic processing

PDF metadata, extracted rows, comparison results aur `is_processed=True` state ko `transaction.atomic()` ke andar save kiya jata hai.

Is se yeh ensure hota hai ke agar extraction ya comparison beech mein fail ho jaye to PDF ko ghalat taur par successfully processed mark na kiya jaye.

### Step 9: Market alerts

Processing ke baad `pdfs.services.dispatch_market_alerts()`:

- Configured price-change thresholds check karta hai.
- Watchlist symbols ki movement check karta hai.
- Volume movement thresholds check karta hai.
- `AlertHistory` record create karta hai.
- Notifications enabled hon aur email address mojood ho to email bhejta hai.
- Email failure ko record karta hai lekin successful PDF processing rollback nahi karta.

## 6. Database models

### `scraper` app ke models

#### `PDFDocument`

Uploaded PDF, upload time, report date/time, processing status, processing error, processed time aur file hash store karta hai.

#### `ExtractedCompanyRecord`

PDF se extract hui aik company/stock row store karta hai. `pdf_document + symbol` ke liye uniqueness constraint mojood hai.

#### `ComparisonResult`

Reports ke darmiyan `NEW`, `REMOVED` ya `EXISTING` status aur price comparison store karta hai.

#### `GeneratedReport`

Daily, weekly, monthly ya quarterly generated market report ki file, date range aur creator store karta hai.

### `pdfs` app ke models

- `ClientCompany`: Client account aur linked user.
- `ModulePermission`: Client-specific view/create/edit/delete/export permissions.
- `CompanySettings`: Timezone, default market, email notifications aur watchlist settings.
- `AlertSetting`: Price, watchlist aur volume alert thresholds.
- `WatchlistEntry`: Client ke select kiye hue PSX symbols.
- `AlertHistory`: Alert message, triggered value, threshold aur email status.
- `ScrapedRecord`: JSON-folder imports ke liye legacy/test model; PDF pipeline ka primary source nahi hai.

## 7. Application ke modules aur features

### Dashboard

- Total stocks.
- Gainers aur losers.
- Top volume leaders.
- Advancers, decliners aur unchanged market breadth.
- Sector performance.
- Latest alerts.
- Selected date ka market snapshot.

### PDF Management

- PDF upload.
- Processing status.
- Extracted data details.
- Duplicate detection.
- PDF delete aur dobara upload.

### Daily Market Explorer

- Latest ya selected date ki companies.
- Top 50 companies.
- New, removed aur existing statuses.
- Pagination aur historical data.

### Company Analysis

Saved extracted rows se latest company record aur historical PDF data show karta hai. Is screen ke liye duplicate company-data table create nahi ki jati.

### Market Comparison

Current aur previous market reports ke symbols aur prices compare karta hai.

### Market Analytics

Date, date range, symbol, sector, price, change, volume, trend aur market-status filters support karta hai.

### Price History

Multiple report dates mein kisi symbol ki price, percentage change, volume aur trend show karta hai.

### Search aur Screener

Company/symbol search aur numeric filters provide karta hai:

- Minimum/maximum price.
- Minimum/maximum change.
- Minimum volume.
- Sector.

### Watchlist aur alerts

Clients symbols ko watchlist mein add kar sakte hain. Configured threshold cross hone par alert history record create hota hai aur configuration ke mutabiq email bheji jati hai.

### Generated reports

Processed database data se daily, weekly, monthly aur quarterly PDF reports generate hoti hain. Normal clients sirf apni generated reports dekh aur download kar sakte hain.

## 8. Security aur reliability

- Django authentication aur login/logout.
- Argon2 password hashing.
- Django Axes login lockout.
- Module aur action-level permissions.
- CSRF protection.
- Secure session aur cookie settings.
- Security headers middleware.
- Upload, report, delete aur settings actions par rate limits.
- Unsafe PDF active-content rejection.
- PDF size aur page-count limits.
- Production ke liye PostgreSQL support.
- Redis shared-cache support.
- Liveness aur readiness health endpoints.
- Processing errors ke liye logging.
- Database transactions aur row locking.
- Generated reports ki ownership isolation.

## 9. Local aur production setup

### Local development

1. Virtual environment create karein.
2. Dependencies install karein:

   ```bash
   pip install -r requirements.txt
   ```

3. Migrations run karein:

   ```bash
   python manage.py migrate
   ```

4. Development server start karein:

   ```bash
   python manage.py runserver
   ```

Local setup mein default taur par SQLite, local media storage aur locmem cache use hota hai.

### Production

Production mein aam tor par yeh settings required hoti hain:

- `DJANGO_DEBUG=false`
- `DJANGO_SECRET_KEY`
- `DJANGO_ALLOWED_HOSTS`
- `DATABASE_URL` jo PostgreSQL ko point kare
- Optional `REDIS_URL`
- Munasib media storage ya persistent media volume

`Dockerfile` Python 3.12 image use karta hai, dependencies install karta hai, static files collect karta hai aur Gunicorn start karta hai. `Procfile` mein bhi Gunicorn web command mojood hai.

## 10. Important data fields ka matlab

| Field | Matlab |
|---|---|
| `symbol` | Short PSX trading symbol |
| `company_name` | Company ka naam |
| `sector` | PSX sector |
| `price` | Report mein stock ki price |
| `change_value` | Price mein absolute change |
| `change_percent` | Price mein percentage change |
| `volume` | Trade hone wale shares ki tadaad |
| `report_date` | PDF report ki market date |
| `is_processed` | Kya PDF extraction successfully complete hui ya nahi |

## 11. Testing coverage

Project ke tests mein yeh cheezen cover hoti hain:

- Folder se JSON records import karna.
- Labelled report date ko prefer karna.
- PDF text parsing.
- Company names aur sectors ko alag rakhna.
- PDF delete karne ke baad usay dobara upload karna.
- Search aur screener filtering.
- Date selection aur latest processed PDF selection.
- Unprocessed PDF ko latest market-data source banne se rokna.
- Market comparison.
- Generated reports.
- Production readiness.
- Security features.

## 12. End-to-end summary

```text
PSX PDF upload
    -> pypdf validation
    -> SHA-256 duplicate check
    -> pdfplumber text/word/table extraction
    -> date/time aur market-row parsing
    -> duplicate-symbol cleanup
    -> database transaction
    -> ExtractedCompanyRecord save
    -> previous-PDF comparison
    -> alerts/email
    -> dashboard/search/analytics/reports
```

## 13. Conclusion

Yeh project aik PDF-based PSX market-intelligence system hai. Is ka main kaam raw PSX PDF reports ko structured market data mein convert karna, data save karna, previous reports ke sath comparison karna aur users ko analysis aur reporting tools provide karna hai.
