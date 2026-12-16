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


def _legs(ev: Evaluation, mk: dict) -> tuple[bool, bool]:
    """Is there a train there in the morning window, and one back in the afternoon window?"""
    a0, a1 = (hhmm_to_min(x) for x in mk["arrive"])
    l0, l1 = (hhmm_to_min(x) for x in mk["leave"])
    there = any(a0 <= j.arr <= a1 for j in ev.best_journeys(mk["from"], mk["to"]))
    back = any(l0 <= j.dep <= l1 for j in ev.best_journeys(mk["to"], mk["from"]))
    return there, back


def _legs_used(ev: Evaluation, mk: dict) -> int:
    there, back = _legs(ev, mk)
    if mk.get("one_way"):
        return int(there) + int(back)
    return 2 if there and back else 0


def _count(ev: Evaluation, e: dict) -> int:
    """Trains a day there and back, the smaller of the two."""
    return min(len(ev.best_journeys(e["from"], e["to"])), len(ev.best_journeys(e["to"], e["from"])))


def _val(v, k):
    return v[k] if isinstance(v, dict) else v


def market_changes(today: Evaluation, ev: Evaluation, cfg: dict) -> list[dict]:
    """Per market: legs a day that work today and in the scenario."""
    out = []
    for mk in cfg["demand"]["markets"]:
        there0, back0 = _legs(today, mk)
        there1, back1 = _legs(ev, mk)
        out.append({"market": mk, "today": _legs_used(today, mk), "scenario": _legs_used(ev, mk),
                    "today_legs": (there0, back0), "scenario_legs": (there1, back1)})
    return out


def appraise(net: Network, cfg: dict, today: Evaluation, today_trains: list[Train],
             ev: Evaluation, trains: list[Train]) -> dict:
    """Extra running, its yearly cost, and extra journeys, each low / central / high."""
    c, dm = cfg["costs"], cfg["demand"]
    extra_km_day = _railcar_km(net, cfg, trains) - _railcar_km(net, cfg, today_trains)
    vkm_year = extra_km_day * c["cars_per_train"] * c["operating_days_per_year"]
    cost = {k: vkm_year * c["per_vehicle_km_eur"][k] for k in RANGE}

    before = max(today.dublin_connections_kept, 1)
    ratio = ev.dublin_connections_kept / before
    changes = market_changes(today, ev, cfg)
    trips, parts = {}, {}
    for k in RANGE:
        dublin = dm["branch_boardings_per_day"] * (ratio ** dm["service_elasticity"][k] - 1) \
            * c["operating_days_per_year"]
        by = {"commuting": 0.0, "school": 0.0, "students": 0.0, "hospital": 0.0}
        for ch in changes:
            mk = ch["market"]
            n = _val(mk["people"], k) * _val(mk["share"], k) * mk["days"] * (ch["scenario"] - ch["today"])
            purpose = mk.get("purpose") or ("school" if mk.get("one_way") else "commuting")
            by[purpose] = by.get(purpose, 0.0) + n
        other = by["commuting"] * dm["other_trips_per_commute_trip"][k]
        # Events: the full figure is for a good service both ways; it scales with
        # the share of the scenario's Ballina-Castlebar trains that are new.
        events = 0.0
        for e in dm.get("events") or []:
            n0, n1 = _count(today, e), _count(ev, e)
            if n1 > n0:
                events += _val(e["per_year"], k) * _val(e["people"], k) * _val(e["share"], k) * 2 * (1 - n0 / n1)
        parts[k] = {"dublin": round(dublin, -2), **{p: round(v, -2) for p, v in by.items()},
                    "other": round(other, -2), "events": round(events, -2)}
        trips[k] = dublin + sum(by.values()) + other + events
    fare = (cfg.get("fares") or {}).get("per_journey_eur", {k: 0.0 for k in RANGE})
    revenue = {k: trips[k] * fare[k] for k in RANGE}
    # widest honest range: dearest case pairs high cost with low revenue
    net = {"low": cost["low"] - revenue["high"], "central": cost["central"] - revenue["central"],
           "high": cost["high"] - revenue["low"]}
    return {
        "extra_train_km_per_day": round(extra_km_day, 1),
        "extra_vehicle_km_per_year": round(vkm_year),
        "cost_eur_per_year": {k: round(v, -3) for k, v in cost.items()},
        "markets": [{"name": ch["market"]["name"], "today": ch["today_legs"], "scenario": ch["scenario_legs"]}
                    for ch in changes],
        "new_commuting_markets": [ch["market"]["name"] for ch in changes if ch["scenario"] > ch["today"]],
        "journeys_by_purpose": parts,
        "extra_journeys_per_year": {k: round(v, -2) for k, v in trips.items()},
        "fare_revenue_eur_per_year": {k: round(v, -3) for k, v in revenue.items()},
        "net_cost_eur_per_year": {k: round(v, -3) for k, v in net.items()},
        "share_of_cost_covered": {k: (round(revenue[k] / cost[k], 2) if cost[k] > 0 else None) for k in RANGE},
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
           "| scenario | extra train-km a day | yearly cost | extra journeys a year | fare revenue a year | "
           "net cost a year | cost per extra journey | markets newly served |", "|---|---|---|---|---|---|---|---|"]
    for name, a in rows:
        out.append(f"| {name} | {a['extra_train_km_per_day']} | {rng(a['cost_eur_per_year'], eur)} | "
                   f"{rng(a['extra_journeys_per_year'], lambda v: f'{v:,.0f}')} | "
                   f"{rng(a['fare_revenue_eur_per_year'], eur)} | {rng(a['net_cost_eur_per_year'], eur)} | "
                   f"{rng(a['cost_per_extra_journey_eur'], lambda v: eur(v) if v is None else f'€{v:,.2f}')} | "
                   f"{', '.join(a['new_commuting_markets']) or '-'} |")
    yes = lambda b: "yes" if b else "no"  # noqa: E731
    out += ["", "Which journeys work (a train there in the morning window / back in the afternoon window):", "",
            "| scenario | market | today | scenario |", "|---|---|---|---|"]
    for name, a in rows:
        for m in a["markets"]:
            out.append(f"| {name} | {m['name']} | {yes(m['today'][0])} / {yes(m['today'][1])} | "
                       f"{yes(m['scenario'][0])} / {yes(m['scenario'][1])} |")
    out += ["", "Central extra journeys a year by purpose:", "",
            "| scenario | Dublin connections | commuting | school | students | hospital | other purposes | events |",
            "|---|---|---|---|---|---|---|---|"]
    for name, a in rows:
        p = a["journeys_by_purpose"]["central"]
        out.append(f"| {name} | {p['dublin']:,.0f} | {p['commuting']:,.0f} | {p['school']:,.0f} | "
                   f"{p.get('students', 0):,.0f} | {p.get('hospital', 0):,.0f} | {p['other']:,.0f} | "
                   f"{p.get('events', 0):,.0f} |")
    out += ["", "How the figures are made:", "",
            f"- Cost: extra railcar km × {cfg['costs']['cars_per_train']} cars × "
            f"{cfg['costs']['operating_days_per_year']} days × cost per vehicle-km "
            f"(€{cfg['costs']['per_vehicle_km_eur']['low']} / €{cfg['costs']['per_vehicle_km_eur']['central']} / "
            f"€{cfg['costs']['per_vehicle_km_eur']['high']}; central from the NTA 2024 PSO bulletin).",
            "- Journeys: today's Ballina and Foxford boardings (NTA rail census 2023) scaled by the change in Dublin "
            "connections; plus each market in funder.yaml (commuters, pupils) for every leg a scenario newly "
            "serves; plus other purposes (shopping, leisure, Westport) as a multiple of the new commuting trips.",
            f"- Fare revenue: extra journeys × €{cfg['fares']['per_journey_eur']['low']} / "
            f"€{cfg['fares']['per_journey_eur']['central']} / €{cfg['fares']['per_journey_eur']['high']} a journey "
            "(central: the 2024 all-rail average). Net cost pairs low cost with high revenue and the reverse.",
            "- Not counted: journeys made better but not newly possible, and car or carbon savings. "
            "A full appraisal under the Transport Appraisal Framework would add these.",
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
