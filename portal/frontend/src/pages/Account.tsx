import { useAuth, roleLabel } from "../components/AuthContext";
import { Badge, Card, PageHeader } from "../components/ui";
import { fmtDateTime } from "../lib/format";
import { PERMISSIONS } from "../types/domain";
import { ChangePasswordForm } from "./Login";
import { useApi } from "../api";

export function AccountPage() {
  const { user } = useAuth();
  const api = useApi();
  if (!user) return null;
  return (
    <>
      <PageHeader title="My account" description="Your role and permissions are set by a portal administrator in Admin → Users." />
      <div className="grid grid-2" style={{ alignItems: "start" }}>
        <Card title={user.displayName || user.username}>
          <dl className="kv">
            <dt>User name</dt><dd className="mono">{user.username}</dd>
            <dt>Role</dt><dd>{roleLabel(user)}</dd>
            <dt>Permissions</dt><dd><PermissionPills perms={user.permissions} admin={user.role === "admin"} /></dd>
            <dt>Last sign-in</dt><dd>{user.lastLoginAt ? `${fmtDateTime(user.lastLoginAt)} from ${user.lastLoginIp ?? "?"}` : "—"}</dd>
          </dl>
        </Card>
        {api.mode === "http" && <Card title="Change password"><ChangePasswordForm /></Card>}
      </div>
    </>
  );
}

export const PERM_LABEL: Record<string, string> = { create: "Create", alter: "Alter", delete: "Delete", execute: "Run" };

export function PermissionPills({ perms, admin }: { perms: Record<string, boolean>; admin?: boolean }) {
  return (
    <span>
      <span className="perm-pill on">View</span>
      {PERMISSIONS.map((p) => { const on = !!(admin || perms[p]);
        return <span key={p} className={`perm-pill ${on ? "on" : ""}`} title={`${PERM_LABEL[p]}: ${on ? "granted" : "not granted"}`}
          aria-label={`${PERM_LABEL[p]}: ${on ? "granted" : "not granted"}`}>{PERM_LABEL[p]}</span>; })}
      {admin && <Badge kind="accent">Admin</Badge>}
    </span>
  );
}
