"use client";

/**
 * 学生管理：学生名单 + CSV 导入 + 入班码 + 删除班级。
 */

import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Copy, Loader2, Trash2, Upload, UserPlus, Users, X } from "lucide-react";
import Button from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import {
  deleteClass,
  getInviteCode,
  importStudents,
  listClassStudents,
  type ClassStudent,
} from "@/lib/edu-api";

export default function ClassStudentsPage() {
  const params = useParams<{ class_id: string }>();
  const router = useRouter();
  const classId = params.class_id;
  const [csv, setCsv] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [inviteCode, setInviteCode] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [students, setStudents] = useState<ClassStudent[]>([]);
  const [loadingStudents, setLoadingStudents] = useState(true);
  const [showStudentsModal, setShowStudentsModal] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const refreshStudents = useCallback(() => {
    listClassStudents(classId)
      .then((data) => setStudents(data.students))
      .catch(() => setStudents([]))
      .finally(() => setLoadingStudents(false));
  }, [classId]);

  useEffect(() => {
    refreshStudents();
  }, [refreshStudents]);

  const handleImport = async () => {
    if (!csv.trim()) {
      setError("请粘贴 CSV 内容（需包含 student_uid 或 username 列）");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await importStudents(classId, csv);
      const failed = result.failed
        .map((item) => `${item.row}（${item.reason}）`)
        .join("、");
      setMessage(
        `导入成功 ${result.enrolled.length} 人，跳过 ${result.skipped.length} 人` +
          (failed ? `；失败：${failed}` : ""),
      );
      refreshStudents();
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入失败");
    } finally {
      setBusy(false);
    }
  };

  const handleInviteCode = async () => {
    setError(null);
    setMessage(null);
    try {
      const { code } = await getInviteCode(classId);
      setInviteCode(code);
    } catch (err) {
      setError(err instanceof Error ? err.message : "入班码生成失败");
    }
  };

  const handleDeleteClass = async () => {
    setDeleteBusy(true);
    setError(null);
    try {
      await deleteClass(classId);
      router.push("/edu"); // 删除后回到班级列表
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除班级失败");
      setConfirmDelete(false);
      setDeleteBusy(false);
    }
  };

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <section className="rounded-lg border border-[var(--border)] p-4">
        <div className="flex items-center justify-between">
          <h1 className="flex items-center gap-2 text-sm font-medium text-[var(--foreground)]">
            <Users className="h-4 w-4" />
            学生名单（{students.length} 人）
          </h1>
          <Button
            size="sm"
            onClick={() => {
              refreshStudents();
              setShowStudentsModal(true);
            }}
          >
            查看名单
          </Button>
        </div>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          点击「查看名单」以弹窗列表方式查看班级学生（uid / 用户名 / 真实姓名）
        </p>
      </section>

      <section className="rounded-lg border border-[var(--border)] p-4">
        <h2 className="flex items-center gap-2 text-sm font-medium text-[var(--foreground)]">
          <Upload className="h-4 w-4" />
          批量导入学生（CSV）
        </h2>
        <textarea
          value={csv}
          onChange={(event) => setCsv(event.target.value)}
          rows={4}
          placeholder={"username\nalice\nbob"}
          className="mt-2 w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-2 font-mono text-xs"
        />
        <div className="mt-2 flex items-center gap-3">
          <Button
            size="sm"
            icon={<UserPlus className="h-3.5 w-3.5" />}
            loading={busy}
            onClick={handleImport}
          >
            导入
          </Button>
          <span className="text-xs text-[var(--muted-foreground)]">
            支持 student_uid 或 username 列；username 由系统解析为 uid
          </span>
        </div>
        {message && (
          <p className="mt-2 text-xs text-[var(--muted-foreground)]">{message}</p>
        )}
        {error && <p className="mt-2 text-xs text-[var(--destructive)]">{error}</p>}
      </section>

      <section className="rounded-lg border border-[var(--border)] p-4">
        <h2 className="text-sm font-medium text-[var(--foreground)]">入班码</h2>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          生成 10 分钟有效的一次性入班码，学生凭码加入班级
        </p>
        <div className="mt-2 flex items-center gap-2">
          <Button size="sm" onClick={handleInviteCode}>
            生成入班码
          </Button>
          {inviteCode && (
            <button
              type="button"
              onClick={() => {
                void navigator.clipboard.writeText(inviteCode);
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              }}
              className="inline-flex items-center gap-1 rounded bg-[var(--muted)] px-3 py-1.5 font-mono text-xs text-[var(--foreground)]"
              aria-label="复制入班码"
            >
              <Copy className="h-3 w-3" />
              {inviteCode}
              {copied && (
                <span className="text-emerald-600 dark:text-emerald-400">
                  已复制
                </span>
              )}
            </button>
          )}
        </div>
      </section>

      <section className="rounded-lg border border-red-500/20 p-4">
        <h2 className="text-sm font-medium text-[var(--destructive)]">危险操作</h2>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          删除班级会同时移除该班全部学生的报名记录（学生账号保留），不可恢复。
        </p>
        <Button
          size="sm"
          variant="ghost"
          icon={<Trash2 className="h-3.5 w-3.5" />}
          onClick={() => setConfirmDelete(true)}
          className="mt-2 text-[var(--destructive)] hover:bg-red-500/10"
        >
          删除班级
        </Button>
      </section>

      <ConfirmDialog
        open={confirmDelete}
        title="删除班级"
        tone="danger"
        confirmLabel="删除"
        busy={deleteBusy}
        onConfirm={handleDeleteClass}
        onCancel={() => setConfirmDelete(false)}
      >
        确定删除该班级？所有学生的报名记录将被移除，此操作不可恢复。
      </ConfirmDialog>

      {showStudentsModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          onClick={() => setShowStudentsModal(false)}
        >
          <div
            role="dialog"
            aria-modal="true"
            className="w-full max-w-lg rounded-xl border border-[var(--border)] bg-[var(--card)] p-5 shadow-xl"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-sm font-medium text-[var(--foreground)]">
                <Users className="h-4 w-4" />
                学生名单（{students.length} 人）
              </h2>
              <button
                type="button"
                onClick={() => setShowStudentsModal(false)}
                aria-label="关闭"
                className="rounded-md p-1 text-[var(--muted-foreground)] hover:bg-[var(--background)] hover:text-[var(--foreground)]"
              >
                <X size={16} />
              </button>
            </div>
            {loadingStudents ? (
              <div className="mt-4 flex justify-center text-[var(--muted-foreground)]">
                <Loader2 className="h-4 w-4 animate-spin" />
              </div>
            ) : students.length === 0 ? (
              <p className="mt-4 text-xs text-[var(--muted-foreground)]">
                暂无学生，可通过下方 CSV 导入或入班码加入
              </p>
            ) : (
              <div className="mt-3 max-h-80 overflow-y-auto">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-[var(--card)]">
                    <tr className="text-[var(--muted-foreground)]">
                      <th className="pb-2 pr-2 font-medium">uid</th>
                      <th className="pb-2 pr-2 font-medium">用户名</th>
                      <th className="pb-2 font-medium">真实姓名</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border)]">
                    {students.map((student) => (
                      <tr key={student.uid}>
                        <td className="py-2 pr-2 font-mono text-[var(--foreground)]">
                          {student.uid}
                        </td>
                        <td className="py-2 pr-2 text-[var(--foreground)]">
                          {student.username || "—"}
                        </td>
                        <td className="py-2 text-[var(--foreground)]">
                          {student.real_name || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
