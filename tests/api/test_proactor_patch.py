"""Proactor pipe-churn patch tests (Windows)."""

from __future__ import annotations

import sys

import pytest

from deeptutor.api.main import patch_proactor_call_connection_lost


def test_patch_applies_idempotently() -> None:
    """The patch installs once and is idempotent on repeat calls."""
    first = patch_proactor_call_connection_lost()
    second = patch_proactor_call_connection_lost()
    if sys.platform == "win32":
        assert first is True
        assert second is True
    else:  # Non-Windows: no-op by design
        assert first is False
        assert second is False


def test_patch_swallows_callback_exceptions() -> None:
    """A raising callback no longer propagates through the loop handler."""
    if sys.platform != "win32":
        pytest.skip("Windows-only Proactor behavior")
    from asyncio import proactor_events

    transport = proactor_events._ProactorBasePipeTransport
    assert getattr(transport, "_deeptutor_proactor_patched", False), "patch not installed"

    original = transport._call_connection_lost
    # Replace with an implementation that always raises, then confirm the
    # patched method swallows it.
    def _boom(self, exc: BaseException | None) -> None:  # pragma: no cover
        raise ConnectionResetError("pipe reset")

    transport._call_connection_lost = _boom
    try:
        # Reset the installed marker so the patch re-wraps the (now broken)
        # implementation.
        transport._deeptutor_proactor_patched = False
        patch_proactor_call_connection_lost()
        instance = object.__new__(transport)
        # Give the instance enough state that __del__ won't crash on GC.
        instance._sock = None
        instance._base = None
        # Must not raise: the patched wrapper catches everything.
        transport._call_connection_lost(instance, ConnectionResetError("pipe reset"))
    finally:
        transport._call_connection_lost = original
