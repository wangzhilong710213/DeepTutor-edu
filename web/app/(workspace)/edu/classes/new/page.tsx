"use client";

/**
 * 创建班级表单：name / subject_id / term。
 */

import { useRouter } from "next/navigation";
import { useState } from "react";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import Button from "@/components/ui/Button";
import { createClass } from "@/lib/edu-api";

const SUBJECT_HINTS = [
  { id: "physics", name: "物理" },
  { id: "math", name: "数学" },
  { id: "chemistry", name: "化学" },
];

export default function NewClassPage() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [subjectId, setSubjectId] = useState("");
  const [term, setTerm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleCreate = async () => {
    if (!name.trim() || !subjectId.trim() || !term.trim()) {
      setError("请填写班级名称、学科与学期");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const { class_id } = await createClass({
        name: name.trim(),
        subject_id: subjectId.trim(),
        term: term.trim(),
      });
      router.push(`/edu/classes/${class_id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建失败");
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto max-w-xl">
      <Link
        href="/edu"
        className="inline-flex items-center gap-1 text-sm text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
      >
        <ArrowLeft className="h-4 w-4" />
        返回班级列表
      </Link>
      <h1 className="mt-3 text-xl font-semibold text-[var(--foreground)]">
        创建班级
      </h1>
      <div className="mt-4 space-y-4">
        <label className="block text-sm">
          <span className="text-[var(--foreground)]">班级名称</span>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="如：物理一班"
            className="mt-1 w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-2 text-sm"
          />
        </label>
        <div className="text-sm">
          <span className="text-[var(--foreground)]">学科</span>
          <div className="mt-1 flex flex-wrap gap-2">
            {SUBJECT_HINTS.map((subject) => (
              <button
                key={subject.id}
                type="button"
                onClick={() => setSubjectId(subject.id)}
                className={`rounded-md border px-3 py-1.5 text-xs transition-colors ${
                  subjectId === subject.id
                    ? "border-[var(--primary)] bg-[var(--primary)]/10 text-[var(--foreground)]"
                    : "border-[var(--border)] text-[var(--muted-foreground)] hover:border-[var(--primary)]"
                }`}
              >
                {subject.name}
              </button>
            ))}
            <input
              value={subjectId}
              onChange={(event) => setSubjectId(event.target.value)}
              placeholder="或输入自定义学科 ID"
              className="min-w-0 flex-1 rounded-md border border-[var(--border)] bg-transparent px-3 py-1.5 text-xs"
            />
          </div>
        </div>
        <label className="block text-sm">
          <span className="text-[var(--foreground)]">学期</span>
          <input
            value={term}
            onChange={(event) => setTerm(event.target.value)}
            placeholder="如：2026fall"
            className="mt-1 w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-2 text-sm"
          />
        </label>
        {error && <p className="text-sm text-[var(--destructive)]">{error}</p>}
        <Button
          loading={busy}
          disabled={busy}
          onClick={handleCreate}
          className="w-full"
        >
          创建班级（自动创建班级知识库）
        </Button>
      </div>
    </div>
  );
}
