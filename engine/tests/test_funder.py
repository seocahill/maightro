"""Funder figures: distances and the no-change case."""
import os

from maytro_engine import funder
from maytro_engine.evaluate import evaluate

CFG = funder.load(os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "funder.yaml"))


def test_ballina_manulla_is_33_km(setup):
    _sc, net, trains = setup("status_quo")
    branch = [t for t in trains if t.kind == "branch"]
    assert {round(funder.train_km(net, CFG, t), 1) for t in branch} == {33.2}


def test_no_change_costs_nothing_and_adds_no_journeys(setup):
    sc, net, trains = setup("status_quo")
    ev = evaluate(net, sc, trains)
    a = funder.appraise(net, CFG, ev, trains, ev, trains)
    assert a["extra_train_km_per_day"] == 0
    assert a["cost_eur_per_year"]["central"] == 0
    assert a["extra_journeys_per_year"]["central"] == 0
    assert a["new_commuting_markets"] == []
    # Foxford pupils can use the train to Ballina school today (arrive 09:07, home 15:05)
    pupils = next(m for m in a["markets"] if m["name"] == "Foxford to Ballina pupils")
    assert pupils["today"] == (True, True)


def test_no_change_brings_no_fares(setup):
    sc, net, trains = setup("status_quo")
    ev = evaluate(net, sc, trains)
    a = funder.appraise(net, CFG, ev, trains, ev, trains)
    assert a["fare_revenue_eur_per_year"]["central"] == 0
    assert a["net_cost_eur_per_year"]["central"] == 0
