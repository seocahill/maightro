"""The 2023 timetable loads, and the railway model agrees with it."""
from maytro_engine.evaluate import evaluate


def test_fixture_has_the_full_thursday_service(setup):
    _sc, _net, trains = setup("status_quo")
    kinds = [t.kind for t in trains]
    assert kinds.count("main") == 10      # 5 each way, Westport - Ballyhaunis
    assert kinds.count("branch") == 16    # 8 round trips, Ballina - Manulla


def test_running_times_match_the_published_timetable(setup):
    """Section times in railway.yaml are never faster than the 2023 timetable, and at most 1 min slower."""
    _sc, net, trains = setup("status_quo")
    fastest = {}
    for t in trains:
        for a, b in zip(t.stops, t.stops[1:]):
            path = net.path(a.station, b.station)
            if len(path) != 2 and not (len(path) == 3 and "manulla_bay" in path):
                continue
            mins = b.arr - a.dep
            key = (a.station, b.station)
            fastest[key] = min(fastest.get(key, mins), mins)
    for (a, b), mins in fastest.items():
        path = net.path(a, b)
        model = sum(net.run[(x, y)] for x, y in zip(path, path[1:]))
        model += sum(net.stations[s].dwell for s in path[1:-1])
        assert mins <= model <= mins + 1, f"{a}->{b}: model {model} min, fastest in timetable {mins} min"


def test_published_timetable_obeys_the_rules(setup):
    """If the model of tracks and loops is right, today's real timetable must pass it."""
    sc, net, trains = setup("status_quo")
    for t in trains:
        if t.kind == "branch":
            t.vehicle = "published_railcar"
    ev = evaluate(net, sc, trains)
    assert ev.conflicts == []
    assert ev.dublin_connections_kept == 10


def test_status_quo_matches_what_passengers_see(setup):
    """Ballina to Castlebar: only three usable trains, all after 3pm (as maytro.info says)."""
    sc, net, trains = setup("status_quo")
    for t in trains:
        if t.kind == "branch":
            t.vehicle = "published_railcar"
    ev = evaluate(net, sc, trains)
    assert sorted(ev.hours[("ballina", "castlebar")]) == [15, 17, 20]
