from datetime import datetime, timedelta
from unittest import TestCase

from .forecast import UTC, hours, make_payload
from .job import acquire
from .refresh_candidate import target_date


class AcquisitionTest(TestCase):
    def test_mixes_runs_at_15_and_does_not_fetch_same_shard_again(self):
        now = datetime(2026, 12, 10, 6, tzinfo=UTC)
        day = target_date(now)
        h = hours(day)
        recent, older = now - timedelta(hours=3), now - timedelta(hours=9)
        sample = dict(u=0, v=0, temp_k=287.15, mslp_pa=102506)
        attempted = []
        def download(url, path, *_):
            attempted.append(url)
            if not any(run.strftime("%Y%m%d%H%M%S") in url for run in (recent, older)):
                raise OSError("not available in fixture")
        result = {
            ("20261210030000", "FH16-33"): make_payload(day, recent, {("RJFM", h[0]): sample}),
            ("20261209210000", "FH16-33"): make_payload(day, older, {("RJFM", h[0]): sample}),
            ("20261209210000", "FH34-39"): make_payload(day, older, {("RJFM", h[8]): sample}),
        }
        def fetch_fixture(url, path, *args):
            download(url, path, *args)
            path.write_text(url)
        def decode(paths, run, day):
            url = paths[0].read_text()
            key = (run.strftime("%Y%m%d%H%M%S"), url.split("_Lsurf_")[1].split("_grib2")[0])
            return result.get(key, make_payload(day, run, {}))
        payload, files, _ = acquire(day, now, {}, download=fetch_fixture, decode=decode)
        self.assertEqual([(r["time"], r["model_run_utc"]) for r in payload["forecasts"]],
                         [("0900", "2026-12-10T03:00:00Z"), ("1700", "2026-12-09T21:00:00Z")])
        self.assertEqual(len(files), 3)
        attempted.clear()
        second, new_files, _ = acquire(day, now + timedelta(minutes=20), {"surface": payload, "files": files},
                                       download=fetch_fixture, decode=decode)
        self.assertEqual(second, payload)
        self.assertEqual(new_files, files)
        self.assertTrue(all(url.rsplit("/", 1)[-1] not in files for url in attempted))
