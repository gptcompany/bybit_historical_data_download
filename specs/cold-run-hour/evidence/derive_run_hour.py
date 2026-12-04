"""Derive the coolest UTC start of the daily bybit-cold run from the Dell power trace.

Inputs are measurements, not choices:
- window = p95 duration of the successful one-day runs (runs.jsonl, journal summaries);
- earliest start = latest observed Bybit publication of the previous UTC day (publications.txt),
  rounded up to the next slot, so "yesterday UTC" is always complete when the run starts;
- score of a start = mean, over the window, of the per-slot median of the hottest sensor
  (power.log, one sample per minute) since the thermal regime change.

Usage: python derive_run_hour.py POWER_LOG SINCE_ISO runs.jsonl publications.txt
Writes slots.csv (per-slot median and share of minutes >= 95 C) and prints result.json.
"""

import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SLOT_MINUTES = 10  # resolution of the schedule; OnCalendar takes whole minutes
HOT_C = 95  # thermal threshold used by the Dell verdict (share of minutes at 95 C or more)


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def p95_run_minutes(runs_path):
    durations = sorted(
        (parse_time(run["finished_at"]) - parse_time(run["started_at"])).total_seconds() / 60
        for run in map(json.loads, Path(runs_path).read_text().splitlines())
        if run.get("outcome") == "success" and len(run.get("days", [])) == 1
    )
    return durations[math.ceil(0.95 * len(durations)) - 1], len(durations)


def latest_publication_minutes(publications_path):
    """Minutes after 00:00Z of day D+1 at which the files of day D appeared (Last-Modified)."""
    lags = []
    for line in Path(publications_path).read_text().splitlines():
        day, modified = line.split()[:2]
        lag = parse_time(modified) - parse_time(day + "T00:00:00Z")
        lags.append(lag.total_seconds() / 60 - 24 * 60)
    return max(lags), len(lags)


def slot_temperatures(power_log, since):
    temps = defaultdict(list)
    for line in Path(power_log).read_text().splitlines():
        fields = line.split()
        values = dict(field.split("=", 1) for field in fields[1:] if "=" in field)
        try:
            stamp, temp = parse_time(fields[0]), int(values["maxtemp_mC"]) / 1000
        except (IndexError, KeyError, ValueError):
            continue
        if stamp >= since:
            temps[(stamp.hour * 60 + stamp.minute) // SLOT_MINUTES].append(temp)
    return temps


def main(power_log, since_text, runs_path, publications_path):
    since = parse_time(since_text)
    run_minutes, runs = p95_run_minutes(runs_path)
    publication, publications = latest_publication_minutes(publications_path)
    temps = slot_temperatures(power_log, since)
    slots = 24 * 60 // SLOT_MINUTES
    median = {slot: statistics.median(temps[slot]) for slot in range(slots)}
    hot = {slot: sum(t >= HOT_C for t in temps[slot]) / len(temps[slot]) for slot in range(slots)}
    width = math.ceil(run_minutes / SLOT_MINUTES)
    first_feasible = math.ceil(publication / SLOT_MINUTES)

    def score(start):
        window = [(start + offset) % slots for offset in range(width)]
        return statistics.mean(median[s] for s in window), statistics.mean(hot[s] for s in window)

    feasible = sorted((*score(s), s) for s in range(first_feasible, slots))
    best = feasible[0]
    with open(Path(__file__).with_name("slots.csv"), "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["slot_utc", "samples", "median_maxtemp_c", "share_ge_95c"])
        for slot in range(slots):
            minute = slot * SLOT_MINUTES
            label = f"{minute // 60:02d}:{minute % 60:02d}"
            writer.writerow([label, len(temps[slot]), median[slot], round(hot[slot], 4)])
    start = best[2] * SLOT_MINUTES
    print(json.dumps({
        "start_utc": f"{start // 60:02d}:{start % 60:02d}",
        "window_minutes": width * SLOT_MINUTES,
        "run_p95_minutes": round(run_minutes, 1), "runs": runs,
        "latest_publication_minutes_after_midnight": round(publication, 1), "publications": publications,
        "since": since.isoformat(), "samples": sum(len(v) for v in temps.values()),
        "window_median_maxtemp_c": round(best[0], 1), "window_share_ge_95c": round(best[1], 4),
        "rank_of_0315": 1 + [s for *_, s in sorted((*score(s), s) for s in range(slots))].index(195 // SLOT_MINUTES),
        "score_0315": [round(x, 4) for x in score(195 // SLOT_MINUTES)],
    }, indent=2))


if __name__ == "__main__":
    main(*sys.argv[1:])
