"""04 Travel times from Southampton Central to every station.

Runs an earliest-arrival search for every departure minute from 09:00 for
TIME_WINDOW_MIN minutes (the r5r time_window definition): travel time for
minute t = earliest arrival when ready to leave at t, minus t, so it includes
waiting at Southampton. Journeys longer than MAX_TRIP_MIN are not reported.

Outputs (data/interim/):
  travel_times.parquet  station idx x departure minute: tt_min, changes, last_mode
  journeys_0900.parquet legs of the journey for a traveller ready at 09:00
                        (latest departure achieving the earliest arrival)
"""

import sys
import time
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg  # noqa: E402
import csa  # noqa: E402



def hhmm(s: int) -> str:
    return f"{s // 3600 % 24:02d}:{s // 60 % 60:02d}" + ("+1" if s >= 86_400 else "")


def main() -> None:
    name, prof = cfg.profile()
    work = cfg.work_dir(name)
    NET = work / "network"
    stations = pl.read_parquet(NET / "stations.parquet")
    trips = pl.read_parquet(NET / "trips.parquet")
    origin = stations.filter(pl.col("crs") == cfg.ORIGIN_CRS)
    if origin.height != 1:
        raise ValueError(f"expected one origin station, got {origin.height}")
    origin_idx = origin["idx"][0]

    t0 = time.perf_counter()
    net = csa.Network.load(NET)
    print(f"load network     {time.perf_counter() - t0:6.2f} s "
          f"({len(net.c_dep):,} connections)")

    horizon = prof["max_trip_min"] * 60
    t0 = time.perf_counter()
    runs = [
        csa.earliest_arrival(net, origin_idx, cfg.DEPART_START_S + 60 * m, horizon,
                             record=True, link_rule=cfg.LINK_RULE)
        for m in range(cfg.TIME_WINDOW_MIN)
    ]
    elapsed = time.perf_counter() - t0
    print(f"{cfg.TIME_WINDOW_MIN} searches     {elapsed:6.2f} s "
          f"({1000 * elapsed / cfg.TIME_WINDOW_MIN:.0f} ms each)")

    # Travel time for minute m uses the earliest arrival from m. Changes and
    # the example journey come from the *latest* departure minute that still
    # reaches the station at that same time: a traveller ready at m would wait
    # at the origin for that journey rather than leave early on a slower,
    # more-change route that arrives no sooner. (Travel time is unaffected.)
    #
    # ride_min is the journey duration as a timetable shows it: first train
    # departure to arrival, i.e. travel time without the wait at the origin.
    n_min = cfg.TIME_WINDOW_MIN
    cols = {k: [] for k in ("idx", "depart_min", "tt_min", "ride_min", "first_dep_s",
                            "changes", "last_mode")}
    first_dep_cache: dict[tuple[int, int], int] = {}

    def first_dep(i: int, m: int) -> int:
        key = (i, m)
        if key not in first_dep_cache:
            legs = csa.legs(runs[m].journey[i])
            first_dep_cache[key] = next(leg[3] for leg in legs if leg[0] == "RAIL")
        return first_dep_cache[key]

    chosen: dict[int, int] = {}  # station -> run index used for the 09:00 journey
    for i in range(net.n_stations):
        if i == origin_idx:
            continue
        latest_for_arrival: dict[int, int] = {}
        for m in range(n_min - 1, -1, -1):
            a = runs[m].arr[i]
            if a < csa.INF:
                latest_for_arrival.setdefault(a, m)
        for m in range(n_min):
            a = runs[m].arr[i]
            if a >= csa.INF:
                continue
            best = runs[latest_for_arrival[a]]
            dep = first_dep(i, latest_for_arrival[a])
            cols["idx"].append(i)
            cols["depart_min"].append(m)
            cols["tt_min"].append((a - cfg.DEPART_START_S - 60 * m) / 60)
            cols["ride_min"].append((a - dep) / 60)
            cols["first_dep_s"].append(dep)
            cols["changes"].append(max(best.boardings[i] - 1, 0))
            cols["last_mode"].append(best.last_mode[i])
            if m == 0:
                chosen[i] = latest_for_arrival[a]
    tt = pl.DataFrame(cols, schema={"idx": pl.Int32, "depart_min": pl.Int16,
                                    "tt_min": pl.Float64, "ride_min": pl.Float64,
                                    "first_dep_s": pl.Int32, "changes": pl.Int16,
                                    "last_mode": pl.String})
    tt.write_parquet(work / "travel_times.parquet")

    # Journey detail for a traveller ready at 09:00, for spot-checks.
    names = dict(stations.select("idx", "name").iter_rows())
    service = dict(trips.select("trip", "trip_short_name").iter_rows())
    rows = []
    for i, m in chosen.items():
        res = runs[m]
        legs = csa.legs(res.journey[i])
        parts = []
        for mode, trp, a, ta, b, tb in legs:
            if mode == "RAIL":
                sid = "+".join(str(service[x]) for x in trp)
                parts.append(f"{hhmm(ta)} {names[a]} -> {hhmm(tb)} {names[b]} [{sid}]")
            else:
                parts.append(f"{hhmm(ta)} {names[a]} -> {hhmm(tb)} {names[b]} "
                             f"({mode.lower().replace('|', '/')})")
        first_dep = next(leg[3] for leg in legs if leg[0] == "RAIL")
        rows.append({"idx": i, "depart": hhmm(first_dep), "arrive": hhmm(res.arr[i]),
                     "changes": max(res.boardings[i] - 1, 0), "legs": " | ".join(parts)})
    pl.DataFrame(rows).write_parquet(work / "journeys_0900.parquet")
    print(f"reached at 09:00 {len(rows)} stations")

if __name__ == "__main__":
    main()
