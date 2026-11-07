"""Edu API — 报表路由（生成/状态/错题汇总/学生明细/建议/导出/历史）。"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any
import zipfile

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from deeptutor.api.edu.deps import (
    edu_endpoint,
    effective_uid,
    get_edu_services,
    ok,
    require_teacher,
)
from deeptutor.services.auth import TokenPayload

router = APIRouter()


def _compute_mastery_map(services: Any, teacher_uid: str, class_id: str) -> Any:
    return services.mastery_analyzer.compute_mastery_map(
        teacher_uid, class_id, services.data_service
    )


@router.post("/classes/{class_id}/reports/generate")
@edu_endpoint
async def generate_report(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
    fmt: str = Query(default="csv", pattern="^(csv|xlsx|md)$"),
    period_days: int | None = Query(default=None, ge=1),
    chapter: str | None = Query(default=None),
    anonymize: bool = Query(default=True),
) -> dict[str, Any]:
    """异步生成三张报表，立即返回 task_id（前端轮询 status）。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    mastery_map = _compute_mastery_map(services, teacher_uid, class_id)
    task_id = services.exporter.start_generate(
        teacher_uid,
        class_id,
        fmt,
        period_days=period_days,
        chapter=chapter,
        anonymize=anonymize,
        mastery_map=mastery_map,
    )
    return ok({"task_id": task_id})


@router.get("/classes/{class_id}/reports/status/{task_id}")
@edu_endpoint
async def report_status(
    class_id: str,
    task_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    return ok(services.exporter.get_status(task_id))


@router.get("/classes/{class_id}/reports/wrong-questions")
@edu_endpoint
async def wrong_questions_summary(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """表1 最新数据：班级错题汇总（JSON）。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    mastery_map = _compute_mastery_map(services, teacher_uid, class_id)
    students = services.data_service.get_class_students(teacher_uid, class_id)
    rows = []
    for objective in mastery_map.objectives:
        wrong_students = 0
        for uid in students:
            items = services.data_service.get_wrong_questions(teacher_uid, class_id, uid)
            if any(
                objective.name in item.question or objective.name in item.explanation
                for item in items
            ):
                wrong_students += 1
        rows.append(
            {
                "objective_name": objective.name,
                "chapter": objective.chapter,
                "wrong_students": wrong_students,
                "wrong_rate": round((wrong_students / len(students)) if students else 0.0, 3),
                "bottleneck_score": objective.bottleneck_score,
            }
        )
    return ok(rows)


@router.get("/classes/{class_id}/reports/student/{uid}")
@edu_endpoint
async def student_detail(
    class_id: str,
    uid: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """表2 学生错题明细（JSON，教师前端可自行脱敏展示）。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    items = services.data_service.get_wrong_questions(teacher_uid, class_id, uid)
    progress_list = services.data_service.get_mastery_progress(teacher_uid, class_id, uid)
    return ok(
        {
            "student_uid": uid,
            "wrong_questions": [
                {
                    "question_id": item.question_id,
                    "question_preview": item.question[:50],
                    "correct_answer": item.correct_answer,
                    "explanation": item.explanation,
                    "session_id": item.session_id,
                    "created_at": item.created_at,
                }
                for item in items
            ],
            "mastery_progress": [
                {
                    "mp_id": item.mp_id,
                    "current_stage": item.current_stage,
                    "quiz_attempts": item.quiz_attempts,
                    "error_records": item.error_records,
                    "review_due": item.review_due,
                }
                for item in progress_list
            ],
        }
    )


@router.get("/classes/{class_id}/reports/advice")
@edu_endpoint
async def advice(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
    type: str = Query(default="next_class", pattern="^(next_class|homework|review|priority)$"),
) -> dict[str, Any]:
    """教学建议（四类可单独请求：?type=next_class|homework|review|priority）。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    mastery_map = _compute_mastery_map(services, teacher_uid, class_id)
    patterns = (
        await services.error_analyzer.analyze(
            teacher_uid, class_id, mastery_map.objectives[:3], services.data_service
        )
        if type == "next_class"
        else []
    )
    advice_result = await services.advice_generator.generate(
        teacher_uid,
        class_id,
        type,
        mastery_map=mastery_map,
        error_patterns=patterns,
        svc=services.data_service,
    )
    return ok(
        {
            "type": advice_result.type,
            "title": advice_result.title,
            "items": advice_result.items,
            "markdown": advice_result.to_markdown(),
            "degraded": advice_result.degraded,
        }
    )


@router.post("/classes/{class_id}/reports/export")
@edu_endpoint
async def export_report(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
    format: str = Query(default="csv", pattern="^(csv|xlsx|md)$"),
) -> StreamingResponse:
    """同步生成三张表并打包下载（Content-Disposition: attachment）。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    mastery_map = _compute_mastery_map(services, teacher_uid, class_id)
    from deeptutor.edu.teacher.report.exporter import ReportRequest

    request = ReportRequest(
        task_id="export",
        teacher_uid=teacher_uid,
        class_id=class_id,
        fmt=format,
    )
    artifacts = services.exporter.generate_artifacts(
        request, mastery_map=mastery_map
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in artifacts:
            archive.write(path, arcname=Path(path).name)
    buffer.seek(0)
    filename = f"edu_report_{class_id}.zip"
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/classes/{class_id}/reports/history")
@edu_endpoint
async def report_history(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    return ok(services.edu_db.list_report_records(class_id))


__all__ = ["router"]
