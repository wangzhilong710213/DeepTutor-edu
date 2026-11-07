"""PARENT-01 — ParentLinkManager（家长绑定管理）。

* 只有该学生所在班级的教师才能创建/修改绑定（跨班/跨师抛 PermissionError）；
* 同一学生可绑定多个家长、多条渠道路由；
* 渠道凭据（Token 等）不存 edu.db —— edu.db 只存渠道路由
  ``{channel, id}``，凭据按项目规范存 ``data/system/user-secrets/``。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any
from uuid import uuid4

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage

# 支持渠道（与 deeptutor/partners/channels/ 实现对齐）
SUPPORTED_CHANNELS = frozenset({"wecom", "qq_napcat", "telegram", "feishu", "dingtalk", "weixin"})


@dataclass(frozen=True, slots=True)
class IMRoute:
    """One delivery route for a parent."""

    channel: str  # "wecom"|"qq_napcat"|"telegram"|"feishu"|"dingtalk"
    id: str  # 家长在该渠道的接收 ID


@dataclass(frozen=True, slots=True)
class ReportPolicy:
    """Push cadence policy."""

    cadence: str  # "weekly" | "daily"
    day: int = 0  # 0=周一 … 6=周日（weekly 用）
    hour: int = 20  # 推送小时（建议 18-21）


@dataclass(frozen=True, slots=True)
class ParentLinkRecord:
    """ParentLink 视图（与 EduDB.ParentLink 对齐的对外形态）。"""

    link_id: str
    student_uid: str
    parent_uid: str | None
    im_routes: list[dict[str, Any]]
    report_policy: dict[str, Any]
    status: str
    created_at: int


def _validate_routes(routes: list[IMRoute]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for route in routes:
        if route.channel not in SUPPORTED_CHANNELS:
            raise ValueError(f"Unsupported channel: {route.channel!r}")
        if not str(route.id).strip():
            raise ValueError("IMRoute.id must not be empty")
        normalized.append(asdict(route))
    return normalized


def _validate_policy(policy: ReportPolicy) -> dict[str, Any]:
    if policy.cadence not in {"weekly", "daily"}:
        raise ValueError("ReportPolicy.cadence must be 'weekly' or 'daily'")
    if not 0 <= policy.day <= 6:
        raise ValueError("ReportPolicy.day must be 0..6 (0=周一)")
    if not 0 <= policy.hour <= 23:
        raise ValueError("ReportPolicy.hour must be 0..23")
    return asdict(policy)


class ParentLinkManager:
    """CRUD for parent bindings, guarded by class ownership."""

    def __init__(self, edu_db: EduDB | None = None, storage: EduStorage | None = None) -> None:
        self.edu_db = edu_db or EduDB()
        self.storage = storage or EduStorage()

    def create_link(
        self,
        teacher_uid: str,
        student_uid: str,
        routes: list[IMRoute],
        policy: ReportPolicy,
        *,
        parent_uid: str | None = None,
    ) -> ParentLinkRecord:
        """Bind a parent to a student. The teacher must own a class the
        student is enrolled in."""
        if not routes:
            raise ValueError("At least one IMRoute is required")
        self._assert_teacher_owns_student(teacher_uid, student_uid)
        link = self.edu_db.create_parent_link(
            link_id=f"pl_{uuid4().hex[:12]}",
            student_uid=student_uid,
            parent_uid=parent_uid,
            im_routes=_validate_routes(routes),
            report_policy=_validate_policy(policy),
        )
        return self._to_record(link)

    def update_policy(self, link_id: str, teacher_uid: str, policy: ReportPolicy) -> None:
        """Update the push policy of a link (ownership-checked)."""
        self._assert_owns_link(teacher_uid, link_id)
        self.edu_db.update_parent_link_policy(link_id, _validate_policy(policy))

    def delete_link(self, link_id: str, teacher_uid: str) -> None:
        """Unbind a parent link (ownership-checked)."""
        self._assert_owns_link(teacher_uid, link_id)
        self.edu_db.delete_parent_link(link_id)

    def list_links(self, student_uid: str, teacher_uid: str) -> list[ParentLinkRecord]:
        """List bindings of a student (ownership-checked)."""
        self._assert_teacher_owns_student(teacher_uid, student_uid)
        return [self._to_record(link) for link in self.edu_db.get_parent_links(student_uid)]

    def links_for_parent(self, parent_uid: str) -> list[ParentLinkRecord]:
        """Bindings where *parent_uid* is the linked parent account."""
        return [
            self._to_record(link)
            for link in self.edu_db.get_parent_links_for_parent(parent_uid)
        ]

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _assert_teacher_owns_student(self, teacher_uid: str, student_uid: str) -> None:
        """教师必须拥有该学生所在班级之一。"""
        class_ids = self.edu_db.classes_containing_student(student_uid)
        for class_id in class_ids:
            try:
                self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
                return
            except PermissionError:
                continue
        raise PermissionError(
            f"teacher_uid={teacher_uid!r} owns no class containing student_uid={student_uid!r}"
        )

    def _assert_owns_link(self, teacher_uid: str, link_id: str) -> None:
        link = self.edu_db.get_parent_link(link_id)
        if link is None:
            raise PermissionError(f"Parent link not found: {link_id!r}")
        self._assert_teacher_owns_student(teacher_uid, link.student_uid)

    @staticmethod
    def _to_record(link: Any) -> ParentLinkRecord:
        return ParentLinkRecord(
            link_id=link.link_id,
            student_uid=link.student_uid,
            parent_uid=link.parent_uid,
            im_routes=link.im_routes,
            report_policy=link.report_policy,
            status=link.status,
            created_at=link.created_at,
        )


__all__ = [
    "IMRoute",
    "ParentLinkManager",
    "ParentLinkRecord",
    "ReportPolicy",
    "SUPPORTED_CHANNELS",
]
