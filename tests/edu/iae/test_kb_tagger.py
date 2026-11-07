"""IAE-06 验收测试：KBSubjectAutoTagger 与学科锚点。"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.edu.iae.kb_tagger import (
    KBSubjectAutoTagger,
    cosine_similarity,
    load_subject_anchors,
)
from deeptutor.edu.storage import EduStorage


def _fake_embed(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for text in texts:
        if "物理" in text or "牛顿" in text:
            out.append([1.0, 0.0])
        elif "数学" in text or "函数" in text:
            out.append([0.0, 1.0])
        else:
            out.append([0.0, 0.0])
    return out


@pytest.fixture
def tagger(tmp_path: Path) -> KBSubjectAutoTagger:
    storage = EduStorage(system_root=tmp_path)
    tagger = KBSubjectAutoTagger(storage=storage, embed_fn=_fake_embed)
    # 隔离 KB 目录：不触碰真实 data/knowledge_bases
    tagger._kb_path = lambda kb_id: tmp_path / "kb_fixture" / kb_id  # type: ignore[method-assign]
    return tagger


def test_tag_kb_with_hint_writes_map_and_is_idempotent(tagger: KBSubjectAutoTagger) -> None:
    first = tagger.tag_kb("kb_phy", subject_hint="physics")
    assert first == "physics"
    # 幂等：重复调用返回相同结果且不重新分析
    second = tagger.tag_kb("kb_phy", subject_hint="math")
    assert second == "physics"
    entry = tagger.load_map()["kb_phy"]
    assert entry["subject_id"] == "physics"
    assert entry["method"] == "hint"


def test_tag_kb_infers_from_content_with_anchors(tagger: KBSubjectAutoTagger) -> None:
    from deeptutor.edu.iae.kb_tagger import save_subject_anchors

    save_subject_anchors(tagger._storage, {"physics": [1.0, 0.0], "math": [0.0, 1.0]})
    (tagger._kb_path("kb_phy")).mkdir(parents=True)
    (tagger._kb_path("kb_phy") / "notes.md").write_text("牛顿第二定律 物理笔记", encoding="utf-8")
    assert tagger.tag_kb("kb_phy") == "physics"
    assert tagger.load_map()["kb_phy"]["method"] == "content"


def test_tag_kb_keyword_fallback_without_anchors(tagger: KBSubjectAutoTagger) -> None:
    (tagger._kb_path("kb_chem")).mkdir(parents=True)
    (tagger._kb_path("kb_chem") / "notes.txt").write_text("氧化还原反应 化学", encoding="utf-8")
    assert tagger.tag_kb("kb_chem") == "chemistry"


def test_tag_kb_empty_kb_returns_empty(tagger: KBSubjectAutoTagger) -> None:
    assert tagger.tag_kb("kb_missing") == ""
    assert tagger.load_map().get("kb_missing") is None


def test_update_subject_anchors_roundtrip(tagger: KBSubjectAutoTagger) -> None:
    (tagger._kb_path("kb_phy")).mkdir(parents=True)
    (tagger._kb_path("kb_phy") / "notes.md").write_text("物理力学", encoding="utf-8")
    tagger.update_subject_anchors("physics", "kb_phy")
    anchors = load_subject_anchors(tagger._storage)
    assert anchors["physics"] == [1.0, 0.0]
    # 增量更新（第二次）：与旧锚点平均，仍是 [1.0, 0.0]
    tagger.update_subject_anchors("physics", "kb_phy")
    anchors = load_subject_anchors(tagger._storage)
    assert anchors["physics"] == pytest.approx([1.0, 0.0], abs=1e-6)


def test_update_subject_anchors_empty_kb_noop(tagger: KBSubjectAutoTagger) -> None:
    tagger.update_subject_anchors("physics", "kb_missing")
    assert load_subject_anchors(tagger._storage) == {}


def test_cosine_similarity_basics() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine_similarity([1.0], [1.0, 2.0]) == 0.0  # 维度不一致


def test_get_kb_subject(tagger: KBSubjectAutoTagger) -> None:
    tagger.tag_kb("kb_phy", subject_hint="physics")
    assert tagger.get_kb_subject("kb_phy") == "physics"
    assert tagger.get_kb_subject("kb_unknown") == ""
