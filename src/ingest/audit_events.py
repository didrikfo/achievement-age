"""Read-only audit of stored events: phrasing problems and suspect person matches.

    python -m ingest.audit_events            # full report + 25 random phrases to eyeball
    python -m ingest.audit_events --sample 100

Reads `events` only (works with the read-only publishable key) and writes
nothing to Supabase. The report goes to data/tmp/event_audit.json, one entry
per finding, and a summary is printed. Use it before and after a phrasing pass
(SUPABASE_SETUP.md section 9) to see what the pass fixed and what is left.

Findings, by issue_type:
- format: the stored phrase can't display correctly (enrichment.check_phrase_format),
  including Markdown asterisks copied from an old prompt template.
- style: displays, but reads badly (enrichment.lint_phrase).
- facts: a proper noun or number in `text` missing from the phrase (advisory,
  over-sensitive by design - see enrichment.check_facts_preserved).
- posthumous: the event is dated after the person's recorded death year (ignoring a
  births record whose birth year the row's age contradicts: that is a namesake).
- embedded_name: the person's name only appears inside a longer name in `text`
  ("Aung San" in "Aung San Suu Kyi") - probably the wrong person.
- outdated: written under an older reword prompt version (re-queued by the next
  phrasing pass anyway; counted, not listed per row).
"""

from __future__ import annotations

import argparse
import random
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List

from core.config import DATA_DIR
from core.io import save_to_json
from core.matching import normalize_name
from ingest.backfill_event_enrichment import EVENTS_PAGE_SIZE, STRUCTURED_SOURCES
from ingest.enrichment import (
    REWORD_PROMPT_VERSION,
    check_facts_preserved,
    check_phrase_format,
    lint_phrase,
    load_births_lookup,
)
from ingest.match_events import WIDENED_BIRTHS_PATH, is_embedded_in_longer_name

AUDIT_PATH = DATA_DIR / "tmp" / "event_audit.json"
FALLBACK_BIRTHS_PATH = DATA_DIR / "top_1000_births.json"


#: A Julian/Gregorian or New Year's edge can move a birth date across a year boundary.
BIRTH_YEAR_TOLERANCE = 1


def born_in_year_of_stored_age(event: Dict, birth_year: int) -> bool:
    """Whether the row's own age implies this birth year (within the tolerance).

    The births file is looked up by name, so it can hold a namesake: the
    American novelist Winston Churchill (1871-1947) for the Prime Minister. A
    record whose birth year disagrees with the stored age is not this row's
    person. Rows without a usable date or age are given the benefit of the doubt.
    """
    try:
        implied = date(int(event["year"]), int(event["month"]), int(event["day"])) - timedelta(days=int(event["age_days"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return True
    return abs(implied.year - birth_year) <= BIRTH_YEAR_TOLERANCE


def audit_event(event: Dict, births_lookup: Dict[str, Dict]) -> List[Dict]:
    """Every finding for one stored event row (see the module docstring for issue types)."""
    findings: List[Dict] = []
    name = event.get("name") or ""
    text = event.get("text") or ""
    phrase = event.get("event_phrase") or ""

    def add(issue_type: str, detail: str) -> None:
        findings.append({"event_id": event.get("id"), "name": name, "issue_type": issue_type, "detail": detail})

    hard = check_phrase_format(phrase, name)
    if hard:
        add("format", hard)
    else:
        for problem in lint_phrase(phrase, name):
            add("style", problem)

    if event.get("source") in STRUCTURED_SOURCES:
        return findings  # names and wording come from structured data, not text matching

    missing = check_facts_preserved(text, phrase)
    if missing:
        add("facts", f"missing from phrase: {', '.join(missing)}")

    birth = births_lookup.get(normalize_name(name))
    try:
        event_year = int(event.get("year"))
    except (TypeError, ValueError):
        event_year = None
    if birth is not None and not born_in_year_of_stored_age(event, birth["year"]):
        birth = None  # the births record is a namesake: its death year says nothing about this row
    death_year = (birth or {}).get("death_year")
    if death_year is not None and event_year is not None and event_year > death_year:
        add("posthumous", f"{name} died in {death_year}; event dated {event_year}")

    if text and is_embedded_in_longer_name(name, text):
        add("embedded_name", f"{name!r} only appears inside a longer name in the text")

    return findings


def _fetch_events(client) -> List[Dict]:
    events: List[Dict] = []
    start = 0
    while True:
        page = (
            client.table("events")
            .select("id, name, text, year, month, day, age_days, event_phrase, reword_prompt_version, source")
            .order("id")
            .range(start, start + EVENTS_PAGE_SIZE - 1)
            .execute()
            .data
        )
        events.extend(page)
        if len(page) < EVENTS_PAGE_SIZE:
            break
        start += EVENTS_PAGE_SIZE
    return events


def _births_lookup() -> Dict[str, Dict]:
    for path in (WIDENED_BIRTHS_PATH, FALLBACK_BIRTHS_PATH):
        if Path(path).exists():
            return load_births_lookup(path)
    return {}


def run_audit(sample_size: int = 25, audit_path: Path = AUDIT_PATH, seed: int | None = None) -> Dict[str, int]:
    from core.db import get_client  # imported here so the pure audit_event is testable offline

    events = _fetch_events(get_client())
    births_lookup = _births_lookup()

    findings: List[Dict] = []
    for event in events:
        findings.extend(audit_event(event, births_lookup))

    counts = Counter(finding["issue_type"] for finding in findings)
    flagged_rows = len({finding["event_id"] for finding in findings})
    counts["outdated"] = sum(
        1
        for event in events
        if event.get("source") not in STRUCTURED_SOURCES
        and (event.get("reword_prompt_version") or 0) < REWORD_PROMPT_VERSION
    )

    audit_path.parent.mkdir(parents=True, exist_ok=True)
    save_to_json(audit_path, findings)

    print(f"Audited {len(events)} events; {flagged_rows} have at least one finding.")
    if not births_lookup:
        print("No births data found locally, so the posthumous check was skipped.")
    for issue_type, count in counts.most_common():
        print(f"  {issue_type:<14} {count}")
    print(f"Findings written to {audit_path}.")

    if sample_size:
        rng = random.Random(seed)
        print(f"\nRandom sample of {min(sample_size, len(events))} phrases:")
        for event in rng.sample(events, min(sample_size, len(events))):
            print(f"- [{event['id']}] {event.get('event_phrase')}")
            print(f"      text: {event.get('text')}")

    return dict(counts)


if __name__ == "__main__":  # pragma: no cover - manual, needs Supabase
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sample", type=int, default=25, help="random phrases to print (0 for none)")
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args()
    run_audit(sample_size=args.sample, seed=args.seed)
