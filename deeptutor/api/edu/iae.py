"""Edu API — IAE 归因确认队列路由。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from deeptutor.api.edu.deps import (
    edu_endpoint,
    effective_uid,
    get_edu_services,
    ok,
    require_teacher,
)
from deeptutor.services.auth import TokenPayload

router = APIRouter()


class ConfirmActionRequest(BaseModel):
    action: Literal["confirm", "correct", "mark_cross"]
    correct_subject: str | None = Field(default=None, max_length=50)
    subjects: list[str] | None = Field(default=None)


@router.get("/iae/pending")
@edu_endpoint
async def list_pending(
    class_id: str = Query(min_length=1),
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    cards = services.iae_queue.list_pending(effective_uid(payload), class_id)
    return ok(
        [
            {
                "conf_id": card.conf_id,
                "class_id": card.class_id,
                "student_uid": card.student_uid,
                "suggested_subject": card.suggested_subject,
                "confidence": card.confidence,
                "conflict": card.conflict,
                "summary": card.summary,
            }
            for card in cards
        ]
    )


@router.post("/iae/confirm/{conf_id}")
@edu_endpoint
async def confirm_action(
    conf_id: str,
    body: ConfirmActionRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    if body.action == "confirm":
        services.iae_queue.confirm(conf_id, teacher_uid)
    elif body.action == "correct":
        if not body.correct_subject:
            raise ValueError("correct_subject is required for action='correct'")
        services.iae_queue.correct(conf_id, teacher_uid, body.correct_subject)
    else:
        if not body.subjects:
            raise ValueError("subjects is required for action='mark_cross'")
        services.iae_queue.mark_cross(conf_id, teacher_uid, body.subjects)
    return ok({"conf_id": conf_id, "action": body.action})


@router.get("/iae/stats")
@edu_endpoint
async def iae_stats(
    class_id: str = Query(min_length=1),
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    stats = services.iae_queue.get_stats(effective_uid(payload), class_id)
    return ok(
        {
            "week_confirmed": stats.week_confirmed,
            "accuracy": stats.accuracy,
        }
    )


__all__ = ["router"]
