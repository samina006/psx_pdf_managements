from datetime import datetime
from urllib.parse import urlencode

from django.urls import reverse

from .pagination import PAGE_SIZE_OPTIONS


def combined_history_return_url(request):
    if request.GET.get("from") != "market-data-scraper":
        return None

    params = {}
    source = (request.GET.get("source") or "all").strip().lower()
    if source in ("all", "psx", "pdf"):
        params["source"] = source

    search = (request.GET.get("q_history") or request.GET.get("q") or "").strip()
    if search:
        params["q"] = search

    date_text = (request.GET.get("date") or "").strip()
    if date_text:
        try:
            datetime.strptime(date_text, "%Y-%m-%d")
        except ValueError:
            date_text = ""
        if date_text:
            params["date"] = date_text

    try:
        history_page = int(request.GET.get("history_page", "1"))
    except (TypeError, ValueError):
        history_page = 1
    if history_page > 1:
        params["history_page"] = history_page

    if "history_page_size" in request.GET:
        try:
            history_page_size = int(request.GET["history_page_size"])
        except (TypeError, ValueError):
            history_page_size = 10
        if history_page_size not in PAGE_SIZE_OPTIONS:
            history_page_size = 10
        params["history_page_size"] = history_page_size

    base_url = reverse("market-data-scraper")
    query = urlencode(params)
    return f"{base_url}{'?' + query if query else ''}#import-history"


def combined_history_query(request):
    if request.GET.get("from") != "market-data-scraper":
        return ""
    names = ("source", "q_history", "date", "history_page", "history_page_size")
    params = {}
    for name in names:
        value = request.GET.get(name)
        if value not in (None, ""):
            params[name] = value
    params["from"] = "market-data-scraper"
    return urlencode(params)
