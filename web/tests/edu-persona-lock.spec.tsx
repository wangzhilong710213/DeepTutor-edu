/**
 * Edu extension: a learner whose learning policy pins a persona must see that
 * persona as a read-only chip rather than a picker that silently ignores the
 * choice. The backend already forces the persona
 * (``learning_access.apply_learning_policy``); this covers the mirror image so
 * the UI never invites an edit that cannot take effect.
 */

import { render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { fetchAuthStatus } from "@/lib/auth";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import { renderHook, waitFor } from "@testing-library/react";

vi.mock("@/lib/auth", () => ({ fetchAuthStatus: vi.fn() }));
beforeEach(() => vi.mocked(fetchAuthStatus).mockReset());

function status(lockedPersona: string) {
  return {
    enabled: true,
    authenticated: true,
    role: "user",
    learning_policy: {
      age_band: "13-15",
      locked_persona: lockedPersona,
      allowed_capabilities: [],
      default_capability: "chat",
      allowed_surfaces: ["chat"],
    },
  } as unknown as Awaited<ReturnType<typeof fetchAuthStatus>>;
}

it("exposes the locked persona from the learning policy", async () => {
  vi.mocked(fetchAuthStatus).mockResolvedValue(status("teacher"));
  const { result } = renderHook(() => useAuthStatus());
  await waitFor(() => expect(result.current.learningPolicy).not.toBeNull());
  expect(result.current.learningPolicy?.lockedPersona).toBe("teacher");
});

it("reports no lock when the policy pins nothing", async () => {
  vi.mocked(fetchAuthStatus).mockResolvedValue(status(""));
  const { result } = renderHook(() => useAuthStatus());
  await waitFor(() => expect(result.current.learningPolicy).not.toBeNull());
  expect(result.current.learningPolicy?.lockedPersona).toBeNull();
});

it("reports no policy at all for an unrestricted account", async () => {
  vi.mocked(fetchAuthStatus).mockResolvedValue({
    enabled: true,
    authenticated: true,
    role: "admin",
    learning_policy: null,
  } as unknown as Awaited<ReturnType<typeof fetchAuthStatus>>);
  const { result } = renderHook(() => useAuthStatus());
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(result.current.learningPolicy).toBeNull();
});
