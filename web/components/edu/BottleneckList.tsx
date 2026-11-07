"use client";

/**
 * BottleneckList — 瓶颈知识点列表（含错误模式卡片）。
 * 数据：MasteryMap（按 bottleneck_score 降序）+ ErrorPatternAnalyzer 输出。
 */

import { AlertTriangle, Users } from "lucide-react";
import type { ErrorPattern, ObjectiveStats } from "@/lib/edu-api";

interface BottleneckListProps {
  objectives: ObjectiveStats[];
  patterns: ErrorPattern[];
  className?: string;
}

export default function BottleneckList({
  objectives,
  patterns,
  className = "",
}: BottleneckListProps) {
  const top = objectives.slice(0, 5);
  if (top.length === 0) {
    return (
      <p className="text-sm text-[var(--muted-foreground)]">暂无瓶颈知识点</p>
    );
  }
  const patternsByObjective = new Map<string, ErrorPattern[]>();
  for (const pattern of patterns) {
    const list = patternsByObjective.get(pattern.objective_id) ?? [];
    list.push(pattern);
    patternsByObjective.set(pattern.objective_id, list);
  }

  return (
    <ul className={`space-y-2 ${className}`}>
      {top.map((objective, index) => {
        const objectivePatterns = patternsByObjective.get(objective.id) ?? [];
        return (
          <li
            key={objective.id}
            className="rounded-lg border border-[var(--border)] p-3"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-[var(--muted)] text-xs font-semibold">
                  {index + 1}
                </span>
                <div>
                  <p className="text-sm font-medium text-[var(--foreground)]">
                    {objective.name}
                  </p>
                  <p className="text-xs text-[var(--muted-foreground)]">
                    {objective.chapter}
                  </p>
                </div>
              </div>
              <div className="text-right text-xs text-[var(--muted-foreground)]">
                <p className="font-semibold text-[var(--foreground)]">
                  {(objective.bottleneck_score * 100).toFixed(0)} 瓶颈分
                </p>
                <p className="mt-0.5 inline-flex items-center gap-1">
                  <Users className="h-3 w-3" />
                  {objective.learning + objective.new} 人未掌握 / {objective.total} 人
                </p>
              </div>
            </div>
            {objectivePatterns.length > 0 && (
              <div className="mt-2 space-y-1">
                {objectivePatterns.map((pattern, patternIndex) => (
                  <div
                    key={`${pattern.type}-${patternIndex}`}
                    className="flex items-center gap-2 rounded bg-[var(--muted)]/60 px-2 py-1 text-xs"
                  >
                    <AlertTriangle className="h-3 w-3 shrink-0 text-[var(--destructive)]" />
                    <span className="font-medium text-[var(--foreground)]">
                      {pattern.type}
                    </span>
                    <span className="truncate text-[var(--muted-foreground)]">
                      {pattern.description}
                    </span>
                    <span className="ml-auto shrink-0 text-[var(--muted-foreground)]">
                      {pattern.count} 人
                    </span>
                  </div>
                ))}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
