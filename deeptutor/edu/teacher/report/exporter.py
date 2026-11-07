"""TEACHER-06 — ReportExporter（三张报表导出）。

表1 班级错题汇总（教师备课）：objective/chapter 来自 MasteryMap，
wrong_students/wrong_rate 来自 QB 统计，error_patterns 来自
ErrorPatternAnalyzer，iae_weighted 来自 IAE subject_scores。

表2 学生错题明细（个辅）：student_name（可脱敏）、objective、题目预览
（前 50 字）、attempt_count/last_attempt、mastery_state（含 false_mastered）、
subject_weight。

表3 教学建议：TeachingAdvice 序列化为 Markdown。

导出格式 CSV / XLSX（openpyxl）/ Markdown；归档至
``data/system/edu/reports/wrong_questions/``；生成记录写 ReportRecord 表；
生成为异步后台任务（线程），前端轮询 ``get_status(task_id)``。
"""

from __future__ import annotations

import csv
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.error_analyzer import ErrorPattern
from deeptutor.edu.teacher.analytics.mastery_analyzer import MasteryMap
from deeptutor.edu.teacher.report.advice_generator import TeachingAdvice
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService

# 任务状态文件目录（相对 edu storage root）
_STATUS_DIRNAME = "report_tasks"


@dataclass(frozen=True, slots=True)
class ReportRequest:
    """One report-generation request (tables 1+2+3, one format)."""

    task_id: str
    teacher_uid: str
    class_id: str
    fmt: str  # "csv" | "xlsx" | "md"
    period_days: int | None = None  # 时间窗（天），None=不限
    chapter: str | None = None  # 章节过滤
    anonymize: bool = True  # 表2 学生姓名脱敏


class ReportExporter:
    """Async report generator with task status polling."""

    def __init__(
        self,
        edu_db: EduDB,
        storage: EduStorage | None = None,
        svc: WorkspaceDataService | None = None,
    ) -> None:
        self.edu_db = edu_db
        self.storage = storage or EduStorage()
        self.svc = svc  # 若未注入，生成时通过依赖提供

    # ── 任务状态 ───────────────────────────────────────────────────────────

    def _status_dir(self) -> Path:
        return self.storage.root / _STATUS_DIRNAME

    def _status_file(self, task_id: str) -> Path:
        return self._status_dir() / f"{task_id}.json"

    def _set_status(self, task_id: str, status: str, **extra: Any) -> None:
        payload: dict[str, Any] = {"task_id": task_id, "status": status, "updated_at": int(time.time()), **extra}
        self.storage.save_json(self._status_file(task_id), payload)

    def get_status(self, task_id: str) -> dict[str, Any]:
        """Poll a task's status: pending|running|done|failed (+ artifacts)."""
        value = self.storage.load_json(self._status_file(task_id), {})
        if not isinstance(value, dict):
            return {"task_id": task_id, "status": "unknown"}
        return value

    # ── 异步生成入口 ───────────────────────────────────────────────────────

    def start_generate(
        self,
        teacher_uid: str,
        class_id: str,
        fmt: str = "csv",
        *,
        period_days: int | None = None,
        chapter: str | None = None,
        anonymize: bool = True,
        mastery_map: MasteryMap | None = None,
        error_patterns: list[ErrorPattern] | None = None,
        advices: list[TeachingAdvice] | None = None,
    ) -> str:
        """Kick off background report generation; returns task_id immediately.

        Pre-computed analytics (mastery_map/patterns/advices) may be injected
        to reuse the request's own computation; otherwise the background task
        computes them itself (requires ``svc`` set on this exporter).
        """
        if fmt not in {"csv", "xlsx", "md"}:
            raise ValueError(f"Unsupported export format: {fmt!r}")
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)

        request = ReportRequest(
            task_id=f"task_{uuid4().hex[:12]}",
            teacher_uid=teacher_uid,
            class_id=class_id,
            fmt=fmt,
            period_days=period_days,
            chapter=chapter,
            anonymize=anonymize,
        )
        self._set_status(request.task_id, "pending")
        thread = threading.Thread(
            target=self._run,
            args=(request,),
            kwargs={
                "mastery_map": mastery_map,
                "error_patterns": error_patterns,
                "advices": advices,
            },
            daemon=True,
        )
        thread.start()
        return request.task_id

    # ── 生成实现（后台线程）────────────────────────────────────────────────

    def _run(
        self,
        request: ReportRequest,
        mastery_map: MasteryMap | None = None,
        error_patterns: list[ErrorPattern] | None = None,
        advices: list[TeachingAdvice] | None = None,
    ) -> None:
        self._set_status(request.task_id, "running")
        try:
            artifacts = self.generate_artifacts(
                request,
                mastery_map=mastery_map,
                error_patterns=error_patterns,
                advices=advices,
            )
            self._set_status(request.task_id, "done", artifacts=artifacts)
        except Exception as exc:
            self._set_status(request.task_id, "failed", error=str(exc))

    def generate_artifacts(
        self,
        request: ReportRequest,
        *,
        mastery_map: MasteryMap | None = None,
        error_patterns: list[ErrorPattern] | None = None,
        advices: list[TeachingAdvice] | None = None,
    ) -> list[str]:
        """Build the three tables synchronously; returns artifact paths."""
        if self.svc is None:
            raise ValueError("WorkspaceDataService is required to generate reports")
        if mastery_map is None:
            from deeptutor.edu.teacher.analytics.mastery_analyzer import ClassMasteryAnalyzer

            mastery_map = ClassMasteryAnalyzer().compute_mastery_map(
                request.teacher_uid, request.class_id, self.svc
            )
        error_patterns = error_patterns or []
        advices = advices or []

        table1 = self._build_table1(
            request, mastery_map, error_patterns
        )
        table2 = self._build_table2(request, mastery_map)
        table3 = self._build_table3(request, advices)

        output_dir = self.storage.wrong_questions_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time())
        artifacts: list[str] = []
        for index, (name, headers, rows) in enumerate(
            (("class_wrong_summary", table1[0], table1[1]),
             ("student_wrong_detail", table2[0], table2[1]),
             ("teaching_advice", table3[0], table3[1])),
            start=1,
        ):
            filename = f"{request.task_id}_{name}.{request.fmt}"
            path = output_dir / filename
            if request.fmt == "csv":
                self._write_csv(path, headers, rows)
            elif request.fmt == "xlsx":
                self._write_xlsx(path, headers, rows)
            else:
                self._write_markdown(path, headers, rows)
            artifacts.append(str(path))
            self.edu_db.add_report_record(
                report_id=f"r_{request.task_id}_{index}_{stamp}",
                report_type=name,
                scope_type="class",
                scope_id=request.class_id,
                subject_id=self._class_subject(request.class_id),
                artifact_path=str(path),
                generated_by=request.teacher_uid,
            )
        return artifacts

    # ── 表1：班级错题汇总 ──────────────────────────────────────────────────

    def _build_table1(
        self,
        request: ReportRequest,
        mastery_map: MasteryMap,
        error_patterns: list[ErrorPattern],
    ) -> tuple[list[str], list[list[Any]]]:
        headers = ["objective_name", "chapter", "wrong_students", "wrong_rate", "error_patterns", "iae_weighted"]
        students = self.svc.get_class_students(request.teacher_uid, request.class_id)
        rows: list[list[Any]] = []
        for objective in mastery_map.objectives:
            if request.chapter and objective.chapter != request.chapter:
                continue
            wrong_students, wrong_rate = self._objective_wrong_stats(request, objective, students)
            patterns = "; ".join(
                f"{item.type}:{item.description}" for item in error_patterns if item.objective_id == objective.id
            )
            rows.append(
                [
                    objective.name,
                    objective.chapter,
                    wrong_students,
                    round(wrong_rate, 3),
                    patterns,
                    self._iae_weighted(request, students, objective),
                ]
            )
        return headers, rows

    def _objective_wrong_stats(
        self, request: ReportRequest, objective: object, students: list[str]
    ) -> tuple[int, float]:
        name = getattr(objective, "name", "")
        wrong_students = 0
        for uid in students:
            items = self.svc.get_wrong_questions(
                request.teacher_uid, request.class_id, uid,
                since_ts=self._since_ts(request),
            )
            if any(name in item.question or name in item.explanation for item in items):
                wrong_students += 1
        total = len(students)
        return wrong_students, (wrong_students / total if total else 0.0)

    def _iae_weighted(self, request: ReportRequest, students: list[str], objective: Any) -> Any:
        """F5：表1 iae_weighted = 该 objective 对应学科在班级 IAE 归因中的真实权重。

        取班级学科（objective 所在章节所属班级 subject）在各学生 IAE 归因
        中的平均权重；无归因时降级为瓶颈度并无法区分（保持数值可用），
        不再以瓶颈度冒充 IAE 权重。
        """
        subject = self._class_subject(request.class_id)
        if not subject or self.svc is None:
            return round(getattr(objective, "bottleneck_score", 0.0), 3)
        weights: list[float] = []
        for uid in students:
            try:
                scores = self.svc.get_student_subject_scores(
                    request.teacher_uid, request.class_id, uid
                )
            except PermissionError:
                continue
            if scores and subject in scores:
                weights.append(scores[subject])
        if not weights:
            return round(getattr(objective, "bottleneck_score", 0.0), 3)
        return round(sum(weights) / len(weights), 3)

    # ── 表2：学生错题明细 ──────────────────────────────────────────────────

    def _build_table2(
        self, request: ReportRequest, mastery_map: MasteryMap
    ) -> tuple[list[str], list[list[Any]]]:
        headers = ["student_name", "objective_name", "question_preview", "attempt_count", "last_attempt", "mastery_state", "subject_weight"]
        students = self.svc.get_class_students(request.teacher_uid, request.class_id)
        state_by_objective = {item.id: item for item in mastery_map.objectives}
        # F5：subject_weight 用真实 IAE 权重（按学生取该班 IAE 学科权重），
        # 无归因时降级为均摊 1/N 并可用（不再误标为"真实权重"）。
        subject_weight_fallback = round(1.0 / max(len(state_by_objective), 1), 3)
        rows: list[list[Any]] = []
        for index, uid in enumerate(students, start=1):
            display = f"学生{index}" if request.anonymize else uid
            items = self.svc.get_wrong_questions(
                request.teacher_uid, request.class_id, uid, since_ts=self._since_ts(request)
            )
            iae_weight = self._student_subject_weight(request, uid, subject_weight_fallback)
            for item in items:
                objective_name = self._objective_for_question(item, state_by_objective)
                # F5：章节过滤补实现 —— 按题目关联到的 objective 的 chapter 匹配，
                # 关联不上（无匹配 objective）时放行，避免误删跨章节条目。
                if request.chapter and not self._question_matches_chapter(
                    item, objective_name, state_by_objective, request.chapter
                ):
                    continue
                rows.append(
                    [
                        display,
                        objective_name,
                        item.question[:50],
                        self._attempt_count(request, uid),
                        self._last_attempt_ts(items),
                        self._mastery_state(uid, item, mastery_map),
                        iae_weight,
                    ]
                )
        return headers, rows

    def _student_subject_weight(
        self, request: ReportRequest, uid: str, fallback: float
    ) -> float:
        """F5：该生该班 IAE 学科权重（主学科），无归因时降级为 fallback。"""
        if self.svc is None:
            return fallback
        try:
            scores = self.svc.get_student_subject_scores(
                request.teacher_uid, request.class_id, uid
            )
        except PermissionError:
            return fallback
        if not scores:
            return fallback
        subject = self._class_subject(request.class_id)
        if subject and subject in scores:
            return round(scores[subject], 3)
        # 无班级学科或未命中 → 取该生权重最高的学科
        return round(max(scores.values()), 3)

    @staticmethod
    def _question_matches_chapter(
        item: Any,
        objective_name: str,
        state_by_objective: dict[str, Any],
        chapter: str,
    ) -> bool:
        """F5：题目是否属于指定章节（经题目→objective→chapter 链路）。

        无关联 objective（objective_name 为空）时放行，避免误删。
        """
        if not objective_name:
            return True
        # objective_name 是题目匹配到的 objective 名；按 name 反查其 chapter。
        for state in state_by_objective.values():
            if getattr(state, "name", "") == objective_name:
                return getattr(state, "chapter", "") == chapter
        return True

    # ── 表3：教学建议（Markdown 直接序列化）────────────────────────────────

    def _build_table3(
        self, request: ReportRequest, advices: list[TeachingAdvice]
    ) -> tuple[list[str], list[list[Any]]]:
        headers = ["advice_type", "title", "items"]
        rows: list[list[Any]] = [
            [advice.type, advice.title, "\n".join(f"- {item}" for item in advice.items)]
            for advice in advices
        ]
        return headers, rows

    # ── 文件写入 ───────────────────────────────────────────────────────────

    @staticmethod
    def _write_csv(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            writer.writerows(rows)

    @staticmethod
    def _write_xlsx(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "report"
        sheet.append(headers)
        for row in rows:
            sheet.append(row)
        workbook.save(path)

    @staticmethod
    def _write_markdown(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
        lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
        for row in rows:
            cells = [str(cell).replace("|", "\\|").replace("\n", "<br>") for cell in row]
            lines.append("| " + " | ".join(cells) + " |")
        path.write_text("\n".join(lines), encoding="utf-8")

    # ── 内部辅助 ───────────────────────────────────────────────────────────

    def _since_ts(self, request: ReportRequest) -> float | None:
        if request.period_days is None:
            return None
        return time.time() - request.period_days * 86400

    def _class_subject(self, class_id: str) -> str | None:
        record = self.edu_db.get_class(class_id)
        return record.subject_id if record is not None else None

    @staticmethod
    def _objective_for_question(item: object, state_by_objective: dict[str, Any]) -> str:
        question = getattr(item, "question", "")
        for objective in state_by_objective.values():
            name = getattr(objective, "name", "")
            if name and name in question:
                return name
        return ""

    def _attempt_count(self, request: ReportRequest, uid: str) -> int:
        progress_list = self.svc.get_mastery_progress(request.teacher_uid, request.class_id, uid)
        return sum(item.quiz_attempts for item in progress_list)

    @staticmethod
    def _last_attempt_ts(items: list[Any]) -> float:
        return max((getattr(item, "created_at", 0.0) for item in items), default=0.0)

    def _mastery_state(
        self, uid: str, wrong_item: object, mastery_map: MasteryMap
    ) -> str:
        # false_mastered 统计映射回学生需重新按 objective 判定；简化返回
        # "new"/"learning"/"mastered" 由班级统计近似：错题所属 objective 有
        # false_mastered 计数则标 false_mastered。
        objective_name = getattr(wrong_item, "question", "")
        for objective in mastery_map.objectives:
            if objective.name and objective.name in objective_name:
                if objective.false_mastered > 0:
                    return "false_mastered"
                if objective.mastered > 0:
                    return "mastered"
                if objective.learning > 0:
                    return "learning"
        return "new"


__all__ = ["ReportExporter", "ReportRequest"]
