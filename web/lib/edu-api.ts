// 教育扩展（教师域/家长域）API 封装。
//
// 后端统一响应格式：{ ok, data, error }。
// eduFetch 解析信封：ok=false 或网络失败时抛出带用户可读消息的 Error，
// 满足"所有 API 调用错误有用户可见的错误提示"的验收要求。

import { apiFetch, apiUrl } from "@/lib/api";

// ── 类型 ────────────────────────────────────────────────────────────────────

export interface ClassRecord {
  class_id: string;
  name: string;
  subject_id: string;
  teacher_uid: string;
  term: string;
  kb_id: string;
  mastery_path_ids: string[];
  status: string;
  created_at: number;
}

export interface ObjectiveStats {
  id: string;
  name: string;
  chapter: string;
  mastered: number;
  learning: number;
  new: number;
  false_mastered: number;
  due_review_count: number;
  total: number;
  mastery_rate: number;
  bottleneck_score: number;
}

export interface MasteryMapData {
  class_id: string;
  generated_at: string;
  objectives: ObjectiveStats[];
  degraded: boolean;
  reason: string;
  // F7：多源学情维度（mastery 缺省时仍出数据）
  rhythm_distribution?: Record<string, number>;
  l2_error_summary?: Record<string, number>;
  iae_subject_weights?: Record<string, number>;
}

export interface ErrorPattern {
  type: string;
  description: string;
  count: number;
  objective_id: string;
}

export interface AdviceData {
  type: string;
  title: string;
  items: string[];
  markdown: string;
}

export interface TiersData {
  tiers: { A: string[]; B: string[]; C: string[] };
  counts: { A: number; B: number; C: number };
  advice: string;
}

export interface IaePendingCard {
  conf_id: string;
  class_id: string;
  student_uid: string;
  suggested_subject: string;
  confidence: number;
  conflict: boolean;
  summary: string;
}

export interface IaeStatsData {
  week_confirmed: number;
  accuracy: number;
}

export interface ParentLinkData {
  link_id: string;
  student_uid: string;
  parent_uid: string | null;
  im_routes: { channel: string; id: string }[];
  report_policy: { cadence: string; day: number; hour: number };
  status: string;
  created_at: number;
}

export interface PushHistoryItem {
  report_id: string;
  report_type: string;
  scope_id: string;
  artifact_path: string;
  generated_at: number;
  generated_by: string;
}

export interface ReportStatusData {
  task_id: string;
  status: string;
  artifacts?: string[];
  error?: string;
}

export interface WrongQuestionSummary {
  objective_name: string;
  chapter: string;
  wrong_students: number;
  wrong_rate: number;
  bottleneck_score: number;
}

// ── 信封解析 ────────────────────────────────────────────────────────────────

interface EduEnvelope<T> {
  ok: boolean;
  data: T | null;
  error: { code: string; message: string } | null;
}

async function eduFetch<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const res = await apiFetch(apiUrl(`/api/edu${path}`), {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    // FastAPI 校验错误/HTTPException detail 结构与统一信封的兼容解析
    let message = `请求失败（${res.status}）`;
    try {
      const body = (await res.json()) as
        | EduEnvelope<T>
        | { detail: { code?: string; message?: string } | string };
      if ("detail" in body) {
        if (typeof body.detail === "string") {
          message = body.detail;
        } else {
          message = body.detail?.message || body.detail?.code || message;
        }
      } else if (body.error) {
        message = body.error.message;
      }
    } catch {
      // 非 JSON 响应：保留默认消息
    }
    throw new Error(message);
  }
  const body = (await res.json()) as EduEnvelope<T>;
  if (!body.ok || body.data === null) {
    throw new Error(body.error?.message || "请求失败");
  }
  return body.data;
}

// ── 班级管理 ────────────────────────────────────────────────────────────────

export function listClasses(): Promise<ClassRecord[]> {
  return eduFetch<ClassRecord[]>("/classes");
}

export function createClass(payload: {
  name: string;
  subject_id: string;
  term: string;
}): Promise<{ class_id: string; kb_id: string }> {
  return eduFetch("/classes", { method: "POST", body: JSON.stringify(payload) });
}

export function getClass(classId: string): Promise<ClassRecord | null> {
  return eduFetch<ClassRecord | null>(`/classes/${classId}`);
}

export function updateClass(
  classId: string,
  payload: { name?: string; term?: string; status?: string },
): Promise<ClassRecord> {
  return eduFetch(`/classes/${classId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function importStudents(
  classId: string,
  csvContent: string,
): Promise<{ enrolled: string[]; skipped: string[]; failed: { row: string; reason: string }[] }> {
  return eduFetch(`/classes/${classId}/students`, {
    method: "POST",
    body: JSON.stringify({ csv_content: csvContent }),
  });
}

export function removeStudent(classId: string, uid: string): Promise<{ removed: string }> {
  return eduFetch(`/classes/${classId}/students/${uid}`, { method: "DELETE" });
}

export function getInviteCode(classId: string): Promise<{ code: string }> {
  return eduFetch(`/classes/${classId}/invite-code`);
}

/** 教师视角：班级学生名单（uid + 用户名 + 真实姓名）。 */
export interface ClassStudent {
  uid: string;
  username: string;
  real_name: string;
}

export function listClassStudents(classId: string): Promise<{ students: ClassStudent[] }> {
  return eduFetch(`/classes/${classId}/students`);
}

/** 删除班级及其报名记录（学生从班级移除，账号保留）。 */
export function deleteClass(classId: string): Promise<{ class_id: string; deleted: boolean }> {
  return eduFetch(`/classes/${classId}`, { method: "DELETE" });
}

export function joinClass(code: string): Promise<{ joined: boolean }> {
  return eduFetch("/classes/join", { method: "POST", body: JSON.stringify({ code }) });
}

/** 学生视角：我加入的班级列表。 */
export function listMyClasses(): Promise<ClassRecord[]> {
  return eduFetch<ClassRecord[]>("/my-classes");
}

export function bindMasteryPaths(
  classId: string,
  mpIds: string[],
): Promise<{ mastery_path_ids: string[] }> {
  return eduFetch(`/classes/${classId}/mastery-paths`, {
    method: "POST",
    body: JSON.stringify({ mp_ids: mpIds }),
  });
}

/** 自动发现班级各学生 workspace 里真实的 Mastery topic（只读 V2 store）。 */
export interface MasteryTopic {
  path_id: string;
  name: string;
}

export interface MasteryTopicsDiscovery {
  students: Record<string, MasteryTopic[]>;
  all_path_ids: string[];
  currently_bound: string[];
}

export function discoverMasteryTopics(classId: string): Promise<MasteryTopicsDiscovery> {
  return eduFetch(`/classes/${classId}/mastery-topics`);
}

/** 一键绑定：把选中（或全部）学生真实 topic 绑定到班级。 */
export function bindDiscoveredMasteryTopics(
  classId: string,
  studentUids: string[] = [],
): Promise<{ bound: string[]; mastery_path_ids: string[] }> {
  return eduFetch(`/classes/${classId}/mastery-topics/bind`, {
    method: "POST",
    body: JSON.stringify({ student_uids: studentUids }),
  });
}

// ── 班级知识管理 ──────────────────────────────────────────────────────────────

export interface KBStatusInfo {
  kb_id: string;
  status: string;
  rag_provider: string;
  doc_count: number | null;
}

export interface ClassKBListResponse {
  main_kb: KBStatusInfo | null;
  extra_kbs: KBStatusInfo[];
  available_kbs: KBStatusInfo[];
}

export interface GrantKBResult {
  added: string[];
  skipped: string[];
  errors: { uid: string; error: string }[];
}

export interface RevokeKBResult {
  revoked: string[];
  errors: { uid: string; error: string }[];
}

export function listClassKnowledgeBases(
  classId: string,
): Promise<ClassKBListResponse> {
  return eduFetch<ClassKBListResponse>(
    `/classes/${classId}/knowledge-bases`,
  );
}

export function grantKBToClass(
  classId: string,
  kbId: string,
): Promise<GrantKBResult> {
  return eduFetch<GrantKBResult>(`/classes/${classId}/knowledge-bases`, {
    method: "POST",
    body: JSON.stringify({ kb_id: kbId }),
  });
}

export function revokeKBFromClass(
  classId: string,
  kbId: string,
): Promise<RevokeKBResult> {
  return eduFetch<RevokeKBResult>(
    `/classes/${classId}/knowledge-bases/${kbId}`,
    { method: "DELETE" },
  );
}

// ── 学情分析 ────────────────────────────────────────────────────────────────

export function getMasteryAnalytics(classId: string): Promise<MasteryMapData> {
  return eduFetch(`/classes/${classId}/analytics/mastery`);
}

// F9：L2/L3 多源学情分析（掌握度=L3 强度词，维度=L2/L3 计频，可选 LLM 归纳）
export interface DimensionItem {
  text: string;
  student_count: number;
  students: string[];
}
export interface ClassLearningData {
  class_id: string;
  total_students: number;
  students_with_memory: number;
  misconceptions: DimensionItem[];
  mastered: DimensionItem[];
  weak_points: DimensionItem[];
  topics: DimensionItem[];
  study_styles: DimensionItem[];
  knowledge_levels: DimensionItem[];
  recent_summary: DimensionItem[];
  knowledge_scope: DimensionItem[];
  mastery_distribution: Record<string, number>;
  rhythm_distribution: Record<string, number>;
  llm_patterns: { type: string; description: string; count: number }[];
  llm_degraded: boolean;
  /** "no_material"=无料可归纳 | "llm_error"=LLM 失败 | ""=正常 */
  llm_degrade_reason?: string;
  /** 本次归纳实际覆盖的学生数 */
  llm_sampled_students?: number;
}

export function getLearningAnalytics(
  classId: string,
  useLlm = false,
): Promise<ClassLearningData> {
  return eduFetch(
    `/classes/${classId}/analytics/learning?use_llm=${useLlm}`,
  );
}

// F10：知识点归并学情分析（LLM 自动抽取知识点 + 四类分析结果）
export interface KpMatrixRow {
  kp_name: string;
  strong: number;
  mastered: number;
  learning: number;
  struggling: number;
  total_tracked: number;
  mastery_rate: number;
}

export interface MisconceptionTop {
  kp_name: string;
  description: string;
  student_count: number;
}

export interface StudentProfile {
  uid: string;
  has_record: boolean;
  top_kp: string;
  weak_kps: string[];
  rhythm_signal: string;
  attention: boolean;
}

export interface KnowledgeAnalysisData {
  class_id: string;
  total_students: number;
  tracked_students: number;
  excluded_students: number;
  kp_matrix: KpMatrixRow[];
  misconceptions: MisconceptionTop[];
  student_profiles: StudentProfile[];
  summary: string;
  degraded: boolean;
  degrade_reason: string;
}

export function getKnowledgeAnalytics(
  classId: string,
  useLlm = true,
): Promise<KnowledgeAnalysisData> {
  return eduFetch(
    `/classes/${classId}/analytics/knowledge?use_llm=${useLlm}`,
  );
}

export function getErrorAnalytics(classId: string): Promise<ErrorPattern[]> {
  return eduFetch(`/classes/${classId}/analytics/errors`);
}

export function getLoadAnalytics(
  classId: string,
): Promise<{ total_due_review: number; top_bottlenecks: { id: string; name: string; due_review_count: number }[] }> {
  return eduFetch(`/classes/${classId}/analytics/load`);
}

export function getTiersAnalytics(classId: string): Promise<TiersData> {
  return eduFetch(`/classes/${classId}/analytics/tiers`);
}

// ── 报表 ────────────────────────────────────────────────────────────────────

export function generateReport(
  classId: string,
  fmt: "csv" | "xlsx" | "md",
  opts: { period_days?: number; chapter?: string; anonymize?: boolean } = {},
): Promise<{ task_id: string }> {
  const params = new URLSearchParams({ fmt });
  if (opts.period_days) params.set("period_days", String(opts.period_days));
  if (opts.chapter) params.set("chapter", opts.chapter);
  params.set("anonymize", String(opts.anonymize ?? true));
  return eduFetch(`/classes/${classId}/reports/generate?${params.toString()}`, {
    method: "POST",
  });
}

export function getReportStatus(
  classId: string,
  taskId: string,
): Promise<ReportStatusData> {
  return eduFetch(`/classes/${classId}/reports/status/${taskId}`);
}

export function getWrongQuestionsSummary(classId: string): Promise<WrongQuestionSummary[]> {
  return eduFetch(`/classes/${classId}/reports/wrong-questions`);
}

export function getStudentDetail(
  classId: string,
  uid: string,
): Promise<{ student_uid: string; wrong_questions: object[]; mastery_progress: object[] }> {
  return eduFetch(`/classes/${classId}/reports/student/${uid}`);
}

export function getAdvice(
  classId: string,
  type: "next_class" | "homework" | "review" | "priority",
): Promise<AdviceData> {
  return eduFetch(`/classes/${classId}/reports/advice?type=${type}`);
}

export function getReportHistory(classId: string): Promise<PushHistoryItem[]> {
  return eduFetch(`/classes/${classId}/reports/history`);
}

/**
 * 导出报表：后端返回 Content-Disposition: attachment 的 zip，
 * 前端转为 Blob 后触发浏览器下载（验收要求）。
 */
export async function downloadReport(
  classId: string,
  fmt: "csv" | "xlsx" | "md",
): Promise<void> {
  const res = await apiFetch(
    apiUrl(`/api/edu/classes/${classId}/reports/export?format=${fmt}`),
    { method: "POST" },
  );
  if (!res.ok) {
    throw new Error(`导出失败（${res.status}）`);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `edu_report_${classId}.zip`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

// ── IAE 队列 ─────────────────────────────────────────────────────────────────

export function getIaePending(classId: string): Promise<IaePendingCard[]> {
  return eduFetch(`/iae/pending?class_id=${encodeURIComponent(classId)}`);
}

export function confirmIae(
  confId: string,
  action: "confirm" | "correct" | "mark_cross",
  opts: { correct_subject?: string; subjects?: string[] } = {},
): Promise<{ conf_id: string; action: string }> {
  return eduFetch(`/iae/confirm/${confId}`, {
    method: "POST",
    body: JSON.stringify({ action, ...opts }),
  });
}

export function getIaeStats(classId: string): Promise<IaeStatsData> {
  return eduFetch(`/iae/stats?class_id=${encodeURIComponent(classId)}`);
}

// ── 家长域 ───────────────────────────────────────────────────────────────────

export function createParentLink(payload: {
  student_uid: string;
  routes: { channel: string; id: string }[];
  policy: { cadence: string; day: number; hour: number };
  parent_uid?: string | null;
}): Promise<ParentLinkData> {
  return eduFetch("/parents/links", { method: "POST", body: JSON.stringify(payload) });
}

export function listParentLinks(studentUid: string): Promise<ParentLinkData[]> {
  return eduFetch(`/parents/${studentUid}/links`);
}

export function updateParentLink(
  linkId: string,
  policy: { cadence: string; day: number; hour: number },
): Promise<{ link_id: string; updated: boolean }> {
  return eduFetch(`/parents/links/${linkId}`, {
    method: "PATCH",
    body: JSON.stringify({ policy }),
  });
}

export function deleteParentLink(linkId: string): Promise<{ link_id: string; deleted: boolean }> {
  return eduFetch(`/parents/links/${linkId}`, { method: "DELETE" });
}

export function pushParentReports(classId: string): Promise<{
  class_id: string;
  trigger: string;
  sent: number;
  archived: number;
  failed: { student_uid: string; channel: string; error: string }[];
}> {
  return eduFetch("/parents/push", {
    method: "POST",
    body: JSON.stringify({ class_id: classId }),
  });
}

export function getParentPushHistory(classId?: string): Promise<PushHistoryItem[]> {
  const query = classId ? `?class_id=${encodeURIComponent(classId)}` : "";
  return eduFetch(`/parents/push/history${query}`);
}
