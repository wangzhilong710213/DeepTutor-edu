"""F7 — RhythmAnalyzer（学习节奏信号，L3/L2 meta 时间戳驱动，确定性无 LLM）。

任务书 8.2 把「学习节奏」列为学情分析的核心维度之一，但教师域此前从未消费
L3（节奏信号原本规划给家长域周报 P2）。本模块把节奏信号**提前到教师域**，
作为多源融合学情分析（F7）的独立数据源——**不依赖 Mastery**：当学生没用
Mastery Path 时，节奏仍可从 L2/L3 摘要的 ``meta.json`` 时间戳判定。

节奏判定（4 档，纯确定性，无 LLM）：
    活跃 L2/L3 摘要的 ``last_update_at`` 距今：
      ≤ 7 天        → stable   稳定（近期持续学习）
      7-30 天       → declining 波动/减少（学习频次下降）
      > 30 天       → stagnant 停滞（长期无学习痕迹）
      无任何 L2/L3  → no_data  无学习痕迹（该生从未触发摘要生成）

辅助维度：``activity_refs`` = 活跃 surface 的 ``seen_entity_refs`` 数量总和，
反映学习痕迹总量（0 亦判 no_data）。

铁律①：本模块只读 ``data/users/<uid>/memory/``（L2/L3 摘要及其 meta），
**绝不读 L1 原始 trace**。L2 白名单 surface、L3 白名单 slot 与
``WorkspaceResolver`` 保持一致。
"""

from __future__ import annotations

from dataclasses import dataclass

# 节奏档位
STABLE = "stable"
DECLINING = "declining"
STAGNANT = "stagnant"
NO_DATA = "no_data"

# 时间阈值（天）
_STABLE_DAYS = 7.0
_DECLINING_DAYS = 30.0

# 中文标签（前端展示用）
RHYTHM_LABELS: dict[str, str] = {
    STABLE: "稳定",
    DECLINING: "波动/减少",
    STAGNANT: "停滞",
    NO_DATA: "无学习痕迹",
}


@dataclass(frozen=True, slots=True)
class RhythmSignal:
    """一个学生的学习节奏信号（教师可读，不含 L1 原文）。"""

    uid: str
    signal: str  # stable | declining | stagnant | no_data
    hours_since_active: float | None  # 最近活跃 L2/L3 距今小时数（None=无痕迹）
    activity_refs: int  # 活跃 surface 的学习痕迹总数（seen_entity_refs）
    active_surfaces: tuple[str, ...]  # 参与判定的 surface/slot 名

    @property
    def label(self) -> str:
        return RHYTHM_LABELS.get(self.signal, self.signal)

    @property
    def has_learning_trace(self) -> bool:
        """是否有任何学习痕迹（no_data 为 False，其余为 True）。"""
        return self.signal != NO_DATA


def classify_rhythm(
    age_hours: float | None,
    *,
    has_activity: bool,
    activity_refs: int = 0,
) -> str:
    """把"最近活跃距今小时数 + 是否有学习痕迹"映射为节奏档位（纯函数）。

    Args:
        age_hours: 最近一次 L2/L3 摘要更新距今的小时数；None 表示无痕迹。
        has_activity: 是否存在任何 L2/L3 摘要（时间戳可解析）。
        activity_refs: 学习痕迹总量（仅记录用，不参与档位判定）。
    """
    _ = activity_refs  # 保留参数以便未来纳入"痕迹量"维度
    if not has_activity or age_hours is None:
        return NO_DATA
    days = age_hours / 24.0
    if days <= _STABLE_DAYS:
        return STABLE
    if days <= _DECLINING_DAYS:
        return DECLINING
    return STAGNANT


__all__ = [
    "STABLE",
    "DECLINING",
    "STAGNANT",
    "NO_DATA",
    "RHYTHM_LABELS",
    "RhythmSignal",
    "classify_rhythm",
]
