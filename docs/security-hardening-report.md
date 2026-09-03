# Security hardening report

Date: 12 August 2026

Scope: Django 5.2 backend, server-rendered templates, vanilla JavaScript client,
PDF upload/processing, authentication and deployment configuration.

## Remediated findings

| ID | Severity | Finding | Resolution |
|---|---:|---|---|
| SEC-001 | Critical | Production could use SQLite and local defaults | Production now requires an explicit secret, host list and PostgreSQL URL; wildcard hosts are rejected. |
| SEC-002 | High | Login had no automated brute-force lockout | Django Axes now records shared database-backed attempts, locks username/IP after five failures and resets after success/cooldown. |
| SEC-003 | High | A `%PDF-` prefix was treated as sufficient validation | Uploads are size/page bounded, parsed strictly and reject malformed, encrypted, JavaScript, launch actions, XFA/RichMedia and embedded files. |
| SEC-004 | High | No browser content security policy | Main application scripts are restricted to self; objects and framing are denied; permissions, referrer and cross-origin headers are hardened. Inline event handlers were removed. |
| SEC-005 | High | Production sessions/proxy/HSTS behavior was too implicit | Secure/HttpOnly/SameSite cookies, eight-hour browser sessions, conditional trusted-proxy handling and staged HSTS are explicit. |
| SEC-006 | Medium | Password hashing used only framework defaults | New passwords use Argon2 and the password form enforces at least 12 characters. |
| SEC-007 | Medium | Expensive mutation endpoints had no request throttling | Upload, report generation and deletion are rate-limited; Redis supplies shared cache state in production. |
| SEC-008 | Medium | No liveness/readiness contract | Minimal liveness and database/cache readiness endpoints return no internal details. |
| SEC-009 | Medium | No repeatable production gate/runtime | A fail-closed verification command, pinned dependencies, non-root Docker image, Gunicorn command and environment template were added. |
| SEC-010 | Medium | Internal processing errors were returned to users | UI responses are generic while detailed exceptions stay in administrator logs/state. |
| SEC-011 | Critical | Dependency audit found known vulnerabilities in Django, pypdf and pdfminer | Upgraded to Django 5.2.17, pypdf 6.15.0 and pdfplumber 0.11.10/pdfminer 20260107; `pip-audit` reports no known vulnerabilities. |
| SEC-012 | High | Failed/unprocessed PDFs could be selected as the latest market session | All report selectors, prior-session lookups and date lists now require `is_processed=True`; invalid dates never silently fall back. |
| SEC-013 | High | PDF metadata could be committed before extracted rows/comparisons completed | Processing now locks the document and commits rows, comparisons and processed state in one database transaction. |
| SEC-014 | High | Duplicate hashes and per-PDF symbols were protected only in application code | Database uniqueness constraints now protect PDF hashes, extracted symbols and comparison symbols; the migration safely deduplicates legacy rows first. |
| SEC-015 | Medium | Profile, permission and alert updates could partially save when a later value was invalid | Inputs are form/password-policy validated and multi-record writes are atomic; alert thresholds must be finite, non-negative and storage-safe. |
| SEC-016 | Medium | Stored processing/SMTP errors could disclose internal infrastructure details | Production stores generic processing errors and alert delivery records retain only the exception class; full diagnostics stay in server logs. |
| SEC-017 | Medium | Settings, client management and watchlist mutations had no throttling | Authenticated per-user POST limits now cover these mutation surfaces. |
| SEC-018 | Low | Hashing a stored PDF could leave a file handle open on Windows | The hash helper now closes only storage handles that it opened while preserving request-owned upload streams. |

## Residual infrastructure controls

These controls cannot be completed inside the repository and must be enforced by
the deployment owner:

1. Managed TLS certificates, WAF/edge request limits and private networking.
2. PostgreSQL encryption, least-privilege credentials, backups and tested restore.
3. Redis authentication/private access and high availability.
4. Encrypted persistent media or private object storage plus malware scanning.
5. Central log/metric/error monitoring and incident alerting.
6. Administrator MFA/SSO and restricted access to the Django admin route.
7. Image/dependency scanning in CI and routine patch releases.

The CSP allows inline styles because the existing server-rendered UI relies on
style attributes. Django admin also requires inline script compatibility and
therefore receives a less strict script policy. Restrict `/admin/` at the edge
and plan nonce-based templates if this residual surface must be removed.
