"""Apply the reviewed event corrections in reports/event_corrections.json.

    python -m ingest.apply_event_corrections            # dry run: print the plan, write nothing
    python -m ingest.apply_event_corrections --apply    # back up, then write

The corrections come from the review of the phrasing v3 full pass
(reports/phrasing_v3_data_issues.md) plus a namesake check of stored ages. Each
entry is one decision about one event row:

- delete: the row cannot be made correct (a posthumous event, a name that only
  appears inside a building's or ship's name, an incidental mention). Its
  event_tags rows go with it (on delete cascade).
- relink: the event is really about another, named person whose birth date
  Wikidata gives to the day. The row gets that person's name, persons row
  (found, or created with its Wikipedia URL), age in days at the event, and a
  phrase written about them.
- fix_text: the stored text has a factual or scraping error; the row gets the
  corrected text and a phrase written from it.
- fix_age: right person, but the age was computed from a namesake's birth date
  (the novelist Winston Churchill, b. 1871, for the Prime Minister, b. 1874).
  A fix_text entry can carry a birth date too, when a row needs both.

Before the first write, every row the file touches is saved, with its tags,
to reports/event_corrections_backup.json; a later run adds only rows not yet
saved there, so the backup keeps the pre-correction state.

Safe to rerun: a deleted row is gone, and every other action sets fixed
values, so a second run changes nothing. A relink or fix_age whose row no
longer carries the expected name is skipped and reported, not overwritten.
A relink whose target person already has an event with the same date and
text becomes a delete, so it never creates a duplicate.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.db import get_client
from ingest.enrichment import calculate_age, check_phrase_format

REPO_ROOT = Path(__file__).resolve().parents[2]
CORRECTIONS_PATH = REPO_ROOT / "reports" / "event_corrections.json"
BACKUP_PATH = REPO_ROOT / "reports" / "event_corrections_backup.json"
ACTIONS = ("delete", "relink", "fix_text", "fix_age")
#: Same bound as enrichment.resolve_subject: no age above 120 years is plausible.
MAX_AGE_DAYS = 120 * 365


def load_corrections(path: Path = CORRECTIONS_PATH) -> List[Dict]:
    """The corrections list, validated: one entry per id, known actions, sane ages and phrases."""
    corrections = json.loads(path.read_text(encoding="utf-8"))["corrections"]
    seen = set()
    for entry in corrections:
        event_id = entry["id"]
        if event_id in seen:
            raise ValueError(f"event {event_id} has more than one correction")
        seen.add(event_id)
        if entry["action"] not in ACTIONS:
            raise ValueError(f"event {event_id}: unknown action {entry['action']!r}")
        if entry["action"] in ("relink", "fix_text"):
            name = entry.get("name") or entry["expect_name"]
            problem = check_phrase_format(entry["event_phrase"], name)
            if problem:
                raise ValueError(f"event {event_id}: phrase fails the format check: {problem}")
    return corrections


def parse_birth(birth: str) -> Tuple[int, int, int]:
    year, month, day = (int(part) for part in birth.split("-"))
    return year, month, day


def age_at_event(entry: Dict, event: Dict) -> int:
    """Age in days at the event, refusing anything outside a human lifetime or after death."""
    age = calculate_age(*parse_birth(entry["birth"]), event["year"], event["month"], event["day"])
    if age is None or not 0 <= age <= MAX_AGE_DAYS:
        raise ValueError(f"event {event['id']}: age {age} days from birth {entry['birth']} is not plausible")
    death_year = entry.get("death_year")
    if death_year is not None and event["year"] > death_year:
        raise ValueError(f"event {event['id']}: dated after the person's death in {death_year}")
    return age


def fetch_rows(client, ids: List[int]) -> Dict[int, Dict]:
    rows: Dict[int, Dict] = {}
    for start in range(0, len(ids), 200):
        chunk = ids[start : start + 200]
        for row in client.table("events").select("*").in_("id", chunk).execute().data:
            rows[row["id"]] = row
    return rows


def fetch_tags(client, ids: List[int]) -> Dict[int, List[int]]:
    tags: Dict[int, List[int]] = {}
    for start in range(0, len(ids), 200):
        chunk = ids[start : start + 200]
        for row in client.table("event_tags").select("event_id,tag_id").in_("event_id", chunk).execute().data:
            tags.setdefault(row["event_id"], []).append(row["tag_id"])
    return tags


def write_backup(rows: Dict[int, Dict], tags: Dict[int, List[int]], path: Path = BACKUP_PATH) -> int:
    """Add rows not yet in the backup file. Returns how many were added."""
    backup = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"events": {}}
    added = 0
    for event_id, row in rows.items():
        key = str(event_id)
        if key in backup["events"]:
            continue
        backup["events"][key] = {"row": row, "tag_ids": sorted(tags.get(event_id, []))}
        added += 1
    if added:
        path.write_text(json.dumps(backup, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return added


def find_duplicate(client, event: Dict, name: str) -> Optional[int]:
    """Id of another event already stored for `name` with the same date and text, if any."""
    rows = (
        client.table("events")
        .select("id,text")
        .eq("name", name)
        .eq("year", event["year"])
        .eq("month", event["month"])
        .eq("day", event["day"])
        .neq("id", event["id"])
        .execute()
        .data
    )
    return next((row["id"] for row in rows if row["text"].strip() == event["text"].strip()), None)


class NamesakeConflict(Exception):
    """The persons row of that name is a different person (another Wikipedia article)."""


def person_id_for(client, name: str, wikipedia_url: Optional[str], apply: bool, notes: List[str]) -> Optional[int]:
    """The persons row for `name`, created if missing.

    Raises NamesakeConflict when the stored row links a different article: linking
    the event to it would attach it to a namesake, so the caller skips the row.
    """
    found = client.table("persons").select("id,wikipedia_url").eq("name", name).execute().data
    if found:
        person = found[0]
        if wikipedia_url and person["wikipedia_url"] and person["wikipedia_url"] != wikipedia_url:
            raise NamesakeConflict(f"person {name!r} is stored with {person['wikipedia_url']}, not {wikipedia_url}")
        if wikipedia_url and not person["wikipedia_url"] and apply:
            client.table("persons").update({"wikipedia_url": wikipedia_url}).eq("id", person["id"]).execute()
        return person["id"]
    if not apply:
        notes.append(f"would create person {name!r} ({wikipedia_url})")
        return None
    created = client.table("persons").insert({"name": name, "wikipedia_url": wikipedia_url}).execute().data
    return created[0]["id"]


def run(apply: bool) -> Counter:
    corrections = load_corrections()
    client = get_client()
    ids = [entry["id"] for entry in corrections]
    rows = fetch_rows(client, ids)
    outcome: Counter = Counter()
    notes: List[str] = []

    if apply:
        added = write_backup(rows, fetch_tags(client, list(rows)))
        print(f"backup: {added} rows added to {BACKUP_PATH.relative_to(REPO_ROOT)}")

    for entry in corrections:
        event_id, action = entry["id"], entry["action"]
        event = rows.get(event_id)
        if event is None:
            outcome["already gone"] += 1
            continue

        if action == "delete":
            if apply:
                client.table("events").delete().eq("id", event_id).execute()
            outcome["delete"] += 1
            continue

        expected = {entry.get("expect_name"), entry.get("name")} - {None}
        if expected and event["name"] not in expected:
            notes.append(f"#{event_id}: name is {event['name']!r}, expected one of {sorted(expected)}; skipped")
            outcome["skipped"] += 1
            continue

        if action == "relink":
            duplicate = find_duplicate(client, event, entry["name"])
            if duplicate is not None:
                notes.append(f"#{event_id}: {entry['name']!r} already has this event as #{duplicate}; deleted instead")
                if apply:
                    client.table("events").delete().eq("id", event_id).execute()
                outcome["delete (duplicate of relink target)"] += 1
                continue
            update = {
                "name": entry["name"],
                "age_days": age_at_event(entry, event),
                "event_phrase": entry["event_phrase"],
            }
            try:
                person_id = person_id_for(client, entry["name"], entry.get("wikipedia_url"), apply, notes)
            except NamesakeConflict as conflict:
                notes.append(f"#{event_id}: {conflict}; skipped")
                outcome["skipped"] += 1
                continue
            if person_id is not None:
                update["person_id"] = person_id
        elif action == "fix_text":
            update = {"text": entry["text"], "event_phrase": entry["event_phrase"]}
            if entry.get("birth"):
                update["age_days"] = age_at_event(entry, event)
        else:  # fix_age
            update = {"age_days": age_at_event(entry, event)}
            if entry.get("wikipedia_url"):
                try:
                    person_id_for(client, event["name"], entry["wikipedia_url"], apply, notes)
                except NamesakeConflict as conflict:
                    notes.append(f"#{event_id}: {conflict}; age fixed, link left as is")

        changed = {key: value for key, value in update.items() if event.get(key) != value}
        if not changed:
            outcome[f"{action} (already applied)"] += 1
            continue
        if apply:
            client.table("events").update(changed).eq("id", event_id).execute()
        outcome[action] += 1

    for note in notes:
        print(note)
    return outcome


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write to Supabase (default: dry run)")
    args = parser.parse_args()
    outcome = run(apply=args.apply)
    print(("applied: " if args.apply else "dry run, would apply: ") + ", ".join(f"{k} {v}" for k, v in sorted(outcome.items())))


if __name__ == "__main__":
    main()
