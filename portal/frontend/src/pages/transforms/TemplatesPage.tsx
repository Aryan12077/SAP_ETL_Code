/* SQL templates: the PICFARE query library as reusable transformation steps. */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../../api";
import { useAsync } from "../../lib/hooks";
import { useAuth } from "../../components/AuthContext";
import { Badge, Button, EmptyState, ErrorAlert, Loading, PageHeader } from "../../components/ui";
import { MODULE_ORDER } from "../../lib/transforms";
import type { SqlCheck, SqlTemplate } from "../../types/domain";
import { ShareTemplateDialog } from "../../components/transforms/ShareTemplateDialog";

type Status = { label: string; kind: "ok" | "warn" | "err" | undefined };
function statusOf(c?: SqlCheck | null): Status | null {
  if (!c) return null;
  const missing = c.tables.filter((t) => t.status === "missing").length;
  const cols = c.tables.filter((t) => t.status === "missing_columns").length;
  const notLoaded = c.tables.filter((t) => t.status === "not_loaded").length;
  if (missing) return { label: `${missing} table${missing > 1 ? "s" : ""} not extracted`, kind: "warn" };
  if (cols) return { label: `Columns missing in ${cols} table${cols > 1 ? "s" : ""}`, kind: "warn" };
  if (notLoaded) return { label: "Run the pipeline first", kind: "warn" };
  return { label: "Ready", kind: "ok" };
}

export function TemplatesPage() {
  const api = useApi();
  const nav = useNavigate();
  const { isAdmin, can, user } = useAuth();
  const [sp, setSp] = useSearchParams();
  const pipelineId = sp.get("pipeline") ?? "";
  const ownerF = sp.get("owner") ?? "";
  const clientF = sp.get("client") ?? "";
  const templates = useAsync(() => api.listTemplates(), [api]);
  const pipelines = useAsync(() => api.listPipelines({}), [api]);
  const clients = useAsync(() => isAdmin ? api.listClients() : Promise.resolve([]), [api, isAdmin]);
  const [mod, setMod] = useState("All");
  const [q, setQ] = useState("");
  const [checks, setChecks] = useState<Record<string, SqlCheck | null>>({});
  const [sharing, setSharing] = useState<SqlTemplate | null>(null);
  const pl = pipelines.data?.find((p) => p.id === pipelineId);
  const setParam = (k: string, v: string) => { const n = new URLSearchParams(sp); if (v) n.set(k, v); else n.delete(k); setSp(n); };

  useEffect(() => {
    setChecks({});
    if (!pipelineId || !templates.data) return;
    let alive = true;
    for (const t of templates.data) {
      api.checkSql({ pipelineId, sql: t.sql, paramDefs: t.params })
        .then((c) => alive && setChecks((x) => ({ ...x, [t.id]: c })))
        .catch(() => alive && setChecks((x) => ({ ...x, [t.id]: null })));
    }
    return () => { alive = false; };
  }, [api, pipelineId, templates.data]);

  const all = templates.data ?? [];
  const modules = useMemo(() => ["All", ...MODULE_ORDER.filter((m) => all.some((t) => t.module === m))], [all]);
  const match = (t: SqlTemplate) => (mod === "All" || t.module === mod)
    && (!pl || t.systems.includes(pl.source.systemType))
    && (!q || `${t.name} ${t.tcode ?? ""} ${t.description} ${t.ownerName ?? ""} ${t.baseName ?? ""} ${t.tables.map((x) => x.name).join(" ")}`.toLowerCase().includes(q.toLowerCase()));
  const predefined = all.filter((t) => t.kind === "predefined" && match(t));
  const custom = all.filter((t) => t.kind === "custom" && match(t)
    && (!ownerF || t.ownerId === ownerF) && (!clientF || t.clientId === clientF));
  const owners = useMemo(() => {
    const m = new Map<string, string>();
    all.filter((t) => t.kind === "custom" && t.ownerId).forEach((t) => m.set(t.ownerId!, t.ownerName ?? t.ownerId!));
    return [...m.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [all]);
  const mine = custom.filter((t) => t.mine);
  const sharedToMe = custom.filter((t) => !t.mine && t.sharedToMe && !isAdmin);
  const status = (t: SqlTemplate) => pipelineId ? (t.id in checks ? statusOf(checks[t.id]) : { label: "Checking…", kind: undefined }) : null;
  const card = (t: SqlTemplate) => <TemplateCard key={t.id} t={t} pipelineId={pipelineId} status={status(t)}
    canUse={can("create")} canCreate={can("create")} isAdmin={isAdmin} meId={user?.id} onShare={() => setSharing(t)} />;

  return (
    <>
      <PageHeader title="SQL templates"
        description="Ready-made report queries. Predefined templates come with the portal and never change here; make your own version with “Duplicate as custom”. Pick a template to see the staging tables it needs, preview it and add it to a pipeline."
        actions={can("create") ? <Button icon="plus" onClick={() => nav(`/sql-templates/new${pipelineId ? `?pipeline=${pipelineId}` : ""}`)}>New custom template</Button> : undefined} />
      <div className="row wrap gap-12 mb-16">
        <label className="row" style={{ gap: 8 }}>
          <span className="small subtle">Check against pipeline</span>
          <select className="select" style={{ width: "auto", minWidth: 260 }} value={pipelineId} aria-label="Check against pipeline" onChange={(e) => setParam("pipeline", e.target.value)}>
            <option value="">— no pipeline —</option>
            {pipelines.data?.map((p) => <option key={p.id} value={p.id}>{p.name} ({p.source.systemType === "HANA" ? "S/4HANA" : "ECC"})</option>)}
          </select>
        </label>
        <input className="input" style={{ maxWidth: 300 }} placeholder="Search report, T-code, SAP table or owner" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search templates" />
        <div className="row wrap" style={{ gap: 6 }}>
          {modules.map((m) => <button key={m} type="button" className={`chip ${mod === m ? "on" : ""}`} onClick={() => setMod(m)}>{m}</button>)}
        </div>
      </div>
      {templates.error && <ErrorAlert error={templates.error} onRetry={templates.reload} />}
      {templates.loading && !templates.data ? <Loading /> : (
        <>
          <div className="tpl-section"><h2>Predefined templates</h2><span className="subtle small">{predefined.length} · shipped with the portal, read-only for everyone</span></div>
          {predefined.length ? <div className="tpl-grid">{predefined.map(card)}</div>
            : <EmptyState icon="search" title="No predefined template matches">Clear the filters.</EmptyState>}

          <div className="tpl-section" style={{ marginTop: 28 }}>
            <h2>Custom templates</h2>
            <span className="subtle small">{isAdmin ? "all users’ templates (you see every one as administrator)" : "only you see yours, unless an administrator shares them"}</span>
            <div style={{ flex: 1 }} />
            {isAdmin && (
              <>
                <select className="select select-sm" style={{ width: "auto" }} value={ownerF} onChange={(e) => setParam("owner", e.target.value)} aria-label="Owner">
                  <option value="">All owners</option>
                  {owners.map(([id, n]) => <option key={id} value={id}>{n}{id === user?.id ? " (you)" : ""}</option>)}
                </select>
                <select className="select select-sm" style={{ width: "auto" }} value={clientF} onChange={(e) => setParam("client", e.target.value)} aria-label="Client">
                  <option value="">All clients</option>
                  {clients.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </>
            )}
          </div>
          {isAdmin ? (custom.length ? <div className="tpl-grid">{custom.map(card)}</div>
            : <EmptyState icon="layers" title={all.some((t) => t.kind === "custom") ? "No custom template matches" : "No custom templates yet"}>Users create them with “Duplicate as custom” or “New custom template”.</EmptyState>
          ) : (
            <>
              <div className="small" style={{ fontWeight: 600, margin: "4px 0 8px" }}>My templates</div>
              {mine.length ? <div className="tpl-grid">{mine.map(card)}</div>
                : <EmptyState icon="layers" title="You have no custom templates yet">{can("create") ? "Open a predefined template and choose “Duplicate as custom” to start from its query." : "You need the create permission to make one."}</EmptyState>}
              {sharedToMe.length > 0 && <>
                <div className="small" style={{ fontWeight: 600, margin: "18px 0 8px" }}>Shared with me</div>
                <div className="tpl-grid">{sharedToMe.map(card)}</div>
              </>}
            </>
          )}
        </>
      )}
      <p className="subtle small mt-16">Templates use placeholders such as <span className="mono">{"{{MARA}}"}</span>; the portal replaces them with the staging table of the chosen pipeline (or another pipeline of the same client and SAP system).</p>
      {sharing && <ShareTemplateDialog t={sharing} onClose={() => setSharing(null)} onDone={() => { setSharing(null); templates.reload(); }} />}
    </>
  );
}

function TemplateCard({ t, pipelineId, status, canUse, canCreate, isAdmin, meId, onShare }: {
  t: SqlTemplate; pipelineId: string; status: Status | null; canUse: boolean; canCreate: boolean; isAdmin: boolean; meId?: string; onShare: () => void;
}) {
  const useHref = `/sql-templates/${t.id}/use${pipelineId ? `?pipeline=${pipelineId}` : ""}`;
  const custom = t.kind === "custom";
  const baseMoved = custom && t.baseLatestVersion != null && t.baseVersion != null && t.baseLatestVersion > t.baseVersion;
  const shareLabel = t.sharedWithAll ? "shared with all users" : (t.sharedWith?.length ? `shared with ${t.sharedWith.length} user${t.sharedWith.length > 1 ? "s" : ""}` : "private");
  return (
    <article className={`tpl-card${custom ? " custom" : ""}`}>
      <div className="row between" style={{ alignItems: "flex-start" }}>
        <div>
          <div style={{ fontWeight: 600, fontSize: 15 }}>{t.name}</div>
          <div className="subtle small">{t.module}{t.grain ? ` · ${t.grain}` : ""}</div>
        </div>
        {t.tcode && <span className="mono small" style={{ background: "var(--neutral-soft)", borderRadius: 6, padding: "2px 7px", fontWeight: 600 }}>{t.tcode}</span>}
      </div>
      {custom && (
        <div className="row wrap small" style={{ gap: 6 }}>
          <Badge kind="outline">{t.ownerId === meId ? "yours" : `by ${t.ownerName ?? "unknown"}`}</Badge>
          {t.clientName && <Badge kind="outline">{t.clientName}</Badge>}
          {(isAdmin || t.ownerId === meId) && <Badge kind={shareLabel === "private" ? undefined : "info"}>{shareLabel}</Badge>}
          {!isAdmin && t.ownerId !== meId && <Badge kind="info">shared with you</Badge>}
        </div>
      )}
      {custom && t.baseName && <div className="small subtle">Based on <b>{t.baseName}</b>{t.baseVersion ? ` v${t.baseVersion}` : ""}</div>}
      {baseMoved && <div className="small" style={{ color: "var(--warn)" }}>“{t.baseName}” is now v{t.baseLatestVersion}: review your version.</div>}
      {t.description && <div className="small" style={{ color: "var(--text-2)" }}>{t.description}</div>}
      <div className="mono small subtle" style={{ lineHeight: 1.5 }}>{t.tables.map((x) => x.name).join(" · ")}</div>
      <div className="row between" style={{ marginTop: "auto", paddingTop: 8, borderTop: "1px solid var(--neutral-soft)" }}>
        <span className="row" style={{ gap: 6 }}>
          {status ? <Badge kind={status.kind} dot>{status.label}</Badge> : <span className="subtle small">v{t.version}{custom ? "" : " · predefined"}</span>}
          {t.systems.length === 1 && <Badge>{t.systems[0] === "HANA" ? "S/4 only" : "ECC only"}</Badge>}
        </span>
        <span className="row wrap" style={{ gap: 10, justifyContent: "flex-end" }}>
          {t.canEdit ? <Link to={`/sql-templates/${t.id}/edit`} className="small">Edit</Link>
            : <Link to={`/sql-templates/${t.id}/edit`} className="small">View SQL</Link>}
          {canCreate && <Link to={`/sql-templates/new?from=${t.id}${pipelineId ? `&pipeline=${pipelineId}` : ""}`} className="small">Duplicate as custom</Link>}
          {isAdmin && custom && <button type="button" className="link-btn small" onClick={onShare}>Share</button>}
          {canUse && <Link to={useHref} className="small" style={{ fontWeight: 600 }}>Use →</Link>}
        </span>
      </div>
    </article>
  );
}
