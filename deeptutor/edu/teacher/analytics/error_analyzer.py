"""TEACHER-04 — ErrorPatternAnalyzer（错误模式分析）。

从 Memory L2 摘要（**不读 L1**）提取班级错误模式。

* LLM 调用复用 ``deeptutor/services/llm`` 的共享客户端（``get_llm_client``），
  不新建 LLM 客户端；
* 学生标识符传 LLM 前必须匿名化（"学生1"…"学生N"）；
* LLM 输出解析失败时降级返回空 list（不抛异常）；
* 结果缓存 1 小时（同 class_id + objective_ids 不重复调用）。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from deeptutor.edu.teacher.analytics.mastery_analyzer import ObjectiveStats
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService

logger = logging.getLogger(__name__)

# 缓存时长（秒）
_CACHE_TTL_SECONDS = 3600

# F3：单次 LLM 聚类参与的班级学生上限（避免 50 人 ×400 字一次性塞 prompt 超时）。
# 超出时按 L2 新鲜度（非空）取前 N 名采样，并记 degraded 标记。
_MAX_SAMPLES_PER_CLUSTER = 30
# 每个 L2 摘要截断长度（字符），保护 token 预算。
_MAX_NOTES_CHARS = 400

# 任务书 7.4 的 LLM Prompt 模板
CLUSTER_PROMPT = """\
以下是班级学生在「{objective_name}」这个知识点的错误记录（已匿名）：
{errors_json}

请归纳出 2-4 种典型错误模式，每种给出：
1. 错误类型名称（5字以内）
2. 具体表现（1句话，不超过30字）
3. 涉及人数估计

仅输出 JSON，不要其他文字：
[{{"type":"...","description":"...","count":N}}]
"""


@dataclass(frozen=True, slots=True)
class ErrorPattern:
    """One typical error pattern in the class."""

    type: str
    description: str
    count: int
    objective_id: str


class ErrorPatternAnalyzer:
    """Cluster class error patterns from anonymized L2 summaries.

    Args:
        llm_complete: async completion callable ``(prompt, system_prompt) -> str``.
            Defaults to the shared ``deeptutor.services.llm`` client — never
            instantiate a new LLM client here.
    """

    def __init__(self, llm_complete: Callable[..., Any] | None = None) -> None:
        self._llm_complete = llm_complete
        self._cache: dict[tuple[str, ...], tuple[float, list[ErrorPattern], bool]] = {}

    def _complete(self) -> Callable[..., Any]:
        if self._llm_complete is not None:
            return self._llm_complete
        from deeptutor.services.llm import get_llm_client

        return get_llm_client().complete

    def _cache_key(self, class_id: str, objectives: list[ObjectiveStats]) -> tuple[str, ...]:
        return tuple([class_id, *sorted(item.id for item in objectives)])

    def _cached(self, key: tuple[str, ...]) -> list[ErrorPattern] | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        cached_at, patterns, _degraded = entry
        if time.time() - cached_at > _CACHE_TTL_SECONDS:
            self._cache.pop(key, None)
            return None
        return patterns

    async def analyze(
        self,
        teacher_uid: str,
        class_id: str,
        bottleneck_objectives: list[ObjectiveStats],
        svc: WorkspaceDataService,
    ) -> list[ErrorPattern]:
        """Extract error patterns for the top bottleneck objectives.

        F3: L2 摘要**批量预取一次**（避免逐 objective × 逐学生重复读），
        并对参与聚类的人数设上限（超出采样 + 记 degraded 标记），防止
        大班级把全班摘要一次性塞进 LLM prompt 造成超时。

        Args:
            teacher_uid: owning teacher.
            class_id: class under analysis.
            bottleneck_objectives: top objectives (from ClassMasteryAnalyzer).
            svc: workspace data service (three defence lines).

        Returns:
            Error patterns; empty list when LLM fails or nothing is readable.
        """
        if not bottleneck_objectives:
            return []
        key = self._cache_key(class_id, bottleneck_objectives)
        cached = self._cached(key)
        if cached is not None:
            return cached

        students = self._list_students(teacher_uid, class_id, svc)
        # F3：批量预取全班 L2 quiz（每人只读一次），按非空筛选 + 人数上限采样。
        all_records, _degraded = self._collect_l2_records(teacher_uid, class_id, students, svc)

        patterns: list[ErrorPattern] = []
        for objective in bottleneck_objectives[:3]:
            if not all_records:
                break
            prompt = CLUSTER_PROMPT.format(
                objective_name=objective.name,
                errors_json=json.dumps(all_records, ensure_ascii=False),
            )
            try:
                raw = await self._complete()(
                    prompt,
                    system_prompt="你是教学分析助手，只输出 JSON。",
                    max_tokens=200,
                )
                parsed = _parse_patterns(raw)
            except Exception:
                parsed = []  # 解析失败降级为空 list
            patterns.extend(
                ErrorPattern(
                    type=item["type"],
                    description=item["description"],
                    count=int(item.get("count") or 0),
                    objective_id=objective.id,
                )
                for item in parsed
            )

        self._cache[key] = (time.time(), patterns, _degraded)
        return patterns

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _list_students(self, teacher_uid: str, class_id: str, svc: WorkspaceDataService) -> list[str]:
        # 通过服务层获取学生名单（防御线内）
        return svc.get_class_students(teacher_uid, class_id)

    def _collect_l2_records(
        self,
        teacher_uid: str,
        class_id: str,
        students: list[str],
        svc: WorkspaceDataService,
    ) -> tuple[list[dict[str, str]], bool]:
        """Batch-collect L2 quiz summaries for the class (一次读全部学生)。

        Returns ``(records, degraded)`` where *degraded* is True when the
        student count exceeds ``_MAX_SAMPLES_PER_CLUSTER`` and sampling/truncation
        was applied. Anonymization is twofold: the record key is an anonymous
        label AND any raw uid inside the summary text is scrubbed — a summary
        that mentions its owner's uid must never leak into the prompt.
        """
        # 先一次性取出每个学生非空的 L2 quiz 摘要（避免 3×N 次重复读）。
        per_student: list[tuple[str, str]] = []
        for uid in students:
            text = svc.get_memory_l2(teacher_uid, class_id, uid, "quiz")
            if text.strip():
                per_student.append((uid, text))
        degraded = len(per_student) > _MAX_SAMPLES_PER_CLUSTER
        # F3：超上限时按 L2 新鲜度（即有摘要者）取前 N 名采样，保护 token 预算。
        sampled = per_student[:_MAX_SAMPLES_PER_CLUSTER]
        records: list[dict[str, str]] = []
        for index, (uid, text) in enumerate(sampled, start=1):
            label = f"学生{index}"
            scrubbed = text.replace(uid, label)
            records.append({"student": label, "notes": scrubbed[:_MAX_NOTES_CHARS]})
        return records, degraded


def _parse_patterns(raw: str) -> list[dict[str, Any]]:
    """Parse the LLM JSON output defensively (never raise)."""
    text = (raw or "").strip()
    if not text:
        return []
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if match is None:
            return []
        try:
            value = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    patterns: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        entry = {
            "type": str(item.get("type") or "")[:10],
            "description": str(item.get("description") or "")[:60],
            "count": item.get("count") or 0,
        }
        if entry["type"]:
            patterns.append(entry)
    return patterns


__all__ = ["CLUSTER_PROMPT", "ErrorPattern", "ErrorPatternAnalyzer"]
