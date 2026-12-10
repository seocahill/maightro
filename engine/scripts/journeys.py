"""Ballina-Westport and Ballina-Castlebar journeys for a scenario, before and after.

Usage (from engine/): python scripts/journeys.py through [--loops manulla] [--gtfs ...] [--date ...]
"""
import argparse
import copy
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from find_mainline_shift import _best  # noqa: E402
from maytro_engine import gtfs  # noqa: E402
from maytro_engine.cli import DATA, default_date, default_gtfs  # noqa: E402
from maytro_engine.evaluate import evaluate  # noqa: E402
from maytro_engine.network import Network  # noqa: E402
from maytro_engine.report import assumptions  # noqa: E402
from maytro_engine.scenario import apply_operations, build, load_scenarios, min_to_hhmm, resolve_trip_limits  # noqa: E402
from maytro_engine.solver import solve  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("scenario")
    p.add_argument("--loops", default="")
    p.add_argument("--time-limit", type=float, default=120)
    p.add_argument("--gtfs")
    p.add_argument("--date")
    a = p.parse_args()
    loops = [x for x in a.loops.split(",") if x]
    sc = build(a.scenario, load_scenarios(os.path.join(DATA, "scenarios.yaml"))[a.scenario], loops)
    net = Network.load(os.path.join(DATA, "railway.yaml"), sc.loops)
    apply_operations(net, sc)
    source = a.gtfs or default_gtfs()
    day = dt.date.fromisoformat(a.date) if a.date else default_date(source)
    trains, _ = gtfs.load_trains(source, net, day)
    resolve_trip_limits(sc, trains)
    published = copy.deepcopy(trains)
    for t in published:
        if t.kind == "branch":
            t.vehicle = "published_railcar"
    fixed = [t for t in trains if t.kind != "branch"]
    res = solve(net, sc, fixed, time_limit=a.time_limit)
    ev = evaluate(net, sc, res.fixed + res.trains)
    before = evaluate(net, sc, published)
    run = sum(v["running_minutes"] for v in ev.vehicles)
    run0 = sum(v["running_minutes"] for v in before.vehicles)
    print(f"{os.path.basename(source.rstrip('/'))} {day}, scenario {sc.name}: solver {res.status}, "
          f"Dublin connections kept {ev.dublin_connections_kept}/{len(ev.connections)}, rule breaks {len(ev.conflicts)}, "
          f"railcar running {run} min/day (today {run0}), "
          f"main line trains connecting both ways {ev.both_way_connections}/{len(ev.connections)} "
          f"(today {before.both_way_connections})")
    for line in assumptions(net, sc, res.moved):
        print(f"  assumption: {line}")
    for o, d in [("ballina", "westport"), ("westport", "ballina"), ("ballina", "castlebar"), ("castlebar", "ballina")]:
        for label, e in (("today", before), ("proposed", ev)):
            js = _best(e.journeys.get((o, d), []))
            print(f"  {o}>{d} {label} ({len(js)}): " + ", ".join(
                f"{min_to_hhmm(j.dep)}-{min_to_hhmm(j.arr)} {j.arr - j.dep}m{' change' if j.via else ''}" for j in js))
    print("railcar:")
    for t in sorted(res.trains, key=lambda t: t.first.dep):
        print(f"  {t.first.station} {min_to_hhmm(t.first.dep)} -> {t.last.station} {min_to_hhmm(t.last.arr)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
