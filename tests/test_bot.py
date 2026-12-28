import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import bot
import events
import sources
from bluesky import Bluesky
from metar import parse

CFG = bot.load_config()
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
    text, tag = events.render(e, ST, CFG)
    assert text.startswith("MARTHA'S VINEYARD, MA (MVY) reports gust of 51 kt (58.7 mph) from NE at 2:03 PM EST (1903Z)")
    assert MVY in text and text.endswith("#MAwx") and len(text) <= 300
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
    k = kinds("KBOS 151254Z 36020G35KT 1/8SM +TSSN BLSN VV002 M02/M04 A2850 RMK AO2 SLP652 SNINCR 3/14 I6050 58135")
    assert set(k) == {"thundersnow", "heavy_snow", "snow_rate", "blizzard_ob", "low_pressure", "ice", "pressure_change"}
    assert set(kinds("KBOS 151254Z 18020KT 1SM +TSRAGR BKN010CB 20/18 A2950 RMK GR 1 3/4 P0150")) == {"hail", "heavy_rain"}
    assert set(kinds("KBOS 151254Z 18020KT 1SM +FC TSRA BKN010CB 20/18 A2950 RMK TORNADO B25 N MOV E")) == {"tornado"}
    assert kinds("KBOS 151254Z 18010KT 10SM VCTS SCT050 20/18 A2990 RMK AO2 TSNO") == {}
    assert set(kinds("KBOS 151254Z 31025KT 10SM CLR M29/M35 A3010 RMK AO2 T12891350")) == {"wind_chill"}


def test_quality_control():
    assert "gust" not in kinds("KBOS 151254Z 36005G60KT 10SM CLR 01/M04 A2950")    # spike over a light wind
    assert "gust" not in kinds("KBOS 151254Z 36060G99KT 10SM CLR 01/M04 A2950") or \
        kinds("KBOS 151254Z 36060G99KT 10SM CLR 01/M04 A2950")["gust"].value == 60
    assert "gust" not in kinds("KMWN 151254Z 28060G80KT 0000 FZFG M20/M20 RMK", "MWN")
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
        for e in events.find([o for o in obs if t - o.time < timedelta(hours=4)], t, CFG, state):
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
    bot.scan(obs, now, CFG, ST, st, lambda t, g: sent.append(t))
    assert len(sent) == 1 and "gust of 55" in sent[0]


def test_failed_post_is_retried():
    now, st = datetime(2026, 1, 15, 13, 0, tzinfo=U), {}
    obs = [ob("KBOS 151254Z 36040G55KT 10SM CLR 01/M04 A2950")]
    with pytest.raises(RuntimeError):
        bot.scan(obs, now, CFG, ST, st, lambda *a: (_ for _ in ()).throw(RuntimeError()))
    assert bot.scan(obs, now, CFG, ST, st, lambda *a: None) == 1
    assert bot.scan(obs, now, CFG, ST, st, lambda *a: None) == 0


@pytest.mark.parametrize("prefix", ["", "SPECI "])
def test_awc_backup_format(prefix):
    csv = f"No errors\n\nraw_text,station_id,observation_time\n{prefix}{MVY},KMVY,x\nMETAR EGLL 281850Z 24010KT,EGLL,x\n"
    o, = sources.read_awc(csv, ST, datetime(2026, 12, 28, 19, 10, tzinfo=U))
    assert (o.id, o.gust, o.time) == ("MVY", 51, datetime(2026, 12, 28, 19, 5, tzinfo=U))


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
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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


def test_bluesky_post_facet_and_dedupe(server):
    text = "BANGOR -45°F\n\n#MEwx"
    assert Bluesky("h", "ok").post(text, "#MEwx")
    f = server["posts"][0]["facets"][0]
    i = f["index"]
    assert text.encode()[i["byteStart"]:i["byteEnd"]] == b"#MEwx" and f["features"][0]["tag"] == "MEwx"
    assert Bluesky("h", "ok").post(text, "#MEwx") is False and len(server["posts"]) == 1
    with pytest.raises(RuntimeError, match="401"):
        Bluesky("h", "bad")


def test_bot_label_keeps_profile(server):
    assert Bluesky("h", "ok").label_as_bot()
    assert server["profile"]["displayName"] == "Bot" and server["profile"]["avatar"] == {"x": 1}
    assert server["profile"]["labels"]["values"] == [{"val": "bot"}]
    assert Bluesky("h", "ok").label_as_bot() is False


def test_live_run_end_to_end(server, monkeypatch, tmp_path):
    monkeypatch.setenv("BLUESKY_HANDLE", "@h"); monkeypatch.setenv("BLUESKY_APP_PASSWORD", "ok")
    monkeypatch.setattr(bot, "STATE", tmp_path / "s" / "state.json")
    monkeypatch.setattr(bot, "summary_due", lambda *a: False)
    t = datetime.now(U) - timedelta(minutes=5)
    monkeypatch.setattr(sources, "current", lambda *a: ([parse(MVY, "MVY", t)], "IEM"))
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert len(server["posts"]) == 1 and server["logins"] == 1
    bot.STATE.unlink()                     # lost state must not cause a repeat
    assert bot.run_live(CFG, ST, True, 0) == 0
    assert len(server["posts"]) == 1
