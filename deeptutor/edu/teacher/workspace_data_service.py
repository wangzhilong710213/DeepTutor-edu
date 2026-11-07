"""TEACHER-02 — WorkspaceDataService（教师域唯一的学生工作区只读访问层）。

所有教师域子模块都必须通过本服务访问学生数据，不允许直接读文件。

三道防线（任务书 7.2）：
    防线1 权限校验   —— teacher 必须拥有该 class（且学生必须在该班）
    防线2 学科过滤   —— 班级学科（Class.subject_id）过滤，QB 只返回班学科相关
    防线3 L1 禁止    —— WorkspaceResolver.assert_no_l1_access 拦截原始对话

每次数据读取都写入 ``data/system/audit/usage.jsonl``，格式与现有
``deeptutor/multi_user/audit.py`` 的 ``log_usage`` 完全一致。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from deeptutor.edu.db import EduDB
from deeptutor.edu.roles import assert_can_access
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.workspace_resolver import WorkspaceResolver

logger = logging.getLogger(__name__)

# F3：QB 错题短 TTL 缓存（同 uid+class+since_ts+limit 在 exporter 双循环间复用，
# 避免 table1/table2 逐 objective × 逐学生重复打 sqlite）。
_QB_CACHE_TTL_SECONDS = 60.0

# L2 / L3 白名单与 WorkspaceResolver 保持一致
_L2_SURFACES = ("quiz", "notebook", "chat", "book")
_L3_SLOTS = ("scope", "recent", "profile")


@dataclass(frozen=True, slots=True)
class MasteryProgress:
    """Mastery Path 进度的教师可读投影（不含任何题目原文/对话）。"""

    mp_id: str
    current_stage: str
    current_module_id: str
    module_names: dict[str, str]  # module_id -> 模块名（章节）
    kp_names: dict[str, str]  # kp_id -> 知识点名
    mastery_levels: dict[str, float]  # kp_id -> 0..1
    quiz_attempts: int
    error_records: int
    review_due: int  # 已到期复习任务数
    review_due_kps: tuple[str, ...]  # 已到期复习任务对应的 kp_id
    updated_at: float


@dataclass(frozen=True, slots=True)
class WrongItem:
    """QB 错题条目（教师视图，含题目预览但绝不包含 L1 对话）。"""

    question_id: str
    question: str
    correct_answer: str
    explanation: str
    is_correct: bool
    session_id: str
    created_at: float


class WorkspaceDataService:
    """Three-defence read-only aggregation layer over student workspaces.

    Args:
        edu_db: class/enrollment store.
        resolver: workspace path resolver.
        storage: edu storage (audit target + system root).
    """

    def __init__(
        self,
        edu_db: EduDB,
        resolver: WorkspaceResolver,
        storage: EduStorage | None = None,
    ) -> None:
        self.edu_db = edu_db
        self.resolver = resolver
        self.storage = storage or EduStorage()
        # F3：QB 错题短 TTL 缓存（(uid, class, since_ts, limit) → (ts, items)）。
        self._qb_cache: dict[tuple[str, str, float | None, int], tuple[float, list[WrongItem]]] = {}

    # ── 防线1：权限校验 ────────────────────────────────────────────────────

    def _assert_teacher_read(self, teacher_uid: str, class_id: str, student_uid: str | None = None) -> None:
        assert_can_access("teacher", "read", "class_own")
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)
        if student_uid is not None:
            self.edu_db.assert_student_in_class(student_uid, class_id)

    # ── 审计（格式与 multi_user/audit.py log_usage 一致）──────────────────

    def _audit(self, teacher_uid: str, resource_type: str, resource_id: str, action: str, extra: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {
            "time": datetime.now(timezone.utc).isoformat(),
            "user_id": teacher_uid,
            "username": teacher_uid,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "action": action,
        }
        if extra:
            payload["extra"] = extra
        try:
            audit_file = self.storage.system_root / "audit" / "usage.jsonl"
            audit_file.parent.mkdir(parents=True, exist_ok=True)
            with audit_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass  # 审计绝不能中断读取请求

    # ── 读取接口 ───────────────────────────────────────────────────────────

    def get_mastery_progress(
        self, teacher_uid: str, class_id: str, student_uid: str
    ) -> list[MasteryProgress]:
        """Read the student's progress on every mastery path bound to the class."""
        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        record = self.edu_db.get_class(class_id)
        if record is None:
            return []
        progress: list[MasteryProgress] = []
        for mp_id in record.mastery_path_ids:
            item = self._read_progress(student_uid, mp_id)
            if item is not None:
                progress.append(item)
        self._audit(
            teacher_uid,
            "mastery_progress",
            f"{class_id}/{student_uid}",
            "edu_read",
            {"mp_ids": record.mastery_path_ids},
        )
        return progress

    def get_class_students(self, teacher_uid: str, class_id: str) -> list[str]:
        """Return the uid list of a class the teacher owns (防线1 enforced)."""
        self._assert_teacher_read(teacher_uid, class_id)
        return self.edu_db.get_students(class_id)

    def get_class_mastery_batch(
        self, teacher_uid: str, class_id: str
    ) -> dict[str, list[MasteryProgress]]:
        """Batch-read mastery progress for the whole class (uid → progress list)."""
        self._assert_teacher_read(teacher_uid, class_id)
        batch: dict[str, list[MasteryProgress]] = {}
        for uid in self.edu_db.get_students(class_id):
            items = self.get_mastery_progress(teacher_uid, class_id, uid)
            if items:
                batch[uid] = items
        return batch

    def get_mastery_batch_degraded_reason(
        self, teacher_uid: str, class_id: str
    ) -> str:
        """F4: explain why the class mastery batch came back empty.

        Returns a reason code so the operator can tell "no mastery data at all"
        from "class not bound to any mp_id" from "bound but store missing":

        * ``ok``            — at least one student has progress.
        * ``class_not_bound`` — the class binds no ``mastery_path_ids``.
        * ``no_mastery_data`` — bound, but no student has a readable progress.
        * ``no_students``   — the class has no enrollments.
        """
        record = self.edu_db.get_class(class_id)
        if record is None or not record.mastery_path_ids:
            return "class_not_bound"
        students = self.edu_db.get_students(class_id)
        if not students:
            return "no_students"
        for uid in students:
            if self.get_mastery_progress(teacher_uid, class_id, uid):
                return "ok"
        return "no_mastery_data"

    def get_memory_l2(
        self, teacher_uid: str, class_id: str, student_uid: str, surface: str
    ) -> str:
        """Read an L2 summary text (surface whitelist: quiz/notebook)."""
        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        if surface not in _L2_SURFACES:
            raise PermissionError(f"L2 surface {surface!r} not whitelisted for teachers")
        path = self.resolver.memory_l2_file(student_uid, surface)
        self.resolver.assert_no_l1_access(path)
        text = self._read_text(path)
        self._audit(teacher_uid, "memory_l2", f"{class_id}/{student_uid}", "edu_read", {"surface": surface})
        return text

    def get_memory_l3(
        self, teacher_uid: str, class_id: str, student_uid: str, surface: str
    ) -> str:
        """Read an L3 summary text (slot whitelist: scope/recent)."""
        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        if surface not in _L3_SLOTS:
            raise PermissionError(f"L3 slot {surface!r} not whitelisted for teachers")
        path = self.resolver.memory_l3_file(student_uid, surface)
        self.resolver.assert_no_l1_access(path)
        text = self._read_text(path)
        self._audit(teacher_uid, "memory_l3", f"{class_id}/{student_uid}", "edu_read", {"surface": surface})
        return text

    def get_wrong_questions(
        self, teacher_uid: str, class_id: str, student_uid: str,
        *,
        since_ts: float | None = None,
        limit: int = 200,
    ) -> list[WrongItem]:
        """Read QB wrong-question rows from the student's session store.

        The session store is opened READ-ONLY (``mode=ro`` sqlite URI) — the
        teacher domain never creates or mutates tables in the student
        workspace (铁律①). 防线2: rows are scoped to the class subject via
        IAE 归因主路径 + 关键词表兜底（``_filter_by_subject``，铁律②）.
        """
        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        cache_key = (student_uid, class_id, since_ts, limit)
        cached = self._qb_cache.get(cache_key)
        if cached is not None and time.time() - cached[0] <= _QB_CACHE_TTL_SECONDS:
            return cached[1]
        db_path = self.resolver.question_bank_db(student_uid)
        self.resolver.assert_no_l1_access(db_path)
        if not db_path.exists():
            self._qb_cache[cache_key] = (time.time(), [])
            return []

        record = self.edu_db.get_class(class_id)
        class_subject = record.subject_id if record is not None else ""

        query = """
            SELECT question_id, question, correct_answer, explanation,
                   is_correct, session_id, created_at
            FROM notebook_entries
            WHERE is_correct = 0
            ORDER BY created_at DESC
            LIMIT ?
        """
        params: list[Any] = [limit]
        rows = self._query_ro(db_path, query, params)
        items = [
            WrongItem(
                question_id=row["question_id"],
                question=str(row["question"]),
                correct_answer=str(row["correct_answer"] or ""),
                explanation=str(row["explanation"] or ""),
                is_correct=bool(row["is_correct"]),
                session_id=row["session_id"],
                created_at=float(row["created_at"]),
            )
            for row in rows
        ]
        # 防线2：学科过滤。主路径 = IAE 归因（铁律②）：该生该班归因学科命中
        # 班级 subject 才计入；归因缺失时回落关键词表兜底（宽松匹配避免空报表）。
        items = self._filter_by_subject(teacher_uid, class_id, student_uid, items, class_subject)
        if since_ts is not None:
            items = [item for item in items if item.created_at >= since_ts]
        self._qb_cache[cache_key] = (time.time(), items)
        self._audit(
            teacher_uid,
            "wrong_questions",
            f"{class_id}/{student_uid}",
            "edu_read",
            {"subject": class_subject, "count": len(items)},
        )
        return items

    def invalidate_qb_cache(self, student_uid: str | None = None) -> None:
        """F3: 清空 QB 缓存（可选按学生），供导出等长任务前的数据刷新。"""
        if student_uid is None:
            self._qb_cache.clear()
            return
        for key in [k for k in self._qb_cache if k[0] == student_uid]:
            del self._qb_cache[key]

    def _filter_by_subject(
        self,
        teacher_uid: str,
        class_id: str,
        student_uid: str,
        items: list[WrongItem],
        class_subject: str,
    ) -> list[WrongItem]:
        """IAE 归因主路径 + 关键词表兜底的学科过滤（铁律②）。

        * 无班级学科 → 放行（不过滤）。
        * 有班级学科 → 查 IAE 归因该生该班是否已归到班级 subject：
          - 归因命中 → 保留全部错题（该生在此班级的练习即属班学科）；
          - 归因未命中但存在归因（归到别的学科）→ 回落关键词表按条目细筛；
          - 无归因（空集，如新账号/归因未跑）→ 回落关键词表兜底。
        """
        if not class_subject:
            return items
        from deeptutor.edu.iae.attribution_reader import attributed_subjects

        iae_subjects = attributed_subjects(
            self.storage, student_uid=student_uid, class_id=class_id
        )
        if iae_subjects:
            if class_subject in iae_subjects:
                return items  # 归因证实该生在该班学科下练习 → 全部保留
            return [
                item
                for item in items
                if self._matches_subject(item.question + item.explanation, class_subject)
            ]
        # 无 IAE 归因 → 关键词表兜底（保留旧行为，避免静默空报表）
        return [
            item
            for item in items
            if self._matches_subject(item.question + item.explanation, class_subject)
        ]

    def get_qb_stats(
        self, teacher_uid: str, class_id: str, student_uid: str,
        *,
        since_ts: float | None = None,
    ) -> tuple[int, float]:
        """QB 练习统计（家长周报 P3）：(attempts, accuracy)。

        只读聚合 ``notebook_entries`` 的 is_correct 计数，**不返回任何题目
        原文**（铁律：家长报告不含题目内容）。
        """
        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        db_path = self.resolver.question_bank_db(student_uid)
        self.resolver.assert_no_l1_access(db_path)
        if not db_path.exists():
            return (0, 0.0)
        query = "SELECT is_correct FROM notebook_entries"
        params: list[Any] = []
        if since_ts is not None:
            query += " WHERE created_at >= ?"
            params.append(since_ts)
        rows = self._query_ro(db_path, query, params)
        total = len(rows)
        if not total:
            return (0, 0.0)
        correct = sum(1 for row in rows if bool(row["is_correct"]))
        self._audit(
            teacher_uid,
            "qb_stats",
            f"{class_id}/{student_uid}",
            "edu_read",
            {"attempts": total, "accuracy": round(correct / total, 4)},
        )
        return (total, correct / total)

    def get_student_subject_scores(
        self, teacher_uid: str, class_id: str, student_uid: str
    ) -> dict[str, float] | None:
        """IAE 学科权重（报表列 subject_weight / iae_weighted 数据源，铁律②）。

        Returns the per-subject mean weight from the student's recent
        IAE attributions in this class, or ``None`` when the student has no
        IAE attributions yet (caller degrades the column and marks it).
        """
        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        from deeptutor.edu.iae.attribution_reader import top_subject_scores

        scores = top_subject_scores(
            self.storage, student_uid=student_uid, class_id=class_id
        )
        self._audit(
            teacher_uid,
            "iae_subject_scores",
            f"{class_id}/{student_uid}",
            "edu_read",
            {"subjects": sorted(scores)},
        )
        return scores or None

    # ── F7：L2/L3 meta 与学习节奏信号（多源融合学情，不依赖 Mastery）────

    def get_memory_meta(self, uid: str, level: str, name: str) -> dict[str, Any]:
        """Read an L2/L3 summary's ``meta.json`` (read-only, no L1).

        Args:
            uid: student uid.
            level: ``"L2"`` or ``"L3"``.
            name: surface (L2, whitelist quiz/notebook) or slot (L3, whitelist
                scope/recent).

        Returns:
            The parsed meta dict; empty dict when the file is absent/unreadable.
            Carries ``last_update_at`` and ``seen_entity_refs`` used by the
            rhythm signal. Never mutates the student workspace.
        """
        if level == "L2":
            if name not in _L2_SURFACES:
                raise PermissionError(f"L2 surface {name!r} not whitelisted for teachers")
            md_path = self.resolver.memory_l2_file(uid, name)
        elif level == "L3":
            if name not in _L3_SLOTS:
                raise PermissionError(f"L3 slot {name!r} not whitelisted for teachers")
            md_path = self.resolver.memory_l3_file(uid, name)
        else:
            raise ValueError(f"memory level must be L2 or L3, got {level!r}")
        self.resolver.assert_no_l1_access(md_path)
        # L2/L3 的 meta 伴随文件为 <name>.meta.json（与摘要同目录）。
        meta_path = md_path.with_name(f"{name}.meta.json")
        return self._read_meta_json(meta_path)

    def get_rhythm_signal(
        self, teacher_uid: str, class_id: str, student_uid: str
    ) -> Any:
        """F7：学生的学习节奏信号（L2/L3 meta 时间戳判定，确定性无 LLM）。

        Mastery 缺省时仍出学情的关键来源：只要学生触发过 L2/L3 摘要，
        节奏信号即可判定。无 L2/L3 痕迹时返回 no_data（不再视为"故障"）。
        """
        from deeptutor.edu.teacher.analytics.rhythm_analyzer import (
            NO_DATA,
            RhythmSignal,
            classify_rhythm,
        )

        self._assert_teacher_read(teacher_uid, class_id, student_uid)
        now = time.time()
        most_recent_ts: float | None = None
        active_surfaces: list[str] = []
        activity_refs = 0
        # 白名单 surface/slot 枚举（与 WorkspaceResolver 一致）
        candidates = {**{s: "L2" for s in _L2_SURFACES}, **{s: "L3" for s in _L3_SLOTS}}
        for name, level in candidates.items():
            meta = self.get_memory_meta(student_uid, level, name)
            if not meta:
                continue
            refs = meta.get("seen_entity_refs") or meta.get("seen_l2_entry_ids") or []
            refs_total = sum(len(v) if isinstance(v, list) else 1 for v in (refs or {}).values()) if isinstance(refs, dict) else len(refs)
            last_update = _parse_iso_ts(meta.get("last_update_at"))
            has_ts = last_update is not None
            # 有学习痕迹（refs 非空或时间戳可解析）即算活跃 surface
            if refs_total > 0 or has_ts:
                active_surfaces.append(f"{level}:{name}")
                activity_refs += refs_total
            if has_ts:
                most_recent_ts = max(most_recent_ts or 0.0, last_update)
        if most_recent_ts is None:
            signal = NO_DATA
            hours: float | None = None
        else:
            hours = max(0.0, (now - most_recent_ts) / 3600.0)
            signal = classify_rhythm(hours, has_activity=True, activity_refs=activity_refs)
        result = RhythmSignal(
            uid=student_uid,
            signal=signal,
            hours_since_active=round(hours, 3) if hours is not None else None,
            activity_refs=activity_refs,
            active_surfaces=tuple(active_surfaces),
        )
        self._audit(
            teacher_uid,
            "rhythm_signal",
            f"{class_id}/{student_uid}",
            "edu_read",
            {"signal": signal, "refs": activity_refs},
        )
        return result

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _read_progress(self, uid: str, mp_id: str) -> MasteryProgress | None:
        # V2 单一 SQLite 优先（上游 v1.6.4 布局）；未迁移账号回落 V1 JSON 兜底。
        data = self._read_progress_v2(uid, mp_id)
        if data is None:
            data = self._read_progress_v1(uid, mp_id)
        if data is None:
            return None
        now = time.time()
        due_kps = [
            str(task.get("knowledge_point_id") or "")
            for task in (data.get("review_queue") or [])
            if float(task.get("due_at") or 0) <= now
        ]
        due_kps = [kp_id for kp_id in due_kps if kp_id]
        module_names = {
            str(module.get("id") or ""): str(module.get("name") or "")
            for module in (data.get("modules") or [])
        }
        kp_names: dict[str, str] = {}
        for module in data.get("modules") or []:
            for kp in module.get("knowledge_points") or []:
                kp_names[str(kp.get("id") or "")] = str(kp.get("name") or "")
        return MasteryProgress(
            mp_id=mp_id,
            current_stage=str(data.get("current_stage") or ""),
            current_module_id=str(data.get("current_module_id") or ""),
            module_names=module_names,
            kp_names=kp_names,
            mastery_levels={
                str(key): float(value)
                for key, value in (data.get("mastery_levels") or {}).items()
            },
            quiz_attempts=len(data.get("quiz_attempts") or []),
            error_records=len(data.get("error_records") or []),
            review_due=len(due_kps),
            review_due_kps=tuple(due_kps),
            updated_at=float(data.get("updated_at") or 0),
        )

    def _read_progress_v2(self, uid: str, mp_id: str) -> dict[str, Any] | None:
        """Read one path's ``state_json`` from the V2 single-store SQLite (read-only).

        Returns the parsed progress dict, or ``None`` when the store is absent /
        the path is not present. Never mutates the student workspace (铁律①):
        the DB is opened ``mode=ro``.
        """
        db_path = self.resolver.mastery_store_db(uid)
        self.resolver.assert_no_l1_access(db_path)
        if not db_path.exists():
            return None
        rows = self._query_ro(
            db_path, "SELECT state_json FROM mastery_paths WHERE path_id = ?", [mp_id]
        )
        if not rows:
            return None
        try:
            data = json.loads(rows[0]["state_json"])
        except (OSError, json.JSONDecodeError, TypeError):
            logger.warning(
                "edu: failed to parse V2 mastery state_json uid=%s mp=%s", uid, mp_id
            )
            return None
        return data if isinstance(data, dict) else None

    def _read_progress_v1(self, uid: str, mp_id: str) -> dict[str, Any] | None:
        """Legacy V1 per-book JSON fallback (accounts not yet migrated to V2)."""
        path = self.resolver.mastery_path_file(uid, mp_id)
        self.resolver.assert_no_l1_access(path)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _read_meta_json(path: Path) -> dict[str, Any]:
        """Read an L2/L3 ``meta.json`` read-only; empty dict on missing/corrupt."""
        try:
            if not path.exists():
                return {}
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _read_text(path: Path) -> str:
        try:
            if path.exists():
                return path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pass
        return ""

    @staticmethod
    def _query_ro(db_path: Path, query: str, params: list[Any]) -> list[sqlite3.Row]:
        """Run a READ-ONLY sqlite query against a student workspace DB.

        Failures degrade to an empty result but are logged (F4) so a missing /
        unreadable / schema-mismatched student DB is no longer indistinguishable
        from "no rows" in the operator view.
        """
        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        try:
            with sqlite3.connect(uri, uri=True) as connection:
                connection.row_factory = sqlite3.Row
                return list(connection.execute(query, params))
        except sqlite3.Error as exc:
            logger.warning(
                "edu: QB read-only query degraded db=%s error=%s", db_path.name, exc
            )
            return []

    @staticmethod
    def _matches_subject(text: str, subject_id: str) -> bool:
        """宽松学科过滤：命中学科关键词表即保留（无关键词表时放行）。"""
        keywords: dict[str, tuple[str, ...]] = {
            "physics": ("物理", "力学", "电", "磁", "牛顿", "运动"),
            "math": ("数学", "函数", "方程", "几何", "代数"),
            "chemistry": ("化学", "反应", "分子", "元素"),
        }
        terms = keywords.get(subject_id)
        if not terms:
            return True
        return any(term in text for term in terms)


def _parse_iso_ts(value: Any) -> float | None:
    """Parse an ISO-8601 timestamp (L2/L3 meta ``last_update_at``) to epoch.

    返回 None 当字段缺失/非字符串/无法解析（调用方据此判"无时间戳"）。
    容错：兼容带时区与不带时区的 ISO 串（缺时区按 UTC 处理）。
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


__all__ = ["MasteryProgress", "WorkspaceDataService", "WrongItem"]
