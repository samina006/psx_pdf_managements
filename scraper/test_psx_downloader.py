"""Focused standard-library tests: python -m unittest scraper.test_psx_downloader."""
import gzip
import io
import unittest
import urllib.error
import socket
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from scraper.psx_downloader import (PSXError, _NoRedirect, decompress,
    detect_compression, download, market_date, parse_summary, source_url, PSXParseError)

ROW = b"08OCT2026|786|0813|786 Invest Ltd|21.14|21.15|20.05|20.64|7325|20.61|||\r\n"


def archive(name="closing11.lis", content=ROW, method=zipfile.ZIP_DEFLATED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=method) as stream:
        stream.writestr(name, content)
    return buffer.getvalue()


class ParserTests(unittest.TestCase):
    def test_decompression_deadline(self):
        for data in (archive(), gzip.compress(ROW)):
            with self.subTest(kind=detect_compression(data)):
                with patch('scraper.psx_downloader.time.monotonic', side_effect=[0, 11]):
                    with self.assertRaisesRegex(PSXError, 'Decompression deadline'):
                        decompress(data)
                with self.assertRaises(PSXError):
                    decompress(data, total_timeout=0)

    @unittest.skipUnless(
        (Path(__file__).parent / "fixtures" / "psx_2026-10-08.Z").exists(),
        "Official PSX fixture is optional and excluded from public source",
    )
    def test_optional_official_local_fixture(self):
        payload = (Path(__file__).parent / "fixtures" / "psx_2026-10-08.Z").read_bytes()
        kind, data = decompress(payload)
        result = parse_summary(data, "2026-10-08")
        self.assertEqual(kind, "zip")
        self.assertEqual(result.total_rows, 1028)
        self.assertEqual(result.parsed_rows, 1028)
        self.assertEqual(len(result.records), 1024)
        self.assertEqual(len(result.invalid_rows), 4)
        self.assertEqual({row["raw_fields"][1] for row in result.invalid_rows},
                         {"BOP-NOV", "DCL-NOV", "ILP-NOVB", "KEL-NOV"})
        self.assertFalse(result.duplicate_symbols)
        self.assertEqual(result.records[0]["symbol"], "786")
        self.assertEqual(result.records[0]["price_field_5"], Decimal("21.14"))
        self.assertEqual(result.records[0]["open_price"], Decimal("21.14"))
        self.assertEqual(result.records[0]["close_price"], Decimal("20.64"))
        self.assertEqual(result.records[0]["previous_close"], Decimal("20.61"))
        self.assertEqual(result.records[0]["volume"], 7325)
        self.assertEqual(len(result.records[0]["raw_fields"]), 13)

    def test_duplicates_and_invalid_rows(self):
        with self.assertRaises(PSXParseError) as caught:
            parse_summary(ROW + ROW + b"bad row\n", "2026-10-08")
        result = caught.exception.result
        self.assertEqual(result.duplicate_symbols, {"786": [1, 2]})
        self.assertEqual(len(result.records), 0)
        self.assertEqual(len(result.invalid_rows), 3)
        self.assertIn("13", result.invalid_rows[2]["reason"])

    def test_bad_numbers_and_dates(self):
        for bad in (ROW.replace(b"21.14", b"NaN"), ROW.replace(b"7325", b"-2"),
                    ROW.replace(b"08OCT", b"09OCT"), ROW.replace(b"08OCT", b"99OCT")):
            with self.subTest(bad=bad), self.assertRaises(PSXError):
                parse_summary(bad, "2026-10-08")

    def test_no_invented_fields(self):
        row = parse_summary(ROW).records[0]
        self.assertNotIn("close", row)
        self.assertEqual(row["volume"], 7325)
        self.assertIsNone(row["price"])
        self.assertIsNone(row["sector"])
        self.assertIsNone(row["change_value"])
        self.assertEqual(row["classification_code"], "0813")
        self.assertEqual(row["source_field_13"], "")

    def test_high_low_open_close_ranges(self):
        for index, value, reason in ((5, "19", "High is below Low"),
                                     (4, "25", "Open is outside"),
                                     (7, "25", "Close is outside")):
            fields = ROW.decode().strip().split("|")
            fields[index] = value
            with self.subTest(index=index), self.assertRaises(PSXParseError) as caught:
                parse_summary("|".join(fields).encode())
            self.assertIn(reason, caught.exception.result.invalid_rows[0]["reason"])

    def test_missing_fields_and_mixed_dates(self):
        fields = ROW.decode().strip().split("|")
        for index in (1, 3, 4, 8):
            missing = fields.copy(); missing[index] = ""
            with self.subTest(index=index), self.assertRaises(PSXParseError):
                parse_summary("|".join(missing).encode())
        result = parse_summary(ROW + ROW.replace(b"08OCT", b"09OCT").replace(b"|786|", b"|ABC|"))
        self.assertEqual(len(result.records), 1)
        self.assertIn("date", result.invalid_rows[0]["reason"])
        fields[9] = ""
        self.assertIsNone(parse_summary("|".join(fields).encode()).records[0]["previous_close"])

    def test_missing_previous_close_and_no_trade_zero_placeholders(self):
        row = parse_summary(b"08OCT2026|ABC-DEC|40|Example|0|0|0|50|0|49|||\n").records[0]
        self.assertIsNone(row["open_price"])
        self.assertIsNone(row["high_price"])
        self.assertIsNone(row["low_price"])
        self.assertEqual(row["price_field_5"], Decimal("0"))
        self.assertEqual(row["close_price"], Decimal("50"))
        self.assertEqual(row["volume"], 0)
        self.assertTrue(row["validation_notes"])

    def test_official_carry_forward_close_exception(self):
        data = b"08OCT2026|AHTM|0829|Ahmed Hassan|90.78|90.78|90|87.02|10|87.02|||\n"
        row = parse_summary(data).records[0]
        self.assertEqual(row["close_price"], Decimal("87.02"))
        self.assertIn("carry-forward", row["validation_notes"][0])
        for bad in (data.replace(b"|10|", b"|500|"),
                    data.replace(b"|87.02|10|87.02|", b"|86|10|87.02|"),
                    data.replace(b"|AHTM|0829|", b"|AHTM-OCT|40|"),
                    data.replace(b"|10|", b"|400|")):
            with self.subTest(bad=bad), self.assertRaises(PSXParseError):
                parse_summary(bad)

    def test_all_case_insensitive_duplicate_occurrences_quarantined(self):
        good = ROW.replace(b"|786|", b"|XYZ|")
        duplicate = ROW.replace(b"|786|", b"|ABC|")
        broken = duplicate.replace(b"ABC", b"abc").replace(b"21.14", b"NaN")
        result = parse_summary(good + duplicate + broken)
        self.assertEqual([row["symbol"] for row in result.records], ["XYZ"])
        self.assertEqual(result.duplicate_symbols, {"ABC": [2, 3]})
        self.assertEqual(len(result.invalid_rows), 2)
        self.assertTrue(all("uplicate" in row["reason"] for row in result.invalid_rows))

    def test_unverified_extra_values_preserved(self):
        row = parse_summary(ROW.replace(b"|||", b"|unknown|data|123")).records[0]
        self.assertEqual(row["raw_fields"][-3:], ["unknown", "data", "123"])
        self.assertIsNone(row["sector"])


class CompressionTests(unittest.TestCase):
    def test_magic_not_extension(self):
        self.assertEqual(decompress(archive())[1], ROW)
        self.assertEqual(decompress(gzip.compress(ROW)), ("gzip", ROW))
        self.assertIn("unix-compress", detect_compression(b"\x1f\x9d\x90"))

    def test_unsafe_paths(self):
        for name in ("../closing.lis", "/closing.lis", "C:/closing.lis", "..\\closing.lis"):
            with self.subTest(name=name), self.assertRaises(PSXError):
                decompress(archive(name))

    def test_limits_and_corruption(self):
        for payload in (archive(), gzip.compress(ROW)):
            with self.assertRaises(PSXError):
                decompress(payload, max_bytes=10)
        for payload in (b"PK\x03\x04broken", b"\x1f\x8bbroken", b"<html>error</html>", b"\x1f\x9d\x90"):
            with self.subTest(payload=payload), self.assertRaises(PSXError):
                decompress(payload)

    def test_multiple_members_and_symlink(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as stream:
            stream.writestr("one", ROW)
            stream.writestr("two", ROW)
        with self.assertRaises(PSXError):
            decompress(buffer.getvalue())
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as stream:
            item = zipfile.ZipInfo("link")
            item.external_attr = 0o120777 << 16
            stream.writestr(item, ROW)
        with self.assertRaises(PSXError):
            decompress(buffer.getvalue())


class DownloadTests(unittest.TestCase):
    def test_date_and_url(self):
        self.assertEqual(source_url("2026-10-08"),
                         "https://dps.psx.com.pk/download/mkt_summary/2026-10-08.Z")
        self.assertEqual(source_url("2026-10-09"),
                         "https://dps.psx.com.pk/download/mkt_summary/2026-10-09.Z")
        self.assertIsInstance(market_date(), date)
        for value in ("2026-1-01", "2026-02-30", "https://evil.example", "../2026-10-08"):
            with self.subTest(value=value), self.assertRaises(PSXError):
                source_url(value)

    def test_http_and_network_errors(self):
        unavailable = urllib.error.HTTPError(source_url(), 404, "missing", {}, None)
        with patch("urllib.request.OpenerDirector.open", side_effect=unavailable):
            with self.assertRaisesRegex(PSXError, "market data is unavailable"):
                download("2026-10-11")
        denied = urllib.error.HTTPError(source_url(), 403, "forbidden", {}, None)
        with patch("urllib.request.OpenerDirector.open", side_effect=denied):
            with self.assertRaises(PSXError) as caught:
                download("2026-10-08")
        self.assertEqual(caught.exception.reason_code, "PSX_ACCESS_DENIED")
        self.assertIn("No market data was changed", str(caught.exception))

    def test_dns_and_network_errors_are_distinct(self):
        dns_error = urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))
        with patch("urllib.request.OpenerDirector.open", side_effect=dns_error):
            with self.assertRaises(PSXError) as caught:
                download("2026-10-08")
        self.assertEqual(caught.exception.reason_code, "DNS_LOOKUP_FAILED")

        timeout = urllib.error.URLError(socket.timeout("timed out"))
        with patch("urllib.request.OpenerDirector.open", side_effect=timeout):
            with self.assertRaises(PSXError) as caught:
                download("2026-10-08")
        self.assertEqual(caught.exception.reason_code, "NETWORK_TIMEOUT")

    def test_redirect_prohibited(self):
        with self.assertRaises(PSXError):
            _NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://evil.example")

    def test_stream_limit_and_success(self):
        class Response(io.BytesIO):
            status = 200
            headers = {}
            def geturl(self):
                return source_url("2026-10-08")
        with patch("urllib.request.OpenerDirector.open", return_value=Response(b"12345")):
            with self.assertRaises(PSXError):
                download("2026-10-08", max_bytes=4)
        with patch("urllib.request.OpenerDirector.open", return_value=Response(b"12345")):
            self.assertEqual(download("2026-10-08"), b"12345")


if __name__ == "__main__":
    unittest.main()
