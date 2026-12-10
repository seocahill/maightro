"""Find the best timetable for the extra vehicles in a scenario.

The model, in plain terms:

* Main line (and freight) trains keep their times. They are fixed.
* Each scenario vehicle starts the day at its home station and must end it
  there. In between it runs trips between the stations it may turn back at.
  A trip may leave at any minute; the solver picks which trips run.
* A block (single track between two places where trains can pass) holds one
  train at a time. A station holds no more trains than it has tracks.
* After each trip a vehicle needs the turnaround time before it can leave again.
* Optionally, every Dublin connection that exists today must be kept.
* The score: for each pair of towns and each hour of the day, one point if a
  train leaves in that hour (direct, or with a change of no more than
  max_connection minutes). A tiny cost per running minute stops pointless trips.

This is a time-expanded network flow model solved with Google OR-Tools CP-SAT.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from .evaluate import _places, find_journeys, hours_served
from .gtfs import Train
from .network import Network, Stop
from .scenario import Scenario, Vehicle

SCALE = 1000  # objective is integer: one point = 1000


@dataclass
class Arc:
    vehicle: str
    origin: str
    dest: str
    dep: int
    arr: int
    avail: int
    stops: list[Stop]
    occ: list[tuple[str, int, int]]
    places: list[tuple[str, int | None, int | None]]


@dataclass
class SolveResult:
    status: str
    trains: list[Train]
    objective: float | None
    bound: float | None
    arcs_considered: int
    wall_seconds: float
    missed_connections: int


def _area(net: Network, vehicle: Vehicle) -> set[str]:
    area = set()
    for a in vehicle.turn_at:
        for b in vehicle.turn_at:
            area.update(net.path(a, b))
    return area


def turn_points(net: Network, vehicle: Vehicle) -> list[str]:
    """Where the vehicle may turn back: its listed stations, plus any loop switched on in its area."""
    area = _area(net, vehicle)
    extra = [l for l in net.loops_on if l in area and l not in vehicle.turn_at]
    pts = list(vehicle.turn_at) + extra
    for p in pts:
        if not net.stations[p].boundary:
            raise ValueError(f"{vehicle.id} cannot turn at {p}: it has one track and isn't a terminus")
    return pts


def _fixed_blocks(net: Network, fixed: list[Train]):
    clear = net.ops.get("block_clearance", 0)
    out = defaultdict(list)
    for t in fixed:
        for blk, s, e in net.occupation(t.stops):
            out[blk].append((s, e + clear))
    return out


def _fixed_presence(net: Network, fixed: list[Train]):
    turn = net.ops["turnaround"]
    count = defaultdict(lambda: defaultdict(int))
    for t in fixed:
        for idx, s in enumerate(t.stops):
            if not net.stations[s.station].boundary:
                continue
            if 0 < idx < len(t.stops) - 1:
                rng = range(s.arr, max(s.dep, s.arr + 1))
            elif idx == 0:
                rng = range(s.dep - turn, s.dep)
            else:
                rng = range(s.arr, s.arr + turn)
            for m in rng:
                count[s.station][m] += 1
    return count


def build_arcs(net: Network, sc: Scenario, fixed: list[Train], horizon: int, step: int = 1) -> list[Arc]:
    turn = net.ops["turnaround"]
    clear = net.ops.get("block_clearance", 0)
    fblocks = _fixed_blocks(net, fixed)
    fpres = _fixed_presence(net, fixed)
    arcs = []
    for v in sc.vehicles:
        pts = turn_points(net, v)
        for a in pts:
            for b in pts:
                if a == b:
                    continue
                tmpl = net.timed_path(a, b, 0)
                dur = tmpl[-1].arr
                occ_t = net.occupation(tmpl)
                for dep in range(sc.first_departure, sc.last_departure + 1, step):
                    if dep + dur + turn > horizon:
                        break
                    occ = [(blk, s + dep, e + dep) for blk, s, e in occ_t]
                    if any(s < fe and fs < e + clear for blk, s, e in occ for fs, fe in fblocks.get(blk, ())):
                        continue
                    stops = [Stop(s.station, None if s.arr is None else s.arr + dep,
                                  None if s.dep is None else s.dep + dep) for s in tmpl]
                    # calling at a loop part-way: the loop needs a free track
                    blocked = False
                    for s in stops[1:-1]:
                        st = net.stations[s.station]
                        if st.boundary and any(fpres[s.station][m] >= st.tracks
                                               for m in range(s.arr, max(s.dep, s.arr + 1))):
                            blocked = True
                            break
                    if blocked:
                        continue
                    t = Train(id="", stops=stops, kind="planned", vehicle=v.id)
                    arcs.append(Arc(v.id, a, b, dep, dep + dur, dep + dur + turn, stops, occ, _places(net, t)))
    return arcs


def _serves(a: Arc, side: str, fa: int, fd: int, lo: int, hi: int) -> bool:
    pn = [p for p, _, _ in a.places]
    if "manulla" not in pn or "foxford" not in pn:
        return False
    k = pn.index("manulla")
    _p, aa, ad = a.places[k]
    if side == "feeder":
        return pn.index("foxford") < k and aa is not None and fd - hi <= aa <= fd - lo
    return pn.index("foxford") > k and ad is not None and fa + lo <= ad <= fa + hi


def _add_hint(m, net, sc, arcs, x, wait, hint, t0, horizon):
    """Start from an earlier timetable (for example a coarser or loop-free solve).

    Hints every trip and where each railcar stands idle, so the solver starts
    from a complete, valid timetable and only has to improve on it.
    """
    turn = net.ops["turnaround"]
    wanted = {(t.vehicle, t.first.station, t.last.station, t.first.dep) for t in hint}
    for i, a in enumerate(arcs):
        m.AddHint(x[i], (a.vehicle, a.origin, a.dest, a.dep) in wanted)
    for v in sc.vehicles:
        legs = sorted((t for t in hint if t.vehicle == v.id), key=lambda t: t.first.dep)
        idle = []  # (station, from, to)
        pos, free = v.home, t0
        for t in legs:
            idle.append((pos, free, t.first.dep))
            pos, free = t.last.station, t.last.arr + turn
        idle.append((pos, free, horizon))
        for (vid, p, tm), w in wait.items():
            if vid == v.id:
                m.AddHint(w, any(st == p and a <= tm < b for st, a, b in idle))


def solve(net: Network, sc: Scenario, fixed: list[Train], time_limit: float = 60.0,
          workers: int = 8, log: bool = False, step: int = 1,
          hint: list[Train] | None = None) -> SolveResult:
    """step: trips may leave every `step` minutes. 1 is exact; 2 or 3 solves the bigger scenarios much faster."""
    turn = net.ops["turnaround"]
    lo, hi = net.ops["min_connection"], net.ops["max_connection"]
    t0 = sc.first_departure
    horizon = sc.last_departure + 120
    arcs = build_arcs(net, sc, fixed, horizon, step)
    m = cp_model.CpModel()
    x = [m.NewBoolVar(f"a{i}") for i in range(len(arcs))]

    # --- vehicle flow --------------------------------------------------------
    fpres = _fixed_presence(net, fixed)
    wait = {}
    for v in sc.vehicles:
        pts = turn_points(net, v)
        out_at = defaultdict(list)
        in_at = defaultdict(list)
        for i, a in enumerate(arcs):
            if a.vehicle == v.id:
                out_at[(a.origin, a.dep)].append(x[i])
                in_at[(a.dest, a.avail)].append(x[i])
        for p in pts:
            for t in range(t0, horizon):
                wait[(v.id, p, t)] = m.NewBoolVar("")
        for p in pts:
            for t in range(t0, horizon + 1):
                inflow = list(in_at[(p, t)])
                if t > t0:
                    inflow.append(wait[(v.id, p, t - 1)])
                outflow = list(out_at[(p, t)])
                if t < horizon:
                    outflow.append(wait[(v.id, p, t)])
                src = 1 if (p == v.home and t == t0) else 0
                sink = 1 if (p == v.home and t == horizon) else 0
                m.Add(sum(inflow) + src == sum(outflow) + sink)

    for v in sc.vehicles:
        if v.max_trips is not None:
            m.Add(sum(x[i] for i, a in enumerate(arcs) if a.vehicle == v.id) <= v.max_trips)

    # --- station tracks ------------------------------------------------------
    at_station = defaultdict(lambda: defaultdict(list))
    for (vid, p, t), w in wait.items():
        at_station[p][t].append(w)
    for i, a in enumerate(arcs):
        for tm in range(a.arr, a.avail):
            at_station[a.dest][tm].append(x[i])
        for s in a.stops[1:-1]:
            if net.stations[s.station].boundary:
                for tm in range(s.arr, max(s.dep, s.arr + 1)):
                    at_station[s.station][tm].append(x[i])
    for st, per_min in at_station.items():
        cap = net.stations[st].tracks
        for tm, lits in per_min.items():
            room = cap - fpres[st][tm]
            if len(lits) > room:
                m.Add(sum(lits) <= max(room, 0))

    # --- blocks shared by more than one vehicle ------------------------------
    if len(sc.vehicles) > 1:
        clear = net.ops.get("block_clearance", 0)
        per_block = defaultdict(list)
        for i, a in enumerate(arcs):
            for blk, s, e in a.occ:
                if e + clear > s:
                    per_block[blk].append(m.NewOptionalFixedSizeIntervalVar(s, e + clear - s, x[i], ""))
        for blk, ivs in per_block.items():
            vehicles_here = {arcs[i].vehicle for i in range(len(arcs)) if any(o[0] == blk for o in arcs[i].occ)}
            if len(vehicles_here) > 1:
                m.AddNoOverlap(ivs)

    # --- Dublin connections --------------------------------------------------
    misses = []
    dublin_misses = []
    if sc.keep_mainline_connections or sc.connect_every_mainline:
        for f in fixed:
            if f.kind != "main":
                continue
            seq = _places(net, f)
            names = [p for p, _, _ in seq]
            if "manulla" not in names or "foxford" in names:
                continue
            _p, fa, fd = seq[names.index("manulla")]
            fa = fa if fa is not None else fd
            fd = fd if fd is not None else fa
            to_dublin = names[-1] == "ballyhaunis"
            if sc.connect_every_mainline:
                # every main line train: a Ballina train into it AND one out of it
                for side in ("feeder", "onward"):
                    lits = [x[i] for i, a in enumerate(arcs) if _serves(a, side, fa, fd, lo, hi)]
                    miss = m.NewBoolVar(f"miss_{side}_{f.id}")
                    m.Add(sum(lits) + miss >= 1)
                    misses.append(miss)
                    # the side Irish Rail guarantees today (into trains to Dublin, out of
                    # trains from Dublin) must never be given up for a new one
                    if sc.keep_mainline_connections and side == ("feeder" if to_dublin else "onward"):
                        dublin_misses.append(miss)
                continue
            lits = []
            for i, a in enumerate(arcs):
                pn = [p for p, _, _ in a.places]
                if "manulla" not in pn or "foxford" not in pn:
                    continue
                k = pn.index("manulla")
                _pp, aa, ad = a.places[k]
                if to_dublin and pn.index("foxford") < k and aa is not None and fd - hi <= aa <= fd - lo:
                    lits.append(x[i])
                if not to_dublin and pn.index("foxford") > k and ad is not None and fa + lo <= ad <= fa + hi:
                    lits.append(x[i])
            miss = m.NewBoolVar(f"miss_{f.id}")
            m.Add(sum(lits) + miss >= 1)
            misses.append(miss)

    # --- score -----------------------------------------------------------------
    h0, h1 = sc.score_hours
    towns = {net.stations[t].place for t in net.towns}
    fixed_hours = hours_served(find_journeys(net, fixed), sc)
    sources = defaultdict(list)

    def credit(o, d, dep, lit):
        if o == d or not (h0 * 60 <= dep < h1 * 60):
            return
        h = dep // 60
        if h in fixed_hours.get((o, d), ()):
            return
        sources[(o, d, h)].append(lit)

    fixed_seqs = [_places(net, f) for f in fixed if f.kind != "freight"]
    deps_at = defaultdict(list)  # place -> [(dep, towns after)]
    arrs_at = defaultdict(list)  # place -> [(arr, [(town, dep)] before)]
    for seq in fixed_seqs:
        for j, (p, a, d) in enumerate(seq):
            if d is not None and j < len(seq) - 1:
                deps_at[p].append((d, [q for q, _, _ in seq[j + 1:] if q in towns]))
            if a is not None and j > 0:
                arrs_at[p].append((a, [(q, qd) for q, _, qd in seq[:j] if q in towns and qd is not None]))

    for i, a in enumerate(arcs):
        seq = a.places
        for j, (o, _oa, od) in enumerate(seq):
            if o in towns and od is not None:
                for d, _da, _dd in seq[j + 1:]:
                    if d in towns:
                        credit(o, d, od, x[i])
        for j, (p, pa, pd) in enumerate(seq):
            before = {q for q, _, _ in seq[: j + 1]}
            if j > 0 and pa is not None:  # off this trip, onto a fixed train
                for fdep, after in deps_at.get(p, ()):
                    if pa + lo <= fdep <= pa + hi:
                        for o, _oa, od in seq[:j]:
                            if o in towns and od is not None:
                                for d in after:
                                    if d not in before:
                                        credit(o, d, od, x[i])
            if j < len(seq) - 1 and pd is not None:  # off a fixed train, onto this trip
                after_here = [q for q, _, _ in seq[j + 1:] if q in towns]
                for farr, prior in arrs_at.get(p, ()):
                    if farr + lo <= pd <= farr + hi:
                        prior_names = {q for q, _ in prior}
                        for o, od in prior:
                            for d in after_here:
                                if d not in prior_names:
                                    credit(o, d, od, x[i])

    # Changes between two planned trips (including staying on the same railcar).
    # y is true when trip i runs and at least one suitable onward trip runs too.
    onward = defaultdict(list)  # (place, towns after) -> [(dep, arc index)]
    for i2, a in enumerate(arcs):
        for j, (p, _pa, pd) in enumerate(a.places[:-1]):
            if pd is not None:
                after = tuple(q for q, _, _ in a.places[j + 1:] if q in towns)
                if after:
                    onward[p].append((pd, i2, after))
    for p in onward:
        onward[p].sort()
    for i, a in enumerate(arcs):
        seq = a.places
        for j, (p, pa, _pd) in enumerate(seq):
            if j == 0 or pa is None or p not in onward:
                continue
            before = {q for q, _, _ in seq[: j + 1]}
            origins = [(o, od) for o, _oa, od in seq[:j] if o in towns and od is not None]
            if not origins:
                continue
            groups = defaultdict(list)
            for pd, i2, after in onward[p]:
                if pd > pa + hi:
                    break
                if pd >= pa + lo and i2 != i:
                    groups[after].append(x[i2])
            for after, lits in groups.items():
                pairs = [(o, d, od) for o, od in origins for d in after if d not in before
                         and h0 * 60 <= od < h1 * 60 and od // 60 not in fixed_hours.get((o, d), ())]
                if not pairs:
                    continue
                y = m.NewBoolVar("")
                m.AddImplication(y, x[i])
                m.Add(y <= sum(lits))
                for o, d, od in pairs:
                    credit(o, d, od, y)

    obj = []
    for (o, d, h), lits in sources.items():
        c = m.NewBoolVar("")
        m.Add(c <= sum(lits))
        obj.append(int(SCALE * sc.weight(o, d)) * c)
    run_cost = round(SCALE * sc.cost_per_train_minute)
    obj += [-run_cost * (a.arr - a.dep) * x[i] for i, a in enumerate(arcs)]
    obj += [-1000 * SCALE * mv for mv in misses]
    obj += [-100000 * SCALE * mv for mv in dublin_misses]
    m.Maximize(sum(obj))

    if hint:
        _add_hint(m, net, sc, arcs, x, wait, hint, t0, horizon)

    solver = cp_model.CpSolver()
    if hint:
        solver.parameters.repair_hint = True
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = workers
    solver.parameters.log_search_progress = log
    status = solver.Solve(m)
    name = solver.StatusName(status)
    trains = []
    missed = 0
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        chosen = sorted((a for i, a in enumerate(arcs) if solver.Value(x[i])), key=lambda a: (a.vehicle, a.dep))
        count = defaultdict(int)
        for a in chosen:
            count[a.vehicle] += 1
            trains.append(Train(id=f"{a.vehicle}-{count[a.vehicle]:02d}", stops=a.stops, kind="planned",
                                vehicle=a.vehicle))
        missed = sum(solver.Value(mv) for mv in misses)
    return SolveResult(
        status=name, trains=trains,
        objective=solver.ObjectiveValue() / SCALE if trains or status == cp_model.OPTIMAL else None,
        bound=solver.BestObjectiveBound() / SCALE, arcs_considered=len(arcs),
        wall_seconds=solver.WallTime(), missed_connections=missed,
    )
