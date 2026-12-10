"""Funder outputs: what a scenario costs to run, who might use it, and charts.

These are screening figures for a first conversation with the Department, the
NTA or Irish Rail, not a business case. Every input is in data/funder.yaml with
its source and a low / central / high range, and every output says which.
"""
from __future__ import annotations

import os
from collections import Counter

import yaml

from .evaluate import Evaluation
from .gtfs import Train
from .network import Network
from .scenario import hhmm_to_min

RANGE = ("low", "central", "high")


def load(path: str) -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)


def train_km(net: Network, cfg: dict, t: Train) -> float:
    km = {}
    for k, v in cfg["edge_km"].items():
        a, b = k.split("-")
        km[(a, b)] = km[(b, a)] = float(v)
    total = 0.0
    for s1, s2 in zip(t.stops, t.stops[1:]):
        path = net.path(s1.station, s2.station)
        total += sum(km[(x, y)] for x, y in zip(path, path[1:]))
    return total


def _railcar_km(net, cfg, trains):
    return sum(train_km(net, cfg, t) for t in trains if t.kind in ("branch", "planned"))


def _commute_ok(ev: Evaluation, o: str, d: str, cfg: dict) -> bool:
    a0, a1 = (hhmm_to_min(x) for x in cfg["arrive_by"])
    l0, l1 = (hhmm_to_min(x) for x in cfg["leave_after"])
    there = any(a0 <= j.arr <= a1 for j in ev.best_journeys(o, d))
    home = any(l0 <= j.dep <= l1 for j in ev.best_journeys(d, o))
    return there and home


def appraise(net: Network, cfg: dict, today: Evaluation, today_trains: list[Train],
             ev: Evaluation, trains: list[Train]) -> dict:
    """Extra running, its yearly cost, and extra journeys, each low / central / high."""
    c, dm = cfg["costs"], cfg["demand"]
    extra_km_day = _railcar_km(net, cfg, trains) - _railcar_km(net, cfg, today_trains)
    vkm_year = extra_km_day * c["cars_per_train"] * c["operating_days_per_year"]
    cost = {k: vkm_year * c["per_vehicle_km_eur"][k] for k in RANGE}

    before = max(today.dublin_connections_kept, 1)
    ratio = ev.dublin_connections_kept / before
    commute_pairs = [p for p in dm["commuters"]
                     if _commute_ok(ev, p["from"], p["to"], dm) and not _commute_ok(today, p["from"], p["to"], dm)]
    trips = {}
    for k in RANGE:
        dublin = dm["branch_boardings_per_day"] * (ratio ** dm["service_elasticity"][k] - 1) \
            * c["operating_days_per_year"]
        commute = sum(2 * p["workers"] * dm["rail_share"][k] for p in commute_pairs) * dm["working_days_per_year"]
        trips[k] = dublin + commute
    return {
        "extra_train_km_per_day": round(extra_km_day, 1),
        "extra_vehicle_km_per_year": round(vkm_year),
        "cost_eur_per_year": {k: round(v, -3) for k, v in cost.items()},
        "new_commuting_markets": [f"{p['from']} to {p['to']}" for p in commute_pairs],
        "extra_journeys_per_year": {k: round(v, -2) for k, v in trips.items()},
        # cheapest case: low cost over high demand; dearest: high cost over low demand
        "cost_per_extra_journey_eur": {
            "low": _per(cost["low"], trips["high"]), "central": _per(cost["central"], trips["central"]),
            "high": _per(cost["high"], trips["low"])},
    }


def _per(cost, trips):
    return round(cost / trips, 2) if trips > 0 else None


def markdown(rows: list[tuple[str, dict]], cfg: dict) -> str:
    def rng(d, fmt):
        return f"{fmt(d['low'])} / **{fmt(d['central'])}** / {fmt(d['high'])}"
    eur = lambda v: "-" if v is None else f"€{v:,.0f}"  # noqa: E731
    out = ["# Funder figures (screening, low / **central** / high)", "",
           "Compared with today's timetable. Costs are extra railcar running only: no new trains, "
           "track or staff are assumed. Inputs and sources: data/funder.yaml.", "",
           "| scenario | extra train-km a day | yearly cost | extra journeys a year | cost per extra journey | "
           "new commuting markets |", "|---|---|---|---|---|---|"]
    for name, a in rows:
        out.append(f"| {name} | {a['extra_train_km_per_day']} | {rng(a['cost_eur_per_year'], eur)} | "
                   f"{rng(a['extra_journeys_per_year'], lambda v: f'{v:,.0f}')} | "
                   f"{rng(a['cost_per_extra_journey_eur'], lambda v: eur(v) if v is None else f'€{v:,.2f}')} | "
                   f"{', '.join(a['new_commuting_markets']) or '-'} |")
    out += ["", "How the figures are made:", "",
            f"- Cost: extra railcar km × {cfg['costs']['cars_per_train']} cars × "
            f"{cfg['costs']['operating_days_per_year']} days × cost per vehicle-km "
            f"(€{cfg['costs']['per_vehicle_km_eur']['low']} / €{cfg['costs']['per_vehicle_km_eur']['central']} / "
            f"€{cfg['costs']['per_vehicle_km_eur']['high']}; central from the NTA 2024 PSO bulletin).",
            "- Journeys: today's Ballina and Foxford boardings (NTA rail census 2023) scaled by the change in Dublin "
            "connections, plus Ballina–Castlebar commuters (Western Development Commission) at a 2% / 5% / 10% rail "
            "share, counted only where a scenario first makes the train work for a 9-to-5 day.",
            "- Not counted: fares, leisure and school trips within Mayo, journeys to Westport or Claremorris, "
            "and car or carbon savings. A full appraisal under the Transport Appraisal Framework would add these.",
            ""]
    return "\n".join(out)


def hourly_chart_svg(path: str, today: Evaluation, ev: Evaluation, name: str,
                     pairs=(("ballina", "castlebar"), ("ballina", "westport"))) -> None:
    """Trains a day from Ballina to Castlebar or Westport, by hour of departure: today vs the scenario."""
    def per_hour(e):
        seen = set()
        for o, d in pairs:
            for j in e.best_journeys(o, d):
                seen.add(j.dep)  # one train serves both towns
        return Counter(m // 60 for m in seen)
    t0, s0 = per_hour(today), per_hour(ev)
    hours = list(range(5, 24))
    top = max([1] + list(t0.values()) + list(s0.values()))
    W, H, left, bottom, topm = 400, 260, 34, 40, 62
    pw, ph = W - left - 10, H - bottom - topm
    bw = pw / len(hours)
    blue, orange, ink, ink2, grid = "#257de0", "#f47230", "#1f1f1f", "#6b6b6b", "#e4e4e4"
    el = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
          f'font-family="system-ui, sans-serif" role="img" aria-label="Trains from Ballina to Castlebar or Westport '
          f'by hour, today and {name}">',
          f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
          f'<text x="{left}" y="20" font-size="13" font-weight="600" fill="{ink}">Ballina to Castlebar or Westport: '
          f'trains by hour</text>',
          f'<text x="{left}" y="36" font-size="11" fill="{ink2}">Today {sum(t0.values())} a day, {name} '
          f'{sum(s0.values())} a day. Includes a change at Manulla.</text>',
          f'<rect x="{left}" y="46" width="10" height="10" rx="2" fill="{orange}"/>'
          f'<text x="{left + 14}" y="55" font-size="11" fill="{ink}">Today</text>',
          f'<rect x="{left + 60}" y="46" width="10" height="10" rx="2" fill="{blue}"/>'
          f'<text x="{left + 74}" y="55" font-size="11" fill="{ink}">{name}</text>']
    for v in range(0, top + 1):
        y = topm + ph - v / top * ph
        el.append(f'<line x1="{left}" x2="{left + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="{grid}" stroke-width="1"/>')
        el.append(f'<text x="{left - 6}" y="{y + 4:.1f}" font-size="10" text-anchor="end" fill="{ink2}">{v}</text>')
    for i, h in enumerate(hours):
        x = left + i * bw
        for k, (cnt, col) in enumerate(((t0[h], orange), (s0[h], blue))):
            if cnt:
                hh = cnt / top * ph
                el.append(f'<rect x="{x + 2 + k * (bw - 4) / 2:.1f}" y="{topm + ph - hh:.1f}" '
                          f'width="{(bw - 4) / 2 - 1:.1f}" height="{hh:.1f}" rx="2" fill="{col}">'
                          f'<title>{h:02d}:00 {"today" if k == 0 else name}: {cnt}</title></rect>')
        if h % 3 == 0:
            el.append(f'<text x="{x + bw / 2:.1f}" y="{topm + ph + 14}" font-size="10" text-anchor="middle" '
                      f'fill="{ink2}">{h:02d}:00</text>')
    el.append(f'<line x1="{left}" x2="{left + pw}" y1="{topm + ph}" y2="{topm + ph}" stroke="{ink2}"/>')
    el.append(f'<text x="{left}" y="{H - 6}" font-size="10" fill="{ink2}">Source: Irish Rail GTFS; scenario from '
              f'the Maytró engine. Screening figures.</text>')
    el.append("</svg>")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        fh.write("\n".join(el))
