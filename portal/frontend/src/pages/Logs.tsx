import { useState } from "react";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import type { LogEntry, LogLevel } from "../types/domain";
import { Badge, Button, Card, EmptyState, ErrorAlert, Loading, PageHeader } from "../components/ui";
import { fmtDateTime } from "../lib/format";
import { usePaged } from "../components/Pagination";

const LVL: Record<LogLevel, "info" | "warn" | "err" | undefined> = { DEBUG: undefined, INFO: "info", WARNING: "warn", ERROR: "err" };

export function LogLines({ logs, compact }: { logs: LogEntry[]; compact?: boolean }) {
  if (!logs.length) return <EmptyState icon="logs" title="No log entries" />;
  return (
    <div style={{ maxHeight: compact ? 260 : 620, overflowY: "auto" }}>
      {logs.map((l, i) => (
        <div key={i} className="log-line" style={compact ? { gridTemplateColumns: "170px 74px 70px 1fr" } : undefined}>
          <span className="subtle mono">{fmtDateTime(l.ts)}</span>
          <span><Badge kind={LVL[l.level]} className="sq">{l.level}</Badge></span>
          {!compact && <span className="truncate small" title={l.pipelineName}>{l.pipelineName}</span>}
          <span className="mono small">{l.table ?? ""}</span>
          <span className="m">{l.message}</span>
        </div>
      ))}
    </div>
  );
}

export function LogsPage() {
  const api = useApi();
  const [level, setLevel] = useState<LogLevel | "">("");
  const [q, setQ] = useState("");
  const [pipelineId, setPipelineId] = useState("");
  const pipelines = useAsync(() => api.listPipelines(), [api]);
  const logs = useAsync(() => api.listLogs({ level, q, pipelineId, limit: 2000 }), [api, level, q, pipelineId]);
  const { pageItems, pager } = usePaged(logs.data, 100, `${level}|${q}|${pipelineId}`);
  return (
    <>
      <PageHeader title="Logs" description="Extraction and load messages from all runs, newest first." actions={<Button icon="refresh" onClick={logs.reload}>Refresh</Button>} />
      <div className="row wrap mb-16">
        <input className="input" style={{ width: 260 }} placeholder="Search message or table" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="select" style={{ width: 240 }} value={pipelineId} onChange={(e) => setPipelineId(e.target.value)} aria-label="Pipeline">
          <option value="">All pipelines</option>
          {pipelines.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <select className="select" style={{ width: 160 }} value={level} onChange={(e) => setLevel(e.target.value as LogLevel | "")} aria-label="Minimum level">
          <option value="">All levels</option><option value="INFO">Info and above</option><option value="WARNING">Warnings and errors</option><option value="ERROR">Errors only</option>
        </select>
      </div>
      {logs.error && <ErrorAlert error={logs.error} onRetry={logs.reload} />}
      <Card tight>{logs.loading && !logs.data ? <Loading /> : <><LogLines logs={pageItems} />{pager}</>}</Card>
    </>
  );
}
