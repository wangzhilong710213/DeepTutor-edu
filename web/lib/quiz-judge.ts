import { wsUrl } from "@/lib/api";
import type { AssessmentResult } from "@/lib/notebook-api";

export interface QuizJudgeImage {
  /** Base64 of the freshly-picked image (no ``data:`` prefix). */
  base64: string | null;
  /** AttachmentStore URL for a previously persisted image. */
  url: string | null;
  filename: string;
  mime_type: string;
}

export interface QuizJudgeRequest {
  question: string;
  question_type: string;
  options: Record<string, string> | null;
  correct_answer: string;
  explanation: string;
  user_answer: string;
  /** Multi-image list — backend builds a multimodal user message from this. */
  user_answer_images: QuizJudgeImage[];
  language: string;
}

/**
 * The machine-readable verdict the LLM judge emits in a trailing fenced-JSON
 * block. Distinct from the free-text prose it also returns: this is what the
 * notebook's structured columns (``result`` / ``confidence``) consume.
 */
export interface QuizJudgeStructured {
  verdict: AssessmentResult;
  confidence: number | null;
}

export interface QuizJudgeHandle {
  close: () => void;
  cancel: () => void;
}

export interface QuizJudgeHandlers {
  onStart?: () => void;
  onChunk: (chunk: string) => void;
  /**
   * ``finalText`` is the accumulated prose; ``structured`` is the parsed
   * verdict (``{verdict, confidence}``). Older backends that don't send a
   * ``structured`` frame degrade to ``{verdict: "ungraded", confidence:
   * null}`` — callers that only care about the prose can ignore the second
   * arg entirely.
   */
  onDone: (finalText: string, structured?: QuizJudgeStructured) => void;
  onError: (message: string) => void;
}

export function startQuizJudge(
  payload: QuizJudgeRequest,
  handlers: QuizJudgeHandlers,
): QuizJudgeHandle {
  const ws = new WebSocket(wsUrl("/ws/questions/judge"));
  let buffer = "";
  let finished = false;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;

  const clearIdleTimer = () => {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = undefined;
  };

  const armIdleTimer = () => {
    clearIdleTimer();
    idleTimer = setTimeout(() => {
      finalize("error", "AI judge timed out. Please try again.");
    }, 2 * 60_000);
  };

  const finalize = (
    kind: "done" | "error",
    structuredOrMessage?: QuizJudgeStructured | string,
  ) => {
    if (finished) return;
    finished = true;
    clearIdleTimer();
    if (kind === "done") {
      const structured: QuizJudgeStructured =
        structuredOrMessage && typeof structuredOrMessage === "object"
          ? structuredOrMessage
          : { verdict: "ungraded", confidence: null };
      handlers.onDone(buffer, structured);
    } else {
      const message =
        typeof structuredOrMessage === "string"
          ? structuredOrMessage
          : "AI judge failed.";
      handlers.onError(message);
    }
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  };

  ws.onopen = () => {
    armIdleTimer();
    try {
      ws.send(JSON.stringify(payload));
    } catch (err) {
      finalize("error", err instanceof Error ? err.message : String(err));
    }
  };

  ws.onmessage = (ev) => {
    armIdleTimer();
    let frame: {
      type?: string;
      content?: string;
      structured?: { verdict?: string; confidence?: number | null };
    };
    try {
      frame = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (frame.type === "started") {
      handlers.onStart?.();
      return;
    }
    if (frame.type === "text" && typeof frame.content === "string") {
      buffer += frame.content;
      handlers.onChunk(frame.content);
      return;
    }
    if (frame.type === "done") {
      const structured: QuizJudgeStructured = {
        verdict:
          frame.structured?.verdict === "correct" ||
          frame.structured?.verdict === "partial" ||
          frame.structured?.verdict === "incorrect"
            ? frame.structured.verdict
            : "ungraded",
        confidence:
          typeof frame.structured?.confidence === "number" &&
          !Number.isNaN(frame.structured.confidence)
            ? frame.structured.confidence
            : null,
      };
      finalize("done", structured);
      return;
    }
    if (frame.type === "error") {
      finalize("error", frame.content || "AI judge failed.");
    }
  };

  ws.onerror = () => {
    finalize("error", "AI judge connection error.");
  };

  ws.onclose = () => {
    if (!finished) {
      finalize("error", "AI judge connection closed unexpectedly.");
    }
  };

  return {
    close: () => {
      if (!finished) {
        finished = true;
      }
      clearIdleTimer();
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    },
    cancel: () => finalize("error", "AI judgment stopped."),
  };
}

export function readFileAsBase64(
  file: File,
): Promise<{ base64: string; mime: string; name: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result;
      if (typeof result !== "string") {
        reject(new Error("Failed to read file"));
        return;
      }
      const comma = result.indexOf(",");
      const base64 = comma >= 0 ? result.slice(comma + 1) : result;
      resolve({
        base64,
        mime: file.type || "image/png",
        name: file.name || "answer.png",
      });
    };
    reader.onerror = () =>
      reject(reader.error ?? new Error("Failed to read file"));
    reader.readAsDataURL(file);
  });
}
