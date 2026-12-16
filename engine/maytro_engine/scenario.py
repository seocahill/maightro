"""Scenario settings: which vehicles may run, where they turn, which loops are on."""
from __future__ import annotations

from dataclasses import dataclass, field

import yaml


def hhmm_to_min(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def min_to_hhmm(m: int | None) -> str:
    if m is None:
        return ""
    return f"{m // 60:02d}:{m % 60:02d}"


@dataclass
class Vehicle:
    id: str
    home: str
    turn_at: list[str]
    max_trips: int | str | None = None  # a number, or "published" for today's count
    # Stations part-way along where the vehicle may reverse in the platform and
    # head back, without a loop: the old Ruby "Castlebar adjustment". The
    # vehicle holds the whole single-track block while it reverses there.
    reverse_at: list[str] = field(default_factory=list)


@dataclass
class Scenario:
    name: str
    description: str
    vehicles: list[Vehicle]
    loops: list[str]
    first_departure: int
    last_departure: int
    score_hours: tuple[int, int]
    keep_mainline_connections: bool
    keep_published_branch: bool = False
    connect_every_mainline: bool = False
    pair_weights: dict[str, float] = field(default_factory=dict)
    cost_per_train_minute: float = 0.001
    # Overrides for railway.yaml operations, e.g. {turnaround: 3, max_connection: 10}
    operations: dict = field(default_factory=dict)
    # Let the solver move main line trains within the Mayo section: largest move
    # in minutes either way (0 = main line keeps its published times), and how
    # many trains may move. Whether a move works east of Ballyhaunis is for Irish Rail.
    mainline_shift: int = 0
    max_moved: int = 0
    # Points lost per minute a passenger waits at Manulla on a connection the
    # scenario must provide (one point = one town pair served in one hour).
    connection_wait_cost: float = 0.02
    # Keep every connection at Manulla that today's timetable makes, in both
    # directions, with a wait no longer than the Dublin limit. No option may
    # take away a connection people have now.
    keep_todays_connections: bool = True
    # Filled in from today's timetable when the scenario runs: main line train
    # id -> the sides ("feeder", "onward") that today's Ballina railcar serves.
    todays_connections: dict = field(default_factory=dict)

    def weight(self, o: str, d: str) -> float:
        return float(self.pair_weights.get(f"{o}-{d}", 1.0))


def load_scenarios(path: str) -> dict[str, dict]:
    with open(path) as fh:
        cfg = yaml.safe_load(fh)
    defaults = cfg.get("defaults", {})
    return {name: {**defaults, **body} for name, body in cfg["scenarios"].items()}


def build(name: str, raw: dict, extra_loops: list[str] | None = None) -> Scenario:
    loops = sorted(set(raw.get("loops", [])) | set(extra_loops or []))
    return Scenario(
        name=name + ("+" + "+".join(f"{l}_loop" for l in sorted(extra_loops)) if extra_loops else ""),
        description=" ".join(str(raw.get("description", "")).split()),
        vehicles=[Vehicle(**v) for v in raw.get("vehicles", [])],
        loops=loops,
        first_departure=hhmm_to_min(raw["first_departure"]),
        last_departure=hhmm_to_min(raw["last_departure"]),
        score_hours=tuple(raw["score_hours"]),
        keep_mainline_connections=bool(raw.get("keep_mainline_connections", True)),
        keep_published_branch=bool(raw.get("keep_published_branch", False)),
        connect_every_mainline=bool(raw.get("connect_every_mainline", False)),
        pair_weights=raw.get("pair_weights") or {},
        cost_per_train_minute=float(raw.get("cost_per_train_minute", 0.001)),
        operations=dict(raw.get("operations") or {}),
        mainline_shift=int((raw.get("mainline_shift") or {}).get("max_minutes", 0)),
        max_moved=int((raw.get("mainline_shift") or {}).get("max_trains", 0)),
        connection_wait_cost=float(raw.get("connection_wait_cost", 0.02)),
        keep_todays_connections=bool(raw.get("keep_todays_connections", True)),
    )


def apply_operations(net, sc: Scenario) -> None:
    """Scenario overrides win over railway.yaml (turnaround, connection window, ...)."""
    unknown = set(sc.operations) - set(net.ops)
    if unknown:
        raise ValueError(f"{sc.name}: unknown operations {sorted(unknown)}; known: {sorted(net.ops)}")
    net.ops.update(sc.operations)


def resolve_trip_limits(sc: Scenario, trains) -> None:
    """Turn max_trips: published into today's number of Ballina railcar trips."""
    published = sum(1 for t in trains if t.kind == "branch")
    for v in sc.vehicles:
        if v.max_trips == "published":
            v.max_trips = published
