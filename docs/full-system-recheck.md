# Full system recheck

Date: 12 August 2026

## Scope

The audit covered every project-owned Python module, model, form, middleware,
management command, URL, migration, HTML template, JavaScript/CSS asset,
dependency manifest, Docker/runtime file and production document. Generated
virtual-environment and collected-static vendor files were excluded from source
review.

## Correctness and integrity changes

- Market pages and previous-session comparisons use only successfully processed PDFs.
- Invalid date parameters produce an explicit empty/error state rather than latest-data fallback.
- PDF extraction, comparison and processed state commit atomically under a row lock.
- Database constraints prevent duplicate file hashes, per-PDF symbols and per-comparison symbols.
- Migration `scraper.0009` removes legacy duplicate copies before enabling constraints.
- Profile, company, permission and alert writes are validated and transactional.
- Admin password resets use the configured Django validators and 12-character policy.
- Settings, company-management and watchlist POST operations are rate limited.
- Production processing and mail errors are sanitized in persisted/UI-visible state.
- Stored PDF hashing closes internally opened handles, including on Windows.

## Validation results

| Gate | Result |
|---|---|
| Django system check | Pass |
| Pending migration check | Pass; no changes detected |
| Database migration | Pass through `scraper.0009` |
| Automated tests | Pass; 45/45 |
| Template compilation | Pass; 24/24 |
| POST CSRF scan | Pass; no missing token |
| Static collection | Pass; 129 files |
| Ruff production scan | Pass |
| Bandit production scan | Pass; no findings |
| Python dependency audit | Pass; no known vulnerabilities |
| Production configuration verifier | Pass with synthetic production environment |
| Django deployment check | Pass with only the intentionally staged HSTS subdomain/preload warnings |
| Browser desktop routes | Pass; all tested pages rendered without body overflow |
| Browser client authorization | Pass; revoked module returned branded HTTP 403 |
| Browser responsive check | Pass at 390×844 |
| Browser console | Pass; no warnings/errors |

Application-code coverage is 73%. High-value layers are covered more strongly
(models 92-93%, middleware 100%); the PDF parser remains the main lower-coverage
area at 50% because its alternate OCR/layout branches require a larger corpus of
real report variants.

## Deployment boundary

Repository-level production gates are complete. A Docker image build was not
executed on this workstation because Docker is not installed. Before public
release, the deployment owner must build and scan the image, provide managed
PostgreSQL/Redis/SMTP/TLS and encrypted private media storage, run migration and
verification commands with the real environment, and complete backup/restore and
rollback drills described in `docs/production-runbook.md`.
