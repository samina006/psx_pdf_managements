# PSX Market production runbook

## Deployment contract

The application intentionally refuses to boot in production unless a secret key,
explicit hosts, and a `DATABASE_URL` are supplied. A production release requires:

- managed PostgreSQL with TLS, automated backups and point-in-time recovery;
- Redis reachable only from the private application network;
- TLS termination at a trusted reverse proxy/load balancer;
- an absolute `DJANGO_MEDIA_ROOT` mounted on an encrypted persistent volume;
- SMTP credentials stored in the platform secret manager;
- centralized log collection and external uptime/error alerting.

Copy `.env.production.example` into the deployment platform's secret/config store.
Do not commit a populated `.env` file. Keep `DJANGO_TRUST_PROXY_HEADERS=false`
unless the proxy removes incoming forwarding headers and creates its own.

## Release procedure

1. Back up PostgreSQL and the media volume. Test restore procedures regularly.
2. Build the immutable image from `Dockerfile` and scan it for vulnerabilities.
3. Run `python manage.py check --deploy` and `python manage.py verify_production`
   with the real production environment.
4. Run `python manage.py migrate --noinput` as a one-off release job.
5. Deploy the image, then probe `/health/live/` and `/health/ready/`.
6. Smoke-test login, dashboard, PDF validation/processing, report generation,
   report download, company isolation and logout.
7. Watch HTTP 5xx, readiness failures, login lockouts, latency, database saturation,
   Redis availability, disk usage and email failures during rollout.

The container runs as an unprivileged user under Gunicorn. Do not use Django's
`runserver` outside local development. Do not expose PostgreSQL, Redis, Gunicorn,
or the media volume directly to the public internet.

## TLS and HSTS

Start with `DJANGO_HSTS_SECONDS=300`. After HTTPS works on every route and every
subdomain, increase it in stages. Enable subdomains and preload only when all
subdomains are permanently HTTPS; those settings are deliberately not safe to
enable blindly.

## Media and scaling

Uploaded reports are untrusted data. The application validates file structure,
page count and active content before saving, but the edge must still serve media
as attachment with `nosniff` and without executing content. `DJANGO_SERVE_MEDIA`
must remain false in production.

The supplied filesystem storage supports one application instance attached to
one persistent volume. Before horizontal scaling, replace it with private object
storage and short-lived authorized downloads. Never place uploads under the
static directory.

## Operations and recovery

- Apply Django and dependency security updates through a tested image rebuild.
- Rotate `DJANGO_SECRET_KEY` with `DJANGO_SECRET_KEY_FALLBACKS`, then remove the
  old key after active sessions have expired.
- Rotate database, Redis and SMTP credentials independently.
- Review Axes lockout records and security logs; do not log passwords, cookies,
  authorization headers or uploaded document contents.
- Practice restore into an isolated environment and compare record/file counts.
- If an upload is suspected malicious, quarantine the media object, revoke its
  access and preserve only the minimum forensic metadata required.

## Local development

Local development keeps SQLite, console email and `runserver` available because
`DJANGO_DEBUG` defaults to true. These development defaults are blocked by
`verify_production` and are not a production configuration.
