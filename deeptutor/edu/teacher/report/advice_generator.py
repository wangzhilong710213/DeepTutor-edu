"""TEACHER-05 — TeachingAdviceGenerator（教学建议）。

四类建议（任务书 7.5）：

| 类型 | 数据来源 | 是否用 LLM |
|---|---|---|
| 下节课讲什么 | MasteryMap Top3 + ErrorPattern | ✅（< 200 token 输出） |
| 分层作业方案（A/B/C） | 整体掌握率（≥80%/50-80%/<50%） | ❌ 确定性分层 |
| 间隔复习清单 | Mastery Path due_review 数据 | ❌ 直接输出 |
| 个辅优先级学生 | bottleneck_score 排名 | ❌ 排序即可 |

分层学生数上限：班级 ≤ 30 人取 Top3 个辅学生，> 30 人取 Top5。
学生姓名传 LLM 前匿名化。四类建议可单独请求。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from deeptutor.edu.teacher.analytics.error_analyzer import ErrorPattern
from deeptutor.edu.teacher.analytics.mastery_analyzer import MasteryMap
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService

NEXT_CLASS_PROMPT = """\
班级掌握度最薄弱的知识点（按瓶颈度排序）：
{objectives_json}

对应错误模式（已匿名）：
{patterns_json}

请给出下节课的教学建议（JSON）：
{{"title":"...","points":["...","..."]}}
输出 ≤ 200 字，只输出 JSON。"""


@dataclass(frozen=True, slots=True)
class TeachingAdvice:
    """One advice of a given type."""

    type: str  # "next_class" | "homework" | "review" | "priority"
    title: str
    items: list[str] = field(default_factory=list)
    generated_at: datetime = field(default_factory=datetime.now)
    degraded: bool = False  # F4：数据缺失导致降级占位时为 True（非"无问题"）

    def to_markdown(self) -> str:
        body = "\n".join(f"- {item}" for item in self.items)
        marker = "（降级：数据缺失）" if self.degraded else ""
        return f"## {self.title}{marker}\n\n{body}".strip()


class TeachingAdviceGenerator:
    """Generate the four advice types (deterministic where possible).

    Args:
        llm_complete: async completion callable (defaults to the shared LLM
            client). Only ``next_class`` uses it.
    """

    def __init__(self, llm_complete: Callable[..., Any] | None = None) -> None:
        self._llm_complete = llm_complete

    def _complete(self) -> Callable[..., Any]:
        if self._llm_complete is not None:
            return self._llm_complete
        from deeptutor.services.llm import get_llm_client

        return get_llm_client().complete

    async def generate(
        self,
        teacher_uid: str,
        class_id: str,
        advice_type: str,
        *,
        mastery_map: MasteryMap | None = None,
        error_patterns: list[ErrorPattern] | None = None,
        svc: WorkspaceDataService | None = None,
    ) -> TeachingAdvice:
        """Generate one advice type.

        Args:
            teacher_uid: owning teacher.
            class_id: class.
            advice_type: one of "next_class" | "homework" | "review" | "priority".
            mastery_map: computed mastery map (needed by all types).
            error_patterns: ErrorPatternAnalyzer output (next_class only).
            svc: workspace data service (homework/priority need student data).

        Raises:
            ValueError: unknown advice type.
        """
        if advice_type not in {"next_class", "homework", "review", "priority"}:
            raise ValueError(f"Unknown advice type: {advice_type!r}")
        if mastery_map is None:
            raise ValueError("mastery_map is required")

        if advice_type == "next_class":
            return await self._next_class(class_id, mastery_map, error_patterns or [])
        if advice_type == "homework":
            return self._homework(teacher_uid, class_id, svc)
        if advice_type == "review":
            return self._review(class_id, mastery_map)
        return self._priority(teacher_uid, class_id, svc)

    # ── 四类建议 ───────────────────────────────────────────────────────────

    async def _next_class(
        self, class_id: str, mastery_map: MasteryMap, patterns: list[ErrorPattern]
    ) -> TeachingAdvice:
        top3 = mastery_map.objectives[:3]
        objectives_json = json.dumps(
            [{"name": item.name, "chapter": item.chapter, "bottleneck": item.bottleneck_score} for item in top3],
            ensure_ascii=False,
        )
        patterns_json = json.dumps(
            [{"type": item.type, "description": item.description} for item in patterns[:6]],
            ensure_ascii=False,
        )
        prompt = NEXT_CLASS_PROMPT.format(
            objectives_json=objectives_json, patterns_json=patterns_json
        )
        try:
            raw = await self._complete()(
                prompt, system_prompt="你是教学分析助手，只输出 JSON。", max_tokens=200
            )
            data = json.loads(raw)
            return TeachingAdvice(
                type="next_class",
                title=str(data.get("title") or "下节课建议"),
                items=[str(item) for item in data.get("points") or []],
            )
        except Exception:
            # LLM 失败降级为确定性建议（Top3 名称）
            return TeachingAdvice(
                type="next_class",
                title="下节课建议（降级）",
                items=[f"重点讲解：{item.name}（瓶颈度 {item.bottleneck_score}）" for item in top3],
                degraded=not top3 or bool(patterns) is False,
            )

    def _homework(
        self, teacher_uid: str, class_id: str, svc: WorkspaceDataService | None
    ) -> TeachingAdvice:
        """确定性分层作业：整体掌握率 ≥80% / 50-80% / <50% → A/B/C 层。"""
        if svc is None:
            raise ValueError("svc is required for homework advice")
        students = svc.get_class_students(teacher_uid, class_id)
        tiers: dict[str, list[str]] = {"A": [], "B": [], "C": []}
        for uid in students:
            progress_list = svc.get_mastery_progress(teacher_uid, class_id, uid)
            if not progress_list:
                tiers["C"].append(uid)
                continue
            total_points = sum(len(item.mastery_levels) for item in progress_list)
            mastered = sum(
                sum(1 for level in item.mastery_levels.values() if level >= 0.7)
                for item in progress_list
            )
            rate = (mastered / total_points) if total_points else 0.0
            if rate >= 0.8:
                tiers["A"].append(uid)
            elif rate >= 0.5:
                tiers["B"].append(uid)
            else:
                tiers["C"].append(uid)
        return TeachingAdvice(
            type="homework",
            title="分层作业方案",
            items=[
                f"A 层（巩固拓展，≥80%）：{len(tiers['A'])} 人",
                f"B 层（基础巩固，50-80%）：{len(tiers['B'])} 人",
                f"C 层（查漏补缺，<50%）：{len(tiers['C'])} 人",
            ],
        )

    def _review(self, class_id: str, mastery_map: MasteryMap) -> TeachingAdvice:
        """间隔复习清单：完全确定性，直接输出 due_review 数据。"""
        items = [
            f"{item.name}（{item.chapter}）：{item.due_review_count} 人待复习"
            for item in mastery_map.objectives
            if item.due_review_count > 0
        ]
        # F4：空清单区分"真无到期任务"（map 有数据）与"数据缺失"（map 降级）。
        degraded = not items and mastery_map.degraded
        return TeachingAdvice(
            type="review",
            title="间隔复习清单",
            items=items or ["本周无到期复习任务"],
            degraded=degraded,
        )

    def _priority(
        self, teacher_uid: str, class_id: str, svc: WorkspaceDataService | None
    ) -> TeachingAdvice:
        """个辅优先级学生：bottleneck_score 排名（≤30 人 Top3，>30 人 Top5）。"""
        if svc is None:
            raise ValueError("svc is required for priority advice")
        students = svc.get_class_students(teacher_uid, class_id)
        ranked: list[tuple[str, float]] = []
        for uid in students:
            progress_list = svc.get_mastery_progress(teacher_uid, class_id, uid)
            if not progress_list:
                continue
            # 个人瓶颈度 = 未掌握率 + 到期复习负担（简化个人画像）
            total = sum(len(item.mastery_levels) for item in progress_list)
            mastered = sum(
                sum(1 for level in item.mastery_levels.values() if level >= 0.7)
                for item in progress_list
            )
            due = sum(item.review_due for item in progress_list)
            bottleneck = ((total - mastered) / total * 0.7 + min(1.0, due / max(total, 1)) * 0.3) if total else 1.0
            ranked.append((uid, bottleneck))
        ranked.sort(key=lambda pair: pair[1], reverse=True)
        top_n = 5 if len(students) > 30 else 3
        items = [f"学生 {uid}：瓶颈度 {round(score, 3)}" for uid, score in ranked[:top_n]]
        # F4：有学生但无人有 mastery 数据 → 降级（区别于"无人到期"）。
        degraded = not ranked and bool(students)
        return TeachingAdvice(
            type="priority",
            title=f"个辅优先级学生（Top{min(top_n, len(ranked))}）",
            items=items or ["暂无可排名的学生（缺 mastery 数据）"],
            degraded=degraded,
        )


__all__ = ["TeachingAdvice", "TeachingAdviceGenerator"]
