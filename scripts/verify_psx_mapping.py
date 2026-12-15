"""Reproduce Session 02B evidence comparisons locally; no network or DB access.

python scripts/verify_psx_mapping.py
Reads the original archive and captured official PSX evidence, not inferred data.
"""
import json
import sys
from decimal import Decimal, ROUND_HALF_UP
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scraper.psx_downloader import decompress

FIXTURES = Path(__file__).resolve().parents[1] / "scraper" / "fixtures"
EVIDENCE = FIXTURES / "psx_evidence"
NUMERIC_POSITIONS = {"open": 4, "high": 5, "low": 6, "close": 7, "volume": 8, "ldcp": 9}


class HistoricalTable(HTMLParser):
    """Bind cells to the actual official header attributes, not assumed order."""
    def __init__(self):
        super().__init__()
        self.headers = []
        self.rows = {}
        self.active = False
        self.cells = None
        self.security_type = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table" and attrs.get("id") == "historicalTable":
            self.active = True
        if not self.active:
            return
        if tag == "th":
            self.headers.append(attrs.get("data-name"))
        elif tag == "tr":
            self.cells = []
            self.security_type = attrs.get("data-type")
        elif tag == "td" and self.cells is not None:
            self.cells.append(attrs.get("data-value"))

    def handle_endtag(self, tag):
        if self.active and tag == "tr" and self.cells:
            if len(self.cells) != len(self.headers):
                raise ValueError("Official historical row/header width mismatch")
            row = dict(zip(self.headers, self.cells))
            if row["symbol"] in self.rows:
                raise ValueError("Duplicate symbol in historical evidence")
            row["security_type"] = self.security_type
            self.rows[row["symbol"]] = row
            self.cells = None
        if tag == "table":
            self.active = False


def read_source_rows():
    _, content = decompress((FIXTURES / "psx_2026-10-08.Z").read_bytes())
    rows = {}
    for line in content.decode("ascii").splitlines():
        values = line.split("|")
        if len(values) != 13 or values[0] != "08OCT2026" or values[1] in rows:
            raise ValueError("Unexpected source structure/date/duplicate")
        rows[values[1]] = values
    return rows


def read_closing_pdf(symbols):
    # Existing project dependency, used only to inspect the official evidence.
    from pypdf import PdfReader
    result = {}
    section = ""
    for page_number, page in enumerate(PdfReader(EVIDENCE / "2026-10-08_closing_rates.pdf").pages, 1):
        text = page.extract_text()
        if "Thursday October 08,2026" not in text:
            raise ValueError("PDF evidence date mismatch")
        pending, symbol = [], None

        def flush():
            if symbol is None:
                return
            parts = " ".join(pending).split()
            tail = parts[-7:]
            # The actual PDF header: Turnover, Prv.Rate, Open Rate, Highest,
            # Lowest, Last Rate, Diff. '-' denotes an unavailable opening rate.
            nums = [Decimal(value) if value != "-" else Decimal(0) for value in tail]
            if symbol in result:
                raise ValueError("Duplicate PDF evidence symbol")
            result[symbol] = {"page": page_number, "section": section,
                "company_name": " ".join(parts[1:-7]),
                **dict(zip(("volume", "ldcp", "open", "high", "low", "close", "change"), nums))}

        for line in text.splitlines():
            parts = line.split()
            if parts and parts[0] in symbols:
                flush()
                pending, symbol = [line], parts[0]
            elif line.startswith("***"):
                flush()
                symbol, pending = None, []
                section = line.strip("*")
            elif symbol is not None:
                pending.append(line)
        flush()
    return result


def compare_evidence():
    source = read_source_rows()
    historical = HistoricalTable()
    historical.feed((EVIDENCE / "2026-10-08_historical.html").read_text(encoding="utf-8"))
    if any(name not in historical.headers for name in ("symbol", *NUMERIC_POSITIONS)):
        raise ValueError("Required official labeled columns absent")
    # Also parse official symbols absent from the archive, to expose gaps.
    pdf = read_closing_pdf(set(source) | set(historical.rows))
    report = {"source_rows": len(source), "historical_rows": len(historical.rows),
        "closing_pdf_rows": len(pdf), "historical_headers": historical.headers,
        "historical_common_symbols": len(set(source) & set(historical.rows)),
        "historical_exact_symbols": 0, "historical_precision_differences": [],
        "historical_unexplained_differences": [], "pdf_price_differences": [],
        "pdf_futures_volume_factor_500": [], "pdf_volume_differences": [],
        "source_symbols_absent_from_pdf": sorted(set(source) - set(pdf)),
        "source_symbols_absent_from_historical": sorted(set(source) - set(historical.rows)),
        "reference_symbols_missing_from_source": sorted((set(pdf) | set(historical.rows)) - set(source))}
    for symbol, fields in source.items():
        reference = historical.rows.get(symbol)
        if reference:
            exact = True
            for label, position in NUMERIC_POSITIONS.items():
                value, other = Decimal(fields[position]), Decimal(reference[label])
                if value != other:
                    exact = False
                    problem = {"symbol": symbol, "field": label, "source": str(value), "historical": str(other)}
                    # Report rounding explicitly, never replace the source value.
                    if label != "volume" and value == other.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
                        report["historical_precision_differences"].append(problem)
                    else:
                        report["historical_unexplained_differences"].append(problem)
            report["historical_exact_symbols"] += exact
        reference = pdf.get(symbol)
        if reference:
            for label, position in NUMERIC_POSITIONS.items():
                value, other = Decimal(fields[position]), reference[label]
                if value == other:
                    continue
                if label == "volume" and reference["section"] == "FUTURE CONTRACTS" and value == 500 * other:
                    report["pdf_futures_volume_factor_500"].append(symbol)
                else:
                    report["pdf_volume_differences" if label == "volume" else "pdf_price_differences"].append({
                        "symbol": symbol, "field": label, "source": str(value), "pdf": str(other)})
    return report


if __name__ == "__main__":
    result = compare_evidence()
    print(json.dumps(result, indent=2))
    # Missing source symbols block completeness even though layout is confirmed.
    raise SystemExit(1 if any(result[name] for name in (
        "historical_unexplained_differences", "pdf_price_differences", "pdf_volume_differences",
        "source_symbols_absent_from_pdf", "reference_symbols_missing_from_source")) else 0)
