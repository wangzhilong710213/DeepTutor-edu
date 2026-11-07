"""Edu API — 家长域路由（绑定管理/手动推送/推送历史）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from deeptutor.api.edu.deps import (
    edu_endpoint,
    effective_uid,
    get_edu_services,
    ok,
    require_teacher,
)
from deeptutor.api.routers.auth import require_auth
from deeptutor.edu.parent.link_manager import IMRoute, ReportPolicy
from deeptutor.services.auth import TokenPayload

router = APIRouter()


class IMRouteBody(BaseModel):
    channel: str = Field(min_length=1, max_length=30)
    id: str = Field(min_length=1, max_length=200)


class ReportPolicyBody(BaseModel):
    cadence: str = Field(pattern="^(weekly|daily)$")
    day: int = Field(default=0, ge=0, le=6)
    hour: int = Field(default=20, ge=0, le=23)


class CreateLinkRequest(BaseModel):
    student_uid: str = Field(min_length=1)
    parent_uid: str | None = None
    routes: list[IMRouteBody] = Field(min_length=1)
    policy: ReportPolicyBody


class UpdatePolicyRequest(BaseModel):
    policy: ReportPolicyBody


class PushRequest(BaseModel):
    class_id: str = Field(min_length=1)


def _link_dict(link: Any) -> dict[str, Any]:
    return {
        "link_id": link.link_id,
        "student_uid": link.student_uid,
        "parent_uid": link.parent_uid,
        "im_routes": link.im_routes,
        "report_policy": link.report_policy,
        "status": link.status,
        "created_at": link.created_at,
    }


@router.post("/parents/links")
@edu_endpoint
async def create_link(
    body: CreateLinkRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    manager = services.link_manager
    link = manager.create_link(
        effective_uid(payload),
        body.student_uid,
        [IMRoute(channel=route.channel, id=route.id) for route in body.routes],
        ReportPolicy(cadence=body.policy.cadence, day=body.policy.day, hour=body.policy.hour),
        parent_uid=body.parent_uid,
    )
    return ok(_link_dict(link))


@router.get("/parents/{uid}/links")
@edu_endpoint
async def list_links(
    uid: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    links = services.link_manager.list_links(uid, effective_uid(payload))
    return ok([_link_dict(link) for link in links])


@router.patch("/parents/links/{link_id}")
@edu_endpoint
async def update_link_policy(
    link_id: str,
    body: UpdatePolicyRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.link_manager.update_policy(
        link_id,
        effective_uid(payload),
        ReportPolicy(cadence=body.policy.cadence, day=body.policy.day, hour=body.policy.hour),
    )
    return ok({"link_id": link_id, "updated": True})


@router.delete("/parents/links/{link_id}")
@edu_endpoint
async def delete_link(
    link_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.link_manager.delete_link(link_id, effective_uid(payload))
    return ok({"link_id": link_id, "deleted": True})


@router.post("/parents/push")
@edu_endpoint
async def push_now(
    body: PushRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """手动触发推送（绕过调度立即执行）。"""
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), body.class_id)
    result = await services.scheduler.trigger_now(body.class_id)
    return ok(
        {
            "class_id": result.class_id,
            "trigger": result.trigger,
            "sent": result.sent,
            "archived": result.archived,
            "failed": result.failed,
        }
    )


@router.get("/parents/push/history")
@edu_endpoint
async def push_history(
    payload: TokenPayload | None = Depends(require_auth),
    class_id: str | None = Query(default=None),
    student_uid: str | None = Query(default=None),
) -> dict[str, Any]:
    """推送历史：教师看班级范围；家长仅看自己孩子的（report_own_child）。

    角色判定：有教师档案 → 教师；有家长绑定 → 家长（仅自己的记录）；
    都不是 → 403（roles.py: parent 调用非推送历史 API 的权限矩阵一致）。
    """
    services = get_edu_services()
    uid = effective_uid(payload)

    is_teacher = services.edu_db.get_teacher_profile(uid) is not None
    if not is_teacher:
        links = services.edu_db.get_parent_links_for_parent(uid)
        if not links:
            raise PermissionError("push history requires a teacher or parent account")
        # 家长：仅自己孩子的推送记录
        records: list[dict[str, Any]] = []
        for link in links:
            for child_class in services.edu_db.classes_containing_student(link.student_uid):
                records.extend(
                    item
                    for item in services.edu_db.list_report_records(child_class)
                    if item["report_type"] == "parent_report"
                )
        return ok(records)

    # 教师：班级范围（默认全部自己的班级）
    if class_id:
        services.edu_db.assert_teacher_owns_class(uid, class_id)
        records = [
            item
            for item in services.edu_db.list_report_records(class_id)
            if item["report_type"] == "parent_report"
        ]
        return ok(records)
    all_records: list[dict[str, Any]] = []
    for record in services.edu_db.list_classes_for_teacher(uid):
        all_records.extend(
            item
            for item in services.edu_db.list_report_records(record.class_id)
            if item["report_type"] == "parent_report"
        )
    return ok(all_records)


__all__ = ["router"]
