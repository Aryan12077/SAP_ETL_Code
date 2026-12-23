import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import { FUNCTIONAL_MODULES, type FunctionalModule, type PipelineStatus } from "../types/domain";
import { Badge, Button, Card, EmptyState, ErrorAlert, Loading, PageHeader, PipelineStatusBadge, RunStatusBadge, useConfirm, useToast } from "../components/ui";
import { fmtRelative } from "../lib/format";
import { Can, useAuth } from "../components/AuthContext";
import { usePaged } from "../components/Pagination";

export function PipelinesPage() {
  const api = useApi();
  const nav = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const [sp, setSp] = useSearchParams();
  const clientId = sp.get("client") ?? "";
  const [status, setStatus] = useState<PipelineStatus | "">("");
  const [module, setModule] = useState<FunctionalModule | "">("");
  const [q, setQ] = useState("");
  const clients = useAsync(() => api.listClients(), [api]);
  const list = useAsync(() => api.listPipelines({ clientId, status, module, q }), [api, clientId, status, module, q]);
  const [busy, setBusy] = useState<string | null>(null);
  const { can } = useAuth();
  const { pageItems, pager } = usePaged(list.data, 25, `${clientId}|${status}|${module}|${q}`);
  const clientName = (id: string) => clients.data?.find((c) => c.id === id)?.name ?? "…";

  async function toggle(id: string, to: PipelineStatus) {
    setBusy(id);
    try { await api.setPipelineStatus(id, to); toast(to === "disabled" ? "Pipeline disabled." : "Pipeline enabled."); list.reload(); }
    catch (e) { toast(`${(e as Error).message}`, "err"); } finally { setBusy(null); }
  }
  async function remove(id: string, name: string) {
    if (!(await confirm({ title: `Delete pipeline “${name}”?`, message: "Its run history and logs are kept. This cannot be undone.", confirmLabel: "Delete", danger: true }))) return;
    setBusy(id);
    try { await api.deletePipeline(id); toast(`Pipeline "${name}" deleted.`); list.reload(); }
    catch (e) { toast(`${(e as Error).message}`, "err"); } finally { setBusy(null); }
  }

  return (
    <>
      <PageHeader title="Extraction Pipelines" description="Each pipeline reproduces one SAP report / T-code for one client: source, target, tables and load strategy."
        actions={<Can perm="create"><Button variant="primary" icon="plus" onClick={() => nav("/pipelines/new")}>Create pipeline</Button></Can>} />
      <div className="row wrap mb-16">
        <input className="input" style={{ width: 240 }} placeholder="Search name or T-code" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" style={{ width: 180 }} value={clientId} onChange={(e) => { const n = new URLSearchParams(sp); e.target.value ? n.set("client", e.target.value) : n.delete("client"); setSp(n); }} aria-label="Client">
          <option value="">All clients</option>
          {clients.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <select className="select" style={{ width: 200 }} value={module} onChange={(e) => setModule(e.target.value as FunctionalModule | "")} aria-label="Module">
          <option value="">All modules</option>
          {FUNCTIONAL_MODULES.map((m) => <option key={m}>{m}</option>)}
        </select>
        <select className="select" style={{ width: 150 }} value={status} onChange={(e) => setStatus(e.target.value as PipelineStatus | "")} aria-label="Status">
          <option value="">Any status</option><option value="active">Active</option><option value="draft">Draft</option><option value="disabled">Disabled</option>
        </select>
      </div>
      {list.error && <ErrorAlert error={list.error} onRetry={list.reload} />}
      <Card tight>
        {list.loading && !list.data ? <Loading /> : !list.data?.length ? (
          <EmptyState icon="pipeline" title={q || status || module || clientId ? "No pipelines match the filters" : "No pipelines yet"}
            action={<Can perm="create"><Button variant="primary" icon="plus" onClick={() => nav("/pipelines/new")}>Create pipeline</Button></Can>}>
            A pipeline describes which SAP tables and columns to extract and how to load them.
          </EmptyState>
        ) : (
          <><table className="dt">
            <thead><tr><th>Pipeline</th><th>Client</th><th>Module · T-code</th><th>Source</th><th className="num">Tables</th><th>Load mode</th><th>Status</th><th>Last run</th><th /></tr></thead>
            <tbody>
              {pageItems.map((p) => {
                return (
                  <tr key={p.id} className="clickable" onClick={() => nav(`/pipelines/${p.id}`)}>
                    <td><Link to={`/pipelines/${p.id}`} onClick={(e) => e.stopPropagation()}><b>{p.name}</b></Link><div className="subtle mono">v{p.version}</div></td>
                    <td>{clientName(p.clientId)}</td>
                    <td>{p.module}{p.tcode && <> · <span className="mono">{p.tcode}</span></>}</td>
                    <td><Badge kind="accent">{p.source.systemType === "HANA" ? "S/4HANA" : "ECC"}</Badge></td>
                    <td className="num">{p.tables.length}</td>
                    <td className="small">{p.load?.mode === "incremental" ? <>Incremental <span className="subtle">by {p.load.documentKey}</span></> : "Full reload"}</td>
                    <td><PipelineStatusBadge status={p.status} /></td>
                    <td className="nowrap">{p.lastExecution ? <><RunStatusBadge status={p.lastExecution.status} /> <span className="subtle">{fmtRelative(p.lastExecution.startedAt)}</span></> : <span className="subtle">Never</span>}</td>
                    <td className="right nowrap" onClick={(e) => e.stopPropagation()}>
                      {can("alter") && <><Button size="sm" icon="edit" onClick={() => nav(`/pipelines/${p.id}/edit`)}>Edit</Button>{" "}
                      {p.status === "disabled"
                        ? <Button size="sm" icon="power" loading={busy === p.id} onClick={() => toggle(p.id, "active")}>Enable</Button>
                        : p.status === "active" ? <Button size="sm" icon="power" loading={busy === p.id} onClick={() => toggle(p.id, "disabled")}>Disable</Button> : null}{" "}</>}
                      {can("delete") && <Button size="sm" variant="ghost" className="btn-danger" icon="trash" aria-label={`Delete ${p.name}`} title="Delete pipeline" onClick={() => remove(p.id, p.name)} />}
                      {!can("alter", "delete") && <span className="subtle small">view only</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>{pager}</>
        )}
      </Card>
    </>
  );
}
