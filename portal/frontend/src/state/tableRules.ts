/* ---------------------------------------------------------------------------
 * Table rules shared by the wizard, validation and the pipeline pages.
 * The Python side mirrors them: portal_api/services/table_rules.py (validation)
 * and extractor.py (plan_chunks / Column.out_width / UNREADABLE_TYPES).
 * ------------------------------------------------------------------------- */
import type { ColumnMeta, PipelineInput, SqlTemplate, TableConfig, TableMeta } from "../types/domain";

/** RFC_READ_TABLE cannot return these types; "Entire table" leaves them out. */
export const UNREADABLE_TYPES = new Set<string>(["STRG", "RSTR", "SSTR", "GEOM", "LCHR", "LRAW"]);
/** Row-width budget per RFC call, as the extractor's default MAX_BUFFER_WIDTH (the SAP limit is 512). */
export const RFC_BUDGET = 480;
/** From this many RFC calls per key window on, the wizard warns. */
export const WIDE_PASSES = 3;

export const isMasters = (p: Pick<PipelineInput, "module">) => p.module === "Masters";

/** Any filter of the pipeline uses the date window (dateFrom / dateTo). */
export function usesDateWindow(p: Pick<PipelineInput, "tables">): boolean {
  return p.tables.some((t) => t.filters.some((f) => f.param === "dateFrom" || f.param === "dateTo"));
}

/** Columns the extractor reads for "Entire table": every registry field it can read. */
export function readableColumns(meta: TableMeta): ColumnMeta[] {
  return meta.columns.filter((c) => !c.dataType || !UNREADABLE_TYPES.has(c.dataType));
}

/** The columns a table really extracts (all readable ones for "Entire table"). */
export function effectiveColumns(t: TableConfig, meta?: TableMeta): string[] {
  if (t.allColumns && meta) return readableColumns(meta).map((c) => c.name);
  return t.selectedColumns;
}

/** Same as extractor Column.out_width. */
export function outWidth(c: ColumnMeta): number {
  const t = c.dataType ?? "CHAR";
  const n = c.length ?? 255;
  if (t === "DEC" || t === "CURR" || t === "QUAN") return n + Math.floor(n / 3) + 3;
  if (t === "FLTP") return 24;
  const fixed: Record<string, number> = { INT1: 3, INT2: 6, INT4: 11, INT8: 20, DATS: 8, TIMS: 6 };
  return fixed[t] ?? Math.max(n, 1);
}

/** RFC calls per key window, as extractor plan_chunks (keys repeated in every chunk). */
export function rfcPasses(meta: TableMeta, columns: string[], budget = RFC_BUDGET): { passes: number; rowWidth: number } {
  const byName = new Map(meta.columns.map((c) => [c.name, c]));
  const keys = meta.columns.filter((c) => c.isKey);
  const read = [...new Map([...keys, ...columns.map((n) => byName.get(n)).filter((c): c is ColumnMeta => !!c)].map((c) => [c.name, c])).values()];
  const rowWidth = read.reduce((s, c) => s + outWidth(c) + 1, 0);
  if (rowWidth <= budget) return { passes: 1, rowWidth };
  const keyW = keys.reduce((s, c) => s + outWidth(c) + 1, 0);
  if (!keys.length || keyW >= budget) return { passes: Infinity, rowWidth };
  let passes = 0, w = keyW, cur = 0;
  for (const c of read.filter((x) => !x.isKey)) {
    const cw = outWidth(c) + 1;
    if (cur && w + cw > budget) { passes++; w = keyW + cw; cur = 1; } else { w += cw; cur++; }
  }
  if (cur || !passes) passes++;
  return { passes, rowWidth };
}

/* ---------------------------------------------------------------- personal data */
const PERSONAL_TABLES: Record<string, string> = {
  KNA1: "customer names, addresses, phone and tax numbers",
  LFA1: "vendor names, addresses, phone and tax numbers",
  KNBK: "customer bank accounts",
  LFBK: "vendor bank accounts",
  KNVK: "contact persons",
  ADRC: "addresses",
  ADRP: "names of persons",
  ADR2: "phone numbers",
  ADR3: "fax numbers",
  ADR6: "e-mail addresses",
  BUT000: "business partner names and birth dates",
  BUT0BK: "business partner bank accounts",
  BNKA: "bank master data",
  USR02: "SAP user logon data (password hashes)",
  USR21: "SAP user to person assignment",
};
const PERSONAL_FIELDS: Record<string, string> = {
  BANKN: "bank account", BANKL: "bank key", IBAN: "IBAN", BKREF: "bank reference", KOINH: "account holder",
  STCD1: "tax number", STCD2: "tax number", STCD3: "tax number", STCD4: "tax number", STCD5: "tax number", STCEG: "VAT number",
  TELF1: "phone", TELF2: "phone", TELFX: "fax", TELBX: "telebox", TEL_NUMBER: "phone", FAX_NUMBER: "fax",
  SMTP_ADDR: "e-mail", GBDAT: "birth date", PERID: "personal ID", NACHN: "surname", VORNA: "first name",
  NAME_LAST: "surname", NAME_FIRST: "first name", BIRTHDT: "birth date", BCODE: "password hash", PASSCODE: "password hash",
  PWDSALTEDHASH: "password hash",
};

export interface PersonalData { tableNote?: string; fields: string[] }

/** Personal data in a table (by table, HR infotypes PAnnnn, or by the columns it extracts). */
export function personalData(sapTable: string, columns: string[]): PersonalData | null {
  const tableNote = PERSONAL_TABLES[sapTable] ?? (/^PA\d{4}$/.test(sapTable) ? "HR infotype data about employees" : undefined);
  const fields = columns.filter((c) => PERSONAL_FIELDS[c]);
  if (!tableNote && !fields.length) return null;
  return { tableNote, fields };
}

export function personalFieldLabel(c: string): string { return PERSONAL_FIELDS[c] ?? c; }

/* ------------------------------------------------------------------ report templates
 * Mirror of table_rules.template_issues (Python). Warnings only: the transformation check is the real gate,
 * and a table may come from another pipeline of the same client. */

/** Staging column name of an SAP field (as the extractor writes it). */
export const stagingName = (sapField: string) => sapField.toLowerCase().replace(/[/-]/g, "_");

/** SAP fields the template reads from one table, in metadata order (CTE columns and aliases dropped). */
export function templateColumns(tt: { columns: string[] }, meta?: TableMeta): string[] {
  const wanted = new Set(tt.columns.map((c) => c.toLowerCase()));
  return (meta?.columns ?? []).filter((c) => wanted.has(stagingName(c.name))).map((c) => c.name);
}

export interface TemplateIssue { level: "warning" | "info"; step: number; message: string; table?: string; hint?: string }

export function templateIssues(p: PipelineInput, tpl: SqlTemplate | null | undefined, metadata: Record<string, TableMeta | undefined>): TemplateIssue[] {
  if (!tpl) return [];
  const out: TemplateIssue[] = [];
  const name = tpl.report || tpl.name || "The template";
  const system = p.source.systemType;
  if (system && tpl.systems.length && !tpl.systems.includes(system)) {
    out.push({ level: "warning", step: 2, message: `“${name}” is written for ${tpl.systems.join(" and ")}, not ${system}.`,
      hint: "Pick the other source system, or another report in step 1." });
    return out;
  }
  const tables = new Map(p.tables.map((t) => [t.sapTable, t]));
  for (const tt of tpl.tables) {
    const t = tables.get(tt.name);
    if (!t) {
      out.push({ level: "warning", step: 4, message: `“${name}” reads ${tt.name}, which this pipeline does not extract.`,
        hint: "Add it here, unless another pipeline of this client already extracts it." });
      continue;
    }
    const meta = metadata[tt.name];
    if (tt.star && !t.allColumns)
      out.push({ level: "info", step: 4, table: tt.name, message: `“${name}” reads every column of ${tt.name} (SELECT *).`,
        hint: "Switch the table to “Entire table” so new SAP fields reach the report too." });
    if (t.allColumns || !meta) continue;
    const sel = new Set(t.selectedColumns);
    const missing = templateColumns(tt, meta).filter((c) => !sel.has(c));
    if (missing.length)
      out.push({ level: "warning", step: 4, table: tt.name,
        message: `“${name}” uses ${missing.length} column${missing.length > 1 ? "s" : ""} of ${tt.name} that ${missing.length > 1 ? "are" : "is"} not selected: ${missing.join(", ")}.`,
        hint: "The report step will fail on missing columns. Tick them again, or use Entire table." });
  }
  for (const f of tpl.pipelineFilters ?? []) {
    const t = tables.get(f.table);
    if (!t) continue;
    const want = [...f.values].sort();
    const has = t.filters.some((x) => x.field === f.field && JSON.stringify([...(x.values ?? [])].sort()) === JSON.stringify(want));
    if (!has)
      out.push({ level: "warning", step: 5, table: f.table,
        message: `${f.table}: “${name}” expects ${f.field} ${want.length === 1 ? `= ${want[0]}` : `in ${want.join(", ")}`}.`, hint: f.reason || undefined });
  }
  return out;
}

/* ---------------------------------------------------------------- incremental (changed documents)
 * Mirrors table_rules.py (key_family, table_role, load_issues) and the extractor's key_family. */
const SAP_NAME = /^[A-Z0-9_/]{1,30}$/;
const isDateParam = (f: { param?: string | null }) => f.param === "dateFrom" || f.param === "dateTo";

export const isIncremental = (p: Pick<PipelineInput, "load">) => p.load?.mode === "incremental";

export function orderedTables(p: Pick<PipelineInput, "tables">): TableConfig[] {
  return [...p.tables].sort((a, b) => a.extractionOrder - b.extractionOrder);
}

/** The first table and every table key-chained to it (replaced document by document), and the (table, field)
 *  pairs that carry the document key itself. */
export function keyFamily(p: Pick<PipelineInput, "tables" | "load">): { family: Set<string>; docFields: Set<string> } {
  const tables = orderedTables(p);
  if (!tables.length) return { family: new Set(), docFields: new Set() };
  const anchor = tables[0].sapTable;
  const key = (p.load?.documentKey ?? "").toUpperCase();
  const family = new Set([anchor]);
  const docFields = new Set([`${anchor}.${key}`]);
  for (const t of tables.slice(1)) {
    const d = t.dependsOn;
    if (d && family.has(d.parentTable)) {
      family.add(t.sapTable);
      if (docFields.has(`${d.parentTable}.${d.parentField}`)) docFields.add(`${t.sapTable}.${d.childField}`);
    }
  }
  return { family, docFields };
}

export type TableRole = "anchor" | "document" | "related" | "full";

/** anchor | document (rows replaced per changed document) | related (rows of the values the changed documents use,
 *  e.g. their customers) | full (not key-chained: reloaded on every run). */
export function tableRole(p: Pick<PipelineInput, "tables" | "load">, sapTable: string): TableRole {
  const tables = orderedTables(p);
  if (!tables.length) return "full";
  if (tables[0].sapTable === sapTable) return "anchor";
  const { family, docFields } = keyFamily(p);
  if (!family.has(sapTable)) return "full";
  return [...docFields].some((x) => x.startsWith(`${sapTable}.`)) ? "document" : "related";
}

export const TABLE_ROLE_TEXT: Record<TableRole, string> = {
  anchor: "Changed documents are read here and replaced by the document key",
  document: "Rows of the changed documents are replaced",
  related: "Rows used by the changed documents are refreshed (e.g. their customers, materials)",
  full: "Not key-chained to the first table: reloaded in full on every run",
};

export interface LoadIssue { level: "error" | "warning" | "info"; step: 5; message: string; table?: string; field?: string; hint?: string }

export function loadIssues(p: PipelineInput, metadata: Record<string, TableMeta | undefined>): LoadIssue[] {
  const out: LoadIssue[] = [];
  if (!isIncremental(p)) return out;
  const tables = orderedTables(p);
  if (!tables.length) return out;
  const load = p.load!;
  const add = (level: LoadIssue["level"], message: string, o: { table?: string; field?: string; hint?: string } = {}) =>
    out.push({ level, step: 5, message, table: o.table, field: o.field, hint: o.hint });
  const anchor = tables[0];
  const aMeta = metadata[anchor.sapTable];
  const key = (load.documentKey ?? "").toUpperCase();
  if (!key) add("error", `Choose the document key of ${anchor.sapTable} (e.g. VBELN).`, { field: "documentKey", hint: "Changed documents are found by this key and replaced in staging." });
  else if (aMeta && !aMeta.columns.some((c) => c.name === key)) add("error", `${key} is not a field of ${anchor.sapTable}.`, { field: "documentKey" });
  else if (aMeta && !effectiveColumns(anchor, aMeta).includes(key)) add("error", `The document key ${key} must be a selected column of ${anchor.sapTable}.`, { field: "documentKey", hint: "Tick it in step 4." });
  if (!load.signals.length)
    add("error", "Add at least one change signal (for example created on / changed on of the first table).", { field: "signals", hint: "“Suggest signals” fills in the usual ones for the first table." });
  for (const s of load.signals) {
    const tbl = (s.table ?? "").toUpperCase(), df = (s.dateField ?? "").toUpperCase(), kf = (s.keyField ?? "").toUpperCase();
    const name = `${tbl || "?"}.${df || "?"}`;
    if (!(SAP_NAME.test(tbl) && SAP_NAME.test(df) && SAP_NAME.test(kf))) { add("error", `Change signal ${name}: table, date field and key field are required.`, { field: "signals" }); continue; }
    const meta = metadata[tbl];
    if (!meta) {
      if (s.optional) add("info", `Change signal ${name}: ${tbl} is not in the metadata registry; it is skipped when it cannot be read.`, { field: "signals" });
      else add("warning", `Change signal ${name}: ${tbl} is not in the metadata registry, so the run will fail.`, { field: "signals", hint: `Add ${tbl} to SAP_TABLES and rerun the metadata script, or mark the signal optional.` });
      continue;
    }
    const cols = new Map(meta.columns.map((c) => [c.name, c]));
    for (const f of [df, kf]) if (!cols.has(f)) add(s.optional ? "warning" : "error", `Change signal ${name}: ${f} is not a field of ${tbl}.`, { field: "signals" });
    const dc = cols.get(df);
    if (dc && dc.dataType !== "DATS") add("warning", `Change signal ${name}: ${df} is ${dc.dataType}, not a date (DATS).`, { field: "signals", hint: "The signal compares it with a date YYYYMMDD." });
    for (const c of s.conditions ?? []) if (c.field && !cols.has(c.field.toUpperCase())) add("error", `Change signal ${name}: condition field ${c.field} is not a field of ${tbl}.`, { field: "signals" });
  }
  const lb = load.lookbackDays, mx = load.maxDocuments;
  if (!Number.isInteger(lb) || lb < 0 || lb > 365) add("error", "Lookback must be 0–365 days.", { field: "lookbackDays" });
  else if (lb === 0) add("warning", "A lookback of 0 days misses changes made after the last run on the same day.", { field: "lookbackDays", hint: "Two days is a safe default; re-read documents are replaced, never duplicated." });
  if (!Number.isInteger(mx) || mx < 1) add("error", "The document limit must be a positive number.", { field: "maxDocuments" });
  const { family } = keyFamily(p);
  for (const t of tables) {
    if (t.loadType === "incremental")
      add("error", `${t.sapTable}: per-table incremental settings cannot be combined with the pipeline's incremental load.`, { table: t.sapTable, hint: "Set the table back to a full load." });
    if (t.sapTable !== anchor.sapTable && t.filters.some(isDateParam))
      add("error", `${t.sapTable}: only the first table may filter by the date window in an incremental pipeline.`, { table: t.sapTable, hint: "Remove the date filter, or chain the table by key." });
    if (!family.has(t.sapTable))
      add("info", `${t.sapTable} is not key-chained to ${anchor.sapTable}: it is reloaded in full on every run.`, { table: t.sapTable });
  }
  if (!anchor.filters.some(isDateParam))
    add("info", `${anchor.sapTable} has no date filter: the first (full) load reads every document in scope.`, { field: "load" });
  if ((p.target.loadProcedure ?? "").trim())
    add("warning", "The load procedure is called after every incremental run, when staging holds all documents with the changed ones replaced.", { field: "load", hint: "Make sure the procedure rebuilds (or deletes and re-inserts by document) instead of appending." });
  return out;
}
