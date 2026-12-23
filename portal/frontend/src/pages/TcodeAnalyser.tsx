/* SAP T-code Analyser: backtrack a (custom) t-code to its program, tables, function modules and ABAP source.
 * Step 1 of TCODE_BACKTRACKING_PLAYBOOK.md from the portal. Analyse starts a background job that runs
 * PICFARE/sap_tcode_analyser.py: it reads SAP repository tables over RFC (read only), saves the custom ABAP source
 * under Claude outputs\tcode_source\<SYSTEM>\<TCODE>\ and updates <schema>.sap_<x>_tcode_registry / _dependencies.
 * The list of analysed t-codes and their details are read back from that registry (no SAP call). */
import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api";
import { useAuth } from "../components/AuthContext";
import { Alert, Badge, Button, Card, Checkbox, CopyButton, EmptyState, ErrorAlert, Field, Loading, PageHeader, Spinner, Tabs } from "../components/ui";
import { useAsync, useInterval } from "../lib/hooks";
import { fmtDateTime, fmtRelative } from "../lib/format";
import type { TcodeAnalysis, TcodeDependency, TcodeJob, TcodeRegistryItem, TcodeSource } from "../types/domain";

const STORE_KEY = "portal.tcodeAnalyser.v1";
const QT_STORE_KEY = "portal.queryTool.v1";
type DetailTab = "tables" | "views" | "functions" | "program" | "joins" | "auth" | "source" | "warnings" | "next";

interface Saved { sapId: string; pgId: string; schemas: Record<string, string>; includeRoles: boolean }

function loadSaved(): Partial<Saved> {
  try {
    const own = JSON.parse(localStorage.getItem(STORE_KEY) || "{}") as Partial<Saved>;
    if (!own.schemas) {   // start from the staging schema chosen in the Query Tool, if any
      const qt = JSON.parse(localStorage.getItem(QT_STORE_KEY) || "{}");
      if (qt.schemas) own.schemas = qt.schemas;
      if (!own.sapId && qt.sapId) own.sapId = qt.sapId;
    }
    return own;
  } catch { return {}; }
}

const RUNNING = (j?: TcodeJob | null) => !!j && (j.status === "queued" || j.status === "running" || j.status === "cancelling");
const sysLabel = (s?: string) => (s === "HANA" ? "S/4HANA" : s ?? "");

export function TcodeAnalyserPage() {
  const api = useApi();
  const { can } = useAuth();
  const conns = useAsync(() => api.tcodeAnalyserConnections(), [api]);
  const saved = useMemo(loadSaved, []);
  const [sapId, setSapId] = useState(saved.sapId ?? "");
  const [pgId, setPgId] = useState(saved.pgId ?? "");
  const [schemas, setSchemas] = useState<Record<string, string>>(saved.schemas ?? {});
  const [includeRoles, setIncludeRoles] = useState(saved.includeRoles ?? true);
  const [tcode, setTcode] = useState("");
  const [includes, setIncludes] = useState("");
  const [showOptions, setShowOptions] = useState(false);
  const [job, setJob] = useState<TcodeJob | null>(null);
  const [startError, setStartError] = useState<unknown>(null);
  const [starting, setStarting] = useState(false);
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [analysis, setAnalysis] = useState<TcodeAnalysis | null>(null);
  const [detailError, setDetailError] = useState<unknown>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const sap = conns.data?.sap.find((c) => c.id === sapId);
  const defaultSchema = sap?.defaultSchema ?? (sap?.systemType === "ECC" ? "sap_stg_ecc" : "sap_stg_hana");
  const schema = (sapId && schemas[sapId]) || defaultSchema;
  const system = schema.replace(/^sap_stg_/, "").toUpperCase();
  const schemaChoices = useMemo(() => {
    const list = [...(conns.data?.stagingSchemas ?? [])];
    for (const s of [defaultSchema, schema]) if (s && !list.includes(s)) list.push(s);
    return list;
  }, [conns.data, defaultSchema, schema]);
  const pgChoices = useMemo(() => {
    const all = conns.data?.postgres ?? [];
    const mine = all.filter((c) => !sap || c.clientId === sap.clientId || !c.clientId);
    return mine.length ? mine : all;
  }, [conns.data, sap]);
  const params = { sapConnectionId: sapId, stagingSchema: schema, pgConnectionId: pgId || null };

  useEffect(() => {
    if (!conns.data) return;
    if (!conns.data.sap.some((c) => c.id === sapId)) setSapId(conns.data.sap[0]?.id ?? "");
  }, [conns.data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!pgChoices.some((c) => c.id === pgId)) setPgId(pgChoices[0]?.id ?? "");
  }, [pgChoices]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    try { localStorage.setItem(STORE_KEY, JSON.stringify({ sapId, pgId, schemas, includeRoles })); } catch { /* private mode */ }
  }, [sapId, pgId, schemas, includeRoles]);
  useEffect(() => { const t = window.setTimeout(() => setQ(search.trim()), 300); return () => window.clearTimeout(t); }, [search]);

  const registry = useAsync(() => sapId ? api.tcodeRegistry({ ...params, q }) : Promise.resolve(null),
    [api, sapId, schema, pgId, q]); // eslint-disable-line react-hooks/exhaustive-deps

  // a new connection / schema: forget the selection, and pick up an analysis still running there
  useEffect(() => {
    setSelected(null); setAnalysis(null); setDetailError(null);
    if (!sapId) return;
    let alive = true;
    api.listTcodeJobs(sapId).then((jobs) => {
      const live = jobs.find((j) => RUNNING(j));
      if (alive && live) api.getTcodeJob(live.id).then((j) => alive && setJob(j)).catch(() => undefined);
    }).catch(() => undefined);
    return () => { alive = false; };
  }, [api, sapId, schema]);

  async function openTcode(code: string) {
    setSelected(code);
    setDetailError(null);
    setDetailLoading(true);
    try { setAnalysis(await api.tcodeAnalysis(code, params)); }
    catch (e) { setAnalysis(null); setDetailError(e); }
    finally { setDetailLoading(false); }
  }

  async function analyse(code?: string) {
    const t = (code ?? tcode).trim().toUpperCase();
    if (!t || !sapId || starting || RUNNING(job)) return;
    setStarting(true);
    setStartError(null);
    try {
      const j = await api.startTcodeAnalysis({
        sapConnectionId: sapId, pgConnectionId: pgId || null, tcode: t, stagingSchema: schema, includeRoles,
        scanIncludes: includes.split(/[\s,;]+/).map((s) => s.trim().toUpperCase()).filter(Boolean),
      });
      setJob(j);
      setTcode(t);
    } catch (e) { setStartError(e); }
    finally { setStarting(false); }
  }

  // follow the running job; when it ends show its result and refresh the list
  useInterval(async () => {
    if (!job) return;
    try {
      const j = await api.getTcodeJob(job.id);
      setJob(j);
      if (!RUNNING(j)) {
        if (j.status === "succeeded" && j.report && j.stagingSchema === schema && j.sapConnectionId === sapId) {
          setSelected(j.tcode);
          setAnalysis(j.report);
          setDetailError(null);
        }
        registry.reload();
      }
    } catch { /* keep polling; the next tick may succeed */ }
  }, 1200, RUNNING(job));

  if (conns.loading) return <Loading />;
  if (conns.error) return <ErrorAlert error={conns.error} onRetry={conns.reload} />;
  const canRun = can("execute");
  const running = RUNNING(job);
  const items = registry.data?.items ?? [];

  return (
    <div className="col gap-16 tca">
      <PageHeader title="SAP T-code Analyser"
        description={<>Backtrack a custom t-code to its program, tables, function modules and ABAP source. This is step 1 of the
          t-code backtracking playbook. Results are kept in the t-code registry, so you can open them again without calling SAP.</>}
        actions={<Badge kind="warn" title="Analyse reads SAP repository tables over RFC (TSTC, D010TAB, DD02L, RPY_PROGRAM_READ …). It never writes to SAP.">Reads SAP repository (RFC, read only)</Badge>} />

      {!conns.data?.toolAvailable && (
        <Alert kind="err" title="The t-code analyser is not installed">
          Copy <span className="mono">sap_tcode_analyser.py</span> into the PICFARE folder (next to connections.py) and restart the API.
        </Alert>
      )}
      {conns.data?.toolAvailable && !conns.data.backtrackAvailable && (
        <Alert kind="err" title="The backtracking script is missing">
          The analyser uses <span className="mono">UPS\UPS_tcode_backtrack.py</span>. Put it back, or set PORTAL_TCODE_BACKTRACK to its path.
        </Alert>
      )}
      {!conns.data?.sap.length && <Alert kind="warn">Add an SAP connection under Connections first.</Alert>}

      <Card tight>
        <div className="card-body">
          <div className="form-grid">
            <Field label="SAP connection" className="span-4">
              <select className="select" value={sapId} onChange={(e) => setSapId(e.target.value)}>
                {conns.data?.sap.map((c) => <option key={c.id} value={c.id}>{c.name} · {sysLabel(c.systemType)}</option>)}
              </select>
            </Field>
            <Field label="Staging schema" hint={<>Registry <span className="mono">sap_{system.toLowerCase()}_tcode_*</span></>} className="span-3">
              <select className="select" value={schema} onChange={(e) => setSchemas((m) => ({ ...m, [sapId]: e.target.value }))}>
                {schemaChoices.map((s) => <option key={s} value={s}>{s}{s === defaultSchema ? " (default)" : ""}</option>)}
              </select>
            </Field>
            <Field label="PostgreSQL" hint="Where the registry is kept" className="span-2">
              <select className="select" value={pgId} onChange={(e) => setPgId(e.target.value)}>
                {pgChoices.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </Field>
            <Field label="T-code" hint="Exact name from TSTC, e.g. ZGR_DETAILS" className="span-3">
              <input className="input mono" value={tcode} placeholder="ZGR_DETAILS" maxLength={20} spellCheck={false}
                onChange={(e) => setTcode(e.target.value.toUpperCase())}
                onKeyDown={(e) => { if (e.key === "Enter" && canRun) analyse(); }} />
            </Field>
          </div>
          {showOptions && (
            <div className="form-grid mt-12">
              <Field label="Extra programs / includes to scan" hint="Comma separated, e.g. a user exit such as MV45AFZZ. Z/Y includes are scanned anyway." className="span-8">
                <input className="input mono" value={includes} placeholder="ZXM06U43, MV45AFZZ" spellCheck={false}
                  onChange={(e) => setIncludes(e.target.value.toUpperCase())} />
              </Field>
              <Field label="Roles" className="span-4">
                <Checkbox checked={includeRoles} onChange={setIncludeRoles} label="Look up the roles that contain the t-code (AGR_TCODES)" />
              </Field>
            </div>
          )}
        </div>
        <div className="card-foot row between">
          <span className="subtle small">
            The custom ABAP source is saved to <span className="mono">{conns.data?.sourceRoot}\{system}\&lt;TCODE&gt;</span>.
            {" "}<button type="button" className="link-btn" onClick={() => setShowOptions((v) => !v)}>{showOptions ? "Hide options" : "Options"}</button>
          </span>
          <Button variant="primary" icon="play" loading={starting} disabled={!tcode.trim() || !sapId || running || !canRun || !conns.data?.toolAvailable}
            title={canRun ? "Reads the SAP repository for this t-code (about a minute) and updates the t-code registry."
              : "You need the execute permission to read SAP."}
            onClick={() => analyse()}>Analyse</Button>
        </div>
      </Card>

      {startError != null && <ErrorAlert error={startError} />}
      {job && <JobCard job={job} onCancel={async () => { try { setJob(await api.cancelTcodeJob(job.id)); } catch (e) { setStartError(e); } }}
        canCancel={canRun} onClose={running ? undefined : () => setJob(null)} />}

      <div className="split tca-split">
        <Card tight title="Analysed t-codes" subtitle={registry.data ? <span className="mono small">{registry.data.registry}</span> : undefined}
          actions={<Button size="sm" variant="ghost" icon="refresh" onClick={registry.reload} aria-label="Refresh" />}>
          <div className="filters">
            <input className="input" placeholder="Search t-code or program" value={search} onChange={(e) => setSearch(e.target.value)} style={{ width: "100%" }} />
          </div>
          {registry.error ? <div style={{ padding: 12 }}><ErrorAlert error={registry.error} onRetry={registry.reload} /></div>
            : registry.loading && !registry.data ? <Loading label="Reading the t-code registry…" />
            : !items.length ? (
              <EmptyState icon="search" title={q ? "No t-codes match" : "Nothing analysed here yet"}>
                {q ? "Try another search." : <>Enter a t-code above and click Analyse.{registry.data?.exists === false ? " The registry tables are created on the first run." : ""}</>}
              </EmptyState>
            ) : (
              <ul className="tca-list" style={{ opacity: registry.loading ? 0.6 : 1 }}>
                {items.map((i) => <RegistryRow key={i.tcode} item={i} active={i.tcode === selected} onOpen={() => openTcode(i.tcode)} />)}
              </ul>
            )}
        </Card>

        <div className="col gap-16" style={{ minWidth: 0 }}>
          {detailLoading ? <Card><Loading label="Reading the analysis…" /></Card>
            : detailError != null ? <ErrorAlert error={detailError} />
            : analysis ? <AnalysisView a={analysis} sapId={sapId} pgId={pgId} canRun={canRun && !running} canSource={canRun}
                onReanalyse={() => analyse(analysis.tcode)} />
            : (
              <Card>
                <EmptyState icon="terminal" title="Pick a t-code">
                  Analyse a t-code above, or open one from the list. You will see the program behind it, every table and function
                  module it uses, which tables are still missing from the field registry, and its ABAP source.
                </EmptyState>
              </Card>
            )}
        </div>
      </div>
    </div>
  );
}

function RegistryRow({ item, active, onOpen }: { item: TcodeRegistryItem; active: boolean; onOpen: () => void }) {
  return (
    <li>
      <button type="button" className={`tca-item ${active ? "on" : ""}`} onClick={onOpen}>
        <span className="row between" style={{ gap: 8 }}>
          <b className="mono">{item.tcode}</b>
          {item.missingTables ? <Badge kind="warn" title="Tables not in the field registry yet">{item.missingTables} missing</Badge>
            : item.missingTables === 0 ? <Badge kind="ok">registry ok</Badge> : null}
        </span>
        <span className="small">{item.description || "—"}</span>
        <span className="subtle small">{item.program ?? "—"} · {item.tables ?? 0} tables · {fmtRelative(item.syncedAt)}</span>
      </button>
    </li>
  );
}

function JobCard({ job, onCancel, canCancel, onClose }: { job: TcodeJob; onCancel: () => void; canCancel: boolean; onClose?: () => void }) {
  const logRef = useRef<HTMLPreElement>(null);
  const running = RUNNING(job);
  useEffect(() => { const el = logRef.current; if (el) el.scrollTop = el.scrollHeight; }, [job.log?.length]);
  const kind = job.status === "succeeded" ? "ok" : job.status === "not_found" || job.status === "cancelled" ? "warn" : running ? "info" : "err";
  const label: Record<string, string> = { queued: "Queued", running: "Analysing", cancelling: "Stopping", succeeded: "Done",
    not_found: "T-code not found", failed: "Failed", cancelled: "Stopped" };
  return (
    <Card tight title={<span className="row" style={{ gap: 8 }}>{running && <Spinner />}<span className="mono">{job.tcode}</span>
      <Badge kind={kind}>{label[job.status] ?? job.status}</Badge>{job.simulated && <Badge kind="info">demo</Badge>}</span>}
      subtitle={<>{job.sapName} · <span className="mono">{job.stagingSchema}</span> · started by {job.startedBy} {fmtRelative(job.startedAt)}
        {job.seconds != null && <> · {job.seconds}s</>}</>}
      actions={<>
        {running && <Button size="sm" icon="stop" disabled={!canCancel || job.status === "cancelling"} onClick={onCancel}>Stop</Button>}
        {onClose && <Button size="sm" variant="ghost" icon="x" onClick={onClose} aria-label="Close" />}
      </>}>
      {job.error && !running && (
        <div style={{ padding: "12px 14px 0" }}>
          <Alert kind={job.status === "not_found" ? "warn" : "err"} title={job.error.message} copy>{job.error.hint}</Alert>
        </div>
      )}
      <pre ref={logRef} className="tca-log">{(job.log ?? []).join("\n") || "Starting…"}</pre>
    </Card>
  );
}

const DEP_GROUPS: Record<Exclude<DetailTab, "source" | "warnings" | "next" | "program">, string[]> = {
  tables: ["TABLE"], views: ["VIEW", "STRUCTURE"], functions: ["FUNCTION"], joins: ["RELATION"],
  auth: ["AUTH_OBJECT", "AUTH_START_CHECK", "ROLE"],
};
const PROGRAM_TYPES = ["PROGRAM", "INCLUDE", "CALLED_TCODE", "SUBMITTED_PROGRAM"];

function AnalysisView({ a, sapId, pgId, canRun, canSource, onReanalyse }: {
  a: TcodeAnalysis; sapId: string; pgId: string; canRun: boolean; canSource: boolean; onReanalyse: () => void;
}) {
  const h = a.header;
  const deps = a.dependencies ?? [];
  const missing = a.missingTables ?? [];
  const by = (types: string[]) => deps.filter((d) => types.includes(d.dep_type));
  const [tab, setTab] = useState<DetailTab>("tables");
  useEffect(() => { setTab("tables"); }, [a.tcode, a.stagingSchema]);
  const sfx = a.system.toLowerCase();
  const metadataScript = `${a.system}\\${a.system}_metadata_extraction.py`;
  const warnings = a.warnings ?? [];

  return (
    <>
      <Card title={<span className="row" style={{ gap: 8 }}><span className="mono">{a.tcode}</span>{h?.tcode_desc && <span>— {h.tcode_desc}</span>}</span>}
        subtitle={<>{a.system} · <span className="mono">{a.stagingSchema}</span>
          {h?.metadata_sync_ts && <> · analysed {fmtDateTime(h.metadata_sync_ts)}</>}
          {a.simulated && <> · <Badge kind="info">demo</Badge></>}</>}
        actions={<>
          <Link to="/query-tool" className="btn btn-sm" style={{ textDecoration: "none" }}>Open Query Tool</Link>
          <Button size="sm" icon="refresh" disabled={!canRun} onClick={onReanalyse}
            title="Read the SAP repository again for this t-code and update the registry">Analyse again</Button>
        </>}>
        <div className="tca-stats">
          <Stat n={h?.table_count} label="tables" /><Stat n={h?.view_count} label="views" /><Stat n={h?.function_count} label="function modules" />
          <Stat n={h?.include_count} label="includes" /><Stat n={a.sourceFiles?.length} label="source files" />
          <Stat n={missing.length} label="not in registry" warn={missing.length > 0} />
        </div>
        <dl className="kv mt-16">
          <dt>Program</dt><dd className="mono">{h?.effective_program || h?.program_name || "—"}{h?.program_type && <span className="subtle"> (type {h.program_type})</span>}
            {h?.screen_no && <span className="subtle"> · screen {h.screen_no}</span>}</dd>
          {h?.called_tcode && <><dt>Calls t-code</dt><dd className="mono">{h.called_tcode}</dd></>}
          {h?.function_group && <><dt>Function group</dt><dd className="mono">{h.function_group}</dd></>}
          <dt>Package</dt><dd><span className="mono">{h?.program_package || h?.tcode_package || "—"}</span>{h?.package_desc && <span className="subtle"> · {h.package_desc}</span>}</dd>
          <dt>Created</dt><dd>{h?.program_created_by ?? "—"}{h?.program_created_on && <span className="subtle"> · {h.program_created_on}</span>}</dd>
          <dt>Last changed</dt><dd>{h?.program_changed_by ?? "—"}{h?.program_changed_on && <span className="subtle"> · {h.program_changed_on}</span>}</dd>
          <dt>Registry</dt><dd className="mono small">{a.registry?.header} · {a.registry?.dependencies}</dd>
        </dl>
        {a.registrySaved === false && !a.fromRegistry && (
          <Alert kind="warn">The registry was not updated: no PostgreSQL connection was chosen. The result below is only in this page.</Alert>
        )}
      </Card>

      {missing.length > 0 && (
        <Alert kind="warn" title={`${missing.length} table${missing.length > 1 ? "s are" : " is"} not in ${a.registry?.metadata ?? `sap_${sfx}_metadata`} yet`}>
          <div className="mono small" style={{ margin: "4px 0 6px" }}>{missing.join(", ")}</div>
          Add {missing.length > 1 ? "them" : "it"} to <span className="mono">SAP_TABLES</span> in <span className="mono">{metadataScript}</span> and run it,
          so the Query Tool and the extraction can read {missing.length > 1 ? "these tables" : "this table"} (playbook step 3).{" "}
          <CopyButton label="Copy for SAP_TABLES" text={missing.map((t) => `"${t}",`).join("\n")} />
        </Alert>
      )}
      {a.metadataRegistryRead === false && (
        <Alert kind="info">The field registry <span className="mono">{a.registry?.metadata}</span> could not be read, so the tables are not checked against it.
          Run <span className="mono">{metadataScript}</span> once.</Alert>
      )}

      <Card tight>
        <div style={{ padding: "0 14px" }}>
          <Tabs<DetailTab> value={tab} onChange={setTab} tabs={[
            { value: "tables", label: <>Tables ({by(DEP_GROUPS.tables).length}){missing.length ? <> <Badge kind="warn">{missing.length}</Badge></> : null}</> },
            { value: "views", label: `Views (${by(DEP_GROUPS.views).length})` },
            { value: "functions", label: `Function modules (${by(DEP_GROUPS.functions).length})` },
            { value: "program", label: `Programs & includes (${by(PROGRAM_TYPES).length})` },
            { value: "joins", label: `Joins (${by(DEP_GROUPS.joins).length})` },
            { value: "auth", label: `Authorizations (${by(DEP_GROUPS.auth).length})` },
            { value: "source", label: `ABAP source (${a.sourceFiles?.length ?? 0})` },
            { value: "warnings", label: <>Warnings{warnings.length ? <> <Badge kind="warn">{warnings.length}</Badge></> : " (0)"}</> },
            { value: "next", label: "Next steps" },
          ]} />
        </div>
        {tab === "tables" && <TablesTab deps={by(DEP_GROUPS.tables)} />}
        {tab === "views" && <DepTable deps={by(DEP_GROUPS.views)} empty="No views." />}
        {tab === "functions" && <DepTable deps={by(DEP_GROUPS.functions)} empty="No function modules found."
          extra={(d) => <>{d.extra?.function_group ? <span className="mono">{String(d.extra.function_group)}</span> : null}
            {d.extra?.rfc_enabled ? <> <Badge kind="info">RFC</Badge></> : null}</>} extraLabel="Group" />}
        {tab === "program" && <DepTable deps={by(PROGRAM_TYPES)} empty="No program found." typeColumn />}
        {tab === "joins" && <DepTable deps={by(DEP_GROUPS.joins)} empty="No foreign-key joins between the tables found."
          extra={(d) => <span className="mono small">{((d.extra?.join_conditions as string[]) ?? []).join(" AND ") || "—"}
            {d.extra?.cardinality ? <span className="subtle"> ({String(d.extra.cardinality)})</span> : null}</span>} extraLabel="Join" />}
        {tab === "auth" && <DepTable deps={by(DEP_GROUPS.auth)} empty="No authorization objects or roles found." typeColumn
          extra={(d) => d.extra?.value ? <span className="mono">{String(d.extra.value)}</span> : null} extraLabel="Value" />}
        {tab === "source" && <SourceTab a={a} sapId={sapId} pgId={pgId} canSource={canSource} />}
        {tab === "warnings" && (warnings.length ? (
          <ul className="tca-warnings">{warnings.map((w, k) => <li key={k} className="small">{w}</li>)}</ul>
        ) : <EmptyState icon="ok" title="No warnings">Every step of the backtrack ran.</EmptyState>)}
        {tab === "next" && <NextSteps a={a} metadataScript={metadataScript} />}
      </Card>
    </>
  );
}

function Stat({ n, label, warn }: { n?: number | null; label: string; warn?: boolean }) {
  return <div className={`tca-stat ${warn ? "warn" : ""}`}><b>{n ?? "—"}</b><span>{label}</span></div>;
}

function TablesTab({ deps }: { deps: TcodeDependency[] }) {
  const [onlyMissing, setOnlyMissing] = useState(false);
  const [f, setF] = useState("");
  const rows = deps.filter((d) => (!onlyMissing || d.in_metadata_registry === false)
    && (!f || d.dep_name.includes(f.toUpperCase()) || (d.dep_desc ?? "").toUpperCase().includes(f.toUpperCase())));
  // custom tables first, then missing ones, then by name
  rows.sort((x, y) => Number(!/^[ZY]/.test(x.dep_name)) - Number(!/^[ZY]/.test(y.dep_name))
    || Number(x.in_metadata_registry !== false) - Number(y.in_metadata_registry !== false) || x.dep_name.localeCompare(y.dep_name));
  if (!deps.length) return <EmptyState icon="table" title="No tables found">The program reads no DDIC tables, or D010TAB / the source scan found none.</EmptyState>;
  return (
    <>
      <div className="filters">
        <input className="input" placeholder="Filter tables" value={f} onChange={(e) => setF(e.target.value)} />
        <Checkbox checked={onlyMissing} onChange={setOnlyMissing} label="Only tables missing from the field registry" />
        <div style={{ flex: 1 }} />
        <CopyButton label="Copy table names" text={rows.map((d) => d.dep_name).join(", ")} />
      </div>
      <div className="table-wrap">
        <table className="dt">
          <thead><tr><th>Table</th><th>Description</th><th>Class</th><th>Field registry</th><th>Access</th><th>Found in</th><th>Key fields</th></tr></thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.dep_name}>
                <td className="mono nowrap"><b>{d.dep_name}</b>{/^[ZY]/.test(d.dep_name) && <> <Badge kind="accent">custom</Badge></>}</td>
                <td className="small">{d.dep_desc ?? "—"}</td>
                <td className="mono small">{d.dep_class ?? "—"}</td>
                <td>{d.in_metadata_registry === true ? <Badge kind="ok">registered</Badge>
                  : d.in_metadata_registry === false ? <Badge kind="warn">missing</Badge> : <span className="subtle small">not checked</span>}</td>
                <td className="mono small">{d.extra?.access ? String(d.extra.access) : "—"}</td>
                <td className="mono small tca-src">{d.dep_source ?? "—"}</td>
                <td className="mono small">{((d.extra?.key_fields as string[]) ?? []).filter((k) => k !== "MANDT").join(", ") || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function DepTable({ deps, empty, typeColumn, extra, extraLabel }: {
  deps: TcodeDependency[]; empty: string; typeColumn?: boolean; extra?: (d: TcodeDependency) => ReactNode; extraLabel?: string;
}) {
  if (!deps.length) return <EmptyState icon="info" title={empty} />;
  return (
    <div className="table-wrap">
      <table className="dt">
        <thead><tr>{typeColumn && <th>Type</th>}<th>Name</th><th>Description</th><th>Class</th>{extra && <th>{extraLabel}</th>}<th>Found in</th></tr></thead>
        <tbody>
          {deps.map((d) => (
            <tr key={`${d.dep_type}:${d.dep_name}`}>
              {typeColumn && <td className="small nowrap">{d.dep_type.replace(/_/g, " ").toLowerCase()}</td>}
              <td className="mono nowrap"><b>{d.dep_name}</b></td>
              <td className="small">{d.dep_desc ?? "—"}</td>
              <td className="mono small">{d.dep_class ?? "—"}</td>
              {extra && <td className="small">{extra(d)}</td>}
              <td className="mono small tca-src">{d.dep_source ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* include order of the usual custom report layout: main program, *_TOP, *_SEL, *_FORM, then the rest */
function sourceOrder(name: string, prog?: string | null): number {
  if (prog && name === prog) return 0;
  if (/_TOP$/.test(name)) return 1;
  if (/_SEL$/.test(name)) return 2;
  if (/_FORM$|_F\d+$/.test(name)) return 3;
  return 4;
}

function SourceTab({ a, sapId, pgId, canSource }: { a: TcodeAnalysis; sapId: string; pgId: string; canSource: boolean }) {
  const api = useApi();
  const files = [...(a.sourceFiles ?? [])].sort((x, y) => sourceOrder(x.name, a.header?.effective_program) - sourceOrder(y.name, a.header?.effective_program)
    || x.name.localeCompare(y.name));
  const [name, setName] = useState<string | null>(files[0]?.name ?? null);
  const [src, setSrc] = useState<TcodeSource | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [find, setFind] = useState("");
  useEffect(() => { setName(files[0]?.name ?? null); }, [a.tcode, a.stagingSchema]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!name || !canSource) return;
    let alive = true;
    setSrc(null); setErr(null);
    api.tcodeSource(a.tcode, name, { sapConnectionId: sapId, stagingSchema: a.stagingSchema, pgConnectionId: pgId || null })
      .then((s) => alive && setSrc(s)).catch((e) => alive && setErr(e));
    return () => { alive = false; };
  }, [api, name, a.tcode, a.stagingSchema, sapId, pgId, canSource]);

  if (!canSource) return <EmptyState icon="key" title="You need the execute permission to read the ABAP source">It is the customer's code; ask an administrator.</EmptyState>;
  if (!files.length) return (
    <EmptyState icon="info" title="No source was saved">
      Only custom (Z/Y) programs and includes are read, and only when the RFC user may read source (S_DEVELOP display, RPY_PROGRAM_READ).
      Without it, use the tables list and SE16N on D010TAB / D010INC (playbook section 4).
    </EmptyState>
  );
  const needle = find.trim().toLowerCase();
  const lines = src ? src.source.split("\n") : [];
  const hits = needle ? lines.reduce((n, l) => n + (l.toLowerCase().includes(needle) ? 1 : 0), 0) : 0;
  return (
    <div className="tca-source">
      <ul className="tca-files">
        {files.map((f) => (
          <li key={f.name}><button type="button" className={f.name === name ? "on" : ""} onClick={() => setName(f.name)}>
            <span className="mono">{f.name}</span><span className="subtle small">{f.lines} lines</span></button></li>
        ))}
        {a.sourceDir && <li className="subtle small tca-dir" title={a.sourceDir}>{a.sourceDir}</li>}
      </ul>
      <div className="tca-code-wrap">
        <div className="filters">
          <input className="input mono" placeholder="Find in this file (e.g. SELECT, xblnr, gs_final)" value={find} onChange={(e) => setFind(e.target.value)} />
          {needle && <span className="subtle small">{hits} line{hits === 1 ? "" : "s"}</span>}
          <div style={{ flex: 1 }} />
          {src && <CopyButton label="Copy source" text={src.source} />}
        </div>
        {err != null ? <div style={{ padding: 12 }}><ErrorAlert error={err} /></div>
          : !src ? <Loading label="Reading the source…" />
          : (
            <pre className="tca-code">{lines.map((l, k) => (
              <div key={k} className={needle && l.toLowerCase().includes(needle) ? "hit" : undefined}>
                <span className="ln">{k + 1}</span>{l || " "}
              </div>
            ))}</pre>
          )}
      </div>
    </div>
  );
}

function NextSteps({ a, metadataScript }: { a: TcodeAnalysis; metadataScript: string }) {
  const sx = a.system.toLowerCase();
  const tc = a.tcode.toLowerCase();
  const prefix = `stg_${sx}_${tc.replace(/[^a-z0-9]+/g, "_")}_`;
  return (
    <ol className="tca-steps">
      <li><b>Read the ABAP</b> (ABAP source tab). The main program lists the includes; <span className="mono">*_TOP</span> holds the output
        structure and field catalogue (Excel column → field), <span className="mono">*_SEL</span> the selection screen (the extraction filters),
        and <span className="mono">*_FORM</span> the SELECTs and the rule behind every column. Build one row per Excel column:
        column, internal field, source table.field, rule, status.</li>
      <li><b>Register the missing tables.</b> {a.missingTables?.length
        ? <>Add <span className="mono">{a.missingTables.join(", ")}</span> to <span className="mono">SAP_TABLES</span> in <span className="mono">{metadataScript}</span> and run it.</>
        : <>All tables found are already in <span className="mono">{a.registry?.metadata}</span>.</>} Add any Z table you spot in the ABAP too.</li>
      <li><b>Write the extraction script</b> from the ZGR_DETAILS template: staging tables <span className="mono">{a.stagingSchema}.{prefix}*</span>, all TEXT
        plus load_ts and extraction_id, truncate and reload. Read only the fields the ABAP uses, including <span className="mono">ZZ*</span> customer fields.</li>
      <li><b>Write the PostgreSQL query</b>: one CTE per lookup, the ABAP rule commented above each derived column, <span className="mono">DISTINCT ON … ORDER BY</span> wherever the ABAP takes the first match.</li>
      <li><b>Validate in the <Link to="/query-tool">Query Tool</Link></b> with staging schema <span className="mono">{a.stagingSchema}</span>, column by column against the SAP export, and record matches / total.</li>
      <li><b>Chase every mismatch</b>: a hard-coded NULL, an ABAP rule not applied yet, a customer field on a standard table, a Z table, or a report bug
        (a buffer not cleared in a LOOP). Document report bugs; do not reproduce them.</li>
      <li><b>Wrap up</b>: save the script and SQL, update the docstring and project notes.</li>
    </ol>
  );
}
