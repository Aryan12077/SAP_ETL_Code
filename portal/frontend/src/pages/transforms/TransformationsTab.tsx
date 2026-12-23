/* Pipeline → Transformations: SQL steps that run in PostgreSQL after the extraction, in order. */
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { useAuth } from "../../components/AuthContext";
import { useCapabilities } from "../../components/AppContext";
import { Alert, Badge, Button, Card, EmptyState, ErrorAlert, Loading, RunStatusBadge, useConfirm, useToast } from "../../components/ui";
import { fmtDuration, fmtNum, fmtRelative } from "../../lib/format";
import type { Execution, Pipeline, TransformationStep } from "../../types/domain";

export function TransformationsTab({ pipeline: pl, onRunStarted }: { pipeline: Pipeline; onRunStarted: (e: Execution) => void }) {
  const api = useApi();
  const nav = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const { can } = useAuth();
  const { capabilities: caps } = useCapabilities();
  const steps = useAsync(() => api.listSteps(pl.id, true), [api, pl.id]);
  const templates = useAsync(() => api.listTemplates(), [api]);
  const [busy, setBusy] = useState<string | null>(null);
  const list = steps.data ?? [];
  const active = list.filter((s) => s.active);
  const tplName = (id?: string | null) => templates.data?.find((t) => t.id === id)?.name;

  async function act(key: string, fn: () => Promise<unknown>, ok?: string) {
    setBusy(key);
    try { await fn(); if (ok) toast(ok); steps.reload(); }
    catch (e) { toast((e as Error).message, "err"); }
    finally { setBusy(null); }
  }
  const move = (s: TransformationStep, d: -1 | 1) => {
    const ids = list.map((x) => x.id);
    const i = ids.indexOf(s.id);
    if (i + d < 0 || i + d >= ids.length) return;
    [ids[i], ids[i + d]] = [ids[i + d], ids[i]];
    act(`mv-${s.id}`, () => api.reorderSteps(pl.id, ids));
  };
  async function runNow() {
    setBusy("run");
    try { const e = await api.runTransformations(pl.id); toast("Transformations started."); onRunStarted(e); }
    catch (e) { toast((e as Error).message, "err"); }
    finally { setBusy(null); }
  }

  const outputs = active.map((s) => `${s.output.schema}.${s.output.table}`);
  return (
    <div className="col gap-16">
      <div className="flow" aria-label="Run flow">
        <div className="flow-box">
          <div className="flow-k">1 · EXTRACT</div>
          <div className="mt-4"><b>{pl.tables.length} SAP table{pl.tables.length === 1 ? "" : "s"} → staging</b></div>
          <div className="mono small subtle mt-4">{pl.tables.map((t) => t.sapTable).join(" · ")} → {pl.target.schema}</div>
        </div>
        <div className="flow-arrow" aria-hidden="true">→</div>
        <div className="flow-box on">
          <div className="flow-k" style={{ color: "var(--accent)" }}>2 · TRANSFORM</div>
          <div className="mt-4"><b>{active.length} SQL step{active.length === 1 ? "" : "s"}, in order</b></div>
          <div className="small subtle mt-4">Run inside PostgreSQL after a successful extraction</div>
        </div>
        <div className="flow-arrow" aria-hidden="true">→</div>
        <div className="flow-box">
          <div className="flow-k">3 · PUBLISH</div>
          <div className="mt-4"><b>Report tables for BI</b></div>
          <div className="mono small subtle mt-4">{outputs.length ? outputs.join(" · ") : "—"}</div>
        </div>
      </div>

      {caps?.sqlPreview === false && <Alert kind="warn">Demo mode: SQL preview and transformation runs need a PostgreSQL target. Start the API in live mode to use them.</Alert>}

      <Card tight title="Transformation steps"
        subtitle="A failed step stops the steps after it. Staging stays loaded, and the last good report table is kept."
        actions={<div className="row">
          {can("execute") && active.length > 0 && <Button icon="play" loading={busy === "run"} onClick={runNow}>Run transformations now</Button>}
          {can("create") && <Button icon="search" onClick={() => nav(`/sql-templates?pipeline=${pl.id}`)}>From template</Button>}
          {can("create") && <Button variant="primary" icon="plus" onClick={() => nav(`/pipelines/${pl.id}/transformations/new`)}>Write SQL</Button>}
        </div>}>
        {steps.error && <div style={{ padding: 14 }}><ErrorAlert error={steps.error} onRetry={steps.reload} /></div>}
        {steps.loading && !steps.data ? <Loading label="Checking the steps against the staging tables…" /> : !list.length ? (
          <EmptyState icon="pipeline" title="No transformation steps yet"
            action={can("create") ? <div className="row"><Button onClick={() => nav(`/sql-templates?pipeline=${pl.id}`)}>Pick a template</Button><Button variant="primary" onClick={() => nav(`/pipelines/${pl.id}/transformations/new`)}>Write SQL</Button></div> : undefined}>
            Turn the staging tables into report tables with SQL: start from a template of the PICFARE query library, or write your own SELECT.
          </EmptyState>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table className="dt">
              <thead><tr><th>#</th><th>Step</th><th>Built from</th><th>Output</th><th>Checks</th><th>Last run</th><th /></tr></thead>
              <tbody>
                {list.map((s, i) => {
                  const errs = s.check?.issues.filter((x) => x.level === "error") ?? [];
                  const warns = s.check?.issues.filter((x) => x.level === "warning") ?? [];
                  return (
                    <tr key={s.id} style={{ opacity: s.active ? 1 : 0.55 }}>
                      <td className="subtle">{i + 1}</td>
                      <td><Link to={`/pipelines/${pl.id}/transformations/${s.id}`}><b>{s.name}</b></Link>{!s.active && <> <Badge>Disabled</Badge></>}
                        {s.description && <div className="subtle small">{s.description}</div>}</td>
                      <td>{s.kind === "template" ? <Badge kind="info">{s.templateKind === "custom" ? "Custom template" : "Template"} · {s.templateName ?? tplName(s.templateId) ?? "removed"} v{s.templateVersion}</Badge>
                        : s.templateId ? <Badge>Edited from {s.templateName ?? tplName(s.templateId) ?? "template"}</Badge> : <Badge>Own SQL</Badge>}
                        {s.templateLatestVersion != null && s.templateVersion != null && s.templateLatestVersion > s.templateVersion &&
                          <div><Link to={`/pipelines/${pl.id}/transformations/${s.id}`} className="small" style={{ color: "var(--warn)" }}>Template v{s.templateLatestVersion} available</Link></div>}</td>
                      <td className="mono small">{s.output.schema}.{s.output.table}<div className="subtle" style={{ fontFamily: "var(--font)" }}>{s.output.mode === "view" ? "View" : "Table, rebuilt each run"}</div></td>
                      <td className="small">
                        {errs.length ? <span style={{ color: "var(--err)" }} title={errs.map((x) => x.message).join("\n")}>{errs[0].message}{errs.length > 1 ? ` (+${errs.length - 1})` : ""}</span>
                          : warns.length ? <span style={{ color: "var(--warn)" }}>{warns[0].message}</span>
                          : <span style={{ color: "var(--ok)" }}>Ready</span>}
                      </td>
                      <td className="small">{s.lastRun ? <><RunStatusBadge status={s.lastRun.status} /><div className="subtle">{fmtRelative(s.lastRun.at)}{s.lastRun.rows != null ? ` · ${fmtNum(s.lastRun.rows)} rows` : ""}{s.lastRun.durationMs != null ? ` · ${fmtDuration(s.lastRun.durationMs)}` : ""}</div>
                        {s.lastRun.error && <div className="small" style={{ color: "var(--err)" }}>{s.lastRun.error}</div>}</> : <span className="subtle">Not run yet</span>}</td>
                      <td className="right nowrap">
                        {can("alter") && <>
                          <Button size="sm" variant="ghost" aria-label="Move up" title="Move up" disabled={i === 0} loading={busy === `mv-${s.id}`} onClick={() => move(s, -1)}>↑</Button>
                          <Button size="sm" variant="ghost" aria-label="Move down" title="Move down" disabled={i === list.length - 1} onClick={() => move(s, 1)}>↓</Button>{" "}
                          <Button size="sm" onClick={() => act(`act-${s.id}`, () => api.setStepActive(s.id, !s.active), s.active ? "Step disabled." : "Step enabled.")}>{s.active ? "Disable" : "Enable"}</Button>{" "}
                        </>}
                        <Button size="sm" icon="edit" onClick={() => nav(`/pipelines/${pl.id}/transformations/${s.id}`)}>{can("alter") ? "Open" : "View"}</Button>
                        {can("delete") && <> <Button size="sm" variant="ghost" className="btn-danger" icon="trash" aria-label={`Delete ${s.name}`}
                          onClick={async () => (await confirm({ title: `Delete step “${s.name}”?`, message: `Its report table ${s.output.schema}.${s.output.table} stays in PostgreSQL.`, confirmLabel: "Delete", danger: true })) && act(`del-${s.id}`, () => api.deleteStep(s.id), "Step deleted.")} /></>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
