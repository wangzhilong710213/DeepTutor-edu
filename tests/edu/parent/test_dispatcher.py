"""PARENT-02 验收测试：ReportDispatcher。

验收标准：
- 报告内容不含题目原文、L1 对话内容
- 每次推送写入审计日志（格式与现有 data/system/audit/ 一致）
- 推送失败写错误日志，不阻断其他学生推送
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.parent.link_manager import IMRoute, ParentLinkManager, ReportPolicy
from deeptutor.edu.parent.report_dispatcher import ReportDispatcher
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
from deeptutor.edu.workspace_resolver import WorkspaceResolver

_NOTEBOOK_SCHEMA = """
CREATE TABLE IF NOT EXISTS notebook_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    question_id TEXT NOT NULL,
    question TEXT NOT NULL,
    question_type TEXT DEFAULT '',
    options_json TEXT DEFAULT '{}',
    correct_answer TEXT DEFAULT '',
    explanation TEXT DEFAULT '',
    difficulty TEXT DEFAULT '',
    user_answer TEXT DEFAULT '',
    user_answer_images_json TEXT DEFAULT '[]',
    is_correct INTEGER DEFAULT 0,
    bookmarked INTEGER DEFAULT 0,
    followup_session_id TEXT DEFAULT '',
    ai_judgment TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(session_id, turn_id, question_id)
);
"""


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
    edu_db.enroll_student("c_math1", "u_stu2", "e_2")

    sent: list[tuple[str, str, str]] = []

    async def fake_send(channel: str, chat_id: str, content: str) -> None:
        sent.append((channel, chat_id, content))

    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    data_service = WorkspaceDataService(edu_db=edu_db, resolver=resolver, storage=storage)
    dispatcher = ReportDispatcher(
        edu_db=edu_db,
        resolver=resolver,
        storage=storage,
        data_service=data_service,
        send_fn=fake_send,
    )
    return {
        "storage": storage,
        "edu_db": edu_db,
        "dispatcher": dispatcher,
        "sent": sent,
        "tmp": tmp_path,
    }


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
                        "knowledge_points": [
                            {"id": "kp_1", "name": "二次函数"},
                            {"id": "kp_2", "name": "指数函数"},
                        ],
                    }
                ],
                "mastery_levels": {"kp_1": 0.9, "kp_2": 0.4},
                "quiz_attempts": [{"is_correct": True}] * 5,
                "error_records": [],
                "review_queue": [{"knowledge_point_id": "kp_2", "due_at": 0}],
                "updated_at": 1.0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _write_qb(tmp_path: Path, uid: str) -> None:
    db_path = tmp_path / "users" / uid / "user" / "chat_history.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(_NOTEBOOK_SCHEMA)
        for index, correct in enumerate((1, 1, 1, 0), start=1):
            connection.execute(
                """
                INSERT INTO notebook_entries
                    (session_id, turn_id, question_id, question, is_correct, created_at, updated_at)
                VALUES ('s1', ?, ?, ?, ?, 1.0, 1.0)
                """,
                (f"t{index}", f"q{index}", f"题目原文{index}", correct),
            )
        connection.commit()


def test_dispatch_sends_and_archives(env: dict) -> None:
    _write_progress(env["tmp"], "u_stu1")
    _write_qb(env["tmp"], "u_stu1")
    (env["tmp"] / "users" / "u_stu1" / "memory" / "L3").mkdir(parents=True)
    (env["tmp"] / "users" / "u_stu1" / "memory" / "L3" / "recent.md").write_text(
        "本周学习节奏稳定", encoding="utf-8"
    )
    manager = ParentLinkManager(edu_db=env["edu_db"], storage=env["storage"])
    manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="parent_wx_1")],
        ReportPolicy(cadence="weekly"),
    )

    result = asyncio.run(env["dispatcher"].dispatch_for_class("c_math1", trigger="manual"))
    assert result.sent == 1
    assert result.archived == 1

    # 报告内容不含题目原文 / L1 对话
    channel, chat_id, content = env["sent"][0]
    assert channel == "wecom" and chat_id == "parent_wx_1"
    assert "题目原文" not in content
    assert "trace" not in content
    # 模板关键指标出现（P1/P3）
    assert "二次函数" in content  # 本周突破（最高掌握 kp）
    assert "函数与方程" in content  # 当前进度
    assert "75" in content  # 正确率 75%（3/4）
    # ≤12 行限制
    assert len(content.splitlines()) <= 12


def test_dispatch_failure_does_not_block_others(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """推送失败写错误日志，不阻断其他学生推送。"""
    _write_progress(env["tmp"], "u_stu1")
    _write_progress(env["tmp"], "u_stu2")
    manager = ParentLinkManager(edu_db=env["edu_db"], storage=env["storage"])
    manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="parent_wx_1")],
        ReportPolicy(cadence="weekly"),
    )
    manager.create_link(
        "t_math1", "u_stu2", [IMRoute(channel="wecom", id="parent_wx_2")],
        ReportPolicy(cadence="weekly"),
    )

    calls = {"n": 0}

    async def flaky_send(channel: str, chat_id: str, content: str) -> None:
        calls["n"] += 1
        if chat_id == "parent_wx_1":
            raise RuntimeError("channel down")
        env["sent"].append((channel, chat_id, content))

    monkeypatch.setattr(env["dispatcher"], "_send_fn", flaky_send)
    result = asyncio.run(env["dispatcher"].dispatch_for_class("c_math1"))
    # u_stu1 失败 + u_stu2 成功
    assert result.sent == 1
    assert len(result.failed) == 1
    assert result.failed[0]["student_uid"] == "u_stu1"
    assert env["sent"][0][1] == "parent_wx_2"


def test_every_push_audited(env: dict) -> None:
    """每次推送写入审计日志（格式与现有 data/system/audit/ 一致）。"""
    _write_progress(env["tmp"], "u_stu1")
    manager = ParentLinkManager(edu_db=env["edu_db"], storage=env["storage"])
    manager.create_link(
        "t_math1", "u_stu1", [IMRoute(channel="wecom", id="parent_wx_very_long_id")],
        ReportPolicy(cadence="weekly"),
    )
    asyncio.run(env["dispatcher"].dispatch_for_class("c_math1"))

    audit_file = env["storage"].system_root / "audit" / "usage.jsonl"
    lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
    assert lines
    entry = json.loads(lines[-1])
    assert entry["resource_type"] == "parent_report"
    assert entry["action"] == "parent_report_sent"
    # 接收方已脱敏
    assert "parent_wx_very_long_id" not in entry["extra"]["recipient"]
    assert "time" in entry


def test_no_links_no_push(env: dict) -> None:
    result = asyncio.run(env["dispatcher"].dispatch_for_class("c_math1"))
    assert result.sent == 0 and result.archived == 0


def test_default_send_partners_v164_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """S5 契约冒烟：_default_send 在 v1.6.4 partners API 面下端到端送达。

    钉死 edu↔partners 依赖链（v1.5.17 属权重构 + 状态目录迁移后的公共面）：
    - ``deeptutor.services.partners`` 公共导出 ``get_partner_manager`` 存续
    - manager.get_partner(pid) -> PartnerInstance（channel_manager 可空判定）
    - instance.channel_manager.get_channel(name) -> adapter
    - channel.send(OutboundMessage(channel/chat_id/content)) 签名不变
    """
    from deeptutor.partners.bus.events import OutboundMessage
    from deeptutor.edu.parent.report_dispatcher import PARENT_PARTNER_ID, _default_send

    captured: dict[str, object] = {}
    sent_msgs: list[OutboundMessage] = []

    class _FakeChannel:
        async def send(self, msg: OutboundMessage) -> None:
            sent_msgs.append(msg)

    class _FakeChannelManager:
        def get_channel(self, name: str) -> _FakeChannel | None:
            captured["channel_name"] = name
            return _FakeChannel() if name == "wecom" else None

    class _FakeInstance:
        channel_manager = _FakeChannelManager()

    class _FakeManager:
        def get_partner(self, partner_id: str) -> _FakeInstance | None:
            captured["partner_id"] = partner_id
            return _FakeInstance()

    # _default_send 在函数体 import ``deeptutor.services.partners``，
    # 须 patch 该模块属性（函数级 from-import 每次执行实时取属性）
    monkeypatch.setattr(
        "deeptutor.services.partners.get_partner_manager", lambda: _FakeManager()
    )

    asyncio.run(_default_send("wecom", "parent_wx_1", "测试周报"))
    assert len(sent_msgs) == 1
    assert captured["partner_id"] == PARENT_PARTNER_ID
    assert captured["channel_name"] == "wecom"
    assert sent_msgs[0].channel == "wecom"
    assert sent_msgs[0].chat_id == "parent_wx_1"
    assert sent_msgs[0].content == "测试周报"

    # 渠道未启用：channel_manager 返回 None → 显式报错（与既有语义一致）
    with pytest.raises(RuntimeError, match="not enabled"):
        asyncio.run(_default_send("slack", "parent_wx_1", "测试周报"))

    # partner 未运行：manager.get_partner 返回 None → 显式报错（降级语义不变）
    class _EmptyManager:
        def get_partner(self, partner_id: str) -> None:
            return None

    monkeypatch.setattr(
        "deeptutor.services.partners.get_partner_manager", lambda: _EmptyManager()
    )
    with pytest.raises(RuntimeError, match="not running"):
        asyncio.run(_default_send("wecom", "parent_wx_1", "测试周报"))


def test_generate_reports_requires_reads(env: dict) -> None:
    """报告数据走 WorkspaceDataService 三道防线（跨班读取抛 PermissionError）。"""
    _write_progress(env["tmp"], "u_stu1")
    env["edu_db"].create_teacher_profile("t_phy2", "物理老师", ["physics"])
    with pytest.raises(PermissionError):
        env["dispatcher"].data_service.get_mastery_progress("t_phy2", "c_math1", "u_stu1")
