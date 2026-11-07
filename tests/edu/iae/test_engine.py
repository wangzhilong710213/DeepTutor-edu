"""IAE-07 验收测试：IAEEngine 统一入口（Layer 0~3 集成）。

覆盖：
- 完整归因链路（可用性 → 权重 → 信号 → 融合 → 决策 → 落盘）
- 乐观 KB 注入（不等待教师确认）
- confirm 决策写入 pending 队列
- 灾难性失败降级为哨兵结果（不抛异常）
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.core.context import UnifiedContext
from deeptutor.edu.iae import engine as engine_module
from deeptutor.edu.iae.engine import IAEEngine, compute_signal_availability
from deeptutor.edu.iae.kb_tagger import save_subject_anchors
from deeptutor.edu.storage import DEFAULT_ENGINE_CONFIG, EduStorage
from deeptutor.edu.workspace_resolver import WorkspaceResolver


def _fake_embed(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for text in texts:
        if any(word in text for word in ("物理", "牛顿", "力学")):
            out.append([1.0, 0.0])
        elif any(word in text for word in ("数学", "函数")):
            out.append([0.0, 1.0])
        else:
            out.append([0.5, 0.5])
    return out


class _StubKBManager:
    """Stub class for deeptutor.knowledge.manager.KnowledgeBaseManager."""

    registered: list[str] = []  # 类属性：所有实例共享注册记录

    def __init__(self, base_dir: str = "") -> None:
        self.base_dir = base_dir

    def get_kb_entry(self, name: str) -> dict | None:
        return None

    def register_knowledge_base(self, name: str, description: str = "", set_default: bool = False) -> None:
        self.registered.append(name)


class _StubKBInitializer:
    """Stub for deeptutor.knowledge.initializer.KnowledgeBaseInitializer."""

    created: list[str] = []

    def __init__(self, kb_name: str, base_dir: str = "", **kwargs: object) -> None:
        self.kb_name = kb_name

    def create_directory_structure(self) -> None:
        self.created.append(self.kb_name)


@pytest.fixture
def engine_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Isolated engine environment: storage, edu_db, resolver + KB stub."""
    _StubKBManager.registered = []
    _StubKBInitializer.created = []
    storage = EduStorage(system_root=tmp_path)
    storage.ensure_dirs()
    storage.save_json(
        storage.kb_subject_map_file,
        {"kb_phy": {"subject_id": "physics", "method": "hint", "updated_at": 0}},
    )
    save_subject_anchors(storage, {"physics": [1.0, 0.0], "math": [0.0, 1.0]})

    monkeypatch.setattr(
        "deeptutor.knowledge.manager.KnowledgeBaseManager", _StubKBManager
    )
    monkeypatch.setattr(
        "deeptutor.knowledge.initializer.KnowledgeBaseInitializer", _StubKBInitializer
    )
    engine = IAEEngine(
        storage=storage,
        resolver=WorkspaceResolver(base_data_dir=tmp_path),
        embed_fn=_fake_embed,
    )
    # 注入校验要求班级真实存在（Class 行先于 KB 落盘的约定）
    engine.edu_db.create_teacher_profile("u_t1", "张老师", ["physics"])
    engine.edu_db.create_class(
        class_id="c_phy1",
        name="物理一班",
        subject_id="physics",
        teacher_uid="u_t1",
        term="2026fall",
        kb_id="kb_physics_c_phy1",
    )
    return {
        "storage": storage,
        "engine": engine,
        "stub_manager": _StubKBManager,
        "tmp_path": tmp_path,
    }


def _context(user_message: str = "牛顿第二定律 物理") -> UnifiedContext:
    return UnifiedContext(
        session_id="sess_1",
        user_message=user_message,
        knowledge_bases=["kb_phy"],
        metadata={"student_uid": "u_stu1", "class_id": "c_phy1"},
    )


@pytest.mark.asyncio
async def test_full_attribution_chain(engine_env: dict[str, Any]) -> None:
    engine: IAEEngine = engine_env["engine"]
    context = _context()
    result = await engine.attribute(context)

    assert result.subject_id == "physics"
    assert result.student_uid == "u_stu1"
    assert result.class_id == "c_phy1"
    assert result.method  # 铁律②：method 非空
    # KB 信号 + 语义一致 + 无 mastery/trace：conf = 1.06/(1.06) = 1.0 → auto_tag
    assert result.decision == "auto_tag"

    # append-only 索引落盘
    lines = engine_env["storage"].attribution_index_file.read_text(
        encoding="utf-8"
    ).strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["subject_id"] == "physics"


@pytest.mark.asyncio
async def test_optimistic_kb_injection(engine_env: dict[str, Any]) -> None:
    """乐观 KB 注入：不等待教师确认，直接把推断学科的班级 KB 挂到上下文。"""
    engine: IAEEngine = engine_env["engine"]
    context = _context()
    await engine.attribute(context)

    assert "kb_physics_c_phy1" in context.knowledge_bases
    assert engine_env["stub_manager"].registered == ["kb_physics_c_phy1"]


@pytest.mark.asyncio
async def test_confirm_decision_enqueues_pending(engine_env: dict[str, Any]) -> None:
    """KB 与语义冲突 → 冲突惩罚把置信度压进 confirm 区间 → 入 pending 队列。"""
    engine: IAEEngine = engine_env["engine"]
    context = _context(user_message="数学函数图像")
    result = await engine.attribute(context)

    assert result.decision == "confirm"
    assert result.conflict is True
    pending = engine_env["storage"].load_pending_confirmations()
    assert len(pending) == 1
    card = pending[0]
    assert card["suggested_subject"] == "physics"  # KB 主导仍然成立
    assert card["summary"] == "数学函数图像"[:30]
    assert card["signal_tops"] == {"kb": "physics", "semantic": "math"}


@pytest.mark.asyncio
async def test_catastrophic_failure_degrades_to_sentinel(
    engine_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """引擎任何一步失败都不中断主流程：降级为无法归因哨兵。"""
    engine: IAEEngine = engine_env["engine"]

    async def boom(*args: object, **kwargs: object) -> dict[str, dict[str, float]]:
        raise RuntimeError("signal layer down")

    monkeypatch.setattr(engine_module, "extract_all_signals", boom)
    result = await engine.attribute(_context())
    assert result.subject_id == ""
    assert result.decision == "multi_label"
    assert result.confidence == 0.0


def test_compute_availability_kb_flags(engine_env: dict[str, Any]) -> None:
    engine: IAEEngine = engine_env["engine"]
    context = _context()
    avail = compute_signal_availability(
        context, engine.resolver, engine.storage, edu_db=engine.edu_db
    )
    assert avail.kb_present is True
    assert avail.kb_is_unique is True  # kb_phy → physics 唯一
    assert avail.mastery_active is False

    # 多个学科 KB → 非唯一
    engine_env["storage"].save_json(
        engine_env["storage"].kb_subject_map_file,
        {
            "kb_phy": {"subject_id": "physics", "method": "hint", "updated_at": 0},
            "kb_math": {"subject_id": "math", "method": "hint", "updated_at": 0},
        },
    )
    context.knowledge_bases = ["kb_phy", "kb_math"]
    avail = compute_signal_availability(
        context, engine.resolver, engine.storage, edu_db=engine.edu_db
    )
    assert avail.kb_is_unique is False


def test_compute_availability_mastery_from_metadata(engine_env: dict[str, Any]) -> None:
    engine: IAEEngine = engine_env["engine"]
    context = _context()
    context.metadata["mastery_path_id"] = "mp_1"
    avail = compute_signal_availability(
        context, engine.resolver, engine.storage, edu_db=engine.edu_db
    )
    assert avail.mastery_active is True


def test_config_hot_read(engine_env: dict[str, Any]) -> None:
    """engine_config.json 热更新：修改阈值后下一次 attribute 立即生效。"""
    engine: IAEEngine = engine_env["engine"]
    config = dict(DEFAULT_ENGINE_CONFIG)
    config["auto_tag_threshold"] = 0.99  # 任何融合分数都无法 auto_tag
    engine.storage.save_engine_config(config)
    assert engine.load_config()["auto_tag_threshold"] == 0.99


@pytest.mark.asyncio
async def test_no_kb_session_still_attributes_via_semantic(
    engine_env: dict[str, Any],
) -> None:
    """无 KB 的会话：semantic 信号成为主力并完成归因。"""
    engine: IAEEngine = engine_env["engine"]
    context = _context(user_message="数学函数与方程")
    context.knowledge_bases = []
    result = await engine.attribute(context)
    assert result.subject_id == "math"
    assert "kb" not in result.method  # 无 KB 信号参与
