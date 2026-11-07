"""PARENT-02 — ReportDispatcher（家长周报生成与推送）。

数据来源优先级（任务书 8.2）：
    P1 Mastery Path 进度（确定性主指标）
    P2 Memory L3/recent（脱敏节奏信号）
    P3 Question Bank 统计（不含题目原文）

推送复用 ``deeptutor/partners/`` 的 channel adapter
（``OutboundMessage`` + ``channel.send``），**不经过 ChatOrchestrator
完整 turn（单向推送，不产生会话上下文）**。报告内容不含题目原文、
L1 对话内容；每次推送写审计日志；单条推送失败不阻断其他学生。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any, Awaitable, Callable

from deeptutor.edu.db import EduDB
from deeptutor.edu.parent.report_merger import ParentReport, ReportMerger
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
from deeptutor.edu.workspace_resolver import WorkspaceResolver

# 家长周报推送专用 Partner 的 id（对应 data/partners/parent-report-sender/）
PARENT_PARTNER_ID = "parent-report-sender"

SendFn = Callable[[str, str, str], Awaitable[None]]

# P2 节奏信号关键词（L3/recent 摘要启发式，未命中默认"稳定"）
_RHYTHM_KEYWORDS = (("停滞", "停滞"), ("波动", "波动"), ("减少", "减少"))


@dataclass(slots=True)
class DispatchResult:
    """One dispatch run's outcome (mutable counters, accumulated in place)."""

    class_id: str
    trigger: str  # "scheduled" | "manual"
    sent: int
    failed: list[dict[str, Any]] = field(default_factory=list)
    archived: int = 0


def _rhythm_from_text(text: str) -> str:
    for keyword, signal in _RHYTHM_KEYWORDS:
        if keyword in text:
            return signal
    return "稳定"


def _anonymize(recipient: str) -> str:
    if len(recipient) <= 4:
        return "***"
    return f"{recipient[:2]}***{recipient[-2:]}"


async def _default_send(channel_name: str, chat_id: str, content: str) -> None:
    """Deliver via the parent-report-sender partner's channel adapter.

    One-way push: constructs an OutboundMessage and calls the adapter's
    ``send`` directly — no ChatOrchestrator turn, no session context.
    """
    from deeptutor.partners.bus.events import OutboundMessage
    from deeptutor.services.partners import get_partner_manager

    instance = get_partner_manager().get_partner(PARENT_PARTNER_ID)
    if instance is None or instance.channel_manager is None:
        raise RuntimeError(f"Partner {PARENT_PARTNER_ID!r} is not running")
    channel = instance.channel_manager.get_channel(channel_name)
    if channel is None:
        raise RuntimeError(f"Channel {channel_name!r} is not enabled on {PARENT_PARTNER_ID!r}")
    await channel.send(
        OutboundMessage(channel=channel_name, chat_id=chat_id, content=content)
    )


class ReportDispatcher:
    """Generate and push parent weekly reports per class.

    Args:
        edu_db: class/enrollment/link store.
        resolver: workspace path resolver.
        storage: edu storage (archives + audit root).
        data_service: teacher-domain read-only aggregation layer (P1/P2/P3).
        merger: report merger (defaults to ReportMerger).
        send_fn: ``async (channel, chat_id, content) -> None``; defaults to
            the partners channel adapter described above.
    """

    def __init__(
        self,
        edu_db: EduDB,
        resolver: WorkspaceResolver,
        storage: EduStorage | None = None,
        data_service: WorkspaceDataService | None = None,
        merger: ReportMerger | None = None,
        send_fn: SendFn | None = None,
    ) -> None:
        self.edu_db = edu_db
        self.resolver = resolver
        self.storage = storage or EduStorage()
        self.data_service = data_service or WorkspaceDataService(
            edu_db=edu_db, resolver=resolver, storage=self.storage
        )
        self.merger = merger or ReportMerger()
        self._send_fn = send_fn or _default_send

    # ── 班级别调度入口 ─────────────────────────────────────────────────────

    async def dispatch_for_class(self, class_id: str, trigger: str = "scheduled") -> DispatchResult:
        """Generate and push reports for every linked student in a class."""
        record = self.edu_db.get_class(class_id)
        if record is None:
            return DispatchResult(class_id=class_id, trigger=trigger, sent=0)
        result = DispatchResult(class_id=class_id, trigger=trigger, sent=0)
        for student_uid in self.edu_db.get_students(class_id):
            links = self.edu_db.get_parent_links(student_uid)
            if not links:
                continue
            reports = self.generate_reports(student_uid, class_id)
            if not reports:
                continue
            message = self.merger.merge(student_uid, reports)
            for link in links:
                for route in link.im_routes:
                    try:
                        await self._send_fn(
                            str(route.get("channel") or ""),
                            str(route.get("id") or ""),
                            message,
                        )
                        result.sent += 1
                        self._audit_sent(student_uid, class_id, str(route.get("channel") or ""), str(route.get("id") or ""))
                    except Exception as exc:
                        # 推送失败写错误日志，不阻断其他学生推送
                        self._log_error(
                            student_uid, class_id, str(route.get("channel") or ""), exc
                        )
                        result.failed.append(
                            {
                                "student_uid": student_uid,
                                "channel": route.get("channel"),
                                "error": str(exc),
                            }
                        )
            # 归档（每学生一次，含全部 links 快照）
            self._archive(student_uid, class_id, message, links, trigger)
            result.archived += 1
        return result

    # ── 报告生成（P1/P2/P3）────────────────────────────────────────────────

    def generate_reports(self, student_uid: str, class_id: str) -> list[ParentReport]:
        """Generate per-subject reports for one student (sync, read-only)."""
        record = self.edu_db.get_class(class_id)
        if record is None:
            return []
        teacher_uid = record.teacher_uid
        teacher_name = self._teacher_name(teacher_uid)

        progress_list = self.data_service.get_mastery_progress(
            teacher_uid, class_id, student_uid
        )
        l3_text = ""
        try:
            l3_text = self.data_service.get_memory_l3(
                teacher_uid, class_id, student_uid, "recent"
            )
        except PermissionError:
            l3_text = ""
        rhythm = _rhythm_from_text(l3_text)

        attempts, accuracy = self.data_service.get_qb_stats(
            teacher_uid, class_id, student_uid
        )

        completed = 0
        reviewed = 0
        chapter = ""
        latest_mastered = ""
        bottleneck = ""
        highest: float = -1.0
        lowest_pending: float | None = None
        pending_name = ""

        for progress in progress_list:
            reviewed += progress.review_due
            chapter = progress.module_names.get(progress.current_module_id, chapter)
            for kp_id, level in progress.mastery_levels.items():
                name = progress.kp_names.get(kp_id, kp_id)
                if level >= 0.7:
                    completed += 1
                    if level > highest:
                        highest = level
                        latest_mastered = name
                elif lowest_pending is None or level < lowest_pending:
                    lowest_pending = level
                    pending_name = name
            if progress.review_due_kps:
                bottleneck = progress.kp_names.get(
                    progress.review_due_kps[0], progress.review_due_kps[0]
                )
        if not bottleneck and pending_name:
            bottleneck = pending_name

        return [
            ParentReport(
                student_uid=student_uid,
                class_id=class_id,
                subject_id=record.subject_id,
                subject_name=self.edu_db.get_subject_name(record.subject_id),
                teacher_name=teacher_name,
                completed=completed,
                reviewed=reviewed,
                chapter_name=chapter,
                rhythm_signal=rhythm,
                attempts=attempts,
                accuracy=accuracy,
                latest_mastered=latest_mastered,
                bottleneck=bottleneck,
            )
        ]

    # ── 归档与审计 ─────────────────────────────────────────────────────────

    def _archive(
        self,
        student_uid: str,
        class_id: str,
        message: str,
        links: list[Any],
        trigger: str,
    ) -> None:
        directory = self.storage.parent_reports_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{class_id}_{student_uid}_{int(time.time())}.json"
        payload = {
            "student_uid": student_uid,
            "class_id": class_id,
            "trigger": trigger,
            "message": message,
            "links": [
                {
                    "link_id": link.link_id,
                    "parent_uid": link.parent_uid,
                    "channels": [route.get("channel") for route in link.im_routes],
                }
                for link in links
            ],
            "generated_at": int(time.time()),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        record = self.edu_db.get_class(class_id)
        self.edu_db.add_report_record(
            report_id=f"pr_{int(time.time())}_{student_uid[:8]}",
            report_type="parent_report",
            scope_type="class",
            scope_id=class_id,
            subject_id=record.subject_id if record is not None else None,
            artifact_path=str(path),
            generated_by=record.teacher_uid if record is not None else "",
        )

    def _audit_sent(self, student_uid: str, class_id: str, channel: str, recipient: str) -> None:
        payload = {
            "time": datetime.now(timezone.utc).isoformat(),
            "user_id": "parent-report-sender",
            "username": "parent-report-sender",
            "resource_type": "parent_report",
            "resource_id": f"{class_id}/{student_uid}",
            "action": "parent_report_sent",
            "extra": {"channel": channel, "recipient": _anonymize(recipient)},
        }
        try:
            audit_file = self.storage.system_root / "audit" / "usage.jsonl"
            audit_file.parent.mkdir(parents=True, exist_ok=True)
            with audit_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _log_error(self, student_uid: str, class_id: str, channel: str, exc: Exception) -> None:
        import logging

        logging.getLogger(__name__).warning(
            "parent report push failed class=%s student=%s channel=%s: %s",
            class_id,
            student_uid,
            channel,
            exc,
        )

    def _teacher_name(self, teacher_uid: str) -> str:
        profile = self.edu_db.get_teacher_profile(teacher_uid)
        return profile.display_name if profile is not None else teacher_uid


__all__ = ["DispatchResult", "PARENT_PARTNER_ID", "ReportDispatcher", "SendFn"]
