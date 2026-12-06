"""Check one delivery independently of generation, using read-only Actions history."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from production.actions_job import JST, JobError, github_get, instant
from production.pages_publication import origin_url, verify_published

SCHEDULES = {"0 20 * * *": ("0900", 5), "0 1 * * *": ("1400", 10)}
ALERT_STEP = "Check public delivery by the deadline"


def receipt_name(origin, day, slot):
    site = hashlib.sha256(origin_url(origin).encode()).hexdigest()[:16]
    return f"public-readback-{day}-{slot}-{site}"


def receipts(proof, day):
    """Only a completed public read of that day's edition can issue a receipt."""
    if proof.get("verified") is not True:
        return {}
    return {slot: receipt_name(proof["origin"], day, slot)
            for slot, met in proof["deadline_met"].items()
            if met is True and proof["slots"][slot]["valid_date"] == day}


def has_receipt(get, name):
    query = urlencode({"name": name, "per_page": 100})
    result = get("actions/artifacts?" + query)
    for artifact in result["artifacts"]:
        if artifact["name"] != name or artifact["expired"]:
            continue
        source = artifact["workflow_run"]
        if source["head_branch"] != "main" or source["head_repository_id"] != source["repository_id"]:
            continue
        run = get(f"actions/runs/{int(source['id'])}")
        if (run["path"] == ".github/workflows/weather-daily.yml" and run["head_branch"] == "main"
                and run["event"] in ("schedule", "workflow_dispatch")):
            return True
    if result["total_count"] != len(result["artifacts"]):
        raise JobError("Incomplete history of on-time public readbacks")
    return False


def already_alerted(get, schedule, created):
    start = created.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1, seconds=-1)
    def utc(value):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urlencode({"branch": "main", "event": "schedule", "per_page": 100,
                       "created": f"{utc(start)}..{utc(end)}"})
    runs = get("actions/workflows/weather-deadline.yml/runs?" + query)
    if runs["total_count"] != len(runs["workflow_runs"]):
        raise JobError("Incomplete deadline run history")
    for run in runs["workflow_runs"]:
        if run["display_title"] != f"weather-deadline/{schedule}":
            continue
        jobs = get(f"actions/runs/{int(run['id'])}/jobs?filter=all&per_page=100")
        if jobs["total_count"] != len(jobs["jobs"]):
            raise JobError("Incomplete deadline job history")
        if any(step["name"] == ALERT_STEP and step["conclusion"] == "failure"
               for job in jobs["jobs"] for step in job.get("steps", [])):
            return True
    return False


def assess(schedule, run_id, origin, get, *, now=None):
    slot, hour = SCHEDULES[schedule]
    current = get(f"actions/runs/{run_id}")
    if (current["id"] != run_id or current["event"] != "schedule" or current["head_branch"] != "main"
            or current["display_title"] != f"weather-deadline/{schedule}"):
        raise JobError("Unrecognized deadline run")
    created = instant(current["created_at"])
    day = created.date().isoformat()
    deadline = created.replace(hour=hour, minute=0, second=0, microsecond=0)
    if created < deadline:
        raise JobError("Deadline event predates its scheduled occurrence")
    if already_alerted(get, schedule, created):
        return {"status": "already_notified", "target_date": day, "slot": slot}
    if (now or datetime.now(JST)).date() != created.date():
        raise JobError(f"Deadline check expired for {day} {slot}; delivery unconfirmed")
    proof = verify_published(origin, slot=slot)
    entry = proof["slots"][slot]
    if not entry or entry["valid_date"] != day:
        raise JobError(f"No public edition for {day} {slot} at deadline readback")
    name = receipt_name(origin, day, slot)
    if not proof["deadline_met"][slot] and not has_receipt(get, name):
        raise JobError(f"{day} {slot} is available now, but delivery by {deadline.isoformat()} is unconfirmed")
    return {"status": "delivered_by_deadline", "target_date": day, "slot": slot,
            "verified_publication_at_jst": proof["verified_publication_at_jst"]}


if __name__ == "__main__":
    def get(path):
        return github_get(os.environ["GITHUB_REPOSITORY"], path, token=os.environ["GITHUB_TOKEN"])
    print(json.dumps(assess(os.environ["DEADLINE_SCHEDULE"], int(os.environ["GITHUB_RUN_ID"]),
                            os.environ["WEATHER_ORIGIN"], get)))
