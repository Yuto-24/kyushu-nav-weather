from datetime import datetime, timedelta
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from production.actions_job import JobError

from .forecast import AIRPORTS, UTC, hours, make_payload
from .job import acquire, assemble, inspect_charts, skip_worker_occurrence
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


class ChartStagingTest(TestCase):
    def setUp(self):
        from production.build_pages import build_pages
        from . import jma_images as images
        self.images = images
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.instant = datetime(2026, 12, 10, 6, tzinfo=UTC)
        self.origin = "https://nav-test.pages.dev"
        self.site = self.root / "site"
        self.work = self.root / "inputs"
        self.output = self.root / "candidate"
        self.charts = {
            f"{a}_P{part}": dict(sha256=hashlib.sha256(b"old").hexdigest(), etag="etag",
                                issue_time=(self.instant - timedelta(hours=1)).isoformat(), periods=[])
            for a in AIRPORTS for part in images.PARTS
        }
        build_pages([], self.site, initialize_empty=True, now=self.instant, airport_files={
            "airports/index.html": b"<html>previous</html>",
            "airports/latest.json": b'{"date_jst":"2026-12-11","forecasts":[]}',
            "airports/inputs.json": json.dumps({"charts": self.charts}).encode(),
        })
        self.enterContext(patch("production.pages_publication.common.utc_now", return_value=self.instant))
        self.enterContext(patch("production.pages_publication.HTTPReader.__call__",
                                side_effect=lambda path, limit: (self.site / path).read_bytes()))
        self.url = images.image_url("RJFT", 1)
        self.scanner = self.enterContext(patch("production.airport_forecast.chart_reader.scan",
                                               return_value=(self.instant, [])))

    def inspect(self, response):
        with patch.object(self.images, "get_image", response):
            return inspect_charts(self.origin, self.work)

    def build(self):
        day = target_date(self.instant)
        sample = dict(u=0, v=0, temp_k=287.15, mslp_pa=102506)
        payload = make_payload(day, self.instant, {("RJFM", hours(day)[0]): sample})
        surface = Mock(return_value=(payload, {}, []))
        report = assemble(self.origin, self.output, self.instant, work=self.work, acquire_surface=surface)
        surface.assert_called_once()
        return report

    def test_unchanged_images_still_allow_surface_publication(self):
        def fetch(url, tag):
            self.assertEqual(tag, "etag")
            return (b"old", "new-tag") if url == self.url else (None, tag)
        self.assertFalse(self.inspect(fetch))
        report = self.build()
        self.assertTrue(report["changed"])
        self.assertEqual(report["cells"], 1)
        self.scanner.assert_not_called()
        state = json.loads((self.output / "airports/inputs.json").read_text())
        self.assertEqual(state["charts"]["RJFT_P1"]["etag"], "new-tag")
        self.assertFalse(list(self.output.rglob("*.png")))
        self.assertFalse((self.work / "ocr").exists())

    def test_only_changed_image_is_read_once_and_partial_failure_keeps_prior(self):
        def fetch(url, tag):
            if url == self.images.image_url("RJFT", 2):
                raise OSError()
            return (b"changed", "new-tag") if url == self.url else (None, tag)
        requests = Mock(side_effect=fetch)
        self.assertTrue(self.inspect(requests))
        self.scanner.assert_not_called()
        report = self.build()
        self.assertEqual(requests.call_count, len(self.charts))
        self.scanner.assert_called_once()
        self.assertEqual(report["chart_errors"], {"RJFT_P2": "OSError"})
        state = json.loads((self.output / "airports/inputs.json").read_text())
        self.assertEqual(state["charts"]["RJFT_P2"], self.charts["RJFT_P2"])
        self.assertEqual(state["charts"]["RJFT_P1"]["sha256"], hashlib.sha256(b"changed").hexdigest())

    def test_corrupt_stage_cannot_be_published(self):
        self.assertTrue(self.inspect(lambda url, tag: (b"new", "tag")))
        (self.work / "0.png").write_bytes(b"corrupted")
        with self.assertRaisesRegex(JobError, "changed before OCR"):
            self.build()
        self.scanner.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assertFalse((self.work / "ocr").exists())

    def test_all_ocr_inputs_and_results_are_kept_outside_pages(self):
        def fetch(url, tag):
            if url == self.url:
                return b"original", "new-tag"
            if url == self.images.image_url("RJFT", 2):
                return b"accepted", "new-tag"
            if url == self.images.image_url("RJFG", 1):
                raise OSError()
            return None, tag

        self.assertTrue(self.inspect(fetch))
        self.scanner.side_effect = [ValueError("unverified Part1 cycle formula (OCR 2026-12-10T05:06Z)"),
                                    (self.instant, [])]
        with patch.dict(os.environ, {"AIRPORT_YOMITOKU": "false"}):
            report = self.build()
        evidence = self.work / "ocr"
        self.assertEqual(sorted(p.name for p in evidence.iterdir()),
                         ["RJFT_P1.json", "RJFT_P1.png", "RJFT_P2.json", "RJFT_P2.png"])
        self.assertEqual((evidence / "RJFT_P1.png").read_bytes(), b"original")
        self.assertEqual((evidence / "RJFT_P2.png").read_bytes(), b"accepted")
        self.assertEqual(json.loads((evidence / "RJFT_P1.json").read_text()), {
            "airport": "RJFT", "part": 1, "sha256": hashlib.sha256(b"original").hexdigest(),
            "as_of": self.instant.isoformat(), "error": report["chart_errors"]["RJFT_P1"],
            "readings": {}, "accepted_issue_time": None,
        })
        accepted = json.loads((evidence / "RJFT_P2.json").read_text())
        self.assertEqual(accepted["accepted_issue_time"], self.instant.isoformat())
        self.assertIsNone(accepted["error"])
        state = json.loads((self.output / "airports/inputs.json").read_text())
        self.assertEqual(state["charts"]["RJFT_P1"], self.charts["RJFT_P1"])
        self.assertFalse(list(self.output.rglob("RJFT_P*")))
        self.assertNotIn("readings", state["charts"]["RJFT_P2"])

    def test_repeat_with_identical_inputs_skips_ocr_and_publication(self):
        def unchanged(url, tag):
            return None, tag
        self.assertFalse(self.inspect(unchanged))
        self.assertTrue(self.build()["changed"])
        self.site = self.output
        self.work = self.root / "second-check"
        self.output = self.root / "second-site"
        self.assertFalse(self.inspect(unchanged))
        self.assertFalse(self.build()["changed"])
        self.scanner.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_evidence_write_failure_does_not_discard_a_valid_chart(self):
        self.assertTrue(self.inspect(lambda url, tag: (b"original", "new") if url == self.url else (None, tag)))
        (self.work / "ocr").touch()
        with patch("builtins.print") as warning:
            report = self.build()
        self.assertIn("RJFT_P1.png", str(warning.call_args_list))
        self.assertEqual(report["chart_errors"], {})
        state = json.loads((self.output / "airports/inputs.json").read_text())
        self.assertEqual(state["charts"]["RJFT_P1"]["etag"], "new")

    def test_inspection_can_run_before_installing_dependencies(self):
        program = """
from production.airport_forecast.job import inspect_charts
from production.airport_forecast.jma_images import collect_charts
assert collect_charts({}, fetch_image=lambda *_: (b'new', None))[2]
"""
        run = subprocess.run([sys.executable, "-S", "-c", program],
                             env={**os.environ, "PYTHONPATH": ""}, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
