/* ---------------------------------------------------------------------------
 * Watermark suitability rules.
 *
 * Purely metadata-driven (DD03L type, length, domain, field description).
 * The backend repeats the same checks; this copy gives instant feedback.
 * ------------------------------------------------------------------------- */
import type { ColumnMeta, TableMeta, WatermarkType } from "../types/domain";

export type Suitability = "good" | "caution" | "unsuitable";

export interface WatermarkAssessment {
  column: string;
  suitability: Suitability;
  inferredType: WatermarkType | null;
  reasons: string[];
}

const CREATION_NAMES = new Set(["ERDAT", "ERSDA", "CPUDT", "AUDAT", "BEDAT", "QMDAT", "BLDAT"]);
const CHANGE_NAMES = new Set(["AEDAT", "LAEDA", "UPDDT", "AEDTM", "CHANGED_ON", "LAST_CHANGED_AT"]);
const POSTING_NAMES = new Set(["BUDAT"]);
const TIMESTAMP_DOMAINS = new Set(["TZNTSTMPS", "TZNTSTMPL", "TIMESTAMP", "TIMESTAMPL"]);

function looksLikeTimestamp(c: ColumnMeta): boolean {
  if (c.dataType === "UTCL") return true;
  if (c.domain && TIMESTAMP_DOMAINS.has(c.domain)) return true;
  if (c.dataType === "DEC" && (c.length === 15 || c.length === 21) && /TSTMP|TIMESTAMP|TMSTMP/.test(c.name)) return true;
  return false;
}

/** The watermark type the column would be compared as, or null if it cannot be one. */
export function inferWatermarkType(c: ColumnMeta): WatermarkType | null {
  if (!c.dataType) return null;
  if (looksLikeTimestamp(c)) return "timestamp";
  if (c.dataType === "DATS") return "date";
  if (["INT4", "INT8"].includes(c.dataType)) return "numeric";
  // short NUMC/DEC fields (periods, item numbers, change counters like JEST-CHGNR) are not globally increasing
  if ((c.dataType === "NUMC" || (c.dataType === "DEC" && (c.decimals ?? 0) === 0)) && (c.length ?? 0) >= 8) return "numeric";
  return null;
}

export function assessWatermark(c: ColumnMeta): WatermarkAssessment {
  const reasons: string[] = [];
  const inferredType = inferWatermarkType(c);
  const desc = c.description.toLowerCase();

  if (!c.dataType) {
    return {
      column: c.name, suitability: "unsuitable", inferredType: null,
      reasons: ["No data-type metadata for this column, so it cannot be validated as a watermark."],
    };
  }
  if (c.dataType === "TIMS") {
    return {
      column: c.name, suitability: "unsuitable", inferredType: null,
      reasons: ["A time-of-day field (TIMS) repeats every day, so on its own it cannot order changes."],
    };
  }
  if (!inferredType) {
    return {
      column: c.name, suitability: "unsuitable", inferredType: null,
      reasons: [`${c.dataType} fields are not ordered by time and cannot be compared as a watermark.`],
    };
  }

  let suitability: Suitability = "good";

  if (inferredType === "timestamp") {
    reasons.push("UTC timestamp: the most precise watermark available.");
  } else if (inferredType === "date") {
    const isCreation = CREATION_NAMES.has(c.name) || /created|entered|record was created/.test(desc);
    const isChange = CHANGE_NAMES.has(c.name) || /change|last update|updated/.test(desc);
    const isPosting = POSTING_NAMES.has(c.name) || /posting date/.test(desc);
    if (isCreation && !/change/.test(desc)) {
      suitability = "caution";
      reasons.push(
        "Creation date: captures new records only. Changes to existing records are missed unless they fall inside the lookback window.",
      );
    } else if (isChange) {
      reasons.push("Change date: captures new and changed records.");
      if (c.name === "AEDAT" && !/change/.test(desc)) reasons.push("Check the field text: in some tables (e.g. EKKO) AEDAT means 'created on'.");
    } else if (isPosting) {
      suitability = "caution";
      reasons.push("Posting date: back-dated postings fall before the watermark. Use a lookback that covers your period-close window.");
    } else {
      suitability = "caution";
      reasons.push("Business date: confirm with the functional team that new and changed records always move this date forward.");
    }
    reasons.push("Date granularity: same-day changes are re-read on every run, so keep a lookback of at least 1 day and an upsert key.");
  } else {
    suitability = "caution";
    reasons.push(
      "Numeric watermark: works only for ever-increasing numbers (e.g. document numbers). It captures inserts, not updates, and buffered number ranges can be non-sequential.",
    );
  }

  if (c.isKey && inferredType === "date") {
    suitability = "caution";
    reasons.push("This date is part of the primary key (validity period), so it usually describes validity rather than when a change happened.");
  }

  return { column: c.name, suitability, inferredType, reasons };
}

export interface TableIncrementalAssessment {
  supported: boolean;
  candidates: WatermarkAssessment[];
  /** reasons incremental is not available or not recommended */
  notes: string[];
  recommendFull: boolean;
}

export function assessTableForIncremental(meta: Pick<TableMeta, "name" | "description" | "columns" | "metadataSource">): TableIncrementalAssessment {
  const notes: string[] = [];
  const assessments = meta.columns.map(assessWatermark);
  const candidates = assessments
    .filter((a) => a.suitability !== "unsuitable")
    .sort((a, b) => rank(a) - rank(b));

  const typed = meta.columns.some((c) => c.dataType);
  if (!typed) {
    notes.push(
      "Column types are not available for this table (catalogue-only metadata). Load live metadata from DD03L before configuring an incremental load.",
    );
    return { supported: false, candidates: [], notes, recommendFull: true };
  }
  if (candidates.length === 0) {
    notes.push(
      `${meta.name} has no date, timestamp or increasing numeric field, so changed rows cannot be identified. Use a full load, or drive it from a parent table's keys.`,
    );
  }
  const looksLikeText = /text|description|names?$/i.test(meta.description) || /T$/.test(meta.name);
  const keyCount = meta.columns.filter((c) => c.isKey).length;
  const recommendFull = candidates.length === 0 || (looksLikeText && keyCount <= 4);
  if (looksLikeText && candidates.length > 0) {
    notes.push("Text and customising tables are usually small; a full reload is simpler and always consistent.");
  }
  return { supported: candidates.length > 0, candidates, notes, recommendFull };
}

function rank(a: WatermarkAssessment): number {
  const base = a.suitability === "good" ? 0 : 10;
  const t = a.inferredType === "timestamp" ? 0 : a.inferredType === "date" ? 1 : 2;
  return base + t;
}

/** Whether a declared watermark type is compatible with the column metadata. */
export function watermarkTypeMatches(c: ColumnMeta, declared: WatermarkType): boolean {
  const inferred = inferWatermarkType(c);
  if (!inferred) return false;
  if (declared === inferred) return true;
  // a DEC(15) timestamp can also be compared numerically
  return declared === "numeric" && inferred === "timestamp";
}
