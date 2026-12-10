"""候选回退必须恢复同一次生成的源码、语音和播放器。

Ported from upstream v1.7.5 (commit 67d4add68, "fix: include image attachments
in video lessons") and adapted to this branch's v1.7.1 fallback semantics:

- v1.7.1 restores the last compiled bundle (``player.js``) from the retained
  good candidate, while the upstream test additionally expected ``Lesson.tsx``
  to be rewritten and per-attempt ``build`` resets. Those are later upstream
  improvements and are out of scope for this port, so the assertions below
  cover what v1.7.1 guarantees: the emitted payload returns to the good draft,
  the served page carries the good bundle, and the image attachment reaches
  the writer.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.agents.video_lesson import capability, lesson_writer, narration, runtime
from deeptutor.agents.video_lesson.lesson_writer import LessonDraft
from deeptutor.agents.video_lesson.narration import Clip
from deeptutor.core.context import Attachment, UnifiedContext
from deeptutor.runtime.stream_bus import StreamBus


@pytest.mark.asyncio
async def test_parse_failures_restore_previous_compiled_candidate(monkeypatch, tmp_path: Path):
    from deeptutor.services import path_service
    from deeptutor.services.llm import config as llm_config
    from deeptutor.services.model_selection import task_agent

    good = LessonDraft("原始标题", "原始摘要", "原始源码", "原始回复")
    # A later attempt that parses but then fails to compile.
    broken = LessonDraft("错误标题", "错误摘要", "错误源码", "错误回复")

    image = Attachment(type="image", base64="aW1hZ2U=", mime_type="image/png")

    class Writer:
        def __init__(self, **kwargs):
            pass

        def set_trace_callback(self, callback):
            pass

        def start(self, *, user_input, history, attachments):
            assert attachments == [image]

        def add_feedback(self, **kwargs):
            pass

        async def write(self, *, attempt):
            return good if attempt == 1 else broken

    async def prepare_runtime():
        return tmp_path

    async def fake_narrate(lines, language, cache):
        return {"s1": Clip("声音", 30, [(0, "声音")], b"fixture-audio")}

    build_calls = 0

    async def fake_build(lesson, bundle):
        nonlocal build_calls
        build_calls += 1
        if build_calls == 1:
            bundle.write_text("fixture bundle", encoding="utf-8")
            return runtime.BuildResult(True, "done", [], [{"frame": 59}])
        return runtime.BuildResult(False, "compile", ["boom"], [])

    captured = {}

    async def capture(stream, payload, **kwargs):
        captured.update(payload)

    monkeypatch.setattr(lesson_writer, "LessonWriterAgent", Writer)
    monkeypatch.setattr(runtime, "ensure_runtime", prepare_runtime)
    monkeypatch.setattr(runtime, "build_lesson", fake_build)
    monkeypatch.setattr(narration, "narrate", fake_narrate)
    monkeypatch.setattr(
        llm_config,
        "get_llm_config",
        lambda: SimpleNamespace(api_key="", base_url="", api_version="", model="fixture"),
    )
    monkeypatch.setattr(task_agent, "task_model_agent", lambda factory: None)
    monkeypatch.setattr(
        path_service,
        "get_path_service",
        lambda: SimpleNamespace(get_agent_dir=lambda name: tmp_path, user_data_dir=tmp_path),
    )
    monkeypatch.setattr(capability, "emit_capability_result", capture)
    monkeypatch.setattr(
        capability.VideoLessonCapability, "_layout_issues", lambda *args: ["collision"]
    )

    await capability.VideoLessonCapability().run(
        UnifiedContext(session_id="turn", user_message="问题", language="zh", attachments=[image]),
        StreamBus(),
    )

    # The payload reports the retained good candidate, not the last failure.
    assert captured["title"] == "原始标题"
    assert captured["code"]["content"] == "原始源码"
    assert captured["render"]["narrated"] is True
    # The served page must come from the good bundle retained before the failure.
    assert "fixture bundle" in (tmp_path / "turn" / "artifacts" / "lesson.html").read_text()
