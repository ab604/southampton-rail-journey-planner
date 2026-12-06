"""06 Compare model journeys with the National Rail journey planner.

Reference: data/reference/nre_spot_check_<date>.csv, the earliest-arriving
journey shown by ojp.nationalrail.co.uk for SOU -> CRS departing at or after
09:00 on the routing date (fetched 2026-12-06).

For each fixed-link rule (see csa.py) the model's 09:00 earliest-arrival
journey is compared with NRE. Writes output/spot_check.csv.
"""

import json
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg  # noqa: E402
import csa  # noqa: E402

RULES = ("none", "from", "to", "both")


def hhmm(s: int) -> str:
    return f"{s // 3600 % 24:02d}:{s // 60 % 60:02d}" + ("+1" if s >= 86_400 else "")


def to_min(hm: str) -> int:
    """'HH:MM', or 'HH:MM+1' for the next day -> minutes after midnight."""
    next_day = hm.endswith("+1")
    h, m = hm.removesuffix("+1").split(":")
    return int(h) * 60 + int(m) + (1440 if next_day else 0)


def main() -> None:
    name, prof = cfg.profile()
    work = cfg.work_dir(name)
    NET = work / "network"
    # Longer than the profile horizon where the network allows, so slow
    # journeys still compare (network covers 09:00 + window + horizon).
    spot_horizon_s = prof["spot_horizon_min"] * 60
    day = json.loads((NET / "meta.json").read_text())["date"]
    ref = pl.read_csv(cfg.ROOT / "data" / "reference" / prof["reference"].format(date=day))
    stations = pl.read_parquet(NET / "stations.parquet")
    idx = dict(stations.select("crs", "idx").iter_rows())
    names = dict(stations.select("crs", "name").iter_rows())
    # Journey a traveller ready at 09:00 would take under the default rule
    # (from 04_route.py: latest departure achieving the earliest arrival).
    journeys = {i: (d, c) for i, d, c in pl.read_parquet(
        work / "journeys_0900.parquet").select("idx", "depart", "changes").iter_rows()}
    net = csa.Network.load(NET)
    origin = idx[cfg.ORIGIN_CRS]

    runs = {r: csa.earliest_arrival(net, origin, cfg.DEPART_START_S,
                                    spot_horizon_s, record=True, link_rule=r)
            for r in RULES}

    rows = []
    for r in ref.iter_rows(named=True):
        i = idx[r["crs"]]
        row = {"station": names[r["crs"]], "crs": r["crs"], "type": r["type"],
               "nre_arrive": r["nre_arrive"], "nre_changes": r["nre_changes"]}
        for rule, res in runs.items():
            if res.arr[i] >= csa.INF:
                row[f"arr_{rule}"], row[f"diff_{rule}"] = None, None
                continue
            row[f"arr_{rule}"] = hhmm(res.arr[i])
            row[f"diff_{rule}"] = res.arr[i] // 60 - to_min(r["nre_arrive"])
        j = journeys.get(i)
        row["model_depart"], row["model_changes"] = (j[0], j[1]) if j else (None, None)
        rows.append(row)

    out = pl.DataFrame(rows).select(
        "station", "crs", "type", "nre_arrive", "nre_changes", "model_depart",
        "model_changes", *[f"arr_{r}" for r in RULES], *[f"diff_{r}" for r in RULES],
    )
    prof["out_dir"].mkdir(parents=True, exist_ok=True)
    out.write_csv(prof["out_dir"] / prof["spot_check_csv"])
    with pl.Config(tbl_rows=20, tbl_width_chars=250):
        print(out)
    for r in RULES:
        d = out[f"diff_{r}"]
        print(f"rule {r:<5} exact {int((d == 0).sum())}/{out.height}  "
              f"mean |diff| {d.abs().mean():.1f} min")


if __name__ == "__main__":
    main()
