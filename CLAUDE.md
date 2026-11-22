# CLAUDE.md

本文件为操作此仓库的 Claude Code (claude.ai/code) 提供指导。

---

## 项目概览

**DeepTutor** 是一个基于多智能体协作和 RAG（检索增强生成）的智能学习伴侣，基于上游 **v1.7.1**（release tag，2026-10-31，commit `f7aed074`）+ 教育扩展（教师域/家长域/IAE），于 2026-11-07 升级完成（升级方案见 `docs/deeptutor-upgrade-v1.7.1-plan.md`；上一轮 v1.6.4 见 `docs/deeptutor-upgrade-v1.6.4-plan.md`）。它将辅导、解题、测验生成、研究、可视化和掌握练习等功能整合在一个可扩展的系统中，构建于 Python 3.11+ 之上。

> 教育扩展（本仓库定制，上游无）：
> - `deeptutor/edu/` — 教师域（班级/学情/报表）、家长域（周报推送）、IAE 五层归因引擎
> - `deeptutor/api/edu/` — **39 条**（33 条唯一路径）`/api/edu/**` 路由；`dependencies=[Depends(require_learning_surface)]` 由 `main.py` 挂载 + `require_teacher` 二次校验。**注意正确路径是 `/api/edu/my-classes`，不是 `/api/edu/classes/my-classes`**（后者会被 `/classes/{class_id}` 通配符吃掉）
> - `web/app/(workspace)/edu/` + `web/components/edu/` — 教师控制台前端（9 页 + 8 组件）；chat 页头部「加入班级」入口（`ChatWorkspace.tsx` + `JoinClassModal`）
> - 账户叠层：`UserRecord.preset`（上游 AccountPreset）+ 上游 `Role`（admin/teacher/student/user）+ edu.db 的 `EduRole`（teacher/parent）三者正交；admin users 页**双下拉**
> - 语言默认中文：3 个后端落点 + `web/app/layout.tsx` 的 `lang="zh"`
> - Windows 稳定性：`deeptutor/api/main.py` 的 `patch_proactor_call_connection_lost`

### v1.7 升级带来的结构性变化（与 v1.6.4 不同，务必注意）

1. **模块化装配**：`deeptutor` 只剩 core，Web 应用需 `deeptutor[full]`。
   路由/导航/服务/工具/能力由 `deeptutor/modules/manifests/*.json` 统一装配，
   `main.py` 不再直接 `include_router`，改用 `mount_module_routes(app, RouterLoader)`。
   模块启用状态在 `data/system/modules.json`（部署级）。
2. **`/books`、`/reading`、`/mastery` 全部迁到 `/learning/**`**；`/courses` 整模块删除；
   新增 `/calendar`、`/kanban`（任务板）、`/learning/practice`、`/learning/watching`。
3. **侧栏 Modern/Classic 双布局**：默认 Modern 用 `CategoryNavigation` 的货架，
   Classic 用 `SidebarNav`。**新增导航项必须在 4 处同时落地**：
   | 渲染点 | 覆盖布局 |
   |---|---|
   | `components/sidebar/SidebarNav.tsx` | Modern（折叠轨）+ Classic |
   | `components/sidebar/CategoryNavigation.tsx` | **Modern 货架** |
   | `components/sidebar/CommandPalette.tsx` | 两种 |
   | `components/sidebar/page-sections.ts` + `PageBar.tsx` | 两种（面包屑） |
4. **FastAPI 0.162 惰性路由**：`app.routes` 里看不到 edu 路由（是 `_IncludedRouter`），
   需通过 `app.openapi()` 展开后才能核对。`include_router` 的 `dependencies` 会加在每条子路由上。
5. **角色模型扩张**：上游 `Role = admin|teacher|student|user`，但**只有 admin 提权**；
   `teacher/student` 是账户分类。教师控制台的真正权限仍只认 `edu.db` 的 TeacherProfile。

---

## 开发命令

### 环境设置
```bash
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 完整运行时（服务 + Web + 各模块）
pip install -r requirements/full.txt
pip install -e . --no-deps

# 开发/测试工具（pytest 不在 full.txt 里，必须单独装）
pip install -r requirements/dev.txt
```

> v1.7 的 `requirements/` 由 `scripts/sync_module_requirements.py` 从 manifests 生成，
> **新增依赖必须改 manifest 后重新生成**，不能直接手改 `requirements/*.txt`。

### 前端
```bash
cd web
npm ci --legacy-peer-deps

npm run dev            # 开发服务器
npm run build          # 生产构建（源码模式下 deeptutor start 也会先跑它）
npm run typecheck
npm run lint
npm run test:node      # 1334+ 用例
npm run test:unit      # vitest，1165+ 用例
npm run i18n:check     # parity + audit
npm run check:fast     # contracts + architecture + typecheck + node + unit + lint + i18n
npm run check          # check:fast + build + perf:check
```

> **改完 locale JSON 后先 `rm -rf dist/node-tests`**，否则会读到旧编译产物，报假失败。

### 测试
```bash
# 全量（务必并行；串行要 70+ 分钟）
PYTHONUTF8=1 pytest -q -n 8 --dist loadfile

# 分模块
pytest tests/edu tests/multi_user -q -n 4
pytest tests/i18n -q
pytest tests/edu/iae/test_mount.py -q      # IAE 挂载点源码顺序断言

# 前端 E2E
cd web && PW_SERIAL=1 npx playwright test tests/e2e/edu-console.audit.ts
```

**测试基线（2026-11-07，Windows 11）**：
| 集合 | 结果 |
|---|---|
| 后端全量 | 12352 passed / 131 failed / 126 skipped |
| `tests/i18n` | 155 passed |
| 前端 node | 1340 passed |
| 前端 vitest | 1175 passed |

> 2026-11-08 补：结构化判分修复后前端 vitest **1181 passed**（`QuizViewer.smoke` 新增 6 例）；
> 后端 `test_quiz_judge_unit` 64、`test_notebook_router` 18 全绿。

> 131 个后端失败**全部**是本机 Windows 环境问题：符号链接需管理员（WinError 1314）、
> POSIX 权限 `0o600` 不支持、进程组信号、sandbox 子进程。
> 比对方法：与 `DeepTutor-backup/upgrade-1.7.1/S1-baseline/pytest-failed-xdist.txt` 做集合差集。

> **`tests/edu/api/test_edu_api.py` 的两个真实认证用例要求 `auth.enabled=true`**：
> `AUTH_ENABLED`/`AUTH_SECRET` 在模块导入时冻结；`enabled=false` 时
> `AUTH_SECRET` 恒为空 → `decode_token` 恒返回 None → 401。

### 代码质量
```bash
black . --check
isort . --check-only
ruff check .
mypy
pre-commit run --all-files
```

### CLI
```bash
deeptutor                       # 主入口
deeptutor module list           # 模块状态（installed/enabled/ready）
deeptutor module enable <id>    # 源码模式下只支持 enable/disable
deeptutor doctor                # 环境诊断
deeptutor start [--detach]      # 启动（源码模式会先做生产构建，首次约 4 分钟）
deeptutor stop
deeptutor kb <subcommand>
deeptutor skill <subcommand>
```

---

## 架构概述

### 核心组件

| 目录 | 描述 |
|------|------|
| **`deeptutor/core/`** — 共享契约：BaseTool、BaseCapability、StreamBus、UnifiedContext、Attachment、`assessment.py`（五态判分枚举）。 |
| **`deeptutor/modules/`** — **v1.7 新增**：`manifests/*.json` 声明每个特性模块的 paths / routes / navigation / services / tools / capabilities；`catalog.py` 校验、`lifecycle.py` 启停。 |
| **`deeptutor/services/`** — rag / llm / memory（三层）/ prompt / storage / settings / practice / learning_journal / workspace / embedding / parsing。 |
| **`deeptutor/learning/`** — 学习中心、掌握路径、评估（`assessment.py`、`semantic_assessment.py`）。 |
| **`deeptutor/book/`** — Book Engine「活书」编译器。 |
| **`deeptutor/agents/`** — 智能体基类与子智能体编排（含 `loop/pipeline.py` 统一 agent loop、`math_animator`、`video_lesson`、`question`）。 |
| **`deeptutor/notes/`** — **v1.7 新增**：块级笔记（BlockNote JSON、inline review、page tree）。 |
| **`deeptutor/edu/`** — **本地定制**：教师域 / 家长域 / IAE。 |
| **`deeptutor/api/`** — FastAPI 服务器；`router_loader.py` + `module_routes.py` 负责装配。 |
| **`deeptutor_cli/`** — Typer CLI。 |

### 运行时架构

1. **智能体循环** — 所有模式（Chat / Quiz / Research / Solve / Mastery / Reading / Practice）跑同一个单智能体循环；v1.7 把它收敛到 `deeptutor/agents/loop/pipeline.py`，模式差异通过子类化或 capability 注入表达。
2. **能力管道** — 工具封装为 Capability；v1.7 的能力清单可来自模块 manifest。
3. **记忆层** — L1 原始轨迹 / L2 表面摘要 / L3 综合。
4. **RAG** — LlamaIndex（BM25+FAISS）/ LightRAG / PageIndex / GraphRAG / Obsidian。
   LightRAG 有本地独有增强：`deeptutor/services/rag/pipelines/lightrag/compat.py`
   （AST 补丁：多模态逐项容错 ×2 + Windows sidecar URI；**版本守卫只接受 `1.5.7rc2`/`1.5.7`**）。
5. **伙伴与子智能体** — Claude Code / Codex / Gemini / Kimi 等 + IM 渠道。
6. **技能生态** — EduHub 社区技能。

### 关键入口点

- **服务器**：`deeptutor/api/main.py`（`mount_module_routes` 之后直接挂 edu_router）
- **CLI**：`deeptutor_cli/main.py`
- **前端**：`web/app/`（`(workspace)` 路由组）
- **版本**：`deeptutor/__version__.py`（当前 `1.7.1`）

---

## 配置

- **设置**：`data/user/settings/`（或 `$DEEPTUTOR_HOME` / `--home`）。
  关键文件：`auth.json`（**`enabled` 在导入时冻结**）、`interface.json`（`language`/`response_language`）、`model_catalog.json`。
- **模块状态**：`data/system/modules.json`（`{"schema_version":1,"enabled":{...}}`）。
- **edu 数据**：`data/system/edu/edu.db`（9 表：Subject / TeacherProfile / Class / Enrollment / ParentLink / ParentProfile / StudentProfile / ReportRecord / IAEConfirmAudit）。
- **提示模板**：`deeptutor/prompts/`，由 PromptManager 运行时加载。
- **提供者注册表**：`deeptutor/services/provider_registry.py`。

---

## 本地定制清单（升级时必须保护）

| 能力 | 落点 | 说明 |
|---|---|---|
| edu 域 | `deeptutor/edu/**`、`deeptutor/api/edu/**` | 39 条路由；**不建 module manifest**（上游 `test_packaging_metadata` 断言 extras 集合，新增 manifest 会让它红） |
| edu 路由挂载 | `deeptutor/api/main.py` | `mount_module_routes()` 之后 `app.include_router(..., dependencies=[Depends(require_learning_surface)])` |
| `/api/edu` surface 映射 | `deeptutor/api/routers/auth.py::_learning_surface_for_path` | 需 `("/api/edu", "chat")`，否则 learner 默认拒绝 |
| 班级 KB owner_uid | `deeptutor/multi_user/knowledge_access.py` | `_grant_item_base_dir` / `_grant_item_manager` / `_list_visible` 三处；**最高风险** |
| IAE 挂载 | `deeptutor/services/session/turns/executor.py` | `UnifiedContext(...)` 之后、`pending_done_event` 之前，daemon 线程 fire-and-forget |
| `embed_sync(timeout=)` | `deeptutor/services/embedding/client.py` | IAE 依赖；默认 `None` 等价上游行为 |
| 中文默认 | `interface_settings.py` / `core/context.py` / `launch_settings.py` / `web/app/layout.tsx` | 4 个落点 |
| Proactor 补丁 | `deeptutor/api/main.py` | 上游无，易被重构删除 |
| 版本修复 | `deeptutor/api/routers/knowledge.py` + `web/features/knowledge/api/client.ts` | `POST /versions/{v}/repair`，上游无 |
| math_animator 旁白 | `deeptutor/agents/math_animator/narration*.py` + manifest 的 `narration_script`/`narration` 阶段 | 上游无 |
| LightRAG 兼容补丁 | `lightrag/compat.py` | 上游无；版本守卫需随 SDK 升级维护 |
| teacherOnly 导航 | `nav-entries.ts` + **4 个渲染点** | 见上文「侧栏双布局」 |
| edu_role 双轨 | `api/routers/auth.py` + `lib/admin-api.ts` + `admin/users/page.tsx` + `EduRoleEditor.tsx` | 与上游 `Role` 正交 |
| persona 锁定 | `useAuthStatus.learningPolicy.lockedPersona` → `ChatWorkspace` → `ChatComposer` → `AnswerModeMenu` | 后端 `locked_persona` 的前端镜像 |
| exec 三态授权 | `features/multi-user/components/GrantEditor.tsx` | `ExecModePill`（follow/off/force-on） |
| **主观题结构化判分** | `api/routers/quiz_judge.py`（提示词 fenced JSON + `_extract_structured_verdict` + `done` 帧 `structured`）、`api/routers/question_notebook.py`（PATCH 的 `is_correct/result/confidence`）、`services/session/sqlite_store.py`（verdict 派生 `is_correct`/`resolved` + `preserve_existing_verdict`）、`web/components/quiz/QuizViewer.tsx`（`JudgmentState.verdict` + 三态徽标 + 提交即自动判分） | 对应本地提交 `81ca2194`，**上游无**；v1.7.1 升级漏放导致图片作答无对错徽标。校验：`git merge-base --is-ancestor 81ca2194 HEAD` |

> **升级前自检**：逐条执行 `git merge-base --is-ancestor <本地提交> HEAD`，非 0 即表示该能力未重放。
> 已知必须重放的本地提交：`81ca2194`（结构化判分）。

---

## 编码规范

请遵循 [CONTRIBUTING.md](CONTRIBUTING.md)：
- 分支策略（target `dev` 或 `multi-user`）
- 提交消息格式（`type: description`）
- 所有函数签名需要类型提示
- PEP 8 合规性由 Ruff 强制实施
- 每个模块、类、公共函数都需要 Google 风格的 docstring

**前端额外约束（v1.7 会以 error 拦截）**：
- 交互元素不得用原生 `title`，必须 `aria-label` 或共享 `Tooltip`
- `useMemo`/`useCallback` 的依赖数组必须完整（React Compiler 会把缺失报为 error）
- `useEffect` body 内不得同步 `setState`（用异步边界包一层）

---

## 仓库布局概览

```
deeptutor/                  # 主库
├── core/                   # 契约（含 assessment.py）
├── modules/                # v1.7 模块清单与生命周期
├── services/               # RAG / LLM / 记忆 / 设置 / practice / learning_journal …
├── learning/               # 学习中心、掌握路径、评估
├── agents/                 # 智能体循环、math_animator、video_lesson、question
├── notes/                  # v1.7 块级笔记
├── edu/                    # ★ 本地定制：教师域 / 家长域 / IAE
├── api/                    # FastAPI；api/edu/ 为本地定制
├── book/  tools/  skills/  co_writer/  partners/
deeptutor_cli/              # CLI
web/                        # Next.js 16 前端（app/components/features/lib/locales）
tests/                      # 后端测试（tests/edu 为本地定制）
requirements/               # 由 manifests 生成
pyproject.toml              # 动态版本 = deeptutor/__version__.py
```

## 其他
### 所有对话的沟通交流都采用中文
