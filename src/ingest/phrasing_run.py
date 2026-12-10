"""Resumable driver for a full re-phrasing pass (SUPABASE_SETUP.md section 9).

The pass can stop at any moment (a usage limit, a reclaimed container) and pick up where it
left off, because Supabase is the only state that matters: a row is done once its
reword_prompt_version reaches REWORD_PROMPT_VERSION, and merge_chunk writes it in one update.
Local files only queue work in between:

    python -m ingest.phrasing_run backup     # once, before the first merge: saves the old phrases
    python -m ingest.phrasing_run prepare 8  # up to 8 new chunk files of pending rows
    # ... dispatch one REWORD_MODEL subagent per chunk, writing <chunk>_result.json ...
    python -m ingest.phrasing_run merge      # merge every chunk whose result is valid JSON
    python -m ingest.phrasing_run status

prepare never queues a row that already sits in a waiting chunk, so it is safe to call
again while subagents are still running, and after a restart it simply sees fewer pending
rows. merge moves each merged chunk and its result to merged/, leaves a missing or invalid
result for redispatch, and counts an attempt against every row of the chunk that is still
pending afterwards (a held-back phrase). A row with MAX_ATTEMPTS failed attempts is no
longer queued; it is listed by status for a manual look.
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
from pathlib import Path
from typing import Dict, List, Optional

from core.config import DATA_DIR
from core.db import get_client
from core.io import load_json, save_to_json
from ingest.backfill_event_enrichment import (
    CHUNK_SIZE,
    _fetch_all_events,
    merge_chunk,
    pending_phrasing_events,
)
from ingest.enrichment import REWORD_PROMPT_VERSION

RUN_DIR = DATA_DIR / "tmp" / "phrasing_run"
MERGED_DIR = RUN_DIR / "merged"
REVIEW_PATH = RUN_DIR / "review.json"
ATTEMPTS_PATH = RUN_DIR / "attempts.json"
BACKUP_DIR = Path(__file__).resolve().parents[2] / "backups"
MAX_ATTEMPTS = 2


def backup_path(version: int = REWORD_PROMPT_VERSION) -> Path:
    return BACKUP_DIR / f"event_phrases_before_v{version}.json.gz"


def _pending(client=None) -> List[Dict]:
    return pending_phrasing_events(_fetch_all_events(client or get_client()), REWORD_PROMPT_VERSION)


def backup(client=None) -> Path:
    """Save id, name, event_phrase and version of every row the pass will rewrite.

    Written once: an existing backup is kept, because by then some rows may already carry
    their new phrase. Committed to the repository, so the old phrases survive the container.
    """
    path = backup_path()
    if path.exists():
        return path
    client = client or get_client()
    pending_ids = {event["id"] for event in _pending(client)}
    saved: List[Dict] = []
    start = 0
    while True:
        page = (
            client.table("events")
            .select("id, name, event_phrase, reword_prompt_version")
            .order("id")
            .range(start, start + 999)
            .execute()
            .data
        )
        saved.extend(row for row in page if row["id"] in pending_ids)
        if len(page) < 1000:
            break
        start += 1000
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(saved, handle, ensure_ascii=False, indent=0)
    return path


def _waiting_chunks() -> List[Path]:
    return sorted(p for p in RUN_DIR.glob("chunk_*.json") if not p.name.endswith("_result.json"))


def _result_path(chunk_path: Path) -> Path:
    return chunk_path.with_name(chunk_path.stem + "_result.json")


def _load_attempts() -> Dict[str, int]:
    try:
        return load_json(ATTEMPTS_PATH)
    except FileNotFoundError:
        return {}


def prepare(max_chunks: Optional[int] = None, chunk_size: int = CHUNK_SIZE, client=None) -> List[Path]:
    """Write up to max_chunks new chunk files of pending rows not already queued."""
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    queued = {event["id"] for path in _waiting_chunks() for event in load_json(path)}
    attempts = _load_attempts()
    todo = [
        event
        for event in _pending(client)
        if event["id"] not in queued and attempts.get(str(event["id"]), 0) < MAX_ATTEMPTS
    ]
    todo.sort(key=lambda event: event["id"])
    paths: List[Path] = []
    for start in range(0, len(todo), chunk_size):
        if max_chunks is not None and len(paths) >= max_chunks:
            break
        chunk = [
            {key: event.get(key) for key in ("id", "name", "text", "year", "month", "day")}
            for event in todo[start : start + chunk_size]
        ]
        path = RUN_DIR / f"chunk_{chunk[0]['id']:05d}.json"
        save_to_json(path, chunk)
        paths.append(path)
    return paths


def _valid_result(path: Path) -> bool:
    try:
        data = load_json(path)
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return isinstance(data, list) and bool(data) and all(isinstance(item, dict) for item in data)


def merge(client=None) -> Dict[str, int]:
    """Merge every waiting chunk whose result file is valid; returns counts."""
    client = client or get_client()
    MERGED_DIR.mkdir(parents=True, exist_ok=True)
    merged = skipped = 0
    attempts = _load_attempts()
    for chunk_path in _waiting_chunks():
        result_path = _result_path(chunk_path)
        if not _valid_result(result_path):
            skipped += 1
            continue
        merge_chunk(chunk_path, result_path, review_path=REVIEW_PATH, mode="phrasing")
        chunk_ids = {event["id"] for event in load_json(chunk_path)}
        still_pending = {event["id"] for event in _pending(client) if event["id"] in chunk_ids}
        for event_id in still_pending:
            attempts[str(event_id)] = attempts.get(str(event_id), 0) + 1
        shutil.move(str(chunk_path), MERGED_DIR / chunk_path.name)
        shutil.move(str(result_path), MERGED_DIR / result_path.name)
        merged += 1
    save_to_json(ATTEMPTS_PATH, attempts)
    return {"merged": merged, "waiting_without_result": skipped}


def status(client=None) -> Dict[str, object]:
    pending = _pending(client)
    attempts = _load_attempts()
    waiting = _waiting_chunks()
    try:
        review = load_json(REVIEW_PATH)
    except FileNotFoundError:
        review = []
    by_type: Dict[str, int] = {}
    for entry in review:
        by_type[entry["issue_type"]] = by_type.get(entry["issue_type"], 0) + 1
    return {
        "prompt_version": REWORD_PROMPT_VERSION,
        "pending_rows": len(pending),
        "given_up_rows": sorted(int(k) for k, v in attempts.items() if v >= MAX_ATTEMPTS and int(k) in {e["id"] for e in pending}),
        "waiting_chunks": len(waiting),
        "waiting_with_result": sum(_valid_result(_result_path(p)) for p in waiting),
        "merged_chunks": len(list(MERGED_DIR.glob("chunk_*[0-9].json"))) if MERGED_DIR.exists() else 0,
        "review_entries": by_type,
        "backup": str(backup_path()) if backup_path().exists() else None,
    }


def main(argv: Optional[List[str]] = None) -> None:  # pragma: no cover - thin CLI
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backup")
    prep = sub.add_parser("prepare")
    prep.add_argument("max_chunks", nargs="?", type=int)
    sub.add_parser("merge")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    if args.command == "backup":
        print(backup())
    elif args.command == "prepare":
        for path in prepare(args.max_chunks):
            print(path)
    elif args.command == "merge":
        print(merge())
    else:
        print(json.dumps(status(), indent=2))


if __name__ == "__main__":  # pragma: no cover
    main()
