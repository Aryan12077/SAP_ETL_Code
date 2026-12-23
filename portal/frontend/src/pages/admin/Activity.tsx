/* Admin → Activity log: who did what, when and from which IP. Server-paged. */
import { useState } from "react";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { Badge, Button, Card, EmptyState, ErrorAlert, Loading, Modal, PageHeader } from "../../components/ui";
import { Pager } from "../../components/Pagination";
import { fmtDateTime } from "../../lib/format";
import type { ActivityEntry } from "../../types/domain";
import type { ActivityFilter } from "../../api/types";

const ACTIONS: [string, string][] = [
  ["", "All actions"], ["connection.", "Connections (added / changed / removed / tested)"], ["connection.created", "Connection added"],
  ["connection.deleted", "Connection removed"], ["pipeline.", "Pipelines"], ["pipeline.deleted", "Pipeline deleted"], ["run.", "Runs"],
  ["client.", "Clients"], ["user.", "Users & permissions"], ["auth.", "Sign-in / sign-out"], ["auth.login_failed", "Failed sign-ins"],
  ["permission.denied", "Refused (no permission)"],
];

export function describe(a: string) {
  const m: Record<string, string> = {
    "auth.setup": "Created first administrator", "auth.login": "Signed in", "auth.login_failed": "Sign-in failed", "auth.logout": "Signed out",
    "auth.password_changed": "Changed own password", "client.created": "Created client", "client.updated": "Changed client", "client.deleted": "Deleted client", "pipeline.schedule_paused": "Paused schedule", "pipeline.schedule_resumed": "Resumed schedule", "settings.scheduler_changed": "Changed scheduler settings", "settings.notifications_changed": "Changed e-mail alerts", "settings.notifications_tested": "Sent test e-mail",
    "connection.created": "Added connection", "connection.updated": "Changed connection", "connection.deleted": "Removed connection",
    "connection.tested": "Tested connection", "pipeline.created": "Created pipeline", "pipeline.updated": "Changed pipeline",
    "pipeline.activated": "Activated pipeline", "pipeline.disabled": "Disabled pipeline", "pipeline.set_to_draft": "Set pipeline to draft",
    "pipeline.deleted": "Deleted pipeline", "run.started": "Started run", "run.cancelled": "Cancelled run", "user.created": "Created user",
    "user.updated": "Changed user / permissions", "user.password_reset": "Reset password", "user.deleted": "Deleted user",
    "permission.denied": "Refused: no permission",
  };
  return m[a] ?? a;
}

export function ActivityPage() {
  const api = useApi();
  const [f, setF] = useState<ActivityFilter>({ offset: 0, limit: 50 });
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<ActivityEntry | null>(null);
  const users = useAsync(() => api.listUsers(), [api]);
  const page = useAsync(() => api.listActivity(f), [api, JSON.stringify(f)]);
  const set = (patch: Partial<ActivityFilter>) => setF((x) => ({ ...x, ...patch, offset: 0 }));
  const limit = f.limit ?? 50;

  return (
    <>
      <PageHeader title="Activity log" description="Every sign-in and every change to clients, connections, pipelines, runs and users, with the user, time and IP address. The log is append-only." />
      <Card tight>
        <form className="filters" onSubmit={(e) => { e.preventDefault(); set({ q: q.trim() || undefined }); }}>
          <input className="input" placeholder="Search object, user, IP" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 220 }} />
          <select className="select" value={f.action ?? ""} onChange={(e) => set({ action: e.target.value || undefined })} aria-label="Action">
            {ACTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
          <select className="select" value={f.userId ?? ""} onChange={(e) => set({ userId: e.target.value || undefined })} aria-label="User">
            <option value="">All users</option>
            {users.data?.map((u) => <option key={u.id} value={u.id}>{u.displayName || u.username}</option>)}
          </select>
          <select className="select" value={f.outcome ?? ""} onChange={(e) => set({ outcome: e.target.value || undefined })} aria-label="Outcome">
            <option value="">Any outcome</option><option value="success">Success</option><option value="failed">Failed</option><option value="denied">Denied</option>
          </select>
          <input className="input" type="date" value={f.dateFrom ?? ""} onChange={(e) => set({ dateFrom: e.target.value || undefined })} aria-label="From" />
          <input className="input" type="date" value={f.dateTo ?? ""} min={f.dateFrom} onChange={(e) => set({ dateTo: e.target.value || undefined })} aria-label="To" />
          {f.dateFrom && f.dateTo && f.dateFrom > f.dateTo && <span className="small" role="alert" style={{ color: "var(--err)" }}>“From” is after “To”.</span>}
          <Button type="submit" size="sm" icon="search">Search</Button>
          <Button type="button" size="sm" variant="ghost" icon="refresh" onClick={page.reload}>Refresh</Button>
        </form>
        {page.error && <div style={{ padding: 14 }}><ErrorAlert error={page.error} onRetry={page.reload} /></div>}
        {page.loading && !page.data ? <Loading /> : !page.data?.items.length ? <EmptyState icon="clock" title="No activity matches these filters" /> : (
          <>
            <table className="dt">
              <thead><tr><th>Time</th><th>User</th><th>IP address</th><th>Action</th><th>Object</th><th>Details</th></tr></thead>
              <tbody>
                {page.data.items.map((e) => (
                  <tr key={e.id} onClick={() => setOpen(e)} style={{ cursor: "pointer" }}>
                    <td className="nowrap small">{fmtDateTime(e.ts)}</td>
                    <td>{e.displayName || e.username || <span className="subtle">anonymous</span>}{e.username && e.displayName && <div className="subtle mono small">{e.username}</div>}</td>
                    <td className="mono-sm">{e.ip}</td>
                    <td>{describe(e.action)}{" "}
                      {e.outcome !== "success" && <Badge kind={e.outcome === "denied" ? "warn" : "err"}>{e.outcome}</Badge>}
                      <div className="subtle mono small">{e.action}</div></td>
                    <td>{e.entityName ?? e.entityId ?? "—"}{e.entityType && <div className="subtle small">{e.entityType}</div>}</td>
                    <td className="details-cell mono-sm subtle">{Object.keys(e.details ?? {}).length ? JSON.stringify(e.details) : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Pager page={Math.floor((f.offset ?? 0) / limit) + 1} pageSize={limit} total={page.data.total} label="entries"
              onPage={(p) => setF((x) => ({ ...x, offset: (p - 1) * limit }))} onPageSize={(s) => setF((x) => ({ ...x, limit: s, offset: 0 }))} />
          </>
        )}
      </Card>
      {open && (
        <Modal title={describe(open.action)} onClose={() => setOpen(null)}>
          <dl className="kv">
            <dt>Time</dt><dd>{fmtDateTime(open.ts)}</dd>
            <dt>User</dt><dd>{open.displayName ?? "—"} <span className="mono subtle">{open.username ?? ""}</span></dd>
            <dt>IP address</dt><dd className="mono">{open.ip}</dd>
            {open.userAgent && <><dt>Browser</dt><dd className="small">{open.userAgent}</dd></>}
            <dt>Action</dt><dd className="mono">{open.action} · {open.outcome}</dd>
            <dt>Object</dt><dd>{open.entityType ?? "—"} {open.entityName ?? ""} <span className="mono subtle">{open.entityId ?? ""}</span></dd>
          </dl>
          <pre className="code mt-12" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(open.details ?? {}, null, 2)}</pre>
        </Modal>
      )}
    </>
  );
}
