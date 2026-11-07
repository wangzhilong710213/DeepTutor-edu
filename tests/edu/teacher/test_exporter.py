"""TEACHER-06 验收测试：ReportExporter（三张表 + 异步状态轮询）。"""

from __future__ import annotations

import csv
import time
from datetime import datetime
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.mastery_analyzer import MasteryMap, ObjectiveStats
from deeptutor.edu.teacher.report.advice_generator import TeachingAdvice
from deeptutor.edu.teacher.report.exporter import ReportExporter
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
from deeptutor.edu.workspace_resolver import WorkspaceResolver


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
        mastery_path_ids=["mp_math_1"],
    )
    svc = WorkspaceDataService(
        edu_db=edu_db, resolver=WorkspaceResolver(base_data_dir=tmp_path), storage=storage
    )
    exporter = ReportExporter(edu_db=edu_db, storage=storage, svc=svc)
    return {"exporter": exporter, "edu_db": edu_db, "storage": storage, "tmp": tmp_path}


def _mastery_map() -> MasteryMap:
    return MasteryMap(
        class_id="c_math1",
        objectives=[
            ObjectiveStats(
                id="kp_1", name="二次函数", chapter="函数与方程",
                mastered=1, learning=1, new=0, false_mastered=0,
                due_review_count=1, total=2, mastery_rate=0.5, bottleneck_score=0.5,
            )
        ],
        generated_at=datetime.now(),
    )


def _advices() -> list[TeachingAdvice]:
    return [
        TeachingAdvice(type="review", title="间隔复习清单", items=["二次函数：1 人待复习"])
    ]


def _request(**overrides: object) -> object:
    from deeptutor.edu.teacher.report.exporter import ReportRequest

    base = dict(
        task_id="task_test",
        teacher_uid="t_math1",
        class_id="c_math1",
        fmt="csv",
    )
    base.update(overrides)
    return ReportRequest(**base)


def test_csv_artifacts_and_report_records(env: dict) -> None:
    artifacts = env["exporter"].generate_artifacts(
        _request(),
        mastery_map=_mastery_map(),
        advices=_advices(),
    )
    assert len(artifacts) == 3
    for path in artifacts:
        assert Path(path).exists()
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
        assert rows  # header + 至少一行

    # ReportRecord 已写入 edu.db（3 张表各 1 条）
    import sqlite3

    with sqlite3.connect(env["edu_db"].db_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM ReportRecord").fetchone()[0]
    assert count == 3


def test_xlsx_export(env: dict) -> None:
    artifacts = env["exporter"].generate_artifacts(
        _request(fmt="xlsx"), mastery_map=_mastery_map(), advices=_advices()
    )
    from openpyxl import load_workbook

    for index, path in enumerate(artifacts):
        workbook = load_workbook(path)
        sheet = workbook.active
        if index == 0 or index == 2:
            # 表1（含 objective 行）/ 表3（含建议行）至少 2 行
            assert sheet.max_row >= 2
        else:
            # 表2 无学生数据时仅 header
            assert sheet.max_row >= 1


def test_markdown_export(env: dict) -> None:
    artifacts = env["exporter"].generate_artifacts(
        _request(fmt="md"), mastery_map=_mastery_map(), advices=_advices()
    )
    for path in artifacts:
        text = Path(path).read_text(encoding="utf-8")
        assert text.startswith("|")


def test_async_generate_with_status_polling(env: dict) -> None:
    task_id = env["exporter"].start_generate(
        "t_math1", "c_math1", "csv",
        mastery_map=_mastery_map(),
        advices=_advices(),
    )
    deadline = time.time() + 5
    status = env["exporter"].get_status(task_id)
    while status["status"] in ("pending", "running") and time.time() < deadline:
        time.sleep(0.05)
        status = env["exporter"].get_status(task_id)
    assert status["status"] == "done", status
    assert len(status["artifacts"]) == 3


def test_async_generate_failure_recorded(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(request: object, **kwargs: object) -> list[str]:
        raise RuntimeError("generation failed")

    monkeypatch.setattr(env["exporter"], "generate_artifacts", boom)
    task_id = env["exporter"].start_generate("t_math1", "c_math1", "csv")
    deadline = time.time() + 5
    status = env["exporter"].get_status(task_id)
    while status["status"] in ("pending", "running") and time.time() < deadline:
        time.sleep(0.05)
        status = env["exporter"].get_status(task_id)
    assert status["status"] == "failed"
    assert "generation failed" in status["error"]


def test_cross_teacher_export_forbidden(env: dict) -> None:
    env["edu_db"].create_teacher_profile("t_phy2", "物理老师", ["physics"])
    with pytest.raises(PermissionError):
        env["exporter"].start_generate("t_phy2", "c_math1", "csv")


def test_unsupported_format_raises(env: dict) -> None:
    with pytest.raises(ValueError):
        env["exporter"].start_generate("t_math1", "c_math1", "pdf")


def test_chapter_filter(env: dict) -> None:
    artifacts = env["exporter"].generate_artifacts(
        _request(chapter="其他章节"), mastery_map=_mastery_map(), advices=_advices()
    )
    # 表1 按章节过滤后无行（header 仍在）
    path = Path(artifacts[0])
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 1  # 仅 header
