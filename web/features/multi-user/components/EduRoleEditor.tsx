"use client";

/**
 * Edu extension: inline editor for a user's edu role.
 *
 * Kept deliberately separate from the account-role controls above it. The
 * account role (admin / teacher / student / user) lives in ``users.json`` and
 * only ``admin`` grants elevation; the edu role lives in ``edu.db`` as a
 * Teacher/Parent profile and is what the teacher console actually checks.
 * Mixing the two in one dropdown is what makes admins think that setting
 * ``role=teacher`` grants the console — it does not.
 */

import { useState } from "react";
import { useTranslation } from "react-i18next";

import { setUserEduRole, type EduRole, type UserRecord } from "@/lib/admin-api";

const OPTIONS: EduRole[] = ["", "teacher", "parent"];

export function EduRoleEditor({
  user,
  onUpdated,
}: {
  user: UserRecord;
  onUpdated: () => void | Promise<void>;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const current: EduRole = user.edu_role ?? "";
  // Admins cannot hold an edu role — the backend rejects it, and their access
  // is already unrestricted, so showing the control would only offer a 400.
  const disabled = busy || user.role === "admin";

  async function choose(next: EduRole) {
    if (disabled || next === current) return;
    setBusy(true);
    setError("");
    try {
      await setUserEduRole(user.username, next);
      await onUpdated();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to update edu role"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border)] px-4 py-2.5">
      <span className="text-xs text-[var(--muted-foreground)]">{t("Edu role")}</span>
      <div
        className="flex gap-1 rounded-lg bg-[var(--muted)]/50 p-1"
        role="group"
        aria-label={t("Edu role")}
      >
        {OPTIONS.map((option) => (
          <button
            key={option || "none"}
            type="button"
            disabled={disabled}
            aria-pressed={current === option}
            onClick={() => void choose(option)}
            className={`rounded-md px-2 py-1 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
              current === option
                ? "bg-[var(--card)] text-[var(--foreground)] shadow-sm"
                : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
            }`}
          >
            {option === "teacher"
              ? t("Teacher")
              : option === "parent"
                ? t("Parent")
                : t("None")}
          </button>
        ))}
      </div>
      {user.role === "admin" && (
        <span className="text-[11px] text-[var(--muted-foreground)]">
          {t("Admins do not hold an edu role.")}
        </span>
      )}
      {error && <span className="text-xs text-red-500">{error}</span>}
    </div>
  );
}
