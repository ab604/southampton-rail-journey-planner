"""03 Build the routing network for the chosen date.

Usage: 03_build_network.py [--profile sou2h|gb]

Outputs (data/interim/<profile>/network/):
  stations.parquet     one row per parent station: idx, station_id, crs, name,
                       lat, lon, mct_s (minimum connection time), rail_served
  connections.parquet  elementary train hops (stop i -> stop i+1 of a trip)
                       in the search window, sorted by departure
  links.parquet        fixed links (walk/Tube/etc. between stations) valid on
                       the date, with their time-of-day windows
  inseat.parquet       stay-in-seat transfers (trains that join / divide)
  trips.parquet        trip index -> GTFS trip, service id, day offset
  meta.json            date, counts and checks

With the profile's next_day option, the following day's trains are added with
times shifted by +24 h, so journeys can continue overnight / next morning.
"""

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg  # noqa: E402
import gtfs  # noqa: E402

GTFS_DIR = cfg.INTERIM / "gtfs" / cfg.GTFS_TAG
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_S = 86_400


def day_trips(day: date, offset: int) -> pl.DataFrame:
    """Rail trips running on `day`, tagged with a day offset (0 or 1)."""
    return (
        gtfs.read(GTFS_DIR, "trips")
        .join(gtfs.active_service_ids(GTFS_DIR, day), on="service_id")
        .join(gtfs.read(GTFS_DIR, "routes").select("route_id", "route_type"), on="route_id")
        .filter(pl.col("route_type").is_in(cfg.RAIL_ROUTE_TYPES))
        .select("trip_id", "route_id", "trip_short_name", "trip_headsign",
                day_offset=pl.lit(offset, pl.Int8))
        .collect()
    )


def main() -> None:
    name, prof = cfg.profile()
    out = cfg.work_dir(name) / "network"
    out.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(
        json.loads((cfg.INTERIM / "chosen_date.json").read_text())["date"]
    )
    ymd = day.strftime("%Y%m%d")
    weekday = WEEKDAYS[day.weekday()]

    # --- stations -----------------------------------------------------------
    lookup = gtfs.station_lookup(GTFS_DIR)
    stops = gtfs.read(GTFS_DIR, "stops").collect()
    transfers = gtfs.read(GTFS_DIR, "transfers").collect()

    mct = transfers.filter(
        (pl.col("transfer_type") == "2")
        & (pl.col("from_stop_id") == pl.col("to_stop_id"))
        & pl.col("from_trip_id").is_null()
        & pl.col("mode").is_null()
    ).select(station_id="from_stop_id", mct_s=pl.col("min_transfer_time").cast(pl.Int32))

    stations = (
        stops.filter(pl.col("location_type") == "1")
        .select(
            station_id="stop_id",
            crs="stop_code",
            name="stop_name",
            lat=pl.col("stop_lat").cast(pl.Float64),
            lon=pl.col("stop_lon").cast(pl.Float64),
        )
        .join(mct, on="station_id", how="left")
        .with_columns(
            mct_missing=pl.col("mct_s").is_null(),
            mct_s=pl.col("mct_s").fill_null(cfg.DEFAULT_MCT_S),
        )
        .sort("station_id")
        .with_row_index("idx")
        .with_columns(pl.col("idx").cast(pl.Int32))
    )
    sidx = stations.select("station_id", "idx")

    # --- trips running on the date (and the next day, if asked) -------------
    days = [(day, 0)] + ([(day + timedelta(days=1), 1)] if prof["next_day"] else [])
    trips = (
        pl.concat([day_trips(d, k) for d, k in days])
        .sort("day_offset", "trip_id")
        .with_row_index("trip")
        .with_columns(pl.col("trip").cast(pl.Int32))
    )

    # --- connections ---------------------------------------------------------
    window_end = cfg.DEPART_START_S + (cfg.TIME_WINDOW_MIN + prof["max_trip_min"]) * 60
    shift = pl.col("day_offset").cast(pl.Int32) * DAY_S
    st = (
        gtfs.read(GTFS_DIR, "stop_times")
        .join(trips.lazy().select("trip_id", "trip", "day_offset"), on="trip_id")
        .join(lookup.lazy(), on="stop_id")
        .join(sidx.lazy(), on="station_id")
        .select(
            "trip",
            pl.col("stop_sequence").cast(pl.Int32),
            "idx",
            arrival_time=gtfs.hms_to_s("arrival_time") + shift,
            departure_time=gtfs.hms_to_s("departure_time") + shift,
            can_board=pl.col("pickup_type").fill_null("0") != "1",
            can_alight=pl.col("drop_off_type").fill_null("0") != "1",
        )
        .sort("trip", "stop_sequence")
        .collect()
    )
    # A destination must be a station where a train calls
    # (excludes bus stops and Underground-only stops reached by links).
    served = (
        st.filter(pl.col("can_board") | pl.col("can_alight"))
        .select("idx").unique().with_columns(rail_served=pl.lit(True))
    )
    stations = stations.join(served, on="idx", how="left").with_columns(
        pl.col("rail_served").fill_null(False)
    )

    connections = (
        st.with_columns(
            to_idx=pl.col("idx").shift(-1).over("trip"),
            arr_s=pl.col("arrival_time").shift(-1).over("trip"),
            to_can_alight=pl.col("can_alight").shift(-1).over("trip"),
        )
        .filter(pl.col("to_idx").is_not_null())
        .select(
            "trip",
            from_idx="idx",
            to_idx=pl.col("to_idx").cast(pl.Int32),
            dep_s="departure_time",
            arr_s=pl.col("arr_s").cast(pl.Int32),
            can_board="can_board",
            can_alight="to_can_alight",
        )
        .filter(pl.col("dep_s").is_between(cfg.DEPART_START_S, window_end))
        .sort("dep_s", "arr_s", "trip")
    )
    bad = connections.filter(pl.col("arr_s") < pl.col("dep_s"))
    if bad.height:
        raise ValueError(f"{bad.height} connections arrive before they depart")

    # --- fixed links --------------------------------------------------------
    # Validity is taken from the chosen date; time windows are times of day
    # (csa.py compares them modulo 24 h).
    links = (
        transfers.filter(
            pl.col("mode").is_not_null()
            & (pl.col("from_stop_id") != pl.col("to_stop_id"))
            & pl.col("from_trip_id").is_null()
            & (pl.col(weekday).fill_null("1") == "1")
            & (pl.col("start_date").fill_null("00000000") <= ymd)
            & (pl.col("end_date").fill_null("99999999") >= ymd)
        )
        .with_columns(
            pl.col("start_time").fill_null("00:00:00"),
            pl.col("end_time").fill_null("23:59:59"),
        )
        .with_columns(gtfs.hms_to_s("start_time"), gtfs.hms_to_s("end_time"))
        .join(sidx.rename({"station_id": "from_stop_id", "idx": "from_idx"}), on="from_stop_id")
        .join(sidx.rename({"station_id": "to_stop_id", "idx": "to_idx"}), on="to_stop_id")
        .filter(
            pl.col("mode")
            .str.split("|")
            .list.eval(pl.element().is_in(list(cfg.LINK_MODES_ALLOWED)))
            .list.all()
        )
        .select(
            "from_idx",
            "to_idx",
            "mode",
            dur_s=pl.col("min_transfer_time").cast(pl.Int32),
            start_s="start_time",
            end_s="end_time",
        )
    )

    # --- stay-in-seat transfers (within the same day's trips) --------------
    tid = trips.select("trip_id", "trip", "day_offset")
    inseat = (
        transfers.filter(pl.col("transfer_type") == "4")
        .join(tid.rename({"trip_id": "from_trip_id", "trip": "from_trip"}), on="from_trip_id")
        .join(tid.rename({"trip_id": "to_trip_id", "trip": "to_trip"}),
              on=["to_trip_id", "day_offset"])
        .join(lookup.rename({"stop_id": "from_stop_id"}), on="from_stop_id")
        .join(sidx, on="station_id")
        .select("from_trip", "to_trip", at_idx="idx")
        .unique()
    )

    stations.write_parquet(out / "stations.parquet")
    connections.write_parquet(out / "connections.parquet")
    links.write_parquet(out / "links.parquet")
    inseat.write_parquet(out / "inseat.parquet")
    trips.write_parquet(out / "trips.parquet")

    meta = {
        "profile": name,
        "date": day.isoformat(),
        "days_loaded": [d.isoformat() for d, _ in days],
        "gtfs_tag": cfg.GTFS_TAG,
        "stations": stations.height,
        "stations_without_mct": int(stations["mct_missing"].sum()),
        "stations_rail_served": int(stations["rail_served"].sum()),
        "rail_trips": trips.height,
        "connections_in_window": connections.height,
        "fixed_links": links.height,
        "fixed_link_modes": dict(links.group_by("mode").len().iter_rows()),
        "inseat_transfers": inseat.height,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
