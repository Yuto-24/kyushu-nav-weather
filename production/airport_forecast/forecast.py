"""Airport-forecast kernel. Takes station-interpolated hourly MSM surface data."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from math import atan2, degrees, hypot, isclose, isfinite, radians, sin, cos

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
PA_PER_INHG = Decimal("3386.389")
KNOTS_PER_MPS = Decimal(3600) / Decimal(1852)
# AIP Japan AD 2.12 (true bearings), AD 2.19 (ILS).
AIRPORTS = {
 "RJFM": (("09", 85.18), ("27", 265.18), "27"),
 "RJFK": (("16", 150.0), ("34", 330.0), "34"),
 "RJFU": (("14", 138.0), ("32", 318.0), "32"),
 "RJFT": (("07", 64.58), ("25", 244.58), "07"),
 "RJFG": (("13", 122.91), ("31", 302.91), "31"),
 "RJFO": (("01", 0.0), ("19", 180.0), "01"),
 "RJFS": (("11", 99.25), ("29", 279.25), "29"),
}

# User-approved approximation for the seven Kyushu airports.
VAR_WEST_DEG = 10

def hours(day: date):
    return [datetime.combine(day, time(h), JST) for h in range(9, 18)]

def surface_urls(run: datetime, day: date):
    """Return files covering any requested hour; a run can cover only part of the day."""
    if run.utcoffset() is None:
        raise ValueError("run needs a timezone")
    run = run.astimezone(UTC)
    if run.hour % 3 or run.minute or run.second or run.microsecond:
        raise ValueError("not a standard MSM initial time")
    relative = [int((valid-run).total_seconds() / 3600) for valid in hours(day)]
    ranges = ((0,15),(16,33),(34,39))
    if run.hour % 6 == 0:
        ranges += ((40,51),(52,78))
    output = []
    for h in relative:
        span = next((ab for ab in ranges if ab[0] <= h <= ab[1]), None)
        if span is not None and span not in output:
            output.append(span)
    base = 'https://database.rish.kyoto-u.ac.jp/arch/jmadata/data/gpv/original'
    return tuple(f'{base}/{run:%Y/%m/%d}/Z__C_RJTD_{run:%Y%m%d%H%M%S}_MSM_GPV_Rjp_Lsurf_FH{a:02d}-{b:02d}_grib2.bin' for a,b in output)

def half_up(x):
    return int(Decimal(str(x)).quantize(Decimal(1),rounding=ROUND_HALF_UP))

def encode_wind(airport, *, u, v):
    if not all(isfinite(x) for x in (u,v)):
        raise ValueError("missing or invalid surface wind")
    return format_wind(airport, degrees(atan2(-u,-v)) % 360,
                       Decimal(str(hypot(u,v))) * KNOTS_PER_MPS, u=u, v=v)

def format_wind(airport, direction_true, speed_kt, *, u, v):
    speed = half_up(speed_kt)
    magnetic = (Decimal(str(direction_true)) + VAR_WEST_DEG) % 360
    direction = (10 * half_up(magnetic / 10)) % 360
    a,b,prefer = AIRPORTS[airport]
    def head(runway):
        angle=radians(runway[1])
        return -u*sin(angle)-v*cos(angle)
    p,q=head(a),head(b)
    rw = prefer if speed == 0 or isclose(p,q,abs_tol=1e-9) else (a[0] if p>q else b[0])
    if speed>99:
        raise ValueError("wind speed does not fit two digits")
    wind = f'{direction or 360:03d}{speed:02d}' if speed else '00000'
    return dict(rwy=rw, wind=wind)

def encode_cell(airport, valid, *, u, v, temp_k, mslp_pa):
    if not all(isfinite(x) and x > 0 for x in (temp_k,mslp_pa)):
        raise ValueError("missing or invalid surface field")
    qnh = half_up(100 * Decimal(str(mslp_pa)) / PA_PER_INHG)
    if not 1000 <= qnh <= 9999:
        raise ValueError("QNH does not fit four digits")
    return dict(airport=airport, time=valid.astimezone(JST).strftime('%H%M'),
                **encode_wind(airport,u=u,v=v), temp=half_up(Decimal(str(temp_k))-Decimal("273.15")), qnh=f'{qnh:04d}')

def make_payload(day, run, sample):
    valid_hours = {t for t in hours(day) if 0 <= (t-run).total_seconds()/3600 <= (78 if run.astimezone(UTC).hour % 6 == 0 else 39)}
    permitted = {(airport,t) for airport in AIRPORTS for t in valid_hours}
    if not set(sample) <= permitted:
        raise ValueError("sample includes an unexpected airport, hour, or model lead")
    if not surface_urls(run,day) and sample:
        raise ValueError("run does not cover any eligible hours")
    run_text = run.astimezone(UTC).isoformat().replace('+00:00','Z')
    return dict(date_jst=day.isoformat(),
                forecasts=[dict(encode_cell(airport,t,**sample[(airport,t)]), model_run_utc=run_text)
                           for airport in AIRPORTS for t in hours(day) if (airport,t) in sample])

def merge_payloads(day, *snapshots):
    """Staged merge: keep only the freshest available record for each airport/time."""
    date_text=day.isoformat()
    rows={}
    for snap in snapshots:
        if snap["date_jst"] != date_text:
            raise ValueError("mixed target dates")
        for r in snap["forecasts"]:
            k=(r["airport"],r["time"])
            if k not in rows or r["model_run_utc"] >= rows[k]["model_run_utc"]:
                rows[k]=r
    return dict(date_jst=date_text, forecasts=list(rows.values()))
