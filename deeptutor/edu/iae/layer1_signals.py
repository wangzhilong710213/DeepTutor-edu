"""IAE Layer 1 — 五路信号提取（并行，可独立降级）。

| 信号 | 数据来源 | 访问方式 |
|---|---|---|
| KB 信号 | session.knowledge_bases | 查 ``kb_subject_map.json`` |
| 语义嵌入信号 | embed(query) vs 学科锚点 | 复用 ``deeptutor/services/embedding/`` 客户端 |
| Memory L2 信号 | L2 摘要文件 | ``WorkspaceResolver.memory_l2_file()`` |
| Mastery 结构信号 | Mastery Path 进度 JSON | ``WorkspaceResolver.mastery_path_file()`` |
| TraceGraph 信号 | 近 24h L1 traces | ``deeptutor/services/memory/trace`` 接口 |

约束（任务书 IAE-02）：

* 任一信号失败降级为空 dict，不影响整体流程；
* 总超时预算默认 50ms（超时未完成的信号按空 dict 处理）；
* 不新建 embedding 模型实例 —— 复用共享客户端。
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Callable

from deeptutor.edu.iae.kb_tagger import cosine_similarity, load_subject_anchors
from deeptutor.edu.iae.layer0_quality import SignalAvailability
from deeptutor.edu.iae.layer2_fusion import normalize
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.workspace_resolver import L2_SURFACE_WHITELIST, WorkspaceResolver

logger = logging.getLogger(__name__)

EmbedFn = Callable[[list[str]], list[list[float]]]

SIGNAL_NAMES: tuple[str, ...] = ("kb", "semantic", "memory_l2", "mastery", "trace_graph")

# Layer 0~3 合计预算（任务书 P95 目标）；可由 engine 通过 config 覆盖。
DEFAULT_SIGNAL_TIMEOUT_SECONDS = 0.05

# 语义信号的 embedding 网络调用上限（秒）。远超 Layer 0~3 预算（50ms），
# 但把单次调用钉死在 3s 内——即使 embedding 端点不可达（httpx 默认 60s
# 超时），语义信号最多迟到 3s，不会成为主循环的 60s 卡点。
_EMBED_CALL_TIMEOUT_SECONDS = 3.0


def _default_embed_fn(texts: list[str]) -> list[list[float]]:
    from deeptutor.services.embedding import get_embedding_client

    return get_embedding_client().embed_sync(texts, timeout=_EMBED_CALL_TIMEOUT_SECONDS)


def _read_mastery_progress(
    resolver: WorkspaceResolver, uid: str, mp_id: str
) -> dict[str, Any] | None:
    """Read one path's progress dict read-only: V2 SQLite first, V1 JSON fallback.

    Mirrors ``WorkspaceDataService._read_progress`` data-source logic so the IAE
    mastery signal degrades identically when an account is on the V2 single-store
    layout (post v1.6.4) rather than legacy per-book JSON. Returns ``None`` when
    the progress is absent or unreadable.
    """
    import sqlite3

    db_path = resolver.mastery_store_db(uid)
    resolver.assert_no_l1_access(db_path)
    if db_path.exists():
        try:
            uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
            with sqlite3.connect(uri, uri=True) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT state_json FROM mastery_paths WHERE path_id = ?", (mp_id,)
                ).fetchone()
            if row is not None:
                data = json.loads(row["state_json"])
                return data if isinstance(data, dict) else None
        except (sqlite3.Error, OSError, json.JSONDecodeError):
            return None
    # V1 legacy per-book JSON (unmigrated accounts only).
    try:
        path = resolver.mastery_path_file(uid, mp_id)
    except ValueError:
        return None
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _student_uid(context: Any) -> str:
    metadata = getattr(context, "metadata", None) or {}
    return str(metadata.get("student_uid") or "")


def _anchor_scores(text: str, anchors: dict[str, list[float]], embed_fn: EmbedFn) -> dict[str, float]:
    """Embed *text* and score it against subject anchors (clamped ≥ 0).

    Short-circuits before touching the embedding client when there is
    nothing to embed or no anchor to compare against — a missing/empty
    anchors file must degrade to ``{}`` without a network call (the
    embedding endpoint may be down or slow; the semantic signal is only
    one of five).
    """
    if not text.strip() or not anchors:
        return {}
    try:
        vectors = embed_fn([text[:4000]])
    except Exception:
        logger.warning("Embedding failed in anchor scoring", exc_info=True)
        return {}
    vector = vectors[0] if vectors else []
    if not vector:
        return {}
    scores = {
        subject: max(0.0, cosine_similarity(vector, anchor))
        for subject, anchor in anchors.items()
    }
    return normalize({k: v for k, v in scores.items() if v > 0})


# ── 五路信号（各自独立、可独立 mock/降级） ────────────────────────────────


def extract_kb_signal(context: Any, *, storage: EduStorage | None = None) -> dict[str, float]:
    """Map session KBs to subjects via ``kb_subject_map.json``.

    Multiple KBs of different subjects produce a proportional distribution;
    KBs without a mapping are ignored.
    """
    kb_map = (storage or EduStorage()).load_kb_subject_map()
    counts: dict[str, float] = defaultdict(float)
    for kb_name in getattr(context, "knowledge_bases", None) or []:
        entry = kb_map.get(str(kb_name))
        subject = str(entry.get("subject_id") or "") if isinstance(entry, dict) else ""
        if subject:
            counts[subject] += 1.0
    total = sum(counts.values())
    return {subject: count / total for subject, count in counts.items()} if total > 0 else {}


def extract_semantic_signal(
    context: Any,
    *,
    storage: EduStorage | None = None,
    embed_fn: EmbedFn | None = None,
) -> dict[str, float]:
    """Score the user query against subject anchor vectors."""
    storage = storage or EduStorage()
    text = (getattr(context, "user_message", "") or "").strip()
    if not text:
        # 无用户文本（如 /start、system 消息）—— 不发起 embedding 网络调用
        return {}
    return _anchor_scores(text, load_subject_anchors(storage), embed_fn or _default_embed_fn)


def extract_memory_l2_signal(
    context: Any,
    resolver: WorkspaceResolver,
    *,
    storage: EduStorage | None = None,
    embed_fn: EmbedFn | None = None,
) -> dict[str, float]:
    """Score the student's whitelisted L2 summaries against subject anchors.

    Reads only the teacher-facing whitelist surfaces (``quiz``/``notebook``);
    any L1 access attempt is already blocked inside the resolver.
    """
    uid = _student_uid(context)
    storage = storage or EduStorage()
    if not uid:
        return {}
    parts: list[str] = []
    for surface in sorted(L2_SURFACE_WHITELIST):
        try:
            path = resolver.memory_l2_file(uid, surface)
        except (PermissionError, ValueError):
            continue
        try:
            if path.exists():
                parts.append(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    if not parts:
        return {}
    return _anchor_scores(
        "\n".join(parts), load_subject_anchors(storage), embed_fn or _default_embed_fn
    )


def extract_mastery_signal(
    context: Any,
    resolver: WorkspaceResolver,
    *,
    storage: EduStorage | None = None,
    edu_db: Any | None = None,
) -> dict[str, float]:
    """Derive a subject score from the Mastery Path progress JSON (read-only).

    Subject binding order: class record (``Class.subject_id``) → KB subject
    map. The score mixes attempt activity and average mastery level.
    """
    metadata = getattr(context, "metadata", None) or {}
    uid = str(metadata.get("student_uid") or "")
    mp_id = str(metadata.get("mastery_path_id") or metadata.get("_mastery_path_id") or "")
    if not uid or not mp_id:
        return {}
    data = _read_mastery_progress(resolver, uid, mp_id)
    if data is None:
        return {}

    attempts = len(data.get("quiz_attempts") or [])
    mastery_levels = data.get("mastery_levels") or {}
    activity = min(1.0, attempts / 20) if attempts else 0.0
    average_mastery = (
        sum(float(value) for value in mastery_levels.values()) / len(mastery_levels)
        if mastery_levels
        else 0.0
    )
    score = max(activity, average_mastery)
    if score <= 0:
        return {}

    subject = ""
    class_id = str(metadata.get("class_id") or "")
    if class_id and edu_db is not None:
        record = edu_db.get_class(class_id)
        subject = record.subject_id if record is not None else ""
    if not subject:
        kb_map = (storage or EduStorage()).load_kb_subject_map()
        for entry in kb_map.values():
            if isinstance(entry, dict) and entry.get("subject_id"):
                subject = str(entry["subject_id"])
                break
    return {subject: score} if subject else {}


def extract_trace_graph_signal(
    context: Any,
    resolver: WorkspaceResolver,
    *,
    storage: EduStorage | None = None,
) -> dict[str, float]:
    """Count 24h trace events referencing KBs, mapped to subjects.

    Uses the official ``deeptutor/services/memory/trace`` read API under the
    student's memory-path context (``memory_path_service_override``) — no
    direct file access, no L1 content ever leaves this function.
    """
    uid = _student_uid(context)
    if not uid:
        return {}
    kb_map = (storage or EduStorage()).load_kb_subject_map()
    if not kb_map:
        return {}

    from deeptutor.services.memory.paths import SURFACES, memory_path_service_override
    from deeptutor.services.memory.trace import iter_since

    since = datetime.now(timezone.utc) - timedelta(hours=24)
    counts: dict[str, float] = defaultdict(float)
    try:
        with memory_path_service_override(resolver.path_service_for(uid)):
            for surface in SURFACES:
                for event in iter_since(surface, since):
                    payload = event.payload or {}
                    for kb_name in payload.get("knowledge_bases") or []:
                        entry = kb_map.get(str(kb_name))
                        subject = (
                            str(entry.get("subject_id") or "")
                            if isinstance(entry, dict)
                            else ""
                        )
                        if subject:
                            counts[subject] += 1.0
    except Exception:
        logger.warning("trace_graph signal failed for uid=%s", uid, exc_info=True)
        return {}
    total = sum(counts.values())
    return {subject: count / total for subject, count in counts.items()} if total > 0 else {}


# ── 并行入口 ──────────────────────────────────────────────────────────────


async def extract_all_signals(
    context: Any,  # UnifiedContext (deeptutor/core/context.py)
    avail: SignalAvailability,
    resolver: WorkspaceResolver,
    *,
    storage: EduStorage | None = None,
    edu_db: Any | None = None,
    embed_fn: EmbedFn | None = None,
    timeout: float | None = None,
) -> dict[str, dict[str, float]]:
    """Extract the five signals in parallel with graceful degradation.

    Each extractor runs in a worker thread; any failure or timeout degrades
    that signal to an empty dict without affecting the others.

    Args:
        context: the turn's UnifiedContext.
        avail: Layer 0 availability snapshot (kept in the signature per the
            task contract; the individual extractors degrade on their own).
        resolver: workspace path resolver.
        storage: edu storage override (tests).
        edu_db: EduDB override (tests).
        embed_fn: embedding override (tests).
        timeout: total budget in seconds (default 50ms).

    Returns:
        ``{signal_name: {subject_id: score}}`` for all five signal names.
    """
    extractors = (
        lambda: extract_kb_signal(context, storage=storage),
        lambda: extract_semantic_signal(context, storage=storage, embed_fn=embed_fn),
        lambda: extract_memory_l2_signal(
            context, resolver, storage=storage, embed_fn=embed_fn
        ),
        lambda: extract_mastery_signal(context, resolver, storage=storage, edu_db=edu_db),
        lambda: extract_trace_graph_signal(context, resolver, storage=storage),
    )
    tasks = [asyncio.ensure_future(asyncio.to_thread(fn)) for fn in extractors]
    budget = timeout if timeout is not None else DEFAULT_SIGNAL_TIMEOUT_SECONDS
    done, _pending = await asyncio.wait(tasks, timeout=budget)

    # Note: ``task.cancel()`` only marks a Task for cancellation — a worker
    # thread already running inside ``asyncio.to_thread`` keeps executing.
    # Waiting for those threads here (``await gather(*pending)``) would
    # defeat the budget entirely when the embedder stalls (e.g. an unreachable
    # embedding endpoint with a long httpx timeout). Timeout-degraded signals
    # are reported as empty dicts; the orphan threads finish on their own
    # (they hold no shared state) and are dropped when the interpreter exits.

    results: dict[str, dict[str, float]] = {}
    for name, task in zip(SIGNAL_NAMES, tasks):
        if task in done and not task.cancelled():
            try:
                value = task.result()
                results[name] = value if isinstance(value, dict) else {}
            except Exception:
                results[name] = {}
        else:
            results[name] = {}
    return results


__all__ = [
    "DEFAULT_SIGNAL_TIMEOUT_SECONDS",
    "SIGNAL_NAMES",
    "extract_all_signals",
    "extract_kb_signal",
    "extract_mastery_signal",
    "extract_memory_l2_signal",
    "extract_semantic_signal",
    "extract_trace_graph_signal",
]
