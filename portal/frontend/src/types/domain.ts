/* ---------------------------------------------------------------------------
 * Domain model shared by the UI, the API service layer and the mock backend.
 * Field names mirror the JSON contract in docs/API.md (camelCase on the wire).
 * ------------------------------------------------------------------------- */

export type SapSystemType = "ECC" | "HANA";

/** How the backend reaches SAP.
 *  RFC_ASHOST — PyRFC to an ABAP application server (what connections.py does today, ECC and HANA).
 *  RFC_MSHOST — PyRFC through a message server / logon group (PyRFC supports it; connections.py does not yet).
 *  HANA_SQL   — direct SQL to the HANA database (hdbcli). Commented out in requirements.txt. */
export type SapConnectorType = "RFC_ASHOST" | "RFC_MSHOST" | "HANA_SQL";

export const FUNCTIONAL_MODULES = [
  "Sales",
  "Purchase",
  "Inventory",
  "Finance",
  "Production & Maintenance",
  "HR",
  "Masters",
] as const;
export type FunctionalModule = (typeof FUNCTIONAL_MODULES)[number];

export type FeatureStatus = "supported" | "planned";

export interface ConnectionTestResult {
  ok: boolean;
  message: string;
  /** e.g. COMMUNICATION_FAILURE, LOGON_FAILURE, TIMEOUT, AUTH_FAILED, SCHEMA_MISSING */
  errorCode?: string;
  hint?: string;
  latencyMs?: number;
  details?: Record<string, string>;
  testedAt: string;
  /** true when the result comes from the mock API (no network call was made) */
  simulated?: boolean;
  /** PostgreSQL test with a table-name pattern: staging tables that already exist with that name */
  existingTables?: string[];
}

/* ----------------------------- Clients ----------------------------------- */

export interface Client {
  id: string;
  name: string;
  /** short code used in names and EVA_CONFIG Customer_Master lookups */
  code: string;
  description?: string;
  active: boolean;
  createdAt: string;
}
export type ClientInput = Omit<Client, "id" | "createdAt">;

/* ----------------------------- Connections ------------------------------- */

export interface SapRfcParams {
  /** Application server host (PyRFC `ashost`) */
  ashost?: string;
  /** System number, 2 digits (PyRFC `sysnr`) */
  sysnr?: string;
  /** SAP logon client, 3 digits (PyRFC `client`) */
  client?: string;
  /** System ID — informational for ASHOST, required for MSHOST (PyRFC `sysid`) */
  sysid?: string;
  /** SAP router string, optional (PyRFC `saprouter`) */
  saprouter?: string;
  /** Logon language (PyRFC `lang`) */
  lang?: string;
  /** Message server (MSHOST only) */
  mshost?: string;
  msserv?: string;
  group?: string;
}

export interface HanaSqlParams {
  hanaHost?: string;
  instanceNumber?: string;
  sqlPort?: number;
  tenantDatabase?: string;
  dbSchema?: string;
}

export interface SapConnection {
  id: string;
  clientId: string;
  name: string;
  systemType: SapSystemType;
  connectorType: SapConnectorType;
  params: SapRfcParams & HanaSqlParams;
  user: string;
  /** The API never returns the password itself. */
  hasPassword: boolean;
  lastTest?: ConnectionTestResult;
  createdAt: string;
  updatedAt: string;
}

export interface SapConnectionInput {
  clientId: string;
  name: string;
  systemType: SapSystemType;
  connectorType: SapConnectorType;
  params: SapRfcParams & HanaSqlParams;
  user: string;
  /** Write-only. Omit on update to keep the stored secret. */
  password?: string;
}

export type PgSslMode = "disable" | "prefer" | "require" | "verify-full";

export interface PgConnection {
  id: string;
  /** null = shared target usable by any client */
  clientId: string | null;
  name: string;
  host: string;
  port: number;
  database: string;
  defaultSchema: string;
  user: string;
  sslMode: PgSslMode;
  hasPassword: boolean;
  lastTest?: ConnectionTestResult;
  createdAt: string;
  updatedAt: string;
}

export interface PgConnectionInput {
  clientId: string | null;
  name: string;
  host: string;
  port: number;
  database: string;
  defaultSchema: string;
  user: string;
  sslMode: PgSslMode;
  password?: string;
}

/* ----------------------------- Capabilities ------------------------------ */

export type FullLoadMode = "truncate_reload" | "append";
export type MergeStrategy = "upsert" | "merge" | "append";
export type DeleteHandling = "ignore" | "soft_delete" | "periodic_full_reconcile";

export interface Capability<T extends string> {
  value: T;
  label: string;
  status: FeatureStatus;
  note?: string;
}

export interface BackendCapabilities {
  backendVersion: string;
  /** what extraction engine sits behind the API */
  engine: string;
  sapConnectors: (Capability<SapConnectorType> & { systemTypes: SapSystemType[] })[];
  fullLoadModes: Capability<FullLoadMode>[];
  incrementalLoad: Capability<"incremental">;
  /** pipeline-wide incremental load by changed documents */
  documentIncremental?: Capability<string>;
  mergeStrategies: Capability<MergeStrategy>[];
  deleteHandling: Capability<DeleteHandling>[];
  scheduling: Capability<"scheduler">;
  liveTableDiscovery: Capability<string>;
  /** staging schema per SAP system, as in connections.get_postgres_schema() */
  stagingSchemas?: Record<SapSystemType, string>;
  /** where transformation steps write report tables, per SAP system */
  reportSchemas?: Record<SapSystemType, string>;
  /** false in demo mode without a database: SQL preview and runs are not available */
  sqlPreview?: boolean;
  /** schema.table of the metadata registry per SAP system */
  metadataRegistry?: Record<SapSystemType, string>;
}

/* ----------------------------- SAP metadata ------------------------------ */

/** ABAP Dictionary data types as returned by DD03L.DATATYPE */
export type AbapType =
  | "CLNT" | "CHAR" | "NUMC" | "DATS" | "TIMS" | "DEC" | "CURR" | "QUAN"
  | "CUKY" | "UNIT" | "LANG" | "INT1" | "INT2" | "INT4" | "INT8" | "FLTP"
  | "RAW" | "STRG" | "SSTR" | "UTCL" | "LCHR" | "ACCP" | "PREC";

export interface ColumnMeta {
  name: string;
  position: number;
  description: string;
  /** null when type metadata is not available (catalogue-only table) */
  dataType: AbapType | null;
  length: number | null;
  decimals: number | null;
  isKey: boolean;
  /** DD03L.DOMNAME, when known — e.g. TZNTSTMPS identifies UTC timestamps */
  domain?: string;
}

export interface TableSummary {
  name: string;
  description: string;
  module: FunctionalModule | null;
  systems: SapSystemType[];
  /** TRANSP / CLUSTER / POOL / VIEW, from DD02L */
  tableClass?: string;
  /** Present in the curated catalogue (sap_tables_by_module.yaml) */
  catalogued: boolean;
  catalogueRole?: string;
}

/** registry = sap_<system>_metadata filled by the ECC / HANA metadata extraction scripts (no RFC at design time) */
export type MetadataSource = "registry" | "DD03L" | "catalogue" | "demo";

export interface TableMeta extends TableSummary {
  columns: ColumnMeta[];
  metadataSource: MetadataSource;
  /** rough row count when the backend can provide one */
  estimatedRows?: number;
}

/* ----------------------------- Pipelines --------------------------------- */

export type LoadType = "full" | "incremental";
export type WatermarkType = "date" | "timestamp" | "numeric";
export type Frequency = "pipeline" | "manual" | "hourly" | "daily" | "weekly" | "monthly";
export type FilterOperator = "EQ" | "NE" | "IN" | "GE" | "LE" | "BETWEEN";
export type IncrementalCondition = "GE" | "GT";

export interface FullLoadConfig {
  mode: FullLoadMode;
}

export interface IncrementalConfig {
  watermarkColumn: string;
  watermarkType: WatermarkType;
  lookbackDays: number;
  /** YYYY-MM-DD. Used for the first run when no watermark is stored yet. */
  initialExtractionDate: string;
  /** Rendered as: <watermark> <GE|GT> (last watermark − lookback) */
  condition: IncrementalCondition;
  mergeStrategy: MergeStrategy;
  primaryKey: string[];
  deleteHandling: DeleteHandling;
}

/** Static filter on a table. Values are literals or pipeline selection parameters, never SQL. */
export interface TableFilter {
  id: string;
  field: string;
  operator: FilterOperator;
  /** literal value(s) */
  values?: string[];
  /** or take the value from pipeline selection: units | dateFrom | dateTo | language */
  param?: "units" | "dateFrom" | "dateTo" | "language";
}

/** Key chaining used by the existing extractors: child table filtered by keys collected from a parent. */
export interface TableDependency {
  parentTable: string;
  parentField: string;
  childField: string;
}

export interface TableConfig {
  sapTable: string;
  description: string;
  metadataSource: MetadataSource;
  selectedColumns: string[];
  /** "Entire table": the extractor reads every registry field at run time, including fields SAP adds
   *  later (after the metadata script is rerun); selectedColumns then mirrors the fields known today */
  allColumns?: boolean;
  /** order of extraction (1 = anchor) */
  extractionOrder: number;
  dependsOn: TableDependency | null;
  filters: TableFilter[];
  loadType: LoadType;
  full: FullLoadConfig;
  incremental: IncrementalConfig | null;
  frequency: Frequency;
  targetTable: string;
}

export type PipelineStatus = "draft" | "active" | "disabled";
export type UnitType = "company_code" | "plant" | "none";
export type PeriodSplit = "none" | "fortnight" | "month";

export interface PipelineSelection {
  unitType: UnitType;
  units: string[];
  /** default extraction window for anchor filters (YYYY-MM-DD) */
  dateFrom: string;
  dateTo: string;
  language: string;
  /** the existing orchestrators run in 15-day windows */
  periodSplit: PeriodSplit;
}

export interface PipelineTarget {
  connectionId: string;
  schema: string;
  /** must contain {table}; may contain {prefix} and {system} */
  tableNamePattern: string;
  prefix: string;
  /** post-load stored procedure, identifier only */
  loadProcedure: string;
}

export interface PipelineSchedule {
  frequency: Exclude<Frequency, "pipeline">;
  /** HH:MM in IST; for hourly schedules only the minutes are used (minutes past every hour) */
  time: string;
  /** weekly: 0 = Monday … 6 = Sunday */
  weekday?: number;
  /** monthly: 1–28 */
  dayOfMonth?: number;
  /** paused on the pipeline page (no new pipeline version) */
  paused?: boolean;
}

/** GET /pipelines/{id}/schedule */
export interface ScheduleEvent {
  id: string; ts: string; kind: "started" | "succeeded" | "failed" | "missed" | "skipped" | "not_started";
  pipelineId: string; pipelineName: string; slot: string | null; reason: string; hint: string; executionId: string | null;
}
export interface PipelineScheduleView {
  timezone: string; description: string; schedule: PipelineSchedule; active: boolean; nextRuns: string[];
  schedulerRunning: boolean; schedulerEnabled: boolean; events: ScheduleEvent[];
}
export interface SchedulerSettings { enabled: boolean; maxConcurrent: number; catchUpMissed: boolean; graceMinutes?: number }
export interface SchedulerOverview {
  timezone: string; now: string; running: boolean; lastTick: string | null; lastError: string | null;
  settings: SchedulerSettings;
  pipelines: { pipelineId: string; pipelineName: string; status: string; schedule: string; paused: boolean; nextRun: string | null }[];
  queue: { pipelineId: string; slot: string }[]; active: string[]; events: ScheduleEvent[];
}
export interface NotificationSettings {
  enabled: boolean; recipients: string[]; smtpHost: string; smtpPort: number; security: "starttls" | "ssl" | "none";
  username: string; fromAddress: string; portalUrl: string; notifyMissed: boolean; notifyFailures: boolean;
  /** verify the SMTP server's TLS certificate (turn off only for an internal server you trust) */
  verifyTls?: boolean;
  hasPassword?: boolean; lastSent?: string | null; lastError?: { at: string; message: string } | null;
}
export interface NotificationSettingsInput extends Omit<NotificationSettings, "hasPassword" | "lastSent" | "lastError"> {
  password?: string; clearPassword?: boolean;
}

/* ---------------------- Incremental load (changed documents) ---------------------- */

/** Literal condition on a change-signal table, e.g. CDHDR.OBJECTCLAS = VERKBELEG. */
export interface SignalCondition {
  id: string;
  field: string;
  operator: "EQ" | "NE" | "IN";
  values: string[];
}

/** One way SAP shows that a document was created or changed: rows of `table` with `dateField` on or after the
 *  watermark minus the lookback; `keyField` holds the document key (VBFA.VBELV, CDHDR.OBJECTID …). */
export interface ChangeSignal {
  id: string;
  table: string;
  dateField: string;
  keyField: string;
  label: string;
  /** skipped with a warning when it cannot be read (no authorisation, not in the registry) */
  optional: boolean;
  conditions: SignalCondition[];
}

export type PipelineLoadMode = "full" | "incremental";

/** Pipeline-wide load mode. Incremental = the changed documents are found by the signals and replaced in staging. */
export interface PipelineLoad {
  mode: PipelineLoadMode;
  /** field of the first table that identifies a document (VBELN, EBELN, AUFNR …) */
  documentKey: string;
  lookbackDays: number;
  maxDocuments: number;
  signals: ChangeSignal[];
}

/** Watermark kept on the pipeline after each successful run (the truth is <schema>.portal_load_state). */
export interface PipelineLoadState {
  watermark: string;
  lastMode: "full" | "incremental";
  executionId: string;
  updatedAt: string;
}

/** What one run of an incremental pipeline did. */
export interface ExecutionLoad {
  pipelineMode: "incremental";
  requested?: "auto" | "full";
  mode: "full" | "incremental" | null;
  reason?: string;
  since?: string | null;
  watermarkBefore?: string | null;
  documents?: number | null;
  signals?: Record<string, { documents?: number; new?: number; skipped?: string }> | null;
  watermark?: string;
}

export interface PipelineInput {
  clientId: string;
  name: string;
  module: FunctionalModule;
  tcode: string;
  description: string;
  /** report chosen in step 1 (a template "report" name; "" = Other / start blank) */
  report?: string;
  /** the template of that report for the source system (set once the system is known) */
  templateId?: string | null;
  source: { connectionId: string; systemType: SapSystemType };
  target: PipelineTarget;
  selection: PipelineSelection;
  schedule: PipelineSchedule;
  /** missing on pipelines saved before incremental loads existed = full */
  load?: PipelineLoad;
  tables: TableConfig[];
}

export interface Pipeline extends PipelineInput {
  id: string;
  status: PipelineStatus;
  version: number;
  createdAt: string;
  updatedAt: string;
  lastExecution?: ExecutionSummary;
  loadState?: PipelineLoadState;
}

/* ----------------------------- Validation -------------------------------- */

export type IssueLevel = "error" | "warning" | "info";

export interface ValidationIssue {
  level: IssueLevel;
  /** wizard step 1–6 the issue belongs to */
  step: number;
  table?: string;
  field?: string;
  message: string;
  hint?: string;
}

export interface ValidationResult {
  /** true when there are no errors (warnings allowed) */
  valid: boolean;
  /** true when the pipeline can be activated (no errors, no planned-only features) */
  activatable: boolean;
  issues: ValidationIssue[];
  source: "client" | "server";
  checkedAt: string;
}

/* ----------------------------- Executions -------------------------------- */

export type ExecutionStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export type TableRunStatus = "pending" | "running" | "succeeded" | "failed" | "skipped";

export interface TableRun {
  sapTable: string;
  targetTable: string;
  status: TableRunStatus;
  rowsExtracted: number | null;
  rowsLoaded: number | null;
  durationMs: number | null;
  error?: string;
}

export interface ExecutionError {
  code: string;
  message: string;
  hint?: string;
}

export interface ExecutionSummary {
  id: string;
  pipelineId: string;
  pipelineName: string;
  clientId: string;
  status: ExecutionStatus;
  trigger: "manual" | "schedule" | "transform";
  startedAt: string;
  finishedAt: string | null;
  durationMs: number | null;
  rowsLoaded: number | null;
  simulated?: boolean;
  /** incremental pipelines: full or changed documents, since when, how many */
  load?: ExecutionLoad | null;
}

export interface Execution extends ExecutionSummary {
  tables: TableRun[];
  /** transformation steps of this run (after the extraction, or alone for trigger "transform") */
  transforms?: TransformRun[];
  /** "transform" while the steps run after the extraction */
  phase?: "transform" | null;
  /** 0–100 */
  progress: number;
  error?: ExecutionError;
}

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR";

export interface LogEntry {
  ts: string;
  level: LogLevel;
  executionId: string;
  pipelineId: string;
  pipelineName: string;
  table?: string;
  message: string;
}

/* ----------------------------- Dashboard --------------------------------- */

export interface DashboardSummary {
  clients: number;
  sapConnections: number;
  pgConnections: number;
  activePipelines: number;
  draftPipelines: number;
  configuredTables: number;
  executions: { succeeded: number; failed: number; running: number; windowDays: number };
  recent: ExecutionSummary[];
}


/* ---------------------------------------------------------------- users, permissions, activity */
export type UserRole = "admin" | "superuser" | "user";
export const PERMISSIONS = ["create", "alter", "delete", "execute"] as const;
export type Permission = (typeof PERMISSIONS)[number];
export type PermissionSet = Record<Permission, boolean>;

export interface PortalUser {
  id: string;
  username: string;
  displayName: string;
  email?: string | null;
  role: UserRole;
  permissions: PermissionSet;
  active: boolean;
  mustChangePassword: boolean;
  createdAt: string;
  updatedAt?: string;
  lastLoginAt?: string | null;
  lastLoginIp?: string | null;
}

export interface UserCreateInput {
  username: string;
  displayName: string;
  email?: string;
  role: UserRole;
  permissions?: PermissionSet;
  active: boolean;
  password: string;
  mustChangePassword: boolean;
}
export type UserUpdateInput = Omit<UserCreateInput, "username" | "password" | "mustChangePassword">;

export interface ActivityEntry {
  id: string;
  ts: string;
  action: string;
  outcome: "success" | "failed" | "denied";
  userId: string | null;
  username: string | null;
  displayName: string | null;
  ip: string;
  userAgent?: string;
  entityType: string | null;
  entityId: string | null;
  entityName: string | null;
  details: Record<string, unknown>;
}

export interface Page<T> { items: T[]; total: number; offset: number; limit: number }

export interface RegistrySummary {
  system: SapSystemType;
  registry: string;
  available: boolean;
  tables?: number;
  fields?: number;
  lastSync?: string | null;
  error?: { code: string; message: string; hint?: string };
  /** T-code registry (sap_tcode_extractor.py) */
  tcodeRegistry?: string;
  tcodes?: number;
  customTcodes?: number;
  tcodeLastSync?: string | null;
  tcodeError?: { code: string; message: string; hint?: string };
}

/** One SAP transaction code from sap_<system>_tcode_metadata (TSTC + TSTCT). */
export interface TcodeItem {
  tcode: string;
  description: string;
  program?: string | null;
  screen?: string | null;
  info?: string | null;
  /** systems whose registry has it */
  systems: SapSystemType[];
  syncedAt?: string | null;
  /** also known from the PICFARE pipeline catalogue or an existing portal pipeline */
  catalogue?: { label: string; module?: FunctionalModule | null; source: "catalogue" | "pipeline" };
}

export interface TcodePage extends Page<TcodeItem> {
  /** registry = sap_tcode_extractor.py tables; catalogue = fallback when no registry exists yet */
  source: "registry" | "catalogue";
  registries: Record<SapSystemType, string>;
  systems: SapSystemType[];
  missing: { system: SapSystemType; registry: string; hint: string }[];
  error?: { code: string; message: string; hint?: string };
}


/* ---------------------------------------------------------------- transformations & SQL templates */
export interface TemplateParam { name: string; label: string; default?: string | null }

export interface SqlTemplate {
  id: string;
  name: string;
  /** groups the ECC and S/4HANA versions of one report (a custom template is its own report) */
  report?: string;
  module: string;
  systems: SapSystemType[];
  tcode?: string | null;
  description: string;
  grain: string;
  /** SQL with {{SAPTABLE}} and {{param}} placeholders */
  sql: string;
  params: TemplateParam[];
  /** SAP tables the SQL uses and the columns detected per table */
  tables: { name: string; columns: string[]; star: boolean }[];
  outputTable: string;
  /** filters a pipeline should have for this query (the wizard adds them), e.g. AUFK.AUTYP = 10 for COOIS */
  pipelineFilters?: TemplatePipelineFilter[];
  version: number;
  /** predefined = shipped with the portal, read-only; custom = made by a user */
  kind: "predefined" | "custom";
  builtIn: boolean;
  source?: string | null;
  updatedAt?: string;
  updatedBy?: string | null;
  createdAt?: string;
  /* custom templates */
  ownerId?: string | null;
  ownerName?: string | null;
  clientId?: string | null;
  clientName?: string | null;
  baseTemplateId?: string | null;
  baseName?: string;
  /** base version this template was written against / the base's current version */
  baseVersion?: number | null;
  baseLatestVersion?: number;
  copiedFromId?: string | null;
  sharedWith?: string[];
  sharedWithAll?: boolean;
  /* for the signed-in user */
  canEdit?: boolean;
  mine?: boolean;
  sharedToMe?: boolean;
}
export interface TemplatePipelineFilter { table: string; field: string; operator: "EQ" | "NE" | "IN"; values: string[]; reason?: string }
export type SqlTemplateInput = Pick<SqlTemplate, "name" | "module" | "systems" | "tcode" | "description" | "grain" | "sql" | "params" | "outputTable">
  & { baseTemplateId?: string | null; clientId?: string | null; rebase?: boolean };

export interface StepOutput { schema?: string; table: string; mode: "table" | "view"; uniqueKey: string[] }

export interface TransformationStep {
  id: string;
  pipelineId: string;
  order: number;
  name: string;
  description: string;
  sql: string;
  params: Record<string, string | null>;
  paramDefs: TemplateParam[];
  templateId?: string | null;
  templateVersion?: number | null;
  templateName?: string;
  templateKind?: "predefined" | "custom";
  templateLatestVersion?: number;
  templateDeleted?: boolean;
  kind: "template" | "sql";
  output: Required<StepOutput>;
  active: boolean;
  version: number;
  updatedAt: string;
  updatedBy?: string | null;
  lastRun?: { at: string; status: TableRunStatus; rows?: number | null; durationMs?: number | null; error?: string | null } | null;
  history?: { version: number; sql: string; savedAt?: string; savedBy?: string }[];
  check?: SqlCheck;
}
export interface StepInput {
  name: string;
  description?: string;
  sql: string;
  params: Record<string, string | null>;
  paramDefs?: TemplateParam[];
  templateId?: string | null;
  templateVersion?: number | null;
  edited?: boolean;
  output: StepOutput;
  active?: boolean;
}

export interface SqlCheckTable {
  sapTable: string;
  status: "ready" | "missing" | "missing_columns" | "not_loaded";
  columnsNeeded: string[];
  columnsMissing: string[];
  /** business names from the metadata registry, by staging column name */
  columnLabels?: Record<string, string>;
  description?: string;
  schema?: string;
  table?: string;
  pipelineId?: string;
  pipelineName?: string;
  own?: boolean;
  loaded?: boolean | null;
  notInRegistry?: boolean;
}
export interface SqlCheck {
  ok: boolean;
  targetReachable?: boolean;
  tables: SqlCheckTable[];
  params: { name: string; label: string; value?: string | null; missing: boolean }[];
  issues: { level: "error" | "warning"; code: string; message: string; table?: string }[];
}
export interface SqlPreview {
  columns: { name: string; type: string }[];
  rows: unknown[][];
  rowCount: number;
  truncated: boolean;
  elapsedMs: number;
  duplicateColumns: string[];
  sql: string;
}
export interface StagingTable {
  sapTable: string;
  schema: string;
  table: string;
  pipelineId: string;
  pipelineName: string;
  own: boolean;
  description: string;
  columns: { name: string; description: string; isKey: boolean }[];
}
export interface TransformRun {
  stepId: string;
  name: string;
  output: string;
  mode: "table" | "view";
  status: TableRunStatus;
  rows?: number | null;
  durationMs?: number | null;
  error?: string | null;
}

/* ---------------- SAP Query Tool (live SAP sample, no pipeline run) ---------------- */
export interface QueryToolConnections {
  sap: {
    id: string; name: string; systemType: SapSystemType; clientId: string;
    /** staging schema set on the connection (e.g. sap_stg_ups), if any */
    stagingSchema?: string | null;
    /** schema the tool uses when none is chosen: the connection's own, else by system type */
    defaultSchema?: string;
  }[];
  postgres: { id: string; name: string; clientId: string | null; database: string }[];
  /** staging schemas offered in the page (each has its registry sap_<x>_metadata next to it) */
  stagingSchemas?: string[];
  /** sap_sql_query_preview.py found in the PICFARE folder */
  toolAvailable: boolean;
  simulated: boolean;
}

export interface QueryToolInput {
  sapConnectionId: string;
  pgConnectionId?: string | null;
  sql: string;
  /** check = query checks and read plan, no SAP data; preview = live SAP sample + query */
  mode: "check" | "preview";
  rows: number;
  sampleRows: number;
  /** staging schema + its metadata registry; null = the connection's default */
  stagingSchema?: string | null;
  companyCodes: string[];
  plants: string[];
  params: Record<string, string>;
}

export interface QueryToolCheck { level: "error" | "warning" | "info"; code: string; message: string; table?: string }

export interface QueryToolTable {
  sapTable: string;
  aliases: string[];
  /** start = read with the sample size; joined = read for its parent's key values; separate = own sample, not linked */
  role: "start" | "joined" | "separate";
  chains: { parentTable: string; parentField: string; childField: string; source: "join" | "pipeline" | "shared key" }[];
  filters: { condition: string; source: string }[];
  columns: string[];
  metadata: string;
  staging: string;
  rowsRead: number;
  capped: boolean;
  rfcCalls: number;
  seconds: number;
  sample?: { columns: string[]; rows: string[][] };
}

export interface QueryToolReport {
  status: "ok" | "planned" | "error";
  mode: "check" | "preview";
  exitCode: number;
  system?: SapSystemType;
  /** staging schema the query ran against, and the registry the field lists came from */
  stagingSchema?: string;
  registry?: string;
  readFunction?: string;
  rfcCalls?: number;
  seconds: number;
  params?: Record<string, string>;
  tables?: QueryToolTable[];
  result?: { columns: string[]; rows: unknown[][]; rowCount: number; rowCountCapped: boolean; seconds?: number };
  checks: QueryToolCheck[];
  error?: { kind: string; code: string; message: string; hint?: string; table?: string; line?: number };
  simulated?: boolean;
  /** the query with SAP tables as {{TABLE}} (staging / plain names converted) and {{param}} kept: for "Save as template" */
  templateSql?: string;
  templateTables?: string[];
  connection?: { sapConnectionId: string; sapName: string; systemType: SapSystemType; stagingSchema?: string;
    pgConnectionId: string | null; pgName: string | null };
}

/* ------------------------------------------------------------------ SAP T-code Analyser */
/** Connections offered on the T-code Analyser page (same SAP / PostgreSQL / schema lists as the Query Tool). */
export interface TcodeAnalyserConnections extends Omit<QueryToolConnections, "toolAvailable"> {
  /** sap_tcode_analyser.py found in the PICFARE folder */
  toolAvailable: boolean;
  /** UPS\UPS_tcode_backtrack.py (the backtracking logic the analyser loads) found */
  backtrackAvailable: boolean;
  /** where the .abap files are saved: <sourceRoot>\<SYSTEM>\<TCODE>\ */
  sourceRoot: string;
}

export interface TcodeAnalyseInput {
  sapConnectionId: string;
  pgConnectionId?: string | null;
  tcode: string;
  /** registry next to this schema (sap_stg_ups -> sap_ups_tcode_*); null = the connection's default */
  stagingSchema?: string | null;
  includeRoles: boolean;
  /** extra programs / includes to read and scan (e.g. a user exit) */
  scanIncludes: string[];
}

/** One row of <schema>.sap_<x>_tcode_dependencies (column names as stored). */
export interface TcodeDependency {
  dep_type: "PROGRAM" | "INCLUDE" | "TABLE" | "VIEW" | "STRUCTURE" | "FUNCTION" | "RELATION" | "AUTH_OBJECT"
    | "AUTH_START_CHECK" | "ROLE" | "CALLED_TCODE" | "SUBMITTED_PROGRAM" | string;
  dep_name: string;
  dep_class?: string | null;
  dep_desc?: string | null;
  /** where it was found: D010TAB, D010INC, SCAN:<include>, CROSS, FG:<group>, TSTCA, USOBX_C … (comma separated) */
  dep_source?: string | null;
  extra?: Record<string, unknown> | null;
  /** tables only: already in the field registry sap_<x>_metadata (null = registry not read) */
  in_metadata_registry?: boolean | null;
  is_active?: boolean;
}

/** Header row of <schema>.sap_<x>_tcode_registry (column names as stored). */
export interface TcodeHeader {
  tcode: string;
  tcode_desc?: string | null;
  program_name?: string | null;
  effective_program?: string | null;
  screen_no?: string | null;
  called_tcode?: string | null;
  tcode_package?: string | null;
  tcode_author?: string | null;
  program_package?: string | null;
  package_desc?: string | null;
  app_component?: string | null;
  app_component_desc?: string | null;
  program_type?: string | null;
  program_created_by?: string | null;
  program_created_on?: string | null;
  program_changed_by?: string | null;
  program_changed_on?: string | null;
  function_group?: string | null;
  include_count?: number | null;
  table_count?: number | null;
  view_count?: number | null;
  function_count?: number | null;
  auth_object_count?: number | null;
  role_count?: number | null;
  extract_warnings?: string | null;
  source_connection_id?: string;
  sap_system_type?: string;
  sap_language?: string;
  metadata_sync_ts?: string | null;
}

export interface TcodeSourceFile { name: string; lines: number; bytes: number; modifiedAt?: string }

export interface TcodeAnalysis {
  status: "succeeded" | "not_found" | "failed";
  tcode: string;
  /** UPS / HANA / ECC: the staging schema's system (names the registry and the source folder) */
  system: string;
  sapSystemType?: SapSystemType;
  stagingSchema: string;
  registry?: { header: string; dependencies: string; metadata: string };
  sourceConnectionId?: string;
  header?: TcodeHeader;
  dependencies?: TcodeDependency[];
  /** tables the t-code reads that are not in sap_<x>_metadata yet: add them to SAP_TABLES (playbook step 3) */
  missingTables?: string[];
  metadataRegistryRead?: boolean;
  registrySaved?: boolean;
  warnings?: string[];
  sourceDir?: string;
  sourceFiles?: TcodeSourceFile[];
  seconds?: number | null;
  error?: { code: string; message: string; hint?: string } | null;
  /** read back from the registry (not a fresh run) */
  fromRegistry?: boolean;
  simulated?: boolean;
}

export type TcodeJobStatus = "queued" | "running" | "cancelling" | "succeeded" | "not_found" | "failed" | "cancelled";

export interface TcodeJob {
  id: string;
  tcode: string;
  sapConnectionId: string;
  sapName?: string;
  systemType?: SapSystemType;
  stagingSchema: string;
  system: string;
  pgConnectionId?: string | null;
  pgName?: string | null;
  includeRoles: boolean;
  scanIncludes: string[];
  startedBy: string;
  startedAt: string;
  finishedAt?: string | null;
  status: TcodeJobStatus;
  seconds?: number | null;
  error?: { code: string; message: string; hint?: string } | null;
  log?: string[];
  report?: TcodeAnalysis | null;
  summary?: { tables?: number | null; missingTables: number; sourceFiles: number };
  simulated?: boolean;
}

export interface TcodeRegistryItem {
  tcode: string;
  description?: string | null;
  program?: string | null;
  package?: string | null;
  tables?: number | null;
  views?: number | null;
  functions?: number | null;
  includes?: number | null;
  syncedAt?: string | null;
  sourceConnectionId?: string;
  missingTables?: number | null;
}

export interface TcodeRegistryList {
  stagingSchema: string;
  system: string;
  registry: string;
  /** false: no t-code has been analysed next to this schema yet */
  exists: boolean;
  items: TcodeRegistryItem[];
}

export interface TcodeSource { tcode: string; system: string; name: string; lines: number; source: string }
