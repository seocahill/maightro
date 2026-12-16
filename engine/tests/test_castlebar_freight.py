"""The Castlebar turnback, the reversal at Manulla, and freight paths."""
import os

from maytro_engine.solver import build_arcs

FREIGHT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "freight", "thursday_2026.yaml")


def test_railcar_can_run_out_to_castlebar_and_back(setup):
    sc, net, trains = setup("through_castlebar")
    fixed = [t for t in trains if t.kind != "branch"]
    arcs = build_arcs(net, sc, fixed, horizon=24 * 60, step=30)
    back = [a for a in arcs if a.origin == a.dest == "ballina"]
    assert back, "no Ballina - Castlebar - Ballina trips"
    a = back[0]
    stops = [s.station for s in a.stops]
    assert stops.count("castlebar") == 1 and stops.count("manulla") == 2
    cb = next(s for s in a.stops if s.station == "castlebar")
    assert cb.dep - cb.arr == net.ops["turnaround"]
    # the whole trip beyond Manulla holds the single Manulla - Westport block
    assert any(b == "claremorris|manulla_bay|westport" for b, _s, _e in a.occ)


def test_freight_file_loads(setup):
    sc, net, trains = setup("status_quo")
    net.add_freight(FREIGHT)
    assert len(net.freight_paths) == 2
