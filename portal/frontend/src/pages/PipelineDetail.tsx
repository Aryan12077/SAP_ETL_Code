import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../api";
import { useAsync, useInterval } from "../lib/hooks";
import type { ConnectionTestResult, Pipeline } from "../types/domain";
import {
  Alert, Badge, Button, Card, EmptyState, ErrorAlert, Icon, IssueList, Loading, Modal, PageHeader,
  PipelineStatusBadge, Tabs, TestResultAlert, useToast,
  useConfirm,
} from "../components/ui";
import { ExecutionTable } from "../components/ExecutionTable";
import { ExecutionDetail } from "../components/ExecutionDetail";
import { describeSchedule, fmtDateTime } from "../lib/format";
import { ScheduleTab } from "../components/ScheduleTab";
import { isIncremental, tableRole, usesDateWindow, type TableRole } from "../state/tableRules";
import { ApiError } from "../api";
import type { ValidationIssue } from "../types/domain";
import { useAuth } from "../components/AuthContext";
import { usePaged } from "../components/Pagination";
import { TransformationsTab } from "./transforms/TransformationsTab";

export function PipelineDetailPage() {
  const { id = "" } = useParams();
  const api = useApi();
  const nav = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const p = useAsync(() => api.getPipeline(id), [api, id]);
  const clients = useAsync(() => api.listClients(), [api]);
  const sap = useAsync(() => api.listSapConnections(), [api]);
  const pg = useAsync(() => api.listPgConnections(), [api]);
  const ex = useAsync(() => api.listExecutions({ pipelineId: id, limit: 500 }), [api, id]);
  const [sp, setSp] = useSearchParams();
  const initialTab = sp.get("tab");
  const [tab, setTabState] = useState<"overview" | "tables" | "transforms" | "runs" | "schedule">(
    initialTab === "transformations" ? "transforms" : initialTab === "runs" ? "runs" : initialTab === "tables" ? "tables"
      : initialTab === "schedule" ? "schedule" : "overview");
  // keep ?tab= in the address in step with the tab shown (reload / back button land on the same tab)
  const setTab = (t: typeof tab) => {
    setTabState(t);
    setSp((prev) => { const n = new URLSearchParams(prev); if (t === "overview") n.delete("tab"); else n.set("tab", t === "transforms" ? "transformations" : t); return n; }, { replace: true });
  };
  const steps = useAsync(() => api.listSteps(id), [api, id]);
  const [openRun, setOpenRun] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [tests, setTests] = useState<{ source?: ConnectionTestResult; target?: ConnectionTestResult }>({});
  /** false = closed; "auto" = Run now (incremental: changes since the watermark); "full" = Full reload */
  const [confirmRun, setConfirmRun] = useState<false | "auto" | "full">(false);
  const [blocked, setBlocked] = useState<{ message: string; issues: ValidationIssue[] } | null>(null);

  const { can } = useAuth();
  const runsPage = usePaged(ex.data, 10);
  const isRunning = !!ex.data?.some((e) => e.status === "running" || e.status === "queued");
  useInterval(ex.reload, 3000, isRunning);

  if (p.error) return <ErrorAlert error={p.error} onRetry={p.reload} />;
  if (!p.data) return <Loading />;
  const pl = p.data;
  const src = sap.data?.find((c) => c.id === pl.source.connectionId);
  const tgt = pg.data?.find((c) => c.id === pl.target.connectionId);
  const running = ex.data?.find((e) => e.status === "running" || e.status === "queued");
  const inc = isIncremental(pl);
  /** the run the confirm dialog is about reads only changed documents */
  const incRun = inc && confirmRun === "auto" && !!pl.loadState?.watermark;

  async function setStatus(to: Pipeline["status"]) {
    setBusy("status"); setBlocked(null);
    try { await api.setPipelineStatus(pl.id, to); toast(`Pipeline ${to === "active" ? "activated" : to}.`); p.reload(); }
    catch (e) {
      if (e instanceof ApiError && Array.isArray(e.details)) setBlocked({ message: e.message, issues: e.details as ValidationIssue[] });
      else toast((e as Error).message, "err");
    } finally { setBusy(null); }
  }
  async function remove() {
    if (!(await confirm({ title: `Delete pipeline “${pl.name}”?`, message: "Its run history and logs are kept. This cannot be undone.", confirmLabel: "Delete", danger: true }))) return;
    setBusy("delete");
    try { await api.deletePipeline(pl.id); toast(`Pipeline "${pl.name}" deleted.`); nav("/pipelines"); }
    catch (e) { toast((e as Error).message, "err"); } finally { setBusy(null); }
  }
  async function testConn(which: "source" | "target") {
    setBusy(which);
    try {
      const r = which === "source" ? await api.testSapConnection(pl.source.connectionId) : await api.testPgConnection(pl.target.connectionId, pl.target.schema);
      setTests((t) => ({ ...t, [which]: r }));
    } catch (e) { toast((e as Error).message, "err"); } finally { setBusy(null); }
  }
  async function run() {
    const loadMode = confirmRun || "auto";
    setConfirmRun(false); setBusy("run");
    try {
      const e = await api.startExecution(pl.id, inc ? { loadMode } : undefined);
      toast(inc && loadMode === "full" ? "Full reload started." : "Execution started.");
      setTab("runs"); setOpenRun(e.id); ex.reload();
    } catch (e) { toast((e as Error).message, "err"); } finally { setBusy(null); }
  }

  return (
    <>
      <div className="mb-8"><Link to="/pipelines" className="small"><Icon name="arrowLeft" size={12} /> All pipelines</Link></div>
      <PageHeader
        title={<span className="row">{pl.name} <PipelineStatusBadge status={pl.status} /></span>}
        description={<>{clients.data?.find((c) => c.id === pl.clientId)?.name} · {pl.module} · <span className="mono">{pl.tcode}</span> · version {pl.version} · updated {fmtDateTime(pl.updatedAt)}</>}
        actions={<>
          {can("alter") && <>
            <Button icon="edit" onClick={() => nav(`/pipelines/${pl.id}/edit`)}>Edit</Button>
            {pl.status === "active" && <Button icon="power" loading={busy === "status"} onClick={() => setStatus("disabled")}>Disable</Button>}
            {pl.status === "disabled" && <Button icon="power" loading={busy === "status"} onClick={() => setStatus("active")}>Enable</Button>}
            {pl.status === "draft" && <Button icon="check" loading={busy === "status"} onClick={() => setStatus("active")}>Activate</Button>}
          </>}
          {can("delete") && <Button className="btn-danger" icon="trash" loading={busy === "delete"} disabled={!!running} onClick={remove}
            title={running ? "Cancel the running extraction first" : undefined}>Delete</Button>}
          {can("execute") && inc && <Button icon="refresh" disabled={pl.status !== "active" || !!running}
            title={pl.status !== "active" ? "Only active pipelines can be run" : running ? "A run is in progress"
              : "Reload every document of the date window (date from → today) and reset the watermark"}
            onClick={() => setConfirmRun("full")}>Full reload</Button>}
          {can("execute") && <Button variant="primary" icon="play" disabled={pl.status !== "active" || !!running} loading={busy === "run"}
            title={pl.status !== "active" ? "Only active pipelines can be run" : running ? "A run is in progress"
              : inc ? (pl.loadState?.watermark ? "Changed documents since the watermark" : "First run: full load, then incremental") : undefined}
            onClick={() => setConfirmRun("auto")}>Run now</Button>}
        </>}
      />
      {pl.description && <p className="muted mb-16">{pl.description}</p>}
      {blocked && (
        <div className="mb-16">
          <Alert kind="err" title={blocked.message}>Fix these in the editor, or keep the pipeline as a draft.</Alert>
          <div className="mt-8"><IssueList issues={blocked.issues.filter((i) => i.level !== "info")} showStep /></div>
        </div>
      )}
      {pl.status === "draft" && !blocked && <div className="mb-16"><Alert kind="info">Drafts are not executed. Validate and activate the pipeline to allow runs.</Alert></div>}
      {running && tab !== "runs" && (
        <div className="mb-16"><Alert kind="info" title="A run is in progress" action={<Button size="sm" onClick={() => { setTab("runs"); setOpenRun(running.id); }}>View progress</Button>} /></div>
      )}

      <Tabs value={tab} onChange={setTab} tabs={[
        { value: "overview", label: "Overview" },
        { value: "tables", label: <>Table configurations <Badge>{pl.tables.length}</Badge></> },
        { value: "transforms", label: <>Transformations <Badge>{steps.data?.length ?? "…"}</Badge></> },
        { value: "runs", label: <>Executions <Badge>{ex.data?.length ?? "…"}</Badge></> },
        { value: "schedule", label: <>Schedule {pl.schedule.frequency !== "manual" && <Badge kind={pl.schedule.paused ? "warn" : "info"}>{pl.schedule.paused ? "paused" : pl.schedule.frequency}</Badge>}</> },
      ]} />
      {tab === "schedule" && <ScheduleTab pipeline={pl} onOpenRun={(rid) => { setTab("runs"); setOpenRun(rid); }}
        onEdit={() => nav(`/pipelines/${pl.id}/edit?step=5`)} />}

      {tab === "overview" && (
        <div className="grid grid-2">
          <Card title="SAP source" actions={(can("create", "alter")) && <Button size="sm" icon="plug" loading={busy === "source"} onClick={() => testConn("source")}>Test</Button>}>
            {src ? (
              <dl className="kv">
                <dt>Connection</dt><dd>{src.name}</dd>
                <dt>System</dt><dd>{src.systemType === "HANA" ? "SAP S/4HANA" : "SAP ECC"} · {src.connectorType}</dd>
                <dt>Host</dt><dd className="mono">{src.params.ashost ?? src.params.mshost} · sysnr {src.params.sysnr} · client {src.params.client}</dd>
                <dt>User</dt><dd><span className="mono">{src.user}</span> <Badge>password stored</Badge></dd>
              </dl>
            ) : <span className="subtle">Connection not found.</span>}
            {tests.source && <div className="mt-12"><TestResultAlert result={tests.source} /></div>}
          </Card>
          <Card title="PostgreSQL target" actions={(can("create", "alter")) && <Button size="sm" icon="plug" loading={busy === "target"} onClick={() => testConn("target")}>Test</Button>}>
            {tgt ? (
              <dl className="kv">
                <dt>Connection</dt><dd>{tgt.name}</dd>
                <dt>Database</dt><dd className="mono">{tgt.host}:{tgt.port} / {tgt.database}</dd>
                <dt>Schema</dt><dd className="mono">{pl.target.schema}</dd>
                <dt>Naming</dt><dd className="mono">{pl.target.tableNamePattern} (prefix {pl.target.prefix})</dd>
                <dt>Post-load proc</dt><dd className="mono">{pl.target.loadProcedure || "—"}</dd>
              </dl>
            ) : <span className="subtle">Connection not found.</span>}
            {tests.target && <div className="mt-12"><TestResultAlert result={tests.target} /></div>}
          </Card>
          <Card title="Selection & schedule">
            <dl className="kv">
              <dt>{pl.selection.unitType === "plant" ? "Plants" : pl.selection.unitType === "company_code" ? "Company codes" : "Units"}</dt>
              <dd className="mono">{pl.selection.units.join(", ") || "—"}</dd>
              <dt>Default window</dt><dd>{usesDateWindow(pl) ? <>{pl.selection.dateFrom} → {inc ? "today (full loads)" : pl.selection.dateTo}{pl.selection.periodSplit !== "none" && ` (split by ${pl.selection.periodSplit === "fortnight" ? "15-day periods" : "month"})`}</> : <span className="subtle">none: no filter uses dates, each table is read once per run</span>}</dd>
              <dt>Language</dt><dd className="mono">{pl.selection.language}</dd>
              <dt>Schedule</dt><dd>{describeSchedule(pl.schedule)}{pl.schedule.frequency !== "manual" && <> · <a href="#" onClick={(e) => { e.preventDefault(); setTab("schedule"); }}>next runs</a></>}</dd>
              <dt>Load mode</dt><dd>{inc
                ? <>Incremental — changed documents <span className="subtle">(key <span className="mono">{pl.load!.documentKey}</span>, {pl.load!.signals.length} signal{pl.load!.signals.length === 1 ? "" : "s"}, {pl.load!.lookbackDays} d lookback)</span></>
                : "Full reload every run"}</dd>
              {inc && <><dt>Watermark</dt><dd>{pl.loadState?.watermark
                ? <><span className="mono">{pl.loadState.watermark}</span> <span className="subtle">· last run {pl.loadState.lastMode} · next run reads changes from {addDaysIso(pl.loadState.watermark, -pl.load!.lookbackDays)}</span></>
                : <span className="subtle">none yet — the first run is a full load (date from → today)</span>}</dd></>}
            </dl>
          </Card>
          <Card title="Last execution" tight>
            {pl.lastExecution ? <ExecutionTable items={[pl.lastExecution]} showPipeline={false} onOpen={(rid) => { setTab("runs"); setOpenRun(rid); }} />
              : <EmptyState icon="history" title="Never run" />}
          </Card>
        </div>
      )}

      {tab === "tables" && <TableConfigTable pipeline={pl} />}

      {tab === "transforms" && <TransformationsTab pipeline={pl} onRunStarted={(e) => { setTab("runs"); setOpenRun(e.id); ex.reload(); steps.reload(); }} />}

      {tab === "runs" && (
        <div className="split">
          <Card title="Runs" tight>
            {!ex.data?.length ? <EmptyState icon="history" title="No runs yet" /> : (
              <div className="list">
                {runsPage.pageItems.map((e) => (
                  <button key={e.id} className={`list-item ${openRun === e.id ? "on" : ""}`} onClick={() => setOpenRun(e.id)}>
                    <div className="grow">
                      <div className="row between"><span className="mono small">{e.id}</span><Badge kind={e.status === "succeeded" ? "ok" : e.status === "failed" ? "err" : e.status === "running" ? "accent" : undefined}>{e.status}</Badge></div>
                      <div className="subtle">{fmtDateTime(e.startedAt)}</div>
                    </div>
                  </button>
                ))}
              </div>
            )}{runsPage.total > 10 && runsPage.pager}
          </Card>
          <Card title="Execution detail">
            {openRun ? <ExecutionDetail id={openRun} onChanged={() => { ex.reload(); p.reload(); }} /> : <EmptyState icon="history" title="Select a run">Pick a run on the left to see progress, row counts and logs.</EmptyState>}
          </Card>
        </div>
      )}

      {confirmRun && (
        <Modal title="Run pipeline now?" onClose={() => setConfirmRun(false)}
          footer={<><Button variant="ghost" onClick={() => setConfirmRun(false)}>Cancel</Button><Button variant="primary" icon="play" onClick={run}>Start run</Button></>}>
          <p>This extracts <b>{pl.tables.length} table{pl.tables.length === 1 ? "" : "s"}</b> from <b>{src?.name}</b> into schema <span className="mono">{pl.target.schema}</span>
            {pl.target.loadProcedure && <>, then calls <span className="mono">{pl.target.loadProcedure}</span></>}.</p>
          {incRun && <div className="mt-12"><Alert kind="info" title={`Incremental: documents changed since ${addDaysIso(pl.loadState!.watermark, -pl.load!.lookbackDays)}`}>
            Watermark {pl.loadState!.watermark} minus {pl.load!.lookbackDays} day{pl.load!.lookbackDays === 1 ? "" : "s"}. If the tables, columns, filters or units changed since the last run, the extractor does a full load instead.</Alert></div>}
          {inc && !incRun && <div className="mt-12"><Alert kind="warn" title={confirmRun === "full" ? "Full reload" : "First run: full load"}>
            Every document of the date window ({pl.selection.dateFrom || "no start"} → today) is read again. The watermark is set to today; later runs read only changes.</Alert></div>}
          <p className="mt-12">Only this pipeline's own staging table{pl.tables.length === 1 ? " is" : "s are"} changed:</p>
          <ul className="mt-8" style={{ paddingLeft: 18 }}>
            {pl.tables.map((t) => (
              <li key={t.sapTable} className="small">
                <span className="mono">{pl.target.schema}.{t.targetTable}</span> ← {t.sapTable}:{" "}
                {incRun ? <b>{RUN_ROLE[tableRole(pl, t.sapTable)]}</b>
                  : t.loadType === "full" && t.full.mode === "truncate_reload"
                    ? <b>emptied, then reloaded{t.dependsOn ? ` for the ${t.dependsOn.parentTable} keys read` : t.filters.length ? " with the rows matching its filters" : " with all rows"}</b>
                    : "rows added"}
              </li>
            ))}
          </ul>
          <p className="subtle small mt-8">No other staging table is touched. A missing table is created.</p>
          {(steps.data ?? []).filter((s) => s.active).length > 0 && <>
            <p className="mt-12">After a successful extraction, these transformation steps rebuild their report tables:</p>
            <ul className="mt-8" style={{ paddingLeft: 18 }}>
              {(steps.data ?? []).filter((s) => s.active).map((s) => <li key={s.id} className="small"><span className="mono">{s.output.schema}.{s.output.table}</span> ← {s.name}</li>)}
            </ul>
          </>}
          {api.mode === "mock" && <div className="mt-12"><Alert kind="warn">Demo mode: the run is simulated. No SAP or PostgreSQL call is made.</Alert></div>}
        </Modal>
      )}
    </>
  );
}

const TABLE_ROLE_SHORT: Record<TableRole, string> = {
  anchor: "Incremental · documents", document: "Incremental · per document", related: "Incremental · refreshed", full: "Full every run",
};
const RUN_ROLE: Record<TableRole, string> = {
  anchor: "rows of the changed documents replaced",
  document: "rows of the changed documents replaced",
  related: "rows used by the changed documents refreshed",
  full: "emptied, then reloaded with all rows",
};

function addDaysIso(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

export function TableConfigTable({ pipeline }: { pipeline: Pipeline }) {
  return (
    <Card tight>
      <div className="table-wrap">
        <table className="dt">
          <thead><tr><th>#</th><th>SAP table</th><th className="num">Columns</th><th>Rows from</th><th>Filters</th><th>Load</th><th>Watermark</th><th>Key</th><th>Target table</th></tr></thead>
          <tbody>
            {pipeline.tables.map((t) => (
              <tr key={t.sapTable}>
                <td className="subtle">{t.extractionOrder}</td>
                <td><span className="mono"><b>{t.sapTable}</b></span><div className="subtle">{t.description}</div></td>
                <td className="num" title={t.allColumns ? "Entire table: every column, including fields SAP adds later" : t.selectedColumns.join(", ")}>{t.allColumns ? <>All <span className="subtle">({t.selectedColumns.length})</span></> : t.selectedColumns.length}</td>
                <td className="small">{t.dependsOn ? <span className="mono">{t.dependsOn.parentTable}.{t.dependsOn.parentField}</span> : <Badge kind="accent">Anchor</Badge>}</td>
                <td className="small mono">{t.filters.length ? t.filters.map((f) => `${f.field} ${f.operator} ${f.param ? `{${f.param}}` : (f.values ?? []).map((v) => `'${v}'`).join(",")}`).join("; ") : "—"}</td>
                <td>{isIncremental(pipeline) ? <Badge kind="info" title="Pipeline load mode: incremental (changed documents)">{TABLE_ROLE_SHORT[tableRole(pipeline, t.sapTable)]}</Badge>
                  : t.loadType === "full" ? <Badge>{t.full.mode === "truncate_reload" ? "Full · truncate" : "Full · append"}</Badge> : <Badge kind="info">Incremental · {t.incremental?.mergeStrategy}</Badge>}</td>
                {isIncremental(pipeline) ? (() => {
                  const role = tableRole(pipeline, t.sapTable);
                  return <>
                    <td className="small">{role === "anchor" ? <>{pipeline.loadState?.watermark ?? "first run pending"} · {pipeline.load!.lookbackDays} d lookback</> : role === "full" ? "—" : <span className="subtle">follows {orderedFirst(pipeline)}</span>}</td>
                    <td className="mono small">{role === "anchor" ? pipeline.load!.documentKey : role === "full" ? "—" : t.dependsOn?.childField ?? "—"}</td>
                  </>;
                })() : <>
                  <td className="small">—</td>
                  <td className="mono small">—</td>
                </>}
                <td className="mono small">{t.targetTable}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

const orderedFirst = (p: Pipeline) => [...p.tables].sort((a, b) => a.extractionOrder - b.extractionOrder)[0]?.sapTable ?? "";
