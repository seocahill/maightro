"""Find the best timetable for the extra vehicles in a scenario.

The model, in plain terms:

* Main line (and freight) trains keep their times, unless the scenario lets the
  solver move main line trains (mainline_shift): then each main line train runs
  at one of its possible times, within the Mayo section only.
* Each scenario vehicle starts the day at its home station and must end it
  there. In between it runs trips between the stations it may turn back at.
  A trip may leave at any minute; the solver picks which trips run.
* A block (single track between two places where trains can pass) holds one
  train at a time. A station holds no more trains than it has tracks.
* After each trip a vehicle needs the turnaround time before it can leave again.
* Optionally, every Dublin connection that exists today must be kept, or every
  main line train must get a Ballina train into it and out of it.
* The score: for each pair of towns and each hour of the day, one point if a
  train leaves in that hour (direct, or with a change of no more than
  max_connection minutes). Minus a cost for every minute passengers wait on a
  required connection (journey quality), for every minute a main line train is
  moved, and a tiny cost per running minute so pointless trips don't run.

This is a time-expanded network flow model solved with Google OR-Tools CP-SAT.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass, field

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
    fixed: list[Train] = field(default_factory=list)  # main line etc. as run (moved where the solver moved them)
    moved: list[dict] = field(default_factory=list)  # {train, from, published, shift}


def shifted(train: Train, shift: int) -> Train:
    """The same train, every time in the Mayo section moved by `shift` minutes."""
    moved = copy.deepcopy(train)
    for s in moved.stops:
        s.arr = None if s.arr is None else s.arr + shift
        s.dep = None if s.dep is None else s.dep + shift
    return moved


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


def _trip_templates(net: Network, v: Vehicle, pts: list[str], turn: int):
    """(origin, destination, stops from time 0) for every trip the vehicle may run.

    Plain trips run between two turn points. A trip may also go out to one of the
    vehicle's reverse_at stations, reverse there in the turnaround time, and come
    back to a turn point (out-and-back, so the single-track block stays its own).
    """
    for a in pts:
        for b in pts:
            if a != b:
                yield a, b, net.timed_path(a, b, 0)
    area = _area(net, v)
    for c in v.reverse_at:
        if c not in area:
            raise ValueError(f"{v.id} cannot reverse at {c}: it is outside the vehicle's area")
        for a in pts:
            for b in pts:
                if c in (a, b):
                    continue
                out = net.timed_path(a, c, 0)
                back = net.timed_path(c, b, out[-1].arr + turn)
                stops = out[:-1] + [Stop(c, out[-1].arr, back[0].dep)] + back[1:]
                yield a, b, stops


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
        for a, b, tmpl in _trip_templates(net, v, pts, turn):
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


def _connection_wait(a: Arc, side: str, fa: int, fd: int, lo: int, hi: int) -> int | None:
    """Minutes a passenger waits at Manulla if this trip is the connection, or None if it isn't one."""
    pn = [p for p, _, _ in a.places]
    best = None
    # every call at Manulla counts: a trip out to Castlebar and back calls twice
    for k, name in enumerate(pn):
        if name != "manulla":
            continue
        _p, aa, ad = a.places[k]
        w = None
        if side == "feeder":
            if "foxford" in pn[:k] and aa is not None and fd - hi <= aa <= fd - lo:
                w = fd - aa
        elif "foxford" in pn[k + 1:] and ad is not None and fa + lo <= ad <= fa + hi:
            w = ad - fa
        if w is not None and (best is None or w < best):
            best = w
    return best


def _serves(a: Arc, side: str, fa: int, fd: int, lo: int, hi: int) -> bool:
    return _connection_wait(a, side, fa, fd, lo, hi) is not None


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



def _hint_versions(m, versions, hint):
    """Main line trains in the hint say which time each movable train should start from."""
    at = {(t.id): t.first.dep for t in hint if t.kind == "main"}
    for tid, opts in versions.items():
        if tid not in at:
            continue
        for _sh, z, g in opts:
            if z is not None:
                m.AddHint(z, g.first.dep == at[tid])


def solve(net: Network, sc: Scenario, fixed: list[Train], time_limit: float = 60.0,
          workers: int = 8, log: bool = False, step: int = 1,
          hint: list[Train] | None = None) -> SolveResult:
    """step: trips may leave every `step` minutes. 1 is exact; 2 or 3 solves the bigger scenarios much faster.

    When main line trains may move, the exact model is slow to find good moves
    from scratch, so it first solves on a 2-minute grid (seconds) and starts
    the exact solve from that answer. Every 2-minute answer is also a 1-minute
    answer, so the result is never worse than the coarse one.
    """
    if sc.mainline_shift > 0 and step == 1 and hint is None:
        coarse = _solve_once(net, sc, fixed, max(30.0, time_limit / 2), workers, log, 2, None)
        if coarse.trains:
            fine = _solve_once(net, sc, fixed, time_limit, workers, log, 1,
                               [t for t in coarse.fixed if t.kind == "main"] + coarse.trains)
            if not fine.trains or (fine.objective or -1e18) < (coarse.objective or -1e18):
                coarse.status += " (2-minute grid)"
                return coarse
            return fine
    return _solve_once(net, sc, fixed, time_limit, workers, log, step, hint)


def _solve_once(net, sc, fixed, time_limit, workers, log, step, hint) -> SolveResult:
    turn = net.ops["turnaround"]
    lo, hi = net.ops["min_connection"], net.ops["max_connection"]
    t0 = sc.first_departure
    horizon = sc.last_departure + 120
    movable = [f for f in fixed if f.kind == "main"] if sc.mainline_shift > 0 else []
    static = [f for f in fixed if not any(f is g for g in movable)]
    arcs = build_arcs(net, sc, static, horizon, step)
    m = cp_model.CpModel()
    x = [m.NewBoolVar(f"a{i}") for i in range(len(arcs))]

    # --- main line trains: published times, or one of several if they may move ---
    sblocks = _fixed_blocks(net, static)
    clear = net.ops.get("block_clearance", 0)
    versions = {}  # train id -> [(shift, literal or None, train as run)]
    for f in fixed:
        if f.kind != "main":
            continue
        if not any(f is g for g in movable):
            versions[f.id] = [(0, None, f)]
            continue
        opts = []
        for sh in range(-sc.mainline_shift, sc.mainline_shift + 1):
            g = shifted(f, sh)
            if any(s < fe and fs < e + clear for blk, s, e in net.occupation(g.stops)
                   for fs, fe in sblocks.get(blk, ())):
                continue
            opts.append((sh, m.NewBoolVar(f"v_{f.id}_{sh}"), g))
        m.AddExactlyOne([z for _, z, _ in opts])
        versions[f.id] = opts
    moved_lits = []
    for f in movable:
        stay = [z for sh, z, _ in versions[f.id] if sh == 0]
        mv = m.NewBoolVar(f"moved_{f.id}")
        m.Add(mv + sum(stay) == 1)
        moved_lits.append(mv)
    if movable:
        m.Add(sum(moved_lits) <= sc.max_moved)

    # --- vehicle flow --------------------------------------------------------
    fpres = _fixed_presence(net, static)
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
    for opts in versions.values():
        for _sh, z, g in opts:
            if z is None:
                continue
            for st, per_min in _fixed_presence(net, [g]).items():
                for tm, n in per_min.items():
                    at_station[st][tm] += [z] * n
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

    # --- blocks shared by more than one vehicle or movable train ---------------
    users = defaultdict(list)  # block -> [(owner, start, end, literal)]
    for i, a in enumerate(arcs):
        for blk, s, e in a.occ:
            users[blk].append((a.vehicle, s, e, x[i]))
    for tid, opts in versions.items():
        for _sh, z, g in opts:
            if z is not None:
                for blk, s, e in net.occupation(g.stops):
                    users[blk].append((tid, s, e, z))
    for blk, items in users.items():
        if len({o for o, *_ in items}) > 1:
            m.AddNoOverlap([m.NewOptionalFixedSizeIntervalVar(s, e + clear - s, lit, "")
                            for _o, s, e, lit in items if e + clear > s])

    # --- connections at Manulla ---------------------------------------------
    # For each main line train (at whichever time it runs) and each side that
    # must be served, exactly one Ballina trip is "the" connection, or it is
    # missed. The wait on that connection is costed, so tighter is better.
    misses = []
    dublin_misses = []
    wait_terms = []
    wait_cost = round(SCALE * sc.connection_wait_cost)
    if sc.keep_mainline_connections or sc.connect_every_mainline:
        for tid, opts in versions.items():
            seq0 = _places(net, opts[0][2])
            names = [p for p, _, _ in seq0]
            if "manulla" not in names or "foxford" in names:
                continue
            to_dublin = names[-1] == "ballyhaunis"
            dublin_side = "feeder" if to_dublin else "onward"
            today = sc.todays_connections.get(tid, set()) if sc.keep_todays_connections else set()
            sides = ("feeder", "onward") if sc.connect_every_mainline else \
                tuple(s for s in ("feeder", "onward") if s == dublin_side or s in today)
            for side in sides:
                picks = []
                # the Dublin side, and any connection people have today, may never get
                # a longer wait than the Dublin limit
                kept = side == dublin_side or side in today
                hi_side = min(hi, net.ops.get("dublin_max_connection", hi)) if kept else hi
                for _sh, z, g in opts:
                    seq = _places(net, g)
                    _p, fa, fd = seq[names.index("manulla")]
                    fa = fa if fa is not None else fd
                    fd = fd if fd is not None else fa
                    for i, a in enumerate(arcs):
                        w = _connection_wait(a, side, fa, fd, lo, hi_side)
                        if w is None:
                            continue
                        u = m.NewBoolVar("")
                        m.AddImplication(u, x[i])
                        if z is not None:
                            m.AddImplication(u, z)
                        picks.append(u)
                        wait_terms.append(-wait_cost * w * u)
                miss = m.NewBoolVar(f"miss_{side}_{tid}")
                m.Add(sum(picks) + miss == 1)
                misses.append(miss)
                # the side Irish Rail guarantees today (into trains to Dublin, out of
                # trains from Dublin) must never be given up for a new one
                if (sc.keep_mainline_connections and side == dublin_side) or side in today:
                    # the red line: a hard rule, not a cost. Every connection
                    # today's timetable makes, in both directions, is kept.
                    m.Add(miss == 0)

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

    # Changes onto main line trains score only while those trains keep their times;
    # when they may move, the required connections (above) carry the weight instead.
    fixed_seqs = [_places(net, f) for f in static if f.kind != "freight"]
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
    obj += wait_terms
    obj += [-1000 * SCALE * mv for mv in misses]
    obj += [-SCALE * mv for mv in moved_lits]  # a moved train is a real ask of Irish Rail
    obj += [-round(SCALE * 0.01) * abs(sh) * z for opts in versions.values() for sh, z, _ in opts
            if z is not None and sh]
    obj += [-100000 * SCALE * mv for mv in dublin_misses]
    m.Maximize(sum(obj))

    if hint:
        _add_hint(m, net, sc, arcs, x, wait, [t for t in hint if t.kind != "main"], t0, horizon)
        _hint_versions(m, versions, hint)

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
    fixed_out, moved = list(fixed), []
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        run_as = {}
        for tid, opts in versions.items():
            for sh, z, g in opts:
                if z is not None and solver.Value(z):
                    run_as[tid] = g
                    if sh:
                        f = next(t for t in fixed if t.id == tid)
                        moved.append({"train": tid, "from": f.first.station, "published": f.first.dep,
                                      "shift": sh})
        fixed_out = [run_as.get(f.id, f) if f.kind == "main" else f for f in fixed]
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
        wall_seconds=solver.WallTime(), missed_connections=missed, fixed=fixed_out, moved=moved,
    )
