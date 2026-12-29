import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import bot
import buoys
import events
import graphics
import sources
from bluesky import Bluesky, LoginError
from metar import parse

CFG = bot.load_config()
CFG["events"]["heavy_snow"]["enabled"] = True
ST = json.loads((Path(bot.HERE) / "stations.json").read_text())
U = timezone.utc
MVY = ("KMVY 281905Z 07031G51KT 1 3/4SM R24/6000VP6000FT RA BR OVC005 11/11 A2950 "
       "RMK AO2 PK WND 05051/1903 P0001 T01110106 $")


def ob(raw, sid="BOS", t=datetime(2026, 1, 15, 12, 54, tzinfo=U)):
    return parse(raw, sid, t)


def kinds(raw, sid="BOS"):
    return {e.kind: e for e in events.detect(ob(raw, sid), CFG)}


def test_reference_report():
    o = parse(MVY, "MVY", datetime(2026, 12, 28, 19, 5, tzinfo=U))
    e, = events.detect(o, CFG)
    text = events.render(e, ST, CFG)
    assert text == ("59 mph (51 kt) wind gust: Martha's Vineyard, MA (MVY)\nFrom NE at 2:03 PM EST (1903Z)\n\n" + MVY)
    assert text.endswith(MVY) and "#" not in text and len(text) <= 300
    assert o.vis == 1.75 and o.wx == ["RA", "BR"] and o.temp_f == pytest.approx(51.98)


@pytest.mark.parametrize("txt,vis", [("M1/4SM", .24), ("1/4SM", .25), ("2 1/2SM", 2.5), ("10SM", 10), ("0000", 0)])
def test_visibility(txt, vis):
    assert ob(f"KBOS 151254Z 36020KT {txt} SN OVC005 M02/M04 A2950 RMK AO2").vis == pytest.approx(vis)


def test_remarks():
    o = ob("KBOS 151254Z 36020G30KT 1/2SM SN FZFG VV005 M02/M04 A2850 RMK AO2 PK WND 35041/54 SLP652 "
           "SNINCR 3/14 P0012 I1010 I3025 60030 T10221039 58125")
    assert o.slp == 965.2 and o.snincr == (3, 14) and o.precip_1h == .12
    assert o.ice == [(1, .10), (3, .25)] and o.tendency == -12.5 and o.pk_wind == 41
    assert o.temp_f == pytest.approx(28.04)


def test_peak_wind_before_midnight():
    o = ob("KBOS 160010Z 36020KT 10SM CLR 01/M04 A2950 RMK PK WND 35055/2350", t=datetime(2026, 1, 16, 0, 10, tzinfo=U))
    assert o.pk_time == datetime(2026, 1, 15, 23, 50, tzinfo=U)


def test_event_types():
    k = kinds("KBOS 151254Z 36020G35KT 1/8SM +TSSN BLSN VV002 M02/M04 A2850 RMK AO2 SLP652 SNINCR 3/14 58135")
    assert set(k) == {"thundersnow", "heavy_snow", "snow_rate", "blizzard_ob", "low_pressure", "pressure_change"}
    assert set(kinds("KBOS 151254Z 18020KT 1SM +TSRAGR BKN010CB 20/18 A2950 RMK GR 1 3/4 P0150")) == {"hail", "heavy_rain"}
    assert set(kinds("KBOS 151254Z 18020KT 1SM +FC TSRA BKN010CB 20/18 A2950 RMK TORNADO B25 N MOV E")) == {"tornado"}
    assert kinds("KBOS 151254Z 18010KT 10SM VCTS SCT050 20/18 A2990 RMK AO2 TSNO") == {}
    assert set(kinds("KBOS 151254Z 31025KT 10SM CLR M29/M35 A3010 RMK AO2 T12891350")) == {"wind_chill"}


def test_quality_control():
    assert "gust" not in kinds("KBOS 151254Z 36005G60KT 10SM CLR 01/M04 A2950")    # spike over a light wind
    assert "gust" not in kinds("KBOS 151254Z 36060G99KT 10SM CLR 01/M04 A2950") or \
        kinds("KBOS 151254Z 36060G99KT 10SM CLR 01/M04 A2950")["gust"].value == 60
    assert "gust" not in kinds("KMWN 151254Z 28050G63KT 0000 FZFG M20/M20 RMK", "MWN")
    assert kinds("KMWN 151254Z 28087G110KT 0000 FZFG M20/M20 RMK", "MWN")["gust"].value == 110


def test_blowing_snow_only_and_drifting():
    base = "KBOS 151254Z 36028G38KT 1/4SM {} VV002 M05/M08 A2950"
    assert "blizzard_ob" in kinds(base.format("BLSN"))
    assert "blizzard_ob" not in kinds(base.format("DRSN"))
    assert "blizzard_ob" not in kinds(base.format("FG"))
    assert "blizzard_ob" not in kinds("KBOS 151254Z 36020G28KT 1/4SM +SN VV002 M05/M08 A2950")


def run(series, state=None):
    """series: (minutes after 12:00Z, raw body). Scans once per report, returns posted events."""
    t0, state, obs, out = datetime(2026, 1, 15, 12, 0, tzinfo=U), state if state is not None else {}, [], []
    for m, body in series:
        t = t0 + timedelta(minutes=m)
        obs.append(parse(f"KBOS {t:%d%H%M}Z {body}", "BOS", t))
        for e in events.find([o for o in obs if t - o.time < timedelta(hours=4)], t, CFG, state, ST):
            events.mark(e, state)
            out.append((m, e.kind, e.value))
    return out


BZ = "36028G38KT 1/4SM +SN BLSN VV002 M05/M08 A2950"
OK = "36028G38KT 1SM SN VV002 M05/M08 A2950"


def test_blizzard_needs_three_real_hours():
    got = run([(m, BZ) for m in (49, 60, 114, 174, 229, 234)])
    assert got == [(49, "blizzard_ob", 1), (229, "blizzard", 3)]     # not at 114, though 3 clock hours qualify


def test_blizzard_breaks_and_updates():
    assert all(k != "blizzard" for _, k, _ in run([(54, BZ), (114, BZ), (174, OK), (234, BZ), (294, BZ)]))
    got = run([(54 + 60 * i, BZ) for i in range(8)])
    assert [(k, v) for _, k, v in got] == [("blizzard_ob", 1), ("blizzard", 3), ("blizzard", 6)]


def test_gust_repeats_only_when_beaten():
    w = "36035G{}KT 10SM CLR 01/M04 A2950"
    got = run([(0, w.format(50)), (20, w.format(52)), (40, w.format(56)), (60, w.format(50)), (780, w.format(50))])
    assert got == [(0, "gust", 50), (40, "gust", 56), (780, "gust", 50)]


def test_minor_posts_cannot_exhaust_the_day():
    now = datetime(2026, 1, 15, 13, 0, tzinfo=U)
    st = {"minor_times": [now.isoformat()] * 40, "post_times": [now.isoformat()] * 40}
    sent = []
    obs = [ob("KBOS 151254Z 36020G25KT 1/4SM +SN VV002 M05/M08 A2950"),
           ob("KPVD 151254Z 36040G55KT 1SM SN VV002 M05/M08 A2950", "PVD")]
    bot.scan(obs, now, CFG, ST, st, lambda text, image, alt: sent.append(text))
    assert len(sent) == 1 and "63 mph (55 kt)" in sent[0]


def test_failed_post_is_retried():
    now, st = datetime(2026, 1, 15, 13, 0, tzinfo=U), {}
    obs = [ob("KBOS 151254Z 36040G55KT 10SM CLR 01/M04 A2950")]
    with pytest.raises(RuntimeError):
        bot.scan(obs, now, CFG, ST, st, lambda *a: (_ for _ in ()).throw(RuntimeError()))
    assert bot.scan(obs, now, CFG, ST, st, lambda *a: None) == 1
    assert bot.scan(obs, now, CFG, ST, st, lambda *a: None) == 0


@pytest.mark.parametrize("prefix", ["", "SPECI "])
def test_awc_backup_format(prefix):
    csv = f"No errors\n\nraw_text,station_id,observation_time\n{prefix}{MVY},KMVY,x\nMETAR EGLL 281850Z 24010KT 10SM,EGLL,x\n"
    o, = sources.read_awc(csv, ST, datetime(2026, 12, 28, 19, 10, tzinfo=U))
    assert (o.id, o.gust, o.time) == ("MVY", 51, datetime(2026, 12, 28, 19, 5, tzinfo=U))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise RuntimeError("tests must not use the network")
    monkeypatch.setattr(sources, "_get", refuse)


@pytest.fixture
def server(monkeypatch):
    db = {"posts": [], "profile": {"displayName": "Bot", "avatar": {"x": 1}}, "logins": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def reply(self, x, code=200):
            self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(x).encode())

        def do_GET(self):
            if "listRecords" in self.path:
                return self.reply({"records": [{"value": p} for p in db["posts"]]})
            self.reply({"value": db["profile"], "cid": "c1"})

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if "uploadBlob" in self.path:
                assert self.headers["Content-Type"] == "image/jpeg"
                return self.reply({"blob": {"size": len(raw)}}, 500 if db.get("blob_fail") else 200)
            b = json.loads(raw)
            if "createSession" in self.path:
                db["logins"] += 1
                return self.reply({"accessJwt": "t", "did": "did:plc:x"} if b["password"] == "ok" else {"error": "no"},
                                  200 if b["password"] == "ok" else 401)
            assert self.headers["Authorization"] == "Bearer t"
            if "createRecord" in self.path:
                db["posts"].append(b["record"])
            else:
                assert b["swapRecord"] == "c1"
                db["profile"] = b["record"]
            self.reply({})

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("BLUESKY_HOST", f"http://127.0.0.1:{s.server_port}")
    yield db
    s.shutdown()


def test_bluesky_post_dedupe_and_bad_login(server):
    assert Bluesky("h", "ok").post("BANGOR -45°F")
    assert "facets" not in server["posts"][0]
    assert Bluesky("h", "ok").post("BANGOR -45°F") is False and len(server["posts"]) == 1
    with pytest.raises(LoginError):
        Bluesky("h", "bad")


def test_bot_label_keeps_profile(server):
    assert Bluesky("h", "ok").label_as_bot()
    assert server["profile"]["displayName"] == "Bot" and server["profile"]["avatar"] == {"x": 1}
    assert server["profile"]["labels"]["values"] == [{"val": "bot"}]
    assert Bluesky("h", "ok").label_as_bot() is False


def test_live_run_end_to_end(server, monkeypatch, tmp_path):
    monkeypatch.setenv("BLUESKY_HANDLE", "@h"); monkeypatch.setenv("BLUESKY_APP_PASSWORD", "ok")
    monkeypatch.setattr(bot, "STATE", tmp_path / "s" / "state.json")
    t = datetime.now(U) - timedelta(minutes=5)
    monkeypatch.setattr(sources, "current", lambda *a: ([parse(MVY, "MVY", t)], "IEM"))
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert len(server["posts"]) == 1 and server["logins"] == 2 and "embed" in server["posts"][0]
    bot.STATE.unlink()                     # lost state must not cause a repeat
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert len(server["posts"]) == 1


def test_bad_login_and_missing_secrets_fail_loudly(server, monkeypatch):
    monkeypatch.setattr("sys.argv", ["bot.py", "--post"])
    monkeypatch.delenv("BLUESKY_HANDLE", raising=False)
    with pytest.raises(SystemExit, match="Not posting"):
        bot.main()
    monkeypatch.setenv("BLUESKY_HANDLE", "h"); monkeypatch.setenv("BLUESKY_APP_PASSWORD", "bad")
    with pytest.raises(SystemExit, match="rejected"):
        bot.main()


def test_one_failed_scan_does_not_stop_the_run(server, monkeypatch, tmp_path):
    monkeypatch.setenv("BLUESKY_HANDLE", "h"); monkeypatch.setenv("BLUESKY_APP_PASSWORD", "ok")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setattr(bot, "STATE", tmp_path / "state.json")
    t, calls = datetime.now(U) - timedelta(minutes=5), []

    def current(*a):
        calls.append(a[3])
        if len(calls) == 1:
            raise RuntimeError("feed down")
        return [parse(MVY, "MVY", t)], "AWC"
    monkeypatch.setattr(sources, "current", current)
    cfg = {**CFG, "watch": {"interval_seconds": 0.05}}
    assert bot.run_live(cfg, ST, True, 0.03) == 0
    assert calls[:3] == [True, True, False] and len(server["posts"]) == 1
    assert "handoff=true" in (tmp_path / "out").read_text()


def test_broken_sensors_are_ignored():
    # All real reports from 27-28 Dec 2026
    assert kinds("KPVG 280255Z 07010G15KT 10SM OVC010 13/13 A2985 RMK AO2 SLP299 P1000 61001 57054", "PVG") == {}
    assert kinds("KTPF 272055Z AUTO 24008KT 4SM -RA OVC060 21/17 A2997 RMK AO2 RAB2045 P0240 T02070173", "TPF") == {}
    assert kinds("PATA 272152Z 12003KT 10SM -SN BKN090 M21/M23 A2936 RMK AO2 SNB48 I1530 T12061233", "PATA") == {}
    assert set(kinds("KBOS 151254Z 05010KT 2SM -FZRA OVC010 M01/M02 A2985 RMK AO2 I6050 T10111022")) == {"ice"}


def test_temperature_needs_neighbor_support():
    t = datetime(2026, 1, 15, 12, 54, tzinfo=U)
    near = [parse(f"K{s} 151254Z 02005KT 10SM CLR M33/M36 A3010 RMK T13331360", s, t) for s in ("CON", "LEB", "MHT", "PWM")]
    warm = [parse(f"K{s} 151254Z 02005KT 10SM CLR 10/M01 A3010 RMK T01001010", s, t) for s in ("CON", "LEB", "MHT", "PWM")]
    izg = parse("KIZG 151254Z 00000KT 10SM CLR M36/M39 A3010 RMK T13561390", "IZG", t)
    get = lambda others: {e.key for e in events.find([izg] + others, t, CFG, {}, ST)}
    assert "cold:IZG" in get(near) and "cold:IZG" not in get(warm)


def test_state_thresholds():
    assert events.limit("PAFA", "cold", CFG) == -50 and events.limit("BOS", "heat", CFG) == 100
    assert events.limit("PHX", "heat", CFG) == 112 and events.limit("MWN", "gust", CFG) == 64


@pytest.mark.parametrize("sid", ["BOS", "PASY", "PABR", "PHNL", "EYW", "CAR", "SEA", "SAN", "MWN"])
def test_location_map_everywhere(sid):
    e = events.Event("gust", ob(MVY, sid), 51, datetime(2026, 1, 15, tzinfo=U), "59 mph (51 kt) wind gust", "59 mph")
    img, w, h = graphics.event_image(e, ST, "Thu 1/15 12:00 AM EST (0000Z)")
    assert img[:2] == b"\xff\xd8" and len(img) < 1_000_000


def test_every_kind_renders():
    raws = ["KBOS 151254Z 36020G35KT 1/8SM +TSSN BLSN VV002 M02/M04 A2850 RMK AO2 SLP652 SNINCR 3/14 58135",
            "KBOS 151254Z 18020KT 1SM +TSRAGR BKN010CB 20/18 A2950 RMK GR 1 3/4 P0150",
            "KBOS 151254Z 18020KT 1SM +FC TSRA BKN010CB 20/18 A2950 RMK TORNADO B25 N MOV E",
            "KBOS 151254Z 31025KT 10SM CLR M33/M35 A3010 RMK AO2 T13331350", "KBOS 151254Z 31005KT 10SM CLR 39/20 A2990",
            "KBOS 151254Z 05010KT 2SM -FZRA OVC010 M01/M02 A2985 RMK AO2 I6050 T10111022",
            "KBOS 151254Z 05010KT 2SM -TSPL OVC010 M01/M02 A2985", "KBOS 151254Z 05010KT 2SM VA OVC010 10/02 A2985",
            "KBOS 151254Z 05010KT 1/2SM FU OVC010 20/02 A2985",
            "KBOS 151254Z 05010KT 10SM CLR 05/02 A2985 RMK AO2 AURBO", "KBOS 151254Z 05040G50KT 1/4SM +DS VV005 20/M02 A2985"]
    seen = set()
    for r in raws:
        for e in events.detect(ob(r), CFG):
            text = events.render(e, ST, CFG)
            assert text.endswith(r) and len(text) <= 300 and "Boston-Logan, MA (BOS)" in text
            assert graphics.event_image(e, ST, "Thu 1/15 7:54 AM EST (1254Z)")[0]
            seen.add(e.kind)
    assert seen == set(events.PRIORITY) - {"blizzard", "waves", "marine_gust"}


def test_long_report_is_kept_before_our_words():
    e = events.Event("blizzard", ob("K" * 230), 3, datetime(2026, 1, 15, tzinfo=U), "Blizzard criteria met, 3+ hours", "Blizzard criteria met", "x" * 90)
    text = events.render(e, ST, CFG)
    assert text.endswith("K" * 230) and len(text) <= 300


def test_image_failures_still_post(server, monkeypatch):
    server["blob_fail"] = True
    assert Bluesky("h", "ok").post("a", (b"\xff\xd8", 4, 3), "alt") and "embed" not in server["posts"][0]
    server["blob_fail"] = False
    Bluesky("h", "ok").post("b", (b"\xff\xd8", 4, 3), "alt")
    pic = server["posts"][1]["embed"]["images"][0]
    assert pic["alt"] == "alt" and pic["aspectRatio"] == {"width": 4, "height": 3} and pic["image"]["size"] == 2
    monkeypatch.setattr(graphics, "event_image", lambda *a: 1 / 0)
    sent, now = [], datetime(2026, 1, 15, 13, 0, tzinfo=U)
    bot.scan([ob("KBOS 151254Z 36040G55KT 10SM CLR 01/M04 A2950")], now, CFG, ST, {}, lambda *a: sent.append(a))
    assert sent[0][1] is None


def test_units_are_imperial_first():
    def head(raw, kind):
        return {e.kind: e for e in events.detect(ob(raw), CFG)}[kind]
    e = head("KBOS 151254Z 36028G38KT 1/4SM +SN VV002 M02/M04 A2850 RMK AO2 SLP652 SNINCR 3/14 58135", "low_pressure")
    raw = e.ob.raw
    assert e.head == "28.50 inHg (965.2 mb) sea-level pressure"
    assert head(raw, "pressure_change").head == "0.40 inHg (13.5 mb) pressure fall in 3 h"
    assert head(raw, "pressure_change").label == "-0.40 inHg"
    assert head(raw, "snow_rate").head == "3 in (8 cm) of snow in one hour"
    assert "Wind 32 mph gusting 44 mph (28G38 kt)" in head(raw, "blizzard_ob").detail
    wc = head("KBOS 151254Z 31025KT 10SM CLR M33/M35 A3010 RMK AO2 T13331350", "wind_chill")
    assert wc.head.startswith("-") and "°F (" in wc.head and wc.detail == "Air -28°F (-33°C), sustained wind 29 mph (25 kt)"
    assert head("KBOS 151254Z 18020KT 1SM +RA BKN010 20/18 A2950 RMK P0150", "heavy_rain").head \
        == "1.50 in (38 mm) of rain within an hour"


def test_mount_washington_hurricane_force():
    now = "KMWN 282158Z 08071G81KT 1/16SM -PLSG FZFG BLSN VV000 M04/M04 RMK SNE05 VRY LGT GICG AND ICG"
    assert kinds(now, "MWN")["gust"].head == "93 mph (81 kt) wind gust"
    assert kinds("KMWN 282158Z 08064KT 0000 FZFG VV000 M04/M04", "MWN")["gust"].head == "74 mph (64 kt) sustained wind"
    assert "gust" not in kinds("KMWN 282158Z 08063KT 0000 FZFG VV000 M04/M04", "MWN")


def test_thunder_with_ice():
    k = kinds("KBOS 151254Z 05010KT 2SM -TSFZRAPL OVC010CB M01/M02 A2985 RMK AO2")
    assert k["thunder_ice"].head == "Thunder with sleet"
    assert kinds("KBOS 151254Z 05010KT 2SM TS -FZRA OVC010CB M01/M02 A2985")["thunder_ice"].head == "Thunder with freezing rain"
    assert "thunder_ice" not in kinds("KBOS 151254Z 05010KT 2SM VCTS -FZRA OVC010CB M01/M02 A2985")
    assert "thunder_ice" not in kinds("KBOS 151254Z 05010KT 2SM TSRAPL OVC010CB 22/18 A2985")     # summer: hail or an error
    assert set(kinds("KBOS 151254Z 05010KT 1SM TSSNPL OVC010CB M01/M02 A2985")) == {"thundersnow"}


def test_ash():
    assert kinds("PADU 151254Z 05010KT 5SM VA BKN040 05/02 A2985", "PADU")["volcanic_ash"].head == "Volcanic ash reported"
    assert "volcanic_ash" not in kinds("PADU 151254Z 05010KT 5SM VCVA BKN040 05/02 A2985", "PADU")


def test_smoke_haze_and_dust():
    # Real reports: June 2023 smoke and the March 2025 dust storm
    f = lambda body: {k: e.head for k, e in kinds("KBOS " + body).items() if k in ("smoke", "dust_storm")}
    assert f("071154Z 27007KT 1/2SM R28/P6000FT FU BKN027 OVC150 12/05 A2970 RMK AO2") == {"smoke": "1/2 mi (0.8 km) visibility in smoke"}
    assert f("071256Z AUTO 31006KT 1SM HZ BKN024 11/04 A2978 RMK AO2") == {"smoke": "1 mi (1.6 km) visibility in haze or smoke"}
    assert f("071613Z 30017G22KT 1/2SM HZ BKN028 22/04 A2962") == {"smoke": "1/2 mi (0.8 km) visibility in haze"}
    assert f("141753Z AUTO 26046G62KT M1/4SM HZ 16/M14 A2967") == {"dust_storm": "<1/4 mi (0.4 km) visibility in haze or dust"}
    assert f("141551Z 27035G51KT M1/4SM +DS CLR 11/M12 A2964") == {"dust_storm": "<1/4 mi (0.4 km) visibility in a dust storm"}
    assert f("141456Z 26036G53KT 1/2SM BLDU CLR 10/M12 A2963") == {"dust_storm": "1/2 mi (0.8 km) visibility in blowing dust"}
    for nothing in ("141552Z 27018G32KT 1SM HZ BLDU CLR 19/03 A2948", "071154Z 27007KT 1/2SM FG FU BKN027 12/12 A2970",
                    "071154Z 27007KT 3SM FU BKN027 12/05 A2970", "151254Z AUTO 27007KT 1/2SM HZ BKN027 M12/M15 A2970", "141535Z 14020KT 1/2SM HZ BKN019 24/22 A2974",
                    "170205Z AUTO 00000KT 1/4SM HZ CLR 11/04 A3011 RMK AO2 VIS 1/4V8 SLP199"):
        assert f(nothing) == {}


def test_haze_must_last_and_plume_gives_one_post():
    t, st = datetime(2026, 7, 15, 12, 0, tzinfo=U), {}
    hz = lambda sid, m, vis="1/2SM", wx="HZ": parse(f"K{sid} 1512{m:02d}Z AUTO 31006KT {vis} {wx} BKN024 21/04 A2978", sid, t + timedelta(minutes=m))
    ids = lambda obs: [e.ob.id for e in events.find(obs, t + timedelta(minutes=50), CFG, st, ST)]
    assert ids([hz("BOS", 0)]) == []                       # one report could be a blip
    first = events.find([hz("BOS", 20), hz("BED", 0, "1/4SM", "FU")], t + timedelta(minutes=50), CFG, st, ST)
    assert [e.ob.id for e in first] == ["BED"]              # 13 miles apart: only the worse one
    events.mark(first[0], st)
    assert ids([hz("BOS", 20), hz("BOS", 40)]) == []        # still covered on later scans
    assert ids([hz("BGR", 5, wx="FU")]) == ["BGR"]          # a different area


HOURLY = """#STN    YY   MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE
#txt    yr   mo dy hr mn degT m/s  m/s     m   sec   sec deg    hPa  degC  degC  degC  nmi  hPa    ft
44013   2026 12 29 02 40  80  6.0  9.0    MM    MM    MM  MM  993.7  10.3   9.1   9.8   MM   MM    MM
44013   2026 12 29 02 20  80  6.0  9.0   6.5    11   8.5  76  993.9  10.3   9.1   9.8   MM   MM    MM
44013   2026 12 29 02 10  80  7.0 11.0   6.5    MM   8.5  76  994.2  10.3   9.1   9.8   MM   MM    MM
44013   2026 12 29 01 20  80  7.0 11.0   6.1    11   8.5  76  994.2  10.3   9.1   9.8   MM   MM    MM
44013   2026 12 28 02 10 100  3.0  4.0  12.0     9   6.6  77 1025.9   9.0   9.2   6.1   MM   MM    MM
iosn3   2026 12 29 02 00  40 25.7 35.0    MM    MM    MM  MM  993.5   6.8    MM   6.8   MM   MM    MM
iosn3   2026 12 29 01 50  40 25.0 34.0    MM    MM    MM  MM  993.5   6.8    MM   6.8   MM   MM    MM
46001   2026 12 29 02 00  bad 25.7 35.0    MM    MM    MM  MM  993.5   6.8    MM   6.8   MM   MM    MM
62001   2026 12 29 02 00  40 25.7 35.0  15.0    MM    MM  MM  993.5   6.8    MM   6.8   MM   MM    MM
"""
BU = bot.load_buoys()
ALL = {**ST, **BU}


def buoy(sid, minute, **v):
    return buoys.Buoy(sid, datetime(2026, 12, 29, 2, 0, tzinfo=U) + timedelta(minutes=minute), "NDBC x", **v)


def test_buoy_feed_and_posts():
    now, urls = datetime(2026, 12, 29, 2, 45, tzinfo=U), []
    feed = buoys.Feed(BU, lambda u: urls.append(u) or HOURLY.encode())
    got = feed.update(now, 6)
    assert len(got) == 6 and len(urls) == 5                 # yesterday's line, foreign and garbled ones dropped
    assert feed.update(now + timedelta(minutes=2), 6) and len(urls) == 5
    feed.update(now + timedelta(minutes=6), 6)
    assert len(urls) == 7
    found = {e.kind: e for e in events.find([], now, CFG, {}, ALL, buoys.find(got, CFG))}
    assert events.render(found["waves"], ALL, CFG) == (
        "21 ft (6.5 m) significant wave height: 16 NM east of Boston, MA (buoy 44013)\n"
        "11-second period, from ENE at 9:10 PM EST (0210Z)\n\n"
        "NDBC 44013 290210Z WVHT 6.5 m, APD 8.5 s, MWD 76°, WDIR 80°, WSPD 7.0 m/s, GST 11.0 m/s, PRES 994.2 hPa, "
        "ATMP 10.3 °C, WTMP 9.1 °C")
    assert events.render(found["marine_gust"], ALL, CFG).startswith("78 mph (68 kt) wind gust: Isle of Shoals, NH (IOSN3)\nFrom NE at")


def test_buoy_quality_control():
    find = lambda *b: [e.kind for e in buoys.find(b, CFG)]
    assert find(buoy("44013", 0, waves=30), buoy("44013", 10, waves=30)) == []                 # same measurement twice
    assert find(buoy("44013", 0, waves=30), buoy("44013", 60, waves=5)) == []                  # lone spike
    assert find(buoy("44013", 0, waves=30, period=6), buoy("44013", 60, waves=28, period=6)) == []    # impossibly steep
    assert find(buoy("44013", 0, waves=80), buoy("44013", 60, waves=79)) == []
    assert find(buoy("44013", 0, waves=30, period=13), buoy("44013", 60, waves=28, period=13)) == ["waves"] * 2
    assert find(buoy("44063", 0, wind=17, gust=64), buoy("44063", 6, wind=17, gust=63.9)) == []     # real bad sensor, 14 Dec 2026


def test_waves_thresholds_by_waters_and_spacing():
    assert [events.limit(b, "waves", CFG) for b in ("46001", "44013", "45001", "42001", "51001")] == [30, 20, 15, 20, 25]
    now = datetime(2026, 12, 29, 3, 10, tzinfo=U)
    storm = [buoy(s, m, waves=w) for s, w in (("44013", 21.0), ("44098", 23.0), ("46002", 40.0)) for m in (0, 60)]
    st = {}
    first = events.find([], now, CFG, st, ALL, buoys.find(storm, CFG))
    assert [e.ob.id for e in first] == ["46002", "44098"]
    for e in first:
        events.mark(e, st)
    assert events.find([], now, CFG, st, ALL, buoys.find(storm, CFG)) == []


def test_buoy_failure_does_not_stop_airports(server, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("BLUESKY_HANDLE", "h"); monkeypatch.setenv("BLUESKY_APP_PASSWORD", "ok")
    monkeypatch.setattr(bot, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(sources, "current", lambda *a: ([parse(MVY, "MVY", datetime.now(U) - timedelta(minutes=5))], "IEM"))
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert len(server["posts"]) == 1 and "buoy check failed" in capsys.readouterr().out


def test_every_buoy_has_a_map_and_fits():
    for sid, s in BU.items():
        span, name, _ = graphics.offshore_view(s["lon"], s["lat"])
        assert 1.8 < span <= 24, sid
        e = events.Event("waves", buoy(sid, 0, waves=40.0), 40, datetime(2026, 1, 15, tzinfo=U), "40 ft (12.2 m) significant wave height", "40 ft waves")
        assert len(events.render(e, ALL, CFG)) <= 300
    for sid in ("46070", "44098", "51001", "41049", "45001", "41053"):
        e = events.Event("waves", buoy(sid, 0, waves=40.0), 40, datetime(2026, 1, 15, tzinfo=U), "40 ft (12.2 m) significant wave height", "40 ft waves")
        assert len(graphics.event_image(e, ALL, "Thu 1/15 12:00 AM EST (0000Z)")[0]) < 1_000_000


def test_blizzard_conditions_and_criteria_never_clash():
    t0, state, obs, posts = datetime(2026, 1, 15, 12, 0, tzinfo=U), {}, [], []
    for m in range(54, 54 + 60 * 16, 20):                   # 16 hours of blizzard, three reports an hour
        t = t0 + timedelta(minutes=m)
        obs.append(parse(f"KBOS {t:%d%H%M}Z {BZ}", "BOS", t))
        new = events.find([o for o in obs if t - o.time < timedelta(hours=4)], t, CFG, state, ST)
        assert len(new) <= 1                                # never both at once
        for e in new:
            events.mark(e, state)
            posts.append(e.head)
    assert posts == ["Blizzard conditions"] + [f"Blizzard criteria met, {n}+ hours" for n in (3, 6, 9, 12, 15)]


def test_aurora():
    # Real reports, 11 May 2024
    mwn = kinds("KMWN 110249Z 11005KT 70SM BKN003 BKN010 M02/M04 RMK SH DSNT W-NW AURBO", "MWN")
    assert set(mwn) == {"aurora"} and mwn["aurora"].detail == "Vis 70 mi"
    geg = kinds("KGEG 110553Z 23010KT 10SM CLR 21/05 A3000 RMK AO2 SLP144 AURBO OHD T02110050", "GEG")["aurora"]
    assert geg.head == "Aurora borealis reported" and geg.detail == "Overhead, vis 10 mi"
    assert kinds("K6S8 102025Z AUTO 22007KT 10SM 19/06 A3020 RMK A01 LAUREL", "6S8") == {}
