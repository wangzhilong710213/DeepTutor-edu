"""Router-level tests for admin edu-role binding (teacher/parent).

Mounts the real auth router on a throwaway FastAPI app (same fixture pattern
as test_profile_router.py). ``mu_isolated_root`` redirects ``SYSTEM_ROOT``,
so the bare ``EduDB()`` used inside the endpoints resolves to tmp_path —
no extra storage wiring needed.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.edu.db import EduDB


def _auth(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


@pytest.fixture
def admin_client(mu_isolated_root, monkeypatch):
    """TestClient over the auth router; alice=admin, bob=user, carol=user."""
    import deeptutor.api.routers.auth as auth_router
    from deeptutor.multi_user.identity import save_user
    from deeptutor.services.auth import TokenPayload

    alice = save_user("alice", "$2b$12$placeholder", role="admin")
    bob = save_user("bob", "$2b$12$placeholder", role="user")
    carol = save_user("carol", "$2b$12$placeholder", role="user")

    tokens = {
        "admin-token": TokenPayload(username="alice", role="admin", user_id=alice["id"]),
        "user-token": TokenPayload(username="bob", role="user", user_id=bob["id"]),
    }
    monkeypatch.setattr(auth_router, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth_router, "POCKETBASE_ENABLED", False)
    monkeypatch.setattr(auth_router, "decode_token", lambda token: tokens.get(token))

    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/auth")
    return TestClient(app), {"alice": alice, "bob": bob, "carol": carol}


def test_create_user_with_teacher_role(admin_client):
    client, users = admin_client
    response = client.post(
        "/api/auth/users",
        headers=_auth("admin-token"),
        json={"username": "dave", "password": "password123", "edu_role": "teacher"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["edu_role"] == "teacher"

    profile = EduDB().get_teacher_profile(body["user_id"])
    assert profile is not None
    assert profile.display_name == "dave"
    assert profile.subjects == []

    listing = client.get("/api/auth/users", headers=_auth("admin-token")).json()
    dave = next(item for item in listing if item["username"] == "dave")
    assert dave["edu_role"] == "teacher"


def test_create_user_with_parent_role(admin_client):
    client, _ = admin_client
    response = client.post(
        "/api/auth/users",
        headers=_auth("admin-token"),
        json={"username": "eve", "password": "password123", "edu_role": "parent"},
    )
    assert response.status_code == 201
    assert response.json()["edu_role"] == "parent"
    assert EduDB().get_parent_profile(response.json()["user_id"]) is not None
    assert EduDB().get_edu_role(response.json()["user_id"]) == "parent"


def test_create_user_without_edu_role(admin_client):
    client, _ = admin_client
    response = client.post(
        "/api/auth/users",
        headers=_auth("admin-token"),
        json={"username": "frank", "password": "password123"},
    )
    assert response.status_code == 201
    assert response.json()["edu_role"] == ""
    assert EduDB().get_edu_role(response.json()["user_id"]) is None


def test_create_user_with_invalid_edu_role(admin_client):
    client, _ = admin_client
    response = client.post(
        "/api/auth/users",
        headers=_auth("admin-token"),
        json={"username": "gina", "password": "password123", "edu_role": "student"},
    )
    assert response.status_code == 422


def test_update_edu_role_switches_exclusively(admin_client):
    client, users = admin_client
    bob_id = users["bob"]["id"]

    response = client.put(
        "/api/auth/users/bob/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": "teacher"},
    )
    assert response.status_code == 200
    assert EduDB().get_edu_role(bob_id) == "teacher"

    response = client.put(
        "/api/auth/users/bob/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": "parent"},
    )
    assert response.status_code == 200
    assert EduDB().get_teacher_profile(bob_id) is None  # 互斥切换
    assert EduDB().get_parent_profile(bob_id) is not None


def test_unbind_edu_role(admin_client):
    client, users = admin_client
    bob_id = users["bob"]["id"]
    client.put(
        "/api/auth/users/bob/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": "teacher"},
    )
    response = client.put(
        "/api/auth/users/bob/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": None},
    )
    assert response.status_code == 200
    assert response.json()["edu_role"] is None
    assert EduDB().get_teacher_profile(bob_id) is None
    assert EduDB().get_parent_profile(bob_id) is None


def test_update_edu_role_unknown_user_404(admin_client):
    client, _ = admin_client
    response = client.put(
        "/api/auth/users/ghost/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": "teacher"},
    )
    assert response.status_code == 404


def test_update_edu_role_on_admin_400(admin_client):
    client, _ = admin_client
    response = client.put(
        "/api/auth/users/alice/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": "teacher"},
    )
    assert response.status_code == 400


def test_update_edu_role_requires_admin(admin_client):
    client, _ = admin_client
    response = client.put(
        "/api/auth/users/bob/edu-role",
        headers=_auth("user-token"),
        json={"edu_role": "teacher"},
    )
    assert response.status_code == 403


def test_delete_user_cleans_edu_profiles(admin_client):
    client, users = admin_client
    bob_id = users["bob"]["id"]
    client.put(
        "/api/auth/users/bob/edu-role",
        headers=_auth("admin-token"),
        json={"edu_role": "teacher"},
    )
    response = client.delete("/api/auth/users/bob", headers=_auth("admin-token"))
    assert response.status_code == 200
    assert EduDB().get_teacher_profile(bob_id) is None
    assert EduDB().get_parent_profile(bob_id) is None


def test_public_register_ignores_edu_role(mu_isolated_root, monkeypatch):
    """公共 /register（空库 bootstrap）忽略 edu_role：首用户恒 admin 且无档案。"""
    import deeptutor.api.routers.auth as auth_router

    monkeypatch.setattr(auth_router, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth_router, "POCKETBASE_ENABLED", False)
    monkeypatch.setattr(auth_router, "decode_token", lambda token: None)

    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/auth")
    client = TestClient(app)

    response = client.post(
        "/api/auth/register",
        json={"username": "firstadmin", "password": "password123", "edu_role": "teacher"},
    )
    assert response.status_code == 201
    # 首用户为 admin；admin 不持 edu 档案
    from deeptutor.multi_user.identity import load_users

    record = load_users()["firstadmin"]
    assert record["role"] == "admin"
    assert EduDB().get_edu_role(record["id"]) is None
