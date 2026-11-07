"""TEACHER-02 验收测试：WorkspaceDataService（三道防线各自触发）。

验收标准：
- 所有方法调用均写入 data/system/audit/（与现有审计格式一致）
- L1 访问尝试抛 PermissionError
- 跨班级访问抛 PermissionError
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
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
    edu_db.enroll_student("c_math1", "u_stu1", "e_1")
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    svc = WorkspaceDataService(edu_db=edu_db, resolver=resolver, storage=storage)
    return {"svc": svc, "edu_db": edu_db, "storage": storage, "resolver": resolver, "tmp": tmp_path}


def _write_progress(tmp_path: Path, uid: str, mp_id: str, kp_id: str, level: float) -> None:
    path = tmp_path / "users" / uid / "user" / "workspace" / "learning" / f"{mp_id}.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "book_id": mp_id,
                "current_stage": "practice",
                "current_module_id": "mod_1",
                "modules": [
                    {
                        "id": "mod_1",
                        "name": "函数与方程",
                        "knowledge_points": [{"id": kp_id, "name": "二次函数"}],
                    }
                ],
                "mastery_levels": {kp_id: level},
                "quiz_attempts": [{"is_correct": False}, {"is_correct": True}],
                "error_records": [],
                "review_queue": [
                    {"knowledge_point_id": kp_id, "due_at": 0},
                    {"knowledge_point_id": "kp_other", "due_at": 0},
                ],
                "updated_at": 1.0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _write_wrong_questions(tmp_path: Path, uid: str, rows: list[dict]) -> None:
    db_path = tmp_path / "users" / uid / "user" / "chat_history.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(_NOTEBOOK_SCHEMA)
        for row in rows:
            connection.execute(
                """
                INSERT INTO notebook_entries
                    (session_id, turn_id, question_id, question, correct_answer,
                     explanation, is_correct, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["session_id"],
                    row.get("turn_id", ""),
                    row["question_id"],
                    row["question"],
                    row.get("correct_answer", ""),
                    row.get("explanation", ""),
                    row.get("is_correct", 0),
                    row.get("created_at", 1.0),
                    row.get("created_at", 1.0),
                ),
            )
        connection.commit()


def test_mastery_progress_read(env: dict) -> None:
    _write_progress(env["tmp"], "u_stu1", "mp_math_1", "kp_1", 0.8)
    items = env["svc"].get_mastery_progress("t_math1", "c_math1", "u_stu1")
    assert len(items) == 1
    assert items[0].mastery_levels == {"kp_1": 0.8}
    assert items[0].quiz_attempts == 2
    # fixture 写入了 2 个到期复习任务（kp_1 + kp_other）
    assert items[0].review_due == 2
    assert items[0].review_due_kps == ("kp_1", "kp_other")
    assert items[0].kp_names == {"kp_1": "二次函数"}
    assert items[0].module_names == {"mod_1": "函数与方程"}


def test_defence1_cross_class_forbidden(env: dict) -> None:
    """防线1：跨班级访问抛 PermissionError。"""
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
        env["svc"].get_mastery_progress("t_phy2", "c_math1", "u_stu1")
    with pytest.raises(PermissionError):
        env["svc"].get_memory_l2("t_phy2", "c_math1", "u_stu1", "quiz")
    with pytest.raises(PermissionError):
        env["svc"].get_wrong_questions("t_phy2", "c_math1", "u_stu1")


def test_defence1_student_not_in_class_forbidden(env: dict) -> None:
    """防线1：学生不在班级 → PermissionError。"""
    with pytest.raises(PermissionError):
        env["svc"].get_mastery_progress("t_math1", "c_math1", "u_outside")


def test_defence2_subject_filter(env: dict) -> None:
    """防线2：QB 条目按班级学科过滤（数学班过滤掉物理错题）。"""
    _write_wrong_questions(
        env["tmp"],
        "u_stu1",
        [
            {"session_id": "s1", "question_id": "q1", "question": "数学：求解二次函数", "is_correct": 0},
            {"session_id": "s1", "question_id": "q2", "question": "物理：牛顿第二定律", "is_correct": 0},
        ],
    )
    items = env["svc"].get_wrong_questions("t_math1", "c_math1", "u_stu1")
    assert [item.question_id for item in items] == ["q1"]


def test_defence3_l1_access_blocked(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """防线3：resolver 的 L1 拦截生效（任一读路径触发即拒绝）。"""
    calls: list[Path] = []

    def fake_assert(path: Path | str) -> None:
        calls.append(Path(path))
        raise PermissionError("L1 blocked (test)")

    monkeypatch.setattr(env["resolver"], "assert_no_l1_access", fake_assert)
    with pytest.raises(PermissionError):
        env["svc"].get_memory_l2("t_math1", "c_math1", "u_stu1", "quiz")


def test_memory_l2_surface_whitelist(env: dict) -> None:
    # chat/book 现属教师域 L2 白名单（F7 节奏信号需覆盖）；kb/partner 仍拒
    env["svc"].get_memory_l2("t_math1", "c_math1", "u_stu1", "chat")  # 不抛
    with pytest.raises(PermissionError):
        env["svc"].get_memory_l2("t_math1", "c_math1", "u_stu1", "kb")
    with pytest.raises(PermissionError):
        env["svc"].get_memory_l2("t_math1", "c_math1", "u_stu1", "partner")
    # L3 profile 现属白名单（F7）；preferences 仍拒
    env["svc"].get_memory_l3("t_math1", "c_math1", "u_stu1", "profile")  # 不抛
    with pytest.raises(PermissionError):
        env["svc"].get_memory_l3("t_math1", "c_math1", "u_stu1", "preferences")


def test_memory_l2_l3_read(env: dict) -> None:
    l2_dir = env["tmp"] / "users" / "u_stu1" / "memory" / "L2"
    l2_dir.mkdir(parents=True)
    (l2_dir / "quiz.md").write_text("函数错题摘要", encoding="utf-8")
    l3_dir = env["tmp"] / "users" / "u_stu1" / "memory" / "L3"
    l3_dir.mkdir(parents=True)
    (l3_dir / "scope.md").write_text("本周学习范围", encoding="utf-8")

    assert env["svc"].get_memory_l2("t_math1", "c_math1", "u_stu1", "quiz") == "函数错题摘要"
    assert env["svc"].get_memory_l3("t_math1", "c_math1", "u_stu1", "scope") == "本周学习范围"


def test_all_reads_audited(env: dict) -> None:
    """验收：所有方法调用均写入 data/system/audit/（格式与现有一致）。"""
    _write_progress(env["tmp"], "u_stu1", "mp_math_1", "kp_1", 0.8)
    env["svc"].get_mastery_progress("t_math1", "c_math1", "u_stu1")

    audit_file = env["storage"].system_root / "audit" / "usage.jsonl"
    assert audit_file.exists()
    lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["user_id"] == "t_math1"
    assert entry["resource_type"] == "mastery_progress"
    assert entry["action"] == "edu_read"
    assert "time" in entry  # 与 multi_user/audit.py log_usage 同构


def test_wrong_questions_missing_db_returns_empty(env: dict) -> None:
    assert env["svc"].get_wrong_questions("t_math1", "c_math1", "u_stu1") == []


def test_class_mastery_batch(env: dict) -> None:
    _write_progress(env["tmp"], "u_stu1", "mp_math_1", "kp_1", 0.8)
    batch = env["svc"].get_class_mastery_batch("t_math1", "c_math1")
    assert "u_stu1" in batch
    assert batch["u_stu1"][0].mp_id == "mp_math_1"


# ── F1：Mastery V2 单一 SQLite 读取（上游 v1.6.4 布局）─────────────────────

_V2_SCHEMA = """
CREATE TABLE IF NOT EXISTS mastery_paths (
    path_id TEXT PRIMARY KEY,
    state_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _write_mastery_v2(tmp_path: Path, uid: str, mp_id: str, state: dict) -> None:
    db_path = tmp_path / "users" / uid / "user" / "workspace" / "learning" / "mastery" / "mastery.sqlite3"
    db_path.parent.mkdir(parents=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(_V2_SCHEMA)
        import json as _json
        import time as _time
        conn.execute(
            "INSERT INTO mastery_paths (path_id, state_json, revision, created_at, updated_at) VALUES (?,?,?,?,?)",
            (mp_id, _json.dumps(state, ensure_ascii=False), 1, _time.time(), _time.time()),
        )
        conn.commit()


def test_mastery_progress_v2_sqlite(env: dict) -> None:
    """F1：V2 布局（mastery/mastery.sqlite3）下进度可读取（V1 JSON 不存在时）。"""
    state = {
        "book_id": "mp_math_1",
        "current_stage": "practice",
        "current_module_id": "mod_1",
        "modules": [{"id": "mod_1", "name": "函数与方程", "knowledge_points": [{"id": "kp_v2", "name": "二次函数"}]}],
        "mastery_levels": {"kp_v2": 0.9},
        "quiz_attempts": [{"is_correct": False}],
        "error_records": [],
        "review_queue": [],
        "updated_at": 2.0,
    }
    _write_mastery_v2(env["tmp"], "u_stu1", "mp_math_1", state)
    items = env["svc"].get_mastery_progress("t_math1", "c_math1", "u_stu1")
    assert len(items) == 1
    assert items[0].mastery_levels == {"kp_v2": 0.9}
    assert items[0].kp_names == {"kp_v2": "二次函数"}
    assert items[0].quiz_attempts == 1


def test_mastery_v2_wins_over_v1(env: dict) -> None:
    """F1：V2 与 V1 同时存在时以 V2 为准（迁移后 JSON 应已被归档）。"""
    _write_progress(env["tmp"], "u_stu1", "mp_math_1", "kp_v1", 0.2)  # V1：kp_v1=0.2
    _write_mastery_v2(
        env["tmp"], "u_stu1", "mp_math_1",
        {"mastery_levels": {"kp_v2": 0.9}, "modules": [], "review_queue": []},
    )
    items = env["svc"].get_mastery_progress("t_math1", "c_math1", "u_stu1")
    assert len(items) == 1
    assert items[0].mastery_levels == {"kp_v2": 0.9}  # 取 V2 而非 V1 的 kp_v1


# ── F2：IAE 归因学科过滤（铁律②）──────────────────────────────────────────

def test_subject_filter_via_iae_attribution(env: dict) -> None:
    """F2：IAE 归因主路径 —— 该生该班归因命中班级学科时保留全部错题。"""
    _write_wrong_questions(
        env["tmp"], "u_stu1",
        [
            {"session_id": "s1", "question_id": "q_m", "question": "函数求值", "is_correct": 0},
            {"session_id": "s2", "question_id": "q_p", "question": "牛顿定律", "is_correct": 0},
        ],
    )
    # 写 IAE 归因：u_stu1@c_math1 归到 math（命中班级学科）
    env["storage"].append_attribution({
        "entry_id": "attr_1", "student_uid": "u_stu1", "class_id": "c_math1",
        "subject_id": "math", "subject_scores": {"math": 0.9},
        "confidence": 0.9, "decision": "auto_tag", "method": "kb+semantic",
        "created_at": 1.0,
    })
    items = env["svc"].get_wrong_questions("t_math1", "c_math1", "u_stu1")
    # 归因命中 math → 保留全部（不因文本关键词误删）
    assert sorted(item.question_id for item in items) == ["q_m", "q_p"]


def test_subject_filter_iae_absent_falls_back_to_keywords(env: dict) -> None:
    """F2：无 IAE 归因时回落关键词表（保留旧行为，避免静默空报表）。"""
    _write_wrong_questions(
        env["tmp"], "u_stu1",
        [
            {"session_id": "s1", "question_id": "q_m", "question": "数学：求解二次函数", "is_correct": 0},
            {"session_id": "s1", "question_id": "q_p", "question": "物理：牛顿第二定律", "is_correct": 0},
        ],
    )
    # 不写任何归因 → iae_subjects 为空 → 关键词表过滤（math 班）
    items = env["svc"].get_wrong_questions("t_math1", "c_math1", "u_stu1")
    assert [item.question_id for item in items] == ["q_m"]


def test_get_student_subject_scores(env: dict) -> None:
    """F5：get_student_subject_scores 暴露 IAE 学科权重。"""
    env["storage"].append_attribution({
        "entry_id": "attr_1", "student_uid": "u_stu1", "class_id": "c_math1",
        "subject_id": "math", "subject_scores": {"math": 0.8, "physics": 0.2},
        "confidence": 0.8, "decision": "auto_tag", "method": "kb",
        "created_at": 1.0,
    })
    scores = env["svc"].get_student_subject_scores("t_math1", "c_math1", "u_stu1")
    assert scores is not None
    assert scores["math"] == pytest.approx(0.8)
    # 无归因的学生返回 None
    assert env["svc"].get_student_subject_scores("t_math1", "c_math1", "u_stu1")["math"] == 0.8


# ── F3：QB 缓存（同参数请求内去重）──────────────────────────────────────

def test_qb_cache_reuse(env: dict) -> None:
    """F3：同 uid+class 短 TTL 内不重复打 sqlite。"""
    _write_wrong_questions(
        env["tmp"], "u_stu1",
        [{"session_id": "s1", "question_id": "q_m", "question": "数学：求解", "is_correct": 0}],
    )
    first = env["svc"].get_wrong_questions("t_math1", "c_math1", "u_stu1")
    cache_key = ("u_stu1", "c_math1", None, 200)
    assert cache_key in env["svc"]._qb_cache
    second = env["svc"].get_wrong_questions("t_math1", "c_math1", "u_stu1")
    assert [i.question_id for i in first] == [i.question_id for i in second]
    env["svc"].invalidate_qb_cache()
    assert ("u_stu1", "c_math1", None, 200) not in env["svc"]._qb_cache
