"""NDBC buoys and C-MAN stations: fetch reports and turn them into events.

Uses NDBC's hourly files, which hold every report. The simpler latest_obs.txt keeps only the newest line per station,
and that often has no wave height because waves are sent less often than wind.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from events import Event, compass, limit, wind
from metar import MPH

URL = "https://www.ndbc.noaa.gov/data/hourly2/hour_{:02d}.txt"
KT, FT = 1.943844, 3.28084


@dataclass
class Buoy:
    id: str
    time: datetime
    raw: str = ""
    wdir: int | None = None
    wind: float | None = None      # kt
    gust: float | None = None      # kt
    waves: float | None = None     # significant wave height, ft
    period: float | None = None    # dominant period, s
    wave_dir: int | None = None

    @property
    def icao(self):
        return self.id


# column in the file -> label and unit in the post's data line, most useful first
SHOW = [("WVHT", "m"), ("DPD", "s"), ("APD", "s"), ("MWD", "°"), ("WDIR", "°"), ("WSPD", "m/s"), ("GST", "m/s"),
        ("PRES", "hPa"), ("ATMP", "°C"), ("WTMP", "°C")]


def read(text, stations):
    """Columns are found by name. Units in the file are metric."""
    lines = text.splitlines()
    if not lines or not lines[0].startswith("#STN"):
        raise ValueError(f"unexpected NDBC reply: {text[:80]!r}")
    cols, out = lines[0].lstrip("#").split(), []
    for ln in lines[1:]:
        r = ln.split()
        if ln.startswith("#") or len(r) != len(cols) or r[0].upper() not in stations:
            continue
        v = {c: x for c, x in zip(cols[6:], r[6:]) if x != "MM"}
        try:
            t = datetime(*map(int, r[1:6]), tzinfo=timezone.utc)
            num = lambda c, k=1: float(v[c]) * k if c in v else None
            deg = lambda c: int(v[c]) if c in v else None
            raw = f"NDBC {r[0].upper()} {t:%d%H%M}Z " + ", ".join(f"{c} {v[c]}{'' if u == '°' else ' '}{u}" for c, u in SHOW if c in v)
            out.append(Buoy(r[0].upper(), t, raw, deg("WDIR"), num("WSPD", KT), num("GST", KT),
                            num("WVHT", FT), num("DPD"), deg("MWD")))
        except ValueError:
            continue                         # one garbled line
    return out


class Feed:
    """Keeps the past few hours, so each check only downloads the two newest hourly files."""

    def __init__(self, stations, get):
        self.stations, self.get, self.obs, self.last = stations, get, {}, None

    def update(self, now, every_minutes):
        if self.last and now - self.last < timedelta(minutes=every_minutes, seconds=-30):
            return list(self.obs.values())
        for back in range(2 if self.last else 5):
            t = now - timedelta(hours=back)
            for b in read(self.get(URL.format(t.hour)).decode("utf-8", "replace"), self.stations):
                self.obs[b.id, b.time] = b
        # The files also hold yesterday's reports from the same hour.
        self.obs = {k: b for k, b in self.obs.items() if timedelta(minutes=-10) <= now - b.time <= timedelta(hours=5)}
        self.last = now
        return list(self.obs.values())


def confirmed(b, reports, field, q):
    """Another report from the same station has to roughly agree; a lone spike is usually a bad sensor."""
    v = getattr(b, field)
    for o in reports:
        x, gap = getattr(o, field), abs(o.time - b.time)
        # Waves are repeated in the next line or two, so an agreeing report must come from a new measurement.
        far = gap >= timedelta(minutes=25) if field == "waves" else gap > timedelta(0)
        if x and far and gap <= timedelta(hours=2) and x >= v * q["confirm_ratio"]:
            return True
    return False


def detect(b, reports, cfg):
    """Events in one report. reports: everything recent from the same station."""
    q, out = cfg["buoys"], []
    ev = cfg["events"]
    if ev["waves"]["enabled"] and b.waves and limit(b.id, "waves", cfg) <= round(b.waves, 1) <= q["max_waves"]:
        # The period is often sent a few minutes after the height.
        per = b.period or next((o.period for o in reports if o.period and o.waves == b.waves
                                and abs(o.time - b.time) <= timedelta(minutes=15)), None)
        steep = per and b.waves / FT / (1.56 * per ** 2) > 0.08      # taller than waves of that period can stand
        if not steep and confirmed(b, reports, "waves", q):
            d = f"from {compass(b.wave_dir)}" if b.wave_dir is not None else ""
            text = ", ".join(x for x in (f"{per:.0f}-second period" if per else "", d) if x)
            facts = ([("PERIOD", f"{per:.0f} s")] if per else []) + ([("FROM", compass(b.wave_dir))] if d else [])
            out.append(Event("waves", b, b.waves, b.time, f"{b.waves:.0f} ft ({b.waves / FT:.1f} m) significant wave height",
                             f"{b.waves:.0f} ft waves", text[:1].upper() + text[1:], facts))
    kt = round(b.gust) if b.gust else 0
    if ev["marine_gust"]["enabled"] and limit(b.id, "marine_gust", cfg) <= kt <= q["max_gust"] \
            and b.gust - (b.wind or 0) <= cfg["quality"]["max_gust_spread"] and confirmed(b, reports, "gust", q):
        d = compass(b.wdir) if b.wdir is not None else ""
        out.append(Event("marine_gust", b, kt, b.time, f"{wind(kt)} wind gust", f"{kt * MPH:.0f} mph",
                         f"From {d}" if d else "", [("FROM", d)] if d else []))
    return out


def find(obs, cfg):
    by = {}
    for b in obs:
        by.setdefault(b.id, []).append(b)
    return [e for b in obs for e in detect(b, by[b.id], cfg)]
