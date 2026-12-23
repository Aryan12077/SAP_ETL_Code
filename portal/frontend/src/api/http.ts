import type {
  ActivityFilter, ApiService, TcodeSearchParams, TcodeRegistryParams, SqlRequest, ExecutionListFilter, LogFilter, PipelineListFilter, SavePipelineOptions,
  TableSearchParams, TableSearchResult,
} from "./types";
import { ApiError } from "./types";
import type {
  BackendCapabilities, Client, ClientInput, ConnectionTestResult, DashboardSummary, Execution,
  ExecutionSummary, LogEntry, PgConnection, PgConnectionInput, Pipeline, PipelineInput,
  PipelineStatus, SapConnection, SapConnectionInput, TableMeta, ValidationResult,
  ActivityEntry, Page, PortalUser, RegistrySummary, SapSystemType, TcodeItem, TcodePage, UserCreateInput, SqlTemplate, SqlTemplateInput,
  TransformationStep, StepInput, SqlCheck, SqlPreview, StagingTable, UserUpdateInput,
  QueryToolConnections, QueryToolInput, QueryToolReport,
  TcodeAnalyserConnections, TcodeAnalyseInput, TcodeAnalysis, TcodeJob, TcodeRegistryList, TcodeSource,
  NotificationSettings, NotificationSettingsInput, PipelineScheduleView, SchedulerOverview, SchedulerSettings,
} from "../types/domain";

/** Fired when the API says the session is gone (401) or a new password is required. The AuthProvider listens. */
export const AUTH_EVENT = "portal:auth";

type Query = Record<string, string | number | boolean | undefined | null>;

function qs(q?: Query): string {
  if (!q) return "";
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === "") continue;
    p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

/**
 * Live implementation: JSON over HTTP to the Python portal API.
 * Contract: docs/API.md. Credentials are only ever sent in request bodies over HTTPS
 * and never read back.
 */
export class HttpApiService implements ApiService {
  readonly mode = "http" as const;

  constructor(private baseUrl: string, private timeoutMs = 60_000) {}

  private async req<T>(method: string, path: string, body?: unknown, query?: Query): Promise<T> {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), this.timeoutMs);
    let res: Response;
    try {
      res = await fetch(`${this.baseUrl}${path}${qs(query)}`, {
        method,
        headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        credentials: "include",
        signal: ctrl.signal,
      });
    } catch (e) {
      const aborted = (e as Error).name === "AbortError";
      throw new ApiError(
        0,
        aborted ? "TIMEOUT" : "NETWORK_ERROR",
        aborted ? "The portal API did not respond in time." : "Cannot reach the portal API.",
        `Check that the Python API is running and reachable at ${this.baseUrl}.`,
      );
    } finally {
      clearTimeout(timer);
    }
    if (res.status === 204) return undefined as T;
    let payload: any = null;
    const text = await res.text();
    if (text) {
      try { payload = JSON.parse(text); } catch { payload = { message: text }; }
    }
    if (!res.ok) {
      const err = payload?.error ?? payload ?? {};
      if ((res.status === 401 && !path.startsWith("/auth/")) || err.code === "PASSWORD_CHANGE_REQUIRED") {
        window.dispatchEvent(new CustomEvent(AUTH_EVENT, { detail: err.code ?? "UNAUTHENTICATED" }));
      }
      throw new ApiError(
        res.status,
        err.code ?? `HTTP_${res.status}`,
        err.message ?? res.statusText,
        err.hint,
        err.details,
      );
    }
    return payload as T;
  }

  authStatus() { return this.req<{ setupRequired: boolean }>("GET", "/auth/status"); }
  setupAdmin(i: { username: string; displayName?: string; password: string }) { return this.req<{ user: PortalUser }>("POST", "/auth/setup", i); }
  login(username: string, password: string) { return this.req<{ user: PortalUser }>("POST", "/auth/login", { username, password }); }
  logout() { return this.req<void>("POST", "/auth/logout"); }
  me() { return this.req<{ user: PortalUser }>("GET", "/auth/me"); }
  changePassword(currentPassword: string, newPassword: string) { return this.req<void>("POST", "/auth/password", { currentPassword, newPassword }); }

  listUsers() { return this.req<PortalUser[]>("GET", "/admin/users"); }
  createUser(i: UserCreateInput) { return this.req<PortalUser>("POST", "/admin/users", i); }
  updateUser(id: string, i: UserUpdateInput) { return this.req<PortalUser>("PUT", `/admin/users/${id}`, i); }
  resetUserPassword(id: string, password: string, mustChangePassword: boolean) {
    return this.req<PortalUser>("POST", `/admin/users/${id}/password`, { password, mustChangePassword });
  }
  deleteUser(id: string) { return this.req<void>("DELETE", `/admin/users/${id}`); }
  listActivity(f?: ActivityFilter) { return this.req<Page<ActivityEntry>>("GET", "/admin/activity", undefined, f as Query); }

  listTemplates(filter: { owner?: string; clientId?: string } = {}) {
    const q = new URLSearchParams(Object.entries(filter).filter(([, v]) => v) as [string, string][]).toString();
    return this.req<SqlTemplate[]>("GET", `/sql-templates${q ? `?${q}` : ""}`);
  }
  getTemplate(id: string) { return this.req<SqlTemplate>("GET", `/sql-templates/${id}`); }
  createTemplate(i: SqlTemplateInput) { return this.req<SqlTemplate>("POST", "/sql-templates", i); }
  updateTemplate(id: string, i: SqlTemplateInput) { return this.req<SqlTemplate>("PUT", `/sql-templates/${id}`, i); }
  deleteTemplate(id: string) { return this.req<void>("DELETE", `/sql-templates/${id}`); }
  shareTemplate(id: string, userIds: string[], everyone: boolean) { return this.req<SqlTemplate>("PUT", `/sql-templates/${id}/sharing`, { userIds, everyone }); }
  convertSql(sql: string) { return this.req<{ sql: string; tables: string[]; skipped: string[] }>("POST", "/sql-templates/convert", { sql }); }
  listSteps(pid: string, check = false) { return this.req<TransformationStep[]>("GET", `/pipelines/${pid}/transformations`, undefined, (check ? { check: "true" } : {}) as Query); }
  getStep(id: string) { return this.req<TransformationStep>("GET", `/transformations/${id}`); }
  createStep(pid: string, i: StepInput) { return this.req<TransformationStep>("POST", `/pipelines/${pid}/transformations`, i); }
  updateStep(id: string, i: StepInput) { return this.req<TransformationStep>("PUT", `/transformations/${id}`, i); }
  setStepActive(id: string, active: boolean) { return this.req<TransformationStep>("POST", `/transformations/${id}/active`, { active }); }
  deleteStep(id: string) { return this.req<void>("DELETE", `/transformations/${id}`); }
  reorderSteps(pid: string, ids: string[]) { return this.req<TransformationStep[]>("PUT", `/pipelines/${pid}/transformations/order`, { ids }); }
  runTransformations(pid: string) { return this.req<Execution>("POST", `/pipelines/${pid}/transformations/run`); }
  stagingTables(pid: string) { return this.req<StagingTable[]>("GET", `/pipelines/${pid}/staging`); }
  checkSql(p: SqlRequest) { return this.req<SqlCheck>("POST", "/transformations/check", p); }
  previewSql(p: SqlRequest) { return this.req<SqlPreview>("POST", "/transformations/preview", p); }
  queryToolConnections() { return this.req<QueryToolConnections>("GET", "/query-tool/connections"); }
  runQueryTool(i: QueryToolInput) { return this.req<QueryToolReport>("POST", "/query-tool/run", i); }
  tcodeAnalyserConnections() { return this.req<TcodeAnalyserConnections>("GET", "/tcode-analyser/connections"); }
  startTcodeAnalysis(i: TcodeAnalyseInput) { return this.req<TcodeJob>("POST", "/tcode-analyser/jobs", i); }
  getTcodeJob(id: string) { return this.req<TcodeJob>("GET", `/tcode-analyser/jobs/${encodeURIComponent(id)}`); }
  listTcodeJobs(sapConnectionId?: string) {
    return this.req<TcodeJob[]>("GET", "/tcode-analyser/jobs", undefined, (sapConnectionId ? { sapConnectionId } : {}) as Query);
  }
  cancelTcodeJob(id: string) { return this.req<TcodeJob>("POST", `/tcode-analyser/jobs/${encodeURIComponent(id)}/cancel`); }
  tcodeRegistry(p: TcodeRegistryParams) { return this.req<TcodeRegistryList>("GET", "/tcode-analyser/registry", undefined, p as unknown as Query); }
  tcodeAnalysis(tcode: string, p: TcodeRegistryParams) {
    return this.req<TcodeAnalysis>("GET", `/tcode-analyser/registry/${encodeURIComponent(tcode)}`, undefined, p as unknown as Query);
  }
  tcodeSource(tcode: string, name: string, p: TcodeRegistryParams) {
    return this.req<TcodeSource>("GET", `/tcode-analyser/source/${encodeURIComponent(tcode)}/${encodeURIComponent(name)}`, undefined,
      { sapConnectionId: p.sapConnectionId, stagingSchema: p.stagingSchema } as Query);
  }

  registrySummary() { return this.req<RegistrySummary[]>("GET", "/registry/summary"); }
  searchTcodes(p: TcodeSearchParams) { return this.req<TcodePage>("GET", "/tcodes", undefined, p as Query); }
  getTcode(tcode: string, system?: SapSystemType) {
    return this.req<TcodeItem>("GET", `/tcodes/${encodeURIComponent(tcode)}`, undefined, (system ? { system } : {}) as Query);
  }

  getCapabilities() { return this.req<BackendCapabilities>("GET", "/capabilities"); }
  getDashboardSummary() { return this.req<DashboardSummary>("GET", "/dashboard/summary"); }

  listClients() { return this.req<Client[]>("GET", "/clients"); }
  createClient(i: ClientInput) { return this.req<Client>("POST", "/clients", i); }
  updateClient(id: string, i: ClientInput) { return this.req<Client>("PUT", `/clients/${id}`, i); }
  deleteClient(id: string) { return this.req<void>("DELETE", `/clients/${id}`); }

  listSapConnections(clientId?: string) { return this.req<SapConnection[]>("GET", "/connections/sap", undefined, { clientId }); }
  createSapConnection(i: SapConnectionInput) { return this.req<SapConnection>("POST", "/connections/sap", i); }
  updateSapConnection(id: string, i: SapConnectionInput) { return this.req<SapConnection>("PUT", `/connections/sap/${id}`, i); }
  deleteSapConnection(id: string) { return this.req<void>("DELETE", `/connections/sap/${id}`); }
  testSapConnectionParams(i: SapConnectionInput) { return this.req<ConnectionTestResult>("POST", "/connections/sap/test", i); }
  testSapConnection(id: string) { return this.req<ConnectionTestResult>("POST", `/connections/sap/${id}/test`); }

  listPgConnections(clientId?: string) { return this.req<PgConnection[]>("GET", "/connections/postgres", undefined, { clientId }); }
  createPgConnection(i: PgConnectionInput) { return this.req<PgConnection>("POST", "/connections/postgres", i); }
  updatePgConnection(id: string, i: PgConnectionInput) { return this.req<PgConnection>("PUT", `/connections/postgres/${id}`, i); }
  deletePgConnection(id: string) { return this.req<void>("DELETE", `/connections/postgres/${id}`); }
  testPgConnectionParams(i: PgConnectionInput, schema?: string) {
    return this.req<ConnectionTestResult>("POST", "/connections/postgres/test", { ...i, schema });
  }
  testPgConnection(id: string, schema?: string, tableLike?: string) {
    return this.req<ConnectionTestResult>("POST", `/connections/postgres/${id}/test`, { schema, tableLike });
  }

  searchTables(p: TableSearchParams): Promise<TableSearchResult> {
    const { connectionId, ...q } = p;
    return this.req<TableSearchResult>("GET", `/sap/${connectionId}/tables`, undefined, q as Query);
  }
  getTableMetadata(connectionId: string, table: string) {
    return this.req<TableMeta>("GET", `/sap/${connectionId}/tables/${encodeURIComponent(table)}`);
  }

  listPipelines(f?: PipelineListFilter) { return this.req<Pipeline[]>("GET", "/pipelines", undefined, f as Query); }
  getPipeline(id: string) { return this.req<Pipeline>("GET", `/pipelines/${id}`); }
  validatePipeline(i: PipelineInput, opts?: { pipelineId?: string }) {
    return this.req<ValidationResult>("POST", "/pipelines/validate", { pipeline: i, pipelineId: opts?.pipelineId });
  }
  createPipeline(i: PipelineInput, o: SavePipelineOptions) { return this.req<Pipeline>("POST", "/pipelines", i, { activate: o.activate }); }
  updatePipeline(id: string, i: PipelineInput, o: SavePipelineOptions) {
    return this.req<Pipeline>("PUT", `/pipelines/${id}`, i, { activate: o.activate });
  }
  setPipelineStatus(id: string, status: PipelineStatus) { return this.req<Pipeline>("POST", `/pipelines/${id}/status`, { status }); }
  deletePipeline(id: string) { return this.req<void>("DELETE", `/pipelines/${id}`); }

  startExecution(pipelineId: string, opts?: { tables?: string[]; loadMode?: "auto" | "full" }) {
    return this.req<Execution>("POST", `/pipelines/${pipelineId}/executions`, opts ?? {});
  }
  getExecution(id: string) { return this.req<Execution>("GET", `/executions/${id}`); }
  cancelExecution(id: string) { return this.req<Execution>("POST", `/executions/${id}/cancel`); }
  getPipelineSchedule(pipelineId: string) { return this.req<PipelineScheduleView>("GET", `/pipelines/${pipelineId}/schedule`); }
  setSchedulePaused(pipelineId: string, paused: boolean) { return this.req<PipelineScheduleView>("PUT", `/pipelines/${pipelineId}/schedule/pause`, { paused }); }
  getScheduler() { return this.req<SchedulerOverview>("GET", "/scheduler"); }
  saveSchedulerSettings(s: SchedulerSettings) { return this.req<SchedulerOverview>("PUT", "/scheduler/settings", s); }
  getNotifications() { return this.req<NotificationSettings>("GET", "/admin/notifications"); }
  saveNotifications(s: NotificationSettingsInput) { return this.req<NotificationSettings>("PUT", "/admin/notifications", s); }
  testNotifications() { return this.req<NotificationSettings>("POST", "/admin/notifications/test"); }
  listExecutions(f?: ExecutionListFilter) { return this.req<ExecutionSummary[]>("GET", "/executions", undefined, f as Query); }
  listLogs(f?: LogFilter) { return this.req<LogEntry[]>("GET", "/logs", undefined, f as Query); }
}
