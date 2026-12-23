import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import { usePaged } from "../components/Pagination";
import { Badge, Card, EmptyState, ErrorAlert, Loading, PageHeader, PipelineStatusBadge } from "../components/ui";
import { isIncremental, tableRole } from "../state/tableRules";
import type { Pipeline, TableConfig } from "../types/domain";

/** The load mode is set per pipeline (Load strategy → Load mode); each table's part in an incremental run follows
 *  from its key chain. */
function loadOf(p: Pipeline, t: TableConfig) {
  if (!isIncremental(p)) return { mode: "full" as const, label: "Full", detail: "Truncated and reloaded every run" };
  const role = tableRole(p, t.sapTable);
  const label = role === "anchor" ? `Incremental · key ${p.load!.documentKey}` : role === "full" ? "Full (not key-chained)" : "Incremental · per document";
  return { mode: role === "full" ? "full" as const : "incremental" as const, label, detail: "" };
}

/** Every table configuration across all pipelines — the rows that end up in EVA_CONFIG. */
export function ConfigurationsPage() {
  const api = useApi();
  const pipelines = useAsync(() => api.listPipelines(), [api]);
  const clients = useAsync(() => api.listClients(), [api]);
  const [q, setQ] = useState("");
  const [load, setLoad] = useState<"" | "full" | "incremental">("");

  const rows = (pipelines.data ?? []).flatMap((p) => p.tables.map((t) => ({ p, t })))
    .filter(({ p, t }) => (!load || loadOf(p, t).mode === load) &&
      (!q || t.sapTable.toLowerCase().includes(q.toLowerCase()) || p.name.toLowerCase().includes(q.toLowerCase()) || t.targetTable.includes(q.toLowerCase())));

  const { pageItems, pager } = usePaged(rows, 25, `${q}|${load}`);
  return (
    <>
      <PageHeader title="Pipeline Configurations" description="All configured SAP tables across pipelines: columns, load strategy, watermark and target. Each row maps to Customer_Table_Master + Customer_Table_Base_Query.Config_JSON in EVA_CONFIG." />
      <div className="row wrap mb-16">
        <input className="input" style={{ width: 260 }} placeholder="Search table, pipeline or target" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" style={{ width: 170 }} value={load} onChange={(e) => setLoad(e.target.value as typeof load)} aria-label="Load type">
          <option value="">All load types</option><option value="full">Full</option><option value="incremental">Incremental</option>
        </select>
        <span className="subtle">{rows.length} table configuration{rows.length === 1 ? "" : "s"}</span>
      </div>
      {pipelines.error && <ErrorAlert error={pipelines.error} onRetry={pipelines.reload} />}
      <Card tight>
        {pipelines.loading && !pipelines.data ? <Loading /> : rows.length === 0 ? <EmptyState icon="sliders" title="No table configurations">Create a pipeline and add SAP tables to it.</EmptyState> : (
          <><div className="table-wrap">
            <table className="dt">
              <thead><tr><th>SAP table</th><th>Pipeline</th><th>Client</th><th>Status</th><th className="num">Columns</th><th>Load</th><th>Watermark</th><th className="num">Lookback</th><th>Target</th></tr></thead>
              <tbody>
                {pageItems.map(({ p, t }) => (
                  <tr key={p.id + t.sapTable}>
                    <td className="mono"><b>{t.sapTable}</b></td>
                    <td><Link to={`/pipelines/${p.id}`}>{p.name}</Link> <span className="subtle mono">{p.tcode}</span></td>
                    <td>{clients.data?.find((c) => c.id === p.clientId)?.name ?? "…"}</td>
                    <td><PipelineStatusBadge status={p.status} /></td>
                    <td className="num">{t.allColumns ? `All (${t.selectedColumns.length})` : t.selectedColumns.length}</td>
                    {(() => { const l = loadOf(p, t); const inc = l.mode === "incremental";
                      return <>
                        <td title={l.detail || undefined}>{inc ? <Badge kind="info">{l.label}</Badge> : <Badge>{l.label}</Badge>}</td>
                        <td className="mono small">{inc ? (p.loadState?.watermark ?? "first run pending") : "—"}</td>
                        <td className="num">{inc ? `${p.load!.lookbackDays} d` : "—"}</td>
                      </>; })()}
                    <td className="mono small">{p.target.schema}.{t.targetTable}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>{pager}</>
        )}
      </Card>
    </>
  );
}
