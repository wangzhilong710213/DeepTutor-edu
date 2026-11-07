"use client";

/**
 * 学情分析看板（F9）：以 L2/L3 三层记忆为唯一数据源的多源学情面板。
 *
 * - 掌握度档位（L3 scope/recent 强度词）· 学习节奏（L2/L3 meta 时间戳）
 * - 误解 / 掌握 / 薄弱 / 话题 / 学习风格 / 知识水平 / 近期 / 知识范围
 *   （L2/L3 全 surface/slot 计频 + 涉及学生数）
 * - 可选 LLM 归纳的班级典型模式
 *
 * Mastery Path 不再是学情主数据源：学生在掌握度功能上有数据时才在
 * 「掌握度热力图」可选区展示，缺省不影响本面板。
 */

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import {
  getKnowledgeAnalytics,
  type KpMatrixRow,
  type MisconceptionTop,
  type StudentProfile,
  type KnowledgeAnalysisData,
} from "@/lib/edu-api";

// 节奏档位中文标签
const RHYTHM_LABELS: Record<string, string> = {
  stable: "稳定",
  declining: "波动/减少",
  stagnant: "停滞",
  no_data: "无学习痕迹",
};

// 掌握度档位颜色（红→绿）
const MASTERY_COLORS: Record<string, string> = {
  struggling: "#ef4444",
  learning: "#f59e0b",
  mastered: "#10b981",
  strong: "#059669",
};

function KpMatrixRowView({ row }: { row: KpMatrixRow }) {
  const max = Math.max(row.strong + row.mastered + row.learning + row.struggling, 1);
  const bar = (n: number, color: string) => (
    <div className="h-2" style={{ width: `${(n / max) * 100}%`, backgroundColor: color }} />
  );
  return (
    <div className="rounded border border-[var(--border)] p-3">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-[var(--foreground)]">{row.kp_name}</span>
        <span className="text-xs text-[var(--muted-foreground)]">
          掌握率 {Math.round(row.mastery_rate * 100)}% · 追踪 {row.total_tracked} 人
        </span>
      </div>
      <div className="mt-2 flex gap-1">
        {bar(row.strong, MASTERY_COLORS.strong)}
        {bar(row.mastered, MASTERY_COLORS.mastered)}
        {bar(row.learning, MASTERY_COLORS.learning)}
        {bar(row.struggling, MASTERY_COLORS.struggling)}
      </div>
      <div className="mt-1 flex gap-3 text-[11px] text-[var(--muted-foreground)]">
        <span>熟练 {row.strong}</span>
        <span>掌握 {row.mastered}</span>
        <span>学习 {row.learning}</span>
        <span>薄弱 {row.struggling}</span>
      </div>
    </div>
  );
}

function MisconceptionList({ items }: { items: MisconceptionTop[] }) {
  return (
    <ul className="space-y-1.5">
      {items.length === 0 && (
        <li className="text-xs text-[var(--muted-foreground)]">暂无误解条目</li>
      )}
      {items.map((m, i) => (
        <li key={i} className="rounded border border-[var(--border)] p-2 text-xs">
          <div className="flex justify-between">
            <span className="font-medium text-[var(--foreground)]">{m.kp_name}</span>
            <span className="text-[var(--destructive)]">{m.student_count} 人</span>
          </div>
          <p className="mt-1 text-[var(--muted-foreground)]">{m.description}</p>
        </li>
      ))}
    </ul>
  );
}

function StudentProfileList({ items }: { items: StudentProfile[] }) {
  return (
    <div className="space-y-1.5">
      {items.map((p) => (
        <div
          key={p.uid}
          className={`flex items-center gap-2 rounded border p-2 text-xs ${
            p.attention ? "border-[var(--destructive)]/40" : "border-[var(--border)]"
          }`}
        >
          <span
            className={`h-2 w-2 rounded-full ${
              p.attention ? "bg-[var(--destructive)]" : "bg-[var(--muted-foreground)]"
            }`}
          />
          <span className="flex-1 text-[var(--foreground)]">
            {p.uid.slice(0, 12)}…{" "}
            {p.has_record ? "" : "(无记录，已排除出分母)"}
          </span>
          <span className="text-[var(--muted-foreground)]">
            {RHYTHM_LABELS[p.rhythm_signal] ?? p.rhythm_signal}
            {p.top_kp && p.top_kp !== "无薄弱点" ? ` · 薄弱:${p.top_kp}` : ""}
          </span>
        </div>
      ))}
    </div>
  );
}

export default function ClassAnalyticsPage() {
  const params = useParams<{ class_id: string }>();
  const classId = params.class_id;
  const [data, setData] = useState<KnowledgeAnalysisData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [llmOn, setLlmOn] = useState(true);

  const loadAll = useCallback(
    (useLlm: boolean) => {
      setError(null);
      getKnowledgeAnalytics(classId, useLlm)
        .then(setData)
        .catch((err: unknown) =>
          setError(err instanceof Error ? err.message : "加载失败"),
        );
    },
    [classId],
  );

  useEffect(() => {
    // Defer past the effect body: ``loadAll`` starts with ``setError(null)``,
    // and a synchronous setState here triggers a cascading render
    // (react-hooks/set-state-in-effect).
    const handle = setTimeout(() => loadAll(llmOn), 0);
    return () => clearTimeout(handle);
  }, [loadAll, llmOn]);

  if (error) {
    return <p className="text-sm text-[var(--destructive)]">{error}</p>;
  }
  if (!data) {
    return (
      <div className="flex justify-center text-[var(--muted-foreground)]">
        <Loader2 className="h-5 w-5 animate-spin" />
      </div>
    );
  }

  const toggleLlm = () => {
    const next = !llmOn;
    setLlmOn(next);
    loadAll(next);
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-[var(--foreground)]">
            学情分析（L2/L3 知识点归并）
          </h1>
          <p className="mt-1 text-xs text-[var(--muted-foreground)]">
            基于三层记忆 · 知识点由 AI 自动抽取 · {data.tracked_students}/
            {data.total_students} 名学生有记录
            {data.excluded_students > 0 &&
              ` · ${data.excluded_students} 名无记录（排除出分母）`}
          </p>
        </div>
        <button
          type="button"
          onClick={toggleLlm}
          className={`rounded-md border px-3 py-1.5 text-xs ${
            llmOn
              ? "border-[var(--primary)] text-[var(--primary)]"
              : "border-[var(--border)] text-[var(--muted-foreground)]"
          }`}
        >
          {llmOn ? "AI 归纳：开" : "AI 归纳：关"}
        </button>
      </div>

      {/* 降级提示 */}
      {data.degraded && (
        <p className="rounded bg-[var(--muted)] p-2 text-xs text-[var(--muted-foreground)]">
          {data.degrade_reason === "llm_error" &&
            "AI 归纳降级（LLM 不可用或超时），知识点为确定性条目级（未归并），人数统计真实。"}
          {data.degrade_reason === "llm_disabled" &&
            "AI 归纳已关闭，知识点为确定性条目级（未归并），人数统计真实。"}
          {data.degrade_reason === "no_material" && "班级无 L2/L3 学习痕迹可分析。"}
        </p>
      )}

      {/* 班级总结结论 */}
      {data.summary && (
        <section className="rounded-md border border-[var(--border)] bg-[var(--muted)] p-4">
          <h2 className="text-sm font-semibold text-[var(--foreground)]">
            班级总结结论
          </h2>
          <p className="mt-1 text-sm text-[var(--foreground)]">{data.summary}</p>
        </section>
      )}

      {/* ① 知识点掌握度矩阵 */}
      <section>
        <h2 className="text-base font-semibold text-[var(--foreground)]">
          知识点掌握度矩阵（最薄弱在前）
        </h2>
        <div className="mt-2 space-y-2">
          {data.kp_matrix.length === 0 ? (
            <p className="text-xs text-[var(--muted-foreground)]">
              暂无可分析的知识点数据。
            </p>
          ) : (
            data.kp_matrix.map((row) => (
              <KpMatrixRowView key={row.kp_name} row={row} />
            ))
          )}
        </div>
      </section>

      {/* ② 误解/错误模式 Top-N */}
      <section>
        <h2 className="text-base font-semibold text-[var(--foreground)]">
          误解 / 错误模式 Top-N
        </h2>
        <div className="mt-2">
          <MisconceptionList items={data.misconceptions} />
        </div>
      </section>

      {/* ③ 学生个辅画像 */}
      <section>
        <h2 className="text-base font-semibold text-[var(--foreground)]">
          学生个辅画像
        </h2>
        <div className="mt-2">
          <StudentProfileList items={data.student_profiles} />
        </div>
      </section>
    </div>
  );
}
