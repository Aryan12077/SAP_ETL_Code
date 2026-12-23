/* Signed-in user + permission checks for the whole UI. The API enforces the same rules; the UI only hides
   what a user cannot do, so nobody is offered a button that will be refused. */
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { useApi } from "../api";
import { AUTH_EVENT } from "../api/http";
import type { Permission, PortalUser } from "../types/domain";

type Phase = "loading" | "setup" | "login" | "changePassword" | "ready" | "error";

interface AuthCtx {
  phase: Phase;
  user: PortalUser | null;
  error?: unknown;
  /** true when the user holds at least one of the given permissions ("admin" = admin role) */
  can: (...perms: (Permission | "admin")[]) => boolean;
  isAdmin: boolean;
  signedIn: (u: PortalUser) => void;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
}

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [phase, setPhase] = useState<Phase>("loading");
  const [user, setUser] = useState<PortalUser | null>(null);
  const [error, setError] = useState<unknown>();

  const signedIn = useCallback((u: PortalUser) => {
    setUser(u);
    setPhase(u.mustChangePassword ? "changePassword" : "ready");
  }, []);

  const refresh = useCallback(async () => {
    try {
      const st = await api.authStatus();
      if (st.setupRequired) { setUser(null); setPhase("setup"); return; }
      try { signedIn((await api.me()).user); } catch { setUser(null); setPhase("login"); }
    } catch (e) { setError(e); setPhase("error"); }
  }, [api, signedIn]);

  useEffect(() => { refresh(); }, [refresh]);

  useEffect(() => {
    const h = (e: Event) => {
      const code = (e as CustomEvent).detail;
      if (code === "PASSWORD_CHANGE_REQUIRED") setPhase("changePassword");
      else { setUser(null); setPhase("login"); }
    };
    window.addEventListener(AUTH_EVENT, h);
    return () => window.removeEventListener(AUTH_EVENT, h);
  }, []);

  const logout = useCallback(async () => {
    try { await api.logout(); } catch { /* session may already be gone */ }
    setUser(null);
    setPhase(api.mode === "mock" ? "ready" : "login");
    if (api.mode === "mock") refresh();
  }, [api, refresh]);

  const isAdmin = user?.role === "admin";
  const can = useCallback((...perms: (Permission | "admin")[]) => {
    if (!user) return false;
    if (user.role === "admin") return true;
    return perms.some((p) => p !== "admin" && !!user.permissions[p]);
  }, [user]);

  return <Ctx.Provider value={{ phase, user, error, can, isAdmin, signedIn, logout, refresh }}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("AuthProvider missing");
  return c;
}

/** Renders children only when the user holds one of the permissions; otherwise `fallback` (default nothing). */
export function Can({ perm, children, fallback = null }: { perm: Permission | "admin" | (Permission | "admin")[]; children: ReactNode; fallback?: ReactNode }) {
  const { can } = useAuth();
  const perms = Array.isArray(perm) ? perm : [perm];
  return <>{can(...perms) ? children : fallback}</>;
}

export const ROLE_LABEL: Record<PortalUser["role"], string> = { admin: "Administrator", superuser: "Super user", user: "User (read only)" };
/** A "user" an admin gave extra permissions is no longer read only. */
export function roleLabel(u: Pick<PortalUser, "role" | "permissions">): string {
  if (u.role === "user" && u.permissions && Object.values(u.permissions).some(Boolean)) return "User (custom permissions)";
  return ROLE_LABEL[u.role];
}
