"""Narration script stage for math animator.

Produces the spoken script that the TTS layer reads aloud. This is kept
separate from ``ConceptAnalysisAgent.narrative_steps`` on purpose: those steps
are *director notes* for building the animation ("show the ray diagram, pause
here"), whereas narration must be natural speech a teacher would say out loud.

The script is length-budgeted against the rendered clip so the speech can
finish inside the video — a cap derived from the video duration keeps a chatty
model from producing minutes of audio for a twenty-second animation.
"""

from __future__ import annotations

import json
import math

from deeptutor.agents.base_agent import BaseAgent
from deeptutor.core.trace import build_trace_metadata, new_call_id

from ..models import ConceptAnalysis, NarrationScript
from ..utils import extract_json_object

# Roughly how long one spoken sentence takes. Used only to derive the sentence
# cap; the real durations come from the TTS provider at synthesis time.
_SECONDS_PER_SENTENCE = 4.0


def max_sentences_for(duration_seconds: float) -> int:
    """Sentence cap for a clip of ``duration_seconds``.

    Keeps a sensible floor/ceiling so a very short clip still gets a line of
    narration and a very long one does not produce an essay.
    """
    if duration_seconds <= 0:
        return 6
    return max(2, min(int(math.floor(duration_seconds / _SECONDS_PER_SENTENCE)), 30))


class NarrationScriptAgent(BaseAgent):
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        api_version: str | None = None,
        language: str = "zh",
    ) -> None:
        super().__init__(
            module_name="math_animator",
            agent_name="narration_script_agent",
            api_key=api_key,
            base_url=base_url,
            api_version=api_version,
            language=language,
        )

    async def process(
        self,
        *,
        user_input: str,
        analysis: ConceptAnalysis,
        video_duration: float,
    ) -> NarrationScript:
        system_prompt = self.get_prompt("system")
        user_template = self.get_prompt("user_template")
        if not system_prompt or not user_template:
            raise ValueError("NarrationScriptAgent prompts are not configured.")

        cap = max_sentences_for(video_duration)
        user_prompt = user_template.format(
            user_input=user_input.strip(),
            analysis_json=json.dumps(analysis.model_dump(), ensure_ascii=False, indent=2),
            video_duration=f"{video_duration:.1f}",
            max_sentences=cap,
        )
        _chunks: list[str] = []
        async for _c in self.stream_llm(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            response_format={"type": "json_object"},
            stage="narration_script",
            trace_meta=build_trace_metadata(
                call_id=new_call_id("math-narration-script"),
                phase="narration_script",
                label="Narration script",
                call_kind="math_narration_script",
                trace_role="write",
                trace_kind="llm_output",
            ),
        ):
            _chunks.append(_c)
        response = "".join(_chunks)
        script = NarrationScript.model_validate(extract_json_object(response))
        # Enforce the cap locally too: a model that ignores the instruction
        # must not resurrect the overrun problem.
        script.sentences = [s for s in script.sentences if s.strip()][:cap]
        return script


__all__ = ["NarrationScriptAgent", "max_sentences_for"]
