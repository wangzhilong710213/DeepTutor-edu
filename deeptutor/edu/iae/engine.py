"""IAE-07 — IAEEngine（Layer 0~4 的统一入口）。

挂载点（任务书 6 节）：``deeptutor/runtime/`` 的 Orchestrator 构建
UnifiedContext 之后、能力层执行之前调用 :meth:`IAEEngine.attribute`。

流程：可用性快照 → 动态权重 → 五路信号（50ms 预算）→ 条件融合 →
三路决策 → append-only 落盘 → confirm 入队 → **乐观 KB 注入**（不等教师
确认，直接把推断学科的班级 KB 挂到本 turn 的上下文上）。

引擎是 best-effort 中间件：任何一步失败都降级为"无法归因"哨兵结果，
绝不中断主会话流程。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from deeptutor.core.context import UnifiedContext
from deeptutor.edu.db import EduDB
from deeptutor.edu.iae.kb_tagger import KBSubjectAutoTagger
from deeptutor.edu.iae.layer0_quality import SignalAvailability, compute_dynamic_weights
from deeptutor.edu.iae.layer1_signals import extract_all_signals
from deeptutor.edu.iae.layer2_fusion import conditional_fuse
from deeptutor.edu.iae.layer3_decision import (
    AttributionResult,
    enqueue_pending_confirmation,
    make_decision,
    record_attribution,
)
from deeptutor.edu.storage import DEFAULT_ENGINE_CONFIG, EduStorage
from deeptutor.edu.workspace_resolver import WorkspaceResolver

logger = logging.getLogger(__name__)


def _resolve_student_uid(context: UnifiedContext) -> str:
    """Student uid from context metadata, falling back to the request user."""
    metadata = context.metadata or {}
    uid = str(metadata.get("student_uid") or "")
    if uid:
        return uid
    from deeptutor.multi_user.context import get_current_user_or_none

    user = get_current_user_or_none()
    return user.id if user is not None else ""


def compute_signal_availability(
    context: UnifiedContext,
    resolver: WorkspaceResolver,
    storage: EduStorage,
    *,
    edu_db: EduDB | None = None,
    now_ts: float | None = None,
) -> SignalAvailability:
    """Build the Layer 0 availability snapshot from the turn context.

    Args:
        context: the turn's UnifiedContext.
        resolver: workspace resolver (for L2 freshness via file mtime).
        storage: edu storage (KB subject map).
        edu_db: class binding source (mastery_active comes from metadata only).
        now_ts: injectable "now" (tests).

    Returns:
        SignalAvailability. Student-account age is read from the multi_user
        identity store; unknown accounts are treated as NOT new (be permissive
        rather than dropping the personal signals).
    """
    import time as _time

    now = now_ts if now_ts is not None else _time.time()
    metadata = context.metadata or {}

    kb_names = list(context.knowledge_bases or [])
    kb_map = storage.load_kb_subject_map()
    mapped_subjects = {
        str(kb_map[name].get("subject_id") or "")
        for name in kb_names
        if isinstance(kb_map.get(name), dict) and kb_map[name].get("subject_id")
    }
    kb_present = bool(kb_names)
    kb_is_unique = bool(mapped_subjects) and len(mapped_subjects) == 1

    mp_id = str(metadata.get("mastery_path_id") or metadata.get("_mastery_path_id") or "")
    mastery_active = bool(mp_id)

    l2_freshness_h = 1e9
    uid = _resolve_student_uid(context)
    if uid:
        for surface in ("quiz", "notebook"):
            try:
                path = resolver.memory_l2_file(uid, surface)
            except PermissionError:
                continue
            try:
                if path.exists():
                    age_h = (now - path.stat().st_mtime) / 3600.0
                    l2_freshness_h = min(l2_freshness_h, max(0.0, age_h))
            except OSError:
                continue

    trace_count_24h = _count_traces_24h(uid, resolver)

    student_is_new = _student_is_new(uid, now)

    return SignalAvailability(
        kb_present=kb_present,
        kb_is_unique=kb_is_unique,
        mastery_active=mastery_active,
        l2_freshness_h=l2_freshness_h,
        trace_count_24h=trace_count_24h,
        student_is_new=student_is_new,
    )


def _count_traces_24h(uid: str, resolver: WorkspaceResolver) -> int:
    from datetime import datetime, timedelta, timezone

    from deeptutor.services.memory.paths import SURFACES, memory_path_service_override
    from deeptutor.services.memory.trace import count_since

    since = datetime.now(timezone.utc) - timedelta(hours=24)
    try:
        with memory_path_service_override(resolver.path_service_for(uid)):
            return sum(count_since(surface, since) for surface in SURFACES)
    except Exception:
        return 0


def _student_is_new(uid: str, now_ts: float) -> bool:
    """True when the account exists and is younger than 7 days."""
    from datetime import datetime, timezone

    from deeptutor.multi_user.identity import get_user_by_id

    record = get_user_by_id(uid)
    if record is None:
        return False
    _, user = record
    created_at = str(user.get("created_at") or "")
    try:
        created_ts = datetime.fromisoformat(created_at).timestamp()
    except ValueError:
        return False
    return (now_ts - created_ts) < 7 * 86400


def _signal_tops(signals: dict[str, dict[str, float]]) -> dict[str, str]:
    """Per-signal top subject, for feedback-driven weight calibration."""
    tops: dict[str, str] = {}
    for name, scores in signals.items():
        if scores:
            tops[name] = max(scores, key=scores.get)
    return tops


class IAEEngine:
    """Unified entry point for Layers 0~4 (attribution runtime).

    Args:
        storage: edu storage (defaults to the shared tree).
        edu_db: class/enrollment store (defaults to the shared tree).
        resolver: workspace path resolver (defaults to ``Path("data")``).
        embed_fn: embedding override (tests); None uses the shared client.
    """

    def __init__(
        self,
        storage: EduStorage | None = None,
        edu_db: EduDB | None = None,
        resolver: WorkspaceResolver | None = None,
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    ) -> None:
        self.storage = storage or EduStorage()
        self.edu_db = edu_db or EduDB(storage=self.storage)
        self.resolver = resolver or WorkspaceResolver(base_data_dir=Path("data"))
        self.embed_fn = embed_fn
        self.tagger = KBSubjectAutoTagger(storage=self.storage, embed_fn=embed_fn)

    def load_config(self) -> dict[str, Any]:
        """Engine config with defaults merged in (hot-read every attribution)."""
        return {**DEFAULT_ENGINE_CONFIG, **self.storage.load_engine_config()}

    async def attribute(self, context: UnifiedContext) -> AttributionResult:
        """Attribute one turn to a subject and inject the KB optimistically.

        Args:
            context: UnifiedContext built by the orchestrator. Student/class
                binding is read from ``context.metadata``
                (``student_uid`` / ``class_id`` / ``mastery_path_id``).

        Returns:
            AttributionResult (never raises — catastrophic failures degrade
            to the "no attribution" sentinel so the main loop is unaffected).
        """
        config = self.load_config()
        try:
            avail = compute_signal_availability(
                context, self.resolver, self.storage, edu_db=self.edu_db
            )
            weights = compute_dynamic_weights(avail)
            timeout_ms = float(config.get("signal_timeout_ms", 50))
            signals = await extract_all_signals(
                context,
                avail,
                self.resolver,
                storage=self.storage,
                edu_db=self.edu_db,
                embed_fn=self.embed_fn,
                timeout=timeout_ms / 1000.0,
            )
            fused = conditional_fuse(signals, weights)
            result = make_decision(fused, signals, self._context_dict(context), config)

            if result.subject_id:
                record_attribution(self.storage, result)
                if result.decision == "confirm":
                    summary = (context.user_message or "").strip()[:30]
                    enqueue_pending_confirmation(
                        self.storage,
                        result,
                        summary=summary,
                        signal_tops=_signal_tops(signals),
                    )
                self._inject_kb_optimistic(context, result)
            return result
        except Exception:
            logger.exception("IAE attribution failed; degrading to no-attribution")
            return self._no_attribution(context)

    # ── 乐观 KB 注入 ───────────────────────────────────────────────────────

    def _inject_kb_optimistic(self, context: UnifiedContext, result: AttributionResult) -> None:
        """Attach the inferred subject's class KB to this turn (best effort).

        Naming follows TEACHER-01: ``kb_{subject_id}_{class_id}``. Missing KBs
        are registered through the official ``deeptutor/knowledge/`` manager;
        the KB is appended to ``context.knowledge_bases`` so the upcoming
        capability turn resolves RAG against it — no teacher confirmation
        required (乐观注入).
        """
        class_id = str(context.metadata.get("class_id") or "")
        if not result.subject_id or not class_id:
            return
        # 班级必须真实存在于 edu.db 才允许建 KB —— 防止伪造/残留的
        # class_id 产生孤儿知识库（建班流程保证 Class 行先于 KB 落盘）。
        if self.edu_db.get_class(class_id) is None:
            return
        kb_name = f"kb_{result.subject_id}_{class_id}"
        try:
            from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
            from deeptutor.knowledge.manager import KnowledgeBaseManager

            from deeptutor.services.path_service import get_path_service

            manager = KnowledgeBaseManager(
                base_dir=str(get_path_service().get_knowledge_bases_root())
            )
            if manager.get_kb_entry(kb_name) is None:
                # register_knowledge_base 要求目录已存在：先建目录结构再登记
                KnowledgeBaseInitializer(
                    kb_name=kb_name, base_dir=str(manager.base_dir), rag_provider=None
                ).create_directory_structure()
                if manager.get_kb_entry(kb_name) is None:
                    manager.register_knowledge_base(
                        kb_name,
                        description=(
                            f"IAE optimistic KB for {result.subject_id} (class {class_id})"
                        ),
                    )
        except Exception:
            logger.warning("Optimistic KB registration failed for %s", kb_name, exc_info=True)
        if kb_name not in (context.knowledge_bases or []):
            context.knowledge_bases.append(kb_name)

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _context_dict(self, context: UnifiedContext) -> dict[str, Any]:
        metadata = context.metadata or {}
        kb_names = context.knowledge_bases or []
        return {
            "session_id": context.session_id,
            "student_uid": _resolve_student_uid(context),
            "class_id": metadata.get("class_id"),
            "kb_id": kb_names[0] if kb_names else None,
        }

    def _no_attribution(self, context: UnifiedContext) -> AttributionResult:
        ctx = self._context_dict(context)
        import time

        return AttributionResult(
            entry_id=f"attr_{int(time.time())}_none",
            session_id=str(ctx.get("session_id", "")),
            student_uid=str(ctx.get("student_uid", "")),
            class_id=ctx.get("class_id"),
            subject_id="",
            subject_scores={},
            confidence=0.0,
            decision="multi_label",
            method="",
            conflict=False,
            kb_injected=None,
            created_at=int(time.time()),
        )


_default_engine: IAEEngine | None = None


def get_iae_engine() -> IAEEngine:
    """Process-wide default engine (lazy singleton).

    Built on first use so the workspace resolver roots at the runtime data
    dir *at call time* (after the server chdir's to the runtime home).
    """
    global _default_engine
    if _default_engine is None:
        from deeptutor.runtime.home import get_runtime_data_root

        _default_engine = IAEEngine(
            resolver=WorkspaceResolver(base_data_dir=get_runtime_data_root())
        )
    return _default_engine


async def attribute_turn(context: UnifiedContext) -> dict[str, Any] | None:
    """IAE 运行时挂载点助手：归因一个 turn 并把结果写回 context.metadata。

    在 UnifiedContext 构建之后、能力层执行之前调用（挂载点见
    ``deeptutor/services/session/turn_runtime.py``）。Best-effort 中间件：
    任何失败都返回 None，绝不中断主会话流程。

    Args:
        context: the orchestrator-bound UnifiedContext. 乐观 KB 注入发生在
            ``attribute`` 内部（直接追加 ``context.knowledge_bases``）。

    Returns:
        The attribution dict written to ``context.metadata["iae_attribution"]``,
        or None when attribution is unavailable/failed.
    """
    try:
        result = await get_iae_engine().attribute(context)
        if not result.subject_id:
            return None
        payload = {
            "entry_id": result.entry_id,
            "subject_id": result.subject_id,
            "subject_scores": result.subject_scores,
            "confidence": result.confidence,
            "decision": result.decision,
            "method": result.method,
            "conflict": result.conflict,
            "kb_injected": result.kb_injected,
        }
        context.metadata["iae_attribution"] = payload
        return payload
    except Exception:
        logger.warning("IAE attribution skipped for this turn", exc_info=True)
        return None


__all__ = [
    "IAEEngine",
    "attribute_turn",
    "compute_signal_availability",
    "get_iae_engine",
]
