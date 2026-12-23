/* Create / edit pipeline wizard — container: data loading, draft state, step navigation. */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import type { Pipeline, PipelineInput, SqlTemplate, TableMeta } from "../../types/domain";
import { clonePipeline, emptyPipeline, retargetAll, suggestPrefix, TCODE_HINTS } from "../../state/wizard";
import { validatePipelineInput } from "../../state/validation";
import { applyReport, buildReports, templateFor } from "../../lib/reports";
import { useCapabilities } from "../../components/AppContext";
import { Alert, Button, ErrorAlert, Icon, Loading, PageHeader, useConfirm } from "../../components/ui";
import { Step1Details, Step2Source, Step3Target, Step4Tables, Step5Strategy, Step6Review, type StepProps } from "./Steps";

const STEPS = [
  { n: 1, title: "Client & pipeline", sub: "Who and what" },
  { n: 2, title: "SAP source", sub: "ECC or S/4HANA" },
  { n: 3, title: "PostgreSQL target", sub: "Schema & naming" },
  { n: 4, title: "Tables & columns", sub: "Discover and select" },
  { n: 5, title: "Load strategy", sub: "Full or incremental" },
  { n: 6, title: "Review & save", sub: "Validate, draft, activate" },
];

function toInput(p: Pipeline): PipelineInput {
  const { id: _i, status: _s, version: _v, createdAt: _c, updatedAt: _u, lastExecution: _l, ...input } = p;
  return clonePipeline(input);
}

export function PipelineWizardPage() {
  const confirm = useConfirm();
  const { id: editId } = useParams();
  const api = useApi();
  const nav = useNavigate();
  const { capabilities } = useCapabilities();

  const clients = useAsync(() => api.listClients(), [api]);
  const sap = useAsync(() => api.listSapConnections(), [api]);
  const pg = useAsync(() => api.listPgConnections(), [api]);
  const pipelines = useAsync(() => api.listPipelines(), [api]);
  const templatesQ = useAsync(() => api.listTemplates(), [api]);

  const [search] = useSearchParams();
  // "+ Pipeline" on the SAP T-codes page: /pipelines/new?tcode=IW39&system=HANA
  const [draft, setDraft] = useState<PipelineInput>(() => {
    const d = emptyPipeline();
    const tcode = (!editId && search.get("tcode")?.toUpperCase()) || "";
    const sys = search.get("system");
    if (sys === "ECC" || sys === "HANA") {
      d.source.systemType = sys;
      d.target.schema = sys === "HANA" ? "sap_stg_hana" : "sap_stg_ecc";
    }
    if (tcode) {
      d.tcode = tcode;
      d.target.prefix = suggestPrefix(tcode);
      retargetAll(d);
      const h = TCODE_HINTS.find((x) => x.tcode === tcode);
      if (h) { d.module = h.module; d.selection.unitType = h.unitType; }
    }
    return d;
  });
  useEffect(() => {
    if (editId || !draft.tcode || draft.name) return;
    let alive = true;
    api.getTcode(draft.tcode).then((t) => {
      if (alive && t.description && t.description !== "No Description")
        setDraft((d) => (d.name ? d : { ...d, name: `${t.description} (${t.tcode})`,
          // the T-code's own module wins over the wizard default when no hint set one
          module: (!TCODE_HINTS.some((h) => h.tcode === t.tcode) && t.catalogue?.module) || d.module }));
    }).catch(() => undefined);
    return () => { alive = false; };
  }, [api]); // eslint-disable-line react-hooks/exhaustive-deps
  const [original, setOriginal] = useState<Pipeline | null>(null);
  const [meta, setMetaState] = useState<Record<string, TableMeta>>({});
  // ?step=5 from the pipeline page (e.g. "Change schedule") opens that step when editing
  const [step, setStep] = useState(() => { const n = Number(search.get("step")); return editId && n >= 1 && n <= 6 ? n : 1; });
  const [showErrorsFor, setShowErrorsFor] = useState<Set<number>>(new Set());
  const [loadErr, setLoadErr] = useState<unknown>(null);
  const [loading, setLoading] = useState(!!editId);
  const [dirty, setDirty] = useState(false);
  /** template whose tables step 4 has filled in (or the user chose to keep their own tables for) */
  const [appliedFor, setAppliedFor] = useState<string | null>(null);
  const [createStep, setCreateStep] = useState(true);

  const update = useCallback((fn: (d: PipelineInput) => void) => {
    setDraft((d) => { const n = clonePipeline(d); fn(n); return n; });
    setDirty(true);
  }, []);
  const setMeta = useCallback((m: TableMeta) => setMetaState((x) => ({ ...x, [m.name]: m })), []);

  // edit mode: load the pipeline and the metadata of its tables
  useEffect(() => {
    if (!editId) return;
    let alive = true;
    (async () => {
      try {
        const p = await api.getPipeline(editId);
        if (!alive) return;
        setOriginal(p);
        setDraft(toInput(p));
        setAppliedFor(p.templateId ?? null);
        const metas = await Promise.allSettled(p.tables.map((t) => api.getTableMetadata(p.source.connectionId, t.sapTable)));
        if (!alive) return;
        const m: Record<string, TableMeta> = {};
        metas.forEach((r) => { if (r.status === "fulfilled") m[r.value.name] = r.value; });
        setMetaState(m);
      } catch (e) { if (alive) setLoadErr(e); } finally { if (alive) setLoading(false); }
    })();
    return () => { alive = false; };
  }, [api, editId]);

  // first client by default for a new pipeline
  useEffect(() => {
    if (!editId && !draft.clientId && clients.data?.length === 1) setDraft((d) => ({ ...d, clientId: clients.data![0].id }));
  }, [clients.data, editId, draft.clientId]);

  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  const templates: SqlTemplate[] = useMemo(() => templatesQ.data ?? [], [templatesQ.data]);
  const reports = useMemo(() => buildReports(templates, draft.clientId), [templates, draft.clientId]);
  const template = useMemo(() => templateFor(draft, reports, templates), [draft, reports, templates]);

  // the template follows the source system (FBL3N: BSEG on ECC, ACDOCA on S/4HANA)
  useEffect(() => {
    if (!templatesQ.data) return;
    const id = template?.id ?? null;
    if ((draft.templateId ?? null) !== id) setDraft((d) => ({ ...d, templateId: id }));
  }, [template, templatesQ.data]); // eslint-disable-line react-hooks/exhaustive-deps

  // "+ Pipeline" from the T-code page: pick the report of that T-code when there is exactly one
  useEffect(() => {
    if (editId || !templatesQ.data || draft.report !== undefined || !draft.tcode) return;
    const hits = reports.filter((r) => r.kind === "predefined" && r.tcode === draft.tcode);
    if (hits.length === 1) setDraft((d) => { const n = clonePipeline(d); applyReport(n, hits[0]); return n; });
    // no template for this T-code: "Other / start blank" with the T-code filled in, so step 1 shows it
    else if (hits.length === 0) setDraft((d) => (d.report === undefined ? { ...d, report: "" } : d));
  }, [templatesQ.data]); // eslint-disable-line react-hooks/exhaustive-deps

  const validation = useMemo(() => validatePipelineInput(draft, {
    capabilities,
    metadata: meta,
    sapConnections: sap.data ?? [],
    pgConnections: pg.data ?? [],
    otherPipelineNames: (pipelines.data ?? []).filter((p) => p.clientId === draft.clientId && p.id !== editId).map((p) => p.name),
    template,
  }), [draft, capabilities, meta, sap.data, pg.data, pipelines.data, editId, template]);

  const errorsIn = (n: number) => validation.issues.filter((i) => i.step === n && i.level === "error").length;
  const firstBlocked = STEPS.find((s) => errorsIn(s.n) > 0)?.n ?? 7;
  const canReach = (n: number) => n <= firstBlocked || n <= step;

  function go(n: number) {
    if (n > step) {
      for (let s = step; s < n; s++) {
        if (errorsIn(s) > 0) { setShowErrorsFor((x) => new Set(x).add(s)); setStep(s); return; }
      }
    }
    setStep(n);
    window.scrollTo({ top: 0 });   // instant: a smooth scroll raced with focus and left step 4 scrolled down
  }

  if (loadErr) return <ErrorAlert error={loadErr} />;
  if (loading || clients.loading && !clients.data) return <Loading label="Loading pipeline…" />;

  const props: StepProps = {
    draft, update, meta, setMeta, capabilities, validation,
    showErrors: showErrorsFor.has(step),
    clients: clients.data ?? [], reloadClients: clients.reload,
    sapConnections: sap.data ?? [], reloadSap: sap.reload,
    pgConnections: pg.data ?? [], reloadPg: pg.reload,
    original, editId,
    reports, templatesLoading: templatesQ.loading && !templatesQ.data, template,
    appliedFor, setAppliedFor, createStep, setCreateStep,
    onSaved: (p) => { setDirty(false); nav(`/pipelines/${p.id}`); },
  };

  return (
    <>
      <PageHeader
        title={editId ? `Edit pipeline: ${original?.name ?? ""}` : "Create pipeline"}
        description="Every step is validated as you go. Nothing is extracted until you activate the pipeline and start a run."
        actions={<Button variant="ghost" onClick={async () => { if (!dirty || await confirm({ title: "Discard unsaved changes?", confirmLabel: "Discard", danger: true })) nav(editId ? `/pipelines/${editId}` : "/pipelines"); }}>Cancel</Button>}
      />
      {original?.status === "active" && (
        <div className="mb-16"><Alert kind="info">This pipeline is active. Save and Activate keeps it active (after validation). Save as Draft deactivates it until you activate it again.</Alert></div>
      )}
      <nav className="stepper" aria-label="Wizard steps">
        {STEPS.map((s) => {
          const errs = errorsIn(s.n);
          const cls = s.n === step ? "on" : errs && (s.n < step || showErrorsFor.has(s.n)) ? "bad" : s.n < step ? "done" : "";
          return (
            <button key={s.n} type="button" className={`step ${cls}`} disabled={!canReach(s.n)} onClick={() => go(s.n)} aria-current={s.n === step ? "step" : undefined}>
              <span className="n">{cls === "done" ? <Icon name="check" size={13} /> : s.n}</span>
              <span><span className="st">{s.title}</span><br /><span className="ss">{errs && s.n !== step && s.n < step ? `${errs} issue${errs > 1 ? "s" : ""}` : s.sub}</span></span>
            </button>
          );
        })}
      </nav>

      {step === 1 && <Step1Details {...props} />}
      {step === 2 && <Step2Source {...props} />}
      {step === 3 && <Step3Target {...props} />}
      {step === 4 && <Step4Tables {...props} />}
      {step === 5 && <Step5Strategy {...props} />}
      {step === 6 && <Step6Review {...props} />}

      {step < 6 && (
        <div className="wizard-foot">
          <Button icon="arrowLeft" disabled={step === 1} onClick={() => go(step - 1)}>Back</Button>
          <div className="grow" />
          {errorsIn(step) > 0 && showErrorsFor.has(step) && <span className="small" style={{ color: "var(--err)" }}>Resolve {errorsIn(step)} error{errorsIn(step) > 1 ? "s" : ""} to continue</span>}
          <Button variant="primary" onClick={() => go(step + 1)}>Next: {STEPS[step].title} <Icon name="chevronRight" /></Button>
        </div>
      )}
    </>
  );
}
