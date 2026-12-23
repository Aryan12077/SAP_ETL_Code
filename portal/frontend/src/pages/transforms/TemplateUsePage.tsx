/* Use a template: no SQL knowledge needed. Tables are matched to staging, missing ones can be added in one click. */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { useAuth } from "../../components/AuthContext";
import { useCapabilities } from "../../components/AppContext";
import { Alert, Button, Card, ErrorAlert, Field, Loading, PageHeader, useToast } from "../../components/ui";
import { RequirementsTable } from "../../components/transforms/RequirementsTable";
import { PreviewPanel, type PreviewRows, type PreviewTab } from "../../components/transforms/PreviewPanel";
import { addMissingToPipeline } from "../../lib/transforms";
import type { SqlCheck, SqlPreview } from "../../types/domain";

export function TemplateUsePage() {
  const { id = "" } = useParams();
  const [sp, setSp] = useSearchParams();
  const pipelineId = sp.get("pipeline") ?? "";
  const api = useApi();
  const nav = useNavigate();
  const toast = useToast();
  const { can } = useAuth();
  const { capabilities } = useCapabilities();
  const tpl = useAsync(() => api.getTemplate(id), [api, id]);
  const pipelines = useAsync(() => api.listPipelines({}), [api]);
  const pl = pipelines.data?.find((p) => p.id === pipelineId);
  const [params, setParams] = useState<Record<string, string>>({});
  const [name, setName] = useState("");
  const [schema, setSchema] = useState("");
  const [sameAsStaging, setSameAsStaging] = useState(false);   // report schema = the pipeline's staging schema
  const [table, setTable] = useState("");
  const [mode, setMode] = useState<"table" | "view">("table");
  const [uniqueKey, setUniqueKey] = useState("");
  const [check, setCheck] = useState<SqlCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [preview, setPreview] = useState<SqlPreview | null>(null);
  const [previewErr, setPreviewErr] = useState<unknown>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [rows, setRows] = useState<PreviewRows>(10);
  const [ptab, setPtab] = useState<PreviewTab>("data");
  const [busy, setBusy] = useState<string | null>(null);
  const [saveErr, setSaveErr] = useState<unknown>(null);
  // an error about the output no longer applies once the output is changed
  useEffect(() => { setSaveErr(null); }, [schema, table, mode, uniqueKey, name, pipelineId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!tpl.data) return;
    setName(tpl.data.name);
    setTable(tpl.data.outputTable);
    setParams(Object.fromEntries(tpl.data.params.map((p) => [p.name, p.default ?? ""])));
  }, [tpl.data]);
  const reportDefault = pl ? (capabilities?.reportSchemas?.[pl.source.systemType] ?? (pl.source.systemType === "HANA" ? "bi_hana" : "bi_ecc")) : "";
  useEffect(() => { if (pl) { setSchema(reportDefault); setSameAsStaging(false); } }, [pl, capabilities]); // eslint-disable-line react-hooks/exhaustive-deps

  const req = useMemo(() => tpl.data && pipelineId ? { pipelineId, sql: tpl.data.sql, params, paramDefs: tpl.data.params } : null, [tpl.data, pipelineId, params]);
  async function recheck() {
    if (!req) return;
    setChecking(true);
    try { setCheck(await api.checkSql(req)); } catch (e) { setCheck(null); setPreviewErr(e); } finally { setChecking(false); }
  }
  useEffect(() => { setCheck(null); setPreview(null); recheck(); }, [req]); // eslint-disable-line react-hooks/exhaustive-deps

  async function addMissing() {
    if (!check) return;
    setBusy("add");
    try {
      const r = await addMissingToPipeline(api, pipelineId, check);
      if (r.failed.length) toast(`Not in the metadata registry: ${r.failed.join(", ")}`, "err");
      if (r.added.length || r.extended.length) toast(`Pipeline “${r.pipelineName}” updated: ${[...r.added.map((t) => `+${t}`), ...r.extended.map((t) => `${t} (columns)`)].join(", ")}. Run it once to load them.`);
      pipelines.reload();
      await recheck();
    } catch (e) { toast((e as Error).message, "err"); }
    finally { setBusy(null); }
  }
  async function runPreview(n: PreviewRows = rows) {
    if (!req) return;
    setBusy("preview"); setPreviewErr(null); setPtab("data"); setPreviewOpen(true);
    try { setPreview(await api.previewSql({ ...req, limit: n })); } catch (e) { setPreview(null); setPreviewErr(e); } finally { setBusy(null); }
  }
  async function save() {
    if (!tpl.data) return;
    setBusy("save"); setSaveErr(null);
    try {
      await api.createStep(pipelineId, {
        name: name.trim() || tpl.data.name, description: tpl.data.description, sql: tpl.data.sql, params, paramDefs: tpl.data.params,
        templateId: tpl.data.id, templateVersion: tpl.data.version,
        output: { schema, table, mode, uniqueKey: uniqueKey.split(",").map((s) => s.trim()).filter(Boolean) }, active: true,
      });
      toast(`“${name}” added to ${pl?.name}.`);
      nav(`/pipelines/${pipelineId}?tab=transformations`);
    } catch (e) { setSaveErr(e); } finally { setBusy(null); }
  }

  if (tpl.error) return <ErrorAlert error={tpl.error} onRetry={tpl.reload} />;
  if (!tpl.data) return <Loading />;
  const t = tpl.data;
  const errors = check?.issues.filter((i) => i.level === "error") ?? [];
  const gaps = check?.tables.filter((x) => x.status === "missing" || x.status === "missing_columns") ?? [];
  // already configured in the pipeline (e.g. after "Add missing tables") but not in staging yet: only a run is needed
  const configured = (x: (typeof gaps)[number]) => {
    const c = pl?.tables.find((tt) => tt.sapTable === x.sapTable);
    return !!c && (c.allColumns || x.columnsMissing.every((col) => c.selectedColumns.includes(col.toUpperCase())));
  };
  const missingTables = gaps.filter((x) => !configured(x));
  const notLoaded = gaps.filter(configured);
  const systems = pipelines.data?.filter((p) => t.systems.includes(p.source.systemType)) ?? [];

  return (
    <>
      <div className="subtle small"><Link to={`/sql-templates${pipelineId ? `?pipeline=${pipelineId}` : ""}`}>SQL templates</Link> / {t.name}</div>
      <PageHeader title={<>Use template: {t.name} {t.tcode && <span className="mono small" style={{ background: "var(--neutral-soft)", borderRadius: 6, padding: "2px 8px", verticalAlign: "middle" }}>{t.tcode}</span>}</>}
        description={<>{t.description}{t.grain ? ` Grain: ${t.grain}.` : ""}
          {t.kind === "custom" && <span className="subtle"> Custom template by {t.ownerName ?? "unknown"}{t.baseName ? <>, based on “{t.baseName}”</> : null}.</span>}
          {t.kind === "predefined" && can("create") && <> <Link to={`/sql-templates/new?from=${t.id}`} className="small">Need changes? Duplicate as custom</Link></>}</>} />
      <div className="row wrap gap-16" style={{ alignItems: "flex-start" }}>
        <div className="col gap-16" style={{ flex: "999 1 560px", minWidth: 0 }}>
          <Card title="1 · Where is the SAP data?"
            subtitle={pl ? <>Pipeline <b>{pl.name}</b> ({pl.source.systemType === "HANA" ? "S/4HANA" : "ECC"}). Each table the template needs is matched to a staging table automatically.</> : "Choose the pipeline whose staging tables this report reads."}>
            <div className="col gap-12">
              <Field label="Pipeline" required>
                <select className="select" value={pipelineId} onChange={(e) => { const n = new URLSearchParams(sp); n.set("pipeline", e.target.value); setSp(n); }}>
                  <option value="">— select pipeline —</option>
                  {systems.map((p) => <option key={p.id} value={p.id}>{p.name} ({p.source.systemType === "HANA" ? "S/4HANA" : "ECC"})</option>)}
                </select>
              </Field>
              {pipelineId && (checking && !check ? <Loading label="Matching tables…" /> : check && <>
                <RequirementsTable check={check} />
                {missingTables.length > 0 && (
                  <Alert kind="info" title={`${missingTables.length} SAP table${missingTables.length > 1 ? "s" : ""} need${missingTables.length > 1 ? "" : "s"} to be added or extended`}
                    action={can("alter") ? <Button size="sm" variant="primary" loading={busy === "add"} onClick={addMissing}>Add missing tables</Button> : undefined}>
                    One click adds every missing table to <b>{pl?.name}</b>, with the key fields and exactly the columns this template uses (each table is read on its own). Run the pipeline once, then come back.
                    {!can("alter") && " You need the alter permission to change the pipeline."}
                  </Alert>
                )}
                {notLoaded.length > 0 && (
                  <Alert kind="info" title="Added to the pipeline, not loaded yet">
                    {notLoaded.map((x) => x.sapTable).join(", ")}: <b>{pl?.name}</b> now extracts what this template needs. Run the pipeline once
                    (<Link to={`/pipelines/${pipelineId}`}>pipeline page → Run now</Link>), then come back to preview.
                  </Alert>
                )}
                {check.targetReachable === false && <Alert kind="warn">The PostgreSQL target could not be reached, so tables were checked against the pipeline configuration only.</Alert>}
              </>)}
            </div>
          </Card>
          {t.params.length > 0 && (
            <Card title="2 · Settings">
              <div className="form-grid">
                {t.params.map((p) => (
                  <Field key={p.name} className="span-4" label={p.label || p.name} hint={<span className="mono">{`{{${p.name}}}`}</span>}>
                    <input className="input" value={params[p.name] ?? ""} onChange={(e) => setParams({ ...params, [p.name]: e.target.value })} />
                  </Field>
                ))}
              </div>
            </Card>
          )}
          <Card title={`${t.params.length ? 3 : 2} · Output`}>
            <div className="form-grid">
              <Field className="span-6" label="Step name" required><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></Field>
              <Field className="span-6" label="Save as">
                <select className="select" value={mode} onChange={(e) => setMode(e.target.value as "table" | "view")}>
                  <option value="table">Table, rebuilt each run (fast for dashboards)</option>
                  <option value="view">View (always live, no copy)</option>
                </select>
              </Field>
              <Field className="span-4" label="Report schema" required>
                <input className="input mono" value={schema} readOnly={sameAsStaging} onChange={(e) => setSchema(e.target.value.toLowerCase())} />
                {pl?.target.schema && (
                  <label className="row small" style={{ gap: 6, marginTop: 6 }}>
                    <input type="checkbox" checked={sameAsStaging} onChange={(e) => {
                      const on = e.target.checked; setSameAsStaging(on); setSchema(on ? pl.target.schema : reportDefault);
                    }} />
                    Same as the staging schema (<span className="mono">{pl.target.schema}</span>)
                  </label>
                )}
              </Field>
              <Field className="span-4" label="Table name" required><input className="input mono" value={table} onChange={(e) => setTable(e.target.value.toLowerCase())} /></Field>
              <Field className="span-4" label="Unique key (optional)" hint="Columns of the result, comma separated; checked every run">
                <input className="input mono" value={uniqueKey} onChange={(e) => setUniqueKey(e.target.value)} placeholder="e.g. company_code" />
              </Field>
            </div>
          </Card>
          {previewOpen && (
            <PreviewPanel title={name || t.name} busy={busy === "preview"} preview={preview} error={previewErr} check={check}
              tab={ptab} onTab={setPtab} rows={rows} onRows={(n) => { setRows(n); runPreview(n); }} onRerun={() => runPreview()}
              onClose={() => setPreviewOpen(false)} pipelineTables={pl?.tables} />
          )}
        </div>
        <aside className="card" style={{ flex: "1 1 300px", padding: 18 }}>
          <div className="col gap-12">
            <h2 style={{ margin: 0, fontSize: 16 }}>Ready to add?</h2>
            {!pipelineId ? <Alert kind="info">Choose a pipeline first.</Alert>
              : errors.length ? <Alert kind="warn">{errors.length} problem{errors.length > 1 ? "s" : ""} to fix first: {errors[0].message} You can still add the step; it fails until the tables are loaded.</Alert>
              : check ? <Alert kind="ok">All tables are available.</Alert> : null}
            {pl && <div className="small subtle" style={{ lineHeight: 1.6 }}>Runs after <b>{pl.name}</b><br />Writes <span className="mono">{schema}.{table}</span><br />Template version {t.version}; the step keeps its own copy of the SQL.</div>}
            <Button disabled={!pipelineId || !!errors.length} loading={busy === "preview"} onClick={() => runPreview()} icon="play">Preview first {rows} rows</Button>
            {preview && !previewOpen && <Button size="sm" variant="ghost" onClick={() => setPreviewOpen(true)}>Show last preview</Button>}
            <Button variant="primary" disabled={!pipelineId || !can("create") || !table || !schema} loading={busy === "save"} onClick={save}>Add to pipeline</Button>
            {saveErr != null && <ErrorAlert error={saveErr} />}
            {pipelineId && can("create") && <Link className="small" style={{ textAlign: "center" }} to={`/pipelines/${pipelineId}/transformations/new?template=${t.id}`}>Advanced: open in the SQL editor</Link>}
          </div>
        </aside>
      </div>
    </>
  );
}
