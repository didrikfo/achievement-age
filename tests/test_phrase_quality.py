"""Phrase cleanup and lint, the hinge-with-comma form, the matching guards
against posthumous and embedded-name matches, and the read-only event audit."""

from core.matching import full_sentence, normalize_name
from ingest.audit_events import audit_event
from ingest.enrichment import (
    assess_phrase,
    check_phrase_format,
    clean_phrase,
    death_year_from_text,
    lint_phrase,
    resolve_subject,
)
from ingest.match_events import classify_event, is_embedded_in_longer_name
from ingest.name_index import build_name_index
from ingest.sources.historical_events import clean_event_text
from ingest.sources.nobel import NOBEL_SOURCE


# --- clean_phrase / check_phrase_format ---------------------------------------


def test_clean_phrase_strips_markdown_and_stray_whitespace():
    raw = "**Benito Mussolini** was when **he was rescued by German commandos** .  "
    assert clean_phrase(raw) == "Benito Mussolini was when he was rescued by German commandos."


def test_check_phrase_format_rejects_markdown():
    assert "Markdown" in check_phrase_format("**Ada Lovelace** was when she published notes.", "Ada Lovelace")


def test_check_phrase_format_accepts_a_comma_after_the_hinge():
    phrase = "Vyacheslav Molotov was when, as Soviet Foreign Minister, he arrived in Berlin."
    assert check_phrase_format(phrase, "Vyacheslav Molotov") is None


def test_check_phrase_format_rejects_a_doubled_hinge():
    phrase = "Elizabeth II was when Queen Elizabeth was when she was crowned."
    assert "more than once" in check_phrase_format(phrase, "Elizabeth II")


# --- lint_phrase ------------------------------------------------------------


def test_lint_phrase_is_quiet_for_a_good_phrase():
    phrase = (
        "General P. G. T. Beauregard was when he retreated from Corinth, Mississippi, during the American "
        "Civil War. Union General Henry Halleck captured the rail junction, ending the siege."
    )
    assert lint_phrase(phrase, "P. G. T. Beauregard") == []


def test_lint_phrase_flags_the_name_repeated_after_the_hinge():
    problems = lint_phrase("Benito Mussolini was when Mussolini was rescued.", "Benito Mussolini")
    assert any("repeated" in problem for problem in problems)


def test_lint_phrase_flags_a_long_title_block():
    phrase = "Sinn Féin Lord Mayor of Cork Terence MacSwiney was when he died on hunger strike."
    assert any("long title" in problem for problem in lint_phrase(phrase, "Terence MacSwiney"))


def test_lint_phrase_flags_wikipedia_artifacts_and_run_ons():
    phrase = "Ada Lovelace was when she published notes.[citation needed] A. B. C. D. E."
    problems = lint_phrase(phrase, "Ada Lovelace")
    assert any("artifact" in problem for problem in problems)

    long_phrase = "Ada Lovelace was when she wrote. " + "She wrote more. " * 4
    assert any("sentences" in problem for problem in lint_phrase(long_phrase.strip(), "Ada Lovelace"))


# --- display ------------------------------------------------------------------


def test_full_sentence_keeps_a_comma_hinge_phrase_as_is():
    event = {"name": "Vyacheslav Molotov", "event_phrase": "Vyacheslav Molotov was when, as minister, he arrived."}
    assert full_sentence(event, "today") == "You're the same age Vyacheslav Molotov was when, as minister, he arrived."


def test_full_sentence_strips_markdown_from_a_stored_phrase():
    event = {"name": "Ronald Reagan", "event_phrase": "**Ronald Reagan** was when **he did it**."}
    assert full_sentence(event, "past") == "You were the same age Ronald Reagan was when he did it."


# --- death years ----------------------------------------------------------------


def test_death_year_from_text_reads_the_births_list_aside():
    assert death_year_from_text("English poet and cleric (d. 1631)") == 1631
    assert death_year_from_text("American actor") is None
    assert death_year_from_text("Roman general (d. 44 BC)") is None


def test_resolve_subject_rejects_a_suggestion_who_was_already_dead():
    event = {"text": "Hank Aaron passes Babe Ruth.", "year": 1974, "month": 4, "day": 8}
    lookup = {"babe ruth": {"name": "Babe Ruth", "year": 1895, "month": 2, "day": 6, "death_year": 1948}}
    correction, reason = resolve_subject(event, "Babe Ruth", lookup)
    assert correction is None
    assert "died in 1948" in reason


# --- matching guards ----------------------------------------------------------


def _lookup(*people):
    return {normalize_name(person["name"]): person for person in people}


def test_embedded_name_detection():
    assert is_embedded_in_longer_name("Aung San", "Aung San Suu Kyi is released from house arrest.")
    assert is_embedded_in_longer_name("Nelson Piquet", "team-mate Nelson Piquet Jr. had been ordered")
    assert is_embedded_in_longer_name("Napoleon Bonaparte", "President Louis-Napoléon Bonaparte overthrows")
    assert is_embedded_in_longer_name("William Pitt", "William Pitt the Younger introduces an income tax")
    assert is_embedded_in_longer_name("George Washington", "The George Washington Bridge opens.")

    assert not is_embedded_in_longer_name("George Washington", "George Washington's army goes into quarters.")
    assert not is_embedded_in_longer_name("Cesar Chavez", "Organized by César Chávez, the strike begins.")
    assert not is_embedded_in_longer_name("Sirimavo Bandaranaike", "Ceylon elects Sirimavo Bandaranaike Prime Minister.")
    assert not is_embedded_in_longer_name("Charles XV of Sweden", "Charles XV of Sweden-Norway is crowned.")
    # One free-standing occurrence is enough.
    assert not is_embedded_in_longer_name("Aung San", "Aung San, father of Aung San Suu Kyi, is killed.")


def test_classify_event_routes_an_embedded_only_match_to_stage_two():
    aung_san = {"name": "Aung San", "year": 1915, "month": 2, "day": 13, "death_year": 1947}
    lookup = _lookup(aung_san)
    automaton = build_name_index(lookup.keys())
    event = {"year": 1989, "month": 9, "day": 27, "text": "The NLD is formed by Aung San Suu Kyi."}

    status, payload = classify_event(event, automaton, lookup)

    assert status == "possible_reference"
    assert payload == ["Aung San"]


def test_classify_event_rejects_an_event_after_the_persons_death():
    palladio = {"name": "Andrea Palladio", "year": 1508, "month": 11, "day": 30, "death_year": 1580}
    lookup = _lookup(palladio)
    automaton = build_name_index(lookup.keys())
    event = {"year": 1585, "month": 3, "day": 3, "text": "The Olympic Theatre, designed by Andrea Palladio, is inaugurated."}

    status, payload = classify_event(event, automaton, lookup)

    assert status == "implausible"
    assert payload == ["Andrea Palladio"]


# --- scrape cleanup -----------------------------------------------------------


def test_clean_event_text_strips_leaked_css_and_citation_brackets():
    raw = "The 6.4 .mw-parser-output .tooltip-dotted{border-bottom:1px dotted}Mw Lisbon earthquake hits.[citation needed]"
    assert clean_event_text(raw) == "The 6.4 Mw Lisbon earthquake hits."


# --- audit --------------------------------------------------------------------


def test_audit_event_reports_format_posthumous_and_embedded_findings():
    event = {
        "id": 7,
        "name": "Babe Ruth",
        "text": "Hank Aaron passes Babe Ruth as the all-time home run leader.",
        "year": 1974,
        "event_phrase": "**Babe Ruth** was when Hank Aaron passed him as the all-time home run leader.",
        "source": None,
    }
    lookup = {"babe ruth": {"name": "Babe Ruth", "year": 1895, "month": 2, "day": 6, "death_year": 1948}}

    issue_types = {finding["issue_type"] for finding in audit_event(event, lookup)}

    assert "format" in issue_types
    assert "posthumous" in issue_types


def test_audit_event_ignores_a_namesakes_death_year():
    # Stored age fits the Prime Minister (b. 1874); the births file's entry is the
    # American novelist (1871-1947), whose death says nothing about this row.
    event = {
        "id": 149,
        "name": "Winston Churchill",
        "text": "The British government, under Winston Churchill, abolishes identity cards in the UK.",
        "year": 1952,
        "month": 2,
        "day": 21,
        "age_days": 28206,
        "event_phrase": "Winston Churchill was when his government abolished identity cards in the UK.",
        "source": "initial_migration",
    }
    lookup = {"winston churchill": {"name": "Winston Churchill", "year": 1871, "month": 11, "day": 10, "death_year": 1947}}

    issue_types = {finding["issue_type"] for finding in audit_event(event, lookup)}

    assert "posthumous" not in issue_types


def test_audit_event_skips_match_checks_for_structured_sources():
    event = {
        "id": 8,
        "name": "Some Laureate",
        "text": "Some Laureate Jr. receives a prize.",  # would be an embedded_name finding
        "year": 2000,
        "event_phrase": "Some Laureate was when they won the Nobel Prize in Physics.",
        "source": NOBEL_SOURCE,
    }
    lookup = {"some laureate": {"name": "Some Laureate", "year": 1900, "month": 1, "day": 1, "death_year": 1950}}
    assert audit_event(event, lookup) == []


def test_lint_flags_an_identity_label_tied_on_with_as():
    phrase = "Johan van Oldenbarnevelt was when, as a Dutch statesman, he was executed in The Hague."
    assert any("'as a/an'" in problem for problem in lint_phrase(phrase, "Johan van Oldenbarnevelt"))


def test_lint_accepts_as_for_an_office_the_person_acted_in():
    phrase = "Robin Cook was when, as Leader of the House of Commons, he resigned from the Cabinet."
    assert not any("'as a/an'" in problem for problem in lint_phrase(phrase, "Robin Cook"))


def test_check_numbers_added_flags_a_number_the_text_never_gave():
    from ingest.enrichment import check_numbers_added

    text = "A riot involving around 2,000 people breaks out."
    assert check_numbers_added(text, "X was when a riot of around 2000 people broke out.") == []
    assert check_numbers_added(text, "X was when a riot of 2,000 people broke out, killing 12.") == ["12"]


def test_assess_phrase_reports_added_numbers_as_a_facts_finding():
    hard, findings = assess_phrase(
        "Lech Wałęsa is elected President of Poland.",
        "Lech Wałęsa was when he was elected President of Poland with 74 percent of the vote.",
        "Lech Wałęsa",
    )
    assert hard is None
    assert ("facts", "numbers in phrase but not in text: 74") in findings


def test_check_phrase_format_accepts_a_closing_quote_after_the_full_stop():
    phrase = 'President Lyndon B. Johnson was when he announced: "I shall not seek another term as your President."'
    assert check_phrase_format(phrase, "Lyndon B. Johnson") is None
    assert check_phrase_format('X was when he said "no"', "X") == "phrase does not end with terminal punctuation"


def test_check_numbers_added_accepts_spelled_out_numbers():
    from ingest.enrichment import check_numbers_added

    text = "Forty-nine civilians are killed and fifty eight injured; three gunmen."
    phrase = "X was when 49 civilians were killed, 58 injured and 3 gunmen died."
    assert check_numbers_added(text, phrase) == []
    assert check_numbers_added("Forty-nine killed.", "X was when 50 were killed.") == ["50"]


def test_check_numbers_added_accepts_spelled_out_hundreds():
    from ingest.enrichment import check_numbers_added

    text = "One hundred sixty-eight airmen and two thousand and five others arrive."
    assert check_numbers_added(text, "X was when 168 airmen and 2005 others arrived.") == []
    assert check_numbers_added(text, "X was when 167 airmen arrived.") == ["167"]


def test_title_abbreviations_do_not_count_as_sentence_ends():
    from ingest.enrichment import lint_phrase

    phrase = (
        "Bishop John Carroll was when he, Rev. Robert Molyneux and Rev. John Ashton "
        "founded Georgetown College in Washington, D.C. It was the first Catholic university."
    )
    assert not any("sentences" in problem for problem in lint_phrase(phrase, "John Carroll"))
