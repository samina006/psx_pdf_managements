# PSX Market Intelligence - Requirements Compliance

This checklist maps the implementation prompt to the active Django application.

## Page and access audit

| Page | URL | Backend source | Permission | Status |
| --- | --- | --- | --- | --- |
| Dashboard | `/` | Processed PDFs, extracted rows, comparisons | `dashboard:view` | Dynamic and verified |
| PDF Management | `/pages/pdf-management/` | PDF processing pipeline | `pdf_management:view/create/delete` | Verified, duplicate and invalid files handled |
| Market Explorer | `/pages/daily-market-explorer/` | Extracted rows and comparison results | `daily_market_explorer:view` | All filters and date history verified |
| Company Analysis | `/pages/company-analysis/` | Date-scoped extracted history | `company_analysis:view/export` | Search, history, CSV and watchlist link verified |
| Market Comparison | `/pages/market-comparison/` | Current/previous market sessions | `market_comparison:view` | Dynamic and verified |
| Market Analytics | `/pages/market-analytics/` | Combined database filters | `market_analytics:view` | Exact date, range, symbols, sectors, status, trend, price, change and volume verified |
| Reports | `/pages/reports/` | Generated database-backed PDF reports | `reports:view/create/export` | Generation, download and ownership isolation verified |
| Watchlist | `/pages/watchlist/` | Client-owned watchlist rows | `watchlist:view`, `watchlist_management:create/delete` | Isolation and duplicate prevention verified |
| Search & Screener | `/pages/search-screener/` | Latest/date-selected extracted records | `search_screener:view` | Partial/case-insensitive and numeric filters verified |
| Settings | `/pages/settings/` | Client, permission, alert and preference models | `settings_profile:view` | Admin/client behavior verified |
| Client Management | `/pages/settings/companies/<id>/` | Client-owned settings and permissions | Admin only | Backend admin guard verified |

## Core workflow

- Uploaded files are size, extension and PDF-header validated.
- Duplicate content is rejected using SHA-256 file hashes.
- Empty, corrupt or unparseable reports preserve a user-facing processing error.
- Extracted rows are stored in `ExtractedCompanyRecord`.
- Comparisons use the latest processed PDF from an earlier market date, not upload order alone.
- First reports safely skip comparison.
- New, removed and existing symbols are persisted in `ComparisonResult`.
- Alert delivery runs after processing and cannot abort the PDF workflow.

## Identity, authorization and isolation

- Django authentication supports admin and client-company accounts.
- Inactive users cannot authenticate or retain protected access.
- Module and action permissions are enforced by backend decorators/checks.
- Sidebar visibility uses the same permission source as backend authorization.
- Client profile, settings, alerts, alert history, reports and watchlists are scoped from the authenticated user.
- Admin company-management endpoints require staff/superuser access.

## Dynamic market features

- Dashboard cards, rankings, breadth, sector performance and insights use saved records.
- Date selection handles invalid and missing sessions without silently substituting another date.
- Date Wise History uses the latest processed report for each market date.
- Company history removes duplicate same-date sessions and uses the correct prior market date.
- Analytics filters combine with AND semantics and preserve state through pagination.
- Sector heatmap colors and intensity are calculated from actual average changes.
- Reports and exports are generated from database data and protected by action permissions.
- Legacy duplicate templates now inherit the active database-backed pages, so they cannot expose sample market values.

## Validation evidence

- Django system check: passed.
- Migration drift check: passed, no model changes pending.
- Python dependency check: passed.
- JavaScript syntax check: passed.
- Automated suite: 45 tests passed, including processing rollback and processed-only selection regressions.
- Application-code coverage: 73% overall; core views 73%, models 92-93%, middleware 100% and parser utilities 50%.
- Real-browser regression: admin and client login, all major application routes, company permissions, search, theme, invalid dates and mobile navigation passed.
- Desktop pages had no horizontal body overflow and the mobile 390×844 layout opened the sidebar correctly.
- Browser console review found no warnings or errors.
- Security/static gates: Ruff passed, Bandit reported no production findings and `pip-audit` reported no known dependency vulnerabilities.

Production email delivery requires valid SMTP environment variables. Automated tests verify both successful delivery and graceful SMTP failure handling without interrupting market processing.
