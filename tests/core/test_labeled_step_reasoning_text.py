"""Tests that ``LabeledStepResult.reasoning_text`` accumulates the thinking
channel text (dedicated ``reasoning_content`` deltas + inline think prelude
body) so capabilities like ``deep_question`` can fall back to extracting a
quiz JSON from the reasoning stream when the content channel is empty (C2
fix for reasoning models that write the answer into their thinking
channel)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.runtime.agentic.labeled_step import run_labeled_step
from deeptutor.runtime.stream_bus import StreamBus


def _chunk(content: str | None = None, tool_calls: Any = None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=content, tool_calls=tool_calls))],
        usage=None,
    )


def _reasoning_chunk(reasoning_text: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content=None,
                    tool_calls=None,
                    reasoning_content=reasoning_text,
                )
            )
        ],
        usage=None,
    )


class _ScriptedClient:
    def __init__(self, scripts: list[list[SimpleNamespace]]) -> None:
        self._scripts = list(scripts)

        class _Completions:
            def __init__(self, parent: _ScriptedClient) -> None:
                self.parent = parent

            async def create(self, **kwargs: Any):
                if not self.parent._scripts:
                    raise RuntimeError("scripted client exhausted")
                chunks = self.parent._scripts.pop(0)

                async def _async_stream():
                    for c in chunks:
                        yield c

                return _async_stream()

        class _Chat:
            def __init__(self, parent: _ScriptedClient) -> None:
                self.completions = _Completions(parent)

        self.chat = _Chat(self)


_ALLOWED = ("FINISH", "TOOL", "THINK")


async def _run(chunks: list[SimpleNamespace], *, allowed=_ALLOWED):
    client = _ScriptedClient([chunks])
    bus = StreamBus()
    iter_meta = {"label": "Reasoning", "trace_id": "iter-1"}

    async def _do():
        result = await run_labeled_step(
            client=client,
            model="x",
            messages=[{"role": "user", "content": "hi"}],
            completion_kwargs={},
            tool_schemas=None,
            allowed_labels=allowed,
            final_labels=frozenset({"FINISH"}),
            tool_label="TOOL",
            stream=bus,
            source="test",
            stage="test",
            iter_meta=iter_meta,
            binding="openai",
        )
        await bus.close()
        return result

    return await _do()


@pytest.mark.asyncio
async def test_reasoning_content_channel_accumulated_in_reasoning_text() -> None:
    """Dedicated ``reasoning_content`` deltas must land in
    ``result.reasoning_text`` even when the content channel is empty
    (the C2 trigger case: model writes the whole quiz JSON in thinking)."""
    quiz_json = '{"question_type": "choice", "question": "Q", "correct_answer": "B"}'
    result = await _run(
        [
            _reasoning_chunk("let me design a question "),
            _reasoning_chunk(quiz_json),
            # No content chunk at all — the model put everything in reasoning.
        ]
    )

    # Content channel is empty; protocol falls through to UNKNOWN.
    assert result.text == ""
    # But the reasoning text carries the JSON, which the question pipeline
    # can fall back to parsing.
    assert result.reasoning_text == "let me design a question " + quiz_json
    assert quiz_json in result.reasoning_text


@pytest.mark.asyncio
async def test_reasoning_text_empty_when_no_thinking() -> None:
    """A clean FINISH with no reasoning channel leaves reasoning_text as an
    empty string (the default) so callers can use truthiness checks."""
    result = await _run(
        [
            _chunk("``FINISH``\nDirect answer."),
        ]
    )
    assert result.label == "FINISH"
    assert result.text == "Direct answer."
    assert result.reasoning_text == ""


@pytest.mark.asyncio
async def test_reasoning_and_content_both_populated() -> None:
    """When the model uses both the reasoning channel AND the content
    channel, reasoning_text holds only the thinking and text holds only
    the post-label body — they do not cross-contaminate."""
    result = await _run(
        [
            _reasoning_chunk("hidden reasoning trace"),
            _chunk("``FINISH``\nThe public answer."),
        ]
    )
    assert result.text == "The public answer."
    assert "hidden reasoning trace" in result.reasoning_text
    assert "The public answer" not in result.reasoning_text
    assert "hidden reasoning trace" not in result.text
