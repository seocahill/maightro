from maytro_engine.network import Network
import os

DATA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "railway.yaml")


def test_blocks_today():
    net = Network.load(DATA)
    assert set(net.blocks.values()) == {"ballina|manulla_bay", "claremorris|manulla_bay|westport",
                                        "ballyhaunis|claremorris"}


def test_loops_split_blocks():
    net = Network.load(DATA, ["foxford", "castlebar"])
    assert set(net.blocks.values()) == {"ballina|foxford", "foxford|manulla_bay", "castlebar|claremorris|manulla_bay",
                                        "castlebar|westport", "ballyhaunis|claremorris"}


def test_timed_path_ballina_to_westport():
    net = Network.load(DATA)
    stops = net.timed_path("ballina", "westport", 300)
    assert [s.station for s in stops] == ["ballina", "foxford", "manulla_bay", "manulla", "castlebar", "westport"]
    assert stops[-1].arr - 300 == 55  # 11 + 16 + 1 dwell + 3 reversal at Manulla + 6 + 1 dwell + 17


def test_ballina_to_claremorris_runs_straight_through_manulla():
    net = Network.load(DATA)
    stops = net.timed_path("ballina", "claremorris", 0)
    assert stops[-1].arr == 41  # 11 + 16 + 1 dwell + 13, no reversal
