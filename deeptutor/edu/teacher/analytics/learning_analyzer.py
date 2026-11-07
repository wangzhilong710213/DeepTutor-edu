"""F9 — LearningAnalyzer（L2/L3 多源学情分析，班级级聚合 + LLM 归纳）。

学情分析数据源 = L2/L3 全 surface/slot（无白名单，mastery 不再是数据源）。
本模块把 :mod:`learning_source` 的**确定性计频聚合**升级为**班级级学情分析**：

1. **确定性维度**（计频 + 涉及学生数，无 LLM）：误解 / 掌握 / 薄弱 / 话题 /
   学习风格 / 知识水平 / 近期 / 知识范围。
2. **LLM 归纳**（可选，采样上限内）：把全班原始条目归纳成「N 种班级典型
   模式 + 涉及人数」——真正可读的班级级结论（F9 决策：计频 + LLM 归纳）。
3. **掌握度**（L3 强度词档位）：scope/recent 条目映射 strong/mastered/
   learning/struggling，班级级 = 各档位涉及学生数。
4. **学习节奏**（L2/L3 meta 时间戳）：复用 F7 节奏信号。

铁律①：只读 L2/L3 摘要（``*.md``）+ meta，绝不读 L1 原始 trace；隐私上
L2/L3 已脱敏，全 surface/slot 进教师域安全。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from deeptutor.edu.db import EduDB
from deeptutor.edu.teacher.analytics.learning_source import (
    MASTERY_LEVELS,
    LearningSource,
    MemoryBundle,
)
from deeptutor.edu.workspace_resolver import WorkspaceResolver

logger = logging.getLogger(__name__)

# LLM 归纳单次采样上限（F3 防大班级超时；与 error_analyzer 一致策略）
_MAX_SAMPLES_FOR_LLM = 30


@dataclass(frozen=True, slots=True)
class ClassLearningAnalysis:
    """班级级学情分析（L2/L3 多源融合结果）。"""

    class_id: str
    total_students: int
    students_with_memory: int  # 有 L2/L3 痕迹的学生数
    # 各确定性维度：{维度名: DimensionSummary}（计频 + 涉及学生数）
    dimensions: dict[str, Any] = field(default_factory=dict)
    # 掌握度档位分布：{strong/mastered/learning/struggling: 涉及学生数}
    mastery_distribution: dict[str, int] = field(default_factory=dict)
    # 学习节奏分布（F7）：{stable/declining/stagnant/no_data: 人数}
    rhythm_distribution: dict[str, int] = field(default_factory=dict)
    # LLM 归纳的典型模式（可选；降级时为空 + 标记）
    # 每条: {"type", "description", "count"} —— count 是**代码确定性统计**的
    # 涉及学生数（非 LLM 估计），模式归属/命名才由 LLM 完成。
    llm_patterns: list[dict[str, Any]] = field(default_factory=list)
    llm_degraded: bool = False
    # 降级原因（空=正常；"no_material"=无料可归纳；"llm_error"=LLM 调用/解析失败）
    llm_degrade_reason: str = ""
    # 本次归纳覆盖的学生数（LLM 输入池里实际出现的去重学生数）
    llm_sampled_students: int = 0


class LearningAnalyzer:
    """L2/L3 多源学情分析器（班级级聚合 + 可选 LLM 归纳）。

    Args:
        edu_db: 班级/报名存储。
        resolver: workspace 路径解析（L1 拦截）。
        llm_complete: 异步补全 callable（LLM 归纳用）；None 时惰性取共享客户端。
    """

    def __init__(
        self,
        edu_db: EduDB,
        resolver: WorkspaceResolver,
        *,
        llm_complete: Callable[..., Any] | None = None,
    ) -> None:
        self.edu_db = edu_db
        self._source = LearningSource(resolver)
        self._llm_complete = llm_complete

    # ── 维度提取回调（确定性计频）────────────────────────────────────────

    @staticmethod
    def _extract(section: str) -> Callable[[MemoryBundle], list[str]]:
        """从 bundle 提取某 L2 分节 / L3 slot 的条目（跨 surface/slot 汇总）。"""

        def extract(bundle: MemoryBundle) -> list[str]:
            items: list[str] = []
            # L2：所有 surface 的同名分节
            for _surface, sections in bundle.l2.items():
                items.extend(sections.get(section, []))
            # L3：所有 slot 的同名分节
            for _slot, sections in bundle.l3.items():
                items.extend(sections.get(section, []))
            return items

        return extract

    @staticmethod
    def _extract_slot(slot: str) -> Callable[[MemoryBundle], list[str]]:
        """从 L3 某 slot 提取全部分节条目（如 profile 的 知识水平+学习风格）。"""

        def extract(bundle: MemoryBundle) -> list[str]:
            return [item for items in bundle.l3.get(slot, {}).values() for item in items]

        return extract

    # ── 主入口 ───────────────────────────────────────────────────────────

    async def analyze_class(
        self,
        teacher_uid: str,
        class_id: str,
        *,
        use_llm: bool = True,
    ) -> ClassLearningAnalysis:
        """聚合全班 L2/L3 学情 + 可选 LLM 归纳。

        Args:
            teacher_uid: 教师 uid（三道防线校验）。
            class_id: 班级。
            use_llm: 是否跑 LLM 归纳（False 时仅确定性维度，llm_patterns 空）。

        Returns:
            ClassLearningAnalysis。LLM 失败降级为空模式 + llm_degraded 标记 +
            llm_degrade_reason（"no_material"/"llm_error"）；
            llm_patterns 里的 ``count`` 是代码确定性统计的涉及学生数。
        """
        students = self.edu_db.get_students(class_id)
        # 三道防线：权限校验（教师拥有该班）
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)

        bundles: list[MemoryBundle] = []
        for uid in students:
            bundles.append(self._source.load_student_memory(uid))
        with_memory = sum(1 for b in bundles if b.has_memory)

        # 1. 确定性维度（计频 + 涉及学生数）
        dimensions = {
            "misconception": self._source.build_class_dimension(
                bundles, "误解", self._extract("误解")
            ),
            "mastered": self._source.build_class_dimension(
                bundles, "掌握", self._extract("掌握")
            ),
            "weak": self._source.build_class_dimension(
                bundles, "薄弱",
                lambda b: (
                    [i for s in b.l2.values() for i in s.get("弱项", [])]
                    + [i for s in b.l2.values() for i in s.get("错误模式", [])]
                ),
            ),
            "topic": self._source.build_class_dimension(
                bundles, "话题", self._extract("话题")
            ),
            "style": self._source.build_class_dimension(
                bundles, "学习风格", self._extract("学习风格")
            ),
            "level": self._source.build_class_dimension(
                bundles, "知识水平", self._extract("知识水平")
            ),
            "recent": self._source.build_class_dimension(
                bundles, "近期", self._extract_slot("recent")
            ),
            "scope": self._source.build_class_dimension(
                bundles, "知识范围", self._extract_slot("scope")
            ),
        }

        # 2. 掌握度档位分布（L3 scope/recent 强度词）
        mastery_distribution = self._mastery_distribution(bundles)

        # 3. 学习节奏（L2/L3 meta 时间戳）
        rhythm_distribution = LearningSource.rhythm_distribution(bundles)

        # 4. LLM 归纳（可选；确定性人数 + LLM 命名）
        llm_patterns: list[dict[str, Any]] = []
        llm_degraded = False
        llm_degrade_reason = ""
        llm_sampled_students = 0
        if use_llm:
            llm_patterns, llm_degraded, llm_degrade_reason, llm_sampled_students = (
                await self._cluster_with_llm(bundles)
            )

        return ClassLearningAnalysis(
            class_id=class_id,
            total_students=len(students),
            students_with_memory=with_memory,
            dimensions=dimensions,
            mastery_distribution=mastery_distribution,
            rhythm_distribution=rhythm_distribution,
            llm_patterns=llm_patterns,
            llm_degraded=llm_degraded,
            llm_degrade_reason=llm_degrade_reason,
            llm_sampled_students=llm_sampled_students,
        )

    # ── 内部 ─────────────────────────────────────────────────────────────

    @staticmethod
    def _mastery_distribution(bundles: list[MemoryBundle]) -> dict[str, int]:
        """L3 scope/recent 条目强度词 → 档位分布（各档位涉及学生数）。

        统计「有该档位信号的学生数」：一个学生若 scope/recent 命中某档位的
        强度词，就在该档位 +1（一人可在多档各计 1 次，反映其掌握的多面性）。
        """
        result: dict[str, int] = {key: 0 for key in MASTERY_LEVELS}
        for bundle in bundles:
            signals = LearningSource.mastery_levels_from_l3(bundle)
            hit_levels = {level for _item, level in signals.items()}
            for level in hit_levels:
                result[level] = result.get(level, 0) + 1
        return result

    async def _cluster_with_llm(
        self, bundles: list[MemoryBundle]
    ) -> tuple[list[dict[str, Any]], bool, str, int]:
        """LLM 归纳班级典型模式：**人数确定性统计 + LLM 只做命名/描述**。

        机制（修复"多人是模拟数据"的问题）：
        1. 确定性收集条目 + 按文本去重，记录每条**实际涉及的学生数**；
        2. 把"文本 → 涉及学生数"喂给 LLM，LLM 只负责**语义聚类**：
           把相似条目归到同一模式（输出每条文本的 group 编号）；
        3. 每个模式的 ``count`` = 该组内各文本涉及学生数的**并集**（代码算，
           非 LLM 估计），保证人数真实、可复现；
        4. 模式名称/描述由 LLM 生成；LLM 失败则退回"确定性 Top-N 罗列"
           （仍带真实人数），并标记 ``llm_degraded`` + 原因。

        降级策略：
        * 无料可归纳 → ``([], False, "no_material", 0)``
        * LLM 调用/解析失败 → 返回确定性 Top-N（带真实人数）+
          ``(patterns, True, "llm_error", sampled)``，不抛异常（F4 可见化）。
        """
        # 1. 确定性收集（每个维度分开收集，标注维度名）
        pool: list[tuple[str, str, str]] = []  # (text, uid, dimension)
        for bundle in bundles:
            for dim_key, dim_name in (
                ("quiz_errors", "误解/错误模式"),
                ("chat_misconception", "误解"),
                ("style", "学习风格"),
                ("level", "知识水平"),
            ):
                if dim_key == "quiz_errors":
                    items = bundle.l2.get("quiz", {}).get("错误模式", [])
                elif dim_key == "chat_misconception":
                    items = bundle.l2.get("chat", {}).get("误解", [])
                elif dim_key == "style":
                    items = bundle.l3.get("profile", {}).get("学习风格", [])
                else:
                    items = bundle.l3.get("profile", {}).get("知识水平", [])
                for item in items:
                    pool.append((item, bundle.uid, dim_name))

        # 文本 → 涉及学生集合（按维度独立统计，避免跨维度混淆）
        dim_text_students: dict[str, dict[str, set[str]]] = {}
        dim_texts: dict[str, list[str]] = {}
        for text, uid, dim in pool:
            dim_text_students.setdefault(dim, {})
            dim_texts.setdefault(dim, [])
            dim_text_students[dim].setdefault(text, set()).add(uid)
            if text not in dim_texts[dim]:
                dim_texts[dim].append(text)
        # 总条目数（各维度去重后文本数之和）
        total_texts = sum(len(texts) for texts in dim_texts.values())
        if total_texts == 0:
            return ([], False, "no_material", 0)

        # 采样上限（F3 防大班级超时）；采样的是"维度内前 N 条"
        sampled_dims: dict[str, list[str]] = {
            dim: texts[:_MAX_SAMPLES_FOR_LLM] for dim, texts in dim_texts.items()
        }
        sampled_texts = [t for texts in sampled_dims.values() for t in texts]
        sampled_students = len(set(u for _t, u, _d in pool if _t in sampled_texts))
        truncated = total_texts > len(sampled_texts)

        # 2. 构造 LLM 输入：按维度分组，每条附"涉及N人"
        llm_items = [
            {
                "dim": _dim_name(dim),
                "text": text[:150],
                "students": len(dim_text_students[dim].get(text, set())),
            }
            for dim, texts in sampled_dims.items()
            for text in texts
        ]
        prompt = _CLUSTER_GROUP_PROMPT.format(
            total=total_texts,
            truncated="（已按上限截断）" if truncated else "",
            items_json=json.dumps(llm_items, ensure_ascii=False),
        )

        # 3. LLM 只做"文本 → 组号"语义聚类
        try:
            raw = await self._resolve_llm()(prompt, max_tokens=400)
            group_map = _parse_group_map(raw, len(llm_items))
        except Exception:
            logger.warning(
                "edu: LLM clustering failed, falling back to deterministic "
                "top-N (texts=%d)", total_texts,
            )
            group_map = None  # 退回确定性罗列

        # 4. 按组算确定性人数（组内文本的学生并集）
        if group_map is None:
            # 确定性 Top-N：每个文本独立成组，按涉及学生数排序取前 5
            patterns: list[dict[str, Any]] = []
            # 每条文本的涉及学生数 = 跨所有维度取最大（该文本可能在多维度出现）
            def _students_of(text: str) -> int:
                return max(
                    (len(dim_text_students.get(d, {}).get(text, set())) for d in dim_texts),
                    default=0,
                )
            ranked = sorted(sampled_texts, key=_students_of, reverse=True)[:5]
            for text in ranked:
                patterns.append(
                    {
                        "type": _short_label(text),
                        "description": text[:80],
                        "count": _students_of(text),
                    }
                )
            return (patterns, True, "llm_error", sampled_students)

        # LLM 分组成功：组号 → 涉及学生并集（按维度统计，组内跨维度合并时
        # 学生集合取并集）
        group_students: dict[int, set[str]] = {}
        group_texts: dict[int, list[str]] = {}
        # 记录每个 llm_item 的维度，供组内学生并集用
        item_dim: list[str] = []
        for dim, texts in sampled_dims.items():
            for text in texts:
                item_dim.append(dim)
        for index, item in enumerate(llm_items):
            group = group_map[index]
            dim = item_dim[index]
            students = dim_text_students.get(dim, {}).get(item["text"], set())
            group_students.setdefault(group, set()).update(students)
            group_texts.setdefault(group, []).append(item["text"])
        patterns = []
        for group in sorted(group_students, key=lambda g: -len(group_students[g])):
            students = group_students[group]
            first_text = group_texts[group][0]
            patterns.append(
                {
                    "type": _short_label(first_text),
                    "description": first_text[:80],
                    "count": len(students),
                }
            )
            if len(patterns) >= 5:
                break
        if not patterns:
            # LLM 分组后无多生共性组 → 退回确定性 Top-N（带真实人数，非估计）
            ranked = sorted(
                sampled_texts,
                key=lambda t: max(
                    (
                        len(dim_text_students.get(d, {}).get(t, set()))
                        for d in dim_texts
                        if t in dim_texts.get(d, [])
                    ),
                    default=1,
                ),
                reverse=True,
            )[:5]
            patterns = [
                {
                    "type": _short_label(t),
                    "description": t[:80],
                    "count": max(
                        (
                            len(dim_text_students.get(d, {}).get(t, set()))
                            for d in dim_texts
                            if t in dim_texts.get(d, [])
                        ),
                        default=1,
                    ),
                }
                for t in ranked
            ]
        return (patterns, False, "", sampled_students)
    def _resolve_llm(self) -> Callable[..., Any]:
        if self._llm_complete is not None:
            return self._llm_complete
        from deeptutor.services.llm import get_llm_client

        return get_llm_client().complete


# LLM 班级级归纳 prompt（只做语义聚类：把相似条目归到同一组）
_CLUSTER_GROUP_PROMPT = """\
以下是班级学生在各维度的学习记录摘要（共 {total} 条{truncated}，已按学生匿名）。
每条附 ``students`` 字段 = 该条实际涉及的学生数（确定性统计）。

{items_json}

请做**语义聚类**：把**语义相近**的条目归到同一组（组号从 0 开始递增）。
- 一条条目只归到 1 个组；归不出相近的放组 0（"其他"）
- 只输出 JSON 数组（与输入条目一一对应，值为组号 0/1/2...）：
[group0, group1, ...]
不要输出其他文字。"""


def _dim_name(dim: str) -> str:
    return {
        "quiz_errors": "误解/错误模式",
        "chat_misconception": "误解",
        "style": "学习风格",
        "level": "知识水平",
    }.get(dim, dim)


def _short_label(text: str) -> str:
    """取条目前 12 字作模式短标签（LLM 失败/单人组时的确定性命名）。"""
    text = re.sub(r"\s+", " ", text).strip()
    return text[:12] if len(text) <= 12 else text[:11] + "…"


def _parse_group_map(raw: str, expected_len: int) -> list[int] | None:
    """解析 LLM 输出的组号数组（防御性；失败返回 None → 触发确定性兜底）。"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if match is None:
            return None
        try:
            value = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    if not isinstance(value, list):
        return None
    groups: list[int] = []
    for entry in value:
        try:
            groups.append(int(entry))
        except (TypeError, ValueError):
            return None
    # 长度不一致时按有效前缀对齐（LLM 偶尔多/少输出）
    if len(groups) < expected_len:
        groups.extend([0] * (expected_len - len(groups)))
    else:
        groups = groups[:expected_len]
    return groups


__all__ = [
    "ClassLearningAnalysis",
    "LearningAnalyzer",
]
