"""Live CLI diagnostic; does not initialize Django or write files."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scraper.psx_downloader import (PSXError, decompress, detect_compression,
    download, market_date, parse_summary, source_url, CONFIRMED_MAPPING,
    UNVERIFIED_FIELDS, SOURCE_EVIDENCE, PSXParseError)


def _add_parse_report(report, parsed, limit):
    report.update(available_columns=parsed.columns, total_source_rows=parsed.total_rows,
        total_parsed_records=parsed.parsed_rows, valid_record_count=len(parsed.records),
        first_10_records=parsed.records[:limit], invalid_record_count=len(parsed.invalid_rows),
        invalid_rows=parsed.invalid_rows, duplicate_symbols=parsed.duplicate_symbols,
        warnings=parsed.warnings)


def print_table(report):
    for name in ("requested_market_date", "source_url", "download_status", "compression",
                 "total_source_rows", "total_parsed_records", "valid_record_count", "invalid_record_count"):
        print(f"{name}: {report.get(name)}")
    labels = ("Symbol", "Open", "High", "Low", "Close", "Previous Close", "Volume")
    keys = ("symbol", "open_price", "high_price", "low_price", "close_price", "previous_close", "volume")
    print(" | ".join(labels))
    print(" | ".join("---" for _ in labels))
    for row in report["first_10_records"]:
        print(" | ".join(str(row[key]) if row[key] is not None else "null" for key in keys))
    for name in ("confirmed_mappings", "unverified_fields", "source_evidence", "invalid_rows",
                 "duplicate_symbols", "warnings", "errors"):
        print(f"{name}: {json.dumps(report.get(name, []), default=str)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="Market date YYYY-MM-DD; defaults to Asia/Karachi today")
    parser.add_argument("--fixture", type=Path, help="Parse a local compressed fixture instead of downloading")
    parser.add_argument("--format", choices=("json", "table"), default="json")
    parser.add_argument("--limit", type=int, default=10, help="Rows displayed; does not limit parsing")
    args = parser.parse_args()
    report = {"download_status": "not attempted", "compression": None,
              "available_columns": [], "total_parsed_records": 0,
              "first_10_records": [], "invalid_record_count": 0, "errors": [],
              "total_source_rows": 0, "valid_record_count": 0,
              "confirmed_mappings": CONFIRMED_MAPPING, "unverified_fields": UNVERIFIED_FIELDS,
              "source_evidence": SOURCE_EVIDENCE}
    try:
        day = market_date(args.date)
        if args.limit < 0:
            raise PSXError("Display limit must be nonnegative")
        report.update(requested_market_date=day.isoformat(), source_url=source_url(day))
        if args.fixture:
            with args.fixture.open("rb") as stream:
                payload = stream.read(5 * 1024 * 1024 + 1)
            report["download_status"] = "local fixture (no live request)"
        else:
            payload = download(day)
            report["download_status"] = "success (HTTP 200)"
        report["download_bytes"] = len(payload)
        report["compression"] = detect_compression(payload)
        _, content = decompress(payload)
        parsed = parse_summary(content, day)
        _add_parse_report(report, parsed, args.limit)
        if parsed.invalid_rows or parsed.duplicate_symbols:
            report["errors"].append("Dataset rejected for import: invalid or duplicate rows; valid rows shown for diagnostics only")
    except (PSXError, OSError) as exc:
        if isinstance(exc, PSXParseError):
            _add_parse_report(report, exc.result, args.limit)
        if report["download_status"] == "not attempted":
            report["download_status"] = "failed or invalid request"
        report["errors"].append(str(exc))
    if args.format == "table":
        print_table(report)
    else:
        print(json.dumps(report, default=str, indent=2))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
