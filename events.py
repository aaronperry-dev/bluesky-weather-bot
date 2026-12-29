"""Turn observations into postable events. No network, no posting."""
import math
from dataclasses import dataclass, field
from statistics import median
from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

from metar import MPH, codes

COMPASS = "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split()
# Lower posts first when a scan finds more than the cap allows.
PRIORITY = {k: i for i, k in enumerate((
    "tornado", "volcanic_ash", "blizzard", "thundersnow", "thunder_ice", "aurora", "gust", "waves", "marine_gust", "hail", "snow_rate",
    "blizzard_ob", "ice", "dust_storm", "heavy_rain", "low_pressure", "pressure_change", "heavy_snow", "smoke",
    "wind_chill", "cold", "heat"))}


@dataclass
class Event:
    kind: str
    ob: object
    value: float      # bigger always means more extreme
    time: datetime
    head: str         # what happened, first words of the post and title of the image
    label: str        # short value for the map marker
    detail: str = ""  # goes before the time on the second line
    facts: list = field(default_factory=list)   # extra (LABEL, value) pairs for the image

    @property
    def key(self):
        return f"{self.kind}:{self.ob.id}"


def compass(deg):
    return COMPASS[round(deg / 22.5) % 16]


# Imperial first, then metric. Wind uses knots in parentheses, to match the raw report.
def mph(kt):
    return f"{kt * MPH:.0f} mph"


def wind(kt):
    return f"{mph(kt)} ({kt} kt)"


def temp(f):
    return f"{f:.0f}°F ({(f - 32) / 1.8:.0f}°C)"


def inhg(mb, fmt=".2f"):
    return f"{mb / 33.8639:{fmt}} inHg"


def clock(t, tz):
    loc = t.astimezone(ZoneInfo(tz))
    return f"{loc.strftime('%I').lstrip('0')}:{loc:%M %p %Z} ({t:%H%M}Z)"


def is_snow(w):
    return ("SN" in w or "SG" in w) and "DR" not in w and not w.startswith("VC")


def wind_chill(t, v):
    return 35.74 + 0.6215 * t - 35.75 * v ** 0.16 + 0.4275 * t * v ** 0.16


def top_wind(ob, cfg):
    """Best trustworthy gust in a report: (kt, direction, time) or None."""
    q, alpine = cfg["quality"], cfg["stations"].get(ob.id, {}).get("alpine")
    ok = lambda kt: alpine or kt <= q["max_wind"]
    best = None
    if ob.gust and ok(ob.gust) and (alpine or ob.gust - (ob.wind or 0) <= q["max_gust_spread"]):
        best = ob.gust, ob.wdir, ob.time
    if ob.wind and ok(ob.wind) and (best is None or ob.wind > best[0]):
        best = ob.wind, ob.wdir, ob.time
    if ob.pk_wind and ok(ob.pk_wind) and (best is None or ob.pk_wind >= best[0]):
        best = ob.pk_wind, ob.pk_dir, ob.pk_time
    return best


def hour_bin(t):
    """Clock hour as an integer; a :53 METAR belongs to the following hour."""
    return int((t + timedelta(minutes=10)).timestamp() // 3600)


# precipitation and fog
WET = {"DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "UP", "FG"}
DUST = {"DS", "SS", "DU", "SA"}


def _wind_text(ob):
    knots = f"{ob.wind}{f'G{ob.gust}' if ob.gust else ''} kt"
    return f"{mph(ob.wind)}{f' gusting {mph(ob.gust)}' if ob.gust else ''} ({knots})"


def _storm(ob):
    """Wind and visibility, as post text and as image facts."""
    return f"Wind {_wind_text(ob)}, vis {ob.vis_text} mi, {' '.join(ob.wx)}", \
        [("GUST" if ob.gust else "WIND", mph(ob.max_wind)), ("VIS", f"{ob.vis_text} mi")]


def limit(sid, kind, cfg):
    """Station threshold, else state threshold, else national."""
    st, state = cfg["stations"].get(sid, {}), cfg["states"].get(cfg["state_of"].get(sid), {})
    return st.get(kind, state.get(kind, cfg["events"][kind]["value"]))


def detect(ob, cfg):
    """All single-report events in one observation."""
    ev, st = cfg["events"], cfg["stations"].get(ob.id, {})
    skip = st.get("skip", [])
    on = lambda k: ev[k]["enabled"] and k not in skip
    lim = lambda k: limit(ob.id, k, cfg)
    out = []

    def add(kind, value, head, label, detail="", facts=(), t=None):
        out.append(Event(kind, ob, value, t or ob.time, head, label, detail, list(facts)))

    if on("gust") and (w := top_wind(ob, cfg)) and w[0] >= lim("gust"):
        d = compass(w[1]) if w[1] is not None else ""
        what = "wind gust" if ob.gust or ob.pk_wind else "sustained wind"
        add("gust", w[0], f"{wind(w[0])} {what}", mph(w[0]), f"From {d}" if d else "",
            [("FROM", d)] if d else [], w[2])

    if on("blizzard") and ev["blizzard"]["post_first_ob"] and blizzard_ob(ob, cfg):
        text, facts = _storm(ob)
        # "Conditions" is one report. "Criteria met" is kept for 3 hours or more, in blizzard_runs().
        add("blizzard_ob", 1, "Blizzard conditions", "Blizzard conditions", text, facts)

    if on("tornado"):
        m = re.search(r"\b(TORNADO|WATERSPOUT|FUNNEL CLOUD)\b", ob.remarks)
        if m or any("FC" in w and not w.startswith("VC") for w in ob.wx):
            name = m[1].lower() if m else ("tornado or waterspout" if "+FC" in ob.wx else "funnel cloud")
            add("tornado", 1, f"{name.capitalize()} reported", name.capitalize())

    if on("hail") and any("GR" in w for w in ob.wx):
        m = re.search(r"\bGR (LESS THAN )?(\d(?: \d/\d)?|\d/\d)\b", ob.remarks)
        size = f"{'<' if m[1] else ''}{m[2]} in " if m else ""
        add("hail", 1, f"{size}hail".capitalize(), f"{size}hail".capitalize())

    snow = [w for w in ob.wx if is_snow(w)]
    if on("thundersnow") and snow and any("TS" in w and not w.startswith("VC") for w in ob.wx):
        vis = ob.vis_text or "?"
        add("thundersnow", 1, "Thundersnow", "Thundersnow", f"{' '.join(ob.wx)}, vis {vis} mi", [("VIS", f"{vis} mi")])

    wx = {c for w in ob.wx for c in codes(w)}
    if on("thunder_ice") and "TS" in wx and not snow and ob.temp_f is not None and ob.temp_f <= 40:
        ice = "sleet" if "PL" in wx else "freezing rain" if "FZ" in wx and "RA" in wx else ""
        if ice:
            add("thunder_ice", 1, f"Thunder with {ice}", f"Thunder + {ice}", f"{' '.join(ob.wx)}, {temp(ob.temp_f)}",
                [("AIR", f"{ob.temp_f:.0f}°F")])

    if on("volcanic_ash") and "VA" in wx:
        vis = f"vis {ob.vis_text} mi" if ob.vis is not None else ""
        add("volcanic_ash", 1, "Volcanic ash reported", "Volcanic ash", ", ".join(x for x in (" ".join(ob.wx), vis) if x),
            [("VIS", f"{ob.vis_text} mi")] if vis else [])

    if on("aurora") and (m := re.search(r"\bAURBO\b( (?:OHD|OVHD))?", ob.remarks)):
        vis = f"vis {ob.vis_text} mi" if ob.vis is not None else ""
        text = ", ".join(x for x in ("overhead" if m[1] else "", vis) if x)
        add("aurora", 1, "Aurora borealis reported", "Aurora borealis", text[:1].upper() + text[1:],
            ([("SKY", "Overhead")] if m[1] else []) + ([("VIS", f"{ob.vis_text} mi")] if vis else []))

    # Fog, rain or snow could be what is cutting visibility, so these need to be the only cause reported.
    if ob.vis is not None and not wx & WET:
        seen = f"{ob.vis_text} mi ({max(ob.vis, 0) * 1.609:.1f} km) visibility in"
        facts = [("VIS", f"{ob.vis_text} mi")]
        gust = f"Wind {_wind_text(ob)}" if ob.wind else ""
        # Automated stations report smoke, dust and haze all as HZ. Strong wind points to dust.
        dusty, windy = wx & DUST, ob.max_wind >= ev["dust_storm"]["haze_wind"]
        hz = "HZ" in wx and ev["smoke"]["haze"] and ob.temp_f is not None and ob.temp_f >= ev["smoke"]["haze_min_temp"]
        # Nearly saturated air means fog; visibility jumping up to 3+ miles means a sensor problem or a passing puff.
        jumpy = re.search(r"\bVIS [M\d/ ]+V(\d+)", ob.remarks)
        hz = hz and (ob.spread_c is None or ob.spread_c >= 3) and not (jumpy and int(jumpy[1]) >= 3)
        auto = " AUTO " in ob.raw
        if dusty or (hz and windy and "FU" not in wx):
            if on("dust_storm") and ob.vis <= lim("dust_storm"):
                what = "dust" if wx & {"DS", "DU"} else "sand"
                what = f"a {what} storm" if wx & {"DS", "SS"} else f"blowing {what}" if "BL" in wx and dusty else \
                    what if dusty else "haze or dust"
                add("dust_storm", -ob.vis, f"{seen} {what}", f"{ob.vis_text} mi vis", gust,
                    facts + ([("GUST" if ob.gust else "WIND", mph(ob.max_wind))] if ob.wind else []))
        elif on("smoke") and ob.vis <= lim("smoke") and ("FU" in wx or hz):
            what = "smoke" if "FU" in wx else "haze or smoke" if auto else "haze"
            add("smoke", -ob.vis, f"{seen} {what}", f"{ob.vis_text} mi vis", " ".join(ob.wx), facts)

    if on("snow_rate") and ob.snincr and ob.snincr[0] >= lim("snow_rate"):
        rate, depth = ob.snincr
        add("snow_rate", rate, f"{rate} in ({rate * 2.54:.0f} cm) of snow in one hour", f"{rate} in/hr",
            f"{depth} in ({depth * 2.54:.0f} cm) on the ground",
            [("DEPTH", f"{depth} in")])

    if on("heavy_snow") and ob.vis is not None and ob.vis <= lim("heavy_snow") \
            and any(w.startswith("+") for w in snow):
        add("heavy_snow", 1, "Heavy snow", "Heavy snow", f"{' '.join(ob.wx)}, vis {ob.vis_text} mi", [("VIS", f"{ob.vis_text} mi")])

    if on("ice") and ob.ice and ob.temp_f is not None and ob.temp_f <= 34:
        hrs, amt = max(ob.ice, key=lambda x: x[1])
        if amt >= lim("ice") and amt <= cfg["quality"]["max_hourly_ice"] * hrs \
                and any(x in w for w in ob.wx for x in ("RA", "DZ", "PL", "UP")):
            add("ice", amt, f"{amt:.2f} in ({amt * 25.4:.0f} mm) of ice in {hrs} h", f"{amt:.2f} in ice")

    # A stuck gauge reports big totals in dry or drizzly weather, so real rain must be falling too.
    raining = any("RA" in w and (not w.startswith("-") or "TS" in w) for w in ob.wx)
    if on("heavy_rain") and ob.precip_1h and raining \
            and lim("heavy_rain") <= ob.precip_1h <= cfg["quality"]["max_hourly_precip"]:
        # P is the total since the last :5x METAR, so a SPECI covers under an hour.
        add("heavy_rain", ob.precip_1h, f"{ob.precip_1h:.2f} in ({ob.precip_1h * 25.4:.0f} mm) of rain within an hour", f"{ob.precip_1h:.2f} in")

    if on("low_pressure") and ob.slp and ob.slp <= lim("low_pressure"):
        add("low_pressure", -ob.slp, f"{inhg(ob.slp)} ({ob.slp:.1f} mb) sea-level pressure", inhg(ob.slp))

    if on("pressure_change") and ob.tendency and abs(ob.tendency) >= lim("pressure_change"):
        add("pressure_change", abs(ob.tendency),
            f"{inhg(abs(ob.tendency))} ({abs(ob.tendency):.1f} mb) pressure {'rise' if ob.tendency > 0 else 'fall'} in 3 h",
            inhg(ob.tendency, "+.2f"))

    if ob.temp_f is not None:
        if on("cold") and ob.temp_f <= lim("cold"):
            add("cold", -ob.temp_f, f"{temp(ob.temp_f)} temperature", f"{ob.temp_f:.0f}°F")
        if on("heat") and ob.temp_f >= lim("heat"):
            add("heat", ob.temp_f, f"{temp(ob.temp_f)} temperature", f"{ob.temp_f:.0f}°F")
        if on("wind_chill") and ob.wind and ob.wind * MPH >= 3 and ob.temp_f <= 50:
            wc = wind_chill(ob.temp_f, ob.wind * MPH)
            if wc <= lim("wind_chill"):
                add("wind_chill", -wc, f"{temp(wc)} wind chill", f"{wc:.0f}°F",
                    f"Air {temp(ob.temp_f)}, sustained wind {wind(ob.wind)}",
                    [("AIR", f"{ob.temp_f:.0f}°F"), ("WIND", mph(ob.wind))])
    return out


def blizzard_ob(ob, cfg):
    b, q = cfg["events"]["blizzard"], cfg["quality"]
    if ob.vis is None or ob.vis > b["visibility"] or not any(is_snow(w) for w in ob.wx):
        return False
    gust = ob.gust or 0
    if gust > q["max_wind"] or gust - (ob.wind or 0) > q["max_gust_spread"]:
        gust = 0
    # ASOS reports whole knots; 30 kt is 34.5 mph, which rounds to the 35 mph criterion.
    return round(max(ob.wind or 0, gust) * MPH) >= b["wind_mph"]


def blizzard_runs(obs, cfg, state):
    """Track qualifying reports across scans; return blizzards that have lasted long enough.

    Every clock hour of the run needs a qualifying report, and first-to-last qualifying report
    must span at least verify_hours of real time.
    """
    b = cfg["events"]["blizzard"]
    if not b["enabled"]:
        return []
    hours = state.setdefault("blizzard_hours", {})      # station -> {clock hour: first report}
    latest = {}
    for ob in obs:
        if "blizzard" in cfg["stations"].get(ob.id, {}).get("skip", []) or not blizzard_ob(ob, cfg):
            continue
        got, h, t = hours.setdefault(ob.id, {}), str(hour_bin(ob.time)), ob.time.isoformat()
        got[h] = min(got.get(h, t), t)
        if ob.id not in latest or ob.time > latest[ob.id].time:
            latest[ob.id] = ob
    out = []
    for sid, ob in latest.items():
        h = hour_bin(ob.time)
        while str(h - 1) in hours[sid]:
            h -= 1
        start = datetime.fromisoformat(hours[sid][str(h)])
        n = int((ob.time - start).total_seconds() // 3600)
        if n >= b["verify_hours"]:
            text, facts = _storm(ob)
            out.append(Event("blizzard", ob, n, ob.time, f"Blizzard criteria met, {n}+ hours", "Blizzard criteria met",
                             f"Since {start:%H%M}Z. Latest: {text}", facts))
    return out


def murky(obs, state):
    """Remember when each station had smoke or haze with visibility of 3 miles or less."""
    seen = state.setdefault("murky", {})
    for o in obs:
        if o.vis is not None and o.vis <= 3 and {"HZ", "FU"} & {c for w in o.wx for c in codes(w)}:
            t = o.time.isoformat()
            if t not in seen.setdefault(o.id, []):
                seen[o.id].append(t)
    return seen


def lasting(event, seen):
    """A report with only HZ needs a second one 15 min to 2 h apart; a single one is often a sensor blip."""
    if event.kind not in ("smoke", "dust_storm") or (DUST | {"FU"}) & {c for w in event.ob.wx for c in codes(w)}:
        return True
    return any(timedelta(minutes=15) <= abs(event.time - datetime.fromisoformat(t)) <= timedelta(hours=2)
               for t in seen.get(event.ob.id, []))


def rule(kind, cfg):
    return cfg["events"]["blizzard" if kind == "blizzard_ob" else kind]


def miles(a, b):
    lon = (a["lon"] - b["lon"] + 180) % 360 - 180
    return 69.1 * math.hypot(a["lat"] - b["lat"], lon * math.cos(math.radians((a["lat"] + b["lat"]) / 2)))


def beats(event, last, r):
    """Is this far enough past an earlier post, in time or in strength?"""
    if event.time - datetime.fromisoformat(last["time"]) >= timedelta(hours=r["cooldown"]):
        return True
    return "step" in r and event.kind != "blizzard_ob" and event.value >= last["value"] + r["step"]


def fresh(event, cfg, state, places=None):
    """Has this not been covered by an earlier post, from this station or (if the event has a spacing) one nearby?"""
    past, r = state.setdefault("last", {}), rule(event.kind, cfg)
    if event.key in past and not beats(event, past[event.key], r):
        return False
    if places and r.get("spacing_miles"):
        here = places[event.ob.id]
        for key, last in past.items():
            kind, sid = key.split(":", 1)
            if kind == event.kind and sid != event.ob.id and sid in places \
                    and miles(here, places[sid]) < r["spacing_miles"] and not beats(event, last, r):
                return False
    return True


def temp_ok(ob, obs, cfg, stations):
    """Compare with the median of nearby stations. Too few neighbors: accept."""
    q, here = cfg["quality"], stations.get(ob.id)
    if cfg["stations"].get(ob.id, {}).get("alpine") or not here or "lat" not in here:
        return True
    near = {}
    for o in obs:
        s = stations.get(o.id)
        if o.id == ob.id or o.temp_f is None or not s or abs(s["lat"] - here["lat"]) > 2 \
                or abs(o.time - ob.time) > timedelta(minutes=75):
            continue
        dx = (s["lon"] - here["lon"]) * math.cos(math.radians(here["lat"]))
        if 111.2 * math.hypot(dx, s["lat"] - here["lat"]) <= q["neighbor_km"]:
            near[o.id] = o.temp_f
    return len(near) < 3 or abs(ob.temp_f - median(near.values())) <= q["max_temp_departure"]


def find(obs, now, cfg, state, stations, extra=()):
    """Postable events for this scan, most significant first. Does not mark them posted.

    stations: every place an event can come from. extra: events found elsewhere (buoys).
    """
    oldest = now - timedelta(minutes=cfg["posting"]["max_age_minutes"])
    obs = [o for o in obs if o.time <= now + timedelta(minutes=10) and o.id not in cfg["region"]["exclude"]]
    best, seen = {}, murky(obs, state)
    for e in [e for o in obs for e in detect(o, cfg)] + blizzard_runs(obs, cfg, state) + list(extra):
        if e.time < oldest or not lasting(e, seen):
            continue
        cur = best.get(e.key)
        # Highest value wins; on a tie, the earliest report.
        if cur is None or (e.value, -e.time.timestamp()) > (cur.value, -cur.time.timestamp()):
            best[e.key] = e
    new = [e for e in best.values() if fresh(e, cfg, state, stations)]
    new = [e for e in new if e.kind not in ("cold", "heat", "wind_chill") or temp_ok(e.ob, obs, cfg, stations)]
    # A blizzard that has met the 3-hour criteria says everything these would.
    verified = {e.ob.id for e in new if e.kind == "blizzard"}
    bz_ob = {e.ob.id for e in new if e.kind == "blizzard_ob"} | verified
    new = [e for e in new if not (e.kind == "blizzard_ob" and e.ob.id in verified)
           and not (e.kind == "heavy_snow" and e.ob.id in bz_ob)]
    # Within one scan, only the strongest report of an area counts for events with a spacing.
    out, sofar = [], {"last": {}}
    for e in sorted(new, key=lambda e: (PRIORITY[e.kind], -e.value)):
        if fresh(e, cfg, sofar, stations):
            out.append(e)
            sofar["last"][e.key] = {"value": e.value, "time": e.time.isoformat()}
    return out


def mark(event, state):
    rec = {"value": event.value, "time": event.time.isoformat()}
    state.setdefault("last", {})[event.key] = rec
    if event.kind == "blizzard":          # implies the first-ob and heavy-snow posts
        state["last"][f"blizzard_ob:{event.ob.id}"] = {**rec, "value": 1}
    if event.kind in ("blizzard", "blizzard_ob"):
        state["last"][f"heavy_snow:{event.ob.id}"] = {**rec, "value": 1}


def prune(state, now):
    cut = (now - timedelta(hours=48)).isoformat()
    state["last"] = {k: v for k, v in state.get("last", {}).items() if v["time"] >= cut}
    old = hour_bin(now) - 48
    bz = {k: {h: t for h, t in v.items() if int(h) >= old} for k, v in state.get("blizzard_hours", {}).items()}
    state["blizzard_hours"] = {k: v for k, v in bz.items() if v}
    recent = (now - timedelta(hours=5)).isoformat()
    state["murky"] = {k: t for k, v in state.get("murky", {}).items() if (t := [x for x in v if x >= recent])}
    for k in ("gusts", "summary_day"):      # left over from the removed daily summary
        state.pop(k, None)
    day = (now - timedelta(hours=24)).isoformat()
    for k in ("post_times", "minor_times"):
        state[k] = [t for t in state.get(k, []) if t >= day]


def where(s):
    return s.get("place") or f"{s['name']}, {s['state']}"


def render(event, stations, cfg):
    """Post text: headline, details and time, then the raw report. At most 300 characters."""
    ob, s = event.ob, stations[event.ob.id]
    title = f"{event.head}: {where(s)} ({'buoy ' if s.get('type') == 'buoy' else ''}{ob.id})"
    when = clock(event.time, s["tz"])
    texts = [f"{title}\n{event.detail + ' at ' if event.detail else 'At '}{when}", f"{title}\nAt {when}", title]
    for head in texts:                  # shorten our own words before touching the report
        if len(head) + 2 + len(ob.raw) <= 300:
            return f"{head}\n\n{ob.raw}"
    room = 300 - len(title) - 2
    return f"{title}\n\n{ob.raw[:room - 1].rsplit(' ', 1)[0]}…"


def alt_text(event, stations):
    s = stations[event.ob.id]
    return (f"Map centered on {where(s)}, marked {event.label}. {event.head}"
            f"{', ' + event.detail if event.detail else ''}, {clock(event.time, s['tz'])}. Raw report: {event.ob.raw}")
