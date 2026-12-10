"""Find the smallest shift of one main line train that lets a scenario meet every connection.

A greedy cross-check. The solver itself can now move main line trains (see
mainline_shift in scenarios.yaml); this script stays as an independent second opinion.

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
from maytro_engine.scenario import apply_operations, build, hhmm_to_min, load_scenarios, min_to_hhmm, resolve_trip_limits  # noqa: E402
from maytro_engine.solver import solve  # noqa: E402


def _solve(net, sc, fixed):
    res = solve(net, sc, fixed, time_limit=30)
    ev = evaluate(net, sc, fixed + res.trains)
    return res, ev


def _best(journeys):
    """One journey per departure time, the earliest arrival; drop ones overtaken by a later departure."""
    by_dep = {}
    for j in journeys:
        if j.dep not in by_dep or j.arr < by_dep[j.dep].arr:
            by_dep[j.dep] = j
    out = []
    for j in sorted(by_dep.values(), key=lambda j: j.dep, reverse=True):
        if not out or j.arr < out[-1].arr:
            out.append(j)
    return out[::-1]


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
    p.add_argument("--only", help="comma separated station@HH:MM: only these main line trains may move, "
                   "e.g. ballyhaunis@08:05,ballyhaunis@10:07")
    p.add_argument("--turnaround", type=int, help="override the railcar turnaround, minutes")
    p.add_argument("--max-wait", type=int, help="override the longest change at Manulla that counts, minutes")
    p.add_argument("--max-trips", type=int, help="cap on railcar trips a day")
    p.add_argument("--rounds", type=int, default=3, help="most main line trains to move")
    p.add_argument("--gtfs")
    p.add_argument("--date")
    a = p.parse_args()
    sc = build(a.scenario, load_scenarios(os.path.join(DATA, "scenarios.yaml"))[a.scenario])
    net = Network.load(os.path.join(DATA, "railway.yaml"), sc.loops)
    apply_operations(net, sc)
    sc.mainline_shift = 0  # this script does the moving itself
    if a.turnaround is not None:
        net.ops["turnaround"] = a.turnaround
    if a.max_wait is not None:
        net.ops["max_connection"] = a.max_wait
    source = a.gtfs or default_gtfs()
    day = dt.date.fromisoformat(a.date) if a.date else default_date(source)
    trains, _ = gtfs.load_trains(source, net, day)
    resolve_trip_limits(sc, trains)
    if a.max_trips is not None:
        for v in sc.vehicles:
            v.max_trips = a.max_trips
    trains_published = copy.deepcopy(trains)
    for t in trains_published:
        if t.kind == "branch":
            t.vehicle = "published_railcar"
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
        only = next(t for t in mains if t.first.station == a.origin and t.first.dep == hhmm_to_min(a.dep))
    else:
        only = None
    allowed = None
    if a.only:
        allowed = set()
        for item in a.only.split(","):
            st, hm = item.split("@")
            allowed.add((st, hhmm_to_min(hm)))
    # Greedy: make the single smallest change that fixes the most, then repeat.
    changes = []
    current, miss_now = fixed, base_miss
    for _round in range(a.rounds):
        by_id = {t.id: t for t in current if t.kind == "main"}
        if allowed is not None:
            candidates = [t for t in by_id.values() if (t.first.station, t.first.dep) in allowed
                          and not any(t is c[0] for c in changes)]
        else:
            candidates = [only] if only else [by_id[c["train"]] for c in miss_now]
        # trains next to a miss can also be the ones in the way: try all main trains within 90 min
        if not only and allowed is None:
            times = [hhmm_to_min(c["at"]) for c in miss_now]
            for t in by_id.values():
                at = next((s.arr or s.dep for s in t.stops if s.station == "manulla"), None)
                if at is not None and any(abs(at - x) <= 90 for x in times) and t not in candidates:
                    candidates.append(t)
        best = None
        for target in candidates:
            for shift in sorted(range(-a.max, a.max + 1), key=lambda s: (abs(s), s)):
                if shift == 0:
                    continue
                moved = _shifted(target, shift)
                trial = [moved if t is target else t for t in current]
                if find_conflicts(net, trial, sc.first_departure - 60, sc.last_departure + 120):
                    continue
                r, e = _solve(net, sc, trial)
                miss = len(_missing(e))
                if r.trains and not e.conflicts and miss < len(miss_now):
                    if best is None or (miss, abs(shift)) < (best[0], abs(best[1])):
                        best = (miss, shift, target, moved, trial, r, e)
                    if miss == 0:
                        break
        if not best:
            break
        miss, shift, target, moved, trial, r, e = best
        changes.append((target, shift, moved))
        current, miss_now, res, ev = trial, _missing(e), r, e
        if not miss_now:
            break
        if only:
            break
    if not changes:
        print(f"No main line shift within {a.max} min improves on that.")
        return 1
    print(f"\nSmallest changes found ({len(changes)}), Mayo section only:")
    for target, shift, moved in changes:
        print(f"  move the {min_to_hhmm(target.first.dep)} from {target.first.station} by {shift:+d} min: "
              + ", ".join(f"{s.station} {min_to_hhmm(s.arr or s.dep)}" for s in moved.stops))
    print(f"Result: {len(ev.connections) - len(miss_now)}/{len(ev.connections)} main line trains connect both ways, "
          f"railcar trips {len(res.trains)}")
    for c in miss_now:
        print(f"  still missing: {c['at']} towards {c['towards']}")
    print("railcar:")
    for t in sorted(res.trains, key=lambda t: t.first.dep):
        print(f"  {t.first.station} {min_to_hhmm(t.first.dep)} -> {t.last.station} {min_to_hhmm(t.last.arr)}")
    print("\nBefore (published) vs after, passenger journeys:")
    pub = evaluate(net, sc, trains_published)
    for o, d in [("ballina", "westport"), ("westport", "ballina"), ("ballina", "castlebar"), ("castlebar", "ballina")]:
        for label, e in (("before", pub), ("after", ev)):
            js = _best(e.journeys.get((o, d), []))
            print(f"  {o}>{d} {label} ({len(js)}): " + ", ".join(
                f"{min_to_hhmm(j.dep)}-{min_to_hhmm(j.arr)}{' via ' + j.via if j.via else ''}" for j in js))
    return 0


if __name__ == "__main__":
    sys.exit(main())
