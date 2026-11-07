"""IAE-04 验收测试：Layer 3 三路决策。

验收标准：
- 三路决策阈值从 engine_config.json 读取（不硬编码）
- 所有结果 append-only 写入 attribution_index.jsonl
- confirm 决策写入 pending 队列
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.edu.iae.layer3_decision import (
    AttributionResult,
    enqueue_pending_confirmation,
    make_decision,
    record_attribution,
)
from deeptutor.edu.storage import DEFAULT_ENGINE_CONFIG, EduStorage

CONFIG = dict(DEFAULT_ENGINE_CONFIG)  # auto_tag 0.85 / confirm 0.50

CONTEXT = {
    "session_id": "sess_1",
    "student_uid": "u_stu1",
    "class_id": "c_phy1",
    "kb_id": "kb_physics_c_phy1",
}


def test_auto_tag_decision() -> None:
    """置信度 ≥ 0.85 → auto_tag。"""
    fused = {"physics": 0.9, "math": 0.1}
    signals = {"kb": {"physics": 1.0}, "semantic": {"physics": 1.0}}
    result = make_decision(fused, signals, CONTEXT, CONFIG)
    assert result.decision == "auto_tag"
    assert result.subject_id == "physics"
    # 2 路一致 → consistency_bonus_2 = +0.06 → 0.96
    assert result.confidence == pytest.approx(min(1.0, 0.9 + 0.06), abs=1e-9)
    assert result.method == "kb+semantic"


def test_confirm_decision() -> None:
    """0.50 ≤ 置信度 < 0.85 → confirm。"""
    fused = {"physics": 0.6, "math": 0.4}
    signals = {"kb": {"physics": 1.0}}
    result = make_decision(fused, signals, CONTEXT, CONFIG)
    assert result.decision == "confirm"
    assert result.subject_id == "physics"
    assert result.confidence == pytest.approx(0.6, abs=1e-9)
    assert result.method == "kb"


def test_multi_label_decision() -> None:
    """置信度 < 0.50 → multi_label。"""
    fused = {"physics": 0.4, "math": 0.35, "chemistry": 0.25}
    signals = {"semantic": {"physics": 0.4, "math": 0.35, "chemistry": 0.25}}
    result = make_decision(fused, signals, CONTEXT, CONFIG)
    assert result.decision == "multi_label"
    assert result.subject_id == "physics"  # top 仍然保留
    assert result.confidence == pytest.approx(0.4, abs=1e-9)


def test_consistency_bonus_three_signals() -> None:
    fused = {"physics": 0.8, "math": 0.2}
    signals = {
        "kb": {"physics": 1.0},
        "semantic": {"physics": 0.9, "math": 0.1},
        "mastery": {"physics": 0.7, "math": 0.3},
    }
    result = make_decision(fused, signals, CONTEXT, CONFIG)
    # 3 路一致 → +0.12 → 0.92（封顶 1.0 之前）
    assert result.confidence == pytest.approx(0.92, abs=1e-9)
    assert result.decision == "auto_tag"


def test_conflict_penalty_applied() -> None:
    fused = {"physics": 0.6, "math": 0.4, "__conflict__": True}
    signals = {"kb": {"physics": 1.0}}
    result = make_decision(fused, signals, CONTEXT, CONFIG)
    # 0.6 - 0.15 = 0.45 → 低于 confirm 阈值 → multi_label
    assert result.conflict is True
    assert result.confidence == pytest.approx(0.45, abs=1e-9)
    assert result.decision == "multi_label"


def test_thresholds_read_from_config_not_hardcoded() -> None:
    """阈值从 engine_config 读取：改配置即改决策。"""
    fused = {"physics": 0.7, "math": 0.3}
    signals = {"kb": {"physics": 1.0}}
    lowered = dict(CONFIG, auto_tag_threshold=0.6)
    result = make_decision(fused, signals, CONTEXT, lowered)
    assert result.decision == "auto_tag"

    raised = dict(CONFIG, confirm_threshold=0.8)
    result = make_decision(fused, signals, CONTEXT, raised)
    assert result.decision == "multi_label"


def test_empty_fused_returns_sentinel() -> None:
    """无任何信号 → 无法归因哨兵（subject_id 为空，decision=multi_label）。"""
    result = make_decision({}, {}, CONTEXT, CONFIG)
    assert result.subject_id == ""
    assert result.decision == "multi_label"
    assert result.confidence == 0.0


def test_record_attribution_appends_to_index(tmp_path: Path) -> None:
    storage = EduStorage(system_root=tmp_path)
    result = make_decision({"physics": 0.9, "math": 0.1}, {"kb": {"physics": 1.0}}, CONTEXT, CONFIG)
    record_attribution(storage, result)
    record_attribution(storage, result)

    lines = storage.attribution_index_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["subject_id"] == "physics"
    assert first["confidence"] == pytest.approx(0.9, abs=1e-9)
    assert first["method"] == "kb"
    assert first["teacher_confirmed"] is None
    assert first["updated_at"] == first["created_at"]


def test_enqueue_pending_confirmation(tmp_path: Path) -> None:
    storage = EduStorage(system_root=tmp_path)
    result = make_decision({"physics": 0.6, "math": 0.4}, {"kb": {"physics": 1.0}}, CONTEXT, CONFIG)
    enqueue_pending_confirmation(
        storage, result, summary="学生询问了牛顿第二定律的应用题", signal_tops={"kb": "physics"}
    )

    pending = storage.load_pending_confirmations()
    assert len(pending) == 1
    card = pending[0]
    assert card["conf_id"] == f"conf_{result.entry_id}"
    assert card["suggested_subject"] == "physics"
    assert card["status"] == "pending"
    assert card["summary"] == "学生询问了牛顿第二定律的应用题"[:30]
    assert card["signal_tops"] == {"kb": "physics"}


def test_result_carries_iron_law_fields() -> None:
    """铁律②：所有学情数据必须携带 subject_id + confidence + method。"""
    result = make_decision({"physics": 1.0}, {"kb": {"physics": 1.0}}, CONTEXT, CONFIG)
    payload = result.to_dict()
    assert payload["subject_id"] == "physics"
    assert isinstance(payload["confidence"], float)
    assert payload["method"]


def test_invalid_result_raises() -> None:
    """subject_id 非空但 method 为空 → 数据不一致，必须抛错。"""
    with pytest.raises(ValueError):
        AttributionResult(
            entry_id="x",
            session_id="",
            student_uid="",
            class_id=None,
            subject_id="physics",
            subject_scores={},
            confidence=0.5,
            decision="confirm",
            method="",
            conflict=False,
            kb_injected=None,
            created_at=0,
        )
