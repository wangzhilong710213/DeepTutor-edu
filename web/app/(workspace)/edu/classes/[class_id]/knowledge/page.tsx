"use client";

/**
 * 知识管理：为班级关联/解关联知识库，控制学生可访问的 KB 范围。
 */

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  BookOpen,
  CheckCircle2,
  Loader2,
  Plus,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  grantKBToClass,
  listClassKnowledgeBases,
  revokeKBFromClass,
  type KBStatusInfo,
} from "@/lib/edu-api";

export default function ClassKnowledgePage() {
  const params = useParams<{ class_id: string }>();
  const classId = params.class_id;

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [mainKb, setMainKb] = useState<KBStatusInfo | null>(null);
  const [extraKbs, setExtraKbs] = useState<KBStatusInfo[]>([]);
  const [availableKbs, setAvailableKbs] = useState<KBStatusInfo[]>([]);
  const [grantBusy, setGrantBusy] = useState<string | null>(null);
  const [revokeBusy, setRevokeBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const refresh = useCallback(() => {
    setLoading(true);
    setError(null);
    listClassKnowledgeBases(classId)
      .then((data) => {
        setMainKb(data.main_kb);
        setExtraKbs(data.extra_kbs);
        setAvailableKbs(data.available_kbs);
      })
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "加载失败"),
      )
      .finally(() => setLoading(false));
  }, [classId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleGrant = async (kbId: string) => {
    setGrantBusy(kbId);
    setError(null);
    setMessage(null);
    try {
      const result = await grantKBToClass(classId, kbId);
      if (result.errors.length > 0) {
        setError(
          `部分授权失败: ${result.errors.map((e) => e.error).join("; ")}`,
        );
      }
      if (result.added.length > 0) {
        setMessage(`已授权 ${result.added.length} 名学生`);
      }
      refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "授权失败");
    } finally {
      setGrantBusy(null);
    }
  };

  const handleRevoke = async (kbId: string) => {
    setRevokeBusy(kbId);
    setError(null);
    setMessage(null);
    try {
      const result = await revokeKBFromClass(classId, kbId);
      if (result.errors.length > 0) {
        setError(
          `部分回收失败: ${result.errors.map((e) => e.error).join("; ")}`,
        );
      }
      if (result.revoked.length > 0) {
        setMessage(`已撤销 ${result.revoked.length} 名学生的访问`);
      }
      refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "撤销失败");
    } finally {
      setRevokeBusy(null);
    }
  };

  if (loading) {
    return (
      <div className="flex justify-center py-12 text-[var(--muted-foreground)]">
        <Loader2 className="h-5 w-5 animate-spin" />
      </div>
    );
  }

  if (error) {
    return <p className="text-sm text-[var(--destructive)]">{error}</p>;
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      {/* 主知识库 */}
      <section className="rounded-lg border border-[var(--border)] p-4">
        <h2 className="flex items-center gap-2 text-sm font-medium text-[var(--foreground)]">
          <BookOpen className="h-4 w-4" />
          主知识库（班级创建时自动生成）
        </h2>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          此知识库在班级创建时自动绑定，所有学生默认可访问
        </p>
        {mainKb ? (
          <div className="mt-3 flex items-center gap-2 rounded-md border border-emerald-500/20 bg-emerald-500/5 px-3 py-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <div className="min-w-0">
              <span className="text-sm font-medium text-[var(--foreground)]">
                {mainKb.kb_id}
              </span>
              <span className="ml-2 rounded bg-[var(--muted)] px-1.5 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                {mainKb.rag_provider}
              </span>
              <span className="ml-1 text-xs text-[var(--muted-foreground)]">
                {mainKb.doc_count !== null ? `${mainKb.doc_count} 文档` : ""}
              </span>
            </div>
          </div>
        ) : (
          <div className="mt-3 flex items-center gap-2 rounded-md border border-amber-500/20 bg-amber-500/5 px-3 py-2">
            <XCircle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
            <span className="text-sm text-[var(--muted-foreground)]">
              主知识库未就绪
            </span>
          </div>
        )}
      </section>

      {/* 附加知识库 */}
      <section className="rounded-lg border border-[var(--border)] p-4">
        <div className="flex items-center justify-between">
          <h2 className="flex items-center gap-2 text-sm font-medium text-[var(--foreground)]">
            <BookOpen className="h-4 w-4" />
            附加知识库（{extraKbs.length} 个）
          </h2>
        </div>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          教师手动关联的知识库，授权后班级所有学生可见
        </p>

        {extraKbs.length === 0 ? (
          <p className="mt-3 text-xs text-[var(--muted-foreground)]">
            暂无附加知识库，从下方添加
          </p>
        ) : (
          <ul className="mt-3 space-y-2">
            {extraKbs.map((kb) => (
              <li
                key={kb.kb_id}
                className="flex items-center justify-between rounded-md border border-[var(--border)] px-3 py-2"
              >
                <div className="min-w-0 flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <span className="truncate text-sm font-medium text-[var(--foreground)]">
                    {kb.kb_id}
                  </span>
                  <span className="shrink-0 rounded bg-[var(--muted)] px-1.5 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                    {kb.rag_provider}
                  </span>
                  {kb.doc_count !== null && (
                    <span className="text-xs text-[var(--muted-foreground)]">
                      {kb.doc_count} 文档
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => void handleRevoke(kb.kb_id)}
                  disabled={revokeBusy === kb.kb_id}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-[var(--destructive)] transition-colors hover:bg-red-500/10 disabled:opacity-50"
                >
                  {revokeBusy === kb.kb_id ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Trash2 className="h-3 w-3" />
                  )}
                  移除
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* 添加知识库 */}
      <section className="rounded-lg border border-[var(--border)] p-4">
        <h2 className="flex items-center gap-2 text-sm font-medium text-[var(--foreground)]">
          <Plus className="h-4 w-4" />
          添加知识库
        </h2>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          从教师可用的知识库中选择，授权后班级所有学生可访问
        </p>

        {availableKbs.length === 0 ? (
          <p className="mt-3 text-xs text-[var(--muted-foreground)]">
            没有更多可用的知识库
          </p>
        ) : (
          <div className="mt-3 space-y-2">
            {availableKbs.map((kb) => (
              <div
                key={kb.kb_id}
                className="flex items-center justify-between rounded-md border border-[var(--border)] px-3 py-2"
              >
                <div className="min-w-0 flex items-center gap-2">
                  <BookOpen className="h-4 w-4 shrink-0 text-[var(--muted-foreground)]" />
                  <span className="truncate text-sm text-[var(--foreground)]">
                    {kb.kb_id}
                  </span>
                  <span className="shrink-0 rounded bg-[var(--muted)] px-1.5 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                    {kb.rag_provider}
                  </span>
                  {kb.doc_count !== null && (
                    <span className="text-xs text-[var(--muted-foreground)]">
                      {kb.doc_count} 文档
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => void handleGrant(kb.kb_id)}
                  disabled={grantBusy === kb.kb_id}
                  className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs font-medium text-[var(--primary-foreground)] transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {grantBusy === kb.kb_id ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Plus className="h-3 w-3" />
                  )}
                  授权
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      {message && (
        <p className="text-sm text-emerald-600 dark:text-emerald-400">
          {message}
        </p>
      )}
      {error && <p className="text-sm text-[var(--destructive)]">{error}</p>}
    </div>
  );
}
