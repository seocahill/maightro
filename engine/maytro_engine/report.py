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


def summary_row(sc: Scenario, ev: Evaluation, solve_info: dict | None) -> dict:
    h0, h1 = sc.score_hours
    row = {"scenario": sc.name, "score": ev.score}
    for o, d in KEY_PAIRS[:4]:
        row[f"{o}>{d}"] = f"{len(ev.hours.get((o, d), ()))}/{h1 - h0}"
    row["dublin_connections"] = f"{ev.dublin_connections_kept}/{len(ev.connections)}"
    row["vehicles"] = len(ev.vehicles)
    row["trips"] = sum(v["trips"] for v in ev.vehicles)
    row["running_min"] = sum(v["running_minutes"] for v in ev.vehicles)
    row["rule_breaks"] = len(ev.conflicts)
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
    lines.append(f"- Loops switched on: {', '.join(sc.loops) or 'none'}")
    if not net.freight_paths:
        lines.append("- Freight: **no freight paths reserved** (none entered in railway.yaml)")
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
    lines += ["", f"Dublin connections kept at Manulla: {ev.dublin_connections_kept}/{len(ev.connections)}", ""]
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
