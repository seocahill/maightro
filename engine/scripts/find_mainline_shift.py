"""Find the smallest shift of one main line train that lets a scenario meet every connection.

Only the Mayo part of the train is moved and checked (single track blocks and
station tracks between Ballyhaunis and Westport). Whether the path also works
east of Ballyhaunis is left to Irish Rail.

Usage (from engine/):
  python scripts/find_mainline_shift.py do_minimum              # try each train that misses a connection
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


def _solve(net, sc, fixed):
    res = solve(net, sc, fixed, time_limit=30)
    ev = evaluate(net, sc, fixed + res.trains)
    return res, ev


def _missing(ev):
    return [c for c in ev.connections if not (c["feeder"] and c["onward"])]


def _shifted(train, shift):
    moved = copy.deepcopy(train)
    for s in moved.stops:
        s.arr = None if s.arr is None else s.arr + shift
        s.dep = None if s.dep is None else s.dep + shift
    return moved


def main():
    p = argparse.ArgumentParser()
    p.add_argument("scenario")
    p.add_argument("--from", dest="origin", help="station the train enters the model at (default: try each train "
                   "that misses a connection)")
    p.add_argument("--dep", help="its published departure from there, HH:MM")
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
    mains = [t for t in fixed if t.kind == "main"]

    res, ev = _solve(net, sc, fixed)
    base_miss = _missing(ev)
    print(f"{os.path.basename(source.rstrip('/'))} {day}, scenario {sc.name}, railcar trips {len(res.trains)}")
    print(f"With no main line change: {len(ev.connections) - len(base_miss)}/{len(ev.connections)} main line trains "
          f"connect both ways. Missing:")
    for c in base_miss:
        side = "no Ballina train into it" if not c["feeder"] else ""
        side += ("; " if side else "") + ("no Ballina train out of it" if not c["onward"] else "")
        print(f"  {c['at']} at Manulla towards {c['towards']} ({side})")
    if not base_miss:
        return 0

    if a.origin:
        candidates = [next(t for t in mains if t.first.station == a.origin and t.first.dep == hhmm_to_min(a.dep))]
    else:
        by_id = {t.id: t for t in mains}
        candidates = [by_id[c["train"]] for c in base_miss]
    best = None
    for target in candidates:
        for shift in sorted(range(-a.max, a.max + 1), key=lambda s: (abs(s), s)):
            if shift == 0:
                continue
            moved = _shifted(target, shift)
            trial = [moved if t is target else t for t in fixed]
            if find_conflicts(net, trial, sc.first_departure - 60, sc.last_departure + 120):
                continue
            r, e = _solve(net, sc, trial)
            miss = len(_missing(e))
            if r.trains and not e.conflicts and miss < len(base_miss):
                if best is None or (miss, abs(shift)) < (best[0], abs(best[1])):
                    best = (miss, shift, moved, r, e)
                if miss == 0:
                    break
    if not best:
        print(f"No single main line shift within {a.max} min improves on that.")
        return 1
    miss, shift, moved, r, e = best
    print(f"\nBest single change: move the train {moved.first.station} "
          f"{min_to_hhmm(moved.first.dep - shift)} by {shift:+d} min -> "
          f"{len(e.connections) - miss}/{len(e.connections)} connect both ways, railcar trips {len(r.trains)}")
    print("moved train: " + ", ".join(f"{s.station} {min_to_hhmm(s.arr or s.dep)}" for s in moved.stops))
    for c in _missing(e):
        print(f"  still missing: {c['at']} towards {c['towards']}")
    print("railcar:")
    for t in sorted(r.trains, key=lambda t: t.first.dep):
        print(f"  {t.first.station} {min_to_hhmm(t.first.dep)} -> {t.last.station} {min_to_hhmm(t.last.arr)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
