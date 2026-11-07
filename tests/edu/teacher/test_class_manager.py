"""TEACHER-01 验收测试：ClassManager。

验收标准：
- 教师 A 无法操作教师 B 的班级（assert_teacher_owns_class）
- CSV 导入：username → uid 查询通过 deeptutor/multi_user/ 接口完成
- 入班码 10 分钟过期，使用后立即失效
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.class_manager import ClassManager, INVITE_CODE_TTL_SECONDS


class _RecordingTagger:
    """记录异步打标调用（替代真实 KBSubjectAutoTagger）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def tag_kb(self, kb_id: str, subject_hint: str | None = None) -> str:
        self.calls.append((kb_id, subject_hint))
        return subject_hint or ""


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Isolated edu.db + real KB manager rooted under tmp + recording tagger."""
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    tagger = _RecordingTagger()
    kb_root = tmp_path / "kb_fixture"
    manager = ClassManager(
        edu_db=edu_db,
        storage=storage,
        kb_manager=KnowledgeBaseManager(base_dir=str(kb_root)),
        tagger=tagger,
        kb_base_dir=str(kb_root),  # 隔离真实 KB 目录
    )

    # 多用户接口打桩：username→uid 与教师档案名
    monkeypatch.setattr(
        "deeptutor.multi_user.identity.get_user_by_id",
        lambda uid: (f"老师{uid[-2:]}", {"id": uid, "role": "user"}) if uid else None,
    )
    monkeypatch.setattr(
        "deeptutor.multi_user.identity.load_users",
        lambda: {
            "alice": {"id": "u_alice", "role": "user"},
            "bob": {"id": "u_bob", "role": "user"},
        },
    )
    return {"manager": manager, "edu_db": edu_db, "storage": storage, "tagger": tagger, "tmp": tmp_path}


def _read_kb_config(kb_root: Path) -> dict:
    import json

    return json.loads((kb_root / "kb_config.json").read_text(encoding="utf-8"))


def test_create_class_full_flow(env: dict) -> None:
    manager: ClassManager = env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")

    assert len(record.class_id) == 8
    assert record.kb_id == f"kb_math_{record.class_id}"
    assert record.mastery_path_ids == []
    # 班级 KB 已登记（create_directory_structure 内部登记），描述为班级描述
    kb_root = env["tmp"] / "kb_fixture"
    entry = _read_kb_config(kb_root)["knowledge_bases"][record.kb_id]
    assert entry.get("description") == f"班级 数学一班（math）专属知识库，由教师 t_math1 创建"
    assert entry.get("status") == "initializing"
    # 异步学科打标被触发（轮询最多 2s）
    deadline = time.time() + 2
    while not env["tagger"].calls and time.time() < deadline:
        time.sleep(0.01)
    assert env["tagger"].calls == [(record.kb_id, "math")]


def test_enroll_students_csv_username_resolution(env: dict) -> None:
    manager: ClassManager = env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    csv_content = "username\nalice\nbob\nnobody\n"
    result = manager.enroll_students_csv(record.class_id, "t_math1", csv_content)

    assert sorted(result.enrolled) == ["u_alice", "u_bob"]
    assert result.failed == [("nobody", "unknown user")]
    assert sorted(env["edu_db"].get_students(record.class_id)) == ["u_alice", "u_bob"]


def test_enroll_students_csv_uid_column(env: dict) -> None:
    manager: ClassManager = env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    result = manager.enroll_students_csv(record.class_id, "t_math1", "student_uid\nu_carol\n")
    assert result.enrolled == ["u_carol"]


def test_cross_teacher_operation_forbidden(env: dict) -> None:
    """教师 A 无法操作教师 B 的班级（验收标准）。"""
    manager: ClassManager = env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    with pytest.raises(PermissionError):
        manager.enroll_students_csv(record.class_id, "t_phy2", "student_uid\nu_carol\n")
    with pytest.raises(PermissionError):
        manager.generate_invite_code(record.class_id, "t_phy2")
    with pytest.raises(PermissionError):
        manager.bind_mastery_paths(record.class_id, "t_phy2", ["mp_1"])


def test_invite_code_one_time_and_expiry(env: dict) -> None:
    manager: ClassManager = env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    code = manager.generate_invite_code(record.class_id, "t_math1")

    assert manager.accept_invite_code(code, "u_stu1") is True
    assert "u_stu1" in env["edu_db"].get_students(record.class_id)
    # 一次性：使用后立即失效
    assert manager.accept_invite_code(code, "u_stu2") is False
    assert "u_stu2" not in env["edu_db"].get_students(record.class_id)

    # 过期码失效
    code2 = manager.generate_invite_code(record.class_id, "t_math1")
    codes = env["storage"].load_json(env["storage"].root / "invite_codes.json", {})
    codes[code2]["expires_at"] = int(time.time()) - 1
    env["storage"].save_json(env["storage"].root / "invite_codes.json", codes)
    assert manager.accept_invite_code(code2, "u_stu3") is False


def test_invite_code_ttl_constant() -> None:
    assert INVITE_CODE_TTL_SECONDS == 10 * 60


def test_bind_mastery_paths(env: dict) -> None:
    manager: ClassManager = env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    manager.bind_mastery_paths(record.class_id, "t_math1", ["mp_1", "mp_2"])
    updated = env["edu_db"].get_class(record.class_id)
    assert updated is not None and updated.mastery_path_ids == ["mp_1", "mp_2"]


def test_create_class_teacher_profile_auto_created(env: dict) -> None:
    manager: ClassManager = env["manager"]
    manager.create_class("t_math1", "数学一班", "math", "2026fall")
    profile = env["edu_db"].get_teacher_profile("t_math1")
    assert profile is not None
    assert profile.display_name == "老师h1"


# ── 班级 KB 授权（owner_uid 指向教师工作区）────────────────────────────────


@pytest.fixture
def grant_env(env: dict, monkeypatch: pytest.MonkeyPatch) -> dict:
    """在 env 之上隔离 multi_user 授权/身份存储（不触碰真实 data/）。

    ``grant_path`` 由模块级 ``GRANTS_DIR`` 派生，save_grant 校验用户存在
    走 identity.get_user_by_id —— 两者都通过 monkeypatch 打桩，测试结束
    自动还原，避免跨测试污染（曾致合跑时写穿到真实 data/system/grants）。
    """
    from deeptutor.multi_user import grants as gm
    from deeptutor.multi_user import identity as identity_module

    grants_dir = env["tmp"] / "grants"
    grants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gm, "GRANTS_DIR", grants_dir)
    monkeypatch.setattr(
        gm,
        "get_user_by_id",
        lambda uid: (uid, {"id": uid, "role": "user"}) if uid else None,
    )
    return {**env, "grants_dir": grants_dir}


def _grant_kb_items(grant_env: dict, uid: str) -> list[dict]:
    from deeptutor.multi_user import grants as grants_module

    return grants_module.load_grant(uid).get("knowledge_bases") or []


def test_invite_join_grants_class_kb_with_owner_uid(grant_env: dict) -> None:
    """入班码入班后：KB 授权条目带 owner_uid（指向教师工作区）。"""
    manager: ClassManager = grant_env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    code = manager.generate_invite_code(record.class_id, "t_math1")

    assert manager.accept_invite_code(code, "u_stu1") is True
    items = _grant_kb_items(grant_env, "u_stu1")
    assert len(items) == 1
    item = items[0]
    assert item["name"] == record.kb_id
    assert item["resource_id"] == f"admin:kb:{record.kb_id}"
    assert item["read_only"] is True
    assert item["owner_uid"] == "t_math1"


def test_csv_enroll_grants_class_kb_with_owner_uid(grant_env: dict) -> None:
    """CSV 批量导入的学生同样获得班级 KB 授权（缺陷 B 修复）。"""
    manager: ClassManager = grant_env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")
    result = manager.enroll_students_csv(record.class_id, "t_math1", "student_uid\nu_bob\n")
    assert "u_bob" in result.enrolled
    items = {item["name"]: item for item in _grant_kb_items(grant_env, "u_bob")}
    assert items[record.kb_id]["owner_uid"] == "t_math1"
    assert items[record.kb_id]["read_only"] is True


def test_legacy_grant_entry_upgraded_in_place(grant_env: dict) -> None:
    """旧格式授权（无 owner_uid）：入班/入班码/reconcile 任一路径都原位升级。"""
    from deeptutor.multi_user import grants as gm

    manager: ClassManager = grant_env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")

    # 预置旧格式条目（历史数据形态）
    legacy = {
        **gm.empty_grant("u_stu9"),
        "knowledge_bases": [
            {"name": record.kb_id, "resource_id": f"admin:kb:{record.kb_id}", "read_only": True}
        ],
    }
    gm.save_grant("u_stu9", legacy)
    assert _grant_kb_items(grant_env, "u_stu9")[0].get("owner_uid") is None

    # 入班码路径即时升级
    code = manager.generate_invite_code(record.class_id, "t_math1")
    assert manager.accept_invite_code(code, "u_stu9") is True
    item = _grant_kb_items(grant_env, "u_stu9")[0]
    assert len(_grant_kb_items(grant_env, "u_stu9")) == 1, "不应重复追加条目"
    assert item.get("owner_uid") == "t_math1"

    # reconcile 对已升级条目幂等
    assert manager.reconcile_kb_grants() == 0


def test_reconcile_backfills_owner_uid_for_stale_enrollment(grant_env: dict) -> None:
    """reconcile 为「有报名但授权缺失/旧格式」的存量学生补齐/升级授权。"""
    from deeptutor.multi_user import grants as gm

    manager: ClassManager = grant_env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")

    # 场景1：完全无授权条目（CSV 授权出现前的存量学生）
    grant_env["edu_db"].enroll_student(record.class_id, "u_carol", enrollment_id="e_x1")
    # 场景2：旧格式条目（无 owner_uid）
    grant_env["edu_db"].enroll_student(record.class_id, "u_dave", enrollment_id="e_x2")
    gm.save_grant(
        "u_dave",
        {
            **gm.empty_grant("u_dave"),
            "knowledge_bases": [
                {"name": record.kb_id, "resource_id": f"admin:kb:{record.kb_id}", "read_only": True}
            ],
        },
    )

    written = manager.reconcile_kb_grants()
    carol_items = _grant_kb_items(grant_env, "u_carol")
    dave_item = _grant_kb_items(grant_env, "u_dave")[0]
    assert carol_items and carol_items[0]["name"] == record.kb_id
    assert carol_items[0]["owner_uid"] == "t_math1"
    assert dave_item["owner_uid"] == "t_math1"
    assert written >= 2
    # 幂等：再跑一遍不再写
    assert manager.reconcile_kb_grants() == 0


def test_remove_and_delete_revoke_class_kb(grant_env: dict) -> None:
    """移除学生 / 删除班级回收 KB 授权（缺陷 C 修复）。"""
    manager: ClassManager = grant_env["manager"]
    record = manager.create_class("t_math1", "数学一班", "math", "2026fall")

    code = manager.generate_invite_code(record.class_id, "t_math1")
    assert manager.accept_invite_code(code, "u_stu1") is True
    code2 = manager.generate_invite_code(record.class_id, "t_math1")
    assert manager.accept_invite_code(code2, "u_stu2") is True
    assert _grant_kb_items(grant_env, "u_stu1")
    assert _grant_kb_items(grant_env, "u_stu2")

    # 移除单个学生 → 只回收该学生的条目
    manager.remove_student(record.class_id, "t_math1", "u_stu1")
    assert not _grant_kb_items(grant_env, "u_stu1")
    assert "u_stu1" not in grant_env["edu_db"].get_students(record.class_id)
    assert _grant_kb_items(grant_env, "u_stu2"), "其他学生的授权不受影响"

    # 越权移除被拒
    with pytest.raises(PermissionError):
        manager.remove_student(record.class_id, "t_phy2", "u_stu2")

    # 删除班级 → 全员回收
    assert manager.delete_class(record.class_id, "t_math1") is True
    assert not _grant_kb_items(grant_env, "u_stu2")
