/* SAP Query Tool: test a transformation query on a small live SAP sample, without running a pipeline.
 * The backend runs PICFARE/sap_sql_query_preview.py: Check = query checks + read plan (no SAP data);
 * Run preview = reads a capped sample (joined tables only for their parent's keys), loads it into temporary tables
 * in PostgreSQL, runs the query there and rolls back. Nothing is written to staging. */
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api";
import { useAuth } from "../components/AuthContext";
import { Alert, Badge, Button, Card, Checkbox, ErrorAlert, Field, Loading, Modal, PageHeader, Segmented, Spinner, Tabs, useToast } from "../components/ui";
import { SqlEditor } from "../components/transforms/SqlEditor";
import { ResultGrid } from "../components/transforms/ResultGrid";
import { useAsync } from "../lib/hooks";
import { FUNCTIONAL_MODULES } from "../types/domain";
import type { QueryToolReport, QueryToolTable, SapSystemType, SqlTemplate } from "../types/domain";

const SAMPLE_OPTIONS = [20, 100, 500, 1000];
const ROW_OPTIONS = [10, 50, 100];
const STORE_KEY = "portal.queryTool.v1";
type ResultTab = "data" | "tables" | "checks";

interface Saved {
  sql: string; sapId: string; pgId: string; sample: number; rows: number;
  /** staging schema chosen per SAP connection (its registry sap_<x>_metadata is read for the field lists) */
  schemas: Record<string, string>;
}

function loadSaved(): Partial<Saved> {
  try { return JSON.parse(localStorage.getItem(STORE_KEY) || "{}"); } catch { return {}; }
}

/** lower-case {{param}} placeholders, in first-use order */
function paramNames(sql: string): string[] {
  const out: string[] = [];
  for (const m of sql.replace(/--[^\n]*/g, "").matchAll(/\{\{\s*([a-z][a-z0-9_]*)\s*\}\}/g)) if (!out.includes(m[1])) out.push(m[1]);
  return out;
}

export function QueryToolPage() {
  const api = useApi();
  const { can } = useAuth();
  const conns = useAsync(() => api.queryToolConnections(), [api]);
  const saved = useMemo(loadSaved, []);
  const [sql, setSql] = useState(saved.sql ?? "");
  const [sapId, setSapId] = useState(saved.sapId ?? "");
  const [pgId, setPgId] = useState(saved.pgId ?? "");
  const [sample, setSample] = useState(saved.sample ?? 100);
  const [rows, setRows] = useState(saved.rows ?? 10);
  const [schemas, setSchemas] = useState<Record<string, string>>(saved.schemas ?? {});
  const [params, setParams] = useState<Record<string, string>>({});
  const [paramDefaults, setParamDefaults] = useState<Record<string, string>>({ language: "E" });
  const [busy, setBusy] = useState<"check" | "preview" | null>(null);
  const [report, setReport] = useState<QueryToolReport | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState<ResultTab>("data");
  /** the result panel that opens over the page (like the transformation preview) */
  const [showResult, setShowResult] = useState(false);
  const [lastMode, setLastMode] = useState<"check" | "preview">("preview");
  const fileRef = useRef<HTMLInputElement>(null);
  /** the template the query was loaded from (a saved copy keeps this link; your own custom one can be updated) */
  const [baseTpl, setBaseTpl] = useState<SqlTemplate | null>(null);
  /** SQL the last report belongs to, so Save as template can reuse its converted SQL */
  const [reportSql, setReportSql] = useState("");
  const [saveOpen, setSaveOpen] = useState(false);
  const toast = useToast();

  const sap = conns.data?.sap.find((c) => c.id === sapId);
  const system = sap?.systemType;
  const defaultSchema = sap?.defaultSchema ?? (system === "ECC" ? "sap_stg_ecc" : "sap_stg_hana");
  const schema = (sapId && schemas[sapId]) || defaultSchema;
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
  const templates = useAsync(() => api.listTemplates(), [api]);
  const tplChoices = (templates.data ?? []).filter((t) => !system || t.systems.includes(system))
    .sort((a, b) => a.name.localeCompare(b.name));
  const pnames = paramNames(sql);

  // defaults for the selects once the connections are known
  useEffect(() => {
    if (!conns.data) return;
    if (!conns.data.sap.some((c) => c.id === sapId)) setSapId(conns.data.sap[0]?.id ?? "");
  }, [conns.data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!pgChoices.some((c) => c.id === pgId)) setPgId(pgChoices[0]?.id ?? "");
  }, [pgChoices]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    try { localStorage.setItem(STORE_KEY, JSON.stringify({ sql, sapId, pgId, sample, rows, schemas })); } catch { /* private mode */ }
  }, [sql, sapId, pgId, sample, rows, schemas]);

  async function loadTemplate(id: string) {
    if (!id) return;
    try {
      const t: SqlTemplate = await api.getTemplate(id);
      setSql(t.sql.trim() + "\n");
      setBaseTpl(t);
      const d: Record<string, string> = { language: "E" };
      for (const p of t.params ?? []) if (p.default != null) d[p.name] = String(p.default);
      setParamDefaults(d);
      setReport(null);
      setError(null);
    } catch (e) { setError(e); }
  }

  function openFile(f: File | undefined) {
    if (!f) return;
    if (f.size > 200_000) { setError(new Error(`${f.name} is larger than 200 KB.`)); return; }
    const r = new FileReader();
    r.onload = () => { setSql(String(r.result ?? "")); setReport(null); setError(null); setBaseTpl(null); };
    r.readAsText(f);
  }

  async function run(mode: "check" | "preview", rowsOverride?: number) {
    if (!sapId || !sql.trim() || busy) return;
    setBusy(mode);
    setLastMode(mode);
    setError(null);
    setReport(null);
    setShowResult(true);
    setTab(mode === "check" ? "tables" : "data");
    try {
      const values: Record<string, string> = {};
      for (const n of pnames) { const v = (params[n] ?? paramDefaults[n] ?? "").trim(); if (v) values[n] = v; }
      const r = await api.runQueryTool({
        sapConnectionId: sapId, pgConnectionId: pgId || null, sql, mode, rows: rowsOverride ?? rows, sampleRows: sample,
        stagingSchema: schema || null,
        companyCodes: [], plants: [], params: values,   // generic tool: the query itself decides the rows
      });
      setReport(r);
      setReportSql(sql);
      if (r.error) setTab("checks");
      else if (mode === "preview" && !r.result) setTab("tables");
    } catch (e) {
      setError(e);
      setReport(null);
    } finally {
      setBusy(null);
    }
  }

  if (conns.loading) return <Loading />;
  if (conns.error) return <ErrorAlert error={conns.error} onRetry={conns.reload} />;
  const canPreview = can("execute");
  const canCheck = can("create", "alter", "execute");
  const issues = report?.checks ?? [];
  const warnCount = issues.filter((c) => c.level !== "info").length;

  return (
    <div className="col gap-16 query-tool">
      <PageHeader title="SAP Query Tool"
        description="Test a query on a small live SAP sample before you build or run a pipeline. Nothing is loaded into staging."
        actions={<Badge kind="warn" title="Run preview reads live SAP data (capped sample)">Reads live SAP</Badge>} />

      {!conns.data?.toolAvailable && (
        <Alert kind="err" title="The query tool is not installed">
          Copy <span className="mono">sap_sql_query_preview.py</span> into the PICFARE folder (next to connections.py) and restart the API.
        </Alert>
      )}
      {!conns.data?.sap.length && <Alert kind="warn">Add an SAP connection under Connections first.</Alert>}

      <Card tight>
        <div className="card-body">
          <div className="form-grid">
            <Field label="SAP connection" className="span-6">
              <select className="select" value={sapId} onChange={(e) => { setSapId(e.target.value); setReport(null); }}>
                {conns.data?.sap.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.systemType === "HANA" ? "S/4HANA" : "ECC"}</option>)}
              </select>
            </Field>
            <Field label="SAP rows per table" hint="Read from each starting table" className="span-3">
              <select className="select" value={sample} onChange={(e) => setSample(Number(e.target.value))}>
                {SAMPLE_OPTIONS.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </Field>
            <Field label="Show rows" hint="Result rows in the preview" className="span-3">
              <select className="select" value={rows} onChange={(e) => setRows(Number(e.target.value))}>
                {ROW_OPTIONS.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </Field>
          </div>
        </div>

        <div className="qt-toolbar">
          <span className="subtle">Load</span>
          <select className="select qt-tpl" value="" aria-label="Load a SQL template" onChange={(e) => loadTemplate(e.target.value)}>
            <option value="">{templates.loading ? "Templates…" : `Template${system ? ` (${system === "HANA" ? "S/4HANA" : "ECC"})` : ""}…`}</option>
            {tplChoices.map((t) => <option key={t.id} value={t.id}>{t.name}{t.kind === "custom" ? " (custom)" : ""}</option>)}
          </select>
          <Button size="sm" icon="upload" onClick={() => fileRef.current?.click()}>Open .sql</Button>
          <input ref={fileRef} type="file" accept=".sql,.txt" hidden onChange={(e) => { openFile(e.target.files?.[0]); e.target.value = ""; }} />
          {sql && <Button size="sm" variant="ghost" icon="x" onClick={() => { setSql(""); setReport(null); setError(null); setBaseTpl(null); }}>Clear</Button>}
          {baseTpl && <span className="small subtle">from template <b>{baseTpl.name}</b>{baseTpl.kind === "custom" ? " (custom)" : ""}</span>}
          <div style={{ flex: 1 }} />
          <span className="subtle small">Runs on PostgreSQL</span>
          <select className="select qt-pg" value={pgId} aria-label="PostgreSQL connection" onChange={(e) => setPgId(e.target.value)}>
            {pgChoices.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
          <span className="subtle small">Staging schema</span>
          <select className="select qt-pg" value={schema} aria-label="Staging schema"
            title={`Unqualified staging tables and the field lists (registry ${schema}.sap_${schema.replace(/^sap_stg_/, "")}_metadata) come from this schema`}
            onChange={(e) => setSchemas((m) => ({ ...m, [sapId]: e.target.value }))}>
            {schemaChoices.map((s) => <option key={s} value={s}>{s}{s === defaultSchema ? " (default)" : ""}</option>)}
          </select>
        </div>
        <div className="qt-editor">
          <SqlEditor value={sql} onChange={setSql} onRun={() => canPreview && run("preview")} fill
            label="Query to test" />
        </div>
        {pnames.length > 0 && (
          <div className="qt-params">
            <span className="subtle small">Parameters</span>
            {pnames.map((n) => (
              <label key={n} className="row small" style={{ gap: 6 }}>
                <span className="mono">{`{{${n}}}`}</span>
                <input className="input mono" style={{ width: 110 }} value={params[n] ?? ""} placeholder={paramDefaults[n] ?? "value"}
                  onChange={(e) => setParams((p) => ({ ...p, [n]: e.target.value }))} />
              </label>
            ))}
          </div>
        )}
        <div className="card-foot row between">
          {report || error != null ? (
            <span className="row small" style={{ gap: 8 }}>
              <StatusLine busy={null} report={report} />
              {error != null && !report && <b style={{ color: "var(--err)" }}>Failed</b>}
              <Button size="sm" variant="ghost" icon="table" onClick={() => setShowResult(true)}>Show last result</Button>
            </span>
          ) : (
            <span className="subtle small">
              {sql.trim() ? "Ctrl+Enter runs the preview. SAP tables as {{T001}} or staging names (sap_stg_hana.stg_sap_…_t001)."
                : "Write a query, load a template or open a .sql file."}
            </span>
          )}
          <div className="row">
            <Button icon="layers" disabled={!sql.trim() || !sapId || !!busy || !can("create")}
              title={can("create") ? "Save this query as a custom SQL template, to use it in a pipeline later." : "You need the create permission to save templates."}
              onClick={() => setSaveOpen(true)}>Save as template</Button>
            <Button icon="listCheck" loading={busy === "check"} disabled={!sql.trim() || !sapId || !!busy || !canCheck}
              title={canCheck ? "Checks the query and shows what would be read. Reads no SAP data." : "You need the create, alter or execute permission."}
              onClick={() => run("check")}>Check query</Button>
            <Button variant="primary" icon="play" loading={busy === "preview"} disabled={!sql.trim() || !sapId || !!busy || !canPreview}
              title={canPreview ? `Reads at most ${sample} rows per starting table from SAP and runs the query on them.` : "You need the execute permission to read SAP data."}
              onClick={() => run("preview")}>Run preview</Button>
          </div>
        </div>
      </Card>

      {saveOpen && system && (
        <SaveTemplateDialog sql={sql} sapId={sapId} pgId={pgId} stagingSchema={schema} system={system} base={baseTpl}
          known={report && reportSql === sql && report.templateSql ? report : null}
          paramValues={Object.fromEntries(pnames.map((n) => [n, (params[n] ?? paramDefaults[n] ?? "").trim()]))}
          onClose={() => setSaveOpen(false)}
          onSaved={(t, updated) => {
            setSaveOpen(false);
            setBaseTpl(t);
            toast(`${updated ? "Updated" : "Saved"} custom template “${t.name}” (version ${t.version}). Pick it under SQL Templates or when you build a pipeline.`);
          }} />
      )}
      {showResult && (
        <ResultOverlay busy={busy} mode={lastMode} report={report} error={error} tab={tab} onTab={setTab} rows={rows}
          onRows={(n) => {
            setRows(n);
            // fewer rows, or all rows already here: show them from the last result; read SAP again only for more rows
            const res = report?.result;
            if (lastMode === "preview" && (!res || res.rows.length < Math.min(n, res.rowCount))) run("preview", n);
          }}
          onRerun={() => run(lastMode)} canRerun={lastMode === "preview" ? canPreview : canCheck}
          onSave={can("create") && report?.status === "ok" && !report.error ? () => { setShowResult(false); setSaveOpen(true); } : undefined}
          onClose={() => setShowResult(false)} warnCount={warnCount} />
      )}
    </div>
  );
}

function ResultOverlay({ busy, mode, report, error, tab, onTab, rows, onRows, onRerun, canRerun, onClose, warnCount, onSave }: {
  busy: "check" | "preview" | null;
  mode: "check" | "preview";
  report: QueryToolReport | null;
  error: unknown;
  tab: ResultTab;
  onTab: (t: ResultTab) => void;
  rows: number;
  onRows: (n: number) => void;
  onRerun: () => void;
  canRerun: boolean;
  onClose: () => void;
  warnCount: number;
  onSave?: () => void;
}) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopImmediatePropagation(); onClose(); } };
    window.addEventListener("keydown", h, true);
    return () => window.removeEventListener("keydown", h, true);
  }, [onClose]);
  return (
    <div className="overlay-back top" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="overlay preview" role="dialog" aria-modal="true" aria-label="Query result">
        <div className="overlay-head">
          <h2>{mode === "check" ? "Query check" : "Data preview"} · SAP Query Tool</h2>
          {report?.simulated && <Badge kind="info">demo</Badge>}
          <div style={{ flex: 1 }} />
          {mode === "preview" && <>
            <span className="subtle small">Rows</span>
            <Segmented<string> value={String(rows)} onChange={(v) => onRows(Number(v))}
              options={ROW_OPTIONS.map((n) => ({ value: String(n), label: String(n) }))} />
          </>}
          <Button size="sm" icon="refresh" loading={!!busy} disabled={!canRerun || !!busy} onClick={onRerun}>
            {mode === "check" ? "Check again" : "Refresh"}</Button>
          <Button size="sm" variant="ghost" className="icon-btn" icon="x" onClick={onClose} aria-label="Close" title="Close (Esc)" />
        </div>
        <div style={{ padding: "0 16px" }}>
          <Tabs<ResultTab> value={tab} onChange={onTab} tabs={[
            { value: "data", label: `Data${report?.result ? ` (${report.result.rowCount}${report.result.rowCountCapped ? "+" : ""})` : ""}` },
            { value: "tables", label: `SAP tables${report?.tables ? ` (${report.tables.length})` : ""}` },
            { value: "checks", label: <>Checks{report?.error ? <> <Badge kind="err">1</Badge></> : warnCount ? <> <Badge kind="warn">{warnCount}</Badge></> : ""}</> },
          ]} />
        </div>
        <div className="overlay-body">
          {busy ? <div className="row small subtle" style={{ padding: 16 }}><Spinner /> {busy === "preview" ? "Reading the SAP sample and running the query…" : "Checking the query…"}</div>
            : error != null ? <div style={{ padding: 16 }}><ErrorAlert error={error} /></div>
            : report ? <ReportView report={report} tab={tab} rows={rows} />
            : null}
        </div>
        <div className="overlay-foot">
          <span className="subtle small">
            {mode === "preview" ? "Live SAP sample, loaded into temporary tables and rolled back; nothing goes to staging."
              : "Check reads no SAP data."} Esc or click outside to close.
          </span>
          <div style={{ flex: 1 }} />
          {onSave && !busy && <Button icon="layers" onClick={onSave}>Save as template</Button>}
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </div>
  );
}

function StatusLine({ busy, report }: { busy: "check" | "preview" | null; report: QueryToolReport | null }) {
  if (busy) return <span className="row small" style={{ gap: 6 }}><Spinner /> {busy === "preview" ? "Running preview…" : "Checking…"}</span>;
  if (!report) return null;
  const t = report.tables ?? [];
  const read = report.mode === "preview" && t.length
    ? t.map((x) => `${x.sapTable} ${x.rowsRead} row${x.rowsRead === 1 ? "" : "s"}`).join(" · ") : "";
  return (
    <span className="small subtle">
      {report.simulated && <Badge kind="info">demo</Badge>}{" "}
      {report.error ? <b style={{ color: "var(--err)" }}>Failed</b>
        : report.status === "planned" ? <b style={{ color: "var(--ok)" }}>✓ Checked · no SAP data read</b>
        : <b style={{ color: "var(--ok)" }}>✓ Preview ran</b>}
      {read && <> · {read}</>}
      {report.rfcCalls != null && <> · {report.rfcCalls} SAP call{report.rfcCalls === 1 ? "" : "s"}</>}
      {" "}· {report.seconds.toFixed(1)} s
      {report.connection?.pgName && report.mode === "preview" && <> · {report.connection.pgName}</>}
      {report.stagingSchema && <> · <span className="mono" title={report.registry ? `field lists from ${report.registry}` : undefined}>{report.stagingSchema}</span></>}
    </span>
  );
}

function ReportView({ report, tab, rows: limit }: { report: QueryToolReport; tab: ResultTab; rows: number }) {
  const err = report.error;
  const errAlert = err && (
    <Alert kind="err" title={<>{err.message}{err.line ? <span className="subtle"> (line {err.line})</span> : null}</>}>
      {err.hint}{" "}<span className="subtle">({err.code}{err.table ? ` · ${err.table}` : ""})</span>
    </Alert>
  );
  if (tab === "data") {
    if (err) return <div style={{ padding: 16 }}>{errAlert}</div>;
    if (!report.result) {
      return <div className="subtle small" style={{ padding: 16 }}>
        {report.status === "planned" ? "Check reads no SAP data. Press Run preview to see rows." : "The query was not run (no PostgreSQL target). See SAP tables for the sample."}
      </div>;
    }
    const full = report.result;
    const r = { ...full, rows: full.rows.slice(0, limit) };
    return (
      <>
        <ResultGrid preview={{ columns: r.columns.map((name) => ({ name, type: "" })), rows: r.rows, rowCount: r.rows.length,
          truncated: r.rowCount > r.rows.length, elapsedMs: Math.round((r.seconds ?? 0) * 1000),
          duplicateColumns: r.columns.filter((c, i) => r.columns.indexOf(c) !== i), sql: "" }} />
        {r.rowCount > r.rows.length && <div className="subtle small" style={{ padding: "8px 14px" }}>
          Showing {r.rows.length} of {r.rowCount}{r.rowCountCapped ? "+" : ""} rows the query returned on the sample.</div>}
      </>
    );
  }
  if (tab === "tables") {
    if (!report.tables?.length) return <div style={{ padding: 16 }}>{errAlert ?? <span className="subtle small">No tables.</span>}</div>;
    return <div className="col gap-12" style={{ padding: 16 }}>{report.tables.map((t) => <TableCard key={t.sapTable} t={t} mode={report.mode} />)}</div>;
  }
  return (
    <div className="col gap-12" style={{ padding: 16 }}>
      {errAlert}
      {report.checks.filter((c) => c.level !== "info").map((c, i) => (
        <Alert key={i} kind={c.level === "error" ? "err" : "warn"} copy={false}>{c.message}</Alert>
      ))}
      {report.checks.filter((c) => c.level === "info").map((c, i) => <Alert key={`i${i}`} kind="info">{c.message}</Alert>)}
      {!err && !report.checks.length && <Alert kind="ok">No problems found.</Alert>}
    </div>
  );
}

function TableCard({ t, mode }: { t: QueryToolTable; mode: "check" | "preview" }) {
  const [open, setOpen] = useState(false);
  const how = t.role === "joined"
    ? t.chains.map((c) => `read for the ${c.parentTable}.${c.parentField} values → ${c.childField}${c.source === "shared key" ? " (shared key)" : ""}`).join("; ")
    : t.role === "start" ? "starting table" : "own sample (not linked to the other tables)";
  return (
    <div className="qt-table">
      <div className="row between">
        <div className="row" style={{ gap: 8 }}>
          <b className="mono">{t.sapTable}</b>
          {t.aliases.length > 0 && <span className="subtle small">alias {t.aliases.join(", ")}</span>}
          <Badge kind={t.role === "separate" ? "warn" : t.role === "start" ? "accent" : "outline"}>{t.role === "start" ? "start" : t.role}</Badge>
        </div>
        {mode === "preview" && <span className="small">
          <b>{t.rowsRead}</b> row{t.rowsRead === 1 ? "" : "s"}{t.capped && <Badge kind="warn">capped</Badge>}
          <span className="subtle"> · {t.rfcCalls} call{t.rfcCalls === 1 ? "" : "s"} · {t.seconds.toFixed(1)} s</span>
        </span>}
      </div>
      <div className="small mt-4">{how}</div>
      {t.filters.length > 0 && <div className="small mt-4">Filters: {t.filters.map((f, i) => <span key={i} className="mono qt-cond" title={`from ${f.source}`}>{f.condition}</span>)}</div>}
      <div className="subtle small mt-4">Fields: <span className="mono">{t.columns.join(", ")}</span></div>
      {t.sample && t.sample.rows.length > 0 && (
        <div className="mt-8">
          <Button size="sm" variant="ghost" icon={open ? "up" : "down"} onClick={() => setOpen(!open)}>{open ? "Hide" : "Show"} rows read</Button>
          {open && <div className="result-grid mt-8"><table className="dt">
            <thead><tr>{t.sample.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
            <tbody>{t.sample.rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} className="mono-sm">{v}</td>)}</tr>)}</tbody>
          </table></div>}
        </div>
      )}
    </div>
  );
}

/* ---------------- Save as template ---------------- */
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60);

function SaveTemplateDialog({ sql, sapId, pgId, stagingSchema, system, base, known, paramValues, onClose, onSaved }: {
  sql: string; sapId: string; pgId: string; stagingSchema?: string; system: SapSystemType; base: SqlTemplate | null;
  known: QueryToolReport | null; paramValues: Record<string, string>;
  onClose: () => void; onSaved: (t: SqlTemplate, updated: boolean) => void;
}) {
  const api = useApi();
  const canUpdate = !!base && base.kind === "custom" && !!base.canEdit;
  const [update, setUpdate] = useState(canUpdate);
  const [name, setName] = useState(canUpdate ? base!.name : base ? `${base.name} (my version)` : "");
  const [module, setModule] = useState<string>(base?.module ?? "Masters");
  const [systems, setSystems] = useState<SapSystemType[]>(base?.systems?.length ? base.systems : [system]);
  const [tcode, setTcode] = useState(base?.tcode ?? "");
  const [description, setDescription] = useState(base?.description ?? "");
  const [outTable, setOutTable] = useState(canUpdate ? base!.outputTable : "");
  const [conv, setConv] = useState<QueryToolReport | null>(known);
  const [convErr, setConvErr] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const [saveErr, setSaveErr] = useState<unknown>(null);
  const [showSql, setShowSql] = useState(false);

  // the template needs SAP tables as {{TABLE}}: take the converted SQL from the last run, or check the query now
  useEffect(() => {
    if (known) return;
    let alive = true;
    api.runQueryTool({ sapConnectionId: sapId, pgConnectionId: pgId || null, sql, mode: "check", rows: 1, sampleRows: 1,
      stagingSchema: stagingSchema || null, companyCodes: [], plants: [], params: paramValues })
      .then((r) => { if (alive) { if (r.error) setConvErr(new Error(`${r.error.message}${r.error.line ? ` (line ${r.error.line})` : ""}`)); else setConv(r); } })
      .catch((e) => { if (alive) setConvErr(e); });
    return () => { alive = false; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const tsql = conv?.templateSql ?? "";
  const tables = conv?.templateTables ?? [];
  const converted = !!tsql && tsql.trim() !== sql.trim();
  const clientFilter = /\bmandt\s*(=|in\b)\s*\(?\s*'/i.test(tsql.replace(/--[^\n]*/g, ""));
  const pnames = paramNames(tsql);

  async function save() {
    if (!name.trim() || !tsql) return;
    setSaving(true); setSaveErr(null);
    try {
      const body = {
        name: name.trim(), module, systems, tcode: tcode.trim() || null, description: description.trim(), grain: "",
        sql: tsql, outputTable: outTable.trim() || slug(name),
        params: pnames.map((n) => ({ name: n, label: n.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()), default: paramValues[n] ?? "" })),
      };
      const t = update && base
        ? await api.updateTemplate(base.id, body)
        : await api.createTemplate({ ...body, baseTemplateId: base?.id ?? null });
      onSaved(t, update);
    } catch (e) { setSaveErr(e); } finally { setSaving(false); }
  }

  return (
    <Modal title="Save as template" onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" icon="check" loading={saving} disabled={!name.trim() || !tsql || !systems.length || saving || (!!outTable.trim() && !/^[a-z_][a-z0-9_]{0,62}$/.test(outTable.trim()))} onClick={save}>
        {update ? "Save new version" : "Save template"}</Button>
    </>}>
      <div className="col gap-12">
        <p className="small subtle" style={{ margin: 0 }}>
          Saves the query as a <b>custom SQL template</b>. You can then pick it under SQL Templates, or in step 1 of the pipeline
          wizard, to build a pipeline that loads exactly the tables and columns it needs. Only you and administrators see it
          until an administrator shares it.
        </p>
        {canUpdate && (
          <Segmented<string> value={update ? "update" : "new"} onChange={(v) => {
            const u = v === "update"; setUpdate(u);
            if (u) { setName(base!.name); setOutTable(base!.outputTable); } else { setName(`${base!.name} (copy)`); setOutTable(""); }
          }} options={[{ value: "update", label: `Update “${base!.name}”` }, { value: "new", label: "Save as a new template" }]} />
        )}
        <div className="form-grid">
          <Field label="Template name" className="span-6">
            <input className="input" value={name} autoFocus placeholder="Plant master with company and address" onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Module" className="span-3">
            <select className="select" value={module} onChange={(e) => setModule(e.target.value)}>
              {[...FUNCTIONAL_MODULES, "Other"].map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
          </Field>
          <Field label="T-code (optional)" className="span-3">
            <input className="input mono" value={tcode} placeholder="OX10" onChange={(e) => setTcode(e.target.value.toUpperCase())} />
          </Field>
          <Field label="Description" className="span-8">
            <input className="input" value={description} placeholder="What the report shows and its grain, e.g. one row per plant" onChange={(e) => setDescription(e.target.value)} />
          </Field>
          <Field label="Report table name" hint="Table a pipeline step builds" className="span-4"
            error={outTable.trim() && !/^[a-z_][a-z0-9_]{0,62}$/.test(outTable.trim()) ? "Lower-case letters, digits and _, starting with a letter" : undefined}>
            <input className="input mono" value={outTable} placeholder={slug(name) || "plant_master"} onChange={(e) => setOutTable(e.target.value)} />
          </Field>
          <Field label="SAP systems" hint={`Tested on ${system === "HANA" ? "S/4HANA" : "ECC"}`} className="span-12">
            <div className="row" style={{ gap: 16 }}>
              {(["ECC", "HANA"] as SapSystemType[]).map((s) => (
                <Checkbox key={s} label={s === "HANA" ? "S/4HANA" : "ECC"} checked={systems.includes(s)}
                  onChange={(v) => setSystems((x) => v ? [...x.filter((y) => y !== s), s] : x.filter((y) => y !== s))} />
              ))}
            </div>
          </Field>
        </div>

        {convErr != null ? <ErrorAlert error={convErr} />
          : !conv ? <div className="row small subtle"><Spinner /> Preparing the template SQL…</div>
          : <>
            <div className="small">
              SAP tables ({tables.length}): <span className="mono">{tables.join(", ")}</span>
              {pnames.length > 0 && <> · parameters: <span className="mono">{pnames.map((p) => `{{${p}}}`).join(", ")}</span></>}
            </div>
            {converted && <Alert kind="info">Table names are written as placeholders (<span className="mono">{`{{${tables[0]}}}`}</span>) so
              the template works with any pipeline&apos;s staging tables.</Alert>}
            {clientFilter && <Alert kind="warn" copy={false}>The query filters on the SAP client (MANDT = …). A pipeline reads one client
              already; remove that condition if the template should work in other clients too.</Alert>}
            {systems.length > 1 && <Alert kind="info">Tested only on {system === "HANA" ? "S/4HANA" : "ECC"}. Tick the other system only
              if the same tables and fields exist there.</Alert>}
            <div>
              <Button size="sm" variant="ghost" icon={showSql ? "up" : "down"} onClick={() => setShowSql(!showSql)}>{showSql ? "Hide" : "Show"} template SQL</Button>
              {showSql && <pre className="qt-tsql">{tsql}</pre>}
            </div>
          </>}
        {saveErr != null && <ErrorAlert error={saveErr} />}
        <div className="small subtle">After saving: <Link to="/sql-templates">SQL Templates</Link> · <Link to="/pipelines/new">Create a pipeline</Link></div>
      </div>
    </Modal>
  );
}
