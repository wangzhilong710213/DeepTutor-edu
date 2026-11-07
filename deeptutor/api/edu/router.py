"""Edu 路由汇总 —— 由 app 工厂以 ``prefix=/api/edu`` 注入。"""

from __future__ import annotations

from fastapi import APIRouter

from deeptutor.api.edu import analytics, classes, iae, parents, reports

edu_router = APIRouter()
edu_router.include_router(classes.router)
edu_router.include_router(analytics.router)
edu_router.include_router(reports.router)
edu_router.include_router(iae.router)
edu_router.include_router(parents.router)

__all__ = ["edu_router"]
