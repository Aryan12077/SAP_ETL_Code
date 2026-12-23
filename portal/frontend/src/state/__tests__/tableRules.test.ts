import { describe, expect, it } from "vitest";
import { validatePipelineInput } from "../validation";
import { effectiveColumns, personalData, rfcPasses } from "../tableRules";
import type { ColumnMeta, PipelineInput, TableConfig, TableMeta } from "../../types/domain";

// Same fixtures and expectations as backend tests/test_table_rules.py, so wizard and server agree.
const col = (name: string, dataType: ColumnMeta["dataType"] = "CHAR", length = 10, isKey = false): ColumnMeta =>
  ({ name, position: 0, description: "", dataType, length, decimals: 0, isKey });
const tm = (name: string, columns: ColumnMeta[]): TableMeta =>
  ({ name, description: name, module: null, systems: ["HANA"], catalogued: true, metadataSource: "registry", columns });

const KNA1 = tm("KNA1", [col("MANDT", "CLNT", 3, true), col("KUNNR", "CHAR", 10, true), col("NAME1", "CHAR", 35),
  col("ORT01", "CHAR", 35), col("STCD1", "CHAR", 16), col("TELF1", "CHAR", 16), col("ZZNOTES", "STRG", 0)]);
const WIDE = tm("ZWIDE", [col("MANDT", "CLNT", 3, true), col("ID", "CHAR", 10, true),
  ...Array.from({ length: 40 }, (_, i) => col(`F${String(i).padStart(3, "0")}`, "CHAR", 60))]);

const table = (sapTable: string, selectedColumns: string[], extra: Partial<TableConfig> = {}): TableConfig => ({
  sapTable, description: "", metadataSource: "registry", selectedColumns, extractionOrder: 1, dependsOn: null, filters: [],
  loadType: "full", full: { mode: "truncate_reload" }, incremental: null, frequency: "pipeline",
  targetTable: `stg_sap_md_${sapTable.toLowerCase()}`, ...extra,
});
const pipeline = (module: PipelineInput["module"], tables: TableConfig[]): PipelineInput => ({
  clientId: "c", name: "p", module, tcode: "", description: "",
  source: { connectionId: "", systemType: "HANA" },
  target: { connectionId: "", schema: "sap_stg_hana", tableNamePattern: "stg_sap_{prefix}_{table}", prefix: "md", loadProcedure: "" },
  selection: { unitType: "none", units: [], dateFrom: "2026-12-01", dateTo: "2026-11-01", language: "E", periodSplit: "fortnight" },
  schedule: { frequency: "manual", time: "02:00" }, tables,
});
const run = (p: PipelineInput, metadata: Record<string, TableMeta>) =>
  validatePipelineInput(p, { capabilities: null, metadata, sapConnections: [], pgConnections: [], otherPipelineNames: [] }).issues;

describe("Masters pipelines", () => {
  it("have no date window and no 'anchor without filters' warning", () => {
    const tabs = [table("KNA1", ["KUNNR", "NAME1"]), table("ZWIDE", ["ID", "F000"], { extractionOrder: 2 })];
    const m = run(pipeline("Masters", tabs), { KNA1, ZWIDE: WIDE });
    expect(m.some((i) => i.message.includes("Anchor table has no filters"))).toBe(false);
    expect(m.some((i) => i.message.includes("'date from' is after 'date to'"))).toBe(false);
    expect(m.some((i) => i.level === "info" && i.message.includes("period split does not apply"))).toBe(true);
    const other = run(pipeline("Sales", tabs), { KNA1, ZWIDE: WIDE });
    expect(other.some((i) => i.level === "warning" && i.message.includes("Anchor table has no filters"))).toBe(true);
    tabs[0].filters = [{ id: "f", field: "NAME1", operator: "GE", param: "dateFrom" }];
    const m2 = run(pipeline("Masters", tabs), { KNA1, ZWIDE: WIDE });
    expect(m2.some((i) => i.level === "error" && i.message.includes("'date from' is after 'date to'"))).toBe(true);
  });
});

describe("Entire table", () => {
  it("extracts every readable column and needs no saved list", () => {
    const t = table("KNA1", [], { allColumns: true });
    expect(effectiveColumns(t, KNA1)).toEqual(["MANDT", "KUNNR", "NAME1", "ORT01", "STCD1", "TELF1"]);
    const iss = run(pipeline("Masters", [t]), { KNA1 });
    expect(iss.some((i) => i.message.includes("Select at least one column"))).toBe(false);
    expect(iss.find((i) => i.message.startsWith("Entire table"))?.message).toContain("1 long-text / string field(s)");
    t.selectedColumns = ["KUNNR", "GONE"];
    expect(run(pipeline("Masters", [t]), { KNA1 }).some((i) => i.message.includes("not found in metadata"))).toBe(false);
  });
});

describe("warnings", () => {
  it("flags wide tables like the extractor plans them", () => {
    const { passes, rowWidth } = rfcPasses(WIDE, WIDE.columns.map((c) => c.name));
    expect(rowWidth).toBeGreaterThan(2000);
    expect(passes).toBeGreaterThanOrEqual(5);
    const w = run(pipeline("Masters", [table("ZWIDE", [], { allColumns: true })]), { ZWIDE: WIDE }).find((i) => i.message.startsWith("Wide table"));
    expect(w?.level).toBe("warning");
    expect(w?.message).toContain(`${passes} passes`);
    expect(run(pipeline("Masters", [table("ZWIDE", ["ID", "F000"])]), { ZWIDE: WIDE }).some((i) => i.message.startsWith("Wide table"))).toBe(false);
  });
  it("flags personal data by table and by field", () => {
    const pd = run(pipeline("Masters", [table("KNA1", ["KUNNR", "NAME1", "STCD1"])]), { KNA1 }).find((i) => i.message.startsWith("Personal data"));
    expect(pd?.level).toBe("warning");
    expect(pd?.message).toContain("customer names");
    expect(pd?.message).toContain("STCD1 (tax number)");
    expect(personalData("PA0008", [])?.tableNote).toBe("HR infotype data about employees");
    expect(personalData("T001", ["BUKRS"])).toBeNull();
    expect(personalData("ZCUST", ["IBAN"])?.fields).toEqual(["IBAN"]);
  });
});
