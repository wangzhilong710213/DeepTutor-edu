"""LightRAG parser that consumes frozen DeepTutor ingress bundles."""

from __future__ import annotations

import hashlib
from pathlib import Path
import time

from lightrag.parser.base import BaseParser

from .ingress import IngressError, _open_for_long_path, load_verified_bundle
from .sidecar import build_ir


# ── Windows MAX_PATH patch ────────────────────────────────────────────────────
# LightRAG's sidecar writer uses shutil.copyfile() which calls open(dst, 'wb')
# internally. On Windows, plain open() hits the 260-char MAX_PATH limit and
# raises FileNotFoundError even when the parent directory exists. Our ingress
# layer already has _open_for_long_path() (\\?\ prefix workaround) for bundle
# operations, but the sidecar writer is in the third-party lightrag SDK and
# cannot be modified directly. We monkey-patch it at import time so that asset
# materialization during LightRAG parsing also survives long paths.


def _patch_lightrag_sidecar_for_long_paths() -> None:
    """Replace ``shutil.copyfile`` in ``lightrag.sidecar.writer`` with a
    long-path-aware variant that delegates file opens to
    :func:`_open_for_long_path`.

    Only the *destination* side needs the patch — source files are read from
    the bundle (path length ~248 chars in the worst case observed), well within
    MAX_PATH. The target path under ``__parsed__/<name>.parsed/<name>.blocks.assets/``
    can exceed 260 chars when the document name is long (Chinese characters) and
    the KB lives deep in the user directory tree.
    """
    import shutil as _orig_shutil

    def _longpath_copyfile(
        src: str | Path, dst: str | Path, *, follow_symlinks: bool = True
    ) -> None:
        if not follow_symlinks:
            raise NotImplementedError(
                "follow_symlinks=False is not supported by the long-path copy"
            )
        src_p = Path(src)
        dst_p = Path(dst)
        with _open_for_long_path(src_p, "rb") as fsrc, _open_for_long_path(
            dst_p, "xb"
        ) as fdst:
            _orig_shutil.copyfileobj(fsrc, fdst, length=1024 * 1024)

    try:
        from lightrag.sidecar import writer as _sw  # type: ignore[attr-defined]

        _sw.shutil.copyfile = _longpath_copyfile  # type: ignore[attr-defined]
    except ImportError:
        # lightrag not installed — nothing to patch
        pass


_patch_lightrag_sidecar_for_long_paths()
del _patch_lightrag_sidecar_for_long_paths


class DeepTutorParser(BaseParser):
    """Third-party parser registered as ``deeptutor`` in LightRAG rc2."""

    engine_name = "deeptutor"

    async def parse(self, ctx):
        from lightrag.constants import (
            FULL_DOCS_FORMAT_LIGHTRAG,
            FULL_DOCS_FORMAT_RAW,
        )
        from lightrag.parser.base import ParseResult
        from lightrag.sidecar.writer import write_sidecar
        from lightrag.utils import strip_control_characters
        from lightrag.utils_pipeline import make_lightrag_doc_content, sidecar_uri_for

        resolved = ctx.resolve(self.engine_name)
        source = resolved.source_path
        if source.is_symlink() or not source.is_file():
            raise IngressError(f"Frozen ingress source is not an ordinary file: {source}")
        manifest, bundle = load_verified_bundle(Path(ctx.rag.working_dir), resolved.document_name)

        digest = hashlib.sha256()
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        source_record = manifest.get("source")
        if not isinstance(source_record, dict) or digest.hexdigest() != source_record.get("sha256"):
            raise IngressError(f"Frozen source digest mismatch: {resolved.document_name}")

        markdown_record = manifest["markdown"]
        markdown = strip_control_characters(
            (bundle / markdown_record["path"]).read_text(encoding="utf-8")
        )
        if manifest.get("blocks") is None:
            if not markdown.strip():
                raise IngressError(f"Frozen RAW document is empty: {resolved.document_name}")
            await ctx.rag._persist_parsed_full_docs(
                ctx.doc_id,
                {
                    "content": markdown,
                    "file_path": ctx.file_path,
                    "parse_format": FULL_DOCS_FORMAT_RAW,
                    "parse_engine": self.engine_name,
                    "update_time": int(time.time()),
                },
            )
            await ctx.archive_source(str(source))
            return ParseResult(
                doc_id=ctx.doc_id,
                file_path=ctx.file_path,
                parse_format=FULL_DOCS_FORMAT_RAW,
                content=markdown,
                parse_engine=self.engine_name,
            )

        ir = build_ir(manifest, bundle)
        parsed_data = write_sidecar(
            ir,
            parsed_dir=resolved.parsed_dir,
            doc_id=ctx.doc_id,
            engine=self.engine_name,
        )
        await ctx.rag._persist_parsed_full_docs(
            ctx.doc_id,
            {
                "content": make_lightrag_doc_content(parsed_data["content"]),
                "file_path": ctx.file_path,
                "parse_format": FULL_DOCS_FORMAT_LIGHTRAG,
                "sidecar_location": sidecar_uri_for(resolved.parsed_dir),
                "parse_engine": self.engine_name,
                "update_time": int(time.time()),
            },
        )
        await ctx.archive_source(str(source))
        return ParseResult(
            doc_id=ctx.doc_id,
            file_path=ctx.file_path,
            parse_format=FULL_DOCS_FORMAT_LIGHTRAG,
            content=parsed_data["content"],
            blocks_path=parsed_data["blocks_path"],
            parse_engine=self.engine_name,
        )


__all__ = ["DeepTutorParser"]
