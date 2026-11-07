"""TEACHER-07 验收测试：IAEQueue。

验收标准：
- 每次操作写入 IAEConfirmAudit（不可删除）
- correct 同步触发 SelfEvolutionEngine.on_teacher_feedback()
- get_stats 返回本周确认数和准确率
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.iae.layer4_evolution import SelfEvolutionEngine
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.iae_queue import IAEQueue


@pytest.fixture
def env(tmp_path: Path) -> dict:
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t_math1", "数学老师", ["math"])
    edu_db.create_class(
        class_id="c_math1",
        name="数学一班",
        subject_id="math",
        teacher_uid="t_math1",
        term="2026fall",
        kb_id="kb_math_c_math1",
        mastery_path_ids=["mp_math_1"],
    )
    edu_db.create_teacher_profile("t_phy2", "物理老师", ["physics"])
    edu_db.create_class(
        class_id="c_phy2",
        name="物理一班",
        subject_id="physics",
        teacher_uid="t_phy2",
        term="2026fall",
        kb_id="kb_phy_c_phy2",
    )
    storage.save_json(
        storage.pending_confirmations_file,
        [
            {
                "conf_id": "conf_1",
                "entry_id": "attr_1",
                "student_uid": "u_stu1",
                "class_id": "c_math1",
                "suggested_subject": "math",
                "subject_scores": {"math": 0.6, "physics": 0.4},
                "confidence": 0.6,
                "conflict": False,
                "summary": "数学函数错题",
                "signal_tops": {"kb": "math", "semantic": "physics"},
                "status": "pending",
                "created_at": 1,
            },
            {
                "conf_id": "conf_2",
                "entry_id": "attr_2",
                "student_uid": "u_stu2",
                "class_id": "c_phy2",
                "suggested_subject": "physics",
                "subject_scores": {"physics": 0.7, "math": 0.3},
                "confidence": 0.7,
                "conflict": False,
                "summary": "物理力学错题",
                "signal_tops": {"kb": "physics"},
                "status": "pending",
                "created_at": 2,
            },
        ],
    )
    queue = IAEQueue(edu_db=edu_db, storage=storage)
    return {"queue": queue, "edu_db": edu_db, "storage": storage}


def _audit_rows(env: dict) -> list[tuple]:
    with sqlite3.connect(env["edu_db"].db_path) as connection:
        return connection.execute(
            "SELECT conf_id, teacher_uid, action, original_subj, final_subj FROM IAEConfirmAudit"
        ).fetchall()


def test_list_pending_only_owned_class(env: dict) -> None:
    pending = env["queue"].list_pending("t_math1", "c_math1")
    assert [card.conf_id for card in pending] == ["conf_1"]
    # 跨班级访问抛 PermissionError
    with pytest.raises(PermissionError):
        env["queue"].list_pending("t_math1", "c_phy2")
    with pytest.raises(PermissionError):
        env["queue"].list_pending("t_phy2", "c_math1")


def test_confirm_writes_audit_and_finishes_card(env: dict) -> None:
    env["queue"].confirm("conf_1", "t_math1")

    rows = _audit_rows(env)
    assert rows == [("conf_1", "t_math1", "confirm", "math", "math")]
    # 卡片不再出现在 pending 列表
    assert env["queue"].list_pending("t_math1", "c_math1") == []
    # feedback 已 append（confirm 也触发反馈记录）
    lines = env["storage"].attribution_feedback_file.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["action"] == "confirm"


def test_correct_triggers_evolution(env: dict) -> None:
    """correct 同步触发 SelfEvolutionEngine.on_teacher_feedback（含传播）。"""
    env["queue"].correct("conf_1", "t_math1", "physics")

    rows = _audit_rows(env)
    assert rows[0][2] == "correct"
    assert rows[0][3] == "math"  # original
    assert rows[0][4] == "physics"  # final

    lines = env["storage"].attribution_feedback_file.read_text(encoding="utf-8").splitlines()
    feedback = json.loads(lines[0])
    assert feedback["action"] == "correct"
    assert feedback["final_subject"] == "physics"
    assert feedback["signal_tops"] == {"kb": "math", "semantic": "physics"}

    # 卡片状态 done，suggested_subject 被纠正
    cards = env["storage"].load_pending_confirmations()
    card = next(item for item in cards if item["conf_id"] == "conf_1")
    assert card["status"] == "done"
    assert card["suggested_subject"] == "physics"


def test_mark_cross_writes_audit(env: dict) -> None:
    env["queue"].mark_cross("conf_1", "t_math1", ["math", "physics"])
    rows = _audit_rows(env)
    assert rows[0][2] == "mark_cross"
    assert json.loads(rows[0][4]) == ["math", "physics"]
    # 不再出现在 pending 列表
    assert env["queue"].list_pending("t_math1", "c_math1") == []


def test_double_handle_forbidden(env: dict) -> None:
    env["queue"].confirm("conf_1", "t_math1")
    with pytest.raises(PermissionError):
        env["queue"].confirm("conf_1", "t_math1")
    with pytest.raises(PermissionError):
        env["queue"].correct("missing_conf", "t_math1", "physics")


def test_stats_weekly_counts_and_accuracy(env: dict) -> None:
    stats = env["queue"].get_stats("t_math1", "c_math1")
    assert stats.week_confirmed == 0
    assert stats.accuracy == 0.0

    env["queue"].confirm("conf_1", "t_math1")
    stats = env["queue"].get_stats("t_math1", "c_math1")
    assert stats.week_confirmed == 1
    assert stats.accuracy == pytest.approx(1.0)

    # 另一教师 correct（不计入 t_math1 的统计）
    env["queue"].correct("conf_2", "t_phy2", "math")
    stats = env["queue"].get_stats("t_math1", "c_math1")
    assert stats.week_confirmed == 1
    assert stats.accuracy == pytest.approx(1.0)

    # 教师本人本周 correct 后准确率下降
    env["queue"].list_pending  # noqa: B018 — 保持引用，无操作
    # 再造一条待确认并纠正
    env["storage"].save_json(
        env["storage"].pending_confirmations_file,
        env["storage"].load_pending_confirmations()
        + [
            {
                "conf_id": "conf_3",
                "student_uid": "u_stu3",
                "class_id": "c_math1",
                "suggested_subject": "math",
                "confidence": 0.6,
                "conflict": False,
                "summary": "s",
                "signal_tops": {"kb": "math"},
                "status": "pending",
                "created_at": 3,
            }
        ],
    )
    env["queue"].correct("conf_3", "t_math1", "chemistry")
    stats = env["queue"].get_stats("t_math1", "c_math1")
    assert stats.week_confirmed == 2
    assert stats.accuracy == pytest.approx(0.5)


def test_evolution_engine_default_constructed(env: dict) -> None:
    assert isinstance(env["queue"].evolution, SelfEvolutionEngine)
