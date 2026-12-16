"""HTTP-independent PSX archive download and import orchestration."""

from scraper import psx_downloader
from scraper.psx_import import import_psx_market_summary


def scrape_and_import_psx(requested_date, *, publish_partial=True, downloader=None, payload=None):
    """Download once or accept exact official archive bytes for import."""
    day = psx_downloader.market_date(requested_date)
    if payload is None:
        download = downloader or psx_downloader.download
        payload = download(day)
    if not isinstance(payload, bytes):
        raise psx_downloader.PSXError("Downloaded PSX source did not contain bytes")
    if len(payload) > psx_downloader.MAX_DOWNLOAD_BYTES:
        raise psx_downloader.PSXError("Downloaded PSX source exceeds the size limit")
    return import_psx_market_summary(
        day,
        payload=payload,
        commit=True,
        publish_partial=publish_partial,
        include_preview=True,
    )
