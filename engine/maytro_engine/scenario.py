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
    max_trips: int | None = None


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
    )
