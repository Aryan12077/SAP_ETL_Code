/* Admins share a custom template with chosen users (or everyone). The owner and admins always see it. */
import { useState } from "react";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { Alert, Button, Checkbox, ErrorAlert, Loading, Modal, useToast } from "../ui";
import type { SqlTemplate } from "../../types/domain";

export function ShareTemplateDialog({ t, onClose, onDone }: { t: SqlTemplate; onClose: () => void; onDone: (t: SqlTemplate) => void }) {
  const api = useApi();
  const toast = useToast();
  const users = useAsync(() => api.listUsers(), [api]);
  const [sel, setSel] = useState<string[]>(t.sharedWith ?? []);
  const [everyone, setEveryone] = useState(!!t.sharedWithAll);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const others = (users.data ?? []).filter((u) => u.id !== t.ownerId && u.role !== "admin" && u.active);

  async function save() {
    setBusy(true); setErr(null);
    try {
      const r = await api.shareTemplate(t.id, everyone ? [] : sel, everyone);
      toast(everyone ? `“${t.name}” is now visible to all users.` : sel.length ? `“${t.name}” shared with ${sel.length} user${sel.length > 1 ? "s" : ""}.` : `“${t.name}” is private to ${t.ownerName ?? "its owner"} again.`);
      onDone(r);
    } catch (e) { setErr(e); } finally { setBusy(false); }
  }

  return (
    <Modal title={`Share “${t.name}”`} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={save}>Save sharing</Button></>}>
      <div className="col gap-12">
        <div className="small subtle">Owner: <b>{t.ownerName ?? "—"}</b>{t.clientName ? <> · client {t.clientName}</> : null}. The owner and administrators always see it. Users it is shared with can use and duplicate it, but not change or delete it.</div>
        <Checkbox checked={everyone} onChange={setEveryone} label={<b>All users</b>} />
        {!everyone && (users.loading && !users.data ? <Loading /> : users.error ? <ErrorAlert error={users.error} /> : others.length ? (
          <div className="col-table" style={{ maxHeight: 260, padding: "6px 10px" }}>
            {others.map((u) => (
              <div key={u.id}>
                <Checkbox checked={sel.includes(u.id)} onChange={(v) => setSel(v ? [...sel, u.id] : sel.filter((x) => x !== u.id))}
                  label={<span>{u.displayName} <span className="subtle mono small">{u.username}</span></span>} />
              </div>
            ))}
          </div>
        ) : <Alert kind="info">There are no other active non-admin users.</Alert>)}
        {err != null && <ErrorAlert error={err} />}
      </div>
    </Modal>
  );
}
