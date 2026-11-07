"use client";

/**
 * StudentTierPanel — 学生分层（A/B/C 层分布）。
 * A：整体掌握率 ≥80%；B：50-80%；C：<50%。
 */

import type { TiersData } from "@/lib/edu-api";

interface StudentTierPanelProps {
  tiers: TiersData;
  className?: string;
}

const TIER_META = [
  { key: "A", label: "A 层 · 巩固拓展", color: "bg-emerald-500", hint: "≥80%" },
  { key: "B", label: "B 层 · 基础巩固", color: "bg-amber-500", hint: "50-80%" },
  { key: "C", label: "C 层 · 查漏补缺", color: "bg-red-500", hint: "<50%" },
] as const;

export default function StudentTierPanel({
  tiers,
  className = "",
}: StudentTierPanelProps) {
  const total = TIER_META.reduce(
    (sum, meta) => sum + (tiers.counts[meta.key] ?? 0),
    0,
  );

  return (
    <div className={`rounded-lg border border-[var(--border)] p-3 ${className}`}>
      <h3 className="text-sm font-medium text-[var(--foreground)]">学生分层</h3>
      {total === 0 ? (
        <p className="mt-2 text-xs text-[var(--muted-foreground)]">
          暂无学生数据
        </p>
      ) : (
        <div className="mt-2 flex h-3 overflow-hidden rounded-full">
          {TIER_META.map((meta) => {
            const count = tiers.counts[meta.key] ?? 0;
            if (count === 0) return null;
            return (
              <div
                key={meta.key}
                className={meta.color}
                style={{ width: `${(count / total) * 100}%` }}
              />
            );
          })}
        </div>
      )}
      <ul className="mt-3 space-y-1.5">
        {TIER_META.map((meta) => (
          <li key={meta.key} className="flex items-center gap-2 text-xs">
            <span className={`h-2.5 w-2.5 rounded-sm ${meta.color}`} />
            <span className="text-[var(--foreground)]">
              {meta.label}（{meta.hint}）
            </span>
            <span className="ml-auto font-semibold text-[var(--foreground)]">
              {tiers.counts[meta.key] ?? 0} 人
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
