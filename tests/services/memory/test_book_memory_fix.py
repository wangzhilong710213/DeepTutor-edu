"""Regression tests for the R1 (meta debt guard) + R2 (book activity) fixes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from deeptutor.services.memory import paths as paths_mod
from deeptutor.services.memory.consolidator.modes import update as update_mod
from deeptutor.services.memory.snapshot import adapters as adapters_mod
from deeptutor.services.memory.snapshot.entity import Entity


# ── helpers ───────────────────────────────────────────────────────────


def _entity(eid: str, content: str = "x") -> Entity:
    return Entity(
        id=eid,
        label=f"entry {eid}",
        ts="2026-05-19T00:00:00Z",
        content=content,
        metadata={},
        fingerprint="fp",
    )


@pytest.fixture()
def memory_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths_mod, "memory_root", lambda: tmp_path)
    (tmp_path / "L2").mkdir(parents=True, exist_ok=True)
    (tmp_path / "L3").mkdir(parents=True, exist_ok=True)
    (tmp_path / "trace").mkdir(parents=True, exist_ok=True)
    yield tmp_path


def _l2_settings():
    from deeptutor.services.memory.settings import (
        ChunkingSettings,
        DedupSettings,
        MemorySettings,
        ReferenceSettings,
    )

    return MemorySettings(
        chunking=ChunkingSettings(min_chunk_chars=200, max_chunk_chars=400, overlap_ratio=0.0),
        dedup=DedupSettings(auto_after_update=False),
        reference=ReferenceSettings(enforce_required=False),
    )


# ── R1: L2 no_new_input must not lock in unconsumed debt ────────────


@pytest.mark.asyncio
async def test_l2_no_new_input_does_not_pin_unconsumed_debt(memory_dir, monkeypatch):
    """A prior 0-fact run left entity A in seen-entity state; a new entity B
    arrives and its LLM call yields 0 facts. The no_new_input early-exit
    path must NOT advance the cursor to pin B — B stays retryable."""
    # Simulate: prior run consumed A successfully (A in meta).
    from deeptutor.services.memory.consolidator.meta import save_l2_meta

    save_l2_meta("chat", seen_entity_refs={"chat:OLD"})

    entities = [_entity("OLD"), _entity("NEW")]
    monkeypatch.setattr(
        "deeptutor.services.memory.consolidator.modes.update.snap.read_snapshot",
        lambda surface: entities,
    )

    # First round: OLD is seen, NEW is new → LLM called, returns 0 facts.
    with (
        patch(
            "deeptutor.services.memory.consolidator.modes.update.call_llm",
            side_effect=lambda **kw: json.dumps({"facts": []}),
        ),
        patch.object(update_mod, "load_memory_settings", return_value=_l2_settings()),
    ):
        r1 = await update_mod.run_update("L2", "chat", language="en")
    assert r1.facts_added == 0
    # R1 guard: NEW must NOT be pinned into meta.
    meta = json.loads((memory_dir / "L2" / "chat.meta.json").read_text(encoding="utf-8"))
    assert "chat:NEW" not in meta["seen_entity_refs"]
    assert "chat:OLD" in meta["seen_entity_refs"]

    # Second round: still one new entity → LLM called again (no early exit).
    with (
        patch(
            "deeptutor.services.memory.consolidator.modes.update.call_llm",
            side_effect=lambda **kw: json.dumps({"facts": []}),
        ),
        patch.object(update_mod, "load_memory_settings", return_value=_l2_settings()),
    ):
        r2 = await update_mod.run_update("L2", "chat", language="en")
    assert r2.no_new_input is False
    meta = json.loads((memory_dir / "L2" / "chat.meta.json").read_text(encoding="utf-8"))
    assert "chat:NEW" not in meta["seen_entity_refs"]


@pytest.mark.asyncio
async def test_l2_no_new_input_idempotent_when_no_debt(memory_dir, monkeypatch):
    """When all entities are already consumed, the no_new_input path still
    persists a fresh meta (last_update_at refreshes) — regression guard for
    the idempotent case the guard must NOT break."""
    from deeptutor.services.memory.consolidator.meta import save_l2_meta

    save_l2_meta("chat", seen_entity_refs={"chat:A"})
    entities = [_entity("A")]
    monkeypatch.setattr(
        "deeptutor.services.memory.consolidator.modes.update.snap.read_snapshot",
        lambda surface: entities,
    )
    with (
        patch.object(update_mod, "load_memory_settings", return_value=_l2_settings()),
    ):
        r = await update_mod.run_update("L2", "chat", language="en")
    assert r.no_new_input is True
    # meta still persisted with the full cursor (no debt → guard passes).
    meta = json.loads((memory_dir / "L2" / "chat.meta.json").read_text(encoding="utf-8"))
    assert "chat:A" in meta["seen_entity_refs"]


# ── R2: read_book_entities reads progress.json ──────────────────────


def _make_book(
    root: Path,
    book_id: str = "bk_1",
    *,
    progress: dict | None = None,
    chapters: list[dict] | None = None,
) -> Path:
    """Write a minimal book under *root*/user/workspace/book.

    ``root`` is the ``workspace_root`` passed to ``PathService``; it resolves
    to ``root/user/workspace/book``.
    """
    book_dir = root / "user" / "workspace" / "book" / f"book_{book_id}"
    book_dir.mkdir(parents=True, exist_ok=True)
    (book_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": book_id,
                "title": "Sample Book",
                "description": "A book",
                "status": "ready",
                "page_count": 2,
                "chapter_count": 1,
                "created_at": 1000.0,
                "updated_at": 2000.0,
            }
        ),
        encoding="utf-8",
    )
    (book_dir / "spine.json").write_text(
        json.dumps(
            {
                "book_id": book_id,
                "chapters": chapters
                or [
                    {"id": "ch_1", "title": "Ch 1", "page_ids": ["pg_1", "pg_2"]}
                ],
                "version": 1,
                "updated_at": 2000.0,
            }
        ),
        encoding="utf-8",
    )
    pages_dir = book_dir / "pages"
    pages_dir.mkdir(exist_ok=True)
    for pid in ("pg_1", "pg_2"):
        (pages_dir / f"{pid}.json").write_text(
            json.dumps({"id": pid, "title": f"Page {pid}", "blocks": []}),
            encoding="utf-8",
        )
    if progress is not None:
        (book_dir / "progress.json").write_text(
            json.dumps(progress), encoding="utf-8"
        )
    return root


def test_book_entity_includes_quiz_attempts_and_progress(tmp_path, monkeypatch):
    from deeptutor.services.path_service import PathService

    root = tmp_path / "data"
    _make_book(
        root,
        progress={
            "book_id": "bk_1",
            "visited_page_ids": ["pg_1"],
            "bookmarked_page_ids": ["pg_2"],
            "quiz_attempts": [
                {
                    "block_id": "blk_x",
                    "page_id": "pg_1",
                    "question_id": "q_1",
                    "user_answer": "C",
                    "is_correct": False,
                    "timestamp": 100.0,
                },
                {
                    "block_id": "blk_x",
                    "page_id": "pg_1",
                    "question_id": "q_2",
                    "user_answer": "B",
                    "is_correct": True,
                    "timestamp": 200.0,
                },
            ],
            "weak_chapters": ["ch_1"],
            "score": 1,
        },
    )
    monkeypatch.setattr(
        adapters_mod,
        "get_path_service",
        lambda: PathService(workspace_root=root),
    )
    ents = adapters_mod.read_book_entities()
    assert len(ents) == 1
    e = ents[0]
    assert "## Quiz attempts" in e.content
    assert "q_1 (blk_x): answered C, wrong" in e.content
    assert "q_2 (blk_x): answered B, correct" in e.content
    assert "## Reading" in e.content
    assert "bookmarked: ['pg_2']" in e.content
    assert e.metadata["quiz_attempt_count"] == 2
    assert e.metadata["bookmarked"] == 1
    assert e.metadata["weak_chapters"] == 1
    # fingerprint reflects activity
    assert e.fingerprint


def test_book_fingerprint_changes_with_quiz_activity(tmp_path, monkeypatch):
    from deeptutor.services.path_service import PathService

    root = tmp_path / "data"
    progress_v1 = {
        "book_id": "bk_1",
        "quiz_attempts": [
            {
                "block_id": "blk_x",
                "page_id": "pg_1",
                "question_id": "q_1",
                "user_answer": "C",
                "is_correct": False,
                "timestamp": 100.0,
            }
        ],
    }
    _make_book(root, progress=progress_v1)
    monkeypatch.setattr(
        adapters_mod,
        "get_path_service",
        lambda: PathService(workspace_root=root),
    )
    fp_v1 = adapters_mod.read_book_entities()[0].fingerprint

    progress_v2 = json.loads(json.dumps(progress_v1))
    progress_v2["quiz_attempts"].append(
        {
            "block_id": "blk_x",
            "page_id": "pg_1",
            "question_id": "q_1",
            "user_answer": "B",
            "is_correct": True,
            "timestamp": 200.0,
        }
    )
    _make_book(root, progress=progress_v2)
    fp_v2 = adapters_mod.read_book_entities()[0].fingerprint
    assert fp_v1 != fp_v2


def test_book_fingerprint_stable_without_progress(tmp_path, monkeypatch):
    from deeptutor.services.path_service import PathService

    root = tmp_path / "data"
    _make_book(root)  # no progress.json
    monkeypatch.setattr(
        adapters_mod,
        "get_path_service",
        lambda: PathService(workspace_root=root),
    )
    fp = adapters_mod.read_book_entities()[0].fingerprint
    assert fp  # still has a stable fingerprint even with no activity
