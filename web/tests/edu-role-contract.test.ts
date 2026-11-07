/**
 * Edu extension: the admin API's edu-role seam.
 *
 * Two axes are deliberately separate and the UI must not conflate them:
 *   - account role (admin / teacher / student / user) lives in users.json and
 *     only ``admin`` elevates;
 *   - edu role ("" / teacher / parent) lives in edu.db and gates the teacher
 *     console.
 * These cases pin the wire contract so a refactor cannot silently start
 * sending the edu role through the account-role endpoint (or drop it).
 */

import { readFileSync } from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";
import test from "node:test";

const webRoot = process.cwd();
const read = (...parts: string[]) => readFileSync(path.join(webRoot, ...parts), "utf8");

const adminApi = read("lib", "admin-api.ts");
const usersPage = read("app", "(admin)", "admin", "users", "page.tsx");
const editor = read("features", "multi-user", "components", "EduRoleEditor.tsx");

test("admin-api declares the edu role axis separately from the account role", () => {
  assert.match(adminApi, /export type EduRole = "" \| "teacher" \| "parent"/);
  assert.match(adminApi, /import type \{ AccountRole \}/);
  // The account role set comes from account-role.ts, never from EduRole.
  assert.doesNotMatch(adminApi, /export type AccountRole\s*=/);
});

test("user records carry the resolved edu role", () => {
  assert.match(adminApi, /edu_role\?: EduRole/);
});

test("creation posts edu_role through the admin endpoint, not the role endpoint", () => {
  assert.match(adminApi, /\.\.\.\(eduRole \? \{ edu_role: eduRole \} : \{\}\)/);
  assert.match(adminApi, /\.\.\.\(realName\?\.trim\(\) \? \{ real_name: realName\.trim\(\) \} : \{\}\)/);
  // Rebinding goes through its own route.
  assert.match(adminApi, /\/api\/auth\/users\/\$\{encodeURIComponent\(username\)\}\/edu-role/);
  assert.match(adminApi, /export async function setUserEduRole/);
});

test("the create dialog offers exactly None / Teacher / Parent", () => {
  assert.match(usersPage, /\(\[""\s*,\s*"teacher",\s*"parent"\] as const\)/);
  assert.match(usersPage, /aria-pressed=\{createEduRole === eduRole\}/);
  assert.match(usersPage, /await createUser\(username, createPassword, createPreset, createEduRole\)/);
});

test("the inline editor refuses to bind a role to an admin account", () => {
  // Admins already have unrestricted access and the backend rejects the bind;
  // the control disables itself rather than offering a request that 400s.
  assert.match(editor, /user\.role === "admin"/);
  assert.match(editor, /const disabled = busy \|\| user\.role === "admin"/);
  assert.match(editor, /Admins do not hold an edu role\./);
});

test("the inline editor goes through setUserEduRole and refreshes the list", () => {
  assert.match(editor, /await setUserEduRole\(user\.username, next\)/);
  assert.match(editor, /await onUpdated\(\)/);
});
