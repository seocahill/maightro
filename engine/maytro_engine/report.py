"""Plain text and CSV output. (Funder-facing charts and costings come later.)"""
from __future__ import annotations

import csv
import os

from .evaluate import Evaluation
from .gtfs import Train
from .network import Network
from .scenario import Scenario, min_to_hhmm

KEY_PAIRS = [("ballina", "castlebar"), ("castlebar", "ballina"), ("ballina", "westport"), ("westport", "ballina"),
             ("ballina", "claremorris"), ("claremorris", "ballina"), ("castlebar", "westport"),
             ("westport", "castlebar")]


def assumptions(net: Network, sc: Scenario, moved: list[dict] | None = None) -> list[str]:
    """Every setting that changes the answer, in words. Printed with every result."""
    ops = net.ops
    out = [f"Railcar turnaround: {ops['turnaround']} min"
           + (" (scenario setting)" if "turnaround" in sc.operations else " (railway.yaml)"),
           f"A change at Manulla counts if it takes {ops['min_connection']} to {ops['max_connection']} min"]
    for v in sc.vehicles:
        cap = f"at most {v.max_trips} trips a day" if v.max_trips is not None else "no cap on trips"
        out.append(f"{v.id}: based at {v.home}, turns at {', '.join(v.turn_at)}, {cap}")
    if sc.connect_every_mainline:
        out.append("Every main line train must get a Ballina train into it and out of it"
                   + (", and today's Dublin connections may never be lost" if sc.keep_mainline_connections else ""))
    elif sc.keep_mainline_connections:
        out.append("Every Dublin connection Irish Rail guarantees today must be kept")
    out.append(f"Loops switched on: {', '.join(sc.loops) or 'none'}")
    out.append("Freight: " + (f"{len(net.freight_paths)} path(s) reserved" if net.freight_paths
                              else "no freight paths reserved (none entered in railway.yaml)"))
    if sc.mainline_shift:
        out.append(f"Main line trains may move up to {sc.mainline_shift} min in the Mayo section, "
                   f"at most {sc.max_moved} of them")
    else:
        out.append("Main line trains keep their published times")
    if moved is not None and sc.mainline_shift:
        out.append("Main line trains moved: " + (", ".join(
            f"{min_to_hhmm(m['published'])} from {m['from']} {m['shift']:+d} min" for m in moved) or "none"))
    return out


def summary_row(sc: Scenario, ev: Evaluation, solve_info: dict | None) -> dict:
    h0, h1 = sc.score_hours
    row = {"scenario": sc.name, "score": ev.score}
    for o, d in KEY_PAIRS[:4]:
        row[f"{o}>{d}"] = f"{len(ev.hours.get((o, d), ()))}/{h1 - h0}"
    row["dublin_connections"] = f"{ev.dublin_connections_kept}/{len(ev.connections)}"
    row["both_way_connections"] = f"{ev.both_way_connections}/{len(ev.connections)}"
    for o, d in (("ballina", "westport"), ("westport", "ballina")):
        q = ev.journey_quality(o, d)
        row[f"{o}>{d} trains (min)"] = f"{q['trains']} ({q['fastest']}-{q['slowest']})" if q["trains"] else "0"
    row["vehicles"] = len(ev.vehicles)
    row["trips"] = sum(v["trips"] for v in ev.vehicles)
    row["running_min"] = sum(v["running_minutes"] for v in ev.vehicles)
    row["rule_breaks"] = len(ev.conflicts)
    row["turn/wait"] = f"{solve_info.get('turnaround')}/{solve_info.get('window')}" if solve_info else ""
    row["main line moved"] = ", ".join(f"{min_to_hhmm(m['published'])} {m['shift']:+d}"
                                       for m in (solve_info or {}).get("moved", [])) or "-"
    if solve_info:
        gap = ""
        if solve_info.get("objective") is not None and solve_info.get("bound"):
            gap = f"{max(0.0, 1 - solve_info['objective'] / solve_info['bound']):.0%}"
        row["solver"] = f"{solve_info['status'].lower()}{' (gap ' + gap + ')' if gap and gap != '0%' else ''}"
        if solve_info.get("status", "").startswith("OPTIMAL"):
            row["solver"] = solve_info["status"].lower()
    else:
        row["solver"] = "not re-planned"
    return row


def markdown_table(rows: list[dict]) -> str:
    if not rows:
        return ""
    cols = list(rows[0].keys())
    for r in rows[1:]:
        cols += [c for c in r if c not in cols]
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    return "\n".join(out)


def scenario_markdown(net: Network, sc: Scenario, ev: Evaluation, trains: list[Train], meta: dict) -> str:
    h0, h1 = sc.score_hours
    lines = [f"# Scenario: {sc.name}", "", sc.description, ""]
    lines.append(f"- Timetable data: {meta['gtfs']} for {meta['date']}")
    lines += [f"- {a}" for a in assumptions(net, sc, meta.get("moved"))]
    for w in meta.get("warnings", []):
        lines.append(f"- Warning: {w}")
    if meta.get("solve"):
        s = meta["solve"]
        lines.append(f"- Solver: {s['status']}, {s['arcs']} possible trips considered, {s['seconds']:.0f}s")
    lines += ["", f"**Score: {ev.score:g}** (town pairs x hours {h0:02d}:00-{h1:02d}:00 with a train)", ""]
    lines.append("| from | to | hours with a train | departures | first | last |")
    lines.append("|---|---|---|---|---|---|")
    for o, d in KEY_PAIRS:
        js = ev.journeys.get((o, d), [])
        lines.append(f"| {o} | {d} | {len(ev.hours.get((o, d), ()))}/{h1 - h0} | {len(js)} | "
                     f"{min_to_hhmm(js[0].dep) if js else '-'} | {min_to_hhmm(js[-1].dep) if js else '-'} |")
    lines += ["", f"Dublin connections kept at Manulla: {ev.dublin_connections_kept}/{len(ev.connections)}. "
              f"Main line trains with a Ballina connection both ways: {ev.both_way_connections}/{len(ev.connections)}.",
              ""]
    lines.append("| from | to | trains a day | journey times |")
    lines.append("|---|---|---|---|")
    for o, d in KEY_PAIRS[:4]:
        js = ev.best_journeys(o, d)
        lines.append(f"| {o} | {d} | {len(js)} | " + ", ".join(
            f"{min_to_hhmm(j.dep)}-{min_to_hhmm(j.arr)} ({j.arr - j.dep})" for j in js) + " |")
    lines.append("")
    if ev.vehicles:
        lines.append("| vehicle | trips | first | last | running minutes | hours in service |")
        lines.append("|---|---|---|---|---|---|")
        shift = net.ops.get("shift_hours", 8)
        for v in ev.vehicles:
            lines.append(f"| {v['vehicle']} | {v['trips']} | {v['first']} | {v['last']} | {v['running_minutes']} | "
                         f"{v['span_hours']} (about {-(-v['span_hours'] // shift):.0f} driver shifts of {shift}h) |")
        lines.append("")
    if ev.conflicts:
        lines += ["## Rule breaks found by the independent check", ""] + [f"- {c}" for c in ev.conflicts] + [""]
    else:
        lines += ["The independent check found no rule breaks (blocks, station tracks, turnarounds).", ""]
    return "\n".join(lines)


def write_timetable_csv(path: str, net: Network, trains: list[Train]):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["train", "kind", "vehicle", "station", "arrive", "depart"])
        for t in sorted(trains, key=lambda t: t.first.dep):
            for s in t.stops:
                w.writerow([t.id, t.kind, t.vehicle or "", net.stations[s.station].name,
                            min_to_hhmm(s.arr), min_to_hhmm(s.dep)])
