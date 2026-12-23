import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import type { Client, ClientInput } from "../types/domain";
import { Badge, Button, Card, Checkbox, EmptyState, ErrorAlert, Field, Loading, Modal, PageHeader, useConfirm, useToast } from "../components/ui";
import { fmtDateTime } from "../lib/format";
import { Can, useAuth } from "../components/AuthContext";
import { usePaged } from "../components/Pagination";

export function ClientsPage() {
  const api = useApi();
  const clients = useAsync(() => api.listClients(), [api]);
  const pipelines = useAsync(() => api.listPipelines(), [api]);
  const sap = useAsync(() => api.listSapConnections(), [api]);
  const pg = useAsync(() => api.listPgConnections(), [api]);
  const [edit, setEdit] = useState<Client | "new" | null>(null);
  const { isAdmin } = useAuth();
  const toast = useToast();
  const confirm = useConfirm();
  async function remove(c: Client) {
    if (!(await confirm({ title: `Delete client “${c.name}”?`, message: "Only a client without connections, pipelines and templates can be deleted. This cannot be undone.", confirmLabel: "Delete", danger: true }))) return;
    try { await api.deleteClient(c.id); toast(`Client "${c.name}" deleted.`); clients.reload(); }
    catch (e) { toast((e as Error).message, "err"); }
  }
  const { pageItems, pager } = usePaged(clients.data);

  return (
    <>
      <PageHeader title="Clients" description={<>Each client owns its SAP connections and pipelines. Client codes map to EVA_CONFIG Customer_Master.{!isAdmin && <> Only a portal administrator can create or change clients.</>}</>}
        actions={<Can perm="admin"><Button variant="primary" icon="plus" onClick={() => setEdit("new")}>New client</Button></Can>} />
      {clients.error && <ErrorAlert error={clients.error} onRetry={clients.reload} />}
      <Card tight>
        {clients.loading && !clients.data ? <Loading /> : !clients.data?.length ? (
          <EmptyState icon="clients" title="No clients yet" action={<Can perm="admin"><Button variant="primary" icon="plus" onClick={() => setEdit("new")}>Create the first client</Button></Can>}>
            {isAdmin ? "Create a client before adding connections or pipelines." : "Ask a portal administrator to create a client."}
          </EmptyState>
        ) : (
          <><table className="dt">
            <thead><tr><th>Client</th><th>Code</th><th>Status</th><th className="num">SAP connections</th><th className="num">Pipelines</th><th>Created</th><th /></tr></thead>
            <tbody>
              {pageItems.map((c) => {
                const pl = pipelines.data?.filter((p) => p.clientId === c.id) ?? [];
                const nSap = sap.data?.filter((s) => s.clientId === c.id).length ?? 0;
                const nPg = pg.data?.filter((s) => s.clientId === c.id).length ?? 0;
                const inUse = pl.length + nSap + nPg > 0;
                return (
                  <tr key={c.id}>
                    <td><b>{c.name}</b>{c.description && <div className="subtle">{c.description}</div>}</td>
                    <td className="mono">{c.code}</td>
                    <td>{c.active ? <Badge kind="ok" dot>Active</Badge> : <Badge dot>Inactive</Badge>}</td>
                    <td className="num">{sap.data?.filter((s) => s.clientId === c.id).length ?? "—"}</td>
                    <td className="num"><Link to={`/pipelines?client=${c.id}`}>{pl.length}</Link>{pl.some((p) => p.status === "active") && <span className="subtle"> ({pl.filter((p) => p.status === "active").length} active)</span>}</td>
                    <td className="subtle">{fmtDateTime(c.createdAt)}</td>
                    <td className="right"><Can perm="admin"><Button size="sm" icon="edit" onClick={() => setEdit(c)}>Edit</Button>{" "}
                      <Button size="sm" variant="ghost" className="btn-danger" icon="trash" aria-label={`Delete ${c.name}`} disabled={inUse}
                        title={inUse ? "Has connections or pipelines: move or delete them first, or set the client inactive" : undefined}
                        onClick={() => remove(c)} /></Can></td>
                  </tr>
                );
              })}
            </tbody>
          </table>{pager}</>
        )}
      </Card>
      {edit && <ClientModal client={edit === "new" ? undefined : edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); clients.reload(); }} />}
    </>
  );
}

export function ClientForm({ value, onChange, errors }: { value: ClientInput; onChange: (v: ClientInput) => void; errors?: Record<string, string> }) {
  return (
    <div className="form-grid">
      <Field className="span-8" label="Client name" required error={errors?.name}>
        <input className="input" value={value.name} onChange={(e) => {
          const name = e.target.value;
          const auto = !value.code || value.code === codeFrom(value.name);
          onChange({ ...value, name, code: auto ? codeFrom(name) : value.code });
        }} />
      </Field>
      <Field className="span-4" label="Client code" required error={errors?.code} hint="A–Z, 0–9, _">
        <input className="input mono" value={value.code} maxLength={20} onChange={(e) => onChange({ ...value, code: e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, "") })} />
      </Field>
      <Field className="span-12" label="Description">
        <input className="input" value={value.description ?? ""} onChange={(e) => onChange({ ...value, description: e.target.value })} />
      </Field>
    </div>
  );
}
export const codeFrom = (name: string) => name.toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 20);

function ClientModal({ client, onClose, onSaved }: { client?: Client; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const toast = useToast();
  const [v, setV] = useState<ClientInput>(client ? { name: client.name, code: client.code, description: client.description, active: client.active } : { name: "", code: "", description: "", active: true });
  const [err, setErr] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  async function save() {
    setSaving(true); setErr(null);
    try {
      if (client) await api.updateClient(client.id, v); else await api.createClient(v);
      toast(`Client "${v.name}" saved.`);
      onSaved();
    } catch (e) { setErr(e); } finally { setSaving(false); }
  }
  return (
    <Modal title={client ? "Edit client" : "New client"} onClose={onClose}
      footer={<>{(!v.name.trim() || !v.code) && <span className="subtle small grow">Enter a client name and code to save.</span>}
        <Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={saving} onClick={save} disabled={!v.name.trim() || !v.code}>Save</Button></>}>
      <div className="col gap-16">
        <ClientForm value={v} onChange={setV} />
        <Checkbox checked={v.active} onChange={(a) => setV({ ...v, active: a })} label="Active" />
        {err != null && <ErrorAlert error={err} />}
      </div>
    </Modal>
  );
}
