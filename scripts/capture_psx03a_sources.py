"""Explicit read-only capture of official unit documentation; no market imports."""
import hashlib
import json
from pathlib import Path

import requests

DEST = Path(__file__).resolve().parents[1] / 'scraper/fixtures/psx_evidence'
URLS = {
    'derivatives.html': 'https://www.psx.com.pk/psx/product-and-services/products/derivatives',
    'gis_guide.pdf': 'https://www.psx.com.pk/psx/themes/psx/uploads/GIS-Portal-User-Guide-Secondary-Market-Trading-Overview.pdf',
}

if __name__ == '__main__':
    artifacts = []
    for suffix, url in URLS.items():
        response = requests.get(url, timeout=45)
        response.raise_for_status()
        name = 'session03a_' + suffix
        (DEST / name).write_bytes(response.content)
        artifacts.append(dict(file=name, url=url, method='GET', http_status=response.status_code,
                              bytes=len(response.content), sha256=hashlib.sha256(response.content).hexdigest()))
    (DEST / 'session03a_sources.json').write_text(json.dumps(
        dict(accessed_date='2026-10-15', artifacts=artifacts), indent=2) + '\n', encoding='utf-8')
    print('Captured', len(artifacts), 'official unit references')
