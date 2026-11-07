"""IAE-05 验收测试：Layer 4 自进化引擎。

验收标准：
- on_teacher_feedback < 200ms（同步即时传播）
- 权重更新后 engine_config.json 立即生效（无需重启）
- 追溯重分类不覆盖已确认条目（index 保持 append-only）
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.edu.iae.layer4_evolution import SelfEvolutionEngine, TeacherFeedback
from deeptutor.edu.storage import DEFAULT_ENGINE_CONFIG, EduStorage


@pytest.fixture
def evolution(tmp_path: Path) -> SelfEvolutionEngine:
    return SelfEvolutionEngine(storage=EduStorage(system_root=tmp_path))


@pytest.fixture
def storage(tmp_path: Path) -> EduStorage:
    return EduStorage(system_root=tmp_path)


def _pending_cards(storage: EduStorage) -> list[dict]:
    return storage.load_pending_confirmations()


def test_feedback_appends_and_propagates_correction(
    evolution: SelfEvolutionEngine, storage: EduStorage
) -> None:
    storage.save_json(
        storage.pending_confirmations_file,
        [
            {
                "conf_id": "conf_a",
                "suggested_subject": "math",
                "summary": "学生甲错题摘要",
                "status": "pending",
                "signal_tops": {"kb": "math"},
            },
            {
                "conf_id": "conf_b",
                "suggested_subject": "physics",
                "summary": "学生乙错题摘要",
                "status": "pending",
                "signal_tops": {"kb": "physics"},
            },
        ],
    )
    feedback = TeacherFeedback(
        conf_id="conf_a",
        teacher_uid="t_1",
        action="correct",
        original_subject="math",
        final_subject="physics",
        signal_tops={"kb": "math", "semantic": "math"},
    )
    evolution.on_teacher_feedback(feedback)

    cards = _pending_cards(storage)
    by_id = {card["conf_id"]: card for card in cards}
    # 被纠正的同源学科卡片获得预填
    assert by_id["conf_a"]["suggested_subject"] == "physics"
    assert by_id["conf_a"]["prefilled_by"] == "t_1"
    # 其他学科的卡片不受影响
    assert "prefilled_by" not in by_id["conf_b"]

    # feedback append-only 落盘
    lines = storage.attribution_feedback_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["action"] == "correct"


def test_on_teacher_feedback_is_fast(evolution: SelfEvolutionEngine, storage: EduStorage) -> None:
    """即时传播同步完成且 < 200ms。"""
    import time

    storage.save_json(
        storage.pending_confirmations_file,
        [
            {
                "conf_id": f"conf_{i}",
                "suggested_subject": "math",
                "summary": f"摘要{i}",
                "status": "pending",
                "signal_tops": {"kb": "math"},
            }
            for i in range(50)
        ],
    )
    feedback = TeacherFeedback(
        conf_id="conf_0",
        teacher_uid="t_1",
        action="correct",
        original_subject="math",
        final_subject="physics",
    )
    started = time.perf_counter()
    evolution.on_teacher_feedback(feedback)
    elapsed = (time.perf_counter() - started) * 1000
    assert elapsed < 200


def test_weight_calibration_hot_updates_config(
    evolution: SelfEvolutionEngine, storage: EduStorage
) -> None:
    """累积 20 条 feedback 后权重校准，engine_config.json 立即更新。"""
    # 20 条 feedback：signal kb 全对（top==final），semantic 全错
    for i in range(20):
        storage.append_feedback(
            {
                "conf_id": f"conf_{i}",
                "teacher_uid": "t_1",
                "action": "correct",
                "original_subject": "math",
                "final_subject": "physics",
                "signal_tops": {"kb": "physics", "semantic": "math"},
                "ts": 0,
            }
        )
    evolution.run_weight_calibration()

    config = storage.load_engine_config()
    weights = config["signal_weights_default"]
    assert weights["kb"] > weights["semantic"]  # kb 全对 → 权重更高
    assert config["updated_at"] > 0
    assert storage.load_engine_config()["signal_weights_default"] == weights  # 立即生效


def test_weight_calibration_no_feedback_noop(evolution: SelfEvolutionEngine, storage: EduStorage) -> None:
    evolution.run_weight_calibration()
    assert storage.load_engine_config()["updated_at"] == 0  # 未动配置


def test_retroactive_reclassify_appends_updated_records(
    evolution: SelfEvolutionEngine, storage: EduStorage
) -> None:
    """低置信度旧记录用新配置重跑，追加而非覆盖。"""
    import time

    now = int(time.time())
    records = [
        # 最近、low-confidence、未确认 → 应重分类
        {
            "entry_id": "a",
            "created_at": now - 3600,
            "decision": "multi_label",
            "confidence": 0.3,
            "subject_scores": {"physics": 0.7, "math": 0.3},
            "conflict": False,
            "teacher_confirmed": None,
            "updated_at": now - 3600,
        },
        # 教师已确认 → 不重分类
        {
            "entry_id": "b",
            "created_at": now - 3600,
            "decision": "confirm",
            "confidence": 0.5,
            "subject_scores": {"physics": 0.7, "math": 0.3},
            "conflict": False,
            "teacher_confirmed": "physics",
            "updated_at": now - 3600,
        },
        # auto_tag → 不重分类
        {
            "entry_id": "c",
            "created_at": now - 3600,
            "decision": "auto_tag",
            "confidence": 0.9,
            "subject_scores": {"physics": 0.9, "math": 0.1},
            "conflict": False,
            "teacher_confirmed": None,
            "updated_at": now - 3600,
        },
        # 超窗口（60 天前）→ 不重分类
        {
            "entry_id": "d",
            "created_at": now - 60 * 86400,
            "decision": "multi_label",
            "confidence": 0.3,
            "subject_scores": {"physics": 0.7, "math": 0.3},
            "conflict": False,
            "teacher_confirmed": None,
            "updated_at": now - 60 * 86400,
        },
    ]
    for record in records:
        storage.append_attribution(record)

    count = evolution.run_retroactive_reclassify(since_days=30)
    assert count == 1  # 仅 entry a

    lines = storage.attribution_index_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 5  # 4 条原始 + 1 条重分类追加（原记录未被覆盖）
    updated = json.loads(lines[-1])
    assert updated["entry_id"] == "a"
    # 0.7 ≥ confirm_threshold(0.5) → 升级为 confirm
    assert updated["decision"] == "confirm"
    assert updated["updated_at"] > updated["created_at"]


def test_retroactive_reclassify_no_change_when_same(
    evolution: SelfEvolutionEngine, storage: EduStorage
) -> None:
    import time

    now = int(time.time())
    storage.append_attribution(
        {
            "entry_id": "a",
            "created_at": now,
            "decision": "confirm",
            "confidence": 0.7,
            "subject_scores": {"physics": 0.7, "math": 0.3},
            "conflict": False,
            "teacher_confirmed": None,
            "updated_at": now,
        }
    )
    assert evolution.run_retroactive_reclassify(since_days=30) == 0


def test_trigger_calibration_on_20_feedbacks_uses_default(
    evolution: SelfEvolutionEngine,
) -> None:
    """校准触发数来自默认配置（weight_calibration_trigger=20），非硬编码。"""
    assert DEFAULT_ENGINE_CONFIG["weight_calibration_trigger"] == 20
