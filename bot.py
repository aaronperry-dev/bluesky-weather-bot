#!/usr/bin/env python3
"""Scan ASOS/AWOS reports and post the notable ones to Bluesky.

  python3 bot.py                          dry run: print what would be posted now
  python3 bot.py --post [--watch 50]      post; keep polling up to 50 min while weather is active
  python3 bot.py --replay 2022-01-29 --hours 36    replay a past storm, print only
  python3 bot.py --test-post              one test post, to check the login
  python3 bot.py --label-bot              add Bluesky's 'bot' label to the account
"""
import argparse
import json
import os
import sys
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import events
import sources
from bluesky import Bluesky

HERE = Path(__file__).parent
STATE = HERE / "state" / "state.json"
EASTERN = ZoneInfo("America/New_York")


def load_config():
    cfg = tomllib.loads((HERE / "config.toml").read_text())
    cfg.setdefault("stations", {})
    return cfg


def login():
    h, p = os.environ.get("BLUESKY_HANDLE", "").strip().lstrip("@"), os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not h or not p:
        sys.exit("Set the BLUESKY_HANDLE and BLUESKY_APP_PASSWORD secrets first (see README).")
    return Bluesky(h, p)


def summary_due(now, cfg, state):
    loc = now.astimezone(EASTERN)
    return cfg["daily_summary"]["enabled"] and loc.hour >= cfg["daily_summary"]["hour"] \
        and state.get("summary_day") != f"{loc:%Y-%m-%d}"


def scan(obs, now, cfg, stations, state, send, with_summary=False):
    """One pass. `send(text, tag)` delivers a post; state only advances after it succeeds."""
    events.prune(state, now)
    p, sent = cfg["posting"], 0
    found = events.find(obs, now, cfg, state)
    for e in found:
        minor = e.kind in p["minor"]
        if sent >= p["max_posts_per_scan"] or len(state["post_times"]) >= p["max_posts_per_day"]:
            break
        if minor and len(state["minor_times"]) >= p["max_minor_per_day"]:
            continue
        text, tag = events.render(e, stations, cfg)
        send(text, tag)
        events.mark(e, state)
        state["post_times"].append(now.isoformat())
        if minor:
            state["minor_times"].append(now.isoformat())
        sent += 1
    if len(found) > sent:
        print(f"{len(found) - sent} event(s) held back by the post caps")
    if with_summary:
        if (text := events.summary(obs, now, cfg, stations)):
            send(text, "")
        state["summary_day"] = f"{now.astimezone(EASTERN):%Y-%m-%d}"
    return sent


def active(obs, now, cfg, state):
    """Is it worth polling faster? Recent post, or a strong gust in the past 90 minutes."""
    cut = now - timedelta(minutes=90)
    if any(datetime.fromisoformat(t) >= cut for t in state.get("post_times", [])):
        return True
    return any(w[0] >= cfg["watch"]["trigger_gust"] for o in obs
               if o.time >= cut and o.id not in cfg["stations"] and (w := events.top_wind(o, cfg)))


def show(text, tag):
    print(f"\n--- would post ({len(text)} chars)\n{text}")


def run_live(cfg, stations, post, watch):
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    client = None

    def send(text, tag):
        nonlocal client
        if not post:
            return show(text, tag)
        client = client or login()       # only log in when there is something to say
        print(("posted: " if client.post(text, tag) else "already on account: ") + text.splitlines()[0])

    def save():
        text = json.dumps(state, indent=1, sort_keys=True)
        if STATE.exists() and STATE.read_text() == text:
            return
        STATE.parent.mkdir(exist_ok=True)
        if "GITHUB_OUTPUT" in os.environ:
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("changed=true\n")
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(STATE)

    stop, failures = time.monotonic() + watch * 60, 0
    while True:
        now = datetime.now(timezone.utc)
        obs = []
        try:
            daily = summary_due(now, cfg, state)
            obs, src = sources.current(cfg["region"]["states"], stations, 25 if daily else 4, now)
            print(f"{now:%H:%MZ} {len(obs)} reports from {src}, {len({o.id for o in obs})} stations", flush=True)
            if not obs:
                raise RuntimeError("no reports returned")
            scan(obs, now, cfg, stations, state, send, with_summary=daily and src == "IEM")
            failures = 0
        except Exception as e:
            failures += 1
            client = None                # log in again and re-read recent posts before retrying
            print(f"scan failed: {e}", file=sys.stderr, flush=True)
        finally:
            if post:
                save()
        wait = cfg["watch"]["interval_seconds"]
        if time.monotonic() + wait > stop or not (failures or active(obs, now, cfg, state)):
            break
        time.sleep(wait)
    return 1 if failures else 0


def run_replay(cfg, stations, start, hours, csv_path=None):
    end = start + timedelta(hours=hours)
    if csv_path:
        obs = sources.read_iem(Path(csv_path).read_text(), stations)
    else:
        obs = sources.archive(cfg["region"]["states"], stations, start, end)
    state, now, total = {}, start, 0

    def send(text, tag):
        nonlocal total
        total += 1
        print(f"\n=== {now:%Y-%m-%d %H:%MZ} ({len(text)} chars)\n{text}")

    while now <= end:
        window = [o for o in obs if now - timedelta(hours=25) <= o.time <= now]
        daily = summary_due(now, cfg, state)
        recent = [o for o in window if o.time >= now - timedelta(hours=4)]
        scan(window if daily else recent, now, cfg, stations, state, send, daily)
        now += timedelta(minutes=10)
    print(f"\n{total} posts from {len(obs)} reports")
    return 0


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--post", action="store_true")
    a.add_argument("--watch", type=int, default=0, metavar="MIN")
    a.add_argument("--replay", metavar="YYYY-MM-DD")
    a.add_argument("--hours", type=int, default=24)
    a.add_argument("--csv", help="replay from a saved IEM file instead of downloading")
    a.add_argument("--test-post", action="store_true")
    a.add_argument("--label-bot", action="store_true")
    o = a.parse_args()
    cfg = load_config()
    stations = json.loads((HERE / "stations.json").read_text())
    if o.label_bot:
        print("bot label added" if login().label_as_bot() else "bot label was already there")
        return 0
    if o.test_post:
        login().post(f"Test post from the weather bot, {datetime.now(timezone.utc):%Y-%m-%d %H:%M}Z.")
        print("test post sent")
        return 0
    if o.replay:
        start = datetime.strptime(o.replay, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return run_replay(cfg, stations, start, o.hours, o.csv)
    return run_live(cfg, stations, o.post, o.watch)


if __name__ == "__main__":
    sys.exit(main())
