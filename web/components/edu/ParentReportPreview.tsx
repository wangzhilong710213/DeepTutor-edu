"use client";

/**
 * ParentReportPreview — 家长周报预览（含发送测试按钮）。
 * 预览内容即后端渲染的 ≤12 行模板（家长周报不含题目原文/L1）。
 */

import { useState } from "react";
import { Send } from "lucide-react";
import Button from "@/components/ui/Button";

const PREVIEW_TEXT = `📚【学习周报示例】
─────────────────
✅ 本周完成：3 个知识点
🔄 复习巩固：1 个
📍 当前进度：函数与方程
📈 学习节奏：稳定
🎯 本周练习：10 次，正确率 80%
─────────────────
⭐ 本周突破：二次函数
💡 需要关注：指数函数（建议多复习）
─────────────────
下周加油！有问题可联系任课老师 🙏`;

interface ParentReportPreviewProps {
  classId: string;
  onSendTest: () => Promise<{
    sent: number;
    failed: { student_uid: string; channel: string; error: string }[];
  }>;
  className?: string;
}

export default function ParentReportPreview({
  classId,
  onSendTest,
  className = "",
}: ParentReportPreviewProps) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const handleSend = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const result = await onSendTest();
      if (result.failed.length > 0) {
        setMessage(
          `已发送 ${result.sent} 条，${result.failed.length} 条失败（${result.failed
            .map((item) => item.student_uid)
            .join("、")}）`,
        );
      } else {
        setMessage(`已发送 ${result.sent} 条家长周报`);
      }
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "推送失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`rounded-lg border border-[var(--border)] p-3 ${className}`}>
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium text-[var(--foreground)]">
          家长周报预览（{classId}）
        </h3>
        <Button
          size="sm"
          icon={<Send className="h-3.5 w-3.5" />}
          loading={busy}
          onClick={handleSend}
        >
          发送测试推送
        </Button>
      </div>
      <pre className="mt-2 overflow-x-auto whitespace-pre rounded-md bg-[var(--muted)]/60 p-3 text-xs leading-relaxed text-[var(--foreground)]">
        {PREVIEW_TEXT}
      </pre>
      {message && (
        <p className="mt-2 text-xs text-[var(--muted-foreground)]">{message}</p>
      )}
    </div>
  );
}
