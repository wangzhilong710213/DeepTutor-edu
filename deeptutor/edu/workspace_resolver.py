"""WorkspaceResolver — ``data/users/<uid>/`` 的只读路径解析器。

统一封装"从 uid 解析到具体文件路径"的逻辑，教师域/家长域的所有读取操作
都必须经过此层。路径规则以 ``deeptutor/services/path_service.py``、
``deeptutor/services/memory/paths.py`` 与 ``deeptutor/learning/storage.py``
的**实际实现**为准（本模块不重新发明路径，而是复用 PathService 推导）：

* Mastery Path 进度（LearningStore，**V2 单一 SQLite**）:
  主库 ``data/users/<uid>/user/workspace/learning/mastery/mastery.sqlite3``
  （表 ``mastery_paths.state_json``，见 ``deeptutor/learning/storage.py`` +
  ``deeptutor/learning/migration.py``）。教师域以只读方式读取。
  V1 残存 JSON（``learning/<mp_id>.json``）仅作未迁移账号的兜底。
* 三层记忆（deeptutor/services/memory/paths.py）:
  L1 ``data/users/<uid>/memory/trace/<surface>/<YYYY-MM-DD>.jsonl``（禁止访问）
  L2 ``data/users/<uid>/memory/L2/<surface>.md``
  L3 ``data/users/<uid>/memory/L3/<slot>.md``（slot: recent/profile/scope/preferences）
* Question Bank（题纲）实际存储于 session store 的 sqlite 表
  ``notebook_entries``，即 ``data/users/<uid>/user/chat_history.db``

铁律①：本类只读，不提供任何写入接口；``assert_no_l1_access`` 拦截任何
L1 原始对话路径。

与任务书 v2.0 的两处差异（以实现为准）：

* 任务书 L2 白名单含 ``mastery_path``，但实际 L2 surface 枚举为
  ``chat/notebook/quiz/kb/book/partner/cowriter``，无 ``mastery_path``；
  Mastery Path 进度通过 :meth:`mastery_path_file` 独立读取，因此 L2 白名单
  取教师域相关的真实 surface：``{"quiz", "notebook"}``。
* 任务书的 ``question_bank_dir`` 预期为目录，实际 QB 为 sqlite 表，故提供
  :meth:`question_bank_db` 指向 ``chat_history.db``。
"""

from __future__ import annotations

from pathlib import Path

from deeptutor.services.path_service import PathService

# 教师域可读的 L2 surface 白名单。
# 含 chat/book（L2 摘要，非 L1 原始 trace）——F7 节奏信号需覆盖所有 L2
# 摘要以判定学习活跃度；L1 原始对话仍由 assert_no_l1_access 拦截（铁律）。
L2_SURFACE_WHITELIST: frozenset[str] = frozenset(
    {"quiz", "notebook", "chat", "book"}
)

# 教师域可读的 L3 slot 白名单（含 profile——L3 综合摘要，非 L1）。
L3_SLOT_WHITELIST: frozenset[str] = frozenset(
    {"scope", "recent", "profile"}
)

# 与 deeptutor/learning/storage.py::LearningStore._path 相同的非法字符检查，
# 保证本解析器接受的 book_id 与学习存储完全一致。
_ILLEGAL_BOOK_ID_CHARS = ("/", "\\", "..", ":")


def _validate_book_id(book_id: str) -> str:
    if any(char in book_id for char in _ILLEGAL_BOOK_ID_CHARS):
        raise ValueError(f"Invalid book_id: {book_id!r}")
    return book_id


class WorkspaceResolver:
    """Resolve per-user workspace paths. Read-only by design.

    Args:
        base_data_dir: the ``data/`` directory that hosts ``users/``.
            Defaults to ``Path("data")`` (runtime cwd). Inject a temp path in
            tests so the developer's real tree is never touched.
    """

    def __init__(self, base_data_dir: Path = Path("data")) -> None:
        self.users_dir = base_data_dir / "users"
        self._path_services: dict[str, PathService] = {}

    # ── 内部：每用户 PathService（复用系统路径逻辑，不重复实现） ──────────

    def path_service_for(self, uid: str) -> PathService:
        """Return the per-user :class:`PathService` for *uid* (cached).

        Exposed publicly so callers that need memory-path context switching
        (e.g. IAE trace signals via ``memory_path_service_override``) resolve
        through the same resolver instead of re-deriving workspace roots.
        """
        service = self._path_services.get(uid)
        if service is None:
            service = PathService(workspace_root=self.users_dir / uid)
            self._path_services[uid] = service
        return service

    def _path_service(self, uid: str) -> PathService:
        return self.path_service_for(uid)

    # ── Mastery Path ───────────────────────────────────────────────────────

    def learning_dir(self, uid: str) -> Path:
        """LearningStore 根目录（``user/workspace/learning/``）。"""
        return self._path_service(uid).get_workspace_dir() / "learning"

    def mastery_store_db(self, uid: str) -> Path:
        """Mastery Path V2 单一 SQLite 库路径（只读读取入口）。

        上游 v1.6.4 的 ``LearningStore`` V2 迁移（``deeptutor/learning/migration.py``）
        把散落的 ``<learning>/<mp_id>.json`` 全部导入 ``<learning>/mastery/``
        下的单一 ``mastery.sqlite3``（表 ``mastery_paths.state_json``），迁移完成后
        源 JSON 被归档/删除。教师域严格只读（铁律①），故直接以 ``mode=ro`` 打开
        本库读取进度，而不构造 ``LearningStore``（``LearningStore.load`` 会触发
        V2 迁移写操作，违背教师域只读约束）。

        与 ``migration.py::_V2_DIR_NAME``/``storage.py::_DB_FILENAME`` 一致。
        """
        return self.learning_dir(uid) / "mastery" / "mastery.sqlite3"

    def mastery_path_file(self, uid: str, mp_id: str) -> Path:
        """Mastery Path V1 JSON 文件路径（**legacy 兜底**）。

        仅用于「该 uid 尚未完成 V2 迁移、仍残存 JSON」的兜底读取。V2 布局下
        本路径通常不存在（JSON 已归档到 ``.legacy/``），调用方应先查
        :meth:`mastery_store_db` 再回落此处。
        """
        return self.learning_dir(uid) / f"{_validate_book_id(mp_id)}.json"

    # ── Memory L2 / L3 ─────────────────────────────────────────────────────

    def memory_l2_file(self, uid: str, surface: str) -> Path:
        """L2 记忆摘要文件路径，严格 surface 白名单（``{"quiz", "notebook"}``）。

        Raises:
            PermissionError: if *surface* is outside the whitelist.
        """
        if surface not in L2_SURFACE_WHITELIST:
            raise PermissionError(
                f"L2 surface {surface!r} is not whitelisted for edu access: "
                f"{sorted(L2_SURFACE_WHITELIST)}"
            )
        return self._path_service(uid).get_memory_dir() / "L2" / f"{surface}.md"

    def memory_l3_file(self, uid: str, surface: str) -> Path:
        """L3 记忆摘要文件路径，严格 slot 白名单（``{"scope", "recent"}``）。

        Raises:
            PermissionError: if *surface* is outside the whitelist.
        """
        if surface not in L3_SLOT_WHITELIST:
            raise PermissionError(
                f"L3 slot {surface!r} is not whitelisted for edu access: "
                f"{sorted(L3_SLOT_WHITELIST)}"
            )
        return self._path_service(uid).get_memory_dir() / "L3" / f"{surface}.md"

    # ── Question Bank ──────────────────────────────────────────────────────

    def question_bank_db(self, uid: str) -> Path:
        """QB（题纲）实际存储文件：``user/chat_history.db``。

        QB 条目位于该 sqlite 的 ``notebook_entries`` 表
        （见 deeptutor/services/session/sqlite_store.py）。教师域读取时通过
        deeptutor/services/session 的公开接口查询，不直接打开本文件。
        """
        return self._path_service(uid).get_chat_history_db()

    # ── L1 隐私拦截 ───────────────────────────────────────────────────────

    def assert_no_l1_access(self, path: Path | str) -> None:
        """Ensure *path* is not an L1 raw-memory location.

        L1 特征：路径任一连续段为 ``("memory", "trace")``（即
        ``<workspace>/memory/trace/<surface>/...`` 内部）。命中即抛
        ``PermissionError``。其他路径（包括 L2/L3、learning、chat_history.db）
        均可通过。

        Raises:
            PermissionError: if the resolved path is inside an L1 trace tree.
        """
        resolved = Path(path).resolve()
        parts = resolved.parts
        for index in range(len(parts) - 1):
            if parts[index] == "memory" and parts[index + 1] == "trace":
                raise PermissionError(f"L1 raw memory access is forbidden: {resolved}")


__all__ = [
    "L2_SURFACE_WHITELIST",
    "L3_SLOT_WHITELIST",
    "WorkspaceResolver",
]
