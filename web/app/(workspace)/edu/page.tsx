"use client";

/**
 * 教师控制台首页 —— 班级列表。
 */

import Link from "next/link";
import { useEffect, useState } from "react";
import { Loader2, Plus, Users } from "lucide-react";
import { listClasses, type ClassRecord } from "@/lib/edu-api";

export default function EduHomePage() {
  const [classes, setClasses] = useState<ClassRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listClasses()
      .then(setClasses)
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "加载失败"),
      )
      .finally(() => setLoading(false));
  }, []);

  return (
    <div className="mx-auto max-w-4xl">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-[var(--foreground)]">我的班级</h1>
        <Link
          href="/edu/classes/new"
          className="inline-flex items-center gap-2 rounded-lg bg-[var(--primary)] px-4 py-2 text-sm font-medium text-[var(--primary-foreground)] transition-opacity hover:opacity-90"
        >
          <Plus className="h-4 w-4" />
          创建班级
        </Link>
      </div>

      {error && <p className="mt-3 text-sm text-[var(--destructive)]">{error}</p>}
      {loading ? (
        <div className="mt-8 flex justify-center text-[var(--muted-foreground)]">
          <Loader2 className="h-5 w-5 animate-spin" />
        </div>
      ) : classes.length === 0 ? (
        <p className="mt-8 text-sm text-[var(--muted-foreground)]">
          还没有班级，点击右上角「创建班级」开始。
        </p>
      ) : (
        <ul className="mt-4 grid gap-3 sm:grid-cols-2">
          {classes.map((record) => (
            <li key={record.class_id}>
              <Link
                href={`/edu/classes/${record.class_id}`}
                className="block rounded-lg border border-[var(--border)] p-4 transition-colors hover:bg-[var(--muted)]/60"
              >
                <div className="flex items-center justify-between">
                  <h2 className="font-medium text-[var(--foreground)]">
                    {record.name}
                  </h2>
                  <span className="rounded bg-[var(--muted)] px-2 py-0.5 text-xs text-[var(--muted-foreground)]">
                    {record.subject_id}
                  </span>
                </div>
                <p className="mt-1 text-xs text-[var(--muted-foreground)]">
                  {record.term}
                </p>
                <p className="mt-2 inline-flex items-center gap-1 text-xs text-[var(--muted-foreground)]">
                  <Users className="h-3 w-3" />
                  班级 ID：{record.class_id}
                </p>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
