"""Fetch raw METAR/SPECI reports. IEM first (every report), AWC as backup (latest per station)."""
import csv
import gzip
import io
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


def read_awc(text, stations, now):
    rows = list(csv.reader(io.StringIO(text)))
    head = next((i for i, r in enumerate(rows) if "raw_text" in r), None)
    if head is None:
        raise ValueError("unexpected AWC file")
    col, out = rows[head].index("raw_text"), []
    for r in rows[head + 1:]:
        tok = [t for t in r[col].split() if t not in ("METAR", "SPECI", "COR")] if len(r) > col else []
        if len(tok) < 3 or len(tok[1]) != 7 or not tok[1][:6].isdigit():
            continue
        sid = tok[0][1:] if tok[0][0] == "K" and tok[0][1:] in stations else tok[0]
        if sid in stations and (t := ob_time(tok[1], now)):
            out.append(parse(r[col], sid, t))
    return out


def current(states, stations, hours, now):
    try:
        return read_iem(_get(iem_url(states, hours=hours)).decode(), stations), "IEM"
    except Exception as e:
        print(f"IEM failed ({e}); trying AWC")
    return read_awc(gzip.decompress(_get(AWC)).decode(), stations, now), "AWC"


def archive(states, stations, start, end):
    return read_iem(_get(iem_url(states, start=start, end=end)).decode(), stations)
