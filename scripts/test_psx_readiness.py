"""Read-only local preparation diagnostic; does not initialize Django."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scraper.psx_readiness import assess_readiness


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default="2026-10-08")
    parser.add_argument("--fixture", type=Path, default=Path(__file__).resolve().parents[1] / "scraper/fixtures/psx_2026-10-08.Z")
    parser.add_argument("--allow-partial", action="store_true", help="Assess explicit partial staging; never write records")
    parser.add_argument("--details", action="store_true", help="Include every symbol with held numeric fields")
    args = parser.parse_args()
    with args.fixture.open("rb") as stream:
        payload = stream.read(5 * 1024 * 1024 + 1)
    result = assess_readiness(payload, args.date, allow_partial=args.allow_partial)
    summary = result.summary()
    summary["numeric_hold_count"] = len(result.numeric_holds)
    if not args.details:
        from collections import Counter
        summary["numeric_hold_reasons"] = dict(Counter(result.numeric_holds.values()))
        summary.pop("numeric_holds")
    print(json.dumps(summary, default=str, indent=2))
    return 0 if result.staging_eligible else 1


if __name__ == "__main__":
    raise SystemExit(main())
