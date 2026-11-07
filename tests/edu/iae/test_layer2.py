"""IAE-03 验收测试：Layer 2 条件融合引擎。

验收标准：
- KB 与语义一致时置信度小幅提升（< 30% 增幅）
- KB 与语义冲突时 ``__conflict__`` 为 True
- 输出学科分数之和 == 1.0（不含 ``__`` 前缀元字段）
- KB 缺失时所有有效信号平等投票
"""

from __future__ import annotations

import pytest

from deeptutor.edu.iae.layer2_fusion import conditional_fuse, normalize

SIG_WEIGHTS = {
    "kb": 0.4,
    "mastery": 0.25,
    "semantic": 0.2,
    "memory_l2": 0.1,
    "trace_graph": 0.05,
}


def _subject_sum(fused: dict[str, float]) -> float:
    return sum(value for key, value in fused.items() if not key.startswith("__"))


def test_kb_semantic_consistent_small_boost() -> None:
    """KB 与语义一致：KB 学科得分小幅提升且增幅 < 30%。

    精确计算（KB 模式，kb 满分 1.0 时提升被 min(1.0,·) 截断，故用 0.8）：
    * kb_top=physics 提升为 0.8*(1 + 0.2*0.3) = 0.848（+6% < 30%）
    * mastery 加成：physics += 0.25*0.8，math += 0.25*0.2
    * 归一化：physics=1.048/1.098，math=0.05/1.098
    """
    signals = {
        "kb": {"physics": 0.8},
        "semantic": {"physics": 0.9, "math": 0.1},
        "mastery": {"physics": 0.8, "math": 0.2},
    }
    fused = conditional_fuse(signals, SIG_WEIGHTS)
    assert "__conflict__" not in fused
    assert fused["physics"] == pytest.approx(1.048 / 1.098, abs=1e-6)
    assert fused["math"] == pytest.approx(0.05 / 1.098, abs=1e-6)
    assert _subject_sum(fused) == pytest.approx(1.0, abs=1e-6)


def test_kb_score_one_boost_clamped_no_conflict() -> None:
    """kb=1.0 时一致性提升被 min(1.0, ·) 截断（任务书公式语义），不产生冲突。"""
    signals = {
        "kb": {"physics": 1.0},
        "semantic": {"physics": 0.9, "math": 0.1},
    }
    fused = conditional_fuse(signals, SIG_WEIGHTS)
    assert "__conflict__" not in fused
    assert fused["physics"] == pytest.approx(1.0, abs=1e-6)
    assert "math" not in fused


def test_kb_semantic_conflict_flagged_and_reweighted() -> None:
    """KB 与语义冲突：__conflict__=True，KB 学科被压低、语义学科按 0.4 系数抬升。

    精确计算：physics = 1.0*(1-0.2*0.4) = 0.92；chemistry = +0.2*0.4 = 0.08；
    总分为 1.0，故归一化后不变。
    """
    signals = {
        "kb": {"physics": 1.0},
        "semantic": {"chemistry": 0.95, "physics": 0.05},
    }
    fused = conditional_fuse(signals, SIG_WEIGHTS)
    assert fused.get("__conflict__") is True
    assert fused["physics"] == pytest.approx(0.92, abs=1e-6)
    assert fused["chemistry"] == pytest.approx(0.08, abs=1e-6)
    assert _subject_sum(fused) == pytest.approx(1.0, abs=1e-6)


def test_kb_conflict_with_semantic_top_missing_from_base() -> None:
    """语义首选学科不在 KB 分布中时也能被抬升（新增键）。"""
    signals = {
        "kb": {"physics": 1.0},
        "semantic": {"math": 0.8, "physics": 0.2},
    }
    fused = conditional_fuse(signals, SIG_WEIGHTS)
    assert fused.get("__conflict__") is True
    assert "math" in fused and fused["math"] > 0


def test_kb_absent_equal_voting() -> None:
    """KB 缺失：所有有效信号按权重平等投票。"""
    signals = {
        "semantic": {"physics": 0.7, "math": 0.3},
        "mastery": {"physics": 0.6, "math": 0.4},
        "trace_graph": {"physics": 0.2, "math": 0.8},
    }
    fused = conditional_fuse(signals, SIG_WEIGHTS)
    # 手工计算：semantic 0.2 + mastery 0.25 + trace 0.05
    expected_physics = 0.7 * 0.2 + 0.6 * 0.25 + 0.2 * 0.05
    expected_math = 0.3 * 0.2 + 0.4 * 0.25 + 0.8 * 0.05
    total = expected_physics + expected_math
    assert fused["physics"] == pytest.approx(expected_physics / total, abs=1e-6)
    assert fused["math"] == pytest.approx(expected_math / total, abs=1e-6)
    assert "__conflict__" not in fused


def test_kb_absent_no_signals_returns_empty() -> None:
    assert conditional_fuse({}, SIG_WEIGHTS) == {}
    assert conditional_fuse({"semantic": {}}, SIG_WEIGHTS) == {}


def test_aux_signals_add_weighted_scores_under_kb_mode() -> None:
    """KB 模式下 mastery/memory_l2/trace_graph 按权重加成到学科分数。"""
    signals = {
        "kb": {"physics": 1.0},
        "mastery": {"physics": 1.0},
        "trace_graph": {"math": 1.0},
    }
    fused = conditional_fuse(signals, SIG_WEIGHTS)
    assert "math" in fused  # trace_graph 把 math 带进来
    assert fused["physics"] > fused["math"]
    assert _subject_sum(fused) == pytest.approx(1.0, abs=1e-6)


def test_normalize_meta_keys_pass_through() -> None:
    assert normalize({"a": 1.0, "__x__": True}) == {"a": 1.0, "__x__": True}


def test_normalize_zero_total_returns_empty() -> None:
    assert normalize({"a": 0.0, "b": 0.0}) == {}
    assert normalize({}) == {}
