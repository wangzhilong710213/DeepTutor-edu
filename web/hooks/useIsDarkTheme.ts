/**
 * useIsDarkTheme
 *
 * Synchronous, side-effect-free read of whether the document is on a
 * "deep background" theme.
 *
 * The app's theme classes live on `<html>`:
 *   • Default (snow)  → `<html class="theme-snow">`   (light bg)
 *   • Cream (:root)   → `<html>` no class             (light bg)
 *   • Dark            → `<html class="dark">`          (dark bg)
 *   • Glass           → `<html class="dark theme-glass">` (dark bg)
 *
 * So "deep background" is simply: html carries the `.dark` class. Both
 * Dark and Glass share it; neither light theme does.
 *
 * The hook is intentionally *not* a subscription: the app already
 * re-renders its tree on theme change (CSS variables flip, components
 * using `var(--…)` repaint). A synchronous `classList.contains` read
 * per render is cheaper than `MutationObserver` + `useState` and stays
 * perfectly in sync because there is no async state to race.
 *
 * Server-side (before hydration) it returns `false` so the first paint
 * matches the default light theme; a follow-up client render after
 * hydration picks up the real class.
 */
export function useIsDarkTheme(): boolean {
  if (typeof document === "undefined") return false;
  return document.documentElement.classList.contains("dark");
}
