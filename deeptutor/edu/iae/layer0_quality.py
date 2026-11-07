"""IAE Layer 0 — 信号质量评估。

评估当前 turn 可用的五路信号质量，并据此计算**动态权重**。权重随后由
Layer 2 条件融合使用。公式严格按任务书 IAE-01 实现：

* 新学生（账号 < 7 天）：semantic / memory_l2 / trace_graph 直接为 0；
* KB 缺失：kb 权重为 0，semantic 在归一化后自然升为主力；
* 权重归一化后之和恒为 1.0（无可用信号时返回空 dict）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SignalAvailability:
    """五路信号在当前 turn 的可用性快照。"""

    kb_present: bool  # session.knowledge_bases 非空
    kb_is_unique: bool  # 所有 KB 只属于一个学科
    mastery_active: bool  # artifact 关联了 mastery_path_id
    l2_freshness_h: float  # L2 摘要距今小时数
    trace_count_24h: int  # 近 24h L1 traces 数量
    student_is_new: bool  # 账号年龄 < 7 天


def _raw_weights(avail: SignalAvailability) -> dict[str, float]:
    """Compute the un-normalized raw weight of each signal (task-doc formula)."""
    return {
        "kb": (
            1.00
            if (avail.kb_present and avail.kb_is_unique)
            else 0.60
            if (avail.kb_present and not avail.kb_is_unique)
            else 0.00
        ),
        "mastery": (1.00 if avail.mastery_active else 0.00),
        "semantic": (
            0.00
            if avail.student_is_new
            else 0.90
            if not avail.kb_present
            else 0.30
        ),
        "memory_l2": (
            0.00
            if avail.student_is_new
            else min(1.0, avail.trace_count_24h / 20) * max(0.2, 1 - avail.l2_freshness_h / 48)
        ),
        "trace_graph": (
            0.00
            if avail.student_is_new
            else min(1.0, avail.trace_count_24h / 10) * 0.8
        ),
    }


def compute_dynamic_weights(avail: SignalAvailability) -> dict[str, float]:
    """Return normalized dynamic signal weights.

    Signals with raw weight 0 are dropped; the rest are normalized so the
    weights sum to 1.0 (within float error). An empty dict means "no signal
    is usable for this turn".
    """
    raw = _raw_weights(avail)
    active = {key: value for key, value in raw.items() if value > 0}
    total = sum(active.values())
    if total <= 0:
        return {}
    return {key: value / total for key, value in active.items()}


__all__ = ["SignalAvailability", "compute_dynamic_weights"]
