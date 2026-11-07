"use client";

/**
 * 教师控制台布局：独立侧边栏 + 路由守卫。
 *
 * 守卫逻辑：加载时请求班级列表 —— 后端 require_teacher 对无教师档案的
 * 用户返回 403，此时不渲染任何子页面内容（student/parent 角色不可见）。
 */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import {
  ArrowLeft,
  BarChart3,
  ClipboardCheck,
  FileText,
  GraduationCap,
  LayoutDashboard,
  Loader2,
  ShieldAlert,
  Users,
  BookOpen,
} from "lucide-react";
import { listClasses, type ClassRecord } from "@/lib/edu-api";

const NAV_ITEMS = [
  { href: "/edu", label: "班级列表", icon: LayoutDashboard, exact: true },
  { href: "/edu/classes/new", label: "创建班级", icon: GraduationCap, exact: false },
] as const;

const CLASS_NAV_ITEMS = [
  { key: "overview", label: "概览", icon: LayoutDashboard },
  { key: "knowledge", label: "知识管理", icon: BookOpen },
  { key: "analytics", label: "学情分析", icon: BarChart3 },
  { key: "reports", label: "报表中心", icon: FileText },
  { key: "students", label: "学生管理", icon: Users },
  { key: "parents", label: "家长绑定", icon: ClipboardCheck },
] as const;

function ClassSubNav({ classId }: { classId: string }) {
  const pathname = usePathname();
  return (
    <nav className="space-y-0.5">
      {CLASS_NAV_ITEMS.map((item) => {
        const href = `/edu/classes/${classId}/${item.key === "overview" ? "" : item.key}`;
        const active = item.key === "overview"
          ? pathname === `/edu/classes/${classId}`
          : pathname.startsWith(`/edu/classes/${classId}/${item.key}`);
        const Icon = item.icon;
        return (
          <Link
            key={item.key}
            href={href}
            className={`flex items-center gap-2 rounded-md px-3 py-2 text-sm transition-colors ${
              active
                ? "bg-[var(--muted)] font-medium text-[var(--foreground)]"
                : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"
            }`}
          >
            <Icon className="h-4 w-4" />
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}

export default function EduLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  const pathname = usePathname();
  const [state, setState] = useState<"loading" | "allowed" | "denied">("loading");
  const [classes, setClasses] = useState<ClassRecord[]>([]);
  const [deniedMessage, setDeniedMessage] = useState("");

  // 路由守卫：后端角色校验（教师档案）决定是否渲染控制台
  useEffect(() => {
    let cancelled = false;
    listClasses()
      .then((records) => {
        if (cancelled) return;
        setClasses(records);
        setState("allowed");
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setDeniedMessage(err instanceof Error ? err.message : "无权访问");
        setState("denied");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (state === "loading") {
    return (
      <div className="flex h-full items-center justify-center gap-2 text-[var(--muted-foreground)]">
        <Loader2 className="h-5 w-5 animate-spin" />
        正在验证教师身份…
      </div>
    );
  }

  if (state === "denied") {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6">
        <ShieldAlert className="h-10 w-10 text-[var(--destructive)]" />
        <h1 className="text-lg font-semibold text-[var(--foreground)]">
          教师控制台仅对教师开放
        </h1>
        <p className="text-sm text-[var(--muted-foreground)]">{deniedMessage}</p>
        <Link
          href="/"
          className="inline-flex items-center gap-1 text-sm text-[var(--primary)] hover:underline"
        >
          <ArrowLeft className="h-4 w-4" />
          返回工作台
        </Link>
      </div>
    );
  }

  // 仅当路径段是真实班级 ID（8 位十六进制）时显示"班级操作"子导航；
  // 避免把 /edu/classes/new 误判为班级。
  const classIdMatch = pathname.match(/^\/edu\/classes\/([a-f0-9]{8})/);
  const currentClassId = classIdMatch?.[1] ?? "";

  return (
    <div className="flex h-full">
      <aside className="w-52 shrink-0 border-r border-[var(--border)] p-3">
        <h2 className="px-3 pb-2 text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">
          教师控制台
        </h2>
        <nav className="space-y-0.5">
          {NAV_ITEMS.map((item) => {
            const active = item.exact
              ? pathname === item.href
              : pathname.startsWith(item.href);
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center gap-2 rounded-md px-3 py-2 text-sm transition-colors ${
                  active
                    ? "bg-[var(--muted)] font-medium text-[var(--foreground)]"
                    : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"
                }`}
              >
                <Icon className="h-4 w-4" />
                {item.label}
              </Link>
            );
          })}
        </nav>
        {currentClassId && (
          <div className="mt-4 border-t border-[var(--border)] pt-3">
            <p className="px-3 pb-2 text-xs text-[var(--muted-foreground)]">
              班级操作
            </p>
            <ClassSubNav classId={currentClassId} />
          </div>
        )}
        <p className="mt-4 px-3 text-[10px] leading-relaxed text-[var(--muted-foreground)]">
          共 {classes.length} 个班级
        </p>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto p-6">{children}</main>
    </div>
  );
}
