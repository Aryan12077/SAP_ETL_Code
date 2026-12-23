/* SAP T-codes: browse the T-code registry filled by sap_tcode_extractor.py (TSTC + TSTCT). Server-paged. */
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import { Alert, Button, Card, Checkbox, EmptyState, ErrorAlert, Loading, PageHeader } from "../components/ui";
import { Pager } from "../components/Pagination";
import { SystemBadges } from "../components/TcodePicker";
import { useAuth } from "../components/AuthContext";
import { fmtDateTime } from "../lib/format";
import type { SapSystemType } from "../types/domain";

export function TcodesPage() {
  const api = useApi();
  const nav = useNavigate();
  const { can } = useAuth();
  const [input, setInput] = useState("");
  const [q, setQ] = useState("");
  const [system, setSystem] = useState<SapSystemType | "">("");
  const [customOnly, setCustomOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(50);
  // search as you type, debounced
  useEffect(() => { const t = window.setTimeout(() => setQ(input.trim()), 300); return () => window.clearTimeout(t); }, [input]);
  useEffect(() => { setPage(1); }, [q, system, customOnly, size]);
  const res = useAsync(() => api.searchTcodes({ q, system: system || undefined, customOnly, limit: size, offset: (page - 1) * size }),
    [api, q, system, customOnly, page, size]);
  const d = res.data;

  return (
    <>
      <PageHeader title="SAP T-codes"
        description={<>Transaction codes from the T-code registry{d?.registries && <> (<span className="mono">{d.registries.ECC}</span>, <span className="mono">{d.registries.HANA}</span>)</>}, filled by <span className="mono">sap_tcode_extractor.py</span>. Browsing does not call SAP.</>} />
      {d?.error && <Alert kind="warn" title={d.error.message}>{d.error.hint} Only the T-codes known from the PICFARE catalogue and existing pipelines are shown.</Alert>}
      {!!d?.missing?.length && <Alert kind="info">No T-code registry for {d.missing.map((m) => `${m.system} (${m.registry})`).join(", ")} yet. {d.missing[0].hint}</Alert>}
      <Card tight className={d?.error || d?.missing?.length ? "mt-16" : ""}>
        <div className="filters">
          <input className="input" autoFocus placeholder="Search T-code, description or program" value={input} onChange={(e) => setInput(e.target.value)} style={{ minWidth: 300 }} />
          <select className="select" value={system} onChange={(e) => setSystem(e.target.value as SapSystemType | "")} aria-label="SAP system">
            <option value="">ECC and S/4HANA</option><option value="ECC">SAP ECC</option><option value="HANA">SAP S/4HANA</option>
          </select>
          <Checkbox checked={customOnly} onChange={setCustomOnly} label="Custom only (Z*, Y*, /namespace/)" />
          <div style={{ flex: 1 }} />
          <Button size="sm" variant="ghost" icon="refresh" onClick={res.reload}>Refresh</Button>
        </div>
        {res.error ? <div style={{ padding: 14 }}><ErrorAlert error={res.error} onRetry={res.reload} /></div>
          : res.loading && !d ? <Loading label="Searching the T-code registry…" />
          : !d?.items.length ? <EmptyState icon="search" title="No T-codes match">Try another search, or clear the filters.</EmptyState> : (
            <>
              <table className="dt">
                <thead><tr><th>T-code</th><th>Description</th><th>Program</th><th>Screen</th><th>Systems</th><th>Synced</th><th /></tr></thead>
                <tbody style={{ opacity: res.loading ? 0.6 : 1 }}>
                  {d.items.map((t) => (
                    <tr key={t.tcode}>
                      <td className="mono"><b>{t.tcode}</b></td>
                      <td>{t.description}{t.catalogue && <div className="subtle small">{t.catalogue.source === "pipeline" ? "Used by a portal pipeline" : "PICFARE catalogue"}{t.catalogue.module ? ` · ${t.catalogue.module}` : ""}</div>}</td>
                      <td className="mono small">{t.program ?? "—"}</td>
                      <td className="mono small">{t.screen ?? "—"}</td>
                      <td><SystemBadges systems={t.systems} /></td>
                      <td className="subtle small nowrap">{t.syncedAt ? fmtDateTime(t.syncedAt) : "—"}</td>
                      <td className="right nowrap">
                        {can("create") && <Button size="sm" icon="plus"
                          onClick={() => nav(`/pipelines/new?tcode=${encodeURIComponent(t.tcode)}${t.systems.length === 1 ? `&system=${t.systems[0]}` : ""}`)}>Pipeline</Button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <Pager page={page} pageSize={size} total={d.total} onPage={setPage} onPageSize={setSize} label="T-codes" sizes={[25, 50, 100, 200]} />
            </>
          )}
      </Card>
    </>
  );
}
