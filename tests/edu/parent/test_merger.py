"""PARENT-03 验收测试：ReportMerger。"""

from __future__ import annotations

from deeptutor.edu.parent.report_merger import ParentReport, ReportMerger


def _report(subject_id: str, subject_name: str, *, completed: int = 3, accuracy: float = 0.8) -> ParentReport:
    return ParentReport(
        student_uid="u_stu1",
        class_id="c_1",
        subject_id=subject_id,
        subject_name=subject_name,
        teacher_name="张老师",
        completed=completed,
        reviewed=1,
        chapter_name="函数与方程",
        rhythm_signal="稳定",
        attempts=10,
        accuracy=accuracy,
        latest_mastered="二次函数",
        bottleneck="指数函数",
    )


def test_single_report_uses_standard_template() -> None:
    text = ReportMerger().merge("u_stu1", [_report("math", "数学")])
    assert "数学学习周报" in text
    assert "✅ 本周完成：3 个知识点" in text
    assert "正确率 80%" in text
    assert "张老师" in text
    # ≤12 行模板
    assert len(text.splitlines()) <= 12


def test_multi_subject_merged_into_one_message() -> None:
    reports = [
        _report("math", "数学", completed=3),
        _report("physics", "物理", completed=5, accuracy=0.9),
    ]
    text = ReportMerger().merge("u_stu1", reports)
    assert "【本周学习周报】" in text
    assert "【数学】✅ 完成3点" in text
    assert "【物理】✅ 完成5点" in text
    assert "90%" in text
    # 合并消息不含标准单学科模板头部
    assert "学习周报】" not in text.replace("【本周学习周报】", "")


def test_empty_reports_returns_empty() -> None:
    assert ReportMerger().merge("u_stu1", []) == ""


def test_report_never_embeds_raw_uid() -> None:
    text = ReportMerger().merge("u_stu1", [_report("math", "数学")])
    assert "u_stu1" not in text
