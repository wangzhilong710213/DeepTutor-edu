"""教育扩展角色与权限（扩展 deeptutor/multi_user/，不修改其任何文件）。

``deeptutor/multi_user/models.py`` 将角色硬编码为 ``Literal["admin", "user"]``。
教师/家长在 multi_user 的账户体系中仍然是 ``user`` 角色；本模块在其上
叠加一层 edu 权限矩阵，作为教师域/家长域所有 API 的角色校验依据。

设计原则：

* deny-by-default —— 未登记的 permission 一律拒绝，避免拼写错误导致权限
  意外放行；
* ``forbidden`` 优先于 ``can_read``/``can_write``，隐私红线（L1 原始对话、
  跨班级数据、学生工作区写入）不可被任何 allow 覆盖；
* 只抛内置 ``PermissionError``（HTTP 层可统一映射为 403）。
"""

from __future__ import annotations

from typing import Literal

# 扩展角色权限矩阵。
# ``can_read``/``can_write`` 为白名单，``forbidden`` 为绝对禁止项。
EDU_ROLES: dict[str, dict[str, list[str]]] = {
    "teacher": {
        "can_read": [
            "class_own",  # 只能读自己班级
            "mastery_path",  # data/users/<uid>/... 中的 Mastery Path 进度（只读）
            "memory_l2_l3",  # L2/L3 记忆摘要（不读 L1 原始对话）
            "question_bank",  # QB 错题条目
            "iae_attribution",  # IAE 归因结果
        ],
        "can_write": [
            "iae_confirmation",  # 确认/纠正 IAE 归因
            "class_manage",  # 创建/管理自己的班级
            "parent_link",  # 配置家长绑定
        ],
        "forbidden": [
            "memory_l1",  # L1 原始对话（隐私保护，绝对禁止）
            "class_other",  # 跨班级数据
            "student_workspace_write",  # 写入学生工作区（绝对禁止）
        ],
    },
    "parent": {
        "can_read": [
            "report_own_child",  # 仅查看自己孩子的报告推送历史
        ],
        "can_write": [],
        "forbidden": [
            "student_workspace",  # 完全不访问学生工作区
            "class_data",
        ],
    },
}

EduRole = Literal["teacher", "parent"]
AccessKind = Literal["read", "write"]


def is_edu_role(role: object) -> bool:
    """Return True if *role* is an edu extension role (teacher/parent)."""
    return role in EDU_ROLES


def can_access(role: str, kind: AccessKind, permission: str) -> bool:
    """Return True if *role* may perform the *kind* of access on *permission*.

    Args:
        role: edu role name ("teacher" or "parent").
        kind: "read" or "write".
        permission: permission key as listed in ``EDU_ROLES``.

    Returns:
        False for unknown roles, unknown permissions, or forbidden entries.
    """
    if not is_edu_role(role):
        return False
    spec = EDU_ROLES[role]
    if permission in spec["forbidden"]:
        return False
    if kind not in ("read", "write"):
        return False
    return permission in spec[("can_read" if kind == "read" else "can_write")]


def assert_can_access(role: str, kind: AccessKind, permission: str) -> None:
    """Raise ``PermissionError`` unless :func:`can_access` allows the access.

    Used by the teacher/parent service layers before touching any student
    data. Every public edu API must pass through this check (or an EduDB
    ownership assertion) before reading a workspace path.

    Args:
        role: edu role name ("teacher" or "parent").
        kind: "read" or "write".
        permission: permission key as listed in ``EDU_ROLES``.

    Raises:
        ValueError: if *role* is not a registered edu role — callers must not
            feed admin/user accounts through the edu permission matrix.
        PermissionError: if the access is not allowed (unknown permission or
            forbidden entry included).
    """
    if not is_edu_role(role):
        raise ValueError(f"Unknown edu role: {role!r} (expected 'teacher' or 'parent')")
    spec = EDU_ROLES[role]
    if permission in spec["forbidden"]:
        raise PermissionError(
            f"role={role!r} is forbidden from {kind} access to {permission!r}"
        )
    if kind not in ("read", "write"):
        raise ValueError(f"Invalid access kind: {kind!r}")
    allowed = spec["can_read"] if kind == "read" else spec["can_write"]
    if permission not in allowed:
        raise PermissionError(
            f"role={role!r} has no {kind} permission for {permission!r}"
        )


__all__ = [
    "AccessKind",
    "EDU_ROLES",
    "EduRole",
    "assert_can_access",
    "can_access",
    "is_edu_role",
]
