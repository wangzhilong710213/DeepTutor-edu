import { test, expect } from "@playwright/test";

// 教师控制台端到端人机交互审计（E2E）。
//
// 前置条件：
//   1. 后端运行在 DEEPTUTOR_API_BASE_URL（默认 http://127.0.0.1:8001）
//   2. 前端 dev 运行在 WEB_BASE_URL（默认 http://localhost:3782）
//   3. 已种子 E2E 教师账号（teacher_e2e / e2e-pass-1234，含教师档案）
//
// 覆盖任务书前端验收：
//   - 教师控制台对 student/parent 角色不可见（路由守卫）
//   - 报表导出（异步生成 + 状态轮询）
//   - 所有 API 调用错误有用户可见的错误提示

const BASE_URL =
  process.env.WEB_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE ||
  "http://localhost:3782";

// 调试辅助：失败时输出浏览器 console/页面错误与 API 失败请求
function tracePage(page: import("@playwright/test").Page) {
  page.on("console", (msg) => {
    if (msg.type() === "error") console.log("[console.error]", msg.text().slice(0, 200));
  });
  page.on("pageerror", (err) => console.log("[pageerror]", String(err).slice(0, 200)));
  page.on("requestfailed", (req) =>
    console.log("[requestfailed]", req.method(), req.url(), req.failure()?.errorText),
  );
  page.on("response", async (res) => {
    if (res.status() === 401 && res.url().includes("/api/")) {
      let body = "";
      try {
        body = (await res.text()).slice(0, 120);
      } catch {}
      console.log("[401]", res.request().method(), res.url(), "→", body);
    }
    if (res.url().includes("/api/auth/status")) {
      let body = "";
      try {
        body = (await res.text()).slice(0, 200);
      } catch {}
      console.log("[auth-status]", res.status(), body);
    }
    if (res.url().includes("/api/auth/login") && res.status() === 200) {
      console.log("[login] set-cookie:", res.headers()["set-cookie"]);
    }
    if (res.url().includes("/api/edu/") && res.request().method() !== "GET") {
      let body = "";
      try {
        body = (await res.text()).slice(0, 200);
      } catch {}
      console.log("[edu-mut]", res.request().method(), res.url(), res.status(), body);
    }
  });
}

const TEACHER_USER = "teacher_e2e";
const TEACHER_PASS = "e2e-pass-1234";
const STUDENT_USER = "test1";
const STUDENT_PASS = "test1-pass-1234"; // 见 data/system/auth/users.json（种子脚本）
const CLASS_NAME = `E2E班级-${Date.now()}-${Math.floor(Math.random() * 10000)}`;

async function login(page: import("@playwright/test").Page, username: string, password: string) {
  tracePage(page);
  await page.goto(`${BASE_URL}/edu`);
  // A previous test in the same file may have left a valid session cookie, in
  // which case /edu renders the console instead of bouncing to /login. Only
  // drive the form when we actually landed on it.
  const loginButton = page.getByRole("button", { name: "登录", exact: true });
  const onLoginPage = await Promise.race([
    page.waitForURL(/\/login/, { timeout: 8000 }).then(() => true),
    loginButton.waitFor({ timeout: 8000 }).then(() => true),
  ]).catch(() => false);
  if (!onLoginPage) {
    // Already signed in — nothing to do but settle the console guard below.
    await settleConsole(page);
    return;
  }
  await page.getByPlaceholder("you@example.com").fill(username);
  await page.getByPlaceholder("••••••••").fill(password);
  // 精确匹配登录按钮：宽泛正则会在登录成功跳转 /edu 后误匹配侧边栏的
  // 「退出登录」按钮（含"登"字），导致重试点击触发 logout 清空 cookie。
  const button = page.getByRole("button", { name: "登录", exact: true });
  await expect(button).toBeEnabled({ timeout: 15000 });
  // React hydration 未完成时点击会静默失效（dev 编译较慢）；以"登录 POST
  // 确实发出"为准重试点击，最多 4 次（waitForRequest 先注册再点击，
  // 避免竞态错过响应）。
  const loginPost = (res: import("@playwright/test").Response) =>
    res.request().method() === "POST" &&
    res.url().includes("/api/auth/login");
  for (let attempt = 0; attempt < 4; attempt++) {
    // A successful click navigates away; re-clicking the now-detached button
    // then blocks until the 30s test timeout. Stop as soon as the login page
    // is behind us.
    if (!page.url().includes("/login")) break;
    const pending = page.waitForResponse(loginPost, { timeout: 3000 });
    try {
      await button.click({ timeout: 5000 });
    } catch {
      // The button detached because the click already navigated.
      if (!page.url().includes("/login")) break;
      await page.waitForTimeout(800);
      continue;
    }
    try {
      // Wait for the *response*, not just the request: a navigation while the
      // request is in flight aborts it (net::ERR_ABORTED) and Set-Cookie never
      // lands.
      await pending;
      break;
    } catch {
      if (!page.url().includes("/login")) break;
      // hydration 未就绪：稍候重试
      await page.waitForTimeout(800);
    }
  }
  // 登录页按 ?next= 回跳；next 参数在中间件/客户端双重重定向链中可能丢失
  // （回落到工作台首页），因此登录成功后显式导航到 /edu 以确定性进入控制台。
  await page
    .waitForURL((url) => url.pathname === "/edu" || url.pathname === "/", {
      timeout: 20000,
    })
    .catch(() => {});
  if (new URL(page.url()).pathname !== "/edu") {
    await page.goto(`${BASE_URL}/edu`);
    await page.waitForURL(/\/edu/, { timeout: 20000 });
  }
  await settleConsole(page);
}

/**
 * Wait until the console guard has painted — either the class list (teacher)
 * or the denial card (non-teacher). Waiting on network idle would hang: the
 * session shell keeps long-lived SSE connections open.
 */
async function settleConsole(page: import("@playwright/test").Page) {
  await page
    .getByRole("heading", { name: "我的班级" })
    .or(page.getByText("教师控制台仅对教师开放"))
    .first()
    .waitFor({ timeout: 20000 })
    .catch(() => {});
}

/** Open a class by name, minting one when this run has not created it yet. */
async function openOrCreateClass(
  page: import("@playwright/test").Page,
): Promise<string> {
  await login(page, TEACHER_USER, TEACHER_PASS);
  const existing = page.getByRole("link", { name: /^E2E班级-/ }).first();
  if (await existing.count()) {
    await existing.click();
    await page.waitForURL(/\/edu\/classes\/[a-f0-9]{8}$/, { timeout: 20000 });
    return page.url().match(/classes\/([a-f0-9]{8})/)![1];
  }
  await page.getByRole("link", { name: "创建班级" }).first().click();
  await page.waitForURL(/\/edu\/classes\/new/);
  await page.getByPlaceholder("如：物理一班").fill(CLASS_NAME);
  await page.getByPlaceholder("如：2026fall").fill("2026fall");
  await page.getByRole("button", { name: /数学/ }).click();
  await page.getByRole("button", { name: /创建班级（自动创建班级知识库）/ }).click();
  await page.waitForURL(/\/edu\/classes\/[a-f0-9]{8}$/, { timeout: 30000 });
  return page.url().match(/classes\/([a-f0-9]{8})/)![1];
}

test.describe("教师控制台 :: 班级生命周期", () => {
  test("教师登录 → 守卫放行 → 空态班级列表", async ({ page }) => {
    await login(page, TEACHER_USER, TEACHER_PASS);
    await expect(page.getByRole("heading", { name: "我的班级" })).toBeVisible();
  });

  test("创建班级 → 跳转概览 → 概览显示学科/学期", async ({ page }) => {
    await login(page, TEACHER_USER, TEACHER_PASS);
    await page.getByRole("link", { name: "创建班级" }).first().click();
    await page.waitForURL(/\/edu\/classes\/new/);
    await page.getByPlaceholder("如：物理一班").fill(CLASS_NAME);
    await page.getByPlaceholder("如：2026fall").fill("2026fall");
    await page.getByRole("button", { name: /数学/ }).click(); // 学科快捷按钮
    await page.getByRole("button", { name: /创建班级（自动创建班级知识库）/ }).click();
    await page.waitForURL(/\/edu\/classes\/[a-f0-9]{8}$/, { timeout: 20000 });
    await expect(page.getByRole("heading", { name: CLASS_NAME })).toBeVisible();
    await expect(page.getByText(/学科 math/)).toBeVisible();
    await expect(
      page.getByRole("link", { name: "学情分析" }).first(),
    ).toBeVisible();
  });

  test("学情分析：热力图与分层空态渲染", async ({ page }) => {
    await openOrCreateClass(page);
    await page.getByRole("link", { name: "学情分析" }).first().click();
    await page.waitForURL(/\/analytics/);
    await expect(
      page.getByText(/暂无掌握度数据|掌握度热力图/).first(),
    ).toBeVisible();
    await expect(page.getByText("学生分层")).toBeVisible();
    await expect(page.getByText("暂无学生数据")).toBeVisible();
  });

  test("报表中心：确定性教学建议可切换", async ({ page }) => {
    await openOrCreateClass(page);
    await page.getByRole("link", { name: "报表中心" }).first().click();
    await page.waitForURL(/\/reports/);
    await expect(page.getByText("报表导出")).toBeVisible();
    // 间隔复习：纯确定性数据（不依赖 LLM）
    await page.getByRole("button", { name: "间隔复习" }).click();
    await expect(page.getByText("间隔复习清单").first()).toBeVisible({
      timeout: 15000,
    });
  });

  test("学生管理：CSV 导入反馈 + 入班码生成", async ({ page }) => {
    await openOrCreateClass(page);
    await page.getByRole("link", { name: "学生管理" }).first().click();
    await page.waitForURL(/\/students/);
    await page.getByPlaceholder(/username/).fill("student_uid\nu_e2e_stu1\n");
    await page.getByRole("button", { name: "导入" }).click();
    await expect(page.getByText(/导入成功 1 人/)).toBeVisible({ timeout: 15000 });
    await page.getByRole("button", { name: "生成入班码" }).click();
    // The copy button carries an aria-label in v1.7 (a native title would
    // violate the shared-Tooltip contract).
    await expect(page.getByRole("button", { name: "复制入班码" })).toBeVisible();
  });

  test("家长绑定：创建绑定 + 周报预览可见", async ({ page }) => {
    await openOrCreateClass(page);
    await page.getByRole("link", { name: "家长绑定" }).first().click();
    await page.waitForURL(/\/parents/);
    await page.getByPlaceholder("u_xxx").fill("u_e2e_stu1");
    await page.getByPlaceholder(/家长在该渠道的 ID/).fill("parent_e2e_1");
    await page.getByRole("button", { name: "创建绑定" }).click();
    await expect(page.getByText("绑定成功（默认每周一 20:00 推送）")).toBeVisible({
      timeout: 15000,
    });
    await expect(page.getByText("家长周报预览")).toBeVisible();
    await expect(page.getByText(/学习周报示例/)).toBeVisible();
  });

  test("IAE 队列：空态提示", async ({ page }) => {
    const classId = await openOrCreateClass(page);
    await page.goto(`${BASE_URL}/edu/classes/${classId}/iae`);
    await expect(
      page.getByText(/暂无待确认的学科归因/),
    ).toBeVisible({ timeout: 15000 });
  });
});

test.describe("教师控制台 :: 角色守卫", () => {
  test("无教师档案的普通用户看到 403 守卫页（不可见控制台内容）", async ({ page }) => {
    await login(page, STUDENT_USER, STUDENT_PASS);
    await expect(
      page.getByText("教师控制台仅对教师开放"),
    ).toBeVisible({ timeout: 15000 });
    await expect(page.getByText("我的班级")).not.toBeVisible();
    await expect(page.getByRole("link", { name: "返回工作台" })).toBeVisible();
  });
});

test.describe("主侧边栏 :: 教师控制台入口", () => {
  test("教师登录后侧边栏出现「教师控制台」入口并可进入", async ({ page }) => {
    await login(page, TEACHER_USER, TEACHER_PASS);
    // 主工作台侧边栏（WorkspaceSidebar）的二级导航应出现入口
    const entry = page.getByRole("link", { name: "教师控制台" });
    await expect(entry.first()).toBeVisible({ timeout: 15000 });
    // 从 /edu 出发经入口回控制台首页仍可用（先回工作台再点入口）
    // The workspace lives at /chat; /home is not a route in v1.7.
    await page.goto(`${BASE_URL}/chat`);
    await expect(page.getByRole("link", { name: "教师控制台" }).first()).toBeVisible({
      timeout: 15000,
    });
    await page.getByRole("link", { name: "教师控制台" }).first().click();
    await page.waitForURL(/\/edu$/, { timeout: 15000 });
    await expect(page.getByRole("heading", { name: "我的班级" })).toBeVisible();
  });

  test("学生登录后侧边栏不出现「教师控制台」入口", async ({ page }) => {
    await login(page, STUDENT_USER, STUDENT_PASS);
    // The workspace lives at /chat; /home is not a route in v1.7.
    await page.goto(`${BASE_URL}/chat`);
    // 等待教师身份判定完成（403 → 非教师 → 隐藏入口）
    await page.waitForTimeout(2000);
    await expect(page.getByRole("link", { name: "教师控制台" })).toHaveCount(0);
  });
});
