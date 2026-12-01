from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
import re
import unicodedata

from .models import Screening


def date_window(today: date, days: int) -> list[date]:
    return [today + timedelta(days=i) for i in range(days)]


def merge(events: list[Screening]) -> list[Screening]:
    by_uid: dict[str, Screening] = {}
    for event in events:
        current = by_uid.get(event.uid)
        if current is None or len(event.description) > len(current.description):
            by_uid[event.uid] = event
    unique = list(by_uid.values())
    by_screening: dict[tuple, list[Screening]] = {}
    for event in unique:
        title = re.sub(r"\s*\((?:version française|v\.f\.)\)\s*$|\s+v\.f\.$", "", event.title, flags=re.I)
        key = (event.start, _plain(title), _venue(event.venue))
        by_screening.setdefault(key, []).append(event)

    output: list[Screening] = []
    for matches in by_screening.values():
        direct = [event for event in matches if event.source != "cinemaclock-montreal"]
        output.extend(direct or matches)
    return output


def _plain(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _venue(value: str) -> str:
    words = _plain(value).split()
    generic = {"cinema", "cinemas", "cineplex", "odeon", "theatre", "theater", "vip", "et", "and"}
    return " ".join(word for word in words if word not in generic)


def load_state(path: Path) -> dict[str, Screening]:
    if not path.exists():
        return {}
    return {item["uid"]: Screening.from_dict(item["event"]) for item in json.loads(path.read_text())["events"]}


def reconcile(current: list[Screening], previous: dict[str, Screening], successful_sources: set[str], today: date, coverage_ends: dict[str, date] | None = None, *, venue_coverage=None, source_days=None) -> list[Screening]:
    coverage_ends = coverage_ends or {}
    venue_coverage = venue_coverage or {}
    source_days = source_days or {}
    output = {event.uid: event for event in current}
    for uid, old in previous.items():
        if uid in output or old.start.date() < today:
            continue
        covered = old.source not in coverage_ends or old.start.date() <= coverage_ends[old.source]
        if old.source in venue_coverage:
            covered = old.start.date() in venue_coverage[old.source].get(old.venue, set())
        if old.source in source_days:
            covered = old.start.date() in source_days[old.source]
        legacy_cinematheque = old.source == "cinematheque-quebecoise" and old.source_id.startswith("cinematheque|")
        if old.source in successful_sources and (covered or legacy_cinematheque):
            # Missing from a successfully refreshed source means removed/cancelled.
            output[uid] = old if old.status == "CANCELLED" else replace(
                old, status="CANCELLED", description=old.description + "\nRemoved from the source schedule."
            )
        else:
            # Source outage: retain last known data, never create false cancellations.
            output[uid] = old
    return list(output.values())


def save_state(path: Path, events: list[Screening]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": 1, "events": [{"uid": e.uid, "fingerprint": e.fingerprint, "event": e.to_dict()} for e in events]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

