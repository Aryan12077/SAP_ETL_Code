/* Reports for the pipeline wizard: the SQL templates grouped per report (one entry for the ECC and the
 * S/4HANA version of FBL3N), filtered by module, and how a template pre-fills a pipeline's tables. */
import type { FunctionalModule, PipelineInput, SapSystemType, SqlTemplate, TableConfig, TableMeta } from "../types/domain";
import { newTableConfig, renumber, TCODE_HINTS } from "../state/wizard";
import { readableColumns, templateColumns } from "../state/tableRules";

export interface Report {
  /** stored in the pipeline (template "report" name; a custom template's own name) */
  key: string;
  name: string;
  module: FunctionalModule | null;
  tcode: string;
  description: string;
  kind: "predefined" | "custom";
  /** custom: whose template */
  ownerName?: string | null;
  /** the template per source system */
  bySystem: Partial<Record<SapSystemType, SqlTemplate>>;
}

/** Template modules (Production, Maintenance, …) → the wizard's functional modules. */
export function pipelineModule(m: string): FunctionalModule | null {
  if (m === "Production" || m === "Maintenance") return "Production & Maintenance";
  return (["Sales", "Purchase", "Inventory", "Finance", "HR", "Masters"] as const).find((x) => x === m) ?? null;
}

export const SYSTEM_LABEL: Record<SapSystemType, string> = { ECC: "ECC", HANA: "S/4HANA" };

export function buildReports(templates: SqlTemplate[], clientId?: string): Report[] {
  const map = new Map<string, Report>();
  for (const t of templates) {
    if (t.kind === "custom" && clientId && t.clientId && t.clientId !== clientId) continue;
    const key = t.kind === "custom" ? t.name : (t.report || t.name);
    const id = `${t.kind}:${key}`;
    let r = map.get(id);
    if (!r) {
      r = { key, name: key, module: pipelineModule(t.module), tcode: t.tcode ?? "", description: t.description,
        kind: t.kind, ownerName: t.ownerName, bySystem: {} };
      map.set(id, r);
    }
    for (const s of t.systems) if (!r.bySystem[s]) r.bySystem[s] = t;
  }
  return [...map.values()].sort((a, b) => a.name.localeCompare(b.name));
}

export const reportSystems = (r: Report) => (Object.keys(r.bySystem) as SapSystemType[]).sort();

export function findReport(reports: Report[], key: string | undefined, preferCustom = false): Report | undefined {
  if (!key) return undefined;
  const hits = reports.filter((r) => r.key === key);
  return hits.find((r) => (r.kind === "custom") === preferCustom) ?? hits[0];
}

/** The template a pipeline uses: its own templateId if still visible, else the report's template for the system. */
export function templateFor(p: Pick<PipelineInput, "report" | "templateId" | "source">, reports: Report[], templates: SqlTemplate[]): SqlTemplate | null {
  if (!p.report) return null;
  const own = p.templateId ? templates.find((t) => t.id === p.templateId) : undefined;
  if (own && own.systems.includes(p.source.systemType)) return own;
  const r = findReport(reports, p.report, own?.kind === "custom");
  return r?.bySystem[p.source.systemType] ?? null;
}

/** A pipeline name from the report: "Customer master" → customer_master_pipeline. */
export function pipelineNameFor(r: Report) {
  const slug = r.name.toLowerCase().replace(/&/g, "and").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60);
  return `${slug}_pipeline`;
}

/** Choosing a report in step 1: label, T-code, module and organisational unit follow it. */
export function applyReport(d: PipelineInput, r: Report | null) {
  d.report = r?.key ?? "";
  d.templateId = r ? r.bySystem[d.source.systemType]?.id ?? null : null;
  if (!r) return;
  d.tcode = r.tcode;
  if (r.module) d.module = r.module;
  const hint = TCODE_HINTS.find((x) => x.tcode === r.tcode);
  if (d.module === "Masters") { if (!d.selection.units.length) d.selection.unitType = "none"; d.selection.periodSplit = "none"; }
  else if (hint) d.selection.unitType = hint.unitType;
}

export interface ApplyResult { added: string[]; notInRegistry: string[]; filters: string[]; chained: string[] }

/** Organisational-unit field of the pipeline's unit type. */
export const unitField = (u: PipelineInput["selection"]["unitType"]) => (u === "company_code" ? "BUKRS" : u === "plant" ? "WERKS" : null);

/** The unit field a table actually has: sales documents carry the billing company code as BUKRS_VF, not BUKRS. */
const UNIT_FIELD_ALTERNATIVES: Record<string, string[]> = { BUKRS: ["BUKRS", "BUKRS_VF"], WERKS: ["WERKS"] };
export function unitFieldOf(meta: TableMeta | undefined, u: PipelineInput["selection"]["unitType"]): string | null {
  const f = unitField(u);
  if (!f || !meta) return null;
  return (UNIT_FIELD_ALTERNATIVES[f] ?? [f]).find((n) => meta.columns.some((c) => c.name === n)) ?? null;
}

const NO_CHAIN_KEYS = new Set(["MANDT", "RCLNT", "SPRAS", "LANGU"]);

/** Known document flows where the key name alone points to the wrong parent: a delivery (LIPS.VBELN) is not
 *  a sales order number although both fields are called VBELN. The child is read only through these links. */
export const CHAIN_HINTS: Record<string, { parentTable: string; parentField: string; childField: string }[]> = {
  VBFA: [{ parentTable: "VBAK", parentField: "VBELN", childField: "VBELV" }],
  LIKP: [{ parentTable: "VBFA", parentField: "VBELN", childField: "VBELN" }],
  LIPS: [{ parentTable: "VBFA", parentField: "VBELN", childField: "VBELN" }, { parentTable: "LIKP", parentField: "VBELN", childField: "VBELN" },
    { parentTable: "VBAK", parentField: "VBELN", childField: "VGBEL" }],
  VBRK: [{ parentTable: "VBFA", parentField: "VBELN", childField: "VBELN" }],
  VBRP: [{ parentTable: "VBFA", parentField: "VBELN", childField: "VBELN" }, { parentTable: "VBRK", parentField: "VBELN", childField: "VBELN" },
    { parentTable: "VBAK", parentField: "VBELN", childField: "AUBEL" }],
};

const businessKeys = (meta: TableMeta) => meta.columns.filter((c) => c.isKey && !NO_CHAIN_KEYS.has(c.name)).map((c) => c.name);

/** How `child` can be restricted to the keys of `parent`: a known document-flow link, else its first business
 *  key field that the parent reads. */
export function chainVia(child: TableConfig, childMeta: TableMeta, parent: TableConfig): TableConfig["dependsOn"] {
  if (parent.sapTable === child.sapTable) return null;
  const hints = CHAIN_HINTS[child.sapTable];
  if (hints) {
    const h = hints.find((x) => x.parentTable === parent.sapTable && parent.selectedColumns.includes(x.parentField)
      && childMeta.columns.some((c) => c.name === x.childField));
    return h ? { ...h } : null;
  }
  const k = businessKeys(childMeta)[0];
  if (!k) return null;
  if (parent.selectedColumns.includes(k)) return { parentTable: parent.sapTable, parentField: k, childField: k };
  if (k === "ISTAT" && parent.selectedColumns.includes("STAT")) return { parentTable: parent.sapTable, parentField: "STAT", childField: "ISTAT" };
  return null;
}

/** The parent a table should be chained to among the tables already placed. With document-flow hints the
 *  preferred parent wins: a hinted parent that is in the pipeline but not placed yet makes the child wait. */
function chainFor(c: TableConfig, placed: TableConfig[], all: TableConfig[], metas: Record<string, TableMeta>): TableConfig["dependsOn"] {
  const hints = CHAIN_HINTS[c.sapTable];
  if (!hints) return placed.map((p) => chainVia(c, metas[c.sapTable], p)).find(Boolean) ?? null;
  for (const h of hints) {
    const p = placed.find((x) => x.sapTable === h.parentTable);
    if (p) { const v = chainVia(c, metas[c.sapTable], p); if (v) return v; }
    else if (all.some((x) => x.sapTable === h.parentTable)) return null;   // wait for the preferred parent
  }
  return null;
}

/** Replace the pipeline's tables with what the template reads: only the columns its SQL uses (plus the key),
 *  the whole table for SELECT *, its pipeline filters, and key chains, so a child table is read only for the
 *  keys of its parent (JEST only for the orders' OBJNR, not every status in SAP — reading all of JEST ran SAP
 *  out of memory). Root tables get the organisational-unit filter (BUKRS/WERKS) when the table has the field. */
export function applyTemplateTables(d: PipelineInput, tpl: SqlTemplate, metas: Record<string, TableMeta>): ApplyResult {
  const res: ApplyResult = { added: [], notInRegistry: [], filters: [], chained: [] };
  const fid = () => `f_${Math.random().toString(36).slice(2, 8)}`;
  const cfgs: TableConfig[] = [];
  d.tables = [];
  for (const tt of tpl.tables) {
    const meta = metas[tt.name];
    if (!meta) { res.notInRegistry.push(tt.name); continue; }
    const cfg: TableConfig = newTableConfig(d, meta);
    cfg.dependsOn = null;
    if (tt.star) {
      cfg.allColumns = true;
      cfg.selectedColumns = readableColumns(meta).map((c) => c.name);
    } else {
      const want = new Set(templateColumns(tt, meta));
      const keys = meta.columns.filter((c) => c.isKey && c.dataType !== "CLNT").map((c) => c.name);
      if (want.size) cfg.selectedColumns = meta.columns.map((c) => c.name).filter((n) => want.has(n) || keys.includes(n));
    }
    for (const f of tpl.pipelineFilters ?? []) {
      if (f.table !== tt.name) continue;
      cfg.filters.push({ id: fid(), field: f.field, operator: f.operator, values: [...f.values] });
      res.filters.push(`${f.table}.${f.field}`);
    }
    cfgs.push(cfg);
  }

  // order: roots first (pipeline filters, then the unit field, then tables others can chain to), children after
  const ufOf = (t: TableConfig) => unitFieldOf(metas[t.sapTable], d.selection.unitType);
  const fans = (t: TableConfig) => cfgs.filter((c) => c !== t && chainVia(c, metas[c.sapTable], t)).length;
  // header tables (one business key, e.g. VBAK.VBELN) before their item/partner tables (VBELN+POSNR+PARVW)
  const header = (t: TableConfig) => Math.max(0, 10 - businessKeys(metas[t.sapTable]).length);
  const score = (t: TableConfig) => (t.filters.length ? 100 : 0) + (ufOf(t) ? 50 : 0) + fans(t) * 10 + header(t);
  const rest = [...cfgs];
  const placed: TableConfig[] = [];
  while (rest.length) {
    let progressed = false;
    for (const c of [...rest]) {
      const via = chainFor(c, placed, cfgs, metas);
      if (via && !c.filters.length) {       // a table with its own filters stays a root
        c.dependsOn = via; placed.push(c); rest.splice(rest.indexOf(c), 1); progressed = true;
        res.chained.push(`${c.sapTable} ← ${via.parentTable}.${via.parentField}`);
      }
    }
    if (!progressed) {
      const root = [...rest].sort((a, b) => score(b) - score(a) || cfgs.indexOf(a) - cfgs.indexOf(b))[0];
      const uf = ufOf(root);
      if (uf && !root.filters.some((f) => f.field === uf)) {
        if (!root.selectedColumns.includes(uf)) root.selectedColumns.push(uf);
        root.filters.push({ id: fid(), field: uf, operator: "IN", param: "units" });
        res.filters.push(`${root.sapTable}.${uf} (${d.selection.unitType === "plant" ? "plants" : "company codes"})`);
      }
      placed.push(root); rest.splice(rest.indexOf(root), 1);
    }
  }
  d.tables = placed;
  res.added = placed.map((t) => t.sapTable);
  renumber(d);
  return res;
}
