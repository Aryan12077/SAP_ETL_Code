/* Pipeline draft model + pure helpers used by the Create Pipeline wizard. */
import type {
  FunctionalModule, IncrementalConfig, PipelineInput, PipelineLoad, TableConfig, TableDependency, TableMeta,
} from "../types/domain";
import { buildTargetTableName, DEFAULT_TABLE_PATTERN, prefixFromTcode } from "../lib/naming";
import { assessTableForIncremental } from "./watermark";

export function emptyPipeline(clientId = ""): PipelineInput {
  const today = new Date().toISOString().slice(0, 10);
  const monthStart = `${today.slice(0, 8)}01`;
  return {
    clientId,
    name: "",
    module: "Production & Maintenance",
    tcode: "",
    description: "",
    source: { connectionId: "", systemType: "HANA" },
    target: { connectionId: "", schema: "sap_stg_hana", tableNamePattern: DEFAULT_TABLE_PATTERN, prefix: "", loadProcedure: "" },
    selection: { unitType: "plant", units: [], dateFrom: monthStart, dateTo: today, language: "E", periodSplit: "fortnight" },
    schedule: { frequency: "manual", time: "02:00", weekday: 0, dayOfMonth: 1, paused: false },
    load: fullLoad(),
    tables: [],
  };
}

export function fullLoad(): PipelineLoad {
  return { mode: "full", documentKey: "", lookbackDays: 2, maxDocuments: 100000, signals: [] };
}

/** Known report → module hints (from the existing PICFARE scripts). */
export const TCODE_HINTS: { tcode: string; module: FunctionalModule; label: string; unitType: "company_code" | "plant" }[] = [
  { tcode: "VA05", module: "Sales", label: "List of sales orders", unitType: "company_code" },
  { tcode: "VF05N", module: "Sales", label: "List of billing documents", unitType: "company_code" },
  { tcode: "ME2M", module: "Purchase", label: "Purchase orders by material", unitType: "company_code" },
  { tcode: "ME5A", module: "Purchase", label: "Purchase requisitions", unitType: "company_code" },
  { tcode: "MB52", module: "Inventory", label: "Warehouse stocks", unitType: "plant" },
  { tcode: "MB51", module: "Inventory", label: "Material document list", unitType: "plant" },
  { tcode: "MB5B", module: "Inventory", label: "Stock on posting date", unitType: "plant" },
  { tcode: "FBL1N", module: "Finance", label: "Vendor line items", unitType: "company_code" },
  { tcode: "FBL3N", module: "Finance", label: "G/L line items", unitType: "company_code" },
  { tcode: "FBL5N", module: "Finance", label: "Customer line items", unitType: "company_code" },
  { tcode: "COOIS", module: "Production & Maintenance", label: "Production order information system", unitType: "plant" },
  { tcode: "MCP1", module: "Production & Maintenance", label: "Operation analysis", unitType: "plant" },
  { tcode: "IW29", module: "Production & Maintenance", label: "Display notifications", unitType: "plant" },
  { tcode: "IW38", module: "Production & Maintenance", label: "Change PM orders", unitType: "plant" },
  { tcode: "IW39", module: "Production & Maintenance", label: "Display PM orders", unitType: "plant" },
  { tcode: "IH08", module: "Production & Maintenance", label: "Equipment register", unitType: "plant" },
];

export function targetNameFor(p: PipelineInput, sapTable: string): string {
  return buildTargetTableName(p.target.tableNamePattern, {
    prefix: p.target.prefix || "x", table: sapTable, system: p.source.systemType.toLowerCase(),
  });
}

export function retargetAll(p: PipelineInput): void {
  for (const t of p.tables) t.targetTable = targetNameFor(p, t.sapTable);
}

const SKIP_JOIN = new Set(["MANDT", "RCLNT", "SPRAS", "LANGU"]);

/** Suggest a key-chain parent: an earlier table that has a selected field matching one of this table's keys. */
export function suggestDependency(p: PipelineInput, meta: TableMeta): TableDependency | null {
  const keys = meta.columns.filter((c) => c.isKey && !SKIP_JOIN.has(c.name)).map((c) => c.name);
  for (const k of keys) {
    for (const parent of p.tables) {
      if (parent.sapTable === meta.name) continue;
      if (parent.selectedColumns.includes(k)) return { parentTable: parent.sapTable, parentField: k, childField: k };
      // TJ02T.ISTAT ← JEST.STAT style mapping
      if (k === "ISTAT" && parent.selectedColumns.includes("STAT")) return { parentTable: parent.sapTable, parentField: "STAT", childField: "ISTAT" };
    }
  }
  return null;
}

export function defaultIncremental(meta: TableMeta, p: PipelineInput): IncrementalConfig {
  const a = assessTableForIncremental(meta);
  const best = a.candidates[0];
  return {
    watermarkColumn: best?.column ?? "",
    watermarkType: best?.inferredType ?? "date",
    lookbackDays: 7,
    initialExtractionDate: p.selection.dateFrom,
    condition: "GE",
    mergeStrategy: "upsert",
    primaryKey: meta.columns.filter((c) => c.isKey && c.dataType !== "CLNT").map((c) => c.name),
    deleteHandling: "ignore",
  };
}

export function newTableConfig(p: PipelineInput, meta: TableMeta): TableConfig {
  const usable = meta.columns.filter((c) => c.dataType !== "CLNT");
  const keys = usable.filter((c) => c.isKey).map((c) => c.name);
  const selected = usable.length <= 30 ? usable.map((c) => c.name) : keys.length ? keys : usable.slice(0, 10).map((c) => c.name);
  const order = p.tables.length + 1;
  return {
    sapTable: meta.name,
    description: meta.description,
    metadataSource: meta.metadataSource,
    selectedColumns: selected,
    extractionOrder: order,
    dependsOn: order === 1 ? null : suggestDependency(p, meta),
    filters: [],
    loadType: "full",
    full: { mode: "truncate_reload" },
    incremental: null,
    frequency: "pipeline",
    targetTable: targetNameFor(p, meta.name),
  };
}

export function renumber(p: PipelineInput): void {
  p.tables.forEach((t, i) => { t.extractionOrder = i + 1; });
  const names = new Set(p.tables.map((t) => t.sapTable));
  for (const t of p.tables) {
    if (t.dependsOn && !names.has(t.dependsOn.parentTable)) t.dependsOn = null;
  }
}

/** Staging prefix: from the T-code when there is one, otherwise from the pipeline name (the T-code is optional). */
export function suggestPrefix(tcode: string, name = "") {
  const base = tcode || name.split(/[\s(]/).filter(Boolean).slice(0, 3).join("_");
  return base ? prefixFromTcode(base) : "";
}

export function clonePipeline<T>(x: T): T {
  return typeof structuredClone === "function" ? structuredClone(x) : JSON.parse(JSON.stringify(x));
}
