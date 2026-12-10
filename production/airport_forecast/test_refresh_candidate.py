import unittest
from datetime import date, datetime, timedelta
from .forecast import JST, hours, make_payload
from .jma_images import image_url, keep_uncovered, refresh_charts
from .refresh_candidate import refresh, target_date

DAY=date(2026,12,11)
START=datetime(2026,12,10,15,tzinfo=JST)
H=hours(DAY)
ISSUE=START-timedelta(hours=1)
CHART_URL=image_url("RJFU",2)
SAMPLE=dict(u=0,v=-3,temp_k=287.15,mslp_pa=102506)


class RefreshTest(unittest.TestCase):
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
