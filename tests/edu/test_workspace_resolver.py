"""INFRA-04 验收测试：WorkspaceResolver 路径解析与 L1 拦截。

覆盖任务书验收标准：
- 所有路径均与 deeptutor/services/ 和 deeptutor/learning/ 的实际实现一致
- 任何 L1 访问尝试抛 PermissionError（白名单机制）
- 路径解析单元测试：mock data/users/ 目录，测试各 surface 解析正确
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.edu.workspace_resolver import WorkspaceResolver


@pytest.fixture
def resolver(tmp_path: Path) -> WorkspaceResolver:
    """Resolver rooted at a mock data/ tree under tmp_path."""
    return WorkspaceResolver(base_data_dir=tmp_path)


def test_mastery_path_file_matches_learning_store(tmp_path: Path, resolver: WorkspaceResolver) -> None:
    """与 LearningStore 布局一致：user/workspace/learning/<book_id>.json。"""
    path = resolver.mastery_path_file("u_stu1", "mp_phy_001")
    expected = (
        tmp_path / "users" / "u_stu1" / "user" / "workspace" / "learning" / "mp_phy_001.json"
    ).resolve()
    assert path == expected


def test_mastery_path_rejects_illegal_ids(resolver: WorkspaceResolver) -> None:
    """与 LearningStore._path 相同的非法字符检查。"""
    for bad_id in ("a/b", "a\\b", "..", "a:b"):
        with pytest.raises(ValueError):
            resolver.mastery_path_file("u_stu1", bad_id)


def test_memory_l2_file_matches_memory_paths(tmp_path: Path, resolver: WorkspaceResolver) -> None:
    """与 deeptutor/services/memory/paths.py 布局一致：memory/L2/<surface>.md。"""
    path = resolver.memory_l2_file("u_stu1", "quiz")
    expected = (tmp_path / "users" / "u_stu1" / "memory" / "L2" / "quiz.md").resolve()
    assert path == expected


def test_memory_l2_whitelist_enforced(resolver: WorkspaceResolver) -> None:
    # 允许的教师域 L2 surface（quiz/notebook/chat/book）
    for allowed in ("quiz", "notebook", "chat", "book"):
        resolver.memory_l2_file("u_stu1", allowed)  # 不抛
    # 其余真实 surface 不在教师白名单 → 拒绝（铁律：教师域只读学情相关摘要）
    for forbidden_surface in ("kb", "partner", "cowriter"):
        with pytest.raises(PermissionError):
            resolver.memory_l2_file("u_stu1", forbidden_surface)
    # 任务书 v2.0 中的旧接口名（实际实现无此 surface）
    with pytest.raises(PermissionError):
        resolver.memory_l2_file("u_stu1", "mastery_path")


def test_memory_l3_file_matches_memory_paths(tmp_path: Path, resolver: WorkspaceResolver) -> None:
    path = resolver.memory_l3_file("u_stu1", "scope")
    expected = (tmp_path / "users" / "u_stu1" / "memory" / "L3" / "scope.md").resolve()
    assert path == expected


def test_memory_l3_whitelist_enforced(resolver: WorkspaceResolver) -> None:
    # 允许的教师域 L3 slot（scope/recent/profile）
    for allowed in ("scope", "recent", "profile"):
        resolver.memory_l3_file("u_stu1", allowed)  # 不抛
    # 其余 L3 slot 不在白名单 → 拒绝
    with pytest.raises(PermissionError):
        resolver.memory_l3_file("u_stu1", "preferences")


def test_question_bank_db_matches_session_store(tmp_path: Path, resolver: WorkspaceResolver) -> None:
    """QB 实际存于 user/chat_history.db 的 notebook_entries 表。"""
    path = resolver.question_bank_db("u_stu1")
    expected = (tmp_path / "users" / "u_stu1" / "user" / "chat_history.db").resolve()
    assert path == expected


def test_l1_trace_file_blocked(resolver: WorkspaceResolver, tmp_path: Path) -> None:
    trace_file = (
        tmp_path / "users" / "u_stu1" / "memory" / "trace" / "quiz" / "2026-08-13.jsonl"
    )
    with pytest.raises(PermissionError):
        resolver.assert_no_l1_access(trace_file)


def test_l1_trace_dir_blocked(resolver: WorkspaceResolver, tmp_path: Path) -> None:
    trace_dir = tmp_path / "users" / "u_stu1" / "memory" / "trace"
    with pytest.raises(PermissionError):
        resolver.assert_no_l1_access(trace_dir)
    with pytest.raises(PermissionError):
        resolver.assert_no_l1_access(trace_dir / "quiz")


def test_non_l1_paths_pass(resolver: WorkspaceResolver) -> None:
    """L2/L3/learning/QB 路径必须能通过 L1 拦截。"""
    resolver.assert_no_l1_access(resolver.memory_l2_file("u_stu1", "quiz"))
    resolver.assert_no_l1_access(resolver.memory_l3_file("u_stu1", "scope"))
    resolver.assert_no_l1_access(resolver.mastery_path_file("u_stu1", "mp_1"))
    resolver.assert_no_l1_access(resolver.question_bank_db("u_stu1"))


def test_l1_detection_ignores_sibling_dirs(resolver: WorkspaceResolver, tmp_path: Path) -> None:
    """仅 memory/trace 连续段触发拦截，形似路径（如 trace 在其他位置）不误伤。"""
    other_trace = tmp_path / "users" / "u_stu1" / "notebook" / "trace" / "notes.md"
    resolver.assert_no_l1_access(other_trace)


def test_paths_are_under_own_workspace(resolver: WorkspaceResolver, tmp_path: Path) -> None:
    """解析出的路径必须落在对应 uid 的 workspace 内。"""
    users_root = (tmp_path / "users").resolve()
    for path in (
        resolver.mastery_path_file("u_stu1", "mp_1"),
        resolver.memory_l2_file("u_stu1", "quiz"),
        resolver.memory_l3_file("u_stu1", "recent"),
        resolver.question_bank_db("u_stu1"),
    ):
        assert path.is_relative_to(users_root / "u_stu1")


def test_legacy_memory_migration_does_not_touch_student_tree(
    resolver: WorkspaceResolver, tmp_path: Path
) -> None:
    """F3 防回归：v1.6.4 legacy memory 迁移只作用于管理员单用户树。

    上游 ``PathService.migrate_legacy_memory_markdown``（``data/user/workspace/memory``
    → ``data/memory``）仅在 ``workspace_root == <project>/data`` 时执行。学生
    per-user 树（edu 学情唯一读取面）的 workspace root 是
    ``data/users/<uid>``，因此该迁移对学生树必须零动作——老式
    ``user/workspace/memory`` 残留不得被移动/删除，edu 读取点只认新布局
    ``<users-root>/<uid>/memory``。
    """
    # 构造学生树老式布局残留（users/u_stu1/user/workspace/memory/L3/recent.md）
    legacy_l3 = (
        tmp_path / "users" / "u_stu1" / "user" / "workspace" / "memory" / "L3" / "recent.md"
    )
    legacy_l3.parent.mkdir(parents=True)
    legacy_l3.write_text("旧布局 L3 残留", encoding="utf-8")

    service = resolver.path_service_for("u_stu1")
    # 对 per-user workspace root 调用迁移必须无动作（返回 False，不搬不移）
    assert service.migrate_legacy_memory_markdown() is False
    assert legacy_l3.exists()  # 残留原封不动

    # edu 读取点仍解析到新布局 data/users/<uid>/memory，与迁移前逐字节一致
    assert service.get_memory_dir() == (tmp_path / "users" / "u_stu1" / "memory").resolve()
    assert resolver.memory_l3_file("u_stu1", "recent") == (
        tmp_path / "users" / "u_stu1" / "memory" / "L3" / "recent.md"
    ).resolve()
