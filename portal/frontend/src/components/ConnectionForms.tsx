/* Reusable SAP and PostgreSQL connection editors (form + Test + Save). */
import { useEffect, useState } from "react";
import type {
  BackendCapabilities, ConnectionTestResult, PgConnection, PgConnectionInput, PgSslMode,
  SapConnection, SapConnectionInput, SapConnectorType, SapSystemType,
} from "../types/domain";
import { useApi } from "../api";
import { errorText } from "../lib/hooks";
import { Alert, Badge, Button, ErrorAlert, Field, PasswordInput, Segmented, TestResultAlert, useToast } from "./ui";
import { useCapabilities } from "./AppContext";
import { isValidPgIdentifier } from "../lib/naming";

/* =========================== SAP =========================== */

export function emptySapInput(clientId: string, systemType: SapSystemType): SapConnectionInput {
  return { clientId, name: "", systemType, connectorType: "RFC_ASHOST", params: { lang: "EN" }, user: "", password: "" };
}

export function sapInputFrom(c: SapConnection): SapConnectionInput {
  const { id: _i, hasPassword: _h, lastTest: _l, createdAt: _c, updatedAt: _u, ...rest } = c;
  return { ...rest, params: { ...c.params }, password: "" };
}

export function sapFieldErrors(i: SapConnectionInput, isNew: boolean): Record<string, string> {
  const e: Record<string, string> = {};
  const p = i.params;
  if (!i.name.trim()) e.name = "Required";
  if (i.connectorType === "RFC_ASHOST") {
    if (!p.ashost?.trim()) e.ashost = "Required";
    if (!/^\d{2}$/.test(p.sysnr ?? "")) e.sysnr = "Two digits, e.g. 00";
  }
  if (i.connectorType === "RFC_MSHOST") {
    if (!p.mshost?.trim()) e.mshost = "Required";
    if (!p.sysid?.trim()) e.sysid = "Required for load balancing";
    if (!p.group?.trim()) e.group = "Required (often PUBLIC)";
  }
  if (i.connectorType !== "HANA_SQL" && !/^\d{3}$/.test(p.client ?? "")) e.client = "Three digits, e.g. 300";
  if (i.connectorType === "HANA_SQL") {
    if (!p.hanaHost?.trim()) e.hanaHost = "Required";
    if (!p.sqlPort) e.sqlPort = "Required";
  }
  if (p.sysid && !/^[A-Z][A-Z0-9]{2}$/.test(p.sysid)) e.sysid = "Three characters, e.g. S4P";
  if (p.lang && !/^[A-Z]{1,2}$/.test(p.lang)) e.lang = "1–2 letters, e.g. EN";
  if (p.saprouter && i.connectorType !== "HANA_SQL" && !SAPROUTER.test(p.saprouter))
    e.saprouter = "Use the form /H/<router host>/S/<port>/H/ (one /H/ hop per router, no spaces)";
  if (!i.user.trim()) e.user = "Required";
  if (isNew && !i.password) e.password = "Required for a new connection";
  return e;
}

/** SAP router string: one or more /H/host[/S/port][/W/password] hops, optionally ending with /H/. */
export const SAPROUTER = /^(\/H\/[^/\s]+(\/S\/[^/\s]+)?(\/W\/[^/\s]+)?)+(\/H\/?)?$/;

/** The host of the first router hop (to warn when it is the application server itself). */
export const routerHost = (r?: string) => /^\/H\/([^/]+)/.exec(r ?? "")?.[1] ?? null;

function ConnectorChoice({ value, systemType, caps, onChange }: {
  value: SapConnectorType; systemType: SapSystemType; caps: BackendCapabilities | null; onChange: (v: SapConnectorType) => void;
}) {
  const list = (caps?.sapConnectors ?? []).filter((c) => c.systemTypes.includes(systemType));
  return (
    <div className="choice-cards">
      {list.map((c) => (
        <button key={c.value} type="button" className={`choice ${value === c.value ? "on" : ""}`}
          disabled={c.status !== "supported"} onClick={() => onChange(c.value)}>
          <span className="row between"><span className="t">{c.label}</span>
            {c.status === "supported" ? <Badge kind="ok">Supported</Badge> : <Badge>Not in backend yet</Badge>}</span>
          <span className="d">{c.note}</span>
        </button>
      ))}
    </div>
  );
}

export function SapConnectionEditor({ initial, clientId, systemType, lockSystem, onSaved, onCancel, compact }: {
  initial?: SapConnection; clientId: string; systemType?: SapSystemType; lockSystem?: boolean;
  onSaved: (c: SapConnection) => void; onCancel?: () => void; compact?: boolean;
}) {
  const api = useApi();
  const toast = useToast();
  const { capabilities } = useCapabilities();
  const [v, setV] = useState<SapConnectionInput>(() => initial ? sapInputFrom(initial) : emptySapInput(clientId, systemType ?? "HANA"));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [test, setTest] = useState<ConnectionTestResult | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const isNew = !initial;
  // a new connection follows the client chosen around the form (keeps what was typed)
  useEffect(() => { if (isNew && clientId && v.clientId !== clientId) setV((x) => ({ ...x, clientId })); }, [clientId]); // eslint-disable-line react-hooks/exhaustive-deps
  const errors = sapFieldErrors(v, isNew);
  const show = (k: string) => (touched ? errors[k] : undefined);
  const set = (patch: Partial<SapConnectionInput>) => { setV((x) => ({ ...x, ...patch })); setTest(null); };
  const setP = (patch: Partial<SapConnectionInput["params"]>) => { setV((x) => ({ ...x, params: { ...x.params, ...patch } })); setTest(null); };
  const p = v.params;

  async function runTest() {
    setTouched(true); setErr(null);
    const blocking = Object.keys(errors).filter((k) => k !== "name" && !(k === "password" && !isNew));
    if (blocking.length) return;
    setTesting(true);
    try {
      // unsaved edits or a new password → test parameters; otherwise test the stored connection
      const dirty = isNew || !!v.password || JSON.stringify(sapInputFrom(initial!)) !== JSON.stringify({ ...v, password: "" });
      if (dirty && !v.password && initial?.hasPassword) {
        setTest({ ok: false, message: "Enter the password to test changed parameters (stored passwords are never sent back to the browser).", testedAt: new Date().toISOString() });
      } else {
        setTest(dirty ? await api.testSapConnectionParams(v) : await api.testSapConnection(initial!.id));
      }
    } catch (e) { setErr(e); } finally { setTesting(false); }
  }

  async function save() {
    setTouched(true); setErr(null);
    if (Object.keys(errors).length) return;
    setSaving(true);
    try {
      const payload = { ...v, password: v.password || undefined };
      const saved = isNew ? await api.createSapConnection(payload) : await api.updateSapConnection(initial!.id, payload);
      toast(`Connection "${saved.name}" saved.`);
      setV((x) => ({ ...x, password: "" }));
      onSaved(saved);
    } catch (e) { setErr(e); } finally { setSaving(false); }
  }

  return (
    <div className="col gap-16">
      {!lockSystem && (
        <Field label="Source system">
          <Segmented value={v.systemType} onChange={(s) => set({ systemType: s, connectorType: "RFC_ASHOST" })}
            options={[{ value: "ECC", label: "SAP ECC" }, { value: "HANA", label: "SAP S/4HANA" }]} />
        </Field>
      )}
      {!compact && (
        <Field label="Connection method" hint="Only methods the backend reports as supported can be selected.">
          <ConnectorChoice value={v.connectorType} systemType={v.systemType} caps={capabilities} onChange={(c) => set({ connectorType: c })} />
        </Field>
      )}

      <div className="form-grid">
        <Field className="span-6" label="Connection name" required error={show("name")}>
          <input className="input" value={v.name} onChange={(e) => set({ name: e.target.value })} placeholder={`e.g. ${v.systemType === "HANA" ? "S/4HANA PRD" : "ECC PRD"}`} />
        </Field>
        <Field className="span-6" label="System ID (SID)" error={show("sysid")} hint={v.connectorType === "RFC_ASHOST" ? "Informational for direct logon" : undefined}
          required={v.connectorType === "RFC_MSHOST"}>
          <input className="input mono" value={p.sysid ?? ""} maxLength={3} onChange={(e) => setP({ sysid: e.target.value.toUpperCase() })} placeholder="S4P" />
        </Field>

        {v.connectorType === "RFC_ASHOST" && <>
          <Field className="span-6" label="Application server host" required error={show("ashost")} hint="PyRFC ashost">
            <input className="input mono" value={p.ashost ?? ""} onChange={(e) => setP({ ashost: e.target.value.trim() })} placeholder="sap-app.company.local" />
          </Field>
          <Field className="span-3" label="System number" required error={show("sysnr")} hint="Instance, e.g. 00">
            <input className="input mono" value={p.sysnr ?? ""} maxLength={2} inputMode="numeric" onChange={(e) => setP({ sysnr: e.target.value.replace(/\D/g, "") })} placeholder="00" />
          </Field>
        </>}
        {v.connectorType === "RFC_MSHOST" && <>
          <Field className="span-6" label="Message server host" required error={show("mshost")}>
            <input className="input mono" value={p.mshost ?? ""} onChange={(e) => setP({ mshost: e.target.value.trim() })} />
          </Field>
          <Field className="span-3" label="Message server service" hint="Port or sapms<SID>">
            <input className="input mono" value={p.msserv ?? ""} onChange={(e) => setP({ msserv: e.target.value.trim() })} placeholder="3600" />
          </Field>
          <Field className="span-3" label="Logon group" required error={show("group")}>
            <input className="input mono" value={p.group ?? ""} onChange={(e) => setP({ group: e.target.value.toUpperCase() })} placeholder="PUBLIC" />
          </Field>
        </>}
        {v.connectorType === "HANA_SQL" && <>
          <Field className="span-6" label="HANA database host" required error={show("hanaHost")}>
            <input className="input mono" value={p.hanaHost ?? ""} onChange={(e) => setP({ hanaHost: e.target.value.trim() })} />
          </Field>
          <Field className="span-2" label="Instance no.">
            <input className="input mono" value={p.instanceNumber ?? ""} maxLength={2}
              onChange={(e) => { const n = e.target.value.replace(/\D/g, ""); setP({ instanceNumber: n, sqlPort: n.length === 2 ? Number(`3${n}15`) : p.sqlPort }); }} />
          </Field>
          <Field className="span-2" label="SQL port" required error={show("sqlPort")} hint="3<inst>15 tenant">
            <input className="input mono" type="number" value={p.sqlPort ?? ""} onChange={(e) => setP({ sqlPort: Number(e.target.value) || undefined })} />
          </Field>
          <Field className="span-2" label="Tenant DB">
            <input className="input mono" value={p.tenantDatabase ?? ""} onChange={(e) => setP({ tenantDatabase: e.target.value.toUpperCase() })} />
          </Field>
        </>}
        {v.connectorType !== "HANA_SQL" && (
          <Field className="span-3" label="Client" required error={show("client")} hint="Logon client">
            <input className="input mono" value={p.client ?? ""} maxLength={3} inputMode="numeric" onChange={(e) => setP({ client: e.target.value.replace(/\D/g, "") })} placeholder="300" />
          </Field>
        )}
        {v.connectorType !== "HANA_SQL" && <>
          <Field className="span-9" label="SAP router string" error={show("saprouter")}
            hint={p.saprouter && routerHost(p.saprouter) && [p.ashost, p.mshost].includes(routerHost(p.saprouter)!)
              ? "Check: the router host is the same as the SAP server host. The router is usually a different machine."
              : "Optional — e.g. /H/router.host/S/3299/H/"}>
            <input className="input mono" value={p.saprouter ?? ""} onChange={(e) => setP({ saprouter: e.target.value.trim() || undefined })} />
          </Field>
          <Field className="span-3" label="Language" error={show("lang")}>
            <input className="input mono" value={p.lang ?? ""} maxLength={2} onChange={(e) => setP({ lang: e.target.value.toUpperCase() })} placeholder="EN" />
          </Field>
        </>}

        <Field className="span-6" label="User" required error={show("user")} hint="RFC / system user with S_RFC and S_TABU_DIS">
          <input className="input mono" value={v.user} autoComplete="off" onChange={(e) => set({ user: e.target.value.toUpperCase() })} />
        </Field>
        <Field className="span-6" label="Password" required={isNew} error={show("password")}
          hint={initial?.hasPassword ? "A password is stored on the server. It is never shown here." : "Sent once over HTTPS and stored only on the server."}>
          <PasswordInput value={v.password ?? ""} onChange={(pw) => set({ password: pw })} hasStored={initial?.hasPassword} />
        </Field>
      </div>

      {v.connectorType === "RFC_ASHOST" && (
        <Alert kind="info">
          ECC and S/4HANA both connect over RFC to the ABAP application server here (as in <code>connections.py</code>).
          Data is read with BBP_RFC_READ_TABLE, falling back to RFC_READ_TABLE.
        </Alert>
      )}

      {test && <TestResultAlert result={test} />}
      {err != null && <ErrorAlert error={err} />}

      <div className="row">
        <Button icon="plug" onClick={runTest} loading={testing}>Test connection</Button>
        <div className="grow" />
        {onCancel && <Button variant="ghost" onClick={onCancel}>Cancel</Button>}
        <Button variant="primary" icon="check" onClick={save} loading={saving}>{isNew ? "Save connection" : "Save changes"}</Button>
      </div>
    </div>
  );
}

/* =========================== PostgreSQL =========================== */

export function emptyPgInput(clientId: string | null): PgConnectionInput {
  return { clientId, name: "", host: "", port: 5432, database: "", defaultSchema: "sap_stg_hana", user: "", sslMode: "require", password: "" };
}
export function pgInputFrom(c: PgConnection): PgConnectionInput {
  const { id: _i, hasPassword: _h, lastTest: _l, createdAt: _c, updatedAt: _u, ...rest } = c;
  return { ...rest, password: "" };
}
function pgErrors(v: PgConnectionInput, isNew: boolean) {
  const e: Record<string, string> = {};
  if (!v.name.trim()) e.name = "Required";
  if (!v.host.trim()) e.host = "Required";
  if (!(v.port > 0 && v.port < 65536)) e.port = "1–65535";
  if (!v.database.trim()) e.database = "Required";
  if (!isValidPgIdentifier(v.defaultSchema)) e.defaultSchema = "Lower-case identifier";
  if (!v.user.trim()) e.user = "Required";
  if (isNew && !v.password) e.password = "Required for a new connection";
  return e;
}

export function PgConnectionEditor({ initial, clientId, onSaved, onCancel, schemaToTest }: {
  initial?: PgConnection; clientId: string | null; onSaved: (c: PgConnection) => void; onCancel?: () => void; schemaToTest?: string;
}) {
  const api = useApi();
  const toast = useToast();
  const [v, setV] = useState<PgConnectionInput>(() => initial ? pgInputFrom(initial) : emptyPgInput(clientId));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [test, setTest] = useState<ConnectionTestResult | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const isNew = !initial;
  const errors = pgErrors(v, isNew);
  const show = (k: string) => (touched ? errors[k] : undefined);
  const set = (patch: Partial<PgConnectionInput>) => { setV((x) => ({ ...x, ...patch })); setTest(null); };

  async function runTest() {
    setTouched(true); setErr(null);
    if (Object.keys(errors).some((k) => k !== "name" && !(k === "password" && !isNew))) return;
    setTesting(true);
    try {
      const dirty = isNew || !!v.password || JSON.stringify(pgInputFrom(initial!)) !== JSON.stringify({ ...v, password: "" });
      if (dirty && !v.password && initial?.hasPassword)
        setTest({ ok: false, message: "Enter the password to test changed parameters.", testedAt: new Date().toISOString() });
      else setTest(dirty ? await api.testPgConnectionParams(v, schemaToTest) : await api.testPgConnection(initial!.id, schemaToTest));
    } catch (e) { setErr(e); } finally { setTesting(false); }
  }
  async function save() {
    setTouched(true); setErr(null);
    if (Object.keys(errors).length) return;
    setSaving(true);
    try {
      const payload = { ...v, password: v.password || undefined };
      const saved = isNew ? await api.createPgConnection(payload) : await api.updatePgConnection(initial!.id, payload);
      toast(`Connection "${saved.name}" saved.`);
      onSaved(saved);
    } catch (e) { setErr(e); } finally { setSaving(false); }
  }

  return (
    <div className="col gap-16">
      <div className="form-grid">
        <Field className="span-6" label="Connection name" required error={show("name")}>
          <input className="input" value={v.name} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Staging DB" />
        </Field>
        <Field className="span-6" label="Scope" hint="Shared targets can be reused by any client.">
          <Segmented value={v.clientId === null ? "shared" : "client"} onChange={(s) => set({ clientId: s === "shared" ? null : clientId })}
            options={[{ value: "client", label: "This client only", disabled: !clientId }, { value: "shared", label: "Shared" }]} />
        </Field>
        <Field className="span-8" label="Host" required error={show("host")}>
          <input className="input mono" value={v.host} onChange={(e) => set({ host: e.target.value.trim() })} placeholder="pg.company.local" />
        </Field>
        <Field className="span-4" label="Port" required error={show("port")}>
          <input className="input mono" type="number" value={v.port} onChange={(e) => set({ port: Number(e.target.value) })} />
        </Field>
        <Field className="span-4" label="Database name" required error={show("database")}>
          <input className="input mono" value={v.database} onChange={(e) => set({ database: e.target.value.trim() })} />
        </Field>
        <Field className="span-4" label="Default schema" required error={show("defaultSchema")} hint="sap_stg_ecc / sap_stg_hana today">
          <input className="input mono" value={v.defaultSchema} onChange={(e) => set({ defaultSchema: e.target.value.trim().toLowerCase() })} />
        </Field>
        <Field className="span-4" label="SSL mode">
          <select className="select" value={v.sslMode} onChange={(e) => set({ sslMode: e.target.value as PgSslMode })}>
            <option value="require">require</option><option value="verify-full">verify-full</option>
            <option value="prefer">prefer</option><option value="disable">disable (not recommended)</option>
          </select>
        </Field>
        <Field className="span-6" label="Username" required error={show("user")} hint="Needs CREATE, TRUNCATE, INSERT on the schema and EXECUTE on prc_load_*">
          <input className="input mono" value={v.user} autoComplete="off" onChange={(e) => set({ user: e.target.value.trim() })} />
        </Field>
        <Field className="span-6" label="Password" required={isNew} error={show("password")}
          hint={initial?.hasPassword ? "A password is stored on the server. It is never shown here." : undefined}>
          <PasswordInput value={v.password ?? ""} onChange={(pw) => set({ password: pw })} hasStored={initial?.hasPassword} />
        </Field>
      </div>
      {test && <TestResultAlert result={test} />}
      {err != null && <ErrorAlert error={err} />}
      <div className="row">
        <Button icon="plug" onClick={runTest} loading={testing}>Test connection{schemaToTest ? ` (schema ${schemaToTest})` : ""}</Button>
        <div className="grow" />
        {onCancel && <Button variant="ghost" onClick={onCancel}>Cancel</Button>}
        <Button variant="primary" icon="check" onClick={save} loading={saving}>{isNew ? "Save connection" : "Save changes"}</Button>
      </div>
    </div>
  );
}

export function testedLabel(t?: ConnectionTestResult) {
  if (!t) return <Badge>Not tested</Badge>;
  return t.ok ? <Badge kind="ok" dot>Test OK</Badge> : <Badge kind="err" dot title={t.message}>Test failed</Badge>;
}

export { errorText };
