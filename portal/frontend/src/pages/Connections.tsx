import { useState } from "react";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import type { PgConnection, SapConnection } from "../types/domain";
import { Badge, Button, Card, EmptyState, ErrorAlert, Loading, Modal, PageHeader, Tabs, TestResultAlert, useConfirm, useToast } from "../components/ui";
import { PgConnectionEditor, SapConnectionEditor, testedLabel } from "../components/ConnectionForms";
import { fmtRelative } from "../lib/format";
import { Can, useAuth } from "../components/AuthContext";
import { usePaged } from "../components/Pagination";

export function ConnectionsPage() {
  const api = useApi();
  const toast = useToast();
  const confirm = useConfirm();
  const [tab, setTab] = useState<"sap" | "pg">("sap");
  const [clientFilter, setClientFilter] = useState("");
  const clients = useAsync(() => api.listClients(), [api]);
  const sap = useAsync(() => api.listSapConnections(clientFilter || undefined), [api, clientFilter]);
  const pg = useAsync(() => api.listPgConnections(clientFilter || undefined), [api, clientFilter]);
  const [editSap, setEditSap] = useState<SapConnection | "new" | null>(null);
  const [editPg, setEditPg] = useState<PgConnection | "new" | null>(null);
  const [newClient, setNewClient] = useState("");
  const [testing, setTesting] = useState<string | null>(null);
  const [lastResult, setLastResult] = useState<{ id: string; r: Awaited<ReturnType<typeof api.testSapConnection>> } | null>(null);
  const clientName = (id: string | null) => (id ? clients.data?.find((c) => c.id === id)?.name ?? id : "Shared");
  const defaultClient = clientFilter || clients.data?.[0]?.id || "";
  const { can } = useAuth();
  const sapPage = usePaged(sap.data, 25, clientFilter);
  const pgPage = usePaged(pg.data, 25, clientFilter);

  async function test(kind: "sap" | "pg", id: string) {
    setTesting(id);
    try {
      const r = kind === "sap" ? await api.testSapConnection(id) : await api.testPgConnection(id);
      setLastResult({ id, r });
      kind === "sap" ? sap.reload() : pg.reload();
    } catch (e) { toast((e as Error).message, "err"); } finally { setTesting(null); }
  }
  async function remove(kind: "sap" | "pg", id: string, name: string) {
    if (!(await confirm({ title: `Delete connection “${name}”?`, message: "Its stored password is deleted too.", confirmLabel: "Delete", danger: true }))) return;
    try {
      kind === "sap" ? await api.deleteSapConnection(id) : await api.deletePgConnection(id);
      toast(`Deleted "${name}".`);
      kind === "sap" ? sap.reload() : pg.reload();
    } catch (e) { toast((e as Error).message, "err"); }
  }

  return (
    <>
      <PageHeader title="Connections" description="Saved SAP sources and PostgreSQL targets. Passwords are write-only: the API stores them server-side and never returns them."
        actions={<>
          <select className="select" style={{ width: 200 }} value={clientFilter} onChange={(e) => { setClientFilter(e.target.value); setLastResult(null); }} aria-label="Client">
            <option value="">All clients</option>
            {clients.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
          <Can perm="create"><Button variant="primary" icon="plus" disabled={tab === "sap" && !defaultClient} onClick={() => (tab === "sap" ? (setNewClient(""), setEditSap("new")) : setEditPg("new"))}>
            New {tab === "sap" ? "SAP" : "PostgreSQL"} connection
          </Button></Can>
        </>} />
      <Tabs value={tab} onChange={(t) => { setTab(t); setLastResult(null); }} tabs={[
        { value: "sap", label: <>SAP sources <Badge>{sap.data?.length ?? "…"}</Badge></> },
        { value: "pg", label: <>PostgreSQL targets <Badge>{pg.data?.length ?? "…"}</Badge></> },
      ]} />
      {lastResult && <div className="mb-16">
        <div className="row between mb-4"><span className="subtle small">Last test: <b>{[...(sap.data ?? []), ...(pg.data ?? [])].find((c) => c.id === lastResult.id)?.name ?? lastResult.id}</b></span>
          <Button size="sm" variant="ghost" onClick={() => setLastResult(null)}>Dismiss</Button></div>
        <TestResultAlert result={lastResult.r} /></div>}

      {tab === "sap" && (
        <Card tight>
          {sap.error ? <div className="card-body"><ErrorAlert error={sap.error} onRetry={sap.reload} /></div> :
            sap.loading && !sap.data ? <Loading /> : !sap.data?.length ? (
              <EmptyState icon="server" title="No SAP connections" action={defaultClient && can("create") && <Button variant="primary" icon="plus" onClick={() => (setNewClient(""), setEditSap("new"))}>Add SAP connection</Button>}>
                {defaultClient ? "Add an ECC or S/4HANA system to start building pipelines." : "Create a client first."}
              </EmptyState>
            ) : (
              <><table className="dt">
                <thead><tr><th>Name</th><th>Client</th><th>System</th><th>Method</th><th>Host / sysnr / client</th><th>User</th><th>Password</th><th>Last test</th><th /></tr></thead>
                <tbody>
                  {sapPage.pageItems.map((c) => (
                    <tr key={c.id}>
                      <td><b>{c.name}</b></td>
                      <td>{clientName(c.clientId)}</td>
                      <td><Badge kind="accent">{c.systemType === "HANA" ? "S/4HANA" : "ECC"}</Badge></td>
                      <td className="small">{c.connectorType === "RFC_ASHOST" ? "RFC app server" : c.connectorType === "RFC_MSHOST" ? "RFC msg server" : "HANA SQL"}</td>
                      <td className="mono small">{c.params.ashost ?? c.params.mshost ?? c.params.hanaHost} / {c.params.sysnr ?? "—"} / {c.params.client ?? "—"}{c.params.sysid ? ` (${c.params.sysid})` : ""}</td>
                      <td className="mono small">{c.user}</td>
                      <td>{c.hasPassword ? <Badge>Stored</Badge> : <Badge kind="warn">Missing</Badge>}</td>
                      <td>{testedLabel(c.lastTest)} <span className="subtle">{c.lastTest ? fmtRelative(c.lastTest.testedAt) : ""}</span></td>
                      <td className="right nowrap">
                        {can("create", "alter") && <><Button size="sm" icon="plug" loading={testing === c.id} onClick={() => test("sap", c.id)}>Test</Button>{" "}</>}
                        {can("alter") && <><Button size="sm" icon="edit" onClick={() => setEditSap(c)}>Edit</Button>{" "}</>}
                        {can("delete") && <Button size="sm" variant="ghost" className="btn-danger" icon="trash" aria-label="Delete" onClick={() => remove("sap", c.id, c.name)} />}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>{sapPage.pager}</>
            )}
        </Card>
      )}

      {tab === "pg" && (
        <Card tight>
          {pg.error ? <div className="card-body"><ErrorAlert error={pg.error} onRetry={pg.reload} /></div> :
            pg.loading && !pg.data ? <Loading /> : !pg.data?.length ? (
              <EmptyState icon="db" title="No PostgreSQL targets" action={can("create") && <Button variant="primary" icon="plus" onClick={() => setEditPg("new")}>Add PostgreSQL target</Button>}>
                The staging database that receives stg_sap_* tables.
              </EmptyState>
            ) : (
              <><table className="dt">
                <thead><tr><th>Name</th><th>Scope</th><th>Host:port / database</th><th>Default schema</th><th>User</th><th>SSL</th><th>Last test</th><th /></tr></thead>
                <tbody>
                  {pgPage.pageItems.map((c) => (
                    <tr key={c.id}>
                      <td><b>{c.name}</b></td>
                      <td>{clientName(c.clientId)}</td>
                      <td className="mono small">{c.host}:{c.port} / {c.database}</td>
                      <td className="mono small">{c.defaultSchema}</td>
                      <td className="mono small">{c.user}</td>
                      <td className="small">{c.sslMode}</td>
                      <td>{testedLabel(c.lastTest)} <span className="subtle">{c.lastTest ? fmtRelative(c.lastTest.testedAt) : ""}</span></td>
                      <td className="right nowrap">
                        {can("create", "alter") && <><Button size="sm" icon="plug" loading={testing === c.id} onClick={() => test("pg", c.id)}>Test</Button>{" "}</>}
                        {can("alter") && <><Button size="sm" icon="edit" onClick={() => setEditPg(c)}>Edit</Button>{" "}</>}
                        {can("delete") && <Button size="sm" variant="ghost" className="btn-danger" icon="trash" aria-label="Delete" onClick={() => remove("pg", c.id, c.name)} />}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>{pgPage.pager}</>
            )}
        </Card>
      )}

      {editSap && (
        <Modal wide title={editSap === "new" ? "New SAP connection" : `Edit ${editSap.name}`} onClose={() => setEditSap(null)}>
          {editSap === "new" && clients.data && (
            <div className="mb-16 row"><label className="label" htmlFor="new-sap-client">Client</label>
              <select id="new-sap-client" className="select" style={{ width: 260 }} value={newClient || defaultClient} onChange={(e) => setNewClient(e.target.value)}>
                {clients.data.filter((c) => c.active || c.id === (newClient || defaultClient)).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select></div>
          )}
          <SapConnectionEditor initial={editSap === "new" ? undefined : editSap} clientId={editSap === "new" ? (newClient || defaultClient) : editSap.clientId}
            onSaved={() => { setEditSap(null); sap.reload(); }} onCancel={() => setEditSap(null)} />
        </Modal>
      )}
      {editPg && (
        <Modal wide title={editPg === "new" ? "New PostgreSQL target" : `Edit ${editPg.name}`} onClose={() => setEditPg(null)}>
          <PgConnectionEditor initial={editPg === "new" ? undefined : editPg} clientId={editPg === "new" ? (clientFilter || null) : editPg.clientId}
            onSaved={() => { setEditPg(null); pg.reload(); }} onCancel={() => setEditPg(null)} />
        </Modal>
      )}
    </>
  );
}
