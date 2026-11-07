"""TEACHER-07 — IAEQueue（归因确认队列）。

教师对 IAE 待确认归因执行 confirm / correct / mark_cross：

* 每次操作写入 ``IAEConfirmAudit`` 表（不可删除）；
* ``correct`` 同步触发 ``SelfEvolutionEngine.on_teacher_feedback()``；
* ``get_stats`` 返回本周确认数与准确率（教师控制台展示用）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from deeptutor.edu.db import EduDB
from deeptutor.edu.iae.layer4_evolution import SelfEvolutionEngine, TeacherFeedback
from deeptutor.edu.storage import EduStorage

# 待确认卡片的终态
_CARD_STATUS_DONE = "done"
_CARD_STATUS_CROSS = "mark_cross"


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    """教师视图的待确认归因卡片。"""

    conf_id: str
    class_id: str
    student_uid: str
    suggested_subject: str
    confidence: float
    conflict: bool
    summary: str
    status: str
    signal_tops: dict[str, str]


@dataclass(frozen=True, slots=True)
class IAEStats:
    """本周 IAE 确认统计。"""

    week_confirmed: int  # 本周已处理的确认数（confirm+correct+mark_cross）
    accuracy: float  # confirm / total（0 当无处理）


class IAEQueue:
    """Teacher-facing confirmation queue over IAE pending cards."""

    def __init__(
        self,
        edu_db: EduDB,
        storage: EduStorage | None = None,
        evolution: SelfEvolutionEngine | None = None,
    ) -> None:
        self.edu_db = edu_db
        self.storage = storage or EduStorage()
        self.evolution = evolution or SelfEvolutionEngine(storage=self.storage)

    # ── 查询 ───────────────────────────────────────────────────────────────

    def list_pending(self, teacher_uid: str, class_id: str) -> list[PendingConfirmation]:
        """Pending cards of a class the teacher owns (跨班级抛 PermissionError)."""
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        cards = self.storage.load_pending_confirmations()
        return [
            PendingConfirmation(
                conf_id=str(card.get("conf_id") or ""),
                class_id=str(card.get("class_id") or ""),
                student_uid=str(card.get("student_uid") or ""),
                suggested_subject=str(card.get("suggested_subject") or ""),
                confidence=float(card.get("confidence") or 0.0),
                conflict=bool(card.get("conflict", False)),
                summary=str(card.get("summary") or ""),
                status=str(card.get("status") or "pending"),
                signal_tops={
                    str(key): str(value)
                    for key, value in (card.get("signal_tops") or {}).items()
                },
            )
            for card in cards
            if isinstance(card, dict)
            and str(card.get("class_id") or "") == class_id
            and str(card.get("status") or "pending") == "pending"
        ]

    def get_stats(self, teacher_uid: str, class_id: str) -> IAEStats:
        """This week's confirmation count and accuracy for the teacher."""
        # 教师可以查看自己所有班级的统计；此处统计教师本人本周操作
        counts = self._week_action_counts(teacher_uid)
        total = sum(counts.values())
        accuracy = (counts.get("confirm", 0) / total) if total else 0.0
        return IAEStats(week_confirmed=total, accuracy=round(accuracy, 4))

    # ── 操作 ───────────────────────────────────────────────────────────────

    def confirm(self, conf_id: str, teacher_uid: str) -> None:
        """Confirm IAE's suggested subject."""
        card = self._resolve_card(conf_id, teacher_uid)
        self._record(conf_id, teacher_uid, "confirm", original_subj=card["suggested_subject"], final_subj=card["suggested_subject"])
        self._finish_card(conf_id, teacher_uid, _CARD_STATUS_DONE)
        self.evolution.on_teacher_feedback(
            TeacherFeedback(
                conf_id=conf_id,
                teacher_uid=teacher_uid,
                action="confirm",
                original_subject=str(card.get("suggested_subject") or ""),
                final_subject=str(card.get("suggested_subject") or ""),
                signal_tops={
                    str(key): str(value) for key, value in (card.get("signal_tops") or {}).items()
                },
            )
        )

    def correct(self, conf_id: str, teacher_uid: str, correct_subject: str) -> None:
        """Correct the subject; synchronously triggers self-evolution feedback."""
        card = self._resolve_card(conf_id, teacher_uid)
        self._record(
            conf_id,
            teacher_uid,
            "correct",
            original_subj=str(card.get("suggested_subject") or ""),
            final_subj=correct_subject,
        )
        self._finish_card(conf_id, teacher_uid, _CARD_STATUS_DONE, final_subject=correct_subject)
        self.evolution.on_teacher_feedback(
            TeacherFeedback(
                conf_id=conf_id,
                teacher_uid=teacher_uid,
                action="correct",
                original_subject=str(card.get("suggested_subject") or ""),
                final_subject=correct_subject,
                signal_tops={
                    str(key): str(value) for key, value in (card.get("signal_tops") or {}).items()
                },
            )
        )

    def mark_cross(self, conf_id: str, teacher_uid: str, subjects: list[str]) -> None:
        """Mark as cross-disciplinary (multi_label handling)."""
        card = self._resolve_card(conf_id, teacher_uid)
        final = json.dumps(subjects, ensure_ascii=False)
        self._record(conf_id, teacher_uid, "mark_cross", original_subj=str(card.get("suggested_subject") or ""), final_subj=final)
        self._finish_card(conf_id, teacher_uid, _CARD_STATUS_CROSS, final_subject=final)
        self.evolution.on_teacher_feedback(
            TeacherFeedback(
                conf_id=conf_id,
                teacher_uid=teacher_uid,
                action="mark_cross",
                original_subject=str(card.get("suggested_subject") or ""),
                final_subject="",
                signal_tops={},
            )
        )

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _resolve_card(self, conf_id: str, teacher_uid: str) -> dict[str, Any]:
        """Find the pending card and verify the teacher owns its class."""
        cards = self.storage.load_pending_confirmations()
        card = next(
            (item for item in cards if isinstance(item, dict) and item.get("conf_id") == conf_id),
            None,
        )
        if card is None or str(card.get("status") or "pending") != "pending":
            raise PermissionError(f"Pending confirmation not found or already handled: {conf_id!r}")
        class_id = str(card.get("class_id") or "")
        if not class_id:
            raise PermissionError(f"Pending confirmation has no class binding: {conf_id!r}")
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        return card

    def _record(
        self,
        conf_id: str,
        teacher_uid: str,
        action: str,
        *,
        original_subj: str | None,
        final_subj: str | None,
    ) -> None:
        self.edu_db.add_iae_confirm_audit(
            audit_id=f"aud_{uuid4().hex[:12]}",
            conf_id=conf_id,
            teacher_uid=teacher_uid,
            action=action,
            original_subj=original_subj,
            final_subj=final_subj,
        )

    def _finish_card(
        self, conf_id: str, teacher_uid: str, status: str, final_subject: str | None = None
    ) -> None:
        cards = self.storage.load_pending_confirmations()
        changed = False
        for card in cards:
            if not isinstance(card, dict) or card.get("conf_id") != conf_id:
                continue
            card["status"] = status
            card["handled_by"] = teacher_uid
            card["handled_at"] = int(time.time())
            if final_subject is not None:
                card["suggested_subject"] = final_subject
            changed = True
        if changed:
            self.storage.save_json(self.storage.pending_confirmations_file, cards)

    def _week_action_counts(self, teacher_uid: str) -> dict[str, int]:
        """Count this teacher's IAEConfirmAudit actions in the last 7 days.

        edu.db 访问统一走 EduDB（唯一访问层），不直接 sqlite3.connect。
        """
        week_start = int(time.time()) - 7 * 86400
        return self.edu_db.get_iae_audit_stats(teacher_uid, week_start)


__all__ = ["IAEQueue", "IAEStats", "PendingConfirmation"]
