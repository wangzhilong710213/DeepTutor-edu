/**
 * Edu extension: the teacher-console navigation gate.
 *
 * Every other workspace entry is gated by the learning policy alone; ``/edu``
 * additionally requires a teacher profile or an admin account. These cases pin
 * the three-way interaction so a learner never sees the console and a teacher
 * never loses it, while the learning policy still applies on top.
 */

import { expect, it } from "vitest";

import {
  PRIMARY_NAV_HREFS,
  navEntryVisible,
  navVisibleUnderPolicy,
  navVisibleUnderTeacher,
} from "@/components/sidebar/nav-entries";

const CONSOLE = "/edu";

it("ships the teacher console as a primary entry", () => {
  expect(PRIMARY_NAV_HREFS).toContain(CONSOLE);
});

it("hides the console from accounts without a teacher profile", () => {
  expect(navVisibleUnderTeacher(CONSOLE, false)).toBe(false);
});

it("shows the console to teachers and to admins", () => {
  // ``useTeacherStatus`` returns true for admins, so one flag covers both.
  expect(navVisibleUnderTeacher(CONSOLE, true)).toBe(true);
});

it("leaves every non-teacher-only entry visible to ordinary accounts", () => {
  for (const href of PRIMARY_NAV_HREFS) {
    if (href === CONSOLE) continue;
    expect(navVisibleUnderTeacher(href, false)).toBe(true);
  }
});

it("composes with the learning policy instead of replacing it", () => {
  // A teacher who is also a learning account still sees only their surfaces.
  const surfaces = ["chat"];
  expect(navVisibleUnderPolicy(CONSOLE, surfaces)).toBe(false);
  expect(navEntryVisible(CONSOLE, surfaces, true)).toBe(false);

  // …and a learner with no policy still lacks the console.
  expect(navEntryVisible(CONSOLE, null, false)).toBe(false);
  // …while a teacher with no policy has it.
  expect(navEntryVisible(CONSOLE, null, true)).toBe(true);
});

it("keeps settings reachable for every account", () => {
  expect(navEntryVisible("/settings", null, false)).toBe(true);
  expect(navEntryVisible("/settings", ["chat"], false)).toBe(true);
});

it("does not treat an unknown href as teacher-only", () => {
  expect(navVisibleUnderTeacher("/some-future-page", false)).toBe(true);
});
