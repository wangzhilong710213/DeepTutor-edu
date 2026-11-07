"""IAE 归因结果读取器 —— 教师域消费 ``attribution_index.jsonl`` 的唯一入口。

任务书铁律②「IAE 是唯一学科裁判」要求教师域的学情/教学建议按**学科归属**
拆分学生的跨班级/跨学科记录。归因结果在会话 turn 挂载点 append-only 写入
``data/system/edu/iae/attribution_index.jsonl``（见
``deeptutor/edu/iae/layer3_decision.py::record_attribution``），本模块提供
只读流式访问，供教师域按 ``student_uid`` + ``class_id`` + 时间窗过滤归因。

条目格式（任务书附录 14.3）::

    {"entry_id","session_id","student_uid","class_id","subject_id",
     "subject_scores":{...},"confidence","decision","method","conflict",
     "kb_injected","created_at","updated_at"}

设计约束：

* 只读、流式（append-only 文件，逐行 ``json.loads``，不整体载入内存）。
* 不修改、不删除任何历史条目（审计留痕）。
* 学科过滤**以 IAE 归因为主路径**；调用方保留关键词表作归因缺失时的兜底。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from typing import Any, Iterator

from deeptutor.edu.storage import EduStorage

logger = logging.getLogger(__name__)


def iter_attribution_lines(
    storage: EduStorage,
    *,
    student_uid: str | None = None,
    class_id: str | None = None,
    subject_id: str | None = None,
    since_ts: int | float | None = None,
    limit: int | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream attribution records filtered by the given identity fields.

    Args:
        storage: edu storage（定位 ``attribution_index.jsonl``）。
        student_uid: 仅返回该学生的归因（None=不过滤）。
        class_id: 仅返回归属该班级的归因（None=不过滤）。
        subject_id: 仅返回归因学科命中的条目（None=不过滤）。
        since_ts: 时间窗下界（``created_at >= since_ts``，None=不限）。
        limit: 最多产出条数（None=不限）；达到即停止。

    Yields:
        解析成功的归因 dict；单行损坏时记 warning 并跳过（不中断流）。
    """
    path = storage.attribution_index_file
    if not path.exists():
        return
    produced = 0
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("edu: skipping corrupt attribution line")
                continue
            if not isinstance(record, dict):
                continue
            if student_uid is not None and record.get("student_uid") != student_uid:
                continue
            if class_id is not None and record.get("class_id") != class_id:
                continue
            if subject_id is not None:
                if record.get("subject_id") != subject_id and subject_id not in (
                    record.get("subject_scores") or {}
                ):
                    continue
            if since_ts is not None and float(record.get("created_at") or 0) < since_ts:
                continue
            yield record
            produced += 1
            if limit is not None and produced >= limit:
                return


def attributed_subjects(
    storage: EduStorage,
    *,
    student_uid: str,
    class_id: str,
    limit: int = 200,
) -> set[str]:
    """The set of subjects IAE has attributed for *student* in *class*.

    用于 QB 错题学科过滤的主路径：仅当某错题所属 session 的归因学科命中
    班级 subject 才计入。无归因时返回空集（调用方回落关键词表）。
    """
    subjects: set[str] = set()
    for record in iter_attribution_lines(
        storage, student_uid=student_uid, class_id=class_id, limit=limit
    ):
        top = record.get("subject_id")
        if top:
            subjects.add(str(top))
        for subj in (record.get("subject_scores") or {}):
            subjects.add(str(subj))
    return subjects


def subject_scores_for(
    storage: EduStorage,
    *,
    student_uid: str,
    class_id: str,
    subject_id: str,
    limit: int = 200,
) -> float | None:
    """Aggregate IAE subject weight for *subject_id* across recent attributions.

    Returns the mean ``subject_scores[subject_id]`` over the last *limit*
    attributions of this student/class, or ``None`` when no attribution
    carries that subject (caller degrades to a placeholder and marks it).
    """
    total = 0.0
    count = 0
    for record in iter_attribution_lines(
        storage, student_uid=student_uid, class_id=class_id, limit=limit
    ):
        scores = record.get("subject_scores") or {}
        weight = scores.get(subject_id)
        if weight is None:
            continue
        total += float(weight)
        count += 1
    if count == 0:
        return None
    return total / count


def top_subject_scores(
    storage: EduStorage,
    *,
    student_uid: str,
    class_id: str,
    limit: int = 200,
) -> dict[str, float]:
    """Mean per-subject scores across recent attributions (for report columns).

    返回 ``{subject_id: mean_weight}``；无归因时返回空 dict。调用方按学科取
    权重，缺失则降级标记。
    """
    sums: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for record in iter_attribution_lines(
        storage, student_uid=student_uid, class_id=class_id, limit=limit
    ):
        for subject, weight in (record.get("subject_scores") or {}).items():
            try:
                sums[subject] += float(weight)
                counts[subject] += 1
            except (TypeError, ValueError):
                continue
    return {subject: sums[subject] / counts[subject] for subject in sums}


__all__ = [
    "attributed_subjects",
    "iter_attribution_lines",
    "subject_scores_for",
    "top_subject_scores",
]
