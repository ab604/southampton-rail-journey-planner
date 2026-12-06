"""Shared settings and paths for the numbered pipeline scripts."""

from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
INTERIM = ROOT / "data" / "interim"
OUTPUT = ROOT / "output"

# --- Timetable source ------------------------------------------------------
# GTFS built by Planar Network's dtd2mysql from the RDG timetable feed
# (RJTTC*.ZIP). Pin a release tag for reproducibility.
GTFS_REPO = "planarnetwork/gb-transit"
GTFS_TAG = "feed-2026-12-06"
GTFS_ASSET = "gtfs-national-rail-only.zip"

# --- Origin ----------------------------------------------------------------
ORIGIN_CRS = "SOU"  # Southampton Central

# --- Routing window (mirrors r5r travel_time_matrix(time_window = 120)) ----
# One earliest-arrival search per departure minute 09:00..10:59, then
# percentiles of (arrival - departure minute) across those 120 searches.
DEPART_START_S = 9 * 3600
TIME_WINDOW_MIN = 120
PERCENTILES = (25, 50, 75)

# --- Profiles ----------------------------------------------------------------
# Each script takes --profile (default "sou2h"). A profile sets the search
# horizon, the map bands and where outputs go.
#   max_trip_min   search horizon (journeys longer than this are "not reached")
#   cutoff_min     median <= cutoff -> main dataset; (cutoff, max] -> context
#   band_width_min map colour band width
#   max_bands      bands beyond this fold into a final "N+" band
#   next_day       also load the following day's timetable (+24 h), so
#                  journeys that run overnight or finish next morning count
#   exclude_crs    stations left out of the outputs
PROFILES = {
    "sou2h": {
        "title": "within 2 hours",
        "max_trip_min": 150,
        "cutoff_min": 120,
        "band_width_min": 15,
        "max_bands": 8,
        "band_unit": "min",
        "next_day": False,
        "exclude_crs": (),
        "out_dir": OUTPUT,
        "main_csv": "stations_2h.csv",
        "context_csv": "stations_120_150.csv",
        "map_html": "sou_2h_map.html",
        "spot_check_csv": "spot_check.csv",
        "reference": "nre_spot_check_{date}.csv",
        "spot_horizon_min": 240,
    },
    "gb": {
        "title": "to every mainland GB station",
        "max_trip_min": 30 * 60,
        "cutoff_min": 30 * 60,
        "band_width_min": 60,
        "max_bands": 12,
        "band_unit": "h",
        "next_day": True,
        # Isle of Wight (Island Line): not mainland, and only reachable by ferry.
        # GWR test locations (QGD/QGO) are not real stations.
        "exclude_crs": ("RYP", "RYD", "RYR", "SAB", "BDN", "SAN", "LKE", "SHN", "QGD", "QGO"),
        "out_dir": OUTPUT / "gb",
        "main_csv": "stations_gb.csv",
        "context_csv": None,
        "map_html": "sou_gb_map.html",
        "spot_check_csv": "spot_check_gb.csv",
        "reference": "nre_spot_check_gb_{date}.csv",
        "spot_horizon_min": 30 * 60,
    },
}


def profile() -> tuple[str, dict]:
    """Profile chosen with --profile NAME on the command line."""
    import argparse

    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--profile", default="sou2h", choices=sorted(PROFILES))
    args, _ = ap.parse_known_args()
    return args.profile, PROFILES[args.profile]


def work_dir(name: str) -> Path:
    """Per-profile folder for the network and routing results."""
    return INTERIM / name

DEFAULT_MCT_S = 5 * 60  # used only if a station has no minimum connection time

# Route types counted as "rail". 714 = rail replacement bus, 3 = bus.
RAIL_ROUTE_TYPES = ("2",)
REPLACEMENT_ROUTE_TYPES = ("714", "3")

# Fixed links (RDG "fixed/additional links") usable between stations.
# A link is used only if every part of its mode is in this set, so
# BUS, FERRY and mixed BUS|WALK links are excluded from a rail-only map.
LINK_MODES_ALLOWED = {"WALK", "TUBE", "METRO", "TRAM", "TRANSFER"}
# Where minimum connection times apply around a fixed link: "from", "to",
# "both" or "none" (see csa.py). "both" matched the National Rail journey
# planner to the minute on all 10 spot-checks, including onward trains after
# crossing London; the others were up to 44 min optimistic.
LINK_RULE = "both"

# --- Choosing a "normal weekday" -------------------------------------------
# England & Wales bank holidays inside the feed period (gov.uk).
BANK_HOLIDAYS = {
    date(2026, 12, 25),
    date(2026, 12, 28),  # Boxing Day substitute (26 Dec is a Saturday)
    date(2027, 1, 1),
}
# Avoid the Christmas / New Year shoulder entirely (reduced and
# engineering-heavy timetables).
AVOID_PERIODS = [(date(2026, 12, 19), date(2027, 1, 4))]
# Region used to look for engineering works: roughly 2.5 h of rail from
# Southampton (Exeter-ish to Kent, south coast to the Midlands edge).
REGION_BBOX = {"lat_min": 50.3, "lat_max": 52.6, "lon_min": -3.8, "lon_max": 1.5}
