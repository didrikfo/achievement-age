import json

import pytest


def _write(tmp_path, corrections):
    path = tmp_path / "corrections.json"
    path.write_text(json.dumps({"corrections": corrections}), encoding="utf-8")
    return path


def test_committed_corrections_file_is_valid():
    from ingest.apply_event_corrections import load_corrections

    corrections = load_corrections()
    assert corrections
    assert {entry["action"] for entry in corrections} <= {"delete", "relink", "fix_text", "fix_age"}


def test_duplicate_ids_are_rejected(tmp_path):
    from ingest.apply_event_corrections import load_corrections

    path = _write(tmp_path, [{"id": 1, "action": "delete"}, {"id": 1, "action": "delete"}])
    with pytest.raises(ValueError, match="more than one"):
        load_corrections(path)


def test_relink_phrase_must_name_the_new_person(tmp_path):
    from ingest.apply_event_corrections import load_corrections

    entry = {
        "id": 7,
        "action": "relink",
        "expect_name": "Aung San",
        "name": "Aung San Suu Kyi",
        "birth": "1945-06-19",
        "event_phrase": "Aung San was when he was released from house arrest.",
    }
    with pytest.raises(ValueError, match="format check"):
        load_corrections(_write(tmp_path, [entry]))


def test_age_at_event_uses_the_corrected_birth_date():
    from ingest.apply_event_corrections import age_at_event

    entry = {"birth": "1874-11-30", "death_year": 1965}
    event = {"id": 459, "year": 1943, "month": 5, "day": 19}
    assert age_at_event(entry, event) == 25006


def test_age_at_event_refuses_events_after_death():
    from ingest.apply_event_corrections import age_at_event

    entry = {"birth": "1874-11-30", "death_year": 1965}
    with pytest.raises(ValueError, match="after the person's death"):
        age_at_event(entry, {"id": 1, "year": 1970, "month": 1, "day": 1})


def test_age_at_event_refuses_events_before_birth():
    from ingest.apply_event_corrections import age_at_event

    with pytest.raises(ValueError, match="not plausible"):
        age_at_event({"birth": "1950-01-01"}, {"id": 1, "year": 1940, "month": 1, "day": 1})
