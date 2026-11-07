"""F7 验收测试：RhythmAnalyzer（学习节奏信号）+ 多源学情维度。

覆盖：
- classify_rhythm 纯函数（stable/declining/stagnant/no_data 四档）
- WorkspaceDataService.get_rhythm_signal（L2/L3 meta 时间戳判定，不依赖 Mastery）
- ClassMasteryAnalyzer 多源维度（mastery 缺省时 rhythm/l2/iae 仍出数据）
- 铁律①：节奏信号绝不读 L1（L1 路径被拦截）
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from deeptutor.edu.db import EduDB
from deeptutor.edu.storage import EduStorage
from deeptutor.edu.teacher.analytics.mastery_analyzer import ClassMasteryAnalyzer
from deeptutor.edu.teacher.analytics.rhythm_analyzer import (
    DECLINING,
    NO_DATA,
    STAGNANT,
    STABLE,
    classify_rhythm,
)
from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
from deeptutor.edu.workspace_resolver import WorkspaceResolver


# ── classify_rhythm 纯函数 ────────────────────────────────────────────────


def test_classify_rhythm_bands() -> None:
    # ≤7 天 → stable
    assert classify_rhythm(24 * 3, has_activity=True) == STABLE
    assert classify_rhythm(24 * 7, has_activity=True) == STABLE
    # 7-30 天 → declining
    assert classify_rhythm(24 * 10, has_activity=True) == DECLINING
    assert classify_rhythm(24 * 30, has_activity=True) == DECLINING
    # >30 天 → stagnant
    assert classify_rhythm(24 * 31, has_activity=True) == STAGNANT
    # 无痕迹 → no_data
    assert classify_rhythm(None, has_activity=False) == NO_DATA
    assert classify_rhythm(None, has_activity=True) == NO_DATA  # 无时间戳


def test_classify_rhythm_no_activity_flag() -> None:
    # has_activity=False 即使时间戳很近也判 no_data（无 L2/L3 摘要）
    assert classify_rhythm(0.0, has_activity=False) == NO_DATA


# ── get_rhythm_signal（服务层，L2/L3 meta 驱动）──────────────────────────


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
        mastery_path_ids=[],  # 未绑定 mastery —— 验证节奏信号不依赖 mastery
    )
    edu_db.enroll_student("c_math1", "u_a", "e_1")
    edu_db.enroll_student("c_math1", "u_b", "e_2")
    svc = WorkspaceDataService(
        edu_db=edu_db, resolver=WorkspaceResolver(base_data_dir=tmp_path), storage=storage
    )
    return {"svc": svc, "edu_db": edu_db, "storage": storage, "tmp": tmp_path}


def _write_l3_meta(
    tmp_path: Path, uid: str, slot: str, *, age_hours: float, refs: int = 3
) -> None:
    meta_dir = tmp_path / "users" / uid / "memory" / "L3"
    meta_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    (meta_dir / f"{slot}.md").write_text(f"# {slot} summary", encoding="utf-8")
    (meta_dir / f"{slot}.meta.json").write_text(
        json.dumps({"version": 1, "last_update_at": ts.isoformat(), "seen_l2_entry_ids": {"quiz": ["r"] * refs}}),
        encoding="utf-8",
    )


def test_rhythm_signal_stable(env: dict) -> None:
    """近 7 天内有 L3 摘要 → stable（无 mastery 也能出节奏）。"""
    _write_l3_meta(env["tmp"], "u_a", "recent", age_hours=24)
    signal = env["svc"].get_rhythm_signal("t_math1", "c_math1", "u_a")
    assert signal.signal == STABLE
    assert signal.has_learning_trace is True
    assert signal.activity_refs > 0
    assert "L3:recent" in signal.active_surfaces


def test_rhythm_signal_stagnant(env: dict) -> None:
    """>30 天无活跃 → stagnant。"""
    _write_l3_meta(env["tmp"], "u_a", "recent", age_hours=24 * 45)
    signal = env["svc"].get_rhythm_signal("t_math1", "c_math1", "u_a")
    assert signal.signal == STAGNANT


def test_rhythm_signal_no_data(env: dict) -> None:
    """无任何 L2/L3 痕迹 → no_data（不视为故障）。"""
    signal = env["svc"].get_rhythm_signal("t_math1", "c_math1", "u_b")
    assert signal.signal == NO_DATA
    assert signal.has_learning_trace is False
    assert signal.hours_since_active is None


# ── 多源学情维度（mastery 缺省时仍出数据）────────────────────────────────


def test_mastery_map_multisource_when_mastery_absent(env: dict) -> None:
    """F7：班级未绑 mastery（objectives 空）时，节奏/L2/IAE 维度仍出数据。"""
    # u_a 有 L3 recent（stable）+ L2 quiz 摘要 + IAE 归因
    _write_l3_meta(env["tmp"], "u_a", "recent", age_hours=24)
    l2_dir = env["tmp"] / "users" / "u_a" / "memory" / "L2"
    l2_dir.mkdir(parents=True, exist_ok=True)
    (l2_dir / "quiz.md").write_text("u_a 几何错题", encoding="utf-8")
    env["storage"].append_attribution({
        "entry_id": "attr_1", "student_uid": "u_a", "class_id": "c_math1",
        "subject_id": "math", "subject_scores": {"math": 0.8},
        "confidence": 0.8, "decision": "auto_tag", "method": "kb",
        "created_at": 1.0,
    })
    result = ClassMasteryAnalyzer().compute_mastery_map("t_math1", "c_math1", env["svc"])

    # mastery 维度：班级未绑定 → 空 + degraded
    assert result.objectives == []
    assert result.degraded is True
    assert result.reason == "class_not_bound"

    # F7 多源维度：mastery 缺省仍出学情
    assert result.rhythm_distribution.get(STABLE, 0) >= 1  # u_a stable
    assert result.rhythm_distribution.get(NO_DATA, 0) >= 1  # u_b 无痕迹
    assert result.l2_error_summary.get("quiz", 0) == 1  # u_a 有 quiz 摘要
    assert result.iae_subject_weights.get("math") == pytest.approx(0.8)


def test_l1_still_blocked_for_rhythm(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """铁律①：节奏信号读取路径受 L1 拦截保护（读 L1 抛 PermissionError）。"""
    calls: list[Path] = []

    def fake_assert(path: Path | str) -> None:
        calls.append(Path(path))
        raise PermissionError("L1 blocked (test)")

    monkeypatch.setattr(env["svc"].resolver, "assert_no_l1_access", fake_assert)
    with pytest.raises(PermissionError):
        env["svc"].get_rhythm_signal("t_math1", "c_math1", "u_a")
    assert calls  # 至少触发过 L1 校验
