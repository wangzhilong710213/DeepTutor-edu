"""TEACHER-03 — ClassMasteryAnalyzer（掌握度地图）。

主数据源：Mastery Path 进度（确定性数据）；
辅助校验：QB 错题（检测假掌握）——
objective 状态为 mastered 但近 7 天该知识点相关 QB 错误 ≥ 2 时降级为
``false_mastered``。知识点与错题的关联按知识点名在题目/解析文本中的匹配
判断；单 objective 路径（如诊断性小路径）退化为按总错题数判定。

``bottleneck_score`` 公式严格按规格实现：
    (learning + new) / total * 0.7 + due_review / total * 0.3
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

from deeptutor.edu.teacher.workspace_data_service import (
    MasteryProgress,
    WorkspaceDataService,
    WrongItem,
)

# 假掌握判定：近 N 天 QB 错误 ≥ M 条
_FALSE_MASTERY_WINDOW_DAYS = 7
_FALSE_MASTERY_ERROR_THRESHOLD = 2


@dataclass(frozen=True, slots=True)
class ObjectiveStats:
    """一个 objective（知识点）在全班的统计。"""

    id: str
    name: str
    chapter: str
    mastered: int
    learning: int
    new: int
    false_mastered: int  # QB 校验发现的假掌握数
    due_review_count: int
    total: int
    mastery_rate: float  # mastered / total
    bottleneck_score: float  # (learning+new)/total*0.7 + due_review/total*0.3


@dataclass(frozen=True, slots=True)
class MasteryMap:
    """全班掌握度地图（objectives 按 bottleneck_score 降序）+ F7 多源维度。

    F7：学情分析从 Mastery 单源升级为多源融合（L2 错误模式 / L3 节奏 /
    IAE 学科裁判）。Mastery 缺省时（学生未用 mastery），``objectives`` 可为空，
    但 ``rhythm_distribution`` / ``l2_error_summary`` / ``iae_subject_weights``
    仍出学情数据——教师域不再"master 空则整块空"。
    """

    class_id: str
    objectives: list[ObjectiveStats]  # 按 bottleneck_score 降序（mastery 源，可空）
    generated_at: datetime
    degraded: bool = False  # F4：Mastery 维度数据缺失/降级时为 True
    reason: str = ""  # F4：Mastery 空结果的原因码
    # ── F7：多源维度（不依赖 Mastery）──
    rhythm_distribution: dict[str, int] = field(default_factory=dict)  # {stable,declining,stagnant,no_data: 人数}
    l2_error_summary: dict[str, int] = field(default_factory=dict)  # {quiz,notebook: 有摘要学生数}
    iae_subject_weights: dict[str, float] = field(default_factory=dict)  # {subject: mean_weight}


class ClassMasteryAnalyzer:
    """Compute the class mastery map from per-student Mastery Path progress."""

    def __init__(self, pass_threshold: float = 0.7) -> None:
        # 与 LearningModule.pass_threshold 默认值保持一致。
        self._pass_threshold = pass_threshold

    def compute_mastery_map(
        self,
        teacher_uid: str,
        class_id: str,
        svc: WorkspaceDataService,
    ) -> MasteryMap:
        """Build the mastery map for one class.

        Args:
            teacher_uid: owning teacher.
            class_id: class to analyze.
            svc: the workspace data service (three defence lines).

        Returns:
            MasteryMap sorted by bottleneck_score descending.
        """
        batch = svc.get_class_mastery_batch(teacher_uid, class_id)
        window_start = time.time() - _FALSE_MASTERY_WINDOW_DAYS * 86400

        # objective_id -> {"name", "chapter", "states": [per-student bucket]}
        state: dict[str, dict[str, object]] = {}
        wrong_cache: dict[str, list[WrongItem]] = {}

        for uid, progress_list in batch.items():
            wrong = svc.get_wrong_questions(
                teacher_uid, class_id, uid, since_ts=window_start
            )
            wrong_cache[uid] = wrong
            seen: set[str] = set()
            for progress in progress_list:
                for objective_id, level in progress.mastery_levels.items():
                    if objective_id in seen:
                        continue
                    seen.add(objective_id)
                    bucket = self._classify(objective_id, level, progress, wrong)
                    entry = state.setdefault(
                        objective_id,
                        {
                            "name": progress.kp_names.get(objective_id, objective_id),
                            "chapter": progress.module_names.get(
                                progress.current_module_id, progress.current_module_id
                            ),
                            "students": {},
                        },
                    )
                    entry["students"][uid] = bucket  # type: ignore[index]

        objectives: list[ObjectiveStats] = []
        for objective_id, entry in state.items():
            buckets = list(entry["students"].values())  # type: ignore[index]
            total = len(buckets)
            mastered = buckets.count("mastered")
            learning = buckets.count("learning")
            new = buckets.count("new")
            false_mastered = buckets.count("false_mastered")
            due_review = sum(
                1
                for progress_list in batch.values()
                for progress in progress_list
                if objective_id in progress.review_due_kps
            )
            mastery_rate = (mastered / total) if total else 0.0
            bottleneck = (
                ((learning + new) / total * 0.7 + due_review / total * 0.3)
                if total
                else 0.0
            )
            objectives.append(
                ObjectiveStats(
                    id=objective_id,
                    name=str(entry["name"]),
                    chapter=str(entry["chapter"]),
                    mastered=mastered,
                    learning=learning,
                    new=new,
                    false_mastered=false_mastered,
                    due_review_count=due_review,
                    total=total,
                    mastery_rate=mastery_rate,
                    bottleneck_score=round(bottleneck, 6),
                )
            )
        objectives.sort(key=lambda item: item.bottleneck_score, reverse=True)
        degraded = not objectives
        reason = "ok" if objectives else "no_mastery_data"
        if degraded:
            # F4：空结果时定位根因（班级未绑 mp_id / 无学生 / 绑了但读不到），
            # 让前端能区分"真空"与"故障"。
            reason = svc.get_mastery_batch_degraded_reason(teacher_uid, class_id)

        # F7：多源学情维度（不依赖 Mastery）——节奏分布 / L2 摘要覆盖 / IAE 学科权重
        # 即使 objectives 为空，这些维度也出数据（mastery 缺省仍出学情）。
        rhythm_distribution = self._rhythm_distribution(teacher_uid, class_id, svc)
        l2_error_summary = self._l2_summary_coverage(teacher_uid, class_id, svc)
        iae_subject_weights = self._iae_subject_weights(teacher_uid, class_id, svc)

        return MasteryMap(
            class_id=class_id,
            objectives=objectives,
            generated_at=datetime.now(),
            degraded=degraded,
            reason=reason,
            rhythm_distribution=rhythm_distribution,
            l2_error_summary=l2_error_summary,
            iae_subject_weights=iae_subject_weights,
        )

    # ── F7：多源维度聚合（不依赖 Mastery）────────────────────────────────

    def _rhythm_distribution(
        self, teacher_uid: str, class_id: str, svc: WorkspaceDataService
    ) -> dict[str, int]:
        """全班学习节奏分布（L3/L2 meta 时间戳驱动，确定性无 LLM）。"""
        from deeptutor.edu.teacher.analytics.rhythm_analyzer import RHYTHM_LABELS

        distribution: dict[str, int] = {key: 0 for key in RHYTHM_LABELS}
        for uid in svc.get_class_students(teacher_uid, class_id):
            signal = svc.get_rhythm_signal(teacher_uid, class_id, uid)
            distribution[signal.signal] = distribution.get(signal.signal, 0) + 1
        return distribution

    def _l2_summary_coverage(
        self, teacher_uid: str, class_id: str, svc: WorkspaceDataService
    ) -> dict[str, int]:
        """L2 摘要覆盖率（有各 surface L2 摘要的学生数）——错误模式可出数据的依据。"""
        # 覆盖教师域 L2 白名单全部 surface（quiz/notebook/chat/book）
        coverage: dict[str, int] = {}
        for uid in svc.get_class_students(teacher_uid, class_id):
            for surface in ("quiz", "notebook", "chat", "book"):
                if svc.get_memory_l2(teacher_uid, class_id, uid, surface).strip():
                    coverage[surface] = coverage.get(surface, 0) + 1
        return coverage

    def _iae_subject_weights(
        self, teacher_uid: str, class_id: str, svc: WorkspaceDataService
    ) -> dict[str, float]:
        """全班 IAE 学科权重均值（铁律②：学科裁判，跨学生聚合）。"""
        sums: dict[str, float] = {}
        counts: dict[str, int] = {}
        for uid in svc.get_class_students(teacher_uid, class_id):
            scores = svc.get_student_subject_scores(teacher_uid, class_id, uid)
            if not scores:
                continue
            for subject, weight in scores.items():
                sums[subject] = sums.get(subject, 0.0) + weight
                counts[subject] = counts.get(subject, 0) + 1
        return {subject: round(sums[subject] / counts[subject], 3) for subject in sums}

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _classify(
        self,
        objective_id: str,
        level: float,
        progress: MasteryProgress,
        wrong_items: list[WrongItem],
    ) -> str:
        """Classify one student's objective state (incl. false-mastery check)."""
        if level >= self._pass_threshold:
            name = progress.kp_names.get(objective_id, objective_id)
            related_wrong = [
                item
                for item in wrong_items
                if name in item.question or name in item.explanation
            ]
            # 单 objective 路径：无文本可关联时按总错题数判定（验收场景 C）
            if len(progress.mastery_levels) == 1:
                related_wrong = wrong_items
            if len(related_wrong) >= _FALSE_MASTERY_ERROR_THRESHOLD:
                return "false_mastered"
            return "mastered"
        return "learning" if progress.quiz_attempts > 0 else "new"


__all__ = ["ClassMasteryAnalyzer", "MasteryMap", "ObjectiveStats"]
