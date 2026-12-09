"""Find the smallest shift of one main line train that lets a scenario meet every connection.

Only the Mayo part of the train is moved and checked (single track blocks and
station tracks between Ballyhaunis and Westport). Whether the path also works
east of Ballyhaunis is left to Irish Rail.

Usage (from engine/):
  python scripts/find_mainline_shift.py do_minimum --from ballyhaunis --dep 08:03
  python scripts/find_mainline_shift.py do_minimum --from ballyhaunis --dep 08:03 --gtfs data/gtfs/x.zip --date 2026-12-10
"""
import argparse
import copy
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from maytro_engine import gtfs  # noqa: E402
from maytro_engine.cli import DATA, default_date, default_gtfs  # noqa: E402
from maytro_engine.evaluate import evaluate, find_conflicts  # noqa: E402
from maytro_engine.network import Network  # noqa: E402
from maytro_engine.scenario import build, hhmm_to_min, load_scenarios, min_to_hhmm, resolve_trip_limits  # noqa: E402
from maytro_engine.solver import solve  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("scenario")
    p.add_argument("--from", dest="origin", required=True, help="station the train enters the model at")
    p.add_argument("--dep", required=True, help="its published departure from there, HH:MM")
    p.add_argument("--max", type=int, default=40, help="largest shift to try, minutes either way")
    p.add_argument("--gtfs")
    p.add_argument("--date")
    a = p.parse_args()
    sc = build(a.scenario, load_scenarios(os.path.join(DATA, "scenarios.yaml"))[a.scenario])
    net = Network.load(os.path.join(DATA, "railway.yaml"), sc.loops)
    source = a.gtfs or default_gtfs()
    day = dt.date.fromisoformat(a.date) if a.date else default_date(source)
    trains, _ = gtfs.load_trains(source, net, day)
    resolve_trip_limits(sc, trains)
    fixed = [t for t in trains if t.kind != "branch"]
    target = next(t for t in fixed if t.first.station == a.origin and t.first.dep == hhmm_to_min(a.dep))
    for shift in sorted(range(-a.max, a.max + 1), key=lambda s: (abs(s), s)):
        moved = copy.deepcopy(target)
        for s in moved.stops:
            s.arr = None if s.arr is None else s.arr + shift
            s.dep = None if s.dep is None else s.dep + shift
        trial = [moved if t is target else t for t in fixed]
        if shift and find_conflicts(net, trial, sc.first_departure - 60, sc.last_departure + 120):
            continue
        res = solve(net, sc, trial, time_limit=30)
        ev = evaluate(net, sc, trial + res.trains)
        if res.trains and res.missed_connections == 0 and not ev.conflicts:
            print(f"{source} {day}: smallest shift {shift:+d} min, railcar trips {len(res.trains)}, "
                  f"both-way connections {ev.both_way_connections}/{len(ev.connections)}")
            print("moved train: " + ", ".join(f"{s.station} {min_to_hhmm(s.arr or s.dep)}" for s in moved.stops))
            for t in sorted(res.trains, key=lambda t: t.first.dep):
                print(f"  {t.first.station} {min_to_hhmm(t.first.dep)} -> {t.last.station} {min_to_hhmm(t.last.arr)}")
            return 0
    print(f"no shift within {a.max} min works")
    return 1


if __name__ == "__main__":
    sys.exit(main())
