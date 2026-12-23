import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import { Card, EmptyState, ErrorAlert, Loading, Modal, PageHeader, Button } from "../components/ui";
import { ExecutionTable } from "../components/ExecutionTable";
import { ExecutionDetail } from "../components/ExecutionDetail";
import { usePaged } from "../components/Pagination";

export function ExecutionsPage() {
  const api = useApi();
  const [sp, setSp] = useSearchParams();
  const open = sp.get("open");
  const [status, setStatus] = useState("");
  const [pipelineId, setPipelineId] = useState("");
  const pipelines = useAsync(() => api.listPipelines(), [api]);
  const list = useAsync(() => api.listExecutions({ status, pipelineId, limit: 1000 }), [api, status, pipelineId]);
  const { pageItems, pager } = usePaged(list.data, 25, `${status}|${pipelineId}`);
  const setOpen = (id: string | null) => { const n = new URLSearchParams(sp); id ? n.set("open", id) : n.delete("open"); setSp(n); };

  return (
    <>
      <PageHeader title="Execution History" description="Every pipeline run with status, row counts and duration. Open a run for per-table results and logs."
        actions={<Button icon="refresh" onClick={list.reload}>Refresh</Button>} />
      <div className="row wrap mb-16">
        <select className="select" style={{ width: 260 }} value={pipelineId} onChange={(e) => setPipelineId(e.target.value)} aria-label="Pipeline">
          <option value="">All pipelines</option>
          {pipelines.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <select className="select" style={{ width: 160 }} value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          <option value="">Any status</option><option value="succeeded">Succeeded</option><option value="failed">Failed</option>
          <option value="queued">Queued</option><option value="running">Running</option><option value="cancelled">Cancelled</option>
        </select>
      </div>
      {list.error && <ErrorAlert error={list.error} onRetry={list.reload} />}
      <Card tight>
        {list.loading && !list.data ? <Loading /> : !list.data?.length ? <EmptyState icon="history" title="No executions found">Runs appear here once an active pipeline is started.</EmptyState>
          : <><ExecutionTable items={pageItems} onOpen={setOpen} />{pager}</>}
      </Card>
      {open && (
        <Modal wide title="Execution" onClose={() => setOpen(null)}>
          <ExecutionDetail id={open} onChanged={list.reload} />
        </Modal>
      )}
    </>
  );
}
