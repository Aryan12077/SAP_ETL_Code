/* SQL editor with live preview, for a pipeline's transformation step or (admins) a SQL template. */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { useAuth } from "../../components/AuthContext";
import { useCapabilities } from "../../components/AppContext";
import { Alert, Badge, Button, Card, Checkbox, ErrorAlert, Field, Loading, Tabs, useConfirm, useToast } from "../../components/ui";
import { SqlEditor } from "../../components/transforms/SqlEditor";
import { PreviewPanel, PreviewStatus, type PreviewRows, type PreviewTab } from "../../components/transforms/PreviewPanel";
import { SqlDiff } from "../../components/transforms/SqlDiff";
import { ShareTemplateDialog } from "../../components/transforms/ShareTemplateDialog";
import { addMissingToPipeline, MODULE_ORDER, tableFromName } from "../../lib/transforms";
import type { SapSystemType, SqlCheck, SqlPreview, SqlTemplate, StagingTable, TemplateParam, TransformationStep } from "../../types/domain";

/** what "Save as custom template" on a step hands to the template editor */
export interface TemplateDraft { name: string; sql: string; params: TemplateParam[]; description: string; baseTemplateId?: string | null; clientId?: string | null }

const STARTER = `-- One SELECT. {{T001}} = this pipeline's staging copy of SAP table T001.
SELECT
    TRIM(c.bukrs) AS company_code,
    TRIM(c.butxt) AS company_name
FROM {{T001}} c
ORDER BY c.bukrs
`;

function paramsIn(sql: string): string[] {
  const clean = sql.replace(/\/\*[\s\S]*?\*\//g, " ").replace(/--[^\n]*/g, "");
  const out: string[] = [];
  for (const m of clean.matchAll(/\{\{\s*([a-z][a-z0-9_]*)\s*\}\}/g)) if (!out.includes(m[1])) out.push(m[1]);
  return out;
}

export function SqlEditorPage({ mode }: { mode: "step" | "template" }) {
  const { pid = "", sid, tid } = useParams();
  const [sp] = useSearchParams();
  const api = useApi();
  const nav = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const { can, isAdmin } = useAuth();
  const { capabilities } = useCapabilities();
  const location = useLocation();
  const isNew = mode === "step" ? !sid : !tid;
  const [tpl, setTpl] = useState<SqlTemplate | null>(null);
  const editable = mode === "template" ? (isNew ? can("create") : !!tpl?.canEdit) : (isNew ? can("create") : can("alter"));
  // the template this SQL is compared with: the base of a custom template, the source of a duplicate,
  // or (steps) the template the step came from, as it is now
  const [base, setBase] = useState<SqlTemplate | null>(null);
  const [fromId, setFromId] = useState<string | null>(null);
  const [clientId, setClientId] = useState<string>("");
  const [view, setView] = useState<"sql" | "base" | "diff">("sql");
  const [rebase, setRebase] = useState(false);
  const [sharing, setSharing] = useState(false);
  const clients = useAsync(() => mode === "template" ? api.listClients() : Promise.resolve([]), [api, mode]);

  // what we edit
  const [sql, setSql] = useState("");
  // the SQL as loaded (or last saved): leaving with other SQL asks first
  const cleanSql = useRef<string | null>(null);
  const loadSql = (x: string) => { cleanSql.current = x; setSql(x); };
  const dirty = cleanSql.current !== null && sql !== cleanSql.current;
  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [paramVals, setParamVals] = useState<Record<string, string>>({});
  const [paramDefs, setParamDefs] = useState<TemplateParam[]>([]);
  const [outSchema, setOutSchema] = useState("");
  const [sameAsStaging, setSameAsStaging] = useState(false);   // report schema = the pipeline's staging schema
  const [outTable, setOutTable] = useState("");
  const [outMode, setOutMode] = useState<"table" | "view">("table");
  const [uniqueKey, setUniqueKey] = useState("");
  const [templateId, setTemplateId] = useState<string | null>(null);
  const [templateVersion, setTemplateVersion] = useState<number | null>(null);
  const [step, setStep] = useState<TransformationStep | null>(null);
  // template-only fields
  const [tModule, setTModule] = useState("Masters");
  const [tSystems, setTSystems] = useState<SapSystemType[]>(["ECC", "HANA"]);
  const [tTcode, setTTcode] = useState("");
  const [tGrain, setTGrain] = useState("");
  const [tVersion, setTVersion] = useState<number | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [loadErr, setLoadErr] = useState<unknown>(null);
  // the pipeline whose staging tables the SQL runs against (fixed for steps, chosen for templates)
  const [previewPid, setPreviewPid] = useState(pid || sp.get("pipeline") || "");
  const pipelines = useAsync(() => api.listPipelines({}), [api]);
  const pl = pipelines.data?.find((p) => p.id === (mode === "step" ? pid : previewPid));

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        if (mode === "step" && sid) {
          const s = await api.getStep(sid);
          if (!alive) return;
          setStep(s); loadSql(s.sql); setName(s.name); setDescription(s.description);
          setParamVals(Object.fromEntries(Object.entries(s.params).map(([k, v]) => [k, v ?? ""]))); setParamDefs(s.paramDefs);
          setOutSchema(s.output.schema); setOutTable(s.output.table); setOutMode(s.output.mode); setUniqueKey(s.output.uniqueKey.join(", "));
          setTemplateId(s.templateId ?? null); setTemplateVersion(s.templateVersion ?? null);
          if (s.templateId && !s.templateDeleted) api.getTemplate(s.templateId).then((t) => alive && setBase(t)).catch(() => undefined);
        } else if (mode === "step") {
          const fromTpl = sp.get("template");
          if (fromTpl) {
            const t = await api.getTemplate(fromTpl);
            if (!alive) return;
            loadSql(t.sql); setName(t.name); setDescription(t.description); setParamDefs(t.params);
            setParamVals(Object.fromEntries(t.params.map((p) => [p.name, p.default ?? ""])));
            setOutTable(t.outputTable); setTemplateId(t.id); setTemplateVersion(t.version); setBase(t);
          } else { loadSql(STARTER); setName("New step"); }
        } else if (tid) {
          const t = await api.getTemplate(tid);
          if (!alive) return;
          setTpl(t); fill(t); setTVersion(t.version); setClientId(t.clientId ?? "");
          if (t.baseTemplateId) api.getTemplate(t.baseTemplateId).then((b) => alive && setBase(b)).catch(() => undefined);
        } else {
          const from = sp.get("from");
          const draft = (location.state as { draft?: TemplateDraft } | null)?.draft;
          if (from) {
            const t = await api.getTemplate(from);
            if (!alive) return;
            fill(t); setName(`${t.name} – my version`); setBase(t); setFromId(t.id); setView("base");
          } else if (draft) {
            loadSql(draft.sql); setName(draft.name); setDescription(draft.description); setParamDefs(draft.params);
            setParamVals(Object.fromEntries(draft.params.map((p) => [p.name, p.default ?? ""])));
            setOutTable(tableFromName(draft.name)); setClientId(draft.clientId ?? "");
            if (draft.baseTemplateId) {
              const b = await api.getTemplate(draft.baseTemplateId).catch(() => null);
              if (!alive) return;
              if (b) { setBase(b); setFromId(b.id); setTModule(b.module); setTSystems(b.systems); setTTcode(b.tcode ?? ""); setTGrain(b.grain); }
            }
          } else { loadSql(STARTER); setName(""); }
          setLoaded(true);
        }
        if (alive) setLoaded(true);
      } catch (e) { if (alive) setLoadErr(e); }
    })();
    function fill(t: SqlTemplate) {
      loadSql(t.sql); setName(t.name); setDescription(t.description); setParamDefs(t.params);
      setParamVals(Object.fromEntries(t.params.map((p) => [p.name, p.default ?? ""])));
      setOutTable(t.outputTable); setTModule(t.module); setTSystems(t.systems); setTTcode(t.tcode ?? ""); setTGrain(t.grain);
    }
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, mode, sid, tid, sp, location.state]);

  useEffect(() => {   // a new custom template belongs to the client of the pipeline it is tried on, unless chosen
    if (mode === "template" && isNew && loaded && pl && !clientId) setClientId(pl.clientId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, isNew, pl, loaded]);
  useEffect(() => { setSaveErr(null); }, [sql, name]);   // an old save error no longer applies
  useEffect(() => {
    if (mode === "step" && pl && !outSchema) setOutSchema(capabilities?.reportSchemas?.[pl.source.systemType] ?? (pl.source.systemType === "HANA" ? "bi_hana" : "bi_ecc"));
  }, [mode, pl, capabilities, outSchema]);

  // parameters follow the SQL
  const pnames = useMemo(() => paramsIn(sql), [sql]);
  const defs: TemplateParam[] = pnames.map((n) => paramDefs.find((d) => d.name === n) ?? { name: n, label: n, default: "" });
  const values = Object.fromEntries(pnames.map((n) => [n, paramVals[n] ?? defs.find((d) => d.name === n)?.default ?? ""]));

  // staging browser
  const runPid = mode === "step" ? pid : previewPid;
  const staging = useAsync(() => runPid ? api.stagingTables(runPid) : Promise.resolve([] as StagingTable[]), [api, runPid]);
  const insert = useRef<(t: string) => void>(() => undefined);
  const setInsert = useCallback((fn: (t: string) => void) => { insert.current = fn; }, []);

  // check / preview
  const [tab, setTab] = useState<PreviewTab>("data");
  /** the data preview opens over the page; the editor can be expanded to the whole window */
  const [previewOpen, setPreviewOpen] = useState(false);
  const [rows, setRows] = useState<PreviewRows>(10);
  const [expanded, setExpanded] = useState(false);
  const [check, setCheck] = useState<SqlCheck | null>(null);
  const [preview, setPreview] = useState<SqlPreview | null>(null);
  const [runErr, setRunErr] = useState<unknown>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [saveErr, setSaveErr] = useState<unknown>(null);
  const req = () => ({ pipelineId: runPid, sql, params: values, paramDefs: defs });

  async function addMissing() {
    if (!check || !runPid) return;
    setBusy("add");
    try {
      const r = await addMissingToPipeline(api, runPid, check);
      if (r.failed.length) toast(`Not in the metadata registry: ${r.failed.join(", ")}`, "err");
      if (r.added.length || r.extended.length)
        toast(`Pipeline “${r.pipelineName}” updated: ${[...r.added.map((t) => `+${t}`), ...r.extended.map((t) => `${t} (columns)`)].join(", ")}. Run it once (Run now) to load them.`);
      else if (!r.failed.length) toast("Nothing to add: the pipeline already selects these columns. Run it once so staging gets them.");
      staging.reload();
      pipelines.reload();
      setCheck(await api.checkSql(req()));
    } catch (e) { toast((e as Error).message, "err"); }
    finally { setBusy(null); }
  }

  async function doCheck() {
    if (!runPid) return;
    setBusy("check"); setTab("checks"); setPreviewOpen(true);
    try { setCheck(await api.checkSql(req())); } catch (e) { setRunErr(e); } finally { setBusy(null); }
  }
  async function doPreview(n: PreviewRows = rows) {
    if (!runPid) { toast("Choose a pipeline to preview against.", "err"); return; }
    setBusy("preview"); setRunErr(null); setTab("data"); setPreviewOpen(true);
    try {
      const [c, p] = await Promise.allSettled([api.checkSql(req()), api.previewSql({ ...req(), limit: n })]);
      if (c.status === "fulfilled") setCheck(c.value);
      if (p.status === "fulfilled") { setPreview(p.value); setTab("data"); }
      else { setPreview(null); setRunErr(p.reason); setTab(c.status === "fulfilled" && !c.value.ok ? "checks" : "data"); }
    } finally { setBusy(null); }
  }
  async function convert() {
    const r = await api.convertSql(sql);
    setSql(r.sql);
    toast(r.tables.length ? `Replaced staging names with placeholders: ${r.tables.join(", ")}` : "No hardcoded staging table names found.");
  }
  async function save() {
    setBusy("save"); setSaveErr(null);
    try {
      if (mode === "template") {
        const body = { name, module: tModule, systems: tSystems, tcode: tTcode || null, description, grain: tGrain, sql,
          params: defs.map((d) => ({ ...d, default: values[d.name] ?? d.default ?? "" })), outputTable: outTable || tableFromName(name),
          clientId: clientId || null };
        const t = tid ? await api.updateTemplate(tid, { ...body, rebase }) : await api.createTemplate({ ...body, baseTemplateId: fromId });
        toast(`Custom template “${t.name}” saved (version ${t.version}).${tid ? "" : " Only you and administrators can see it."}`);
        nav("/sql-templates");
      } else {
        const body = { name, description, sql, params: values, paramDefs: defs, templateId, templateVersion,
          edited: !!templateId && (step ? step.kind === "sql" || step.sql !== sql : true),
          output: { schema: outSchema, table: outTable || tableFromName(name), mode: outMode, uniqueKey: uniqueKey.split(",").map((s) => s.trim()).filter(Boolean) },
          active: step?.active ?? true };
        const s = sid ? await api.updateStep(sid, body) : await api.createStep(pid, body);
        toast(`Step “${s.name}” saved (version ${s.version}).`);
        nav(`/pipelines/${pid}?tab=transformations`);
      }
    } catch (e) { setSaveErr(e); } finally { setBusy(null); }
  }

  async function remove() {
    if (!tpl || !(await confirm({ title: `Delete the custom template “${tpl.name}”?`, message: "Steps already made from it keep their own copy of the SQL.", confirmLabel: "Delete", danger: true }))) return;
    setBusy("delete");
    try { await api.deleteTemplate(tpl.id); toast(`Template “${tpl.name}” deleted.`); nav("/sql-templates"); }
    catch (e) { setSaveErr(e); } finally { setBusy(null); }
  }
  function loadLatestTemplate() {
    if (!base) return;
    setSql(base.sql); setParamDefs(base.params); setTemplateVersion(base.version);
    toast(`Template “${base.name}” v${base.version} loaded into the editor. Preview it, then save the step.`);
    setView("sql");
  }
  function saveAsTemplate() {
    const draft: TemplateDraft = { name: `${name} (template)`, sql, description,
      params: defs.map((d) => ({ ...d, default: values[d.name] ?? d.default ?? "" })),
      baseTemplateId: base?.kind === "predefined" ? base.id : base?.baseTemplateId ?? base?.id ?? null, clientId: pl?.clientId ?? null };
    nav("/sql-templates/new", { state: { draft } });
  }

  if (loadErr) return <ErrorAlert error={loadErr} />;
  if (!loaded) return <Loading />;
  const back = mode === "step" ? `/pipelines/${pid}?tab=transformations` : "/sql-templates";
  const errors = check?.issues.filter((i) => i.level === "error") ?? [];
  const showTabs = !!base && (mode === "template" ? (isNew || tpl?.kind === "custom") : true);
  const viewTabs = (
    <Tabs value={view} onChange={setView} tabs={[
      { value: "sql", label: mode === "step" ? "Step SQL" : "Your SQL" },
      { value: "base", label: <>{mode === "step" ? "Template" : "Base template"}: {base?.name} <span className="subtle">v{base?.version}</span></> },
      { value: "diff", label: "Differences" },
    ]} />
  );
  const lineCount = (view === "base" && base ? base.sql : sql).split("\n").length;
  /** the same editor on the page and in the expanded window (only one is mounted at a time) */
  const editorView = (big: boolean) => view === "base" && base ? <SqlEditor value={base.sql} readOnly fill />
    : view === "diff" && base ? <div className="sql-diff-wrap"><SqlDiff base={base.sql} mine={sql} baseLabel={base.name} mineLabel={mode === "step" ? "This step" : "Yours"} /></div>
    : <SqlEditor value={sql} onChange={editable ? setSql : undefined} readOnly={!editable} onRun={() => doPreview()} insertRef={setInsert} fill autoFocus={big} />;
  const stagingList = (staging.loading && !staging.data ? <Loading /> : (staging.data ?? []).map((t) => <StagingNode key={t.sapTable} t={t} onInsert={(x) => insert.current(x)} />));

  return (
    <div className="col gap-16">
      <div className="row wrap gap-12" style={{ alignItems: "center" }}>
        <Link to={back} className="small" onClick={async (e) => {
          if (!dirty) return;
          e.preventDefault();
          if (await confirm({ title: "Leave without saving?", message: "The SQL was changed and not saved. Leaving discards the change.", confirmLabel: "Discard and leave", cancelLabel: "Stay", danger: true })) {
            cleanSql.current = null; nav(back);
          }
        }}>← {mode === "step" ? (pl?.name ?? "Pipeline") : "SQL templates"}</Link>
        <input className="input" aria-label={mode === "step" ? "Step name" : "Template name"} value={name} placeholder={mode === "step" ? "Step name" : "Template name"}
          readOnly={!editable} onChange={(e) => setName(e.target.value)} style={{ maxWidth: 320, fontWeight: 600, fontSize: 16 }} />
        {mode === "step" && step && <Badge>v{step.version}</Badge>}
        {mode === "template" && tVersion && <Badge>v{tVersion}</Badge>}
        {mode === "template" && <Badge kind={tpl?.kind === "predefined" ? "outline" : "info"}>{tpl?.kind === "predefined" ? "Predefined" : `Custom${tpl?.ownerName ? ` · ${tpl.mine ? "yours" : tpl.ownerName}` : ""}`}</Badge>}
        {mode === "step" && templateId && <Badge kind="info">{step?.kind === "sql" || (step && step.sql !== sql) || (!step) ? "From template, edited" : `Template v${templateVersion}`}</Badge>}
        <div style={{ flex: 1 }} />
        {editable && <Button size="sm" variant="ghost" onClick={convert} title="Turn sap_stg_hana.&quot;stg_sap_MM_mara&quot; into {{MARA}}">Convert staging names</Button>}
        <Button size="sm" loading={busy === "check"} onClick={doCheck} disabled={!runPid}>Check</Button>
        <Button size="sm" icon="play" loading={busy === "preview"} onClick={() => doPreview()} disabled={!runPid || capabilities?.sqlPreview === false}
          title={`First ${rows} rows (Ctrl+Enter)`}>Preview</Button>
        {mode === "template" && tpl && can("create") && <Button size="sm" onClick={() => nav(`/sql-templates/new?from=${tpl.id}`)}>Duplicate as custom</Button>}
        {mode === "template" && tpl?.kind === "custom" && isAdmin && <Button size="sm" onClick={() => setSharing(true)}>Share…</Button>}
        {mode === "template" && tpl && editable && <Button size="sm" variant="ghost" icon="trash" loading={busy === "delete"} onClick={remove}>Delete</Button>}
        {mode === "step" && can("create") && <Button size="sm" onClick={saveAsTemplate} title="Keep this SQL as your own custom template">Save as custom template</Button>}
        {editable && <Button size="sm" variant="primary" loading={busy === "save"} onClick={save} disabled={!name.trim()}>Save {mode === "step" ? "step" : isNew ? "custom template" : "template"}</Button>}
      </div>
      {!editable && mode === "template" && tpl?.kind === "predefined" && <Alert kind="info" title="Predefined template — read only">Predefined templates ship with the portal and never change here, so every pipeline can rely on them.{can("create") ? " Choose “Duplicate as custom” to make your own version; the original stays next to it for reference." : ""}</Alert>}
      {!editable && mode === "template" && tpl?.kind === "custom" && <Alert kind="info">Read only: this custom template belongs to {tpl.ownerName ?? "another user"}{tpl.sharedToMe ? " and was shared with you" : ""}. Only the owner or an administrator can change it.{can("create") ? " Use “Duplicate as custom” for your own version." : ""}</Alert>}
      {!editable && mode === "step" && <Alert kind="info">Read only: you need the {isNew ? "create" : "alter"} permission to change this.</Alert>}
      {mode === "template" && isNew && base && <Alert kind="info" title={`Your version of “${base.name}”`}>Change the query below and save it under its own name. The original “{base.name}” stays as it is; it is shown under <b>Base template</b> and <b>Differences</b>. A copy that is identical to the original is not saved.</Alert>}
      {mode === "template" && tpl?.kind === "custom" && base && tpl.baseVersion != null && base.version > tpl.baseVersion && (
        <Alert kind="warn" title={`“${base.name}” changed since you based this template on it (v${tpl.baseVersion} → v${base.version})`}
          action={editable ? <Checkbox checked={rebase} onChange={setRebase} label={<span className="small">Mark as reviewed when I save</span>} /> : undefined}>
          Open <b>Differences</b> to compare your SQL with the current version, and copy over what you need.
        </Alert>
      )}
      {mode === "step" && step && step.templateDeleted && <Alert kind="info">The template this step came from was deleted. The step keeps its own copy of the SQL and keeps working.</Alert>}
      {mode === "step" && step && base && step.templateVersion != null && base.version > step.templateVersion && (
        <Alert kind="warn" title={`Template “${base.name}” has a newer version (v${step.templateVersion} → v${base.version})`}
          action={editable ? <Button size="sm" onClick={loadLatestTemplate}>Load v{base.version} into the editor</Button> : undefined}>
          This step keeps running its own copy until you load the new version and save. Compare them under <b>Differences</b>.
        </Alert>
      )}
      {capabilities?.sqlPreview === false && <Alert kind="warn">Demo mode: preview shows generated sample rows.</Alert>}
      {saveErr != null && <ErrorAlert error={saveErr} />}

      <div className="editor-layout">
        <Card tight title="Staging tables" subtitle={runPid ? "Click a table to insert its placeholder, a column to insert its name." : "Choose a pipeline to see its staging tables."}>
          <div className="staging-tree" style={{ padding: "6px 8px 10px" }}>
            {mode === "template" && (
              <Field label="Preview against pipeline">
                <select className="select" value={previewPid} onChange={(e) => setPreviewPid(e.target.value)}>
                  <option value="">— choose —</option>
                  {pipelines.data?.filter((p) => tSystems.includes(p.source.systemType)).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
              </Field>
            )}
            {!expanded && stagingList}
            {runPid && staging.loading && <div className="subtle small">Loading the pipeline's staging tables…</div>}
            {!staging.loading && staging.data && !staging.data.length && runPid && <div className="subtle small">This pipeline has no tables yet.</div>}
          </div>
        </Card>

        <div className="col gap-12" style={{ minWidth: 0 }}>
          <div className="editor-bar">
            {showTabs ? viewTabs : <span className="small subtle" style={{ flex: 1 }}>{mode === "step" ? "Step SQL" : "SQL"}</span>}
            <span className="subtle small nowrap">{lineCount} lines</span>
            <Button size="sm" icon="expand" onClick={() => setExpanded(true)} title="Open the editor over the whole window">Expand</Button>
          </div>
          <div className="editor-pane">{!expanded && editorView(false)}</div>
          <Card tight>
            <div className="preview-strip">
              <PreviewStatus busy={busy === "preview"} preview={preview} rows={rows} />
              {check && errors.length > 0 && <Badge kind="err">{errors.length} check error{errors.length > 1 ? "s" : ""}</Badge>}
              <div style={{ flex: 1 }} />
              {(preview || check || runErr != null) && <Button size="sm" onClick={() => setPreviewOpen(true)}>Show results</Button>}
            </div>
          </Card>
        </div>

        <div className="col gap-12">
          {mode === "step" ? (
            <Card title="Output">
              <div className="col gap-12">
                <Field label="Report schema" required>
                  <input className="input mono" value={outSchema} readOnly={!editable || sameAsStaging} onChange={(e) => setOutSchema(e.target.value.toLowerCase())} />
                  {pl?.target.schema && (
                    <label className="row small" style={{ gap: 6, marginTop: 6 }}>
                      <input type="checkbox" checked={sameAsStaging} disabled={!editable} onChange={(e) => {
                        const on = e.target.checked; setSameAsStaging(on);
                        setOutSchema(on ? pl.target.schema : (capabilities?.reportSchemas?.[pl.source.systemType] ?? (pl.source.systemType === "HANA" ? "bi_hana" : "bi_ecc")));
                      }} />
                      Same as the staging schema (<span className="mono">{pl.target.schema}</span>)
                    </label>
                  )}
                </Field>
                <Field label="Table name" required><input className="input mono" value={outTable} placeholder={tableFromName(name || "report")} readOnly={!editable} onChange={(e) => setOutTable(e.target.value.toLowerCase())} /></Field>
                <Field label="Save as">
                  <select className="select" value={outMode} disabled={!editable} onChange={(e) => setOutMode(e.target.value as "table" | "view")}>
                    <option value="table">Table, rebuilt each run</option><option value="view">View</option>
                  </select>
                </Field>
                <Field label="Unique key (checked every run)" hint="Result columns, comma separated. Optional.">
                  <input className="input mono" value={uniqueKey} readOnly={!editable} onChange={(e) => setUniqueKey(e.target.value)} />
                </Field>
                <Field label="Description"><input className="input" value={description} readOnly={!editable} onChange={(e) => setDescription(e.target.value)} /></Field>
              </div>
            </Card>
          ) : (
            <Card title="Template">
              <div className="col gap-12">
                {(isNew || tpl?.kind === "custom") && (
                  <Field label="Client" hint="Optional. Lets administrators group templates by client.">
                    <select className="select" value={clientId} disabled={!editable} onChange={(e) => setClientId(e.target.value)}>
                      <option value="">— any client —</option>
                      {clients.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                  </Field>
                )}
                <Field label="Module"><select className="select" value={tModule} disabled={!editable} onChange={(e) => setTModule(e.target.value)}>{MODULE_ORDER.map((m) => <option key={m}>{m}</option>)}</select></Field>
                <Field label="SAP systems">
                  <div className="row">{(["ECC", "HANA"] as SapSystemType[]).map((s) => (
                    <label key={s} className="row small" style={{ gap: 4 }}><input type="checkbox" checked={tSystems.includes(s)} disabled={!editable}
                      onChange={(e) => setTSystems(e.target.checked ? [...tSystems, s] : tSystems.filter((x) => x !== s))} />{s === "HANA" ? "S/4HANA" : "ECC"}</label>))}</div>
                </Field>
                <Field label="T-code"><input className="input mono" value={tTcode} readOnly={!editable} onChange={(e) => setTTcode(e.target.value.toUpperCase())} /></Field>
                <Field label="Grain" hint="One row per …"><input className="input" value={tGrain} readOnly={!editable} onChange={(e) => setTGrain(e.target.value)} /></Field>
                <Field label="Default table name"><input className="input mono" value={outTable} readOnly={!editable} onChange={(e) => setOutTable(e.target.value.toLowerCase())} /></Field>
                <Field label="Description"><textarea className="input" rows={3} value={description} readOnly={!editable} onChange={(e) => setDescription(e.target.value)} /></Field>
              </div>
            </Card>
          )}
          <Card title="Parameters" subtitle={<>Write <span className="mono">{"{{name}}"}</span> in lower case for a value, upper case for an SAP table.</>}>
            {defs.length ? (
              <div className="col gap-12">
                {defs.map((d) => (
                  <Field key={d.name} label={<span className="mono">{d.name}</span>}>
                    <div className="col" style={{ gap: 6 }}>
                      {mode === "template" && <input className="input" placeholder="Label shown to users" value={d.label === d.name ? "" : d.label} readOnly={!editable}
                        onChange={(e) => setParamDefs([...paramDefs.filter((x) => x.name !== d.name), { ...d, label: e.target.value || d.name }])} />}
                      <input className="input mono" placeholder={mode === "template" ? "Default value" : "Value"} value={values[d.name] ?? ""} readOnly={!editable}
                        onChange={(e) => setParamVals({ ...paramVals, [d.name]: e.target.value })} />
                    </div>
                  </Field>
                ))}
              </div>
            ) : <div className="subtle small">None.</div>}
          </Card>
          {mode === "step" && step?.history && step.history.length > 0 && (
            <Card title="Earlier versions">
              <div className="col gap-8">
                {step.history.slice(0, 8).map((h) => (
                  <div key={h.version} className="row between small">
                    <span>v{h.version}<span className="subtle"> · {h.savedBy ?? ""}</span></span>
                    {editable && <Button size="sm" variant="ghost" onClick={() => { setSql(h.sql); toast(`Version ${h.version} loaded into the editor; save to keep it.`); }}>Load</Button>}
                  </div>
                ))}
              </div>
            </Card>
          )}
          <Card title="Rules">
            <ul className="small subtle" style={{ margin: 0, paddingLeft: 18, lineHeight: 1.6 }}>
              <li>Write one SELECT (or WITH … SELECT); the portal creates and fills the table.</li>
              <li>INSERT, UPDATE, DELETE, DROP and other changes are refused.</li>
              <li>Preview is read-only: the first 10 rows by default (50 or 100 on request), at most {30} seconds.</li>
              <li>Report tables can go into any schema, the staging schema included, but never over a staging table or a table the portal did not build.</li>
            </ul>
          </Card>
        </div>
      </div>
      {expanded && (
        <EditorWindow title={name || (mode === "step" ? "Step SQL" : "SQL")} onClose={() => setExpanded(false)} blocked={previewOpen}
          tabs={showTabs ? viewTabs : null} lines={lineCount} staging={stagingList}
          actions={<>
            <Button size="sm" loading={busy === "check"} onClick={doCheck} disabled={!runPid}>Check</Button>
            <Button size="sm" icon="play" loading={busy === "preview"} onClick={() => doPreview()} disabled={!runPid || capabilities?.sqlPreview === false} title={`First ${rows} rows (Ctrl+Enter)`}>Preview</Button>
          </>}
          save={editable ? <Button variant="primary" loading={busy === "save"} onClick={save} disabled={!name.trim()}>Save {mode === "step" ? "step" : isNew ? "custom template" : "template"}</Button> : null}
          status={<PreviewStatus busy={busy === "preview"} preview={preview} rows={rows} />}>
          {editorView(true)}
        </EditorWindow>
      )}
      {previewOpen && (
        <PreviewPanel title={name || "query"} busy={busy === "preview" || busy === "check"} preview={preview} error={runErr} check={check}
          tab={tab} onTab={setTab} rows={rows} onRows={(n) => { setRows(n); doPreview(n); }} onRerun={() => (tab === "checks" ? doCheck() : doPreview())}
          onClose={() => setPreviewOpen(false)}
          onAddMissing={runPid && can("alter") ? addMissing : undefined} addingMissing={busy === "add"} pipelineTables={pl?.tables} />
      )}
      {sharing && tpl && <ShareTemplateDialog t={tpl} onClose={() => setSharing(false)} onDone={(t) => { setSharing(false); setTpl({ ...tpl, ...t }); }} />}
    </div>
  );
}

function StagingNode({ t, onInsert }: { t: StagingTable; onInsert: (text: string) => void }) {
  const [open, setOpen] = useState(t.own);
  return (
    <div>
      <div className="row" style={{ gap: 2 }}>
        <button type="button" className="tbl" style={{ width: 22, padding: "5px 2px" }} aria-label={open ? "Collapse" : "Expand"} onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}</button>
        <button type="button" className="tbl" title={`${t.schema}.${t.table}${t.own ? "" : ` (pipeline ${t.pipelineName})`}`} onClick={() => onInsert(`{{${t.sapTable}}}`)}>
          {t.sapTable} <span className="subtle" style={{ fontFamily: "var(--font)", fontWeight: 400 }}>{t.own ? t.description : `from ${t.pipelineName}`}</span>
        </button>
      </div>
      {open && t.columns.map((c) => (
        <button key={c.name} type="button" className="col" onClick={() => onInsert(c.name)} title={`${c.description ? `${c.description} (${c.name})` : c.name} — click to insert ${c.name}`}>
          {c.description
            ? <><span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 150 }}>{c.description}</span>
                <span className="mono subtle">{c.name}{c.isKey && <b style={{ fontFamily: "var(--font)", fontSize: 10 }}> KEY</b>}</span></>
            : <span className="mono">{c.name}{c.isKey && <b className="subtle" style={{ fontFamily: "var(--font)", fontSize: 10 }}> KEY</b>}</span>}
        </button>
      ))}
    </div>
  );
}

/** The editor over the whole window, for reading or writing long queries. Closing keeps the edits in the
 *  editor (they are saved only with Save); Esc closes it unless the data preview is open on top. */
function EditorWindow({ title, tabs, lines, staging, actions, save, status, onClose, blocked, children }: {
  title: string; tabs: ReactNode; lines: number; staging: ReactNode; actions: ReactNode; save: ReactNode; status: ReactNode;
  onClose: () => void; blocked: boolean; children: ReactNode;
}) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === "Escape" && !blocked) onClose(); };
    window.addEventListener("keydown", h);
    document.body.style.overflow = "hidden";
    return () => { window.removeEventListener("keydown", h); document.body.style.overflow = ""; };
  }, [onClose, blocked]);
  return (
    <div className="overlay-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="overlay editor" role="dialog" aria-modal="true" aria-label="SQL editor">
        <div className="overlay-head">
          <h2>{title}</h2>
          <span className="subtle small">{lines} lines</span>
          <div style={{ flex: 1 }} />
          {actions}
          <Button size="sm" variant="ghost" icon="collapse" onClick={onClose} title="Back to the page (Esc)">Collapse</Button>
        </div>
        <div className="overlay-body" style={{ display: "grid", gridTemplateColumns: "250px minmax(0, 1fr)", gap: 12 }}>
          <div className="staging-tree" style={{ maxHeight: "none", overflow: "auto", borderRight: "1px solid var(--border)", paddingRight: 8 }}>
            <div className="subtle small" style={{ padding: "2px 6px 8px" }}>Staging tables: click to insert</div>
            {staging}
          </div>
          <div style={{ display: "flex", flexDirection: "column", minHeight: 0, gap: 8 }}>
            {tabs && <div className="editor-bar">{tabs}</div>}
            <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>{children}</div>
          </div>
        </div>
        <div className="overlay-foot">
          {status}
          <div style={{ flex: 1 }} />
          <span className="subtle small">Close keeps your edits in the editor; they are stored only when you save.</span>
          <Button onClick={onClose}>Close</Button>
          {save}
        </div>
      </div>
    </div>
  );
}
