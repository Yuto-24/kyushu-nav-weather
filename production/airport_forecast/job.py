"""Refresh the airport forecast without changing existing 0900/1400 editions."""
from argparse import ArgumentParser
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.error import HTTPError, URLError

from production import pages_publication as pages
from production.build_pages import build_pages
from production.actions_job import JST, JobError, github_get, output_values, worker_history
from .forecast import UTC, hours, surface_urls, merge_payloads
from .refresh_candidate import CHECK_MINUTES, refresh, target_date


def acquire(day, as_of, previous, *, download=None, decode=None):
    """Retain per-cell samples; only request files that could add a newer cell."""
    if download is None:
        from production.weather_fetch import _download
        download = _download
    if decode is None:
        from .surface import forecast_from_grib
        decode = forecast_from_grib
    latest = as_of.replace(hour=as_of.hour // 3 * 3, minute=0, second=0, microsecond=0)
    payload = previous.get("surface", {"date_jst": day.isoformat(), "forecasts": []})
    if payload["date_jst"] != day.isoformat():
        payload = {"date_jst": day.isoformat(), "forecasts": []}
    files = dict(previous.get("files", {})) if previous.get("surface", {}).get("date_jst") == day.isoformat() else {}
    deadline = monotonic() + 230  # Existing kyushu-wx acquisition budget.
    failures = []
    with TemporaryDirectory(prefix="airport-surface-") as work:
        local = Path(work) / "surface.grib2"
        run = latest
        first_valid, last_valid = (hours(day)[i].astimezone(UTC) for i in (0, -1))
        candidates = []
        while run >= first_valid - timedelta(hours=78):
            if run <= last_valid:
                candidates.append(run)
            run -= timedelta(hours=3)
        for run in candidates:
            if monotonic() >= deadline:
                break
            marker = run.isoformat().replace("+00:00", "Z")
            existing = {}
            for row in payload["forecasts"]:
                if row["model_run_utc"] >= marker:
                    existing[row["time"]] = existing.get(row["time"], 0) + 1
            valid = [t for t in hours(day) if 0 <= (t - run).total_seconds() / 3600 <=
                     (78 if run.hour % 6 == 0 else 39) and existing.get(t.strftime("%H%M"), 0) != 7]
            if not valid:
                continue
            for url in surface_urls(run, day):
                key = url.rsplit("/", 1)[-1]
                limits = key.split("_FH")[1].split("_", 1)[0]
                start, end = map(int, limits.split("-"))
                if key in files or not any(start <= (t - run).total_seconds() / 3600 <= end for t in valid):
                    continue
                try:
                    download(url, local, as_of, deadline)
                    partial = decode([local], run, day)
                    payload = merge_payloads(day, payload, partial)
                    if partial["forecasts"]:
                        files[key] = True
                    else:
                        failures.append((key, "NoEligibleCells"))
                except (ValueError, OSError, RuntimeError, URLError) as exc:
                    if not isinstance(exc, HTTPError) or exc.code != 404:
                        failures.append((key, type(exc).__name__))
    return payload, files, failures


def prior_inputs(prior_dir):
    state_path = prior_dir / "airports" / "inputs.json"
    return json.loads(state_path.read_text()) if state_path.exists() else {}


def inspect_charts(origin, work):
    from .jma_images import collect_charts
    work.mkdir()
    prior_dir = work / "prior"
    prior = pages.restore_previous(origin, prior_dir)
    charts, problems, updates = collect_charts(prior_inputs(prior_dir).get("charts", {}))
    pending = []
    for index, (airport, part, digest, etag, body) in enumerate(updates):
        (work / f"{index}.png").write_bytes(body)
        pending.append([airport, part, digest, etag])
    manifest = dict(base=prior["deployment_id"], charts=charts, problems=problems, pending=pending)
    (work / "charts.json").write_text(json.dumps(manifest))
    return bool(pending)


def staged_updates(work, pending):
    for index, (airport, part, digest, etag) in enumerate(pending):
        body = (work / f"{index}.png").read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise JobError("Staged chart changed before OCR")
        yield airport, part, digest, etag, body


def assemble(origin, output, instant, *, work=None, acquire_surface=acquire):
    if work is None:
        with TemporaryDirectory(prefix="airport-pages-") as tmp:
            prior_dir = Path(tmp) / "prior"
            prior = pages.restore_previous(origin, prior_dir)
            return build_candidate(origin, output, instant, prior_dir, prior["deployment_id"], acquire_surface)

    from .jma_images import apply_charts
    prior_dir = work / "prior"
    manifest = json.loads((work / "charts.json").read_text())
    base = pages.local_snapshot(prior_dir).status["deployment_id"]
    if manifest["base"] != base:
        raise JobError("Staged charts belong to a different publication")

    def refresh_input(_previous, as_of):
        return apply_charts(manifest["charts"], manifest["problems"],
                            staged_updates(work, manifest["pending"]), as_of, evidence_dir=work / "ocr")

    return build_candidate(origin, output, instant, prior_dir, base, acquire_surface, refresh_input)


def build_candidate(origin, output, instant, prior_dir, base, acquire_surface, refresh_input=None):
    previous = prior_inputs(prior_dir)
    day = target_date(instant)
    surface, sources, source_errors = acquire_surface(day, instant, previous)
    display, charts, chart_errors = refresh(
        instant, previous.get("charts", {}), [surface], refresh_input=refresh_input
    )
    state = {"surface": surface, "files": sources, "charts": charts}
    files = {"airports/index.html": Path(__file__).with_name("index.html").read_bytes(),
             "airports/latest.json": pages.common.json_bytes(display),
             "airports/inputs.json": pages.common.json_bytes(state)}
    changed = any(not (prior_dir / path).is_file() or (prior_dir / path).read_bytes() != body
                  for path, body in files.items())
    if changed:
        snapshot = pages.local_snapshot(prior_dir)
        # Preserve exactly what existing deployment exposes through config.json.
        root = pages.HTTPReader(origin)
        config_body = root("config.json", pages.MAX_FRONTEND_BYTES)
        pages.check_frontend("config.json", config_body, snapshot.status["frontend_sha256"]["config.json"],
                             allow_analytics=False)
        config = pages.json_object(config_body)
        status_body = root("status.json", pages.MAX_STATUS_BYTES)
        pages.require(status_body == snapshot.files["status.json"], "Publication changed during airport generation")
        build_pages([], output, previous_dir=prior_dir, airport_files=files,
                    automatic_updates_enabled=config["automatic_updates_enabled"])
    return {"changed": changed, "target_date": day.isoformat(),
            "base": base, "cells": len(display["forecasts"]),
            "chart_errors": chart_errors, "source_errors": source_errors}


def skip_worker_occurrence(instant, request_id, *, repository, run_id, token):
    if not request_id:
        return False
    if request_id != instant.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"):
        raise JobError("Airport Worker request ID must match its UTC occurrence")
    title = f"airport-worker/{request_id}"
    current = github_get(repository, f"actions/runs/{run_id}", token=token)
    attempt = current.get("run_attempt")
    if (run_id <= 0 or current.get("id") != run_id or current.get("head_branch") != "main"
            or current.get("event") != "workflow_dispatch" or current.get("display_title") != title
            or type(attempt) is not int or attempt < 1):
        raise JobError("Airport Worker run identity could not be verified")
    if attempt > 1:
        return True
    runs = worker_history(repository, instant.astimezone(JST).date().isoformat(), token=token,
                          workflow="airport-forecast.yml")
    if not any(run["id"] == run_id and run["display_title"] == title for run in runs):
        raise JobError("Current airport Worker run is absent from request history")
    return any(run["id"] < run_id and run["display_title"] == title for run in runs)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "inspect", "build", "predeploy"))
    parser.add_argument("--origin")
    parser.add_argument("--work", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--scheduled-for", type=datetime.fromisoformat, required=True)
    parser.add_argument("--github-output")
    args = parser.parse_args()
    now = datetime.now(UTC)
    instant = args.scheduled_for
    if (instant.utcoffset() is None or instant.minute % CHECK_MINUTES or instant.second or
            instant.microsecond or instant > now or target_date(instant) != target_date(now)):
        parser.error("expected a non-future 20-minute occurrence for the current forecast day")
    if args.operation == "prepare":
        skip = skip_worker_occurrence(instant, os.environ.get("AIRPORT_REQUEST_ID", ""),
                                      repository=os.environ.get("GITHUB_REPOSITORY", ""),
                                      run_id=int(os.environ.get("GITHUB_RUN_ID", "0")),
                                      token=os.environ.get("GITHUB_TOKEN", ""))
        output_values(args.github_output, {"skip": str(skip).lower()})
        print("Duplicate airport Worker occurrence skipped" if skip else "Airport occurrence admitted")
        return
    if args.operation == "inspect":
        if not args.origin or not args.work:
            parser.error("inspect requires --origin and --work")
        needs_ocr = inspect_charts(args.origin, args.work)
        output_values(args.github_output, {"ocr": str(needs_ocr).lower()})
        return
    if not all((args.origin, args.output, args.report)):
        parser.error("build and predeploy require --origin, --output and --report")
    if args.operation == "build":
        report = assemble(args.origin, args.output, now, work=args.work)
        args.report.write_text(json.dumps(report))
        output_values(args.github_output, {"changed": "true" if report["changed"] else "false"})
    else:
        report = json.loads(args.report.read_text())
        snapshot = pages.local_snapshot(args.output, include_frontend=True)
        current = pages.json_object(pages.HTTPReader(args.origin)("status.json", pages.MAX_STATUS_BYTES))
        pages.validate_status(current)
        if (not report["changed"] or current["deployment_id"] != report["base"] or
            report["target_date"] != target_date(datetime.now(UTC)).isoformat() or
            pages.json_object(snapshot.files["airports/latest.json"])["date_jst"] != report["target_date"]):
            raise pages.PagesError("Airport candidate changed or no longer matches the current publication")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
