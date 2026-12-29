#!/usr/bin/env python3
"""Build everything in basemap/. Run once on a computer; the bot only reads the results.

Needs numpy, Pillow and geonamescache (pip install numpy pillow geonamescache). Downloads about 400 MB.

Sources
- Elevation: AWS Terrain Tiles (USGS 3DEP, CDEM and others), https://registry.opendata.aws/terrain-tiles/
- Coast, lakes, borders, roads: Natural Earth 1:10m (public domain), https://www.naturalearthdata.com/
- Counties: us-atlas (US Census Bureau), https://github.com/topojson/us-atlas
- Towns: GeoNames (CC BY 4.0), https://www.geonames.org/

Usage: python3 tools/build_basemap.py [download folder]
"""
import io
import json
import math
import os
import sys
import tarfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "basemap"
CACHE = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "tools" / ".cache")
NE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
TILES = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{}/{}/{}.png"

# name: west, east, south, north, degrees per pixel, tile zoom. Longitudes west of 180 run past -180.
REGIONS = {
    "conus": (-126.0, -65.5, 23.6, 50.4, 0.005, 8),
    "ak": (-189.0, -128.0, 50.0, 72.0, 0.008, 8),
    "hi": (-161.5, -153.5, 18.0, 23.0, 0.004, 9),
    "ocean": (-189.0, -55.0, 5.0, 64.0, 0.025, 6),      # wide view for offshore buoys
}
DETAIL = [v for k, v in REGIONS.items() if k != "ocean"]
PAPER, WATER = (250, 250, 248), (199, 217, 232)
RAMP = [(-1, (150, 190, 130)), (150, (178, 208, 140)), (300, (214, 222, 158)), (450, (234, 220, 160)),
        (650, (222, 194, 142)), (900, (196, 160, 120)), (1200, (170, 136, 108)), (1500, (188, 176, 168)),
        (1900, (236, 234, 232))]


def get(url, name):
    p = CACHE / name
    if not p.exists():
        for n in range(5):
            try:
                with urllib.request.urlopen(url, timeout=300) as r:
                    data = r.read()
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                break
            except OSError:
                if n == 4:
                    raise
                time.sleep(2 * n + 1)
    return p


def ne(name):
    return json.loads(get(NE + name + ".geojson", name + ".json").read_text())["features"]


def tile_xy(lon, lat, z):
    n = 2 ** z
    return (lon + 180) / 360 * n, (1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2 * n


def elevation(west, east, south, north, step, z):
    """Bilinear elevation on a plain lon/lat grid."""
    W, H = round((east - west) / step), round((north - south) / step)
    lons, lats = west + (np.arange(W) + .5) * step, north - (np.arange(H) + .5) * step
    px, py = tile_xy(lons, 0.0, z)[0] * 256, tile_xy(0.0, lats, z)[1] * 256
    x0, y0, x1, y1 = int(px[0] // 256), int(py[0] // 256), int(px[-1] // 256), int(py[-1] // 256)
    n, jobs = 2 ** z, [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]

    def one(job):
        x, y = job
        p = get(TILES.format(z, x % n, y), f"tiles/{z}_{x % n}_{y}.png")
        a = np.asarray(Image.open(p).convert("RGB"), dtype=np.float32)
        return x, y, a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    m = np.zeros(((y1 - y0 + 1) * 256, (x1 - x0 + 1) * 256), np.float32)
    with ThreadPoolExecutor(16) as ex:
        for x, y, a in ex.map(one, jobs):
            m[(y - y0) * 256:(y - y0 + 1) * 256, (x - x0) * 256:(x - x0 + 1) * 256] = a
    gx, gy = px - x0 * 256 - .5, py - y0 * 256 - .5
    i, j = np.clip(gx.astype(int), 0, m.shape[1] - 2), np.clip(gy.astype(int), 0, m.shape[0] - 2)
    fx, fy = (gx - i)[None, :].astype(np.float32), (gy - j)[:, None].astype(np.float32)
    out = np.empty((H, W), np.float32)
    for a in range(0, H, 400):
        r, y = j[a:a + 400, None], fy[a:a + 400]
        out[a:a + 400] = (m[r, i] * (1 - fx) + m[r, i + 1] * fx) * (1 - y) + (m[r + 1, i] * (1 - fx) + m[r + 1, i + 1] * fx) * y
    return out


def polygons(features):
    for f in features:
        g = f["geometry"]
        if g:
            yield from (g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]])


def rasterize(polys, west, east, south, north, step):
    W, H = round((east - west) / step), round((north - south) / step)
    img = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(img)
    for poly in polys:
        for shift in ((0, -360) if west < -180 else (0,)):
            xs = [p[0] + shift for p in poly[0]]
            if max(xs) < west or min(xs) > east or max(p[1] for p in poly[0]) < south or min(p[1] for p in poly[0]) > north:
                continue
            for k, ring in enumerate(poly):
                d.polygon([((p[0] + shift - west) / step, (north - p[1]) / step) for p in ring], fill=0 if k else 255)
    return np.asarray(img) > 0


def relief(z, water, step, north, exaggerate, rows=400):
    """Shade in strips of rows, one row of overlap each side, to keep memory low."""
    out = np.empty(z.shape + (3,), np.uint8)
    for a in range(0, z.shape[0], rows):
        t, b = max(a - 1, 0), min(a + rows + 1, z.shape[0])
        out[a:a + rows] = shade(z[t:b], water[t:b], step, north - t * step, exaggerate)[a - t:a - t + rows]
    return out


def shade(z, water, step, north, exaggerate):
    """The alert email map's look: quiet gray relief and soft blue water."""
    lats = north - (np.arange(z.shape[0]) + .5) * step
    zs = np.where(water, 0, z) * exaggerate
    dzdx = np.gradient(zs, axis=1) / (step * 111320 * np.cos(np.radians(lats)))[:, None]
    dzdy = -np.gradient(zs, axis=0) / (step * 111320)
    slope, aspect = np.arctan(np.hypot(dzdx, dzdy)), np.arctan2(dzdy, -dzdx)
    alt = math.radians(45)
    hs = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(math.radians(90 - 315) - aspect)
    light = np.clip(.62 + .38 * np.clip(hs / math.sin(alt), 0, 1.15), 0, 1.08)
    ks = [k for k, _ in RAMP]
    rgb = np.stack([np.interp(z, ks, [c[i] for _, c in RAMP]) for i in range(3)], -1).astype(np.float32)
    rgb = (rgb * .65 + 255 * .35) * light[..., None]
    gray = rgb @ np.array([.299, .587, .114], np.float32)
    rgb = rgb * .2 + gray[..., None] * .8
    rgb = rgb * .58 + np.array(PAPER, np.float32) * .42
    rgb[water] = WATER
    return np.clip(rgb, 0, 255).astype(np.uint8)


def simplify(pts, tol):
    if len(pts) < 3:
        return pts
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        n = math.hypot(dx, dy)
        best, idx = 0.0, None
        for i in range(a + 1, b):
            x, y = pts[i]
            d = abs(dy * (x - x1) - dx * (y - y1)) / n if n > 1e-9 else math.hypot(x - x1, y - y1)
            if d > best:
                best, idx = d, i
        if best > tol:
            keep.add(idx)
            stack += [(a, idx), (idx, b)]
    return [pts[i] for i in sorted(keep)]


def in_scope(lon, lat):
    lon = lon - 360 if lon > 0 else lon
    return any(w <= lon <= e and s <= lat <= n for w, e, s, n, *_ in DETAIL)


def clean(line, tol):
    if line[0][0] > 0:
        line = [(p[0] - 360, p[1]) for p in line]
    if not any(in_scope(*p[:2]) for p in line):
        return None
    pts = simplify([(round(p[0], 3), round(p[1], 3)) for p in line], tol)
    return pts if len(pts) > 1 else None


def linework():
    def lines(features):
        for f in features:
            g = f["geometry"]
            if g:
                yield from (g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]])
    out = {}
    states = [f for f in ne("ne_10m_admin_1_states_provinces_lines")
              if (f["properties"].get("FEATURECLA") or f["properties"].get("featurecla") or "").startswith("Admin-1")
              and (f["properties"].get("ADM0_A3") or f["properties"].get("adm0_a3")) in ("USA", "CAN")]
    out["state"] = [c for ln in lines(states) if (c := clean(ln, .002))]
    out["international"] = [c for ln in lines(ne("ne_10m_admin_0_boundary_lines_land")) if (c := clean(ln, .002))]
    # counties: only arcs shared by two counties, so the coast is left to the relief image
    tar = tarfile.open(fileobj=io.BytesIO(get("https://registry.npmjs.org/us-atlas/-/us-atlas-3.0.1.tgz", "us-atlas.tgz").read_bytes()))
    topo = json.load(tar.extractfile("package/counties-10m.json"))
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    uses = {}

    def walk(a):
        if isinstance(a, list):
            for v in a:
                walk(v)
        else:
            uses[a if a >= 0 else ~a] = uses.get(a if a >= 0 else ~a, 0) + 1
    for g in topo["objects"]["counties"]["geometries"]:
        walk(g.get("arcs", []))
    out["county"] = []
    for i, arc in enumerate(topo["arcs"]):
        if uses.get(i, 0) < 2:
            continue
        x = y = 0
        pts = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            pts.append((x * sx + tx, y * sy + ty))
        if (c := clean(pts, .003)):
            out["county"].append(c)
    roads = {}
    for f in ne("ne_10m_roads"):
        p, route = f["properties"], str(f["properties"].get("name") or "").strip()
        if p.get("level") == "Interstate" and p.get("sov_a3") == "USA" and route.isdigit():
            for ln in lines([f]):
                if (c := clean(ln, .003)):
                    roads.setdefault(route, []).append(c)
    out["interstate"] = roads
    return out


def towns():
    import geonamescache
    out = []
    for c in geonamescache.GeonamesCache(min_city_population=1000).get_cities().values():
        lon, lat, pop = c["longitude"], c["latitude"], c["population"]
        if c["countrycode"] in ("US", "CA", "MX") and in_scope(lon, lat) and (c["countrycode"] == "US" or pop > 20000):
            out.append([c["name"].replace(" (village)", ""), round(lon - 360 if lon > 0 else lon, 3), round(lat, 3), pop])
    return sorted(out, key=lambda t: -t[3])


def towns_ocean():
    """Bigger towns of every country around the offshore map."""
    import geonamescache
    w, e, s, n, *_ = REGIONS["ocean"]
    out = []
    for c in geonamescache.GeonamesCache(min_city_population=1000).get_cities().values():
        lon, lat, pop = c["longitude"], c["latitude"], c["population"]
        lon = lon - 360 if lon > 0 else lon
        if w < lon < e and s < lat < n and (pop > 15000 or c["countrycode"] in ("US", "BM", "PR", "VI") and pop > (2000 if lat > 50 else 8000)):
            name = "Bermuda" if c["countrycode"] == "BM" else c["name"]
            out.append([name, round(lon, 3), round(lat, 3), pop])
    return sorted(out, key=lambda t: -t[3])


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(exist_ok=True)
    land = list(polygons(ne("ne_10m_land"))) + list(polygons(ne("ne_10m_minor_islands")))
    lakes = list(polygons(ne("ne_10m_lakes"))) + list(polygons(ne("ne_10m_lakes_north_america")))
    meta = {"regions": {}}
    for name, (w, e, s, n, step, z) in REGIONS.items():
        el = elevation(w, e, s, n, step, z)
        water = ~rasterize(land, w, e, s, n, step) | rasterize(lakes, w, e, s, n, step)
        Image.fromarray(relief(el, water, step, n, 6 if name == "ocean" else 2.2)).save(OUT / f"relief_{name}.jpg", quality=86, optimize=True)
        meta["regions"][name] = {"west": w, "east": e, "south": s, "north": n, "step": step}
        print(name, flush=True)
    lines = linework()
    (OUT / "lines.json").write_text(json.dumps(lines, separators=(",", ":")))
    (OUT / "towns.json").write_text(json.dumps(towns(), separators=(",", ":"), ensure_ascii=False))
    (OUT / "towns_ocean.json").write_text(json.dumps(towns_ocean(), separators=(",", ":"), ensure_ascii=False))
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1))
    for p in sorted(OUT.iterdir()):
        print(p.name, p.stat().st_size)


if __name__ == "__main__":
    main()
