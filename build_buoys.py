#!/usr/bin/env python3
"""Rebuild buoys.json from NDBC's station list: US moored buoys plus NDBC's own coastal (C-MAN) stations.
Names already in the file are kept, so hand corrections survive."""
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from sources import _get

HERE = Path(__file__).parent
FILE = HERE / "buoys.json"
US = ("NDBC Meteorological/Ocean", "IOOS Partners")
WATERS = {"41": "Atlantic", "44": "Atlantic", "42": "Gulf and Caribbean", "45": "Great Lakes", "51": "Hawaii"}
SMALL = {"of", "the", "and", "off"}
KEEP = {"NE", "NW", "SE", "SW", "NNE", "ENE", "ESE", "SSE", "SSW", "WSW", "WNW", "NNW", "NM", "US", "USA", "II", "III", "OOI", "WFS", "TABS", "FRF", "FRF,",
        "CHL", "USACE", "AFB", "WHOTS", "PWS"}

def title(s):
    """Tidy ALL CAPS words; leave mixed-case names, state codes and short IDs alone."""
    words = s.split()
    if sum(w.isupper() and len(w) > 2 for w in words) == 0:
        return s
    return " ".join(w if w in KEEP or not w.isupper() or re.search(r"\d", w) or (len(w) == 2 and i and words[i - 1].endswith(","))
                    else w.lower() if w.lower() in SMALL and i else w.title().replace("'S", "'s") for i, w in enumerate(words))


def names(s):
    """(short name for the map, full place for the post)"""
    # drop trailing IDs and notes in parentheses, closed or not
    s = re.sub(r"\s*\([^)]*\)?\s*$", "", " ".join(s.split())).strip(" -,.")
    s = re.sub(r"^(?:Buoy [A-Z]\d\d|C\d\d|GB\d+|ATW\d+) - |OOI Pioneer - ", "", s, flags=re.I)
    s = re.sub(r"\bWest NW\b", "WNW", s)
    m = re.match(r"^(.*?)[\s\-,(]*\b(\d+(?:\.\d+)?)\s*NM\b\s*(.*?)\)?$", s, re.I)
    if m and " of " in m[3].lower():
        where = title(re.sub(r"\s*,\s*", ", ", m[3]))
        head, of, rest = re.split(r"( of )", where, maxsplit=1, flags=re.I)
        if len(head) > 3:                    # "East of", but leave "NNE of"
            head = head.lower()
        return title(m[1].strip(" -,")), f"{m[2]} NM {head} of {rest}"
    s = title(s)
    return s, s


def main():
    old = json.loads(FILE.read_text()) if FILE.exists() else {}
    airports = json.loads((HERE / "stations.json").read_text())
    out = {}
    for el in ET.fromstring(_get("https://www.ndbc.noaa.gov/activestations.xml")):
        s = el.attrib
        lat, lon, sid = float(s["lat"]), float(s["lon"]), s["id"].upper()
        lon = lon - 360 if lon > 172 else lon
        if not (s["pgm"] in US and s["type"] == "buoy" or s["pgm"] == US[0] and s["type"] == "fixed") \
                or not (-187 < lon < -57 and 7 < lat < 63) or s.get("dart") == "y":
            continue
        near = min(airports.values(), key=lambda a: math.hypot(a["lat"] - lat, ((a["lon"] - 360 if a["lon"] > 0 else a["lon"]) - lon)
                                                               * math.cos(math.radians(lat))))
        name, place = names(s["name"])
        out[sid] = {"name": name, "place": place, "waters": WATERS.get(sid[:2], "Pacific" if sid[:2].isdigit() else "Coast"),
                    "type": s["type"], "tz": "America/Puerto_Rico" if lon > -68.5 and lat < 24 else near["tz"], "lat": round(lat, 3), "lon": round(lon, 3)}
        out[sid].update({k: old[sid][k] for k in ("name", "place") if k in old.get(sid, {})})
    FILE.write_text(json.dumps(out, indent=0, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print(len(out), "buoys and coastal stations")


if __name__ == "__main__":
    main()
