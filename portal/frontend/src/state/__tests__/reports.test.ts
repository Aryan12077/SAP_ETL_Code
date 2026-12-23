import { describe, expect, it } from "vitest";
import { templateColumns, templateIssues } from "../tableRules";
import { applyReport, applyTemplateTables, buildReports, pipelineModule, pipelineNameFor, templateFor } from "../../lib/reports";
import { emptyPipeline } from "../wizard";
import type { ColumnMeta, PipelineInput, SqlTemplate, TableConfig, TableMeta } from "../../types/domain";
import shipped from "../../api/mock/sqlTemplates.json";

// Same fixtures and expectations as backend tests/test_report_templates.py.
const col = (name: string, dataType: ColumnMeta["dataType"] = "CHAR", length = 10, isKey = false): ColumnMeta =>
  ({ name, position: 0, description: "", dataType, length, decimals: 0, isKey });
const tm = (name: string, columns: ColumnMeta[]): TableMeta =>
  ({ name, description: name, module: null, systems: ["HANA"], catalogued: true, metadataSource: "registry", columns });
const KNA1 = tm("KNA1", [col("MANDT", "CLNT", 3, true), col("KUNNR", "CHAR", 10, true), col("NAME1", "CHAR", 35), col("LAND1", "CHAR", 3), col("/BIC/ZX", "CHAR", 3)]);
const AUFK = tm("AUFK", [col("MANDT", "CLNT", 3, true), col("AUFNR", "CHAR", 12, true), col("AUTYP", "NUMC", 2)]);
const TPL = {
  id: "t1", name: "Customer master", report: "Customer master", module: "Masters", systems: ["ECC", "HANA"], tcode: "XD03",
  description: "", grain: "", sql: "", params: [], outputTable: "customer_master", version: 1, kind: "predefined", builtIn: true,
  tables: [{ name: "KNA1", columns: ["kunnr", "name1", "land1", "_bic_zx", "customer_name"], star: false },
    { name: "T005T", columns: ["land1", "landx"], star: false }, { name: "AUFK", columns: ["aufnr"], star: true }],
  pipelineFilters: [{ table: "AUFK", field: "AUTYP", operator: "EQ", values: ["10"], reason: "orders only" }],
} as SqlTemplate;
const table = (sapTable: string, selectedColumns: string[], extra: Partial<TableConfig> = {}): TableConfig => ({
  sapTable, description: "", metadataSource: "registry", selectedColumns, extractionOrder: 1, dependsOn: null, filters: [],
  loadType: "full", full: { mode: "truncate_reload" }, incremental: null, frequency: "pipeline", targetTable: `t_${sapTable}`, ...extra,
});
const withTables = (tables: TableConfig[], system: "ECC" | "HANA" = "HANA"): PipelineInput =>
  ({ ...emptyPipeline("c"), module: "Masters", source: { connectionId: "x", systemType: system }, tables });

describe("template rules (mirror of table_rules.template_issues)", () => {
  it("maps staging names and drops non-fields", () => {
    expect(templateColumns(TPL.tables[0], KNA1)).toEqual(["KUNNR", "NAME1", "LAND1", "/BIC/ZX"]);
  });
  it("warns about missing tables, columns, SELECT * and filters", () => {
    const msgs = templateIssues(withTables([table("KNA1", ["KUNNR", "NAME1"]), table("AUFK", ["AUFNR"])]), TPL, { KNA1, AUFK }).map((i) => i.message).join(" | ");
    expect(msgs).toContain("reads T005T, which this pipeline does not extract");
    expect(msgs).toContain("2 columns of KNA1 that are not selected: LAND1, /BIC/ZX");
    expect(msgs).toContain("every column of AUFK");
    expect(msgs).toContain("AUFK: “Customer master” expects AUTYP = 10");
    const ok = withTables([table("KNA1", ["KUNNR", "NAME1", "LAND1", "/BIC/ZX"]), table("T005T", ["LAND1"]),
      table("AUFK", ["AUFNR"], { allColumns: true, filters: [{ id: "f", field: "AUTYP", operator: "EQ", values: ["10"] }] })]);
    expect(templateIssues(ok, TPL, { KNA1, AUFK })).toEqual([]);
    expect(templateIssues(ok, { ...TPL, systems: ["ECC"] }, { KNA1, AUFK }).map((i) => [i.level, i.step])).toEqual([["warning", 2]]);
  });
});

describe("reports for the wizard", () => {
  const templates = shipped as unknown as SqlTemplate[];
  const reports = buildReports(templates);
  it("groups ECC and S/4HANA versions into one report per module", () => {
    expect(reports.filter((r) => r.kind === "predefined")).toHaveLength(34);
    const fbl3n = reports.find((r) => r.key === "FBL3N – G/L line items")!;
    expect(fbl3n.module).toBe("Finance");
    expect(fbl3n.bySystem.ECC!.id).toBe("tpl_fbl3n_ecc");
    expect(fbl3n.bySystem.HANA!.id).toBe("tpl_fbl3n_hana");
    expect(pipelineModule("Maintenance")).toBe("Production & Maintenance");
    expect(reports.every((r) => r.module)).toBe(true);
  });
  it("applies a report and picks the template of the source system", () => {
    const d = emptyPipeline("c");
    applyReport(d, reports.find((r) => r.key === "Customer master")!);
    expect([d.module, d.tcode, d.selection.unitType, d.selection.periodSplit]).toEqual(["Masters", "XD03", "none", "none"]);
    d.source.systemType = "ECC";
    expect(templateFor(d, reports, templates)!.id).toBe("tpl_customer_master");
    d.report = "ZWEFF – weaving efficiency"; d.templateId = null;
    expect(templateFor(d, reports, templates)).toBeNull();          // S/4HANA only
    expect(pipelineNameFor(reports.find((r) => r.key === "Customer master")!)).toBe("customer_master_pipeline");
  });
  it("fills the tables with the template's columns, the key, SELECT * as Entire table and the pipeline filters", () => {
    const d = withTables([table("MARA", ["MATNR"])]);
    const res = applyTemplateTables(d, TPL, { KNA1, AUFK });
    expect(res).toEqual({ added: ["AUFK", "KNA1"], notInRegistry: ["T005T"], filters: ["AUFK.AUTYP"], chained: [] });
    const kna1 = d.tables.find((t) => t.sapTable === "KNA1")!, aufk = d.tables.find((t) => t.sapTable === "AUFK")!;
    expect(kna1.selectedColumns).toEqual(["KUNNR", "NAME1", "LAND1", "/BIC/ZX"]);
    expect(kna1.dependsOn).toBeNull();
    expect(aufk.allColumns).toBe(true);
    expect(aufk.filters.map((f) => [f.field, f.values])).toEqual([["AUTYP", ["10"]]]);
    expect(d.tables.map((t) => t.extractionOrder)).toEqual([1, 2]);
  });
  it("chains child tables to the keys of their parent and filters the root by the organisational unit", () => {
    // IW38-like: JEST must be read only for the orders' OBJNR, never in full
    const ORD = tm("AUFK", [col("MANDT", "CLNT", 3, true), col("AUFNR", "CHAR", 12, true), col("OBJNR", "CHAR", 22), col("BUKRS", "CHAR", 4)]);
    const JEST = tm("JEST", [col("MANDT", "CLNT", 3, true), col("OBJNR", "CHAR", 22, true), col("STAT", "CHAR", 5, true), col("INACT")]);
    const TJ02T = tm("TJ02T", [col("MANDT", "CLNT", 3, true), col("ISTAT", "CHAR", 5, true), col("SPRAS", "LANG", 1, true), col("TXT04")]);
    const AFIH = tm("AFIH", [col("MANDT", "CLNT", 3, true), col("AUFNR", "CHAR", 12, true), col("EQUNR", "CHAR", 18)]);
    const tpl = { ...TPL, pipelineFilters: [], tables: [
      { name: "JEST", columns: ["objnr", "stat", "inact"], star: false }, { name: "TJ02T", columns: ["istat", "txt04"], star: false },
      { name: "AUFK", columns: ["aufnr", "objnr", "bukrs"], star: false }, { name: "AFIH", columns: ["aufnr", "equnr"], star: false }] } as SqlTemplate;
    const d = withTables([], "ECC");
    d.selection.unitType = "company_code";
    const res = applyTemplateTables(d, tpl, { AUFK: ORD, JEST, TJ02T, AFIH });
    expect(d.tables.map((t) => [t.sapTable, t.dependsOn ? `${t.dependsOn.parentTable}.${t.dependsOn.parentField}` : null]))
      .toEqual([["AUFK", null], ["JEST", "AUFK.OBJNR"], ["TJ02T", "JEST.STAT"], ["AFIH", "AUFK.AUFNR"]]);
    expect(d.tables[0].filters).toEqual([expect.objectContaining({ field: "BUKRS", operator: "IN", param: "units" })]);
    expect(res.chained).toHaveLength(3);
  });
});

describe("VA05 ECC prefill (sales document flow)", () => {
  const k = (n: string) => col(n, "CHAR", 10, true);
  const metas: Record<string, TableMeta> = {
    VBPA: tm("VBPA", [col("MANDT", "CLNT", 3, true), k("VBELN"), k("POSNR"), k("PARVW"), col("KUNNR")]),
    VBAK: tm("VBAK", [col("MANDT", "CLNT", 3, true), k("VBELN"), col("AUDAT"), col("KUNNR"), col("BUKRS_VF")]),
    VBAP: tm("VBAP", [col("MANDT", "CLNT", 3, true), k("VBELN"), k("POSNR"), col("MATNR")]),
    VBEP: tm("VBEP", [col("MANDT", "CLNT", 3, true), k("VBELN"), k("POSNR"), k("ETENR")]),
    VBFA: tm("VBFA", [col("MANDT", "CLNT", 3, true), k("VBELV"), k("POSNV"), k("VBELN"), k("POSNN"), k("VBTYP_N")]),
    LIPS: tm("LIPS", [col("MANDT", "CLNT", 3, true), k("VBELN"), k("POSNR"), col("VGBEL")]),
    KNA1: tm("KNA1", [col("MANDT", "CLNT", 3, true), k("KUNNR"), col("NAME1")]),
    MAKT: tm("MAKT", [col("MANDT", "CLNT", 3, true), k("MATNR"), col("SPRAS", "LANG", 1, true), col("MAKTX")]),
  };
  const tpl = { ...TPL, pipelineFilters: [], tables: [
    { name: "VBPA", columns: ["vbeln", "parvw", "kunnr"], star: false }, { name: "VBAK", columns: ["vbeln", "audat", "kunnr"], star: false },
    { name: "VBEP", columns: ["vbeln", "posnr"], star: false }, { name: "VBAP", columns: ["vbeln", "posnr", "matnr"], star: false },
    { name: "KNA1", columns: ["kunnr", "name1"], star: false }, { name: "VBFA", columns: ["vbelv", "vbeln"], star: false },
    { name: "LIPS", columns: ["vbeln", "posnr"], star: false }, { name: "MAKT", columns: ["matnr", "maktx"], star: false }] } as SqlTemplate;
  it("starts at the header, filters its billing company code and follows the document flow", () => {
    const d = { ...emptyPipeline("c"), module: "Sales", source: { connectionId: "x", systemType: "ECC" } } as PipelineInput;
    d.selection.unitType = "company_code";
    applyTemplateTables(d, tpl, metas);
    const by = Object.fromEntries(d.tables.map((t) => [t.sapTable, t]));
    expect(d.tables[0].sapTable).toBe("VBAK");
    expect(by.VBAK.filters.map((f) => f.field)).toEqual(["BUKRS_VF"]);
    expect(by.VBAK.selectedColumns).toContain("BUKRS_VF");
    expect(d.tables.filter((t) => !t.dependsOn).map((t) => t.sapTable)).toEqual(["VBAK"]);
    expect(by.VBPA.dependsOn).toEqual({ parentTable: "VBAK", parentField: "VBELN", childField: "VBELN" });
    expect(by.VBFA.dependsOn).toEqual({ parentTable: "VBAK", parentField: "VBELN", childField: "VBELV" });
    expect(by.LIPS.dependsOn).toEqual({ parentTable: "VBFA", parentField: "VBELN", childField: "VBELN" });
    expect(by.KNA1.dependsOn?.parentField).toBe("KUNNR");
    expect(by.MAKT.dependsOn).toEqual({ parentTable: "VBAP", parentField: "MATNR", childField: "MATNR" });
  });
});
