"use client";

/**
 * useTeacherStatus — 当前登录用户是否拥有教师档案。
 *
 * 判定方式与 edu 控制台守卫一致：GET /api/edu/classes 成功（或本地
 * 单用户模式放行）即视为教师；403/失败则不是。
 *
 * 注意：不跨挂载缓存结果 —— 管理员（后端对其放行）与普通用户会得到
 * 不同的判定，模块级缓存会在同页会话切换账号时把上一账号的结论带进
 * 新账号的侧边栏（曾导致非教师也看到教师控制台入口）。每次挂载重查
 * 一次，代价是一次轻量 GET，换取跨账号正确性。
 */

import { useEffect, useState } from "react";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import { listClasses } from "@/lib/edu-api";

export interface TeacherStatusState {
  /** True when the current account has a teacher profile. */
  isTeacher: boolean;
  /** True until the first check settles. */
  loading: boolean;
}

export function useTeacherStatus(): TeacherStatusState {
  const { authenticated } = useAuthStatus();
  const [state, setState] = useState<TeacherStatusState>({
    isTeacher: false,
    loading: true,
  });

  useEffect(() => {
    let cancelled = false;
    // 所有 setState 都放在异步边界之后（react-hooks/set-state-in-effect
    // 不允许在 effect body 内同步调用 setState，会造成级联渲染）。
    void (async () => {
      if (!authenticated) {
        setState({ isTeacher: false, loading: false });
        return;
      }
      setState((prev) => ({ ...prev, loading: true }));
      try {
        await listClasses();
        if (!cancelled) setState({ isTeacher: true, loading: false });
      } catch {
        if (!cancelled) setState({ isTeacher: false, loading: false });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [authenticated]);

  return state;
}
