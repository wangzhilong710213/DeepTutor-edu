"""Edu API — 班级管理路由（任务书 API-02 班级管理清单）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from deeptutor.api.edu.deps import (
    edu_endpoint,
    effective_uid,
    get_edu_services,
    ok,
    require_teacher,
)
from deeptutor.api.routers.auth import require_auth
from deeptutor.services.auth import TokenPayload

router = APIRouter()


class CreateClassRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    subject_id: str = Field(min_length=1, max_length=50)
    term: str = Field(min_length=1, max_length=50)


class UpdateClassRequest(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    term: str | None = Field(default=None, max_length=50)
    status: str | None = Field(default=None, max_length=20)


class StudentsCSVRequest(BaseModel):
    csv_content: str = Field(min_length=1)


class JoinRequest(BaseModel):
    code: str = Field(min_length=1)


class MasteryPathsRequest(BaseModel):
    mp_ids: list[str] = Field(default_factory=list)


class GrantKBRequest(BaseModel):
    kb_id: str = Field(min_length=1, max_length=200)


@router.post("/classes")
@edu_endpoint
async def create_class(
    body: CreateClassRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    record = services.class_manager.create_class(
        effective_uid(payload), body.name, body.subject_id, body.term
    )
    return ok({"class_id": record.class_id, "kb_id": record.kb_id})


@router.get("/classes")
@edu_endpoint
async def list_classes(
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    classes = services.edu_db.list_classes_for_teacher(effective_uid(payload))
    return ok([_class_dict(item) for item in classes])


@router.get("/my-classes")
@edu_endpoint
async def my_classes(
    payload: TokenPayload | None = Depends(require_auth),
) -> dict[str, Any]:
    """学生视角：我加入的班级列表（班名/学科/学期）。"""
    services = get_edu_services()
    records = services.edu_db.get_classes_for_student(effective_uid(payload))
    return ok([_class_dict(record) for record in records])


@router.post("/classes/join")
@edu_endpoint
async def join_class(
    body: JoinRequest,
    payload: TokenPayload | None = Depends(require_auth),
) -> dict[str, Any]:
    services = get_edu_services()
    joined = services.class_manager.accept_invite_code(body.code, effective_uid(payload))
    if not joined:
        raise ValueError("Invalid, expired, or already used invite code")
    return ok({"joined": True})


@router.get("/classes/{class_id}")
@edu_endpoint
async def get_class(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    record = services.edu_db.get_class(class_id)
    return ok(_class_dict(record))


@router.patch("/classes/{class_id}")
@edu_endpoint
async def update_class(
    class_id: str,
    body: UpdateClassRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    services.edu_db.update_class(
        class_id, name=body.name, term=body.term, status=body.status
    )
    return ok(_class_dict(services.edu_db.get_class(class_id)))


@router.get("/classes/{class_id}/students")
@edu_endpoint
async def list_students(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """教师视角：班级学生名单（uid + 用户名 + 真实姓名）。"""
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    uids = services.edu_db.get_students(class_id)
    from deeptutor.multi_user.identity import get_user_by_id

    students = []
    for uid in uids:
        username = ""
        record = get_user_by_id(uid)
        if record is not None:
            username = str(record[0])
        profile = services.edu_db.get_student_profile(uid)
        students.append(
            {
                "uid": uid,
                "username": username,
                "real_name": profile.display_name if profile is not None else "",
            }
        )
    return ok({"students": students})


@router.delete("/classes/{class_id}")
@edu_endpoint
async def delete_class(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """删除班级及其报名记录（含各学生的班级 KB 授权回收；账号保留）。"""
    services = get_edu_services()
    removed = services.class_manager.delete_class(class_id, effective_uid(payload))
    if not removed:
        raise ValueError("Class not found")
    return ok({"class_id": class_id, "deleted": True})


@router.post("/classes/{class_id}/students")
@edu_endpoint
async def import_students(
    class_id: str,
    body: StudentsCSVRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    result = services.class_manager.enroll_students_csv(
        class_id, effective_uid(payload), body.csv_content
    )
    return ok(
        {
            "enrolled": result.enrolled,
            "skipped": result.skipped,
            "failed": [{"row": row, "reason": reason} for row, reason in result.failed],
        }
    )


@router.delete("/classes/{class_id}/students/{uid}")
@edu_endpoint
async def remove_student(
    class_id: str,
    uid: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """移除学生（同时回收其班级 KB 授权）。"""
    services = get_edu_services()
    services.class_manager.remove_student(class_id, effective_uid(payload), uid)
    return ok({"removed": uid})


@router.get("/classes/{class_id}/invite-code")
@edu_endpoint
async def get_invite_code(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    code = services.class_manager.generate_invite_code(class_id, effective_uid(payload))
    return ok({"code": code})


@router.post("/classes/{class_id}/mastery-paths")
@edu_endpoint
async def bind_mastery_paths(
    class_id: str,
    body: MasteryPathsRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    services = get_edu_services()
    services.class_manager.bind_mastery_paths(
        class_id, effective_uid(payload), body.mp_ids
    )
    return ok({"mastery_path_ids": body.mp_ids})


@router.get("/classes/{class_id}/mastery-topics")
@edu_endpoint
async def discover_mastery_topics(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """自动发现班级各学生 workspace 里真实的 Mastery topic（V2 store，只读）。

    返回 ``{"students": {uid: [{"path_id", "name"}]}, "all_path_ids": [...],
    "currently_bound": [...]}``，前端据此展示真实主题名并一键绑定，
    无需教师手填随机哈希 topic id。
    """
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    discovered = services.class_manager.discover_class_mastery_topics(
        class_id, teacher_uid
    )
    all_ids = sorted({t["path_id"] for items in discovered.values() for t in items})
    record = services.edu_db.get_class(class_id)
    return ok(
        {
            "students": discovered,
            "all_path_ids": all_ids,
            "currently_bound": record.mastery_path_ids if record else [],
        }
    )


class BindDiscoveredRequest(BaseModel):
    """一键绑定：选择要绑定的学生（空 = 全部有 topic 的学生）。"""

    student_uids: list[str] = Field(default_factory=list)


@router.post("/classes/{class_id}/mastery-topics/bind")
@edu_endpoint
async def bind_discovered_mastery_topics(
    class_id: str,
    body: BindDiscoveredRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """一键绑定：把选中（或全部）学生 workspace 里真实 topic 绑定到班级。"""
    services = get_edu_services()
    teacher_uid = effective_uid(payload)
    if body.student_uids:
        target_uids = body.student_uids
    else:
        target_uids = list(services.edu_db.get_students(class_id))
    bound = services.class_manager.bind_discovered_topics(
        class_id, teacher_uid, target_uids
    )
    return ok({"bound": bound, "mastery_path_ids": bound})


# ── 班级知识管理 ────────────────────────────────────────────────────────────


def _kb_status_info(kb_name: str, teacher_uid: str) -> dict[str, Any] | None:
    """Return KB status info or None if not found."""
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.multi_user.paths import get_admin_path_service

    admin_root = get_admin_path_service().get_knowledge_bases_root()
    # Also check teacher workspace
    from deeptutor.multi_user.paths import get_path_service_for_scope, scope_for_user

    teacher_root = (
        get_path_service_for_scope(scope_for_user(teacher_uid, is_admin=False))
        .get_knowledge_bases_root()
    )
    for root in (teacher_root, admin_root):
        if not root.is_dir():
            continue
        try:
            manager = KnowledgeBaseManager(base_dir=str(root))
            if kb_name not in manager.list_knowledge_bases():
                continue
            info = manager.get_info(kb_name)
            return {
                "kb_id": kb_name,
                "status": info.get("status"),
                "rag_provider": info.get("metadata", {}).get("rag_provider", "llamaindex"),
                "doc_count": info.get("statistics", {}).get("raw_documents"),
            }
        except Exception:
            continue
    return None


@router.get("/classes/{class_id}/knowledge-bases")
@edu_endpoint
async def list_class_knowledge_bases(
    class_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """List a class's KBs: main KB, extra granted KBs, and all available KBs."""
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    record = services.edu_db.get_class(class_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Class not found")

    teacher_uid = record.teacher_uid

    # Main class KB
    main_kb_info = _kb_status_info(record.kb_id, teacher_uid) if record.kb_id else None

    # Extra granted KBs
    extra_kb_infos = []
    for kb_id in record.extra_kb_ids:
        info = _kb_status_info(kb_id, teacher_uid)
        if info:
            extra_kb_infos.append(info)

    # All available KBs in teacher's workspace (for the selector)
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.multi_user.paths import get_admin_path_service
    from deeptutor.multi_user.paths import get_path_service_for_scope, scope_for_user

    all_kb_ids: set[str] = set()
    for root in (
        get_path_service_for_scope(scope_for_user(teacher_uid, is_admin=False))
        .get_knowledge_bases_root(),
        get_admin_path_service().get_knowledge_bases_root(),
    ):
        if not root.is_dir():
            continue
        try:
            manager = KnowledgeBaseManager(base_dir=str(root))
            all_kb_ids.update(manager.list_knowledge_bases())
        except Exception:
            continue

    available_kb_infos = []
    granted_ids = {record.kb_id, *record.extra_kb_ids}
    for kb_id in sorted(all_kb_ids):
        if kb_id in granted_ids:
            continue
        info = _kb_status_info(kb_id, teacher_uid)
        if info:
            available_kb_infos.append(info)

    return ok(
        {
            "main_kb": main_kb_info,
            "extra_kbs": extra_kb_infos,
            "available_kbs": available_kb_infos,
        }
    )


@router.post("/classes/{class_id}/knowledge-bases")
@edu_endpoint
async def grant_kb_to_class(
    class_id: str,
    body: GrantKBRequest,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """Grant an additional KB to all students in a class."""
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    record = services.edu_db.get_class(class_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Class not found")

    kb_id = body.kb_id.strip()
    if not kb_id:
        raise ValueError("kb_id is required")

    # Validate KB exists and is ready
    info = _kb_status_info(kb_id, record.teacher_uid)
    if info is None:
        raise ValueError(f"Knowledge base '{kb_id}' not found")

    # Check not already granted
    if kb_id in (record.kb_id, *record.extra_kb_ids):
        return ok({"added": [], "skipped": [kb_id], "errors": []})

    # Add to extra_kb_ids
    new_extra = list(record.extra_kb_ids)
    if kb_id not in new_extra:
        new_extra.append(kb_id)
    services.edu_db.set_class_extra_kbs(class_id, new_extra)

    # Grant to all enrolled students
    student_uids = services.edu_db.get_students(class_id)
    result = services.class_manager._grant_kb_to_students(kb_id, record.teacher_uid, student_uids)

    return ok(
        {
            "added": result["granted"],
            "skipped": result["skipped"],
            "errors": result["errors"],
        }
    )


@router.delete("/classes/{class_id}/knowledge-bases/{kb_id}")
@edu_endpoint
async def revoke_kb_from_class(
    class_id: str,
    kb_id: str,
    payload: TokenPayload | None = Depends(require_teacher),
) -> dict[str, Any]:
    """Revoke a previously-granted extra KB from all class students."""
    services = get_edu_services()
    services.edu_db.assert_teacher_owns_class(effective_uid(payload), class_id)
    record = services.edu_db.get_class(class_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Class not found")

    # Cannot revoke the main class KB
    if kb_id == record.kb_id:
        raise ValueError("Cannot revoke the main class knowledge base")

    if kb_id not in record.extra_kb_ids:
        raise ValueError(f"Knowledge base '{kb_id}' is not granted to this class")

    # Remove from extra_kb_ids
    new_extra = [kid for kid in record.extra_kb_ids if kid != kb_id]
    services.edu_db.set_class_extra_kbs(class_id, new_extra)

    # Revoke from all enrolled students
    student_uids = services.edu_db.get_students(class_id)
    result = services.class_manager._revoke_kb_from_students(kb_id, student_uids)

    return ok(
        {
            "revoked": result["revoked"],
            "errors": result["errors"],
        }
    )


# ── 序列化辅助 ─────────────────────────────────────────────────────────────


def _class_dict(record: Any) -> dict[str, Any] | None:
    if record is None:
        return None
    return {
        "class_id": record.class_id,
        "name": record.name,
        "subject_id": record.subject_id,
        "teacher_uid": record.teacher_uid,
        "term": record.term,
        "kb_id": record.kb_id,
        "mastery_path_ids": record.mastery_path_ids,
        "status": record.status,
        "created_at": record.created_at,
    }


__all__ = ["router"]
