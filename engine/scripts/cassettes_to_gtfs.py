"""Rebuild the test GTFS fixture from the Ruby test cassettes.

The cassettes in test/fixtures/vcr_cassettes hold real Irish Rail journey
planner responses recorded on 26 Nov 2023 for Thursday 23 Nov 2023. This
script turns the Thursday journeys into a small GTFS feed so the Python
engine has a reproducible, offline copy of a real timetable to test against.

Usage: python scripts/cassettes_to_gtfs.py ../test/fixtures/vcr_cassettes data/gtfs/irish_rail_2023-11-23
"""
import base64
import csv
import glob
import json
import os
import re
import sys

import yaml

SERVICE_DATE = "20231123"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!binary", lambda loader, node: base64.b64decode(loader.construct_scalar(node)).decode())


def hhmm(s):
    # HAFAS times are HHMMSS, optionally with a leading day offset (DDHHMMSS)
    if s is None:
        return None
    day = int(s[:-6]) if len(s) > 6 else 0
    return f"{int(s[-6:-4]) + 24 * day:02d}:{s[-4:-2]}:{s[-2:]}"


def main(src, out):
    journeys, stops = {}, {}
    for path in sorted(glob.glob(os.path.join(src, "*.yml"))):
        with open(path) as fh:
            cassette = yaml.load(fh, Loader=_Loader)
        for interaction in cassette["http_interactions"]:
            try:
                body = json.loads(interaction["response"]["body"]["string"])
            except (ValueError, KeyError):
                continue
            for svc in body.get("svcResL", []):
                res = svc.get("res", {})
                locs = res.get("common", {}).get("locL", [])
                for con in res.get("outConL", []) + res.get("retConL", []):
                    for sec in con["secL"]:
                        if sec["type"] != "JNY" or sec["jny"]["date"] != SERVICE_DATE:
                            continue
                        jny = sec["jny"]
                        stop_list = []
                        for st in jny.get("stopL", []):
                            loc = locs[st["locX"]]
                            stops[loc["extId"]] = (loc["name"], loc["crd"]["y"] / 1e6, loc["crd"]["x"] / 1e6)
                            stop_list.append((loc["extId"], hhmm(st.get("aTimeS")), hhmm(st.get("dTimeS"))))
                        jid = jny["jid"]
                        if jid not in journeys or len(stop_list) > len(journeys[jid]["stops"]):
                            journeys[jid] = {"headsign": jny["dirTxt"], "stops": stop_list}

    os.makedirs(out, exist_ok=True)

    def write(name, header, rows):
        with open(os.path.join(out, name), "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)

    write("agency.txt", ["agency_id", "agency_name", "agency_url", "agency_timezone"],
          [["IE", "Iarnrod Eireann / Irish Rail", "https://www.irishrail.ie", "Europe/Dublin"]])
    write("routes.txt", ["route_id", "agency_id", "route_short_name", "route_long_name", "route_type"],
          [["mayo", "IE", "", "Mayo lines (reconstructed)", 2]])
    write("calendar.txt", ["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                           "sunday", "start_date", "end_date"],
          [["thu", 0, 0, 0, 1, 0, 0, 0, SERVICE_DATE, SERVICE_DATE]])
    write("stops.txt", ["stop_id", "stop_name", "stop_lat", "stop_lon"],
          [[k, n, f"{lat:.6f}", f"{lon:.6f}"] for k, (n, lat, lon) in sorted(stops.items())])
    trips, times = [], []
    ordered = sorted(journeys.items(), key=lambda kv: kv[1]["stops"][0][2] or "")
    for jid, j in ordered:
        trip_id = re.sub(r"[^0-9A-Za-z]+", "_", jid).strip("_")
        trips.append(["mayo", "thu", trip_id, j["headsign"]])
        for seq, (stop_id, arr, dep) in enumerate(j["stops"], start=1):
            times.append([trip_id, arr or dep, dep or arr, stop_id, seq])
    write("trips.txt", ["route_id", "service_id", "trip_id", "trip_headsign"], trips)
    write("stop_times.txt", ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"], times)
    with open(os.path.join(out, "README.md"), "w") as fh:
        fh.write(
            "# Irish Rail, Mayo lines, Thursday 23 November 2023\n\n"
            "Reconstructed by `scripts/cassettes_to_gtfs.py` from Irish Rail journey planner responses recorded\n"
            "on 26 Nov 2023 (the Ruby test cassettes). Only the Mayo part of each journey is included:\n"
            "Ballyhaunis to Westport on the main line and the Ballina branch.\n\n"
            "This is a real timetable, kept so tests run offline and give the same answer every time.\n"
            "For current analysis use the live GTFS feed (`python -m maytro_engine fetch`).\n"
        )
    print(f"{len(trips)} trips, {len(stops)} stops written to {out}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
