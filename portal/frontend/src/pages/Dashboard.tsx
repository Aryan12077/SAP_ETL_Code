import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../components/AuthContext";
import { useApi } from "../api";
import { useAsync } from "../lib/hooks";
import { Badge, Button, Card, EmptyState, ErrorAlert, Icon, Loading, PageHeader } from "../components/ui";
import { ExecutionTable } from "../components/ExecutionTable";

export function DashboardPage() {
  const { can } = useAuth();
  const api = useApi();
  const nav = useNavigate();
  const { data, error, loading, reload } = useAsync(() => api.getDashboardSummary(), [api]);
  const demo = api.mode === "mock";

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="Configure SAP ECC and S/4HANA extraction pipelines into PostgreSQL staging without changing Python code."
        actions={<>{demo && <Badge kind="warn">Demo data</Badge>}<Button icon="refresh" onClick={reload}>Refresh</Button></>}
      />

      <section className="card mb-16" style={{ background: "linear-gradient(100deg, #0e1a2b 0%, #15314a 100%)", color: "#fff", border: "none" }}>
        <div className="card-body row between wrap" style={{ padding: "22px 24px" }}>
          <div>
            <h2 style={{ color: "#fff", fontSize: 18 }}>Create a new extraction pipeline</h2>
            <p style={{ color: "#b9c7d8", marginTop: 4, maxWidth: 640 }}>
              Pick a client and an SAP report or T-code, connect source and target, choose the tables and columns, and set a load strategy for each table.
              Saving a pipeline does not run it.
            </p>
          </div>
          {can("create") && <Button variant="primary" size="lg" icon="plus" onClick={() => nav("/pipelines/new")}>Create New Pipeline</Button>}
        </div>
      </section>

      {error && <ErrorAlert error={error} onRetry={reload} />}
      {loading && !data ? <Loading /> : data && (
        <>
          <div className="grid grid-6 mb-16">
            <Kpi label="Clients" value={data.clients} to="/clients" />
            <Kpi label="SAP connections" value={data.sapConnections} foot={`${data.pgConnections} PostgreSQL target${data.pgConnections === 1 ? "" : "s"}`} to="/connections" />
            <Kpi label="Active pipelines" value={data.activePipelines} foot={`${data.draftPipelines} draft`} to="/pipelines" />
            <Kpi label="SAP tables configured" value={data.configuredTables} foot="across all pipelines" to="/configurations" />
            <Kpi label="Successful runs" value={data.executions.succeeded} foot={`last ${data.executions.windowDays} days`} tone="ok" to="/executions" />
            <Kpi label="Failed runs" value={data.executions.failed} foot={data.executions.running ? `${data.executions.running} running now` : `last ${data.executions.windowDays} days`} tone={data.executions.failed ? "err" : undefined} to="/executions" />
          </div>

          <Card title="Recent pipeline activity" subtitle="Latest executions across all clients"
            actions={<Link to="/executions" className="small">View all <Icon name="chevronRight" size={12} /></Link>} tight>
            {data.recent.length === 0
              ? <EmptyState icon="history" title="No executions yet">Activate a pipeline and start it from its detail page.</EmptyState>
              : <ExecutionTable items={data.recent} onOpen={(id) => nav(`/executions?open=${id}`)} />}
          </Card>
        </>
      )}
    </>
  );
}

function Kpi({ label, value, foot, tone, to }: { label: string; value: number; foot?: string; tone?: "ok" | "err"; to: string }) {
  return (
    <Link to={to} className="card kpi" style={{ textDecoration: "none", color: "inherit" }}>
      <div className="label">{label}</div>
      <div className="value" style={{ color: tone === "err" ? "var(--err)" : tone === "ok" ? "var(--ok)" : undefined }}>{value.toLocaleString()}</div>
      {foot && <div className="foot">{foot}</div>}
    </Link>
  );
}
