"use client";

/**
 * F8 班级 Mastery topic 自动发现并一键绑定面板。
 *
 * 教师无需手填随机哈希 topic id：本面板调用 discover 接口列出班级各学生
 * workspace 里真实的 Mastery topic（含主题名），教师勾选要绑定的学生后一键
 * 绑定（union 去重）。绑定成功后掌握度维度即可出数据。
 */

import { useState } from "react";
import { Loader2, Search } from "lucide-react";
import {
  bindDiscoveredMasteryTopics,
  discoverMasteryTopics,
  type MasteryTopicsDiscovery,
} from "@/lib/edu-api";

export default function MasteryDiscoveryPanel({
  classId,
  onBound,
}: {
  classId: string;
  onBound: () => void;
}) {
  const [data, setData] = useState<MasteryTopicsDiscovery | null>(null);
  const [loading, setLoading] = useState(false);
  const [binding, setBinding] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});

  const discover = () => {
    setLoading(true);
    discoverMasteryTopics(classId)
      .then(setData)
      .catch(() => setData(null))
      .finally(() => setLoading(false));
  };

  const studentUids = data ? Object.keys(data.students) : [];
  const allSelected =
    studentUids.length > 0 && studentUids.every((uid) => selected[uid]);

  const toggleAll = () => {
    const next: Record<string, boolean> = {};
    for (const uid of studentUids) next[uid] = !allSelected;
    setSelected(next);
  };

  const bind = () => {
    const uids = studentUids.filter((uid) => selected[uid]);
    setBinding(true);
    setMessage(null);
    bindDiscoveredMasteryTopics(classId, uids)
      .then((res) => {
        setMessage(
          res.bound.length > 0
            ? `已绑定 ${res.bound.length} 个 Mastery topic`
            : "未发现有可绑定的 Mastery topic（该生未使用掌握度功能）",
        );
        onBound();
      })
      .catch(
        (err: unknown) =>
          setMessage(err instanceof Error ? err.message : "绑定失败"),
      )
      .finally(() => setBinding(false));
  };

  return (
    <div className="space-y-3 rounded-md border border-[var(--border)] p-4">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-sm font-medium text-[var(--foreground)]">
            自动发现学生 Mastery Path
          </h3>
          <p className="mt-0.5 text-xs text-[var(--muted-foreground)]">
            扫描班级各学生 workspace 里真实的 Mastery topic（只读），勾选后一键绑定
          </p>
        </div>
        <button
          type="button"
          onClick={discover}
          className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] px-2.5 py-1.5 text-xs hover:bg-[var(--muted)]"
        >
          {loading ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Search className="h-3.5 w-3.5" />
          )}
          {data ? "重新发现" : "自动发现"}
        </button>
      </div>

      {message && <p className="text-xs text-[var(--muted-foreground)]">{message}</p>}

      {data && (
        <div className="space-y-2">
          {Object.keys(data.students).length === 0 ? (
            <p className="text-xs text-[var(--muted-foreground)]">
              未发现任何学生有 Mastery topic（均未使用掌握度功能）。
            </p>
          ) : (
            <>
              <label className="flex items-center gap-2 text-xs text-[var(--muted-foreground)]">
                <input
                  type="checkbox"
                  checked={allSelected}
                  onChange={toggleAll}
                />
                全选（{studentUids.length} 名有 topic 的学生）
              </label>
              <ul className="max-h-52 space-y-1 overflow-y-auto">
                {studentUids.map((uid) => (
                  <li
                    key={uid}
                    className="flex items-start gap-2 rounded border border-[var(--border)] p-2"
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={!!selected[uid]}
                      onChange={() =>
                        setSelected((prev) => ({
                          ...prev,
                          [uid]: !prev[uid],
                        }))
                      }
                    />
                    <div className="text-xs">
                      <div className="font-medium text-[var(--foreground)]">
                        {uid}
                      </div>
                      <div className="mt-0.5 text-[var(--muted-foreground)]">
                        {data.students[uid].map((t) => t.name || t.path_id).join("、")}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
              <button
                type="button"
                onClick={bind}
                disabled={binding || studentUids.filter((u) => selected[u]).length === 0}
                className="inline-flex items-center gap-1.5 rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              >
                {binding && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                一键绑定选中学生的 Mastery topic
              </button>
            </>
          )}
        </div>
      )}
    </div>
  );
}
