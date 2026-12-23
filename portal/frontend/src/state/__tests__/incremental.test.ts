import { describe, expect, it } from "vitest";
import type { PipelineInput, TableConfig, TableMeta } from "../../types/domain";
import { emptyPipeline } from "../wizard";
import { keyFamily, loadIssues, tableRole } from "../tableRules";
import { validatePipelineInput } from "../validation";
import { suggestIncremental } from "../../lib/incrementalPresets";

const T = (sapTable: string, order: number, cols: string[], dep?: [string, string, string], filters: TableConfig["filters"] = []): TableConfig => ({
  sapTable, description: "", metadataSource: "registry", selectedColumns: cols, extractionOrder: order,
  dependsOn: dep ? { parentTable: dep[0], parentField: dep[1], childField: dep[2] } : null, filters, loadType: "full",
  full: { mode: "truncate_reload" }, incremental: null, frequency: "pipeline", targetTable: `stg_sap_va05_${sapTable.toLowerCase()}`,
});
const M = (name: string, cols: [string, string, boolean?][]): TableMeta => ({
  name, description: "", metadataSource: "registry", columns: cols.map(([n, t, k], i) => ({ name: n, position: i + 1, description: "", dataType: t as never, length: 10, decimals: 0, isKey: !!k })),
} as unknown as TableMeta);

function va05(): PipelineInput {
  const p = emptyPipeline("cl");
  p.tables = [
    T("VBAK", 1, ["VBELN", "AUDAT", "KUNNR"], undefined, [{ id: "f", field: "AUDAT", operator: "BETWEEN", param: "dateFrom" }]),
    T("VBAP", 2, ["VBELN", "POSNR", "MATNR"], ["VBAK", "VBELN", "VBELN"]),
    T("VBEP", 3, ["VBELN", "POSNR"], ["VBAP", "VBELN", "VBELN"]),
    T("KNA1", 4, ["KUNNR"], ["VBAK", "KUNNR", "KUNNR"]),
    T("T001L", 5, ["WERKS"]),
  ];
  p.load = { mode: "incremental", ...suggestIncremental("VBAK"), lookbackDays: 2, maxDocuments: 1000 } as never;
  return p;
}
const meta = {
  VBAK: M("VBAK", [["MANDT", "CLNT", true], ["VBELN", "CHAR", true], ["AUDAT", "DATS"], ["ERDAT", "DATS"], ["AEDAT", "DATS"], ["KUNNR", "CHAR"]]),
  CDHDR: M("CDHDR", [["OBJECTCLAS", "CHAR", true], ["OBJECTID", "CHAR", true], ["UDATE", "DATS"]]),
};

describe("incremental load (changed documents)", () => {
  it("assigns table roles like the extractor's key family", () => {
    const p = va05();
    expect([...keyFamily(p).family].sort()).toEqual(["KNA1", "VBAK", "VBAP", "VBEP"]);
    expect(p.tables.map((t) => tableRole(p, t.sapTable))).toEqual(["anchor", "document", "document", "related", "full"]);
  });

  it("presets and generic suggestion", () => {
    const s = suggestIncremental("VBAK");
    expect(s.documentKey).toBe("VBELN");
    expect(s.signals.find((x) => x.table === "CDHDR")?.conditions[0]).toMatchObject({ field: "OBJECTCLAS", values: ["VERKBELEG"] });
    const g = suggestIncremental("ZORDERS", M("ZORDERS", [["MANDT", "CLNT", true], ["ZID", "CHAR", true], ["ERDAT", "DATS"], ["AEDAT", "DATS"]]));
    expect(g.documentKey).toBe("ZID");
    expect(g.signals.map((x) => x.dateField)).toEqual(["ERDAT", "AEDAT"]);
  });

  it("validates the configuration (same rules as table_rules.load_issues)", () => {
    const p = va05();
    const msgs = (q: PipelineInput) => loadIssues(q, meta).map((i) => `${i.level}: ${i.message}`);
    expect(msgs(p).filter((m) => m.startsWith("error"))).toEqual([]);
    expect(msgs(p)).toContain("info: T001L is not key-chained to VBAK: it is reloaded in full on every run.");
    const bad = va05();
    bad.load!.documentKey = "";
    bad.load!.signals = [];
    bad.load!.lookbackDays = 0;
    bad.tables[1].filters.push({ id: "g", field: "ERDAT", operator: "GE", param: "dateFrom" });
    const m = msgs(bad);
    expect(m.some((x) => x.startsWith("error: Choose the document key"))).toBe(true);
    expect(m.some((x) => x.startsWith("error: Add at least one change signal"))).toBe(true);
    expect(m.some((x) => x.startsWith("error: VBAP: only the first table"))).toBe(true);
    // the key must be extracted
    const nk = va05();
    nk.tables[0].selectedColumns = ["AUDAT"];
    expect(msgs(nk)).toContain("error: The document key VBELN must be a selected column of VBAK.");
    // full pipelines get no load issues and validation still runs
    const full = va05();
    full.load!.mode = "full";
    expect(loadIssues(full, meta)).toEqual([]);
    expect(validatePipelineInput(p, { capabilities: null, metadata: meta, sapConnections: [], pgConnections: [], otherPipelineNames: [], template: null } as never)
      .issues.some((i) => i.step === 5 && i.field === "signals")).toBe(true);
  });
});
