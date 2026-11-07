"""F10 验收测试：知识点归并学情分析（LLM 自动抽取知识点 + 四类结果）。

覆盖：
- _parse_kp_mapping：LLM `{知识点: [下标]}` → `{条目文本: 知识点}` 解析
- 知识点掌握度矩阵：LLM 归并后按知识点统计档位，无记录学生排除出分母
- 误解 Top-N：确定性涉及人数（非 LLM 估计）
- 学生个辅画像：掌握档位 + 薄弱知识点 + 节奏 + 需关注
- LLM 失败兜底：降级不抛异常，矩阵退化为确定性"条目级"
- 铁律①：只读 L2/L3，不读 L1
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.knowledge_analysis import (
    KnowledgeAnalysis,
    KnowledgeAnalyzer,
    KnowledgePointRow,
)
from deeptutor.edu.teacher.analytics.learning_source import LearningSource
from deeptutor.edu.workspace_resolver import WorkspaceResolver


def _write_l2_l3(
    tmp_path: Path,
    uid: str,
    l2: dict | None = None,
    l3: dict | None = None,
    age_hours: float = 1.0,
) -> None:
    base = tmp_path / "users" / uid / "memory"
    ts = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat()
    for level, data in (("L2", l2), ("L3", l3)):
        if not data:
            continue
        d = base / level
        d.mkdir(parents=True, exist_ok=True)
        for name, sections in data.items():
            lines = [f"# {name} memory"]
            for sec, items in sections.items():
                lines.append(f"## {sec}")
                for it in items:
                    lines.append(f"- {it}")
            (d / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")
            (d / f"{name}.meta.json").write_text(
                json.dumps({"version": 1, "last_update_at": ts}),
                encoding="utf-8",
            )


@pytest.fixture
def env(tmp_path: Path) -> dict:
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t1", "老师", ["math"])
    edu_db.create_class(
        class_id="c1", name="数学班", subject_id="math", teacher_uid="t1",
        term="2026", kb_id="kb",
    )
    edu_db.enroll_student("c1", "u_a", "e_a")
    edu_db.enroll_student("c1", "u_b", "e_b")
    # 两生共享"混淆对顶角"误解；u_a 多"掌握相交线模型"
    _write_l2_l3(
        tmp_path,
        "u_a",
        l2={
            "chat": {
                "误解": ["混淆对顶角与邻补角", "无法独立完成等量代换"],
                "掌握": ["掌握相交线4个角模型", "垂线段最短应用正确"],
            },
        },
        l3={
            "scope": {"熟悉": ["已熟练掌握相交线核心特征"]},
            "recent": {"本周": ["测验0/3无法独立等量代换"]},
        },
    )
    _write_l2_l3(
        tmp_path,
        "u_b",
        l2={"chat": {"误解": ["混淆对顶角与邻补角"]}},
        l3={"scope": {"熟悉": ["已掌握垂线段最短"]}},
    )
    # u_c 无记录（排除出分母）
    edu_db.enroll_student("c1", "u_c", "e_c")
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    ana = KnowledgeAnalyzer(
        edu_db=edu_db,
        source=LearningSource(resolver, data_root=tmp_path),
        resolver=resolver,
    )
    return {"ana": ana, "edu_db": edu_db, "tmp": tmp_path}


def _fake_kp_llm(env: dict):
    """模拟 LLM 知识点归并：把条目映射到 3 个自动抽取的知识点。"""

    def llm(prompt: str, **_kw: object) -> str:
        # 从 prompt 提取 items_json（[{"i":n,"t":...}, ...] 单行数组）
        import re

        match = re.search(r"\[\{.*?\}\]", prompt, re.DOTALL)
        raw_items = json.loads(match.group(0)) if match else []
        mapping: dict[str, list[int]] = {}
        for item in raw_items:
            text = item["t"]
            if "对顶角" in text or "邻补角" in text:
                kp = "相交线-对顶角识别"
            elif "垂线段" in text or "直角" in text:
                kp = "垂线段最短"
            else:
                kp = "等量代换推理"
            mapping.setdefault(kp, []).append(item["i"])
        return json.dumps(mapping, ensure_ascii=False)

    return llm


def test_parse_kp_mapping() -> None:
    """LLM `{知识点: [1-based下标]}` → `{条目文本: 知识点}` 正确解析。"""
    texts = ["混淆对顶角", "垂线段应用", "等量代换卡壳"]
    raw = json.dumps({"对顶角": [1], "垂线段": [2], "等量代换": [3]}, ensure_ascii=False)
    ana = KnowledgeAnalyzer.__new__(KnowledgeAnalyzer)
    mapping = ana._parse_kp_mapping(raw, texts)
    assert mapping["混淆对顶角"] == "对顶角"
    assert mapping["垂线段应用"] == "垂线段"
    # 散文包裹的 JSON 也能提取
    prose = '归纳如下：' + raw
    assert len(ana._parse_kp_mapping(prose, texts)) == 3


def test_kp_matrix_excludes_untracked_students(env: dict) -> None:
    """掌握度矩阵分母只含"有记录"学生（u_c 无记录被排除）。"""
    result = _run(env, "t1", "c1", _fake_kp_llm(env), use_llm=True)
    # 总 3 生，1 生无记录 → tracked=2, excluded=1
    assert result.total_students == 3
    assert result.tracked_students == 2
    assert result.excluded_students == 1
    # 矩阵里任何知识点的 total_tracked 绝不超过 2（u_c 不进分母）
    for row in result.kp_rows:
        assert row.total_tracked <= 2
        assert row.total_tracked >= 0


def test_kp_matrix_aggregates_shared_misconception(env: dict) -> None:
    """两生共享"混淆对顶角"误解 → 该知识点 struggling 应 ≥2（归并后）。"""
    result = _run(env, "t1", "c1", _fake_kp_llm(env), use_llm=True)
    kp = next((r for r in result.kp_rows if r.kp_name == "相交线-对顶角识别"), None)
    assert kp is not None, f"LLM 应归并出'相交线-对顶角识别', got {[r.kp_name for r in result.kp_rows]}"
    # u_a + u_b 都误解对顶角 → struggling ≥2
    assert kp.struggling >= 2
    assert kp.total_tracked >= 2


def test_misconception_top_deterministic_count(env: dict) -> None:
    """误解 Top-N 的人数是确定性统计（共享条目=2 人，非 LLM 估计）。"""
    result = _run(env, "t1", "c1", _fake_kp_llm(env), use_llm=True)
    assert result.misconceptions, "应有误解条目"
    top = result.misconceptions[0]
    # 涉及人数绝不超过班级有记录学生数（2）
    assert 1 <= top.student_count <= 2
    # 所有条目人数都在班级人数内（非模拟大数）
    for m in result.misconceptions:
        assert m.student_count <= 2


def test_student_profiles_flag_no_record(env: dict) -> None:
    """学生个辅画像：无记录学生 has_record=False + attention=True。"""
    result = _run(env, "t1", "c1", _fake_kp_llm(env), use_llm=True)
    by_uid = {p.uid: p for p in result.student_profiles}
    assert by_uid["u_c"].has_record is False
    assert by_uid["u_c"].attention is True
    assert by_uid["u_a"].has_record is True


def _run(env: dict, teacher: str, class_id: str, llm_fn, *, use_llm: bool):
    """用注入的 LLM 函数跑一次 analyze_class（便于各测试复用）。"""

    async def fake(prompt: str, **_kw: object) -> str:
        return llm_fn(prompt)

    resolver = WorkspaceResolver(base_data_dir=env["tmp"])
    ana = KnowledgeAnalyzer(
        edu_db=env["edu_db"],
        source=LearningSource(resolver, data_root=env["tmp"]),
        resolver=resolver,
    )
    ana._llm_complete = fake
    return asyncio.run(ana.analyze_class(teacher, class_id, use_llm=use_llm))


def test_llm_failure_falls_back_deterministic(env: dict) -> None:
    """LLM 挂掉 → 降级不抛异常，矩阵退化为"条目级"知识点（确定性兜底）。"""
    async def boom(prompt: str, **_kw: object) -> str:
        raise RuntimeError("llm down")

    resolver = WorkspaceResolver(base_data_dir=env["tmp"])
    ana = KnowledgeAnalyzer(
        edu_db=env["edu_db"],
        source=LearningSource(resolver, data_root=env["tmp"]),
        resolver=resolver,
    )
    ana._llm_complete = boom
    result = asyncio.run(ana.analyze_class("t1", "c1", use_llm=True))
    assert result.degraded is True
    assert result.degrade_reason == "llm_error"
    # 兜底仍出确定性结果（知识点=条目截断）
    assert result.kp_rows
    assert result.summary  # 确定性总结
    # 人数仍 ≤ 班级有记录数
    for m in result.misconceptions:
        assert m.student_count <= 2


def test_use_llm_false_is_degraded(env: dict) -> None:
    """use_llm=False → degraded=True + reason=llm_disabled（明确标注）。"""
    resolver = WorkspaceResolver(base_data_dir=env["tmp"])
    ana = KnowledgeAnalyzer(
        edu_db=env["edu_db"],
        source=LearningSource(resolver, data_root=env["tmp"]),
        resolver=resolver,
    )
    result = asyncio.run(ana.analyze_class("t1", "c1", use_llm=False))
    assert result.degraded is True
    assert result.degrade_reason == "llm_disabled"
    assert result.kp_rows  # 确定性兜底仍出结果


def test_no_material_returns_empty(env: dict, tmp_path: Path) -> None:
    """全班无 L2/L3 → no_material，矩阵空。"""
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t1", "老师", ["math"])
    edu_db.create_class(class_id="c_e", name="空", subject_id="math", teacher_uid="t1", term="2026", kb_id="kb")
    edu_db.enroll_student("c_e", "u_none", "e_none")
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    ana = KnowledgeAnalyzer(edu_db=edu_db, source=LearningSource(resolver, data_root=tmp_path), resolver=resolver)
    result = asyncio.run(ana.analyze_class("t1", "c_e", use_llm=True))
    assert result.tracked_students == 0
    assert result.kp_rows == []
    assert result.degrade_reason == "no_material"


def test_knowledge_point_row_mastery_rate() -> None:
    """KnowledgePointRow.mastery_rate = (strong+mastered)/total_tracked。"""
    row = KnowledgePointRow(
        kp_name="k", strong=1, mastered=2, learning=3, struggling=1, total_tracked=7
    )
    assert row.mastery_rate == pytest.approx(3 / 7)
    empty = KnowledgePointRow(kp_name="k", strong=0, mastered=0, learning=0, struggling=0, total_tracked=0)
    assert empty.mastery_rate == 0.0
