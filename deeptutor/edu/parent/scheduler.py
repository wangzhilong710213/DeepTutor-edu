"""PARENT-05 — ReportScheduler（定时推送调度）。

复用与偏差说明：``deeptutor/services/cron/`` 的现有 CronService 只支持
chat/partner 两类任务，partner 任务会走**完整 ChatOrchestrator turn**
（LLM 生成回复），而家长周报是"确定性渲染 + 单向推送"，任务书明确要求
不经过 ChatOrchestrator。因此本模块实现一个轻量调度线程（不引入
celery/apscheduler）：

* 推送计划持久化于 ``ParentLink.report_policy``（edu.db），重启不丢失；
* 上次推送状态持久化于 ``data/system/edu/parent_push_journal.json``，
  避免每周/每日重复推送；
* 手动触发（``trigger_now``）绕过调度与 journal，立即执行。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from deeptutor.edu.db import EduDB
from deeptutor.edu.parent.report_dispatcher import DispatchResult, ReportDispatcher
from deeptutor.edu.storage import EduStorage

# 轮询间隔（秒）
_DEFAULT_POLL_SECONDS = 60

# journal 保留天数
_JOURNAL_RETENTION_DAYS = 60


class ReportScheduler:
    """Background dispatcher for parent weekly/daily reports.

    Args:
        edu_db: class/enrollment/link store (push plans live in ParentLink).
        storage: edu storage (journal persistence).
        dispatcher: report dispatcher (defaults to a shared instance).
        poll_interval_seconds: tick interval.
        now_fn: injectable clock (tests) returning epoch seconds.
    """

    def __init__(
        self,
        edu_db: EduDB,
        storage: EduStorage | None = None,
        dispatcher: ReportDispatcher | None = None,
        *,
        poll_interval_seconds: float = _DEFAULT_POLL_SECONDS,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.edu_db = edu_db
        self.storage = storage or EduStorage()
        self.dispatcher = dispatcher or ReportDispatcher(edu_db=edu_db, storage=self.storage)
        self._poll_seconds = poll_interval_seconds
        self._now = now_fn or time.time
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    # ── 生命周期 ───────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the scheduler daemon thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="edu-parent-scheduler")
        self._thread.start()

    def stop(self) -> None:
        """Signal the loop to exit (best-effort, no join on daemon thread)."""
        self._stop_event.set()

    # ── 接口 ───────────────────────────────────────────────────────────────

    def schedule_class(self, class_id: str, policy: Any) -> None:
        """Register a push plan for a class.

        Plans are persisted per ParentLink (``report_policy`` in edu.db), so
        this method validates the class exists; the effective plan is derived
        from its links at tick time (restart-safe by construction).
        """
        if self.edu_db.get_class(class_id) is None:
            raise PermissionError(f"Class not found: {class_id!r}")
        if policy is not None and getattr(policy, "cadence", None) not in {"weekly", "daily"}:
            raise ValueError("policy.cadence must be 'weekly' or 'daily'")

    async def trigger_now(self, class_id: str) -> DispatchResult:
        """Manually dispatch immediately (bypasses schedule + journal).

        Async so callers inside a running event loop (FastAPI routes) can
        await it directly; the scheduler thread wraps it with asyncio.run.
        """
        return await self.dispatcher.dispatch_for_class(class_id, trigger="manual")

    # ── 调度循环 ───────────────────────────────────────────────────────────

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:
                import logging

                logging.getLogger(__name__).exception("parent report scheduler tick failed")
            self._stop_event.wait(self._poll_seconds)

    def _tick(self) -> None:
        """Dispatch every (class, student) whose plan is due this tick."""
        import asyncio

        now = self._now()
        journal = self._load_journal()
        journal_changed = False

        for class_id in self._classes_with_links():
            record = self.edu_db.get_class(class_id)
            if record is None:
                continue
            # 按学生汇总 policy；journal 已标记的本周期不再触发（防重复推送）
            due_students: dict[str, dict[str, Any]] = {}
            for uid in self.edu_db.get_students(class_id):
                for link in self.edu_db.get_parent_links(uid):
                    policy = link.report_policy or {}
                    if not self._is_due(policy, now):
                        continue
                    period = self._period_key(policy)
                    if f"{class_id}:{uid}:{period}" in journal:
                        continue
                    existing = due_students.setdefault(uid, policy)
                    if period < self._period_key(existing):
                        due_students[uid] = policy
            if not due_students:
                continue

            result = asyncio.run(self.trigger_now(class_id))
            # 仅当有实际推送/归档时标记已推送（失败的学生下次 tick 重试）
            if result.sent or result.archived:
                for uid, policy in due_students.items():
                    key = f"{class_id}:{uid}:{self._period_key(policy)}"
                    journal[key] = int(now)
                    journal_changed = True

        if journal_changed:
            self._save_journal(self._prune_journal(journal, now))

    # ── due 判定 ───────────────────────────────────────────────────────────

    def _is_due(self, policy: dict[str, Any], now: float) -> bool:
        cadence = str(policy.get("cadence") or "")
        hour = int(policy.get("hour") or 20)
        now_dt = datetime.fromtimestamp(now)
        if now_dt.hour < hour:
            return False
        if cadence == "daily":
            return True
        if cadence == "weekly":
            day = int(policy.get("day") or 0)
            return now_dt.weekday() == day
        return False

    def _period_key(self, policy: dict[str, Any]) -> str:
        """Unique period id: ISO week for weekly, ISO date for daily."""
        now_dt = datetime.now(timezone.utc)
        if str(policy.get("cadence") or "") == "daily":
            return now_dt.date().isoformat()
        iso = now_dt.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    def _classes_with_links(self) -> set[str]:
        """All class ids (link presence is checked per student inside _tick)."""
        return set(self.edu_db.list_class_ids())

    # ── journal ────────────────────────────────────────────────────────────

    def _journal_path(self) -> Any:
        return self.storage.root / "parent_push_journal.json"

    def _load_journal(self) -> dict[str, int]:
        value = self.storage.load_json(self._journal_path(), {})
        return {str(key): int(ts) for key, ts in value.items()} if isinstance(value, dict) else {}

    def _save_journal(self, journal: dict[str, int]) -> None:
        self.storage.save_json(self._journal_path(), journal)

    def _prune_journal(self, journal: dict[str, int], now: float) -> dict[str, int]:
        cutoff = int(now) - _JOURNAL_RETENTION_DAYS * 86400
        return {key: ts for key, ts in journal.items() if ts >= cutoff}


__all__ = ["ReportScheduler"]
