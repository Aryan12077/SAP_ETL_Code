/* Per-table column selection with search, select all / none, keys and types. */
import { useMemo, useState } from "react";
import type { MetadataSource, TableMeta } from "../types/domain";
import { Badge, Button, Checkbox, Icon } from "./ui";
import { UNREADABLE_TYPES } from "../state/tableRules";

export function MetadataSourceBadge({ source }: { source: MetadataSource }) {
  if (source === "registry") return <Badge kind="ok" title="From the PostgreSQL metadata registry (ECC / HANA metadata extraction scripts); no SAP call">Metadata registry</Badge>;
  if (source === "DD03L") return <Badge kind="ok" title="Read live from SAP DD03L">Live DD03L</Badge>;
  if (source === "demo") return <Badge kind="warn" title="Demo data dictionary from the mock API">Demo metadata</Badge>;
  return <Badge kind="warn" title="Field names from sap_tables_by_module.yaml; no types or lengths">Catalogue only — no types</Badge>;
}

export function ColumnSelector({ meta, selected, onChange, pinned = [], entireTable = false }: {
  meta: TableMeta;
  selected: string[];
  onChange: (cols: string[]) => void;
  /** columns that must stay selected (e.g. watermark, key-chain fields) */
  pinned?: string[];
  /** "Entire table": every readable column is extracted; the list is shown read-only */
  entireTable?: boolean;
}) {
  const [q, setQ] = useState("");
  const [onlySelected, setOnlySelected] = useState(false);
  const unreadable = (c: { dataType: string | null }) => !!c.dataType && UNREADABLE_TYPES.has(c.dataType);
  const sel = useMemo(() => new Set(entireTable ? meta.columns.filter((c) => !unreadable(c)).map((c) => c.name) : selected),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [selected, entireTable, meta]);
  const pin = useMemo(() => new Set(pinned), [pinned]);
  const cols = meta.columns;
  const visible = cols.filter((c) => {
    if (onlySelected && !sel.has(c.name)) return false;
    if (!q) return true;
    const s = q.toLowerCase();
    return c.name.toLowerCase().includes(s) || c.description.toLowerCase().includes(s);
  });

  // keep DD03L order in the output
  const ordered = (set: Set<string>) => cols.filter((c) => set.has(c.name)).map((c) => c.name);
  const toggle = (name: string, on: boolean) => {
    const n = new Set(sel);
    if (on) n.add(name); else if (!pin.has(name)) n.delete(name);
    onChange(ordered(n));
  };
  const selectAll = () => { const n = new Set(sel); visible.forEach((c) => n.add(c.name)); onChange(ordered(n)); };
  const deselectAll = () => { const n = new Set(sel); visible.forEach((c) => { if (!pin.has(c.name)) n.delete(c.name); }); onChange(ordered(n)); };
  const keysOnly = () => onChange(ordered(new Set([...cols.filter((c) => c.isKey && c.dataType !== "CLNT").map((c) => c.name), ...pinned])));
  const allVisibleSelected = visible.length > 0 && visible.every((c) => sel.has(c.name));
  const someVisibleSelected = visible.some((c) => sel.has(c.name));
  const hasTypes = cols.some((c) => c.dataType);

  return (
    <div className="col gap-12">
      <div className="row wrap">
        <input className="input" style={{ maxWidth: 280 }} placeholder="Search business or technical name" value={q} onChange={(e) => setQ(e.target.value)} />
        {!entireTable && <>
          <Button size="sm" onClick={selectAll}>Select all{q ? " (filtered)" : ""}</Button>
          <Button size="sm" onClick={deselectAll}>Deselect all{q ? " (filtered)" : ""}</Button>
          <Button size="sm" icon="key" onClick={keysOnly} disabled={!cols.some((c) => c.isKey)}>Keys only</Button>
          <Checkbox checked={onlySelected} onChange={setOnlySelected} label={<span className="small">Show selected only</span>} />
        </>}
        <div className="grow" />
        <span className="small">{entireTable ? <>All <b>{sel.size}</b> readable columns</> : <><b>{selected.length}</b> of {cols.length} selected</>}</span>
      </div>
      {!hasTypes && (
        <div className="subtle">Types and lengths are not available for this table in the catalogue; they are read from DD03L in live mode.</div>
      )}
      <div className="col-table">
        <table className="dt">
          <thead>
            <tr>
              <th style={{ width: 36 }}>
                <Checkbox checked={allVisibleSelected} indeterminate={!allVisibleSelected && someVisibleSelected} disabled={entireTable}
                  onChange={(v) => (v ? selectAll() : deselectAll())} />
              </th>
              <th>Business name</th><th>Technical name</th><th>SAP type</th><th className="num">Length</th><th>PK</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((c) => (
              <tr key={c.name} className={entireTable ? undefined : "clickable"} onClick={() => !entireTable && toggle(c.name, !sel.has(c.name))}>
                <td onClick={(e) => e.stopPropagation()}>
                  <Checkbox checked={sel.has(c.name)} onChange={(v) => toggle(c.name, v)} disabled={entireTable || (pin.has(c.name) && sel.has(c.name))} />
                </td>
                <td className="small">{c.description || <span className="subtle">—</span>}{pin.has(c.name) && <span className="subtle" title="Required by the load strategy or key chain"> · required</span>}
                  {unreadable(c) && <span className="subtle" title="RFC_READ_TABLE cannot return string / long-text fields"> · not readable over RFC</span>}</td>
                <td className="mono nowrap small">{c.name}</td>
                <td className="mono small">{c.dataType ?? <span className="subtle">n/a</span>}</td>
                <td className="num small">{c.length ?? "—"}{c.decimals ? `.${c.decimals}` : ""}</td>
                <td>{c.isKey ? <Icon name="key" size={14} /> : null}</td>
              </tr>
            ))}
            {visible.length === 0 && <tr><td colSpan={6} className="subtle" style={{ textAlign: "center", padding: 20 }}>No columns match.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
