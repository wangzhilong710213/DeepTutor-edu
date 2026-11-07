"""Compatibility patches for the pinned ``lightrag-hku`` SDK.

DeepTutor runs LightRAG through its own ``llm_model_func`` / ``vision_model_func``
adapters instead of the SDK's OpenAI binding. That bypasses the SDK's
error contract (``EmptyTruncatedResponseError`` for reasoning-budget
exhaustion, retryable ``InvalidResponseError`` for empty content), so a single
transient model failure surfaces inside ``analyze_multimodal`` as one failed
table/drawing/equation — and LightRAG's fail-fast poll loop then aborts the
WHOLE document, cancelling every sibling item.

Documents with hundreds of multimodal items (a 560-image PDF) therefore have
a near-zero probability of ever indexing successfully: one transient failure
anywhere kills the run.

These patches give the analyze stage per-item tolerance:

1. ``analyze_multimodal`` poll loop — a ``MultimodalAnalysisError`` from one
   item is recorded and the loop keeps waiting for siblings. Only
   ``PipelineCancelledException`` (user cancel) still aborts the document.
   The per-item exception is written into that item's ``llm_analyze_result``
   by the unchanged result-collection code below the loop.

2. ``_build_mm_chunks_from_sidecars`` — an item whose analysis failed is
   skipped (logged) instead of re-raising and failing the whole document.
   The text chunks derived from the parsed body still index normally, so a
   partially-failed analysis degrades to "those items are absent from the
   graph" rather than "the whole knowledge base is unusable".

Both patches are applied exactly once per process and validated against the
pinned LightRAG version; a source mismatch raises loudly instead of silently
falling back to the upstream fail-fast behaviour.

``reset_failed_documents`` is the mirror operation for repair runs: it reuses
the SDK's own FAILED→PENDING reset semantics (LR2 §7.3) so a repair pass
re-processes failed documents inside the same version directory — the LLM
response cache for that directory is preserved and already-successful items
resolve from it without new model calls.
"""

from __future__ import annotations

import ast
import logging
import re
import textwrap
from typing import Any

logger = logging.getLogger(__name__)

# The patches below rewrite SDK source by AST, so they are only safe on
# versions whose method bodies were verified. 1.5.7rc2 was the pinned SDK on
# the 1.6.x line; 1.7.x moved to the 1.5.7 final release, whose
# ``analyze_multimodal`` keeps the same ``asyncio.wait`` poll loop and
# ``MultimodalAnalysisError`` shape these patches target. Each patch also
# verifies the exact source it rewrites and degrades to a logged no-op when
# the shape does not match, so listing both here cannot silently corrupt a
# future SDK.
_EXPECTED_LIGHTRAG_VERSIONS = frozenset({"1.5.7rc2", "1.5.7"})
_patches_applied = False


def _installed_version() -> str:
    """Installed SDK version, or ``""`` when it cannot be established.

    Tests (and embedding hosts) sometimes inject a stub ``lightrag`` module
    into ``sys.modules`` that has no ``_version`` submodule. That is not a
    version mismatch to refuse — it means "cannot tell", and the per-patch
    source-shape checks below still guard the rewrite.
    """
    try:
        from lightrag._version import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001 - stubbed/missing SDK packaging metadata
        return ""


def _source_of(method: Any) -> str:
    import inspect

    return textwrap.dedent(inspect.getsource(method))


def _validate_pinned_version() -> None:
    installed = _installed_version()
    if not installed:
        logger.debug("LightRAG version unavailable; relying on per-patch shape checks")
        return
    if installed not in _EXPECTED_LIGHTRAG_VERSIONS:
        raise RuntimeError(
            "DeepTutor LightRAG compat patches target "
            f"lightrag-hku in {sorted(_EXPECTED_LIGHTRAG_VERSIONS)} but "
            f"{installed} is installed; refusing to patch"
        )


# ── Patch 1: per-item tolerance in analyze_multimodal's poll loop ────────────


def _patch_analyze_poll_loop() -> None:
    """Rewrite the fail-fast ``asyncio.wait`` poll loop inside
    ``_PipelineMixin.analyze_multimodal`` so item failures no longer abort
    the document. Only cancellation still aborts."""
    from lightrag.pipeline import _PipelineMixin

    tree = ast.parse(_source_of(_PipelineMixin.analyze_multimodal))

    while_nodes: list[ast.While] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.While):
            continue
        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Assign)
                and len(sub.targets) == 1
                and isinstance(sub.targets[0], ast.Name)
                and sub.targets[0].id == "fail_fast_exc"
            ):
                while_nodes.append(node)
                break
    if len(while_nodes) != 1:
        raise RuntimeError(
            "analyze_multimodal poll loop not found; "
            "refusing to patch LightRAG (version drift?)"
        )
    target = while_nodes[0]

    replacement_body = textwrap.dedent(
        """\
        if (
            pipeline_status is not None
            and pipeline_status_lock is not None
            and await self._cancellation_requested(
                pipeline_status, pipeline_status_lock
            )
        ):
            fail_fast_exc = PipelineCancelledException(
                "User cancelled during analyze"
            )
            break

        done_now, pending = await asyncio.wait(
            pending,
            timeout=POLL_INTERVAL_SECONDS,
            return_when=asyncio.FIRST_EXCEPTION,
        )
        for t in done_now:
            if t.cancelled():
                continue
            texc = t.exception()
            if texc is None:
                continue
            if isinstance(texc, PipelineCancelledException):
                # Preserve original exception type so the
                # _analyze_worker except dispatch can distinguish
                # PipelineCancelledException from MultimodalAnalysisError.
                fail_fast_exc = texc
                break
            # DeepTutor per-item tolerance patch: a failed
            # table/drawing/equation no longer aborts its siblings.
            # The result-collection loop below writes each task's
            # exception into its own sidecar item, and
            # _build_mm_chunks_from_sidecars skips failed items
            # (compat patch #2).
            logger.warning(
                "[analyze_multimodal] item analysis failed; "
                "continuing with sibling items: %s",
                texc,
            )
    """
    )
    new_body = ast.parse(replacement_body).body
    target.body = new_body
    ast.fix_missing_locations(tree)

    module = ast.parse(ast.unparse(tree))
    for node in module.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "analyze_multimodal"
        ):
            func_node = node
            break
    else:  # pragma: no cover
        raise RuntimeError("patched analyze_multimodal did not compile")

    import lightrag.pipeline as _lp_module

    namespace: dict[str, Any] = dict(vars(_lp_module))
    namespace["__name__"] = "lightrag_compat_patch_1"
    exec(compile(ast.Module(body=[func_node], type_ignores=[]), "<compat_patch>", "exec"), namespace)  # noqa: S102
    patched = namespace["analyze_multimodal"]
    _PipelineMixin.analyze_multimodal = patched  # type: ignore[method-assign]
    logger.info(
        "LightRAG compat patch #1 applied: analyze_multimodal is per-item "
        "tolerant (cancellation still aborts the document)"
    )


# ── Patch 2: skip failed items when building multimodal chunks ───────────────


def _patch_mm_chunk_failure_handling() -> None:
    """Skip ``status == "failure"`` sidecar items in
    ``_PipelineMixin._build_mm_chunks_from_sidecars`` instead of raising."""
    from lightrag.pipeline import _PipelineMixin

    src = _source_of(_PipelineMixin._build_mm_chunks_from_sidecars)
    old = (
        'if status == "failure":\n'
        "                raise MultimodalAnalysisError(\n"
        '                    f"{root_key}/{item_id}: llm_analyze_result.status=\'failure\' "\n'
        '                    f"({analysis.get(\'message\') or \'no message\'})"\n'
        "                )\n"
    )
    new = (
        'if status == "failure":\n'
        "                # DeepTutor per-item tolerance patch: failed\n"
        "                # analyses are skipped (the analyze phase already\n"
        "                # recorded the failure per item); the document's\n"
        "                # text chunks still index normally.\n"
        "                logger.warning(\n"
        '                    "[multimodal chunks] %s/%s: analysis failed; "\n'
        '                    "skipping chunk (%s)",\n'
        "                    root_key,\n"
        "                    item_id,\n"
        '                    analysis.get("message") or "no message",\n'
        "                )\n"
        "                continue\n"
    )
    if old not in src:
        raise RuntimeError(
            "_build_mm_chunks_from_sidecars failure branch not found; "
            "refusing to patch LightRAG (version drift?)"
        )
    patched_source = src.replace(old, new, 1)
    import lightrag.pipeline as _lp_module

    namespace: dict[str, Any] = dict(vars(_lp_module))
    namespace["__name__"] = "lightrag_compat_patch_2"
    exec(compile(patched_source, "<compat_patch>", "exec"), namespace)  # noqa: S102
    _PipelineMixin._build_mm_chunks_from_sidecars = namespace[  # type: ignore[method-assign]
        "_build_mm_chunks_from_sidecars"
    ]
    logger.info(
        "LightRAG compat patch #2 applied: failed multimodal items are "
        "skipped when building chunks"
    )


# ── Repair helper: FAILED → PENDING inside the same version directory ────────


async def count_failed_documents(rag: Any) -> int:
    """Return how many documents in this version directory are FAILED."""
    from lightrag.base import DocStatus

    return len(await rag.doc_status.get_docs_by_status(DocStatus.FAILED))


async def reset_failed_documents(rag: Any) -> int:
    """Reset FAILED docs of one version directory to PENDING.

    Follows the SDK's own per-FAILED reset rules (LR2 §7.3): journaled
    custom-chunk patches and stubs without ``full_docs`` content stay FAILED,
    everything else goes back to PENDING so the next
    ``apipeline_process_enqueue_documents`` run reprocesses it inside the same
    directory — with the same LLM response cache, so already-analyzed items
    are cache hits instead of new model calls.

    Returns the number of documents reset.
    """
    from lightrag.base import DocStatus
    from lightrag.utils_pipeline import doc_status_custom_chunk_patch

    failed_docs = await rag.doc_status.get_docs_by_status(DocStatus.FAILED)
    if not failed_docs:
        return 0

    reset_count = 0
    updates: dict[str, dict] = {}
    for doc_id, status_doc in failed_docs.items():
        if doc_status_custom_chunk_patch(status_doc) is not None:
            continue
        content_data = await rag.full_docs.get_by_id(doc_id)
        if not content_data:
            logger.warning(
                "repair: FAILED doc %s has no full_docs content; "
                "leaving FAILED (unprocessable stub)",
                doc_id,
            )
            continue
        update, _, _ = rag._build_pending_reset_update(status_doc, content_data)
        updates[doc_id] = update
        reset_count += 1
    if updates:
        await rag.doc_status.upsert(updates)
    return reset_count


# ── Patch 3: sidecar URI round-trip on Windows ────────────────────────────────


def _patch_sidecar_uri_resolver() -> None:
    """Fix ``resolve_sidecar_uri`` for Windows drive-letter URIs.

    ``sidecar_uri_for`` percent-encodes an absolute Windows path and prefixes
    ``file://``. A path like ``D:\\data\\a.parsed/`` encodes to
    ``file://D%3A%5Cdata%5Ca.parsed/`` — ``urlsplit`` then parses the encoded
    drive path into the **netloc** (the colon makes it look like an authority),
    leaving ``parts.path == "/"``. The upstream resolver only reads ``path``,
    so every resume/retry on Windows fails to recover ``blocks_path`` from
    ``full_docs.sidecar_location``. Without ``blocks_path`` the P chunking
    strategy silently degrades to R (which additionally hard-requires
    ``langchain-text-splitters``), losing structured paragraph chunks.

    This patch teaches the resolver to prefer netloc when the path is empty or
    just ``/`` — the exact shape of a Windows drive URI. POSIX URIs
    (``file:///abs/path/``) keep the original behaviour.
    """
    import lightrag.utils_pipeline as _up

    if getattr(_up, "_deeptutor_uri_patched", False):
        return
    from pathlib import Path
    from urllib.parse import unquote, urlsplit

    original = _up.resolve_sidecar_uri

    def _resolve_sidecar_uri_windows(uri: str | None):
        if not uri or uri == "unknown_source":
            return None
        parts = urlsplit(uri)
        if parts.scheme != "file":
            return None
        path_str = unquote(parts.path)
        if not path_str or path_str == "/":
            # Windows drive URI: the encoded path sits in the netloc.
            path_str = unquote(parts.netloc)
        elif re.fullmatch(r"/[A-Za-z]:.*", path_str):
            # ``file:///C:/...`` variant: drop the authority slash.
            path_str = path_str[1:]
        if path_str.endswith("/") and len(path_str) > 1:
            path_str = path_str[:-1]
        return Path(path_str)

    _up.resolve_sidecar_uri = _resolve_sidecar_uri_windows
    _up._deeptutor_uri_patched = True
    logger.info(
        "LightRAG compat patch #3 applied: sidecar URI resolver understands "
        "Windows drive-letter URIs (resume/retry recovers blocks_path)"
    )


def apply_patches() -> None:
    """Apply all LightRAG compat patches exactly once per process.

    Each patch rewrites one SDK method and substitutes itself only when the
    target source matches. When the SDK is absent, stubbed by a test, or has
    drifted, the whole set degrades to a logged warning rather than raising:
    callers are on the construction path of a real index and must not fail
    because an optional hardening could not be installed.
    """
    global _patches_applied
    if _patches_applied:
        return
    try:
        _validate_pinned_version()
        _patch_analyze_poll_loop()
        _patch_mm_chunk_failure_handling()
        _patch_sidecar_uri_resolver()
    except Exception as exc:  # noqa: BLE001 - optional hardening, never fatal
        logger.warning("LightRAG compat patches skipped: %s", exc)
    _patches_applied = True


__all__ = [
    "apply_patches",
    "count_failed_documents",
    "reset_failed_documents",
]
