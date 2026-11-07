"use client";

/**
 * JoinClassModal — 「加入班级」弹窗。
 *
 * 由工作台首页右上角图标按钮触发（仅 user/student 角色可见）。
 * 输入教师提供的入班码加入班级；成功后显示「我的班级」列表。
 * 错误提示为中文（任务书要求用户可见的中文错误信息）。
 */

import { useCallback, useEffect, useState } from "react";
import { GraduationCap, Loader2, School, UserPlus, X } from "lucide-react";
import Button from "@/components/ui/Button";
import { joinClass, listMyClasses, type ClassRecord } from "@/lib/edu-api";

interface JoinClassModalProps {
  open: boolean;
  onClose: () => void;
}

export default function JoinClassModal({ open, onClose }: JoinClassModalProps) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [classes, setClasses] = useState<ClassRecord[]>([]);
  const [loadingClasses, setLoadingClasses] = useState(true);

  const refreshClasses = useCallback(() => {
    listMyClasses()
      .then(setClasses)
      .catch(() => setClasses([]))
      .finally(() => setLoadingClasses(false));
  }, []);

  useEffect(() => {
    if (open) {
      setCode("");
      setError(null);
      setSuccess(null);
      refreshClasses();
    }
  }, [open, refreshClasses]);

  if (!open) return null;

  const handleJoin = async () => {
    if (!code.trim()) {
      setError("请输入入班码");
      return;
    }
    setBusy(true);
    setError(null);
    setSuccess(null);
    try {
      await joinClass(code.trim());
      setSuccess("已加入班级");
      setCode("");
      refreshClasses();
    } catch (err) {
      // 后端错误信息为英文（如 Invalid, expired...），转成中文提示
      setError("入班码无效、已过期或已被使用，请联系老师获取新的入班码");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="w-full max-w-md rounded-xl border border-[var(--border)] bg-[var(--card)] p-5 shadow-xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <GraduationCap className="h-4 w-4 text-[var(--primary)]" />
            <h2 className="text-sm font-medium text-[var(--foreground)]">
              加入班级
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭"
            className="rounded-md p-1 text-[var(--muted-foreground)] hover:bg-[var(--background)] hover:text-[var(--foreground)]"
          >
            <X size={16} />
          </button>
        </div>

        <div className="mt-4 flex items-center gap-2">
          <input
            value={code}
            onChange={(event) => setCode(event.target.value)}
            placeholder="输入教师提供的入班码"
            onKeyDown={(event) => {
              if (event.key === "Enter") void handleJoin();
            }}
            autoFocus
            className="min-w-0 flex-1 rounded-lg border border-[var(--border)] bg-transparent px-3 py-2 font-mono text-sm text-[var(--foreground)] outline-none focus:border-[var(--ring)]"
          />
          <Button
            size="sm"
            icon={<UserPlus className="h-3.5 w-3.5" />}
            loading={busy}
            onClick={handleJoin}
          >
            加入
          </Button>
        </div>
        {error && (
          <p className="mt-2 text-xs text-[var(--destructive)]">{error}</p>
        )}
        {success && (
          <p className="mt-2 text-xs text-emerald-600 dark:text-emerald-400">
            {success}
          </p>
        )}

        <div className="mt-4 border-t border-[var(--border)] pt-3">
          <div className="flex items-center gap-2">
            <School className="h-3.5 w-3.5 text-[var(--muted-foreground)]" />
            <h3 className="text-xs font-medium text-[var(--foreground)]">
              我的班级
            </h3>
            <button
              type="button"
              onClick={refreshClasses}
              className="ml-auto text-[10px] text-[var(--muted-foreground)] underline-offset-2 hover:underline"
            >
              刷新
            </button>
          </div>
          {loadingClasses ? (
            <div className="mt-2 flex justify-center text-[var(--muted-foreground)]">
              <Loader2 className="h-4 w-4 animate-spin" />
            </div>
          ) : classes.length === 0 ? (
            <p className="mt-2 text-xs text-[var(--muted-foreground)]">
              尚未加入任何班级
            </p>
          ) : (
            <ul className="mt-2 max-h-48 space-y-1.5 overflow-y-auto">
              {classes.map((record) => (
                <li
                  key={record.class_id}
                  className="flex items-center justify-between rounded bg-[var(--muted)]/60 px-2.5 py-1.5 text-xs"
                >
                  <span className="truncate font-medium text-[var(--foreground)]">
                    {record.name}
                  </span>
                  <span className="ml-2 shrink-0 text-[var(--muted-foreground)]">
                    {record.subject_id} · {record.term}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
