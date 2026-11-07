"""Edu API deps 单元测试：教师角色校验与统一响应/异常映射。"""

from __future__ import annotations

from typing import Any

import pytest

try:
    from fastapi import HTTPException
except Exception:  # pragma: no cover
    HTTPException = None

pytestmark = pytest.mark.skipif(HTTPException is None, reason="fastapi not installed")

from deeptutor.api.edu.deps import edu_endpoint, error_body, ok, require_teacher
from deeptutor.services.auth import TokenPayload


class _StubEduDB:
    def __init__(self, profile_exists: bool) -> None:
        self.profile_exists = profile_exists

    def get_teacher_profile(self, teacher_uid: str) -> object | None:
        return {"teacher_uid": teacher_uid} if self.profile_exists else None


@pytest.fixture
def stub_db(monkeypatch: pytest.MonkeyPatch) -> None:
    import deeptutor.edu.db as db_module

    def _install(profile_exists: bool) -> None:
        monkeypatch.setattr(db_module, "EduDB", lambda: _StubEduDB(profile_exists))

    yield _install


def test_require_teacher_with_profile(stub_db) -> None:
    stub_db(profile_exists=True)
    payload = TokenPayload(username="t1", role="user", user_id="u_t1")
    result = require_teacher(payload)
    assert result is payload


def test_require_teacher_without_profile_403(stub_db) -> None:
    """普通用户无教师档案 → 403（角色校验）。"""
    stub_db(profile_exists=False)
    payload = TokenPayload(username="t1", role="user", user_id="u_t1")
    with pytest.raises(HTTPException) as excinfo:
        require_teacher(payload)
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail["code"] == "not_a_teacher"


def test_require_teacher_admin_passthrough(stub_db) -> None:
    stub_db(profile_exists=False)  # admin 无需档案
    payload = TokenPayload(username="admin", role="admin", user_id="u_admin")
    assert require_teacher(payload) is payload


def test_require_teacher_auth_disabled_returns_none(stub_db) -> None:
    stub_db(profile_exists=False)
    assert require_teacher(None) is None  # 本地单用户模式（与现有 API 一致）


def test_ok_and_error_envelope_shapes() -> None:
    assert ok({"a": 1}) == {"ok": True, "data": {"a": 1}, "error": None}
    assert error_body("permission_denied", "nope") == {
        "code": "permission_denied",
        "message": "nope",
    }


@pytest.mark.asyncio
async def test_edu_endpoint_maps_permission_error_to_403() -> None:
    @edu_endpoint
    async def handler() -> dict[str, Any]:
        raise PermissionError("cross-class access")

    with pytest.raises(HTTPException) as excinfo:
        await handler()
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail["code"] == "permission_denied"


@pytest.mark.asyncio
async def test_edu_endpoint_maps_value_error_to_400() -> None:
    @edu_endpoint
    async def handler() -> dict[str, Any]:
        raise ValueError("bad input")

    with pytest.raises(HTTPException) as excinfo:
        await handler()
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail["code"] == "bad_request"


@pytest.mark.asyncio
async def test_edu_endpoint_passthrough_success() -> None:
    @edu_endpoint
    async def handler() -> dict[str, Any]:
        return ok("done")

    assert await handler() == ok("done")
