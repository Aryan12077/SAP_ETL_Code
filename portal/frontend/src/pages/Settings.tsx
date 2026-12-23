import { useState } from "react";
import { API_BASE_URL, useApi } from "../api";
import { MockApiService, type CapabilityProfile } from "../api/mock/mockService";
import { useCapabilities } from "../components/AppContext";
import { Alert, Badge, Button, Card, Field, Loading, PageHeader, Segmented, useConfirm, useToast } from "../components/ui";
import type { Capability } from "../types/domain";
import { useAsync } from "../lib/hooks";
import { fmtDateTime } from "../lib/format";
import { SchedulerSettingsCard } from "../components/SchedulerSettingsCard";

export function SettingsPage() {
  const api = useApi();
  const toast = useToast();
  const confirm = useConfirm();
  const { capabilities, reload } = useCapabilities();
  const [profile, setProfile] = useState<CapabilityProfile>(MockApiService.getProfile());
  const registry = useAsync(() => api.registrySummary(), [api]);

  const rows: { group: string; c: Capability<string> }[] = capabilities ? [
    ...capabilities.sapConnectors.map((c) => ({ group: "SAP connection", c })),
    ...capabilities.fullLoadModes.map((c) => ({ group: "Full load", c })),
    ...(capabilities.documentIncremental ? [{ group: "Incremental", c: capabilities.documentIncremental }] : []),
    ...capabilities.mergeStrategies.map((c) => ({ group: "Write strategy", c })),
    ...capabilities.deleteHandling.map((c) => ({ group: "Deletes", c })),
    { group: "Scheduling", c: capabilities.scheduling },
    { group: "Discovery", c: capabilities.liveTableDiscovery },
  ] : [];

  return (
    <>
      <PageHeader title="Settings" description="API connection and the features the backend reports. The portal reads capabilities from GET /capabilities and disables anything the backend cannot run." />
      <div className="mb-16"><SchedulerSettingsCard /></div>
      <div className="grid grid-2 mb-16">
        <Card title="API">
          <dl className="kv">
            <dt>Mode</dt><dd>{api.mode === "mock" ? <Badge kind="warn">Mock (demo data)</Badge> : <Badge kind="ok">Live HTTP</Badge>}</dd>
            <dt>Base URL</dt><dd className="mono">{api.mode === "mock" ? "— (in-browser)" : API_BASE_URL}</dd>
            <dt>Backend</dt><dd>{capabilities?.backendVersion ?? "…"}</dd>
            <dt>Engine</dt><dd className="small">{capabilities?.engine ?? "…"}</dd>
          </dl>
          <p className="subtle mt-12">Switch with <code>VITE_API_MODE</code> and <code>VITE_API_BASE_URL</code> in <code>.env.local</code>, then restart the dev server.</p>
        </Card>
        {api.mode === "mock" && (
          <Card title="Demo controls" subtitle="Only available in mock mode">
            <div className="col gap-16">
              <Field label="Backend capability profile" hint="'Current' mirrors what the PICFARE extractors can do today. 'Future' pretends every feature is supported, so you can walk through activating incremental pipelines.">
                <Segmented value={profile} onChange={(p) => { setProfile(p); MockApiService.setProfile(p); reload(); toast(`Capability profile: ${p}.`); }}
                  options={[{ value: "current", label: "Current backend" }, { value: "future", label: "Future backend (all supported)" }]} />
              </Field>
              {profile === "future" && <Alert kind="warn">The future profile is hypothetical. A real backend must report these features itself before the portal enables them.</Alert>}
              <div>
                <Button className="btn-danger" icon="refresh" onClick={async () => {
                  if (!(await confirm({ title: "Reset demo data?", message: "All demo clients, connections, pipelines and runs are reset.", confirmLabel: "Reset", danger: true }))) return;
                  (api as MockApiService).resetDemoData(); toast("Demo data reset."); setTimeout(() => window.location.assign("/"), 400);
                }}>Reset demo data</Button>
              </div>
            </div>
          </Card>
        )}
      </div>
      <Card title="SAP metadata registry" tight className="mb-16"
        subtitle="Tables, columns and primary keys (filled by ECC\ECC_metadata_extraction.py and HANA\HANA_metadata_extraction.py) and transaction codes (sap_tcode_extractor.py). The portal never searches SAP at design time."
        actions={<Button size="sm" icon="refresh" onClick={registry.reload}>Refresh</Button>}>
        {registry.loading && !registry.data ? <Loading /> : (
          <table className="dt">
            <thead><tr><th>SAP system</th><th>Registry table</th><th>Status</th><th className="num">Tables</th><th className="num">Fields</th><th>Last sync</th>
              <th>T-code registry</th><th className="num">T-codes</th><th>Last sync</th></tr></thead>
            <tbody>
              {(registry.data ?? []).map((r) => (
                <tr key={r.system}>
                  <td>{r.system === "HANA" ? "SAP S/4HANA" : "SAP ECC"}</td>
                  <td className="mono small">{r.registry}</td>
                  <td>{r.available ? <Badge kind="ok" dot>Available</Badge> : <Badge kind="warn" dot title={r.error?.hint}>{r.error?.code ?? "Unavailable"}</Badge>}
                    {!r.available && r.error && <div className="subtle small">{r.error.message}{r.error.hint ? ` ${r.error.hint}` : ""}</div>}</td>
                  <td className="num">{r.tables ?? "—"}</td>
                  <td className="num">{r.fields ? r.fields.toLocaleString() : "—"}</td>
                  <td className="subtle">{r.lastSync ? fmtDateTime(r.lastSync) : "—"}</td>
                  <td className="mono small">{r.tcodeRegistry ?? "—"}
                    {r.tcodeError && <div className="subtle small" style={{ fontFamily: "var(--font)" }}>{r.tcodeError.message} {r.tcodeError.hint}</div>}</td>
                  <td className="num">{r.tcodes != null ? <>{r.tcodes.toLocaleString()}{r.customTcodes ? <div className="subtle small">{r.customTcodes.toLocaleString()} custom</div> : null}</> : "—"}</td>
                  <td className="subtle">{r.tcodeLastSync ? fmtDateTime(r.tcodeLastSync) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <Card title="Backend capabilities" tight>
        {!capabilities ? <Loading /> : (
          <table className="dt">
            <thead><tr><th>Area</th><th>Feature</th><th>Status</th><th>Notes</th></tr></thead>
            <tbody>
              {rows.map(({ group, c }) => (
                <tr key={group + c.value}>
                  <td className="subtle">{group}</td><td>{c.label}</td>
                  <td>{c.status === "supported" ? <Badge kind="ok" dot>Supported</Badge> : <Badge dot>Planned</Badge>}</td>
                  <td className="small">{c.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  );
}
