#!/usr/bin/env python3
"""Rebuild stations.json for the states in config.toml. Names already in the file are kept,
so hand corrections (IEM has a few typos) survive."""
import json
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
            name = " ".join(p["sname"].replace("/", " / ").split())
            name = old.get(p["sid"], {}).get("name") or (name.title() if name.isupper() else name)
            out[p["sid"]] = {"name": name, "state": p["state"], "tz": p["tzname"]}
    time.sleep(5)
(HERE / "stations.json").write_text(json.dumps(out, indent=0, sort_keys=True) + "\n")
print(len(out), "stations")
