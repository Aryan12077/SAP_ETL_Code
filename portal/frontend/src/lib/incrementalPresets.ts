/* Change signals per document type: how SAP shows that a document was created or changed.
   Taken from HANA/(1) SALES/*_Incremental.py and the incremental-load guideline. The wizard offers them for the
   pipeline's first table; anything else gets a generic suggestion from that table's own date fields. */
import type { ChangeSignal, TableMeta } from "../types/domain";

type Seed = Omit<ChangeSignal, "id" | "optional" | "conditions"> & { optional?: boolean; conditions?: [string, "EQ" | "NE" | "IN", string[]][] };

interface Preset { documentKey: string; title: string; signals: Seed[] }

export const INCREMENTAL_PRESETS: Record<string, Preset> = {
  VBAK: {
    documentKey: "VBELN", title: "Sales orders (VA05)",
    signals: [
      { table: "VBAK", dateField: "ERDAT", keyField: "VBELN", label: "Orders created" },
      { table: "VBAK", dateField: "AEDAT", keyField: "VBELN", label: "Orders changed" },
      { table: "VBAP", dateField: "ERDAT", keyField: "VBELN", label: "Items added", optional: true },
      { table: "VBAP", dateField: "AEDAT", keyField: "VBELN", label: "Items changed", optional: true },
      { table: "VBFA", dateField: "ERDAT", keyField: "VBELV", label: "Deliveries / invoices / returns created" },
      { table: "LIPS", dateField: "AEDAT", keyField: "VGBEL", label: "Delivery items changed", optional: true },
      { table: "CDHDR", dateField: "UDATE", keyField: "OBJECTID", label: "Change log (e.g. items deleted)", optional: true,
        conditions: [["OBJECTCLAS", "EQ", ["VERKBELEG"]]] },
    ],
  },
  VBRK: {
    documentKey: "VBELN", title: "Billing documents (VF05N)",
    signals: [
      { table: "VBRK", dateField: "ERDAT", keyField: "VBELN", label: "Billing documents created" },
      { table: "VBRK", dateField: "AEDAT", keyField: "VBELN", label: "Billing documents changed" },
      { table: "VBRK", dateField: "ERDAT", keyField: "SFAKN", label: "Invoices cancelled",
        conditions: [["SFAKN", "NE", [""]]] },
      { table: "BKPF", dateField: "CPUDT", keyField: "AWKEY", label: "Released to accounting", optional: true,
        conditions: [["AWTYP", "EQ", ["VBRK"]]] },
    ],
  },
  LIKP: {
    documentKey: "VBELN", title: "Deliveries",
    signals: [
      { table: "LIKP", dateField: "ERDAT", keyField: "VBELN", label: "Deliveries created" },
      { table: "LIKP", dateField: "AEDAT", keyField: "VBELN", label: "Deliveries changed" },
      { table: "LIPS", dateField: "AEDAT", keyField: "VBELN", label: "Delivery items changed", optional: true },
      { table: "CDHDR", dateField: "UDATE", keyField: "OBJECTID", label: "Change log", optional: true,
        conditions: [["OBJECTCLAS", "EQ", ["LIEFERUNG"]]] },
    ],
  },
  EKKO: {
    documentKey: "EBELN", title: "Purchase orders (ME2M)",
    signals: [
      { table: "EKKO", dateField: "AEDAT", keyField: "EBELN", label: "Orders created" },
      { table: "EKPO", dateField: "AEDAT", keyField: "EBELN", label: "Items changed", optional: true },
      { table: "EKBE", dateField: "CPUDT", keyField: "EBELN", label: "Goods receipts / invoices posted" },
      { table: "CDHDR", dateField: "UDATE", keyField: "OBJECTID", label: "Change log", optional: true,
        conditions: [["OBJECTCLAS", "EQ", ["EINKBELEG"]]] },
    ],
  },
  EBAN: {
    documentKey: "BANFN", title: "Purchase requisitions",
    signals: [
      { table: "EBAN", dateField: "BADAT", keyField: "BANFN", label: "Requisitions requested" },
      { table: "EBAN", dateField: "ERDAT", keyField: "BANFN", label: "Requisitions changed" },
      { table: "CDHDR", dateField: "UDATE", keyField: "OBJECTID", label: "Change log", optional: true,
        conditions: [["OBJECTCLAS", "EQ", ["BANF"]]] },
    ],
  },
  AUFK: {
    documentKey: "AUFNR", title: "Production / maintenance orders",
    signals: [
      { table: "AUFK", dateField: "ERDAT", keyField: "AUFNR", label: "Orders created" },
      { table: "AUFK", dateField: "AEDAT", keyField: "AUFNR", label: "Orders changed" },
      { table: "AFRU", dateField: "ERSDA", keyField: "AUFNR", label: "Confirmations entered", optional: true },
    ],
  },
  QMEL: {
    documentKey: "QMNUM", title: "Notifications",
    signals: [
      { table: "QMEL", dateField: "ERDAT", keyField: "QMNUM", label: "Notifications created" },
      { table: "QMEL", dateField: "AEDAT", keyField: "QMNUM", label: "Notifications changed" },
    ],
  },
};

const CREATED = ["ERDAT", "ERSDA", "CPUDT", "BADAT", "BEDAT", "QMDAT"];
const CHANGED = ["AEDAT", "LAEDA", "UPDDT", "AEDTM"];
const CLIENT = new Set(["MANDT", "CLIENT", "RCLNT", "MANDANT"]);

let seq = 0;
export const signalId = () => `sg_${Date.now().toString(36)}${(seq++).toString(36)}`;

function toSignal(s: Seed): ChangeSignal {
  return {
    id: signalId(), table: s.table, dateField: s.dateField, keyField: s.keyField, label: s.label, optional: !!s.optional,
    conditions: (s.conditions ?? []).map(([field, operator, values]) => ({ id: signalId(), field, operator, values })),
  };
}

/** Document key and signals for a pipeline whose first table is `anchor`. */
export function suggestIncremental(anchor: string, meta?: TableMeta): { documentKey: string; signals: ChangeSignal[]; title: string } {
  const preset = INCREMENTAL_PRESETS[anchor];
  if (preset) return { documentKey: preset.documentKey, signals: preset.signals.map(toSignal), title: preset.title };
  const keys = (meta?.columns ?? []).filter((c) => c.isKey && !CLIENT.has(c.name)).map((c) => c.name);
  const documentKey = keys[0] ?? "";
  const dats = new Set((meta?.columns ?? []).filter((c) => c.dataType === "DATS").map((c) => c.name));
  const signals: ChangeSignal[] = [];
  const created = CREATED.find((f) => dats.has(f));
  const changed = CHANGED.find((f) => dats.has(f));
  if (created && documentKey) signals.push(toSignal({ table: anchor, dateField: created, keyField: documentKey, label: "Created" }));
  if (changed && documentKey) signals.push(toSignal({ table: anchor, dateField: changed, keyField: documentKey, label: "Changed" }));
  return { documentKey, signals, title: `${anchor} (generic: its own created / changed dates)` };
}
