/** Naming helpers that follow the existing staging convention: stg_sap_<prefix>_<table>. */

export const DEFAULT_TABLE_PATTERN = "stg_sap_{prefix}_{table}";
export const PG_IDENTIFIER = /^[a-z_][a-z0-9_]{0,62}$/;
export const PG_IDENT_MAX = 63;

export function sanitizeIdentifier(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/_+/g, "_")
    .replace(/^_+|_+$/g, "");
}

/** Prefix from a T-code: "COOIS" → "coois", "IW39" → "iw39", "ZFI_GIT" → "zfi_git" */
export function prefixFromTcode(tcode: string): string {
  const p = sanitizeIdentifier(tcode);
  return /^[a-z]/.test(p) ? p.slice(0, 30) : `t_${p}`.slice(0, 30);
}

export function buildTargetTableName(
  pattern: string,
  vars: { prefix: string; table: string; system: string },
): string {
  const name = pattern
    .replace(/\{prefix\}/g, vars.prefix)
    .replace(/\{table\}/g, vars.table)
    .replace(/\{system\}/g, vars.system);
  return sanitizeIdentifier(name);
}

export function isValidPgIdentifier(name: string): boolean {
  return PG_IDENTIFIER.test(name);
}

export const SAP_TCODE = /^[A-Z0-9_/%\-.*&#$+]{2,20}$/; // same characters as the backend (SAP T-codes such as F.01, F.13)
export const SAP_FIELD = /^[A-Z0-9_/]{1,30}$/;

/** RFC_READ_TABLE dates are YYYYMMDD */
export function toSapDate(iso: string): string {
  return iso.replace(/-/g, "");
}

export function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}
