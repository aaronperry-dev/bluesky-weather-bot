# Weather extremes bot

Scans every ASOS/AWOS METAR and SPECI in New England (84 stations) and posts the notable ones to Bluesky.
Runs on GitHub Actions with no server. Python standard library only.

    MARTHA'S VINEYARD, MA (MVY) reports gust of 51 kt (58.7 mph) from NE at 2:03 PM EST (1903Z)

    KMVY 281905Z 07031G51KT 1 3/4SM R24/6000VP6000FT RA BR OVC005 11/11 A2950 RMK AO2 PK WND 05051/1903 ...

    #MAwx

## Setup

1. Create the bot's own Bluesky account.
2. In that account: Settings > Privacy and security > App passwords > add one. Use this, never the main password.
3. Put these files in a **public** GitHub repo. Schedules this frequent would use up a private repo's free minutes.
4. Repo Settings > Secrets and variables > Actions > New repository secret, twice:
   - `BLUESKY_HANDLE`, e.g. `yourbot.bsky.social`
   - `BLUESKY_APP_PASSWORD`
5. Actions tab > Weather bot > Run workflow, in this order:
   - `dry-run` prints what it would post now
   - `test-post` sends one test post (delete it afterward)
   - `label-bot` adds Bluesky's "bot" label to the account

**Posting starts as soon as both secrets are saved.** To pause, disable the Weather bot workflow in the Actions tab.

## What it posts

Defaults, all in `config.toml`:

| Event | Posts when | Posts again |
|---|---|---|
| Wind gust | 50 kt (gust or PK WND); 87 kt / 100 mph at MWN | 5 kt higher, or after 12 h |
| Blizzard | first qualifying report, then verified at 3 h | every 3 h more |
| Tornado, waterspout, funnel cloud | any report | after 2 h |
| Hail | GR | after 3 h |
| Thundersnow | TS and SN together | after 6 h |
| Snow rate | SNINCR of 2 in or more | 1 in higher, or after 6 h |
| Heavy snow | +SN, visibility 1/4 mi or less | after 12 h |
| Ice accretion | 0.25 in (I1/I3/I6) | 0.25 in more, or after 12 h |
| Heavy rain | 1.00 in within the hour | 0.50 in more, or after 3 h |
| Sea-level pressure | 970 mb or lower | 4 mb lower, or after 24 h |
| Pressure change | 12 mb in 3 h, up or down | 3 mb more, or after 12 h |
| Cold / wind chill / heat | -25F / -45F / 100F | 5 / 10 / 2 degrees, or after 18 h |
| Daily top gusts | about 9 PM Eastern, if any reached 45 kt | daily |

**Blizzard rule.** Wind or gust of 35 mph or more, visibility 1/4 mi or less, and SN/BLSN/SG (DRSN does not count).
Verified means a qualifying report in every clock hour and at least 3 hours from first to last. That is stricter than the
New England Blizzard Atlas, which counts 3 consecutive clock hours. It is an automated check, not NWS verification.
AWOS sites without a present-weather sensor cannot trigger it.

**Quality control.** Winds over 90 kt, and gusts more than 45 kt above the sustained wind, are ignored (MWN exempt).

**Caps.** 8 posts per scan and 120 per 24 h, of which at most 40 can be minor kinds.

## Timing

The schedule is every 5 minutes, but GitHub often starts scheduled runs late. Once something is happening, a run stays
alive for up to 50 minutes and rescans every 3 minutes. Each scan covers the past 4 hours, so a late start delays a post
but does not lose it unless the report is more than 3 hours old.

## Try it on a past storm

    python3 bot.py --replay 2022-01-29 --hours 36

Prints every post it would have made. Good for tuning thresholds. Nothing is sent.

## Other regions

Change `states` in `config.toml`, then run `python3 build_stations.py`. Names in `stations.json` can be edited by hand.

## Data

[Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) first, because it has every report including SPECIs.
If it fails, the bot uses the
[Aviation Weather Center](https://aviationweather.gov/data/api/) METAR cache, which holds only current reports.
IEM rate-limits fast repeat requests; keep `interval_seconds` at 180 or more.
