from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from .chart_reader import check_column_time
from .yomitoku_reader import column_reader


class ChartReaderTest(unittest.TestCase):
    def test_regular_hour_padding_still_checks_the_nominated_time(self):
        expected_02 = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        expected_20 = expected_02.replace(hour=20)
        check_column_time("2", expected_02, "%H", 2, pad_regular_hour=True)
        check_column_time("20", expected_20, "%H", 8, pad_regular_hour=True)
        with self.assertRaisesRegex(ValueError, "column date mismatch: 8"):
            check_column_time("2", expected_20, "%H", 8, pad_regular_hour=True)
        with self.assertRaises(ValueError):
            check_column_time("2", expected_02, "%H", 2)
        with self.assertRaises(ValueError):
            check_column_time("12/2", expected_02, "%d/%H", 2)

    def test_hour_and_wind_have_to_be_in_the_same_unmerged_column(self):
        hour_box, wind_box = (0, 0, 20, 20), (0, 20, 20, 40)
        def cell(box, value, *, row, col=1, col_span=1):
            return SimpleNamespace(box=box,contents=value,row=row,col=col,row_span=1,col_span=col_span)
        hour = cell(hour_box,"～０２",row=1)
        good = cell(wind_box,"０８０／０６",row=3)
        source = SimpleNamespace(cells=[hour,good])
        read = column_reader([source])
        self.assertEqual(read(hour_box,wind_box),("~02","080/06"))
        with self.assertRaises(ValueError):
            read(hour_box,wind_box)
        for invalid in (cell(wind_box,"080/06",row=3,col=2),
                        cell(wind_box,"080/06",row=3,col_span=2),
                        cell(wind_box,"080/06",row=1),
                        cell(wind_box,"",row=3)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                column_reader([SimpleNamespace(cells=[hour,invalid])])(hour_box,wind_box)
        with self.assertRaises(ValueError):
            column_reader([source,source])(hour_box,wind_box)
        with self.assertRaises(ValueError):
            column_reader([SimpleNamespace(cells=[hour]),SimpleNamespace(cells=[good])])(hour_box,wind_box)

    def test_title_and_issue_are_taken_from_separate_regions(self):
        from PIL import Image, ImageDraw
        from .yomitoku_reader import header

        def word(text, box):
            x, y, xx, yy = box
            return SimpleNamespace(content=text, points=[(x, y), (xx, y), (xx, yy), (x, yy)])

        img = Image.new("RGB", (1200, 780), "white")
        regular = word("RJFU AERODROME SEQUENTIAL FORECAST Part2", (60, 14, 632, 37))
        amended = word("RJFU AERODROME SEQUENTIAL FORECAST Part2 (AMD)", (60, 14, 697, 37))
        issue = word("ISSUED TIME 0428UTC 07 DEC 2026", (832, 45, 1141, 62))
        credit = word("FUKUOKA AVIATION WEATHER SERVICE CENTER", (748, 65, 1140, 82))
        self.assertEqual(header([credit, issue, regular], img, "RJFU", 2), (issue.content, False))
        ImageDraw.Draw(img).rectangle((643, 20, 675, 33), fill="black")
        self.assertEqual(header([credit, issue, amended], img, "RJFU", 2), (issue.content, True))
        with self.assertRaisesRegex(ValueError, "amendment title"):
            header([issue, regular], img, "RJFU", 2)
        with self.assertRaisesRegex(ValueError, "mismatched chart title"):
            header([issue, amended], img, "RJFM", 2)
        with self.assertRaisesRegex(ValueError, "mismatched chart title"):
            header([issue, amended], img, "RJFU", 1)

    def test_tanegashima_auto_header_is_not_an_amendment(self):
        from PIL import Image, ImageDraw
        from .yomitoku_reader import header

        img = Image.new("RGB", (1200, 780), "white")
        ImageDraw.Draw(img).rectangle((643, 20, 675, 33), fill="black")
        issue = SimpleNamespace(
            content="ISSUED TIME 0505UTC 14 DEC 2026",
            points=[(835, 41), (1139, 41), (1139, 59), (835, 59)],
        )
        for part in (1, 2):
            title = SimpleNamespace(
                content=f"RJFG AERODROME SEQUENTIAL WEATHER INFORMATION Part{part} (AUTO)",
                points=[(57, 14), (845, 14), (845, 35), (57, 35)],
            )
            self.assertEqual(header([issue, title], img, "RJFG", part), (issue.content, False))
            with self.assertRaisesRegex(ValueError, "mismatched chart title"):
                header([issue, title], img, "RJFG", 3 - part)
            with self.assertRaisesRegex(ValueError, "mismatched chart title"):
                header([issue, title], img, "RJFM", part)

    def test_amd_document_does_not_repeat_ocr_and_still_validates_columns(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        from PIL import Image, ImageDraw
        from .chart_reader import scan

        img = Image.new("RGB", (1200, 780), "white")
        for x in range(218, 1147, 116):
            ImageDraw.Draw(img).line((x, 93, x, 106), fill="black")
        hours = [f"{h:02}" for h in range(5, 13)]
        pairs = Mock(side_effect=[(h, "180/06") for h in hours])
        document = Mock(return_value=("ISSUED TIME 0428UTC 07 DEC 2026", True, pairs))
        with TemporaryDirectory() as tmp, patch(
            "production.airport_forecast.chart_reader.read",
            side_effect=AssertionError("must not use legacy OCR on success"),
        ):
            path = Path(tmp) / "RJFU_P1.png"
            img.save(path)
            issue, records = scan(path, document_reader=document)
            self.assertEqual(document.call_count, 1)
            self.assertEqual(pairs.call_count, 8)
            self.assertEqual(records[0][0], issue)
            self.assertEqual([end.strftime("%H") for _, end, _ in records], hours)
            pairs.side_effect = [("04", "180/06")]
            with self.assertRaisesRegex(ValueError, "column date mismatch"):
                scan(path, document_reader=document)
            document.return_value = ("ISSUED TIME 428UTC 07 DEC 2026", True, pairs)
            with self.assertRaisesRegex(ValueError, "issue time unreadable"):
                scan(path, document_reader=document)

    def test_model_download_timeout_falls_back_to_the_legacy_reader(self):
        import sys
        from unittest.mock import Mock, patch
        from .jma_images import parse_image
        from .yomitoku_reader import analyzer

        class HTTPError(Exception):
            pass

        class ReadTimeout(HTTPError):
            pass

        initialize = Mock(side_effect=ReadTimeout("private transport details"))
        issued = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)

        def scan(path, *, document_reader=None):
            if document_reader:
                document_reader(path, None, "RJFM", 1)
            return issued, [(issued, issued.replace(hour=3), "080/06")]

        analyzer.cache_clear()
        self.addCleanup(analyzer.cache_clear)
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}), \
                patch.dict(sys.modules, {
                    "httpx2": SimpleNamespace(HTTPError=HTTPError),
                    "yomitoku": SimpleNamespace(DocumentAnalyzer=initialize),
                    "cv2": SimpleNamespace(imread=lambda path: object()),
                }), patch("production.airport_forecast.chart_reader.scan", side_effect=scan) as reader:
            for _ in range(2):
                _, periods = parse_image("RJFM", 1, b"fixture")
                self.assertEqual((periods[0]["direction_true"], periods[0]["speed_kt"]), (80, 6))
            self.assertEqual(reader.call_count, 4)
            initialize.assert_called_once()
            self.assertEqual(analyzer(), (None, "ReadTimeout"))

    def test_document_failure_reuses_validated_legacy_path(self):
        from unittest.mock import patch
        from .jma_images import parse_image
        d = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}), \
                patch("production.airport_forecast.chart_reader.scan",
                      side_effect=[ValueError("table path"), (d, [(d, d.replace(hour=3), "080/06")])]) as scan:
            _, periods = parse_image("RJFM",1,b"fixture")
            self.assertEqual(periods[0]["direction_true"],80)
            self.assertEqual(periods[0]["speed_kt"],6)
            self.assertIsNotNone(scan.call_args_list[0].kwargs["document_reader"])
            self.assertNotIn("document_reader",scan.call_args_list[1].kwargs)
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}), \
                patch("production.airport_forecast.chart_reader.scan",
                      side_effect=[ValueError("bad table"), ValueError("bad legacy")]):
            with self.assertRaisesRegex(ValueError, "YomiToku: bad table; Tesseract: bad legacy"):
                parse_image("RJFM",1,b"fixture")
