"""Connection Scan Algorithm (earliest arrival) over station-level rail hops.

Rules
-----
* Station-level: platforms are merged into their parent station.
* Origin: you are at the origin at time t and can board any train leaving
  at or after t (no connection time at the start).
* Changing trains at a station needs that station's minimum connection
  time (MCT) from the RDG feed.
* Fixed links (walk/Tube/metro/tram between stations, e.g. Waterloo ->
  King's Cross) can be used after arriving by train, if the arrival falls in
  the link's time window. `link_rule` says where minimum connection times
  apply around a link:
    "from"  MCT of the station you leave, then the link
            (e.g. Waterloo 10:20 + 15 + 23 min Tube = King's Cross 10:58)
    "to"    link, then MCT of the station you reach before the next train
    "both"  both of the above (matches the National Rail journey planner,
            e.g. St Pancras 11:01 by Tube -> earliest Thameslink after
            11:01 + MCT)
    "none"  link time only
* Stay-in-seat transfers (trains that join/divide) carry you onto the
  continuing train with no change and no connection time.
* Pick-up only / set-down only stops are respected.
* Tie-break: earliest arrival, then fewest legs (a fixed link counts as a
  leg, as in the National Rail planner's change count).
"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

INF = 10**9


@dataclass
class Network:
    n_stations: int
    mct: list[int]
    c_trip: list[int]
    c_from: list[int]
    c_to: list[int]
    c_dep: list[int]
    c_arr: list[int]
    c_board: list[bool]
    c_alight: list[bool]
    links: dict[int, list[tuple[int, int, int, int, str]]] = field(default_factory=dict)
    inseat: dict[int, list[tuple[int, int]]] = field(default_factory=dict)

    @classmethod
    def load(cls, net_dir: Path) -> "Network":
        stations = pl.read_parquet(net_dir / "stations.parquet").sort("idx")
        conns = pl.read_parquet(net_dir / "connections.parquet").sort("dep_s", "arr_s")
        links_df = pl.read_parquet(net_dir / "links.parquet")
        inseat_df = pl.read_parquet(net_dir / "inseat.parquet")

        links: dict[int, list] = {}
        for f, t, mode, d, s, e in links_df.select(
            "from_idx", "to_idx", "mode", "dur_s", "start_s", "end_s"
        ).iter_rows():
            links.setdefault(f, []).append((t, d, s, e, mode))
        inseat: dict[int, list] = {}
        for a, b, at in inseat_df.select("from_trip", "to_trip", "at_idx").iter_rows():
            inseat.setdefault(a, []).append((b, at))

        return cls(
            n_stations=stations.height,
            mct=stations["mct_s"].to_list(),
            c_trip=conns["trip"].to_list(),
            c_from=conns["from_idx"].to_list(),
            c_to=conns["to_idx"].to_list(),
            c_dep=conns["dep_s"].to_list(),
            c_arr=conns["arr_s"].to_list(),
            c_board=conns["can_board"].to_list(),
            c_alight=conns["can_alight"].to_list(),
            links=links,
            inseat=inseat,
        )


@dataclass
class Result:
    arr: list[int]  # earliest arrival (s after midnight), INF if not reached
    boardings: list[int]  # legs (trains + fixed links); changes = legs - 1
    last_mode: list[str | None]  # "RAIL" or the fixed-link mode of the final leg
    journey: list[tuple | None] | None = None  # leg chains, if recorded


def earliest_arrival(net: Network, origin: int, t: int, horizon_s: int,
                     record: bool = False, link_rule: str = "both") -> Result:
    """One-to-all earliest arrival leaving `origin` at or after `t`."""
    n = net.n_stations
    limit = t + horizon_s
    arr = [INF] * n
    ready = [INF] * n  # earliest time a train can be boarded at the station
    nb_arr = [0] * n
    nb_ready = [0] * n
    last_mode: list[str | None] = [None] * n
    # Journeys as persistent linked lists: (leg, previous_node)
    j_arr: list[tuple | None] = [None] * n if record else []
    j_ready: list[tuple | None] = [None] * n if record else []

    arr[origin] = ready[origin] = t
    last_mode[origin] = "ORIGIN"

    trip_nb: dict[int, int] = {}
    trip_from: dict[int, tuple] = {}  # trip -> (prev_node, board_idx, board_dep, trips)

    if link_rule not in ("from", "to", "both", "none"):
        raise ValueError(f"unknown link_rule {link_rule!r}")
    mct_from = link_rule in ("from", "both")
    mct_to = link_rule in ("to", "both")
    mct, links, inseat = net.mct, net.links, net.inseat
    c_trip, c_from, c_to = net.c_trip, net.c_from, net.c_to
    c_dep, c_arr, c_board, c_alight = net.c_dep, net.c_arr, net.c_board, net.c_alight

    for i in range(bisect_left(c_dep, t), bisect_right(c_dep, limit)):
        tr = c_trip[i]
        f = c_from[i]
        nb = trip_nb.get(tr)
        # Board here if not yet aboard, or if boarding here takes fewer legs
        # (e.g. catch the train at the origin rather than riding out to an
        # earlier stop on another train to meet it).
        if c_board[i] and ready[f] <= c_dep[i] and (nb is None or nb_ready[f] + 1 < nb):
            nb = nb_ready[f] + 1
            trip_nb[tr] = nb
            if record:
                trip_from[tr] = (j_ready[f], f, c_dep[i], (tr,))
        elif nb is None:
            continue

        a = c_arr[i]
        to = c_to[i]

        # Stay-in-seat: the continuing train inherits this journey.
        if tr in inseat:
            for nxt, at in inseat[tr]:
                if at == to and nxt not in trip_nb:
                    trip_nb[nxt] = nb
                    if record:
                        prev, bidx, bdep, trips = trip_from[tr]
                        trip_from[nxt] = (prev, bidx, bdep, trips + (nxt,))

        if not c_alight[i] or a > limit:
            continue

        # Labels are compared on (time, legs): earliest, then fewest legs.
        node = None
        if a < arr[to] or (a == arr[to] and nb < nb_arr[to]):
            arr[to] = a
            nb_arr[to] = nb
            last_mode[to] = "RAIL"
            if record:
                prev, bidx, bdep, trips = trip_from[tr]
                node = (("RAIL", trips, bidx, bdep, to, a), prev)
                j_arr[to] = node
        r = a + mct[to]
        if r < ready[to] or (r == ready[to] and nb < nb_ready[to]):
            ready[to] = r
            nb_ready[to] = nb
            if record:
                if node is None:
                    prev, bidx, bdep, trips = trip_from[tr]
                    node = (("RAIL", trips, bidx, bdep, to, a), prev)
                j_ready[to] = node

        if to in links:
            nl = nb + 1  # a link (Tube, walk...) counts as a leg, as NRE does
            for u, d, s, e, mode in links[to]:
                ls = a + mct[to] if mct_from else a  # link start
                if not s <= ls % 86400 <= e:  # windows are times of day
                    continue
                au = ls + d
                if au > limit:
                    continue
                ru = au + mct[u] if mct_to else au
                better_ready = ru < ready[u] or (ru == ready[u] and nl < nb_ready[u])
                better_arr = au < arr[u] or (au == arr[u] and nl < nb_arr[u])
                if not (better_ready or better_arr):
                    continue
                if record and node is None:
                    prev, bidx, bdep, trips = trip_from[tr]
                    node = (("RAIL", trips, bidx, bdep, to, a), prev)
                lnode = ((mode, (), to, ls, u, au), node) if record else None
                if better_ready:
                    ready[u] = ru
                    nb_ready[u] = nl
                    if record:
                        j_ready[u] = lnode
                if better_arr:
                    arr[u] = au
                    nb_arr[u] = nl
                    last_mode[u] = mode
                    if record:
                        j_arr[u] = lnode

    return Result(arr=arr, boardings=nb_arr, last_mode=last_mode,
                  journey=j_arr if record else None)


def legs(node: tuple | None) -> list[tuple]:
    """Unroll a journey linked list into legs, first leg first."""
    out = []
    while node is not None:
        leg, node = node
        out.append(leg)
    return out[::-1]
