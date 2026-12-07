"""ingest.phrasing_run: chunks never double-queue a row, and merge advances only valid results."""

import json

import ingest.phrasing_run as run


def _events(ids):
    return [{"id": i, "name": f"P{i}", "text": f"t{i}", "year": 1900, "month": 1, "day": 1} for i in ids]


def _point_at(tmp_path, monkeypatch, pending_ids):
    monkeypatch.setattr(run, "RUN_DIR", tmp_path)
    monkeypatch.setattr(run, "MERGED_DIR", tmp_path / "merged")
    monkeypatch.setattr(run, "REVIEW_PATH", tmp_path / "review.json")
    monkeypatch.setattr(run, "ATTEMPTS_PATH", tmp_path / "attempts.json")
    state = {"pending": list(pending_ids)}
    monkeypatch.setattr(run, "_pending", lambda client=None: _events(state["pending"]))
    return state


def test_prepare_skips_rows_already_waiting_in_a_chunk(tmp_path, monkeypatch):
    _point_at(tmp_path, monkeypatch, range(1, 8))
    first = run.prepare(max_chunks=1, chunk_size=3)
    second = run.prepare(chunk_size=3)
    queued = [e["id"] for p in first + second for e in json.loads(p.read_text())]
    assert sorted(queued) == list(range(1, 8))
    assert first[0].name == "chunk_00001.json"


def test_merge_moves_valid_results_and_counts_attempts_for_held_back_rows(tmp_path, monkeypatch):
    state = _point_at(tmp_path, monkeypatch, [1, 2, 3, 4])
    monkeypatch.setattr(run, "get_client", lambda: object())
    chunk_a, chunk_b = run.prepare(chunk_size=2)
    run._result_path(chunk_a).write_text("[{\"id\": 1}]")  # chunk_b has no result yet

    def fake_merge(chunk_path, result_path, review_path, mode):
        assert mode == "phrasing"
        state["pending"] = [2, 3, 4]  # row 1 written, row 2 held back

    monkeypatch.setattr(run, "merge_chunk", fake_merge)
    assert run.merge() == {"merged": 1, "waiting_without_result": 1}
    assert (tmp_path / "merged" / chunk_a.name).exists() and chunk_b.exists()
    assert json.loads((tmp_path / "attempts.json").read_text()) == {"2": 1}

    # A row that has failed MAX_ATTEMPTS times is no longer queued.
    (tmp_path / "attempts.json").write_text(json.dumps({"2": run.MAX_ATTEMPTS}))
    assert run.prepare() == []  # 3 and 4 still wait in chunk_b, 2 is given up
