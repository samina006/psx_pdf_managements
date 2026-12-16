"""Standalone PSX download/parse boundary. No Django imports or persistence.

closing11.lis has no header. Positional numeric mappings were checked against
PSX's labeled 2026-10-08 historical table and closing-rate PDF. Readiness keeps
unit approval separate and limits it to evidence-backed security categories.
"""
from __future__ import annotations

import gzip
import http.client
import io
import re
import socket
import stat
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath

BASE_URL = "https://dps.psx.com.pk/download/mkt_summary/"
MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024
MAX_EXTRACTED_BYTES = 20 * 1024 * 1024
KARACHI = timezone(timedelta(hours=5), "Asia/Karachi")  # Pakistan: UTC+05, no DST
RAW_COLUMNS = ("market_date", "symbol", "classification_code", "company_name",
           "price_field_5", "price_field_6", "price_field_7", "price_field_8",
           "quantity_field_9", "price_field_10", "source_field_11",
           "source_field_12", "source_field_13")
COLUMNS = ("market_date", "symbol", "classification_code", "company_name",
           "open_price", "high_price", "low_price", "close_price", "volume",
           "previous_close", "source_field_11", "source_field_12", "source_field_13")
CONFIRMED_MAPPING = {1: "market_date", 2: "symbol", 4: "company_name",
                     5: "open_price", 6: "high_price", 7: "low_price",
                     8: "close_price", 9: "volume", 10: "previous_close"}
UNVERIFIED_FIELDS = ("classification_code meaning", "source_field_11",
                     "source_field_12", "source_field_13", "volume unit across all instruments")
SOURCE_EVIDENCE = (
    "https://dps.psx.com.pk/historical (POST date=2026-10-08; labeled data-name/data-value cells)",
    "https://dps.psx.com.pk/download/closing_rates/2026-10-08.pdf",
    "https://www.psx.com.pk/market-summary/ (LDCP = Last Day Close Price)",
    "https://www.psx.com.pk/psx/themes/psx/uploads/PSX-Regulations-September-23-2026.pdf (19.1)",
)


class PSXError(ValueError):
    """A controlled network, compression, or source-format failure."""
    def __init__(self, message, *, reason_code="ARCHIVE_UNAVAILABLE"):
        self.reason_code = reason_code
        super().__init__(message)


def market_date(value: str | date | None = None) -> date:
    if value is None:
        return datetime.now(KARACHI).date()
    if type(value) is date:
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise PSXError("Date must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise PSXError("Invalid calendar date") from exc


def source_url(value=None) -> str:
    return BASE_URL + market_date(value).isoformat() + ".Z"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PSXError(f"HTTP {code}: redirects are prohibited")


def _bounded_read(stream, limit, deadline):
    chunks = []
    total = 0
    while True:
        if time.monotonic() > deadline:
            raise PSXError('Decompression deadline exceeded')
        chunk = stream.read(min(65536, limit - total + 1))
        if time.monotonic() > deadline:
            raise PSXError('Decompression deadline exceeded')
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            raise PSXError(f"Content exceeds {limit} byte limit")
        chunks.append(chunk)


def download(value=None, *, timeout=15, total_timeout=60,
             max_bytes=MAX_DOWNLOAD_BYTES) -> bytes:
    if timeout <= 0 or total_timeout <= 0 or max_bytes <= 0:
        raise PSXError("Timeouts and download limit must be positive")
    url = source_url(value)
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (PSX standalone market summary reader)",
        "Referer": "https://dps.psx.com.pk/", "Accept-Encoding": "identity"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200 or response.geturl() != url:
                raise PSXError(f"Unexpected HTTP response: {response.status}")
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    declared = int(length)
                except ValueError as exc:
                    raise PSXError("Invalid Content-Length") from exc
                if declared < 0 or declared > max_bytes:
                    raise PSXError("Declared download size exceeds limit or is invalid")
            chunks, total = [], 0
            while True:
                if time.monotonic() - started > total_timeout:
                    raise PSXError("Total download deadline exceeded")
                chunk = response.read1(min(65536, max_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise PSXError("Download size limit exceeded")
                chunks.append(chunk)
            if length is not None and total != declared:
                raise PSXError("Incomplete download: Content-Length mismatch")
            if not total:
                raise PSXError("Empty download")
            return b"".join(chunks)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (404, 410):
            raise PSXError("PSX market data is unavailable for the selected date.",
                            reason_code="MARKET_DATE_UNAVAILABLE") from exc
        if exc.code == 403:
            raise PSXError(
                "PSX denied direct download (HTTP 403). The server access policy or "
                "a transient restriction may be blocking this client. No market data "
                "was changed; upload an officially obtained .Z archive instead.",
                reason_code="PSX_ACCESS_DENIED",
            ) from exc
        raise PSXError(f"PSX download was rejected by the server (HTTP {exc.code}).",
                       reason_code="HTTP_REQUEST_REJECTED") from exc
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            raise PSXError("DNS lookup failed. Check network/DNS access and retry.",
                           reason_code="DNS_LOOKUP_FAILED") from exc
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise PSXError("The PSX server did not respond before the network timeout.",
                           reason_code="NETWORK_TIMEOUT") from exc
        raise PSXError("A network connection to PSX could not be established.",
                       reason_code="NETWORK_CONNECTION_FAILED") from exc
    except (OSError, socket.timeout, http.client.HTTPException) as exc:
        raise PSXError("A network connection to PSX could not be established.",
                       reason_code="NETWORK_CONNECTION_FAILED") from exc


def detect_compression(data: bytes) -> str:
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if data.startswith(b"\x1f\x8b"):
        return "gzip"
    if data.startswith(b"\x1f\x9d"):
        return "unix-compress (unsupported)"
    return "unknown (unsupported)"


def decompress(data: bytes, *, max_bytes=MAX_EXTRACTED_BYTES, total_timeout=10) -> tuple[str, bytes]:
    if max_bytes <= 0 or total_timeout <= 0 or len(data) > MAX_DOWNLOAD_BYTES:
        raise PSXError("Invalid extraction limit or oversized input")
    deadline = time.monotonic() + total_timeout
    kind = detect_compression(data)
    try:
        if kind == "zip":
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if len(entries) != 1:
                    raise PSXError("Expected exactly one market-summary archive member")
                item = entries[0]
                path = PurePosixPath(item.filename.replace("\\", "/"))
                mode = item.external_attr >> 16
                if (path.is_absolute() or ".." in path.parts or ":" in item.filename
                        or "\x00" in item.filename or item.is_dir() or stat.S_ISLNK(mode)):
                    raise PSXError("Unsafe archive member path or type")
                if item.flag_bits & 1:
                    raise PSXError("Encrypted archives are unsupported")
                if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise PSXError("Unsupported ZIP compression method")
                if item.file_size > max_bytes:
                    raise PSXError("Archive extraction size exceeds limit")
                with archive.open(item) as stream:
                    output = _bounded_read(stream, max_bytes, deadline)
        elif kind == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                output = _bounded_read(stream, max_bytes, deadline)
        else:
            raise PSXError(f"Unsupported compression: {kind}")
    except (OSError, EOFError, zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error) as exc:
        raise PSXError(f"Corrupt or unsupported {kind} file: {exc}") from exc
    if not output:
        raise PSXError("Empty decompressed file")
    return kind, output


@dataclass
class ParseResult:
    columns: tuple[str, ...] = COLUMNS
    total_rows: int = 0
    parsed_rows: int = 0
    records: list[dict] = field(default_factory=list)
    invalid_rows: list[dict] = field(default_factory=list)
    duplicate_symbols: dict[str, list[int]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=lambda: [
        "Classification code and trailing field meanings remain unverified; raw values are preserved.",
        "Volume is the source-reported quantity; do not treat every instrument as shares or contracts."])


class PSXParseError(PSXError):
    """All rows rejected; retain the complete diagnostic result for CLI callers."""
    def __init__(self, result):
        self.result = result
        super().__init__(f"No valid market records; {len(result.invalid_rows)} invalid rows: "
                         f"{result.invalid_rows[:3]}")


def _validate_market_values(row):
    """Validate trade ranges without confusing settlement close with last trade.

    PSX Regulations 19.1(a)(iii) permits carrying LDCP when both thresholds
    cannot be met. The exception is restricted to the observed cash/GEM profile
    (08-prefixed classification, no futures suffix), not applied to derivatives
    or debt with different units. This does not decode the classification code.
    """
    opening, high, low, close = (row[name] for name in
                               ("open_price", "high_price", "low_price", "close_price"))
    volume, previous = row["volume"], row["previous_close"]
    notes = row["validation_notes"]
    if volume is None:
        raise PSXError("Missing volume")
    if high is not None and low is not None and high < low:
        raise PSXError("High is below Low")
    if volume == 0:
        if any(value not in (None, Decimal(0)) for value in (opening, high, low)):
            raise PSXError("Zero volume with nonzero intraday prices; review required")
        # Official no-trade exports use zero OHL; PDF open is '-'. These are not
        # observed trade prices. Retain every original zero in raw_fields/aliases.
        row.update(open_price=None, high_price=None, low_price=None)
        notes.append("No trades: Open/High/Low are unavailable, source zero placeholders preserved")
        return
    if any(value is None for value in (opening, high, low, close)):
        raise PSXError("Positive volume with missing Open/High/Low/Close")
    if opening == high == low == 0:
        raise PSXError("Positive volume with all-zero Open/High/Low; missing trading range")
    if not low <= opening <= high:
        raise PSXError("Open is outside High/Low range")
    if not low <= close <= high:
        cash_profile = (re.fullmatch(r"08[0-9]{2}", row["classification_code"]) is not None and
                        "-" not in row["symbol"])
        if cash_profile and previous is not None and close == previous and volume < 500 and high * volume < 25000:
            notes.append("Close equals LDCP below 500 shares and maximum PKR 25,000 turnover; "
                         "carry-forward exception under PSX 19.1(a)(iii)")
        else:
            raise PSXError("Close is outside High/Low range with no verified carry-forward exception")


def parse_summary(data: bytes, requested_date=None) -> ParseResult:
    if len(data) > MAX_EXTRACTED_BYTES:
        raise PSXError("Parser input exceeds extraction limit")
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeError as exc:
        raise PSXError("Unsupported text encoding; expected UTF-8/ASCII") from exc
    expected = market_date(requested_date) if requested_date is not None else None
    result = ParseResult()
    seen = {}
    rejected_lines = set()
    months = {name: i for i, name in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}
    for line_number, line in enumerate(text.splitlines(), 1):
        result.total_rows += 1
        values = line.split("|")
        try:
            if len(values) != 13:
                raise PSXError(f"Expected 13 pipe-delimited positions, got {len(values)}")
            stamp = values[0]
            if not re.fullmatch(r"\d{2}[A-Z]{3}\d{4}", stamp) or stamp[2:5] not in months:
                raise PSXError("Invalid source market date")
            day = date(int(stamp[5:]), months[stamp[2:5]], int(stamp[:2]))
            if expected is None:
                expected = day
            if expected is not None and day != expected:
                raise PSXError("Source date differs from requested date")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", values[1]):
                raise PSXError("Invalid or missing symbol")
            symbol = values[1].upper()
            seen.setdefault(symbol, []).append(line_number)
            if not values[2].isdigit() or not values[3].strip():
                raise PSXError("Missing company name or invalid classification code")
            # Neutral aliases retained for Session 01/02 payload compatibility.
            row = dict(zip(RAW_COLUMNS, values))
            row["symbol"] = symbol
            row["market_date"] = day
            for position in (4, 5, 6, 7, 9):
                raw = values[position]
                if raw and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
                    raise PSXError(f"Invalid nonnegative decimal in position {position + 1}")
                parsed_value = Decimal(raw) if raw else None
                row[RAW_COLUMNS[position]] = parsed_value
                row[CONFIRMED_MAPPING[position + 1]] = parsed_value
            if values[8] and not re.fullmatch(r"[0-9]+", values[8]):
                raise PSXError("Invalid nonnegative integer in position 9")
            row["quantity_field_9"] = int(values[8]) if values[8] else None
            row["volume"] = row["quantity_field_9"]
            row["source_line"] = line_number
            row["raw_fields"] = values
            row["sector"] = None
            row["price"] = None  # generic price semantics must be chosen by a later integration
            row["change_value"] = row["change_percent"] = None  # not source columns
            row["validation_notes"] = []
            result.parsed_rows += 1
            _validate_market_values(row)
            row["verified_fields"] = ["company_name", *[name for name in
                ("open_price", "high_price", "low_price", "close_price", "volume", "previous_close")
                if row[name] is not None]]
            result.records.append(row)
        except (PSXError, ValueError, InvalidOperation) as exc:
            rejected_lines.add(line_number)
            result.invalid_rows.append({"line": line_number, "reason": str(exc), "raw": line,
                                        "raw_fields": values})
    result.duplicate_symbols = {symbol: lines for symbol, lines in seen.items() if len(lines) > 1}
    if result.duplicate_symbols:
        valid = []
        for row in result.records:
            if row["symbol"] in result.duplicate_symbols:
                result.invalid_rows.append({"line": row["source_line"],
                    "reason": "Duplicate symbol: all occurrences rejected", "raw_fields": row["raw_fields"],
                    "raw": "|".join(row["raw_fields"])})
            else:
                valid.append(row)
        result.records = valid
        # Flag already-invalid duplicate occurrences as duplicates too.
        for problem in result.invalid_rows:
            if problem["line"] in rejected_lines and len(problem["raw_fields"]) > 1:
                if problem["raw_fields"][1].upper() in result.duplicate_symbols:
                    problem["reason"] += "; duplicate symbol"
    result.invalid_rows.sort(key=lambda problem: problem["line"])
    if not result.records:
        raise PSXParseError(result)
    return result
