"""Check and score a finished timetable, independently of the solver.

Everything here works on a plain list of trains, so the same code scores the
published timetable and a solver result, and double-checks that the solver
obeyed the rules.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .gtfs import Train
from .network import Network
from .scenario import Scenario, min_to_hhmm


@dataclass
class Journey:
    dep: int
    arr: int
    via: str | None  # interchange place, or None for a direct train


@dataclass
class Evaluation:
    journeys: dict[tuple[str, str], list[Journey]]
    hours: dict[tuple[str, str], set[int]]
    score: float
    connections: list[dict]
    conflicts: list[str]
    vehicles: list[dict] = field(default_factory=list)

    @property
    def dublin_connections_kept(self) -> int:
        return sum(1 for c in self.connections if c["dublin_ok"])

    @property
    def both_way_connections(self) -> int:
        return sum(1 for c in self.connections if c["feeder"] and c["onward"])

    def best_journeys(self, o: str, d: str) -> list[Journey]:
        """The journeys a passenger would actually take: for each departure the earliest
        arrival, leaving out any that a later departure overtakes."""
        by_dep = {}
        for j in self.journeys.get((o, d), []):
            if j.dep not in by_dep or j.arr < by_dep[j.dep].arr:
                by_dep[j.dep] = j
        out = []
        for j in sorted(by_dep.values(), key=lambda j: j.dep, reverse=True):
            if not out or j.arr < out[-1].arr:
                out.append(j)
        return out[::-1]

    def journey_quality(self, o: str, d: str) -> dict:
        """How many useful trains a day, and how long they take door to door (station to station)."""
        js = self.best_journeys(o, d)
        mins = sorted(j.arr - j.dep for j in js)
        return {"trains": len(js), "fastest": mins[0] if mins else None, "slowest": mins[-1] if mins else None,
                "median": mins[len(mins) // 2] if mins else None}


def _places(net: Network, train: Train):
    """(place, arr, dep) for each stop, with branch side and main line at Manulla merged."""
    out = []
    for s in train.stops:
        place = net.stations[s.station].place
        if out and out[-1][0] == place:
            out[-1] = (place, out[-1][1], s.dep)
        else:
            out.append((place, s.arr, s.dep))
    return out


def find_journeys(net: Network, trains: list[Train]) -> dict[tuple[str, str], list[Journey]]:
    """Every town-to-town journey on one train, or with one change within the connection window."""
    towns = {net.stations[t].place for t in net.towns}
    lo, hi = net.ops["min_connection"], net.ops["max_connection"]
    seqs = [(t, _places(net, t)) for t in trains if t.kind != "freight"]
    out: dict[tuple[str, str], list[Journey]] = defaultdict(list)
    for _t, seq in seqs:
        for i, (o, _a, dep) in enumerate(seq):
            if o not in towns or dep is None:
                continue
            for d, arr, _d in seq[i + 1:]:
                if d in towns and d != o and arr is not None:
                    out[(o, d)].append(Journey(dep, arr, None))
    for t1, s1 in seqs:
        for i, (p, a, _d) in enumerate(s1):
            if i == 0 or a is None:
                continue
            for t2, s2 in seqs:
                if t2 is t1:
                    continue
                for j, (p2, _a2, d2) in enumerate(s2):
                    if p2 != p or d2 is None or j == len(s2) - 1 or not (a + lo <= d2 <= a + hi):
                        continue
                    before = [x for x in s1[:i]]
                    after = [x for x in s2[j + 1:]]
                    back = {x[0] for x in s1[: i + 1]}
                    for o, _oa, odep in before:
                        if o not in towns or odep is None:
                            continue
                        for d, darr, _dd in after:
                            if d in towns and d != o and d not in back and darr is not None:
                                out[(o, d)].append(Journey(odep, darr, p))
    for k in out:
        out[k].sort(key=lambda j: (j.dep, j.arr))
    return out


def hours_served(journeys, scenario: Scenario):
    h0, h1 = scenario.score_hours
    return {k: {j.dep // 60 for j in v if h0 * 60 <= j.dep < h1 * 60} for k, v in journeys.items()}


def todays_connections(net: Network, trains: list[Train]) -> dict[str, set[str]]:
    """Which sides of each main line train today's timetable connects with Ballina:
    "feeder" (a Ballina train into it) and "onward" (a Ballina train out of it),
    with a wait of min_connection to dublin_max_connection minutes."""
    lo = net.ops["min_connection"]
    dhi = min(net.ops["max_connection"], net.ops.get("dublin_max_connection", net.ops["max_connection"]))
    out = {}
    for c in mainline_connections(net, trains, hi=dhi):
        out[c["train"]] = {s for s in ("feeder", "onward") if c[s]}
    return out


def mainline_connections(net: Network, trains: list[Train], hi: int | None = None) -> list[dict]:
    """For each main line train at Manulla: is there a Ballina train to feed it and one to take people on?"""
    lo = net.ops["min_connection"]
    hi = net.ops["max_connection"] if hi is None else hi
    branch_side = []
    for t in trains:
        if t.kind == "freight":
            continue
        seq = _places(net, t)
        names = [p for p, _, _ in seq]
        if "manulla" not in names or "foxford" not in names:
            continue
        # every call at Manulla counts: a trip that runs out to Castlebar and back
        # calls there twice, once from Ballina and once towards it
        for k, name in enumerate(names):
            if name != "manulla":
                continue
            _p, a, d = seq[k]
            if "foxford" in names[:k] and a is not None:
                branch_side.append(("from_ballina", a, t))
            if "foxford" in names[k + 1:] and d is not None:
                branch_side.append(("to_ballina", d, t))
    out = []
    for m in trains:
        if m.kind != "main":
            continue
        seq = _places(net, m)
        hit = [x for x in seq if x[0] == "manulla"]
        names = [p for p, _, _ in seq]
        if not hit or "foxford" in names:
            continue
        _p, a, d = hit[0]
        a = a if a is not None else d
        d = d if d is not None else a
        feeder = [t for kind, ta, t in branch_side if kind == "from_ballina" and d - hi <= ta <= d - lo]
        onward = [t for kind, td, t in branch_side if kind == "to_ballina" and a + lo <= td <= a + hi]
        to_dublin = names.index("manulla") < len(names) - 1 and names[-1] == "ballyhaunis"
        dhi = min(hi, net.ops.get("dublin_max_connection", hi))
        dublin_feeder = any(d - dhi <= ta <= d - lo for kind, ta, _t in branch_side if kind == "from_ballina")
        dublin_onward = any(a + lo <= td <= a + dhi for kind, td, _t in branch_side if kind == "to_ballina")
        out.append({"train": m.id, "at": min_to_hhmm(a), "towards": m.last.station,
                    "feeder": bool(feeder), "onward": bool(onward),
                    # Irish Rail guarantees the Dublin side: Ballina people can catch
                    # every train to Dublin, and every train from Dublin has a Ballina train.
                    "dublin_ok": dublin_feeder if to_dublin else dublin_onward})
    return out


def presence(net: Network, trains: list[Train], day_start: int, day_end: int):
    """Minutes each train or vehicle stands at each block-boundary station."""
    turn = net.ops["turnaround"]
    spans = []  # (station, start, end, who)
    by_vehicle = defaultdict(list)
    for t in trains:
        if t.vehicle:
            by_vehicle[t.vehicle].append(t)
        for idx, s in enumerate(t.stops):
            if not net.stations[s.station].boundary:
                continue
            if 0 < idx < len(t.stops) - 1:
                spans.append((s.station, s.arr, max(s.dep, s.arr + 1), t.id))
            elif not t.vehicle and idx == 0:
                spans.append((s.station, s.dep - turn, s.dep, t.id))
            elif not t.vehicle:
                spans.append((s.station, s.arr, s.arr + turn, t.id))
    for v, legs in by_vehicle.items():
        legs.sort(key=lambda t: t.first.dep)
        spans.append((legs[0].first.station, day_start, legs[0].first.dep, v))
        for prev, nxt in zip(legs, legs[1:]):
            spans.append((prev.last.station, prev.last.arr, nxt.first.dep, v))
        spans.append((legs[-1].last.station, legs[-1].last.arr, day_end, v))
    return spans


def find_conflicts(net: Network, trains: list[Train], day_start: int, day_end: int) -> list[str]:
    clear = net.ops.get("block_clearance", 0)
    turn = net.ops["turnaround"]
    problems = []
    occ = defaultdict(list)
    for t in trains:
        for blk, s, e in net.occupation(t.stops):
            occ[blk].append((s, e + clear, t.id))
    for blk, items in occ.items():
        items.sort()
        for i, (s1, e1, id1) in enumerate(items):
            for s2, e2, id2 in items[i + 1:]:
                if s2 >= e1:
                    break
                problems.append(f"block {blk}: {id1} ({min_to_hhmm(s1)}-{min_to_hhmm(e1)}) overlaps "
                                f"{id2} ({min_to_hhmm(s2)}-{min_to_hhmm(e2)})")
    # vehicles: each leg must start where the last one ended, after a turnaround
    by_vehicle = defaultdict(list)
    for t in trains:
        if t.vehicle:
            by_vehicle[t.vehicle].append(t)
    for v, legs in by_vehicle.items():
        legs.sort(key=lambda t: t.first.dep)
        for prev, nxt in zip(legs, legs[1:]):
            if prev.last.station != nxt.first.station:
                problems.append(f"{v}: {prev.id} ends at {prev.last.station} but {nxt.id} starts at "
                                f"{nxt.first.station}")
            elif nxt.first.dep < prev.last.arr + turn:
                problems.append(f"{v}: only {nxt.first.dep - prev.last.arr} min to turn at {prev.last.station}")
    counts = defaultdict(lambda: defaultdict(list))
    for st, s, e, who in presence(net, trains, day_start, day_end):
        for m in range(s, e):
            counts[st][m].append(who)
    for st, per_min in counts.items():
        cap = net.stations[st].tracks
        bad = sorted(m for m, w in per_min.items() if len(w) > cap)
        if bad:
            problems.append(f"{st}: more than {cap} train(s) at {min_to_hhmm(bad[0])} "
                            f"({', '.join(per_min[bad[0]])})")
    return problems


def evaluate(net: Network, scenario: Scenario, trains: list[Train]) -> Evaluation:
    day_start = scenario.first_departure - 60
    day_end = scenario.last_departure + 120
    journeys = find_journeys(net, trains)
    hours = hours_served(journeys, scenario)
    score = sum(scenario.weight(o, d) * len(h) for (o, d), h in hours.items())
    vehicles = []
    by_vehicle = defaultdict(list)
    for t in trains:
        if t.vehicle:
            by_vehicle[t.vehicle].append(t)
    for v, legs in sorted(by_vehicle.items()):
        legs.sort(key=lambda t: t.first.dep)
        minutes = sum(t.last.arr - t.first.dep for t in legs)
        vehicles.append({"vehicle": v, "trips": len(legs), "first": min_to_hhmm(legs[0].first.dep),
                         "last": min_to_hhmm(legs[-1].last.arr), "running_minutes": minutes,
                         "span_hours": round((legs[-1].last.arr - legs[0].first.dep) / 60, 1)})
    return Evaluation(journeys=journeys, hours=hours, score=score,
                      connections=mainline_connections(net, trains),
                      conflicts=find_conflicts(net, trains, day_start, day_end), vehicles=vehicles)
