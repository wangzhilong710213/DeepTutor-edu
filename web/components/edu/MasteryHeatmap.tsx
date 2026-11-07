"use client";

/**
 * MasteryHeatmap — 掌握度热力图（X=章节, 颜色=掌握率 0%红 → 100%绿）。
 *
 * 用 CSS 网格渲染（不新增图表依赖）；点击格子展开该 objective 的
 * 错误模式详情（onCellClick 回调由页面注入）。
 */

import { useMemo, useState } from "react";
import { ChevronRight } from "lucide-react";
import type { ObjectiveStats } from "@/lib/edu-api";

interface MasteryHeatmapProps {
  objectives: ObjectiveStats[];
  /** 点击格子时回调（展开错误模式详情） */
  onCellClick?: (objective: ObjectiveStats) => void;
  className?: string;
}

/** 掌握率 → 颜色（0% 红 → 50% 黄 → 100% 绿） */
function masteryColor(rate: number): string {
  const clamped = Math.max(0, Math.min(1, rate));
  const hue = Math.round(clamped * 120); // 0=红 120=绿
  return `hsl(${hue}, 72%, 45%)`;
}

export default function MasteryHeatmap({
  objectives,
  onCellClick,
  className = "",
}: MasteryHeatmapProps) {
  const [selected, setSelected] = useState<ObjectiveStats | null>(null);

  // X 轴：章节（按首次出现顺序），Y 轴：按 bottleneck 排序的 objectives
  const chapters = useMemo(() => {
    const seen: string[] = [];
    for (const item of objectives) {
      if (item.chapter && !seen.includes(item.chapter)) {
        seen.push(item.chapter);
      }
    }
    return seen;
  }, [objectives]);

  if (objectives.length === 0) {
    return (
      <p className="text-sm text-[var(--muted-foreground)]">
        暂无掌握度数据（请先在班级中绑定 Mastery Path）
      </p>
    );
  }

  const handleCellClick = (objective: ObjectiveStats) => {
    setSelected(objective);
    onCellClick?.(objective);
  };

  return (
    <div className={`space-y-3 ${className}`}>
      <div className="overflow-x-auto">
        <table className="w-full border-separate border-spacing-1 text-xs">
          <thead>
            <tr>
              <th className="text-left font-medium text-[var(--muted-foreground)] px-1">
                知识点
              </th>
              {chapters.map((chapter) => (
                <th
                  key={chapter}
                  className="px-1 font-medium text-[var(--muted-foreground)] whitespace-nowrap"
                >
                  {chapter}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {objectives.map((objective) => (
              <tr key={objective.id}>
                <td className="px-1 whitespace-nowrap text-[var(--foreground)]">
                  {objective.name}
                  {objective.false_mastered > 0 && (
                    <span className="ml-1 rounded bg-[var(--destructive)]/15 px-1 text-[10px] text-[var(--destructive)]">
                      假掌握 {objective.false_mastered}
                    </span>
                  )}
                </td>
                {chapters.map((chapter) => {
                  const active = objective.chapter === chapter;
                  const rate = objective.mastery_rate;
                  return (
                    <td key={chapter} className="p-0">
                      <button
                        type="button"
                        onClick={() => handleCellClick(objective)}
                        disabled={!active}
                        aria-label={
                          active
                            ? `${objective.name}：掌握率 ${(rate * 100).toFixed(0)}%（${objective.mastered}/${objective.total}）`
                            : undefined
                        }
                        className="h-9 w-full min-w-[64px] rounded-md transition-transform hover:scale-[1.03] disabled:cursor-default disabled:opacity-20"
                        style={{ backgroundColor: active ? masteryColor(rate) : "var(--muted)" }}
                      />
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {selected && (
        <div className="rounded-lg border border-[var(--border)] p-3 text-xs text-[var(--muted-foreground)]">
          <div className="flex items-center gap-1 font-medium text-[var(--foreground)]">
            <ChevronRight className="h-3 w-3" />
            {selected.name}（{selected.chapter}）
          </div>
          <p className="mt-1">
            掌握 {selected.mastered}/{selected.total} · 学习中 {selected.learning} · 未开始{" "}
            {selected.new} · 待复习 {selected.due_review_count} · 假掌握{" "}
            {selected.false_mastered}
          </p>
        </div>
      )}
    </div>
  );
}
