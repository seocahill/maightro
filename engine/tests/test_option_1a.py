"""Regression test: the original Maytró Option 1a (2023).

The engine once missed 1a because of how it was set up (30-minute connection
window, 5-minute turnaround, a cap on trips, and main line trains held fixed).
These tests make sure it can't happen again:

* the independent checker accepts the 1a timetable from the original app, and
* the solver, left to itself and with a 3-minute turnaround instead of the
  app's 0 minutes, finds a timetable at least as good. (It does better: 10 of
  10 main line trains connect both ways, against 8 in the original.)
"""
import copy

from maytro_engine.evaluate import evaluate
from maytro_engine.gtfs import Train
from maytro_engine.scenario import hhmm_to_min, min_to_hhmm, resolve_trip_limits
from maytro_engine.solver import shifted, solve

# The Ballina railcar in the original app's Option 1a output, Thursday 23 Nov 2023.
OUT_OF_BALLINA = ["05:05", "07:05", "08:08", "09:35", "10:38", "13:00", "15:05", "17:03", "18:09", "20:33"]
# The app printed a Manulla 10:36 departure that leaves before the railcar gets
# to Manulla (11:05); it is re-timed here to 11:08, 3 minutes after arrival.
OUT_OF_MANULLA = ["05:38", "07:38", "08:35", "10:08", "11:08", "13:33", "15:38", "17:36", "18:42", "21:06"]
MOVED = {("ballyhaunis", "08:03"): 6, ("ballyhaunis", "10:02"): 35}


def _option_1a_2023(net, trains):
    out = []
    for t in trains:
        if t.kind == "branch":
            continue
        sh = MOVED.get((t.first.station, min_to_hhmm(t.first.dep)), 0) if t.kind == "main" else 0
        out.append(shifted(t, sh) if sh else t)
    legs = [("ballina", "manulla_bay", d) for d in OUT_OF_BALLINA] + \
           [("manulla_bay", "ballina", d) for d in OUT_OF_MANULLA]
    for n, (a, b, d) in enumerate(sorted(legs, key=lambda l: hhmm_to_min(l[2]))):
        out.append(Train(f"1a-{n:02d}", net.timed_path(a, b, hhmm_to_min(d)), "planned", "ballina_railcar"))
    return out


def test_checker_accepts_original_option_1a(setup):
    sc, net, trains = setup("option_1a")
    net.ops["turnaround"] = 0  # the app turned the railcar at Manulla 08:35 with no time at all
    ev = evaluate(net, sc, _option_1a_2023(net, trains))
    assert ev.conflicts == []
    # 1a's railcar leaves Manulla just before the moved 08:37 and 11:07 arrive from
    # Dublin, so those two lose their Ballina connection: 8 of 10 both ways.
    assert ev.both_way_connections == 8
    assert ev.dublin_connections_kept == 8
    assert [(min_to_hhmm(j.dep), j.arr - j.dep) for j in ev.best_journeys("ballina", "westport")] == \
        [("08:08", 53), ("10:38", 53), ("15:05", 53), ("17:03", 53), ("20:33", 53)]
    assert len(ev.best_journeys("westport", "ballina")) == 5


def test_solver_finds_option_1a_by_itself(setup):
    sc, net, trains = setup("option_1a")
    resolve_trip_limits(sc, trains)
    fixed = [t for t in trains if t.kind != "branch"]
    net0 = copy.copy(net)
    net0.ops = {**net.ops, "turnaround": 0}  # the original app's own rule
    reference = evaluate(net0, sc, _option_1a_2023(net0, trains))
    res = solve(net, sc, fixed, time_limit=60)
    ev = evaluate(net, sc, res.fixed + res.trains)
    assert ev.conflicts == []
    assert ev.dublin_connections_kept == 10
    assert ev.both_way_connections == len(ev.connections) == 10
    assert ev.both_way_connections >= reference.both_way_connections
    for o, d in (("ballina", "westport"), ("westport", "ballina")):
        q = ev.journey_quality(o, d)
        assert q["trains"] >= 5 and q["slowest"] <= 60, (o, d, q)
    for o, d in (("ballina", "westport"), ("westport", "ballina")):
        assert ev.journey_quality(o, d)["trains"] >= reference.journey_quality(o, d)["trains"]
    # like the original study it needs to move main line trains, at most two,
    # including the 10:02 from Ballyhaunis (the 10:00 hole in the Ballina service)
    assert 1 <= len(res.moved) <= 2
    assert ("ballyhaunis", "10:02") in {(m["from"], min_to_hhmm(m["published"])) for m in res.moved}
