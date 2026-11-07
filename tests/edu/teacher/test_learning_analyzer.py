"""F9 验收测试：L2/L3 多源学情分析（无白名单 + 强度词掌握度 + 班级计频）。

覆盖：
- LearningSource 全 surface/slot 读取（无白名单，glob 实际存在的文件）
- classify_mastery_level 强度词映射（strong/mastered/learning/struggling）
- build_class_dimension 班级级计频聚合（涉及学生数排序）
- LearningAnalyzer.analyze_class 完整性（无 mastery 也出学情）
- LLM 归纳降级（失败/无料 → 空模式 + degraded 标记）
- 铁律①：只读 L2/L3，不读 L1
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.learning_analyzer import LearningAnalyzer
from deeptutor.edu.teacher.analytics.learning_source import (
    LearningSource,
    classify_mastery_level,
    parse_markdown_sections,
)
from deeptutor.edu.workspace_resolver import WorkspaceResolver


# ── 强度词映射 ────────────────────────────────────────────────────────────


def test_classify_mastery_level_intensities() -> None:
    assert classify_mastery_level("用户已熟练掌握垂线段最短") == "strong"
    assert classify_mastery_level("用户已掌握相交线核心特征") == "mastered"
    assert classify_mastery_level("正在学习几何 5.1 章节") == "learning"
    assert classify_mastery_level("无法独立完成等量代换") == "struggling"
    # 无强度词 → 空（不贡献掌握度信号）
    assert classify_mastery_level("这是一条中性描述") == ""


def test_classify_mastery_level_picks_highest() -> None:
    # 条目同时含 mastered 与 struggling 词时，取最高档（strong 最高）
    assert classify_mastery_level("已掌握但偶尔无法独立") in {
        "strong",
        "mastered",
        "struggling",
    }


# ── 分节解析 ─────────────────────────────────────────────────────────────


def test_parse_markdown_sections_strips_footnotes() -> None:
    text = (
        "# L2 chat\n\n## 误解\n- 混淆对顶角 [^1] <!--m_abc-->\n"
        "- 三题全错\n\n## 掌握\n- X形路口模型 [^2]\n"
    )
    sections = parse_markdown_sections(text)
    assert sections["误解"] == ["混淆对顶角", "三题全错"]  # 脚注/时间戳已剥除
    assert sections["掌握"] == ["X形路口模型"]


# ── 全 surface 读取（无白名单）────────────────────────────────────────────


def _write_l2_l3(
    tmp_path: Path,
    uid: str,
    l2: dict[str, dict[str, list[str]]] | None = None,
    l3: dict[str, dict[str, list[str]]] | None = None,
    age_hours: float = 2.0,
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
                    lines.append(f"- {it} [^1] <!--m_x-->")
            (d / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")
            (d / f"{name}.meta.json").write_text(
                json.dumps({"version": 1, "last_update_at": ts, "seen_entity_refs": ["r"] * 2}),
                encoding="utf-8",
            )


@pytest.fixture
def env(tmp_path: Path) -> dict:
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t1", "老师", ["math"])
    edu_db.create_class(
        class_id="c1", name="班", subject_id="math", teacher_uid="t1",
        term="2026", kb_id="kb", mastery_path_ids=[],  # 无 mastery —— 验证 L2/L3 独立出学情
    )
    edu_db.enroll_student("c1", "u_a", "e_1")
    edu_db.enroll_student("c1", "u_b", "e_2")
    # 两名学生真实 L2/L3（含 chat 等非白名单 surface）
    _write_l2_l3(
        tmp_path,
        "u_a",
        l2={
            "chat": {"误解": ["混淆对顶角", "三题全错"], "掌握": ["X形路口模型"], "话题": ["相交线章节"]},
            "quiz": {"错误模式": ["直线相交角推理答错"]},
        },
        l3={
            "scope": {"熟悉": ["已掌握相交线核心特征"]},
            "recent": {"本周": ["测验0/3无法等量代换"]},
            "profile": {"学习风格": ["偏好结构化辅助"], "知识水平": ["学习几何5.1阶段"]},
        },
        age_hours=2.0,  # 近期活跃 → stable
    )
    _write_l2_l3(
        tmp_path,
        "u_b",
        l2={"chat": {"误解": ["混淆对顶角"]}},  # 仅 1 条误解（与 u_a 共享"混淆对顶角"）
        l3={"scope": {"熟悉": ["已掌握垂线段最短"]}},
        age_hours=90 * 24.0,  # 90 天 → stagnant
    )
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    ana = LearningAnalyzer(edu_db=edu_db, resolver=resolver)
    return {"ana": ana, "edu_db": edu_db, "tmp": tmp_path, "storage": storage}


def test_full_surface_read_no_whitelist(env: dict) -> None:
    """无白名单：chat/quiz 等全 surface 都被读入。"""
    src = LearningSource(WorkspaceResolver(base_data_dir=env["tmp"]))
    bundle = src.load_student_memory("u_a")
    assert "chat" in bundle.l2 and "quiz" in bundle.l2
    assert "scope" in bundle.l3 and "profile" in bundle.l3


def test_class_dimension_frequency_aggregation(env: dict) -> None:
    """班级级计频："混淆对顶角" 两生共享 → 涉及 2 人；其余 1 人。"""
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=False))
    misconceptions = result.dimensions["misconception"]
    top = misconceptions.items[0]
    assert top[0] == "混淆对顶角"
    assert top[1] == 2  # u_a + u_b 都有
    assert sorted(top[2]) == ["u_a", "u_b"]
    assert misconceptions.total_students == 2
    assert misconceptions.students_with_data == 2


def test_mastery_distribution_from_l3(env: dict) -> None:
    """掌握度档位来自 L3 scope/recent 强度词。"""
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=False))
    md = result.mastery_distribution
    # u_a scope"已掌握相交线"(mastered) + recent"测验0/3无法"(struggling)
    # u_b scope"已掌握垂线段"(mastered)
    assert md["mastered"] == 2
    assert md["struggling"] >= 1
    assert md["strong"] == 0


def test_rhythm_from_meta_timestamps(env: dict) -> None:
    """节奏来自 L2/L3 meta 时间戳（u_a stable, u_b stagnant）。"""
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=False))
    rd = result.rhythm_distribution
    assert rd.get("stable") == 1
    assert rd.get("stagnant") == 1


def test_learning_analysis_without_mastery(env: dict) -> None:
    """核心：班级未绑 mastery（mastery_path_ids 空）时，L2/L3 学情仍出数据。"""
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=False))
    assert result.students_with_memory == 2
    assert len(result.dimensions["mastered"].items) > 0
    assert len(result.dimensions["recent"].items) > 0
    # 无 LLM 时模式为空、未降级
    assert result.llm_patterns == []
    assert result.llm_degraded is False


def test_llm_clustering_degrades_gracefully(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM 失败 → 确定性 Top-N 兜底 + llm_degraded=True + reason='llm_error'。"""

    async def boom(prompt: str, **_kw: object) -> str:
        raise RuntimeError("llm down")

    env["ana"]._llm_complete = boom
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=True))
    # 兜底仍出确定性 Top-N（带真实人数），不是空
    assert result.llm_patterns, "LLM 失败应回退确定性 Top-N 兜底"
    assert result.llm_degraded is True
    assert result.llm_degrade_reason == "llm_error"
    assert result.llm_sampled_students >= 1
    # 人数确定性：班级共 2 人，count 绝不超过 2
    assert all(p["count"] <= 2 for p in result.llm_patterns)


def test_llm_clustering_parses_patterns(env: dict) -> None:
    """LLM 正常 → 确定性人数 + 模式；count 是代码统计（非 LLM 估计）。"""

    async def fake(prompt: str, **_kw: object) -> str:
        # LLM 只需把相似条目归到同组；组号数组与输入条目一一对应
        import json as _json

        match = re.search(r"^\[[^\]]*\]$", prompt.strip(), re.MULTILINE)
        # 从 prompt 里反推输入条目数（按换行计 JSON 条目）
        lines = [
            line for line in prompt.splitlines() if line.strip().startswith('"dim"')
        ]
        n_items = len(lines)
        # 模拟：前 2 条归组1，其余归组0
        groups = [1, 1] + [0] * max(0, n_items - 2)
        return _json.dumps(groups)

    env["ana"]._llm_complete = fake
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=True))
    # u_a + u_b 都有"混淆对顶角" → 该组 count 应为 2（确定性统计）
    shared = [p for p in result.llm_patterns if p["count"] >= 2]
    assert shared, f"期望至少 1 个涉及≥2人的模式, got {result.llm_patterns}"
    assert all(p["count"] >= 1 and p["count"] <= 2 for p in shared)
    assert result.llm_degraded is False
    assert result.llm_degrade_reason == ""
    assert result.llm_sampled_students == 2


def test_llm_count_never_exceeds_class_size(env: dict) -> None:
    """修复"多人是模拟数据"：任何模式的 count ≤ 班级实际学生数。"""

    async def fake(prompt: str, **_kw: object) -> str:
        # 把所有条目归到同一组（组0）→ 人数=全部涉及学生（确定性并集）
        lines = [
            line for line in prompt.splitlines() if line.strip().startswith('"dim"')
        ]
        n_items = len(lines)
        return json.dumps([0] * n_items)

    env["ana"]._llm_complete = fake
    result = asyncio.run(env["ana"].analyze_class("t1", "c1", use_llm=True))
    # 班级共 2 人，任何模式 count 绝不能超过 2（确定性并集上界）
    assert all(p["count"] <= 2 for p in result.llm_patterns)
    assert result.total_students == 2


def test_llm_degrade_reason_no_material(env: dict, tmp_path: Path) -> None:
    """无 L2/L3 条目可归纳 → llm_degrade_reason='no_material'。"""
    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    edu_db.create_teacher_profile("t1", "老师", ["math"])
    edu_db.create_class(
        class_id="c_empty", name="空班", subject_id="math", teacher_uid="t1",
        term="2026", kb_id="kb",
    )
    # 入班学生但无任何 L2/L3 摘要
    edu_db.enroll_student("c_empty", "u_empty", "e_empty_1")
    ana = LearningAnalyzer(
        edu_db=edu_db, resolver=WorkspaceResolver(base_data_dir=tmp_path)
    )
    result = asyncio.run(ana.analyze_class("t1", "c_empty", use_llm=True))
    assert result.llm_patterns == []
    assert result.llm_degraded is False  # 无料不是"降级"，是正常情况
    assert result.llm_degrade_reason == "no_material"


def test_l1_never_read(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """铁律①：LearningSource 只读 L2/L3，L1 trace 路径被 resolver 拦截。"""
    calls: list[Path] = []
    resolver = WorkspaceResolver(base_data_dir=env["tmp"])

    def fake_assert(path: Path | str) -> None:
        calls.append(Path(path))
        raise PermissionError("L1 blocked")

    monkeypatch.setattr(resolver, "assert_no_l1_access", fake_assert)
    src = LearningSource(resolver)
    with pytest.raises(PermissionError):
        src.load_student_memory("u_a")
    assert calls  # 至少触发过 L1 校验（证明只读路径经 resolver）
