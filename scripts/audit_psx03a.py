"""Rebuild the exhaustive Session 03A audit from pinned official evidence, offline."""
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.verify_psx_mapping import EVIDENCE, HistoricalTable, read_closing_pdf, read_source_rows
from scraper.psx_downloader import decompress, parse_summary
from scraper.psx_readiness import _load_evidence


def build_audit():
    profile = _load_evidence()
    source = read_source_rows()
    historical = HistoricalTable()
    historical.feed((EVIDENCE / '2026-10-08_historical.html').read_text(encoding='utf-8'))
    pdf = read_closing_pdf(set(source) | set(historical.rows))
    _, data = decompress((EVIDENCE.parent / 'psx_2026-10-08.Z').read_bytes())
    parsed = parse_summary(data, '2026-10-08')
    valid = {r['symbol'] for r in parsed.records}
    rows = []
    for symbol, raw in source.items():
        if symbol not in valid or (symbol in profile['cash_symbols'] and symbol not in profile['numeric_holds']):
            continue
        ref = pdf[symbol]
        contracts = None
        if symbol == 'GIL':
            reason = 'ZERO_VOLUME_CHANGED_CLOSE: official PDF agrees; cause of repricing without reported trades unknown'
        elif ref['section'] == 'FUTURE CONTRACTS' and int(raw[8]) > 0:
            # No universal multiplier inference: require positive independent turnover for this exact row.
            assert ref['volume'] > 0 and int(raw[8]) == ref['volume'] * 500
            assert all(ref[name] == Decimal(raw[pos]) for name, pos in
                       [('open', 4), ('high', 5), ('low', 6), ('close', 7), ('ldcp', 9)])
            contracts = int(ref['volume'])
            reason = 'VERIFIED_TRADED_FUTURE: exact labeled prices and positive PDF contract turnover; observed multiplier 500'
        elif ref['section'] == 'FUTURE CONTRACTS':
            reason = 'UNTRADED_FUTURE: settlement quotes corroborated; zero/zero turnover cannot verify contract-specific multiplier'
        elif ref['section'] == 'STOCK INDEX FUTURE CONTRACTS':
            reason = 'INDEX_UNITS: index points, not PKR per security; zero turnover cannot establish archive quantity scale or date-specific multiplier'
        else:
            reason = 'DEBT_UNITS: quote basis and per-symbol face-value/quantity convention not proven for archive; no cash conversion'
        rows.append(dict(symbol=symbol, raw_fields=raw, original_hold=profile['numeric_holds'].get(symbol,
            'Derivative/index/debt units or contract multipliers not verified for common cash-price fields'),
            reason=reason, numeric_ready=contracts is not None, contracts=contracts,
            pdf={k: str(v) for k, v in ref.items()}, historical=historical.rows.get(symbol)))
    return dict(market_date=profile['market_date'], archive_sha256=profile['archive_sha256'],
                rows=rows, quarantines=parsed.invalid_rows,
                missing={s: dict(historical=historical.rows[s], pdf={k: str(v) for k,v in pdf[s].items()})
                         for s in ['CJPL', 'SUHJ']})


if __name__ == '__main__':
    audit = build_audit()
    destination = EVIDENCE / 'session03a_audit.json'
    destination.write_text(json.dumps(audit, indent=2) + '\n', encoding='utf-8')
    print('Withheld:', len(audit['rows']), 'newly verified:', sum(r['numeric_ready'] for r in audit['rows']))
    print('Audit SHA256:', hashlib.sha256(destination.read_bytes()).hexdigest())
