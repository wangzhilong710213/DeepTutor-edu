"use client";

/**
 * 报表中心：ReportExportPanel + 教学建议 + 历史报表。
 */

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import ReportExportPanel from "@/components/edu/ReportExportPanel";
import {
  getAdvice,
  getReportHistory,
  type AdviceData,
  type PushHistoryItem,
} from "@/lib/edu-api";

const ADVICE_TABS = [
  { type: "next_class", label: "下节课" },
  { type: "homework", label: "分层作业" },
  { type: "review", label: "间隔复习" },
  { type: "priority", label: "个辅优先" },
] as const;

export default function ClassReportsPage() {
  const params = useParams<{ class_id: string }>();
  const classId = params.class_id;
  const [adviceType, setAdviceType] =
    useState<(typeof ADVICE_TABS)[number]["type"]>("next_class");
  // 带类型标签的建议缓存：切换 tab 后仅渲染与当前类型匹配的数据，
  // 避免在 effect 内同步 setState 重置旧值。
  const [advice, setAdvice] = useState<{
    type: (typeof ADVICE_TABS)[number]["type"];
    data: AdviceData;
  } | null>(null);
  const [history, setHistory] = useState<PushHistoryItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getAdvice(classId, adviceType)
      .then((data) => {
        setError(null);
        setAdvice({ type: adviceType, data });
      })
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "建议加载失败"),
      );
  }, [classId, adviceType]);

  useEffect(() => {
    getReportHistory(classId)
      .then(setHistory)
      .catch(() => setHistory([]));
  }, [classId]);

  return (
    <div className="space-y-6">
      <ReportExportPanel classId={classId} />

      <section className="rounded-lg border border-[var(--border)] p-3">
        <h2 className="text-sm font-medium text-[var(--foreground)]">教学建议</h2>
        <div className="mt-2 flex flex-wrap gap-2">
          {ADVICE_TABS.map((tab) => (
            <button
              key={tab.type}
              type="button"
              onClick={() => setAdviceType(tab.type)}
              className={`rounded-md border px-3 py-1.5 text-xs transition-colors ${
                adviceType === tab.type
                  ? "border-[var(--primary)] bg-[var(--primary)]/10 text-[var(--foreground)]"
                  : "border-[var(--border)] text-[var(--muted-foreground)] hover:border-[var(--primary)]"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
        {error && <p className="mt-2 text-xs text-[var(--destructive)]">{error}</p>}
        {advice && advice.type === adviceType ? (
          <div className="mt-3 space-y-2">
            <h3 className="text-sm font-medium text-[var(--foreground)]">
              {advice.data.title}
            </h3>
            <ul className="list-inside list-disc space-y-1 text-xs text-[var(--muted-foreground)]">
              {advice.data.items.map((item, index) => (
                <li key={index}>{item}</li>
              ))}
            </ul>
          </div>
        ) : (
          !error && (
            <div className="mt-3 flex justify-center text-[var(--muted-foreground)]">
              <Loader2 className="h-4 w-4 animate-spin" />
            </div>
          )
        )}
      </section>

      <section>
        <h2 className="text-sm font-medium text-[var(--foreground)]">
          历史报表（{history.length}）
        </h2>
        {history.length === 0 ? (
          <p className="mt-2 text-xs text-[var(--muted-foreground)]">暂无历史报表</p>
        ) : (
          <ul className="mt-2 space-y-1">
            {history.slice(0, 20).map((item) => (
              <li
                key={item.report_id}
                className="flex items-center justify-between rounded bg-[var(--muted)]/60 px-3 py-2 text-xs"
              >
                <span className="text-[var(--foreground)]">
                  {item.report_type}
                </span>
                <span className="text-[var(--muted-foreground)]">
                  {new Date(item.generated_at * 1000).toLocaleString()}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
