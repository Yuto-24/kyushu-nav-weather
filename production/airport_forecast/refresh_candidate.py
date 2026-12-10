"""Produce a staged airport-forecast refresh; publishing is deliberately separate."""
from datetime import datetime, time, timedelta

from .forecast import JST, merge_payloads
from .wind_periods import WindPeriod, overlay_winds

CHECK_MINUTES=20

def target_date(now):
    if now.utcoffset() is None:
        raise ValueError("refresh time needs timezone")
    jst=now.astimezone(JST)
    return jst.date()+(timedelta(days=1) if jst.time()>=time(15) else timedelta())

def refresh(as_of, previous_charts, msm_snapshots, *, refresh_input=None):
    if refresh_input is None:
        from .jma_images import refresh_charts
        refresh_input = refresh_charts
    day=target_date(as_of)
    charts,issues=refresh_input(previous_charts,as_of)
    rows=[]
    for chart in charts.values():
        for p in chart["periods"]:
            rows.append(WindPeriod(p["airport"],datetime.fromisoformat(p["issue_time"]),
                                   datetime.fromisoformat(p["start"]),datetime.fromisoformat(p["end"]),
                                   p["direction_true"],p["speed_kt"]))
    # This accepts mixed runs and incomplete days; a chart cannot manufacture
    # temperature or pressure when no applicable MSM sample was acquired.
    merged=merge_payloads(day,*msm_snapshots)
    return overlay_winds(merged,rows),charts,issues

