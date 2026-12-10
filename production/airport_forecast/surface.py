"""Decode the fields required by the airport forecast, allowing the usable part of a run."""
import numpy as np
from .forecast import UTC, hours, make_payload

# AIP AD 2.2 aerodrome reference points, in decimal degrees.
POINTS = {
    "RJFM": (31.8772222222,131.4486111111), "RJFK": (31.8033333333,130.7194444444),
    "RJFU": (32.9169444444,129.9136111111), "RJFT": (32.8372222222,130.8552777778),
    "RJFG": (30.6050000000,130.9916666667), "RJFO": (33.4794444444,131.7372222222),
    "RJFS": (33.1497222222,130.3022222222),
}

def sample_grid(latitudes, longitudes, values, points):
    """Bilinear interpolation on the regular surface grid, without extrapolation."""
    latitudes, longitudes = np.asarray(latitudes), np.asarray(longitudes)
    values = np.ma.asarray(values, dtype=float).filled(np.nan)
    if latitudes.shape != longitudes.shape or latitudes.shape != values.shape or values.ndim != 2:
        raise ValueError("unrecognized MSM grid dimensions")
    y,x = latitudes[:,0], longitudes[0,:]
    if not np.allclose(latitudes,y[:,None]) or not np.allclose(longitudes,x[None,:]):
        raise ValueError("not a regular latitude/longitude grid")
    if y[-1]<y[0]:
        y,values=y[::-1],values[::-1,:]
    if x[-1]<x[0]:
        x,values=x[::-1],values[:,::-1]
    if not (len(x)>1 and len(y)>1 and np.all(np.diff(x)>0) and np.all(np.diff(y)>0)):
        raise ValueError("invalid grid")
    result={}
    for station,(lat,lon) in points.items():
        if not (y[0]<=lat<=y[-1] and x[0]<=lon<=x[-1]):
            raise ValueError(f"{station} outside MSM grid")
        iy=int(np.clip(np.searchsorted(y,lat)-1,0,len(y)-2))
        ix=int(np.clip(np.searchsorted(x,lon)-1,0,len(x)-2))
        fy,fx=(lat-y[iy])/(y[iy+1]-y[iy]),(lon-x[ix])/(x[ix+1]-x[ix])
        corners=values[iy:iy+2,ix:ix+2]
        if not np.isfinite(corners).all():
            raise ValueError(f"{station} has missing corners")
        result[station]=float(np.array([1-fy,fy]) @ corners @ np.array([1-fx,fx]))
    return result

def to_utc(t):
    return t.replace(tzinfo=UTC) if t.utcoffset() is None else t.astimezone(UTC)

def field(message):
    category=(message.discipline,message.parameterCategory,message.parameterNumber)
    level=message.typeOfLevel
    units=str(message.units)
    if category==(0,3,1) and level=="meanSea" and units=="Pa":
        return "mslp_pa"
    if level!="heightAboveGround":
        return None
    if category==(0,0,0) and units=="K" and (message.level in (1.5,2) or
            (message.valid_key("scaledValueOfFirstFixedSurface") and message.valid_key("scaleFactorOfFirstFixedSurface") and
             message["scaledValueOfFirstFixedSurface"] == 15 and message["scaleFactorOfFirstFixedSurface"] == 1)):
        return "temp_k"
    if message.level==10 and units in ("m s**-1","m s-1","m/s"):
        return {(0,2,2):"u",(0,2,3):"v"}.get(category)
    return None

def forecast_from_records(records, run, day, points=POINTS):
    expected={h.astimezone(UTC) for h in hours(day)}
    samples={}
    seen=set()
    for record in records:
        valid=to_utc(record.validDate)
        if valid not in expected:
            continue
        key=field(record)
        if not key:
            continue
        if key in {"u","v"} and record.valid_key("uvRelativeToGrid") and record["uvRelativeToGrid"] != 0:
            raise ValueError("expected earth-relative surface wind")
        if to_utc(record.analDate)!=to_utc(run) or (valid,key) in seen:
            raise ValueError("wrong run or duplicate surface record")
        seen.add((valid,key))
        values=sample_grid(*record.latlons(),record.values,points)
        for airport,value in values.items():
            samples.setdefault((airport,valid),{})[key]=value
    complete={k:v for k,v in samples.items() if set(v)=={"u","v","temp_k","mslp_pa"}}
    return make_payload(day,run,complete)

def forecast_from_grib(paths, run, day):
    import pygrib
    def messages():
        for path in paths:
            handle=pygrib.open(str(path))
            try:
                yield from handle
            finally:
                handle.close()
    return forecast_from_records(messages(),run,day)
