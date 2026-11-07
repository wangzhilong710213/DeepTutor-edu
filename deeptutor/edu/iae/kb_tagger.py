"""IAE-06 — KBSubjectAutoTagger 与学科语义锚点。

* :class:`KBSubjectAutoTagger` 分析知识库内容、识别学科并写入
  ``data/system/edu/iae/kb_subject_map.json``（幂等）；
* 学科语义锚点（``subject_anchors.npz``）用 KB 内容增量维护，供 Layer 1
  语义/记忆信号做相似度比较。

复用 ``deeptutor/knowledge/`` 的 KB 管理接口与
``deeptutor/services/embedding/`` 的现有 embedding 客户端 —— **不新建
embedding 模型实例、不重新实现 KB 管理逻辑**。
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
import time
from typing import Any, Callable

import numpy as np

from deeptutor.edu.storage import EduStorage

logger = logging.getLogger(__name__)

EmbedFn = Callable[[list[str]], list[list[float]]]

# 无锚点可用时的兜底关键词表（仅用于无 hint 的学科猜测，命中才算数）。
_KEYWORD_FALLBACK: dict[str, tuple[str, ...]] = {
    "physics": ("物理", "力学", "电磁", "运动", "加速度", "牛顿", "电路"),
    "math": ("数学", "函数", "方程", "几何", "代数", "导数", "概率"),
    "chemistry": ("化学", "反应", "分子", "元素", "氧化", "酸碱", "溶液"),
}

# 采样 KB 内容时最多读取的字符数（避免大 KB 拖慢锚点更新）。
_MAX_SAMPLE_CHARS = 6000


def _default_embed_fn(texts: list[str]) -> list[list[float]]:
    from deeptutor.services.embedding import get_embedding_client

    # 3s 硬上限：锚点更新/内容推断是后台维护任务，embedding 端点不可达时
    # 不应把调用方（API 请求、后台线程）拖住 60s。
    return get_embedding_client().embed_sync(texts, timeout=_EMBED_CALL_TIMEOUT_SECONDS)


# 与 layer1_signals._EMBED_CALL_TIMEOUT_SECONDS 对齐的 embedding 调用上限。
_EMBED_CALL_TIMEOUT_SECONDS = 3.0


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two vectors. Returns 0.0 on zero vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


# ── 学科锚点（subject_anchors.npz）────────────────────────────────────────


def load_subject_anchors(storage: EduStorage) -> dict[str, list[float]]:
    """Load subject anchor vectors as ``{subject_id: vector}``.

    Returns an empty dict when the npz file is missing or unreadable —
    anchor absence must never break attribution (degrade to ``{}``).
    """
    path = storage.subject_anchors_file
    if not path.exists():
        return {}
    try:
        with np.load(path, allow_pickle=False) as archive:
            subjects = [str(item) for item in archive["subjects"]]
            vectors = archive["vectors"]
        return {
            subject: [float(value) for value in vector]
            for subject, vector in zip(subjects, vectors)
        }
    except Exception:
        logger.warning("Failed to load subject anchors from %s", path, exc_info=True)
        return {}


def save_subject_anchors(storage: EduStorage, anchors: dict[str, list[float]]) -> None:
    """Persist anchor vectors to ``subject_anchors.npz``."""
    storage.ensure_dirs()
    if not anchors:
        return
    subjects = sorted(anchors)
    vectors = np.array([anchors[subject] for subject in subjects], dtype=np.float32)
    np.savez(storage.subject_anchors_file, subjects=np.array(subjects), vectors=vectors)


def _sample_kb_text(kb_path: Path, max_chars: int = _MAX_SAMPLE_CHARS) -> str:
    """Collect a small text sample from a KB directory (first text-ish files)."""
    if not kb_path.is_dir():
        return ""
    chunks: list[str] = []
    budget = max_chars
    for file in sorted(kb_path.rglob("*")):
        if not file.is_file():
            continue
        if file.suffix.lower() not in {".md", ".txt", ".json", ".csv"}:
            continue
        try:
            chunks.append(file.read_text(encoding="utf-8", errors="ignore")[:budget])
        except Exception:
            continue
        budget -= len(chunks[-1])
        if budget <= 0:
            break
    return "\n".join(chunks)


class KBSubjectAutoTagger:
    """Tag knowledge bases with subjects and maintain subject anchors.

    Args:
        storage: edu storage (defaults to the shared ``data/system/edu`` tree).
        embed_fn: embedding callable ``(texts) -> vectors``. Defaults to the
            shared ``deeptutor.services.embedding`` client — never instantiate
            a new model here.
    """

    def __init__(
        self,
        storage: EduStorage | None = None,
        embed_fn: EmbedFn | None = None,
    ) -> None:
        self._storage = storage or EduStorage()
        self._embed_fn = embed_fn or _default_embed_fn

    # ── kb_subject_map.json 管理 ───────────────────────────────────────────

    def load_map(self) -> dict[str, dict[str, Any]]:
        return self._storage.load_kb_subject_map()

    def tag_kb(self, kb_id: str, subject_hint: str | None = None) -> str:
        """Analyze KB content, identify its subject, write the map.

        Args:
            kb_id: KB name (as known to ``deeptutor/knowledge/``).
            subject_hint: subject chosen by the teacher when creating the
                class — a strong hint that short-circuits content analysis.

        Returns:
            The assigned subject id ("" when it cannot be determined).

        Idempotent: calling again with the same ``kb_id`` returns the stored
        result without re-analysis (a new explicit hint may upgrade a
        previously un-tagged KB).
        """
        kb_map = self.load_map()
        existing = kb_map.get(kb_id)
        if existing and existing.get("subject_id"):
            return str(existing["subject_id"])

        subject = (subject_hint or "").strip()
        method = "hint" if subject else "content"
        if not subject:
            subject = self._infer_subject_from_content(kb_id)

        if not subject:
            return ""

        kb_map[kb_id] = {
            "subject_id": subject,
            "method": method,
            "confidence": 1.0 if method == "hint" else 0.7,
            "updated_at": int(time.time()),
        }
        self._storage.save_json(self._storage.kb_subject_map_file, kb_map)
        return subject

    def get_kb_subject(self, kb_id: str) -> str:
        """Return the mapped subject of *kb_id* ("" when unknown)."""
        entry = self.load_map().get(kb_id)
        return str(entry.get("subject_id") or "") if entry else ""

    # ── 学科锚点维护 ───────────────────────────────────────────────────────

    def update_subject_anchors(self, subject_id: str, kb_id: str) -> None:
        """Incrementally update the semantic anchor vector of *subject_id*.

        Samples KB content, embeds it with the shared embedding client, and
        merges the mean vector into ``subject_anchors.npz``. Failures are
        logged and swallowed — anchors are an optimization, not a contract.
        """
        kb_path = self._kb_path(kb_id)
        text = _sample_kb_text(kb_path)
        if not text.strip():
            return
        try:
            vectors = self._embed_fn([text[: _MAX_SAMPLE_CHARS]])
            new_vector = vectors[0] if vectors else []
        except Exception:
            logger.warning("Embedding failed for kb=%s subject=%s", kb_id, subject_id, exc_info=True)
            return
        if not new_vector:
            return

        anchors = load_subject_anchors(self._storage)
        old = anchors.get(subject_id)
        if old and len(old) == len(new_vector):
            # 增量更新：新向量与旧锚点各占一半（阻尼，避免单 KB 漂移）
            merged = [(x + y) / 2.0 for x, y in zip(old, new_vector)]
        else:
            merged = list(new_vector)
        anchors[subject_id] = merged
        save_subject_anchors(self._storage, anchors)

    # ── 内部 ───────────────────────────────────────────────────────────────

    def _kb_path(self, kb_id: str) -> Path:
        """KB 物理目录（复用 deeptutor/knowledge/ 的路径解析）。"""
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        return KnowledgeBaseManager().get_knowledge_base_path(kb_id)

    def _infer_subject_from_content(self, kb_id: str) -> str:
        """Guess the subject from KB content (anchors first, keywords fallback)."""
        text = _sample_kb_text(self._kb_path(kb_id))
        if not text.strip():
            return ""

        anchors = load_subject_anchors(self._storage)
        if anchors:
            try:
                vectors = self._embed_fn([text[: _MAX_SAMPLE_CHARS]])
                vector = vectors[0] if vectors else []
            except Exception:
                vector = []
            if vector:
                best_subject, best_score = "", 0.0
                for subject, anchor in anchors.items():
                    score = cosine_similarity(vector, anchor)
                    if score > best_score:
                        best_subject, best_score = subject, score
                return best_subject if best_score > 0.5 else ""

        for subject, keywords in _KEYWORD_FALLBACK.items():
            if any(keyword in text for keyword in keywords):
                return subject
        return ""


__all__ = [
    "KBSubjectAutoTagger",
    "cosine_similarity",
    "load_subject_anchors",
    "save_subject_anchors",
]
