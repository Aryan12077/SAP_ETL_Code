/* Helpers shared by the transformation pages. */
import type { ApiService } from "../api/types";
import type { Pipeline, PipelineInput, SqlCheck, TableMeta } from "../types/domain";
import { clonePipeline, newTableConfig } from "../state/wizard";

export function pipelineToInput(p: Pipeline): PipelineInput {
  const { id: _i, status: _s, version: _v, createdAt: _c, updatedAt: _u, lastExecution: _l, ...input } = p as Pipeline & Record<string, unknown>;
  return clonePipeline(input) as PipelineInput;
}

const stagingName = (sapName: string) => sapName.toLowerCase().replace(/[/-]/g, "_");

/** Add the SAP tables a transformation needs (and columns it misses) to the pipeline. Tables are read on their own
 *  (no parent chaining), with the key fields plus the columns the SQL uses. Returns what was added. */
export async function addMissingToPipeline(api: ApiService, pipelineId: string, check: SqlCheck) {
  const pl = await api.getPipeline(pipelineId);
  const input = pipelineToInput(pl);
  const added: string[] = [];
  const extended: string[] = [];
  const failed: string[] = [];
  for (const t of check.tables) {
    if (t.status !== "missing" && t.status !== "missing_columns") continue;
    let meta: TableMeta;
    try { meta = await api.getTableMetadata(pl.source.connectionId, t.sapTable); }
    catch { failed.push(t.sapTable); continue; }
    const byStaging = new Map(meta.columns.map((c) => [stagingName(c.name), c.name]));
    const wanted = (t.status === "missing" ? t.columnsNeeded : t.columnsMissing).map((c) => byStaging.get(c)).filter((c): c is string => !!c);
    const own = input.tables.find((x) => x.sapTable === t.sapTable);
    if (own) {
      own.selectedColumns = meta.columns.map((c) => c.name).filter((n) => own.selectedColumns.includes(n) || wanted.includes(n));
      extended.push(t.sapTable);
    } else if (t.status === "missing") {
      const cfg = newTableConfig(input, meta);
      const keys = meta.columns.filter((c) => c.isKey && c.dataType !== "CLNT").map((c) => c.name);
      if (wanted.length) cfg.selectedColumns = meta.columns.map((c) => c.name).filter((n) => keys.includes(n) || wanted.includes(n));
      cfg.dependsOn = null;          // read the whole table; the SQL does the joining
      input.tables.push(cfg);
      added.push(t.sapTable);
    }
  }
  if (added.length || extended.length) await api.updatePipeline(pipelineId, input, { activate: pl.status === "active" });
  return { added, extended, failed, pipelineName: pl.name };
}

export const MODULE_ORDER = ["Masters", "Sales", "Purchase", "Inventory", "Finance", "Production", "Maintenance", "HR", "Other"];

/** A table name for the report built from a step name. */
export function tableFromName(name: string) {
  const t = name.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60);
  return /^[a-z_]/.test(t) ? t : `report_${t}`;
}
