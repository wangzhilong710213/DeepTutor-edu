"""F2/F5 验收测试：attribution_reader（IAE 归因结果读取器）。

覆盖：
- iter_attribution_lines 按 student_uid / class_id / subject_id / since_ts 过滤
- attributed_subjects 聚合学科集合
- subject_scores_for / top_subject_scores 真实权重（缺失返回 None/空）
- 损坏行跳过不中断流
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.edu.iae.attribution_reader import (
    attributed_subjects,
    iter_attribution_lines,
    subject_scores_for,
    top_subject_scores,
)
from deeptutor.edu.storage import EduStorage


@pytest.fixture
def storage(tmp_path: Path) -> EduStorage:
    return EduStorage(system_root=tmp_path)


def _seed(storage: EduStorage, entries: list[dict]) -> None:
    for entry in entries:
        storage.append_attribution(entry)


def test_iter_filters_by_student_and_class(storage: EduStorage) -> None:
    _seed(
        storage,
        [
            {"student_uid": "u1", "class_id": "c_math", "subject_id": "math", "created_at": 1},
            {"student_uid": "u1", "class_id": "c_phy", "subject_id": "physics", "created_at": 2},
            {"student_uid": "u2", "class_id": "c_math", "subject_id": "math", "created_at": 3},
        ],
    )
    got = list(iter_attribution_lines(storage, student_uid="u1", class_id="c_math"))
    assert len(got) == 1
    assert got[0]["subject_id"] == "math"


def test_iter_subject_filter(storage: EduStorage) -> None:
    _seed(
        storage,
        [
            {"student_uid": "u1", "class_id": "c", "subject_id": "math", "subject_scores": {"math": 0.9}, "created_at": 1},
            {"student_uid": "u1", "class_id": "c", "subject_id": "physics", "subject_scores": {"physics": 0.9}, "created_at": 2},
        ],
    )
    got = list(iter_attribution_lines(storage, student_uid="u1", class_id="c", subject_id="math"))
    assert [g["subject_id"] for g in got] == ["math"]


def test_iter_since_ts(storage: EduStorage) -> None:
    _seed(
        storage,
        [
            {"student_uid": "u1", "class_id": "c", "subject_id": "math", "created_at": 100},
            {"student_uid": "u1", "class_id": "c", "subject_id": "math", "created_at": 200},
        ],
    )
    got = list(iter_attribution_lines(storage, student_uid="u1", class_id="c", since_ts=150))
    assert [g["created_at"] for g in got] == [200]


def test_iter_skips_corrupt_lines(storage: EduStorage) -> None:
    _seed(storage, [{"student_uid": "u1", "class_id": "c", "subject_id": "math", "created_at": 1}])
    # 手动追加一个损坏行（append_attribution 不校验，模拟历史脏数据）
    with storage.attribution_index_file.open("a", encoding="utf-8") as fh:
        fh.write("{ not valid json }\n")
    got = list(iter_attribution_lines(storage, student_uid="u1", class_id="c"))
    assert len(got) == 1  # 损坏行被跳过，不中断


def test_attributed_subjects(storage: EduStorage) -> None:
    _seed(
        storage,
        [
            {"student_uid": "u1", "class_id": "c", "subject_id": "math", "subject_scores": {"math": 0.8, "physics": 0.2}, "created_at": 1},
        ],
    )
    assert attributed_subjects(storage, student_uid="u1", class_id="c") == {"math", "physics"}
    # 无归因 → 空集
    assert attributed_subjects(storage, student_uid="u_unknown", class_id="c") == set()


def test_subject_scores_for_average(storage: EduStorage) -> None:
    _seed(
        storage,
        [
            {"student_uid": "u1", "class_id": "c", "subject_id": "math", "subject_scores": {"math": 0.8}, "created_at": 1},
            {"student_uid": "u1", "class_id": "c", "subject_id": "math", "subject_scores": {"math": 0.6}, "created_at": 2},
        ],
    )
    assert subject_scores_for(storage, student_uid="u1", class_id="c", subject_id="math") == pytest.approx(0.7)
    # 该生无该学科归因 → None
    assert subject_scores_for(storage, student_uid="u1", class_id="c", subject_id="chemistry") is None


def test_top_subject_scores(storage: EduStorage) -> None:
    _seed(
        storage,
        [
            {"student_uid": "u1", "class_id": "c", "subject_scores": {"math": 0.8, "physics": 0.4}, "created_at": 1},
        ],
    )
    scores = top_subject_scores(storage, student_uid="u1", class_id="c")
    assert scores["math"] == pytest.approx(0.8)
    assert scores["physics"] == pytest.approx(0.4)
    # 无归因 → 空 dict
    assert top_subject_scores(storage, student_uid="u_none", class_id="c") == {}
