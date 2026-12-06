"""Small GTFS helpers built on polars (lazy where the files are large)."""

from datetime import date
from pathlib import Path

import polars as pl


def read(gtfs_dir: Path, name: str) -> pl.LazyFrame:
    """Lazily read a GTFS table with every column as string."""
    return pl.scan_csv(gtfs_dir / f"{name}.txt", infer_schema=False)


def hms_to_s(col: str) -> pl.Expr:
    """'HH:MM:SS' (HH may exceed 23) -> seconds after midnight, as Int32."""
    parts = pl.col(col).str.split(":")
    return (
        parts.list.get(0).cast(pl.Int32) * 3600
        + parts.list.get(1).cast(pl.Int32) * 60
        + parts.list.get(2).cast(pl.Int32)
    ).alias(col)


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def active_service_ids(gtfs_dir: Path, day: date) -> pl.LazyFrame:
    """service_id values running on `day`, from calendar + calendar_dates."""
    ymd = day.strftime("%Y%m%d")
    weekday = _WEEKDAYS[day.weekday()]

    from_calendar = (
        read(gtfs_dir, "calendar")
        .filter(
            (pl.col(weekday) == "1")
            & (pl.col("start_date") <= ymd)
            & (pl.col("end_date") >= ymd)
        )
        .select("service_id")
    )
    exceptions = read(gtfs_dir, "calendar_dates").filter(pl.col("date") == ymd)
    added = exceptions.filter(pl.col("exception_type") == "1").select("service_id")
    removed = exceptions.filter(pl.col("exception_type") == "2").select("service_id")

    return (
        pl.concat([from_calendar, added])
        .unique()
        .join(removed, on="service_id", how="anti")
    )


def station_lookup(gtfs_dir: Path) -> pl.DataFrame:
    """Map every stop_id (platform or station) to its parent station."""
    stops = read(gtfs_dir, "stops").collect()
    return stops.select(
        "stop_id",
        station_id=pl.when(pl.col("parent_station").is_not_null())
        .then(pl.col("parent_station"))
        .otherwise(pl.col("stop_id")),
    )
