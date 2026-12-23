/* Data preview that opens over the page (like the data preview in Azure Data Factory): the first rows of the
 * query, its output columns and the requirement checks, without scrolling down the editor page. */
import { useEffect, type ReactNode } from "react";
import type { SqlCheck, SqlPreview, TableConfig } from "../../types/domain";
import { Alert, Badge, Button, ErrorAlert, Segmented, Spinner, Tabs } from "../ui";
import { ResultGrid } from "./ResultGrid";
import { RequirementsTable } from "./RequirementsTable";

export type PreviewTab = "data" | "columns" | "checks";
export const PREVIEW_ROW_OPTIONS = [10, 50, 100] as const;
export type PreviewRows = (typeof PREVIEW_ROW_OPTIONS)[number];

export function PreviewStatus({ busy, preview, rows }: { busy: boolean; preview: SqlPreview | null; rows: number }) {
  if (busy) return <span className="small row" style={{ gap: 6 }}><Spinner /> Running preview…</span>;
  if (!preview) return <span className="subtle small">Press Preview (Ctrl+Enter) to see the first {rows} rows.</span>;
  return (
    <span className="small"><b style={{ color: "var(--ok)" }}>✓ Preview ran</b>{" "}
      <span className="subtle">· first {preview.rowCount} row{preview.rowCount === 1 ? "" : "s"}{preview.truncated ? " (more exist)" : ""} · {preview.columns.length} columns · {preview.elapsedMs} ms · read-only · no SAP call</span>
    </span>
  );
}

export function PreviewPanel({ title, busy, preview, error, check, tab, onTab, rows, onRows, onRerun, onClose, extra, onAddMissing, addingMissing, pipelineTables }: {
  title: ReactNode;
  busy: boolean;
  preview: SqlPreview | null;
  error: unknown;
  check: SqlCheck | null;
  tab: PreviewTab;
  onTab: (t: PreviewTab) => void;
  rows: PreviewRows;
  /** changing the row count runs the preview again */
  onRows: (n: PreviewRows) => void;
  onRerun: () => void;
  onClose: () => void;
  extra?: ReactNode;
  /** adds the tables / columns the check reports as missing to the pipeline (shown when set) */
  onAddMissing?: () => void;
  addingMissing?: boolean;
  /** the pipeline's table configuration: columns it already extracts but staging does not have yet need only a run */
  pipelineTables?: TableConfig[];
}) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopImmediatePropagation(); onClose(); } };
    window.addEventListener("keydown", h, true);
    return () => window.removeEventListener("keydown", h, true);
  }, [onClose]);
  const errors = check?.issues.filter((i) => i.level === "error") ?? [];
  const gaps = check?.tables.filter((t) => t.status === "missing" || t.status === "missing_columns") ?? [];
  // split: not configured in the pipeline (add) vs configured but not loaded into staging yet (just run)
  const cfgOf = (name: string) => pipelineTables?.find((x) => x.sapTable === name);
  const notConfigured = (t: (typeof gaps)[number]) => {
    const c = cfgOf(t.sapTable);
    if (!pipelineTables) return t.status === "missing" ? true : t.columnsMissing;
    if (!c) return true;
    if (c.allColumns) return [];
    return t.columnsMissing.filter((col) => !c.selectedColumns.includes(col.toUpperCase()));
  };
  const toAdd = gaps.map((t) => ({ t, cols: notConfigured(t) })).filter((x) => x.cols === true || (Array.isArray(x.cols) && x.cols.length))
    .map(({ t, cols }) => ({ ...t, columnsMissing: cols === true ? t.columnsMissing : cols as string[], status: cols === true && !cfgOf(t.sapTable) ? t.status : "missing_columns" as const }));
  const toLoad = pipelineTables ? gaps.filter((t) => !toAdd.some((a) => a.sapTable === t.sapTable)) : [];

  return (
    <div className="overlay-back top" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="overlay preview" role="dialog" aria-modal="true" aria-label="Data preview">
        <div className="overlay-head">
          <h2>Data preview · {title}</h2>
          <PreviewStatus busy={busy} preview={preview} rows={rows} />
          <div style={{ flex: 1 }} />
          <span className="subtle small">Rows</span>
          <Segmented<string> value={String(rows)} onChange={(v) => onRows(Number(v) as PreviewRows)}
            options={PREVIEW_ROW_OPTIONS.map((n) => ({ value: String(n), label: String(n) }))} />
          <Button size="sm" icon="refresh" loading={busy} onClick={onRerun}>Refresh</Button>
          <Button size="sm" variant="ghost" className="icon-btn" icon="x" onClick={onClose} aria-label="Close preview" title="Close (Esc)" />
        </div>
        <div style={{ padding: "0 16px" }}>
          <Tabs value={tab} onChange={onTab} tabs={[
            { value: "data", label: "Data" },
            { value: "columns", label: `Columns${preview ? ` (${preview.columns.length})` : ""}` },
            { value: "checks", label: <>Checks{check && errors.length ? <> <Badge kind="err">{errors.length}</Badge></> : ""}</> },
          ]} />
        </div>
        <div className="overlay-body">
          {tab === "data" && (error != null ? <div style={{ padding: 16 }}><ErrorAlert error={error} /></div>
            : preview ? <ResultGrid preview={preview} />
            : <div className="subtle small" style={{ padding: 16 }}>{busy ? "Running…" : "No preview yet."}</div>)}
          {tab === "columns" && (preview ? (
            <table className="dt"><thead><tr><th>#</th><th>Column</th><th>Type</th></tr></thead>
              <tbody>{preview.columns.map((c, i) => <tr key={i}><td className="subtle">{i + 1}</td><td className="mono">{c.name}{preview.duplicateColumns.includes(c.name) && <Badge kind="err">duplicate name</Badge>}</td><td className="mono small">{c.type}</td></tr>)}</tbody></table>
          ) : <div className="subtle small" style={{ padding: 16 }}>Run a preview to see the output columns.</div>)}
          {tab === "checks" && (check ? (
            <div className="col gap-12" style={{ padding: 16 }}>
              {toAdd.length > 0 && (
                <Alert kind="warn" copy={false} title="The pipeline does not extract everything this SQL reads"
                  action={onAddMissing ? <Button size="sm" variant="primary" loading={addingMissing} onClick={onAddMissing}>Add missing columns to the pipeline</Button> : undefined}>
                  {toAdd.map((t) => `${t.sapTable}${t.status === "missing" ? " (table)" : `: ${t.columnsMissing.map((c) => c.toUpperCase()).join(", ")}`}`).join(" · ")}.
                  {" "}After adding them, run the pipeline once (Run now) so the staging tables get the new columns; then preview again.
                  {!onAddMissing && " You need the alter permission to change the pipeline."}
                </Alert>
              )}
              {toLoad.length > 0 && (
                <Alert kind="info" copy={false} title="Configured in the pipeline, not loaded yet">
                  {toLoad.map((t) => `${t.sapTable}${t.status === "missing" ? " (table)" : `: ${t.columnsMissing.map((c) => c.toUpperCase()).join(", ")}`}`).join(" · ")}.
                  {" "}The pipeline already extracts {toLoad.length === 1 ? "this" : "these"}; run it once (Run now) so staging gets them, then preview again.
                </Alert>
              )}
              {check.issues.map((i, k) => <Alert key={k} kind={i.level === "error" ? "err" : "warn"}>{i.message}</Alert>)}
              {!check.issues.length && <Alert kind="ok">The SQL is a single SELECT and every table and parameter is available.</Alert>}
              <RequirementsTable check={check} />
            </div>
          ) : <div className="subtle small" style={{ padding: 16 }}>Press Check to verify tables, columns and parameters.</div>)}
        </div>
        <div className="overlay-foot">
          <span className="subtle small">Read-only: runs in a rolled-back transaction with a time limit. Esc or click outside to close.</span>
          <div style={{ flex: 1 }} />
          {extra}
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </div>
  );
}
