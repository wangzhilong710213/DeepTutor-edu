"""IAE-02 验收测试：Layer 1 五路信号（各自独立、可 mock、可降级）。

验收标准：
- 五路信号可独立单元测试（mock 各数据源）
- 任一信号失败不影响整体流程（降级为 {}）
- 总超时生效（未完成的信号按 {} 处理）
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from deeptutor.core.context import UnifiedContext
from deeptutor.edu.db import EduDB
from deeptutor.edu.iae import layer1_signals
from deeptutor.edu.iae.kb_tagger import save_subject_anchors
from deeptutor.edu.iae.layer0_quality import SignalAvailability
from deeptutor.edu.iae.layer1_signals import (
    extract_all_signals,
    extract_kb_signal,
    extract_mastery_signal,
    extract_memory_l2_signal,
    extract_semantic_signal,
    extract_trace_graph_signal,
)
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.workspace_resolver import WorkspaceResolver


def _fake_embed(texts: list[str]) -> list[list[float]]:
    """Deterministic fake embedder: physics-ish → [1,0], math-ish → [0,1]."""
    out: list[list[float]] = []
    for text in texts:
        if any(word in text for word in ("物理", "牛顿", "力学")):
            out.append([1.0, 0.0])
        elif any(word in text for word in ("数学", "函数", "方程")):
            out.append([0.0, 1.0])
        else:
            out.append([0.5, 0.5])
    return out


@pytest.fixture
def storage(tmp_path: Path) -> EduStorage:
    return EduStorage(system_root=tmp_path)


@pytest.fixture
def resolver(tmp_path: Path) -> WorkspaceResolver:
    return WorkspaceResolver(base_data_dir=tmp_path)


def _seed_kb_map(storage: EduStorage) -> None:
    storage.save_json(
        storage.kb_subject_map_file,
        {
            "kb_phy": {"subject_id": "physics", "method": "hint", "updated_at": 0},
            "kb_math": {"subject_id": "math", "method": "hint", "updated_at": 0},
        },
    )


def _seed_anchors(storage: EduStorage) -> None:
    save_subject_anchors(storage, {"physics": [1.0, 0.0], "math": [0.0, 1.0]})


def _context(**metadata: object) -> UnifiedContext:
    return UnifiedContext(
        session_id="sess_1",
        user_message="牛顿第二定律的应用",
        knowledge_bases=["kb_phy"],
        metadata=dict(metadata),
    )


def _avail() -> SignalAvailability:
    return SignalAvailability(True, True, False, 24.0, 0, False)


# ── 独立信号 ───────────────────────────────────────────────────────────────


def test_kb_signal_maps_kbs_to_subjects(storage: EduStorage) -> None:
    _seed_kb_map(storage)
    context = _context()
    context.knowledge_bases = ["kb_phy", "kb_math"]
    assert extract_kb_signal(context, storage=storage) == {"physics": 0.5, "math": 0.5}

    context.knowledge_bases = ["kb_phy"]
    assert extract_kb_signal(context, storage=storage) == {"physics": 1.0}


def test_kb_signal_unknown_kb_ignored(storage: EduStorage) -> None:
    _seed_kb_map(storage)
    context = _context()
    context.knowledge_bases = ["kb_unknown"]
    assert extract_kb_signal(context, storage=storage) == {}


def test_semantic_signal_scores_query_against_anchors(storage: EduStorage) -> None:
    _seed_anchors(storage)
    context = _context()
    context.user_message = "牛顿第二定律 物理"
    scores = extract_semantic_signal(context, storage=storage, embed_fn=_fake_embed)
    assert scores == {"physics": 1.0}


def test_semantic_signal_without_anchors_degrades(storage: EduStorage) -> None:
    context = _context()
    assert extract_semantic_signal(context, storage=storage, embed_fn=_fake_embed) == {}


def test_semantic_signal_empty_message_skips_embedding(storage: EduStorage) -> None:
    """回归：空 user_message（如 /start）不得触发 embedding 网络调用。"""
    _seed_anchors(storage)
    context = _context()
    context.user_message = "   "

    def spy(texts: list[str]) -> list[list[float]]:  # pragma: no cover
        raise AssertionError("embedding must not be called for an empty message")

    assert extract_semantic_signal(context, storage=storage, embed_fn=spy) == {}


def test_memory_l2_signal_reads_whitelisted_surfaces(
    tmp_path: Path, storage: EduStorage, resolver: WorkspaceResolver
) -> None:
    _seed_anchors(storage)
    (tmp_path / "users" / "u_stu1" / "memory" / "L2").mkdir(parents=True)
    (tmp_path / "users" / "u_stu1" / "memory" / "L2" / "quiz.md").write_text(
        "数学测验错题", encoding="utf-8"
    )
    context = _context(student_uid="u_stu1")
    scores = extract_memory_l2_signal(context, resolver, storage=storage, embed_fn=_fake_embed)
    assert scores == {"math": 1.0}


def test_memory_l2_signal_missing_files_degrades(storage: EduStorage, resolver: WorkspaceResolver) -> None:
    context = _context(student_uid="u_stu1")
    assert extract_memory_l2_signal(context, resolver, storage=storage, embed_fn=_fake_embed) == {}


def test_mastery_signal_reads_progress_via_class_binding(
    tmp_path: Path, storage: EduStorage, resolver: WorkspaceResolver
) -> None:
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t_1", "张老师", ["physics"])
    edu_db.create_class(
        class_id="c_phy1",
        name="物理一班",
        subject_id="physics",
        teacher_uid="t_1",
        term="2026fall",
        kb_id="kb_physics_c_phy1",
    )
    progress_dir = tmp_path / "users" / "u_stu1" / "user" / "workspace" / "learning"
    progress_dir.mkdir(parents=True)
    (progress_dir / "mp_1.json").write_text(
        json.dumps(
            {
                "quiz_attempts": [{"is_correct": True}] * 20,
                "mastery_levels": {"kp1": 0.9, "kp2": 0.8},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    context = _context(student_uid="u_stu1", class_id="c_phy1", mastery_path_id="mp_1")
    scores = extract_mastery_signal(context, resolver, storage=storage, edu_db=edu_db)
    assert scores == {"physics": 1.0}  # activity=min(1, 20/20)=1.0


def test_mastery_signal_no_metadata_degrades(storage: EduStorage, resolver: WorkspaceResolver) -> None:
    context = _context()
    assert extract_mastery_signal(context, resolver, storage=storage) == {}


def test_trace_graph_signal_counts_kb_references(
    tmp_path: Path, storage: EduStorage, resolver: WorkspaceResolver
) -> None:
    _seed_kb_map(storage)
    trace_dir = tmp_path / "users" / "u_stu1" / "memory" / "trace" / "quiz"
    trace_dir.mkdir(parents=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    events = [
        {
            "id": f"quiz:ev_{i}",
            "ts": now_iso,
            "surface": "quiz",
            "kind": "turn",
            "payload": {"knowledge_bases": ["kb_phy", "kb_math"]},
            "session_id": None,
            "turn_id": None,
        }
        for i in range(3)
    ]
    (trace_dir / datetime.now(timezone.utc).strftime("%Y-%m-%d.jsonl")).write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
    )
    context = _context(student_uid="u_stu1")
    scores = extract_trace_graph_signal(context, resolver, storage=storage)
    # 3 个事件各引用 physics+math → 分布 0.5/0.5
    assert scores == {"physics": 0.5, "math": 0.5}


def test_trace_graph_signal_no_kb_map_degrades(
    storage: EduStorage, resolver: WorkspaceResolver
) -> None:
    context = _context(student_uid="u_stu1")
    assert extract_trace_graph_signal(context, resolver, storage=storage) == {}


# ── 并行入口：降级与超时 ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_all_signals_single_failure_degrades(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = EduStorage(system_root=tmp_path)
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    _seed_kb_map(storage)

    def boom(context: object, **kwargs: object) -> dict[str, float]:
        raise RuntimeError("kb signal source down")

    monkeypatch.setattr(layer1_signals, "extract_kb_signal", boom)
    signals = await extract_all_signals(_context(), _avail(), resolver, storage=storage)
    assert set(signals) == set(layer1_signals.SIGNAL_NAMES)
    assert signals["kb"] == {}
    # 其他信号不受影响
    assert isinstance(signals["semantic"], dict)


@pytest.mark.asyncio
async def test_all_signals_timeout_degrades_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = EduStorage(system_root=tmp_path)
    resolver = WorkspaceResolver(base_data_dir=tmp_path)

    def slow(context: object, **kwargs: object) -> dict[str, float]:
        time.sleep(0.5)
        return {"physics": 1.0}

    monkeypatch.setattr(layer1_signals, "extract_semantic_signal", slow)
    started = time.perf_counter()
    signals = await extract_all_signals(
        _context(), _avail(), resolver, storage=storage, timeout=0.01
    )
    elapsed = time.perf_counter() - started
    assert elapsed < 0.4
    assert signals["semantic"] == {}
    assert isinstance(signals["kb"], dict)


@pytest.mark.asyncio
async def test_all_signals_returns_all_five_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    storage = EduStorage(system_root=tmp_path)
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    _seed_kb_map(storage)
    signals = await extract_all_signals(
        _context(), _avail(), resolver, storage=storage, embed_fn=_fake_embed
    )
    assert set(signals) == set(layer1_signals.SIGNAL_NAMES)
    assert signals["kb"] == {"physics": 1.0}


@pytest.mark.asyncio
async def test_all_signals_timeout_does_not_wait_for_slow_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """回归：超时后不得再等待未完成线程（修复事件循环 60s 卡死）。

    此前实现 ``await gather(*pending)`` —— 慢信号线程（如 embedding
    网络调用）会把 ``extract_all_signals`` 的实际耗时拖到线程跑完。
    现在超时即返回，慢线程在后台自行结束。
    """
    storage = EduStorage(system_root=tmp_path)
    resolver = WorkspaceResolver(base_data_dir=tmp_path)

    def very_slow(context: object, **kwargs: object) -> dict[str, float]:
        time.sleep(5.0)
        return {"physics": 1.0}

    monkeypatch.setattr(layer1_signals, "extract_semantic_signal", very_slow)
    started = time.perf_counter()
    signals = await extract_all_signals(
        _context(), _avail(), resolver, storage=storage, timeout=0.05
    )
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"extract_all_signals waited {elapsed:.2f}s for a slow thread"
    assert signals["semantic"] == {}


def test_trace_event_older_than_24h_ignored(
    tmp_path: Path, storage: EduStorage, resolver: WorkspaceResolver
) -> None:
    """超过 24h 的轨迹不计入 trace_graph 信号。"""
    _seed_kb_map(storage)
    trace_dir = tmp_path / "users" / "u_stu1" / "memory" / "trace" / "quiz"
    trace_dir.mkdir(parents=True)
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    (trace_dir / datetime.now(timezone.utc).strftime("%Y-%m-%d.jsonl")).write_text(
        json.dumps(
            {
                "id": "quiz:old_1",
                "ts": old_ts,
                "surface": "quiz",
                "kind": "turn",
                "payload": {"knowledge_bases": ["kb_phy"]},
                "session_id": None,
                "turn_id": None,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    context = _context(student_uid="u_stu1")
    assert extract_trace_graph_signal(context, resolver, storage=storage) == {}
