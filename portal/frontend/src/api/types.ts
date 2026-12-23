import type {
  ActivityEntry, BackendCapabilities, Client, ClientInput, ConnectionTestResult, DashboardSummary,
  Execution, ExecutionSummary, FunctionalModule, LogEntry, LogLevel, Page, PgConnection,
  PgConnectionInput, Pipeline, PipelineInput, PipelineStatus, PortalUser, RegistrySummary, SapConnection,
  SapConnectionInput, TableMeta, TableSummary, TcodeItem, TcodePage, SapSystemType, UserCreateInput, UserUpdateInput, ValidationResult,
  SqlTemplate, SqlTemplateInput, TransformationStep, StepInput, SqlCheck, SqlPreview, StagingTable,
  QueryToolConnections, QueryToolInput, QueryToolReport,
  TcodeAnalyserConnections, TcodeAnalyseInput, TcodeAnalysis, TcodeJob, TcodeRegistryList, TcodeSource,
  NotificationSettings, NotificationSettingsInput, PipelineScheduleView, SchedulerOverview, SchedulerSettings,
} from "../types/domain";

/** Error shape returned by every endpoint (see docs/API.md §Errors). */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public hint?: string,
    public details?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface TcodeRegistryParams {
  sapConnectionId: string;
  stagingSchema?: string | null;
  pgConnectionId?: string | null;
  q?: string;
}

export interface TableSearchParams {
  connectionId: string;
  query?: string;
  /** search table name, description, or both */
  searchIn?: "name" | "description" | "both";
  module?: FunctionalModule | "";
  /** only tables in the curated catalogue */
  cataloguedOnly?: boolean;
  limit?: number;
  offset?: number;
}

export interface TableSearchResult {
  items: TableSummary[];
  total: number;
  source: "registry" | "DD02L" | "catalogue" | "demo";
  /** schema.table of the metadata registry the tables came from */
  registry?: string;
}

export interface SqlRequest {
  pipelineId: string;
  sql: string;
  params?: Record<string, string | null>;
  paramDefs?: { name: string; label: string; default?: string | null }[];
  limit?: number;
}

export interface TcodeSearchParams {
  q?: string;
  system?: SapSystemType;
  customOnly?: boolean;
  limit?: number;
  offset?: number;
}

export interface ActivityFilter {
  q?: string;
  action?: string;
  userId?: string;
  entityType?: string;
  outcome?: string;
  dateFrom?: string;
  dateTo?: string;
  offset?: number;
  limit?: number;
}

export interface PipelineListFilter {
  clientId?: string;
  status?: PipelineStatus | "";
  module?: FunctionalModule | "";
  q?: string;
}

export interface ExecutionListFilter {
  pipelineId?: string;
  clientId?: string;
  status?: string;
  limit?: number;
}

export interface LogFilter {
  executionId?: string;
  pipelineId?: string;
  level?: LogLevel | "";
  q?: string;
  limit?: number;
}

export interface SavePipelineOptions {
  /** true = Save and Activate (server re-validates); false = Save as Draft */
  activate: boolean;
}

/**
 * The only way the UI talks to the backend. Two implementations:
 *  - HttpApiService  → Python portal API (docs/API.md)
 *  - MockApiService  → in-browser demo data, every result flagged as demo/simulated
 */
export interface ApiService {
  readonly mode: "mock" | "http";

  /* sign-in */
  authStatus(): Promise<{ setupRequired: boolean }>;
  setupAdmin(input: { username: string; displayName?: string; password: string }): Promise<{ user: PortalUser }>;
  login(username: string, password: string): Promise<{ user: PortalUser }>;
  logout(): Promise<void>;
  me(): Promise<{ user: PortalUser }>;
  changePassword(currentPassword: string, newPassword: string): Promise<void>;

  /* admin panel */
  listUsers(): Promise<PortalUser[]>;
  createUser(input: UserCreateInput): Promise<PortalUser>;
  updateUser(id: string, input: UserUpdateInput): Promise<PortalUser>;
  resetUserPassword(id: string, password: string, mustChangePassword: boolean): Promise<PortalUser>;
  deleteUser(id: string): Promise<void>;
  listActivity(filter?: ActivityFilter): Promise<Page<ActivityEntry>>;

  /* transformations & SQL templates */
  listTemplates(filter?: { owner?: string; clientId?: string }): Promise<SqlTemplate[]>;
  getTemplate(id: string): Promise<SqlTemplate>;
  createTemplate(input: SqlTemplateInput): Promise<SqlTemplate>;
  updateTemplate(id: string, input: SqlTemplateInput): Promise<SqlTemplate>;
  deleteTemplate(id: string): Promise<void>;
  shareTemplate(id: string, userIds: string[], everyone: boolean): Promise<SqlTemplate>;
  convertSql(sql: string): Promise<{ sql: string; tables: string[]; skipped: string[] }>;
  listSteps(pipelineId: string, check?: boolean): Promise<TransformationStep[]>;
  getStep(id: string): Promise<TransformationStep>;
  createStep(pipelineId: string, input: StepInput): Promise<TransformationStep>;
  updateStep(id: string, input: StepInput): Promise<TransformationStep>;
  setStepActive(id: string, active: boolean): Promise<TransformationStep>;
  deleteStep(id: string): Promise<void>;
  reorderSteps(pipelineId: string, ids: string[]): Promise<TransformationStep[]>;
  runTransformations(pipelineId: string): Promise<Execution>;
  stagingTables(pipelineId: string): Promise<StagingTable[]>;
  checkSql(p: SqlRequest): Promise<SqlCheck>;
  previewSql(p: SqlRequest): Promise<SqlPreview>;

  /* SAP Query Tool: test a query on a live SAP sample without running a pipeline */
  queryToolConnections(): Promise<QueryToolConnections>;
  runQueryTool(input: QueryToolInput): Promise<QueryToolReport>;

  /* SAP T-code Analyser: backtrack a t-code to its program, tables, function modules and ABAP source */
  tcodeAnalyserConnections(): Promise<TcodeAnalyserConnections>;
  /** starts a background analysis (reads SAP repository tables over RFC, updates the t-code registry) */
  startTcodeAnalysis(input: TcodeAnalyseInput): Promise<TcodeJob>;
  getTcodeJob(id: string): Promise<TcodeJob>;
  listTcodeJobs(sapConnectionId?: string): Promise<TcodeJob[]>;
  cancelTcodeJob(id: string): Promise<TcodeJob>;
  /** t-codes analysed so far, from <schema>.sap_<x>_tcode_registry (no SAP call) */
  tcodeRegistry(p: TcodeRegistryParams): Promise<TcodeRegistryList>;
  tcodeAnalysis(tcode: string, p: TcodeRegistryParams): Promise<TcodeAnalysis>;
  tcodeSource(tcode: string, name: string, p: TcodeRegistryParams): Promise<TcodeSource>;

  /* metadata registry & suggestions */
  registrySummary(): Promise<RegistrySummary[]>;
  /** T-code search in the registry filled by sap_tcode_extractor.py (no SAP call) */
  searchTcodes(p: TcodeSearchParams): Promise<TcodePage>;
  getTcode(tcode: string, system?: SapSystemType): Promise<TcodeItem>;

  getCapabilities(): Promise<BackendCapabilities>;
  getDashboardSummary(): Promise<DashboardSummary>;

  listClients(): Promise<Client[]>;
  createClient(input: ClientInput): Promise<Client>;
  updateClient(id: string, input: ClientInput): Promise<Client>;
  deleteClient(id: string): Promise<void>;

  listSapConnections(clientId?: string): Promise<SapConnection[]>;
  createSapConnection(input: SapConnectionInput): Promise<SapConnection>;
  updateSapConnection(id: string, input: SapConnectionInput): Promise<SapConnection>;
  deleteSapConnection(id: string): Promise<void>;
  /** Test unsaved parameters (password required) */
  testSapConnectionParams(input: SapConnectionInput): Promise<ConnectionTestResult>;
  /** Test a saved connection with its stored secret */
  testSapConnection(id: string): Promise<ConnectionTestResult>;

  listPgConnections(clientId?: string): Promise<PgConnection[]>;
  createPgConnection(input: PgConnectionInput): Promise<PgConnection>;
  updatePgConnection(id: string, input: PgConnectionInput): Promise<PgConnection>;
  deletePgConnection(id: string): Promise<void>;
  testPgConnectionParams(input: PgConnectionInput, schema?: string): Promise<ConnectionTestResult>;
  testPgConnection(id: string, schema?: string, tableLike?: string): Promise<ConnectionTestResult>;

  searchTables(params: TableSearchParams): Promise<TableSearchResult>;
  getTableMetadata(connectionId: string, table: string): Promise<TableMeta>;

  listPipelines(filter?: PipelineListFilter): Promise<Pipeline[]>;
  getPipeline(id: string): Promise<Pipeline>;
  validatePipeline(input: PipelineInput, opts?: { pipelineId?: string }): Promise<ValidationResult>;
  createPipeline(input: PipelineInput, opts: SavePipelineOptions): Promise<Pipeline>;
  updatePipeline(id: string, input: PipelineInput, opts: SavePipelineOptions): Promise<Pipeline>;
  setPipelineStatus(id: string, status: PipelineStatus): Promise<Pipeline>;
  deletePipeline(id: string): Promise<void>;

  startExecution(pipelineId: string, opts?: { tables?: string[]; loadMode?: "auto" | "full" }): Promise<Execution>;
  getExecution(id: string): Promise<Execution>;
  cancelExecution(id: string): Promise<Execution>;
  // scheduler & e-mail alerts
  getPipelineSchedule(pipelineId: string): Promise<PipelineScheduleView>;
  setSchedulePaused(pipelineId: string, paused: boolean): Promise<PipelineScheduleView>;
  getScheduler(): Promise<SchedulerOverview>;
  saveSchedulerSettings(s: SchedulerSettings): Promise<SchedulerOverview>;
  getNotifications(): Promise<NotificationSettings>;
  saveNotifications(s: NotificationSettingsInput): Promise<NotificationSettings>;
  testNotifications(): Promise<NotificationSettings>;
  listExecutions(filter?: ExecutionListFilter): Promise<ExecutionSummary[]>;
  listLogs(filter?: LogFilter): Promise<LogEntry[]>;
}
