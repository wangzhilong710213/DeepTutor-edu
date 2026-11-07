"""Edu API 路由测试（API-01/02 验收）。

- 路由注册：edu_router 含任务书清单中的全部路径（/docs 可见前提）
- 统一响应格式 {ok, data, error}
- 角色校验：无教师档案 → 403；跨班级 → 403
- 报表 generate 立即返回 task_id（异步），export 返回 attachment zip
"""

from __future__ import annotations

import io
from pathlib import Path
import time
import zipfile

import pytest

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover
    FastAPI = None
    TestClient = None

pytestmark = pytest.mark.skipif(FastAPI is None, reason="fastapi not installed")

if FastAPI is not None and TestClient is not None:
    from deeptutor.api.edu.router import edu_router
    from deeptutor.services.auth import TokenPayload


class _StubKBManager:
    def __init__(self) -> None:
        self.registered: list[str] = []

    def get_kb_entry(self, name: str) -> dict | None:
        return None

    def register_knowledge_base(self, name: str, description: str = "", set_default: bool = False) -> None:
        self.registered.append(name)


class _ServicesStub:
    """Attribute-access stub over a services dict."""

    def __init__(self, services: dict) -> None:
        object.__setattr__(self, "_services", services)

    def __getattr__(self, name: str) -> object:
        return self._services[name]


def _build_services(tmp_path: Path) -> dict:
    """Real edu services rooted under tmp_path (no real data/ touched)."""
    from deeptutor.edu.db import EduDB
    from deeptutor.edu.parent.link_manager import ParentLinkManager
    from deeptutor.edu.parent.report_dispatcher import ReportDispatcher
    from deeptutor.edu.parent.scheduler import ReportScheduler
    from deeptutor.edu.storage import EduStorage
    from deeptutor.edu.teacher.analytics.error_analyzer import ErrorPatternAnalyzer
    from deeptutor.edu.teacher.analytics.mastery_analyzer import ClassMasteryAnalyzer
    from deeptutor.edu.teacher.class_manager import ClassManager
    from deeptutor.edu.teacher.iae_queue import IAEQueue
    from deeptutor.edu.teacher.report.advice_generator import TeachingAdviceGenerator
    from deeptutor.edu.teacher.report.exporter import ReportExporter
    from deeptutor.edu.teacher.workspace_data_service import WorkspaceDataService
    from deeptutor.edu.workspace_resolver import WorkspaceResolver

    storage = EduStorage(system_root=tmp_path)
    edu_db = EduDB(storage=storage)
    resolver = WorkspaceResolver(base_data_dir=tmp_path)
    data_service = WorkspaceDataService(edu_db=edu_db, resolver=resolver, storage=storage)

    async def fake_llm(prompt: str, **kwargs: object) -> str:
        return '[{"type":"概念不清","description":"定义域偏差","count":1}]'

    sent: list[tuple[str, str, str]] = []

    async def fake_send(channel: str, chat_id: str, content: str) -> None:
        sent.append((channel, chat_id, content))

    dispatcher = ReportDispatcher(
        edu_db=edu_db,
        resolver=resolver,
        storage=storage,
        data_service=data_service,
        send_fn=fake_send,
    )
    services = {
        "edu_db": edu_db,
        "storage": storage,
        "resolver": resolver,
        "class_manager": ClassManager(
            edu_db=edu_db,
            storage=storage,
            kb_manager=_StubKBManager(),
            # 必须注入 kb_base_dir：否则 _ensure_class_kb 会落到真实
            # data/knowledge_bases 产生孤儿 KB（2026-08-19 事故，见
            # docs/edu-extension-session-summary.md §9）。
            kb_base_dir=str(tmp_path / "kb_fixture"),
        ),
        "data_service": data_service,
        "mastery_analyzer": ClassMasteryAnalyzer(),
        "error_analyzer": ErrorPatternAnalyzer(llm_complete=fake_llm),
        "advice_generator": TeachingAdviceGenerator(llm_complete=fake_llm),
        "exporter": ReportExporter(edu_db=edu_db, storage=storage, svc=data_service),
        "iae_queue": IAEQueue(edu_db=edu_db, storage=storage),
        "link_manager": ParentLinkManager(edu_db=edu_db, storage=storage),
        "dispatcher": dispatcher,
        "scheduler": ReportScheduler(edu_db=edu_db, storage=storage, dispatcher=dispatcher),
        "sent": sent,
    }
    # 防御断言：测试内 ClassManager 必须隔离 KB 根目录，任何未来新增
    # 构造点漏配 kb_base_dir 都会立刻失败（而不是污染真实 data/）。
    assert services["class_manager"]._kb_base_dir is not None, (
        "ClassManager 测试构造必须注入 kb_base_dir（隔离真实 KB 根）"
    )
    edu_db.create_teacher_profile("u_t1", "张老师", ["math"])
    return services


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Client + real tmp-rooted services, with auth deps overridden.

    FastAPI 在路由装饰时即捕获 ``Depends(require_teacher)`` 的函数对象，
    因此用官方 ``dependency_overrides`` 机制替换（monkeypatch 模块属性无效）。
    """
    if FastAPI is None or TestClient is None:  # pragma: no cover
        raise RuntimeError("fastapi is not installed")
    services = _build_services(tmp_path)
    stub = _ServicesStub(services)

    # 路由模块在 import 时已把 get_edu_services 绑定进命名空间，逐个打桩。
    for module_name in ("classes", "analytics", "reports", "iae", "parents"):
        module = __import__(f"deeptutor.api.edu.{module_name}", fromlist=["x"])
        monkeypatch.setattr(module, "get_edu_services", lambda: stub)

    app = FastAPI()
    app.include_router(edu_router, prefix="/api/edu", tags=["edu"])

    # join / CSV 导入现在会写 multi_user grant（班级 KB 授权）。把 grant
    # 存储与身份校验重定向到 tmp，避免污染真实 data/system/grants。
    import deeptutor.multi_user.grants as grants_module

    grants_dir = tmp_path / "grants"
    grants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(grants_module, "GRANTS_DIR", grants_dir)
    monkeypatch.setattr(
        grants_module,
        "get_user_by_id",
        lambda user_id: (user_id, {"id": user_id, "role": "user"}) if user_id else None,
    )

    from deeptutor.api.edu.deps import require_teacher
    from deeptutor.api.routers.auth import require_auth

    def _teacher():
        return TokenPayload(username="t1", role="user", user_id="u_t1")

    app.dependency_overrides[require_auth] = _teacher
    app.dependency_overrides[require_teacher] = _teacher

    return {
        "client": TestClient(app),
        "services": services,
        "app": app,
        "tmp_path": tmp_path,
    }


def _flatten_paths(router) -> set[str]:
    """Collect APIRoute paths, descending through nested include_router entries."""
    paths: set[str] = set()
    for route in router.routes:
        if hasattr(route, "original_router"):  # 新版 Starlette _IncludedRouter
            paths |= _flatten_paths(route.original_router)
        elif hasattr(route, "routes"):  # 直接嵌套的 APIRouter
            paths |= _flatten_paths(route)
        elif hasattr(route, "path"):
            paths.add(route.path)
    return paths


def test_router_contains_all_documented_paths() -> None:
    """验收：所有路由在 /docs（Swagger）中可见的前提 —— 路径注册齐全。"""
    paths = _flatten_paths(edu_router)
    expected = {
        "/classes",
        "/classes/{class_id}",
        "/classes/{class_id}/students",
        "/classes/{class_id}/students/{uid}",
        "/classes/{class_id}/invite-code",
        "/classes/join",
        "/classes/{class_id}/mastery-paths",
        "/classes/{class_id}/analytics/mastery",
        "/classes/{class_id}/analytics/errors",
        "/classes/{class_id}/analytics/load",
        "/classes/{class_id}/analytics/tiers",
        "/classes/{class_id}/reports/generate",
        "/classes/{class_id}/reports/status/{task_id}",
        "/classes/{class_id}/reports/wrong-questions",
        "/classes/{class_id}/reports/student/{uid}",
        "/classes/{class_id}/reports/advice",
        "/classes/{class_id}/reports/export",
        "/classes/{class_id}/reports/history",
        "/iae/pending",
        "/iae/confirm/{conf_id}",
        "/iae/stats",
        "/parents/links",
        "/parents/{uid}/links",
        "/parents/links/{link_id}",
        "/parents/push",
        "/parents/push/history",
    }
    assert expected <= paths


def test_create_and_list_classes(env: dict) -> None:
    client: TestClient = env["client"]
    response = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True and payload["error"] is None
    assert payload["data"]["class_id"]

    listing = client.get("/api/edu/classes").json()
    assert listing["ok"] is True
    assert len(listing["data"]) == 1
    assert listing["data"][0]["name"] == "数学一班"


def test_class_crud_and_invite_join_flow(env: dict) -> None:
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]

    patched = client.patch(f"/api/edu/classes/{class_id}", json={"term": "2027spring"})
    assert patched.json()["data"]["term"] == "2027spring"

    imported = client.post(
        f"/api/edu/classes/{class_id}/students",
        json={"csv_content": "student_uid\nu_stu1\n"},
    )
    assert imported.json()["data"]["enrolled"] == ["u_stu1"]

    removed = client.delete(f"/api/edu/classes/{class_id}/students/u_stu1")
    assert removed.json()["data"]["removed"] == "u_stu1"

    code = client.get(f"/api/edu/classes/{class_id}/invite-code").json()["data"]["code"]
    joined = client.post("/api/edu/classes/join", json={"code": code})
    assert joined.json()["data"]["joined"] is True
    again = client.post("/api/edu/classes/join", json={"code": code})
    assert again.status_code == 400
    assert again.json()["detail"]["code"] == "bad_request"

    bound = client.post(
        f"/api/edu/classes/{class_id}/mastery-paths", json={"mp_ids": ["mp_1"]}
    )
    assert bound.json()["data"]["mastery_path_ids"] == ["mp_1"]


def test_analytics_endpoints(env: dict) -> None:
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    client.post(
        f"/api/edu/classes/{class_id}/students",
        json={"csv_content": "student_uid\nu_stu1\n"},
    )

    for suffix in ("mastery", "errors", "load", "tiers"):
        response = client.get(f"/api/edu/classes/{class_id}/analytics/{suffix}")
        assert response.status_code == 200, suffix
        body = response.json()
        assert body["ok"] is True and body["error"] is None


def test_reports_generate_returns_task_id_and_status(env: dict) -> None:
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]

    generated = client.post(f"/api/edu/classes/{class_id}/reports/generate?fmt=csv")
    assert generated.status_code == 200
    task_id = generated.json()["data"]["task_id"]
    assert task_id.startswith("task_")

    deadline = time.time() + 5
    status = client.get(f"/api/edu/classes/{class_id}/reports/status/{task_id}").json()
    while status["data"]["status"] in ("pending", "running") and time.time() < deadline:
        time.sleep(0.05)
        status = client.get(
            f"/api/edu/classes/{class_id}/reports/status/{task_id}"
        ).json()
    assert status["data"]["status"] == "done", status

    history = client.get(f"/api/edu/classes/{class_id}/reports/history").json()
    assert len(history["data"]) == 3


def test_reports_export_returns_zip_attachment(env: dict) -> None:
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]

    response = client.post(f"/api/edu/classes/{class_id}/reports/export?format=csv")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
    assert len(names) == 3
    assert any(name.endswith(".csv") for name in names)


def test_reports_wrong_questions_and_student_detail(env: dict) -> None:
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    client.post(
        f"/api/edu/classes/{class_id}/students",
        json={"csv_content": "student_uid\nu_stu1\n"},
    )

    summary = client.get(f"/api/edu/classes/{class_id}/reports/wrong-questions")
    assert summary.status_code == 200 and summary.json()["ok"] is True
    detail = client.get(f"/api/edu/classes/{class_id}/reports/student/u_stu1")
    assert detail.status_code == 200
    assert detail.json()["data"]["student_uid"] == "u_stu1"


def test_advice_types_individually(env: dict) -> None:
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    for advice_type in ("next_class", "homework", "review", "priority"):
        response = client.get(
            f"/api/edu/classes/{class_id}/reports/advice?type={advice_type}"
        )
        assert response.status_code == 200, advice_type
        assert response.json()["data"]["type"] == advice_type


def test_iae_queue_endpoints(env: dict) -> None:
    client: TestClient = env["client"]
    services = env["services"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    services["storage"].save_json(
        services["storage"].pending_confirmations_file,
        [
            {
                "conf_id": "conf_1",
                "student_uid": "u_stu1",
                "class_id": class_id,
                "suggested_subject": "math",
                "confidence": 0.6,
                "conflict": False,
                "summary": "数学函数错题",
                "signal_tops": {"kb": "math"},
                "status": "pending",
                "created_at": 1,
            }
        ],
    )

    pending = client.get(f"/api/edu/iae/pending?class_id={class_id}").json()
    assert [card["conf_id"] for card in pending["data"]] == ["conf_1"]

    confirmed = client.post("/api/edu/iae/confirm/conf_1", json={"action": "confirm"})
    assert confirmed.json()["data"]["action"] == "confirm"

    stats = client.get(f"/api/edu/iae/stats?class_id={class_id}").json()
    assert stats["data"]["week_confirmed"] == 1
    assert stats["data"]["accuracy"] == pytest.approx(1.0)


def test_permission_error_maps_to_403_envelope(env: dict) -> None:
    """跨班级操作 → 403 + 统一 error 结构。"""
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]

    # 把教师身份切到无权限的 u_t2（依赖覆盖机制，测试结束即随 app 丢弃）
    from deeptutor.api.edu.deps import require_teacher

    env["app"].dependency_overrides[require_teacher] = lambda: TokenPayload(
        username="t2", role="user", user_id="u_t2"
    )
    response = client.patch(f"/api/edu/classes/{class_id}", json={"term": "x"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "permission_denied"


def test_correct_action_requires_subject(env: dict) -> None:
    client: TestClient = env["client"]
    response = client.post("/api/edu/iae/confirm/conf_x", json={"action": "correct"})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "bad_request"


def test_my_classes_student_view(env: dict) -> None:
    """学生入班后可经 /my-classes 查看已加入的班级（班名/学科/学期）。"""
    client: TestClient = env["client"]
    services = env["services"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]

    # 未加入时为空数组
    before = client.get("/api/edu/my-classes").json()
    assert before["ok"] is True and before["data"] == []

    # 教师发码 → 学生 join → 列表出现该班
    code = client.get(f"/api/edu/classes/{class_id}/invite-code").json()["data"]["code"]
    joined = client.post("/api/edu/classes/join", json={"code": code})
    assert joined.json()["data"]["joined"] is True

    after = client.get("/api/edu/my-classes").json()
    assert after["ok"] is True
    assert len(after["data"]) == 1
    entry = after["data"][0]
    assert entry["class_id"] == class_id
    assert entry["name"] == "数学一班"
    assert entry["subject_id"] == "math"
    assert entry["term"] == "2026fall"


def test_list_students_and_delete_class(env: dict) -> None:
    """教师查看学生名单；删除班级级联移除报名记录。"""
    client: TestClient = env["client"]
    services = env["services"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    client.post(
        f"/api/edu/classes/{class_id}/students",
        json={"csv_content": "student_uid\nu_stu1\nu_stu2\n"},
    )

    # 名单
    listing = client.get(f"/api/edu/classes/{class_id}/students").json()
    assert listing["ok"] is True
    assert sorted(item["uid"] for item in listing["data"]["students"]) == [
        "u_stu1",
        "u_stu2",
    ]
    # 每项含 uid / username / real_name 字段
    for item in listing["data"]["students"]:
        assert set(item) == {"uid", "username", "real_name"}

    # 删除班级（跨教师拒绝）
    from deeptutor.api.edu.deps import require_teacher as rt_dep
    from deeptutor.services.auth import TokenPayload as TP

    services["edu_db"].create_teacher_profile("u_t2", "物理老师", ["physics"])
    env["app"].dependency_overrides[rt_dep] = lambda: TP(
        username="t2", role="user", user_id="u_t2"
    )
    denied = client.delete(f"/api/edu/classes/{class_id}")
    assert denied.status_code == 403

    # 属主删除成功：班级与报名记录级联清除（恢复为原教师 u_t1）
    env["app"].dependency_overrides[rt_dep] = lambda: TP(
        username="t1", role="user", user_id="u_t1"
    )
    removed = client.delete(f"/api/edu/classes/{class_id}")
    assert removed.json()["data"]["deleted"] is True
    assert services["edu_db"].get_class(class_id) is None
    assert services["edu_db"].get_students(class_id) == []
    assert client.get(f"/api/edu/classes/{class_id}").status_code == 403


def test_join_grants_class_kb_to_student(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """入班成功后学生获得班级 KB 的只读授权（multi_user grant 追加）。

    手动把 identity/grant 存储重定向到 tmp，保证 save_user 与 save_grant
    不触碰真实 data/。
    """
    import deeptutor.multi_user.grants as grants_module
    import deeptutor.multi_user.identity as identity_module

    tmp_root = env["tmp_path"]
    auth_dir = tmp_root / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(identity_module, "USERS_FILE", auth_dir / "users.json")
    monkeypatch.setattr(identity_module, "SECRET_FILE", auth_dir / "auth_secret")
    monkeypatch.setattr(grants_module, "GRANTS_DIR", tmp_root / "grants")
    # save_grant 校验用户存在（grants.py 内绑定的是自己的引用）；stub 身份
    # u_t1 不来自随机 uuid，直接放行
    monkeypatch.setattr(
        grants_module,
        "get_user_by_id",
        lambda user_id: ("t1", {"id": user_id, "role": "user"}) if user_id else None,
    )
    client: TestClient = env["client"]
    services = env["services"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    code = client.get(f"/api/edu/classes/{class_id}/invite-code").json()["data"]["code"]

    # 入班前：当前身份（require_auth stub 的 u_t1）grant 无任何 KB
    uid = "u_t1"
    before = grants_module.load_grant(uid).get("knowledge_bases") or []
    assert before == []

    joined = client.post("/api/edu/classes/join", json={"code": code})
    assert joined.json()["data"]["joined"] is True

    # 入班后：班级 KB 追加进 grant（admin:kb:<name> 只读）
    after = grants_module.load_grant(uid).get("knowledge_bases") or []
    kb_name = f"kb_math_{class_id}"
    assert any(
        str(item.get("name") or "") == kb_name and item.get("read_only") is True
        for item in after
        if isinstance(item, dict)
    )


def test_parent_link_crud(env: dict) -> None:
    """家长绑定 CRUD + 手动推送。"""
    client: TestClient = env["client"]
    class_id = client.post(
        "/api/edu/classes",
        json={"name": "数学一班", "subject_id": "math", "term": "2026fall"},
    ).json()["data"]["class_id"]
    client.post(
        f"/api/edu/classes/{class_id}/students",
        json={"csv_content": "student_uid\nu_stu1\n"},
    )

    created = client.post(
        "/api/edu/parents/links",
        json={
            "student_uid": "u_stu1",
            "routes": [{"channel": "wecom", "id": "parent_wx_1"}],
            "policy": {"cadence": "weekly", "day": 0, "hour": 20},
        },
    )
    assert created.status_code == 200
    link_id = created.json()["data"]["link_id"]

    listing = client.get("/api/edu/parents/u_stu1/links").json()
    assert [link["link_id"] for link in listing["data"]] == [link_id]

    patched = client.patch(
        f"/api/edu/parents/links/{link_id}",
        json={"policy": {"cadence": "daily", "hour": 19}},
    )
    assert patched.json()["data"]["updated"] is True

    pushed = client.post("/api/edu/parents/push", json={"class_id": class_id})
    assert pushed.status_code == 200
    assert pushed.json()["data"]["trigger"] == "manual"

    history = client.get(
        f"/api/edu/parents/push/history?class_id={class_id}"
    ).json()
    assert history["data"]  # 归档 ReportRecord 可见

    deleted = client.delete(f"/api/edu/parents/links/{link_id}")
    assert deleted.json()["data"]["deleted"] is True


def test_parent_history_role_guard(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """家长角色：仅能看自己孩子的推送历史；无绑定用户 → 403。"""
    client: TestClient = env["client"]
    from deeptutor.api.edu.deps import require_teacher
    from deeptutor.api.routers.auth import require_auth
    from deeptutor.services.auth import TokenPayload

    def _nobody():
        return TokenPayload(username="nobody", role="user", user_id="u_nobody")

    # auth 返回无档案、无绑定的普通用户
    env["app"].dependency_overrides[require_auth] = _nobody
    # 移除教师依赖覆盖 → 真实 require_teacher 校验（EduDB 打桩无档案）
    env["app"].dependency_overrides.pop(require_teacher, None)
    import deeptutor.edu.db as db_module

    class _NoProfileDB:
        def get_teacher_profile(self, teacher_uid: str) -> None:
            return None

    monkeypatch.setattr(db_module, "EduDB", lambda: _NoProfileDB())

    # 历史端点：无教师档案且无家长绑定 → 403
    response = client.get("/api/edu/parents/push/history")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "permission_denied"

    # 非推送历史 API（教师专属）：家长角色 403（无教师档案）
    response = client.post(
        "/api/edu/classes",
        json={"name": "x", "subject_id": "math", "term": "t"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "not_a_teacher"


# ── 真实认证删除测试（不覆盖 require_auth / require_teacher）─────────────


@pytest.fixture
def auth_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Client with REAL require_auth/require_teacher, roots redirected to tmp.

    覆盖场景：认证教师请求 → 级联删除按属主教师解析 KB 根。相比 ``env``
    fixture 用 dependency_overrides 跳过认证，这里真实走 require_auth
    （ContextVar 安装）+ require_teacher（读 tmp 的 edu.db 教师档案）。
    """
    from deeptutor.multi_user import paths as mu_paths
    from deeptutor.services.auth import create_token

    services = _build_services(tmp_path)
    stub = _ServicesStub(services)
    for module_name in ("classes", "analytics", "reports", "iae", "parents"):
        module = __import__(f"deeptutor.api.edu.{module_name}", fromlist=["x"])
        monkeypatch.setattr(module, "get_edu_services", lambda: stub)

    # require_teacher 内部 EduDB() 走默认 storage → 把 multi_user 根重定向
    # 到 tmp，且 SYSTEM_ROOT=tmp_path 与 _build_services 的
    # EduStorage(system_root=tmp_path) 指向同一个 edu.db，档案查询才命中。
    monkeypatch.setattr(mu_paths, "SYSTEM_ROOT", tmp_path)
    monkeypatch.setattr(mu_paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(mu_paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")

    app = FastAPI()
    app.include_router(edu_router, prefix="/api/edu", tags=["edu"])

    return {
        "client": TestClient(app),
        "services": services,
        "tmp_path": tmp_path,
        "token": lambda username, role, uid: create_token(username, role, uid),
    }


def test_delete_class_real_auth_cascades_teacher_workspace_kb(
    auth_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实认证教师删除班级：KB 从教师工作区（非请求上下文）级联清理。"""
    from deeptutor.api.routers import auth as auth_router
    from deeptutor.multi_user import paths as mu_paths

    monkeypatch.setattr(auth_router, "AUTH_ENABLED", True)

    services = auth_env["services"]
    tmp_path = auth_env["tmp_path"]
    edu_db = services["edu_db"]

    # 直接建班行（绕过 ClassManager，避免 kb_fixture 干扰）
    edu_db.create_teacher_profile("u_t1", "张老师", ["math"])
    edu_db.create_class(
        class_id="c_kbc",
        name="级联班",
        subject_id="math",
        teacher_uid="u_t1",
        term="2026fall",
        kb_id="kb_math_c_kbc",
    )
    # 预置教师工作区 KB：目录 + kb_config 条目
    import json

    kb_root = tmp_path / "users" / "u_t1" / "knowledge_bases"
    kb_dir = kb_root / "kb_math_c_kbc"
    kb_dir.mkdir(parents=True)
    (kb_dir / "raw").mkdir()
    (kb_root / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb_math_c_kbc": {"path": "kb_math_c_kbc", "status": "initializing"}}}
        ),
        encoding="utf-8",
    )

    token = auth_env["token"]("t1", "user", "u_t1")
    response = auth_env["client"].delete(
        "/api/edu/classes/c_kbc", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    assert response.json()["data"]["deleted"] is True
    assert not kb_dir.exists(), "教师工作区的班级 KB 目录应被级联清理"
    config = json.loads((kb_root / "kb_config.json").read_text(encoding="utf-8"))
    assert "kb_math_c_kbc" not in config["knowledge_bases"]
    # admin 根不应出现该 kb_id（证明路径来自属主行而非请求上下文）
    assert not (tmp_path / "admin" / "knowledge_bases" / "kb_math_c_kbc").exists()


def test_delete_class_admin_owned_cleans_admin_root(
    auth_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """admin 账号建班（KB 在 admin 根）删除时同样级联清理。"""
    from deeptutor.api.routers import auth as auth_router

    monkeypatch.setattr(auth_router, "AUTH_ENABLED", True)

    services = auth_env["services"]
    tmp_path = auth_env["tmp_path"]
    edu_db = services["edu_db"]

    # admin 建班：teacher_uid = admin uid，KB 位于 admin 根
    edu_db.create_teacher_profile("u_admin", "管理员老师", ["math"])
    edu_db.create_class(
        class_id="c_adm1",
        name="管理班",
        subject_id="math",
        teacher_uid="u_admin",
        term="2026fall",
        kb_id="kb_math_c_adm1",
    )
    import json

    kb_root = tmp_path / "admin" / "knowledge_bases"
    kb_dir = kb_root / "kb_math_c_adm1"
    kb_dir.mkdir(parents=True)
    (kb_dir / "raw").mkdir()
    (kb_root / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb_math_c_adm1": {"path": "kb_math_c_adm1", "status": "initializing"}}}
        ),
        encoding="utf-8",
    )

    token = auth_env["token"]("admin", "admin", "u_admin")
    response = auth_env["client"].delete(
        "/api/edu/classes/c_adm1", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    assert not kb_dir.exists(), "admin 根的班级 KB 应被级联清理"
    config = json.loads((kb_root / "kb_config.json").read_text(encoding="utf-8"))
    assert "kb_math_c_adm1" not in config["knowledge_bases"]
