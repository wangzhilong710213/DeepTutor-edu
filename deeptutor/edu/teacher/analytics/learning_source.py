"""F9 — LearningSource（L2/L3 全 surface/slot 学情数据源，无白名单）。

学情分析数据源彻底切到三层记忆（L2/L3）：

* **L2**：每个 surface（chat/notebook/quiz/kb/book/partner/cowriter）的
  ``## 误解 / ## 掌握 / ## 话题 / ## 弱项 / ## 错误模式`` 等分节摘要。
* **L3**：每个 slot（recent/profile/scope/preferences）的
  ``## 知识水平 / ## 学习风格 / ## 熟悉 / ## 本周`` 等分节综合摘要。

L2/L3 摘要**不含 L1 原始对话**（任务书铁律①），是已脱敏的摘要层——
全 surface/slot 进入教师域学情分析是安全的。本模块**不设白名单**：
枚举学生 workspace 里实际存在的 L2/L3 文件（glob），不预筛 surface。

掌握度量化（F9 决策）：L3 ``scope``/``recent`` 条目里的**强度词**映射成
掌握档位（``熟练掌握 > 已掌握 > 学习中 > 无法``），按知识点聚合全班；
L2「掌握/误解/薄弱」区作细粒度佐证。

设计约束：

* 只读 ``data/users/<uid>/memory/{L2,L3}/*.md``（经 :class:`WorkspaceResolver`
  的 L1 拦截，绝不读 L1 原始 trace）。
* 解析为**纯确定性**（markdown 分节 + 强度词表），不依赖 LLM / 网络。
* 班级级聚合：跨学生按"涉及人数"去重计频，供上层 LLM 归纳采样。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

# ── 掌握度强度词 → 档位映射（F9 决策）────────────────────────────────────
# L3 scope/recent 条目里的强度词映射到掌握档位。档位 0..3（越高越牢固），
# 班级级掌握度 = 该知识点在各学生档位上的均值 / 总人数。
MASTERY_LEVELS: dict[str, int] = {
    "strong": 3,  # 熟练掌握 / 牢固掌握
    "mastered": 2,  # 已掌握 / 掌握
    "learning": 1,  # 正在学习 / 学习中 / 练习
    "struggling": 0,  # 无法 / 卡壳 / 全错 / 混淆
}

# 强度词表（命中即映射到档位；一个条目可含多档，取最高档）。
_INTENSITY_WORDS: dict[str, tuple[str, ...]] = {
    "strong": ("熟练掌握", "牢固掌握", "熟练", "精通", "完全掌握"),
    "mastered": ("已掌握", "掌握", "能准确", "能独立", "正确写出", "答对"),
    "learning": ("正在学习", "学习中", "练习", "正在练习", "检验", "验证"),
    "struggling": ("无法", "不能独立", "卡壳", "全错", "混淆", "误判", "误选", "答错", "失分"),
}

# 各强度词的命中优先级（struggling 信号优先判"卡点"，strong 判"牢固"）；
# 实际取条目内命中的**最高档位**作为该条目反映的掌握档位。
_PRIORITY_ORDER: tuple[str, ...] = ("struggling", "learning", "mastered", "strong")


def classify_mastery_level(text: str) -> str:
    """把一条 L3 摘要文本映射为掌握档位（纯确定性，命中强度词取最高档）。

    返回 :data:`MASTERY_LEVELS` 的 key（``strong/mastered/learning/struggling``）；
    无强度词命中时返回 ``""``（该条目不贡献掌握度信号）。
    """
    text = text.strip()
    if not text:
        return ""
    hits: set[str] = set()
    for level in MASTERY_LEVELS:
        for word in _INTENSITY_WORDS[level]:
            if word in text:
                hits.add(level)
                break
    if not hits:
        return ""
    # 取最高档位（dict 值最大）；平手时按信号优先级（struggling 强信号优先于 strong）
    ranked = sorted(
        hits, key=lambda lv: (-MASTERY_LEVELS[lv], _PRIORITY_ORDER.index(lv))
    )
    return ranked[0]


# ── L2/L3 分节解析 ───────────────────────────────────────────────────────


def parse_markdown_sections(text: str) -> dict[str, list[str]]:
    """把 L2/L3 摘要解析为 ``{## 分节名: [条目]}``（去掉脚注/时间戳标记）。

    L2/L3 摘要都是 ``## 标题`` 分节 + ``- 条目`` 列表的 markdown；条目尾部的
    ``[^n]`` 脚注标记与 ``<!--m_xxx-->`` 时间戳锚点被剥除（它们是摘要系统的
    内部溯源标记，不进学情展示）。
    """
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.+)$", line)
        if heading:
            current = heading.group(1).strip()
            sections[current] = []
            continue
        if current is not None and line.strip().startswith("- "):
            item = re.sub(r"\s*<!--.*?-->", "", line.strip())
            item = re.sub(r"\s*\[\^[^\]]*\]", "", item)
            item = item[2:].strip()
            if item:
                sections[current].append(item)
    return sections


# ── 单学生 L2/L3 读取 ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MemoryBundle:
    """一个学生的 L2/L3 全量摘要（只读投影）。

    * ``l2``: ``{surface: {section: [items]}}``（如 ``chat.误解=[...]``）
    * ``l3``: ``{slot: {section: [items]}}``（如 ``profile.学习风格=[...]``）
    * ``last_update``: ``{(level, name): epoch_seconds}``（meta 时间戳，节奏用）
    """

    uid: str
    l2: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    l3: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    last_update: dict[tuple[str, str], float] = field(default_factory=dict)

    @property
    def has_memory(self) -> bool:
        return bool(self.l2 or self.l3 or self.last_update)


class LearningSource:
    """L2/L3 全 surface/slot 学情数据源（无白名单，只读，经 resolver L1 拦截）。

    Args:
        resolver: workspace 路径解析器（L1 拦截 + 路径推导）。
        data_root: 可选，直接指定 ``data/`` 根目录（测试注入）。
    """

    def __init__(
        self,
        resolver: "WorkspaceResolver",
        *,
        data_root: Path | None = None,
    ) -> None:
        self._resolver = resolver
        self._data_root = data_root

    # ── 单学生 L2/L3 全量 ─────────────────────────────────────────────────

    def load_student_memory(self, uid: str) -> MemoryBundle:
        """读一个学生的 L2/L3 全 surface/slot 摘要（只读，glob 枚举实际文件）。

        枚举学生 workspace 里**实际存在**的 L2/L3 ``*.md``（不设白名单），
        并读伴随 ``*.meta.json`` 的时间戳（节奏信号用）。L1 trace 目录不读。
        """
        bundle = MemoryBundle(uid=uid)
        memory_root = self._memory_root(uid)
        for level in ("L2", "L3"):
            level_dir = memory_root / level
            if not level_dir.is_dir():
                continue
            target = bundle.l2 if level == "L2" else bundle.l3
            for md_file in sorted(level_dir.glob("*.md")):
                name = md_file.stem
                self._assert_not_l1(memory_root / level / name)
                text = self._read_text(md_file)
                sections = parse_markdown_sections(text)
                if sections:
                    target[name] = sections
                # 伴随 meta（last_update_at / seen refs）
                meta_file = memory_root / level / f"{name}.meta.json"
                ts = self._read_meta_ts(meta_file)
                if ts is not None:
                    bundle.last_update[(level, name)] = ts
        return bundle

    def _memory_root(self, uid: str) -> Path:
        if self._data_root is not None:
            return self._data_root / "users" / uid / "memory"
        return self._resolver.path_service_for(uid).get_memory_dir()

    def _assert_not_l1(self, path: Path) -> None:
        self._resolver.assert_no_l1_access(path)

    @staticmethod
    def _read_text(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    @staticmethod
    def _read_meta_ts(path: Path) -> float | None:
        import json
        from datetime import datetime, timezone

        try:
            if not path.exists():
                return None
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        raw = meta.get("last_update_at") if isinstance(meta, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            parsed = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()

    # ── 掌握度（L3 强度词 → 档位）────────────────────────────────────────

    @staticmethod
    def mastery_levels_from_l3(bundle: MemoryBundle) -> dict[str, str]:
        """从 L3 ``scope``/``recent`` 条目提取掌握信号 ``{条目: 档位}``。

        只取 ``scope``（累计掌握基线）与 ``recent``（近期动态）两个 slot 的
        所有条目，逐条 :func:`classify_mastery_level`；无强度词命中的条目不入。
        返回 ``{条目文本: 档位key}``，供班级聚合。
        """
        signals: dict[str, str] = {}
        for slot in ("scope", "recent"):
            sections = bundle.l3.get(slot, {})
            for items in sections.values():
                for item in items:
                    level = classify_mastery_level(item)
                    if level:
                        signals[item] = level
        return signals

    # ── 班级级聚合 ────────────────────────────────────────────────────────

    @dataclass(frozen=True, slots=True)
    class DimensionSummary:
        """一个学情维度在班级层面的聚合（按涉及学生数降序）。

        * ``items``: ``[(条目文本, 涉及uid数, 涉及uid列表)]`` 降序
        * ``degraded``: 是否有学生因 LLM/数据缺失降级
        """

        dimension: str
        items: list[tuple[str, int, list[str]]] = field(default_factory=list)
        total_students: int = 0
        students_with_data: int = 0

    def build_class_dimension(
        self,
        bundles: list[MemoryBundle],
        dimension: str,
        extract: "Callable[[MemoryBundle], list[str]]",
    ) -> "LearningSource.DimensionSummary":
        """跨学生聚合一个学情维度（确定性计频，不涉及 LLM）。

        Args:
            bundles: 全班学生的 L2/L3 bundle。
            dimension: 维度名（误解/掌握/薄弱/学习风格...）。
            extract: 从一个 bundle 提取该维度的原始条目列表的回调。

        Returns:
            DimensionSummary：条目按"涉及学生数"降序 + 班级统计。
        """
        from collections import defaultdict

        seen: dict[str, set[str]] = defaultdict(set)
        for bundle in bundles:
            for item in extract(bundle):
                seen[item].add(bundle.uid)
        items = [
            (text, len(students), sorted(students))
            for text, students in seen.items()
        ]
        items.sort(key=lambda entry: entry[1], reverse=True)
        with_data = sum(1 for b in bundles if extract(b))
        return self.DimensionSummary(
            dimension=dimension,
            items=items,
            total_students=len(bundles),
            students_with_data=with_data,
        )

    # ── 节奏（L2/L3 meta 时间戳，复用 F7 逻辑）──────────────────────────

    @staticmethod
    def rhythm_distribution(bundles: list[MemoryBundle], now: float | None = None) -> dict[str, int]:
        """全班学习节奏分布（L2/L3 meta ``last_update_at`` 时间戳判定，F7）。"""
        from deeptutor.edu.teacher.analytics.rhythm_analyzer import (
            RHYTHM_LABELS,
            classify_rhythm,
        )

        now = now if now is not None else time.time()
        distribution: dict[str, int] = {key: 0 for key in RHYTHM_LABELS}
        for bundle in bundles:
            ages: list[float] = []
            for _key, ts in bundle.last_update.items():
                ages.append(max(0.0, (now - ts) / 3600.0))
            if not ages:
                distribution["no_data"] += 1
                continue
            most_recent = min(ages)
            distribution[classify_rhythm(most_recent, has_activity=True)] += 1
        return distribution


# Callable import（仅类型用，避免循环）
from typing import Callable  # noqa: E402

__all__ = [
    "MASTERY_LEVELS",
    "LearningSource",
    "MemoryBundle",
    "classify_mastery_level",
    "parse_markdown_sections",
]
