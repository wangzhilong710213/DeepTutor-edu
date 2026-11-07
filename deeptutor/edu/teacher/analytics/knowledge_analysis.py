"""F10 — 知识点归并学情分析（LLM 自动抽取知识点 + 四类分析结果）。

用户裁决（补充）：知识点标签**由 LLM 自动抽取，不预置词表**。
数据源仍是 L2/L3 全 surface/slot（F9 的 :mod:`learning_source`），本模块在其
确定性计频之上，加 LLM 语义归并，把自由文本条目归到**知识点**，产出四类
班级级分析结果：

1. **知识点掌握度矩阵**：每个知识点 → 掌握/学习中/薄弱/无法 各多少学生
   （无学习记录的学生排除出分母，不污染均值）。
2. **误解/错误模式 Top-N**：班级共性问题 + 真实涉及人数 + 典型表述。
3. **学生个辅画像**：每名学生掌握档位 + 薄弱知识点 + 节奏 + 需关注标记。
4. **班级总结结论**：一段话（主要卡点/共性/建议），LLM 生成。

LLM 加固（消除"时好时坏"）：每次归纳调用套 :func:`asyncio.wait_for` 超时
兜底 + 共享客户端自带的重试/退避；LLM 失败时**确定性兜底**（知识点未归并，
矩阵退化为"条目级"统计），前端标注降级原因，**绝不静默失败**。

铁律①：只读 L2/L3 摘要，不读 L1；LLM 只接收脱敏条目文本。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from deeptutor.edu.teacher.analytics.learning_source import (
    MASTERY_LEVELS,
    LearningSource,
    MemoryBundle,
    classify_mastery_level,
)

logger = logging.getLogger(__name__)

# 单次 LLM 归纳调用超时（秒）—— 免费档 API 慢/限时兜底，防事件循环长阻塞
_LLM_CALL_TIMEOUT_SECONDS = 60.0
# 喂 LLM 的条目上限（F3 防大班级 token 爆炸）
_MAX_ITEMS_FOR_LLM = 40


@dataclass(frozen=True, slots=True)
class KnowledgePointRow:
    """一个知识点在全班的掌握度统计。"""

    kp_name: str
    strong: int  # 熟练掌握学生数
    mastered: int  # 已掌握
    learning: int  # 学习中
    struggling: int  # 薄弱/卡壳
    total_tracked: int  # 有记录且涉及该知识点的学生数（分母，排除无记录学生）

    @property
    def mastery_rate(self) -> float:
        """掌握率 = (strong + mastered) / total_tracked（0..1；分母 0 → 0）。"""
        if self.total_tracked == 0:
            return 0.0
        return (self.strong + self.mastered) / self.total_tracked


@dataclass(frozen=True, slots=True)
class MisconceptionTop:
    """班级误解/错误模式 Top 项。"""

    kp_name: str
    description: str
    student_count: int  # 确定性统计的真实涉及学生数（非 LLM 估计）


@dataclass(frozen=True, slots=True)
class StudentProfile:
    """一名学生的个辅画像（排除无记录学生的掌握度计算）。"""

    uid: str
    has_record: bool  # 有 L2/L3 痕迹
    top_kp: str  # 最需关注的知识点（薄弱优先）
    weak_kps: tuple[str, ...]
    rhythm_signal: str  # stable/declining/stagnant/no_data
    attention: bool  # 是否需要教师关注（有 struggling 或 节奏停滞）


@dataclass(frozen=True, slots=True)
class KnowledgeAnalysis:
    """班级知识点级学情分析（四类结果 + 降级标记）。"""

    class_id: str
    total_students: int
    tracked_students: int  # 有 L2/L3 记录、纳入掌握度统计的学生数
    excluded_students: int  # 无记录被排除出分母的学生数
    kp_rows: list[KnowledgePointRow] = field(default_factory=list)
    misconceptions: list[MisconceptionTop] = field(default_factory=list)
    student_profiles: list[StudentProfile] = field(default_factory=list)
    summary: str = ""  # 班级总结结论（LLM；降级时为空）
    degraded: bool = False  # LLM 归并是否降级（退化为确定性兜底）
    degrade_reason: str = ""  # ""=正常 | "no_material" | "llm_error"


class KnowledgeAnalyzer:
    """L2/L3 条目 → 知识点归并 → 四类班级级学情分析。

    Args:
        edu_db: 班级/报名存储。
        source: L2/L3 数据源（:class:`LearningSource`）。
        llm_complete: 异步补全 callable（LLM 归并用）；None 时惰性取共享客户端。
        resolver: 节奏信号用（L2/L3 meta 时间戳）。
    """

    def __init__(
        self,
        edu_db: Any,
        source: LearningSource,
        *,
        llm_complete: Callable[..., Any] | None = None,
        resolver: Any | None = None,
    ) -> None:
        self.edu_db = edu_db
        self._source = source
        self._llm_complete = llm_complete
        self._resolver = resolver

    # ── 主入口 ───────────────────────────────────────────────────────────

    async def analyze_class(
        self,
        teacher_uid: str,
        class_id: str,
        *,
        use_llm: bool = True,
    ) -> KnowledgeAnalysis:
        """班级级知识点学情分析（LLM 归并 + 确定性兜底）。"""
        students = self.edu_db.get_students(class_id)
        self.edu_db.assert_teacher_owns_class(teacher_uid, class_id)

        bundles: list[MemoryBundle] = [
            self._source.load_student_memory(uid) for uid in students
        ]
        tracked = [b for b in bundles if b.has_memory]
        tracked_uids = {b.uid for b in tracked}

        # 1. 确定性：每学生 L3 强度词掌握信号（无 LLM 也能算档位）
        student_levels: dict[str, dict[str, str]] = {}  # uid → {条目: 档位}
        for b in bundles:
            student_levels[b.uid] = LearningSource.mastery_levels_from_l3(b)

        # 2. 收集所有 L2/L3 条目（供 LLM 归并到知识点）
        pool = self._collect_items(bundles)  # [(uid, dim, text, 档位|None)]
        if not pool:
            return self._empty(class_id, len(students), 0, len(students))

        # 3. LLM 归并：把条目映射到知识点名（自动抽取，不预置词表）
        kp_map, degraded, reason = await self._llm_knowledge_map(pool, use_llm)

        # 4. 知识点掌握度矩阵（按 kp_map 归并 + 强度词档位，排除无记录学生）
        kp_rows = self._mastery_matrix(bundles, kp_map, student_levels, tracked_uids)

        # 5. 误解/错误模式 Top-N（确定性人数）
        misconceptions = self._misconception_top(pool, kp_map)

        # 6. 学生个辅画像
        student_profiles = self._student_profiles(
            bundles, kp_map, student_levels, tracked_uids
        )

        # 7. 班级总结结论（LLM；降级时给确定性一句话）
        summary = await self._summary_conclusion(kp_rows, misconceptions, use_llm, degraded)

        return KnowledgeAnalysis(
            class_id=class_id,
            total_students=len(students),
            tracked_students=len(tracked_uids),
            excluded_students=len(students) - len(tracked_uids),
            kp_rows=kp_rows,
            misconceptions=misconceptions,
            student_profiles=student_profiles,
            summary=summary,
            degraded=degraded,
            degrade_reason=reason,
        )

    # ── 内部 ─────────────────────────────────────────────────────────────

    def _collect_items(
        self, bundles: list[MemoryBundle]
    ) -> list[tuple[str, str, str, str]]:
        """收集全部 L2/L3 条目 → [(uid, 维度, 文本, 确定性档位|'')]。"""
        pool: list[tuple[str, str, str, str]] = []
        for bundle in bundles:
            for surface, sections in bundle.l2.items():
                for sec, items in sections.items():
                    for item in items:
                        pool.append((bundle.uid, f"L2/{surface}·{sec}", item, ""))
            for slot, sections in bundle.l3.items():
                for sec, items in sections.items():
                    for item in items:
                        level = classify_mastery_level(item)
                        pool.append((bundle.uid, f"L3/{slot}·{sec}", item, level))
        return pool

    async def _llm_knowledge_map(
        self, pool: list[tuple[str, str, str, str]], use_llm: bool
    ) -> tuple[dict[str, str], bool, str]:
        """LLM 把条目文本自动归并到知识点名。

        返回 ``(条目文本→知识点名 映射, degraded, reason)``。
        LLM 失败/未启用 → 条目自成知识点（文本前缀），标记降级原因。
        """
        if not use_llm:
            return ({}, True, "llm_disabled")
        texts = list({text for _uid, _dim, text, _lv in pool})[:_MAX_ITEMS_FOR_LLM]
        prompt = _KP_CLUSTER_PROMPT.format(
            items_json=json.dumps(
                [{"i": i + 1, "t": text[:120]} for i, text in enumerate(texts)],
                ensure_ascii=False,
            ),
        )
        try:
            raw = await asyncio.wait_for(
                self._resolve_llm()(prompt, max_tokens=500),
                timeout=_LLM_CALL_TIMEOUT_SECONDS,
            )
            mapping = self._parse_kp_mapping(raw, texts)
            if not mapping:
                # LLM 输出无法解析 → 确定性兜底（条目自成知识点）
                logger.warning("edu: LLM knowledge map unparseable, deterministic fallback")
                return ({}, True, "llm_error")
            return (mapping, False, "")
        except (Exception, asyncio.TimeoutError) as exc:  # noqa: BLE001
            logger.warning("edu: LLM knowledge clustering failed (%s); fallback", exc)
            return ({}, True, "llm_error")

    def _parse_kp_mapping(self, raw: str, texts: list[str]) -> dict[str, str]:
        """解析 LLM 的 {知识点: [条目下标]} → {条目文本: 知识点名}。"""
        import re

        value = _extract_json_object(raw)
        if not isinstance(value, dict):
            return {}
        mapping: dict[str, str] = {}
        for kp_name, indices in value.items():
            if not isinstance(indices, list):
                continue
            for idx in indices:
                try:
                    i = int(idx) - 1  # LLM 用 1-based
                except (TypeError, ValueError):
                    continue
                if 0 <= i < len(texts):
                    mapping[texts[i]] = str(kp_name)
        return mapping

    def _mastery_matrix(
        self,
        bundles: list[MemoryBundle],
        kp_map: dict[str, str],
        student_levels: dict[str, dict[str, str]],
        tracked_uids: set[str],
    ) -> list[KnowledgePointRow]:
        """知识点掌握度矩阵（排除无记录学生：只统计 tracked_uids）。"""
        # 知识点 → {档位: set(有记录的uid)}
        by_kp: dict[str, dict[str, set[str]]] = {}
        for bundle in bundles:
            if bundle.uid not in tracked_uids:
                continue
            # L3 scope/recent 强度词档位（直接信号）
            for item, level in student_levels.get(bundle.uid, {}).items():
                kp = kp_map.get(item) or _default_kp(item)
                by_kp.setdefault(kp, {}).setdefault(level, set()).add(bundle.uid)
            # L2 条目归并到知识点，按其维度给粗档位（掌握区=mastered，误解区=struggling）
            for surface, sections in bundle.l2.items():
                for sec, items in sections.items():
                    for item in items:
                        kp = kp_map.get(item) or _default_kp(item)
                        level = _l2_section_level(sec)
                        by_kp.setdefault(kp, {}).setdefault(level, set()).add(bundle.uid)
            for slot, sections in bundle.l3.items():
                for sec, items in sections.items():
                    for item in items:
                        kp = kp_map.get(item) or _default_kp(item)
                        level = _l3_section_level(sec) or classify_mastery_level(item)
                        if level:
                            by_kp.setdefault(kp, {}).setdefault(level, set()).add(bundle.uid)
        rows: list[KnowledgePointRow] = []
        for kp, levels in by_kp.items():
            strong = len(levels.get("strong", set()))
            mastered = len(levels.get("mastered", set()))
            learning = len(levels.get("learning", set()))
            struggling = len(levels.get("struggling", set()))
            total = len(set().union(*levels.values())) if levels else 0
            rows.append(
                KnowledgePointRow(
                    kp_name=kp,
                    strong=strong,
                    mastered=mastered,
                    learning=learning,
                    struggling=struggling,
                    total_tracked=total,
                )
            )
        rows.sort(key=lambda r: r.mastery_rate)  # 掌握率升序（最薄弱在前）
        return rows

    def _misconception_top(
        self, pool: list[tuple[str, str, str, str]], kp_map: dict[str, str]
    ) -> list[MisconceptionTop]:
        """误解/错误模式 Top-N（确定性涉及人数，非 LLM 估计）。"""
        from collections import defaultdict

        counter: dict[str, set[str]] = defaultdict(set)  # (kp,desc) → uids
        for uid, dim, text, _level in pool:
            # 误解类条目：L2 误解/错误模式/弱项 + 档位为 struggling
            is_misconception = (
                "误解" in dim or "错误" in dim or "弱项" in dim or _level == "struggling"
            )
            if not is_misconception:
                continue
            kp = kp_map.get(text) or _default_kp(text)
            counter[(kp, text[:40])].add(uid)
        top = sorted(
            ((kp, desc, len(uids)) for (kp, desc), uids in counter.items()),
            key=lambda x: x[2],
            reverse=True,
        )[:10]
        return [
            MisconceptionTop(kp_name=kp, description=desc, student_count=count)
            for kp, desc, count in top
        ]

    def _student_profiles(
        self,
        bundles: list[MemoryBundle],
        kp_map: dict[str, str],
        student_levels: dict[str, dict[str, str]],
        tracked_uids: set[str],
    ) -> list[StudentProfile]:
        """每名学生个辅画像（掌握档位 + 薄弱知识点 + 节奏 + 需关注）。"""
        profiles: list[StudentProfile] = []
        for bundle in bundles:
            has_record = bundle.uid in tracked_uids
            levels = student_levels.get(bundle.uid, {})
            # 最需关注的知识点 = 该生 struggling 最多的知识点
            struggling_kps = set(
                kp for item, level in levels.items() if level == "struggling"
                for kp in [kp_map.get(item) or _default_kp(item)]
            )
            weak_kps = tuple(sorted(struggling_kps))
            # 节奏（L2/L3 meta 时间戳）
            rhythm = self._rhythm_of(bundle)
            attention = (not has_record) or bool(weak_kps) or rhythm in ("stagnant",)
            top_kp = weak_kps[0] if weak_kps else (_default_kp("无薄弱点"))
            profiles.append(
                StudentProfile(
                    uid=bundle.uid,
                    has_record=has_record,
                    top_kp=top_kp,
                    weak_kps=weak_kps,
                    rhythm_signal=rhythm,
                    attention=attention,
                )
            )
        profiles.sort(key=lambda p: (not p.has_record, p.uid))
        return profiles

    def _rhythm_of(self, bundle: MemoryBundle) -> str:
        from deeptutor.edu.teacher.analytics.rhythm_analyzer import classify_rhythm

        import time

        ages = [
            max(0.0, (time.time() - ts) / 3600.0) for _k, ts in bundle.last_update.items()
        ]
        if not ages:
            return "no_data"
        return classify_rhythm(min(ages), has_activity=True)

    async def _summary_conclusion(
        self,
        kp_rows: list[KnowledgePointRow],
        misconceptions: list[MisconceptionTop],
        use_llm: bool,
        already_degraded: bool,
    ) -> str:
        """班级总结结论（LLM；降级时给确定性一句话）。"""
        if not kp_rows and not misconceptions:
            return "班级暂无可分析的 L2/L3 学习痕迹。"
        if not use_llm or already_degraded:
            return self._deterministic_summary(kp_rows, misconceptions)
        prompt = _SUMMARY_PROMPT.format(
            kp_json=json.dumps(
                [
                    {
                        "kp": r.kp_name,
                        "rate": round(r.mastery_rate, 2),
                        "struggling": r.struggling,
                        "tracked": r.total_tracked,
                    }
                    for r in kp_rows[:8]
                ],
                ensure_ascii=False,
            ),
            mis_json=json.dumps(
                [
                    {"kp": m.kp_name, "desc": m.description, "count": m.student_count}
                    for m in misconceptions[:5]
                ],
                ensure_ascii=False,
            ),
        )
        try:
            raw = await asyncio.wait_for(
                self._resolve_llm()(prompt, max_tokens=300),
                timeout=_LLM_CALL_TIMEOUT_SECONDS,
            )
            text = (raw or "").strip()
            return text if text else self._deterministic_summary(kp_rows, misconceptions)
        except Exception:  # noqa: BLE001
            logger.warning("edu: LLM summary failed; deterministic fallback")
            return self._deterministic_summary(kp_rows, misconceptions)

    @staticmethod
    def _deterministic_summary(
        kp_rows: list[KnowledgePointRow], misconceptions: list[MisconceptionTop]
    ) -> str:
        if not kp_rows:
            return "班级暂无可分析的 L2/L3 学习痕迹。"
        weakest = kp_rows[0]
        top_mis = misconceptions[0] if misconceptions else None
        parts = [
            f"最薄弱知识点：{weakest.kp_name}（掌握率 {weakest.mastery_rate:.0%}，"
            f"{weakest.struggling} 人卡壳）"
        ]
        if top_mis:
            parts.append(f"高频误解：{top_mis.kp_name}·{top_mis.description}（{top_mis.student_count} 人）")
        return "；".join(parts) + "。"

    def _resolve_llm(self) -> Callable[..., Any]:
        if self._llm_complete is not None:
            return self._llm_complete
        from deeptutor.services.llm import get_llm_client

        return get_llm_client().complete

    @staticmethod
    def _empty(
        class_id: str, total: int, tracked: int, excluded: int
    ) -> KnowledgeAnalysis:
        return KnowledgeAnalysis(
            class_id=class_id,
            total_students=total,
            tracked_students=tracked,
            excluded_students=excluded,
            degraded=True,
            degrade_reason="no_material",
        )


# ── 确定性档位映射（L2/L3 分节名 → 掌握档位，LLM 未归并时的兜底）─────────

def _default_kp(text: str) -> str:
    """无 LLM 归并时：条目自身前 10 字作知识点名（确定性兜底，不造数）。"""
    text = text.strip()
    return text[:10] if text else "未分类"


def _l2_section_level(section: str) -> str:
    """L2 分节名 → 掌握档位（掌握区=mastered，误解/错误/弱项=struggling，其余=learning）。"""
    if "掌握" in section:
        return "mastered"
    if any(k in section for k in ("误解", "错误", "弱项")):
        return "struggling"
    return "learning"


def _l3_section_level(section: str) -> str:
    """L3 分节名 → 掌握档位（熟悉/掌握=mastered，本周/近期=learning，其余空）。"""
    if any(k in section for k in ("熟悉", "掌握")):
        return "mastered"
    if any(k in section for k in ("本周", "近期")):
        return "learning"
    return ""


def _extract_json_object(raw: str) -> Any:
    """防御性提取 JSON 对象（LLM 可能带散文包裹 / 前后有换行）。"""
    import re

    text = (raw or "").strip()
    if not text:
        return None
    # 直接尝试整段（紧凑 JSON）
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 找最外层 { ... }（贪婪到最后一个 }）
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    candidate = text[start : end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        # 尝试修 LLM 常见的"尾随逗号"
        cleaned = re.sub(r",\s*}", "}", candidate)
        cleaned = re.sub(r",\s*]", "]", cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None


# LLM 知识点自动抽取 prompt（不预置词表，由 LLM 从条目归纳知识点名）
_KP_CLUSTER_PROMPT = """\
以下是班级学生在学习过程中产生的记录条目（已匿名，来自 L2/L3 三层记忆摘要）：
{items_json}

请**自动归纳这些条目涉及的知识点**（不要使用外部词表，从条目内容本身提炼），
把每个条目归到最贴切的知识点下。知识点名用 6-12 字短语（如"相交线-对顶角识别"、
"等量代换推理"）。

仅输出**单行紧凑** JSON 对象（不要换行、不要 markdown、不要解释），
键=知识点名，值=该知识点包含的条目 i 值数组：
{{"知识点名":[1,3],"另一知识点":[2,4,5]}}"""


# LLM 班级总结 prompt
_SUMMARY_PROMPT = """\
以下是某班级基于 L2/L3 学习记忆分析出的知识点掌握度与高频误解（JSON）：
知识点掌握度：{kp_json}
高频误解：{mis_json}

请用 2-4 句中文给出班级学情总结：① 主要卡点 ② 共性问题 ③ 给教师的一句话建议。
只输出总结文字，不要 JSON、不要其他说明。"""


__all__ = [
    "KnowledgeAnalysis",
    "KnowledgeAnalyzer",
    "KnowledgePointRow",
    "MisconceptionTop",
    "StudentProfile",
]
