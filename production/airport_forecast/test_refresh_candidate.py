import unittest
from datetime import date, datetime, timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from .forecast import AIRPORTS, JST, UTC, hours, make_payload
from .jma_images import image_url, keep_uncovered, refresh_charts
from .refresh_candidate import refresh, target_date

DAY=date(2026,12,11)
START=datetime(2026,12,10,15,tzinfo=JST)
H=hours(DAY)
ISSUE=START-timedelta(hours=1)
CHART_URL=image_url("RJFU",2)
SAMPLE=dict(u=0,v=-3,temp_k=287.15,mslp_pa=102506)


class RefreshTest(unittest.TestCase):
    def test_regular_part1_issue_time_at_utc_midnight_rollover(self):
        now = datetime(2026, 12, 18, 8, 20, tzinfo=JST)
        first, second = hours(now.date())[:2]
        surface = make_payload(now.date(), datetime(2026, 12, 17, 18, tzinfo=UTC),
                               {("RJFT", first): SAMPLE, ("RJFT", second): SAMPLE})
        previous_issue = "2026-12-17T17:05:00+00:00"
        prior = dict(airport="RJFT", issue_time=previous_issue, start=first.isoformat(),
                     end=second.isoformat(), direction_true=310, speed_kt=13)
        cache = {f"{a}_P{p}": dict(periods=[], etag="old", sha256="old") for a in AIRPORTS for p in (1, 2)}
        cache["RJFT_P1"].update(issue_time=previous_issue, periods=[prior])

        # Synthetic grid and OCR results. The rejected Dec 18 Part 1 image is unavailable.
        grid = Image.new("RGB", (1200, 780), "white")
        draw = ImageDraw.Draw(grid)
        for x in range(218, 1143, 77):
            draw.line((x, 87, x, 106), fill="black")
        png = BytesIO()
        grid.save(png, "PNG")

        def replay(clock, *, airport="RJFT", title_error=None, retry=None, first_pair=("01", "180/01")):
            def fetch(url, etag):
                return (png.getvalue(), "new") if url == image_url(airport, 1) else (None, etag)

            def update(state, instant):
                return refresh_charts(state, instant, fetch_image=fetch)

            issue = f"ISSUED TIME {clock}UTC 17 DEC 2026"
            readings = [airport, issue, "Part1"]
            if airport == "RJFG":
                readings.insert(2, f"{clock}UTC")
            if retry is not None:
                readings.extend(first_pair)
                for h in range(2, 13):
                    readings.extend((f"{h:02}", f"180/{h:02}"))
            pairs = Mock(side_effect=[(f"{h:02}", f"180/{h:02}") for h in range(1, 13)])
            with (
                patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}),
                patch("production.airport_forecast.yomitoku_reader.read_document",
                      return_value=(issue, False, pairs), side_effect=title_error),
                patch("production.airport_forecast.chart_reader.read", side_effect=readings),
                patch("production.airport_forecast.chart_reader.reread_issue", return_value=retry or issue) as reread,
            ):
                result = refresh(now, cache, [surface], refresh_input=update)
                if clock == "2305":
                    reread.assert_not_called()
                else:
                    reread.assert_called_once()
                return result

        display, charts, errors = replay("2305")
        self.assertEqual(errors, {})
        self.assertEqual(charts["RJFT_P1"]["issue_time"], "2026-12-17T23:05:00+00:00")
        self.assertEqual([(r["time"], r["wind"]) for r in display["forecasts"]],
                         [("0900", "19001"), ("1000", "19002")])

        valid = "ISSUED TIME 2305UTC 17 DEC 2026"
        self.assertEqual(replay("2306", retry=valid), (display, charts, errors))
        self.assertEqual(replay("235", retry=valid), (display, charts, errors))
        for retry, pair, reason in (
            (valid, ("02", "180/01"), "column date mismatch"),
            (valid, ("01", "181/01"), "unexpected direction"),
            (valid.replace("17 DEC", "18 DEC"), ("01", "180/01"), "in future"),
            (valid.replace("17 DEC", "16 DEC"), ("01", "180/01"), "older than accepted"),
        ):
            with self.subTest(retry=retry, pair=pair):
                _, retained, problems = replay("2306", retry=retry, first_pair=pair)
                self.assertEqual(retained, cache)
                self.assertIn(reason, problems["RJFT_P1"])

        for clock in ("2304", "2306", "2308", "2205"):
            with self.subTest(clock=clock):
                display, charts, errors = replay(clock)
                self.assertEqual(charts, cache)
                kept, uncovered = display["forecasts"]
                self.assertEqual((kept["wind"], kept["wind_issue_time"]), ("32013", previous_issue))
                self.assertEqual(uncovered, surface["forecasts"][1])
                stamp = f"2026-12-17T{clock[:2]}:{clock[2:]}Z"
                self.assertEqual(errors["RJFT_P1"].count(stamp), 2)

        # The fallback timestamp must survive the chart error length limit.
        for airport, title in (
            ("RJFT", "RJFT AERODROME SEQUENTJAL FORECAST Part1"),
            ("RJFG", "RJFG AERODROME SEQUENTJAL WEATHER INFORMATION Part1 (AUTO)"),
        ):
            with self.subTest(airport=airport):
                title_error = ValueError(f"unreadable or mismatched chart title: {title!r}")
                _, _, errors = replay("2306", airport=airport, title_error=title_error)
                reason = errors[f"{airport}_P1"].removeprefix("ValueError: ")
                self.assertLessEqual(len(reason), 160)
                self.assertIn("YomiToku: unreadable or mismatched chart title", reason)
                self.assertIn("Tesseract: unverified Part1 cycle formula (OCR 2026-12-17T23:06Z)", reason)

    def test_update_window_boundary(self):
        self.assertEqual(target_date(START-timedelta(seconds=1)),date(2026,12,10))
        self.assertEqual(target_date(START),DAY)
        self.assertEqual(target_date(datetime(2026,12,11,0,tzinfo=JST)),DAY)

    def test_same_url_reloads_amended_chart_and_ignores_older_response(self):
        head=["regular",ISSUE,310]
        def fetcher(url,etag):
            if url!=CHART_URL: return None,etag or "no-other-charts"
            return (None,etag) if etag==head[0] else (head[0].encode(),head[0])
        def parse(a,p,body):
            assert a=="RJFU" and p==2
            return head[1],[dict(airport=a,issue_time=head[1].isoformat(),start=H[0].isoformat(),
                                 end=H[3].isoformat(),direction_true=head[2],speed_kt=13)]
        def adapter(state,now):
            return refresh_charts(state,now,fetch_image=fetcher,parse=parse)
        old=make_payload(DAY,START-timedelta(hours=6),{("RJFU",H[0]):SAMPLE,("RJFU",H[3]):SAMPLE})
        new=make_payload(DAY,START-timedelta(hours=3),{("RJFU",H[1]):SAMPLE})
        data,charts,_=refresh(START,{},[old,new],refresh_input=adapter)
        self.assertEqual([(x["time"],x["wind"]) for x in data["forecasts"]],
                         [("0900","32013"),("1200","01006"),("1000","32013")])
        self.assertEqual(len({x["model_run_utc"] for x in data["forecasts"]}),2)
        head[:]=["amd",START+timedelta(minutes=1),130]
        now=START+timedelta(minutes=20)
        data2,charts2,_=refresh(now,charts,[old,new],refresh_input=adapter)
        self.assertEqual([x["wind"] for x in data2["forecasts"]],["14013","01006","14013"])
        self.assertEqual([x["wind"] for x in refresh(now,charts2,[old,new],refresh_input=adapter)[0]["forecasts"]],
                         ["14013","01006","14013"])
        head[:]=["stale",ISSUE,250]
        previous,issues=adapter(charts2,now)
        self.assertEqual(previous,charts2)
        self.assertIn("RJFU_P2",issues)

    def test_initial_output_can_be_empty(self):
        data,_,_=refresh(START,{},[],refresh_input=lambda cache,now:({},{}))
        self.assertEqual(data,dict(date_jst=DAY.isoformat(),forecasts=[]))

    def test_short_amendment_keeps_unaffected_parts(self):
        p=dict(start=H[0].isoformat(),end=H[3].isoformat(),speed_kt=12)
        new=dict(start=H[1].isoformat(),end=H[2].isoformat(),speed_kt=8)
        got=keep_uncovered([p],[new],START)
        self.assertEqual([(x["start"],x["end"],x["speed_kt"]) for x in got],[
            (H[0].isoformat(),H[1].isoformat(),12),
            (H[2].isoformat(),H[3].isoformat(),12),
            (H[1].isoformat(),H[2].isoformat(),8),
        ])

    def test_amd_preserves_earlier_hours_on_displayed_day(self):
        as_of = H[1] + timedelta(minutes=20)
        amend = H[1] + timedelta(minutes=10)
        original = dict(airport="RJFU", issue_time=ISSUE.isoformat(),
                        start=H[0].isoformat(), end=H[3].isoformat(),
                        direction_true=310, speed_kt=13)
        new = dict(original, issue_time=amend.isoformat(), start=amend.isoformat(), direction_true=130)
        previous = {"RJFU_P2": dict(periods=[original], issue_time=ISSUE.isoformat(), sha256="old")}
        charts, _ = refresh_charts(previous, as_of, fetch_image=lambda url, etag: (b"updated", None),
                                   parse=lambda a, p, body: (amend, [new]))
        earlier, later = charts["RJFU_P2"]["periods"]
        self.assertEqual((earlier["start"], earlier["end"]), (H[0].isoformat(), amend.isoformat()))
        self.assertEqual(later["direction_true"], 130)

    def test_amd_keeps_ended_morning_period_not_covered_by_update(self):
        as_of = H[1] + timedelta(minutes=20)
        amend = H[1] + timedelta(minutes=10)
        original = dict(airport="RJFU", issue_time=ISSUE.isoformat(),
                        start=H[0].isoformat(), end=H[1].isoformat(),
                        direction_true=310, speed_kt=13)
        later = dict(original, issue_time=amend.isoformat(), start=amend.isoformat(),
                     end=H[3].isoformat(), direction_true=130)
        previous = {"RJFU_P2": dict(periods=[original], issue_time=ISSUE.isoformat(), sha256="old")}
        charts, _ = refresh_charts(
            previous, as_of,
            fetch_image=lambda url, etag: (b"updated", None) if url == CHART_URL else (None, etag),
            parse=lambda airport, part, body: (amend, [later]),
        )
        self.assertEqual(charts["RJFU_P2"]["periods"], [original, later])
