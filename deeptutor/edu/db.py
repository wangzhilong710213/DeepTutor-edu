"""EduDB — ``data/system/edu/edu.db`` 的唯一访问封装。

全系统不允许任何其他模块直接 ``sqlite3.connect`` 到 edu.db：edu 域内的
所有数据库操作（班级、报名、家长绑定、报表记录、IAE 确认审计）必须经过
本模块的 :class:`EduDB`。

数据库首次访问时自动完成目录创建与建表（幂等），不影响现有
``data/system/{auth,grants,audit}`` 目录。
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from deeptutor.edu.storage import EduStorage

# 任务书 5.2 完整 DDL（含性能索引）。执行于 data/system/edu/edu.db。
_SCHEMA = """
CREATE TABLE IF NOT EXISTS Subject (
    subject_id   TEXT PRIMARY KEY,   -- "physics", "math", "chemistry"
    name         TEXT NOT NULL,      -- "物理", "数学", "化学"
    created_at   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS TeacherProfile (
    teacher_uid  TEXT PRIMARY KEY,   -- 对应 multi_user 体系中的 uid
    display_name TEXT NOT NULL,
    subjects     TEXT NOT NULL,      -- JSON: ["physics", "math"]
    created_at   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS Class (
    class_id         TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    subject_id       TEXT NOT NULL,
    teacher_uid      TEXT NOT NULL,
    term             TEXT NOT NULL,
    kb_id            TEXT NOT NULL,
    extra_kb_ids     TEXT NOT NULL DEFAULT '[]',  -- JSON array of additional KB ids granted to class students
    mastery_path_ids TEXT NOT NULL,  -- JSON array
    status           TEXT DEFAULT 'active',
    created_at       INTEGER NOT NULL,
    FOREIGN KEY (subject_id)  REFERENCES Subject(subject_id),
    FOREIGN KEY (teacher_uid) REFERENCES TeacherProfile(teacher_uid)
);

CREATE TABLE IF NOT EXISTS Enrollment (
    enrollment_id TEXT PRIMARY KEY,
    class_id      TEXT NOT NULL,
    student_uid   TEXT NOT NULL,
    status        TEXT DEFAULT 'active',
    joined_at     INTEGER NOT NULL,
    FOREIGN KEY (class_id) REFERENCES Class(class_id),
    UNIQUE (class_id, student_uid)
);

CREATE TABLE IF NOT EXISTS ParentLink (
    link_id       TEXT PRIMARY KEY,
    student_uid   TEXT NOT NULL,
    parent_uid    TEXT,
    im_routes     TEXT NOT NULL,     -- JSON: [{"channel":"wecom","id":"xxx"}]
    report_policy TEXT NOT NULL,     -- JSON: {"cadence":"weekly","day":0,"hour":20}
    status        TEXT DEFAULT 'active',
    created_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ParentProfile (
    parent_uid TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS StudentProfile (
    student_uid  TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,     -- 学生真实姓名（可选，管理员创建时填写）
    created_at   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ReportRecord (
    report_id     TEXT PRIMARY KEY,
    report_type   TEXT NOT NULL,
    scope_type    TEXT NOT NULL,
    scope_id      TEXT NOT NULL,
    subject_id    TEXT,
    artifact_path TEXT NOT NULL,
    generated_at  INTEGER NOT NULL,
    generated_by  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS IAEConfirmAudit (
    audit_id      TEXT PRIMARY KEY,
    conf_id       TEXT NOT NULL,
    teacher_uid   TEXT NOT NULL,
    action        TEXT NOT NULL,    -- "confirm"|"correct"|"mark_cross"
    original_subj TEXT,
    final_subj    TEXT,
    confirmed_at  INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_enrollment_class   ON Enrollment(class_id);
CREATE INDEX IF NOT EXISTS idx_enrollment_student ON Enrollment(student_uid);
CREATE INDEX IF NOT EXISTS idx_parentlink_student ON ParentLink(student_uid);
CREATE INDEX IF NOT EXISTS idx_report_scope       ON ReportRecord(scope_id, scope_type);
"""


def _now() -> int:
    return int(time.time())


def _parse_json(text: str | None, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except Exception:
        return default


@dataclass(frozen=True, slots=True)
class TeacherProfile:
    """TeacherProfile 表记录。"""

    teacher_uid: str
    display_name: str
    subjects: list[str]
    created_at: int


@dataclass(frozen=True, slots=True)
class ParentProfile:
    """ParentProfile 表记录（家长角色建档，学生关联走 ParentLink）。"""

    parent_uid: str
    created_at: int


@dataclass(frozen=True, slots=True)
class StudentProfile:
    """StudentProfile 表记录（学生真实姓名，可选）。"""

    student_uid: str
    display_name: str
    created_at: int


@dataclass(frozen=True, slots=True)
class ClassRecord:
    """Class 表记录（mastery_path_ids / extra_kb_ids 已反序列化）。"""

    class_id: str
    name: str
    subject_id: str
    teacher_uid: str
    term: str
    kb_id: str
    extra_kb_ids: list[str]
    mastery_path_ids: list[str]
    status: str
    created_at: int


@dataclass(frozen=True, slots=True)
class EnrollmentRecord:
    """Enrollment 表记录。"""

    enrollment_id: str
    class_id: str
    student_uid: str
    status: str
    joined_at: int


@dataclass(frozen=True, slots=True)
class ParentLink:
    """ParentLink 表记录（im_routes / report_policy 已反序列化）。"""

    link_id: str
    student_uid: str
    parent_uid: str | None
    im_routes: list[dict[str, Any]]
    report_policy: dict[str, Any]
    status: str
    created_at: int


class EduDB:
    """edu.db 的唯一访问封装。每次操作独立连接，天然线程安全。"""

    def __init__(self, storage: EduStorage | None = None) -> None:
        self._storage = storage or EduStorage()

    @property
    def db_path(self) -> Path:
        return self._storage.root / "edu.db"

    # ── 连接与建表 ─────────────────────────────────────────────────────────

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open an edu.db connection with deterministic close.

        sqlite3.Connection's own context manager commits/rolls back but does
        NOT close the connection — naked ``with sqlite3.connect(...)`` leaks
        one FD per call until GC (同 deeptutor/services/session/
        sqlite_store.py 的处理)。长期运行的服务器在大量请求（如学生名单
        逐用户查询）后会耗尽句柄，导致 sqlite 操作阻塞、请求挂起。
        这里用 contextmanager 包裹：干净退出提交、异常回滚、必定 close。
        """
        self._storage.ensure_dirs()
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        """Create the schema. Idempotent; runs lazily on first access.

        Also runs forward-only migration steps for any columns added after the
        initial schema was created, so existing databases pick up new fields
        without manual ALTER TABLE.
        """
        with self._connect() as connection:
            connection.executescript(_SCHEMA)
            # Migration: add extra_kb_ids if missing (added in v1.6.5).
            try:
                connection.execute(
                    "ALTER TABLE Class ADD COLUMN extra_kb_ids TEXT NOT NULL DEFAULT '[]'"
                )
                connection.commit()
            except Exception:
                # Column already exists or other migration error — ignore.
                pass

    # ── 读接口 ─────────────────────────────────────────────────────────────

    def get_class(self, class_id: str) -> ClassRecord | None:
        """Return the class record, or None when the class does not exist."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM Class WHERE class_id = ?", (class_id,)
            ).fetchone()
        if row is None:
            return None
        return ClassRecord(
            class_id=row["class_id"],
            name=row["name"],
            subject_id=row["subject_id"],
            teacher_uid=row["teacher_uid"],
            term=row["term"],
            kb_id=row["kb_id"],
            extra_kb_ids=_parse_json(row["extra_kb_ids"] if "extra_kb_ids" in row.keys() else "[]", []),
            mastery_path_ids=_parse_json(row["mastery_path_ids"], []),
            status=row["status"],
            created_at=row["created_at"],
        )

    def get_students(self, class_id: str) -> list[str]:
        """Return the uid list of students enrolled in *class_id*."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT student_uid FROM Enrollment WHERE class_id = ? AND status = 'active'",
                (class_id,),
            ).fetchall()
        return [str(row["student_uid"]) for row in rows]

    def get_parent_links(self, student_uid: str) -> list[ParentLink]:
        """Return all active parent links of *student_uid*."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM ParentLink WHERE student_uid = ? AND status = 'active'",
                (student_uid,),
            ).fetchall()
        return [
            ParentLink(
                link_id=row["link_id"],
                student_uid=row["student_uid"],
                parent_uid=row["parent_uid"] or None,
                im_routes=_parse_json(row["im_routes"], []),
                report_policy=_parse_json(row["report_policy"], {}),
                status=row["status"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def get_teacher_profile(self, teacher_uid: str) -> TeacherProfile | None:
        """Return the teacher profile, or None."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM TeacherProfile WHERE teacher_uid = ?", (teacher_uid,)
            ).fetchone()
        if row is None:
            return None
        return TeacherProfile(
            teacher_uid=row["teacher_uid"],
            display_name=row["display_name"],
            subjects=_parse_json(row["subjects"], []),
            created_at=row["created_at"],
        )

    def get_parent_profile(self, parent_uid: str) -> ParentProfile | None:
        """Return the parent profile, or None."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM ParentProfile WHERE parent_uid = ?", (parent_uid,)
            ).fetchone()
        if row is None:
            return None
        return ParentProfile(parent_uid=row["parent_uid"], created_at=row["created_at"])

    def get_student_profile(self, student_uid: str) -> StudentProfile | None:
        """Return the student profile (display name), or None."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM StudentProfile WHERE student_uid = ?", (student_uid,)
            ).fetchone()
        if row is None:
            return None
        return StudentProfile(
            student_uid=row["student_uid"],
            display_name=row["display_name"],
            created_at=row["created_at"],
        )

    def create_student_profile(self, student_uid: str, display_name: str) -> StudentProfile:
        """Create a student profile. Idempotent by student_uid."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO StudentProfile (student_uid, display_name, created_at)
                VALUES (?, ?, ?)
                """,
                (student_uid, display_name, _now()),
            )
            connection.commit()
        profile = self.get_student_profile(student_uid)
        assert profile is not None
        return profile

    def delete_student_profile(self, student_uid: str) -> bool:
        """Delete a student profile. Returns True when a row was removed."""
        self._initialize()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM StudentProfile WHERE student_uid = ?", (student_uid,)
            )
            connection.commit()
        return cursor.rowcount > 0

    def get_edu_role(self, user_id: str) -> str | None:
        """The user's edu role ("teacher" | "parent"), or None when unbound.

        TeacherProfile 与 ParentProfile 的互斥性由 :meth:`set_edu_role`
        保证，因此 UNION ALL 至多命中一行。
        """
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 'teacher' AS role FROM TeacherProfile WHERE teacher_uid = ?
                UNION ALL
                SELECT 'parent' AS role FROM ParentProfile WHERE parent_uid = ?
                """,
                (user_id, user_id),
            ).fetchone()
        return str(row["role"]) if row is not None else None

    def delete_class(self, class_id: str) -> bool:
        """Delete a class and its enrollments atomically.

        ParentLink 是学生-家长关系（由教师绑定页管理），不随班级删除级联；
        ReportRecord 保留历史（报表归档不可删）。返回 True 表示班级被删除。

        班级专属 KB（``kb_<subject>_<class_id>``）随班级删除一并清理，
        避免删除班级后残留孤儿 KB 目录（历史上测试班级反复创建/删除曾
        累积 250+ 个空壳目录拖垮 ``/knowledge/list`` 扫描）。KB 位置按
        班级属主教师解析（与建班时属主 scope 一致），不依赖请求上下文；
        清理是 best-effort：目录/条目不存在或删除失败只记日志，不阻断
        班级删除。
        """
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT kb_id, teacher_uid FROM Class WHERE class_id = ?", (class_id,)
            ).fetchone()
            cursor = connection.execute(
                "DELETE FROM Enrollment WHERE class_id = ?", (class_id,)
            )
            class_cursor = connection.execute(
                "DELETE FROM Class WHERE class_id = ?", (class_id,)
            )
            connection.commit()
        removed = class_cursor.rowcount > 0
        if removed and row is not None:
            self._delete_class_kb_dir(str(row["teacher_uid"]), str(row["kb_id"]))
        return removed

    def _delete_class_kb_dir(self, teacher_uid: str, kb_id: str) -> None:
        """Best-effort removal of the class KB (directory + kb_config entry).

        The class KB's physical location follows the *owning teacher's*
        workspace at creation time, not the current request context: regular
        teachers live under ``data/users/<uid>/knowledge_bases/`` while
        local-mode and admin-account classes land in the admin root
        ``data/knowledge_bases/``. Both candidate roots are probed explicitly
        from ``teacher_uid`` so any execution context (authenticated request,
        local mode, admin-owned class, background task) removes the right
        directory. ``kb_id`` is a random 8-hex class id, so probing both roots
        is safe. Failures are logged, never raised — KB cleanup must not break
        the class deletion that already committed.
        """
        import logging

        from deeptutor.knowledge.manager import KnowledgeBaseManager
        from deeptutor.multi_user.paths import (
            get_admin_path_service,
            get_path_service_for_scope,
            scope_for_user,
        )

        logger = logging.getLogger(__name__)
        candidates = [
            get_path_service_for_scope(
                scope_for_user(teacher_uid, is_admin=False)
            ).get_knowledge_bases_root()
            / kb_id,  # teacher workspace
            get_admin_path_service().get_knowledge_bases_root() / kb_id,  # admin root
        ]
        removed = False
        for kb_dir in candidates:
            kb_root = kb_dir.parent
            if not kb_root.is_dir():
                continue  # workspace never materialised; skip to avoid mkdir side effects
            try:
                # Idempotent primitive: removes the directory (with Windows
                # read-only retry) and purges the kb_config entry even when
                # the folder is already gone.
                manager = KnowledgeBaseManager(base_dir=str(kb_root))
                if manager.delete_knowledge_base(kb_id, confirm=True):
                    removed = True
                    logger.info(
                        "Removed class KB %s at %s (cascade from delete_class)",
                        kb_id,
                        kb_dir,
                    )
            except ValueError:
                pass  # neither directory nor entry under this root
            except Exception:
                logger.warning(
                    "Failed to clean class KB %s at %s", kb_id, kb_dir, exc_info=True
                )
        if not removed:
            logger.info(
                "No class KB found to remove for %s (probed: %s)",
                kb_id,
                [str(p) for p in candidates],
            )

    def list_class_ids(self) -> list[str]:
        """All class ids (for scheduler scans / admin views)."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute("SELECT class_id FROM Class").fetchall()
        return sorted(str(row["class_id"]) for row in rows)

    def list_classes_for_teacher(self, teacher_uid: str) -> list[ClassRecord]:
        """Return all classes owned by *teacher_uid* (active first)."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT class_id FROM Class WHERE teacher_uid = ? ORDER BY status, created_at",
                (teacher_uid,),
            ).fetchall()
        classes = [self.get_class(str(row["class_id"])) for row in rows]
        return [record for record in classes if record is not None]

    # ── 所有权断言 ─────────────────────────────────────────────────────────

    def assert_teacher_owns_class(self, teacher_uid: str, class_id: str) -> None:
        """Validate teacher ownership of a class; raise ``PermissionError``.

        Both "class does not exist" and "class belongs to another teacher"
        fail with ``PermissionError`` — callers must never learn whether a
        foreign class id exists.
        """
        record = self.get_class(class_id)
        if record is None or record.teacher_uid != teacher_uid:
            raise PermissionError(
                f"teacher_uid={teacher_uid!r} does not own class_id={class_id!r}"
            )

    def assert_student_in_class(self, student_uid: str, class_id: str) -> None:
        """Raise ``PermissionError`` unless *student_uid* is enrolled in *class_id*."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM Enrollment WHERE class_id = ? AND student_uid = ? AND status = 'active'",
                (class_id, student_uid),
            ).fetchone()
        if row is None:
            raise PermissionError(
                f"student_uid={student_uid!r} is not enrolled in class_id={class_id!r}"
            )

    # ── 写接口 ─────────────────────────────────────────────────────────────

    def create_teacher_profile(
        self, teacher_uid: str, display_name: str, subjects: list[str]
    ) -> TeacherProfile:
        """Create (or refresh) a teacher profile. Idempotent by teacher_uid."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO TeacherProfile (teacher_uid, display_name, subjects, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(teacher_uid) DO UPDATE SET
                    display_name = excluded.display_name,
                    subjects = excluded.subjects
                """,
                (teacher_uid, display_name, json.dumps(subjects, ensure_ascii=False), _now()),
            )
            connection.commit()
        profile = self.get_teacher_profile(teacher_uid)
        assert profile is not None
        return profile

    def create_parent_profile(self, parent_uid: str) -> ParentProfile:
        """Create a parent profile. Idempotent by parent_uid."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO ParentProfile (parent_uid, created_at)
                VALUES (?, ?)
                """,
                (parent_uid, _now()),
            )
            connection.commit()
        profile = self.get_parent_profile(parent_uid)
        assert profile is not None
        return profile

    def delete_teacher_profile(self, teacher_uid: str) -> bool:
        """Delete a teacher profile. Returns True when a row was removed."""
        self._initialize()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM TeacherProfile WHERE teacher_uid = ?", (teacher_uid,)
            )
            connection.commit()
        return cursor.rowcount > 0

    def delete_parent_profile(self, parent_uid: str) -> bool:
        """Delete a parent profile. Returns True when a row was removed."""
        self._initialize()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM ParentProfile WHERE parent_uid = ?", (parent_uid,)
            )
            connection.commit()
        return cursor.rowcount > 0

    def set_edu_role(
        self, user_id: str, display_name: str, edu_role: str | None
    ) -> None:
        """Bind or unbind a user's edu role (mutually exclusive three-state).

        This is the single orchestration point for edu role binding: both the
        admin create-user flow and the PUT /users/{username}/edu-role endpoint
        go through here, so TeacherProfile / ParentProfile can never coexist
        for the same user id.

        Args:
            user_id: multi_user account uid.
            display_name: teacher display name (ignored for parent/None).
            edu_role: "teacher" | "parent" | None (None unbinds both).
        """
        if edu_role == "teacher":
            self.create_teacher_profile(user_id, display_name, [])
            self.delete_parent_profile(user_id)
        elif edu_role == "parent":
            self.create_parent_profile(user_id)
            self.delete_teacher_profile(user_id)
        elif edu_role is None:
            self.delete_teacher_profile(user_id)
            self.delete_parent_profile(user_id)
        else:
            raise ValueError(f"Unknown edu_role: {edu_role!r}")

    def get_subject_name(self, subject_id: str) -> str:
        """Display name of a subject (falls back to the id)."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT name FROM Subject WHERE subject_id = ?", (subject_id,)
            ).fetchone()
        return str(row["name"]) if row is not None else subject_id

    def ensure_subject(self, subject_id: str, name: str | None = None) -> None:
        """Register a subject row if missing. Idempotent.

        ``Class.subject_id`` has a foreign key into ``Subject``, so callers
        that invent subject ids (custom catalogs) must register them first;
        ``create_class`` does this automatically with the id as a fallback
        display name.
        """
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO Subject (subject_id, name, created_at)
                VALUES (?, ?, ?)
                """,
                (subject_id, name or subject_id, _now()),
            )
            connection.commit()

    def create_class(
        self,
        *,
        class_id: str,
        name: str,
        subject_id: str,
        teacher_uid: str,
        term: str,
        kb_id: str,
        mastery_path_ids: list[str] | None = None,
        status: str = "active",
    ) -> ClassRecord:
        """Insert a class row. The teacher profile must already exist."""
        self._initialize()
        self.ensure_subject(subject_id)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO Class
                    (class_id, name, subject_id, teacher_uid, term, kb_id,
                     mastery_path_ids, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    class_id,
                    name,
                    subject_id,
                    teacher_uid,
                    term,
                    kb_id,
                    json.dumps(mastery_path_ids or [], ensure_ascii=False),
                    status,
                    _now(),
                ),
            )
            connection.commit()
        record = self.get_class(class_id)
        assert record is not None
        return record

    def update_class(self, class_id: str, *, name: str | None = None, term: str | None = None, status: str | None = None) -> None:
        """Update mutable class fields (name/term/status). None fields are kept."""
        self._initialize()
        updates: list[str] = []
        params: list[Any] = []
        for column, value in (("name", name), ("term", term), ("status", status)):
            if value is not None:
                updates.append(f"{column} = ?")
                params.append(value)
        if not updates:
            return
        params.append(class_id)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE Class SET {', '.join(updates)} WHERE class_id = ?", params
            )
            connection.commit()

    def set_class_extra_kbs(self, class_id: str, extra_kb_ids: list[str]) -> None:
        """Set the extra KB ids for a class (replaces existing list)."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                "UPDATE Class SET extra_kb_ids = ? WHERE class_id = ?",
                (json.dumps(extra_kb_ids, ensure_ascii=False), class_id),
            )
            connection.commit()

    def list_report_records(self, scope_id: str) -> list[dict[str, Any]]:
        """Return generated-report records for one scope, newest first."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM ReportRecord WHERE scope_id = ? ORDER BY generated_at DESC",
                (scope_id,),
            ).fetchall()
        return [
            {
                "report_id": row["report_id"],
                "report_type": row["report_type"],
                "scope_type": row["scope_type"],
                "scope_id": row["scope_id"],
                "subject_id": row["subject_id"],
                "artifact_path": row["artifact_path"],
                "generated_at": row["generated_at"],
                "generated_by": row["generated_by"],
            }
            for row in rows
        ]

    def set_class_mastery_paths(self, class_id: str, mastery_path_ids: list[str]) -> None:
        """Replace the mastery path binding of a class."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                "UPDATE Class SET mastery_path_ids = ? WHERE class_id = ?",
                (json.dumps(mastery_path_ids, ensure_ascii=False), class_id),
            )
            connection.commit()

    def enroll_student(self, class_id: str, student_uid: str, enrollment_id: str) -> None:
        """Enroll a student. Duplicate enrollments are ignored (upsert)."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO Enrollment (enrollment_id, class_id, student_uid, status, joined_at)
                VALUES (?, ?, ?, 'active', ?)
                ON CONFLICT(class_id, student_uid) DO UPDATE SET status = 'active'
                """,
                (enrollment_id, class_id, student_uid, _now()),
            )
            connection.commit()

    def remove_enrollment(self, class_id: str, student_uid: str) -> None:
        """Remove a student from a class (hard delete of the enrollment row)."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM Enrollment WHERE class_id = ? AND student_uid = ?",
                (class_id, student_uid),
            )
            connection.commit()

    def create_parent_link(
        self,
        *,
        link_id: str,
        student_uid: str,
        parent_uid: str | None,
        im_routes: list[dict[str, Any]],
        report_policy: dict[str, Any],
        status: str = "active",
    ) -> ParentLink:
        """Insert a parent link row and return the stored record."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO ParentLink
                    (link_id, student_uid, parent_uid, im_routes, report_policy, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    link_id,
                    student_uid,
                    parent_uid,
                    json.dumps(im_routes, ensure_ascii=False),
                    json.dumps(report_policy, ensure_ascii=False),
                    status,
                    _now(),
                ),
            )
            connection.commit()
        return self.get_parent_link(link_id)

    def get_parent_link(self, link_id: str) -> ParentLink | None:
        """Return a parent link by id, or None."""
        self._initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM ParentLink WHERE link_id = ?", (link_id,)
            ).fetchone()
        if row is None:
            return None
        return ParentLink(
            link_id=row["link_id"],
            student_uid=row["student_uid"],
            parent_uid=row["parent_uid"] or None,
            im_routes=_parse_json(row["im_routes"], []),
            report_policy=_parse_json(row["report_policy"], {}),
            status=row["status"],
            created_at=row["created_at"],
        )

    def get_parent_links_for_parent(self, parent_uid: str) -> list[ParentLink]:
        """Return active links where ``parent_uid`` is the bound parent account."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM ParentLink WHERE parent_uid = ? AND status = 'active'",
                (parent_uid,),
            ).fetchall()
        return [
            ParentLink(
                link_id=row["link_id"],
                student_uid=row["student_uid"],
                parent_uid=row["parent_uid"] or None,
                im_routes=_parse_json(row["im_routes"], []),
                report_policy=_parse_json(row["report_policy"], {}),
                status=row["status"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def update_parent_link_policy(self, link_id: str, report_policy: dict[str, Any]) -> None:
        """Replace the push policy of a parent link."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                "UPDATE ParentLink SET report_policy = ? WHERE link_id = ?",
                (json.dumps(report_policy, ensure_ascii=False), link_id),
            )
            connection.commit()

    def classes_containing_student(self, student_uid: str) -> list[str]:
        """Return class ids the student is enrolled in (active)."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT class_id FROM Enrollment WHERE student_uid = ? AND status = 'active'",
                (student_uid,),
            ).fetchall()
        return [str(row["class_id"]) for row in rows]

    def get_classes_for_student(self, student_uid: str) -> list[ClassRecord]:
        """Return the active classes a student is enrolled in (student view)."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT c.* FROM Enrollment e
                JOIN Class c ON c.class_id = e.class_id
                WHERE e.student_uid = ? AND e.status = 'active' AND c.status = 'active'
                """,
                (student_uid,),
            ).fetchall()
        return [
            ClassRecord(
                class_id=row["class_id"],
                name=row["name"],
                subject_id=row["subject_id"],
                teacher_uid=row["teacher_uid"],
                term=row["term"],
                kb_id=row["kb_id"],
                extra_kb_ids=_parse_json(row["extra_kb_ids"] if "extra_kb_ids" in row.keys() else "[]", []),
                mastery_path_ids=_parse_json(row["mastery_path_ids"], []),
                status=row["status"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def delete_parent_link(self, link_id: str) -> None:
        """Delete a parent link (hard delete)."""
        self._initialize()
        with self._connect() as connection:
            connection.execute("DELETE FROM ParentLink WHERE link_id = ?", (link_id,))
            connection.commit()

    def add_report_record(
        self,
        *,
        report_id: str,
        report_type: str,
        scope_type: str,
        scope_id: str,
        subject_id: str | None,
        artifact_path: str,
        generated_by: str,
    ) -> None:
        """Append a generated-report record (Table 1/2/3 归档审计用)."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO ReportRecord
                    (report_id, report_type, scope_type, scope_id, subject_id,
                     artifact_path, generated_at, generated_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_id,
                    report_type,
                    scope_type,
                    scope_id,
                    subject_id,
                    artifact_path,
                    _now(),
                    generated_by,
                ),
            )
            connection.commit()

    def get_iae_audit_stats(self, teacher_uid: str, since_ts: int) -> dict[str, int]:
        """Count a teacher's IAEConfirmAudit actions since *since_ts*, by action."""
        self._initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT action, COUNT(*) AS n FROM IAEConfirmAudit "
                "WHERE teacher_uid = ? AND confirmed_at >= ? GROUP BY action",
                (teacher_uid, since_ts),
            ).fetchall()
        return {str(row["action"]): int(row["n"]) for row in rows}

    def add_iae_confirm_audit(
        self,
        *,
        audit_id: str,
        conf_id: str,
        teacher_uid: str,
        action: str,
        original_subj: str | None,
        final_subj: str | None,
    ) -> None:
        """Append an IAE confirmation audit row (不可删除)."""
        self._initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO IAEConfirmAudit
                    (audit_id, conf_id, teacher_uid, action, original_subj, final_subj, confirmed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    conf_id,
                    teacher_uid,
                    action,
                    original_subj,
                    final_subj,
                    _now(),
                ),
            )
            connection.commit()


__all__ = [
    "ClassRecord",
    "EduDB",
    "EnrollmentRecord",
    "ParentLink",
    "ParentProfile",
    "StudentProfile",
    "TeacherProfile",
]
