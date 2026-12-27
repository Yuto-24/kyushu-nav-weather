from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from .chart_reader import check_column_time
from .yomitoku_reader import column_reader


class ChartReaderTest(unittest.TestCase):
    def test_issue_retry_enlarges_and_binarizes_only_the_issue_line(self):
        from unittest.mock import patch
        from PIL import Image, ImageDraw, ImageOps
        from .chart_reader import reread_issue

        for airport, top in (("RJFT", 48), ("RJFG", 44)):
            with self.subTest(airport=airport):
                image = Image.new("RGB", (1200, 780), "white")
                draw = ImageDraw.Draw(image)
                draw.rectangle((835, top, 1139, top + 12), fill=(100, 100, 100))
                draw.line((824, top + 19, 1150, top + 19), fill="black")
                with patch("production.airport_forecast.chart_reader._tesseract") as ocr:
                    reread_issue(image, airport)
                line, = ocr.call_args.args
                self.assertEqual(set(line.get_flattened_data()), {0, 255})
                _, first, _, last = ImageOps.invert(line).getbbox()
                self.assertLessEqual(first, 3 * 5 + 2)
                self.assertGreaterEqual(last, 16 * 5 - 2)
                self.assertLess(last, line.height)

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

    def test_only_regular_part1_issue_failure_retries_and_keeps_all_readings(self):
        from io import BytesIO
        from unittest.mock import patch
        from PIL import Image, ImageDraw
        from .jma_images import parse_image

        grid = Image.new("RGB", (1200, 780), "white")
        for x in range(218, 1143, 77):
            ImageDraw.Draw(grid).line((x, 93, x, 106), fill="black")
        png = BytesIO()
        grid.save(png, "PNG")
        first = "ISSUED TIME 2206UTC 17 DEC 2026"
        fallback = "ISSUED TIME 236UTC 17 DEC 2026"
        retry = "ISSUED TIME 2207UTC 17 DEC 2026"
        for part, amd in ((1, False), (1, True), (2, False)):
            title = f"Part{part}" + (" (AMD)" if amd else "")
            readings = {}
            with (
                self.subTest(part=part, amd=amd),
                patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}),
                patch("production.airport_forecast.yomitoku_reader.read_document",
                      return_value=(first if part == 1 and not amd else fallback, amd, None)),
                patch("production.airport_forecast.chart_reader.read", side_effect=["RJFT", fallback, title]),
                patch("production.airport_forecast.chart_reader.reread_issue", return_value=retry) as reread,
            ):
                with self.assertRaisesRegex(ValueError, "Tesseract: issue time unreadable"):
                    parse_image("RJFT", part, png.getvalue(), readings=readings)
                if part == 1 and not amd:
                    reread.assert_called_once()
                    self.assertEqual(readings, {"yomitoku": first, "tesseract": fallback, "retry": retry,
                                                "retry_error": "ValueError"})
                else:
                    reread.assert_not_called()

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
        typo = word("RJFU AERODROME SEQUENTJAL FORECAST Part2", (60, 14, 632, 37))
        self.assertEqual(header([credit, issue, typo], img, "RJFU", 2), (issue.content, False))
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
            pairs.side_effect = [("04", "180/06")] + [(h, "180/06") for h in hours[1:]]
            _, records = scan(path, document_reader=document)
            self.assertEqual([end.strftime("%H") for _, end, _ in records], hours[1:])
            pairs.side_effect = [("99", "180/06")]*8
            with self.assertRaisesRegex(ValueError, "column date mismatch"):
                scan(path, document_reader=document)
            document.return_value = ("ISSUED TIME 428UTC 07 DEC 2026", True, pairs)
            with self.assertRaisesRegex(ValueError, "issue time unreadable"):
                scan(path, document_reader=document)

    def test_partial_part2_uses_agreeing_labels_when_first_is_unreadable(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from PIL import Image, ImageDraw
        from .chart_reader import scan
        im = Image.new("RGB", (1200, 780), "white")
        # Slightly unequal columns remain identifiable.
        for x in (218, 369, 526, 680, 834, 988, 1143):
            ImageDraw.Draw(im).line((x, 93, x, 106), fill="black")
        pairs = Mock(side_effect=[("??", "180/06"), ("18/06", "180/06"),
                                  ("18/09", "VRB/03"), ("18/12", "220/04"),
                                  ("18/16", "240/08"), ("18/18", "270/06")])
        document = Mock(return_value=("ISSUED TIME 1105UTC 17 DEC 2026", False, pairs))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "RJFO_P2.png"
            im.save(path)
            readings = {}
            _, records = scan(path, document_reader=document, readings=readings)
        self.assertEqual([(end.strftime("%d/%H"), wind) for _, end, wind in records],
                         [("18/06", "180/06"), ("18/12", "220/04"), ("18/18", "270/06")])
        self.assertEqual(len(readings["yomitoku_column_errors"]), 3)

    def test_part2_labels_must_match_the_issue_cycle(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from PIL import Image, ImageDraw
        from .chart_reader import scan
        im = Image.new("RGB", (1200, 780), "white")
        for x in (218, 372, 526, 680, 834, 988, 1143):
            ImageDraw.Draw(im).line((x, 93, x, 106), fill="black")
        # RJFO 25 Dec 17:05 UTC: the 18 UTC cycle's Part 2 starts at 06 UTC.
        pairs = Mock()
        document = Mock(return_value=("ISSUED TIME 1705UTC 25 DEC 2026", False, pairs))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "RJFO_P2.png"
            im.save(path)
            for labels in (("26/09",), ("26/12",), ("26/06", "26/09"), ("26/12", "26/15")):
                pairs.side_effect = ([(label, "180/06") for label in labels]
                                     + [ValueError("missing cell")] * (6 - len(labels)))
                with self.subTest(labels=labels), self.assertRaisesRegex(ValueError, "unresolved Part2"):
                    scan(path, document_reader=document)
            pairs.side_effect = [("26/09", "290/14"), ("26/12", "280/10")] + [ValueError("missing cell")] * 4
            _, rows = scan(path, document_reader=document)
            self.assertEqual([(start.strftime("%d/%H"), end.strftime("%d/%H"), wind)
                              for start, end, wind in rows],
                             [("26/06", "26/09", "290/14"), ("26/09", "26/12", "280/10")])

    def test_part2_amd_keeps_the_scheduled_cycle_across_midnight(self):
        from .chart_reader import part2_first_end

        for issued in (datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc),
                       datetime(2027, 1, 1, 1, 44, tzinfo=timezone.utc)):
            with self.subTest(issued=issued):
                columns = {1: ("01/18", "240/04"), 5: ("02/06", "250/10")}
                self.assertEqual(part2_first_end(columns, issued, 6),
                                 datetime(2027, 1, 1, 15, tzinfo=timezone.utc))
                with self.assertRaisesRegex(ValueError, "unresolved Part2"):
                    part2_first_end({1: ("01/21", "240/04"), 5: ("02/09", "250/10")}, issued, 6)

    def test_actual_single_column_amd_uses_interval_containing_issue(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from PIL import Image, ImageDraw
        from .chart_reader import scan
        im = Image.new("RGB", (1200,780),"white")
        for x in (218,1143):
            ImageDraw.Draw(im).line((x,93,x,106),fill="black")
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"RJFO_P2.png"
            im.save(path)
            document = Mock(return_value=("ISSUED TIME 0428UTC 26 DEC 2026",
                                          True,Mock(return_value=("26/06","180/06"))))
            issued, rows = scan(path,document_reader=document)
            self.assertEqual(rows,[(issued,issued.replace(hour=6,minute=0),"180/06")])
            for wrong in ("26/05","26/09"):
                document.return_value = ("ISSUED TIME 0428UTC 26 DEC 2026",
                                         True,Mock(return_value=(wrong,"180/06")))
                with self.assertRaisesRegex(ValueError,"unresolved Part2 column dates"):
                    scan(path,document_reader=document)

    def test_all_variable_primary_cannot_become_numeric_in_same_chart_fallback(self):
        from io import BytesIO
        from unittest.mock import Mock, patch
        from PIL import Image, ImageDraw
        from .jma_images import parse_image
        im = Image.new("RGB", (1200, 780), "white")
        for x in range(218, 1143, 77):
            ImageDraw.Draw(im).line((x, 93, x, 106), fill="black")
        out = BytesIO()
        im.save(out,"PNG")
        stamp = "ISSUED TIME 2307UTC 25 DEC 2026"
        pairs = [(f"{i:02}","VRB/03") for i in range(1,13)]
        legacy = ["RJFO",stamp,"Part1", "01","090/01", *[v for pair in pairs[1:] for v in pair]]
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU":"true"}), \
                patch("production.airport_forecast.yomitoku_reader.read_document",
                      return_value=(stamp,False,Mock(side_effect=pairs))), \
                patch("production.airport_forecast.chart_reader.read",side_effect=legacy):
            with self.assertRaisesRegex(ValueError,"variable"):
                parse_image("RJFO",1,out.getvalue())

    def test_partial_reader_fills_only_matching_nonvariable_intervals(self):
        from datetime import timedelta
        from unittest.mock import patch
        from .jma_images import parse_image
        issued = datetime(2026, 12, 25, 23, 7, tzinfo=timezone.utc)
        start = datetime(2026, 12, 26, tzinfo=timezone.utc)
        def row(index, wind):
            return start+timedelta(hours=index), start+timedelta(hours=index+1), wind
        def scan(path, *, document_reader=None, readings=None):
            reader = "yomitoku" if document_reader else "tesseract"
            readings[f"{reader}_layout"] = [False, row(0,"")[1].isoformat(), 12]
            if document_reader:
                readings["yomitoku_column_errors"] = ["bad column", "variable wind"]
                readings["yomitoku_variable_ends"] = [row(2,"")[1].isoformat()]
                return issued, [row(0, "290/16"), *[row(i,"290/10") for i in range(3,12)]]
            return issued, [row(0,"180/09"), row(1,"290/18"), row(2,"090/01")]
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU":"true"}), \
                patch("production.airport_forecast.chart_reader.scan", side_effect=scan):
            readings = {}
            _, periods = parse_image("RJFO", 1, b"fixture", readings=readings)
        self.assertEqual([(p["start"],p["direction_true"],p["speed_kt"]) for p in periods[:3]],
                         [(row(0,"")[0].isoformat(),290,16), (row(1,"")[0].isoformat(),290,18),
                          (row(3,"")[0].isoformat(),290,10)])
        self.assertEqual(readings["unverified_columns"],1)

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

        def scan(path, *, document_reader=None, readings=None):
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
