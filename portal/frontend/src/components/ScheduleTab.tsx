import { Link } from "react-router-dom";
import { useApi } from "../api";
import { useAsync, useInterval } from "../lib/hooks";
import { fmtIst } from "../lib/format";
import type { Pipeline, ScheduleEvent } from "../types/domain";
import { Alert, Badge, Button, Card, EmptyState, ErrorAlert, Loading, useToast } from "./ui";
import { useAuth } from "./AuthContext";

const KIND: Record<ScheduleEvent["kind"], { label: string; kind?: "ok" | "err" | "warn" | "info" }> = {
  started: { label: "Started", kind: "info" }, succeeded: { label: "Succeeded", kind: "ok" },
  failed: { label: "Failed", kind: "err" }, missed: { label: "Missed", kind: "warn" },
  skipped: { label: "Skipped", kind: "warn" }, not_started: { label: "Not started", kind: "err" },
};

/** Pipeline page → Schedule: when it runs (IST), next runs, pause / resume, and what the scheduler did. */
export function ScheduleTab({ pipeline, onOpenRun, onEdit }: { pipeline: Pipeline; onOpenRun: (id: string) => void; onEdit: () => void }) {
  const api = useApi();
  const toast = useToast();
  const { can } = useAuth();
  const v = useAsync(() => api.getPipelineSchedule(pipeline.id), [api, pipeline.id, pipeline.version]);
  useInterval(() => v.reload(), 30_000, true);
  if (v.loading && !v.data) return <Loading />;
  if (v.error) return <ErrorAlert error={v.error} />;
  const s = v.data!;
  const manual = s.schedule.frequency === "manual";

  async function togglePause() {
    try {
      await api.setSchedulePaused(pipeline.id, !s.schedule.paused);
      toast(s.schedule.paused ? "Schedule resumed." : "Schedule paused.");
      v.reload();
    } catch (e) { toast((e as Error).message, "err"); }
  }

  return (
    <div className="grid grid-2">
      <Card title="Schedule" subtitle={`Times are ${s.timezone}`}
        actions={<>
          {can("alter") && !manual && <Button size="sm" icon={s.schedule.paused ? "play" : "pause"} onClick={togglePause}>{s.schedule.paused ? "Resume" : "Pause"}</Button>}
          {can("alter") && <Button size="sm" icon="edit" onClick={onEdit}>Change</Button>}
        </>}>
        <dl className="kv">
          <dt>Runs</dt><dd><b>{s.description}</b></dd>
          <dt>Status</dt><dd>{manual ? <span className="subtle">Not scheduled: start runs with Run now.</span>
            : pipeline.status !== "active" ? <Badge kind="warn">Not running: the pipeline is {pipeline.status}</Badge>
            : s.schedule.paused ? <Badge kind="warn">Paused</Badge>
            : !s.schedulerEnabled ? <Badge kind="warn">Scheduler turned off in Settings</Badge>
            : !s.schedulerRunning ? <Badge kind="err">Scheduler not running</Badge>
            : <Badge kind="ok">Scheduled</Badge>}</dd>
          <dt>Load</dt><dd>{pipeline.load?.mode === "incremental" ? "Changed documents since the last run (incremental)" : "Full reload"}</dd>
        </dl>
        {!manual && pipeline.status === "active" && !s.schedulerRunning && (
          <div className="mt-12"><Alert kind="warn" title="The scheduler is not running in this API">
            Scheduled runs only start while the portal API runs with the scheduler on. Restart the API (run_api.bat or the
            "SAP Portal API" task) and check Settings → Scheduler &amp; e-mail alerts.
          </Alert></div>
        )}
        {s.nextRuns.length > 0 && <>
          <h4 className="mt-16 mb-8">Next runs</h4>
          <ol className="small" style={{ margin: 0, paddingLeft: 18 }}>
            {s.nextRuns.map((d) => <li key={d} className="mono">{fmtIst(d)} IST</li>)}
          </ol>
        </>}
      </Card>
      <Card title="Scheduler activity" subtitle="Started, finished, missed and failed scheduled runs of this pipeline" tight>
        {s.events.length === 0 ? <EmptyState title="Nothing yet">{manual ? "This pipeline has no schedule." : "The first scheduled run appears here."}</EmptyState> : (
          <table className="table">
            <thead><tr><th>Scheduled for</th><th>Result</th><th>Details</th></tr></thead>
            <tbody>
              {s.events.map((e) => (
                <tr key={e.id}>
                  <td className="small nowrap">{e.slot ?? "—"}<div className="subtle">{fmtIst(e.ts)}</div></td>
                  <td><Badge kind={KIND[e.kind]?.kind}>{KIND[e.kind]?.label ?? e.kind}</Badge></td>
                  <td className="small">{e.reason}{e.hint && <div className="subtle">{e.hint}</div>}
                    {e.executionId && <div><Link to="#" onClick={(ev) => { ev.preventDefault(); onOpenRun(e.executionId!); }}>Run {e.executionId}</Link></div>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
