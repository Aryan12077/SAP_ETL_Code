/* Pipeline-wide load mode: full reload every run, or incremental by changed documents
   (change signals → document keys → rows of those documents replaced in staging). */
import { useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "../api";
import type { BackendCapabilities, ChangeSignal, PipelineInput, PipelineLoad, SignalCondition, TableMeta, ValidationIssue } from "../types/domain";
import { fullLoad } from "../state/wizard";
import { orderedTables, tableRole, TABLE_ROLE_TEXT, type TableRole } from "../state/tableRules";
import { signalId, suggestIncremental } from "../lib/incrementalPresets";
import { Alert, Badge, Button, Card, Checkbox, Field, Icon, IssueList, Segmented, useConfirm } from "./ui";
import { FieldSelect } from "./FieldSelect";

const ROLE_BADGE: Record<TableRole, [string, "accent" | "ok" | "info" | "outline"]> = {
  anchor: ["Document", "accent"], document: ["Per document", "ok"], related: ["Refreshed", "info"], full: ["Full reload", "outline"],
};

const upper = (s: string) => s.toUpperCase().replace(/[^A-Z0-9_/]/g, "");

export function IncrementalEditor({ draft, update, meta, setMeta, caps, issues, showErrors }: {
  draft: PipelineInput;
  update: (fn: (d: PipelineInput) => void) => void;
  meta: Record<string, TableMeta>;
  setMeta: (m: TableMeta) => void;
  caps: BackendCapabilities | null;
  issues: ValidationIssue[];
  showErrors: boolean;
}) {
  const api = useApi();
  const confirm = useConfirm();
  const load: PipelineLoad = draft.load ?? fullLoad();
  const anchor = orderedTables(draft)[0];
  const aMeta = anchor ? meta[anchor.sapTable] : undefined;
  const cap = caps?.documentIncremental;
  const supported = !caps || cap?.status === "supported";
  const [missing, setMissing] = useState<Set<string>>(new Set());
  const asked = useRef<Set<string>>(new Set());

  // metadata of the signal tables (CDHDR, VBFA, BKPF …) for the field pickers and the checks
  const signalTables = useMemo(() => [...new Set(load.signals.map((s) => s.table).filter(Boolean))], [load.signals]);
  useEffect(() => {
    if (!draft.source.connectionId) return;
    for (const t of signalTables) {
      if (meta[t] || asked.current.has(t) || !/^[A-Z0-9_/]{1,30}$/.test(t)) continue;
      asked.current.add(t);
      api.getTableMetadata(draft.source.connectionId, t).then(setMeta)
        .catch(() => setMissing((m) => new Set(m).add(t)));
    }
  }, [signalTables, meta, api, draft.source.connectionId, setMeta]);

  const setLoad = (fn: (l: PipelineLoad) => void) => update((d) => {
    const l = d.load ?? fullLoad();
    fn(l);
    d.load = l;
    // the document key must be extracted
    const a = orderedTables(d)[0];
    const m = a ? meta[a.sapTable] : undefined;
    if (l.mode === "incremental" && a && l.documentKey && !a.allColumns && !a.selectedColumns.includes(l.documentKey)
        && m?.columns.some((c) => c.name === l.documentKey)) {
      const want = new Set([...a.selectedColumns, l.documentKey]);
      a.selectedColumns = m.columns.filter((c) => want.has(c.name)).map((c) => c.name);
    }
  });
  const setSignal = (id: string, fn: (s: ChangeSignal) => void) => setLoad((l) => {
    const s = l.signals.find((x) => x.id === id);
    if (s) fn(s);
  });

  async function suggest() {
    if (!anchor) return;
    const s = suggestIncremental(anchor.sapTable, aMeta);
    const strip = (x: ChangeSignal[]) => JSON.stringify(x.map(({ id: _i, conditions, ...r }) => ({ ...r, conditions: (conditions ?? []).map(({ id: _c, ...c }) => c) })));
    if (load.signals.length && strip(load.signals) !== strip(s.signals) && !(await confirm({
      title: `Replace the ${load.signals.length} change signal${load.signals.length === 1 ? "" : "s"}?`,
      message: `The suggestion for ${anchor.sapTable} (${s.title}) replaces the document key and every signal in the list, including ones you added or changed.`,
      confirmLabel: "Replace signals" }))) return;
    setLoad((l) => { l.documentKey = s.documentKey; l.signals = s.signals; });
  }

  function chooseMode(mode: PipelineLoad["mode"]) {
    setLoad((l) => {
      l.mode = mode;
      if (mode === "incremental" && anchor && !l.documentKey && !l.signals.length) {
        const s = suggestIncremental(anchor.sapTable, aMeta);
        l.documentKey = s.documentKey;
        l.signals = s.signals;
      }
    });
  }

  const err = (field: string) => showErrors ? issues.find((i) => i.field === field && i.level === "error")?.message : undefined;
  const keyFields = (aMeta?.columns ?? []).filter((c) => c.dataType !== "CLNT");
  const preset = anchor ? suggestIncremental(anchor.sapTable, aMeta).title : "";
  const loadIssues = issues.filter((i) => ["documentKey", "signals", "lookbackDays", "maxDocuments", "load"].includes(i.field ?? ""));

  return (
    <Card title={<span className="row"><Icon name="refresh" size={16} /> Load mode</span>}
      subtitle="How each run fills staging: everything again, or only the documents that changed since the last run.">
      <div className="col gap-16">
        <div className="row wrap between">
          <Segmented<PipelineLoad["mode"]> value={load.mode} onChange={chooseMode}
            options={[
              { value: "full", label: "Full reload every run" },
              { value: "incremental", label: "Incremental — changed documents", disabled: !anchor || !supported,
                title: !anchor ? "Add tables first" : !supported ? cap?.note ?? "Not supported by the backend" : undefined },
            ]} />
          {load.mode === "incremental" && <Button size="sm" icon="layers" onClick={suggest} disabled={!anchor}>Suggest signals for {anchor?.sapTable}</Button>}
        </div>

        {load.mode === "full" && (
          <p className="small muted" style={{ margin: 0 }}>Every run truncates the staging tables and reads the date window again, as the existing orchestrators do.</p>
        )}

        {load.mode === "incremental" && anchor && <>
          <Alert kind="info" title="How an incremental run works">
            <ol style={{ margin: "4px 0 0 18px", padding: 0 }}>
              <li>The <b>first run</b> is a full load: the date window from <b>{draft.selection.dateFrom || "…"}</b> up to <b>today</b>. It sets the watermark.</li>
              <li>Each later run asks SAP which <b>{anchor.sapTable}</b> documents were created or changed since the watermark minus {load.lookbackDays} day{load.lookbackDays === 1 ? "" : "s"} (the signals below; key-only reads).</li>
              <li>Those documents are read again in full through the key chain, and <b>their rows are replaced</b> in staging. Other documents stay as they are; nothing is duplicated.</li>
              <li>The watermark moves only when every table succeeded. Changing tables, columns, filters or units makes the next run a full load; <b>Full reload</b> on the pipeline page forces one.</li>
            </ol>
          </Alert>

          <div className="form-grid">
            <Field className="span-5" label={<>Document key of <span className="mono">{anchor.sapTable}</span></>} required error={err("documentKey")}
              hint="Identifies one document; staging rows are replaced by it.">
              {keyFields.length
                ? <FieldSelect fields={keyFields} value={load.documentKey} onChange={(v) => setLoad((l) => { l.documentKey = v; })} width="100%" ariaLabel="Document key" />
                : <input className="input mono" value={load.documentKey} onChange={(e) => setLoad((l) => { l.documentKey = upper(e.target.value); })} placeholder="VBELN" />}
            </Field>
            <Field className="span-3" label="Lookback (days)" error={err("lookbackDays")} hint="Re-read before the watermark; safe to overlap. 0–365.">
              <BoundedNumber label="Lookback (days)" value={load.lookbackDays} min={0} max={365} empty={2}
                onCommit={(n) => setLoad((l) => { l.lookbackDays = n; })} />
            </Field>
            <Field className="span-4" label="Stop above (documents)" error={err("maxDocuments")} hint="More changes than this: the run stops and asks for a full reload.">
              <BoundedNumber label="Stop above (documents)" value={load.maxDocuments} min={1} max={10_000_000} empty={100_000}
                onCommit={(n) => setLoad((l) => { l.maxDocuments = n; })} />
            </Field>
          </div>

          <div>
            <div className="row between mb-8">
              <b>Change signals</b>
              <span className="subtle small">Suggestion for {anchor.sapTable}: {preset}</span>
            </div>
            {err("signals") && <div className="mb-8"><Alert kind="err">{err("signals")}</Alert></div>}
            <div className="table-wrap">
              <table className="dt">
                <thead><tr><th>What it catches</th><th>Table</th><th>Date field ≥ watermark − lookback</th><th>Field with the {load.documentKey || "document key"}</th><th>Only rows where</th><th>Optional</th><th /></tr></thead>
                <tbody>
                  {load.signals.map((s) => {
                    const m = meta[s.table];
                    const dateFields = (m?.columns ?? []).filter((c) => c.dataType === "DATS");
                    return (
                      <tr key={s.id}>
                        <td><input className="input" value={s.label} placeholder="e.g. Orders changed" onChange={(e) => setSignal(s.id, (x) => { x.label = e.target.value; })} /></td>
                        <td style={{ width: 120 }}>
                          <input className="input mono" value={s.table} aria-label="Signal table" onChange={(e) => setSignal(s.id, (x) => { x.table = upper(e.target.value); })} />
                          {missing.has(s.table) && !m && <div className="small" style={{ color: "var(--warn)" }}>not in registry</div>}
                        </td>
                        <td style={{ minWidth: 200 }}>
                          {dateFields.length
                            ? <FieldSelect fields={dateFields} value={s.dateField} onChange={(v) => setSignal(s.id, (x) => { x.dateField = v; })} width="100%" ariaLabel="Date field" />
                            : <input className="input mono" value={s.dateField} onChange={(e) => setSignal(s.id, (x) => { x.dateField = upper(e.target.value); })} placeholder="AEDAT" />}
                        </td>
                        <td style={{ minWidth: 180 }}>
                          {m ? <FieldSelect fields={m.columns.filter((c) => c.dataType !== "CLNT")} value={s.keyField} onChange={(v) => setSignal(s.id, (x) => { x.keyField = v; })} width="100%" ariaLabel="Key field" />
                            : <input className="input mono" value={s.keyField} onChange={(e) => setSignal(s.id, (x) => { x.keyField = upper(e.target.value); })} placeholder="VBELN" />}
                        </td>
                        <td style={{ minWidth: 220 }}><Conditions value={s.conditions} onChange={(c) => setSignal(s.id, (x) => { x.conditions = c; })} /></td>
                        <td><Checkbox checked={s.optional} onChange={(v) => setSignal(s.id, (x) => { x.optional = v; })} /></td>
                        <td><Button size="sm" variant="ghost" className="icon-btn" icon="trash" aria-label="Remove signal"
                          onClick={() => setLoad((l) => { l.signals = l.signals.filter((x) => x.id !== s.id); })} /></td>
                      </tr>
                    );
                  })}
                  {!load.signals.length && <tr><td colSpan={7} className="subtle">No signals yet. Use “Suggest signals”, or add one.</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="row mt-8" style={{ gap: 8 }}>
              <Button size="sm" icon="plus" onClick={() => setLoad((l) => {
                l.signals.push({ id: signalId(), table: anchor.sapTable, dateField: "", keyField: l.documentKey, label: "", optional: false, conditions: [] });
              })}>Add signal</Button>
              <span className="subtle small">The first table's own signals also use its unit and literal filters (e.g. company codes). Keys longer than the document key (CDHDR.OBJECTID) are cut to its length. Optional signals are skipped with a warning when SAP refuses them.</span>
            </div>
          </div>

          <div>
            <b>What each table does in an incremental run</b>
            <div className="list mt-8">
              {orderedTables(draft).map((t) => {
                const r = tableRole(draft, t.sapTable);
                return (
                  <div key={t.sapTable} className="row" style={{ gap: 10, padding: "4px 0" }}>
                    <b className="mono" style={{ width: 80 }}>{t.sapTable}</b>
                    <Badge kind={ROLE_BADGE[r][1]}>{ROLE_BADGE[r][0]}</Badge>
                    <span className="small muted">{TABLE_ROLE_TEXT[r]}{t.dependsOn ? ` (← ${t.dependsOn.parentTable}.${t.dependsOn.parentField})` : ""}</span>
                  </div>
                );
              })}
            </div>
          </div>
          <IssueList issues={loadIssues.filter((i) => showErrors || i.level !== "error")} />
        </>}
      </div>
    </Card>
  );
}

/** Literal conditions of a signal: FIELD = value, FIELD <> value, FIELD in v1, v2. */
function Conditions({ value, onChange }: { value: SignalCondition[]; onChange: (c: SignalCondition[]) => void }) {
  const set = (id: string, patch: Partial<SignalCondition>) => onChange(value.map((c) => (c.id === id ? { ...c, ...patch } : c)));
  return (
    <div className="col gap-4">
      {value.map((c) => (
        <div key={c.id} className="row" style={{ gap: 4 }}>
          <input className="input mono" style={{ width: 100 }} value={c.field} placeholder="FIELD" aria-label="Condition field"
            onChange={(e) => set(c.id, { field: upper(e.target.value) })} />
          <select className="select" style={{ width: 64 }} value={c.operator} aria-label="Operator"
            onChange={(e) => set(c.id, { operator: e.target.value as SignalCondition["operator"] })}>
            <option value="EQ">=</option><option value="NE">≠</option><option value="IN">in</option>
          </select>
          <input className="input mono" style={{ width: 110 }} value={c.values.map((v) => (v === "" ? "''" : v)).join(", ")} placeholder="value"
            aria-label="Condition values" title="Comma-separated; '' = blank"
            onChange={(e) => set(c.id, { values: e.target.value.split(",").map((x) => x.trim()).map((x) => (x === "''" ? "" : x)).filter((x, i, a) => x !== "" || a.length === 1 || i === 0) })} />
          <Button size="sm" variant="ghost" className="icon-btn" icon="x" aria-label="Remove condition" onClick={() => onChange(value.filter((x) => x.id !== c.id))} />
        </div>
      ))}
      <button type="button" className="link-btn small" style={{ textAlign: "left" }}
        onClick={() => onChange([...value, { id: signalId(), field: "", operator: "EQ", values: [] }])}>+ condition</button>
    </div>
  );
}

/** A whole number typed freely and applied on blur / Enter. Out-of-range values are clamped and an empty field
 *  goes back to the default, each with a short note, instead of silently becoming 0 or 1 while typing. */
function BoundedNumber({ label, value, min, max, empty, onCommit }: {
  label: string; value: number; min: number; max: number; empty: number; onCommit: (n: number) => void;
}) {
  const [text, setText] = useState(String(value));
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => { setText(String(value)); }, [value]);
  function commit() {
    const raw = text.trim();
    let n = Math.trunc(Number(raw));
    let msg: string | null = null;
    if (raw === "" || !Number.isFinite(n)) { n = empty; msg = `Empty or not a number: set to the default ${empty.toLocaleString()}.`; }
    else if (n < min) { msg = `Below ${min}: set to ${min}.`; n = min; }
    else if (n > max) { msg = `Above ${max.toLocaleString()}: set to ${max.toLocaleString()}.`; n = max; }
    setNote(msg); setText(String(n));
    if (n !== value) onCommit(n);
  }
  return (
    <>
      <input className="input" inputMode="numeric" aria-label={label} value={text}
        onChange={(e) => { setText(e.target.value.replace(/[^\d-]/g, "")); setNote(null); }}
        onBlur={commit} onKeyDown={(e) => { if (e.key === "Enter") commit(); }} />
      {note && <div className="subtle small mt-4" role="status">{note}</div>}
    </>
  );
}
