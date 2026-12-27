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

        def replay(clock, *, day=17, title_error=None, retry=None, invalid=None):
            def fetch(url, etag):
                return (png.getvalue(), "new") if url == image_url("RJFT", 1) else (None, etag)

            issue = f"ISSUED TIME {clock}UTC {day} DEC 2026"
            vals = [(f"{h:02}", f"180/{h:02}") for h in range(1,13)]
            if invalid is not None:
                vals[0] = invalid
            legacy = ["RJFT", issue, "Part1", *[v for pair in vals for v in pair]]
            with (
                patch.dict("os.environ", {"AIRPORT_YOMITOKU": "true"}),
                patch("production.airport_forecast.yomitoku_reader.read_document",
                      return_value=(issue, False, Mock(side_effect=vals)), side_effect=title_error),
                patch("production.airport_forecast.chart_reader.read", side_effect=legacy),
                patch("production.airport_forecast.chart_reader.reread_issue", return_value=retry or issue),
            ):
                return refresh(now, cache, [surface],
                               refresh_input=lambda state,instant: refresh_charts(state,instant,fetch_image=fetch))

        for clock in ("2305", "2306", "2307", "2308"):
            with self.subTest(clock=clock):
                display, charts, errors = replay(clock)
                self.assertEqual(errors, {})
                self.assertEqual(charts["RJFT_P1"]["issue_time"], f"2026-12-17T23:{clock[-2:]}:00+00:00")
                self.assertEqual([(r["time"],r["wind"]) for r in display["forecasts"]],
                                 [("0900","19001"),("1000","19002")])

        # A malformed timestamp can still be recovered via the existing retry.
        display, charts, errors = replay("235", retry="ISSUED TIME 2307UTC 17 DEC 2026")
        self.assertEqual(errors,{})
        self.assertEqual(charts["RJFT_P1"]["issue_time"],"2026-12-17T23:07:00+00:00")

        for invalid in (("02","180/01"),("01","181/01"),("01","VRB/03")):
            with self.subTest(invalid=invalid):
                display, charts, errors = replay("2307", invalid=invalid)
                self.assertIn("partial chart", errors["RJFT_P1"])
                kept, updated = display["forecasts"]
                self.assertEqual((kept["wind"],kept["wind_issue_time"]),("32013",previous_issue))
                self.assertEqual((updated["wind"],updated["wind_issue_time"]),("19002","2026-12-17T23:07:00+00:00"))
                # Identical/304 responses reuse the acquired partial forecast.
                # The previously uncovered window does not silently advance.
                for unchanged_body in (None,png.getvalue()):
                    parse = Mock(side_effect=AssertionError("unchanged chart must not repeat OCR"))
                    def unchanged(url,etag):
                        return ((unchanged_body,etag) if url==image_url("RJFT",1) else (None,etag))
                    second, retained, next_errors = refresh(
                        now+timedelta(minutes=20),charts,[surface],
                        refresh_input=lambda state,instant: refresh_charts(
                            state,instant,fetch_image=unchanged,parse=parse))
                    self.assertEqual(second,display)
                    self.assertEqual(retained,charts)
                    self.assertEqual(next_errors,{})
                    parse.assert_not_called()

        for clock, day, reason in (("2205",17,"cycle formula"),
                                   ("2307",18,"in future"),("2307",16,"older than accepted")):
            with self.subTest(clock=clock,day=day):
                _, retained, problems = replay(clock, day=day)
                self.assertEqual(retained,cache)
                self.assertIn(reason,problems["RJFT_P1"])

        # The fallback timestamp survives the diagnostic length limit.
        _, _, errors = replay("2207", title_error=ValueError(
            "unreadable or mismatched chart title: RJFT AERODROME SEQUENTJAL FORECAST Part1"))
        reason = errors["RJFT_P1"].removeprefix("ValueError: ")
        self.assertLessEqual(len(reason),160)
        self.assertIn("YomiToku: unreadable or mismatched chart title", reason)
        self.assertIn("Tesseract: unverified Part1 cycle formula (OCR 2026-12-17T22:07Z)",reason)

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
