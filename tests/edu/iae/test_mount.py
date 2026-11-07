"""IAE 运行时挂载点测试（任务书 6 节）。

挂载点位于 ``deeptutor/services/session/turns/executor.py``
（v1.6.3 起 turn_runtime.py 拆分为 v2 turn 服务，执行器迁至 turns/executor）：
UnifiedContext 构建之后、turn_engine.execute 之前调用
``attribute_turn(context)``。

验收：
- 归因结果写回 context.metadata["iae_attribution"]
- best-effort：引擎异常/无法归因时返回 None，不抛异常
- 乐观 KB 注入在归因内部完成（context.knowledge_bases 被追加）
"""

from __future__ import annotations

from typing import Any

import pytest

from deeptutor.core.context import UnifiedContext
from deeptutor.edu.iae import engine as engine_module
from deeptutor.edu.iae.engine import attribute_turn, get_iae_engine


class _StubEngine:
    """Stub IAEEngine with programmable attribute() result."""

    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc
        self.calls = 0

    async def attribute(self, context: UnifiedContext) -> Any:
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        if self.result is not None and getattr(self.result, "subject_id", ""):
            # 乐观 KB 注入（与真实引擎一致的副作用）
            context.knowledge_bases.append(getattr(self.result, "kb_injected") or "")
        return self.result


def _result(**overrides: Any) -> Any:
    base = dict(
        entry_id="attr_1",
        session_id="sess_1",
        student_uid="u_stu1",
        class_id="c_1",
        subject_id="physics",
        subject_scores={"physics": 0.9, "math": 0.1},
        confidence=0.9,
        decision="auto_tag",
        method="kb+semantic",
        conflict=False,
        kb_injected="kb_physics_c_1",
        created_at=0,
    )
    base.update(overrides)

    class _Result:
        pass

    result = _Result()
    for key, value in base.items():
        setattr(result, key, value)
    return result


@pytest.fixture
def stub_engine(monkeypatch: pytest.MonkeyPatch) -> _StubEngine:
    stub = _StubEngine()
    monkeypatch.setattr(engine_module, "get_iae_engine", lambda: stub)
    return stub


def _context() -> UnifiedContext:
    return UnifiedContext(
        session_id="sess_1",
        user_message="牛顿第二定律",
        knowledge_bases=["kb_phy"],
        metadata={"student_uid": "u_stu1", "class_id": "c_1"},
    )


@pytest.mark.asyncio
async def test_attribute_turn_writes_metadata(stub_engine: _StubEngine) -> None:
    stub_engine.result = _result()
    context = _context()
    payload = await attribute_turn(context)

    assert payload is not None
    assert payload["subject_id"] == "physics"
    assert context.metadata["iae_attribution"] == payload
    # 铁律②：学情数据携带 subject_id + confidence + method
    assert payload["subject_id"] and payload["confidence"] and payload["method"]
    # 乐观 KB 注入生效
    assert "kb_physics_c_1" in context.knowledge_bases


@pytest.mark.asyncio
async def test_attribute_turn_no_attribution_returns_none(stub_engine: _StubEngine) -> None:
    """无法归因（subject_id 为空）→ 不写 metadata，返回 None。"""
    stub_engine.result = _result(subject_id="", method="", confidence=0.0, decision="multi_label")
    context = _context()
    assert await attribute_turn(context) is None
    assert "iae_attribution" not in context.metadata


@pytest.mark.asyncio
async def test_attribute_turn_engine_exception_swallowed(stub_engine: _StubEngine) -> None:
    """best-effort：引擎抛异常 → 返回 None，主流程不受影响。"""
    stub_engine.exc = RuntimeError("signal layer down")
    context = _context()
    assert await attribute_turn(context) is None
    assert "iae_attribution" not in context.metadata


@pytest.mark.asyncio
async def test_attribute_turn_never_raises(stub_engine: _StubEngine) -> None:
    stub_engine.exc = PermissionError("forbidden")
    assert await attribute_turn(_context()) is None


def test_get_iae_engine_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """进程级单例：重复调用返回同一实例。"""
    monkeypatch.setattr(engine_module, "_default_engine", None)
    first = get_iae_engine()
    second = get_iae_engine()
    assert first is second


def test_mount_point_wired_in_turn_runtime() -> None:
    """挂载点位于 UnifiedContext 构建之后、Orchestrator.handle 之前。"""
    import inspect

    from deeptutor.services.session.turns import executor

    source = inspect.getsource(executor)
    mount_pos = source.index("IAE 学科归因挂载点")
    exec_pos = source.index("self.turn_engine.execute(context)", mount_pos)
    # 顺序：挂载点 → turn_engine.execute
    assert mount_pos < exec_pos
    assert "attribute_turn(context)" in source[mount_pos:exec_pos]
