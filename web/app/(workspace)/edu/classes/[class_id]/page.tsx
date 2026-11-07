"use client";

/**
 * 班级概览：基本信息 + 学生数 + 快捷入口。
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { BarChart3, FileText, Loader2, Users } from "lucide-react";
import { getClass, getLoadAnalytics, type ClassRecord } from "@/lib/edu-api";

export default function ClassOverviewPage() {
  const params = useParams<{ class_id: string }>();
  const classId = params.class_id;
  const [record, setRecord] = useState<ClassRecord | null>(null);
  const [load, setLoad] = useState<{ total_due_review: number } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getClass(classId)
      .then(setRecord)
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "加载失败"),
      );
    getLoadAnalytics(classId)
      .then(setLoad)
      .catch(() => setLoad(null));
  }, [classId]);

  if (error) {
    return <p className="text-sm text-[var(--destructive)]">{error}</p>;
  }
  if (!record) {
    return (
      <div className="flex justify-center text-[var(--muted-foreground)]">
        <Loader2 className="h-5 w-5 animate-spin" />
      </div>
    );
  }

  const links = [
    {
      href: `/edu/classes/${classId}/analytics`,
      label: "学情分析",
      icon: BarChart3,
      description: "掌握度地图 · 错误模式 · 学生分层",
    },
    {
      href: `/edu/classes/${classId}/reports`,
      label: "报表中心",
      icon: FileText,
      description: "三张报表导出与历史",
    },
    {
      href: `/edu/classes/${classId}/students`,
      label: "学生管理",
      icon: Users,
      description: "CSV 导入 · 入班码",
    },
  ];

  return (
    <div className="mx-auto max-w-3xl">
      <h1 className="text-xl font-semibold text-[var(--foreground)]">
        {record.name}
      </h1>
      <p className="mt-1 text-sm text-[var(--muted-foreground)]">
        学科 {record.subject_id} · {record.term} · 班级 ID {record.class_id}
      </p>
      {load && (
        <p className="mt-1 text-sm text-[var(--muted-foreground)]">
          本周到期复习任务：{load.total_due_review} 项
        </p>
      )}
      <div className="mt-5 grid gap-3 sm:grid-cols-3">
        {links.map((link) => {
          const Icon = link.icon;
          return (
            <Link
              key={link.href}
              href={link.href}
              className="rounded-lg border border-[var(--border)] p-4 transition-colors hover:bg-[var(--muted)]/60"
            >
              <Icon className="h-5 w-5 text-[var(--primary)]" />
              <h2 className="mt-2 font-medium text-[var(--foreground)]">
                {link.label}
              </h2>
              <p className="mt-1 text-xs text-[var(--muted-foreground)]">
                {link.description}
              </p>
            </Link>
          );
        })}
      </div>
    </div>
  );
}
