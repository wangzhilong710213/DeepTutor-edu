"""INFRA-03 验收测试：EduStorage 目录初始化与 append-only 契约。

覆盖任务书验收标准：
- ensure_dirs() 幂等创建所有目录
- attribution_index.jsonl 只支持 append，不支持 seek 写入
- engine_config.json 首次创建时写入默认值（附录 14.2）
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.edu.storage import DEFAULT_ENGINE_CONFIG, EduStorage


@pytest.fixture
def storage(tmp_path: Path) -> EduStorage:
    """Isolate all writes under tmp_path — never touch the real data/ tree."""
    return EduStorage(system_root=tmp_path)


def test_ensure_dirs_idempotent(storage: EduStorage) -> None:
    storage.ensure_dirs()
    storage.ensure_dirs()  # second call must be a no-op
    assert storage.iae_dir.is_dir()
    assert storage.wrong_questions_dir().is_dir()
    assert storage.analytics_dir().is_dir()
    assert storage.parent_reports_dir().is_dir()


def test_engine_config_created_with_defaults(storage: EduStorage) -> None:
    config = storage.load_engine_config()
    assert config == DEFAULT_ENGINE_CONFIG
    assert storage.engine_config_file.exists()


def test_engine_config_hot_update(storage: EduStorage) -> None:
    storage.load_engine_config()
    updated = dict(DEFAULT_ENGINE_CONFIG, auto_tag_threshold=0.9)
    storage.save_engine_config(updated)
    assert storage.load_engine_config()["auto_tag_threshold"] == 0.9


def test_attribution_index_append_only(storage: EduStorage) -> None:
    storage.append_attribution({"entry_id": "attr_1"})
    storage.append_attribution({"entry_id": "attr_2"})
    lines = storage.attribution_index_file.read_text(encoding="utf-8").strip().splitlines()
    assert [json.loads(line)["entry_id"] for line in lines] == ["attr_1", "attr_2"]


def test_append_preserves_existing_content(storage: EduStorage) -> None:
    storage.append_attribution({"entry_id": "first"})
    before = storage.attribution_index_file.read_text(encoding="utf-8")
    storage.append_attribution({"entry_id": "second"})
    after = storage.attribution_index_file.read_text(encoding="utf-8")
    assert after.startswith(before)
    assert after != before


def test_feedback_file_append_only(storage: EduStorage) -> None:
    storage.append_feedback({"conf_id": "c1", "action": "confirm"})
    storage.append_feedback({"conf_id": "c2", "action": "correct"})
    lines = storage.attribution_feedback_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["conf_id"] == "c2"


def test_only_edu_dir_created(storage: EduStorage) -> None:
    """验收：现有 data/system/{auth,grants,audit} 完全不受影响。"""
    storage.ensure_dirs()
    top_dirs = {
        path.relative_to(storage.system_root).parts[0]
        for path in storage.system_root.rglob("*")
        if path.is_dir()
    }
    assert top_dirs == {"edu"}


def test_pending_confirmations_default(storage: EduStorage) -> None:
    assert storage.load_pending_confirmations() == []
    storage.save_json(storage.pending_confirmations_file, [{"conf_id": "c1"}])
    assert storage.load_pending_confirmations() == [{"conf_id": "c1"}]


def test_kb_subject_map_default(storage: EduStorage) -> None:
    assert storage.load_kb_subject_map() == {}
