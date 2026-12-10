from datetime import datetime, timedelta
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from production.actions_job import JobError

from .forecast import UTC, hours, make_payload
from .job import acquire, skip_worker_occurrence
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


class WorkerOccurrenceTest(TestCase):
    when = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
    request_id = "2026-12-10T15:00:00.000Z"
    title = f"airport-worker/{request_id}"
    current_run = {"id": 102, "head_branch": "main", "event": "workflow_dispatch",
           "run_attempt": 1, "display_title": title}

    def decide(self, request_id=None):
        return skip_worker_occurrence(self.when, self.request_id if request_id is None else request_id,
                                      repository="Example/repo", run_id=102, token="test")

    def test_prepare_starts_without_site_packages(self):
        now = datetime.now(UTC)
        when = now.replace(minute=now.minute // 20 * 20, second=0, microsecond=0)
        env = {**os.environ, "AIRPORT_REQUEST_ID": "", "PYTHONPATH": ""}
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            run = subprocess.run([sys.executable, "-S", "-m", "production.airport_forecast.job",
                                  "prepare", "--scheduled-for", when.isoformat(),
                                  "--github-output", str(output)], env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(output.read_text(), "skip=false\n")

    def test_first_worker_run_and_an_unrelated_manual_run(self):
        with patch("production.airport_forecast.job.github_get", return_value=self.current_run), \
             patch("production.airport_forecast.job.worker_history", return_value=[
                 self.current_run, {"id": 101, "display_title": "airport-manual/101"},
                 {"id": 103, "display_title": self.title}]) as history:
            self.assertFalse(self.decide())
            history.assert_called_once_with("Example/repo", "2026-12-11", token="test",
                                            workflow="airport-forecast.yml")

    def test_second_worker_run_is_skipped(self):
        with patch("production.airport_forecast.job.github_get", return_value=self.current_run), \
             patch("production.airport_forecast.job.worker_history", return_value=[
                 self.current_run, {"id": 101, "display_title": self.title}]):
            self.assertTrue(self.decide())

    def test_rerun_skips_and_manual_remains_available(self):
        with patch("production.airport_forecast.job.github_get", return_value={**self.current_run, "run_attempt": 2}) as api, \
             patch("production.airport_forecast.job.worker_history") as history:
            self.assertTrue(self.decide())
            self.assertFalse(self.decide(""))
            api.assert_called_once()
            history.assert_not_called()

    def test_unverified_history_or_different_request_id_stops(self):
        with patch("production.airport_forecast.job.github_get", return_value=self.current_run) as api, \
             patch("production.airport_forecast.job.worker_history", return_value=[]):
            with self.assertRaisesRegex(JobError, "must match"):
                self.decide("2026-12-10T14:40:00.000Z")
            api.assert_not_called()
            with self.assertRaisesRegex(JobError, "absent from request history"):
                self.decide()
