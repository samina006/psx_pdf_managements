from django.conf import settings
from django.contrib.sessions.middleware import SessionMiddleware
from django.utils.cache import patch_vary_headers
from django.http import HttpResponse, HttpResponseBadRequest
from django.utils.deprecation import MiddlewareMixin

from .psx_import_forms import MAX_FORM_BYTES


class PSXImportRequestLimitsMiddleware(MiddlewareMixin):
    """Reject large/import-file bodies before CSRF attempts to parse POST data."""

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if request.method != 'POST' or not match or match.url_name != 'psx-market-import':
            return None
        try:
            length = int(request.META.get('CONTENT_LENGTH') or 0)
        except ValueError:
            return HttpResponseBadRequest('Invalid request size.')
        if length < 0 or length > MAX_FORM_BYTES:
            return HttpResponse('Import form too large.', status=413)
        if request.content_type != 'application/x-www-form-urlencoded':
            return HttpResponseBadRequest('Use the import form; file uploads are not accepted here.')
        return None


class PreviewSafeSessionMiddleware(SessionMiddleware):
    """Keep authenticated PSX management reads read-only, without changing login behavior.

    The application refreshes sessions on every normal request. An unchanged,
    nonempty session needs no refresh for explicitly read-only management views.
    Actual authentication/session changes still use Django's normal save path.
    """

    def process_response(self, request, response):
        session = getattr(request, 'session', None)
        if (getattr(request, '_psx_read_only', False) and session is not None
                and not session.modified and not session.is_empty()):
            if session.accessed:
                patch_vary_headers(response, ('Cookie',))
            return response
        return super().process_response(request, response)


class SecurityHeadersMiddleware:
    """Set browser hardening headers without relying on a specific edge proxy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        scripts = "'self' 'unsafe-inline'" if request.path.startswith("/admin/") else "'self'"
        directives = [
            "default-src 'self'",
            f"script-src {scripts}",
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data:",
            "font-src 'self'",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
        if not settings.DEBUG:
            directives.append("upgrade-insecure-requests")
        response.setdefault("Content-Security-Policy", "; ".join(directives))
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        response.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        if request.path.startswith("/accounts/") or getattr(request.user, "is_authenticated", False):
            response.setdefault("Cache-Control", "no-store, private")
        return response
