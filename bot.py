#!/usr/bin/env python3
"""Scan ASOS/AWOS reports and post the notable ones to Bluesky.

  python3 bot.py                          dry run: print what would be posted now
  python3 bot.py --post [--watch 330]     post; keep scanning every 2 min for 330 min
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
from bluesky import Bluesky, LoginError

HERE = Path(__file__).parent
STATE = HERE / "state" / "state.json"
EASTERN = ZoneInfo("America/New_York")


def load_stations():
    return json.loads((HERE / "stations.json").read_text())


def load_config():
    cfg = tomllib.loads((HERE / "config.toml").read_text())
    cfg.setdefault("stations", {})
    cfg.setdefault("states", {})
    cfg["state_of"] = {k: v["state"] for k, v in load_stations().items()}
    return cfg


def login():
    h, p = os.environ.get("BLUESKY_HANDLE", "").strip().lstrip("@"), os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not h or not p:
        sys.exit("::error::Not posting: set the BLUESKY_HANDLE and BLUESKY_APP_PASSWORD secrets first (see README).")
    return Bluesky(h, p)


def summary_due(now, cfg, state):
    loc = now.astimezone(EASTERN)
    return cfg["daily_summary"]["enabled"] and loc.hour >= cfg["daily_summary"]["hour"] \
        and state.get("summary_day") != f"{loc:%Y-%m-%d}"


def scan(obs, now, cfg, stations, state, send, with_summary=False):
    """One pass. `send(text)` delivers a post; state only advances after it succeeds."""
    events.prune(state, now)
    events.note_gusts(obs, now, cfg, state)
    p, sent = cfg["posting"], 0
    found = events.find(obs, now, cfg, state, stations)
    for e in found:
        minor = e.kind in p["minor"]
        if sent >= p["max_posts_per_scan"] or len(state["post_times"]) >= p["max_posts_per_day"]:
            break
        if minor and len(state["minor_times"]) >= p["max_minor_per_day"]:
            continue
        text = events.render(e, stations, cfg)
        send(text)
        events.mark(e, state)
        state["post_times"].append(now.isoformat())
        if minor:
            state["minor_times"].append(now.isoformat())
        sent += 1
    if len(found) > sent:
        print(f"{len(found) - sent} event(s) held back by the post caps")
    if with_summary:
        if (text := events.summary(cfg, stations, state)):
            send(text)
        state["summary_day"] = f"{now.astimezone(EASTERN):%Y-%m-%d}"
    return sent


def show(text):
    print(f"\n--- would post ({len(text)} chars)\n{text}")


def output(name):
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"{name}=true\n")


def run_live(cfg, stations, post, watch):
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    client = login() if post else None       # a bad login should fail the run, visibly, right away
    if post:
        print("Logged in to Bluesky", flush=True)

    def send(text):
        nonlocal client
        if not post:
            return show(text)
        if client is None or client.stale:
            client = login()
        print(("posted: " if client.post(text) else "already on account: ") + text.splitlines()[0], flush=True)

    def save():
        text = json.dumps(state, indent=1, sort_keys=True)
        STATE.parent.mkdir(exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(STATE)

    stop, failures, catch_up = time.monotonic() + watch * 60, 0, True
    while True:
        now = datetime.now(timezone.utc)
        try:
            obs, src = sources.current(cfg["region"]["states"], stations, now, catch_up)
            sent = scan(obs, now, cfg, stations, state, send, summary_due(now, cfg, state))
            print(f"{now:%H:%MZ} {len({o.id for o in obs})} stations from {src}, {sent} post(s)", flush=True)
            failures, catch_up = 0, False
        except LoginError:
            raise
        except Exception as e:
            failures += 1
            client = None                    # log in again and re-read recent posts before retrying
            print(f"::warning::scan failed: {e}", flush=True)
        finally:
            if post:
                save()
        if time.monotonic() + cfg["watch"]["interval_seconds"] > stop:
            break
        time.sleep(cfg["watch"]["interval_seconds"])
    if post and watch:
        output("handoff")                    # tells the workflow to start the next run
    return 1 if failures else 0


def run_replay(cfg, stations, start, hours, csv_path=None):
    end = start + timedelta(hours=hours)
    if csv_path:
        obs = sources.read_iem(Path(csv_path).read_text(), stations)
    else:
        obs = sources.archive(cfg["region"]["states"], stations, start, end)
    state, now, total = {}, start, 0

    def send(text):
        nonlocal total
        total += 1
        print(f"\n=== {now:%Y-%m-%d %H:%MZ} ({len(text)} chars)\n{text}")

    while now <= end:
        window = [o for o in obs if now - timedelta(hours=1) <= o.time <= now]
        scan(window, now, cfg, stations, state, send, summary_due(now, cfg, state))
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
    stations = load_stations()
    try:
        return dispatch(o, cfg, stations)
    except LoginError as e:
        sys.exit(f"::error::Bluesky rejected the handle or app password. {e}")


def dispatch(o, cfg, stations):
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
