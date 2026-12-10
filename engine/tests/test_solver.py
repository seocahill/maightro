"""Re-planned scenarios must obey every rule and never do worse than today."""
from maytro_engine.evaluate import evaluate
from maytro_engine.scenario import resolve_trip_limits
from maytro_engine.solver import solve


def _run(setup, name, loops=None, **kw):
    sc, net, trains = setup(name, loops)
    resolve_trip_limits(sc, trains)
    fixed = [t for t in trains if t.kind != "branch"]
    res = solve(net, sc, fixed, workers=8, **kw)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    return res, evaluate(net, sc, fixed + res.trains)


def _status_quo_score(setup):
    sc, net, trains = setup("status_quo")
    for t in trains:
        if t.kind == "branch":
            t.vehicle = "published_railcar"
    return evaluate(net, sc, trains).score


def test_connections_scenario(setup):
    res, ev = _run(setup, "connections", time_limit=60)
    assert res.status == "OPTIMAL"
    assert ev.conflicts == []
    assert ev.dublin_connections_kept == 10
    assert ev.score > _status_quo_score(setup)


def test_through_running_beats_shuttle(setup):
    _, shuttle = _run(setup, "connections", time_limit=60)
    _, through = _run(setup, "through", time_limit=60, step=3)
    assert through.conflicts == []
    assert through.dublin_connections_kept == 10
    assert through.score > shuttle.score
    # Through running exists: some trips go beyond Manulla
    assert len(through.hours[("ballina", "castlebar")]) > len(shuttle.hours[("ballina", "castlebar")])


def test_two_railcars_share_track_safely(setup):
    res, ev = _run(setup, "claremorris", time_limit=40, step=3)
    assert ev.conflicts == []
    assert {v["vehicle"] for v in ev.vehicles} == {"ballina_railcar", "claremorris_railcar"}


def test_loop_lets_railcar_turn_at_castlebar(setup):
    res, ev = _run(setup, "through", loops=["castlebar"], time_limit=40, step=3)
    assert ev.conflicts == []


def test_do_minimum_same_railcar_same_trips(setup):
    """The 2023 submission: re-time today's 16 Ballina trips to meet every main line train.

    On the Nov 2023 timetable, keeping every Dublin connection Irish Rail guarantees,
    8 of 10 main line trains get a Ballina connection both ways without moving any
    main line train (today: 6). The 07:35 up and 08:31 down can't both be met.
    """
    res, ev = _run(setup, "do_minimum", time_limit=60)
    assert res.status == "OPTIMAL"
    assert ev.conflicts == []
    assert len(res.trains) <= 16
    assert ev.both_way_connections == 8
    assert ev.dublin_connections_kept == 10
    assert ev.score > _status_quo_score(setup)
