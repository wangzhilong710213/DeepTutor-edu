"""EduStorage — ``data/system/edu/`` 目录与文件的唯一管理入口。

布局（在现有 ``data/system/`` 下新增 ``edu/`` 子目录，不影响 auth/grants/audit）：:

    data/system/edu/
    ├── edu.db                          ← EduDB 独占（见 deeptutor/edu/db.py）
    ├── iae/
    │   ├── kb_subject_map.json
    │   ├── subject_anchors.npz
    │   ├── attribution_index.jsonl     ← append-only
    │   ├── pending_confirmations.json
    │   ├── attribution_feedback.jsonl  ← append-only
    │   └── engine_config.json
    └── reports/
        ├── wrong_questions/
        ├── analytics/
        └── parent_reports/

铁律①：本模块只写 ``data/system/edu/``，绝不触碰 ``data/users/<uid>/``。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from deeptutor.multi_user import paths as _mu_paths

# engine_config.json 的默认值（任务书附录 14.2）。
DEFAULT_ENGINE_CONFIG: dict[str, Any] = {
    "version": 1,
    "auto_tag_threshold": 0.85,
    "confirm_threshold": 0.50,
    "multi_label_min_weight": 0.15,
    "consistency_bonus_3": 0.12,
    "consistency_bonus_2": 0.06,
    "conflict_penalty": -0.15,
    "weight_calibration_trigger": 20,
    "retroactive_lookback_days": 30,
    "signal_weights_default": {
        "kb": 0.40,
        "mastery": 0.25,
        "semantic": 0.20,
        "memory_l2": 0.10,
        "trace_graph": 0.05,
    },
    "updated_at": 0,
}

# 串行化 append 写入与 config 读改写，防止并发请求交错写坏 jsonl。
_write_lock = threading.Lock()


class EduStorage:
    """Path manager and append-only writer for the edu data tree.

    Resolves ``data/system/edu`` through ``deeptutor.multi_user.paths`` at call
    time (not import time) so tests can monkeypatch ``SYSTEM_ROOT``. A
    ``system_root`` argument overrides resolution entirely, which is the
    preferred way to isolate tests.
    """

    def __init__(self, system_root: Path | None = None) -> None:
        self._system_root_override = system_root

    # ── 根目录解析 ─────────────────────────────────────────────────────────

    @property
    def system_root(self) -> Path:
        """Effective ``data/system`` root (explicit override wins)."""
        return self._system_root_override or _mu_paths.SYSTEM_ROOT

    @property
    def root(self) -> Path:
        return self.system_root / "edu"

    @property
    def iae_dir(self) -> Path:
        return self.root / "iae"

    @property
    def reports_dir(self) -> Path:
        return self.root / "reports"

    # ── 目录初始化 ─────────────────────────────────────────────────────────

    def ensure_dirs(self) -> None:
        """Idempotently create the full edu directory tree + default config."""
        for directory in (
            self.iae_dir,
            self.reports_dir / "wrong_questions",
            self.reports_dir / "analytics",
            self.reports_dir / "parent_reports",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self._ensure_engine_config()

    # ── IAE 文件路径 ───────────────────────────────────────────────────────

    @property
    def kb_subject_map_file(self) -> Path:
        return self.iae_dir / "kb_subject_map.json"

    @property
    def subject_anchors_file(self) -> Path:
        return self.iae_dir / "subject_anchors.npz"

    @property
    def attribution_index_file(self) -> Path:
        return self.iae_dir / "attribution_index.jsonl"

    @property
    def pending_confirmations_file(self) -> Path:
        return self.iae_dir / "pending_confirmations.json"

    @property
    def attribution_feedback_file(self) -> Path:
        return self.iae_dir / "attribution_feedback.jsonl"

    @property
    def engine_config_file(self) -> Path:
        return self.iae_dir / "engine_config.json"

    # ── 报表目录 ───────────────────────────────────────────────────────────

    def wrong_questions_dir(self) -> Path:
        return self.reports_dir / "wrong_questions"

    def analytics_dir(self) -> Path:
        return self.reports_dir / "analytics"

    def parent_reports_dir(self) -> Path:
        return self.reports_dir / "parent_reports"

    # ── append-only 写入 ───────────────────────────────────────────────────

    def append_attribution(self, entry: dict[str, Any]) -> None:
        """Append one attribution record to ``attribution_index.jsonl``.

        Open mode is strictly ``"a"``; no seek-based rewrite is possible
        through this API (acceptance: the index is append-only).
        """
        self.ensure_dirs()
        with _write_lock:
            with self.attribution_index_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def append_feedback(self, entry: dict[str, Any]) -> None:
        """Append one teacher-feedback record (append-only, same contract)."""
        self.ensure_dirs()
        with _write_lock:
            with self.attribution_feedback_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    # ── JSON 读写（kb_subject_map / pending_confirmations） ────────────────

    def load_json(self, path: Path, default: Any) -> Any:
        """Load *path* as JSON, returning *default* when missing/unparseable."""
        try:
            if not path.exists():
                return default
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def save_json(self, path: Path, payload: Any) -> None:
        """Persist *payload* as JSON at *path*, creating the parent directory.

        Note: this intentionally does NOT call :meth:`ensure_dirs` — the
        engine-config bootstrap path would otherwise recurse
        (save_json → ensure_dirs → _ensure_engine_config → save_json).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock:
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    def load_kb_subject_map(self) -> dict[str, Any]:
        return self.load_json(self.kb_subject_map_file, {})

    def load_pending_confirmations(self) -> list[Any]:
        return self.load_json(self.pending_confirmations_file, [])

    # ── engine_config.json ─────────────────────────────────────────────────

    def _ensure_engine_config(self) -> None:
        if self.engine_config_file.exists():
            return
        self.save_json(self.engine_config_file, DEFAULT_ENGINE_CONFIG)

    def load_engine_config(self) -> dict[str, Any]:
        """Load engine config, creating it with defaults on first use."""
        self._ensure_engine_config()
        config = self.load_json(self.engine_config_file, {})
        return config if isinstance(config, dict) else dict(DEFAULT_ENGINE_CONFIG)

    def save_engine_config(self, config: dict[str, Any]) -> None:
        """Persist engine config (hot-update path for IAE Layer 4)."""
        self.save_json(self.engine_config_file, config)


__all__ = ["DEFAULT_ENGINE_CONFIG", "EduStorage"]
