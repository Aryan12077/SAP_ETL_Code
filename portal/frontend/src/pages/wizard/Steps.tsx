/* The six wizard steps. Each receives the shared draft and mutates it through `update`. */
import { useEffect, useMemo, useRef, useState } from "react";
import { useApi, ApiError } from "../../api";
import type {
  BackendCapabilities, Client, PeriodSplit, PgConnection, Pipeline, PipelineInput,
  SapConnection, SapSystemType, SqlTemplate, TableMeta, UnitType, ValidationIssue, ValidationResult,
} from "../../types/domain";
import { applyReport, applyTemplateTables, findReport, pipelineNameFor, reportSystems, SYSTEM_LABEL, unitField, type Report } from "../../lib/reports";
import {
  Alert, Badge, Button, Card, EmptyState, ErrorAlert, Field, Icon, IssueList, Segmented,
  TestResultAlert, useConfirm, useToast,
} from "../../components/ui";
import { useAuth } from "../../components/AuthContext";
import { TcodePicker } from "../../components/TcodePicker";
import { ModuleField, TableBrowser } from "../../components/TableBrowser";
import { ColumnSelector, MetadataSourceBadge } from "../../components/ColumnSelector";
import { LoadStrategyEditor } from "../../components/LoadStrategyEditor";
import { IncrementalEditor } from "../../components/IncrementalEditor";
import { PgConnectionEditor, SapConnectionEditor, testedLabel } from "../../components/ConnectionForms";
import { clonePipeline, newTableConfig, renumber, retargetAll, suggestPrefix, TCODE_HINTS, targetNameFor } from "../../state/wizard";
import { issuesForStep } from "../../state/validation";
import { isIncremental, isMasters, readableColumns, tableRole, TABLE_ROLE_TEXT, usesDateWindow } from "../../state/tableRules";
import { DEFAULT_TABLE_PATTERN } from "../../lib/naming";
import { describeSchedule, fmtRelative, WEEKDAYS } from "../../lib/format";

export interface StepProps {
  draft: PipelineInput;
  update: (fn: (d: PipelineInput) => void) => void;
  meta: Record<string, TableMeta>;
  setMeta: (m: TableMeta) => void;
  capabilities: BackendCapabilities | null;
  validation: ValidationResult;
  showErrors: boolean;
  clients: Client[]; reloadClients: () => void;
  sapConnections: SapConnection[]; reloadSap: () => void;
  pgConnections: PgConnection[]; reloadPg: () => void;
  original: Pipeline | null;
  editId?: string;
  onSaved: (p: Pipeline) => void;
  /* report templates */
  reports: Report[];
  templatesLoading: boolean;
  /** the template for the chosen report and source system */
  template: SqlTemplate | null;
  appliedFor: string | null;
  setAppliedFor: (id: string | null) => void;
  /** step 6: add the report as a transformation step after saving */
  createStep: boolean;
  setCreateStep: (v: boolean) => void;
}

function fieldErr(v: ValidationResult, step: number, field: string, show: boolean) {
  if (!show) return undefined;
  return v.issues.find((i) => i.step === step && i.field === field && i.level === "error")?.message;
}
function StepIssues({ v, step, show }: { v: ValidationResult; step: number; show: boolean }) {
  const list = issuesForStep(v, step).filter((i) => (show ? true : i.level !== "error") && !i.field && !i.table);
  if (!list.length) return null;
  return <div className="mt-16"><IssueList issues={list} /></div>;
}

/* ============================ Step 1 ============================ */
export function Step1Details(props: StepProps) {
  const { draft, update, clients, validation, showErrors, reports } = props;
  const { isAdmin } = useAuth();
  const active = clients.filter((c) => c.active);

  return (
    <div className="grid grid-2" style={{ alignItems: "start" }}>
      <Card title="Client" subtitle="Pipelines, connections and EVA_CONFIG rows belong to one client.">
        <div className="col gap-12">
          <Field label="Client" required error={fieldErr(validation, 1, "clientId", showErrors)}
            hint={isAdmin ? "Create clients on the Clients page." : "Clients are created by a portal administrator."}>
            <select className="select" value={draft.clientId} onChange={(e) => update((d) => { d.clientId = e.target.value; d.source.connectionId = ""; d.target.connectionId = ""; })}>
              <option value="">— select client —</option>
              {active.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.code})</option>)}
            </select>
          </Field>
          {active.length === 0 && <Alert kind="warn">There is no active client yet. {isAdmin ? "Create one on the Clients page first." : "Ask a portal administrator to create one."}</Alert>}
        </div>
      </Card>

      <Card title="Pipeline" subtitle="One pipeline reproduces one SAP report or T-code.">
        <div className="form-grid">
          <Field className="span-12" label="Pipeline name" required error={fieldErr(validation, 1, "name", showErrors)}>
            <input className="input" value={draft.name} onChange={(e) => update((d) => {
              const autoPrefix = !d.target.prefix || d.target.prefix === suggestPrefix(d.tcode, d.name);
              d.name = e.target.value;
              if (autoPrefix && !d.tcode) { d.target.prefix = suggestPrefix("", d.name); retargetAll(d); }
            })} placeholder="e.g. COOIS Production Orders (HANA)" />
          </Field>
          <div className="span-6"><ModuleField value={draft.module} onChange={(m) => {
            const cur = findReport(reports, draft.report);
            const drop = !!cur && cur.module !== null && cur.module !== m;
            update((d) => {
              d.module = m;
              if (drop) { applyReport(d, null); d.report = ""; if (d.tcode === cur!.tcode) d.tcode = ""; }
              // master data: no plants / company codes to enter and no date window, unless the user sets them later
              if (m === "Masters" && d.selection.units.length === 0) d.selection.unitType = "none";
              if (m === "Masters" && !usesDateWindow(d)) d.selection.periodSplit = "none";
            });
          }} /></div>
          <ReportField {...props} />
          {draft.report === "" && (
            <Field className="span-6 span-start-7" label="SAP report / T-code (optional)" error={fieldErr(validation, 1, "tcode", showErrors)}
              hint="Searched in the T-code registry (sap_tcode_extractor.py). Optional: used as a label and for the staging prefix.">
              <TcodePicker value={draft.tcode} system={draft.source.systemType} invalid={!!fieldErr(validation, 1, "tcode", showErrors)}
                onChange={(t) => update((d) => {
                  const autoPrefix = !d.target.prefix || d.target.prefix === suggestPrefix(d.tcode, d.name);
                  d.tcode = t;
                  if (autoPrefix) { d.target.prefix = suggestPrefix(t, d.name); retargetAll(d); }
                  const h = TCODE_HINTS.find((x) => x.tcode === t);
                  if (h) { d.module = h.module; d.selection.unitType = h.unitType; }
                })}
                onPick={(it) => update((d) => {
                  if (it.catalogue?.module && !TCODE_HINTS.some((x) => x.tcode === it.tcode)) d.module = it.catalogue.module;
                  // name the pipeline after the transaction when it has no name yet
                  if (!d.name.trim() && it.description && it.description !== "No Description") d.name = `${it.description} (${it.tcode})`;
                })} />
            </Field>
          )}
          <Field className="span-12" label="Description">
            <textarea className="textarea" value={draft.description} onChange={(e) => update((d) => { d.description = e.target.value; })}
              placeholder="What this pipeline feeds, e.g. the production BI dashboard." />
          </Field>
        </div>
        {issuesForStep(validation, 1).filter((i) => i.level === "info").map((i) => <div key={i.message} className="mt-12"><Alert kind="info">{i.message}</Alert></div>)}
      </Card>
    </div>
  );
}

/** "What do you want to build?": the reports of the module (ECC and S/4HANA versions as one entry), the user's
 *  own and shared custom templates, or Other / start blank (free T-code, tables chosen by hand). */
function ReportField({ draft, update, reports, templatesLoading, setAppliedFor }: StepProps) {
  const confirm = useConfirm();
  const inModule = reports.filter((r) => r.module === draft.module || (r.kind === "custom" && r.module === null));
  const predefined = inModule.filter((r) => r.kind === "predefined");
  const custom = inModule.filter((r) => r.kind === "custom");
  const cur = findReport(reports, draft.report, draft.report ? !predefined.some((r) => r.key === draft.report) : false);
  const value = draft.report === undefined ? "__choose" : draft.report === "" ? "__other" : `${cur?.kind ?? "predefined"}:${draft.report}`;
  const label = (r: Report) => `${r.name}  ·  ${reportSystems(r).map((x) => SYSTEM_LABEL[x]).join(", ")}`;

  async function choose(v: string) {
    const r = v.startsWith("predefined:") || v.startsWith("custom:")
      ? inModule.find((x) => `${x.kind}:${x.key}` === v) ?? null : null;
    if (r?.key === draft.report) return;
    // a new report replaces the tables (after asking); "Other" keeps whatever is selected
    const replace = !!r && (!draft.tables.length || await confirm({
      title: `Replace the ${draft.tables.length} selected table(s) with the tables “${r.name}” needs?`,
      message: "Replace: step 4 fills them in from the template. Keep: your tables stay (the template still checks them).",
      confirmLabel: "Replace tables", cancelLabel: "Keep my tables" }));
    const prev = cur;
    update((d) => {
      const autoName = !d.name.trim() || (prev && d.name === pipelineNameFor(prev));
      const autoPrefix = !d.target.prefix || d.target.prefix === suggestPrefix(d.tcode, d.name);
      if (r) applyReport(d, r);
      else { applyReport(d, null); d.report = v === "__other" ? "" : undefined; if (prev && d.tcode === prev.tcode) d.tcode = ""; }
      if (autoName && r) d.name = pipelineNameFor(r);
      if (autoName && !r && prev) d.name = "";
      if (autoPrefix) { d.target.prefix = suggestPrefix(d.tcode, d.name); retargetAll(d); }
      if (replace && d.tables.length) d.tables = [];
    });
    // keep the user's tables: step 4 must not overwrite them
    setAppliedFor(!replace && r ? (r.bySystem[draft.source.systemType]?.id ?? null) : null);
  }

  const systems = cur ? reportSystems(cur) : [];
  return (
    <Field className="span-6" label="What do you want to build?"
      hint={draft.report === "" ? "No template: choose the tables yourself in step 4."
        : cur ? <>{cur.tcode && <><span className="mono">{cur.tcode}</span> · </>}{systems.map((x) => SYSTEM_LABEL[x]).join(" and ")} · step 4 fills in the tables and columns from the template.{cur.description && <><br />{cur.description}</>}</>
        : templatesLoading ? "Loading the report templates…" : "Pick a report: step 4 then fills in its tables and columns. Or start blank."}>
      <select className="select" value={value} onChange={(e) => choose(e.target.value)} aria-label="Report">
        {value === "__choose" && <option value="__choose">— choose a report —</option>}
        {predefined.length > 0 && <optgroup label={`${draft.module} reports`}>
          {predefined.map((r) => <option key={r.key} value={`predefined:${r.key}`}>{label(r)}</option>)}
        </optgroup>}
        {custom.length > 0 && <optgroup label="Custom templates">
          {custom.map((r) => <option key={r.key} value={`custom:${r.key}`}>{label(r)}{r.ownerName ? `  ·  ${r.ownerName}` : ""}</option>)}
        </optgroup>}
        {draft.report && !cur && <option value={value}>{draft.report} (template no longer available)</option>}
        <option value="__other">Other / start blank</option>
      </select>
    </Field>
  );
}

/* ============================ Step 2 ============================ */
export function Step2Source({ draft, update, sapConnections, reloadSap, validation, showErrors, capabilities, reports, template }: StepProps) {
  const confirm = useConfirm();
  const report = draft.report ? findReport(reports, draft.report, template?.kind === "custom") : undefined;
  const api = useApi();
  const { can } = useAuth();
  const [mode, setMode] = useState<"saved" | "new">("saved");
  const [testing, setTesting] = useState<string | null>(null);
  const [result, setResult] = useState<{ id: string; r: Awaited<ReturnType<typeof api.testSapConnection>> } | null>(null);
  const system = draft.source.systemType;
  const saved = sapConnections.filter((c) => c.clientId === draft.clientId && c.systemType === system);
  const effectiveMode = saved.length === 0 && can("create") ? "new" : mode;
  // exactly one saved connection for this client and system: select it
  useEffect(() => {
    if (!draft.source.connectionId && saved.length === 1) update((d) => { d.source.connectionId = saved[0].id; });
  }, [saved.length, saved[0]?.id, draft.source.connectionId]); // eslint-disable-line react-hooks/exhaustive-deps

  async function chooseSystem(s: SapSystemType) {
    if (s === system) return;
    if (draft.tables.length && !(await confirm({ title: "Change the source system?", message: "This clears the selected tables, because field metadata differs between ECC and S/4HANA (e.g. MATNR 18 vs 40).", confirmLabel: "Change and clear tables", danger: true }))) return;
    update((d) => {
      d.source.systemType = s;
      d.source.connectionId = "";
      d.tables = [];
      const sch = capabilities?.stagingSchemas ?? { ECC: "sap_stg_ecc", HANA: "sap_stg_hana" };
      // the staging schema follows the SAP source unless the user typed a custom one
      if ([sch.ECC, sch.HANA, "sap_stg_hana", "sap_stg_ecc", ""].includes(d.target.schema)) d.target.schema = sch[s];
    });
  }
  async function test(id: string) {
    setTesting(id);
    try { setResult({ id, r: await api.testSapConnection(id) }); reloadSap(); } finally { setTesting(null); }
  }
  const supportsHanaSql = capabilities?.sapConnectors.find((c) => c.value === "HANA_SQL")?.status === "supported";

  return (
    <div className="col gap-16">
      <Card title="Source system">
        <div className="choice-cards">
          {(["ECC", "HANA"] as SapSystemType[]).map((s) => (
            <button key={s} type="button" className={`choice ${system === s ? "on" : ""}`} onClick={() => chooseSystem(s)}>
              <span className="t">{s === "ECC" ? "SAP ECC" : "SAP S/4HANA"}</span>
              <span className="d">{s === "ECC" ? "ECC 6.0 — RFC to the ABAP application server." : "S/4HANA — RFC to the ABAP application server."} Staging schema {capabilities?.stagingSchemas?.[s] ?? (s === "ECC" ? "sap_stg_ecc" : "sap_stg_hana")}.</span>
              {report && <span className="d" style={{ marginTop: 6 }}>{report.bySystem[s]
                ? <Badge kind="ok">{report.name}: template available</Badge>
                : <Badge kind="warn">{report.name}: no {SYSTEM_LABEL[s]} template</Badge>}</span>}
            </button>
          ))}
        </div>
        {report && !report.bySystem[system] && (
          <div className="mt-12"><Alert kind="warn" title={`“${report.name}” has no ${SYSTEM_LABEL[system]} version`}>
            The template is written for {reportSystems(report).map((x) => SYSTEM_LABEL[x]).join(" and ")} only, so step 4 cannot fill in the tables.
            Pick {reportSystems(report).map((x) => SYSTEM_LABEL[x]).join(" or ")} here, or another report (or “Other / start blank”) in step 1.
          </Alert></div>
        )}
        <p className="subtle mt-12">
          {supportsHanaSql
            ? "This backend can also read the HANA database directly over SQL."
            : "Direct HANA database access (hdbcli, SQL port 3<inst>15) is not enabled in this backend. S/4HANA is read through the ABAP layer, the same way as ECC."}
        </p>
      </Card>

      <Card title="SAP connection" actions={saved.length > 0 && can("create") && (
        <Segmented value={effectiveMode} onChange={setMode} options={[{ value: "saved", label: `Reuse saved (${saved.length})` }, { value: "new", label: "New connection" }]} />
      )}>
        {!draft.clientId ? <Alert kind="warn">Select a client in step 1 first.</Alert> : effectiveMode === "saved" ? (
          <div className="col gap-12">
            <div className="card">
              {saved.map((c) => (
                <label key={c.id} className={`list-item ${draft.source.connectionId === c.id ? "on" : ""}`} style={{ cursor: "pointer" }}>
                  <input type="radio" name="sapconn" checked={draft.source.connectionId === c.id} onChange={() => update((d) => { d.source.connectionId = c.id; })} />
                  <div className="grow">
                    <div className="row"><b>{c.name}</b>{testedLabel(c.lastTest)}{c.lastTest && <span className="subtle">{fmtRelative(c.lastTest.testedAt)}</span>}</div>
                    <div className="mono small muted">{c.params.ashost ?? c.params.mshost} · sysnr {c.params.sysnr} · client {c.params.client}{c.params.sysid && ` · ${c.params.sysid}`} · {c.user}</div>
                  </div>
                  <Button size="sm" icon="plug" loading={testing === c.id} onClick={(e) => { e.preventDefault(); test(c.id); }}>Test</Button>
                </label>
              ))}
            </div>
            {result && <TestResultAlert result={result.r} />}
            {fieldErr(validation, 2, "source", showErrors) && <Alert kind="err">{fieldErr(validation, 2, "source", true)}</Alert>}
          </div>
        ) : (
          <SapConnectionEditor clientId={draft.clientId} systemType={system} lockSystem
            onSaved={(c) => { reloadSap(); update((d) => { d.source.connectionId = c.id; }); setMode("saved"); }} />
        )}
        {issuesForStep(validation, 2).filter((i) => i.level !== "error").length > 0 && effectiveMode === "saved" && (
          <div className="mt-12"><IssueList issues={issuesForStep(validation, 2).filter((i) => i.level !== "error")} /></div>
        )}
      </Card>
    </div>
  );
}

/* ============================ Step 3 ============================ */
/** The staging names of this pipeline as prefix + "<table>" + suffix, e.g. stg_sap_va05_ … "". */
function stagingNameParts(d: PipelineInput): [string, string] {
  const marker = "zzqqmarker";
  const [pre, suf = ""] = targetNameFor(d, marker.toUpperCase()).toLowerCase().split(marker);
  return [pre, suf];
}
const likeEscape = (x: string) => x.replace(/[\\%_]/g, (c) => "\\" + c);

export function Step3Target({ draft, update, pgConnections, reloadPg, validation, showErrors, capabilities, original, editId, template }: StepProps) {
  const api = useApi();
  const { can } = useAuth();
  const sourceSchema = capabilities?.stagingSchemas?.[draft.source.systemType] ?? (draft.source.systemType === "HANA" ? "sap_stg_hana" : "sap_stg_ecc");
  const [mode, setMode] = useState<"saved" | "new">("saved");
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.testPgConnection>> | null>(null);
  const saved = pgConnections.filter((c) => c.clientId === null || c.clientId === draft.clientId);
  useEffect(() => {
    if (!draft.target.connectionId && saved.length === 1)
      update((d) => { d.target.connectionId = saved[0].id; if (!d.target.schema) d.target.schema = sourceSchema; });
  }, [saved.length, saved[0]?.id, draft.target.connectionId]); // eslint-disable-line react-hooks/exhaustive-deps
  const effectiveMode = saved.length === 0 && can("create") ? "new" : mode;
  const t = draft.target;
  const sample = draft.tables.length ? draft.tables.slice(0, 4).map((x) => x.sapTable)
    : (template?.tables.slice(0, 4).map((x) => x.name) ?? []);
  const sampleOrHint = sample.length ? sample : ["<TABLE>"];

  // other portal pipelines writing the same staging names (same schema + same names) — checked without a database call
  const [others, setOthers] = useState<Pipeline[]>([]);
  useEffect(() => { api.listPipelines().then(setOthers).catch(() => setOthers([])); }, [api]);
  const [namePre, nameSuf] = stagingNameParts(draft);
  const like = likeEscape(namePre) + "%" + likeEscape(nameSuf);
  const isOurName = (n: string) => n.toLowerCase().startsWith(namePre) && n.toLowerCase().endsWith(nameSuf);
  const clashing = others.filter((p) => p.id !== editId && p.target.schema === t.schema && p.tables.some((x) => isOurName(x.targetTable)));
  // existing tables reported by the last test, minus this pipeline's own (when editing with the same schema)
  const own = new Set(original && original.target.schema === t.schema ? original.tables.map((x) => x.targetTable) : []);
  const foreign = (result?.existingTables ?? []).filter((n) => !own.has(n) && !clashing.some((p) => p.tables.some((x) => x.targetTable === n)));

  async function test() {
    setTesting(true);
    try { setResult(await api.testPgConnection(t.connectionId, t.schema, like)); reloadPg(); } finally { setTesting(false); }
  }

  return (
    <div className="col gap-16">
      <Card title="PostgreSQL connection" actions={saved.length > 0 && can("create") && (
        <Segmented value={effectiveMode} onChange={setMode} options={[{ value: "saved", label: `Reuse existing (${saved.length})` }, { value: "new", label: "New connection" }]} />
      )}>
        {effectiveMode === "saved" ? (
          <div className="col gap-12">
            {saved.length === 0 && <Alert kind="warn">No PostgreSQL connection is available for this client, and you do not have the create permission. Ask an administrator.</Alert>}
            <div className="card">
              {saved.map((c) => (
                <label key={c.id} className={`list-item ${t.connectionId === c.id ? "on" : ""}`} style={{ cursor: "pointer" }}>
                  <input type="radio" name="pgconn" checked={t.connectionId === c.id} onChange={() => update((d) => { d.target.connectionId = c.id; if (!d.target.schema) d.target.schema = sourceSchema; })} />
                  <div className="grow">
                    <div className="row"><b>{c.name}</b>{c.clientId === null && <Badge>Shared</Badge>}{testedLabel(c.lastTest)}</div>
                    <div className="mono small muted">{c.host}:{c.port} / {c.database} · {c.user}</div>
                  </div>
                </label>
              ))}
            </div>
            <div className="row">
              <Button icon="plug" disabled={!t.connectionId} loading={testing} onClick={test}>Test connection and schema {t.schema}</Button>
            </div>
            {result && <TestResultAlert result={result} />}
            {fieldErr(validation, 3, "target", showErrors) && <Alert kind="err">{fieldErr(validation, 3, "target", true)}</Alert>}
          </div>
        ) : (
          <PgConnectionEditor clientId={draft.clientId || null} schemaToTest={t.schema}
            onSaved={(c) => { reloadPg(); update((d) => { d.target.connectionId = c.id; }); setMode("saved"); }} />
        )}
      </Card>

      <Card title="Target schema and naming" subtitle="Staging tables are created if missing and truncated, never dropped. All columns are TEXT plus load_ts and extraction_id, as in the existing loaders.">
        <div className="form-grid">
          <Field className="span-4" label="Target schema" required error={fieldErr(validation, 3, "schema", showErrors)}
            hint={t.schema === sourceSchema ? `Follows the SAP source (${draft.source.systemType === "HANA" ? "S/4HANA" : "ECC"}).`
              : <>Custom schema. <button type="button" className="link-btn" onClick={() => update((d) => { d.target.schema = sourceSchema; })}>Use {sourceSchema}</button></>}>
            <input className="input mono" value={t.schema} onChange={(e) => update((d) => { d.target.schema = e.target.value.trim().toLowerCase(); })} />
          </Field>
          <Field className="span-3" label="Staging prefix" required error={fieldErr(validation, 3, "prefix", showErrors)} hint="Defaults to the T-code">
            <input className="input mono" value={t.prefix} onChange={(e) => update((d) => { d.target.prefix = e.target.value.trim().toLowerCase(); retargetAll(d); })} />
          </Field>
          <Field className="span-5" label="Table naming pattern" required error={fieldErr(validation, 3, "tableNamePattern", showErrors)}
            hint={<>Placeholders: <code>{"{prefix}"}</code> <code>{"{table}"}</code> <code>{"{system}"}</code></>}>
            <div className="input-group">
              <input className="input mono" value={t.tableNamePattern} onChange={(e) => update((d) => { d.target.tableNamePattern = e.target.value; retargetAll(d); })} />
              <Button onClick={() => update((d) => { d.target.tableNamePattern = DEFAULT_TABLE_PATTERN; retargetAll(d); })} disabled={t.tableNamePattern === DEFAULT_TABLE_PATTERN}>Default</Button>
            </div>
          </Field>
          <Field className="span-6" label="Post-load procedure" error={fieldErr(validation, 3, "loadProcedure", showErrors)}
            hint="Called after all tables load, e.g. prc_load_sap_coois_operations_v2. Identifier only.">
            <input className="input mono" value={t.loadProcedure} onChange={(e) => update((d) => { d.target.loadProcedure = e.target.value.trim(); })} placeholder="prc_load_sap_<report>" />
          </Field>
          <Field className="span-6" label="Preview">
            <div className="preview-box">
              {sampleOrHint.map((s) => <div key={s}>{t.schema}.{targetNameFor(draft, s)}</div>)}
              {t.loadProcedure && <div>CALL {t.schema}.{t.loadProcedure}()</div>}
            </div>
          </Field>
        </div>
        {draft.tables.length > 0 && <p className="subtle mt-12">Changing the prefix or pattern regenerates all target table names. You can still override single names in step 5.</p>}
        {clashing.length > 0 && (
          <div className="mt-12"><Alert kind="warn" title="Another pipeline writes these staging tables">
            {clashing.map((p) => p.name).join(", ")} already load{clashing.length === 1 ? "s" : ""} {t.schema}.{namePre}…{nameSuf}. Runs of both
            pipelines would truncate each other's data. Choose a different staging prefix (e.g. {t.prefix ? `${t.prefix}_2` : "p_report"}).
          </Alert></div>
        )}
        {foreign.length > 0 && (
          <div className="mt-12"><Alert kind="warn" title={`${foreign.length}${foreign.length === 50 ? "+" : ""} staging table${foreign.length === 1 ? "" : "s"} with these names already exist`}>
            <span className="mono small">{foreign.slice(0, 8).join(", ")}{foreign.length > 8 ? ", …" : ""}</span>
            <div className="mt-8">They may be loaded by the existing {draft.tcode || "ECC/HANA"} scripts. This pipeline truncates and reloads its tables, so
              use a different staging prefix unless it is meant to replace that loader.</div>
          </Alert></div>
        )}
        {!result && t.connectionId && <p className="subtle mt-8">“Test connection” also checks whether tables with these names already exist.</p>}
      </Card>
    </div>
  );
}

/* ============================ Step 4 ============================ */
export function Step4Tables({ draft, update, meta, setMeta, validation, showErrors, template, appliedFor, setAppliedFor }: StepProps) {
  const confirm = useConfirm();
  const api = useApi();
  const toast = useToast();
  const [open, setOpen] = useState<string | null>(draft.tables[0]?.sapTable ?? null);
  const [refreshing, setRefreshing] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const [applied, setApplied] = useState<{ added: string[]; notInRegistry: string[]; filters: string[]; chained: string[] } | null>(null);
  const connectionId = draft.source.connectionId;
  const busy = useRef(false);

  /** Fill the tables from the report template: metadata from the registry (no SAP call), template columns + keys. */
  async function applyTemplate() {
    if (!template || !connectionId || busy.current) return;
    busy.current = true; setApplying(true);
    try {
      const got = await Promise.allSettled(template.tables.map((t) => api.getTableMetadata(connectionId, t.name)));
      const metas: Record<string, TableMeta> = {};
      got.forEach((r) => { if (r.status === "fulfilled") { metas[r.value.name] = r.value; setMeta(r.value); } });
      const next = clonePipeline(draft);
      const res = applyTemplateTables(next, template, metas);
      update((d) => { d.tables = next.tables; });
      setApplied(res);
      setAppliedFor(template.id);
      setOpen(null);
      toast(`${res.added.length} table${res.added.length === 1 ? "" : "s"} added from “${template.report || template.name}”.`);
    } catch (e) { toast((e as Error).message, "err"); }
    finally { busy.current = false; setApplying(false); }
  }
  useEffect(() => {
    if (template && connectionId && appliedFor !== template.id && draft.tables.length === 0) applyTemplate();
  }, [template?.id, connectionId]); // eslint-disable-line react-hooks/exhaustive-deps
  async function reapply() {
    if (draft.tables.length && !(await confirm({ title: `Replace the ${draft.tables.length} selected table(s)?`, message: `Their columns and filters are replaced with what “${template!.report || template!.name}” needs.`, confirmLabel: "Replace", danger: true }))) return;
    applyTemplate();
  }

  const pinnedFor = (name: string) => {
    const t = draft.tables.find((x) => x.sapTable === name)!;
    const pins = new Set<string>();
    if (t.incremental) { if (t.incremental.watermarkColumn) pins.add(t.incremental.watermarkColumn); t.incremental.primaryKey.forEach((k) => pins.add(k)); }
    if (t.dependsOn) pins.add(t.dependsOn.childField);
    t.filters.forEach((f) => pins.add(f.field));
    draft.tables.forEach((c) => { if (c.dependsOn?.parentTable === name) pins.add(c.dependsOn.parentField); });
    return [...pins];
  };

  async function onAdd(m: TableMeta) {
    setMeta(m);
    update((d) => { d.tables.push(newTableConfig(d, m)); });
    setOpen(m.name);
    toast(`${m.name} added.`);
  }
  async function refresh(name: string) {
    setRefreshing(name);
    try {
      const m = await api.getTableMetadata(connectionId, name);
      setMeta(m);
      update((d) => {
        const t = d.tables.find((x) => x.sapTable === name)!;
        t.metadataSource = m.metadataSource;
        const known = new Set(m.columns.map((c) => c.name));
        t.selectedColumns = t.allColumns ? readableColumns(m).map((c) => c.name) : t.selectedColumns.filter((c) => known.has(c));
      });
      toast(`Metadata for ${name} refreshed.`);
    } catch (e) { toast((e as Error).message, "err"); } finally { setRefreshing(null); }
  }
  async function remove(name: string) {
    const kids = draft.tables.filter((t) => t.dependsOn?.parentTable === name).map((t) => t.sapTable);
    if (kids.length && !(await confirm({ title: `Remove ${name}?`, message: `${kids.join(", ")} ${kids.length > 1 ? "are" : "is"} driven by ${name}'s keys and will become unfiltered anchors.`, confirmLabel: "Remove", danger: true }))) return;
    update((d) => { d.tables = d.tables.filter((t) => t.sapTable !== name); renumber(d); });
  }
  function move(name: string, dir: -1 | 1) {
    update((d) => {
      const i = d.tables.findIndex((t) => t.sapTable === name);
      const j = i + dir;
      if (j < 0 || j >= d.tables.length) return;
      [d.tables[i], d.tables[j]] = [d.tables[j], d.tables[i]];
      // a table can only be driven by a table read before it: moving it above its parent removes that link
      d.tables.forEach((t, k) => {
        if (t.dependsOn && d.tables.findIndex((x) => x.sapTable === t.dependsOn!.parentTable) > k) t.dependsOn = null;
      });
      renumber(d);
    });
  }

  if (!connectionId) return <Alert kind="warn" title="No SAP connection selected">Go back to step 2 and select or save an SAP source connection. Table discovery reads that system's data dictionary.</Alert>;
  const issues4 = issuesForStep(validation, 4);

  const notReg = new Set(applied?.notInRegistry ?? []);
  // "reads X, which this pipeline does not extract" — except tables already listed as not in the registry
  const tplIssues = issues4.filter((i) => !i.table && /“.*” reads /.test(i.message) && ![...notReg].some((n) => i.message.includes(`reads ${n},`)));
  const tplNames = new Set(template?.tables.map((t) => t.name) ?? []);
  const fromTpl = draft.tables.filter((t) => tplNames.has(t.sapTable)).length;
  const extra = draft.tables.length - fromTpl;
  function goTo(name: string) {
    setOpen(name);
    setTimeout(() => document.getElementById(`sel-${name}`)?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  }
  const browser = <TableBrowser connectionId={connectionId} selected={draft.tables.map((t) => t.sapTable)} onAdd={onAdd} autoFocus={!template} />;
  return (
    <div className="col gap-16">
      {template && (
        <Card title={<span className="row"><Icon name="layers" size={16} /> Tables from the template “{template.report || template.name}”</span>}
          subtitle={<>{template.name} · version {template.version} · {template.tables.length} tables. Only the columns the query uses are selected (plus the key); edit freely below.</>}
          actions={<Button size="sm" icon="refresh" loading={applying} onClick={reapply}>{appliedFor === template.id && draft.tables.length ? "Re-apply template" : "Fill in from template"}</Button>}>
          <div className="col gap-8">
            {applying && <span className="subtle">Reading the metadata registry…</span>}
            {!applying && template.tables.length > 0 && (
              <div className="row wrap" style={{ gap: 6 }}>
                {template.tables.map((tt) => {
                  const sel = draft.tables.find((t) => t.sapTable === tt.name);
                  return sel
                    ? <button key={tt.name} type="button" className="chip on" title={`${sel.description} — open its columns`} onClick={() => goTo(tt.name)}>
                        <Icon name="check" size={12} /> <b className="mono">{tt.name}</b> <span className="subtle">{sel.allColumns ? "all" : sel.selectedColumns.length} cols</span></button>
                    : <span key={tt.name} className="chip off" title={notReg.has(tt.name) ? "Not in the metadata registry" : "Not in this pipeline"}><Icon name="x" size={12} /> <b className="mono">{tt.name}</b></span>;
                })}
                {draft.tables.length > 0 && <Button size="sm" variant="ghost" icon="down" onClick={() => document.getElementById("selected-tables")?.scrollIntoView({ behavior: "smooth", block: "start" })}>Columns and order</Button>}
              </div>
            )}
            {applied?.notInRegistry.length ? <Alert kind="warn" title="Not in the metadata registry">{applied.notInRegistry.join(", ")}: add {applied.notInRegistry.length > 1 ? "them" : "it"} to SAP_TABLES and rerun the metadata script, then use “Re-apply template”. The report step needs {applied.notInRegistry.length > 1 ? "these tables" : "this table"}.</Alert> : null}
            {applied?.filters.length ? <span className="small">Filters added from the template: <span className="mono">{applied.filters.join(", ")}</span> (see step 5).</span> : null}
            {draft.tables.some((t) => t.dependsOn)
              ? <span className="small muted">Key chains keep SAP reads small: {draft.tables.filter((t) => t.dependsOn).map((t) => `${t.sapTable} ← ${t.dependsOn!.parentTable}.${t.dependsOn!.parentField}`).join(" · ")}. A chained table is read only for the keys its parent returned. The first tables ({draft.tables.filter((t) => !t.dependsOn).map((t) => t.sapTable).join(", ")}) are read in full unless filtered: set company codes / plants and dates in step 5.</span>
              : <span className="small muted">Each table is read in full and the report SQL does the joining. To read less from SAP, add filters (company code, plant, dates) in step 5.</span>}
            {tplIssues.length > 0 && <IssueList issues={tplIssues} />}
          </div>
        </Card>
      )}
      {!template && browser}

      <div id="selected-tables" style={{ scrollMarginTop: 72 }} />
      <Card title={`Selected tables (${draft.tables.length})`} tight
        subtitle={<>{template && fromTpl > 0 && <><b>{fromTpl === draft.tables.length ? "All" : fromTpl}</b>{fromTpl === draft.tables.length ? "" : ` of ${draft.tables.length}`} as per the template “{template.report || template.name}”{extra > 0 ? `, ${extra} added by you` : ""}. </>}
          Order matters: parent tables are extracted first so their keys can filter child tables.</>}>
        {draft.tables.length === 0 ? (
          <EmptyState icon="table" title="No tables selected">Search above and add the tables this report needs. Each table gets its own column selection.</EmptyState>
        ) : (
          <div className="list">
            {draft.tables.map((t, idx) => {
              const m = meta[t.sapTable];
              const isOpen = open === t.sapTable;
              const errs = issues4.filter((i) => i.table === t.sapTable && i.level === "error").length;
              const warns = issues4.filter((i) => i.table === t.sapTable && i.level === "warning").length;
              return (
                <div key={t.sapTable} id={`sel-${t.sapTable}`} style={{ borderBottom: "1px solid var(--border)", scrollMarginTop: 72 }}>
                  <div className="list-item" style={{ borderBottom: "none" }}>
                    <span className="subtle" style={{ width: 18 }}>{t.extractionOrder}</span>
                    <button type="button" className="btn btn-ghost btn-sm icon-btn" onClick={() => setOpen(isOpen ? null : t.sapTable)} aria-label={isOpen ? "Collapse" : "Expand"}>
                      <Icon name={isOpen ? "chevronDown" : "chevronRight"} />
                    </button>
                    <div className="grow" style={{ cursor: "pointer" }} onClick={() => setOpen(isOpen ? null : t.sapTable)}>
                      <div className="row"><b className="mono">{t.sapTable}</b><span className="muted">{t.description}</span>
                        {t.dependsOn && <span className="subtle small" title={`Only rows whose ${t.dependsOn.childField} occurs in ${t.dependsOn.parentTable}.${t.dependsOn.parentField} are read`}>← {t.dependsOn.parentTable}.{t.dependsOn.parentField}</span>}
                        {template && !tplNames.has(t.sapTable) && <Badge kind="info">added by you</Badge>}</div>
                    </div>
                    {errs > 0 && <Badge kind="err">{errs} error{errs > 1 ? "s" : ""}</Badge>}
                    {errs === 0 && warns > 0 && <Badge kind="warn">{warns} warning{warns > 1 ? "s" : ""}</Badge>}
                    <MetadataSourceBadge source={m?.metadataSource ?? t.metadataSource} />
                    <span className="small nowrap">{t.allColumns ? <><b>Entire table</b> · {m ? readableColumns(m).length : t.selectedColumns.length} columns</> : <><b>{t.selectedColumns.length}</b> / {m?.columns.length ?? "?"} columns</>}</span>
                    <Button size="sm" variant="ghost" className="icon-btn" icon="up" disabled={idx === 0} onClick={() => move(t.sapTable, -1)} aria-label="Move up" />
                    <Button size="sm" variant="ghost" className="icon-btn" icon="down" disabled={idx === draft.tables.length - 1} onClick={() => move(t.sapTable, 1)} aria-label="Move down" />
                    <Button size="sm" variant="ghost" className="icon-btn" icon="refresh" loading={refreshing === t.sapTable} onClick={() => refresh(t.sapTable)} aria-label="Refresh metadata" title="Refresh metadata from SAP" />
                    <Button size="sm" variant="ghost" className="icon-btn btn-danger" icon="trash" onClick={() => remove(t.sapTable)} aria-label={`Remove ${t.sapTable}`} />
                  </div>
                  {isOpen && (
                    <div style={{ padding: "4px 16px 16px 58px" }}>
                      {m ? (
                        <div className="col gap-12">
                          <div className="row wrap" style={{ gap: 12 }}>
                            <Segmented<"pick" | "all"> value={t.allColumns ? "all" : "pick"}
                              onChange={(v) => update((d) => {
                                const x = d.tables.find((y) => y.sapTable === t.sapTable)!;
                                x.allColumns = v === "all";
                                if (v === "all") x.selectedColumns = readableColumns(m).map((c) => c.name);
                              })}
                              options={[{ value: "pick", label: "Choose columns" }, { value: "all", label: "Entire table" }]} />
                            <span className="subtle small" style={{ maxWidth: 620 }}>{t.allColumns
                              ? "Every column is extracted, including fields SAP adds later: rerun the metadata script and the next run picks them up."
                              : "Only the ticked columns are extracted. Switch to “Entire table” to copy the table as it is in SAP."}</span>
                          </div>
                          <ColumnSelector meta={m} selected={t.selectedColumns} pinned={pinnedFor(t.sapTable)} entireTable={!!t.allColumns}
                            onChange={(cols) => update((d) => { d.tables.find((x) => x.sapTable === t.sapTable)!.selectedColumns = cols; })} />
                        </div>
                      ) : <Alert kind="warn" action={<Button size="sm" onClick={() => refresh(t.sapTable)}>Load metadata</Button>}>Metadata not loaded for this table.</Alert>}
                      <div className="mt-12"><IssueList issues={issues4.filter((i) => i.table === t.sapTable && (showErrors || i.level !== "error"))} /></div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>
      {template && <div className="col gap-8">
        <div><b>Add more tables</b> <span className="subtle small">— only needed for tables the report does not use, e.g. for your own queries.</span></div>
        {browser}
      </div>}
      {showErrors && <IssueList issues={issues4.filter((i) => !i.table && i.level === "error")} />}
    </div>
  );
}

/* ============================ Step 5 ============================ */
export function Step5Strategy({ draft, update, meta, setMeta, capabilities, validation, showErrors }: StepProps) {
  const [sel, setSel] = useState<string>(draft.tables[0]?.sapTable ?? "");
  const table = draft.tables.find((t) => t.sapTable === sel) ?? draft.tables[0];
  const issues5 = issuesForStep(validation, 5);
  const [unitsText, setUnitsText] = useState(draft.selection.units.join(", "));
  const s = draft.selection;
  const masters = isMasters(draft);
  const dates = usesDateWindow(draft);
  const showDates = !masters || dates;

  // where the pipeline-wide values are used: only by table filters that reference them
  const uf = unitField(s.unitType);
  const unitUses = draft.tables.flatMap((t) => t.filters.filter((f) => f.param === "units").map((f) => `${t.sapTable}.${f.field}`));
  const dateUses = draft.tables.flatMap((t) => t.filters.filter((f) => f.param === "dateFrom" || f.param === "dateTo").map((f) => `${t.sapTable}.${f.field}`));
  const roots = draft.tables.filter((t) => !t.dependsOn);
  const unitTargets = uf ? roots.filter((t) => meta[t.sapTable]?.columns.some((c) => c.name === uf) && !t.filters.some((f) => f.field === uf)) : [];
  const DATE_PREF = ["BUDAT", "ERDAT", "AUDAT", "BLDAT", "FKDAT", "GSTRP", "GLTRP", "ADDAT", "BEDAT", "AEDAT", "CPUDT"];
  const dateFields = roots.flatMap((t) => (meta[t.sapTable]?.columns ?? []).filter((c) => c.dataType === "DATS")
    .map((c) => ({ table: t.sapTable, field: c.name, label: `${t.sapTable}.${c.name}${c.description ? ` — ${c.description}` : ""}`, rank: DATE_PREF.indexOf(c.name) < 0 ? 99 : DATE_PREF.indexOf(c.name) })))
    .sort((a, b) => a.rank - b.rank || a.label.localeCompare(b.label));
  const [dateField, setDateField] = useState("");
  const pickedDate = dateFields.find((x) => `${x.table}.${x.field}` === dateField) ?? dateFields[0];
  const fid = () => `f_${Math.random().toString(36).slice(2, 8)}`;

  if (!draft.tables.length) return <Alert kind="warn" title="No tables selected">Add tables in step 4 first.</Alert>;

  return (
    <div className="col gap-16">
      <Card title="Selection parameters & schedule" subtitle={masters
        ? "Master data is read in full on every run, so there is no date window. Units and language can still be used by table filters."
        : "Pipeline-wide values that table filters can reference, matching the env parameters of the existing orchestrators (PLANTS / COMPANY_CODES, DATE_FROM, DATE_TO)."}>
        <div className="form-grid">
          <Field className="span-4" label="Organisational unit">
            <Segmented<UnitType> value={s.unitType} onChange={(u) => update((d) => { d.selection.unitType = u; })}
              options={[{ value: "plant", label: "Plants" }, { value: "company_code", label: "Company codes" }, { value: "none", label: "None" }]} />
          </Field>
          <Field className="span-8" label={s.unitType === "plant" ? "Plants (WERKS)" : s.unitType === "company_code" ? "Company codes (BUKRS)" : "Units"} error={fieldErr(validation, 5, "units", showErrors)}
            hint="Comma-separated, e.g. 1101, 1102">
            <input className="input mono" disabled={s.unitType === "none"} value={unitsText} placeholder="1101, 1102"
              onChange={(e) => { setUnitsText(e.target.value); const units = e.target.value.split(/[,\s]+/).map((x) => x.trim().toUpperCase()).filter(Boolean); update((d) => { d.selection.units = units; }); }} />
          </Field>
          {showDates ? <>
            <Field className="span-3" label="Date from" error={fieldErr(validation, 5, "dateFrom", showErrors)}
              hint={masters ? "Used by a date filter below" : !dates ? "No table filter uses it yet" : undefined}>
              <input className="input" type="date" value={s.dateFrom} onChange={(e) => update((d) => { d.selection.dateFrom = e.target.value; })} />
            </Field>
            <Field className="span-3" label="Date to">
              <input className="input" type="date" value={s.dateTo} onChange={(e) => update((d) => { d.selection.dateTo = e.target.value; })} />
            </Field>
            <Field className="span-3" label="Split window into" hint={dates ? "The orchestrators run 15-day periods" : "Applies only when a filter uses the dates"}>
              <select className="select" value={s.periodSplit} onChange={(e) => update((d) => { d.selection.periodSplit = e.target.value as PeriodSplit; })}>
                <option value="fortnight">15-day periods</option><option value="month">Months</option><option value="none">One window</option>
              </select>
            </Field>
          </> : (
            <div className="span-9" style={{ alignSelf: "end" }}>
              <Alert kind="info">No date window: each master table is read once per run, in full or by its own filters. To read only a date range, add a filter with the parameter “Date from / Date to” to a table below and the dates appear here.</Alert>
            </div>
          )}
          <div className="span-12">
            <Alert kind="info" title="Where these values apply">
              <div className="col gap-8">
                <span>Company codes, plants and dates are <b>not</b> applied to every table automatically. A value only filters a table that has a filter using it (see “Filters” per table below); tables chained by key (← in step 4) are then limited to the rows of their parent.</span>
                {s.unitType !== "none" && (
                  <div className="row wrap" style={{ gap: 8 }}>
                    <b>{s.unitType === "plant" ? "Plants" : "Company codes"}:</b>
                    {unitUses.length ? <span>used by <span className="mono">{unitUses.join(", ")}</span></span> : <span style={{ color: "var(--warn)" }}>not used by any table yet, so they have no effect.</span>}
                    {unitTargets.length > 0 && <Button size="sm" onClick={() => update((d) => {
                      for (const t of d.tables) if (unitTargets.some((x) => x.sapTable === t.sapTable)) t.filters.push({ id: fid(), field: uf!, operator: "IN", param: "units" });
                    })}>Filter {unitTargets.map((t) => t.sapTable).join(", ")} by {uf}</Button>}
                  </div>
                )}
                <div className="row wrap" style={{ gap: 8 }}>
                  <b>Dates:</b>
                  {dateUses.length ? <span>used by <span className="mono">{dateUses.join(", ")}</span> (the window is read in {s.periodSplit === "none" ? "one go" : s.periodSplit === "month" ? "monthly parts" : "15-day parts"})</span>
                    : <span>not used by any table: the portal does not guess a date field, because each table has several (posting date, created on, changed on …).</span>}
                  {dateFields.length > 0 && <>
                    <select className="select" style={{ width: "auto", minWidth: 260 }} value={pickedDate ? `${pickedDate.table}.${pickedDate.field}` : ""} onChange={(e) => setDateField(e.target.value)} aria-label="Date field">
                      {dateFields.map((x) => <option key={`${x.table}.${x.field}`} value={`${x.table}.${x.field}`}>{x.label}</option>)}
                    </select>
                    <Button size="sm" onClick={() => pickedDate && update((d) => {
                      const t = d.tables.find((x) => x.sapTable === pickedDate.table)!;
                      t.filters.push({ id: fid(), field: pickedDate.field, operator: "BETWEEN", param: "dateFrom" });
                      if (d.selection.periodSplit === "none" && !isMasters(d)) d.selection.periodSplit = "fortnight";
                    })}>Filter by Date from → Date to</Button>
                  </>}
                </div>
              </div>
            </Alert>
          </div>
          <Field className="span-3" label="Language (SPRAS)">
            <input className="input mono" maxLength={1} value={s.language} onChange={(e) => update((d) => { d.selection.language = e.target.value.toUpperCase(); })} />
          </Field>
          <Field className="span-4" label="Pipeline schedule">
            <select className="select" value={draft.schedule.frequency} onChange={(e) => update((d) => { d.schedule.frequency = e.target.value as PipelineInput["schedule"]["frequency"]; })}>
              <option value="manual">Manual runs only</option><option value="hourly">Hourly</option><option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option>
            </select>
          </Field>
          {draft.schedule.frequency === "weekly" && (
            <Field className="span-2" label="On">
              <select className="select" value={draft.schedule.weekday ?? 0} onChange={(e) => update((d) => { d.schedule.weekday = Number(e.target.value); })}>
                {WEEKDAYS.map((w, i) => <option key={w} value={i}>{w}</option>)}
              </select>
            </Field>
          )}
          {draft.schedule.frequency === "monthly" && (
            <Field className="span-2" label="Day of month" hint="1–28, so every month has it">
              <select className="select" value={draft.schedule.dayOfMonth ?? 1} onChange={(e) => update((d) => { d.schedule.dayOfMonth = Number(e.target.value); })}>
                {Array.from({ length: 28 }, (_, i) => i + 1).map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </Field>
          )}
          <Field className="span-2" label={draft.schedule.frequency === "hourly" ? "Minutes past the hour" : "At (IST)"}
            hint={draft.schedule.frequency === "hourly" ? "Uses the minutes of this time" : undefined}>
            <input className="input" type="time" value={draft.schedule.time} disabled={draft.schedule.frequency === "manual"}
              aria-label="Scheduled time (IST)" onChange={(e) => update((d) => { d.schedule.time = e.target.value || "02:00"; })} />
          </Field>
          <div className={draft.schedule.frequency === "weekly" || draft.schedule.frequency === "monthly" ? "span-4" : "span-6"} style={{ alignSelf: "end" }}>
            {capabilities?.scheduling.status !== "supported" && draft.schedule.frequency !== "manual"
              ? <Alert kind="warn">Scheduling is not available in the current backend. The schedule is saved, but runs must be started manually.</Alert>
              : draft.schedule.frequency !== "manual" && <p className="subtle small" style={{ margin: 0 }}>
                {describeSchedule(draft.schedule)}. Runs only while the pipeline is active and the portal API is running;
                missed and failed runs are e-mailed (Settings → Scheduler &amp; e-mail alerts).</p>}
          </div>
        </div>
      </Card>

      <IncrementalEditor draft={draft} update={update} meta={meta} setMeta={setMeta} caps={capabilities}
        issues={issues5} showErrors={showErrors} />

      <div className="split">
        <Card title="Tables" tight>
          <div className="list">
            {draft.tables.map((t) => {
              const iss = issues5.filter((i) => i.table === t.sapTable);
              const e = iss.filter((i) => i.level === "error").length;
              const w = iss.filter((i) => i.level === "warning").length;
              return (
                <button key={t.sapTable} type="button" className={`list-item ${table.sapTable === t.sapTable ? "on" : ""}`} onClick={() => setSel(t.sapTable)}>
                  <span className="subtle" style={{ width: 16 }}>{t.extractionOrder}</span>
                  <div className="grow">
                    <div className="row"><b className="mono">{t.sapTable}</b></div>
                    <div className="subtle truncate">{isIncremental(draft) ? TABLE_ROLE_TEXT[tableRole(draft, t.sapTable)] : "Truncated and reloaded every run"}</div>
                  </div>
                  {e > 0 ? <Badge kind="err">{e}</Badge> : w > 0 ? <Badge kind="warn">{w}</Badge> : <Icon name="check" size={14} className="ok" />}
                </button>
              );
            })}
          </div>
        </Card>
        <Card title={<span className="row"><span className="mono">{table.sapTable}</span><span className="muted" style={{ fontWeight: 400 }}>{table.description}</span></span>}
          subtitle={`${table.allColumns ? "Entire table" : `${table.selectedColumns.length} columns selected`} · extraction order ${table.extractionOrder}`}>
          <LoadStrategyEditor table={table} meta={meta[table.sapTable]} parentMeta={table.dependsOn ? meta[table.dependsOn.parentTable] : undefined} pipeline={draft} caps={capabilities}
            onChange={(nt) => update((d) => { const i = d.tables.findIndex((x) => x.sapTable === nt.sapTable); d.tables[i] = nt; })} />
          <div className="mt-16"><IssueList issues={issues5.filter((i) => i.table === table.sapTable && (showErrors || i.level !== "error"))} /></div>
        </Card>
      </div>
      <StepIssues v={validation} step={5} show={showErrors} />
    </div>
  );
}

/* ============================ Step 6 ============================ */
export function Step6Review({ draft, validation, clients, sapConnections, pgConnections, editId, original, onSaved, template, createStep, setCreateStep, capabilities }: StepProps) {
  const api = useApi();
  const toast = useToast();
  const [server, setServer] = useState<ValidationResult | null>(null);
  const [validating, setValidating] = useState(false);
  const [saving, setSaving] = useState<"draft" | "active" | null>(null);
  const [saveErr, setSaveErr] = useState<{ e: unknown; issues?: ValidationIssue[] } | null>(null);
  const [showJson, setShowJson] = useState(false);
  const client = clients.find((c) => c.id === draft.clientId);
  const src = sapConnections.find((c) => c.id === draft.source.connectionId);
  const tgt = pgConnections.find((c) => c.id === draft.target.connectionId);
  const current = server ?? validation;
  const counts = useMemo(() => ({
    e: current.issues.filter((i) => i.level === "error").length,
    w: current.issues.filter((i) => i.level === "warning").length,
    i: current.issues.filter((i) => i.level === "info").length,
  }), [current]);

  async function validate() {
    setValidating(true); setSaveErr(null);
    try { setServer(await api.validatePipeline(draft, { pipelineId: editId })); }
    catch (e) { setSaveErr({ e }); } finally { setValidating(false); }
  }
  async function save(activate: boolean) {
    setSaving(activate ? "active" : "draft"); setSaveErr(null);
    try {
      const p = editId ? await api.updatePipeline(editId, draft, { activate }) : await api.createPipeline(draft, { activate });
      toast(activate ? `Pipeline saved and activated (v${p.version}). It has not been run.` : `Draft saved (v${p.version}).`);
      if (offerStep && createStep && template) {
        try {
          const params = Object.fromEntries(template.params.map((x) => [x.name, x.default ?? ""]));
          await api.createStep(p.id, {
            name: template.report || template.name, description: template.description, sql: template.sql, params, paramDefs: template.params,
            templateId: template.id, templateVersion: template.version, active: true,
            output: { schema: capabilities?.reportSchemas?.[draft.source.systemType] ?? (draft.source.systemType === "HANA" ? "bi_hana" : "bi_ecc"),
              table: template.outputTable, mode: "table", uniqueKey: [] },
          });
          const missing = template.params.filter((x) => !x.default).map((x) => x.label || x.name);
          toast(`Report step “${template.report || template.name}” added to Transformations.${missing.length ? ` Set ${missing.join(", ")} before the first run.` : ""}`);
        } catch (e) { toast(`The pipeline is saved, but the report step could not be added: ${(e as Error).message} Add it from the Transformations tab.`, "err"); }
      }
      onSaved(p);
    } catch (e) {
      setSaveErr({ e, issues: e instanceof ApiError && Array.isArray(e.details) ? (e.details as ValidationIssue[]) : undefined });
    } finally { setSaving(null); }
  }

  // only for a new pipeline: an edited one may already have its report step
  const offerStep = !editId && !!template;
  const unitsLabel = draft.selection.unitType === "plant" ? "Plants" : draft.selection.unitType === "company_code" ? "Company codes" : "Units";
  return (
    <div className="col gap-16">
      <div className="grid grid-3">
        <Card title="Client & pipeline">
          <dl className="kv">
            <dt>Client</dt><dd>{client ? `${client.name} (${client.code})` : <Badge kind="err">missing</Badge>}</dd>
            <dt>Pipeline</dt><dd>{draft.name || <Badge kind="err">missing</Badge>}</dd>
            <dt>Module</dt><dd>{draft.module}</dd>
            <dt>Report</dt><dd>{draft.report ? <>{draft.report}{template ? <span className="subtle"> · template v{template.version} ({SYSTEM_LABEL[draft.source.systemType]})</span> : <Badge kind="warn">no {SYSTEM_LABEL[draft.source.systemType]} template</Badge>}</> : "Other (no template)"}</dd>
            <dt>T-code</dt><dd className="mono">{draft.tcode || "—"}</dd>
            {draft.description && <><dt>Description</dt><dd className="small">{draft.description}</dd></>}
          </dl>
        </Card>
        <Card title="SAP source">
          {src ? <dl className="kv">
            <dt>Connection</dt><dd>{src.name}</dd>
            <dt>System</dt><dd>{src.systemType === "HANA" ? "S/4HANA" : "ECC"} · RFC</dd>
            <dt>Server</dt><dd className="mono small">{src.params.ashost} · {src.params.sysnr} · client {src.params.client}</dd>
            <dt>User</dt><dd className="mono small">{src.user} · password stored server-side</dd>
            <dt>Last test</dt><dd>{testedLabel(src.lastTest)}</dd>
          </dl> : <Badge kind="err">No source connection</Badge>}
        </Card>
        <Card title="PostgreSQL target">
          {tgt ? <dl className="kv">
            <dt>Connection</dt><dd>{tgt.name}</dd>
            <dt>Database</dt><dd className="mono small">{tgt.host}:{tgt.port}/{tgt.database}</dd>
            <dt>Schema</dt><dd className="mono">{draft.target.schema}</dd>
            <dt>Naming</dt><dd className="mono small">{draft.target.tableNamePattern}</dd>
            <dt>Procedure</dt><dd className="mono small">{draft.target.loadProcedure || "—"}</dd>
          </dl> : <Badge kind="err">No target connection</Badge>}
        </Card>
      </div>

      <Card title={`Tables, columns and load strategy (${draft.tables.length})`}
        subtitle={<>{unitsLabel}: <span className="mono">{draft.selection.units.join(", ") || "—"}</span>{usesDateWindow(draft) ? <> · window {draft.selection.dateFrom} → {draft.selection.dateTo}</> : " · no date window"} · language {draft.selection.language} · schedule {draft.schedule.frequency} · {isIncremental(draft) ? <b>incremental by {draft.load!.documentKey || "?"} ({draft.load!.signals.length} signals, {draft.load!.lookbackDays} d lookback)</b> : "full reload every run"}</>} tight>
        <div className="table-wrap">
          <table className="dt">
            <thead><tr><th>#</th><th>SAP table</th><th>Columns</th><th>Rows from</th><th>Load</th><th>Watermark</th><th>Key</th><th>Target</th></tr></thead>
            <tbody>
              {draft.tables.map((t) => (
                <tr key={t.sapTable}>
                  <td className="subtle">{t.extractionOrder}</td>
                  <td><b className="mono">{t.sapTable}</b><div className="subtle">{t.description}</div></td>
                  <td className="small mono" style={{ maxWidth: 300 }}>{t.allColumns ? <><b>Entire table</b> ({t.selectedColumns.length} today, new SAP fields included)</> : <><b>{t.selectedColumns.length}</b>: {t.selectedColumns.join(", ")}</>}</td>
                  <td className="small">{t.dependsOn ? <span className="mono">{t.dependsOn.parentTable}.{t.dependsOn.parentField}</span> : `Anchor · ${t.filters.length} filter${t.filters.length === 1 ? "" : "s"}`}</td>
                  {isIncremental(draft) ? (() => { const role = tableRole(draft, t.sapTable); return <>
                    <td><Badge kind={role === "full" ? undefined : "info"}>{role === "anchor" ? "Incr. · changed docs" : role === "full" ? "Full · not chained" : "Incr. · per document"}</Badge></td>
                    <td className="small">{role === "anchor" ? `${draft.load!.signals.length} signals · ${draft.load!.lookbackDays} d lookback` : "—"}</td>
                    <td className="mono small">{role === "anchor" ? draft.load!.documentKey : role === "full" ? "—" : t.dependsOn?.childField ?? "—"}</td>
                  </>; })() : <>
                    <td><Badge>Full · truncate</Badge></td><td className="small">—</td><td className="mono small">—</td>
                  </>}
                  <td className="mono small">{draft.target.schema}.{t.targetTable}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Validation" subtitle={server ? `Server check · ${new Date(server.checkedAt).toLocaleTimeString()}` : "Instant check in the browser. Run Validate Configuration for the backend check against live metadata."}
        actions={<Button icon="check" loading={validating} onClick={validate}>Validate configuration</Button>}>
        <div className="row wrap mb-12">
          <Badge kind={counts.e ? "err" : "ok"} dot>{counts.e} error{counts.e === 1 ? "" : "s"}</Badge>
          <Badge kind={counts.w ? "warn" : undefined} dot>{counts.w} warning{counts.w === 1 ? "" : "s"}</Badge>
          <Badge kind="info" dot>{counts.i} note{counts.i === 1 ? "" : "s"}</Badge>
          {current.valid && !current.activatable && <Badge kind="warn">Can be saved as a draft only</Badge>}
          {current.activatable && <Badge kind="ok">Ready to activate</Badge>}
        </div>
        <IssueList issues={current.issues} showStep empty={<Alert kind="ok">No issues found.</Alert>} />
      </Card>

      {saveErr && (
        <div className="col gap-8">
          <ErrorAlert error={saveErr.e} />
          {saveErr.issues && <IssueList issues={saveErr.issues.filter((i) => i.level !== "info")} showStep />}
        </div>
      )}

      <Card title="Configuration payload" subtitle="Exactly what is sent to the API. It contains connection IDs only, never credentials."
        actions={<Button size="sm" onClick={() => setShowJson((x) => !x)}>{showJson ? "Hide" : "Show"} JSON</Button>}>
        {showJson ? <pre className="code-block">{JSON.stringify(draft, null, 2)}</pre> : <span className="subtle">Hidden.</span>}
      </Card>

      {offerStep && (
        <Card title="Report step">
          <label className="row" style={{ cursor: "pointer", alignItems: "flex-start" }}>
            <input type="checkbox" checked={createStep} onChange={(e) => setCreateStep(e.target.checked)} style={{ marginTop: 3 }} />
            <span>Add <b>{template!.report || template!.name}</b> to this pipeline's Transformations when saving.
              <span className="subtle small"><br />After each extraction it rebuilds <span className="mono">{capabilities?.reportSchemas?.[draft.source.systemType] ?? (draft.source.systemType === "HANA" ? "bi_hana" : "bi_ecc")}.{template!.outputTable}</span> from the staging tables (template version {template!.version}; the step keeps its own copy of the SQL).
              {template!.params.some((x) => !x.default) && <> Parameters to set before the first run: {template!.params.filter((x) => !x.default).map((x) => x.label || x.name).join(", ")}.</>}</span>
            </span>
          </label>
        </Card>
      )}

      <div className="wizard-foot">
        <span className="small muted"><Icon name="info" size={13} /> Saving never starts an extraction. Runs are started separately from the pipeline page.</span>
        <div className="grow" />
        <Button size="lg" loading={saving === "draft"} disabled={!!saving || !draft.clientId || !draft.name.trim()} onClick={() => save(false)}>
          {original?.status === "active" ? "Save as draft (deactivate)" : "Save as draft"}
        </Button>
        <Button size="lg" variant="primary" icon="check" loading={saving === "active"} disabled={!!saving || !validation.activatable}
          title={!validation.activatable ? "Resolve errors and unsupported features first" : undefined} onClick={() => save(true)}>
          Save and activate
        </Button>
      </div>
    </div>
  );
}
