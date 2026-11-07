"""PARENT-03 — ReportMerger（多学科合并）。

* 单学科：走标准模板（任务书 ≤12 行模板）；
* 多学科：合并为一条推送，仅发一次。
"""

from __future__ import annotations

from dataclasses import dataclass

# 标准单学科周报模板（任务书 8.2，≤12 行严格限制）
REPORT_TEMPLATE = """📚【{subject_name}学习周报】
─────────────────
✅ 本周完成：{completed} 个知识点
🔄 复习巩固：{reviewed} 个
📍 当前进度：{chapter_name}
{rhythm_icon} 学习节奏：{rhythm_signal}
🎯 本周练习：{attempts} 次，正确率 {accuracy}%
─────────────────
⭐ 本周突破：{latest_mastered}
💡 需要关注：{bottleneck}（建议多复习）
─────────────────
下周加油！有问题可联系 {teacher_name} 老师 🙏"""

_RHYTHM_ICONS = {"稳定": "📈", "波动": "📊", "减少": "📉", "停滞": "⏸️"}


@dataclass(frozen=True, slots=True)
class ParentReport:
    """One subject's weekly report for one student (脱敏数据，无题目原文/L1)."""

    student_uid: str
    class_id: str
    subject_id: str
    subject_name: str
    teacher_name: str
    completed: int
    reviewed: int
    chapter_name: str
    rhythm_signal: str  # "稳定"|"波动"|"减少"|"停滞"
    attempts: int
    accuracy: float  # 0..1
    latest_mastered: str
    bottleneck: str

    def render(self) -> str:
        return render_single_report(self)


def render_single_report(report: ParentReport) -> str:
    """Render the standard single-subject template (≤12 lines)."""
    return REPORT_TEMPLATE.format(
        subject_name=report.subject_name or report.subject_id,
        completed=report.completed,
        reviewed=report.reviewed,
        chapter_name=report.chapter_name or "—",
        rhythm_icon=_RHYTHM_ICONS.get(report.rhythm_signal, "📈"),
        rhythm_signal=report.rhythm_signal,
        attempts=report.attempts,
        accuracy=f"{report.accuracy * 100:.0f}",
        latest_mastered=report.latest_mastered or "持续进步中",
        bottleneck=report.bottleneck or "暂无",
        teacher_name=report.teacher_name or "任课",
    )


class ReportMerger:
    """Merge per-subject reports into one message (single push per cadence)."""

    def merge(self, student_uid: str, reports: list[ParentReport]) -> str:
        """Return the merged message text.

        Args:
            student_uid: the child (kept for interface parity with the task
                contract; the message itself never embeds raw uids).
            reports: per-subject reports of the same student.

        Returns:
            Single-subject standard template for one report; a combined
            multi-subject message for several.
        """
        if not reports:
            return ""
        if len(reports) == 1:
            return render_single_report(reports[0])

        header = "📚【本周学习周报】\n─────────────────"
        sections = [
            f"【{report.subject_name}】✅ 完成{report.completed}点 · "
            f"正确率{report.accuracy:.0%} · "
            f"关注：{report.bottleneck or '暂无'}"
            for report in reports
        ]
        footer = "─────────────────\n有问题请联系对应科目老师 🙏"
        return "\n\n".join([header, *sections, footer])


__all__ = ["ParentReport", "ReportMerger", "REPORT_TEMPLATE", "render_single_report"]
