"use client";

/**
 * IAEConfirmCard — 归因确认卡片。
 *
 * 展示：会话摘要（非 L1 原文）+ IAE 建议学科 + 置信度；
 * 冲突警告：conflict==true 时显示橙色提示；
 * 三操作按钮：✅ 确认 ｜ ✏️ 纠正 ｜ 🔀 跨学科。
 */

import { useState } from "react";
import { AlertTriangle, Check, Pencil, Shuffle } from "lucide-react";
import Button from "@/components/ui/Button";
import type { IaePendingCard } from "@/lib/edu-api";

interface IAEConfirmCardProps {
  card: IaePendingCard;
  onConfirm: (confId: string) => Promise<void>;
  onCorrect: (confId: string, subject: string) => Promise<void>;
  onMarkCross: (confId: string, subjects: string[]) => Promise<void>;
  className?: string;
}

export default function IAEConfirmCard({
  card,
  onConfirm,
  onCorrect,
  onMarkCross,
  className = "",
}: IAEConfirmCardProps) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [correctSubject, setCorrectSubject] = useState("");
  const [crossSubjects, setCrossSubjects] = useState("");

  const run = async (action: string, fn: () => Promise<void>) => {
    setBusy(action);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : "操作失败");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div
      className={`rounded-lg border border-[var(--border)] p-3 ${className}`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-sm text-[var(--foreground)]">
            {card.summary || "（无摘要）"}
          </p>
          <p className="mt-1 text-xs text-[var(--muted-foreground)]">
            建议学科：
            <span className="font-semibold text-[var(--foreground)]">
              {card.suggested_subject}
            </span>
            <span className="ml-2">
              置信度 {(card.confidence * 100).toFixed(0)}%
            </span>
          </p>
        </div>
        {card.conflict && (
          <span className="inline-flex shrink-0 items-center gap-1 rounded bg-orange-500/15 px-2 py-1 text-xs font-medium text-orange-500">
            <AlertTriangle className="h-3 w-3" />
            学科冲突
          </span>
        )}
      </div>

      {error && (
        <p className="mt-2 text-xs text-[var(--destructive)]">{error}</p>
      )}

      {editing && (
        <div className="mt-2 space-y-2">
          <input
            value={correctSubject}
            onChange={(event) => setCorrectSubject(event.target.value)}
            placeholder="纠正后的学科（如 physics）"
            className="w-full rounded-md border border-[var(--border)] bg-transparent px-2 py-1 text-xs"
          />
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={!correctSubject.trim()}
              loading={busy === "correct"}
              onClick={() =>
                run("correct", () => onCorrect(card.conf_id, correctSubject.trim()))
              }
            >
              提交纠正
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
              取消
            </Button>
          </div>
        </div>
      )}

      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          size="sm"
          icon={<Check className="h-3.5 w-3.5" />}
          loading={busy === "confirm"}
          onClick={() => run("confirm", () => onConfirm(card.conf_id))}
        >
          确认
        </Button>
        <Button
          size="sm"
          variant="ghost"
          icon={<Pencil className="h-3.5 w-3.5" />}
          onClick={() => {
            setEditing(!editing);
            setCrossSubjects("");
          }}
        >
          纠正
        </Button>
        <div className="flex items-center gap-2">
          <input
            value={crossSubjects}
            onChange={(event) => setCrossSubjects(event.target.value)}
            placeholder="跨学科列表，逗号分隔"
            className="w-40 rounded-md border border-[var(--border)] bg-transparent px-2 py-1 text-xs"
          />
          <Button
            size="sm"
            variant="ghost"
            icon={<Shuffle className="h-3.5 w-3.5" />}
            disabled={!crossSubjects.trim()}
            loading={busy === "cross"}
            onClick={() =>
              run("cross", () =>
                onMarkCross(
                  card.conf_id,
                  crossSubjects
                    .split(/[,，]/)
                    .map((item) => item.trim())
                    .filter(Boolean),
                ),
              )
            }
          >
            跨学科
          </Button>
        </div>
      </div>
    </div>
  );
}
