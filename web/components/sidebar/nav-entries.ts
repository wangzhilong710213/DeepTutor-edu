import { CalendarDays } from 'lucide-react'
import { LEARNING_HUB } from '@/lib/learning-routes'
import {
  Bot,
  GraduationCap,
  HeartHandshake,
  House,
  LayoutGrid,
  ListTodo,
  PenLine,
  School,
  Settings,
  type LucideIcon,
} from 'lucide-react'

import type { Capability } from '@/lib/capability-routes'

export interface NavEntry {
  href: string
  label: string
  icon: LucideIcon
  tooltipKey?: string
  defaultCollapsed?: boolean
  /** Model capability this feature needs; locked when the user lacks it. */
  requires?: Capability
  /**
   * Learning-account surfaces that may see this entry. Absent means the
   * entry is hidden whenever a learning policy is in effect (#1222).
   */
  surfaces?: readonly string[]
  /**
   * Edu extension: only accounts holding a teacher profile (or an admin) see
   * this entry. The flag is a *display* gate — the backend still enforces
   * ``require_teacher`` on every ``/api/edu`` route, so a student who types
   * the URL directly is refused there.
   */
  teacherOnly?: boolean
}

/**
 * The workspace features, in the order they ship in.
 *
 * This is the *default* arrangement, not the rendered one — a learner can
 * reorder these and fold the ones they don't use into "More"
 * (``lib/sidebar-layout.ts``). Adding an entry here places it for everyone,
 * including people who have already arranged their sidebar: it arrives next to
 * the neighbour it follows below rather than at the bottom of their list.
 */
export const PRIMARY_NAV: NavEntry[] = [
  {
    href: '/chat',
    label: 'Home',
    icon: House,
    tooltipKey: 'Home tooltip',
    requires: 'llm',
    surfaces: ['chat'],
  },
  {
    href: '/partners',
    label: 'Partners',
    icon: HeartHandshake,
    tooltipKey: 'Partners tooltip',
    requires: 'llm',
  },
  {
    href: LEARNING_HUB,
    label: 'Personalized Learning',
    icon: GraduationCap,
    tooltipKey: 'One tutor, your own way to learn.',
    surfaces: ['reading', 'chat', 'books'],
  },
  { href: '/space', label: 'Learning Space', icon: LayoutGrid, tooltipKey: 'Space tooltip' },
  {
    href: '/calendar', label: 'Calendar', icon: CalendarDays, surfaces: ['chat'],
  },
  {
    href: '/kanban',
    label: 'Task Board',
    icon: ListTodo,
    tooltipKey: 'kanban.intro',
    surfaces: ['chat'],
  },
  {
    href: '/co-writer',
    label: 'Co-Writer',
    icon: PenLine,
    tooltipKey: 'Co-Writer tooltip',
    requires: 'llm',
    defaultCollapsed: true,
  },
  {
    href: '/agents',
    label: 'My Agents',
    icon: Bot,
    tooltipKey: 'Agents tooltip',
    defaultCollapsed: true,
  },
  {
    // Edu extension: teacher console. Visible to teachers and admins only;
    // a learner's learning policy also hides it (no ``surfaces`` listed).
    href: '/edu',
    label: 'Teacher Console',
    icon: School,
    tooltipKey: 'Teacher Console tooltip',
    teacherOnly: true,
  },
]

export const SECONDARY_NAV: NavEntry[] = [{ href: '/settings', label: 'Settings', icon: Settings }]

export const DEFAULT_COLLAPSED_NAV = PRIMARY_NAV.filter(entry => entry.defaultCollapsed).map(
  entry => entry.href
)

export const PRIMARY_NAV_HREFS = PRIMARY_NAV.map(entry => entry.href)

export const NAV_BY_HREF = new Map(
  [...PRIMARY_NAV, ...SECONDARY_NAV].map(entry => [entry.href, entry])
)

export function isNavActive(pathname: string, href: string) {
  return pathname === href || pathname.startsWith(`${href}/`)
}

/**
 * A learning policy hides every feature the account cannot call. Settings
 * stays, because the redacted page (theme, language) is still theirs.
 * ``allowedSurfaces === null`` means no policy: the full sidebar.
 */
export function navVisibleUnderPolicy(
  href: string,
  allowedSurfaces: readonly string[] | null,
): boolean {
  if (allowedSurfaces === null) return true
  if (href === '/settings') return true
  const surfaces = NAV_BY_HREF.get(href)?.surfaces
  if (!surfaces?.length) return false
  return surfaces.some(surface => allowedSurfaces.includes(surface))
}

/**
 * Edu extension: the teacher-console gate.
 *
 * ``isTeacher`` comes from ``useTeacherStatus`` (true for admins, and for any
 * account holding an edu.db TeacherProfile). Every other entry passes through
 * untouched, so this composes with — rather than replaces — the learning
 * policy check above. Call it *after* ``navVisibleUnderPolicy`` so the two
 * gates are independent: a teacher-with-policy still sees only their
 * allowed surfaces, and a learner never sees the console.
 */
export function navVisibleUnderTeacher(href: string, isTeacher: boolean): boolean {
  if (isTeacher) return true
  return NAV_BY_HREF.get(href)?.teacherOnly !== true
}

/** Both gates in one call — the ordering every render site should use. */
export function navEntryVisible(
  href: string,
  allowedSurfaces: readonly string[] | null,
  isTeacher: boolean,
): boolean {
  return navVisibleUnderPolicy(href, allowedSurfaces) && navVisibleUnderTeacher(href, isTeacher)
}
