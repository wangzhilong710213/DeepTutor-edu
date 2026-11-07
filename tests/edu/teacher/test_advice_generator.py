"""TEACHER-05 验收测试：TeachingAdviceGenerator。

验收标准：
- 间隔复习清单完全基于确定性数据，不调用 LLM
- 四类建议可单独请求
- 分层学生数上限：≤30 人 Top3，>30 人 Top5
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.mastery_analyzer import MasteryMap, ObjectiveStats
from deeptutor.edu.teacher.report.advice_generator import TeachingAdviceGenerator
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
from deeptutor.edu.workspace_resolver import WorkspaceResolver


def _mastery_map(class_id: str = "c_math1") -> MasteryMap:
    from datetime import datetime

    return MasteryMap(
        class_id=class_id,
        objectives=[
            ObjectiveStats(
                id="kp_1", name="二次函数", chapter="函数与方程",
                mastered=1, learning=2, new=0, false_mastered=0,
                due_review_count=2, total=3, mastery_rate=1 / 3,
                bottleneck_score=0.6667,
            ),
            ObjectiveStats(
                id="kp_2", name="指数函数", chapter="函数与方程",
                mastered=3, learning=0, new=0, false_mastered=0,
                due_review_count=0, total=3, mastery_rate=1.0,
                bottleneck_score=0.0,
            ),
        ],
        generated_at=datetime.now(),
    )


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
    return {"svc": svc, "edu_db": edu_db, "tmp": tmp_path}


def _write_progress(tmp_path: Path, uid: str, levels: dict[str, float], due: bool = False) -> None:
    path = tmp_path / "users" / uid / "user" / "workspace" / "learning" / "mp_math_1.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "book_id": "mp_math_1",
                "current_stage": "practice",
                "current_module_id": "mod_1",
                "modules": [{"id": "mod_1", "name": "函数与方程", "knowledge_points": []}],
                "mastery_levels": levels,
                "quiz_attempts": [{"is_correct": True}],
                "error_records": [],
                "review_queue": [{"knowledge_point_id": "kp_1", "due_at": 0}] if due else [],
                "updated_at": 1.0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_review_advice_fully_deterministic(env: dict) -> None:
    """间隔复习清单：完全不调用 LLM（LLM 桩会抛错，确定性路径必须成功）。"""

    async def boom(prompt: str, **kwargs: object) -> str:
        raise AssertionError("review advice must not call LLM")

    generator = TeachingAdviceGenerator(llm_complete=boom)
    advice = asyncio.run(
        generator.generate("t_math1", "c_math1", "review", mastery_map=_mastery_map())
    )
    assert advice.type == "review"
    assert any("二次函数" in item for item in advice.items)


def test_review_empty_when_no_due(env: dict) -> None:
    generator = TeachingAdviceGenerator()
    no_due = MasteryMap(
        class_id="c_math1",
        objectives=[
            ObjectiveStats(
                id="kp_2", name="指数函数", chapter="函数与方程",
                mastered=3, learning=0, new=0, false_mastered=0,
                due_review_count=0, total=3, mastery_rate=1.0, bottleneck_score=0.0,
            )
        ],
        generated_at=_mastery_map().generated_at,
    )
    advice = asyncio.run(
        generator.generate("t_math1", "c_math1", "review", mastery_map=no_due)
    )
    assert advice.items == ["本周无到期复习任务"]


def test_unknown_type_raises(env: dict) -> None:
    with pytest.raises(ValueError):
        asyncio.run(
            TeachingAdviceGenerator().generate(
                "t_math1", "c_math1", "nonsense", mastery_map=_mastery_map()
            )
        )


def test_next_class_uses_llm_and_degrades(env: dict) -> None:
    async def fake_complete(prompt: str, **kwargs: object) -> str:
        return '{"title":"下节课：二次函数","points":["讲定义域","讲图像"]}'

    generator = TeachingAdviceGenerator(llm_complete=fake_complete)
    advice = asyncio.run(
        generator.generate("t_math1", "c_math1", "next_class", mastery_map=_mastery_map())
    )
    assert advice.title == "下节课：二次函数"
    assert advice.items == ["讲定义域", "讲图像"]

    async def bad_llm(prompt: str, **kwargs: object) -> str:
        return "not json"

    degraded = asyncio.run(
        TeachingAdviceGenerator(llm_complete=bad_llm).generate(
            "t_math1", "c_math1", "next_class", mastery_map=_mastery_map()
        )
    )
    assert any("二次函数" in item for item in degraded.items)  # 降级为确定性建议


def test_homework_tiers(env: dict) -> None:
    # A 层：≥80%（2/2 掌握）；B 层：50-80%；C 层：<50%
    _write_progress(env["tmp"], "u_a", {"kp_1": 0.9, "kp_2": 0.9})
    _write_progress(env["tmp"], "u_b", {"kp_1": 0.9, "kp_2": 0.3})
    _write_progress(env["tmp"], "u_c", {"kp_1": 0.2, "kp_2": 0.2})
    for index, uid in enumerate(("u_a", "u_b", "u_c"), start=1):
        env["edu_db"].enroll_student("c_math1", uid, f"e_{index}")

    advice = asyncio.run(
        TeachingAdviceGenerator().generate(
            "t_math1", "c_math1", "homework", mastery_map=_mastery_map(), svc=env["svc"]
        )
    )
    assert advice.type == "homework"
    assert "A 层（巩固拓展，≥80%）：1 人" in advice.items
    assert "B 层（基础巩固，50-80%）：1 人" in advice.items
    assert "C 层（查漏补缺，<50%）：1 人" in advice.items


def test_priority_top3_small_class_top5_large_class(env: dict) -> None:
    # 小班（≤30）Top3；随后扩到 31 人 → Top5
    for index in range(30):
        uid = f"u_{index:02d}"
        _write_progress(env["tmp"], uid, {"kp_1": 0.9 - index * 0.01, "kp_2": 0.5})
        env["edu_db"].enroll_student("c_math1", uid, f"e_{index}")

    advice = asyncio.run(
        TeachingAdviceGenerator().generate(
            "t_math1", "c_math1", "priority", mastery_map=_mastery_map(), svc=env["svc"]
        )
    )
    assert len(advice.items) == 3

    uid = "u_big"
    _write_progress(env["tmp"], uid, {"kp_1": 0.0, "kp_2": 0.0})
    env["edu_db"].enroll_student("c_math1", uid, f"e_{uid}")
    advice = asyncio.run(
        TeachingAdviceGenerator().generate(
            "t_math1", "c_math1", "priority", mastery_map=_mastery_map(), svc=env["svc"]
        )
    )
    assert len(advice.items) == 5  # >30 人取 Top5
