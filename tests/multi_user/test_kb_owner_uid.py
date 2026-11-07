"""Edu class-KB sharing: a grant entry's ``owner_uid`` decides WHERE to read.

The edu teacher domain shares a class knowledge base by writing a grant entry
that carries ``owner_uid`` — the KB physically lives in the *teacher's*
workspace, not the admin's. The read side must honour that field on all three
paths (resolve by name, resolve by prefixed id, and the visibility listing);
otherwise the grant exists but the learner resolves an empty admin directory.

These cases are the regression net for that merge: they fail if
``_grant_item_base_dir`` is dropped and the code falls back to the historical
"everything admin-owned" assumption.
"""

from __future__ import annotations

import json
from pathlib import Path

from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.multi_user.knowledge_access import (
    list_visible_knowledge_bases,
    resolve_kb,
    resolve_kb_manifest,
)


def _make_kb(manager: KnowledgeBaseManager, name: str, *files: str) -> None:
    """Register a KB and stage documents into it, as an upload would."""
    raw = Path(manager.base_dir) / name / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for filename in files:
        (raw / filename).write_bytes(b"x" * 512)
    manager.register_knowledge_base(name, description=f"test KB {name}")


def _grant(uid: str, name: str, *, owner_uid: str | None) -> None:
    from deeptutor.multi_user.grants import load_grant, save_grant

    grant = load_grant(uid)
    entry: dict[str, object] = {"name": name, "resource_id": f"admin:kb:{name}"}
    if owner_uid is not None:
        entry["owner_uid"] = owner_uid
    grant["knowledge_bases"] = [*(grant.get("knowledge_bases") or []), entry]
    save_grant(uid, grant)


def _seed_accounts(seed_user) -> tuple[str, str]:
    """Create the teacher + learner records the grant writer insists on."""
    teacher = seed_user("teacher_math", role="user")
    learner = seed_user("student_9", role="user")
    return str(teacher["id"]), str(learner["id"])


def test_grant_owner_uid_resolves_kb_in_owner_workspace(
    mu_isolated_root, as_user, seed_user
) -> None:
    """The KB lives in the teacher's workspace; the learner must read it there."""
    teacher_id, learner_id = _seed_accounts(seed_user)
    teacher_dir = mu_isolated_root / "data" / "users" / teacher_id / "knowledge_bases"
    teacher_dir.mkdir(parents=True, exist_ok=True)
    _make_kb(KnowledgeBaseManager(base_dir=str(teacher_dir)), "class-kb", "lesson.pdf")

    # A same-named decoy in the admin workspace must NOT be picked up.
    admin_dir = mu_isolated_root / "data" / "knowledge_bases"
    admin_dir.mkdir(parents=True, exist_ok=True)
    _make_kb(KnowledgeBaseManager(base_dir=str(admin_dir)), "class-kb", "decoy.pdf")

    _grant(learner_id, "class-kb", owner_uid=teacher_id)

    with as_user(learner_id, role="user", username="student_9"):
        resource = resolve_kb("admin:kb:class-kb")
        assert resource.base_dir == teacher_dir.resolve()
        assert resource.assigned is True and resource.read_only is True

        manifest = resolve_kb_manifest("admin:kb:class-kb")
        assert manifest is not None
        assert [d.name for d in manifest.documents] == ["lesson.pdf"]


def test_grant_without_owner_uid_keeps_admin_workspace(
    mu_isolated_root, as_user, seed_user
) -> None:
    """Entries without ``owner_uid`` keep the historical admin meaning."""
    _, learner_id = _seed_accounts(seed_user)
    admin_dir = mu_isolated_root / "data" / "knowledge_bases"
    admin_dir.mkdir(parents=True, exist_ok=True)
    _make_kb(KnowledgeBaseManager(base_dir=str(admin_dir)), "legacy-kb", "legacy.pdf")

    _grant(learner_id, "legacy-kb", owner_uid=None)

    with as_user(learner_id, role="user", username="student_9"):
        resource = resolve_kb("legacy-kb")
        assert resource.base_dir == admin_dir.resolve()


def test_visibility_availability_uses_holder_workspace(
    mu_isolated_root, as_user, seed_user
) -> None:
    """``available`` must reflect the owner's workspace, not a fixed admin one."""
    teacher_id, learner_id = _seed_accounts(seed_user)
    teacher_dir = mu_isolated_root / "data" / "users" / teacher_id / "knowledge_bases"
    teacher_dir.mkdir(parents=True, exist_ok=True)
    _make_kb(KnowledgeBaseManager(base_dir=str(teacher_dir)), "class-kb", "lesson.pdf")

    _grant(learner_id, "class-kb", owner_uid=teacher_id)

    with as_user(learner_id, role="user", username="student_9"):
        rows = {item["name"]: item for item in list_visible_knowledge_bases()}
        assert "class-kb" in rows
        assert rows["class-kb"]["available"] is True

    # Removing the KB from the owner's workspace flips availability off while
    # leaving the grant in place (that is the "needs reindex" state).
    import shutil

    shutil.rmtree(teacher_dir / "class-kb")
    with as_user(learner_id, role="user", username="student_9"):
        rows = {item["name"]: item for item in list_visible_knowledge_bases()}
        assert rows["class-kb"]["available"] is False


def test_ungranted_admin_kb_still_rejected(mu_isolated_root, as_user, seed_user) -> None:
    """The owner lookup must not widen access: a non-granted KB stays 403."""
    from deeptutor.core.errors import AccessError
    import pytest

    _, learner_id = _seed_accounts(seed_user)
    admin_dir = mu_isolated_root / "data" / "knowledge_bases"
    admin_dir.mkdir(parents=True, exist_ok=True)
    _make_kb(KnowledgeBaseManager(base_dir=str(admin_dir)), "secret-kb", "s.pdf")

    with as_user(learner_id, role="user", username="student_9"):
        with pytest.raises(AccessError):
            resolve_kb("admin:kb:secret-kb")
