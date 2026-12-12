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

    def test_table_failure_reuses_validated_legacy_path(self):
        from unittest.mock import patch
        from .jma_images import parse_image
        d = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}), \
                patch("production.airport_forecast.jma_images.scan",
                      side_effect=[ValueError("table path"), (d, [(d, d.replace(hour=3), "080/06")])]) as scan:
            _, periods = parse_image("RJFM",1,b"fixture")
            self.assertEqual(periods[0]["direction_true"],80)
            self.assertEqual(periods[0]["speed_kt"],6)
            self.assertIsNotNone(scan.call_args_list[0].kwargs["table_reader"])
            self.assertNotIn("table_reader",scan.call_args_list[1].kwargs)
        with patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}), \
                patch("production.airport_forecast.jma_images.scan",
                      side_effect=[ValueError("bad table"), ValueError("bad legacy")]):
            with self.assertRaisesRegex(ValueError, "bad table; legacy path: bad legacy"):
                parse_image("RJFM",1,b"fixture")
