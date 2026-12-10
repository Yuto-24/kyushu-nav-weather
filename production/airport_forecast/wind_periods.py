"""Overlay published aerodrome winds using their explicit validity intervals."""
from dataclasses import dataclass
from datetime import date, datetime
from math import cos, isfinite, radians, sin

from .forecast import AIRPORTS, JST, KNOTS_PER_MPS, format_wind


@dataclass(frozen=True)
class WindPeriod:
    airport: str
    issue_time: datetime
    start: datetime
    end: datetime
    direction_true: float
    speed_kt: float

    def __post_init__(self):
        if self.airport not in AIRPORTS or any(
            t.utcoffset() is None for t in (self.issue_time, self.start, self.end)
        ):
            raise ValueError("expected a supported airport and explicit timezones")
        if not self.start < self.end:
            raise ValueError("invalid validity period")
        if not (isfinite(self.direction_true) and 0 <= self.direction_true <= 360
                and isfinite(self.speed_kt) and 0 <= self.speed_kt <= 99):
            raise ValueError("invalid forecast wind")

    def vector(self):
        angle = radians(self.direction_true)
        mps = self.speed_kt / float(KNOTS_PER_MPS)
        return -mps * sin(angle), -mps * cos(angle)


def overlay_winds(payload, periods):
    """Apply the in-range official wind; leave non-covered MSM cells unchanged."""
    day = date.fromisoformat(payload["date_jst"])
    rows = []
    periods = tuple(periods)
    for row in payload["forecasts"]:
        valid = datetime.combine(day, datetime.strptime(row["time"], "%H%M").time(), JST)
        candidates = [p for p in periods if p.airport == row["airport"] and p.start <= valid < p.end]
        if not candidates:
            rows.append(row)
            continue
        latest = max(p.issue_time for p in candidates)
        matched = {p for p in candidates if p.issue_time == latest}
        if len(matched) != 1:
            raise ValueError("overlapping validity periods in one bulletin")
        p = matched.pop()
        u, v = p.vector()
        wind = format_wind(row["airport"], p.direction_true, p.speed_kt, u=u, v=v)
        rows.append(dict(row, **wind, wind_source="aerodrome_forecast",
                         wind_issue_time=p.issue_time.isoformat(),
                         wind_valid_from=p.start.isoformat(), wind_valid_to=p.end.isoformat()))
    return dict(payload, forecasts=rows)
