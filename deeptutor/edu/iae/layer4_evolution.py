"""IAE Layer 4 — 自进化引擎。

三条反馈闭环（任务书 IAE-05）：

* **即时传播**：教师纠正一条归因后，同步（< 200ms）为语义/同源相似的
  待确认条目预填建议学科；
* **权重校准**：每累积 20 条 feedback 异步触发，按各信号正确率 Softmax
  重算权重，热更新 ``engine_config.json``（无需重启）；
* **追溯重分类**：对近 N 天低置信度记录用最新配置重跑决策，**不覆盖**
  auto_tag / teacher_confirmed 条目。

所有 feedback append-only 写入 ``attribution_feedback.jsonl``。
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from deeptutor.edu.iae.kb_tagger import cosine_similarity
from deeptutor.edu.storage import DEFAULT_ENGINE_CONFIG, EduStorage

logger = logging.getLogger(__name__)

EmbedFn = Callable[[list[str]], list[list[float]]]

# 教师纠正动作（与 IAEConfirmAudit.action 枚举一致）
ACTION_CONFIRM = "confirm"
ACTION_CORRECT = "correct"
ACTION_MARK_CROSS = "mark_cross"

# 即时传播的语义相似阈值
_PROPAGATION_SIMILARITY_THRESHOLD = 0.7


@dataclass(frozen=True, slots=True)
class TeacherFeedback:
    """One teacher action on a pending attribution (IAE queue callback)."""

    conf_id: str
    teacher_uid: str
    action: str  # "confirm" | "correct" | "mark_cross"
    original_subject: str = ""
    final_subject: str = ""
    # 各信号当时给出的首选学科（来自 pending 卡片的 signal_tops），
    # 供权重校准统计每个信号的正确率。
    signal_tops: dict[str, str] = field(default_factory=dict)
    ts: int = field(default_factory=lambda: int(time.time()))


class SelfEvolutionEngine:
    """Feedback-driven evolution of the attribution engine.

    Args:
        storage: edu storage (defaults to the shared tree).
        embed_fn: embedding callable for similarity propagation; defaults to
            the shared ``deeptutor.services.embedding`` client.
    """

    def __init__(self, storage: EduStorage | None = None, embed_fn: EmbedFn | None = None) -> None:
        self._storage = storage or EduStorage()
        self._embed_fn = embed_fn

    # ── 即时传播 ───────────────────────────────────────────────────────────

    def on_teacher_feedback(self, feedback: TeacherFeedback) -> None:
        """Record feedback; synchronously propagate corrections (< 200ms).

        Propagation: pending cards whose suggested subject matches the
        corrected entry's original subject get the corrected subject
        pre-filled. When an embedder is available, only semantically similar
        cards (cosine ≥ 0.7 against the corrected card's summary) are touched;
        otherwise all same-subject cards are pre-filled.

        After appending the feedback, weight calibration fires asynchronously
        once the accumulated count reaches ``weight_calibration_trigger``.
        """
        self._storage.append_feedback(
            {
                "conf_id": feedback.conf_id,
                "teacher_uid": feedback.teacher_uid,
                "action": feedback.action,
                "original_subject": feedback.original_subject,
                "final_subject": feedback.final_subject,
                "signal_tops": feedback.signal_tops,
                "ts": feedback.ts,
            }
        )

        if feedback.action == ACTION_CORRECT and feedback.final_subject:
            self._propagate_correction(feedback)

        count = self.feedback_count()
        if count and count % DEFAULT_ENGINE_CONFIG["weight_calibration_trigger"] == 0:
            threading.Thread(target=self.run_weight_calibration, daemon=True).start()

    def _propagate_correction(self, feedback: TeacherFeedback) -> None:
        """Pre-fill the corrected subject onto the corrected card and its kin.

        The corrected card itself always receives ``final_subject``. Other
        pending cards with the same original subject are pre-filled too —
        semantically filtered when an embedder was explicitly provided, else
        propagated outright. Hot path: never loads the default embedding
        client (network latency would blow the 200ms budget); embed only when
        the caller injected an embedder.
        """
        pending = self._storage.load_pending_confirmations()
        reference = ""
        for card in pending:
            if isinstance(card, dict) and card.get("conf_id") == feedback.conf_id:
                reference = str(card.get("summary") or "")
                break

        def _similar(a: str, b: str) -> float:
            if self._embed_fn is None or not a or not b or not reference:
                return 1.0  # 无注入 embedder / 无文本：同源学科传播
            try:
                vectors = self._embed_fn([a[:200], b[:200]])
                return cosine_similarity(vectors[0], vectors[1])
            except Exception:
                return 1.0

        changed = False
        for card in pending:
            if not isinstance(card, dict) or card.get("status") != "pending":
                continue
            if card.get("conf_id") == feedback.conf_id:
                # 被纠正的卡片本身：无条件更新为最终学科
                card["suggested_subject"] = feedback.final_subject
                card["prefilled_by"] = feedback.teacher_uid
                changed = True
                continue
            if card.get("suggested_subject") != feedback.original_subject:
                continue
            sim = _similar(str(card.get("summary") or ""), reference)
            if sim >= _PROPAGATION_SIMILARITY_THRESHOLD:
                card["suggested_subject"] = feedback.final_subject
                card["prefilled_by"] = feedback.teacher_uid
                changed = True

        if changed:
            self._storage.save_json(self._storage.pending_confirmations_file, pending)

    # ── 权重校准 ───────────────────────────────────────────────────────────

    def feedback_count(self) -> int:
        """Number of feedback records accumulated so far."""
        path = self._storage.attribution_feedback_file
        if not path.exists():
            return 0
        try:
            return sum(1 for _ in path.open("r", encoding="utf-8"))
        except OSError:
            return 0

    def run_weight_calibration(self) -> None:
        """Recalibrate signal weights from feedback accuracy (softmax).

        Reads all feedback records, computes per-signal accuracy (how often a
        signal's top subject matched the final subject), and hot-updates
        ``engine_config.json`` → takes effect on the very next attribution
        without restart. Signals never present in feedback keep their
        current weight.
        """
        feedback = self._load_feedback()
        if not feedback:
            return

        stats: dict[str, tuple[float, float]] = {}  # signal -> (hits, total)
        for record in feedback:
            final = record.get("final_subject") or record.get("original_subject") or ""
            signal_tops = record.get("signal_tops") or {}
            if not final or not isinstance(signal_tops, dict):
                continue
            for signal, top in signal_tops.items():
                if not top:
                    continue
                hits, total = stats.get(signal, (0.0, 0.0))
                stats[signal] = (hits + (1.0 if top == final else 0.0), total + 1.0)

        if not stats:
            return
        accuracies = {
            signal: (hits / total if total > 0 else 0.0)
            for signal, (hits, total) in stats.items()
        }
        # Softmax 重算参与校准信号的相对权重
        exp_values = {signal: math.exp(value) for signal, value in accuracies.items()}
        softmax_sum = sum(exp_values.values())
        softmax_weights = {signal: value / softmax_sum for signal, value in exp_values.items()}

        config = {**DEFAULT_ENGINE_CONFIG, **self._storage.load_engine_config()}
        weights = dict(config.get("signal_weights_default") or {})
        weights.update(softmax_weights)
        config["signal_weights_default"] = weights
        config["updated_at"] = int(time.time())
        self._storage.save_engine_config(config)
        logger.info("IAE weights recalibrated: %s", weights)

    # ── 追溯重分类 ─────────────────────────────────────────────────────────

    def run_retroactive_reclassify(self, since_days: int = 30) -> int:
        """Re-decide recent low-confidence attributions under current config.

        Only entries that are NOT ``auto_tag`` and NOT teacher-confirmed are
        eligible; each re-decision is appended as a new line to the
        append-only index (original lines are never rewritten).

        Args:
            since_days: lookback window in days.

        Returns:
            Number of reclassified entries.
        """
        config = {**DEFAULT_ENGINE_CONFIG, **self._storage.load_engine_config()}
        cutoff = int(time.time()) - since_days * 86400
        reclassified = 0
        for record in self._load_index():
            if not isinstance(record, dict):
                continue
            if int(record.get("created_at") or 0) < cutoff:
                continue
            if record.get("decision") == "auto_tag":
                continue
            if record.get("teacher_confirmed"):
                continue
            scores = record.get("subject_scores") or {}
            if not scores:
                continue
            new_decision, new_confidence = _redecide(scores, record.get("conflict", False), config)
            if new_decision == record.get("decision") and abs(
                new_confidence - float(record.get("confidence") or 0.0)
            ) < 1e-6:
                continue
            updated = dict(record)
            updated["decision"] = new_decision
            updated["confidence"] = new_confidence
            updated["updated_at"] = int(time.time())
            self._storage.append_attribution(updated)
            reclassified += 1
        return reclassified

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _load_feedback(self) -> list[dict[str, Any]]:
        path = self._storage.attribution_feedback_file
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        try:
            for line in path.open("r", encoding="utf-8"):
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    records.append(value)
        except OSError:
            return []
        return records

    def _load_index(self) -> list[dict[str, Any]]:
        path = self._storage.attribution_index_file
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        try:
            for line in path.open("r", encoding="utf-8"):
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    records.append(value)
        except OSError:
            return []
        return records


def _default_embed_fn() -> EmbedFn:
    from deeptutor.services.embedding import get_embedding_client

    return get_embedding_client().embed_sync


def _redecide(
    subject_scores: dict[str, float],
    conflict: bool,
    config: dict[str, Any],
) -> tuple[str, float]:
    """Re-derive (decision, confidence) from stored scores + current config.

    Consistency bonus needs per-signal tops that are not persisted in the
    index, so retroactive re-decision uses top-score + conflict penalty only.
    """
    if not subject_scores:
        return "multi_label", 0.0
    top_subj = max(subject_scores, key=subject_scores.get)
    top_score = subject_scores[top_subj]
    penalty = config["conflict_penalty"] if conflict else 0
    adjusted = min(1.0, max(0.0, top_score + penalty))
    if adjusted >= config["auto_tag_threshold"]:
        return "auto_tag", adjusted
    if adjusted >= config["confirm_threshold"]:
        return "confirm", adjusted
    return "multi_label", adjusted


__all__ = [
    "ACTION_CONFIRM",
    "ACTION_CORRECT",
    "ACTION_MARK_CROSS",
    "SelfEvolutionEngine",
    "TeacherFeedback",
]
