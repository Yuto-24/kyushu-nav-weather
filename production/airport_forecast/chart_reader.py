"""Extract issue time, UTC column end labels and sustained wind from 1200x780 JMA charts."""
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps


def read(image, box, whitelist=None):
    cropped = ImageOps.grayscale(image.crop(box)).point(lambda v: 0 if v < 118 else 255)
    return _tesseract(cropped.resize((cropped.width * 3, cropped.height * 3)), whitelist)


def reread_issue(image, airport):
    # Isolate the whole ISSUED TIME line, excluding the credit below AUTO charts.
    top = 41 if airport == "RJFG" else 45
    line = ImageOps.grayscale(image.crop((824, top, 1151, top + 19)))
    enlarged = line.resize((line.width * 5, line.height * 5), Image.Resampling.LANCZOS)
    return _tesseract(enlarged.point(lambda v: 0 if v < 128 else 255))


def _tesseract(cropped, whitelist=None):
    cropped = ImageOps.expand(cropped, border=15, fill=255)
    stream = BytesIO()
    cropped.save(stream, "PNG")
    cmd = ["tesseract", "stdin", "stdout", "--psm", "7"]
    if whitelist:
        cmd += ["-c", f"tessedit_char_whitelist={whitelist}"]
    return subprocess.run(cmd, input=stream.getvalue(), capture_output=True, check=True).stdout.decode().strip()


def check_column_time(marks, end, fmt, column, *, pad_regular_hour=False):
    expected = end.strftime(fmt)
    # Only the regular Part 1 hourly format has independently known slots.
    # A lost trailing zero from 20 must not be accepted as 02.
    observed = marks.zfill(2) if pad_regular_hour and re.fullmatch(r"[0-9]", marks) else marks
    if observed != expected:
        raise ValueError(f"column date mismatch: {column}: {marks!r}, expected {end.isoformat()}")


def issue_time(issue, regular_part1):
    m = re.fullmatch(r"ISSUED\s+TIME\s+([0-9O]{4})\s*UTC\s+([0-9O]{1,2})\s+([A-Z]{3})\s+(\d{4})", issue)
    if not m:
        raise ValueError(f"issue time unreadable: {issue!r}")
    stamp = datetime.strptime(" ".join((m[1].replace("O","0"), m[2].replace("O","0"), m[3], m[4])) , "%H%M %d %b %Y").replace(tzinfo=timezone.utc)
    cycle = None
    if regular_part1:
        cycle = (stamp + timedelta(hours=1)).replace(minute=0)
        if cycle.hour not in (0,6,12,18):
            raise ValueError(f"unverified Part1 cycle formula (OCR {stamp:%Y-%m-%dT%H:%MZ})")
    return stamp, cycle


def part2_first_end(columns, stamp, size):
    # Each readable end label independently nominates the same table origin.
    # A single unreadable/misread label must not invalidate the other columns.
    anchors = Counter()
    for i, (marks, _) in columns.items():
        if not re.fullmatch(r"\d{2}/\d{2}", marks) or int(marks[3:]) >= 24:
            continue
        candidates = [
            day.replace(hour=int(marks[3:]))
            for delta in range(-31, 32)
            for day in [(stamp + timedelta(days=delta)).replace(minute=0)]
            if day.day == int(marks[:2])
        ]
        candidates.sort(key=lambda t: abs(t-stamp))
        if candidates and (len(candidates)==1 or abs(candidates[0]-stamp)!=abs(candidates[1]-stamp)):
            anchors[candidates[0] - timedelta(hours=3*i)] += 1
    ranked = anchors.most_common(2)
    if not ranked or (len(ranked)>1 and ranked[0][1]==ranked[1][1]):
        raise ValueError("unresolved Part2 column dates")
    first_end, votes = ranked[0]
    if size > 1 and votes < 2:
        raise ValueError("unresolved Part2 column dates")
    if size == 1:
        # A genuinely single-column AMD has no second label. Independently
        # check that its three-hour interval contains the issue time.
        expected = stamp.replace(hour=stamp.hour//3*3, minute=0) + timedelta(hours=3)
        if first_end != expected:
            raise ValueError("unresolved Part2 column dates")
    return first_end


def scan(path, *, document_reader=None, readings=None):
    a, part_text = path.stem.split("_P")
    part = int(part_text)
    im = Image.open(path).convert("RGB")
    if im.size != (1200, 780) or part not in (1, 2):
        raise ValueError("unknown chart layout")
    span = 1 if part == 1 else 3
    # Auto charts sampled at Tanegashima use a different font and vertical offset.
    pp = a == "RJFG"
    hy0,hy1 = (84,102) if pp else (91,109)
    wy0,wy1 = (178,195) if pp else (183,202)
    read_pair = None
    if document_reader is not None:
        issue, amd, read_pair = document_reader(path, im, a, part)
    else:
        if read(im,(47,8,124,43),"ABCDEFGHIJKLMNOPQRSTUVWXYZ") != a:
            raise ValueError("airport mismatch")
        issue = read(im,(805 if not pp else 830,43 if pp else 46,1165,67))
        if pp:
            clock = read(im,(947,43,1030,61),"0123456789UTC")
            issue = re.sub(r"^(ISSUED\s+TIME\s+)\S+(?=\s+\d{1,2}\s)", lambda m: m[1]+clock, issue)
        title = read(im,(46,10,1000,40))
        amd = bool(re.search(r"Part[12]\s*\(AMD\)",title))
        if "AMD" in title and not re.search(rf"Part{part}\s*\(AMD\)",title):
            raise ValueError(f"amendment header mismatch: {title!r}")
    if readings is not None:
        readings["yomitoku" if document_reader else "tesseract"] = issue
    regular_part1 = part == 1 and not amd
    try:
        stamp, cycle = issue_time(issue, regular_part1)
    except ValueError as original:
        if not regular_part1 or document_reader is not None:
            raise
        # Retry just the issue line after the normal Tesseract path fails.
        # Keep its original error in the bounded two-reader log on failure.
        try:
            retry = reread_issue(im, a)
            if readings is not None:
                readings["retry"] = retry
            stamp, cycle = issue_time(retry, regular_part1)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            if readings is not None:
                readings["retry_error"] = type(error).__name__
            raise original from error
    # Positions are measured from the actual separators rather than assuming
    # all Part 1 charts have 12 columns. The AMD sample has only 8.
    splits=[]
    for x in range(217,1150):
        if all(max(im.getpixel((x,y)))<75 for y in range(*( (87,101) if pp else (93,107) ))):
            if splits and x==splits[-1][-1]+1: splits[-1].append(x)
            else: splits.append([x])
    edges=[round(sum(group)/len(group)) for group in splits]
    width = [y-x for x,y in zip(edges, edges[1:])]
    size = len(width)
    max_columns = 12 if part==1 else 6
    if (not width or not 217<=edges[0]<=220 or not 1138<=edges[-1]<=1147
        or not 1<=size<=max_columns or min(width)<=6
        or (not amd and size!=max_columns)):
        raise ValueError("unrecognized column layout")
    reader = "yomitoku" if document_reader else "tesseract"
    columns, failures = {}, []
    for i in range(size):
        x0,x1=edges[i:i+2]
        hour_box = (x0+3,hy0,x1-3,hy1)
        wind_box = (x0+2,wy0,x1-2,wy1)
        try:
            if read_pair:
                marks, wind = read_pair(hour_box, wind_box)
            else:
                marks = read(im,hour_box,"~0123456789/")
                wind = read(im,wind_box,"0123456789/VRB")
            columns[i] = (marks.strip("~"), wind)
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            failures.append(f"table column {i+1}: {exc}")
    if part == 1:
        first_end = (stamp.replace(minute=0) if amd else cycle) + timedelta(hours=1)
        fmt = "%H"
    else:
        first_end = part2_first_end(columns, stamp, size)
        fmt = "%d/%H"
    if readings is not None:
        readings[f"{reader}_layout"] = [amd, first_end.isoformat(), size]
        readings[f"{reader}_issue_time"] = stamp.isoformat()
    if first_end + timedelta(hours=span*(size-1)) <= stamp:
        raise ValueError("chart expires before issue")
    data = []
    variable_intervals = []
    for i, (marks, wind) in columns.items():
        end = first_end + timedelta(hours=span*i)
        try:
            check_column_time(marks, end, fmt, i+1, pad_regular_hour=regular_part1)
            if not re.fullmatch(r"(?:[0-3]\d\d|VRB)/\d\d",wind):
                raise ValueError(f"unreadable wind column {i+1}: {wind!r}")
            if wind.startswith("VRB"):
                # The existing numeric WIND/RWY contract cannot represent VRB.
                # Do not invent a direction and do not discard other columns.
                variable_intervals.append(end.isoformat())
                raise ValueError(f"variable wind needs verification, column {i+1}")
            direction = int(wind.split("/")[0])
            if direction > 360 or direction % 10:
                raise ValueError(f"unexpected direction: {wind!r}")
        except ValueError as exc:
            failures.append(str(exc))
            continue
        if not amd or end > stamp:
            start = end-timedelta(hours=span)
            data.append((max(start,stamp) if amd else start,end,wind))
    if failures and readings is not None:
        readings[f"{reader}_column_errors"] = failures
        if variable_intervals:
            readings[f"{reader}_variable_ends"] = variable_intervals
    if not data:
        raise ValueError(failures[0] if failures else "no usable chart columns")
    return stamp,data


if __name__=="__main__":
    for name in sys.argv[1:]:
        p=Path(name)
        try:
            issue, result = scan(p)
            print(p.stem, issue.isoformat(), " ".join(r[2] for r in result), flush=True)
        except ValueError as e:
            print(p.stem,"FAILED",e, flush=True)
