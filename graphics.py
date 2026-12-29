"""Location map images, in the style of the NWS GYX alert email graphics.

Needs Pillow. The caller posts text only if anything here fails.
"""
import json
import math
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
MAPS = HERE / "basemap"
CREDIT = "Extreme Weather Bot (@extremewxbot.bsky.social)"

# Layout in 640 x 480 units, drawn at 4x and shrunk to 2x (1280 x 960)
WIDTH, HEADER_H, MAP_H, FOOTER_H = 640, 64, 392, 24
S, OUT = 4, 2
LAT_SPAN = 1.9               # degrees of latitude shown; map_height_degrees in config.toml overrides it
OCEAN_SPAN = 4.5             # the offshore background is coarse, so never zoom in closer than this on it
MAX_BYTES = 950_000          # Bluesky's image limit is 1 MB

COUNTY, STATE, ROAD = (140, 140, 140, 120), (100, 100, 104), (150, 112, 92)
TEXT, TOWN, HALO = (28, 30, 34), (60, 64, 72), (255, 255, 255)
HEADER_BG, HEADER_TEXT, MUTED = (27, 34, 45), (244, 246, 248), (150, 160, 175)
FOOTER_BG, FOOTER_TEXT = (244, 245, 247), (105, 110, 120)

SKIP_TOWNS = {"The Bronx", "Bronx", "Brooklyn", "Queens", "Manhattan", "Staten Island"}
GUSTS = [(50, (240, 160, 30)), (58, (232, 97, 28)), (65, (205, 33, 42)), (75, (178, 32, 140)), (100, (96, 40, 160))]
WAVES = [(0, (20, 125, 150)), (25, (24, 90, 170)), (35, (90, 50, 165))]          # ft
COLORS = {"aurora": (18, 135, 95), "thunder_ice": (150, 50, 170), "volcanic_ash": (88, 88, 96), "smoke": (128, 92, 66), "dust_storm": (182, 112, 40),
          "blizzard": (214, 60, 130), "blizzard_ob": (214, 60, 130), "thundersnow": (124, 58, 190),
          "snow_rate": (70, 90, 205), "heavy_snow": (70, 90, 205), "ice": (150, 50, 170), "tornado": (205, 20, 30),
          "hail": (30, 140, 90), "heavy_rain": (20, 125, 70), "low_pressure": (95, 75, 60),
          "pressure_change": (95, 75, 60), "cold": (30, 100, 200), "wind_chill": (30, 100, 200), "heat": (200, 40, 40)}


def gust_color(kt, scale=GUSTS):
    return next((c for lo, c in reversed(scale) if kt >= lo), scale[0][1])


@lru_cache(None)
def font(size, weight="Regular"):
    return ImageFont.truetype(str(HERE / "fonts" / f"Inter-{weight}.otf"), round(size * S))


@lru_cache(None)
def data(name):
    return json.loads((MAPS / name).read_text(encoding="utf-8"))


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def grow(b, by):
    return b[0] - by, b[1] - by, b[2] + by, b[3] + by


def fits(box, taken, size, gap):
    return box[0] >= gap and box[1] >= gap and box[2] <= size[0] - gap and box[3] <= size[1] - gap \
        and not any(overlaps(grow(box, gap), t) for t in taken)


def place(draw, text, f, x, y, r, taken, size, gap=3 * S):
    """First clear spot around a dot, or None: (x, y, anchor, box)."""
    o, k = r + 2 * gap, .7
    for tx, ty, a in ((x + o, y, "lm"), (x - o, y, "rm"), (x, y - o, "md"), (x, y + o, "ma"),
                      (x + o * k, y - o * k, "ld"), (x + o * k, y + o * k, "la"),
                      (x - o * k, y - o * k, "rd"), (x - o * k, y + o * k, "ra")):
        box = draw.textbbox((tx, ty), text, font=f, anchor=a)
        if fits(box, taken, size, gap):
            return tx, ty, a, box
    return None


def shield(route, h):
    """Interstate shield: white rim, red band, blue field, white numerals."""
    k = 3
    H, W = h * k, int(h * k * (.9 if len(route) < 3 else 1.12))

    def outline(w, t, dx=0, dy=0):
        half = [(.5, .07), (.7, .06), (.86, .01), (.95, .02), (1, .1), (1, .5), (.97, .66), (.88, .8), (.7, .92), (.5, 1)]
        return [(dx + x * w, dy + y * t) for x, y in half + [(1 - x, y) for x, y in reversed(half[1:-1])]]
    img = Image.new("RGBA", (W, H))
    d = ImageDraw.Draw(img)
    d.polygon(outline(W - 1, H - 1), fill=(255, 255, 255, 255), outline=(150, 160, 178, 255), width=k)
    rim = int(H * .09)
    mask = Image.new("L", (W, H))
    ImageDraw.Draw(mask).polygon(outline(W - 2 * rim, H - 2 * rim, rim, rim), fill=255)
    field = Image.new("RGBA", (W, H), (45, 100, 196, 255))
    fd = ImageDraw.Draw(field)
    band = rim + int(H * .2)
    fd.rectangle([0, 0, W, band], fill=(221, 70, 78, 255))
    fd.rectangle([0, band, W, band + int(H * .05)], fill=(255, 255, 255, 255))
    f = ImageFont.truetype(str(HERE / "fonts" / "Inter-Bold.otf"), int(H * (.46 if len(route) < 3 else .4)))
    fd.text((W / 2, H * .57), route, font=f, fill="white", anchor="mm")
    img.paste(field, (0, 0), mask)
    return img.resize((W // k, H // k), Image.LANCZOS)


def frame(img, title, color, right, facts, scale_px=None, miles=None):
    """Header band, color stripe, map and footer band."""
    W, HH, FH = WIDTH * S, HEADER_H * S, FOOTER_H * S
    out = Image.new("RGB", (W, HH + img.height + FH), FOOTER_BG)
    out.paste(img, (0, HH))
    d = ImageDraw.Draw(out)
    d.rectangle([0, 0, W, HH], fill=HEADER_BG)
    d.rectangle([0, HH - 4 * S, W, HH], fill=color)
    x0, base = 16 * S, 26 * S
    d.text((x0, base), title, font=font(19, "SemiBold"), fill=HEADER_TEXT, anchor="ls")
    d.text((W - x0, base), right, font=font(10.5, "Medium"), fill=MUTED, anchor="rs")
    for size in (11.5, 11, 10.5, 10, 9.5, 9, 8.5):
        kf, vf = font(size * .74, "SemiBold"), font(size, "Medium")
        widths = [d.textlength(k, font=kf) + 5 * S + d.textlength(v, font=vf) for k, v in facts]
        if sum(widths) + 18 * S * (len(facts) - 1) <= W - 2 * x0:
            break
    x = x0
    for (k, v), w in zip(facts, widths):
        d.text((x, 46 * S), k, font=kf, fill=MUTED, anchor="ls")
        d.text((x + d.textlength(k, font=kf) + 5 * S, 46 * S), v, font=vf, fill=HEADER_TEXT, anchor="ls")
        x += w + 18 * S
    fy = HH + img.height
    d.line([0, fy, W, fy], fill=(214, 216, 220), width=S)
    y, x = fy + FH / 2, x0
    if scale_px:
        for a, b, fill in ((0, .5, TOWN), (.5, 1, "white")):
            d.rectangle([x + scale_px * a, y - 2 * S, x + scale_px * b, y + 2 * S], fill=fill, outline=TOWN, width=S // 2)
        d.text((x + scale_px + 6 * S, y), f"{miles} mi", font=font(9.5, "Medium"), fill=FOOTER_TEXT, anchor="lm")
    d.text((W - x0, y), CREDIT, font=font(10), fill=FOOTER_TEXT, anchor="rm")
    d.rectangle([0, 0, W - 1, out.height - 1], outline=(190, 192, 196), width=S)
    return encode(out.resize((WIDTH * OUT, out.height * OUT // S), Image.LANCZOS))


def encode(img):
    """(bytes, width, height), as the best JPEG that fits Bluesky's limit."""
    for q in (92, 88, 84, 78, 70, 60):
        buf = BytesIO()
        img.save(buf, "JPEG", quality=q, optimize=True, subsampling=0)
        if buf.tell() <= MAX_BYTES:
            break
    return buf.getvalue(), img.width, img.height


def region_for(lon, lat):
    for name, m in data("meta.json")["regions"].items():
        if m["west"] <= lon <= m["east"] and m["south"] <= lat <= m["north"]:
            return name, m
    raise ValueError(f"no basemap at {lat}, {lon}")


def offshore_view(lon, lat):
    """(degrees of latitude to show, region, its details): wide enough that a known town is in view."""
    cos, wide = math.cos(math.radians(lat)), WIDTH / MAP_H
    need = min(max(abs(t[2] - lat), abs(t[1] - lon) * cos / wide) for t in data("towns_ocean.json"))
    span = max(LAT_SPAN, 2.5 * need)
    m = data("meta.json")["regions"]
    for name in ("conus", "ak", "hi"):
        r, dlon = m[name], span * wide / cos
        if span <= OCEAN_SPAN and r["west"] <= lon - dlon / 2 and lon + dlon / 2 <= r["east"] \
                and r["south"] <= lat - span / 2 and lat + span / 2 <= r["north"]:
            return span, name, r
    return min(max(span, OCEAN_SPAN), 24), "ocean", m["ocean"]


def pill(d, x, y, text, color, f, taken, size, r):
    """Value label in the event color, above the marker, or below or beside it near an edge."""
    b = d.textbbox((0, 0), text, font=f, anchor="mm")
    w, h = (b[2] - b[0]) / 2 + 8 * S, (b[3] - b[1]) / 2 + 5 * S
    for cx, cy in ((x, y - r - h - 7 * S), (x, y + r + h + 7 * S), (x + r + w + 7 * S, y), (x - r - w - 7 * S, y)):
        box = cx - w, cy - h, cx + w, cy + h
        if fits(box, taken, size, 2 * S):
            break
    d.rounded_rectangle(box, radius=h, fill=color, outline="white", width=int(1.5 * S))
    d.text((cx, cy), text, font=f, fill="white", anchor="mm")
    taken.append(box)


def location_map(station, title, value, color, facts, right):
    """Map centered on one station. station: dict with name, lat, lon."""
    lat, lon = station["lat"], station["lon"]
    lon = lon - 360 if lon > 0 else lon
    marine = "waters" in station         # buoys and coastal stations
    span, name, m = offshore_view(lon, lat) if marine else (LAT_SPAN, *region_for(lon, lat))
    wide = span > OCEAN_SPAN - .01       # too much ground for counties and highways
    W, H = size = WIDTH * S, MAP_H * S
    cos = math.cos(math.radians(lat))
    dlon = span * WIDTH / MAP_H / cos
    west, north = lon - dlon / 2, lat + span / 2
    east, south = west + dlon, north - span
    xy = lambda p: ((p[0] - west) / dlon * W, (north - p[1]) / span * H)
    seen = lambda ln: max(p[0] for p in ln) >= west and min(p[0] for p in ln) <= east \
        and max(p[1] for p in ln) >= south and min(p[1] for p in ln) <= north

    relief = Image.open(MAPS / f"relief_{name}.jpg")
    st = m["step"]
    img = relief.transform(size, Image.Transform.EXTENT, ((west - m["west"]) / st, (m["north"] - north) / st,
                           (east - m["west"]) / st, (m["north"] - south) / st), Image.BICUBIC, fillcolor=(199, 217, 232))
    lines = data("lines.json")
    layer = Image.new("RGBA", size)
    ld = ImageDraw.Draw(layer)
    for ln in [] if wide else lines["county"]:
        if seen(ln):
            ld.line([xy(p) for p in ln], fill=COUNTY, width=S)
    img.paste(layer, (0, 0), layer)
    d = ImageDraw.Draw(img)
    for kind, width in (("state", 1.5), ("international", 2)):
        for ln in lines[kind]:
            if seen(ln):
                d.line([xy(p) for p in ln], fill=STATE, width=int(width * S), joint="curve")
    roads = {}
    for route, parts in ({} if wide else lines["interstate"]).items():
        for ln in parts:
            if seen(ln):
                pts = [xy(p) for p in ln]
                d.line(pts, fill=ROAD, width=int(1.5 * S), joint="curve")
                roads.setdefault(route, []).extend(p for p in pts if 0 < p[0] < W and 0 < p[1] < H)

    x, y, r = W / 2, H / 2, 7 * S
    taken = [(x - r, y - r, x + r, y + r)]
    pill(d, x, y, value, color, font(17, "Bold"), taken, size, r)
    bold = font(13.5, "SemiBold")
    home = place(d, station["name"], bold, x, y, r, taken, size) or (x + r + 5 * S, y, "lm", (0, 0, 0, 0))
    taken.append(home[3])
    # Towns, biggest first, spaced out so the labels spread over the whole map
    dots = [(x, y)]

    def towns(lo, hi, limit):
        for town, tlon, tlat, pop in data("towns_ocean.json" if marine and name == "ocean" else "towns.json"):
            if len(dots) > limit or pop < lo:
                break
            if pop >= hi or not (west < tlon < east and south < tlat < north) or town in SKIP_TOWNS \
                    or (not marine and town.lower() in station["name"].lower()):
                continue
            tx, ty = xy((tlon, tlat))
            if min(math.hypot(tx - a, ty - b) for a, b in dots) < 42 * S:
                continue
            f, dot = font(11, "Medium" if pop > 40000 else "Regular"), 2 * S
            spot = fits((tx - dot, ty - dot, tx + dot, ty + dot), taken, size, 2 * S) and \
                place(d, town, f, tx, ty, dot, taken, size, 2 * S)
            if not spot:
                continue
            d.ellipse([tx - dot, ty - dot, tx + dot, ty + dot], fill=TOWN, outline=HALO, width=S // 2)
            d.text(spot[:2], town, font=f, fill=TOWN, anchor=spot[2], stroke_width=S, stroke_fill=HALO)
            taken.extend([spot[3], (tx - dot, ty - dot, tx + dot, ty + dot)])
            dots.append((tx, ty))

    towns(90_000, 1e9, 12)
    spurs = 0
    for route, pts in sorted(roads.items(), key=lambda kv: -len(kv[1])):
        if len(pts) < 2 or (len(route) > 2 and spurs >= 2):
            continue
        spurs += len(route) > 2
        icon = shield(route, 17 * S)
        mx, my = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        for px, py in sorted(pts, key=lambda p: (p[0] - mx) ** 2 + (p[1] - my) ** 2):
            box = px - icon.width / 2, py - icon.height / 2, px + icon.width / 2, py + icon.height / 2
            if fits(box, taken, size, 3 * S):
                taken.append(box)
                img.paste(icon, (int(box[0]), int(box[1])), icon)
                break
    towns(0, 90_000, 26)
    d.ellipse([x - r, y - r, x + r, y + r], fill=color, outline="white", width=2 * S)
    d.ellipse([x - r / 2.6, y - r / 2.6, x + r / 2.6, y + r / 2.6], fill="white")
    d.text(home[:2], station["name"], font=bold, fill=TEXT, anchor=home[2], stroke_width=int(1.3 * S), stroke_fill=HALO)

    per_px = dlon * 69.17 * cos / W
    miles = max(n for n in (1, 2, 5, 10, 25, 50, 100, 200, 500) if n / per_px <= 110 * S)
    return frame(img, title, color, right, facts, miles / per_px, miles)


def event_image(event, stations, clock):
    """(jpeg bytes, width, height) for one event."""
    ob, s = event.ob, stations[event.ob.id]
    color = gust_color(event.value) if event.kind in ("gust", "marine_gust") else \
        gust_color(event.value, WAVES) if event.kind == "waves" else COLORS[event.kind]
    facts = [("BUOY" if s.get("type") == "buoy" else "STATION", s.get("place") or f"{s['name']}, {s['state']}"), ("OBSERVED", clock)] + event.facts
    return location_map(s, event.head[0].upper() + event.head[1:], event.label, color, facts, ob.icao or ob.id)
