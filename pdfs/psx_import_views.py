"""User interface for the existing importer, with no alternative parsing path."""
import logging
import secrets
from types import SimpleNamespace
from urllib.parse import urlencode

from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.db.models import Count, Q
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit

from scraper.models import MarketRecord, MarketSnapshot
from scraper.psx_import import PUBLICATION_POLICY, import_psx_market_summary
from .authz import module_permission_required
from .psx_import_forms import PSXImportConfirmationForm, PSXImportDateForm
from .market_data_navigation import combined_history_return_url, combined_history_query
from .pagination import paginate

logger = logging.getLogger(__name__)
PREVIEW_TTL = 600
RECORD_SEARCH_LENGTH = 100
SUGGESTION_LIMIT = 8
# Observed 08xx codes checked against PSX's same-date references; sector names
# are not inferred from these IDs.
REGULAR_EQUITY_CLASSIFICATION_CODES = frozenset({
    '0801', '0802', '0803', '0804', '0805', '0806', '0807', '0808', '0809',
    '0810', '0811', '0812', '0813', '0815', '0816', '0818', '0819', '0820',
    '0821', '0822', '0823', '0824', '0825', '0826', '0827', '0828', '0829',
    '0830', '0831', '0832', '0833', '0834', '0835', '0836', '0837', '0838',
    '0839',
})
KNOWN_NON_EQUITY_CLASSIFICATIONS = {
    '36': 'Fixed income / debt',
    '40': 'Futures contract',
    '41': 'Index futures contract',
}


def can_commit_import(user):
    # Module access is checked separately. PDF upload grants alone cannot import PSX.
    return user.is_active and (user.is_staff or user.is_superuser or
        user.has_perms(('scraper.add_marketsnapshot', 'scraper.add_marketrecord')))


def _signer(user):
    return signing.TimestampSigner(salt=f'psx-import-v1:{user.pk}:{user.get_session_auth_hash()}')


def _key(user, nonce):
    return f'psx-import:{user.pk}:{nonce}'


def _public_result(result):
    data = result.summary()
    # Exceptions may contain infrastructure details; only controlled codes and
    # assessment warnings from successful validation are rendered to browsers.
    if not result.success:
        data['limitations'] = ['Import blocked. Review the reason codes; download/source failures require a new preview. '
                               'Existing verified data is never automatically replaced.']
    return data


def _coverage_count(snapshot, name, fallback=0):
    """Read persisted coverage only; snapshots retain the source of each count."""
    value = (snapshot.coverage or {}).get(name, fallback)
    return len(value) if isinstance(value, (list, tuple, dict)) else value


def _history_queryset():
    return (MarketSnapshot.objects.filter(source=MarketSnapshot.Source.PSX,
                publication_status__in=('FULLY_VERIFIED', 'PARTIALLY_VERIFIED'))
            .defer('source_archive')
            .annotate(
                verified_record_count=Count('records', filter=Q(
                    records__eligibility_status='VERIFIED', records__is_validated=True)),
                held_record_count=Count('records', filter=Q(records__eligibility_status='PENDING')))
            .order_by('-imported_at', '-pk'))


def _history_page(request):
    pagination = paginate(
        request,
        _history_queryset(),
        page_param='history_page',
        page_size_param='history_page_size',
    )
    page = pagination['page_obj']
    for snapshot in page.object_list:
        snapshot.quarantined_record_count = _coverage_count(snapshot, 'quarantined_rows')
    return pagination


def _record_classification(record):
    """Read the exact source classification field; unknown codes need review."""
    payload = record.source_payload if isinstance(record.source_payload, dict) else {}
    parsed = payload.get('parsed_record')
    parsed = parsed if isinstance(parsed, dict) else {}
    raw_fields = parsed.get('raw_fields')
    code = raw_fields[2] if isinstance(raw_fields, (list, tuple)) and len(raw_fields) > 2 else None
    if not isinstance(code, str):
        code = ''
    if code in REGULAR_EQUITY_CLASSIFICATION_CODES:
        return code, 'Regular equity', True
    known_type = KNOWN_NON_EQUITY_CLASSIFICATIONS.get(code)
    if known_type:
        return code, known_type, False
    return code, 'Unknown classification — review', False


def _record_for_display(record, classification):
    """Prevent a raw/pending numeric value ever reaching the read-only table."""
    verified = set(record.verified_fields or ())
    eligible = record.is_validated and record.eligibility_status == 'VERIFIED'
    numeric = ('open_price', 'high_price', 'low_price', 'close_price', 'volume')
    values = {name: getattr(record, name) if eligible and name in verified else None for name in numeric}
    return SimpleNamespace(symbol=record.symbol, company_name=record.company_name,
                           verification_status=record.eligibility_status,
                           verified=eligible, units=record.units or {},
                           classification_code=classification[0],
                           classification_label=classification[1],
                           regular_equity=classification[2], **values)


@never_cache
@module_permission_required('pdf_management')
@require_http_methods(['GET'])
def psx_scraped_data(request, snapshot_id):
    """Read-only persisted PSX snapshot/audit view; no importer work occurs here."""
    request._psx_read_only = True
    snapshot = get_object_or_404(MarketSnapshot.objects.defer('source_archive'), pk=snapshot_id,
                                 source=MarketSnapshot.Source.PSX,
                                 publication_status__in=('FULLY_VERIFIED', 'PARTIALLY_VERIFIED'))
    raw_search = request.GET.get('q') or ''
    search = ''.join(character for character in raw_search if character.isprintable()).strip()
    search = search[:RECORD_SEARCH_LENGTH]
    records = MarketRecord.objects.filter(snapshot=snapshot).order_by('symbol')
    instrument_filter = request.GET.get('instrument_filter', 'regular')
    if instrument_filter not in ('regular', 'all'):
        instrument_filter = 'regular'
    if instrument_filter == 'regular':
        records = records.filter(
            source_payload__parsed_record__raw_fields__2__in=REGULAR_EQUITY_CLASSIFICATION_CODES)
    if search:
        records = records.filter(
            Q(symbol__icontains=search)
            | Q(company_name__icontains=search)
            | Q(sector__icontains=search)
            | Q(source_payload__parsed_record__raw_fields__2__icontains=search)
        )
    live_search = request.GET.get('live') == '1'
    pagination = paginate(
        request,
        records,
        page_number='1' if live_search else None,
        extra_query_params={'instrument_filter': instrument_filter},
    )
    page_obj = pagination['page_obj']
    details = _history_queryset().filter(pk=snapshot.pk).first()
    # The source row must exist because detail uses the same primary key.
    details.quarantined_record_count = _coverage_count(details, 'quarantined_rows')
    combined_return_url = combined_history_return_url(request)
    detail_extra_query = combined_history_query(request)
    context = {
        'snapshot': details,
        'record_rows': [_record_for_display(record, _record_classification(record))
                        for record in page_obj.object_list],
        'page_obj': page_obj,
        'search_query': search,
        'instrument_filter': instrument_filter,
        'back_url': combined_return_url or reverse('psx-market-import'),
        'back_label': 'Back to Market Data Scraper' if combined_return_url else 'Back to scraper',
        'detail_extra_query': detail_extra_query,
        **pagination,
    }
    if live_search:
        suggestions = []
        if search:
            suggestion_records = records.only(
                'symbol', 'company_name', 'sector', 'source_payload',
            )[:SUGGESTION_LIMIT]
            for record in suggestion_records:
                classification = _record_classification(record)
                suggestions.append({
                    'symbol': record.symbol,
                    'company_name': record.company_name,
                    'sector': record.sector,
                    'classification_code': classification[0],
                    'classification_label': classification[1],
                })
        results_html = render_to_string(
            'includes/psx-scraped-data-results.html',
            context,
            request=request,
        )
        return JsonResponse({
            'count': pagination['paginator'].count,
            'page': page_obj.number,
            'num_pages': pagination['paginator'].num_pages,
            'html': results_html,
            'suggestions': suggestions,
        })
    return render(request, 'pages/psx-scraped-data.html', context)


@never_cache
@module_permission_required('pdf_management')
@ratelimit(key='user', rate='20/h', method='POST', block=True)
@require_http_methods(['GET', 'POST'])
def psx_market_import(request):
    if request.method == 'GET':
        request._psx_read_only = True
    pagination = _history_page(request)
    context = dict(form=PSXImportDateForm(), can_commit=can_commit_import(request.user),
                   history_page=pagination['page_obj'],
                   history_paginator=pagination['paginator'], **pagination)
    status = 200
    if request.method == 'GET' and request.GET.get('result'):
        try:
            nonce = _signer(request.user).unsign(request.GET['result'], max_age=PREVIEW_TTL)
            context['result'] = cache.get(_key(request.user, nonce) + ':result')
            if not context['result']:
                context['error'] = 'Result expired. Check published market dates before starting another preview.'
        except signing.BadSignature:
            context['error'] = 'Invalid or expired import reference.'
    elif request.method == 'POST':
        # Request-size/content-type limits run before CSRF body parsing.
        action = request.POST.get('action')
        if action not in ('preview', 'confirm'):
            return HttpResponseBadRequest('Choose Preview Import or Confirm Import.')
        if action == 'preview':
            request._psx_read_only = True
        if action == 'confirm' and not context['can_commit']:
            raise PermissionDenied('PSX import operator permissions are required.')
        form = PSXImportConfirmationForm(request.POST) if action == 'confirm' else PSXImportDateForm(request.POST)
        context['form'] = form
        if form.is_valid():
            day = form.cleaned_data['market_date']
            context['selected_date'] = day
            if action == 'preview':
                result = import_psx_market_summary(day, publish_partial=True, include_preview=True)
                context['preview'] = _public_result(result)
                if result.success and context['can_commit']:
                    nonce = secrets.token_urlsafe(24)
                    claim = dict(nonce=nonce, date=day.isoformat(), checksum=result.checksum,
                                 preparation_id=result.preparation_id, policy=PUBLICATION_POLICY)
                    token = _signer(request.user).sign_object(claim)
                    # Cache only validation metadata, never archive bytes or session data.
                    cache.set(_key(request.user, nonce), claim, PREVIEW_TTL)
                    context['confirmation'] = PSXImportConfirmationForm(initial={
                        'market_date': day, 'preview_token': token})
            else:
                try:
                    claim = _signer(request.user).unsign_object(form.cleaned_data['preview_token'], max_age=PREVIEW_TTL)
                    key = _key(request.user, claim['nonce'])
                    if (claim['date'] != day.isoformat() or claim['policy'] != PUBLICATION_POLICY or
                            cache.get(key) != claim):
                        raise signing.BadSignature('Preview no longer matches')
                    # Atomic cache.add consumes a preview before network/DB work. Never
                    # release it after failure: a new preview is then required.
                    if not cache.add(key + ':consumed', True, PREVIEW_TTL * 2):
                        context['error'] = 'This preview has already been submitted. Check its result or create a new preview.'
                        status = 409
                    else:
                        cache.delete(key)
                        result = import_psx_market_summary(day, commit=True, publish_partial=True, include_preview=True,
                            expected_checksum=claim['checksum'], expected_preparation_id=claim['preparation_id'])
                        cache.set(key + ':result', _public_result(result), PREVIEW_TTL)
                        reference = _signer(request.user).sign(claim['nonce'])
                        params = {
                            'result': reference,
                            'history_page': request.POST.get('history_page', 1),
                            'history_page_size': request.POST.get('history_page_size', 10),
                        }
                        return redirect(reverse('psx-market-import') + '?' + urlencode(params))
                except (signing.BadSignature, KeyError, TypeError, ValueError):
                    context['error'] = 'Preview invalid, changed, or expired. Run Preview Import again.'
                    status = 409
                except DatabaseError:
                    logger.error('PSX import database operation failed for user_id=%s', request.user.pk)
                    context['error'] = 'Database operation failed. Check the import audit before retrying with a new preview.'
                    status = 503
        else:
            status = 400
    return render(request, 'pages/psx-market-import.html', context, status=status)
