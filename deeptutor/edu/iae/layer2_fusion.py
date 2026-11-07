"""IAE Layer 2 — 条件融合引擎。

两种模式（任务书 IAE-03 原文语义）：

* **KB 存在**：KB 信号主导，语义信号做校验 —— 一致时小幅提升置信度
  （< 30% 增幅），冲突时压低 KB 学科、抬升语义学科并标记 ``__conflict__``；
  其余信号（mastery / memory_l2 / trace_graph）按动态权重加成。
* **KB 缺失**：所有有效信号按权重平等投票。

输出为归一化的 ``{subject_id: score}``；``__`` 前缀的键是元字段
（如 ``__conflict__``），不参与归一化，也不计入学科分数之和。
"""

from __future__ import annotations

from collections import defaultdict

# 参与归一化的键必须不以该前缀开头（元字段约定）。
_META_PREFIX = "__"


def _is_meta(key: str) -> bool:
    return key.startswith(_META_PREFIX)


def normalize(d: dict) -> dict:
    """Normalize numeric values so they sum to 1.0. Meta keys pass through.

    Args:
        d: score dict; keys starting with ``__`` are treated as meta fields.

    Returns:
        A new dict; empty (or zero-total) input yields an empty dict.
    """
    total = sum(value for key, value in d.items() if not _is_meta(key))
    if total <= 0:
        return {}
    return {
        key: (value / total if not _is_meta(key) else value) for key, value in d.items()
    }


def conditional_fuse(
    signals: dict[str, dict[str, float]],
    weights: dict[str, float],
) -> dict[str, float]:
    """Fuse the five raw signals into one subject score distribution.

    Args:
        signals: ``{signal_name: {subject_id: score}}`` (Layer 1 output).
        weights: dynamic weights from Layer 0.

    Returns:
        Normalized ``{subject_id: score}``; ``__conflict__`` is present (True)
        when KB and semantic disagree while KB is present.
    """
    kb_signal = signals.get("kb", {})

    if kb_signal:
        # ── KB 主导 + 语义校验 ──────────────────────────────────────────────
        base = kb_signal.copy()
        kb_top = max(base, key=base.get)
        sem_sig = signals.get("semantic", {})
        sem_top = max(sem_sig, key=sem_sig.get, default=kb_top) if sem_sig else kb_top

        if kb_top == sem_top:
            base[kb_top] = min(1.0, base[kb_top] * (1 + weights.get("semantic", 0) * 0.3))
        else:
            base[kb_top] *= 1 - weights.get("semantic", 0) * 0.4
            base[sem_top] = base.get(sem_top, 0) + weights.get("semantic", 0) * 0.4
            base["__conflict__"] = True

        for sig_name in ("mastery", "memory_l2", "trace_graph"):
            weight = weights.get(sig_name, 0)
            for subject, score in signals.get(sig_name, {}).items():
                base[subject] = base.get(subject, 0) + weight * score

        return normalize(base)

    # ── 平等投票（无 KB）───────────────────────────────────────────────────
    fused = defaultdict(float)
    for sig_name, sig_scores in signals.items():
        if _is_meta(sig_name):
            continue
        weight = weights.get(sig_name, 0)
        for subject, score in sig_scores.items():
            fused[subject] += weight * score
    return normalize(dict(fused))


__all__ = ["conditional_fuse", "normalize"]
