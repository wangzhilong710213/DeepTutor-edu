"use client";

/**
 * 归因确认队列：IAEConfirmCard 列表 + 本周统计。
 */

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import IAEConfirmCard from "@/components/edu/IAEConfirmCard";
import {
  confirmIae,
  getIaePending,
  getIaeStats,
  type IaePendingCard,
  type IaeStatsData,
} from "@/lib/edu-api";

export default function ClassIaePage() {
  const params = useParams<{ class_id: string }>();
  const classId = params.class_id;
  const [cards, setCards] = useState<IaePendingCard[]>([]);
  const [stats, setStats] = useState<IaeStatsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // 状态更新全部发生在 promise 回调中（不违反 set-state-in-effect 规则）
  const load = () => {
    getIaePending(classId)
      .then(setCards)
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "加载失败"),
      )
      .finally(() => setLoading(false));
    getIaeStats(classId)
      .then(setStats)
      .catch(() => setStats(null));
  };

  useEffect(load, [classId]);

  const refreshAfterAction = () => {
    setLoading(true); // 事件处理器内同步 setState 是允许的
    load();
  };

  const handleConfirm = async (confId: string) => {
    await confirmIae(confId, "confirm");
    refreshAfterAction();
  };

  const handleCorrect = async (confId: string, subject: string) => {
    await confirmIae(confId, "correct", { correct_subject: subject });
    refreshAfterAction();
  };

  const handleMarkCross = async (confId: string, subjects: string[]) => {
    await confirmIae(confId, "mark_cross", { subjects });
    refreshAfterAction();
  };

  return (
    <div className="mx-auto max-w-2xl">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold text-[var(--foreground)]">
          归因确认队列
        </h1>
        {stats && (
          <p className="text-xs text-[var(--muted-foreground)]">
            本周确认 {stats.week_confirmed} 条，准确率{" "}
            {(stats.accuracy * 100).toFixed(0)}%
          </p>
        )}
      </div>

      {error && <p className="mt-3 text-sm text-[var(--destructive)]">{error}</p>}
      {loading ? (
        <div className="mt-8 flex justify-center text-[var(--muted-foreground)]">
          <Loader2 className="h-5 w-5 animate-spin" />
        </div>
      ) : cards.length === 0 ? (
        <p className="mt-8 text-sm text-[var(--muted-foreground)]">
          暂无待确认的学科归因（IAE 会在置信度不足时生成待确认卡片）
        </p>
      ) : (
        <div className="mt-4 space-y-3">
          {cards.map((card) => (
            <IAEConfirmCard
              key={card.conf_id}
              card={card}
              onConfirm={handleConfirm}
              onCorrect={handleCorrect}
              onMarkCross={handleMarkCross}
            />
          ))}
        </div>
      )}
    </div>
  );
}
