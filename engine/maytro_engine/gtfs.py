"""Read the Irish Rail timetable from a GTFS feed (a zip file or a folder)."""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import urllib.request
import zipfile
from dataclasses import dataclass

from .network import Network, Stop

# Published by the National Transport Authority; also listed on data.gov.ie
# ("Schedule data for Irish Rail (GTFS)").
IRISH_RAIL_GTFS_URL = "https://www.transportforireland.ie/transitData/Data/GTFS_Irish_Rail.zip"


@dataclass
class Train:
    id: str
    stops: list[Stop]
    kind: str  # "main" (fixed), "branch" (published Ballina shuttle), "freight", "planned"
    vehicle: str | None = None

    @property
    def first(self):
        return self.stops[0]

    @property
    def last(self):
        return self.stops[-1]


def fetch(dest: str, url: str = IRISH_RAIL_GTFS_URL) -> str:
    """Download the current feed and save it with today's date in the name."""
    os.makedirs(dest, exist_ok=True)
    path = os.path.join(dest, f"irish_rail_{dt.date.today():%Y-%m-%d}.zip")
    req = urllib.request.Request(url, headers={"User-Agent": "maytro-engine"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(path, "wb") as fh:
        fh.write(resp.read())
    return path


class _Feed:
    def __init__(self, source: str):
        self.source = source
        self._zip = zipfile.ZipFile(source) if source.endswith(".zip") else None

    def rows(self, name: str):
        if self._zip:
            if name not in self._zip.namelist():
                return []
            data = io.TextIOWrapper(self._zip.open(name), encoding="utf-8-sig")
        else:
            path = os.path.join(self.source, name)
            if not os.path.exists(path):
                return []
            data = open(path, encoding="utf-8-sig")
        with data:
            return list(csv.DictReader(data))


def _minutes(t: str) -> int | None:
    if not t:
        return None
    h, m, *_ = t.strip().split(":")
    return int(h) * 60 + int(m)


def active_services(feed: _Feed, day: dt.date) -> set[str]:
    stamp = day.strftime("%Y%m%d")
    weekday = day.strftime("%A").lower()
    active = {
        r["service_id"] for r in feed.rows("calendar.txt")
        if r["start_date"] <= stamp <= r["end_date"] and r.get(weekday) == "1"
    }
    for r in feed.rows("calendar_dates.txt"):
        if r["date"] == stamp:
            (active.add if r["exception_type"] == "1" else active.discard)(r["service_id"])
    return active


def service_dates(source: str) -> list[dt.date]:
    """Dates the feed has any service on (from calendar.txt), for picking a default day."""
    feed = _Feed(source)
    out = set()
    for r in feed.rows("calendar.txt"):
        d = dt.datetime.strptime(r["start_date"], "%Y%m%d").date()
        end = dt.datetime.strptime(r["end_date"], "%Y%m%d").date()
        while d <= end and len(out) < 400:
            out.add(d)
            d += dt.timedelta(days=1)
    return sorted(out)


def load_trains(source: str, net: Network, day: dt.date) -> tuple[list[Train], list[str]]:
    """Trains running on `day` that call at two or more modelled stations.

    Returns (trains, warnings). Times are minutes after midnight; only the
    modelled part of each journey is kept.
    """
    feed = _Feed(source)
    warnings: list[str] = []
    by_name = net.station_by_gtfs_name()
    stop_station = {}
    for r in feed.rows("stops.txt"):
        sid = by_name.get(r["stop_name"].strip().lower())
        if sid:
            stop_station[r["stop_id"]] = sid
    found = set(stop_station.values())
    missing = [s for s, st in net.stations.items() if st.gtfs_names and s not in found]
    if missing:
        warnings.append(f"stations not found in the feed by name: {', '.join(missing)}")

    services = active_services(feed, day)
    if not services:
        warnings.append(f"no services in the feed run on {day}")
    trips = {r["trip_id"] for r in feed.rows("trips.txt") if r["service_id"] in services}

    raw: dict[str, list[tuple[int, Stop]]] = {}
    for r in feed.rows("stop_times.txt"):
        if r["trip_id"] not in trips or r["stop_id"] not in stop_station:
            continue
        raw.setdefault(r["trip_id"], []).append(
            (int(r["stop_sequence"]), Stop(stop_station[r["stop_id"]], _minutes(r["arrival_time"]),
                                           _minutes(r["departure_time"])))
        )

    trains = []
    branch_only = {"ballina", "foxford", "manulla"}
    for trip_id, rows in raw.items():
        stops = [s for _, s in sorted(rows, key=lambda x: x[0])]
        if len(stops) < 2:
            continue
        stops[0].arr = None
        stops[-1].dep = None
        # A Ballina shuttle starting or ending at Manulla uses the branch side
        # of the junction, not the main line.
        if stops[0].station == "manulla" and stops[1].station == "foxford":
            stops[0].station = "manulla_bay"
        if stops[-1].station == "manulla" and stops[-2].station == "foxford":
            stops[-1].station = "manulla_bay"
        kind = "branch" if {s.station for s in stops} <= branch_only | {"manulla_bay"} else "main"
        trains.append(Train(id=trip_id, stops=stops, kind=kind))
    trains.sort(key=lambda t: t.first.dep)

    for fp in net.freight_paths:
        stops = [Stop(s, _minutes(a) if a else None, _minutes(d) if d else None) for s, a, d in fp["stops"]]
        trains.append(Train(id=fp["id"], stops=stops, kind="freight"))
    return trains, warnings
