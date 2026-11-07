"""INFRA-01 验收测试：角色扩展与权限矩阵。

覆盖任务书验收标准：
- teacher 跨班级访问抛 PermissionError
- parent 调用非推送历史 API 权限拒绝
- 新增角色不破坏现有 multi_user/ 中 admin/user 的任何行为
"""

from __future__ import annotations

import pytest

from deeptutor.edu.roles import EDU_ROLES, assert_can_access, can_access, is_edu_role


def test_teacher_can_read_own_class() -> None:
    assert can_access("teacher", "read", "class_own")
    assert_can_access("teacher", "read", "class_own")  # no exception


def test_teacher_cross_class_raises_permission_error() -> None:
    """跨班级数据（class_other）是 teacher 的绝对禁止项。"""
    assert not can_access("teacher", "read", "class_other")
    with pytest.raises(PermissionError):
        assert_can_access("teacher", "read", "class_other")


def test_teacher_l1_memory_forbidden() -> None:
    """L1 原始对话是 teacher 的隐私红线。"""
    with pytest.raises(PermissionError):
        assert_can_access("teacher", "read", "memory_l1")


def test_teacher_student_workspace_write_forbidden() -> None:
    """写入学生工作区绝对禁止（铁律①）。"""
    with pytest.raises(PermissionError):
        assert_can_access("teacher", "write", "student_workspace_write")


def test_teacher_write_permissions() -> None:
    for permission in ("iae_confirmation", "class_manage", "parent_link"):
        assert_can_access("teacher", "write", permission)


def test_parent_only_report_own_child() -> None:
    """parent 只能读自己孩子的报告推送历史。"""
    assert_can_access("parent", "read", "report_own_child")
    with pytest.raises(PermissionError):
        assert_can_access("parent", "read", "class_data")
    with pytest.raises(PermissionError):
        assert_can_access("parent", "read", "student_workspace")


def test_parent_has_no_write_permissions() -> None:
    assert EDU_ROLES["parent"]["can_write"] == []
    with pytest.raises(PermissionError):
        assert_can_access("parent", "write", "parent_link")


def test_unknown_permission_denied_by_default() -> None:
    """未登记 permission 一律拒绝（deny-by-default，防拼写放行）。"""
    assert not can_access("teacher", "read", "class_owm")  # typo
    with pytest.raises(PermissionError):
        assert_can_access("teacher", "read", "class_owm")


def test_admin_and_user_are_not_edu_roles() -> None:
    """multi_user 现有 admin/user 角色与 edu 权限矩阵互不影响。"""
    assert not is_edu_role("admin")
    assert not is_edu_role("user")
    with pytest.raises(ValueError):
        assert_can_access("admin", "read", "class_own")
    with pytest.raises(ValueError):
        assert_can_access("user", "read", "class_own")


def test_forbidden_checked_before_allow() -> None:
    """forbidden 优先：即使权限名也出现在白名单里也拒绝（防御性约定）。"""
    assert "student_workspace" in EDU_ROLES["parent"]["forbidden"]
    assert not can_access("parent", "read", "student_workspace")
