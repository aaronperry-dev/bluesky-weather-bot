#!/usr/bin/env python3
"""Rebuild stations.json for the states in config.toml. Names already in the file are kept,
so hand corrections (IEM has a few typos) survive."""
import json
import re
import time
import tomllib
from pathlib import Path

from sources import _get

HERE = Path(__file__).parent
old = json.loads((HERE / "stations.json").read_text()) if (HERE / "stations.json").exists() else {}
out = {}
for st in tomllib.loads((HERE / "config.toml").read_text())["region"]["states"]:
    for f in json.loads(_get(f"https://mesonet.agron.iastate.edu/geojson/network/{st}_ASOS.geojson"))["features"]:
        p = f["properties"]
        if p["online"]:
            name = re.sub(r"\((?:was [^)]*|asos|awos)\)|\b(?:arpt|airport)\b", " ", p["sname"], flags=re.I)
            name = re.sub(r"\s*/\s*", "/", " ".join(name.replace("_", " ").split())).strip(" -/")
            name = re.sub(r"\b(afb|nas|angb|aaf|ang|mcas)\b", lambda m: m[0].upper(), name.title() if name.isupper() else name, flags=re.I)
            name = old.get(p["sid"], {}).get("name") or name
            out[p["sid"]] = {"name": name, "state": p["state"], "tz": p["tzname"],
                             "lat": round(f["geometry"]["coordinates"][1], 3),
                             "lon": round(f["geometry"]["coordinates"][0], 3)}
    time.sleep(2)
(HERE / "stations.json").write_text(json.dumps(out, indent=0, sort_keys=True) + "\n")
print(len(out), "stations")
