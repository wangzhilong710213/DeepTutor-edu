"use client";

/**
 * ReportExportPanel — 报表导出（CSV/XLSX/MD 三按钮）。
 *
 * 两种模式：
 * - 直接下载：调用 export 端点（Content-Disposition: attachment zip）；
 * - 异步生成：调用 generate 端点 → 轮询 status 直至 done（前端轮询状态）。
 */

import { useEffect, useRef, useState } from "react";
import { Download, FileSpreadsheet, FileText } from "lucide-react";
import Button from "@/components/ui/Button";
import { downloadReport, generateReport, getReportStatus } from "@/lib/edu-api";

interface ReportExportPanelProps {
  classId: string;
  className?: string;
}

type Fmt = "csv" | "xlsx" | "md";

const FORMATS: { fmt: Fmt; label: string; icon: React.ReactNode }[] = [
  { fmt: "csv", label: "CSV", icon: <FileText className="h-3.5 w-3.5" /> },
  { fmt: "xlsx", label: "XLSX", icon: <FileSpreadsheet className="h-3.5 w-3.5" /> },
  { fmt: "md", label: "Markdown", icon: <Download className="h-3.5 w-3.5" /> },
];

export default function ReportExportPanel({
  classId,
  className = "",
}: ReportExportPanelProps) {
  const [busy, setBusy] = useState<Fmt | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [taskStatus, setTaskStatus] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, []);

  const handleDirectDownload = async (fmt: Fmt) => {
    setBusy(fmt);
    setError(null);
    try {
      await downloadReport(classId, fmt);
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出失败");
    } finally {
      setBusy(null);
    }
  };

  const handleAsyncGenerate = async (fmt: Fmt) => {
    setBusy(fmt);
    setError(null);
    setTaskStatus(null);
    try {
      const { task_id } = await generateReport(classId, fmt);
      setTaskStatus(`生成中（${task_id.slice(0, 12)}…）`);
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(async () => {
        try {
          const status = await getReportStatus(classId, task_id);
          if (status.status === "done") {
            if (pollRef.current) clearInterval(pollRef.current);
            setTaskStatus(`生成完成，共 ${status.artifacts?.length ?? 0} 张报表`);
            setBusy(null);
          } else if (status.status === "failed") {
            if (pollRef.current) clearInterval(pollRef.current);
            setTaskStatus(null);
            setError(status.error || "报表生成失败");
            setBusy(null);
          }
        } catch (pollError) {
          if (pollRef.current) clearInterval(pollRef.current);
          setTaskStatus(null);
          setError(pollError instanceof Error ? pollError.message : "状态查询失败");
          setBusy(null);
        }
      }, 1500);
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成请求失败");
      setBusy(null);
    }
  };

  return (
    <div className={`rounded-lg border border-[var(--border)] p-3 ${className}`}>
      <h3 className="text-sm font-medium text-[var(--foreground)]">报表导出</h3>
      <div className="mt-2 flex flex-wrap gap-2">
        {FORMATS.map(({ fmt, label, icon }) => (
          <div key={fmt} className="flex items-center gap-1">
            <Button
              size="sm"
              variant="ghost"
              icon={icon}
              loading={busy === fmt}
              onClick={() => handleDirectDownload(fmt)}
            >
              {label} 下载
            </Button>
            <Button
              size="sm"
              variant="ghost"
              loading={busy === fmt}
              onClick={() => handleAsyncGenerate(fmt)}
            >
              {label} 异步
            </Button>
          </div>
        ))}
      </div>
      {taskStatus && (
        <p className="mt-2 text-xs text-[var(--muted-foreground)]">{taskStatus}</p>
      )}
      {error && <p className="mt-2 text-xs text-[var(--destructive)]">{error}</p>}
    </div>
  );
}
