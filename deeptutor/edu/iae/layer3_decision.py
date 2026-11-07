"""IAE Layer 3 — 三路决策。

将 Layer 2 的融合分数转化为可执行的归因决策：

* ``auto_tag``   — 置信度 ≥ ``auto_tag_threshold``，直接打标；
* ``confirm``    — 置信度 ≥ ``confirm_threshold``，写入教师待确认队列；
* ``multi_label``— 低于确认阈值，多学科共标签处理。

一致性奖励 / 冲突惩罚 / 阈值全部从 ``engine_config.json`` 读取
（热更新，不硬编码）。归因结果 append-only 写入 ``attribution_index.jsonl``；
``confirm`` 决策同时追加到 ``pending_confirmations.json``。

铁律②：``AttributionResult`` 恒携带 ``subject_id + confidence + method``。
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any
from uuid import uuid4

from deeptutor.edu.storage import EduStorage

# 决策类型
DECISION_AUTO_TAG = "auto_tag"
DECISION_CONFIRM = "confirm"
DECISION_MULTI_LABEL = "multi_label"


@dataclass(frozen=True, slots=True)
class AttributionResult:
    """一次学科归因的完整结果（可序列化写入 index）。"""

    entry_id: str
    session_id: str
    student_uid: str
    class_id: str | None
    subject_id: str
    subject_scores: dict[str, float]
    confidence: float
    decision: str  # "auto_tag" | "confirm" | "multi_label"
    method: str  # 参与的信号名（如 "kb+semantic+trace_graph"）
    conflict: bool
    kb_injected: str | None
    created_at: int
    teacher_confirmed: str | None = None  # 教师确认后的最终学科（附录 14.3）
    updated_at: int = 0

    def __post_init__(self) -> None:
        # 铁律②：真实归因必须携带 subject_id + confidence + method。
        # 唯一的例外是"无法归因"哨兵（subject_id/method 均为空、
        # decision=multi_label），供引擎在信号全部缺失时安全降级。
        if self.subject_id and not self.method:
            raise ValueError("AttributionResult.method must not be empty when subject_id is set")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_decision(
    fused: dict[str, float],
    signals: dict[str, dict[str, float]],
    context: dict[str, Any],
    engine_config: dict[str, Any],
) -> AttributionResult:
    """Compute the three-way decision from fused scores (pure, no disk I/O).

    Args:
        fused: Layer 2 output; may contain ``__conflict__`` meta field.
        signals: raw Layer 1 signals (used for ``method`` and consistency bonus).
        context: dict with ``session_id`` / ``student_uid`` / ``class_id`` /
            ``kb_id`` (populated by the engine from UnifiedContext).
        engine_config: config dict from ``engine_config.json``.

    Returns:
        AttributionResult with decision and adjusted confidence. Empty fused
        scores (no usable signal) yield ``multi_label`` with confidence 0 and
        an empty subject id — callers must treat it as "no attribution".
    """
    fused = dict(fused)  # 防御性拷贝：不修改调用方传入的 dict
    conflict = bool(fused.pop("__conflict__", False))

    if not fused:
        return AttributionResult(
            entry_id=f"attr_{int(time.time())}_{uuid4().hex[:6]}",
            session_id=str(context.get("session_id", "")),
            student_uid=str(context.get("student_uid", "")),
            class_id=context.get("class_id"),
            subject_id="",
            subject_scores={},
            confidence=0.0,
            decision=DECISION_MULTI_LABEL,
            method="",
            conflict=False,
            kb_injected=context.get("kb_id"),
            created_at=int(time.time()),
        )

    top_subj = max(fused, key=fused.get)
    top_score = fused[top_subj]

    # 一致性奖励：多少个有效信号的首选学科与融合结果一致
    consistent = sum(
        1 for sig in signals.values() if sig and max(sig, key=sig.get) == top_subj
    )
    bonus = (
        engine_config["consistency_bonus_3"]
        if consistent >= 3
        else engine_config["consistency_bonus_2"]
        if consistent == 2
        else 0
    )
    penalty = engine_config["conflict_penalty"] if conflict else 0
    adj_conf = min(1.0, max(0.0, top_score + bonus + penalty))

    if adj_conf >= engine_config["auto_tag_threshold"]:
        decision = DECISION_AUTO_TAG
    elif adj_conf >= engine_config["confirm_threshold"]:
        decision = DECISION_CONFIRM
    else:
        decision = DECISION_MULTI_LABEL

    method = "+".join(key for key, value in signals.items() if value)

    return AttributionResult(
        entry_id=f"attr_{int(time.time())}_{uuid4().hex[:6]}",
        session_id=str(context.get("session_id", "")),
        student_uid=str(context.get("student_uid", "")),
        class_id=context.get("class_id"),
        subject_id=top_subj,
        subject_scores=dict(fused),
        confidence=adj_conf,
        decision=decision,
        method=method,
        conflict=conflict,
        kb_injected=context.get("kb_id"),
        created_at=int(time.time()),
    )


def record_attribution(storage: EduStorage, result: AttributionResult) -> None:
    """Append one attribution result to ``attribution_index.jsonl``.

    The index is append-only: historical records are never rewritten, so the
    audit trail survives any later teacher correction.
    """
    payload = result.to_dict()
    payload["updated_at"] = payload["updated_at"] or payload["created_at"]
    storage.append_attribution(payload)


def enqueue_pending_confirmation(
    storage: EduStorage,
    result: AttributionResult,
    *,
    summary: str = "",
    signal_tops: dict[str, str] | None = None,
) -> None:
    """Append a ``confirm``-decision card to the teacher confirmation queue.

    ``summary`` is a short (≤ 30 字) session snippet — never L1 raw dialogue.
    ``signal_tops`` records each signal's top subject at attribution time so
    Layer 4 weight calibration can score per-signal accuracy. The card carries
    a fresh ``conf_id`` so IAE-07/teacher flows can address it.
    """
    pending = storage.load_pending_confirmations()
    card = {
        "conf_id": f"conf_{result.entry_id}",
        "entry_id": result.entry_id,
        "student_uid": result.student_uid,
        "class_id": result.class_id,
        "suggested_subject": result.subject_id,
        "subject_scores": result.subject_scores,
        "confidence": result.confidence,
        "conflict": result.conflict,
        "summary": summary[:30],
        "signal_tops": dict(signal_tops or {}),
        "status": "pending",
        "created_at": result.created_at,
    }
    pending.append(card)
    storage.save_json(storage.pending_confirmations_file, pending)


__all__ = [
    "AttributionResult",
    "enqueue_pending_confirmation",
    "make_decision",
    "record_attribution",
]
