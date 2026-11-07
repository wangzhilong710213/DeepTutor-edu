"""PARENT-05 验收测试：ReportScheduler。

验收标准：
- 支持 weekly（每周指定星期+小时）和 daily（每天指定小时）
- 重启后不丢失推送计划（持久化到 edu.db 或文件）
- 手动触发 API 可绕过调度立即执行
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.parent.link_manager import IMRoute, ParentLinkManager, ReportPolicy
from deeptutor.edu.parent.report_dispatcher import ReportDispatcher
from deeptutor.edu.parent.scheduler import ReportScheduler
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
from deeptutor.edu.workspace_resolver import WorkspaceResolver

# 固定"现在"：周三 2026-08-12 21:00 本地时间（weekday=2）。
# 用朴素本地 datetime 构造时间戳，使 hour/周几 断言与机器时区无关。
NOW_TS = datetime(2026, 8, 12, 21, 0).timestamp()


@pytest.fixture
def env(tmp_path: Path) -> dict:
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t_math1", "张老师", ["math"])
    edu_db.create_class(
        class_id="c_math1",
        name="数学一班",
        subject_id="math",
        teacher_uid="t_math1",
        term="2026fall",
        kb_id="kb_math_c_math1",
        mastery_path_ids=["mp_math_1"],
    )
    edu_db.enroll_student("c_math1", "u_stu1", "e_1")

    sent: list[tuple[str, str, str]] = []

    async def fake_send(channel: str, chat_id: str, content: str) -> None:
        sent.append((channel, chat_id, content))

    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    dispatcher = ReportDispatcher(
        edu_db=edu_db,
        resolver=resolver,
        storage=storage,
        data_service=WorkspaceDataService(edu_db=edu_db, resolver=resolver, storage=storage),
        send_fn=fake_send,
    )
    scheduler = ReportScheduler(
        edu_db=edu_db, storage=storage, dispatcher=dispatcher, now_fn=lambda: NOW_TS
    )
    return {
        "scheduler": scheduler,
        "edu_db": edu_db,
        "storage": storage,
        "sent": sent,
        "tmp": tmp_path,
    }


def _seed_link(env: dict, policy: ReportPolicy) -> None:
    manager = ParentLinkManager(edu_db=env["edu_db"], storage=env["storage"])
    manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="parent_wx_1")], policy
    )


def _write_progress(tmp_path: Path, uid: str) -> None:
    path = tmp_path / "users" / uid / "user" / "workspace" / "learning" / "mp_math_1.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "book_id": "mp_math_1",
                "current_stage": "practice",
                "current_module_id": "mod_1",
                "modules": [
                    {
                        "id": "mod_1",
                        "name": "函数与方程",
                        "knowledge_points": [{"id": "kp_1", "name": "二次函数"}],
                    }
                ],
                "mastery_levels": {"kp_1": 0.9},
                "quiz_attempts": [{"is_correct": True}] * 2,
                "error_records": [],
                "review_queue": [],
                "updated_at": 1.0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_weekly_due_on_policy_day(env: dict) -> None:
    """周三（weekday=2）+ hour≤当前小时 → weekly 推送触发。"""
    _seed_link(env, ReportPolicy(cadence="weekly", day=2, hour=20))
    _write_progress(env["tmp"], "u_stu1")
    env["scheduler"]._tick()
    assert len(env["sent"]) == 1


def test_weekly_not_due_other_day(env: dict) -> None:
    _seed_link(env, ReportPolicy(cadence="weekly", day=5, hour=20))
    _write_progress(env["tmp"], "u_stu1")
    env["scheduler"]._tick()
    assert env["sent"] == []


def test_daily_due_after_hour(env: dict) -> None:
    _seed_link(env, ReportPolicy(cadence="daily", hour=20))
    _write_progress(env["tmp"], "u_stu1")
    env["scheduler"]._tick()
    assert len(env["sent"]) == 1


def test_hour_not_reached_yet(env: dict) -> None:
    _seed_link(env, ReportPolicy(cadence="daily", hour=23))
    _write_progress(env["tmp"], "u_stu1")
    env["scheduler"]._tick()
    assert env["sent"] == []


def test_journal_prevents_duplicate_push(env: dict) -> None:
    """同一周期内只推一次（journal 持久化，重启后不重复）。"""
    _seed_link(env, ReportPolicy(cadence="daily", hour=20))
    _write_progress(env["tmp"], "u_stu1")
    env["scheduler"]._tick()
    assert len(env["sent"]) == 1
    # 第二次 tick 同一天 → 不重复推送
    env["scheduler"]._tick()
    assert len(env["sent"]) == 1
    # journal 已持久化（重启后仍生效）
    journal = env["storage"].load_json(env["storage"].root / "parent_push_journal.json", {})
    assert journal


def test_trigger_now_bypasses_schedule(env: dict) -> None:
    """手动触发绕过调度与 journal 立即执行。"""
    import asyncio

    _seed_link(env, ReportPolicy(cadence="weekly", day=5, hour=20))  # 今天(周三)不该推
    _write_progress(env["tmp"], "u_stu1")
    result = asyncio.run(env["scheduler"].trigger_now("c_math1"))
    assert result.trigger == "manual"
    assert result.sent == 1
    # 手动触发不写 journal（不影响计划推送）
    journal = env["storage"].load_json(env["storage"].root / "parent_push_journal.json", {})
    assert journal == {}


def test_schedule_class_validates(env: dict) -> None:
    env["scheduler"].schedule_class("c_math1", ReportPolicy(cadence="weekly"))
    with pytest.raises(PermissionError):
        env["scheduler"].schedule_class("c_missing", ReportPolicy(cadence="weekly"))
    with pytest.raises(ValueError):
        env["scheduler"].schedule_class("c_math1", ReportPolicy(cadence="monthly"))


def test_plan_persists_in_edu_db(env: dict) -> None:
    """推送计划持久化于 ParentLink.report_policy（edu.db），重启不丢。"""
    _seed_link(env, ReportPolicy(cadence="weekly", day=0, hour=20))
    links = env["edu_db"].get_parent_links("u_stu1")
    assert links[0].report_policy == {"cadence": "weekly", "day": 0, "hour": 20}
