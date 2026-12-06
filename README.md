# Rail journey times from Southampton Central

Interactive maps of how long it takes to reach GB railway stations from
Southampton Central (SOU) by rail. The times are calculated from the real
timetable for a normal weekday (Wednesday 16 December 2026). There are two
profiles, run by the same scripts:

| Profile | What | Outputs |
|---|---|---|
| `sou2h` (default) | Stations within 2 hours, 15-minute bands, with a 120–150 min context layer | `output/sou_2h_map.html`, `output/stations_2h.csv`, `output/stations_120_150.csv`, `output/spot_check.csv` |
| `gb` | Every mainland GB station (2,569), hourly bands, overnight journeys included | `output/gb/sou_gb_map.html`, `output/gb/stations_gb.csv`, `output/gb/spot_check_gb.csv` |

**Two measures** are given for each station. A switch in the map's legend
chooses which one sets the colours.

- **Door to door** (`p25`, `p50`, `p75`): someone ready to leave at a random
  minute between 09:00 and 10:59, *including the wait* for the next train.
  This is r5r's `time_window` definition. Where trains are infrequent it's
  dominated by waiting. Millbrook is a 3-minute ride but has about one train
  an hour, so its door-to-door median is 32 min (IQR 17–47).
- **Train journey** (`ride_p50`, `ride_min`): first departure to arrival, as
  a timetable or National Rail shows it, over the distinct journeys used in
  the window (`journeys`). For Millbrook this is 3 min.

The `sou2h` main and context sets, and the default map colours, use the
door-to-door median. Each time band in the legend has a checkbox (with
all/none shortcuts) to show or hide those stations. Bands follow the measure
selected, so a station can move band when you switch.

CSV columns: station, crs, lat, lon, p25, p50, p75, iqr, ride_p50, ride_min,
journeys, changes (most common), final_leg (RAIL, or the link mode if the last
leg is a Tube or walk), reachable_minutes, example_0900 (the journey for
someone ready at 09:00), example_arrive. All times are in minutes. A `+1` in
a time means the next day.

## Method

1. **Timetable** (`01_get_gtfs.py`). The source is the RDG national timetable
   feed, `RJTTC999.ZIP` (valid 6 Dec 2026 to 6 Mar 2027). It's used as GTFS,
   as converted by Planar Network's `dtd2mysql` and published at
   [planarnetwork/gb-transit](https://github.com/planarnetwork/gb-transit),
   release `feed-2026-12-06`, national-rail-only feed. The conversion keeps
   the timetable's short-term overlays and cancellations, the minimum change
   time at every station, the fixed links between stations (London Tube and
   walk links, with day and time windows), and stay-in-seat transfers for
   trains that join or divide.
2. **Date** (`02_choose_date.py`). The date is **Wednesday 16 December 2026**,
   a normal weekday. It is not the day the analysis was run. The script checks
   every Tue–Thu in the feed, excluding bank holidays and 19 Dec – 4 Jan, and
   counts trains and rail replacement buses in southern England. Between 09:00
   and 13:30 the only replacement bus on any candidate date is a permanent
   link in Wales, so the engineering works seen in late January and
   mid-February are overnight only. The earliest qualifying Wednesday was
   chosen because short-term changes are loaded only a few weeks ahead, so
   far-off dates look clean simply because their works aren't known yet.
   16 Dec is after the 13 Dec timetable change and has a full service.
3. **Network** (`03_build_network.py`). Platforms are merged into stations,
   and each train becomes a series of station-to-station hops. Pick-up-only
   and set-down-only stops are respected. Fixed links are kept for walk, Tube,
   metro, tram and transfer modes; bus and ferry links are dropped. The `gb`
   profile also loads Thursday 17 Dec, shifted by 24 hours, so journeys can
   continue overnight or the next morning (Thurso, Wick and others arrive the
   next day).
4. **Routing** (`csa.py`, `04_route.py`). A Connection Scan Algorithm finds
   the earliest arrival at every station. It runs once for each departure
   minute from 09:00 to 10:59 (120 runs), with a horizon of 150 min (`sou2h`)
   or 30 h (`gb`). Changing trains takes the station's minimum change time.
   A Tube or walk link adds the change time of the station you leave, then
   the link time, then the change time of the station you reach before the
   next train. This rule matched National Rail on every spot-check; ignoring
   change times made cross-London journeys up to 55 min too fast. Changes are
   counted as National Rail counts them, with a Tube or walk leg counting as a
   leg.
5. **Summary and map** (`05_outputs.py`). Percentiles are taken over the 120
   departure minutes (inverted-CDF, so each value is a real journey time). A
   minute with no journey within the horizon counts as infinite. Destinations
   are stations with at least one train calling, one per CRS code. The `gb`
   profile excludes the Isle of Wight (not mainland, and reachable only by
   ferry) and two GWR test locations. The maps use MapLibre GL with Esri's
   Light Gray Canvas Base vector basemap. Library, map style and data are
   embedded in one HTML file; the basemap tiles, fonts and icons load from
   Esri.
6. **Spot-check** (`06_spot_check.py`). See below.

Run it:

```sh
uv sync
uv run python -I -X utf8 scripts/01_get_gtfs.py
uv run python -I -X utf8 scripts/02_choose_date.py
for p in sou2h gb; do
  for s in 03_build_network 04_route 05_outputs 06_spot_check; do
    uv run python -I -X utf8 scripts/$s.py --profile $p
  done
done
```

`sou2h` takes about 10 s. `gb` takes about 1 min, mostly the 120 searches at
about 0.5 s each over 377,000 train hops across two days. Settings are in
`scripts/config.py`.

## Publishing to the website

The maps are published in a Quarto blog post
([ab604.uk/blog/2026-12-06-rail-times](https://ab604.uk/blog/2026-12-06-rail-times/)).
The post's folder holds copies of the maps and CSVs, listed under `resources:`
so Quarto copies them into `_site`. The map HTML files aren't committed here;
the scripts regenerate them. After rerunning the pipeline (for example for a
new timetable), refresh the copies:

```sh
P=<website>/blog/2026-12-06-rail-times
cp output/gb/sou_gb_map.html output/sou_2h_map.html output/gb/stations_gb.csv output/stations_2h.csv "$P/"
```

Then render the site, commit and push as usual. The panels collapse to their
titles on narrow screens (under 640 px, including a narrow iframe).

## Spot-checks against the National Rail journey planner

The comparison uses the same date, departing at or after 09:00 (planner
fetched 6 Dec 2026). The table shows the earliest arrival. Every arrival time
matches, to the minute. Reference journeys are in `data/reference/`.

| Station | Type | National Rail | Model |
|---|---|---|---|
| Bournemouth | direct | 09:53 | 09:53 |
| Bristol Temple Meads | direct | 10:53 | 10:53 |
| London Waterloo | direct | 10:20 | 10:20 |
| Dorchester South | direct | 10:49 | 10:49 |
| Maidenhead | one change | 10:46 | 10:46 |
| Gatwick Airport | one change | 10:49 | 10:49 |
| Guildford | one change | 10:32 | 10:32 |
| London Kings Cross | cross-London | 10:53 | 10:53 |
| Milton Keynes Central | cross-London | 12:07 | 12:07 |
| Luton | cross-London | 11:40 | 11:40 |
| Cardiff Central | direct | 11:46 | 11:46 |
| Penzance | one change | 15:03 | 15:03 |
| Manchester Piccadilly | cross-London | 13:19 | 13:19 |
| Norwich | cross-London | 13:18 | 13:18 |
| Newcastle | cross-London | 14:09 | 14:09 |
| Edinburgh | cross-London | 15:38 | 15:38 |
| Holyhead | three changes | 15:40 | 15:40 |
| Inverness | cross-London | 20:08 | 20:08 |
| Fort William | long distance | 22:06 | 22:06 |
| Thurso | overnight | 10:59 next day | 10:59 next day |

## Known limitations

- **Planned timetable, not actual running.** The feed is a snapshot from
  6 Dec 2026. Later short-notice changes and real-world delays aren't
  included.
- **GTFS conversion, not raw CIF.** The spot-checks agree with National Rail.
  With Rail Data Marketplace access, the conversion could be cross-checked
  against the raw CIF.
- **Change counts can be higher than National Rail's.** Routing finds the
  earliest arrival exactly, but where several routes arrive at the same time
  it doesn't always pick the one with the fewest changes. For example,
  Manchester goes via Clapham Junction and Vauxhall (3 changes) rather than
  Waterloo and the Tube (2), with the same arrival. This is more common on
  long or overnight journeys. A routing method that also minimises changes
  would fix it, at roughly 3× the run time.
- **Train-journey medians and few trains.** The train-journey median counts
  each distinct journey once, while door to door counts every minute. For
  stations with one or two journeys a day, a later departure that misses the
  last connection and arrives the next morning can make the train-journey
  median longer than door to door (Fort William, Mallaig).
- **Next-day fixed links** use the chosen date's validity (day of week and
  date range); time-of-day windows are applied.
- **Rail replacement buses and bus or ferry links are excluded.** There were
  no replacement buses in the 2-hour region's travel window. The Isle of
  Wight is left out.
- **Station-level routing.** Platform-specific change times aren't modelled;
  each station's minimum change time is used throughout.
- **Underground-only stations aren't destinations.** Elizabeth line and
  Overground stations are included because they're in the RDG feed.
- **Map tiles need an internet connection.** The basemap is Esri Light Gray
  Canvas Base (vector), used under the Esri Master License Agreement with the
  required "Powered by Esri" attribution.
- **Licences.** The code in this repository is under the MIT licence (see
  `LICENSE`). The MIT licence doesn't cover the data. Timetable data comes
  under the Rail Settlement Plan data licence, station data from NaPTAN
  (OGL v3) and the NRE Knowledgebase. MapLibre GL JS, bundled into the
  generated maps, is BSD-3. Raw and intermediate data are not committed
  (`data/raw` and `data/interim` are in `.gitignore`).
