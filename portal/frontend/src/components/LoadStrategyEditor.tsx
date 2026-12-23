/* Per-table settings: key chain, filters, target. The load mode (full / incremental) is pipeline-wide
   (IncrementalEditor); this panel only says what a run does with the table. */
import type { BackendCapabilities, FilterOperator, Frequency, PipelineInput, TableConfig, TableFilter, TableMeta } from "../types/domain";
import { Alert, Button, Field } from "./ui";
import { FieldSelect } from "./FieldSelect";
import { fieldLabel } from "../lib/fieldLabel";
import { isIncremental, tableRole, TABLE_ROLE_TEXT, type TableRole } from "../state/tableRules";

const ROLE_LABEL: Record<TableRole, string> = { anchor: "the documents", document: "rows replaced per document", related: "values refreshed", full: "full reload every run" };

export function LoadStrategyEditor({ table, meta, parentMeta, pipeline, onChange }: {
  table: TableConfig; meta?: TableMeta; parentMeta?: TableMeta; pipeline: PipelineInput; caps?: BackendCapabilities | null;
  onChange: (t: TableConfig) => void;
}) {
  const set = (patch: Partial<TableConfig>) => onChange({ ...table, ...patch });

  const earlier = pipeline.tables.filter((t) => t.extractionOrder < table.extractionOrder);
  const parent = table.dependsOn ? pipeline.tables.find((t) => t.sapTable === table.dependsOn!.parentTable) : undefined;
  const pipeInc = isIncremental(pipeline);
  const role = tableRole(pipeline, table.sapTable);

  return (
    <div className="col gap-16">
      {/* ---------------- what a run does with this table (one load mode: the pipeline's, above) ---------------- */}
      <Alert kind="info" title={pipeInc
        ? <>Incremental pipeline · <span className="mono">{table.sapTable}</span>: {ROLE_LABEL[role]}</>
        : <>Full reload · <span className="mono">{table.sapTable}</span></>}>
        {pipeInc
          ? <>{TABLE_ROLE_TEXT[role]}.</>
          : <>Each run creates the staging table if it is missing, truncates it and reloads every row that matches the filters. Staging is never dropped.</>}
        {" "}The load mode is set for the whole pipeline in <b>Load mode</b> above.
      </Alert>
      {table.loadType === "incremental" && (
        <Alert kind="warn" title="Old per-table incremental setting">
          This table still carries a per-table incremental setting from an earlier version of the portal. It is no longer used.
          <div className="mt-8"><Button size="sm" onClick={() => onChange({ ...table, loadType: "full", full: { mode: "truncate_reload" }, incremental: null })}>Remove it</Button></div>
        </Alert>
      )}

      {/* ---------------- key chain ---------------- */}
      <div>
        <div className="section-title">Row selection</div>
        <div className="form-grid">
          <Field className="span-4" label="Driven by parent table" hint="Child tables are read with IN (…) on keys collected from the parent, as in the existing extractors.">
            <select className="select" value={table.dependsOn?.parentTable ?? ""} disabled={earlier.length === 0 && !table.dependsOn}
              onChange={(e) => {
                const p = pipeline.tables.find((t) => t.sapTable === e.target.value);
                if (!p) return set({ dependsOn: null });
                const shared = table.selectedColumns.find((c) => p.selectedColumns.includes(c) && !["SPRAS", "MANDT"].includes(c));
                set({ dependsOn: { parentTable: p.sapTable, parentField: shared ?? p.selectedColumns[0], childField: shared ?? table.selectedColumns[0] } });
              }}>
              <option value="">{earlier.length === 0 ? "— anchor table (first in order) —" : "— none: use filters only —"}</option>
              {earlier.map((t) => <option key={t.sapTable} value={t.sapTable}>{t.sapTable}</option>)}
              {table.dependsOn && !earlier.some((t) => t.sapTable === table.dependsOn!.parentTable) &&
                <option value={table.dependsOn.parentTable} disabled>{table.dependsOn.parentTable} (read after this table — choose another or none)</option>}
            </select>
          </Field>
          {table.dependsOn && parent && <>
            <Field className="span-4" label={`Key from ${parent.sapTable}`}>
              <FieldSelect width="100%" ariaLabel={`Key from ${parent.sapTable}`} value={table.dependsOn.parentField}
                fields={parent.selectedColumns.map((c) => { const m = parentMeta?.columns.find((x) => x.name === c); return { name: c, description: m?.description, isKey: m?.isKey }; })}
                onChange={(v) => set({ dependsOn: { ...table.dependsOn!, parentField: v } })} />
            </Field>
            <Field className="span-4" label={`Matches ${table.sapTable} field`}>
              <FieldSelect width="100%" ariaLabel={`Matches ${table.sapTable} field`} value={table.dependsOn.childField}
                fields={(meta?.columns ?? []).filter((c) => c.dataType !== "CLNT")}
                onChange={(v) => set({ dependsOn: { ...table.dependsOn!, childField: v } })} />
            </Field>
          </>}
        </div>
        {table.dependsOn && <div className="preview-box mt-8">{table.dependsOn.childField} IN (distinct {table.dependsOn.parentField} from {table.dependsOn.parentTable})
          <span className="subtle" style={{ fontFamily: "var(--font)" }}> — {fieldLabel(table.dependsOn.childField, meta?.columns.find((c) => c.name === table.dependsOn!.childField)?.description)} must be in the {parent?.sapTable ?? table.dependsOn.parentTable} rows already read</span></div>}
      </div>

      <FilterEditor table={table} meta={meta} onChange={(filters) => set({ filters })} />

      <hr style={{ margin: 0 }} />

      <div className="form-grid">
        <Field className="span-8" label="Target table name" required hint="Generated from the naming pattern; you can override it">
          <input className="input mono" value={table.targetTable} onChange={(e) => set({ targetTable: e.target.value.trim().toLowerCase() })} />
        </Field>
        <Field className="span-4" label="Execution frequency">
          <select className="select" value={table.frequency} onChange={(e) => set({ frequency: e.target.value as Frequency })}>
            <option value="pipeline">Same as pipeline</option>
            <option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option>
            <option value="manual">Manual only</option>
          </select>
        </Field>
      </div>
    </div>
  );
}

const OPS: { v: FilterOperator; l: string }[] = [
  { v: "EQ", l: "=" }, { v: "NE", l: "≠" }, { v: "IN", l: "in list" }, { v: "GE", l: "≥" }, { v: "LE", l: "≤" }, { v: "BETWEEN", l: "between" },
];
const PARAMS: { v: NonNullable<TableFilter["param"]>; l: string }[] = [
  { v: "units", l: "Pipeline plants / company codes" }, { v: "dateFrom", l: "Pipeline date from" },
  { v: "dateTo", l: "Pipeline date to" }, { v: "language", l: "Pipeline language" },
];

function FilterEditor({ table, meta, onChange }: { table: TableConfig; meta?: TableMeta; onChange: (f: TableFilter[]) => void }) {
  const cols = (meta?.columns ?? []).filter((c) => c.dataType !== "CLNT");
  const fields = cols.map((c) => c.name);
  const upd = (id: string, patch: Partial<TableFilter>) => onChange(table.filters.map((f) => (f.id === id ? { ...f, ...patch } : f)));
  return (
    <div>
      <div className="row between mb-8">
        <div className="section-title" style={{ margin: 0 }}>Filters <span className="subtle" style={{ textTransform: "none", letterSpacing: 0 }}>— values only; no SQL is stored</span></div>
        <Button size="sm" icon="plus" disabled={!fields.length}
          onClick={() => onChange([...table.filters, { id: `f${Date.now().toString(36)}`, field: fields[0], operator: "EQ", values: [""] }])}>Add filter</Button>
      </div>
      {table.filters.length === 0 ? <div className="subtle">No filters.</div> : (
        <div className="col gap-4">
          {table.filters.map((f) => (
            <div key={f.id} className="row" style={{ alignItems: "stretch" }}>
              <FieldSelect width={260} value={f.field} onChange={(v) => upd(f.id, { field: v })}
                fields={fields.includes(f.field) ? cols : [{ name: f.field }, ...cols]} />
              <select className="select" style={{ width: 100 }} value={f.operator} aria-label="Operator"
                onChange={(e) => {
                  const op = e.target.value as FilterOperator;
                  // BETWEEN uses the pipeline window (date from → date to) or two fixed values
                  if (op === "BETWEEN") upd(f.id, f.param ? { operator: op, param: "dateFrom" } : { operator: op, values: [(f.values ?? [""])[0] ?? "", (f.values ?? [])[1] ?? ""] });
                  else if (f.operator === "BETWEEN" && !f.param) upd(f.id, { operator: op, values: [(f.values ?? [""])[0] ?? ""] });
                  else upd(f.id, { operator: op });
                }}>
                {OPS.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
              </select>
              <select className="select" style={{ width: 220 }} value={f.param ? `p:${f.param}` : "literal"} aria-label="Value source"
                onChange={(e) => e.target.value === "literal" ? upd(f.id, { param: undefined, values: f.values ?? [""] }) : upd(f.id, { param: e.target.value.slice(2) as TableFilter["param"], values: undefined })}>
                <option value="literal">Fixed value(s)</option>
                {f.operator === "BETWEEN"
                  ? <option value="p:dateFrom">Pipeline date window (from → to)</option>
                  : PARAMS.map((p) => <option key={p.v} value={`p:${p.v}`}>{p.l}</option>)}
              </select>
              {!f.param && (
                <input className="input mono grow" value={(f.values ?? []).join(", ")}
                  placeholder={f.operator === "IN" ? "10, 40" : f.operator === "BETWEEN" ? "from, to — e.g. 20261201, 20261231" : "value (empty = blank)"}
                  aria-label="Filter value(s)"
                  onChange={(e) => upd(f.id, { values: f.operator === "IN" || f.operator === "BETWEEN" ? e.target.value.split(",").map((s) => s.trim()) : [e.target.value] })} />
              )}
              {f.param && <div className="grow" />}
              <Button className="icon-btn" variant="ghost" icon="trash" aria-label="Remove filter" onClick={() => onChange(table.filters.filter((x) => x.id !== f.id))} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
