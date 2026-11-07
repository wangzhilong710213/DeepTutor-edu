"""Edu API 共享依赖：认证、教师角色校验、统一响应、服务单例。"""

from __future__ import annotations

from dataclasses import dataclass
import functools
from typing import Any, Awaitable, Callable, TypeVar

from fastapi import Depends, HTTPException
from fastapi import status as http_status

from deeptutor.api.routers.auth import require_auth
from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.auth import TokenPayload

F = TypeVar("F", bound=Callable[..., Awaitable[Any]])


# ── 统一响应格式 ───────────────────────────────────────────────────────────


def ok(data: Any) -> dict[str, Any]:
    """Success envelope: {"ok": true, "data": ..., "error": null}."""
    return {"ok": True, "data": data, "error": None}


def error_body(code: str, message: str) -> dict[str, Any]:
    """Error envelope payload for HTTPException details."""
    return {"code": code, "message": message}


def edu_endpoint(fn: F) -> F:
    """Wrap a route handler: PermissionError → 403, ValueError → 400.

    functools.wraps keeps the original signature so FastAPI's dependency
    injection still resolves through the wrapper.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except PermissionError as exc:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail=error_body("permission_denied", str(exc)),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail=error_body("bad_request", str(exc)),
            ) from exc

    return wrapper  # type: ignore[return-value]


# ── 角色校验 ───────────────────────────────────────────────────────────────


def require_teacher(payload: TokenPayload | None = Depends(require_auth)) -> TokenPayload | None:
    """JWT 认证（与现有 require_auth 一致）+ edu 教师角色校验。

    - auth 关闭时 ``payload is None``（本地单用户模式，与现有 API 行为一致）；
    - admin 放行（管理特权，可按任意教师 uid 操作时需显式传入）；
    - 普通用户必须存在 TeacherProfile 档案（教师注册表），否则 403。
    """
    if payload is None or payload.role == "admin":
        return payload
    from deeptutor.edu.db import EduDB

    if EduDB().get_teacher_profile(payload.user_id) is None:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail=error_body(
                "not_a_teacher",
                f"User {payload.user_id!r} has no teacher profile",
            ),
        )
    return payload


def effective_uid(payload: TokenPayload | None) -> str:
    """The acting uid: request user, or the local admin in single-user mode."""
    if payload is not None:
        return payload.user_id
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID

    return LOCAL_ADMIN_ID


# ── 服务组（惰性单例，跨请求复用；EduDB 每次操作独立连接，天然线程安全）──


@dataclass(frozen=True, slots=True)
class EduServices:
    """All teacher-domain services an edu route may need."""

    edu_db: Any
    storage: Any
    resolver: Any
    class_manager: Any
    data_service: Any
    mastery_analyzer: Any
    error_analyzer: Any
    learning_analyzer: Any
    knowledge_analyzer: Any
    advice_generator: Any
    exporter: Any
    iae_queue: Any
    link_manager: Any
    dispatcher: Any
    scheduler: Any


_services: EduServices | None = None
_reconcile_started = False


def _kick_off_kb_grant_reconcile() -> None:
    """Backfill class-KB grants once per process (legacy enrollments).

    Repairs grants written before ``owner_uid`` existed so already-enrolled
    students see the class KB without re-joining. Daemon thread: never block
    request serving on data repair.
    """
    global _reconcile_started
    if _reconcile_started:
        return
    _reconcile_started = True
    import logging
    import threading

    def _run() -> None:
        try:
            written = _services.class_manager.reconcile_kb_grants()
            if written:
                logging.getLogger(__name__).info(
                    "Class-KB grant reconcile backfilled %d grant(s)", written
                )
        except Exception:
            logging.getLogger(__name__).warning(
                "Class-KB grant reconcile failed", exc_info=True
            )

    threading.Thread(target=_run, name="edu-kb-grant-reconcile", daemon=True).start()


def get_edu_services() -> EduServices:
    """Return the shared edu service group (built once per process)."""
    global _services
    if _services is None:
        from deeptutor.edu.db import EduDB
        from deeptutor.edu.parent.link_manager import ParentLinkManager
        from deeptutor.edu.parent.report_dispatcher import ReportDispatcher
        from deeptutor.edu.parent.scheduler import ReportScheduler
        from deeptutor.edu.storage import EduStorage
        from deeptutor.edu.teacher.analytics.error_analyzer import ErrorPatternAnalyzer
        from deeptutor.edu.teacher.analytics.learning_analyzer import LearningAnalyzer
        from deeptutor.edu.teacher.analytics.mastery_analyzer import ClassMasteryAnalyzer
        from deeptutor.edu.teacher.class_manager import ClassManager
        from deeptutor.edu.teacher.iae_queue import IAEQueue
        from deeptutor.edu.teacher.report.advice_generator import TeachingAdviceGenerator
        from deeptutor.edu.teacher.report.exporter import ReportExporter
        from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
        from deeptutor.edu.workspace_resolver import WorkspaceResolver

        storage = EduStorage()
        edu_db = EduDB(storage=storage)
        resolver = WorkspaceResolver(base_data_dir=get_runtime_data_root())
        data_service = WorkspaceDataService(
            edu_db=edu_db, resolver=resolver, storage=storage
        )
        class_manager = ClassManager(edu_db=edu_db, storage=storage, resolver=resolver)
        learning_analyzer = LearningAnalyzer(
            edu_db=edu_db, resolver=resolver
        )
        # F10：知识点归并学情分析（LLM 自动抽取知识点 + 四类分析结果）
        from deeptutor.edu.teacher.analytics.knowledge_analysis import KnowledgeAnalyzer
        from deeptutor.edu.teacher.analytics.learning_source import LearningSource

        knowledge_analyzer = KnowledgeAnalyzer(
            edu_db=edu_db,
            source=LearningSource(resolver, data_root=get_runtime_data_root()),
            resolver=resolver,
        )
        dispatcher = ReportDispatcher(
            edu_db=edu_db, resolver=resolver, storage=storage, data_service=data_service
        )
        _services = EduServices(
            edu_db=edu_db,
            storage=storage,
            resolver=resolver,
            class_manager=class_manager,
            data_service=data_service,
            mastery_analyzer=ClassMasteryAnalyzer(),
            error_analyzer=ErrorPatternAnalyzer(),
            learning_analyzer=learning_analyzer,
            knowledge_analyzer=knowledge_analyzer,
            advice_generator=TeachingAdviceGenerator(),
            exporter=ReportExporter(edu_db=edu_db, storage=storage, svc=data_service),
            iae_queue=IAEQueue(edu_db=edu_db, storage=storage),
            link_manager=ParentLinkManager(edu_db=edu_db, storage=storage),
            dispatcher=dispatcher,
            scheduler=ReportScheduler(edu_db=edu_db, storage=storage, dispatcher=dispatcher),
        )
        _kick_off_kb_grant_reconcile()
    return _services


__all__ = [
    "EduServices",
    "edu_endpoint",
    "effective_uid",
    "error_body",
    "get_edu_services",
    "ok",
    "require_teacher",
]
