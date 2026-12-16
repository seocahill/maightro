"""No option may take away a connection at Manulla that today's timetable makes, in either direction."""
import argparse
import os

from maytro_engine.cli import DATA, run_one
from maytro_engine.scenario import load_scenarios


def test_through_running_keeps_todays_connections():
    allsc = load_scenarios(os.path.join(DATA, "scenarios.yaml"))
    args = argparse.Namespace(gtfs=os.path.join(DATA, "gtfs", "irish_rail_2023-11-23"), date="2023-11-23",
                              time_limit=30, workers=4, step=3, warm_start=False, out=None,
                              railway=os.path.join(DATA, "railway.yaml"), freight=None)
    sc, _net, ev, _trains, _meta, info = run_one("through_castlebar", allsc["through_castlebar"], args, ["manulla"])
    assert info["status"] in ("OPTIMAL", "FEASIBLE")
    assert sc.todays_connections, "today's connections were read from the published timetable"
    now = {c["train"]: c for c in ev.connections}
    for train, sides in sc.todays_connections.items():
        for side in sides:
            assert now[train][side], f"{train} lost its {side} connection"
