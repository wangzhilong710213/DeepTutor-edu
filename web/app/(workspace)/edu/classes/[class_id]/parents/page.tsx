"use client";

/**
 * 家长绑定：创建绑定 + 家长周报预览/测试推送。
 */

import { useParams } from "next/navigation";
import { useState } from "react";
import { Trash2 } from "lucide-react";
import Button from "@/components/ui/Button";
import ParentReportPreview from "@/components/edu/ParentReportPreview";
import {
  createParentLink,
  deleteParentLink,
  listParentLinks,
  pushParentReports,
  type ParentLinkData,
} from "@/lib/edu-api";

const CHANNEL_HINTS = [
  { id: "wecom", name: "企业微信" },
  { id: "weixin", name: "微信" },
  { id: "qq_napcat", name: "QQ" },
  { id: "telegram", name: "Telegram" },
  { id: "feishu", name: "飞书" },
  { id: "dingtalk", name: "钉钉" },
];

export default function ClassParentsPage() {
  const params = useParams<{ class_id: string }>();
  const classId = params.class_id;
  const [studentUid, setStudentUid] = useState("");
  const [channel, setChannel] = useState("wecom");
  const [recipientId, setRecipientId] = useState("");
  const [links, setLinks] = useState<ParentLinkData[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refreshLinks = async (uid: string) => {
    if (!uid.trim()) return;
    try {
      setLinks(await listParentLinks(uid.trim()));
    } catch {
      setLinks([]);
    }
  };

  const handleCreate = async () => {
    if (!studentUid.trim() || !recipientId.trim()) {
      setError("请填写学生 uid 与家长接收 ID");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await createParentLink({
        student_uid: studentUid.trim(),
        routes: [{ channel, id: recipientId.trim() }],
        policy: { cadence: "weekly", day: 0, hour: 20 },
      });
      setMessage("绑定成功（默认每周一 20:00 推送）");
      await refreshLinks(studentUid);
    } catch (err) {
      setError(err instanceof Error ? err.message : "绑定失败");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (linkId: string, uid: string) => {
    setError(null);
    try {
      await deleteParentLink(linkId);
      await refreshLinks(uid);
    } catch (err) {
      setError(err instanceof Error ? err.message : "解绑失败");
    }
  };

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <section className="rounded-lg border border-[var(--border)] p-4">
        <h1 className="text-sm font-medium text-[var(--foreground)]">绑定家长</h1>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="block text-xs">
            <span className="text-[var(--foreground)]">学生 uid</span>
            <input
              value={studentUid}
              onChange={(event) => setStudentUid(event.target.value)}
              onBlur={() => refreshLinks(studentUid)}
              placeholder="u_xxx"
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-transparent px-2 py-1.5"
            />
          </label>
          <label className="block text-xs">
            <span className="text-[var(--foreground)]">渠道</span>
            <select
              value={channel}
              onChange={(event) => setChannel(event.target.value)}
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-transparent px-2 py-1.5 text-xs"
            >
              {CHANNEL_HINTS.map((hint) => (
                <option key={hint.id} value={hint.id}>
                  {hint.name}（{hint.id}）
                </option>
              ))}
            </select>
          </label>
          <label className="block text-xs sm:col-span-2">
            <span className="text-[var(--foreground)]">家长接收 ID</span>
            <input
              value={recipientId}
              onChange={(event) => setRecipientId(event.target.value)}
              placeholder="家长在该渠道的 ID（凭据由系统 user-secrets 保管）"
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-transparent px-2 py-1.5"
            />
          </label>
        </div>
        <div className="mt-3">
          <Button size="sm" loading={busy} onClick={handleCreate}>
            创建绑定
          </Button>
        </div>
        {message && (
          <p className="mt-2 text-xs text-[var(--muted-foreground)]">{message}</p>
        )}
        {error && <p className="mt-2 text-xs text-[var(--destructive)]">{error}</p>}

        {links.length > 0 && (
          <ul className="mt-4 space-y-2">
            {links.map((link) => (
              <li
                key={link.link_id}
                className="flex items-center justify-between rounded bg-[var(--muted)]/60 px-3 py-2 text-xs"
              >
                <span className="text-[var(--foreground)]">
                  {link.im_routes.map((route) => route.channel).join("、")} ·{" "}
                  {link.report_policy.cadence}
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  icon={<Trash2 className="h-3 w-3" />}
                  onClick={() => handleDelete(link.link_id, link.student_uid)}
                >
                  解绑
                </Button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <ParentReportPreview
        classId={classId}
        onSendTest={() => pushParentReports(classId)}
      />
    </div>
  );
}
