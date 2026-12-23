/* ---------------------------------------------------------------------------
 * DEMO data dictionary — a hand-curated subset of DD03L-style metadata used by
 * the mock API so the column selector and watermark validation can be
 * exercised without an SAP system. In live mode the backend reads DD03L/DD04T.
 *
 * Format per column:  NAME:TYPE:LENGTH[.DECIMALS][:K][:DOMAIN]|Description
 * ------------------------------------------------------------------------- */
import type { AbapType, ColumnMeta, FunctionalModule, SapSystemType } from "../../types/domain";

interface DemoTable {
  description: string;
  module: FunctionalModule;
  systems: SapSystemType[];
  cols: string[];
}

const C = "MANDT:CLNT:3:K|Client";

export const DEMO_DDIC: Record<string, DemoTable> = {
  AUFK: {
    description: "Order Master Data", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "AUFNR:CHAR:12:K|Order Number", "AUART:CHAR:4|Order Type", "AUTYP:NUMC:2|Order category",
      "ERNAM:CHAR:12|Entered by", "ERDAT:DATS:8|Created on", "AENAM:CHAR:12|Last changed by",
      "AEDAT:DATS:8|Change date for Order Master", "KTEXT:CHAR:40|Description", "BUKRS:CHAR:4|Company Code",
      "WERKS:CHAR:4|Plant", "KOKRS:CHAR:4|Controlling Area", "WAERS:CUKY:5|Order Currency",
      "OBJNR:CHAR:22|Object number", "LOEKZ:CHAR:1|Deletion flag", "PRCTR:CHAR:10|Profit Center",
      "KOSTL:CHAR:10|Responsible cost center", "IDAT2:DATS:8|Technical completion date",
      "IDAT3:DATS:8|Close date"],
  },
  AFKO: {
    description: "Order header data PP orders", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "AUFNR:CHAR:12:K|Order Number", "GLTRP:DATS:8|Basic finish date", "GSTRP:DATS:8|Basic start date",
      "GSTRS:DATS:8|Scheduled start", "GLTRS:DATS:8|Scheduled finish", "GSTRI:DATS:8|Actual start date",
      "GLTRI:DATS:8|Actual finish date", "GETRI:DATS:8|Confirmed order finish date",
      "GAMNG:QUAN:13.3|Total order quantity", "GMEIN:UNIT:3|Base Unit of Measure",
      "FEVOR:CHAR:3|Production Supervisor", "PLGRP:CHAR:3|Planner group", "DISPO:CHAR:3|MRP controller",
      "PLNBEZ:CHAR:40|Material Number", "AUFPL:NUMC:10|Routing number of operations"],
  },
  AFPO: {
    description: "Order item", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "AUFNR:CHAR:12:K|Order Number", "POSNR:NUMC:4:K|Order item number", "MATNR:CHAR:40|Material Number",
      "PSMNG:QUAN:13.3|Order item quantity", "WEMNG:QUAN:13.3|Quantity of goods received",
      "MEINS:UNIT:3|Base Unit of Measure", "DWERK:CHAR:4|Plant", "LGORT:CHAR:4|Storage location",
      "VERID:CHAR:4|Production Version", "LTRMP:DATS:8|Scheduled finish date",
      "LTRMI:DATS:8|Actual delivery/finish date", "ELIKZ:CHAR:1|Delivery completed", "CHARG:CHAR:10|Batch"],
  },
  MAKT: {
    description: "Material Descriptions", module: "Masters", systems: ["ECC", "HANA"],
    cols: [C, "MATNR:CHAR:40:K|Material Number", "SPRAS:LANG:1:K|Language Key", "MAKTX:CHAR:40|Material description",
      "MAKTG:CHAR:40|Material description (upper case)"],
  },
  JEST: {
    description: "Individual Object Status", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "OBJNR:CHAR:22:K|Object number", "STAT:CHAR:5:K|Object status", "INACT:CHAR:1|Indicator: Status Is Inactive",
      "CHGNR:NUMC:3|Change number"],
  },
  TJ02T: {
    description: "System status texts", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: ["ISTAT:CHAR:5:K|System status", "SPRAS:LANG:1:K|Language Key", "TXT04:CHAR:4|Status (short)",
      "TXT30:CHAR:30|Status text"],
  },
  CEPCT: {
    description: "Texts for Profit Center Master Data", module: "Masters", systems: ["ECC", "HANA"],
    cols: [C, "SPRAS:LANG:1:K|Language Key", "PRCTR:CHAR:10:K|Profit Center", "DATBI:DATS:8:K|Valid To Date",
      "KOKRS:CHAR:4:K|Controlling Area", "KTEXT:CHAR:20|General Name", "LTEXT:CHAR:40|Long Text",
      "MCTXT:CHAR:20|Search term for matchcode search"],
  },
  T003P: {
    description: "Order type texts", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "SPRAS:LANG:1:K|Language Key", "AUART:CHAR:4:K|Order Type", "TXT:CHAR:40|Description"],
  },
  VBAK: {
    description: "Sales Document: Header Data", module: "Sales", systems: ["ECC", "HANA"],
    cols: [C, "VBELN:CHAR:10:K|Sales Document", "ERDAT:DATS:8|Date on which the record was created",
      "ERZET:TIMS:6|Entry time", "ERNAM:CHAR:12|Created by", "AUDAT:DATS:8|Document Date",
      "VBTYP:CHAR:4|SD document category", "AUART:CHAR:4|Sales Document Type", "NETWR:CURR:15.2|Net Value",
      "WAERK:CUKY:5|SD Document Currency", "VKORG:CHAR:4|Sales Organization", "VTWEG:CHAR:2|Distribution Channel",
      "SPART:CHAR:2|Division", "VKGRP:CHAR:3|Sales Group", "KUNNR:CHAR:10|Sold-to party",
      "BSTNK:CHAR:35|Customer Reference", "AEDAT:DATS:8|Changed On", "BUKRS_VF:CHAR:4|Company code to be billed"],
  },
  VBAP: {
    description: "Sales Document: Item Data", module: "Sales", systems: ["ECC", "HANA"],
    cols: [C, "VBELN:CHAR:10:K|Sales Document", "POSNR:NUMC:6:K|Sales Document Item", "MATNR:CHAR:40|Material Number",
      "ARKTX:CHAR:40|Short text for sales order item", "KWMENG:QUAN:15.3|Cumulative Order Quantity",
      "KBMENG:QUAN:15.3|Cumulative confirmed quantity", "VRKME:UNIT:3|Sales unit", "NETWR:CURR:15.2|Net value",
      "WERKS:CHAR:4|Plant", "LGORT:CHAR:4|Storage location", "ERDAT:DATS:8|Date on which the record was created",
      "AEDAT:DATS:8|Changed On"],
  },
  KNA1: {
    description: "General Data in Customer Master", module: "Masters", systems: ["ECC", "HANA"],
    cols: [C, "KUNNR:CHAR:10:K|Customer Number", "LAND1:CHAR:3|Country Key", "NAME1:CHAR:35|Name 1",
      "NAME2:CHAR:35|Name 2", "ORT01:CHAR:35|City", "PSTLZ:CHAR:10|Postal Code", "REGIO:CHAR:3|Region",
      "STRAS:CHAR:35|Street and House Number", "TELF1:CHAR:16|Telephone 1", "KTOKD:CHAR:4|Customer Account Group",
      "ERDAT:DATS:8|Date on which the record was created", "ERNAM:CHAR:12|Created by",
      "LOEVM:CHAR:1|Central Deletion Flag"],
  },
  MARA: {
    description: "General Material Data", module: "Masters", systems: ["ECC", "HANA"],
    cols: [C, "MATNR:CHAR:40:K|Material Number", "ERSDA:DATS:8|Created On", "LAEDA:DATS:8|Date of Last Change",
      "MTART:CHAR:4|Material Type", "MATKL:CHAR:9|Material Group", "MEINS:UNIT:3|Base Unit of Measure",
      "BRGEW:QUAN:13.3|Gross Weight", "GEWEI:UNIT:3|Weight Unit", "LVORM:CHAR:1|Deletion flag at client level",
      "SPART:CHAR:2|Division"],
  },
  MARD: {
    description: "Storage Location Data for Material", module: "Inventory", systems: ["ECC", "HANA"],
    cols: [C, "MATNR:CHAR:40:K|Material Number", "WERKS:CHAR:4:K|Plant", "LGORT:CHAR:4:K|Storage Location",
      "LABST:QUAN:13.3|Valuated Unrestricted-Use Stock", "INSME:QUAN:13.3|Stock in Quality Inspection",
      "SPEME:QUAN:13.3|Blocked Stock", "RETME:QUAN:13.3|Blocked Stock Returns", "UMLME:QUAN:13.3|Stock in transfer",
      "LFGJA:NUMC:4|Fiscal Year of Current Period", "LFMON:NUMC:2|Current period", "ERSDA:DATS:8|Created On"],
  },
  EKKO: {
    description: "Purchasing Document Header", module: "Purchase", systems: ["ECC", "HANA"],
    cols: [C, "EBELN:CHAR:10:K|Purchasing Document Number", "BUKRS:CHAR:4|Company Code",
      "BSTYP:CHAR:1|Purchasing Document Category", "BSART:CHAR:4|Purchasing Document Type",
      "LOEKZ:CHAR:1|Deletion indicator", "STATU:CHAR:1|Status of Purchasing Document",
      "AEDAT:DATS:8|Date on which the record was created", "ERNAM:CHAR:12|Created by",
      "LIFNR:CHAR:10|Vendor Account Number", "EKORG:CHAR:4|Purchasing Organization",
      "EKGRP:CHAR:3|Purchasing Group", "WAERS:CUKY:5|Currency Key", "BEDAT:DATS:8|Purchasing Document Date",
      "FRGKE:CHAR:1|Release Indicator"],
  },
  EKPO: {
    description: "Purchasing Document Item", module: "Purchase", systems: ["ECC", "HANA"],
    cols: [C, "EBELN:CHAR:10:K|Purchasing Document Number", "EBELP:NUMC:5:K|Item Number of Purchasing Document",
      "LOEKZ:CHAR:1|Deletion indicator", "AEDAT:DATS:8|Purchasing Document Item Change Date",
      "MATNR:CHAR:40|Material Number", "TXZ01:CHAR:40|Short Text", "WERKS:CHAR:4|Plant",
      "LGORT:CHAR:4|Storage Location", "MATKL:CHAR:9|Material Group", "MENGE:QUAN:13.3|Purchase Order Quantity",
      "MEINS:UNIT:3|Order Unit", "NETPR:CURR:11.2|Net Price", "NETWR:CURR:13.2|Net Order Value",
      "ELIKZ:CHAR:1|Delivery Completed Indicator"],
  },
  BKPF: {
    description: "Accounting Document Header", module: "Finance", systems: ["ECC", "HANA"],
    cols: [C, "BUKRS:CHAR:4:K|Company Code", "BELNR:CHAR:10:K|Accounting Document Number",
      "GJAHR:NUMC:4:K|Fiscal Year", "BLART:CHAR:2|Document Type", "BLDAT:DATS:8|Document Date",
      "BUDAT:DATS:8|Posting Date", "MONAT:NUMC:2|Fiscal Period", "CPUDT:DATS:8|Day On Which Accounting Document Was Entered",
      "CPUTM:TIMS:6|Time of Entry", "AEDAT:DATS:8|Date of the Last Document Change by Transaction",
      "UPDDT:DATS:8|Date of the Last Document Update", "USNAM:CHAR:12|User name", "TCODE:CHAR:20|Transaction Code",
      "XBLNR:CHAR:16|Reference Document Number", "STBLG:CHAR:10|Reverse Document Number",
      "WAERS:CUKY:5|Currency Key", "BKTXT:CHAR:25|Document Header Text"],
  },
  ACDOCA: {
    description: "Universal Journal Entry Line Items", module: "Finance", systems: ["HANA"],
    cols: ["RCLNT:CLNT:3:K|Client", "RLDNR:CHAR:2:K|Ledger in General Ledger Accounting",
      "RBUKRS:CHAR:4:K|Company Code", "GJAHR:NUMC:4:K|Fiscal Year", "BELNR:CHAR:10:K|Journal Entry",
      "DOCLN:CHAR:6:K|Six-Character Posting Item for Ledger", "RACCT:CHAR:10|Account Number",
      "KOART:CHAR:1|Account Type", "BUDAT:DATS:8|Posting Date in the Document", "BLDAT:DATS:8|Journal Entry Date",
      "HSL:CURR:23.2|Amount in Company Code Currency", "RHCUR:CUKY:5|Company Code Currency",
      "LIFNR:CHAR:10|Supplier", "KUNNR:CHAR:10|Customer Number", "PRCTR:CHAR:10|Profit Center",
      "RCNTR:CHAR:10|Cost Center", "TIMESTAMP:DEC:15:TZNTSTMPS|UTC Time Stamp in Short Form (YYYYMMDDhhmmss)"],
  },
  QMEL: {
    description: "Quality Notification", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "QMNUM:CHAR:12:K|Notification No.", "QMART:CHAR:2|Notification Type", "QMTXT:CHAR:40|Short Text",
      "ERNAM:CHAR:12|Created by", "ERDAT:DATS:8|Created On", "MZEIT:TIMS:6|Time of Notification",
      "AENAM:CHAR:12|Changed by", "AEDAT:DATS:8|Changed On", "QMDAT:DATS:8|Date of Notification",
      "PRIOK:CHAR:1|Priority", "OBJNR:CHAR:22|Object Number", "AUFNR:CHAR:12|Order Number",
      "STRMN:DATS:8|Required start date", "LTRMN:DATS:8|Required End Date"],
  },
  AFIH: {
    description: "Maintenance order header", module: "Production & Maintenance", systems: ["ECC", "HANA"],
    cols: [C, "AUFNR:CHAR:12:K|Order Number", "EQUNR:CHAR:18|Equipment Number", "ILOAN:CHAR:12|Location and account assignment",
      "IWERK:CHAR:4|Maintenance Planning Plant", "INGPR:CHAR:3|Maintenance planner group",
      "WARPL:CHAR:12|Maintenance Plan", "PRIOK:CHAR:1|Priority", "ILART:CHAR:3|Maintenance activity type",
      "QMNUM:CHAR:12|Notification No", "IPHAS:CHAR:1|Maintenance order processing phase"],
  },
  T001W: {
    description: "Plants/Branches", module: "Masters", systems: ["ECC", "HANA"],
    cols: [C, "WERKS:CHAR:4:K|Plant", "NAME1:CHAR:30|Name", "BWKEY:CHAR:4|Valuation Area",
      "KUNNR:CHAR:10|Customer number of plant", "LAND1:CHAR:3|Country Key", "REGIO:CHAR:3|Region"],
  },
};

/** ECC (non-S/4) keeps MATNR at 18 characters. */
const ECC_OVERRIDES: Record<string, { length: number }> = { MATNR: { length: 18 }, PLNBEZ: { length: 18 } };

export function parseDemoColumns(table: string, system: SapSystemType): ColumnMeta[] | null {
  const t = DEMO_DDIC[table];
  if (!t) return null;
  return t.cols.map((spec, i) => {
    const [def, description] = spec.split("|");
    const parts = def.split(":");
    const [name, type, len] = parts;
    const rest = parts.slice(3);
    const [l, d] = len.split(".");
    let length = Number(l);
    if (system === "ECC" && ECC_OVERRIDES[name]) length = ECC_OVERRIDES[name].length;
    return {
      name,
      position: i + 1,
      description,
      dataType: type as AbapType,
      length,
      decimals: d ? Number(d) : type === "DEC" ? 0 : null,
      isKey: rest.includes("K"),
      domain: rest.find((r) => r !== "K"),
    };
  });
}
