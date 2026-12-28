# Weather extremes bot

Scans ASOS/AWOS reports from about 2,670 stations in all 50 states and posts the notable ones to Bluesky.
Runs on GitHub Actions with no server. Python with Pillow for the graphics.

    59 mph (51 kt) wind gust: Martha's Vineyard, MA (MVY)
    From NE at 2:03 PM EST (1903Z)

    KMVY 281905Z 07031G51KT 1 3/4SM R24/6000VP6000FT RA BR OVC005 11/11 A2950 RMK AO2 PK WND 05051/1903 P0001 T01110106 $

Posts give imperial units first, with metric in parentheses (knots for wind, to match the METAR). Thresholds in
`config.toml` stay in the units METARs use: kt, mb, inches and °F.

Every alert carries the raw METAR in the post and a location map. The graphics
follow the NWS GYX alert email design. If an image can't be drawn or uploaded, the post still goes out as text.

## Setup

1. Create the bot's own Bluesky account.
2. In that account: Settings > Privacy and security > App passwords > add one. Use this, never the main password.
3. Put these files in a **public** GitHub repo. The bot runs around the clock, which would use up a private repo's
   free minutes.
4. Repo Settings > Secrets and variables > Actions > New repository secret, twice:
   - `BLUESKY_HANDLE`, e.g. `yourbot.bsky.social`
   - `BLUESKY_APP_PASSWORD`
5. Actions tab > Weather bot > Run workflow > `start-bot`. Later uploads of changed files restart it automatically.

Other choices in that menu: `dry-run` prints without posting, `test-post` sends one test post, `label-bot` adds
Bluesky's "bot" label.

**To stop the bot:** disable the Weather bot workflow in the Actions tab, then cancel the run in progress.

## What it posts

Defaults, all in `config.toml`:

| Event | Posts when | Posts again |
|---|---|---|
| Wind gust | 58 mph / 50 kt (gust or PK WND); 69 mph / 60 kt in Alaska; 100 mph / 87 kt at MWN | 5 kt (6 mph) higher, or after 12 h |
| Blizzard | first qualifying report, then verified at 3 h | every 3 h more |
| Tornado, waterspout, funnel cloud | any report | after 2 h |
| Hail | GR | after 3 h |
| Thundersnow | TS and SN together | after 6 h |
| Snow rate | SNINCR of 2 in or more | 1 in higher, or after 6 h |
| Heavy snow (off by default) | +SN, visibility 1/4 mi or less | after 12 h |
| Ice accretion | 0.25 in (I1/I3/I6) | 0.25 in more, or after 12 h |
| Heavy rain | 1.00 in within the hour | 0.50 in more, or after 3 h |
| Sea-level pressure | 28.64 inHg / 970 mb or lower; 28.05 / 950 in Alaska | 0.12 inHg / 4 mb lower, or after 24 h |
| Pressure change | 0.35 inHg / 12 mb in 3 h, up or down | 0.09 inHg / 3 mb more, or after 12 h |
| Cold / wind chill / heat | -25F / -45F / 112F; Alaska -50F / -65F; northern states 100F heat | 5 / 10 / 2 degrees, or after 18 h |

**Blizzard rule.** Wind or gust of 35 mph or more, visibility 1/4 mi or less, and SN/BLSN/SG (DRSN does not count).
Verified means a qualifying report in every clock hour and at least 3 hours from first to last. That is stricter than the
New England Blizzard Atlas, which counts 3 consecutive clock hours. It is an automated check, not NWS verification.
AWOS sites without a present-weather sensor cannot trigger it.

**Quality control.** Ignored: winds over 104 mph (90 kt) and gusts more than 52 mph (45 kt) above the sustained wind (MWN exempt);
temperatures more than 30F from the median of stations within 150 km; big rain totals without real rain falling;
impossible ice totals.

**Caps.** 8 posts per scan and 120 per 24 h, of which at most 40 can be minor kinds.

## Timing

Each run scans every 2 minutes for 5.5 hours, then starts the next run. An hourly schedule restarts the chain if it ever
breaks. At startup it reads the past 4 hours, and it posts anything up to 3 hours old that it has not posted yet.

## Try it on a past storm

    pip install -r requirements.txt
    python3 bot.py --replay 2022-01-29 --hours 36 --images out

Prints every post it would have made and saves the images in `out`. Good for tuning thresholds. Nothing is sent.

## Other regions

Change `states` in `config.toml`, then run `python3 build_stations.py`. Names in `stations.json` can be edited by hand.
Per-state and per-station thresholds go under `[states.XX]` and `[stations.XXX]`.

## Data

- [Aviation Weather Center](https://aviationweather.gov/data/api/) METAR cache for the 2-minute scans
- [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) for the 4-hour catch-up at startup, and as backup
- Map background: elevation from [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/); coast, lakes, borders
  and interstates from [Natural Earth](https://www.naturalearthdata.com/); counties from the US Census Bureau via us-atlas;
  towns from [GeoNames](https://www.geonames.org/) (CC BY 4.0). Rebuild with `tools/build_basemap.py`.
- Font: Inter (SIL Open Font License, see `fonts/INTER-LICENSE.txt`)

To turn images off, set `images = false` in `config.toml`. To zoom, change `map_height_degrees` there; smaller is closer.
