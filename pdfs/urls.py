from django.urls import path
from .market_data_scraper_views import market_data_scraper
from .psx_import_views import psx_market_import, psx_scraped_data

from .views import (
    company_analysis,
    client_company_detail,
    daily_market_explorer,
    download_report,
    home,
    market_analysis,
    market_comparison,
    price_history,
    pdf_details,
    delete_pdf,
    pdf_management,
    reports,
    search_screener,
    settings,
    watchlist,
)

urlpatterns = [
    path("pages/market-data-scraper/", market_data_scraper, name="market-data-scraper"),
    path("pages/psx-market-import/", psx_market_import, name="psx-market-import"),
    path("pages/psx-market-import/<int:snapshot_id>/", psx_scraped_data, name="psx-scraped-data"),
    path("", home, name="home"),
    path("pages/company-analysis/", company_analysis, name="company-analysis"),
    path("pages/settings/companies/<int:pk>/", client_company_detail, name="client-company-detail"),
    path("pages/daily-market-explorer/", daily_market_explorer, name="daily-market-explorer"),
    path("pages/market-analytics/", market_analysis, name="market-analytics"),
    path("pages/market-comparison/", market_comparison, name="market-comparison"),
    path("pages/price-history/", price_history, name="price-history"),
    path("pages/pdf-management/", pdf_management, name="pdf-management"),
    path("pages/extracted-data/<int:pk>/", pdf_details, name="extracted-data"),
    path("pages/pdf-management/<int:pk>/delete/", delete_pdf, name="delete-pdf"),
    path("pages/reports/", reports, name="reports"),
    path("pages/reports/<int:pk>/download/", download_report, name="download-report"),
    path("pages/search-screener/", search_screener, name="search-screener"),
    path("pages/settings/", settings, name="settings"),
    path("pages/watchlist/", watchlist, name="watchlist"),
]
