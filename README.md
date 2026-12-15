# PSX PDF Managements

A Django application for reviewing, processing and comparing PSX market data
from PDF reports and verified PSX market-summary archives. It includes
authentication, module permissions, PDF extraction, PSX import validation,
market dashboards, company analysis, watchlists and reporting.

## Requirements

- Python 3.10-3.14 (Django 5.2; Python 3.14.2 was used for validation)
- `pip` and `venv`
- SQLite for local development
- Optional PostgreSQL for production or shared environments
- Optional Redis for a shared cache
- Internet access for live PSX downloads

The Docker image uses Python 3.12. PostgreSQL and Redis are external services
and cannot be installed by `pip`.

## Windows setup

```powershell
py -3.12 -m venv .venv
Set-ExecutionPolicy -Scope Process Bypass
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

For Command Prompt:

```bat
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## macOS/Linux setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Environment configuration

Local development uses SQLite, console email and debug mode by default. To
override defaults, copy `.env.example` to `.env` and edit only local values.
Do not commit `.env`.

```bash
cp .env.example .env
```

On Windows:

```powershell
Copy-Item .env.example .env
```

Important variables:

- `DJANGO_DEBUG`: `true` for development; `false` for production.
- `DJANGO_SECRET_KEY`: required for production and must be a strong random value.
- `DJANGO_ALLOWED_HOSTS`: comma-separated production hostnames.
- `DJANGO_CSRF_TRUSTED_ORIGINS`: comma-separated HTTPS origins.
- `DATABASE_URL`: PostgreSQL URL for production; leave blank for SQLite.
- `REDIS_URL`: optional Redis cache URL.
- `DJANGO_MEDIA_ROOT`: absolute path for private uploads.
- `DJANGO_EMAIL_*`: SMTP settings for production email.

Generate a local secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Never reuse a public example value or commit a populated `.env`.

## Database and application setup

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000/`. The project uses SQLite at `db.sqlite3` when
`DATABASE_URL` is blank. No application-specific seed command is required for
basic development. Existing application data is not automatically copied by
the repository.

For PostgreSQL, set `DATABASE_URL` and run migrations. Production additionally
requires explicit hosts and a secret key; see `.env.production.example` and
`docs/production-runbook.md`.

## PDF workflow

1. Sign in and open PDF Management.
2. Upload a PDF.
3. Validate/process it through the application UI.
4. Review extracted records and market dates.

PDF extraction uses `pdfplumber` and `pypdf`. Uploaded files are stored under
`media/` and are intentionally ignored by Git.

## PSX scraper/import workflow

The live downloader is network-dependent. Always start with a dry run:

```bash
python manage.py import_psx_market_summary --date YYYY-MM-DD --dry-run
```

For an exact local archive:

```bash
python manage.py import_psx_market_summary --date YYYY-MM-DD --fixture path/to/archive.Z --dry-run
```

After reviewing the result and applying required migrations, commit explicitly:

```bash
python manage.py import_psx_market_summary --date YYYY-MM-DD --commit
```

Partial publication requires the separate `--publish-partial` flag. Do not use
the importer to bypass validation or to fabricate unavailable numeric fields.

## Tests and checks

Run Django checks:

```bash
python manage.py check
python manage.py check --deploy
```

Run the full test suite:

```bash
python manage.py test
```

Run focused tests:

```bash
python manage.py test pdfs.test_dashboard_integration
python manage.py test pdfs.test_market_explorer_integration
python manage.py test pdfs.test_search_screener_integration
```

The repository also contains standalone scraper diagnostics under `scripts/`.
Run them only with reviewed fixtures or explicit network consent.

## Docker

```bash
docker build -t psx-pdf-managements .
docker run --rm -p 8000:8000 psx-pdf-managements
```

Production containers require a real secret, allowed hosts and a PostgreSQL
`DATABASE_URL`. The Docker image does not create or seed application data.

## Known limitations

- SQLite is for local development only; production requires PostgreSQL.
- Live PSX downloads require network access and can fail because of upstream
  availability or archive validation.
- PDF extraction depends on the PDF's structure and may require manual review.
- `DJANGO_SERVE_MEDIA=true` is for development only.
- The project does not perform scheduled imports or AI forecasts.
- Existing local `db.sqlite3`, `media/` and `backups/` are not part of the
  repository and must not be copied to a public repository.
