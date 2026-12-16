"""Command line: fetch the timetable, solve a scenario, or compare several."""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import os
import sys

from . import gtfs
from .evaluate import evaluate, todays_connections
from .network import Network
from .report import markdown_table, scenario_markdown, summary_row, write_timetable_csv
from .scenario import apply_operations, build, load_scenarios, resolve_trip_limits
from .solver import solve

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")


def default_gtfs() -> str:
    """Newest downloaded feed if there is one, otherwise the 2023 test copy."""
    zips = sorted(glob.glob(os.path.join(DATA, "gtfs", "*.zip")))
    return zips[-1] if zips else os.path.join(DATA, "gtfs", "irish_rail_2023-11-23")


def default_date(source: str) -> dt.date:
    """The first Thursday on or after today that the feed covers (or its first Thursday)."""
    dates = gtfs.service_dates(source)
    thursdays = [d for d in dates if d.weekday() == 3]
    if not thursdays:
        return dates[0] if dates else dt.date.today()
    upcoming = [d for d in thursdays if d >= dt.date.today()]
    return upcoming[0] if upcoming else thursdays[0]


def _plan(net, sc, fixed, args, hint=None):
    """Solve, warm-started from a quick coarse solve and from any earlier answer.

    A loop only adds options, so the loop-free answer is always a valid start
    for a loop variant; if the solver runs out of time without beating its
    start, the start is kept.
    """
    if sc.mainline_shift:
        # the solver does its own coarse-then-exact passes when main line trains may move
        return solve(net, sc, fixed, time_limit=args.time_limit, workers=args.workers, step=args.step, hint=hint)
    hint = [t for t in hint if t.kind == "planned"] if hint else None
    starts = [hint] if hint else []
    if args.step == 1 and args.warm_start:
        quick = solve(net, sc, fixed, time_limit=max(10.0, args.time_limit / 4), workers=args.workers, step=3,
                      hint=hint)
        if quick.trains:
            starts.append(quick.trains)
    def rank(ev):
        # connections the scenario requires come first, then the score, as in the solver
        both = ev.both_way_connections if sc.connect_every_mainline else 0
        return (ev.dublin_connections_kept, both, ev.score)

    best_start = None
    for st in starts:
        ev = evaluate(net, sc, fixed + st)
        if not ev.conflicts and (best_start is None or rank(ev) > best_start[0]):
            best_start = (rank(ev), st)
    res = solve(net, sc, fixed, time_limit=args.time_limit, workers=args.workers, step=args.step,
                hint=best_start[1] if best_start else None)
    if best_start and (not res.trains or rank(evaluate(net, sc, fixed + res.trains)) < best_start[0]):
        res.trains = best_start[1]
        res.fixed = fixed
        res.status = res.status + " (kept warm start)"
    return res


def run_one(name: str, raw: dict, args, loops: list[str], hint=None):
    sc = build(name, raw, loops)
    net = Network.load(args.railway, sc.loops)
    if getattr(args, "freight", None):
        net.add_freight(args.freight)
    apply_operations(net, sc)
    source = args.gtfs or default_gtfs()
    day = dt.date.fromisoformat(args.date) if args.date else default_date(source)
    trains, warnings = gtfs.load_trains(source, net, day)
    meta = {"gtfs": os.path.basename(source.rstrip("/")), "date": day.isoformat(), "warnings": warnings}
    if sc.keep_published_branch:
        for t in trains:
            if t.kind == "branch":
                t.vehicle = "published_railcar"
        all_trains, info = trains, None
    else:
        fixed = [t for t in trains if t.kind != "branch"]
        if sc.keep_todays_connections:
            # today's connections, read off the published timetable before it is re-planned
            sc.todays_connections = todays_connections(net, trains)
        resolve_trip_limits(sc, trains)
        res = _plan(net, sc, fixed, args, hint)
        all_trains = (res.fixed or fixed) + res.trains
        info = {"status": res.status, "objective": res.objective, "bound": res.bound, "moved": res.moved,
                "turnaround": net.ops["turnaround"],
                "window": f"{net.ops['min_connection']}-{net.ops['max_connection']}"}
        meta["solve"] = {"status": res.status, "arcs": res.arcs_considered, "seconds": res.wall_seconds}
        meta["moved"] = res.moved
    ev = evaluate(net, sc, all_trains)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, f"{sc.name}.md"), "w") as fh:
            fh.write(scenario_markdown(net, sc, ev, all_trains, meta))
        write_timetable_csv(os.path.join(args.out, f"{sc.name}.csv"), net, all_trains)
    return sc, net, ev, all_trains, meta, info


def funder_report(args, allsc, loops):
    """Costs, journeys and a chart for each scenario, against today's timetable."""
    from . import funder
    cfg = funder.load(args.funder_file)
    names = args.scenarios or ["do_minimum", "option_1a", "option_1a_5min_turns", "through"]
    _sc0, _n0, _e0, today_trains, meta, _ = run_one("status_quo", allsc["status_quo"], args, loops)
    rows = []
    for n in names:
        print(f"... {n}", file=sys.stderr, flush=True)
        sc, _net, _ev, trains, _meta, _info = run_one(n, allsc[n], args, loops)
        # Score today and the scenario under the same, default rules (railway.yaml),
        # so a scenario's own tighter connection window doesn't flatter it.
        base = Network.load(args.railway, sc.loops)
        if args.freight:
            base.add_freight(args.freight)
        today = evaluate(base, sc, today_trains)
        ev = evaluate(base, sc, trains)
        rows.append((sc.name, funder.appraise(base, cfg, today, today_trains, ev, trains)))
        if args.out:
            funder.hourly_chart_svg(os.path.join(args.out, f"{sc.name}_by_hour.svg"), today, ev, sc.name)
    text = f"Timetable data: {meta['gtfs']} for {meta['date']}.\n\n" + funder.markdown(rows, cfg)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "funder.md"), "w") as fh:
            fh.write(text)
    print(text)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="maytro_engine", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="download the current Irish Rail GTFS feed into data/gtfs")
    f.add_argument("--dest", default=os.path.join(DATA, "gtfs"))
    f.add_argument("--url", default=gtfs.IRISH_RAIL_GTFS_URL)

    for cmd in ("solve", "compare", "funder"):
        s = sub.add_parser(cmd)
        if cmd == "solve":
            s.add_argument("scenario")
        elif cmd == "funder":
            s.add_argument("scenarios", nargs="*", help="default: do_minimum option_1a option_1a_5min_turns through")
            s.add_argument("--funder-file", default=os.path.join(DATA, "funder.yaml"))
        else:
            s.add_argument("scenarios", nargs="*", help="default: all")
            s.add_argument("--loop-variants", action="store_true",
                           help="also run each re-planned scenario with each loop switched on")
        s.add_argument("--loops", default="", help="comma separated: foxford,castlebar,manulla")
        s.add_argument("--gtfs", help="GTFS zip or folder (default: newest in data/gtfs)")
        s.add_argument("--date", help="YYYY-MM-DD (default: next Thursday in the feed)")
        s.add_argument("--railway", default=os.path.join(DATA, "railway.yaml"))
        s.add_argument("--freight", help="YAML file of freight_paths to keep, e.g. data/freight/thursday_2026.yaml")
        s.add_argument("--scenarios-file", default=os.path.join(DATA, "scenarios.yaml"))
        s.add_argument("--time-limit", type=float, default=120.0, help="seconds per scenario")
        s.add_argument("--workers", type=int, default=8)
        s.add_argument("--step", type=int, default=1, help="minutes between possible departure times")
        s.add_argument("--out", default="results")
        s.add_argument("--no-warm-start", dest="warm_start", action="store_false",
                       help="skip the quick coarse solve used as a starting point")

    args = p.parse_args(argv)
    if args.cmd == "fetch":
        print(gtfs.fetch(args.dest, args.url))
        return 0

    loops = [l for l in args.loops.split(",") if l]
    allsc = load_scenarios(args.scenarios_file)
    if args.cmd == "solve":
        sc, net, ev, trains, meta, info = run_one(args.scenario, allsc[args.scenario], args, loops)
        print(scenario_markdown(net, sc, ev, trains, meta))
        return 1 if ev.conflicts else 0

    if args.cmd == "funder":
        return funder_report(args, allsc, loops)

    names = args.scenarios or list(allsc)
    rows = []
    runs = [(n, loops) for n in names]
    if args.loop_variants:
        import yaml
        with open(args.railway) as fh:
            all_loops = list(yaml.safe_load(fh).get("loops", {}))
        runs += [(n, sorted(set(loops + [l]))) for n in names if allsc[n].get("vehicles")
                 for l in all_loops if l not in loops]
    base = {}
    for n, lp in runs:
        print(f"... {n} {'+'.join(lp)}", file=sys.stderr, flush=True)
        hint = base.get(n) if lp != loops else None
        sc, net, ev, trains, meta, info = run_one(n, allsc[n], args, lp, hint)
        if lp == loops:
            base[n] = [t for t in trains if t.kind in ("planned", "main")]
        rows.append(summary_row(sc, ev, info))
    table = markdown_table(rows)
    header = (f"Timetable data: {meta['gtfs']} for {meta['date']}. Score = town pairs x hours with a train "
              f"(06:00-23:00). Hours columns show how many of those hours have a train. "
              f"turn/wait = railcar turnaround and the change times at Manulla that count, in minutes. "
              f"Each scenario's full assumptions are in its own .md file.\n\n")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "comparison.md"), "w") as fh:
            fh.write(header + table + "\n")
    print(header + table)
    return 0


if __name__ == "__main__":
    sys.exit(main())
