"""Fetch raw METAR/SPECI reports.

AWC cache: one small file with the current report from every station. Used for the frequent scans.
IEM: every report including SPECIs, 10 states per request. Used to catch up when a run starts, and as backup.
"""
import csv
import gzip
import io
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from metar import parse

IEM = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
AWC = "https://aviationweather.gov/data/cache/metars.cache.csv.gz"
UA = "wx-extremes-bot (GitHub Actions; github.com/aaronperry-dev)"


def _get(url, tries=3):
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if n == tries - 1 or (isinstance(e, urllib.error.HTTPError) and e.code not in (429, 500, 502, 503, 504)):
                raise
            time.sleep(15 * (n + 1))


def iem_url(states, hours=None, start=None, end=None):
    q = [("network", f"{s}_ASOS") for s in states]
    q += [("data", "metar"), ("tz", "UTC"), ("format", "onlycomma"), ("latlon", "no"),
          ("report_type", 3), ("report_type", 4)]
    q += [("hours", hours)] if hours else [("sts", f"{start:%Y-%m-%dT%H:%MZ}"), ("ets", f"{end:%Y-%m-%dT%H:%MZ}")]
    return IEM + "?" + urllib.parse.urlencode(q)


def read_iem(text, stations):
    out = []
    if not text.startswith("station,"):
        raise ValueError(f"unexpected IEM reply: {text[:80]!r}")
    for r in csv.DictReader(io.StringIO(text)):
        if r["station"] in stations and r["metar"] not in ("M", "", None):
            t = datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
            out.append(parse(r["metar"], r["station"], t))
    return out


def ob_time(ddhhmm, now):
    """DDHHMM to the most recent matching datetime."""
    for back in range(3):
        d = now + timedelta(hours=1) - timedelta(days=back)
        if d.day == int(ddhhmm[:2]):
            return d.replace(hour=int(ddhhmm[2:4]), minute=int(ddhhmm[4:6]), second=0, microsecond=0)
    return None


REPORT = re.compile(r"^(?:(?:METAR|SPECI) )?(?:COR )?([A-Z][A-Z0-9]{3}) (\d{6})Z ")


def read_awc(text, stations, now):
    """Finds the raw report in each row by its shape, so column order does not matter."""
    out = []
    for row in csv.reader(io.StringIO(text)):
        m = next((m for c in row[:4] if (m := REPORT.match(c))), None)
        if not m:
            continue
        icao, t = m[1], ob_time(m[2], now)
        sid = icao[1:] if icao[0] == "K" and icao[1:] in stations else icao
        if sid in stations and t:
            out.append(parse(m.string, sid, t))
    return out


def awc(stations, now):
    obs = read_awc(gzip.decompress(_get(AWC)).decode("utf-8", "replace"), stations, now)
    new = {o.id for o in obs if now - o.time < timedelta(hours=2)}
    if len(new) < len(stations) * 0.4:
        raise ValueError(f"AWC file has recent reports from only {len(new)} of {len(stations)} stations")
    return obs


def _iem(states, stations, **window):
    """All states, 10 per request (IEM's limit), spaced out to respect its rate limit."""
    out, failed = [], 0
    for i in range(0, len(states), 10):
        if i:
            time.sleep(6)
        try:
            out += read_iem(_get(iem_url(states[i:i + 10], **window)).decode(), stations)
        except Exception as e:
            failed += 1
            print(f"IEM failed for {' '.join(states[i:i + 10])}: {e}", flush=True)
    if failed and not out:
        raise RuntimeError("IEM returned nothing")
    return out


def current(states, stations, now, catch_up):
    """catch_up: get every report from the past 4 h instead of only the latest ones."""
    if catch_up:
        try:
            return _iem(states, stations, hours=4), "IEM"
        except Exception as e:
            print(f"{e}; using AWC")
            return awc(stations, now), "AWC"
    try:
        return awc(stations, now), "AWC"
    except Exception as e:
        print(f"AWC failed ({e}); using IEM")
        return _iem(states, stations, hours=1), "IEM"


def archive(states, stations, start, end):
    return _iem(states, stations, start=start, end=end)
