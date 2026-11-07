"""Tests for narration script planning and timeline reconciliation.

The service itself needs PyAV + a live TTS provider, so these tests cover the
pure planning logic: script cleaning, the sentence cap, and how the timeline
reconciles speech that does not match the clip length. The regression these
guard is the "all sentences overlap into noise" bug: speech must never be
compressed past intelligibility to force it into a short video.
"""

from __future__ import annotations

from deeptutor.agents.math_animator.agents.narration_script_agent import (
    max_sentences_for,
)
from deeptutor.agents.math_animator.narration import (
    _FIT_TOLERANCE,
    _plan_timeline,
    normalise_sentences,
)


def test_normalise_sentences_splits_and_drops_blanks() -> None:
    assert normalise_sentences(
        ["第一步：认识凸透镜。第二句也是同一段！", "短", "   ", "第三步讲成像规律；还有这个"]
    ) == ["第一步：认识凸透镜。", "第二句也是同一段！", "第三步讲成像规律；", "还有这个"]


def test_normalise_sentences_handles_empty() -> None:
    assert normalise_sentences([]) == []
    assert normalise_sentences(["", "   "]) == []


def test_max_sentences_scales_with_clip_length() -> None:
    # ~4s per sentence: a 22s clip allows 5 lines, not 33.
    assert max_sentences_for(22.2) == 5
    assert max_sentences_for(60.0) == 15
    # Bounds: never fewer than 2, never more than 30.
    assert max_sentences_for(4.0) == 2
    assert max_sentences_for(600.0) == 30
    assert max_sentences_for(0.0) == 6


def test_plan_never_overlaps_sentences() -> None:
    """The core regression: consecutive sentences must not play over each other."""
    durations = [3.0, 12.6, 1.5, 2.9, 6.0, 7.8]
    plan, _target = _plan_timeline(durations, 22.2)

    for i in range(1, len(plan)):
        prev_start, prev_slot = plan[i - 1]
        this_start, _this_slot = plan[i]
        assert this_start >= prev_start + prev_slot - 1e-6, (
            f"sentence {i} starts before sentence {i - 1} finished"
        )


def test_short_speech_spreads_across_the_clip() -> None:
    plan, target = _plan_timeline([5.0] * 5, 112.0)

    assert target == 112.0
    assert all(abs(slot - 5.0) < 1e-6 for _start, slot in plan)
    starts = [start for start, _slot in plan]
    assert starts == sorted(starts)
    assert starts[0] > 0.0 and starts[-1] > 70.0


def test_mild_overrun_is_absorbed_without_extending() -> None:
    # 1.2x the clip: within tolerance, so speed up slightly and stay in place.
    plan, target = _plan_timeline([6.0] * 4, 20.0)  # 24s speech vs 20s clip

    assert target == 20.0
    assert sum(slot for _start, slot in plan) <= 20.0 + 1e-6
    # Still sequential.
    for i in range(1, len(plan)):
        assert plan[i][0] >= plan[i - 1][0] + plan[i - 1][1] - 1e-6


def test_heavy_overrun_extends_the_clip_instead_of_overlapping() -> None:
    """The actual production bug: 192s of speech for a 22s clip.

    Compressing that far would be unintelligible, so the clip must grow to fit
    the speech at natural speed, with sentences strictly sequential.
    """
    durations = [3.0, 12.6, 1.5, 2.9, 6.0, 7.8, 2.5, 10.7, 7.6, 2.3, 13.4]
    speech_total = sum(durations)
    video_duration = 22.2

    assert speech_total / video_duration > _FIT_TOLERANCE

    plan, target = _plan_timeline(durations, video_duration)

    # The clip is extended to fit the speech, not the other way round.
    assert target > video_duration
    assert target >= speech_total
    # Every sentence plays at natural speed (no compression).
    assert [slot for _start, slot in plan] == [round(d, 3) for d in durations]
    # And they are strictly sequential — no overlap means no "noise".
    for i in range(1, len(plan)):
        assert plan[i][0] >= plan[i - 1][0] + plan[i - 1][1] - 1e-6


def test_plan_handles_unknown_clip_length() -> None:
    plan, target = _plan_timeline([3.0, 4.0], 0.0)

    assert target == 7.0
    assert plan == [(0.0, 3.0), (3.0, 4.0)]


def test_plan_handles_no_sentences() -> None:
    plan, target = _plan_timeline([], 10.0)

    assert plan == []
    assert target == 10.0


def test_plan_falls_back_to_even_slots_for_silent_tts() -> None:
    plan, target = _plan_timeline([0.0, 0.0, 0.0], 30.0)

    assert target == 30.0
    assert all(abs(slot - 10.0) < 1e-6 for _start, slot in plan)
