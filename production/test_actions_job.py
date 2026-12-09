import unittest
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from production import actions_job as job
from production.actions_job import (
    JobError, duplicate_worker, instant, resolve_plan, worker_history,
)


class ActionsJobTests(unittest.TestCase):
    def schedule(self, cron, created, now=None):
        return resolve_plan("schedule", {"schedule": cron}, created_at=created,
                            now=now or created, run_id=100, ref="refs/heads/main")

    def worker(self, tick="0335", **overrides):
        inputs = {"trigger": "worker", "target_date": "2026-11-22", "slot": "0900",
                  "request_id": f"worker-20261122-0900-{tick}", "publish": "true"}
        inputs.update(overrides)
        return resolve_plan("workflow_dispatch", {"inputs": inputs},
                            created_at="2026-11-22T03:35:02+09:00",
                            now="2026-11-22T04:42:00+09:00", run_id=100, ref="refs/heads/main")

    def test_utc_evening_schedule_uses_next_jst_day(self):
        plan = self.schedule("3,33 19 * * *", "2026-11-21T19:03:00Z")
        self.assertEqual((plan.target_date, plan.slots), ("2026-11-22", ["0900"]))
        self.assertEqual(plan.trigger, "schedule")

    def test_delayed_schedule_keeps_original_slot(self):
        plan = self.schedule("3,33 19 * * *", "2026-11-22T04:03:00+09:00", "2026-11-22T09:01:00+09:00")
        self.assertEqual(plan.slots, ["0900"])
        afternoon = self.schedule("3,33 0 * * *", "2026-11-22T09:33:00+09:00")
        self.assertEqual(afternoon.slots, ["1400"])

    def test_github_can_create_and_start_each_schedule_hours_late(self):
        for cron, slot in (("3,33 19 * * *", "0900"), ("3,33 0 * * *", "1400")):
            plan = self.schedule(cron, "2026-11-22T18:15:00+09:00", "2026-11-22T23:59:00+09:00")
            self.assertEqual((plan.target_date, plan.slots), ("2026-11-22", [slot]))
        for cron, early in (("3,33 19 * * *", "04:02"), ("3,33 0 * * *", "09:02")):
            with self.assertRaises(JobError):
                self.schedule(cron, f"2026-11-22T{early}:59+09:00")

    def test_worker_delayed_creation_and_runner_wait_are_allowed_only_same_day(self):
        for slot, tick in (("0900", "0315"), ("0900", "0335"), ("1400", "0915"), ("1400", "0935")):
            event = {"inputs": {"trigger": "worker", "target_date": "2026-11-22", "slot": slot,
                                "request_id": f"worker-20261122-{slot}-{tick}", "publish": True}}
            for created in (f"{tick[:2]}:{tick[2:]}:08", "18:00:00"):
                plan = resolve_plan("workflow_dispatch", event,
                                    created_at=f"2026-11-22T{created}+09:00", now="2026-11-22T23:59:00+09:00",
                                    run_id=100, ref="refs/heads/main")
                self.assertEqual(plan.slots, [slot])
                with self.assertRaises(JobError):
                    resolve_plan("workflow_dispatch", event, created_at=f"2026-11-22T{created}+09:00",
                                 now="2026-11-23T00:00:00+09:00", run_id=100, ref="refs/heads/main")

    def test_prior_day_queue_and_unknown_cron_rejected(self):
        with self.assertRaises(JobError):
            self.schedule("3,33 19 * * *", "2026-11-21T04:03:00+09:00", "2026-11-22T04:03:00+09:00")
        with self.assertRaises(JobError):
            self.schedule("3,33 0,19 * * *", "2026-11-22T04:03:00+09:00")

    def test_worker_id_binds_date_slot_and_publish_intent(self):
        self.assertEqual(self.worker().slots, ["0900"])
        for changes in ({"target_date": "2026-11-21"}, {"slot": "1400"},
                        {"publish": "false"}, {"operation": "initialize"},
                        {"request_id": "worker-20261122-0900-0430"}):
            with self.subTest(changes=changes), self.assertRaises(JobError):
                self.worker(**changes)

    def test_branch_and_worker_future_timestamp_rejected(self):
        with self.assertRaises(JobError):
            resolve_plan("schedule", {"schedule": "3,33 19 * * *"},
                         created_at="2026-11-22T04:03:00+09:00", now="2026-11-22T04:03:00+09:00",
                         run_id=100, ref="refs/heads/feature")
        with self.assertRaises(JobError):
            resolve_plan("workflow_dispatch", {"inputs": {"trigger": "worker", "target_date": "2026-11-22",
                "slot": "0900", "request_id": "worker-20261122-0900-0335", "publish": True}},
                created_at="2026-11-22T03:15:00+09:00", now="2026-11-22T03:15:00+09:00",
                run_id=100, ref="refs/heads/main")

    def test_worker_request_earliest_run_wins(self):
        plan = self.worker()
        title = "weather-worker/2026-11-22/0900/worker-20261122-0900-0335"
        self.assertTrue(duplicate_worker(plan, [{"id": 99, "event": "workflow_dispatch", "display_title": title}]))
        self.assertFalse(duplicate_worker(plan, [{"id": 101, "event": "workflow_dispatch", "display_title": title}]))
        self.assertFalse(duplicate_worker(plan, [{"id": 99, "event": "workflow_dispatch", "display_title": title + "-other"}]))

    def test_force_requires_manual_refresh_and_preserves_publish_intent(self):
        def manual(**inputs):
            return resolve_plan("workflow_dispatch", {"inputs": inputs}, created_at="2026-11-22T06:00:00+09:00",
                                now="2026-11-22T06:00:00+09:00", run_id=100, ref="refs/heads/main")
        self.assertFalse(manual().force_republish)
        self.assertFalse(self.worker().force_republish)
        plan = manual(force_republish="true", publish="false")
        self.assertTrue(plan.force_republish)
        self.assertFalse(plan.publish)
        with self.assertRaises(JobError):
            self.worker(force_republish=True)
        with self.assertRaises(JobError):
            manual(force_republish=True, operation="initialize")
        for invalid in ("yes", 1, None):
            with self.subTest(invalid=invalid), self.assertRaises(JobError):
                manual(force_republish=invalid)

    def test_all_worker_occurrences_and_outside_windows(self):
        expected = {
            "0900": [f"{h:02d}{m:02d}" for h in range(6) for m in (15, 35, 55)] + ["0615"],
            "1400": [f"{h:02d}{m:02d}" for h in range(6, 11) for m in (15, 35, 55)],
        }
        for slot, ticks in expected.items():
            for tick in ticks:
                with self.subTest(slot=slot, tick=tick):
                    created = f"2026-11-22T{tick[:2]}:{tick[2:]}:00+09:00"
                    event = {"inputs": {"trigger": "worker", "target_date": "2026-11-22", "slot": slot,
                                        "request_id": f"worker-20261122-{slot}-{tick}", "publish": True}}
                    plan = resolve_plan("workflow_dispatch", event, created_at=created, now=created,
                                        run_id=100, ref="refs/heads/main")
                    self.assertEqual(plan.slots, [slot])
                    early = instant(created) - timedelta(seconds=1)
                    with self.assertRaises(JobError):
                        resolve_plan("workflow_dispatch", event, created_at=early, now=early,
                                     run_id=100, ref="refs/heads/main")
        for slot, tick in (("0900", "0000"), ("0900", "0635"), ("0900", "0420"),
                           ("1400", "0555"), ("1400", "1115"), ("1400", "0920")):
            with self.subTest(slot=slot, tick=tick), self.assertRaises(JobError):
                resolve_plan("workflow_dispatch", {"inputs": {
                    "trigger": "worker", "target_date": "2026-11-22", "slot": slot,
                    "request_id": f"worker-20261122-{slot}-{tick}", "publish": True,
                }}, created_at="2026-11-22T12:00:00+09:00", now="2026-11-22T12:00:00+09:00",
                    run_id=100, ref="refs/heads/main")

    def test_manual_both_is_explicit_and_does_not_claim_publication(self):
        plan = resolve_plan("workflow_dispatch", {"inputs": {"slot": "both", "publish": "false"}},
                            created_at="2026-11-22T15:00:00+09:00", now="2026-11-22T15:00:00+09:00",
                            run_id=100, ref="refs/heads/main")
        self.assertEqual(plan.slots, ["0900", "1400"])
        self.assertFalse(plan.publish)

    def history_run(self, run_id):
        return {"id": run_id, "event": "workflow_dispatch", "head_branch": "main",
                "display_title": "weather-manual/0900"}

    def test_worker_history_reads_later_pages_and_deduplicates(self):
        runs = [self.history_run(i + 200) for i in range(30)] + [{
            **self.history_run(99), "display_title": "weather-worker/2026-11-22/0900/worker-20261122-0900-0335"}]
        def get(repository, suffix, *, token):
            query = parse_qs(urlsplit(suffix).query)
            self.assertEqual(query["branch"], ["main"])
            self.assertEqual(query["created"], [">=2026-11-21T15:00:00Z"])
            page = int(query["page"][0])
            return {"total_count": len(runs), "workflow_runs": runs[(page - 1) * 30:page * 30]}
        with patch.object(job, "github_get", side_effect=get) as getter:
            result = worker_history("Example/repo", "2026-11-22", token="fixture")
        self.assertEqual(getter.call_count, 2)
        self.assertTrue(duplicate_worker(self.worker(), result))

    def test_worker_history_fails_closed_on_incomplete_or_changing_pages(self):
        first = [self.history_run(i + 200) for i in range(30)]
        bad_pages = [
            {"total_count": 301, "workflow_runs": first},
            {"total_count": 31, "workflow_runs": []},
            {"total_count": 32, "workflow_runs": [self.history_run(99)]},
            {"total_count": 31, "workflow_runs": [first[0]]},
            {"total_count": 31, "workflow_runs": [{**self.history_run(99), "head_branch": "other"}]},
        ]
        for bad in bad_pages:
            with self.subTest(bad=bad), patch.object(job, "github_get", side_effect=[
                {"total_count": 31, "workflow_runs": first}, bad
            ]), self.assertRaises(JobError):
                worker_history("Example/repo", "2026-11-22", token="fixture")

    def test_prepare_skips_duplicate_and_rerun_but_not_unrelated_failures(self):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 22, 18, tzinfo=job.JST).astimezone(tz)
        title = "weather-worker/2026-11-22/0900/worker-20261122-0900-0335"
        for attempt, duplicate, skipped in ((1, False, False), (1, True, True), (2, False, True)):
            with self.subTest(attempt=attempt, duplicate=duplicate), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                event = root / "event.json"
                event.write_text(json.dumps({"inputs": {"trigger": "worker", "target_date": "2026-11-22",
                    "slot": "0900", "request_id": "worker-20261122-0900-0335", "publish": True}}))
                current = {**self.history_run(100), "created_at": "2026-11-22T12:00:00+09:00",
                           "run_attempt": attempt, "display_title": title}
                earlier = {**self.history_run(99), "conclusion": "failure",
                           "display_title": title if duplicate else title.replace("0335", "0315")}
                with patch.dict(job.os.environ, {"GITHUB_RUN_ID": "100", "GITHUB_REPOSITORY": "Example/repo",
                    "GITHUB_TOKEN": "fixture", "GITHUB_EVENT_PATH": str(event),
                    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main"}), \
                    patch.object(job, "datetime", Clock), \
                    patch.object(job, "github_get", side_effect=[current,
                        {"total_count": 2, "workflow_runs": [current, earlier]}]):
                    result = job.prepare(SimpleNamespace(output=root / "plan.json", github_output=None))
                self.assertEqual(bool(result["skip_reason"]), skipped)


class RefreshOutcomeTests(unittest.TestCase):
    def test_acquisition_failure_rechecks_current_edition_and_render_failure_propagates(self):
        day = "2026-11-22"
        plan = SimpleNamespace(slots=["0900"], target_date=day, trigger="schedule")
        args = SimpleNamespace(plan=Path("plan"), origin="https://example.test")
        status = {"deployment_id": "base"}
        proof = {**status, "slots": {"1400": {"valid_date": day}}}
        with patch.object(job, "read_plan", return_value=plan), patch.object(job.subprocess, "run") as run, \
                patch("production.pages_publication.verify_published", return_value=proof) as verify:
            def refresh():
                return job.refresh_editions(args, plan, Path("work"), Path("previous"), status)
            run.return_value.returncode = job.WEATHER_UNAVAILABLE
            for current in (None, {"valid_date": "2026-11-21"}, {"valid_date": day}):
                proof["slots"]["0900"] = current
                result = refresh()
                self.assertFalse(result["changed"])
                self.assertEqual(result["status"], "published_retained" if current and
                                 current["valid_date"] == day else "awaiting_delivery")
            self.assertEqual(verify.call_count, 3)
            verify.side_effect = OSError("public read failed")
            with self.assertRaises(OSError):
                refresh()
            run.return_value.returncode = 1
            with self.assertRaisesRegex(JobError, "Generation failed"):
                refresh()

    def test_duplicate_inputs_from_all_triggers_require_public_readback_and_skip_upload(self):
        day = "2026-11-22"
        created = day + "T04:35:00+09:00"
        events = [("schedule", {"schedule": "3,33 19 * * *"}),
                  ("workflow_dispatch", {"inputs": {"slot": "both", "publish": True}}),
                  ("workflow_dispatch", {"inputs": {"trigger": "worker", "slot": "0900", "publish": True,
                                                    "request_id": "worker-20261122-0900-0435"}})]
        for event_name, event in events:
            plan = resolve_plan(event_name, event, created_at=created, now=created, run_id=1, ref="refs/heads/main")
            with self.subTest(trigger=plan.trigger), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                args = SimpleNamespace(plan=root / "plan", output=root / "candidate", report=root / "report",
                                       origin="https://example.test", automatic_updates=True,
                                       github_output=str(root / "outputs"))
                def restore(origin, previous):
                    job.write_json(previous / "status.json", {"deployment_id": "prior"})
                built = {"duplicate_slots": plan.slots, "updated_slots": [], "rejected_slots": {}}
                proof = {"deployment_id": "prior", "verified": True}
                with patch.object(job, "read_plan", return_value=plan), \
                        patch("production.pages_publication.restore_previous", side_effect=restore), \
                        patch.object(job.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run, \
                        patch("production.build_pages.build_pages", return_value=built), \
                        patch("production.pages_publication.verify_published", return_value=proof) as verify:
                    result = job.build_candidate(args)
                    self.assertEqual(run.call_count, len(plan.slots))
                    self.assertEqual(result["status"], "duplicate_forecast")
                    self.assertEqual(result["public_readback"], proof)
                    self.assertEqual(Path(args.github_output).read_text(), "changed=false\n")
                    verify.return_value = {"deployment_id": "different"}
                    with self.assertRaisesRegex(JobError, "changed during refresh"):
                        job.build_candidate(args)
                    verify.side_effect = OSError("read failed")
                    with self.assertRaises(OSError):
                        job.build_candidate(args)

    def test_generate_reserves_exit_status_for_source_exhaustion(self):
        from production.weather_fetch import WeatherUnavailable
        with tempfile.TemporaryDirectory() as temp, \
                patch("production.weather_pipeline.generate_forecast", side_effect=WeatherUnavailable([])), \
                patch("production.render_daily.render_daily") as render:
            with self.assertRaises(SystemExit) as error:
                job.generate(SimpleNamespace(directory=Path(temp), date="2026-11-22", slot="0900"))
            self.assertEqual(error.exception.code, job.WEATHER_UNAVAILABLE)
            render.assert_not_called()


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        from production import delivery_deadline
        self.d = delivery_deadline
        self.origin = "https://example.test"
        self.day = "2026-11-22"

    def test_delayed_check_needs_both_live_edition_and_on_time_evidence(self):
        for schedule, (slot, hour) in self.d.SCHEDULES.items():
            now = instant(f"{self.day}T{hour:02}:09:00+09:00")
            current = {"id": 7, "event": "schedule", "head_branch": "main",
                       "created_at": now.isoformat(), "display_title": f"weather-deadline/{schedule}"}
            runs = {"total_count": 1, "workflow_runs": [current]}
            jobs = {"total_count": 1, "jobs": [{"steps": []}]}
            source = {"id": 5, "head_branch": "main", "head_repository_id": 1, "repository_id": 1}
            artifact = {"expired": False, "name": self.d.receipt_name(self.origin, self.day, slot),
                        "workflow_run": source}
            artifacts = {"total_count": 1, "artifacts": [artifact]}
            producer = {"path": ".github/workflows/weather-daily.yml", "event": "schedule", "head_branch": "main"}
            def get(path):
                if path == "actions/runs/7":
                    return current
                if path.startswith("actions/workflows/weather-deadline.yml/runs?"):
                    self.assertIn("created", parse_qs(urlsplit(path).query))
                    return runs
                if path == "actions/runs/7/jobs?filter=all&per_page=100":
                    return jobs
                if path.startswith("actions/artifacts?"):
                    self.assertEqual(parse_qs(urlsplit(path).query)["name"], [artifact["name"]])
                    return artifacts
                self.assertEqual(path, "actions/runs/5")
                return producer
            def assess():
                return self.d.assess(schedule, 7, self.origin, get, now=now)
            proof = {"verified": True, "origin": self.origin, "slots": {slot: {"valid_date": self.day}},
                     "deadline_met": {slot: False}, "verified_publication_at_jst": now.isoformat()}
            with patch.object(self.d, "verify_published", return_value=proof) as read:
                self.assertEqual(assess()["status"], "delivered_by_deadline")
                read.assert_called_once_with(self.origin, slot=slot)
                self.assertEqual(self.d.receipts(proof, self.day), {})
                proof["deadline_met"][slot] = True
                self.assertEqual(self.d.receipts(proof, self.day), {slot: artifact["name"]})
                proof["deadline_met"][slot] = False
                for invalid in ({"path": "other.yml"}, {"event": "pull_request"}):
                    with patch.dict(producer, invalid), self.assertRaisesRegex(JobError, "unconfirmed"):
                        assess()
                artifacts.update(total_count=0, artifacts=[])
                with self.assertRaisesRegex(JobError, "unconfirmed"):
                    assess()
                for entry in (None, {"valid_date": "2026-11-21"}):
                    proof["slots"][slot] = entry
                    with self.assertRaisesRegex(JobError, "No public edition"):
                        assess()
                read.side_effect = OSError("damaged or unreadable")
                with self.assertRaises(OSError):
                    assess()
                jobs["jobs"][0]["steps"] = [{"name": self.d.ALERT_STEP, "conclusion": "failure"}]
                self.assertEqual(assess()["status"], "already_notified")

if __name__ == "__main__":
    unittest.main()
