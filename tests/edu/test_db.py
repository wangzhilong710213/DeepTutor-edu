"""INFRA-02 验收测试：edu.db 初始化、EduDB 访问层与所有权断言。

覆盖任务书验收标准：
- 首次调用自动创建 data/system/edu/ 目录及 edu.db（幂等）
- 现有 data/system/{auth,grants,audit} 完全不受影响
- assert_teacher_owns_class / assert_student_in_class 抛 PermissionError
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage

EXPECTED_TABLES = {
    "Subject",
    "TeacherProfile",
    "Class",
    "Enrollment",
    "ParentLink",
    "ParentProfile",
    "ReportRecord",
    "IAEConfirmAudit",
}


@pytest.fixture
def edu_db(tmp_path: Path) -> EduDB:
    """EduDB isolated under tmp_path (system_root override)."""
    return EduDB(storage=EduStorage(system_root=tmp_path))


def _seed_class(edu_db: EduDB, teacher_uid: str = "t_teacher1") -> str:
    edu_db.create_teacher_profile(teacher_uid, "张老师", ["physics"])
    edu_db.create_class(
        class_id="c_phy1",
        name="物理一班",
        subject_id="physics",
        teacher_uid=teacher_uid,
        term="2026fall",
        kb_id="kb_physics_c_phy1",
        mastery_path_ids=["mp_phy_001"],
    )
    return "c_phy1"


def test_first_call_creates_db_idempotent(edu_db: EduDB) -> None:
    assert not edu_db.db_path.exists()
    edu_db.get_class("missing")
    assert edu_db.db_path.is_file()
    edu_db.get_class("missing")  # second call must not recreate/schema-fail
    assert edu_db.db_path.is_file()


def test_schema_contains_all_tables(edu_db: EduDB) -> None:
    edu_db.get_class("missing")
    with sqlite3.connect(edu_db.db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert EXPECTED_TABLES <= tables


def test_class_and_enrollment_roundtrip(edu_db: EduDB) -> None:
    class_id = _seed_class(edu_db)
    edu_db.enroll_student(class_id, "s_stu1", "e_1")
    edu_db.enroll_student(class_id, "s_stu2", "e_2")
    assert sorted(edu_db.get_students(class_id)) == ["s_stu1", "s_stu2"]

    record = edu_db.get_class(class_id)
    assert record is not None
    assert record.name == "物理一班"
    assert record.mastery_path_ids == ["mp_phy_001"]
    assert record.teacher_uid == "t_teacher1"


def test_enrollment_is_upserted(edu_db: EduDB) -> None:
    class_id = _seed_class(edu_db)
    edu_db.enroll_student(class_id, "s_stu1", "e_1")
    edu_db.enroll_student(class_id, "s_stu1", "e_dup")  # same (class, student)
    assert edu_db.get_students(class_id) == ["s_stu1"]


def test_teacher_ownership_assertions(edu_db: EduDB) -> None:
    class_id = _seed_class(edu_db)
    edu_db.assert_teacher_owns_class("t_teacher1", class_id)

    # 跨班级：教师 B 访问教师 A 的班级
    with pytest.raises(PermissionError):
        edu_db.assert_teacher_owns_class("t_teacher2", class_id)
    # 不存在的班级同样抛 PermissionError（不泄露班级存在性）
    with pytest.raises(PermissionError):
        edu_db.assert_teacher_owns_class("t_teacher1", "c_missing")


def test_student_membership_assertions(edu_db: EduDB) -> None:
    class_id = _seed_class(edu_db)
    edu_db.enroll_student(class_id, "s_stu1", "e_1")
    edu_db.assert_student_in_class("s_stu1", class_id)
    with pytest.raises(PermissionError):
        edu_db.assert_student_in_class("s_outsider", class_id)


def test_removed_student_no_longer_in_class(edu_db: EduDB) -> None:
    class_id = _seed_class(edu_db)
    edu_db.enroll_student(class_id, "s_stu1", "e_1")
    edu_db.remove_enrollment(class_id, "s_stu1")
    assert edu_db.get_students(class_id) == []
    with pytest.raises(PermissionError):
        edu_db.assert_student_in_class("s_stu1", class_id)


def test_parent_link_roundtrip(edu_db: EduDB) -> None:
    link = edu_db.create_parent_link(
        link_id="l_1",
        student_uid="s_stu1",
        parent_uid=None,
        im_routes=[{"channel": "wecom", "id": "parent_wx_1"}],
        report_policy={"cadence": "weekly", "day": 0, "hour": 20},
    )
    assert link.link_id == "l_1"
    links = edu_db.get_parent_links("s_stu1")
    assert len(links) == 1
    assert links[0].im_routes[0]["channel"] == "wecom"
    assert links[0].report_policy["cadence"] == "weekly"

    edu_db.delete_parent_link("l_1")
    assert edu_db.get_parent_links("s_stu1") == []


def test_report_and_audit_rows(edu_db: EduDB) -> None:
    edu_db.add_report_record(
        report_id="r_1",
        report_type="wrong_questions",
        scope_type="class",
        scope_id="c_phy1",
        subject_id="physics",
        artifact_path="data/system/edu/reports/wrong_questions/r_1.csv",
        generated_by="t_teacher1",
    )
    edu_db.add_iae_confirm_audit(
        audit_id="a_1",
        conf_id="conf_1",
        teacher_uid="t_teacher1",
        action="correct",
        original_subj="math",
        final_subj="physics",
    )
    with sqlite3.connect(edu_db.db_path) as connection:
        reports = connection.execute("SELECT COUNT(*) FROM ReportRecord").fetchone()[0]
        audits = connection.execute("SELECT COUNT(*) FROM IAEConfirmAudit").fetchone()[0]
    assert reports == 1
    assert audits == 1


def test_existing_system_dirs_untouched(tmp_path: Path) -> None:
    """验收：现有 data/system/{auth,grants,audit} 完全不受影响。"""
    auth_dir = tmp_path / "auth"
    grants_dir = tmp_path / "grants"
    audit_dir = tmp_path / "audit"
    for directory in (auth_dir, grants_dir, audit_dir):
        directory.mkdir(parents=True)
    marker = auth_dir / "users.json"
    marker.write_text("{}", encoding="utf-8")

    edu_db = EduDB(storage=EduStorage(system_root=tmp_path))
    edu_db.get_class("missing")
    edu_db.create_teacher_profile("t_1", "张老师", ["physics"])
    edu_db.create_class(
        class_id="c_1",
        name="物理一班",
        subject_id="physics",
        teacher_uid="t_1",
        term="2026fall",
        kb_id="kb_1",
    )

    assert marker.read_text(encoding="utf-8") == "{}"
    assert list(auth_dir.iterdir()) == [marker]
    assert list(grants_dir.iterdir()) == []
    assert list(audit_dir.iterdir()) == []
    # edu.db 只出现在 data/system/edu/ 下
    assert edu_db.db_path == (tmp_path / "edu" / "edu.db")


def test_teacher_profile_idempotent(edu_db: EduDB) -> None:
    first = edu_db.create_teacher_profile("t_1", "张老师", ["physics"])
    second = edu_db.create_teacher_profile("t_1", "张老师", ["physics", "math"])
    assert first.teacher_uid == second.teacher_uid == "t_1"
    assert second.subjects == ["physics", "math"]
    assert edu_db.get_teacher_profile("t_1") == second


def test_parent_profile_crud_idempotent(edu_db: EduDB) -> None:
    first = edu_db.create_parent_profile("p_1")
    second = edu_db.create_parent_profile("p_1")  # 幂等
    assert first.parent_uid == second.parent_uid == "p_1"
    assert edu_db.get_parent_profile("p_1") == first
    assert edu_db.delete_parent_profile("p_1") is True
    assert edu_db.get_parent_profile("p_1") is None
    assert edu_db.delete_parent_profile("p_1") is False  # 二次删除幂等


def test_delete_teacher_profile(edu_db: EduDB) -> None:
    edu_db.create_teacher_profile("t_1", "张老师", ["math"])
    assert edu_db.delete_teacher_profile("t_1") is True
    assert edu_db.get_teacher_profile("t_1") is None
    assert edu_db.delete_teacher_profile("t_1") is False


def test_set_edu_role_exclusive_three_state(edu_db: EduDB) -> None:
    """teacher → parent → None 三态互斥切换。"""
    edu_db.set_edu_role("u_1", "张老师", "teacher")
    assert edu_db.get_edu_role("u_1") == "teacher"
    assert edu_db.get_teacher_profile("u_1").display_name == "张老师"
    assert edu_db.get_parent_profile("u_1") is None

    edu_db.set_edu_role("u_1", "张老师", "parent")
    assert edu_db.get_edu_role("u_1") == "parent"
    assert edu_db.get_parent_profile("u_1") is not None
    assert edu_db.get_teacher_profile("u_1") is None

    edu_db.set_edu_role("u_1", "张老师", None)
    assert edu_db.get_edu_role("u_1") is None
    assert edu_db.get_teacher_profile("u_1") is None
    assert edu_db.get_parent_profile("u_1") is None


def test_get_edu_role_none_when_missing(edu_db: EduDB) -> None:
    assert edu_db.get_edu_role("u_ghost") is None


def test_set_edu_role_unknown_value_raises(edu_db: EduDB) -> None:
    with pytest.raises(ValueError):
        edu_db.set_edu_role("u_1", "x", "student")


# ── 班级删除级联清理 KB 目录（孤儿 KB 防治）─────────────────────────────


def test_delete_class_cascades_kb_dir_removal(
    edu_db: EduDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """删除班级后，其专属 KB（目录 + kb_config 条目）被级联清理。

    新实现按属主教师（teacher_uid）显式解析 KB 根（教师工作区 +
    admin 根双候选），不再走请求上下文的 get_path_service —— 这里把
    multi_user 的根常量重定向到 tmp 模拟教师工作区。
    """
    from deeptutor.multi_user import paths as mu_paths

    edu_db.create_teacher_profile("t_teacher1", "张老师", ["physics"])
    edu_db.create_class(
        class_id="c_cascade1",
        name="级联清理班",
        subject_id="physics",
        teacher_uid="t_teacher1",
        term="2026fall",
        kb_id="kb_physics_c_cascade1",
    )
    # 预置教师工作区 KB：目录 + kb_config 条目（模拟真实建班产物）
    kb_root = tmp_path / "users" / "t_teacher1" / "knowledge_bases"
    kb_dir = kb_root / "kb_physics_c_cascade1"
    kb_dir.mkdir(parents=True)
    (kb_dir / "raw").mkdir()
    (kb_dir / "raw" / "doc.md").write_text("x", encoding="utf-8")
    import json

    (kb_root / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb_physics_c_cascade1": {
                        "path": "kb_physics_c_cascade1",
                        "status": "initializing",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mu_paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(mu_paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")

    removed = edu_db.delete_class("c_cascade1")

    assert removed is True
    assert edu_db.get_class("c_cascade1") is None
    assert not kb_dir.exists(), "班级 KB 目录应随班级删除级联清理"
    config = json.loads((kb_root / "kb_config.json").read_text(encoding="utf-8"))
    assert "kb_physics_c_cascade1" not in config["knowledge_bases"], (
        "kb_config 条目应随目录一并清除"
    )


def test_delete_class_missing_kb_dir_still_succeeds(
    edu_db: EduDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KB 目录不存在时删除班级仍成功（best-effort 清理不阻断）。"""
    from deeptutor.multi_user import paths as mu_paths

    edu_db.create_teacher_profile("t_teacher1", "张老师", ["physics"])
    edu_db.create_class(
        class_id="c_nokb",
        name="无KB班",
        subject_id="physics",
        teacher_uid="t_teacher1",
        term="2026fall",
        kb_id="kb_physics_c_nokb",
    )
    monkeypatch.setattr(mu_paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(mu_paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")

    removed = edu_db.delete_class("c_nokb")

    assert removed is True
    assert edu_db.get_class("c_nokb") is None
    # 两个候选根都不应被探测出副作用（不存在的工作区不 mkdir）
    assert not (tmp_path / "users").exists()
    assert not (tmp_path / "admin").exists()


def test_delete_class_local_admin_cleans_admin_root(
    edu_db: EduDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本地模式/admin 账号建班（KB 在 admin 根）删除时同样级联清理。"""
    from deeptutor.multi_user import paths as mu_paths

    edu_db.create_teacher_profile("local-admin", "本地管理员", ["physics"])
    edu_db.create_class(
        class_id="c_admin1",
        name="本地班",
        subject_id="physics",
        teacher_uid="local-admin",
        term="2026fall",
        kb_id="kb_physics_c_admin1",
    )
    kb_root = tmp_path / "admin" / "knowledge_bases"
    kb_dir = kb_root / "kb_physics_c_admin1"
    kb_dir.mkdir(parents=True)
    (kb_dir / "raw").mkdir()
    import json

    (kb_root / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb_physics_c_admin1": {"path": "kb_physics_c_admin1", "status": "initializing"}
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mu_paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(mu_paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")

    removed = edu_db.delete_class("c_admin1")

    assert removed is True
    assert not kb_dir.exists(), "admin 根下的班级 KB 应被级联清理"
    config = json.loads((kb_root / "kb_config.json").read_text(encoding="utf-8"))
    assert "kb_physics_c_admin1" not in config["knowledge_bases"]
