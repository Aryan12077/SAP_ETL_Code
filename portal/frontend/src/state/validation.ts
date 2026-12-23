/* ---------------------------------------------------------------------------
 * Pipeline validation — pure function used by the wizard (instant feedback)
 * and by the mock API (as the "server" check). The Python backend must apply
 * the same rules authoritatively; see docs/API.md §Validation rules.
 * ------------------------------------------------------------------------- */
import type {
  BackendCapabilities, PgConnection, PipelineInput, SapConnection, SqlTemplate, TableMeta,
  ValidationIssue, ValidationResult,
} from "../types/domain";
import { isValidPgIdentifier, PG_IDENT_MAX, SAP_FIELD, SAP_TCODE } from "../lib/naming";
import { assessWatermark, watermarkTypeMatches } from "./watermark";
import { effectiveColumns, isMasters, loadIssues, personalData, personalFieldLabel, readableColumns, rfcPasses, templateIssues, usesDateWindow, WIDE_PASSES } from "./tableRules";

export interface ValidationContext {
  capabilities: BackendCapabilities | null;
  metadata: Record<string, TableMeta | undefined>;
  sapConnections: SapConnection[];
  pgConnections: PgConnection[];
  /** names already used by other pipelines of the same client */
  otherPipelineNames: string[];
  /** the report template the pipeline is built from (warnings only) */
  template?: SqlTemplate | null;
}

const PROC = /^[a-z_][a-z0-9_]{0,127}$/;
const RFC_LIMIT = 512;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

export function validatePipelineInput(p: PipelineInput, ctx: ValidationContext, upToStep = 6): ValidationResult {
  const issues: ValidationIssue[] = [];
  const add = (i: ValidationIssue) => { if (i.step <= upToStep) issues.push(i); };

  /* ---------- Step 1: client & pipeline ---------- */
  if (!p.clientId) add({ level: "error", step: 1, field: "clientId", message: "Select a client. Clients are created by a portal administrator." });
  if (!p.name.trim()) add({ level: "error", step: 1, field: "name", message: "Pipeline name is required." });
  else if (ctx.otherPipelineNames.some((n) => n.toLowerCase() === p.name.trim().toLowerCase()))
    add({ level: "error", step: 1, field: "name", message: `A pipeline named "${p.name.trim()}" already exists for this client.` });
  if (!p.module) add({ level: "error", step: 1, field: "module", message: "Select a functional module." });
  // The T-code is optional (there is no T-code repository); only its format is checked when given.
  if (p.tcode && !SAP_TCODE.test(p.tcode))
    add({ level: "error", step: 1, field: "tcode", message: "T-code: 2–20 characters, upper case (A–Z, 0–9 and _ / . - % * & # $ +), no spaces or quotes." });
  if (p.module === "HR")
    add({ level: "info", step: 1, field: "module", message: "The existing HR loaders read Excel files, not SAP. Use this module only for SAP HR infotype tables (PA*)." });

  /* ---------- Step 2: source ---------- */
  const sap = ctx.sapConnections.find((c) => c.id === p.source.connectionId);
  if (!p.source.connectionId) add({ level: "error", step: 2, field: "source", message: "Select or save an SAP source connection." });
  else if (!sap) add({ level: "error", step: 2, field: "source", message: "The selected SAP connection no longer exists." });
  else {
    if (sap.systemType !== p.source.systemType)
      add({ level: "error", step: 2, field: "source", message: `The connection is ${sap.systemType} but the pipeline source is ${p.source.systemType}.` });
    const conn = ctx.capabilities?.sapConnectors.find((c) => c.value === sap.connectorType);
    if (conn && conn.status !== "supported")
      add({ level: "error", step: 2, field: "source", message: `${conn.label} is not supported by the current backend.`, hint: conn.note });
    if (!sap.lastTest) add({ level: "warning", step: 2, field: "source", message: "The SAP connection has never been tested." });
    else if (!sap.lastTest.ok) add({ level: "warning", step: 2, field: "source", message: "The last SAP connection test failed.", hint: sap.lastTest.message });
  }

  /* ---------- Step 3: target ---------- */
  const pg = ctx.pgConnections.find((c) => c.id === p.target.connectionId);
  if (!p.target.connectionId) add({ level: "error", step: 3, field: "target", message: "Select or save a PostgreSQL target connection." });
  else if (!pg) add({ level: "error", step: 3, field: "target", message: "The selected PostgreSQL connection no longer exists." });
  else if (pg.lastTest && !pg.lastTest.ok)
    add({ level: "warning", step: 3, field: "target", message: "The last PostgreSQL connection test failed.", hint: pg.lastTest.message });
  if (!isValidPgIdentifier(p.target.schema))
    add({ level: "error", step: 3, field: "schema", message: "Schema must be a lower-case PostgreSQL identifier (a–z, 0–9, _; max 63)." });
  if (!p.target.tableNamePattern.includes("{table}"))
    add({ level: "error", step: 3, field: "tableNamePattern", message: "The table naming pattern must contain {table}." });
  if (!p.target.prefix || !/^[a-z][a-z0-9_]{0,29}$/.test(p.target.prefix))
    add({ level: "error", step: 3, field: "prefix", message: "Staging prefix must start with a letter: a–z, 0–9, _ (max 30)." });
  if (p.target.loadProcedure && !PROC.test(p.target.loadProcedure))
    add({ level: "error", step: 3, field: "loadProcedure", message: "Load procedure must be a plain identifier (no schema, no SQL)." });
  if (!p.target.loadProcedure)
    add({ level: "info", step: 3, field: "loadProcedure", message: "No post-load procedure: staging tables are loaded but no prc_load_* is called." });

  /* ---------- Step 4: tables & columns ---------- */
  if (p.tables.length === 0) add({ level: "error", step: 4, message: "Add at least one SAP table." });
  const targetNames = new Map<string, string>();
  for (const t of p.tables) {
    const meta = ctx.metadata[t.sapTable];
    const cols = effectiveColumns(t, meta);
    if (cols.length === 0 && !(t.allColumns && !meta))
      add({ level: "error", step: 4, table: t.sapTable, message: "Select at least one column." });
    if (t.allColumns && meta) {
      const skipped = meta.columns.length - readableColumns(meta).length;
      add({ level: "info", step: 4, table: t.sapTable, message: `Entire table: all ${cols.length} columns, including fields SAP adds later once the metadata script has been rerun.${skipped ? ` ${skipped} long-text / string field(s) cannot be read over RFC and are left out.` : ""}` });
    }
    if (meta && meta.columns.some((c) => c.dataType)) {
      const { passes, rowWidth } = rfcPasses(meta, cols);
      if (passes >= WIDE_PASSES && Number.isFinite(passes))
        add({ level: "warning", step: 4, table: t.sapTable,
          message: `Wide table: about ${rowWidth.toLocaleString()} bytes per row, so SAP is read in ${passes} passes per block of rows (one RFC call holds ${RFC_LIMIT} bytes).`,
          hint: t.allColumns ? "Each pass reads the key columns again. Turn off “Entire table” and pick the columns the reports need, if extraction time matters." : "Each pass reads the key columns again. Deselect columns the reports do not need, if extraction time matters." });
    }
    const pd = personalData(t.sapTable, cols);
    if (pd) {
      const what = [pd.tableNote, pd.fields.length ? `selected fields ${pd.fields.map((f) => `${f} (${personalFieldLabel(f)})`).join(", ")}` : ""].filter(Boolean).join("; ");
      add({ level: "warning", step: 4, table: t.sapTable, message: `Personal data: ${what}.`,
        hint: `Staging tables are not masked.${t.allColumns ? " “Entire table” copies every personal field." : ""} Extract only the fields the reports need and limit who can read the staging schema.` });
    }
    if (meta) {
      const known = new Set(meta.columns.map((c) => c.name));
      const unknown = (t.allColumns ? [] : t.selectedColumns).filter((c) => !known.has(c));
      if (unknown.length)
        add({ level: "error", step: 4, table: t.sapTable, message: `Columns not found in metadata: ${unknown.join(", ")}.` });
      const keys = meta.columns.filter((c) => c.isKey && c.dataType !== "CLNT").map((c) => c.name);
      const missingKeys = keys.filter((k) => !cols.includes(k));
      if (missingKeys.length && meta.metadataSource !== "catalogue")
        add({ level: "warning", step: 4, table: t.sapTable, message: `Key fields not selected: ${missingKeys.join(", ")}.`, hint: "Without the full key, rows cannot be de-duplicated or joined reliably." });
      if (meta.metadataSource === "catalogue")
        add({ level: "warning", step: 4, table: t.sapTable, message: "Only catalogue metadata (no types or lengths). Refresh metadata from SAP before activating." });
    } else {
      add({ level: "warning", step: 4, table: t.sapTable, message: "Metadata not loaded; column selection cannot be checked." });
    }
    if (!isValidPgIdentifier(t.targetTable))
      add({ level: "error", step: 4, table: t.sapTable, message: `Target table "${t.targetTable}" is not a valid PostgreSQL identifier (max ${PG_IDENT_MAX}).` });
    const dup = targetNames.get(t.targetTable);
    if (dup) add({ level: "error", step: 4, table: t.sapTable, message: `Target table "${t.targetTable}" is also used by ${dup}.` });
    targetNames.set(t.targetTable, t.sapTable);
  }

  /* ---------- Step 5: load strategy ---------- */
  const caps = ctx.capabilities;
  const order = new Map(p.tables.map((t) => [t.sapTable, t.extractionOrder]));
  const masters = isMasters(p);
  for (const t of p.tables) {
    const meta = ctx.metadata[t.sapTable];
    const cols = effectiveColumns(t, meta);

    for (const f of t.filters) {
      if (!SAP_FIELD.test(f.field)) add({ level: "error", step: 5, table: t.sapTable, message: `Filter field "${f.field}" is not a valid SAP field name.` });
      else if (meta && !meta.columns.some((c) => c.name === f.field))
        add({ level: "error", step: 5, table: t.sapTable, message: `Filter field ${f.field} does not exist in ${t.sapTable}.` });
      if (!f.param && (!f.values || f.values.length === 0))
        add({ level: "error", step: 5, table: t.sapTable, message: `Filter on ${f.field} has no value.` });
      else if (f.operator === "BETWEEN" && !f.param && (f.values?.length !== 2 || f.values.some((v) => !v.trim())))
        add({ level: "error", step: 5, table: t.sapTable, message: `Filter ${f.field} between needs two values: from, to.` });
    }

    if (t.dependsOn) {
      const parent = p.tables.find((x) => x.sapTable === t.dependsOn!.parentTable);
      if (!parent) add({ level: "error", step: 5, table: t.sapTable, message: `Parent table ${t.dependsOn.parentTable} is not in this pipeline.` });
      else {
        if ((order.get(parent.sapTable) ?? 0) >= t.extractionOrder)
          add({ level: "error", step: 5, table: t.sapTable, message: `Parent ${parent.sapTable} must be extracted before ${t.sapTable}.`, hint: "Reorder the tables so parents come first." });
        if (!effectiveColumns(parent, ctx.metadata[parent.sapTable]).includes(t.dependsOn.parentField))
          add({ level: "error", step: 5, table: t.sapTable, message: `Key ${t.dependsOn.parentField} is not selected in parent ${parent.sapTable}.` });
      }
      if (meta && !meta.columns.some((c) => c.name === t.dependsOn!.childField))
        add({ level: "error", step: 5, table: t.sapTable, message: `Join field ${t.dependsOn.childField} does not exist in ${t.sapTable}.` });
    } else if (!masters && t.filters.length === 0 && t.loadType === "full" && t.extractionOrder === 1 && p.tables.length > 1) {
      add({ level: "warning", step: 5, table: t.sapTable, message: "Anchor table has no filters: the whole table will be read.", hint: "Add a company code / plant filter or a date filter." });
    }

    if (t.loadType === "full") {
      const mode = caps?.fullLoadModes.find((m) => m.value === t.full.mode);
      if (mode && mode.status !== "supported")
        add({ level: "warning", step: 5, table: t.sapTable, message: `${mode.label} is not supported by the current backend yet.`, hint: mode.note });
      continue;
    }

    // incremental
    const inc = t.incremental;
    if (!inc) { add({ level: "error", step: 5, table: t.sapTable, message: "Incremental settings are missing." }); continue; }
    if (caps && caps.incrementalLoad.status !== "supported")
      add({ level: "warning", step: 5, table: t.sapTable, message: "Incremental load is not supported by the current backend yet.", hint: caps.incrementalLoad.note });
    const merge = caps?.mergeStrategies.find((m) => m.value === inc.mergeStrategy);
    if (merge && merge.status !== "supported")
      add({ level: "warning", step: 5, table: t.sapTable, message: `${merge.label} is not supported by the current backend yet.` });
    const del = caps?.deleteHandling.find((m) => m.value === inc.deleteHandling);
    if (del && del.status !== "supported")
      add({ level: "warning", step: 5, table: t.sapTable, message: `Delete handling "${del.label}" is not supported by the current backend yet.` });

    if (!inc.watermarkColumn) {
      add({ level: "error", step: 5, table: t.sapTable, message: "Select a watermark column." });
    } else if (meta) {
      const col = meta.columns.find((c) => c.name === inc.watermarkColumn);
      if (!col) add({ level: "error", step: 5, table: t.sapTable, message: `Watermark ${inc.watermarkColumn} does not exist in ${t.sapTable}.` });
      else {
        const a = assessWatermark(col);
        if (a.suitability === "unsuitable")
          add({ level: "error", step: 5, table: t.sapTable, message: `${col.name} cannot be used as a watermark.`, hint: a.reasons.join(" ") });
        else {
          if (!watermarkTypeMatches(col, inc.watermarkType))
            add({ level: "error", step: 5, table: t.sapTable, message: `${col.name} is ${col.dataType}(${col.length}); it cannot be compared as a ${inc.watermarkType}.`, hint: a.inferredType ? `Use watermark type "${a.inferredType}".` : undefined });
          if (a.suitability === "caution")
            add({ level: "warning", step: 5, table: t.sapTable, message: `Watermark ${col.name}: ${a.reasons[0]}` });
        }
        if (!cols.includes(col.name))
          add({ level: "error", step: 5, table: t.sapTable, message: `Watermark ${col.name} must also be a selected column.` });
      }
    }
    if (!Number.isInteger(inc.lookbackDays) || inc.lookbackDays < 0 || inc.lookbackDays > 366)
      add({ level: "error", step: 5, table: t.sapTable, message: "Lookback must be a whole number of days between 0 and 366." });
    else if (inc.lookbackDays === 0 && inc.watermarkType === "date")
      add({ level: "warning", step: 5, table: t.sapTable, message: "Lookback of 0 days with a date watermark misses changes made later on the same day as the last run." });
    if (inc.initialExtractionDate && !ISO_DATE.test(inc.initialExtractionDate))
      add({ level: "error", step: 5, table: t.sapTable, message: "Initial extraction date must be YYYY-MM-DD." });
    if (!inc.initialExtractionDate && inc.watermarkType !== "numeric")
      add({ level: "warning", step: 5, table: t.sapTable, message: "No initial extraction date: the first run reads every row of the table." });

    if (inc.mergeStrategy !== "append") {
      if (inc.primaryKey.length === 0)
        add({ level: "error", step: 5, table: t.sapTable, message: `${inc.mergeStrategy === "upsert" ? "Upsert" : "Merge"} needs a primary key.` });
      const notSel = inc.primaryKey.filter((k) => !cols.includes(k));
      if (notSel.length) add({ level: "error", step: 5, table: t.sapTable, message: `Primary-key columns not selected: ${notSel.join(", ")}.` });
      if (meta) {
        const metaKeys = meta.columns.filter((c) => c.isKey && c.dataType !== "CLNT").map((c) => c.name);
        const missing = metaKeys.filter((k) => !inc.primaryKey.includes(k));
        if (metaKeys.length && missing.length)
          add({ level: "warning", step: 5, table: t.sapTable, message: `Primary key differs from the SAP key (${metaKeys.join(", ")}). Missing: ${missing.join(", ")}.`, hint: "A partial key can merge distinct SAP rows into one." });
      }
    } else {
      add({ level: "info", step: 5, table: t.sapTable, message: "Append mode keeps every re-read row; re-read rows inside the lookback window will be duplicated." });
    }
    if (inc.deleteHandling === "ignore")
      add({ level: "info", step: 5, table: t.sapTable, message: "Rows deleted or archived in SAP will remain in PostgreSQL." });
    if (t.dependsOn)
      add({ level: "info", step: 5, table: t.sapTable, message: `${t.sapTable} is filtered by ${t.dependsOn.parentTable} keys and also has its own watermark; both conditions apply.` });
  }

  if (p.selection.unitType !== "none" && p.selection.units.length === 0)
    add({ level: "error", step: 5, field: "units", message: `Enter at least one ${p.selection.unitType === "plant" ? "plant" : "company code"}.` });
  const dates = usesDateWindow(p);
  if (dates && masters)
    add({ level: "info", step: 5, field: "dateFrom", message: "A filter uses the date window, so this master-data pipeline reads only the rows of that window." });
  if (!dates && p.selection.periodSplit !== "none" && p.tables.length)
    add({ level: "info", step: 5, field: "periodSplit", message: "No filter uses the date window, so every table is read once (the period split does not apply)." });
  if (dates && p.selection.dateFrom && p.selection.dateTo && p.selection.dateFrom > p.selection.dateTo)
    add({ level: "error", step: 5, field: "dateFrom", message: "Selection 'date from' is after 'date to'." });
  if (caps && caps.scheduling.status !== "supported" && p.schedule.frequency !== "manual")
    add({ level: "warning", step: 5, field: "schedule", message: "Scheduled execution is not available in the current backend; runs must be started manually.", hint: caps.scheduling.note });

  /* ---------- Load mode: incremental (changed documents) ---------- */
  for (const i of loadIssues(p, ctx.metadata)) add(i);

  /* ---------- Report template the pipeline is built from (warnings only) ---------- */
  for (const i of templateIssues(p, ctx.template, ctx.metadata)) add(i);

  /* ---------- Step 6 ---------- */
  const errors = issues.some((i) => i.level === "error");
  // anything flagged "not supported by the current backend" blocks activation
  const plannedOnly = issues.some((i) => i.level === "warning" && /not supported by the current backend|not available in the current backend/.test(i.message));
  const catalogueOnly = issues.some((i) => /Only catalogue metadata/.test(i.message));

  return {
    valid: !errors,
    activatable: !errors && !plannedOnly && !catalogueOnly,
    issues,
    source: "client",
    checkedAt: new Date().toISOString(),
  };
}

export function issuesForStep(r: ValidationResult | null, step: number) {
  return (r?.issues ?? []).filter((i) => i.step === step);
}
