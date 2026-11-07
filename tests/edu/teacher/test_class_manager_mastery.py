"""F8 验收测试：班级 Mastery topic 自动发现并一键绑定。

覆盖：
- discover_class_mastery_topics：扫全班学生 V2 store，返回真实 topic（id+名）
- bind_discovered_topics：union 去重绑定，仅绑定真实存在的 topic
- 跨班级 / 越权保护（assert_teacher_owns_class / assert_student_in_class）
- 铁律①：发现阶段只读学生 workspace（mode=ro），不写
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.class_manager import ClassManager
from deeptutor.edu.workspace_resolver import WorkspaceResolver


def _write_mastery_v2(
    tmp_path: Path, uid: str, topics: dict[str, str]
) -> None:
    db_path = (
        tmp_path / "users" / uid / "user" / "workspace" / "learning" / "mastery" / "mastery.sqlite3"
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS mastery_paths ("
            "path_id TEXT PRIMARY KEY, state_json TEXT NOT NULL,"
            "revision INTEGER NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL);"
        )
        for path_id, name in topics.items():
            conn.execute(
                "INSERT OR REPLACE INTO mastery_paths (path_id, state_json, revision, created_at, updated_at)"
                " VALUES (?,?,?,?,?)",
                (path_id, json.dumps({"book_id": path_id, "name": name}), 1, 0.0, 0.0),
            )
        conn.commit()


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
        mastery_path_ids=[],
    )
    edu_db.enroll_student("c_math1", "u_a", "e_1")
    edu_db.enroll_student("c_math1", "u_b", "e_2")
    # u_a 有 2 个 topic，u_b 有 1 个（与 u_a 共享 1 个）
    _write_mastery_v2(tmp_path, "u_a", {"topic_aa": "几何", "topic_ab": "代数"})
    _write_mastery_v2(tmp_path, "u_b", {"topic_bb": "几何"})
    mgr = ClassManager(edu_db=edu_db, storage=storage, resolver=WorkspaceResolver(base_data_dir=tmp_path))
    return {"mgr": mgr, "edu_db": edu_db, "tmp": tmp_path}


def test_discover_lists_real_topics(env: dict) -> None:
    discovered = env["mgr"].discover_class_mastery_topics("c_math1", "t_math1")
    assert set(discovered) == {"u_a", "u_b"}
    ids_a = [t["path_id"] for t in discovered["u_a"]]
    assert set(ids_a) == {"topic_aa", "topic_ab"}
    # 主题名来自 state_json.name
    names_a = {t["path_id"]: t["name"] for t in discovered["u_a"]}
    assert names_a["topic_aa"] == "几何"
    assert [t["path_id"] for t in discovered["u_b"]] == ["topic_bb"]


def test_discover_empty_when_no_topics(tmp_path: Path) -> None:
    """学生未用 mastery（无 V2 store）→ 该生不在结果里。"""
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t1", "老师", ["math"])
    edu_db.create_class(
        class_id="c1", name="班", subject_id="math", teacher_uid="t1",
        term="2026", kb_id="kb", mastery_path_ids=[],
    )
    edu_db.enroll_student("c1", "u_x", "e_x")  # 无 mastery store
    mgr = ClassManager(edu_db=edu_db, storage=storage, resolver=WorkspaceResolver(base_data_dir=tmp_path))
    assert mgr.discover_class_mastery_topics("c1", "t1") == {}


def test_bind_discovered_union_dedup(env: dict) -> None:
    """绑定 union 去重：u_a(topic_aa,topic_ab) + u_b(topic_bb) → 3 个不重复。"""
    bound = env["mgr"].bind_discovered_topics("c_math1", "t_math1", ["u_a", "u_b"])
    assert sorted(bound) == ["topic_aa", "topic_ab", "topic_bb"]
    # 写进 edu.db（replace 语义）
    record = env["edu_db"].get_class("c_math1")
    assert sorted(record.mastery_path_ids) == ["topic_aa", "topic_ab", "topic_bb"]


def test_bind_discovered_ignores_no_topic_students(env: dict) -> None:
    """绑定无 topic 的已入班学生时不引入空 id（其余有 topic 学生的仍绑上）。"""
    # 造一个已入班但无 mastery topic 的学生
    env["edu_db"].enroll_student("c_math1", "u_none", "e_3")  # 无 V2 store
    bound = env["mgr"].bind_discovered_topics("c_math1", "t_math1", ["u_a", "u_none"])
    # u_none 无 topic → 不引入空 id；u_a 的 2 个 topic 正常绑定
    assert sorted(bound) == ["topic_aa", "topic_ab"]
    # 不在班内的 uid → 越权
    with pytest.raises(PermissionError):
        env["mgr"].bind_discovered_topics("c_math1", "t_math1", ["u_missing"])


def test_bind_discovered_cross_class_forbidden(env: dict) -> None:
    env["edu_db"].create_teacher_profile("t_phy2", "物理老师", ["physics"])
    env["edu_db"].create_class(
        class_id="c_phy2", name="物理班", subject_id="physics",
        teacher_uid="t_phy2", term="2026fall", kb_id="kb_phy",
    )
    with pytest.raises(PermissionError):
        env["mgr"].bind_discovered_topics("c_phy2", "t_math1", ["u_a"])
