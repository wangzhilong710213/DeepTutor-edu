"""TEACHER-04 验收测试：ErrorPatternAnalyzer。

验收标准：
- Prompt 中不含任何可识别学生身份的信息
- LLM 解析失败降级为空 list（不抛异常）
- 1 小时缓存，同参数不重复调用
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.error_analyzer import (
    CLUSTER_PROMPT,
    ErrorPatternAnalyzer,
)
from deeptutor.edu.teacher.analytics.mastery_analyzer import ObjectiveStats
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
    for index, uid in enumerate(("u_a", "u_b"), start=1):
        edu_db.enroll_student("c_math1", uid, f"e_{index}")
    svc = WorkspaceDataService(
        edu_db=edu_db, resolver=WorkspaceResolver(base_data_dir=tmp_path), storage=storage
    )
    l2_dir = tmp_path / "users"
    for uid in ("u_a", "u_b"):
        (l2_dir / uid / "memory" / "L2").mkdir(parents=True)
        (l2_dir / uid / "memory" / "L2" / "quiz.md").write_text(
            f"{uid} 的函数错题：不理解定义域", encoding="utf-8"
        )
    return {"svc": svc, "tmp": tmp_path}


def _objective() -> list[ObjectiveStats]:
    return [
        ObjectiveStats(
            id="kp_1",
            name="二次函数",
            chapter="函数与方程",
            mastered=0,
            learning=2,
            new=0,
            false_mastered=0,
            due_review_count=1,
            total=2,
            mastery_rate=0.0,
            bottleneck_score=0.9,
        )
    ]


def _run(analyzer: ErrorPatternAnalyzer, env: dict) -> list:
    return asyncio.run(analyzer.analyze("t_math1", "c_math1", _objective(), env["svc"]))


def test_patterns_parsed_and_anonymized(env: dict) -> None:
    captured: list[str] = []

    async def fake_complete(prompt: str, **kwargs: object) -> str:
        captured.append(prompt)
        return '[{"type":"概念不清","description":"定义域理解偏差","count":2}]'

    analyzer = ErrorPatternAnalyzer(llm_complete=fake_complete)
    patterns = _run(analyzer, env)
    assert len(patterns) == 1
    assert patterns[0].type == "概念不清"
    assert patterns[0].objective_id == "kp_1"

    # 验收：Prompt 中不含任何可识别学生身份的信息（uid 不出现）
    prompt = captured[0]
    for uid in ("u_a", "u_b"):
        assert uid not in prompt
    assert "学生1" in prompt and "学生2" in prompt


def test_prompt_template_shape() -> None:
    assert "{objective_name}" in CLUSTER_PROMPT
    assert "{errors_json}" in CLUSTER_PROMPT


def test_llm_invalid_json_degrades_to_empty(env: dict) -> None:
    async def fake_complete(prompt: str, **kwargs: object) -> str:
        return "这不是 JSON"

    analyzer = ErrorPatternAnalyzer(llm_complete=fake_complete)
    assert _run(analyzer, env) == []


def test_llm_exception_degrades_to_empty(env: dict) -> None:
    async def boom(prompt: str, **kwargs: object) -> str:
        raise RuntimeError("llm down")

    analyzer = ErrorPatternAnalyzer(llm_complete=boom)
    assert _run(analyzer, env) == []


def test_one_hour_cache(env: dict) -> None:
    calls: list[str] = []

    async def fake_complete(prompt: str, **kwargs: object) -> str:
        calls.append(prompt)
        return '[{"type":"概念不清","description":"定义域偏差","count":1}]'

    analyzer = ErrorPatternAnalyzer(llm_complete=fake_complete)
    first = _run(analyzer, env)
    second = _run(analyzer, env)
    assert first == second
    assert len(calls) == 1  # 同参数 1 小时内不重复调用


def test_empty_objectives_returns_empty(env: dict) -> None:
    analyzer = ErrorPatternAnalyzer()
    result = asyncio.run(analyzer.analyze("t_math1", "c_math1", [], env["svc"]))
    assert result == []


def test_large_class_l2_sampling_cap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """F3：>30 人班级时 L2 参与人数被截断到上限（避免 prompt 超时）。"""
    import deeptutor.edu.teacher.analytics.error_analyzer as ea_mod

    # 造 40 名有 L2 摘要的学生（超过 _MAX_SAMPLES_PER_CLUSTER=30）
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t_math1", "数学老师", ["math"])
    edu_db.create_class(
        class_id="c_big", name="大班", subject_id="math", teacher_uid="t_math1",
        term="2026fall", kb_id="kb", mastery_path_ids=["mp_1"],
    )
    for index in range(40):
        edu_db.enroll_student("c_big", f"u_{index}", f"e_{index}")
        svc_dir = tmp_path / "users" / f"u_{index}" / "memory" / "L2"
        svc_dir.mkdir(parents=True)
        (svc_dir / "quiz.md").write_text(f"u_{index} 错题", encoding="utf-8")
    svc = WorkspaceDataService(
        edu_db=edu_db, resolver=WorkspaceResolver(base_data_dir=tmp_path), storage=storage
    )

    captured: list[str] = []

    async def fake_complete(prompt: str, **kwargs: object) -> str:
        captured.append(prompt)
        return "[]"

    analyzer = ErrorPatternAnalyzer(llm_complete=fake_complete)
    objectives = _objective()
    asyncio.run(analyzer.analyze("t_math1", "c_big", objectives, svc))
    # 直接驱动批量采集，验证采样上限生效
    students = svc.get_class_students("t_math1", "c_big")
    records, degraded = analyzer._collect_l2_records("t_math1", "c_big", students, svc)
    assert len(records) == ea_mod._MAX_SAMPLES_PER_CLUSTER  # 40 → 截断到 30
    assert degraded is True
    # prompt 里也不应出现被截断掉的 uid（仅 学生1..30 标签）
    for prompt in captured:
        assert "u_35" not in prompt


def test_llm_factory_public_symbol_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2 契约冒烟：edu LLM 消费点跟随 v1.6.4 公共 factory 面。

    两处 edu 文件（error_analyzer._complete / advice_generator._complete）以
    函数级惰性 ``from deeptutor.services.llm import get_llm_client`` 消费 LLM
    ——v1.6.4 声明扩展必须迁移到公共 factory/protocol 面，本测试钉死该符号
    在公共导出面（``__init__.__all__``）存续且 ``LLMClient.complete`` 签名
    不变，防止上游把实现私有化后 edu 静默断裂。
    """
    import deeptutor.services.llm as llm_pkg

    # 符号必须仍在公共导出面（不在则上游已私有化，edu 需同步适配）
    assert "get_llm_client" in llm_pkg.__all__
    assert callable(llm_pkg.get_llm_client)

    from deeptutor.services.llm import LLMClient

    # complete 签名（prompt, system_prompt, history, **kwargs）保持 ——
    # edu 两处调用仅传位置 prompt（见 error_analyzer._complete 调用点）
    import inspect

    sig = inspect.signature(LLMClient.complete)
    params = list(sig.parameters)
    assert params[:3] == ["self", "prompt", "system_prompt"]

    # 惰性 import 路径真实可解析（防止私有化后 import 抛错）
    analyzer = ErrorPatternAnalyzer()
    from deeptutor.services.llm import get_llm_client as _resolve

    assert analyzer._complete() is not None  # noqa: SLF001 触发真实 factory 解析
    assert _resolve is llm_pkg.get_llm_client
