"""Decode the parts of a US METAR/SPECI that the bot cares about."""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

WIND = re.compile(r"^(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?KT$")
WX = re.compile(r"^(?:[-+]|VC)?(?:TS)?(?:MI|PR|BC|DR|BL|SH|FZ)?(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|"
                r"BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)*$")
MPH = 1.150779


def codes(token):
    """'+TSRAGR' -> ['TS', 'RA', 'GR']. Vicinity (VC) groups are not at the station, so they give nothing."""
    t = token.lstrip("+-")
    return [] if t.startswith("VC") else [t[i:i + 2] for i in range(0, len(t), 2)]


@dataclass
class Ob:
    id: str
    time: datetime
    raw: str
    icao: str = ""
    wdir: int | None = None
    wind: int | None = None
    gust: int | None = None
    pk_dir: int | None = None
    pk_wind: int | None = None
    pk_time: datetime | None = None
    vis: float | None = None
    vis_text: str = ""
    wx: list = field(default_factory=list)
    temp_f: float | None = None
    spread_c: int | None = None       # temperature minus dew point
    slp: float | None = None
    tendency: float | None = None     # mb / 3 h, signed
    precip_1h: float | None = None
    ice: list = field(default_factory=list)   # (hours, inches)
    snincr: tuple | None = None       # (past hour, depth)
    remarks: str = ""

    @property
    def max_wind(self):
        return max(self.wind or 0, self.gust or 0)


def _vis(tokens, i):
    t = tokens[i]
    if i + 1 < len(tokens) and re.fullmatch(r"\d{1,2}", t) and re.fullmatch(r"\d/\d{1,2}SM", tokens[i + 1]):
        n, d = tokens[i + 1][:-2].split("/")
        return int(t) + int(n) / int(d), f"{t} {n}/{d}"
    m = re.fullmatch(r"([MP]?)(\d{1,2})(?:/(\d{1,2}))?SM", t)
    if not m or m[3] == "0":
        return None
    val = int(m[2]) / int(m[3] or 1)
    text = m[2] + (f"/{m[3]}" if m[3] else "")
    if m[1] == "M":
        return val - 0.01, "<" + text
    return val, (">" if m[1] == "P" else "") + text


def _peak_time(txt, ob_time):
    """PK WND time is HHMM, or MM within the current hour's cycle."""
    if len(txt) == 4:
        h, mi = int(txt[:2]), int(txt[2:])
    elif len(txt) == 2:
        h, mi = ob_time.hour, int(txt)
    else:
        return None
    if h > 23 or mi > 59:
        return None
    t = ob_time.replace(hour=h, minute=mi, second=0)
    if t > ob_time:
        t -= timedelta(days=1) if len(txt) == 4 else timedelta(hours=1)
    return t if ob_time - t <= timedelta(hours=2) else None


def parse(raw, sid, time):
    raw = re.sub(r"^(METAR|SPECI)\s+", "", " ".join(raw.split())).rstrip("=")
    body, _, rmk = raw.partition(" RMK")
    ob = Ob(id=sid, time=time, raw=raw, remarks=rmk.strip())
    tok = body.split()
    if tok:
        ob.icao = tok[0]
    for i, t in enumerate(tok[1:], 1):
        if (m := WIND.match(t)):
            ob.wdir = None if m[1] == "VRB" else int(m[1])
            ob.wind, ob.gust = int(m[2]), int(m[3]) if m[3] else None
        elif ob.vis is None and (v := _vis(tok, i)):
            ob.vis, ob.vis_text = v
        elif t == "0000" and ob.vis is None:
            ob.vis, ob.vis_text = 0.0, "0"
        elif (m := re.fullmatch(r"(M?)(\d{2})/(?:(M?)(\d{2}))?", t)):
            c = int(m[2]) * (-1 if m[1] else 1)
            ob.temp_f = c * 1.8 + 32
            if m[4]:
                ob.spread_c = c - int(m[4]) * (-1 if m[3] else 1)
        elif t not in ("AUTO", "COR") and len(t) >= 2 and WX.match(t):
            ob.wx.append(t)
        elif (m := re.fullmatch(r"A(\d{4})", t)):
            altim_mb = int(m[1]) / 100 * 33.8639
            if (s := re.search(r"\bSLP(\d{3})\b", rmk)):
                x = int(s[1]) / 10
                ob.slp = min((900 + x, 1000 + x), key=lambda p: abs(p - altim_mb))
                if abs(ob.slp - altim_mb) > 25:
                    ob.slp = None
    r = ob.remarks
    if (m := re.search(r"\bPK WND (\d{3})(\d{2,3})/(\d{2,4})\b", r)):
        pt = _peak_time(m[3], time)
        if pt:
            ob.pk_dir, ob.pk_wind, ob.pk_time = int(m[1]), int(m[2]), pt
    if (m := re.search(r"\bT([01])(\d{3})(?:[01]\d{3})?\b", r)):
        ob.temp_f = int(m[2]) / 10 * (-1 if m[1] == "1" else 1) * 1.8 + 32
    if (m := re.search(r"(?:^|\s)5([0-8])(\d{3})(?=\s|$)", r)) and m[2] != "999":
        ob.tendency = int(m[2]) / 10 * (1 if int(m[1]) <= 3 else -1)
    if (m := re.search(r"\bP(\d{4})\b", r)):
        ob.precip_1h = int(m[1]) / 100
    ob.ice = [(int(h), int(a) / 100) for h, a in re.findall(r"\bI([136])(\d{3})\b", r)]
    if (m := re.search(r"\bSNINCR (\d{1,2})/(\d{1,3})\b", r)):
        ob.snincr = int(m[1]), int(m[2])
    return ob
