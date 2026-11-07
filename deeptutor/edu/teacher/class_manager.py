"""TEACHER-01 — ClassManager（班级管理）。

操作流程（任务书 7.1）：

* 创建班级：生成 class_id → 写入 edu.db → 经 ``deeptutor/knowledge/`` 创建
  班级专属 KB（``kb_<subject_id>_<class_id>``）→ 异步触发 KBSubjectAutoTagger
  → 初始化空 mastery_path_ids；
* 导入学生（CSV）：解析 ``student_uid``/``username`` 列，username→uid 通过
  ``deeptutor/multi_user/`` 用户管理接口完成，批量写 Enrollment；
* 入班码：10 分钟有效期的一次性码，学生凭码入班。

所有写操作必须通过教师所有权校验（``assert_teacher_owns_class``）。
"""

from __future__ import annotations

import csv
import io
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from deeptutor.edu.db import ClassRecord, EduDB
from deeptutor.edu.iae.kb_tagger import KBSubjectAutoTagger
from deeptutor.edu.storage import EduStorage

# 入班码有效期（秒）
INVITE_CODE_TTL_SECONDS = 10 * 60


@dataclass(frozen=True, slots=True)
class EnrollResult:
    """CSV 批量导入结果。"""

    enrolled: list[str] = field(default_factory=list)  # 成功入班的 uid
    skipped: list[str] = field(default_factory=list)  # 已在本班的 uid
    failed: list[tuple[str, str]] = field(default_factory=list)  # (行标识, 原因)


class ClassManager:
    """班级生命周期管理（edu.db + 班级 KB + 入班码）。"""

    def __init__(
        self,
        edu_db: EduDB | None = None,
        storage: EduStorage | None = None,
        kb_manager: Any | None = None,
        tagger: KBSubjectAutoTagger | None = None,
        kb_base_dir: str | None = None,
        resolver: Any | None = None,
    ) -> None:
        self.edu_db = edu_db or EduDB()
        self.storage = storage or EduStorage()
        self._kb_manager = kb_manager  # 惰性加载，避免 import 时初始化真实 manager
        self.tagger = tagger or KBSubjectAutoTagger(storage=self.storage)
        # 班级 KB 根目录：显式注入（测试隔离）优先，否则运行时按当前用户
        # 的工作区解析（多用户模式下自动落到 data/users/<uid>/knowledge_bases）。
        self._kb_base_dir = kb_base_dir
        # 学生 workspace 路径解析（Mastery 自动发现需经此读 V2 store；可注入测试）
        self._resolver = resolver

    def _kb_root(self) -> str:
        if self._kb_base_dir is not None:
            return self._kb_base_dir
        from deeptutor.services.path_service import get_path_service

        return str(get_path_service().get_knowledge_bases_root())

    def _manager(self) -> Any:
        if self._kb_manager is None:
            from deeptutor.knowledge.manager import KnowledgeBaseManager

            self._kb_manager = KnowledgeBaseManager(base_dir=self._kb_root())
        return self._kb_manager

    def _ensure_class_kb(self, kb_id: str, description: str) -> None:
        """Create (or reuse) the class knowledge base via the knowledge layer.

        ``create_directory_structure()`` 会建立 raw/ + metadata.json 并在
        kb_config.json 登记条目（status=initializing，无索引——首次上传文档
        时由知识中心自动建索引并转 ready）。这里补写班级描述：不能用
        ``register_knowledge_base``（它整体覆盖条目为 {path, description}，
        会丢掉 status/progress 字段，且此处因已登记实际是死代码）。
        """
        manager = self._manager()
        if manager.get_kb_entry(kb_id) is not None:
            return
        from deeptutor.knowledge.initializer import KnowledgeBaseInitializer

        initializer = KnowledgeBaseInitializer(
            kb_name=kb_id,
            base_dir=self._kb_root(),
            rag_provider=None,
        )
        initializer.create_directory_structure()
        # 条目已由 create_directory_structure 登记（默认描述），原位补写
        # 班级描述，保留 status/progress 等其余字段。注意 get_kb_entry 返回
        # 浅拷贝，必须写回 config 再保存。
        entry = manager.get_kb_entry(kb_id)
        if entry is not None:
            manager.config.setdefault("knowledge_bases", {}).setdefault(kb_id, entry)
            manager.config["knowledge_bases"][kb_id]["description"] = description
            if hasattr(manager, "_save_config"):
                manager._save_config()

    # ── 班级创建 ───────────────────────────────────────────────────────────

    def create_class(
        self,
        teacher_uid: str,
        name: str,
        subject_id: str,
        term: str,
    ) -> ClassRecord:
        """Create a class with its dedicated knowledge base.

        Args:
            teacher_uid: multi_user uid of the owning teacher.
            name: class display name.
            subject_id: subject the class belongs to (e.g. "physics").
            term: term label (e.g. "2026fall").

        Returns:
            The stored ClassRecord.
        """
        class_id = uuid4().hex[:8]
        kb_id = f"kb_{subject_id}_{class_id}"

        # 1. 教师档案（Class 表外键要求存在；display_name 取自多用户体系）
        self._ensure_teacher_profile(teacher_uid)
        # 2. 先写入 edu.db：建班失败时（任何异常）不会残留班级 KB
        record = self.edu_db.create_class(
            class_id=class_id,
            name=name,
            subject_id=subject_id,
            teacher_uid=teacher_uid,
            term=term,
            kb_id=kb_id,
            mastery_path_ids=[],
        )
        # 3. 班级行落盘成功后才创建班级专属 KB（复用 knowledge 管理接口；
        #    KB 创建失败不阻断建班——教师可在后续重试或由 IAE 注入补齐）
        try:
            self._ensure_class_kb(
                kb_id,
                description=f"班级 {name}（{subject_id}）专属知识库，由教师 {teacher_uid} 创建",
            )
        except Exception:
            # 建班本身已成功；KB 缺失是软失败（惰性补齐）
            logger = __import__("logging").getLogger(__name__)
            logger.warning("Class KB creation failed for %s", kb_id, exc_info=True)
        # 4. 异步触发学科打标（不阻塞建班请求）
        threading.Thread(
            target=self.tagger.tag_kb, args=(kb_id,), kwargs={"subject_hint": subject_id},
            daemon=True,
        ).start()
        return record

    # ── 学生导入 ───────────────────────────────────────────────────────────

    def enroll_students_csv(
        self,
        class_id: str,
        teacher_uid: str,
        csv_content: str,
    ) -> EnrollResult:
        """Batch-enroll students from CSV (``student_uid`` or ``username`` col).

        username → uid resolution goes through the multi_user identity store.
        """
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)

        existing = set(self.edu_db.get_students(class_id))
        result = EnrollResult()
        users_by_username = self._load_users_by_username()

        rows = csv.DictReader(io.StringIO(csv_content))
        if rows.fieldnames is None:
            return result
        columns = {str(col).strip() for col in rows.fieldnames}
        uid_column = "student_uid" if "student_uid" in columns else "uid" if "uid" in columns else None
        username_column = "username" if "username" in columns else None

        for row in rows:
            student_uid = ""
            label = str(row)
            if uid_column:
                student_uid = str(row.get(uid_column) or "").strip()
            elif username_column:
                username = str(row.get(username_column) or "").strip()
                record = users_by_username.get(username)
                student_uid = str(record.get("id") or "") if record else ""
                label = username
            else:
                result.failed.append(("", "CSV must contain a student_uid or username column"))
                break

            if not student_uid:
                result.failed.append((label, "unknown user"))
                continue
            if student_uid in existing:
                result.skipped.append(student_uid)
                continue
            self.edu_db.enroll_student(
                class_id, student_uid, enrollment_id=f"e_{uuid4().hex[:12]}"
            )
            existing.add(student_uid)
            result.enrolled.append(student_uid)
            # 与入班码路径一致：KB 授权失败不阻断入班（可后续 reconcile 补齐）
            try:
                self._grant_class_kb(class_id, student_uid)
            except Exception:
                logger = __import__("logging").getLogger(__name__)
                logger.warning(
                    "KB grant failed for student=%s class=%s", student_uid, class_id, exc_info=True
                )
        return result

    # ── 入班码 ─────────────────────────────────────────────────────────────

    def generate_invite_code(self, class_id: str, teacher_uid: str) -> str:
        """Issue a one-time invite code valid for 10 minutes."""
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        code = secrets.token_urlsafe(6)
        codes = self._load_invite_codes()
        now = int(time.time())
        codes[code] = {"class_id": class_id, "expires_at": now + INVITE_CODE_TTL_SECONDS, "used_by": None}
        self.storage.save_json(self.storage.root / "invite_codes.json", codes)
        return code

    def accept_invite_code(self, code: str, student_uid: str) -> bool:
        """Redeem an invite code: enrolls the student, then invalidates the code.

        On success the student is also granted read access to the class
        knowledge base (via the multi_user grant store), so the class KB
        becomes visible in their Knowledge Center / RAG picker.

        Returns False when the code is unknown, expired, or already used.
        """
        codes = self._load_invite_codes()
        entry = codes.get(code)
        now = int(time.time())
        if not isinstance(entry, dict):
            return False
        if entry.get("used_by") or int(entry.get("expires_at") or 0) < now:
            return False
        class_id = str(entry.get("class_id") or "")
        if not class_id:
            return False
        self.edu_db.enroll_student(
            class_id, student_uid, enrollment_id=f"e_{uuid4().hex[:12]}"
        )
        entry["used_by"] = student_uid
        entry["used_at"] = now
        self.storage.save_json(self.storage.root / "invite_codes.json", codes)
        # 入班成功：把该班级的 KB 授权给学生（只读，追加到现有 grant）
        try:
            self._grant_class_kb(class_id, student_uid)
        except Exception:
            # KB 授权失败不阻断入班（学生仍可进班，KB 可后续补授权）
            logger = __import__("logging").getLogger(__name__)
            logger.warning(
                "KB grant failed for student=%s class=%s", student_uid, class_id, exc_info=True
            )
        return True

    def _grant_class_kb(self, class_id: str, student_uid: str) -> None:
        """Grant read access to the class KB via the multi_user grant store.

        The class KB lives in the *teacher's* workspace, so the grant entry
        carries ``owner_uid`` pointing at that workspace — the access layer
        (``knowledge_access``) resolves the KB against the owner's directory
        rather than the admin's. The ``admin:kb:`` id shape is kept so chat /
        RAG references and the front end need no changes.
        """
        record = self.edu_db.get_class(class_id)
        if record is None or not record.kb_id:
            return
        from deeptutor.multi_user import grants as grants_module

        grant = grants_module.load_grant(student_uid)
        kb_items = grant.get("knowledge_bases") or []
        for item in kb_items:
            if isinstance(item, dict) and (
                str(item.get("name") or item.get("kb_name") or "") == record.kb_id
                or str(item.get("resource_id") or item.get("id") or "")
                == f"admin:kb:{record.kb_id}"
            ):
                # 已有条目（可能是缺 owner_uid 的旧格式）：原位升级属主信息，
                # 保证 reconcile 能把历史授权修正到教师工作区。
                if item.get("owner_uid") != record.teacher_uid:
                    item["owner_uid"] = record.teacher_uid
                    item.setdefault("name", record.kb_id)
                    item.setdefault("resource_id", f"admin:kb:{record.kb_id}")
                    item["read_only"] = True
                    grant["knowledge_bases"] = kb_items
                    grants_module.save_grant(student_uid, grant)
                return
        kb_items.append(
            {
                "name": record.kb_id,
                "resource_id": f"admin:kb:{record.kb_id}",
                "read_only": True,
                "owner_uid": record.teacher_uid,
            }
        )
        grant["knowledge_bases"] = kb_items
        grants_module.save_grant(student_uid, grant)

    def _grant_kb_to_students(
        self, kb_id: str, teacher_uid: str, student_uids: list[str]
    ) -> dict:
        """Grant a specific KB to a list of students (generic, not tied to class.kb_id).

        Used by the class KB management API to grant additional KBs to all
        enrolled students. Idempotent: already-granted entries are updated
        in-place.
        """
        from deeptutor.multi_user import grants as grants_module

        granted, skipped, errors = [], [], []
        resource_id = f"admin:kb:{kb_id}"
        for uid in student_uids:
            try:
                grant = grants_module.load_grant(uid)
                kb_items = grant.get("knowledge_bases") or []
                # Check if this KB is already granted to this student
                existing = next(
                    (
                        item
                        for item in kb_items
                        if str(item.get("name") or "") == kb_id
                        or str(item.get("resource_id") or "") == resource_id
                    ),
                    None,
                )
                if existing:
                    if existing.get("owner_uid") != teacher_uid:
                        existing["owner_uid"] = teacher_uid
                        existing["resource_id"] = resource_id
                        existing["read_only"] = True
                        grant["knowledge_bases"] = kb_items
                        grants_module.save_grant(uid, grant)
                    skipped.append(uid)
                    continue
                kb_items.append(
                    {
                        "name": kb_id,
                        "resource_id": resource_id,
                        "read_only": True,
                        "owner_uid": teacher_uid,
                    }
                )
                grant["knowledge_bases"] = kb_items
                grants_module.save_grant(uid, grant)
                granted.append(uid)
            except Exception as exc:
                errors.append({"uid": uid, "error": str(exc)})
        return {"granted": granted, "skipped": skipped, "errors": errors}

    def _revoke_kb_from_students(
        self, kb_id: str, student_uids: list[str]
    ) -> dict:
        """Revoke a specific KB from a list of students."""
        from deeptutor.multi_user import grants as grants_module

        revoked, errors = [], []
        resource_id = f"admin:kb:{kb_id}"
        for uid in student_uids:
            try:
                grant = grants_module.load_grant(uid)
                kb_items = grant.get("knowledge_bases") or []
                kept = [
                    item
                    for item in kb_items
                    if not (
                        isinstance(item, dict)
                        and (
                            str(item.get("name") or "") == kb_id
                            or str(item.get("resource_id") or "") == resource_id
                        )
                    )
                ]
                if len(kept) != len(kb_items):
                    grant["knowledge_bases"] = kept
                    grants_module.save_grant(uid, grant)
                    revoked.append(uid)
            except Exception as exc:
                errors.append({"uid": uid, "error": str(exc)})
        return {"revoked": revoked, "errors": errors}

    def _revoke_class_kb(self, class_id: str, student_uid: str) -> None:
        """Remove the class-KB entry from the student's grant store."""
        record = self.edu_db.get_class(class_id)
        if record is None or not record.kb_id:
            return
        from deeptutor.multi_user import grants as grants_module

        grant = grants_module.load_grant(student_uid)
        kb_items = grant.get("knowledge_bases") or []
        resource_id = f"admin:kb:{record.kb_id}"
        kept = [
            item
            for item in kb_items
            if isinstance(item, dict)
            and str(item.get("resource_id") or item.get("id") or "") != resource_id
            and str(item.get("name") or item.get("kb_name") or "") != record.kb_id
        ]
        if len(kept) != len(kb_items):
            grant["knowledge_bases"] = kept
            grants_module.save_grant(student_uid, grant)

    # ── 退出 / 解散（含授权回收）────────────────────────────────────────────

    def remove_student(self, class_id: str, teacher_uid: str, student_uid: str) -> None:
        """Drop a student's enrollment and revoke their class-KB grant."""
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        self.edu_db.remove_enrollment(class_id, student_uid)
        try:
            self._revoke_class_kb(class_id, student_uid)
        except Exception:
            # 授权回收失败不阻断移除（下次 reconcile 不会复活已移除的报名）
            logger = __import__("logging").getLogger(__name__)
            logger.warning(
                "KB revoke failed for student=%s class=%s", student_uid, class_id, exc_info=True
            )

    def delete_class(self, class_id: str, teacher_uid: str) -> bool:
        """Delete a class, revoking every enrolled student's KB grant first."""
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        for student_uid in list(self.edu_db.get_students(class_id)):
            try:
                self._revoke_class_kb(class_id, student_uid)
            except Exception:
                logger = __import__("logging").getLogger(__name__)
                logger.warning(
                    "KB revoke failed for student=%s class=%s", student_uid, class_id, exc_info=True
                )
        return self.edu_db.delete_class(class_id)

    # ── 存量数据自愈 ────────────────────────────────────────────────────────

    def reconcile_kb_grants(self) -> int:
        """Backfill class-KB grants for all active enrollments (idempotent).

        Repairs two legacy shapes in one pass: enrollments made before KB
        granting existed at all, and grant entries written without
        ``owner_uid`` (they resolved to the wrong workspace). Runs once per
        process after the edu service group is built. Returns the number of
        grants written. Also backfills extra class KB grants.

        Per-student failures are tolerated: a stale enrollment whose account
        no longer exists (``save_grant`` raises ``ValueError`` for an unknown
        uid) must not abort the backfill for every other student. Skipped
        enrollments are logged once per pass so the residue stays visible.
        """
        import logging

        from deeptutor.multi_user import grants as grants_module

        logger = logging.getLogger(__name__)
        written = 0
        skipped: list[str] = []
        for class_id in self.edu_db.list_class_ids():
            record = self.edu_db.get_class(class_id)
            if record is None or record.status != "active" or not record.kb_id:
                continue
            student_uids = list(self.edu_db.get_students(record.class_id))
            # Main class KB
            for uid in student_uids:
                try:
                    before = grants_module.load_grant(uid)
                    self._grant_class_kb(record.class_id, uid)
                    after = grants_module.load_grant(uid)
                    if before != after:
                        written += 1
                except Exception as exc:  # noqa: BLE001 - one stale row must not stop the pass
                    skipped.append(f"{uid}@{record.class_id}: {exc}")
            # Extra class KBs
            for kb_id in record.extra_kb_ids:
                for uid in student_uids:
                    try:
                        before = grants_module.load_grant(uid)
                        self._grant_kb_to_students(kb_id, record.teacher_uid, [uid])
                        after = grants_module.load_grant(uid)
                        if before != after:
                            written += 1
                    except Exception as exc:  # noqa: BLE001 - same tolerance as above
                        skipped.append(f"{uid}@{record.class_id}/{kb_id}: {exc}")
        if skipped:
            logger.warning(
                "Class-KB grant reconcile skipped %d enrollment(s): %s",
                len(skipped),
                "; ".join(skipped[:5]) + (" …" if len(skipped) > 5 else ""),
            )
        return written

    # ── Mastery Path 绑定 ──────────────────────────────────────────────────

    def bind_mastery_paths(self, class_id: str, teacher_uid: str, mp_ids: list[str]) -> None:
        """Bind mastery path ids to a class (replace semantics)."""
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        self.edu_db.set_class_mastery_paths(class_id, list(mp_ids))

    def discover_class_mastery_topics(
        self, class_id: str, teacher_uid: str
    ) -> dict[str, list[dict[str, str]]]:
        """Scan every enrolled student's V2 Mastery store, return their real topics.

        返回 ``{uid: [{"path_id", "name"}]}``（仅含该生 workspace 实际存在的
        mastery topic）。这是「自动发现并绑定」的数据源——教师无需手填随机
        哈希 topic id，前端据此展示真实主题名并一键绑定。

        铁律①：只读各学生 ``mastery/mastery.sqlite3``（``mode=ro``），不写
        任何学生工作区。路径经 :class:`WorkspaceResolver` 解析。
        """
        from deeptutor.edu.workspace_resolver import WorkspaceResolver

        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        resolver = getattr(self, "_resolver", None) or WorkspaceResolver()
        discovered: dict[str, list[dict[str, str]]] = {}
        for uid in self.edu_db.get_students(class_id):
            topics = self._list_mastery_topics(resolver, uid)
            if topics:
                discovered[uid] = topics
        return discovered

    def bind_discovered_topics(self, class_id: str, teacher_uid: str, uids: list[str]) -> list[str]:
        """Bind the union of topics discovered for the given students to the class.

        从 ``uids`` 中每位学生的 V2 store 枚举真实 topic，合并去重后整体绑定
        到班级（``bind_mastery_paths`` 的 replace 语义）。仅绑定该生 workspace
        确实存在的 topic，不引入伪造/跨生 id。返回绑定的 path_id 列表。

        铁律①：发现阶段只读学生 workspace；绑定仅写 edu.db。
        """
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        resolver = getattr(self, "_resolver", None) or WorkspaceResolver()
        bound: list[str] = []
        seen: set[str] = set()
        for uid in uids:
            self.edu_db.assert_student_in_class(uid, class_id)
            for topic in self._list_mastery_topics(resolver, uid):
                path_id = topic["path_id"]
                if path_id not in seen:
                    seen.add(path_id)
                    bound.append(path_id)
        if bound:
            self.bind_mastery_paths(class_id, teacher_uid, bound)
        return bound

    def _list_mastery_topics(
        self, resolver: "WorkspaceResolver", uid: str
    ) -> list[dict[str, str]]:
        """List one student's mastery topics (id + display name) from the V2 store.

        读 V2 ``mastery.sqlite3``（``mode=ro``）的 ``mastery_paths`` +
        ``state_json.name``；DB 不存在/无 topic 时返回空（该生未用 mastery）。
        """
        import json
        import sqlite3

        db_path = resolver.mastery_store_db(uid)
        resolver.assert_no_l1_access(db_path)
        if not db_path.exists():
            return []
        try:
            uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
            with sqlite3.connect(uri, uri=True) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT path_id, state_json FROM mastery_paths"
                ).fetchall()
        except sqlite3.Error:
            return []
        topics: list[dict[str, str]] = []
        for row in rows:
            name = ""
            try:
                state = json.loads(row["state_json"]) if row["state_json"] else {}
                name = str(state.get("name") or "")
            except (json.JSONDecodeError, TypeError):
                state = {}
            topics.append({"path_id": str(row["path_id"]), "name": name or str(row["path_id"])})
        return topics

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _ensure_teacher_profile(self, teacher_uid: str) -> None:
        display_name = teacher_uid
        from deeptutor.multi_user.identity import get_user_by_id

        record = get_user_by_id(teacher_uid)
        if record is not None:
            display_name = str(record[0])
        self.edu_db.create_teacher_profile(teacher_uid, display_name, [])

    def _load_users_by_username(self) -> dict[str, dict[str, Any]]:
        from deeptutor.multi_user.identity import load_users

        try:
            return load_users()
        except Exception:
            return {}

    def _load_invite_codes(self) -> dict[str, Any]:
        value = self.storage.load_json(self.storage.root / "invite_codes.json", {})
        return value if isinstance(value, dict) else {}


__all__ = ["ClassManager", "EnrollResult", "INVITE_CODE_TTL_SECONDS"]
