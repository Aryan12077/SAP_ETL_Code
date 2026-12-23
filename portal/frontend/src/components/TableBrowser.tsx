/* SAP table discovery: search by name/description, browse by module, preview metadata, add. */
import { useEffect, useRef, useState } from "react";
import { FUNCTIONAL_MODULES, type FunctionalModule, type TableMeta, type TableSummary } from "../types/domain";
import { useApi } from "../api";
import { Badge, Button, EmptyState, ErrorAlert, Field, Icon, Loading, Segmented } from "./ui";
import { MetadataSourceBadge } from "./ColumnSelector";
import { Pager } from "./Pagination";

const PAGE = 50;

export function TableBrowser({ connectionId, selected, onAdd, autoFocus = true }: {
  connectionId: string;
  selected: string[];
  onAdd: (meta: TableMeta) => Promise<void> | void;
  autoFocus?: boolean;
}) {
  const api = useApi();
  // focus without scrolling the page (autoFocus scrolled step 4 down to the search box)
  const searchRef = useRef<HTMLInputElement>(null);
  useEffect(() => { if (autoFocus) searchRef.current?.focus({ preventScroll: true }); }, [autoFocus]);
  const [q, setQ] = useState("");
  const [searchIn, setSearchIn] = useState<"both" | "name" | "description">("both");
  const [module, setModule] = useState<FunctionalModule | "">("");
  const [cataloguedOnly, setCataloguedOnly] = useState(false);
  const [items, setItems] = useState<TableSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [source, setSource] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [preview, setPreview] = useState<TableMeta | null>(null);
  const [previewLoading, setPreviewLoading] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [page, setPage] = useState(1);
  const [registry, setRegistry] = useState<string | undefined>();
  useEffect(() => { setPage(1); }, [connectionId, q, searchIn, module, cataloguedOnly]);

  useEffect(() => {
    let alive = true;
    const h = setTimeout(async () => {
      setLoading(true); setError(null);
      try {
        const r = await api.searchTables({ connectionId, query: q, searchIn, module, cataloguedOnly, limit: PAGE, offset: (page - 1) * PAGE });
        if (alive) { setItems(r.items); setTotal(r.total); setSource(r.source); setRegistry(r.registry); }
      } catch (e) { if (alive) setError(e); } finally { if (alive) setLoading(false); }
    }, 250);
    return () => { alive = false; clearTimeout(h); };
  }, [api, connectionId, q, searchIn, module, cataloguedOnly, tick, page]);

  async function openPreview(name: string) {
    setPreviewLoading(name);
    try { setPreview(await api.getTableMetadata(connectionId, name)); }
    catch (e) { setError(e); } finally { setPreviewLoading(null); }
  }
  async function add(name: string) {
    setAdding(name); setError(null);
    try {
      const meta = preview?.name === name ? preview : await api.getTableMetadata(connectionId, name);
      await onAdd(meta);
    } catch (e) { setError(e); } finally { setAdding(null); }
  }

  return (
    <div className="grid" style={{ gridTemplateColumns: "minmax(0, 1.1fr) minmax(0, 1fr)" }}>
      <div className="card">
        <div className="card-head" style={{ flexDirection: "column", alignItems: "stretch" }}>
          <div className="row">
            <div className="input-group grow">
              <input className="input" placeholder="Search SAP tables, e.g. AUFK or 'order'" value={q} onChange={(e) => setQ(e.target.value)} ref={searchRef} />
            </div>
          </div>
          <div className="row wrap">
            <Segmented value={searchIn} onChange={setSearchIn}
              options={[{ value: "both", label: "Name + description" }, { value: "name", label: "Name" }, { value: "description", label: "Description" }]} />
            <select className="select" style={{ width: 210 }} value={module} onChange={(e) => setModule(e.target.value as FunctionalModule | "")} aria-label="Module">
              <option value="">All modules</option>
              {FUNCTIONAL_MODULES.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
            <label className="check small"><input type="checkbox" checked={cataloguedOnly} onChange={(e) => setCataloguedOnly(e.target.checked)} /> Catalogued only</label>
          </div>
        </div>
        <div className="card-body tight" style={{ maxHeight: 460, overflowY: "auto" }}>
          {error != null && <div style={{ padding: 12 }}><ErrorAlert error={error} onRetry={() => setTick((t) => t + 1)} /></div>}
          {loading && items.length === 0 ? <Loading label="Searching the metadata registry…" /> :
            items.length === 0 ? <EmptyState icon="search" title="No tables found">Try another search term or clear the module filter. Only tables loaded into the metadata registry are listed. Add a missing table to SAP_TABLES in ECC\ECC_metadata_extraction.py or HANA\HANA_metadata_extraction.py and run it.</EmptyState> : (
              <table className="dt">
                <thead><tr><th>Table</th><th>Description</th><th>Module</th><th /></tr></thead>
                <tbody>
                  {items.map((t) => {
                    const isSel = selected.includes(t.name);
                    return (
                      <tr key={t.name} className={`clickable ${preview?.name === t.name ? "sel" : ""}`} onClick={() => openPreview(t.name)}>
                        <td className="mono nowrap"><b>{t.name}</b></td>
                        <td>{t.description}{!t.catalogued && <span className="subtle"> · not in catalogue</span>}</td>
                        <td className="subtle nowrap">{t.module ?? "—"}</td>
                        <td className="right nowrap" onClick={(e) => e.stopPropagation()}>
                          {isSel ? <Badge kind="ok"><Icon name="check" size={12} /> Added</Badge> :
                            <Button size="sm" icon="plus" loading={adding === t.name} onClick={() => add(t.name)}>Add</Button>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
        </div>
        <Pager page={page} pageSize={PAGE} total={total} onPage={setPage} label="tables" />
        <div className="card-foot subtle row between">
          <span>{loading ? "Searching…" : `${total} table${total === 1 ? "" : "s"}`}</span>
          <span>Source: {source === "registry" ? <>metadata registry <span className="mono">{registry}</span> · no SAP call</> : source === "demo" ? "demo data dictionary" : source === "DD02L" ? "SAP DD02L / DD02T (live)" : source || "—"}</span>
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <div>
            <h2>{preview ? <span className="mono">{preview.name}</span> : "Table metadata"}</h2>
            <p>{preview ? preview.description : "Select a table on the left to inspect its columns."}</p>
          </div>
          {preview && <MetadataSourceBadge source={preview.metadataSource} />}
        </div>
        <div className="card-body tight" style={{ maxHeight: 420, overflowY: "auto" }}>
          {previewLoading ? <Loading label={`Reading ${previewLoading} from the metadata registry…`} /> : !preview ? (
            <EmptyState icon="table" title="Nothing selected">Field names, data types, lengths and primary keys come from the PostgreSQL metadata registry, which the ECC / HANA metadata extraction scripts fill from DD03L. Designing a pipeline does not call SAP.</EmptyState>
          ) : (
            <table className="dt">
              <thead><tr><th>Field</th><th>Description</th><th>Type</th><th className="num">Len</th><th>Key</th></tr></thead>
              <tbody>
                {preview.columns.map((c) => (
                  <tr key={c.name}>
                    <td className="mono">{c.name}</td>
                    <td className="small">{c.description || <span className="subtle">—</span>}</td>
                    <td className="mono small">{c.dataType ?? "?"}</td>
                    <td className="num small">{c.length ?? "—"}{c.decimals ? `.${c.decimals}` : ""}</td>
                    <td>{c.isKey && <Icon name="key" size={14} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        {preview && (
          <div className="card-foot row between">
            <span className="subtle">{preview.columns.length} fields{preview.estimatedRows ? ` · ~${preview.estimatedRows.toLocaleString()} rows (estimate)` : ""}</span>
            {selected.includes(preview.name) ? <Badge kind="ok">In pipeline</Badge> :
              <Button variant="primary" size="sm" icon="plus" loading={adding === preview.name} onClick={() => add(preview.name)}>Add to pipeline</Button>}
          </div>
        )}
      </div>
    </div>
  );
}

export function ModuleField({ value, onChange }: { value: FunctionalModule; onChange: (m: FunctionalModule) => void }) {
  return (
    <Field label="Functional module" required>
      <select className="select" value={value} onChange={(e) => onChange(e.target.value as FunctionalModule)}>
        {FUNCTIONAL_MODULES.map((m) => <option key={m} value={m}>{m}</option>)}
      </select>
    </Field>
  );
}
