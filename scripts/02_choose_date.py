"""02 Choose a "normal weekday" inside the timetable period.

For each Tue/Wed/Thu in the feed (excluding bank holidays and the Christmas
period) count, within the southern-England region:
  * rail trips running,
  * rail replacement / bus trips running, all day and 09:00-13:30 (a proxy
    for engineering works),
  * trains leaving Southampton Central between 09:00 and 11:00.
A normal day has (near) zero replacement buses and a full rail service.
Writes data/interim/date_check.csv and data/interim/chosen_date.json.

Usage: 02_choose_date.py [YYYY-MM-DD]   (optional manual override)
"""

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg  # noqa: E402
import gtfs  # noqa: E402

GTFS_DIR = cfg.INTERIM / "gtfs" / cfg.GTFS_TAG


def candidate_dates(start: date, end: date) -> list[date]:
    days = []
    d = start
    while d <= end:
        avoid = any(a <= d <= b for a, b in cfg.AVOID_PERIODS)
        if d.weekday() in (1, 2, 3) and d not in cfg.BANK_HOLIDAYS and not avoid:
            days.append(d)
        d += timedelta(days=1)
    return days


def main() -> None:
    feed = gtfs.read(GTFS_DIR, "feed_info").collect().row(0, named=True)
    start = datetime.strptime(feed["feed_start_date"], "%Y%m%d").date()
    end = datetime.strptime(feed["feed_end_date"], "%Y%m%d").date()

    bb = cfg.REGION_BBOX
    stops = gtfs.read(GTFS_DIR, "stops").with_columns(
        pl.col("stop_lat").cast(pl.Float64), pl.col("stop_lon").cast(pl.Float64)
    )
    region_stops = stops.filter(
        pl.col("stop_lat").is_between(bb["lat_min"], bb["lat_max"])
        & pl.col("stop_lon").is_between(bb["lon_min"], bb["lon_max"])
    ).select("stop_id")
    sou_ids = stops.filter(pl.col("stop_code") == cfg.ORIGIN_CRS).select("stop_id")

    stop_times = gtfs.read(GTFS_DIR, "stop_times").select(
        "trip_id", "stop_id", "departure_time", "pickup_type"
    )
    region_trips = (
        stop_times.join(region_stops, on="stop_id").select("trip_id").unique()
    )
    # Replacement buses only matter if they run during the travel window
    # (first departure 09:00, last arrival by 13:30).
    region_daytime_trips = (
        stop_times.join(region_stops, on="stop_id")
        .group_by("trip_id")
        .agg(first=pl.col("departure_time").min(), last=pl.col("departure_time").max())
        .filter((pl.col("first") <= "13:30:00") & (pl.col("last") >= "09:00:00"))
        .select("trip_id")
    )
    sou_morning_trips = (
        stop_times.join(sou_ids, on="stop_id")
        .filter(
            pl.col("departure_time").is_between(pl.lit("09:00:00"), pl.lit("10:59:59"))
            & (pl.col("pickup_type") != "1")
        )
        .select("trip_id")
        .unique()
    )

    trips = (
        gtfs.read(GTFS_DIR, "trips")
        .join(gtfs.read(GTFS_DIR, "routes").select("route_id", "route_type"), on="route_id")
        .select("trip_id", "service_id", "route_type")
        .with_columns(
            in_region=pl.col("trip_id").is_in(region_trips.collect()["trip_id"].implode()),
            in_region_daytime=pl.col("trip_id").is_in(
                region_daytime_trips.collect()["trip_id"].implode()
            ),
            sou_morning=pl.col("trip_id").is_in(
                sou_morning_trips.collect()["trip_id"].implode()
            ),
        )
        .collect()
    )

    rows = []
    for d in candidate_dates(start, end):
        active = gtfs.active_service_ids(GTFS_DIR, d).collect()
        t = trips.join(active, on="service_id")
        rail = pl.col("route_type").is_in(cfg.RAIL_ROUTE_TYPES)
        repl = pl.col("route_type").is_in(cfg.REPLACEMENT_ROUTE_TYPES)
        rows.append(
            t.select(
                date=pl.lit(d),
                weekday=pl.lit(d.strftime("%a")),
                rail_trips_region=(rail & pl.col("in_region")).sum(),
                replacement_trips_region=(repl & pl.col("in_region")).sum(),
                replacement_trips_region_daytime=(repl & pl.col("in_region_daytime")).sum(),
                sou_departures_09_11=(rail & pl.col("sou_morning")).sum(),
            )
        )
    check = pl.concat(rows).with_columns(
        rail_vs_median=(
            pl.col("rail_trips_region")
            / pl.col("rail_trips_region").median().over("weekday")
        ).round(3),
        sou_vs_median=(
            pl.col("sou_departures_09_11")
            / pl.col("sou_departures_09_11").median().over("weekday")
        ).round(3),
    )
    check.write_csv(cfg.INTERIM / "date_check.csv")

    with pl.Config(tbl_rows=100, tbl_width_chars=200):
        print(check)

    if len(sys.argv) > 1:
        chosen = date.fromisoformat(sys.argv[1])
        reason = "manual override"
    else:
        # Earliest Wednesday with the baseline (minimum) number of daytime
        # replacement buses in the region, a full regional rail service and
        # a full Southampton morning service. Earliest, because short-term
        # (STP) amendments such as engineering works are only loaded a few
        # weeks ahead: far-future dates look "clean" because they are unknown.
        daytime = pl.col("replacement_trips_region_daytime")
        ok = check.filter(
            (daytime == daytime.min())
            & (pl.col("weekday") == "Wed")
            & (pl.col("rail_vs_median") >= 0.995)
            & (pl.col("sou_vs_median") >= 1.0)
        ).sort("date")
        chosen = ok["date"][0]
        reason = (
            "earliest Wednesday with baseline daytime replacement buses "
            "and full rail service"
        )

    pick = check.filter(pl.col("date") == chosen).row(0, named=True)
    pick["date"] = chosen.isoformat()
    pick["reason"] = reason
    (cfg.INTERIM / "chosen_date.json").write_text(json.dumps(pick, indent=2))
    print(f"\nChosen date: {chosen:%A %d %B %Y} ({reason})")
    print(json.dumps(pick, indent=2))


if __name__ == "__main__":
    main()
