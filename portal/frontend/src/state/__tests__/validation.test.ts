import { describe, expect, it } from "vitest";
import { assessTableForIncremental, assessWatermark } from "../watermark";
import { validatePipelineInput } from "../validation";
import { parseDemoColumns } from "../../api/mock/ddic";
import { capabilitiesFor } from "../../api/mock/mockService";
import { cooisPipeline, iw39DraftPipeline } from "../../api/mock/samplePipelines";
import type { PgConnection, SapConnection, TableMeta } from "../../types/domain";

const meta = (t: string): TableMeta => ({
  name: t, description: t, module: null, systems: ["HANA"], catalogued: true, metadataSource: "demo",
  columns: parseDemoColumns(t, "HANA")!,
});
const col = (t: string, c: string) => meta(t).columns.find((x) => x.name === c)!;

const sap: SapConnection = { id: "s", clientId: "c", name: "s", systemType: "HANA", connectorType: "RFC_ASHOST", params: {}, user: "u", hasPassword: true,
  lastTest: { ok: true, message: "", testedAt: "" }, createdAt: "", updatedAt: "" };
const pg: PgConnection = { id: "p", clientId: "c", name: "p", host: "h", port: 5432, database: "d", defaultSchema: "sap_stg_hana", user: "u", sslMode: "require", hasPassword: true, createdAt: "", updatedAt: "" };

function ctx(profile: "current" | "future") {
  const tables = ["AUFK", "AFKO", "AFPO", "MAKT", "JEST", "TJ02T", "CEPCT", "T003P", "AFIH"];
  return {
    capabilities: capabilitiesFor(profile),
    metadata: Object.fromEntries(tables.map((t) => [t, meta(t)])),
    sapConnections: [sap], pgConnections: [pg], otherPipelineNames: [],
  };
}

describe("watermark rules", () => {
  it("rates a change date as good and a creation date as caution", () => {
    expect(assessWatermark(col("MARA", "LAEDA")).suitability).toBe("good");
    expect(assessWatermark(col("AUFK", "ERDAT")).suitability).toBe("caution");
  });
  it("treats EKKO-AEDAT (created on) as a creation date", () => {
    const a = assessWatermark(col("EKKO", "AEDAT"));
    expect(a.suitability).toBe("caution");
  });
  it("detects the ACDOCA UTC timestamp", () => {
    const a = assessWatermark(col("ACDOCA", "TIMESTAMP"));
    expect(a.inferredType).toBe("timestamp");
    expect(a.suitability).toBe("good");
  });
  it("rejects time-only and character fields", () => {
    expect(assessWatermark(col("VBAK", "ERZET")).suitability).toBe("unsuitable");
    expect(assessWatermark(col("AUFK", "KTEXT")).suitability).toBe("unsuitable");
  });
  it("reports JEST as not incremental-capable on its own", () => {
    // CHGNR is a 3-digit per-object counter, not a watermark
    expect(assessTableForIncremental(meta("JEST")).supported).toBe(false);
    expect(assessTableForIncremental(meta("TJ02T")).supported).toBe(false);
  });
});

describe("pipeline validation", () => {
  it("accepts the COOIS sample and allows activation with today's backend", () => {
    const r = validatePipelineInput(cooisPipeline("c", "s", "p"), ctx("current"));
    expect(r.issues.filter((i) => i.level === "error")).toEqual([]);
    expect(r.activatable).toBe(true);
  });
  it("lets the incremental IW39 draft validate but blocks activation until the backend supports it", () => {
    const cur = validatePipelineInput(iw39DraftPipeline("c", "s", "p"), ctx("current"));
    expect(cur.valid).toBe(true);
    expect(cur.activatable).toBe(false);
    const fut = validatePipelineInput(iw39DraftPipeline("c", "s", "p"), ctx("future"));
    expect(fut.activatable).toBe(true);
    expect(fut.issues.some((i) => i.level === "warning" && /Creation date/.test(i.message))).toBe(true);
  });
  it("rejects a watermark that is not selected or has the wrong type", () => {
    const p = iw39DraftPipeline("c", "s", "p");
    p.tables[0].incremental!.watermarkColumn = "KTEXT";
    let r = validatePipelineInput(p, ctx("future"));
    expect(r.issues.some((i) => i.level === "error" && /cannot be used as a watermark/.test(i.message))).toBe(true);
    p.tables[0].incremental!.watermarkColumn = "IDAT2"; // exists, not selected
    r = validatePipelineInput(p, ctx("future"));
    expect(r.issues.some((i) => /must also be a selected column/.test(i.message))).toBe(true);
    p.tables[0].incremental!.watermarkColumn = "ERDAT";
    p.tables[0].incremental!.watermarkType = "timestamp";
    r = validatePipelineInput(p, ctx("future"));
    expect(r.issues.some((i) => /cannot be compared as a timestamp/.test(i.message))).toBe(true);
  });
  it("requires a key for upsert and parents before children", () => {
    const p = iw39DraftPipeline("c", "s", "p");
    p.tables[0].incremental!.primaryKey = [];
    p.tables[1].extractionOrder = 0;
    const r = validatePipelineInput(p, ctx("future"));
    expect(r.issues.some((i) => /needs a primary key/.test(i.message))).toBe(true);
    expect(r.issues.some((i) => /must be extracted before/.test(i.message))).toBe(true);
  });
  it("catches duplicate and invalid target table names", () => {
    const p = cooisPipeline("c", "s", "p");
    p.tables[1].targetTable = p.tables[0].targetTable;
    p.tables[2].targetTable = "Bad-Name";
    const r = validatePipelineInput(p, ctx("current"));
    expect(r.issues.some((i) => /is also used by/.test(i.message))).toBe(true);
    expect(r.issues.some((i) => /not a valid PostgreSQL identifier/.test(i.message))).toBe(true);
  });
});
