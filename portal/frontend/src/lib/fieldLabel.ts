/* SAP field labels: business name first, technical name in brackets — "Client (MANDT)".
   Business names come from the metadata registry (DD03L/DD04T texts filled by the ECC/HANA metadata scripts). */

export interface FieldInfo { name: string; description?: string | null; isKey?: boolean }

/** "Client (MANDT)"; just "ZZFIELD" when the registry has no text for the field. */
export function fieldLabel(name: string, description?: string | null): string {
  const d = (description ?? "").trim();
  return d && d.toUpperCase() !== name.toUpperCase() ? `${d} (${name})` : name;
}

/** Matches the business name or the technical name, case-insensitive. */
export function fieldMatches(f: FieldInfo, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return f.name.toLowerCase().includes(q) || (f.description ?? "").toLowerCase().includes(q);
}

/** Exact technical-name hits first, then technical-name prefix, then the rest (registry order). */
export function rankFields<T extends FieldInfo>(fields: T[], query: string): T[] {
  const q = query.trim().toLowerCase();
  const hits = fields.filter((f) => fieldMatches(f, q));
  if (!q) return hits;
  const score = (f: T) => (f.name.toLowerCase() === q ? 0 : f.name.toLowerCase().startsWith(q) ? 1 : (f.description ?? "").toLowerCase().startsWith(q) ? 2 : 3);
  return hits.map((f, i) => [f, i] as const).sort((a, b) => score(a[0]) - score(b[0]) || a[1] - b[1]).map(([f]) => f);
}
