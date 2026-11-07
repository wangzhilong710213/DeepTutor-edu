"""Edu API — 学情分析路由（掌握度地图/错误模式/复习负载/学生分层）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from deeptutor.api.edu.deps import (
    edu_endpoint,
    effective_uid,
    get_edu_services,
    ok,
    require_teacher,
)
from deeptutor.services.auth import TokenPayload

router = APIRouter()


def _dim_to_list(dim: Any) -> list[dict[str, Any]]:
    """DimensionSummary → [{text, student_count, students}] 供前端。"""
    return [
        {"text": text, "student_count": count, "students": students}
        for text, count, students in dim.items
    ]


@router.get("/classes/{class_id}/analytics/learning")
@edu_endpoint
async def analytics_learning(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
    use_llm: bool = Query(default=False, description="是否跑 LLM 归纳典型模式"),
) -> dict[str, Any]:
    """F9：L2/L3 多源学情分析（掌握度=L3 强度词档位，维度=L2/L3 计频，可选 LLM 归纳）。

    数据源为 L2/L3 全 surface/slot（无白名单，mastery 不再是数据源），
    学生没用 mastery 功能也能出学情。
    """
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    result = await services.learning_analyzer.analyze_class(
        teacher_uid, class_id, use_llm=use_llm
    )
    dims = result.dimensions
    return ok(
        {
            "class_id": result.class_id,
            "total_students": result.total_students,
            "students_with_memory": result.students_with_memory,
            # 各确定性维度（计频 + 涉及学生数，降序）
            "misconceptions": _dim_to_list(dims["misconception"]),
            "mastered": _dim_to_list(dims["mastered"]),
            "weak_points": _dim_to_list(dims["weak"]),
            "topics": _dim_to_list(dims["topic"]),
            "study_styles": _dim_to_list(dims["style"]),
            "knowledge_levels": _dim_to_list(dims["level"]),
            "recent_summary": _dim_to_list(dims["recent"]),
            "knowledge_scope": _dim_to_list(dims["scope"]),
            # 掌握度档位分布（L3 强度词）
            "mastery_distribution": result.mastery_distribution,
            # 学习节奏（L2/L3 meta 时间戳）
            "rhythm_distribution": result.rhythm_distribution,
            # LLM 归纳的典型模式（可选；count 为确定性统计的涉及学生数）
            "llm_patterns": result.llm_patterns,
            "llm_degraded": result.llm_degraded,
            "llm_degrade_reason": result.llm_degrade_reason,
            "llm_sampled_students": result.llm_sampled_students,
        }
    )


@router.get("/classes/{class_id}/analytics/knowledge")
@edu_endpoint
async def analytics_knowledge(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
    use_llm: bool = Query(default=True, description="是否用 LLM 抽取知识点并归纳"),
) -> dict[str, Any]:
    """F10：知识点归并学情分析（LLM 自动抽取知识点，不预置词表）。

    返回四类班级级分析结果：
    * ``kp_matrix`` 知识点掌握度矩阵（无记录学生排除出分母）
    * ``misconceptions`` 误解/错误模式 Top-N（真实涉及人数）
    * ``student_profiles`` 学生个辅画像（掌握档位 + 薄弱点 + 节奏 + 需关注）
    * ``summary`` 班级总结结论（LLM；降级时给确定性一句话）
    """
    services = get_edu_services()
    result = await services.knowledge_analyzer.analyze_class(
        effective_uid(payload), class_id, use_llm=use_llm
    )
    return ok(
        {
            "class_id": result.class_id,
            "total_students": result.total_students,
            "tracked_students": result.tracked_students,
            "excluded_students": result.excluded_students,
            "kp_matrix": [
                {
                    "kp_name": row.kp_name,
                    "strong": row.strong,
                    "mastered": row.mastered,
                    "learning": row.learning,
                    "struggling": row.struggling,
                    "total_tracked": row.total_tracked,
                    "mastery_rate": round(row.mastery_rate, 3),
                }
                for row in result.kp_rows
            ],
            "misconceptions": [
                {
                    "kp_name": m.kp_name,
                    "description": m.description,
                    "student_count": m.student_count,
                }
                for m in result.misconceptions
            ],
            "student_profiles": [
                {
                    "uid": p.uid,
                    "has_record": p.has_record,
                    "top_kp": p.top_kp,
                    "weak_kps": list(p.weak_kps),
                    "rhythm_signal": p.rhythm_signal,
                    "attention": p.attention,
                }
                for p in result.student_profiles
            ],
            "summary": result.summary,
            "degraded": result.degraded,
            "degrade_reason": result.degrade_reason,
        }
    )


def _mastery_map_dict(services: Any, teacher_uid: str, class_id: str) -> dict[str, Any]:
    result = services.mastery_analyzer.compute_mastery_map(
        teacher_uid, class_id, services.data_service
    )
    return {
        "class_id": result.class_id,
        "generated_at": result.generated_at.isoformat(),
        "degraded": result.degraded,
        "reason": result.reason,
        "objectives": [
            {
                "id": item.id,
                "name": item.name,
                "chapter": item.chapter,
                "mastered": item.mastered,
                "learning": item.learning,
                "new": item.new,
                "false_mastered": item.false_mastered,
                "due_review_count": item.due_review_count,
                "total": item.total,
                "mastery_rate": item.mastery_rate,
                "bottleneck_score": item.bottleneck_score,
            }
            for item in result.objectives
        ],
        # F7：多源学情维度（mastery 缺省时仍出数据）
        "rhythm_distribution": result.rhythm_distribution,
        "l2_error_summary": result.l2_error_summary,
        "iae_subject_weights": result.iae_subject_weights,
    }


@router.get("/classes/{class_id}/analytics/mastery")
@edu_endpoint
async def analytics_mastery(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    return ok(_mastery_map_dict(services, effective_uid(payload), class_id))


@router.get("/classes/{class_id}/analytics/errors")
@edu_endpoint
async def analytics_errors(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    mastery_map = services.mastery_analyzer.compute_mastery_map(
        teacher_uid, class_id, services.data_service
    )
    patterns = await services.error_analyzer.analyze(
        teacher_uid, class_id, mastery_map.objectives[:3], services.data_service
    )
    return ok(
        [
            {
                "type": item.type,
                "description": item.description,
                "count": item.count,
                "objective_id": item.objective_id,
            }
            for item in patterns
        ]
    )


@router.get("/classes/{class_id}/analytics/load")
@edu_endpoint
async def analytics_load(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """复习负载：本周到期复习任务总量（按 objective 汇总）。"""
    services = get_edu_services()
    mastery_map = services.mastery_analyzer.compute_mastery_map(
        effective_uid(payload), class_id, services.data_service
    )
    total_due = sum(item.due_review_count for item in mastery_map.objectives)
    return ok(
        {
            "total_due_review": total_due,
            "top_bottlenecks": [
                {"id": item.id, "name": item.name, "due_review_count": item.due_review_count}
                for item in mastery_map.objectives
                if item.due_review_count > 0
            ][:10],
        }
    )


@router.get("/classes/{class_id}/analytics/tiers")
@edu_endpoint
async def analytics_tiers(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """学生分层 A/B/C：整体掌握率 ≥80% / 50-80% / <50%。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    mastery_map = services.mastery_analyzer.compute_mastery_map(
        teacher_uid, class_id, services.data_service
    )
    advice = await services.advice_generator.generate(
        teacher_uid,
        class_id,
        "homework",
        mastery_map=mastery_map,
        svc=services.data_service,
    )
    students = services.data_service.get_class_students(teacher_uid, class_id)
    tiers: dict[str, list[str]] = {"A": [], "B": [], "C": []}
    for uid in students:
        progress_list = services.data_service.get_mastery_progress(
            teacher_uid, class_id, uid
        )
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
    return ok(
        {
            "tiers": tiers,
            "counts": {tier: len(uids) for tier, uids in tiers.items()},
            "advice": advice.to_markdown(),
        }
    )


__all__ = ["router"]
