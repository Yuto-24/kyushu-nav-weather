"""Read the two static JMA forecast images for each airport, including replacements."""
import hashlib
import json
import os
from subprocess import CalledProcessError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .forecast import AIRPORTS, JST

BASE = "https://www.data.jma.go.jp/airinfo/data/pict/taf"
PARTS = {1:"QMCD98",2:"QMCJ98"}
PNG = b"\x89PNG\r\n\x1a\n"
MAX_CHART_REASON = 160

def image_url(airport, part):
    if airport not in AIRPORTS or part not in PARTS:
        raise ValueError("unrecognized chart")
    return f"{BASE}/{PARTS[part]}_{airport}.png"

def get_image(url, etag):
    headers = {"Accept":"image/png","Cache-Control":"no-cache","User-Agent":"Kyushu-airport-forecast"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with urlopen(Request(url,headers=headers),timeout=20) as response:
            if response.status != 200 or response.url != url:
                raise ValueError("unexpected chart response")
            # A 1200×780 product must fit within the decoder's input bound.
            body = response.read(5_000_001)
            if len(body)>5_000_000 or not body.startswith(PNG):
                raise ValueError("not a forecast PNG")
            return body,response.headers.get("ETag")
    except HTTPError as e:
        if e.code == 304 and etag:
            return None,etag
        raise

def parse_image(airport, part, body, *, readings=None):
    from .chart_reader import scan
    with TemporaryDirectory() as tmp:
        path=Path(tmp)/f"{airport}_P{part}.png"
        path.write_bytes(body)
        document_reader = None
        if os.environ.get("AIRPORT_YOMITOKU") == "true":
            from .yomitoku_reader import read_document
            document_reader = read_document
        # A valid column survives an unrelated OCR failure. The second reader
        # may fill gaps only when it identifies the same issue and table.
        readings = readings if readings is not None else {}
        reader = "yomitoku" if document_reader else "tesseract"
        try:
            issue, rows = scan(path, document_reader=document_reader, readings=readings)
        except ValueError as first_error:
            if document_reader is None:
                raise
            try:
                issue, rows = scan(path, readings=readings)
                reader = "tesseract"
            except ValueError as second_error:
                first = " ".join(f"YomiToku: {first_error}".split())
                fallback = " ".join(f"; Tesseract: {second_error}".split())
                limit = max(MAX_CHART_REASON // 2, MAX_CHART_REASON - len(fallback))
                if len(first) > limit:
                    first = first[:limit - 1] + "…"
                raise ValueError(first + fallback) from second_error
        else:
            if document_reader is not None and readings.get("yomitoku_column_errors"):
                try:
                    other_issue, other_rows = scan(path, readings=readings)
                    if (other_issue == issue
                            and readings.get("yomitoku_layout") == readings.get("tesseract_layout")):
                        # Keep the primary reader's accepted values where both
                        # readers succeeded; only fill the missing intervals.
                        variable = set(readings.get("yomitoku_variable_ends", ()))
                        by_interval = {(start, end): wind for start, end, wind in other_rows
                                       if end.isoformat() not in variable}
                        by_interval.update({(start, end): wind for start, end, wind in rows})
                        rows = [(start, end, wind) for (start, end), wind in sorted(by_interval.items())]
                except (ValueError, OSError, CalledProcessError) as error:
                    readings["fallback_error"] = chart_problem(error)
        if (reader == "tesseract"
                and readings.get("yomitoku_issue_time") == issue.isoformat()
                and readings.get("yomitoku_layout") == readings.get("tesseract_layout")):
            variable = set(readings.get("yomitoku_variable_ends", ()))
            rows = [(start, end, wind) for start, end, wind in rows if end.isoformat() not in variable]
            if not rows:
                raise ValueError("numeric fallback conflicts with variable wind in the same chart")
        if layout := readings.get(f"{reader}_layout"):
            amd, first_end, size = layout
            if amd:
                span = 1 if part == 1 else 3
                first = datetime.fromisoformat(first_end)
                size = sum(first + timedelta(hours=span*i) > issue for i in range(size))
            if len(rows) < size:
                readings["unverified_columns"] = size - len(rows)
    periods=[]
    for start,end,w in rows:
        direction,speed = map(int,w.split("/"))
        periods.append(dict(airport=airport,issue_time=issue.isoformat(),start=start.isoformat(),
                            end=end.isoformat(),direction_true=direction,speed_kt=speed))
    return issue,periods

def keep_uncovered(prior, incoming, keep_since):
    """Only replace the intervals provided by a validated new bulletin."""
    spans=[(datetime.fromisoformat(p["start"]),datetime.fromisoformat(p["end"])) for p in incoming]
    kept=[]
    for p in prior:
        a,b=(datetime.fromisoformat(p[k]) for k in ("start","end"))
        if b<=keep_since:
            continue
        segments=[(a,b)]
        for lo,hi in spans:
            remaining=[]
            for x,y in segments:
                if y<=lo or x>=hi:
                    remaining.append((x,y))
                else:
                    if x<lo: remaining.append((x,lo))
                    if hi<y: remaining.append((hi,y))
            segments=remaining
        kept.extend(dict(p,start=x.isoformat(),end=y.isoformat()) for x,y in segments)
    return [*kept,*incoming]

def chart_problem(error):
    if isinstance(error, ValueError):
        reason = " ".join(str(error).split())[:MAX_CHART_REASON]
        return f"ValueError: {reason}" if reason else "ValueError"
    return type(error).__name__


def collect_charts(previous, *, fetch_image=None):
    if fetch_image is None:
        fetch_image = get_image
    updates = []
    out=dict(previous)
    problems={}
    for airport in AIRPORTS:
        for part in PARTS:
            key=f"{airport}_P{part}"
            old=previous.get(key)
            try:
                body,etag = fetch_image(image_url(airport,part),old.get("etag") if old else None)
                if body is None:
                    if old is None:
                        raise ValueError("no cached chart for unchanged response")
                    continue
                digest=hashlib.sha256(body).hexdigest()
                if old and digest==old["sha256"]:
                    out[key]=dict(old,etag=etag)
                    continue
                updates.append((airport, part, digest, etag, body))
            except (OSError, URLError, ValueError, CalledProcessError) as error:
                problems[key] = chart_problem(error)
    return out, problems, updates


def save_evidence(path, body):
    try:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(body)
    except OSError as error:
        # Diagnostic storage must not stop an otherwise valid refresh.
        print(f"Could not save OCR evidence {path.name}: {type(error).__name__}")


def apply_charts(out, problems, updates, as_of, *, parse=None, evidence_dir=None):
    if as_of.utcoffset() is None:
        raise ValueError("refresh time needs timezone")
    for airport, part, digest, etag, body in updates:
        key = f"{airport}_P{part}"
        old = out.get(key)
        readings = {}
        accepted_issue = None
        if evidence_dir is not None:
            save_evidence(evidence_dir / f"{key}.png", body)
        try:
            if parse is None:
                issue, periods = parse_image(airport, part, body, readings=readings)
            else:
                issue, periods = parse(airport, part, body)
            if issue>as_of.astimezone(timezone.utc):
                raise ValueError("chart issue time in future")
            if old and issue < datetime.fromisoformat(old["issue_time"]):
                raise ValueError("chart publication older than accepted")
            keep_since=as_of.astimezone(JST).replace(hour=0,minute=0,second=0,microsecond=0)
            merged=keep_uncovered(old["periods"] if old else (),periods,keep_since)
            out[key]=dict(sha256=digest,etag=etag,issue_time=issue.isoformat(),periods=merged)
            accepted_issue = issue.isoformat()
            if count := readings.get("unverified_columns"):
                problems[key] = f"partial chart: {count} column(s) unverified"
        except (OSError, URLError, ValueError, CalledProcessError) as error:
            problems[key] = chart_problem(error)
        if evidence_dir is not None:
            save_evidence(evidence_dir / f"{key}.json", json.dumps({
                "airport": airport, "part": part, "sha256": digest, "as_of": as_of.isoformat(),
                "readings": readings, "error": problems.get(key),
                "accepted_issue_time": accepted_issue,
            }).encode())
    return out, problems


def refresh_charts(previous, as_of, *, fetch_image=get_image, parse=None):
    """Return successfully validated charts and names of any sources not refreshed."""
    if as_of.utcoffset() is None:
        raise ValueError("refresh time needs timezone")
    return apply_charts(*collect_charts(previous, fetch_image=fetch_image), as_of, parse=parse)
