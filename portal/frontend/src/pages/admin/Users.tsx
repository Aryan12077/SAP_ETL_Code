/* Admin → Users & permissions. The only place where users, roles and permissions are managed. */
import { useMemo, useState } from "react";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { Badge, Button, Card, Checkbox, EmptyState, ErrorAlert, Field, Loading, Modal, PageHeader, PasswordInput, Alert, useConfirm, useToast } from "../../components/ui";
import { ROLE_LABEL, roleLabel, useAuth } from "../../components/AuthContext";
import { usePaged } from "../../components/Pagination";
import { fmtDateTime } from "../../lib/format";
import { PERMISSIONS, type PermissionSet, type PortalUser, type UserRole } from "../../types/domain";
import { PERM_LABEL, PermissionPills } from "../Account";

const PRESET: Record<UserRole, PermissionSet> = {
  admin: { create: true, alter: true, delete: true, execute: true },
  superuser: { create: true, alter: true, delete: true, execute: true },
  user: { create: false, alter: false, delete: false, execute: false },
};
const ROLE_HELP: Record<UserRole, string> = {
  admin: "Everything, plus users, permissions, clients and the activity log.",
  superuser: "Create, alter and delete connections and pipelines, and run them.",
  user: "Read only: sees clients, connections, pipelines, runs and logs. Cannot change or delete anything.",
};
const PERM_HELP: Record<string, string> = {
  create: "New connections and pipelines", alter: "Edit, activate and disable pipelines and connections",
  delete: "Delete pipelines and connections", execute: "Start and cancel extraction runs",
};

export function UsersPage() {
  const api = useApi();
  const { user: me } = useAuth();
  const toast = useToast();
  const confirm = useConfirm();
  const users = useAsync(() => api.listUsers(), [api]);
  const [q, setQ] = useState("");
  const [edit, setEdit] = useState<PortalUser | "new" | null>(null);
  const [pw, setPw] = useState<PortalUser | null>(null);
  const filtered = useMemo(() => (users.data ?? []).filter((u) => !q || `${u.username} ${u.displayName} ${u.email ?? ""}`.toLowerCase().includes(q.toLowerCase())), [users.data, q]);
  const { pageItems, pager } = usePaged(filtered, 25, q);

  async function remove(u: PortalUser) {
    if (!(await confirm({ title: `Delete user “${u.username}”?`, message: "Their activity history is kept.", confirmLabel: "Delete", danger: true }))) return;
    try { await api.deleteUser(u.id); toast(`User ${u.username} deleted.`); users.reload(); }
    catch (e) { toast((e as Error).message, "err"); }
  }

  return (
    <>
      <PageHeader title="Users & permissions"
        description="Who can sign in and what they may do. Permissions are granted only here. Every change is written to the activity log."
        actions={<Button variant="primary" icon="plus" onClick={() => setEdit("new")}>New user</Button>} />
      <Card tight>
        <div className="filters">
          <input className="input" placeholder="Search user name, name or e-mail" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 280 }} />
        </div>
        {users.error && <div style={{ padding: 14 }}><ErrorAlert error={users.error} onRetry={users.reload} /></div>}
        {users.loading && !users.data ? <Loading /> : !filtered.length ? <EmptyState icon="key" title="No users match" /> : (
          <>
            <table className="dt">
              <thead><tr><th>User</th><th>Role</th><th>Permissions</th><th>Status</th><th>Last sign-in</th><th /></tr></thead>
              <tbody>
                {pageItems.map((u) => (
                  <tr key={u.id}>
                    <td><b>{u.displayName || u.username}</b>{u.id === me?.id && <span className="subtle"> (you)</span>}
                      <div className="subtle mono small">{u.username}{u.email ? ` · ${u.email}` : ""}</div></td>
                    <td>{roleLabel(u)}</td>
                    <td><PermissionPills perms={u.permissions} admin={u.role === "admin"} /></td>
                    <td>{u.active ? <Badge kind="ok" dot>Active</Badge> : <Badge dot>Inactive</Badge>}
                      {u.mustChangePassword && <div className="subtle small">must set password</div>}</td>
                    <td className="subtle small">{u.lastLoginAt ? <>{fmtDateTime(u.lastLoginAt)}<div className="mono-sm">{u.lastLoginIp}</div></> : "never"}</td>
                    <td className="right nowrap">
                      <Button size="sm" icon="edit" onClick={() => setEdit(u)}>Edit</Button>{" "}
                      <Button size="sm" icon="key" onClick={() => setPw(u)}>Password</Button>{" "}
                      {u.id !== me?.id && <Button size="sm" className="btn-danger" icon="trash" onClick={() => remove(u)}>Delete</Button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {pager}
          </>
        )}
      </Card>
      {edit && <UserModal user={edit === "new" ? undefined : edit} self={edit !== "new" && edit.id === me?.id}
        onClose={() => setEdit(null)} onSaved={() => { setEdit(null); users.reload(); }} />}
      {pw && <PasswordModal user={pw} onClose={() => setPw(null)} onSaved={() => { setPw(null); users.reload(); }} />}
    </>
  );
}

function UserModal({ user, self, onClose, onSaved }: { user?: PortalUser; self: boolean; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const toast = useToast();
  const [username, setUsername] = useState(user?.username ?? "");
  const [displayName, setDisplayName] = useState(user?.displayName ?? "");
  const [email, setEmail] = useState(user?.email ?? "");
  const [role, setRole] = useState<UserRole>(user?.role ?? "user");
  const [perms, setPerms] = useState<PermissionSet>(user?.permissions ?? PRESET.user);
  const [active, setActive] = useState(user?.active ?? true);
  const [password, setPassword] = useState("");
  const [mustChange, setMustChange] = useState(true);
  const [err, setErr] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);

  function chooseRole(r: UserRole) { setRole(r); setPerms(PRESET[r]); }

  // the same rules the server applies, shown while typing
  const unameErr = !user && username && !/^[a-z0-9][a-z0-9._-]{2,39}$/.test(username.trim()) ? "3–40 characters: lower-case a–z, 0–9, . _ - (starting with a letter or digit)" : undefined;
  const emailErr = email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim()) ? "Not an e-mail address" : undefined;
  const pwErr = !user && password && (password.length < 8 ? "At least 8 characters" : !(/[A-Za-z]/.test(password) && /\d/.test(password)) ? "Use letters and digits" : undefined);
  const custom = role !== "admin" && PERMISSIONS.some((p) => perms[p] !== PRESET[role][p]);

  async function save() {
    setSaving(true); setErr(null);
    try {
      const body = { displayName: displayName.trim() || username.trim(), email: email.trim() || undefined, role, permissions: perms, active };
      if (user) await api.updateUser(user.id, body);
      else await api.createUser({ ...body, username: username.trim().toLowerCase(), password, mustChangePassword: mustChange });
      toast(user ? `User ${user.username} updated.` : `User ${username} created.`);
      onSaved();
    } catch (e) { setErr(e); } finally { setSaving(false); }
  }

  return (
    <Modal title={user ? `Edit ${user.username}` : "New user"} onClose={onClose} wide
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} disabled={!!emailErr || (!user && (!username.trim() || !password || !!unameErr || !!pwErr))} onClick={save}>{user ? "Save" : "Create user"}</Button></>}>
      <div className="col gap-16">
        <div className="form-grid">
          <Field className="span-4" label="User name" required error={unameErr} hint={user ? "Cannot be changed." : "a–z, 0–9, . _ -"}>
            <input className="input mono" value={username} disabled={!!user} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
          </Field>
          <Field className="span-4" label="Display name"><input className="input" value={displayName} onChange={(e) => setDisplayName(e.target.value)} /></Field>
          <Field className="span-4" label="E-mail" error={emailErr}><input className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        </div>
        <Field label="Role" hint={custom ? `${ROLE_LABEL[role]} with custom permissions — see the ticks below.` : ROLE_HELP[role]}>
          <div className="choice-cards">
            {(["user", "superuser", "admin"] as UserRole[]).map((r) => (
              <button key={r} type="button" className={`choice ${role === r ? "on" : ""}`} disabled={self && r !== "admin"} onClick={() => chooseRole(r)}>
                <span className="t">{ROLE_LABEL[r]}{role === r && custom && <> <Badge>custom</Badge></>}</span><span className="d">{ROLE_HELP[r]}</span>
              </button>
            ))}
          </div>
        </Field>
        <Field label="Permissions" hint={role === "admin" ? "Administrators always hold every permission." : "Everyone can view. Tick what this user may change."}>
          <div className="perm-grid">
            {PERMISSIONS.map((p) => (
              <div key={p}>
                <Checkbox checked={role === "admin" || perms[p]} disabled={role === "admin"} label={PERM_LABEL[p]}
                  onChange={(v) => setPerms({ ...perms, [p]: v })} />
                <div className="subtle small" style={{ marginLeft: 24 }}>{PERM_HELP[p]}</div>
              </div>
            ))}
          </div>
        </Field>
        <Checkbox checked={active} disabled={self} onChange={setActive} label="Active (can sign in)" />
        {!user && (
          <div className="form-grid">
            <Field className="span-6" label="Initial password" required error={pwErr || undefined} hint="At least 8 characters with letters and digits. Share it securely.">
              <PasswordInput value={password} onChange={setPassword} id="nu-pw" />
            </Field>
            <div className="span-6" style={{ alignSelf: "center" }}>
              <Checkbox checked={mustChange} onChange={setMustChange} label="User must set a new password at first sign-in" />
            </div>
          </div>
        )}
        {self && <Alert kind="info">You cannot remove your own admin role or deactivate yourself.</Alert>}
        {err != null && <ErrorAlert error={err} />}
      </div>
    </Modal>
  );
}

function PasswordModal({ user, onClose, onSaved }: { user: PortalUser; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const toast = useToast();
  const [pw, setPw] = useState("");
  const [must, setMust] = useState(true);
  const [err, setErr] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  async function save() {
    setSaving(true); setErr(null);
    try { await api.resetUserPassword(user.id, pw, must); toast(`Password reset for ${user.username}. Their open sessions were signed out.`); onSaved(); }
    catch (e) { setErr(e); } finally { setSaving(false); }
  }
  return (
    <Modal title={`Reset password · ${user.username}`} onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={saving} disabled={pw.length < 8} onClick={save}>Reset password</Button></>}>
      <div className="col gap-16">
        <Field label="New password" required hint="At least 8 characters with letters and digits."><PasswordInput value={pw} onChange={setPw} id="rp-pw" /></Field>
        <Checkbox checked={must} onChange={setMust} label="User must choose a new password at next sign-in" />
        {err != null && <ErrorAlert error={err} />}
      </div>
    </Modal>
  );
}
