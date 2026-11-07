"""PARENT-01 验收测试：ParentLinkManager。

验收标准：
- 只有该学生所在班级的教师才能创建/修改绑定
- 同一学生可绑定多个家长、多条渠道路由
- 渠道凭据（Token 等）不存 edu.db
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.parent.link_manager import (
    IMRoute,
    ParentLinkManager,
    ReportPolicy,
    SUPPORTED_CHANNELS,
)
from deeptutor.edu.storage import EduStorage


@pytest.fixture
def env(tmp_path: Path) -> dict:
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t_math1", "数学老师", ["math"])
    edu_db.create_teacher_profile("t_phy2", "物理老师", ["physics"])
    edu_db.create_class(
        class_id="c_math1",
        name="数学一班",
        subject_id="math",
        teacher_uid="t_math1",
        term="2026fall",
        kb_id="kb_math_c_math1",
    )
    edu_db.create_class(
        class_id="c_phy2",
        name="物理一班",
        subject_id="physics",
        teacher_uid="t_phy2",
        term="2026fall",
        kb_id="kb_phy_c_phy2",
    )
    edu_db.enroll_student("c_math1", "u_stu1", "e_1")
    return {"manager": ParentLinkManager(edu_db=edu_db, storage=storage), "edu_db": edu_db}


def test_create_and_list_links(env: dict) -> None:
    manager: ParentLinkManager = env["manager"]
    link = manager.create_link(
        "t_math1",
        "u_stu1",
        [IMRoute(channel="wecom", id="parent_wx_1"), IMRoute(channel="telegram", id="tg_1")],
        ReportPolicy(cadence="weekly", day=0, hour=20),
        parent_uid="u_parent1",
    )
    assert link.link_id.startswith("pl_")
    assert link.report_policy == {"cadence": "weekly", "day": 0, "hour": 20}

    links = manager.list_links("u_stu1", "t_math1")
    assert len(links) == 1
    assert [route["channel"] for route in links[0].im_routes] == ["wecom", "telegram"]


def test_cross_teacher_forbidden(env: dict) -> None:
    """只有该学生所在班级的教师才能操作（跨师/跨班 → PermissionError）。"""
    manager: ParentLinkManager = env["manager"]
    with pytest.raises(PermissionError):
        manager.create_link(
            "t_phy2", "u_stu1", [IMRoute(channel="wecom", id="x")],
            ReportPolicy(cadence="weekly"),
        )
    # 学生不在任何 t_math1 的班级？—— 在；但教师 B 也没有该学生
    link = manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="x")],
        ReportPolicy(cadence="weekly"),
    )
    with pytest.raises(PermissionError):
        manager.update_policy(link.link_id, "t_phy2", ReportPolicy(cadence="daily"))
    with pytest.raises(PermissionError):
        manager.delete_link(link.link_id, "t_phy2")
    with pytest.raises(PermissionError):
        manager.list_links("u_stu1", "t_phy2")


def test_multiple_parents_and_policy_update(env: dict) -> None:
    manager: ParentLinkManager = env["manager"]
    first = manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="mom")],
        ReportPolicy(cadence="weekly", day=6, hour=21), parent_uid="u_mom",
    )
    second = manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="weixin", id="dad")],
        ReportPolicy(cadence="daily", hour=19), parent_uid="u_dad",
    )
    links = manager.list_links("u_stu1", "t_math1")
    assert len(links) == 2

    manager.update_policy(first.link_id, "t_math1", ReportPolicy(cadence="daily", hour=20))
    updated = [link for link in manager.list_links("u_stu1", "t_math1") if link.link_id == first.link_id][0]
    assert updated.report_policy == {"cadence": "daily", "day": 0, "hour": 20}
    assert [link for link in manager.list_links("u_stu1", "t_math1") if link.link_id == second.link_id][0].report_policy["cadence"] == "daily"


def test_credentials_not_stored_in_edu_db(env: dict) -> None:
    """渠道凭据（Token 等）不存 edu.db —— 只存 {channel, id} 路由。"""
    manager: ParentLinkManager = env["manager"]
    manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="parent_wx_1")],
        ReportPolicy(cadence="weekly"),
    )
    import sqlite3

    with sqlite3.connect(env["edu_db"].db_path) as connection:
        raw = connection.execute("SELECT im_routes FROM ParentLink").fetchone()[0]
    routes = __import__("json").loads(raw)
    assert routes == [{"channel": "wecom", "id": "parent_wx_1"}]
    assert all("token" not in str(key).lower() for key in routes[0])


def test_validation(env: dict) -> None:
    manager: ParentLinkManager = env["manager"]
    with pytest.raises(ValueError):
        manager.create_link("t_math1", "u_stu1", [], ReportPolicy(cadence="weekly"))
    with pytest.raises(ValueError):
        manager.create_link(
            "t_math1", "u_stu1", [IMRoute(channel="unsupported_ch", id="x")],
            ReportPolicy(cadence="weekly"),
        )
    with pytest.raises(ValueError):
        manager.create_link(
            "t_math1", "u_stu1", [IMRoute(channel="wecom", id="x")],
            ReportPolicy(cadence="monthly"),
        )
    with pytest.raises(ValueError):
        manager.create_link(
            "t_math1", "u_stu1", [IMRoute(channel="wecom", id="x")],
            ReportPolicy(cadence="weekly", day=9),
        )


def test_links_for_parent(env: dict) -> None:
    manager: ParentLinkManager = env["manager"]
    manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="mom")],
        ReportPolicy(cadence="weekly"), parent_uid="u_mom",
    )
    assert [link.parent_uid for link in manager.links_for_parent("u_mom")] == ["u_mom"]
    assert manager.links_for_parent("u_nobody") == []


def test_supported_channels() -> None:
    assert {"wecom", "qq_napcat", "telegram", "feishu", "dingtalk"} <= SUPPORTED_CHANNELS
