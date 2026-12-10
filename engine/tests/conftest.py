import datetime as dt
import os

import pytest

from maytro_engine import gtfs
from maytro_engine.network import Network
from maytro_engine.scenario import apply_operations, build, load_scenarios

DATA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
FIXTURE = os.path.join(DATA, "gtfs", "irish_rail_2023-11-23")
DAY = dt.date(2023, 11, 23)


@pytest.fixture
def setup():
    def _make(name, loops=None):
        sc = build(name, load_scenarios(os.path.join(DATA, "scenarios.yaml"))[name], loops)
        net = Network.load(os.path.join(DATA, "railway.yaml"), sc.loops)
        apply_operations(net, sc)
        trains, warnings = gtfs.load_trains(FIXTURE, net, DAY)
        assert warnings == []
        return sc, net, trains
    return _make
