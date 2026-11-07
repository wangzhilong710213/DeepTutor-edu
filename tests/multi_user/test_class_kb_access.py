"""Class-KB grants with ``owner_uid`` resolve to the owner's workspace.

The edu class-KB lives in the *teacher's* per-user workspace, so its grant
entries carry ``owner_uid``; ``resolve_kb`` / ``list_visible_knowledge_bases``
must read them from the owner's directory — not the admin workspace the
bare ``admin:kb:`` prefix historically meant. Entries without ``owner_uid``
keep that historical meaning (backwards compatibility).
"""

from __future__ import annotations

import json
from pathlib import Path

from deeptutor.knowledge.manager import KnowledgeBaseManager


def _make_kb(manager: KnowledgeBaseManager, name: str, *files: str) -> None:
    """Register a KB and stage documents into it, as an upload would."""
    raw = Path(manager.base_dir) / name / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for filename in files:
        (raw / filename).write_bytes(b"x" * 512)
    manager.register_knowledge_base(name, description=f"test KB {name}")


def _grant_kb(mu_isolated_root, uid: str, entry: dict) -> None:
    from deeptutor.multi_user import grants

    grants.GRANTS_DIR = mu_isolated_root / "data" / "system" / "grants"
    path = grants.GRANTS_DIR / f"{uid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    grant = grants.empty_grant(uid)
    grant["knowledge_bases"] = [entry]
    path.write_text(json.dumps(grant), encoding="utf-8")


def test_owner_uid_grant_resolves_to_owner_workspace(mu_isolated_root, as_user) -> None:
    """A class-KB grant with ``owner_uid`` resolves into the teacher's KB root."""
    from deeptutor.multi_user.knowledge_access import (
        list_visible_knowledge_bases,
        resolve_kb,
    )

    teacher_root = mu_isolated_root / "data" / "users" / "u_teacher"
    _make_kb(KnowledgeBaseManager(base_dir=str(teacher_root / "knowledge_bases")), "kb_math_abc", "lesson.pdf")

    _grant_kb(
        mu_isolated_root,
        "u_student",
        {
            "name": "kb_math_abc",
            "resource_id": "admin:kb:kb_math_abc",
            "read_only": True,
            "owner_uid": "u_teacher",
        },
    )

    with as_user("u_student", role="user"):
        resource = resolve_kb("admin:kb:kb_math_abc")
        assert resource.read_only is True
        assert resource.assigned is True
        assert resource.base_dir == teacher_root.resolve() / "knowledge_bases"

        # Bare-name reference (how the web client asks for files) resolves too.
        bare = resolve_kb("kb_math_abc")
        assert bare.id == "admin:kb:kb_math_abc"
        assert bare.base_dir == resource.base_dir

        items = list_visible_knowledge_bases()
        assert len(items) == 1
        assert items[0]["id"] == "admin:kb:kb_math_abc"
        assert items[0]["available"] is True
        assert items[0]["read_only"] is True


def test_owner_uid_grant_missing_from_owner_workspace_marks_unavailable(
    mu_isolated_root, as_user
) -> None:
    """``available`` reflects the owner's workspace, not the admin's."""
    from deeptutor.multi_user.knowledge_access import list_visible_knowledge_bases

    # No such KB anywhere: the owner workspace has no knowledge_bases dir at all.
    _grant_kb(
        mu_isolated_root,
        "u_student",
        {
            "name": "kb_ghost",
            "resource_id": "admin:kb:kb_ghost",
            "read_only": True,
            "owner_uid": "u_teacher",
        },
    )

    with as_user("u_student", role="user"):
        items = list_visible_knowledge_bases()
        assert len(items) == 1
        assert items[0]["available"] is False


def test_legacy_grant_without_owner_uid_still_resolves_to_admin_workspace(
    mu_isolated_root, as_user
) -> None:
    """Entries without ``owner_uid`` keep the historical admin-workspace meaning."""
    from deeptutor.multi_user.knowledge_access import (
        admin_kb_base_dir,
        admin_kb_manager,
        resolve_kb,
    )

    _make_kb(admin_kb_manager(), "admin-kb", "secret.pdf")

    _grant_kb(
        mu_isolated_root,
        "u_student",
        {"name": "admin-kb", "resource_id": "admin:kb:admin-kb", "read_only": True},
    )

    with as_user("u_student", role="user"):
        resource = resolve_kb("admin-kb")
        assert resource.base_dir == admin_kb_base_dir()
        assert resource.read_only is True
