from django.core.paginator import Paginator


PAGE_SIZE_OPTIONS = (10, 20, 50)
DEFAULT_PAGE_SIZE = 10
MAX_VISIBLE_PAGES = 5


def normalize_page_size(value):
    try:
        page_size = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PAGE_SIZE
    return page_size if page_size in PAGE_SIZE_OPTIONS else DEFAULT_PAGE_SIZE


def paginate(
    request,
    object_list,
    *,
    page_param="page",
    page_size_param="page_size",
    page_number=None,
    extra_query_params=None,
):
    page_size = normalize_page_size(request.GET.get(page_size_param, DEFAULT_PAGE_SIZE))

    paginator = Paginator(object_list, page_size)
    requested_page = page_number if page_number is not None else request.GET.get(page_param, 1)
    page_obj = paginator.get_page(requested_page)
    first_page = max(1, page_obj.number - MAX_VISIBLE_PAGES // 2)
    last_page = min(paginator.num_pages, first_page + MAX_VISIBLE_PAGES - 1)
    first_page = max(1, last_page - MAX_VISIBLE_PAGES + 1)
    page_numbers = list(range(first_page, last_page + 1))

    preserved_query = request.GET.copy()
    for parameter in (page_param, page_size_param, "live"):
        preserved_query.pop(parameter, None)
    preserved_query.pop("return_to", None)
    if preserved_query.get("from") not in (None, "market-data-scraper"):
        preserved_query.pop("from", None)
    for key, value in (extra_query_params or {}).items():
        if key not in preserved_query:
            preserved_query[key] = value

    return {
        "page_obj": page_obj,
        "paginator": paginator,
        "is_paginated": paginator.num_pages > 1,
        "page_param": page_param,
        "page_size_param": page_size_param,
        "pagination_page_size": page_size,
        "pagination_page_size_options": PAGE_SIZE_OPTIONS,
        "pagination_page_numbers": page_numbers,
        "pagination_show_first": bool(page_numbers and page_numbers[0] > 1),
        "pagination_first_ellipsis": bool(page_numbers and page_numbers[0] > 2),
        "pagination_show_last": bool(page_numbers and page_numbers[-1] < paginator.num_pages),
        "pagination_last_ellipsis": bool(page_numbers and page_numbers[-1] < paginator.num_pages - 1),
        "pagination_start": page_obj.start_index(),
        "pagination_end": page_obj.end_index(),
        "pagination_querystring": preserved_query.urlencode().replace("+", "%20"),
        "pagination_query_items": [
            (key, value)
            for key, values in preserved_query.lists()
            for value in values
        ],
    }
