import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "./AuthContext";
import { useApi } from "../api";
import type { Execution, LogEntry } from "../types/domain";
import { useInterval } from "../lib/hooks";
import { fmtDateTime, fmtDuration, fmtNum, triggerLabel } from "../lib/format";
import { Alert, Button, ErrorAlert, Loading, Progress, RunStatusBadge, SimulatedTag, CopyButton, useConfirm } from "./ui";
import { LogLines } from "../pages/Logs";

const ACTIVE = new Set(["queued", "running"]);

/** Live view of one execution: polls while queued/running. */
export function ExecutionDetail({ id, onChanged }: { id: string; onChanged?: () => void }) {
  const api = useApi();
  const [ex, setEx] = useState<Execution | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [err, setErr] = useState<unknown>(null);
  const [cancelling, setCancelling] = useState(false);
  const { can } = useAuth();
  const confirm = useConfirm();
  // last status seen, kept outside React state so the parent is notified after (not during) a state update
  const lastStatus = useRef<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [e, l] = await Promise.all([api.getExecution(id), api.listLogs({ executionId: id, limit: 200 })]);
      const finished = lastStatus.current !== null && ACTIVE.has(lastStatus.current) && !ACTIVE.has(e.status);
      lastStatus.current = e.status;
      setEx(e);
      if (finished) onChanged?.();
      setLogs(l);
      setErr(null);
    } catch (e) { setErr(e); }
  }, [api, id, onChanged]);

  useEffect(() => { setEx(null); lastStatus.current = null; load(); }, [load]);
  useInterval(load, 1500, !!ex && ACTIVE.has(ex.status));

  if (err && !ex) return <ErrorAlert error={err} onRetry={load} />;
  if (!ex) return <Loading label="Loading execution…" />;

  const running = ACTIVE.has(ex.status);
  return (
    <div className="col gap-16">
      <div className="row wrap between">
        <div className="row wrap gap-12">
          <RunStatusBadge status={ex.status} />
          <span className="mono small">{ex.id}</span>
          {ex.simulated && <SimulatedTag />}
          <span className="subtle">Started {fmtDateTime(ex.startedAt)} · {triggerLabel(ex)}</span>
        </div>
        {running && can("execute") && (
          <Button size="sm" className="btn-danger" icon="stop" loading={cancelling}
            onClick={async () => {
              if (!(await confirm({ title: "Cancel this run?", message: "The table being loaded is rolled back; tables already finished keep their new data. Transformation steps are skipped.", confirmLabel: "Cancel run", cancelLabel: "Keep running", danger: true }))) return;
              setCancelling(true); try { setEx(await api.cancelExecution(ex.id)); onChanged?.(); } catch (e) { setErr(e); } finally { setCancelling(false); } }}>
            Cancel run
          </Button>
        )}
      </div>
      <div>
        <div className="row between small mb-8"><span>{ex.progress}%</span><span className="subtle">Duration {fmtDuration(ex.durationMs ?? (Date.now() - Date.parse(ex.startedAt)))} · {fmtNum(ex.rowsLoaded ?? ex.tables.reduce((a, t) => a + (t.rowsLoaded ?? 0), 0))} rows loaded</span></div>
        <Progress value={ex.progress} error={ex.status === "failed"} />
      </div>
      {ex.error && (
        <Alert kind="err" title={ex.error.message}>
          {ex.error.hint && <div><b>Suggested action:</b> {ex.error.hint}</div>}
          <div className="subtle mt-4">Error code: {ex.error.code}</div>
        </Alert>
      )}
      {ex.load && <LoadSummary load={ex.load} />}
      {ex.simulated && running && <Alert kind="warn">This run is simulated by the mock API. Progress and row counts are generated, not read from SAP.</Alert>}
      {ex.tables.length > 0 && <div className="card">
        <table className="dt">
          <thead><tr><th>#</th><th>SAP table</th><th>Target table</th><th>Status</th><th className="num">Rows extracted</th><th className="num">Rows loaded</th><th className="num">Duration</th></tr></thead>
          <tbody>
            {ex.tables.map((t, i) => (
              <tr key={t.sapTable}>
                <td className="subtle">{i + 1}</td>
                <td className="mono"><b>{t.sapTable}</b>{t.error && <div className="small" style={{ color: "var(--err)", fontFamily: "var(--font)", overflowWrap: "anywhere", maxWidth: 360 }}>{t.error} <CopyButton text={`${t.sapTable}: ${t.error}`} /></div>}</td>
                <td className="mono small">{t.targetTable}</td>
                <td><RunStatusBadge status={t.status} /></td>
                <td className="num">{fmtNum(t.rowsExtracted)}</td>
                <td className="num">{fmtNum(t.rowsLoaded)}</td>
                <td className="num">{fmtDuration(t.durationMs)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>}
      {!!ex.transforms?.length && (
        <div>
          <div className="section-title">Transformations{ex.phase === "transform" ? " — running" : ""}</div>
          <div className="card">
            <table className="dt">
              <thead><tr><th>#</th><th>Step</th><th>Output</th><th>Status</th><th className="num">Rows</th><th className="num">Duration</th></tr></thead>
              <tbody>
                {ex.transforms.map((t, i) => (
                  <tr key={t.stepId}>
                    <td className="subtle">{i + 1}</td>
                    <td><b>{t.name}</b>{t.error && <div className="small" style={{ color: "var(--err)", overflowWrap: "anywhere" }}>{t.error} <CopyButton text={`${t.name}: ${t.error}`} /></div>}</td>
                    <td className="mono small">{t.output}<span className="subtle" style={{ fontFamily: "var(--font)" }}> · {t.mode === "view" ? "view" : "table"}</span></td>
                    <td><RunStatusBadge status={t.status} /></td>
                    <td className="num">{fmtNum(t.rows)}</td>
                    <td className="num">{fmtDuration(t.durationMs)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      <div>
        <div className="section-title">Log</div>
        <div className="card"><LogLines logs={logs} compact /></div>
      </div>
    </div>
  );
}

function LoadSummary({ load }: { load: NonNullable<Execution["load"]> }) {
  if (!load.mode) return <Alert kind="info">Incremental pipeline · {load.requested === "full" ? "full reload requested" : "asking SAP which documents changed (see the log below)…"}</Alert>;
  const sig = Object.entries(load.signals ?? {});
  return (
    <Alert kind="info" title={load.mode === "incremental"
      ? `Incremental: ${fmtNum(load.documents ?? 0)} changed document${load.documents === 1 ? "" : "s"} since ${load.since}`
      : `Full load — ${load.reason ?? ""}`}>
      <div className="col gap-4">
        {load.mode === "incremental" && <span>Watermark before the run {load.watermarkBefore}; only these documents' rows were replaced in staging.</span>}
        {sig.length > 0 && (
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {sig.map(([name, r]) => (
              <li key={name} className="small">{name}: {r.skipped ? <span style={{ color: "var(--warn)" }}>skipped — {r.skipped}</span>
                : <>{fmtNum(r.documents ?? 0)} document{r.documents === 1 ? "" : "s"}{r.new !== undefined && r.new !== r.documents ? ` (${fmtNum(r.new)} not found by an earlier signal)` : ""}</>}</li>
            ))}
          </ul>
        )}
        {load.watermark ? <span>Watermark set to <b>{load.watermark}</b>.</span>
          : <span className="subtle">The watermark moves only when the run succeeds.</span>}
      </div>
    </Alert>
  );
}
