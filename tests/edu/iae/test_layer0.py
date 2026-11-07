"""IAE-01 验收测试：Layer 0 信号质量评估（8 种边界场景）。

验收标准：
- 新学生时 semantic/memory_l2/trace_graph 全为 0
- KB 缺失时 kb=0，semantic 权重在归一化后升为主力
- 所有权重之和 == 1.0（误差 < 1e-6）
- 全零输入返回空 dict
"""

from __future__ import annotations

import pytest

from deeptutor.edu.iae.layer0_quality import SignalAvailability, compute_dynamic_weights


def _avail(**overrides: object) -> SignalAvailability:
    base = dict(
        kb_present=False,
        kb_is_unique=False,
        mastery_active=False,
        l2_freshness_h=1000.0,
        trace_count_24h=0,
        student_is_new=False,
    )
    base.update(overrides)
    return SignalAvailability(**base)


def test_scenario_1_new_student_kills_personal_signals() -> None:
    """新学生（< 7 天）：semantic / memory_l2 / trace_graph 全为 0。"""
    weights = compute_dynamic_weights(
        _avail(
            kb_present=True,
            kb_is_unique=True,
            mastery_active=True,
            l2_freshness_h=0.0,
            trace_count_24h=100,
            student_is_new=True,
        )
    )
    assert weights.get("semantic", 0) == 0
    assert weights.get("memory_l2", 0) == 0
    assert weights.get("trace_graph", 0) == 0
    # KB + mastery 仍然可用并归一化
    assert set(weights) == {"kb", "mastery"}
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-6)


def test_scenario_2_kb_missing_semantic_becomes_main() -> None:
    """KB 缺失：kb=0，semantic 归一化后升为主力。

    精确计算：semantic=0.9；memory_l2=min(1,10/20)*max(0.2,1-24/48)=0.25；
    trace_graph=min(1,10/10)*0.8=0.8 → semantic=0.9/1.95
    """
    weights = compute_dynamic_weights(
        _avail(kb_present=False, l2_freshness_h=24.0, trace_count_24h=10)
    )
    assert "kb" not in weights
    assert weights["semantic"] == pytest.approx(0.9 / 1.95, abs=1e-6)
    assert weights["semantic"] > weights.get("memory_l2", 0)
    assert weights["semantic"] > weights.get("trace_graph", 0)


def test_scenario_3_kb_unique_gets_full_weight() -> None:
    weights = compute_dynamic_weights(_avail(kb_present=True, kb_is_unique=True))
    assert weights["kb"] == pytest.approx(1.0 / (1.0 + 0.3), abs=1e-6)


def test_scenario_4_kb_non_unique_gets_60_percent() -> None:
    weights = compute_dynamic_weights(_avail(kb_present=True, kb_is_unique=False))
    assert weights["kb"] == pytest.approx(0.6 / (0.6 + 0.3), abs=1e-6)


def test_scenario_5_mastery_active_toggles_weight() -> None:
    on = compute_dynamic_weights(
        _avail(kb_present=True, kb_is_unique=True, mastery_active=True)
    )
    off = compute_dynamic_weights(_avail(kb_present=True, kb_is_unique=True))
    assert "mastery" in on and "mastery" not in off


def test_scenario_6_l2_freshness_and_trace_count_boundaries() -> None:
    """l2_freshness_h=0 且 trace_count 充足时 memory_l2 原始权重达上限。"""
    weights = compute_dynamic_weights(
        _avail(kb_present=True, kb_is_unique=True, l2_freshness_h=0.0, trace_count_24h=50)
    )
    # memory_l2 raw = min(1, 50/20) * max(0.2, 1-0/48) = 1.0
    # trace_graph raw = min(1, 50/10) * 0.8 = 0.8
    ratio = weights["memory_l2"] / weights["trace_graph"]
    assert ratio == pytest.approx(1.0 / 0.8, abs=1e-6)
    # 新鲜度 48h 时权重降至 0.2 系数
    stale = compute_dynamic_weights(
        _avail(kb_present=True, kb_is_unique=True, l2_freshness_h=48.0, trace_count_24h=50)
    )
    assert stale["memory_l2"] == pytest.approx(
        (1.0 * 0.2) / (1.0 + 0.3 + 0.2 + 0.8), abs=1e-6
    )


def test_scenario_7_weights_sum_to_one() -> None:
    """归一化后权重之和恒为 1.0（误差 < 1e-6）。"""
    for avail in (
        _avail(kb_present=True, kb_is_unique=True),
        _avail(kb_present=True, kb_is_unique=False),
        _avail(kb_present=False),
        _avail(kb_present=False, mastery_active=True, l2_freshness_h=1.0, trace_count_24h=5),
    ):
        weights = compute_dynamic_weights(avail)
        if weights:
            assert sum(weights.values()) == pytest.approx(1.0, abs=1e-6)


def test_scenario_8_all_zero_returns_empty() -> None:
    """无任何可用信号（新学生且无 KB/无 mastery）→ 空 dict。"""
    weights = compute_dynamic_weights(_avail(student_is_new=True))
    assert weights == {}


def test_every_signal_inactive_when_absent() -> None:
    weights = compute_dynamic_weights(
        _avail(kb_present=False, mastery_active=False, l2_freshness_h=1000, trace_count_24h=0)
    )
    assert "kb" not in weights
    assert "mastery" not in weights
