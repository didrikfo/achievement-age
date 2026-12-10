"""Client for the history.muffinlabs.com events endpoint."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Dict, List

import requests

BASE_URL = "http://history.muffinlabs.com/date"


#: Inline CSS that leaks from Wikipedia's rendered templates into the scraped
#: text, e.g. ".mw-parser-output .tooltip-dotted{border-bottom:1px dotted}Mw".
_INLINE_CSS = re.compile(r"\.mw-parser-output[^{}]*\{[^}]*\}")
_BRACKET_NOTE = re.compile(r"\[(?:\d+|[a-z]|citation needed|clarification needed|when\?|who\?|according to whom\?)\]", re.IGNORECASE)


def clean_event_text(text: str) -> str:
    """Strip scraping artifacts (leaked template CSS, citation brackets) from an event text.

    Applied at fetch time, so it only affects newly scraped events. Rows
    already stored keep their original text - (name, text) is their identity
    key across the pipeline - and the reword prompt and phrase lint handle
    artifacts there instead.
    """
    cleaned = _INLINE_CSS.sub("", text or "")
    cleaned = _BRACKET_NOTE.sub("", cleaned)
    cleaned = re.sub(r"\s+([,.;:])", r"\1", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def fetch_events(month: int, day: int) -> List[Dict]:
    """Fetch historical events for the provided month/day combination."""
    try:
        response = requests.get(f"{BASE_URL}/{month}/{day}")
        response.raise_for_status()
        events = response.json().get("data", {}).get("Events", [])
        return [
            {"year": event["year"], "month": month, "day": day, "text": clean_event_text(event["text"])}
            for event in events
        ]
    except Exception as exc:  # pragma: no cover - external service wrapper
        print(f"Failed to fetch {month}/{day}: {exc}")
        return []


def fetch_year_of_events(reference_year: int = 2000) -> List[Dict]:
    """Fetch one year's worth of events (default 366 days to include Feb 29)."""
    start = date(reference_year, 1, 1)
    end = date(reference_year, 12, 31)
    current = start
    collected: List[Dict] = []

    while current <= end:
        print(f"Fetching {current.month}/{current.day}")
        collected.extend(fetch_events(current.month, current.day))
        current += timedelta(days=1)

    return collected
