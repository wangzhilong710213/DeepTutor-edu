"""TEACHER-03 验收测试：ClassMasteryAnalyzer（含场景 C 假掌握检测）。

验收标准：
- bottleneck_score 公式严格按规格实现
- 假掌握降级逻辑有完整单元测试（mock QB 数据）
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.mastery_analyzer import ClassMasteryAnalyzer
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
    for index, uid in enumerate(("u_a", "u_b", "u_c"), start=1):
        edu_db.enroll_student("c_math1", uid, f"e_{index}")
    svc = WorkspaceDataService(
        edu_db=edu_db, resolver=WorkspaceResolver(base_data_dir=tmp_path), storage=storage
    )
    return {"svc": svc, "edu_db": edu_db, "storage": storage, "tmp": tmp_path}


def _write_progress(
    tmp_path: Path,
    uid: str,
    kp_levels: dict[str, float],
    *,
    attempts: int = 0,
    due_kps: list[str] | None = None,
) -> None:
    path = tmp_path / "users" / uid / "user" / "workspace" / "learning" / "mp_math_1.json"
    path.parent.mkdir(parents=True)
    payload = {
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
        "mastery_levels": kp_levels,
        "quiz_attempts": [{"is_correct": False}] * attempts,
        "error_records": [],
        "review_queue": [
            {"knowledge_point_id": kp, "due_at": 0} for kp in (due_kps or [])
        ],
        "updated_at": time.time(),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_wrong(tmp_path: Path, uid: str, questions: list[str]) -> None:
    db_path = tmp_path / "users" / uid / "user" / "chat_history.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(_NOTEBOOK_SCHEMA)
        for index, question in enumerate(questions, start=1):
            connection.execute(
                """
                INSERT INTO notebook_entries
                    (session_id, turn_id, question_id, question, is_correct, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                ("s1", f"t{index}", f"q{index}", question, time.time(), time.time()),
            )
        connection.commit()


def test_mastery_map_states_and_formula(env: dict) -> None:
    """掌握度地图：mastered/learning/new 统计与 bottleneck_score 公式。"""
    # u_a：kp_1 mastered(0.9)、kp_2 learning(0.4, 有尝试)
    _write_progress(env["tmp"], "u_a", {"kp_1": 0.9, "kp_2": 0.4}, attempts=3)
    # u_b：kp_1 mastered、kp_2 new（无尝试）
    _write_progress(env["tmp"], "u_b", {"kp_1": 0.8, "kp_2": 0.0}, attempts=0)
    # u_c：kp_1 learning、kp_2 mastered（带 2 个到期复习 kp_1）
    _write_progress(env["tmp"], "u_c", {"kp_1": 0.5, "kp_2": 0.9}, attempts=2, due_kps=["kp_1"])

    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_math1", env["svc"])

    by_id = {item.id: item for item in result.objectives}
    assert set(by_id) == {"kp_1", "kp_2"}

    kp1 = by_id["kp_1"]
    # u_a mastered, u_b mastered, u_c learning
    assert kp1.mastered == 2 and kp1.learning == 1 and kp1.new == 0
    assert kp1.due_review_count == 1  # 仅 u_c 的 kp_1 到期
    # bottleneck = (1+0)/3*0.7 + 1/3*0.3 = 0.333...
    assert kp1.bottleneck_score == pytest.approx(1 / 3 * 0.7 + 1 / 3 * 0.3, abs=1e-6)

    kp2 = by_id["kp_2"]
    assert kp2.mastered == 1 and kp2.learning == 1 and kp2.new == 1
    # bottleneck = (1+1)/3*0.7 + 0 = 0.4666...
    assert kp2.bottleneck_score == pytest.approx(2 / 3 * 0.7, abs=1e-6)

    # 按 bottleneck_score 降序：kp2 在前
    assert [item.id for item in result.objectives] == ["kp_2", "kp_1"]
    assert kp1.mastery_rate == pytest.approx(2 / 3, abs=1e-6)


def test_scenario_c_false_mastery(env: dict) -> None:
    """场景 C：objective mastered 但近 7 天 QB 错 ≥2 → false_mastered。"""
    _write_progress(env["tmp"], "u_a", {"kp_1": 0.9}, attempts=5)
    _write_wrong(env["tmp"], "u_a", ["二次函数错题一", "二次函数错题二"])
    # u_b 同样 mastered 但无错题
    _write_progress(env["tmp"], "u_b", {"kp_1": 0.9}, attempts=5)

    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_math1", env["svc"])
    kp1 = next(item for item in result.objectives if item.id == "kp_1")
    assert kp1.mastered == 1
    assert kp1.false_mastered == 1


def test_scenario_c_no_false_mastery_below_threshold(env: dict) -> None:
    """近 7 天 QB 错误 < 2 → 不降级。"""
    _write_progress(env["tmp"], "u_a", {"kp_1": 0.9}, attempts=5)
    _write_wrong(env["tmp"], "u_a", ["二次函数错题一"])
    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_math1", env["svc"])
    kp1 = next(item for item in result.objectives if item.id == "kp_1")
    assert kp1.false_mastered == 0
    assert kp1.mastered == 1


def test_false_mastery_requires_recent_errors(env: dict) -> None:
    """超过 7 天的 QB 错误不计入假掌握判定。"""
    _write_progress(env["tmp"], "u_a", {"kp_1": 0.9}, attempts=5)
    db_path = env["tmp"] / "users" / "u_a" / "user" / "chat_history.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(_NOTEBOOK_SCHEMA)
        old = time.time() - 8 * 86400
        for index in (1, 2):
            connection.execute(
                """
                INSERT INTO notebook_entries
                    (session_id, turn_id, question_id, question, is_correct, created_at, updated_at)
                VALUES ('s1', ?, ?, '二次函数错题', 0, ?, ?)
                """,
                (f"t{index}", f"q{index}", old, old),
            )
        connection.commit()
    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_math1", env["svc"])
    kp1 = next(item for item in result.objectives if item.id == "kp_1")
    assert kp1.false_mastered == 0


def test_cross_class_forbidden(env: dict) -> None:
    env["edu_db"].create_teacher_profile("t_phy2", "物理老师", ["physics"])
    env["edu_db"].create_class(
        class_id="c_phy2",
        name="物理一班",
        subject_id="physics",
        teacher_uid="t_phy2",
        term="2026fall",
        kb_id="kb_phy_c_phy2",
    )
    with pytest.raises(PermissionError):
        ClassMasteryAnalyzer().compute_mastery_map("t_phy2", "c_math1", env["svc"])


# ── F4：空结果可见化（区分"真空"与"故障"）──────────────────────────────

def test_mastery_map_degraded_reason_no_students(env: dict) -> None:
    """F4：班级无学生时 batch 空，MasteryMap 带 degraded=True + reason。"""
    # 新建一个空班（无学生）
    env["edu_db"].create_class(
        class_id="c_empty",
        name="空班",
        subject_id="math",
        teacher_uid="t_math1",
        term="2026fall",
        kb_id="kb_math_c_empty",
        mastery_path_ids=["mp_math_1"],
    )
    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_empty", env["svc"])
    assert result.objectives == []
    assert result.degraded is True
    assert result.reason in {"no_students", "class_not_bound", "no_mastery_data"}


def test_mastery_map_degraded_class_not_bound(env: dict) -> None:
    """F4：班级未绑 mp_id 时 reason=class_not_bound。"""
    env["edu_db"].create_class(
        class_id="c_nobound",
        name="未绑班",
        subject_id="math",
        teacher_uid="t_math1",
        term="2026fall",
        kb_id="kb_math_c_nobound",
        mastery_path_ids=[],  # 未绑定
    )
    env["edu_db"].enroll_student("c_nobound", "u_a", "e_x")
    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_nobound", env["svc"])
    assert result.degraded is True
    assert result.reason == "class_not_bound"


def test_mastery_map_not_degraded_when_data_present(env: dict) -> None:
    """F4：有数据时 degraded=False + reason=ok。"""
    _write_progress(env["tmp"], "u_a", {"kp_1": 0.9}, attempts=3)
    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_math1", env["svc"])
    assert result.degraded is False
    assert result.reason == "ok"
    assert result.objectives  # 非空
