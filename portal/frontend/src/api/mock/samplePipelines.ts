/* Sample pipeline definitions used by the mock API.
 * COOIS mirrors Claude outputs/02_coois_configuration.sql (8 tables, 53 columns,
 * HANA COOIS_Production_Orders_New.py v1.1). */
import type { PipelineInput, TableConfig, TableFilter } from "../../types/domain";
import { buildTargetTableName } from "../../lib/naming";

let fid = 0;
const f = (field: string, operator: TableFilter["operator"], v: Partial<TableFilter>): TableFilter => ({
  id: `f${++fid}`, field, operator, ...v,
});

function table(
  order: number, sapTable: string, description: string, cols: string[],
  dependsOn: TableConfig["dependsOn"], filters: TableFilter[], prefix: string,
): TableConfig {
  return {
    sapTable, description, metadataSource: "demo", selectedColumns: cols, extractionOrder: order,
    dependsOn, filters, loadType: "full", full: { mode: "truncate_reload" }, incremental: null,
    frequency: "pipeline",
    targetTable: buildTargetTableName("stg_sap_{prefix}_{table}", { prefix, table: sapTable, system: "hana" }),
  };
}

export function cooisPipeline(clientId: string, sourceId: string, targetId: string): PipelineInput {
  const P = "coois";
  return {
    clientId,
    name: "COOIS Production Orders (HANA)",
    module: "Production & Maintenance",
    tcode: "COOIS",
    description: "Production order information system: order header, scheduling, items, status and texts for the BI production dashboards.",
    source: { connectionId: sourceId, systemType: "HANA" },
    target: { connectionId: targetId, schema: "sap_stg_hana", tableNamePattern: "stg_sap_{prefix}_{table}", prefix: P, loadProcedure: "prc_load_sap_coois_operations_v2" },
    selection: { unitType: "plant", units: ["1102"], dateFrom: "2026-10-01", dateTo: "2026-10-31", language: "E", periodSplit: "fortnight" },
    schedule: { frequency: "manual", time: "02:00" },
    tables: [
      table(1, "AUFK", "Order Master", ["AUFNR", "AUART", "AUTYP", "WERKS", "ERDAT", "KTEXT", "OBJNR", "LOEKZ", "PRCTR", "KOSTL"], null, [
        f("WERKS", "IN", { param: "units" }),
        f("AUTYP", "IN", { values: ["10"] }),
        f("ERDAT", "GE", { param: "dateFrom" }),
        f("ERDAT", "LE", { param: "dateTo" }),
        f("LOEKZ", "EQ", { values: [""] }),
      ], P),
      table(2, "AFKO", "Order Header Scheduling Data", ["AUFNR", "GSTRP", "GLTRP", "GSTRS", "GLTRS", "GSTRI", "GLTRI", "GAMNG", "GMEIN", "FEVOR", "PLGRP"],
        { parentTable: "AUFK", parentField: "AUFNR", childField: "AUFNR" }, [], P),
      table(3, "AFPO", "Order Item (Material & Quantities)", ["AUFNR", "POSNR", "MATNR", "PSMNG", "WEMNG", "MEINS", "DWERK", "LGORT", "VERID", "LTRMP", "LTRMI", "ELIKZ"],
        { parentTable: "AUFK", parentField: "AUFNR", childField: "AUFNR" }, [], P),
      table(4, "MAKT", "Material Descriptions", ["MATNR", "SPRAS", "MAKTX"],
        { parentTable: "AFPO", parentField: "MATNR", childField: "MATNR" }, [f("SPRAS", "EQ", { param: "language" })], P),
      table(5, "JEST", "Order Status (Active)", ["OBJNR", "STAT", "INACT"],
        { parentTable: "AUFK", parentField: "OBJNR", childField: "OBJNR" }, [f("INACT", "EQ", { values: [""] })], P),
      table(6, "TJ02T", "System Status Texts", ["ISTAT", "SPRAS", "TXT04", "TXT30"],
        { parentTable: "JEST", parentField: "STAT", childField: "ISTAT" }, [f("SPRAS", "EQ", { param: "language" })], P),
      table(7, "CEPCT", "Profit Centre Texts", ["SPRAS", "PRCTR", "DATBI", "KOKRS", "KTEXT", "LTEXT", "MCTXT"],
        { parentTable: "AUFK", parentField: "PRCTR", childField: "PRCTR" }, [f("SPRAS", "EQ", { param: "language" })], P),
      table(8, "T003P", "Order Type Texts", ["SPRAS", "AUART", "TXT"],
        { parentTable: "AUFK", parentField: "AUART", childField: "AUART" }, [f("SPRAS", "EQ", { param: "language" })], P),
    ],
  };
}

/** Draft that uses an incremental AUFK load — shows how planned features are flagged. */
export function iw39DraftPipeline(clientId: string, sourceId: string, targetId: string): PipelineInput {
  const P = "iw39";
  const aufk = table(1, "AUFK", "Order Master", ["AUFNR", "AUART", "AUTYP", "WERKS", "ERDAT", "AEDAT", "KTEXT", "OBJNR", "LOEKZ"], null, [
    f("WERKS", "IN", { param: "units" }),
    f("AUTYP", "IN", { values: ["30"] }),
  ], P);
  aufk.loadType = "incremental";
  aufk.incremental = {
    watermarkColumn: "ERDAT", watermarkType: "date", lookbackDays: 7, initialExtractionDate: "2025-01-01",
    condition: "GE", mergeStrategy: "upsert", primaryKey: ["AUFNR"], deleteHandling: "ignore",
  };
  return {
    clientId,
    name: "IW39 Maintenance Orders (HANA)",
    module: "Production & Maintenance",
    tcode: "IW39",
    description: "Draft: incremental order master with upsert. Waiting for incremental support in the backend.",
    source: { connectionId: sourceId, systemType: "HANA" },
    target: { connectionId: targetId, schema: "sap_stg_hana", tableNamePattern: "stg_sap_{prefix}_{table}", prefix: P, loadProcedure: "prc_load_sap_iw39_v2" },
    selection: { unitType: "plant", units: ["1101", "1102"], dateFrom: "2025-01-01", dateTo: "2026-11-30", language: "E", periodSplit: "fortnight" },
    schedule: { frequency: "manual", time: "03:00" },
    tables: [
      aufk,
      table(2, "AFIH", "Maintenance order header", ["AUFNR", "EQUNR", "ILOAN", "IWERK", "INGPR", "PRIOK", "ILART", "QMNUM"],
        { parentTable: "AUFK", parentField: "AUFNR", childField: "AUFNR" }, [], P),
      table(3, "JEST", "Order Status (Active)", ["OBJNR", "STAT", "INACT"],
        { parentTable: "AUFK", parentField: "OBJNR", childField: "OBJNR" }, [f("INACT", "EQ", { values: [""] })], P),
    ],
  };
}
