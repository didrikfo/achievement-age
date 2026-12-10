"""Shared LLM-event-enrichment logic: tag taxonomy, prompt building, and
validation of what a reword subagent returns (tags, subject corrections).

Used by both ingest.llm_utils (new events, local JSON) and
ingest.backfill_event_enrichment (existing Supabase events), so the two
entry points can never disagree about what a valid tag or subject
correction looks like.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.config import DATA_DIR, TAG_TAXONOMY
from core.io import load_json, save_to_json
from core.matching import name_matches_text, normalize_name
from ingest.pipeline import calculate_age

PROMPT_TEMPLATE_PATH = Path(__file__).parent / "reword_prompt.md"

#: Bumped by hand whenever reword_prompt.md changes in a way that could change
#: results. Rows in Supabase carry the version they were written under
#: (events.reword_prompt_version, default 0 for everything predating this), so a
#: prompt revision makes the affected rows re-queueable instead of one-shot.
REWORD_PROMPT_VERSION = 3


def build_prompt() -> str:
    """Read reword_prompt.md and substitute the {tags} placeholder with TAG_TAXONOMY."""
    template = PROMPT_TEMPLATE_PATH.read_text(encoding="utf-8")
    return template.replace("{tags}", ", ".join(TAG_TAXONOMY))


def validate_tags(raw_tags: List[str]) -> Tuple[List[str], Optional[str]]:
    """Filter LLM-returned tags against TAG_TAXONOMY.

    Case-insensitive, de-duplicated, capped at 3, keeping the first 3 valid
    tags in the order given. Returns (valid_tags, rejection_reason) - reason
    is None unless no tag in raw_tags survived filtering.
    """
    valid: List[str] = []
    seen = set()
    for tag in raw_tags or []:
        normalized = str(tag).strip().lower()
        if normalized in TAG_TAXONOMY and normalized not in seen:
            valid.append(normalized)
            seen.add(normalized)
        if len(valid) == 3:
            break

    if not valid:
        return [], f"no valid tags in {raw_tags!r}"
    return valid, None


PHRASE_HINGE = " was when "

#: The hinge as it can legitimately be written: "was when" followed by a space
#: or a comma ("…was when, as Soviet Foreign Minister, he arrived…").
_HINGE = re.compile(r"\swas when\b", re.IGNORECASE)

#: Which model the reword subagents run on. Passed as the subagent's model when
#: dispatching (see SUPABASE_SETUP.md section 9). Opus because the job is
#: rewriting, not lightly rewording: compound Wikipedia sentences have to be
#: restructured around a person who is often not their grammatical subject,
#: and wrong-person matches have to be noticed rather than papered over.
REWORD_MODEL = "opus"

#: Records per subagent chunk. Smaller than the original 100 so the model
#: gives every record its full attention and the self-check at the end of
#: reword_prompt.md stays cheap to follow.
REWORD_CHUNK_SIZE = 25

#: Advisory length limits. The phrase is a calendar bullet and a push
#: notification body; past these it is almost always a clause-by-clause
#: transcription of a compound Wikipedia entry.
MAX_PHRASE_CHARS = 420
MAX_PHRASE_SENTENCES = 3

_PARENTHESISED = re.compile(r"\([^)]*\)")
#: "was when, as a Dutch statesman, he was executed": an identity label tied
#: on with "as", which reads as if being a statesman caused the execution.
#: "as Prime Minister" (an office the person acted in) has no article and passes.
_AS_LABEL = re.compile(r"\bwas when,? as (?:a|an) ", re.IGNORECASE)
_PROPER_NOUN = re.compile(r"\b[A-Z][^\W\d_]*\b")
_NUMERAL = re.compile(r"\b\d[\d,]*\b")
_MARKDOWN = re.compile(r"\*\*|__|(?<!\w)\*(?=\w)|`")
_ARTIFACT = re.compile(r"\[(?:\d+|citation needed|[a-z])\]|mw-parser-output|\{[^}]*:[^}]*\}|\((?:b|d)\.\s", re.IGNORECASE)
#: A sentence end: terminal punctuation after a lowercase letter, digit or
#: closing bracket/quote (so the initials in "P. G. T. Beauregard" and "U.S."
#: don't count), not after a common abbreviation, followed by a capitalised
#: word or the end of the phrase.
_SENTENCE_END = re.compile(
    r"(?<!\bMr)(?<!\bDr)(?<!\bSt)(?<!\bJr)(?<!\bSr)(?<!\bGen)(?<!\bLt)(?<!\bCol)(?<!\bNo)"
    r"(?<!\bMrs)(?<!\bMs)(?<!\bRev)(?<!\bFr)(?<!\bProf)(?<!\bGov)(?<!\bSen)(?<!\bRep)"
    r"(?<!\bCapt)(?<!\bSgt)(?<!\bAdm)(?<!\bMt)(?<!\bFt)(?<!\bHon)"
    r"(?<=[a-z0-9)\"'\u2019\u201d])[.!?](?=\s+[A-Z\"'\u2018\u201c]|\s*$)"
)


def check_phrase_format(event_phrase: str, name: str) -> Optional[str]:
    """Hard structural check on an event_phrase: None if usable, else the reason.

    A phrase that fails this check cannot be displayed correctly, so callers
    do not stamp it with REWORD_PROMPT_VERSION (and the phrasing backfill
    does not write it), which keeps the row queued for another attempt.
    Checks, in order: non-empty; no Markdown (a template's **bold** copied
    into the output shows as literal asterisks in a push notification);
    contains PHRASE_HINGE exactly once; doesn't echo a display-time opening
    ("the same age ...") before the hinge; names `name` before the hinge (a
    title prefix passes, a substituted person doesn't); ends with terminal
    punctuation. Style problems that still display correctly are
    lint_phrase's job, not this one's.
    """
    raw = event_phrase or ""
    phrase = raw.strip()
    if not phrase:
        return "phrase is empty"

    if _MARKDOWN.search(phrase):
        return "phrase contains Markdown formatting"

    hinges = list(_HINGE.finditer(phrase))
    if not hinges:
        return f"phrase does not contain {PHRASE_HINGE.strip()!r}"
    if len(hinges) > 1:
        return f"phrase contains {PHRASE_HINGE.strip()!r} more than once"
    hinge_at = hinges[0].start()

    subject_span = phrase[:hinge_at]
    if "the same age" in subject_span.lower():
        return f"phrase includes a display opening: {subject_span!r}"

    if normalize_name(name) not in normalize_name(subject_span):
        return f"opening names {subject_span!r}, expected it to contain {name!r}"

    # A closing quote or bracket may follow the full stop: …as your President."
    if phrase.rstrip("\"'\u2019\u201d)")[-1:] not in (".", "!", "?"):
        return "phrase does not end with terminal punctuation"

    return None


def _surname(name: str) -> str:
    tokens = normalize_name(name).split()
    return tokens[-1] if tokens else ""


def lint_phrase(event_phrase: str, name: str) -> List[str]:
    """Advisory style problems in a phrase that passes check_phrase_format.

    Never blocks a write; each problem becomes a review entry. These are the
    patterns that made earlier phrases read badly: leftover Wikipedia
    artifacts, surrounding whitespace, a title block so long it buries the
    name, the name repeated straight after the hinge ("Mussolini was when
    Mussolini was rescued") instead of a pronoun, and run-on length.
    """
    raw = event_phrase or ""
    phrase = raw.strip()
    problems: List[str] = []

    if raw != phrase:
        problems.append("leading or trailing whitespace")
    if "  " in phrase:
        problems.append("double space")
    if re.search(r"\s[,.;:!?]", phrase):
        problems.append("space before punctuation")
    if _ARTIFACT.search(phrase):
        problems.append("Wikipedia artifact left in phrase")
    if phrase.count("(") != phrase.count(")") or phrase.count('"') % 2:
        problems.append("unbalanced parentheses or quotes")

    hinge = _HINGE.search(phrase)
    if hinge:
        hinge_at = hinge.start()
        subject_span = phrase[:hinge_at]
        extra_words = len(subject_span.split()) - len(name.split())
        if extra_words > 3:
            problems.append(f"long title before the name: {subject_span!r}")
        after = normalize_name(phrase[hinge.end():]).split()
        surname = _surname(name)
        if surname and surname in after[:2]:
            problems.append("name repeated right after the hinge instead of a pronoun")

    if _AS_LABEL.search(phrase):
        problems.append("identity label attached with 'as a/an' (reads as if it caused the event)")

    if len(phrase) > MAX_PHRASE_CHARS:
        problems.append(f"phrase is {len(phrase)} characters (limit {MAX_PHRASE_CHARS})")
    sentences = len(_SENTENCE_END.findall(phrase))
    if sentences > MAX_PHRASE_SENTENCES:
        problems.append(f"phrase has {sentences} sentences (limit {MAX_PHRASE_SENTENCES})")

    return problems


def clean_phrase(event_phrase: Optional[str]) -> str:
    """Deterministic repairs applied to every returned phrase before it is checked.

    Only fixes that cannot change meaning: Markdown emphasis markers (a
    model echoing the prompt's template formatting), surrounding and doubled
    whitespace, and a space before punctuation.
    """
    phrase = (event_phrase or "").replace("**", "").replace("__", "")
    phrase = re.sub(r"\s+", " ", phrase).strip()
    return re.sub(r"\s+([,.;:!?])", r"\1", phrase)


def assess_phrase(text: str, event_phrase: str, name: str) -> Tuple[Optional[str], List[Tuple[str, str]]]:
    """Run every phrase check. Returns (hard_failure_reason, [(issue_type, detail), ...]).

    Pass the phrase through clean_phrase first. hard_failure_reason comes
    from check_phrase_format: when it is set the phrase must not be stored as
    current. The list holds advisory review findings: "style" from
    lint_phrase and "facts" from check_facts_preserved.
    """
    hard = check_phrase_format(event_phrase, name)
    findings: List[Tuple[str, str]] = []
    if hard is None:
        findings.extend(("style", problem) for problem in lint_phrase(event_phrase, name))
    missing = check_facts_preserved(text or "", event_phrase)
    if missing:
        findings.append(("facts", f"missing from phrase: {', '.join(missing)}"))
    added = check_numbers_added(text or "", event_phrase)
    if added:
        findings.append(("facts", f"numbers in phrase but not in text: {', '.join(added)}"))
    return hard, findings


def check_facts_preserved(text: str, event_phrase: str) -> List[str]:
    """Tokens present in `text` but missing from `event_phrase`. Advisory heuristic.

    Deliberately over-sensitive - it flags roughly one record in six, and its
    output is a triage queue rather than a defect count. It exists because the
    two commonest ways a reword loses content are dropping a Wikipedia topic
    prefix ("Cuban Revolution:") and dropping a title ("Sir", "General"), both
    of which show up cleanly as a proper noun that vanished.

    Unlike an earlier sketch, the subject's own name is NOT exempt: under the
    full-sentence format the name and any title belong inside the phrase, so
    including them is what catches the dropped-title case.
    """
    source = _PARENTHESISED.sub(" ", text or "")
    phrase = event_phrase or ""
    # Compared normalized (casefolded, diacritics stripped) so a phrase that
    # spells "Cesar Chavez" the way `name` does isn't flagged for dropping the
    # text's "César Chávez".
    phrase_words = f" {normalize_name(phrase)} "

    words = source.split()
    first_word = words[0].strip(",.:;") if words else ""

    missing: List[str] = []
    seen = set()
    for token in _PROPER_NOUN.findall(source):
        if token == first_word or token in seen:
            continue
        if normalize_name(token) not in phrase_words:
            missing.append(token)
            seen.add(token)
    for token in _NUMERAL.findall(source):
        if token in seen:
            continue
        if token not in phrase:
            missing.append(token)
            seen.add(token)
    return missing


_UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
          "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
          "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_NUMBER_WORD = r"(?:" + "|".join(_TENS + _UNITS + ["hundred", "thousand"]) + r")"
_SPELLED = re.compile(
    r"\b" + _NUMBER_WORD + r"(?:(?:[- ]|\s+and\s+)" + _NUMBER_WORD + r")*\b",
    re.IGNORECASE,
)


def _spelled_value(phrase: str) -> int:
    """The value of a run of number words ("one hundred sixty-eight" -> 168)."""
    total = current = 0
    for word in re.split(r"[- ]+", phrase.lower()):
        if word in _UNITS:
            current += _UNITS.index(word)
        elif word in _TENS:
            current += 20 + 10 * _TENS.index(word)
        elif word == "hundred":
            current = max(current, 1) * 100
        elif word == "thousand":
            total += max(current, 1) * 1000
            current = 0
    return total + current


def _spelled_numbers(text: str) -> set:
    """Digit strings for the numbers that `text` spells out in words."""
    return {str(_spelled_value(match)) for match in _SPELLED.findall(text)}


def check_numbers_added(text: str, event_phrase: str) -> List[str]:
    """Numerals in `event_phrase` that `text` does not contain. Advisory.

    The prompt forbids adding facts, and a number the source never gave (a
    date, a count, a death toll) is the most checkable kind of added fact.
    Digits are compared with thousands separators removed, so "2,000" and
    "2000" match, and a number the text spells out ("Forty-nine",
    "one hundred sixty-eight") matches its digits.
    """
    source_numbers = {token.replace(",", "") for token in _NUMERAL.findall(text or "")}
    source_numbers |= _spelled_numbers(text or "")
    added: List[str] = []
    for token in _NUMERAL.findall(event_phrase or ""):
        bare = token.replace(",", "").rstrip(",")
        if bare and bare not in source_numbers and token not in added:
            added.append(token)
    return added


#: The "(d. 1975)" aside Wikipedia's births lists end a description with. A
#: "BC" death is deliberately not captured: births data has no negative years,
#: so a BC death year can't be compared against an event year safely.
_DEATH_YEAR = re.compile(r"\(d\.\s*(\d{1,4})\)")


def death_year_from_text(text: Optional[str]) -> Optional[int]:
    """The death year in a births-list description's "(d. 1975)" aside, or None."""
    match = _DEATH_YEAR.search(text or "")
    return int(match.group(1)) if match else None


def load_births_lookup(path: Path = DATA_DIR / "top_1000_births.json") -> Dict[str, Dict]:
    """Load births data, indexed by normalize_name(name) for subject-correction lookups.

    Each value carries "death_year" (None when the description has no
    "(d. YYYY)" aside, i.e. the person is living or it wasn't recorded), so
    matching can reject events dated after the person died.
    """
    lookup: Dict[str, Dict] = {}
    for birth in load_json(path):
        try:
            name = birth["name"]
            lookup[normalize_name(name)] = {
                "name": name,
                "year": int(birth["year"]),
                "month": int(birth["month"]),
                "day": int(birth["day"]),
                "death_year": death_year_from_text(birth.get("text")),
            }
        except (KeyError, ValueError, TypeError):
            continue
    return lookup


def resolve_subject(
    event: Dict,
    suggested_name: Optional[str],
    births_lookup: Dict[str, Dict],
) -> Tuple[Optional[Dict], Optional[str]]:
    """Validate an LLM-suggested subject correction for one event.

    `event` must have "text", "year", "month", "day" keys.

    Returns (correction, rejection_reason):
    - (None, None) if suggested_name is falsy (no correction requested).
    - (None, reason) if a correction was suggested but failed validation.
    - (correction, None) if valid, where correction is {"name": ..., "age_days": ...}.
    """
    if not suggested_name:
        return None, None

    if not name_matches_text(suggested_name, event["text"]):
        return None, f"suggested subject {suggested_name!r} not found in event text"

    birth = births_lookup.get(normalize_name(suggested_name))
    if birth is None:
        return None, f"suggested subject {suggested_name!r} not in known births list"

    age_days = calculate_age(
        birth["year"], birth["month"], birth["day"],
        int(event["year"]), int(event["month"]), int(event["day"]),
    )
    if age_days is None or not (0 <= age_days <= 120 * 365):
        return None, f"could not compute a valid age for {suggested_name!r}"

    death_year = birth.get("death_year")
    if death_year is not None and int(event["year"]) > death_year:
        return None, f"suggested subject {suggested_name!r} died in {death_year}, before this event"

    return {"name": birth["name"], "age_days": age_days}, None


def write_review_entries(entries: List[Dict], review_path: Path) -> None:
    """Append entries to the enrichment review report, creating it if missing."""
    if not entries:
        return
    try:
        existing = load_json(review_path)
    except FileNotFoundError:
        existing = []
    existing.extend(entries)
    review_path.parent.mkdir(parents=True, exist_ok=True)
    save_to_json(review_path, existing)


def build_tag_rows(event_id: int, tags: List[str], tag_name_to_id: Dict[str, int]) -> List[Dict]:
    """Build event_tags insert rows for one event's validated tag names."""
    return [{"event_id": event_id, "tag_id": tag_name_to_id[tag]} for tag in tags if tag in tag_name_to_id]
