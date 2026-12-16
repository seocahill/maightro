"""The railway: stations, single track sections, loops, and the blocks they form."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

import yaml


@dataclass
class Station:
    id: str
    name: str
    tracks: int = 1
    terminus: bool = False
    dwell: int = 0
    town: bool = False
    interchange: str | None = None
    gtfs_names: list[str] = field(default_factory=list)

    @property
    def boundary(self) -> bool:
        """A block ends here: trains can cross, wait or turn back."""
        return self.terminus or self.tracks >= 2

    @property
    def place(self) -> str:
        """Where a passenger is: the branch side and main line at Manulla are one place."""
        return self.interchange or self.id


@dataclass
class Stop:
    station: str
    arr: int | None  # minutes after midnight
    dep: int | None


class Network:
    def __init__(self, config: dict, loops: list[str] | None = None):
        cfg = copy.deepcopy(config)
        self.loops_on = sorted(loops or [])
        for loop in self.loops_on:
            if loop not in cfg.get("loops", {}):
                raise ValueError(f"unknown loop {loop!r}; known: {sorted(cfg.get('loops', {}))}")
            cfg["stations"][loop]["tracks"] = max(2, cfg["stations"][loop].get("tracks", 1))
        self.stations = {
            sid: Station(id=sid, **{k: v for k, v in s.items() if k in Station.__dataclass_fields__})
            for sid, s in cfg["stations"].items()
        }
        self.ops = cfg["operations"]
        self.freight_paths = cfg.get("freight_paths") or []
        self.run = {}
        self.adj: dict[str, list[str]] = {s: [] for s in self.stations}
        for e in cfg["edges"]:
            a, b = e["a"], e["b"]
            self.run[(a, b)] = e["a_to_b"]
            self.run[(b, a)] = e["b_to_a"]
            self.adj[a].append(b)
            self.adj[b].append(a)
        # Moves that need the driver to change ends part-way, e.g. Ballina to
        # Westport reversing at Manulla: (from, via, to) -> extra minutes at via.
        self.reversals = {}
        for r in cfg.get("reversals") or []:
            a, via, b, mins = r["from"], r["via"], r["to"], r["minutes"]
            self.reversals[(a, via, b)] = mins
            self.reversals[(b, via, a)] = mins
        self.blocks = self._build_blocks()

    def add_freight(self, path: str) -> None:
        """Keep the freight paths listed in another file as well."""
        with open(path) as fh:
            self.freight_paths = self.freight_paths + (yaml.safe_load(fh).get("freight_paths") or [])

    @classmethod
    def load(cls, path: str, loops: list[str] | None = None) -> "Network":
        with open(path) as fh:
            return cls(yaml.safe_load(fh), loops)

    # --- geometry -----------------------------------------------------------

    def path(self, a: str, b: str) -> list[str]:
        """Stations from a to b inclusive. The network is a tree, so the path is unique."""
        prev = {a: None}
        queue = [a]
        while queue:
            node = queue.pop(0)
            if node == b:
                break
            for nxt in self.adj[node]:
                if nxt not in prev:
                    prev[nxt] = node
                    queue.append(nxt)
        if b not in prev:
            raise ValueError(f"no route from {a} to {b}")
        out = [b]
        while out[-1] != a:
            out.append(prev[out[-1]])
        return out[::-1]

    def _build_blocks(self) -> dict[frozenset, str]:
        """Group sections into blocks: runs of single track between boundary stations.

        Only one train may be in a block at a time. Returns {section: block_id}.
        """
        section_block = {}
        seen = set()
        for a in self.stations:
            for b in self.adj[a]:
                sec = frozenset((a, b))
                if sec in seen:
                    continue
                # flood fill across non-boundary stations
                members, stack = set(), [sec]
                while stack:
                    s = stack.pop()
                    if s in members:
                        continue
                    members.add(s)
                    for node in s:
                        if not self.stations[node].boundary:
                            for nb in self.adj[node]:
                                stack.append(frozenset((node, nb)))
                ends = sorted({n for s in members for n in s if self.stations[n].boundary})
                block_id = "|".join(ends) if ends else "|".join(sorted({n for s in members for n in s}))
                for s in members:
                    section_block[s] = block_id
                    seen.add(s)
        return section_block

    def block_of(self, a: str, b: str) -> str:
        return self.section_block[frozenset((a, b))]

    @property
    def section_block(self):
        return self.blocks

    # --- timing ---------------------------------------------------------------

    def timed_path(self, a: str, b: str, dep: int) -> list[Stop]:
        """Stop times for a train leaving a at dep and running to b, calling everywhere."""
        nodes = self.path(a, b)
        stops = [Stop(a, None, dep)]
        t = dep
        for k, (prev, node) in enumerate(zip(nodes, nodes[1:])):
            t += self.run[(prev, node)]
            if node == b:
                stops.append(Stop(node, t, None))
            else:
                dwell = self.stations[node].dwell + self.reversals.get((prev, node, nodes[k + 2]), 0)
                stops.append(Stop(node, t, t + dwell))
                t += dwell
        return stops

    def occupation(self, stops: list[Stop]) -> list[tuple[str, int, int]]:
        """Blocks a train holds, as (block, enter, leave), given its stop times.

        Stations a train passes without a listed time get times interpolated by running time.
        """
        timeline = self._expand(stops)
        out: list[tuple[str, int, int]] = []
        for (n1, _a1, d1), (n2, a2, _d2) in zip(timeline, timeline[1:]):
            blk = self.block_of(n1, n2)
            if out and out[-1][0] == blk:
                out[-1] = (blk, out[-1][1], a2)
            else:
                out.append((blk, d1, a2))
        return out

    def _expand(self, stops: list[Stop]) -> list[tuple[str, int, int]]:
        """Fill in stations between listed stops so every section is covered."""
        full: list[tuple[str, int, int]] = []
        for i, s in enumerate(stops):
            arr = s.arr if s.arr is not None else s.dep
            dep = s.dep if s.dep is not None else s.arr
            if i == 0:
                full.append((s.station, arr, dep))
                continue
            prev = stops[i - 1]
            nodes = self.path(prev.station, s.station)
            if len(nodes) > 2:
                pdep = full[-1][2]
                total = sum(self.run[(x, y)] for x, y in zip(nodes, nodes[1:])) or 1
                acc = 0
                for x, y in zip(nodes[:-2], nodes[1:-1]):
                    acc += self.run[(x, y)]
                    t = pdep + round((arr - pdep) * acc / total)
                    full.append((y, t, t))
            full.append((s.station, arr, dep))
        return full

    def station_by_gtfs_name(self) -> dict[str, str]:
        out = {}
        for sid, st in self.stations.items():
            for n in st.gtfs_names:
                out[n.lower()] = sid
        return out

    @property
    def towns(self) -> list[str]:
        return [s for s, st in self.stations.items() if st.town]
