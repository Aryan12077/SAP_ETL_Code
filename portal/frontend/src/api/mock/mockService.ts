/* ---------------------------------------------------------------------------
 * MockApiService — in-browser stand-in for the Python portal API.
 *
 *  • Everything it returns is DEMO data. The UI shows a persistent banner in
 *    this mode, and connection tests / executions are marked `simulated`.
 *  • No network calls are made. Passwords sent to it are discarded
 *    immediately (only `hasPassword` is stored), as the real API must do.
 *  • State lives in localStorage so the demo survives reloads; Settings →
 *    "Reset demo data" restores the seed.
 * ------------------------------------------------------------------------- */
import type {
  ActivityFilter, ApiService, TcodeSearchParams, ExecutionListFilter, LogFilter, PipelineListFilter, SavePipelineOptions,
  TableSearchParams, TableSearchResult,
} from "../types";
import { ApiError } from "../types";
import type {
  BackendCapabilities, Client, ClientInput, ConnectionTestResult, DashboardSummary, Execution,
  ExecutionSummary, FunctionalModule, LogEntry, PgConnection, PgConnectionInput, Pipeline,
  PipelineInput, PipelineStatus, SapConnection, SapConnectionInput, SapSystemType, TableMeta,
  TableRun, TableSummary, ValidationResult, ActivityEntry, Page, PortalUser, RegistrySummary, TcodeItem, TcodePage,
  UserCreateInput, UserUpdateInput,
} from "../../types/domain";
import { TCODE_HINTS } from "../../state/wizard";
import type { SqlTemplate, SqlTemplateInput, TransformationStep, StepInput, SqlCheck, SqlPreview, StagingTable, TransformRun } from "../../types/domain";
import type { QueryToolConnections, QueryToolInput, QueryToolReport, QueryToolTable, QueryToolCheck } from "../../types/domain";
import type { NotificationSettings, NotificationSettingsInput, PipelineScheduleView, SchedulerOverview, SchedulerSettings } from "../../types/domain";
import { describeSchedule } from "../../lib/format";
import type { SqlRequest, TcodeRegistryParams } from "../types";
import type { TcodeAnalyserConnections, TcodeAnalyseInput, TcodeAnalysis, TcodeDependency, TcodeJob, TcodeRegistryList, TcodeSource } from "../../types/domain";
import DEMO_TEMPLATES from "./sqlTemplates.json";

const PH = /\{\{\s*([A-Za-z0-9_/]+)\s*\}\}/g;
function placeholders(sql: string): { tables: string[]; params: string[] } {
  const clean = sql.replace(/\/\*[\s\S]*?\*\//g, " ").replace(/--[^\n]*/g, "");
  const tables: string[] = []; const params: string[] = [];
  for (const m of clean.matchAll(PH)) {
    const n = m[1];
    if (/^[a-z]/.test(n)) { if (!params.includes(n)) params.push(n); }
    else if (!tables.includes(n)) tables.push(n);
  }
  return { tables, params };
}
import catalogueRaw from "./catalogue.json";
import { DEMO_DDIC, parseDemoColumns } from "./ddic";
import { cooisPipeline, iw39DraftPipeline } from "./samplePipelines";
import { validatePipelineInput } from "../../state/validation";

interface CatalogueEntry { name: string; description: string; module: FunctionalModule; systems: SapSystemType[]; role: string; fields: string[] }
const CATALOGUE = catalogueRaw as CatalogueEntry[];

const STORE_KEY = "sap-portal-demo-v1";
const SETTINGS_KEY = "sap-portal-demo-settings";

export type CapabilityProfile = "current" | "future";

interface ExecPlan { durations: number[]; rows: number[]; failAt: number | null; failMessage?: string; failHint?: string; failCode?: string }
interface StoredExecution { summary: ExecutionSummary; tables: TableRun[]; plan: ExecPlan; cancelledAt?: string; transforms?: TransformRun[] }

interface Store {
  clients: Client[];
  sap: SapConnection[];
  pg: PgConnection[];
  pipelines: Pipeline[];
  executions: StoredExecution[];
  seq: number;
  users?: PortalUser[];
  activity?: ActivityEntry[];
  templates?: SqlTemplate[];
  steps?: TransformationStep[];
}

const BOTH: SapSystemType[] = ["ECC", "HANA"];
const DEMO_TCODES: TcodeItem[] = ([
  ["COOIS", "Production order information system", "PPIO_ENTRY", BOTH], ["CO03", "Display Production Order", "SAPLCOKO1", BOTH],
  ["IW29", "Display Notifications", "RIQMEL20", BOTH], ["IW38", "Change PM Orders", "RIAUFK20", BOTH],
  ["IW39", "Display PM Orders", "RIAUFK20", BOTH], ["IH08", "Display Equipment", "RIEQUI20", BOTH],
  ["MCP1", "Production Order Analysis: Selection", "RMCP1000", BOTH], ["MM03", "Display Material", "SAPMMG01", BOTH],
  ["MB51", "Material Document List", "RM07DOCS", BOTH], ["MB52", "List of Warehouse Stocks on Hand", "RM07MLBS", BOTH],
  ["ME2M", "Purchase Orders by Material", "RM06EM00", BOTH], ["ME2N", "Purchase Orders by PO Number", "RM06EN00", BOTH],
  ["VA05", "List of Sales Orders", "SAPMV75A", BOTH], ["VF05N", "List Billing Documents", "SD_BILLING_DOCUMENT_LIST", BOTH],
  ["FBL1N", "Vendor Line Items", "RFITEMAP", BOTH], ["FBL3N", "G/L Account Line Items", "RFITEMGL", BOTH],
  ["FBL5N", "Customer Line Items", "RFITEMAR", BOTH], ["XK03", "Display Vendor (Centrally)", "SAPMF02K", ["ECC"]],
  ["BP", "Maintain Business Partner", "SAPLBUS_LOCATOR", ["HANA"]], ["MIGO", "Goods Movement", "SAPLMIGO", BOTH],
  ["MIRO", "Enter Incoming Invoice", "SAPLMR1M", BOTH], ["SE16N", "General Table Display", "SAPLSE16N", BOTH],
  ["S_ALR_87012357", "Advance Return for Tax on Sales/Purchases", "RFUMSV00", BOTH],
  ["ZPP_PROD", "Picfare production report", "ZPP_PRODUCTION", ["HANA"]], ["ZMM_STOCK", "Picfare stock ageing", "ZMM_STOCK_AGE", ["ECC"]],
] as [string, string, string, SapSystemType[]][]).map(([tcode, description, program, systems]) => ({ tcode, description, program, systems, screen: null, info: null, syncedAt: "2026-12-03T00:00:00Z" }));

const DEMO_ADMIN: PortalUser = {
  id: "usr_demo", username: "demo", displayName: "Demo admin", email: null, role: "admin",
  permissions: { create: true, alter: true, delete: true, execute: true }, active: true, mustChangePassword: false,
  createdAt: "2026-11-30T00:00:00Z", lastLoginAt: null, lastLoginIp: "127.0.0.1",
};
const PRESETS: Record<PortalUser["role"], PortalUser["permissions"]> = {
  admin: { create: true, alter: true, delete: true, execute: true },
  superuser: { create: true, alter: true, delete: true, execute: true },
  user: { create: false, alter: false, delete: false, execute: false },
};

const now = () => new Date().toISOString();
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x));

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return Math.abs(h);
}

/* ----------------------------- capabilities ------------------------------ */

export function capabilitiesFor(profile: CapabilityProfile): BackendCapabilities {
  const future = profile === "future";
  const st = (supportedToday: boolean) => (future || supportedToday ? "supported" : "planned") as "supported" | "planned";
  return {
    backendVersion: future ? "mock (future backend profile)" : "mock (mirrors current PICFARE extractors)",
    engine: "PyRFC 3.3.1 · BBP_RFC_READ_TABLE / RFC_READ_TABLE · psycopg2 execute_values",
    sapConnectors: [
      { value: "RFC_ASHOST", label: "RFC — application server", systemTypes: ["ECC", "HANA"], status: "supported",
        note: "connections.py get_sap_connection(): ashost, sysnr, client, user, passwd, saprouter, lang." },
      { value: "RFC_MSHOST", label: "RFC — message server (load balancing)", systemTypes: ["ECC", "HANA"], status: st(false),
        note: "PyRFC supports mshost/msserv/sysid/group; connections.py does not pass them yet." },
      { value: "HANA_SQL", label: "HANA database — SQL (hdbcli)", systemTypes: ["HANA"], status: st(false),
        note: "hdbcli is commented out in requirements.txt and no extractor reads HANA over SQL." },
    ],
    fullLoadModes: [
      { value: "truncate_reload", label: "Truncate and reload", status: "supported",
        note: "Existing loaders: CREATE TABLE IF NOT EXISTS, TRUNCATE, execute_values." },
      { value: "append", label: "Append (no truncate)", status: st(false),
        note: "Loaders always truncate today; append needs a loader flag." },
    ],
    incrementalLoad: { value: "incremental", label: "Incremental (watermark) load", status: st(false),
      note: "Extractors filter by DATE_FROM/DATE_TO only and keep no watermark state. Needs a watermark store and an upsert loader." },
    documentIncremental: { value: "documents", label: "Incremental — changed documents", status: "supported",
      note: "Change signals find the documents created or changed since the watermark; their rows are replaced in staging." },
    mergeStrategies: [
      { value: "upsert", label: "Upsert (INSERT … ON CONFLICT)", status: st(false), note: "Needs typed staging with a unique key; staging is all-TEXT today." },
      { value: "merge", label: "MERGE (PostgreSQL 15+)", status: st(false) },
      { value: "append", label: "Append only", status: st(false) },
    ],
    deleteHandling: [
      { value: "ignore", label: "Ignore deletions", status: "supported" },
      { value: "soft_delete", label: "Soft-delete via SAP deletion flag", status: st(false) },
      { value: "periodic_full_reconcile", label: "Periodic full key reconcile", status: st(false) },
    ],
    scheduling: { value: "scheduler", label: "Built-in scheduler", status: st(false),
      note: "Orchestrators are started by hand or by Windows Task Scheduler today." },
    liveTableDiscovery: { value: "dd03l", label: "Live table discovery (DD02L / DD03L)", status: "supported",
      note: "Mock mode uses a demo data dictionary instead of SAP." },
  };
}

/* ----------------------------- seed -------------------------------------- */

function seed(): Store {
  const t0 = Date.now();
  const iso = (msAgo: number) => new Date(t0 - msAgo).toISOString();
  const DAY = 86_400_000;
  const okTest = (msg: string): ConnectionTestResult => ({ ok: true, message: msg, testedAt: iso(2 * DAY), latencyMs: 182, simulated: true });

  const clients: Client[] = [
    { id: "cl_picfare", name: "Picfare", code: "PICFARE", description: "SAP ECC + S/4HANA, production & maintenance BI", active: true, createdAt: iso(40 * DAY) },
    { id: "cl_sampleb", name: "Sample Client B", code: "SAMPLEB", description: "Onboarding — no pipelines yet", active: true, createdAt: iso(5 * DAY) },
  ];
  const sap: SapConnection[] = [
    { id: "sap_pf_hana", clientId: "cl_picfare", name: "Picfare S/4HANA PRD", systemType: "HANA", connectorType: "RFC_ASHOST",
      params: { ashost: "s4-app.example.internal", sysnr: "00", client: "300", sysid: "S4P", saprouter: "/H/router.example.internal/S/3299/H/", lang: "EN" },
      user: "RFC_EXTRACT", hasPassword: true, lastTest: okTest("Simulated: RFC_PING succeeded."), createdAt: iso(40 * DAY), updatedAt: iso(2 * DAY) },
    { id: "sap_pf_ecc", clientId: "cl_picfare", name: "Picfare ECC PRD", systemType: "ECC", connectorType: "RFC_ASHOST",
      params: { ashost: "ecc-app.example.internal", sysnr: "00", client: "400", sysid: "ECP", saprouter: "/H/router.example.internal/S/3299/H/", lang: "EN" },
      user: "RFC_EXTRACT", hasPassword: true, lastTest: okTest("Simulated: RFC_PING succeeded."), createdAt: iso(40 * DAY), updatedAt: iso(9 * DAY) },
  ];
  const pg: PgConnection[] = [
    { id: "pg_staging", clientId: "cl_picfare", name: "Picfare staging (EVA)", host: "pg-staging.example.internal", port: 5432,
      database: "eva_staging", defaultSchema: "sap_stg_hana", user: "picfare_etl", sslMode: "require", hasPassword: true,
      lastTest: okTest("Simulated: connected, schema sap_stg_hana exists."), createdAt: iso(40 * DAY), updatedAt: iso(2 * DAY) },
  ];
  const mk = (id: string, input: PipelineInput, status: PipelineStatus, ageDays: number): Pipeline => ({
    ...input, id, status, version: status === "active" ? 3 : 1, createdAt: iso(ageDays * DAY), updatedAt: iso(1 * DAY),
  });
  const pipelines: Pipeline[] = [
    mk("pl_coois_hana", cooisPipeline("cl_picfare", "sap_pf_hana", "pg_staging"), "active", 20),
    mk("pl_iw39_hana", iw39DraftPipeline("cl_picfare", "sap_pf_hana", "pg_staging"), "draft", 3),
  ];

  // past runs of COOIS: one per day for 12 days, two of them failed
  const executions: StoredExecution[] = [];
  const coois = pipelines[0];
  for (let d = 12; d >= 1; d--) {
    const id = `ex_seed_${d}`;
    const fail = d === 9 ? 1 : d === 4 ? 8 : null;
    const plan = planFor(coois, id, fail);
    if (fail === 1) {
      plan.failCode = "RFC_READ_TABLE.DATA_BUFFER_EXCEEDED";
      plan.failMessage = "RFC_READ_TABLE raised DATA_BUFFER_EXCEEDED on AFKO (row width 531 > 512 bytes).";
      plan.failHint = "The selected columns exceed the 512-byte RFC buffer. The extractor splits columns by DD03L widths; lower MAX_BUFFER_WIDTH (480 by default) or check that BBP_RFC_READ_TABLE is available.";
    } else if (fail === 8) {
      plan.failCode = "PG.PROCEDURE_FAILED";
      plan.failMessage = "CALL sap_stg_hana.prc_load_sap_coois_operations_v2() failed: relation \"sap_stg_hana.stg_sap_coois_t003p\" does not exist.";
      plan.failHint = "The procedure ran before T003P was staged. Re-run the pipeline; if it repeats, check that T003P is included and the procedure name is correct.";
    }
    const startedAt = iso(d * DAY - 2 * 3_600_000);
    const total = plan.durations.reduce((a, b) => a + b, 0);
    const failedIdx = plan.failAt;
    const tables: TableRun[] = coois.tables.map((t, i) => {
      const ran = failedIdx === null || i < failedIdx;
      const failed = failedIdx === i;
      return {
        sapTable: t.sapTable, targetTable: t.targetTable,
        status: failed ? "failed" : ran ? "succeeded" : "skipped",
        rowsExtracted: ran ? plan.rows[i] : null, rowsLoaded: ran ? plan.rows[i] : null,
        durationMs: ran || failed ? plan.durations[i] * 60 : null,
        error: failed ? plan.failMessage : undefined,
      };
    });
    const rowsLoaded = tables.reduce((a, t) => a + (t.rowsLoaded ?? 0), 0);
    executions.push({
      plan,
      tables,
      summary: {
        id, pipelineId: coois.id, pipelineName: coois.name, clientId: coois.clientId,
        status: fail ? "failed" : "succeeded", trigger: "manual", startedAt,
        finishedAt: new Date(Date.parse(startedAt) + total * 60).toISOString(), durationMs: total * 60,
        rowsLoaded, simulated: true,
      },
    });
  }
  coois.lastExecution = executions[executions.length - 1].summary;
  return { clients, sap, pg, pipelines, executions, seq: 100 };
}

function planFor(p: Pipeline, execId: string, failAt: number | null = null): ExecPlan {
  const durations = p.tables.map((t) => 1200 + (hash(execId + t.sapTable) % 2600));
  const rows = p.tables.map((t) => {
    const base: Record<string, number> = { AUFK: 2400, AFKO: 2400, AFPO: 2450, MAKT: 610, JEST: 9800, TJ02T: 42, CEPCT: 85, T003P: 12 };
    const b = base[t.sapTable] ?? 1500;
    return Math.round(b * (0.85 + (hash(execId + t.sapTable + "r") % 30) / 100));
  });
  return { durations, rows, failAt };
}

/* ----------------------------- service ----------------------------------- */

export class MockApiService implements ApiService {
  readonly mode = "mock" as const;
  private store: Store;

  constructor() {
    this.store = this.load();
  }

  /* -- persistence -- */
  private load(): Store {
    try {
      const raw = localStorage.getItem(STORE_KEY);
      if (raw) return JSON.parse(raw) as Store;
    } catch { /* storage unavailable → in-memory only */ }
    const s = seed();
    this.persist(s);
    return s;
  }
  private persist(s = this.store) {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(s)); } catch { /* ignore */ }
  }
  resetDemoData() {
    this.store = seed();
    this.persist();
  }
  static getProfile(): CapabilityProfile {
    try { return (JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}").profile as CapabilityProfile) ?? "current"; } catch { return "current"; }
  }
  static setProfile(profile: CapabilityProfile) {
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify({ profile })); } catch { /* ignore */ }
  }
  private id(prefix: string) { this.store.seq += 1; return `${prefix}_${this.store.seq.toString(36)}${Date.now().toString(36).slice(-4)}`; }
  private async latency(min = 180, max = 520) { await sleep(min + Math.random() * (max - min)); }

  /* -- sign-in & admin (demo: always signed in as the demo admin) -- */
  private audit(action: string, entityType: string | null, entityId: string | null, entityName: string | null, details: Record<string, unknown> = {}) {
    const a = this.store.activity ?? (this.store.activity = []);
    a.unshift({ id: this.id("act"), ts: now(), action, outcome: "success", userId: DEMO_ADMIN.id, username: DEMO_ADMIN.username,
      displayName: DEMO_ADMIN.displayName, ip: "127.0.0.1 (demo)", entityType, entityId, entityName, details });
    if (a.length > 1000) a.length = 1000;
    this.persist();
  }
  private users(): PortalUser[] { return this.store.users ?? (this.store.users = [clone(DEMO_ADMIN)]); }
  async authStatus() { return { setupRequired: false }; }
  async setupAdmin() { return { user: clone(DEMO_ADMIN) }; }
  async login() { await this.latency(); return { user: clone(DEMO_ADMIN) }; }
  async logout() { /* demo */ }
  async me() { return { user: clone(DEMO_ADMIN) }; }
  async changePassword() { await this.latency(); }
  async listUsers() { await this.latency(); return clone(this.users()); }
  async createUser(i: UserCreateInput) {
    await this.latency();
    if (this.users().some((u) => u.username === i.username.toLowerCase())) throw new ApiError(409, "CONFLICT", `User '${i.username}' already exists.`);
    if ((i.password ?? "").length < 8) throw new ApiError(422, "WEAK_PASSWORD", "The password must have at least 8 characters.");
    const u: PortalUser = { id: this.id("usr"), username: i.username.toLowerCase(), displayName: i.displayName || i.username, email: i.email || null,
      role: i.role, permissions: i.role === "admin" ? PRESETS.admin : { ...PRESETS[i.role], ...(i.permissions ?? {}) }, active: i.active,
      mustChangePassword: i.mustChangePassword, createdAt: now(), lastLoginAt: null, lastLoginIp: null };
    this.users().push(u); this.audit("user.created", "user", u.id, u.username, { role: u.role }); return clone(u);
  }
  async updateUser(id: string, i: UserUpdateInput) {
    await this.latency();
    const u = this.users().find((x) => x.id === id);
    if (!u) throw new ApiError(404, "NOT_FOUND", "User not found.");
    if (u.id === DEMO_ADMIN.id && (i.role !== "admin" || !i.active)) throw new ApiError(409, "SELF_LOCKOUT", "You cannot remove your own admin role or deactivate yourself.");
    Object.assign(u, { displayName: i.displayName, email: i.email ?? null, role: i.role, active: i.active,
      permissions: i.role === "admin" ? PRESETS.admin : { ...PRESETS[i.role], ...(i.permissions ?? {}) }, updatedAt: now() });
    this.audit("user.updated", "user", u.id, u.username, { role: u.role }); return clone(u);
  }
  async resetUserPassword(id: string, _pw: string, must: boolean) {
    await this.latency();
    const u = this.users().find((x) => x.id === id);
    if (!u) throw new ApiError(404, "NOT_FOUND", "User not found.");
    u.mustChangePassword = must; this.audit("user.password_reset", "user", u.id, u.username); return clone(u);
  }
  async deleteUser(id: string) {
    await this.latency();
    if (id === DEMO_ADMIN.id) throw new ApiError(409, "SELF_LOCKOUT", "You cannot delete your own account.");
    const u = this.users().find((x) => x.id === id);
    this.store.users = this.users().filter((x) => x.id !== id); this.audit("user.deleted", "user", id, u?.username ?? id);
  }
  async listActivity(f: ActivityFilter = {}): Promise<Page<ActivityEntry>> {
    await this.latency(120, 260);
    const q = (f.q ?? "").toLowerCase();
    const rows = (this.store.activity ?? []).filter((e) => (!f.action || e.action.startsWith(f.action)) && (!f.userId || e.userId === f.userId)
      && (!f.outcome || e.outcome === f.outcome) && (!f.entityType || e.entityType === f.entityType)
      && (!f.dateFrom || e.ts.slice(0, 10) >= f.dateFrom) && (!f.dateTo || e.ts.slice(0, 10) <= f.dateTo)
      && (!q || [e.action, e.username, e.ip, e.entityName, e.entityId].join(" ").toLowerCase().includes(q)));
    const offset = f.offset ?? 0; const limit = f.limit ?? 50;
    return { items: clone(rows.slice(offset, offset + limit)), total: rows.length, offset, limit };
  }
  async registrySummary(): Promise<RegistrySummary[]> {
    await this.latency(80, 160);
    return (["ECC", "HANA"] as const).map((system) => ({ system, registry: system === "ECC" ? "sap_stg_ecc.sap_ecc_metadata" : "sap_stg_hana.sap_hana_metadata",
      available: true, tables: this.allTables(system).length, fields: 0, lastSync: null,
      tcodeRegistry: system === "ECC" ? "sap_stg_ecc.sap_ecc_tcode_metadata" : "sap_stg_hana.sap_hana_tcode_metadata",
      tcodes: DEMO_TCODES.filter((t) => t.systems.includes(system)).length,
      customTcodes: DEMO_TCODES.filter((t) => t.systems.includes(system) && /^[YZ/]/.test(t.tcode)).length, tcodeLastSync: null }));
  }
  async searchTcodes(p: TcodeSearchParams): Promise<TcodePage> {
    await this.latency(80, 180);
    const q = (p.q ?? "").trim().toUpperCase();
    const pinned = new Set(TCODE_HINTS.map((h) => h.tcode));
    const rows = DEMO_TCODES.filter((t) => (!p.system || t.systems.includes(p.system))
      && (!q || t.tcode.includes(q) || t.description.toUpperCase().includes(q) || (t.program ?? "").includes(q))
      && (!p.customOnly || /^[YZ/]/.test(t.tcode)))
      .map((t) => {
        const h = TCODE_HINTS.find((x) => x.tcode === t.tcode);
        return h ? { ...t, catalogue: { label: h.label, module: h.module, source: "catalogue" as const } } : t;
      })
      .sort((a, b) => Number(b.tcode === q) - Number(a.tcode === q) || Number(pinned.has(b.tcode)) - Number(pinned.has(a.tcode))
        || Number(b.tcode.startsWith(q)) - Number(a.tcode.startsWith(q)) || a.tcode.length - b.tcode.length || a.tcode.localeCompare(b.tcode));
    const offset = p.offset ?? 0; const limit = p.limit ?? 20;
    return { items: clone(rows.slice(offset, offset + limit)), total: rows.length, offset, limit, source: "registry",
      registries: { ECC: "sap_stg_ecc.sap_ecc_tcode_metadata", HANA: "sap_stg_hana.sap_hana_tcode_metadata" },
      systems: p.system ? [p.system] : ["ECC", "HANA"], missing: [] };
  }
  async getTcode(tcode: string, system?: SapSystemType): Promise<TcodeItem> {
    const t = DEMO_TCODES.find((x) => x.tcode === tcode.toUpperCase() && (!system || x.systems.includes(system)));
    if (!t) throw new ApiError(404, "TCODE_NOT_FOUND", `T-code ${tcode.toUpperCase()} is not in the T-code registry.`);
    return clone(t);
  }

  /* -- transformations (demo: preview shows generated sample rows) -- */
  private templates(): SqlTemplate[] {
    const list = this.store.templates ?? (this.store.templates = clone(DEMO_TEMPLATES as unknown as SqlTemplate[]));
    list.forEach((t) => { if (!t.kind) t.kind = t.builtIn ? "predefined" : "custom"; });
    // predefined templates follow the shipped library (as the API syncs them at every start)
    if (!this.tplSynced) {
      this.tplSynced = true;
      for (const shipped of DEMO_TEMPLATES as unknown as SqlTemplate[]) {
        const cur = list.find((t) => t.id === shipped.id);
        if (cur) Object.assign(cur, clone(shipped), { kind: "predefined", builtIn: true });
        else list.push(clone(shipped));
      }
    }
    return list;
  }
  private tplSynced = false;
  private steps(): TransformationStep[] { return this.store.steps ?? (this.store.steps = []); }
  private tplView(t: SqlTemplate): SqlTemplate {
    const base = t.baseTemplateId ? this.templates().find((x) => x.id === t.baseTemplateId) : undefined;
    const client = t.clientId ? this.store.clients.find((c) => c.id === t.clientId) : undefined;
    return clone({ ...t, builtIn: t.kind === "predefined", canEdit: t.kind === "custom", mine: t.ownerId === DEMO_ADMIN.id,
      baseName: base?.name, baseLatestVersion: base?.version, clientName: client?.name ?? null });
  }
  async listTemplates(filter: { owner?: string; clientId?: string } = {}) {
    await this.latency(80, 160);
    return this.templates()
      .filter((t) => !filter.owner || (t.kind === "custom" && t.ownerId === filter.owner))
      .filter((t) => !filter.clientId || t.kind === "predefined" || t.clientId === filter.clientId)
      .sort((a, b) => (a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === "predefined" ? -1 : 1))
      .map((t) => this.tplView(t));
  }
  async getTemplate(id: string) {
    const t = this.templates().find((x) => x.id === id);
    if (!t) throw new ApiError(404, "NOT_FOUND", "Template not found.");
    return this.tplView(t);
  }
  private tplFields(i: SqlTemplateInput) {
    const { tables, params } = placeholders(i.sql);
    const { baseTemplateId: _b, rebase: _r, ...rest } = i;
    const src = i.baseTemplateId ? this.templates().find((x) => x.id === i.baseTemplateId) : undefined;
    return { ...rest, report: i.name, pipelineFilters: (src?.pipelineFilters ?? []).filter((f) => tables.includes(f.table)),
      tables: tables.map((name) => ({ name, columns: src?.tables.find((x) => x.name === name)?.columns ?? [], star: false })),
      params: params.map((n) => i.params.find((p) => p.name === n) ?? { name: n, label: n, default: "" }),
      outputTable: i.outputTable || i.name.toLowerCase().replace(/[^a-z0-9_]+/g, "_") };
  }
  private sameSql(a: string, b: string) {
    const n = (x: string) => x.replace(/--[^\n]*/g, "").replace(/\/\*[\s\S]*?\*\//g, "").split(/\s+/).join(" ").replace(/;\s*$/, "").trim().toLowerCase();
    return n(a) === n(b);
  }
  private tplChecks(i: SqlTemplateInput, id?: string) {
    if (!i.name.trim()) throw new ApiError(422, "VALIDATION_FAILED", "Give the template a name.");
    const src = i.baseTemplateId ? this.templates().find((x) => x.id === i.baseTemplateId) : undefined;
    if (src && this.sameSql(src.sql, i.sql))
      throw new ApiError(422, "SAME_AS_BASE", `This SQL is the same as “${src.name}”.`, "Change the query, or use the existing template instead of saving a copy.");
    const clash = this.templates().find((t) => t.id !== id && (t.kind === "predefined" || t.ownerId === DEMO_ADMIN.id) && t.name.trim().toLowerCase() === i.name.trim().toLowerCase());
    if (clash) throw new ApiError(409, "NAME_IN_USE", `There is already a template called “${clash.name}”.`, "Give your template its own name.");
    return src;
  }
  async createTemplate(i: SqlTemplateInput) {
    await this.latency();
    const src = this.tplChecks(i);
    const root = src && src.kind === "custom" && src.baseTemplateId ? this.templates().find((x) => x.id === src.baseTemplateId) : src;
    const t: SqlTemplate = { id: this.id("tpl"), ...this.tplFields(i), version: 1, kind: "custom", builtIn: false,
      ownerId: DEMO_ADMIN.id, ownerName: DEMO_ADMIN.username, clientId: i.clientId ?? null,
      baseTemplateId: root?.id ?? null, baseVersion: root?.version ?? null, copiedFromId: src && root && src.id !== root.id ? src.id : null,
      sharedWith: [], sharedWithAll: false, createdAt: now(), updatedAt: now(), updatedBy: DEMO_ADMIN.username };
    this.templates().push(t); this.audit("template.created", "sqlTemplate", t.id, t.name); return this.tplView(t);
  }
  async updateTemplate(id: string, i: SqlTemplateInput) {
    await this.latency();
    const t = this.templates().find((x) => x.id === id);
    if (!t) throw new ApiError(404, "NOT_FOUND", "Template not found.");
    if (t.kind === "predefined") throw new ApiError(403, "PREDEFINED_READ_ONLY", "Predefined templates cannot be changed in the portal.", "Use “Duplicate as custom” to make your own version.");
    this.tplChecks({ ...i, baseTemplateId: t.baseTemplateId }, id);
    const base = t.baseTemplateId ? this.templates().find((x) => x.id === t.baseTemplateId) : undefined;
    Object.assign(t, this.tplFields({ ...i, baseTemplateId: t.baseTemplateId }), { version: t.version + (t.sql !== i.sql ? 1 : 0), updatedAt: now(),
      ...(i.rebase && base ? { baseVersion: base.version } : {}), ...("clientId" in i ? { clientId: i.clientId ?? null } : {}) });
    this.audit("template.updated", "sqlTemplate", id, t.name); return this.tplView(t);
  }
  async deleteTemplate(id: string) {
    await this.latency();
    const t = this.templates().find((x) => x.id === id);
    if (t?.kind === "predefined") throw new ApiError(403, "PREDEFINED_READ_ONLY", "Predefined templates cannot be deleted.");
    this.store.templates = this.templates().filter((x) => x.id !== id); this.audit("template.deleted", "sqlTemplate", id, id);
  }
  async shareTemplate(id: string, userIds: string[], everyone: boolean) {
    await this.latency();
    const t = this.templates().find((x) => x.id === id);
    if (!t) throw new ApiError(404, "NOT_FOUND", "Template not found.");
    Object.assign(t, { sharedWith: userIds, sharedWithAll: everyone });
    this.audit("template.shared", "sqlTemplate", id, t.name); return this.tplView(t);
  }
  async convertSql(sql: string) {
    const tables: string[] = [];
    const out = sql.replace(/(?:"?sap_stg_(?:hana|ecc)"?\s*\.\s*)?"?(stg_sap_[A-Za-z0-9_]+)"?/g, (_m, name: string) => {
      const t = name.split("_").pop()!.toUpperCase(); if (!tables.includes(t)) tables.push(t); return `{{${t}}}`;
    });
    return { sql: out, tables, skipped: [] };
  }
  async listSteps(pid: string) {
    await this.latency(80, 160);
    return this.steps().filter((s) => s.pipelineId === pid).sort((a, b) => a.order - b.order).map((s) => this.stepView(s));
  }
  async getStep(id: string) {
    const s = this.steps().find((x) => x.id === id);
    if (!s) throw new ApiError(404, "NOT_FOUND", "Transformation not found.");
    return this.stepView(s);
  }
  private stepView(s: TransformationStep): TransformationStep {
    const t = s.templateId ? this.templates().find((x) => x.id === s.templateId) : undefined;
    return clone({ ...s, ...(t ? { templateName: t.name, templateKind: t.kind, templateLatestVersion: t.version } : s.templateId ? { templateDeleted: true } : {}) });
  }
  private stepFields(i: StepInput, pid: string, sid?: string) {
    const p = this.findPipeline(pid);
    const schema = (i.output.schema || (p.source.systemType === "ECC" ? "bi_ecc" : "bi_hana")).toLowerCase();
    if (/^stg_sap_/.test(i.output.table) || /__build$/.test(i.output.table)) throw new ApiError(422, "PROTECTED_NAME", "Report table names cannot start with stg_sap_ or end with __build.");
    if (this.steps().some((s) => s.id !== sid && s.output.schema === schema && s.output.table === i.output.table))
      throw new ApiError(409, "OUTPUT_IN_USE", `${schema}.${i.output.table} is already written by another step.`);
    if (!/^\s*\(?\s*(select|with)\b/i.test(i.sql.replace(/--[^\n]*/g, "").replace(/\/\*[\s\S]*?\*\//g, "")))
      throw new ApiError(422, "NOT_A_SELECT", "A transformation is one SELECT (or WITH … SELECT).");
    return { name: i.name, description: i.description ?? "", sql: i.sql, params: i.params ?? {}, paramDefs: i.paramDefs ?? [],
      templateId: i.templateId ?? null, templateVersion: i.templateVersion ?? null,
      kind: (i.templateId && !i.edited ? "template" : "sql") as "template" | "sql",
      output: { schema, table: i.output.table, mode: i.output.mode, uniqueKey: i.output.uniqueKey ?? [] }, active: i.active ?? true };
  }
  async createStep(pid: string, i: StepInput) {
    await this.latency();
    const mine = this.steps().filter((s) => s.pipelineId === pid);
    const s: TransformationStep = { id: this.id("tf"), pipelineId: pid, order: mine.length + 1, ...this.stepFields(i, pid),
      version: 1, updatedAt: now(), updatedBy: DEMO_ADMIN.username, lastRun: null };
    this.steps().push(s); this.audit("transformation.created", "transformation", s.id, s.name); return clone(s);
  }
  async updateStep(id: string, i: StepInput) {
    await this.latency();
    const s = this.steps().find((x) => x.id === id);
    if (!s) throw new ApiError(404, "NOT_FOUND", "Transformation not found.");
    const f = this.stepFields(i, s.pipelineId, id);
    if (s.kind === "sql") f.kind = "sql";
    Object.assign(s, f, { version: s.version + (s.sql !== i.sql ? 1 : 0), updatedAt: now() });
    this.audit("transformation.updated", "transformation", id, s.name); return clone(s);
  }
  async setStepActive(id: string, active: boolean) {
    const s = this.steps().find((x) => x.id === id)!; s.active = active; this.persist(); return clone(s);
  }
  async deleteStep(id: string) {
    await this.latency();
    this.store.steps = this.steps().filter((x) => x.id !== id); this.audit("transformation.deleted", "transformation", id, id);
  }
  async reorderSteps(pid: string, ids: string[]) {
    ids.forEach((id, i) => { const s = this.steps().find((x) => x.id === id); if (s) s.order = i + 1; });
    this.persist(); return this.listSteps(pid);
  }
  async runTransformations(pid: string) {
    await this.latency();
    const p = this.findPipeline(pid);
    const steps = this.steps().filter((s) => s.pipelineId === pid && s.active).sort((a, b) => a.order - b.order);
    if (!steps.length) throw new ApiError(409, "NO_STEPS", "This pipeline has no active transformation steps.");
    const transforms: TransformRun[] = steps.map((s) => ({ stepId: s.id, name: s.name, output: `${s.output.schema}.${s.output.table}`,
      mode: s.output.mode, status: "succeeded", rows: s.output.mode === "view" ? null : 40 + Math.floor(Math.random() * 400), durationMs: 300 + Math.floor(Math.random() * 900) }));
    for (const s of steps) s.lastRun = { at: now(), status: "succeeded", rows: transforms.find((t) => t.stepId === s.id)!.rows };
    const e: StoredExecution = {
      summary: { id: this.id("ex"), pipelineId: pid, pipelineName: p.name, clientId: p.clientId, status: "succeeded", trigger: "transform",
        startedAt: now(), finishedAt: now(), durationMs: transforms.reduce((a, t) => a + (t.durationMs ?? 0), 0), rowsLoaded: null, simulated: true },
      tables: [], plan: { durations: [], rows: [], failAt: null }, transforms };
    this.store.executions.unshift(e); this.persist();
    return this.execView(e);
  }
  async stagingTables(pid: string): Promise<StagingTable[]> {
    const p = this.findPipeline(pid);
    return p.tables.map((t) => ({ sapTable: t.sapTable, schema: p.target.schema, table: t.targetTable, pipelineId: p.id, pipelineName: p.name, own: true,
      description: t.description ?? "", columns: t.selectedColumns.map((c) => ({ name: c.toLowerCase().replace(/[/-]/g, "_"), description: "", isKey: false })) }));
  }
  async checkSql(r: SqlRequest): Promise<SqlCheck> {
    await this.latency(80, 200);
    const p = this.findPipeline(r.pipelineId);
    const { tables, params } = placeholders(r.sql);
    const have = new Map(p.tables.map((t) => [t.sapTable, t]));
    const rows = tables.map((t) => have.has(t)
      ? { sapTable: t, status: "ready" as const, columnsNeeded: [], columnsMissing: [], schema: p.target.schema, table: have.get(t)!.targetTable, pipelineId: p.id, pipelineName: p.name, own: true, loaded: null }
      : { sapTable: t, status: "missing" as const, columnsNeeded: [], columnsMissing: [] });
    const plist = params.map((n) => { const v = r.params?.[n] ?? r.paramDefs?.find((d) => d.name === n)?.default ?? null; return { name: n, label: n, value: v, missing: !v }; });
    const issues = [
      ...rows.filter((x) => x.status === "missing").map((x) => ({ level: "error" as const, code: "TABLE_NOT_EXTRACTED", table: x.sapTable, message: `${x.sapTable} is not extracted by this pipeline.` })),
      ...plist.filter((x) => x.missing).map((x) => ({ level: "error" as const, code: "PARAM_MISSING", message: `Give a value for {{${x.name}}}.` })),
    ];
    return { ok: !issues.length, tables: rows, params: plist, issues, targetReachable: true };
  }
  async previewSql(r: SqlRequest): Promise<SqlPreview> {
    await this.latency(300, 700);
    const chk = await this.checkSql(r);
    if (!chk.ok) throw new ApiError(409, chk.issues[0].code, chk.issues[0].message);
    const sel = r.sql.replace(/--[^\n]*/g, "");
    const names = [...sel.matchAll(/\bas\s+"?([A-Za-z_][A-Za-z0-9_ ]*)"?\s*(?:,|\n|$)/gi)].map((m) => m[1].trim()).filter((v, i, a) => a.indexOf(v) === i).slice(0, 30);
    const cols = (names.length ? names : ["value"]).map((name) => ({ name, type: "text" }));
    const n = Math.min(r.limit ?? 100, 100);     // demo data: 100 sample rows exist
    const rows = Array.from({ length: n }, (_, i) => cols.map((c) => `${c.name.slice(0, 10)}_${i + 1}`));
    return { columns: cols, rows, rowCount: rows.length, truncated: n < 100, elapsedMs: 120, duplicateColumns: [], sql: r.sql };
  }

  /* -- SAP Query Tool (demo: no SAP, made-up sample values) -- */
  async queryToolConnections(): Promise<QueryToolConnections> {
    await this.latency(60, 150);
    return {
      sap: this.store.sap.filter((c) => c.connectorType !== "HANA_SQL").map((c) => ({ id: c.id, name: c.name, systemType: c.systemType, clientId: c.clientId })),
      postgres: this.store.pg.map((c) => ({ id: c.id, name: c.name, clientId: c.clientId, database: c.database })),
      toolAvailable: true, simulated: true,
    };
  }

  /* -- SAP T-code Analyser (demo: no SAP; a made-up backtrack that finishes after a moment) -- */
  private tcJobs = new Map<string, TcodeJob>();
  private tcDone = new Map<string, TcodeAnalysis>();

  async tcodeAnalyserConnections(): Promise<TcodeAnalyserConnections> {
    const c = await this.queryToolConnections();
    return { ...c, stagingSchemas: ["sap_stg_ecc", "sap_stg_hana", "sap_stg_ups"], backtrackAvailable: true,
      sourceRoot: "PICFARE FINAL\\Claude outputs\\tcode_source" };
  }

  private tcSchema(sapId: string, chosen?: string | null): string {
    const sap = this.store.sap.find((c) => c.id === sapId);
    if (!sap) throw new ApiError(404, "NOT_FOUND", "The SAP connection no longer exists.");
    return chosen || (sap.systemType === "ECC" ? "sap_stg_ecc" : "sap_stg_hana");
  }

  async startTcodeAnalysis(i: TcodeAnalyseInput): Promise<TcodeJob> {
    await this.latency(80, 160);
    const tcode = i.tcode.trim().toUpperCase();
    if (!/^[A-Z0-9_/]{1,20}$/.test(tcode)) throw new ApiError(422, "BAD_TCODE", `${i.tcode} is not a valid t-code.`);
    const schema = this.tcSchema(i.sapConnectionId, i.stagingSchema);
    const sap = this.store.sap.find((c) => c.id === i.sapConnectionId)!;
    if ([...this.tcJobs.values()].some((j) => j.sapConnectionId === sap.id && (j.status === "running" || j.status === "queued")))
      throw new ApiError(409, "ANALYSIS_RUNNING", "Another t-code is still being analysed on this connection.");
    const system = schema.replace(/^sap_stg_/, "").toUpperCase();
    const job: TcodeJob = { id: `tca_${Math.random().toString(16).slice(2, 14)}`, tcode, sapConnectionId: sap.id, sapName: sap.name,
      systemType: sap.systemType, stagingSchema: schema, system, includeRoles: i.includeRoles, scanIncludes: i.scanIncludes,
      startedBy: "admin", startedAt: new Date().toISOString(), status: "running", log: [`Backtracking T-code ${tcode} (demo)…`], simulated: true };
    this.tcJobs.set(job.id, job);
    const steps = ["program=Z… screen=1000", "2 include(s) found.", "D010TAB: 6 candidate object(s).", "Source scan: 3 object(s)",
      "Classification: 6 table(s), 1 view(s)"];
    steps.forEach((l, k) => setTimeout(() => job.log!.push(l), 250 * (k + 1)));
    setTimeout(() => {
      const rep = demoTcodeAnalysis(tcode, system, schema, sap.systemType);
      job.status = rep.status === "succeeded" ? "succeeded" : "not_found";
      job.error = rep.error ?? null;
      job.report = rep;
      job.finishedAt = new Date().toISOString();
      job.seconds = 1.6;
      job.log!.push(rep.status === "succeeded" ? "Done." : rep.error!.message);
      if (rep.status === "succeeded") this.tcDone.set(`${schema}|${tcode}`, { ...rep, fromRegistry: true });
    }, 1600);
    return clone(job);
  }

  async getTcodeJob(id: string): Promise<TcodeJob> {
    await this.latency(20, 60);
    const j = this.tcJobs.get(id);
    if (!j) throw new ApiError(404, "NOT_FOUND", "This analysis is no longer known.");
    return clone(j);
  }

  async listTcodeJobs(sapConnectionId?: string): Promise<TcodeJob[]> {
    await this.latency(20, 60);
    return [...this.tcJobs.values()].filter((j) => !sapConnectionId || j.sapConnectionId === sapConnectionId).reverse()
      .map((j) => ({ ...clone(j), log: undefined, report: undefined }));
  }

  async cancelTcodeJob(id: string): Promise<TcodeJob> {
    const j = this.tcJobs.get(id);
    if (!j) throw new ApiError(404, "NOT_FOUND", "This analysis is no longer known.");
    return clone(j);
  }

  async tcodeRegistry(p: TcodeRegistryParams): Promise<TcodeRegistryList> {
    await this.latency(60, 140);
    const schema = this.tcSchema(p.sapConnectionId, p.stagingSchema);
    const system = schema.replace(/^sap_stg_/, "").toUpperCase();
    const q = (p.q ?? "").trim().toUpperCase();
    const items = [...this.tcDone.entries()].filter(([k]) => k.startsWith(`${schema}|`) && (!q || k.includes(q))).map(([, r]) => ({
      tcode: r.tcode, description: r.header?.tcode_desc, program: r.header?.effective_program, package: r.header?.program_package,
      tables: r.header?.table_count, views: r.header?.view_count, functions: r.header?.function_count, includes: r.header?.include_count,
      syncedAt: r.header?.metadata_sync_ts, sourceConnectionId: system, missingTables: r.missingTables?.length ?? 0 }));
    return { stagingSchema: schema, system, registry: `${schema}.sap_${system.toLowerCase()}_tcode_registry`, exists: true, items };
  }

  async tcodeAnalysis(tcode: string, p: TcodeRegistryParams): Promise<TcodeAnalysis> {
    await this.latency(60, 140);
    const schema = this.tcSchema(p.sapConnectionId, p.stagingSchema);
    const r = this.tcDone.get(`${schema}|${tcode.toUpperCase()}`);
    if (!r) throw new ApiError(404, "TCODE_NOT_ANALYSED", `${tcode} has not been analysed here yet.`, "Click Analyse to backtrack it.");
    return clone(r);
  }

  async tcodeSource(tcode: string, name: string, p: TcodeRegistryParams): Promise<TcodeSource> {
    await this.latency(40, 100);
    const schema = this.tcSchema(p.sapConnectionId, p.stagingSchema);
    const src = demoTcodeSource(tcode.toUpperCase())[name];
    if (src == null) throw new ApiError(404, "SOURCE_NOT_FOUND", `No saved source ${name}.`);
    return { tcode, system: schema.replace(/^sap_stg_/, "").toUpperCase(), name, lines: src.split("\n").length, source: src };
  }

  async runQueryTool(i: QueryToolInput): Promise<QueryToolReport> {
    await this.latency(i.mode === "preview" ? 500 : 150, i.mode === "preview" ? 900 : 300);
    const sap = this.store.sap.find((c) => c.id === i.sapConnectionId);
    if (!sap) throw new ApiError(404, "NOT_FOUND", "The SAP connection no longer exists.");
    const base: QueryToolReport = { status: "error", mode: i.mode, exitCode: 3, system: sap.systemType, seconds: 0.2, checks: [], simulated: true,
      connection: { sapConnectionId: sap.id, sapName: sap.name, systemType: sap.systemType, pgConnectionId: null, pgName: null } };
    const code = i.sql.replace(/--[^\n]*/g, "").replace(/\/\*[\s\S]*?\*\//g, "").trim();
    const first = (code.match(/^\(*\s*([A-Za-z]+)/)?.[1] ?? "").toLowerCase();
    if (!["select", "with"].includes(first))
      return { ...base, error: { kind: "query", code: "NOT_A_SELECT", message: `The query must be one SELECT (or WITH ... SELECT); it starts with ${first.toUpperCase() || "?"}.`, hint: "Fix the query and run the preview again." } };
    const staged = [...code.matchAll(/\bstg_sap_[A-Za-z0-9_]*_([A-Za-z0-9]+)\b/gi)].map((m) => m[1].toUpperCase());
    const tables = [...new Set([...placeholders(code).tables, ...staged])];
    if (!tables.length)
      return { ...base, error: { kind: "query", code: "NO_SAP_TABLE", message: "The query reads no SAP table.", hint: "Reference SAP tables as {{T001}} or by their staging names." } };
    const conds: string[] = [];
    if (i.companyCodes.length) conds.push(`BUKRS IN ( ${i.companyCodes.map((c) => `'${c}'`).join(" , ")} )`);
    if (i.plants.length) conds.push(`WERKS IN ( ${i.plants.map((c) => `'${c}'`).join(" , ")} )`);
    const preview = i.mode === "preview";
    const tbl: QueryToolTable[] = tables.map((t, k) => {
      const rows = preview ? (k === 0 ? Math.min(i.sampleRows, 37) : 5 + k * 3) : 0;
      const cols = ["MANDT", `${t}_KEY`, "TEXT"];
      return {
        sapTable: t, aliases: [], role: k === 0 ? "start" : "joined",
        chains: k === 0 ? [] : [{ parentTable: tables[0], parentField: `${t}_KEY`, childField: `${t}_KEY`, source: "join" }],
        filters: k === 0 ? conds.map((c) => ({ condition: c, source: "--company-codes" })) : [],
        columns: cols, metadata: "demo registry", staging: "", rowsRead: rows, capped: k === 0 && rows >= i.sampleRows,
        rfcCalls: preview ? 1 : 0, seconds: preview ? 0.1 : 0,
        sample: preview ? { columns: cols, rows: Array.from({ length: Math.min(rows, i.rows) }, (_, r) => ["100", `${t}${String(r + 1).padStart(4, "0")}`, `Demo ${t} row ${r + 1}`]) } : undefined,
      };
    });
    const checks: QueryToolCheck[] = [{ level: "info", code: "DEMO", message: "Demo mode: no SAP system was read; the values are made up." }];
    base.templateSql = i.sql.replace(/(?:"?[A-Za-z_][A-Za-z0-9_]*"?\s*\.\s*)?"?\bstg_sap_[A-Za-z0-9_]*_([A-Za-z0-9]+)\b"?/gi, (_m, t: string) => `{{${t.toUpperCase()}}}`).trim() + "\n";
    base.templateTables = tables;
    if (!preview) return { ...base, status: "planned", exitCode: 0, tables: tbl, checks };
    const names = [...code.matchAll(/\bas\s+"?([A-Za-z_][A-Za-z0-9_]*)"?\s*(?:,|\n|$)/gi)].map((m) => m[1]).filter((v, k, a) => a.indexOf(v) === k).slice(0, 30);
    const cols = names.length ? names : ["value"];
    const n = Math.min(i.rows, 12);
    const pg = this.store.pg[0];
    return { ...base, status: "ok", exitCode: 0, readFunction: "BBP_RFC_READ_TABLE", rfcCalls: tables.length, seconds: 0.8, tables: tbl, checks,
      connection: { ...base.connection!, pgConnectionId: pg?.id ?? null, pgName: pg?.name ?? null },
      result: { columns: cols, rows: Array.from({ length: n }, (_, r) => cols.map((c) => `${c.slice(0, 12)}_${r + 1}`)), rowCount: 12, rowCountCapped: false, seconds: 0.05 } };
  }

  async deletePipeline(id: string) {
    await this.latency();
    const p = this.findPipeline(id);
    if (this.store.executions.some((e) => e.summary.pipelineId === id && (e.summary.status === "running" || e.summary.status === "queued")))
      throw new ApiError(409, "RUNNING", "The pipeline is running. Cancel the run before deleting it.");
    this.store.pipelines = this.store.pipelines.filter((x) => x.id !== id);
    this.audit("pipeline.deleted", "pipeline", id, p.name); this.persist();
  }

  /* -- capabilities & dashboard -- */
  async getCapabilities() { await this.latency(80, 160); return capabilitiesFor(MockApiService.getProfile()); }

  async getDashboardSummary(): Promise<DashboardSummary> {
    await this.latency();
    this.refreshExecutions();
    const s = this.store;
    const windowDays = 30;
    const since = Date.now() - windowDays * 86_400_000;
    const recentEx = s.executions.filter((e) => Date.parse(e.summary.startedAt) >= since);
    return {
      clients: s.clients.length,
      sapConnections: s.sap.length,
      pgConnections: s.pg.length,
      activePipelines: s.pipelines.filter((p) => p.status === "active").length,
      draftPipelines: s.pipelines.filter((p) => p.status === "draft").length,
      configuredTables: s.pipelines.reduce((a, p) => a + p.tables.length, 0),
      executions: {
        succeeded: recentEx.filter((e) => e.summary.status === "succeeded").length,
        failed: recentEx.filter((e) => e.summary.status === "failed").length,
        running: recentEx.filter((e) => e.summary.status === "running" || e.summary.status === "queued").length,
        windowDays,
      },
      recent: clone(this.sortedSummaries().slice(0, 8)),
    };
  }

  /* -- clients -- */
  async listClients() { await this.latency(); return clone(this.store.clients); }
  async createClient(input: ClientInput) {
    await this.latency();
    this.assertClient(input);
    const c: Client = { ...input, id: this.id("cl"), createdAt: now() };
    this.store.clients.push(c); this.persist(); this.audit("client.created", "client", c.id, c.name); return clone(c);
  }
  async updateClient(id: string, input: ClientInput) {
    await this.latency();
    const c = this.store.clients.find((x) => x.id === id);
    if (!c) throw new ApiError(404, "NOT_FOUND", "Client not found.");
    this.assertClient(input, id);
    Object.assign(c, input); this.persist(); return clone(c);
  }
  async deleteClient(id: string) {
    await this.latency();
    const c = this.store.clients.find((x) => x.id === id);
    if (!c) throw new ApiError(404, "NOT_FOUND", "Client not found.");
    const n = this.store.sap.filter((x) => x.clientId === id).length + this.store.pg.filter((x) => x.clientId === id).length
      + this.store.pipelines.filter((x) => x.clientId === id).length;
    if (n) throw new ApiError(409, "IN_USE", `Client '${c.name}' still has connections or pipelines.`, "Delete or move them first, or set the client inactive instead.");
    this.store.clients = this.store.clients.filter((x) => x.id !== id); this.persist();
  }
  private assertClient(input: ClientInput, id?: string) {
    if (!input.name.trim()) throw new ApiError(422, "VALIDATION_FAILED", "Client name is required.");
    if (!/^[A-Z0-9_]{2,20}$/.test(input.code)) throw new ApiError(422, "VALIDATION_FAILED", "Client code must be 2–20 characters: A–Z, 0–9, _.");
    if (this.store.clients.some((c) => c.id !== id && (c.code === input.code || c.name.toLowerCase() === input.name.trim().toLowerCase())))
      throw new ApiError(409, "CONFLICT", "A client with this name or code already exists.");
  }

  /* -- SAP connections -- */
  async listSapConnections(clientId?: string) {
    await this.latency();
    return clone(this.store.sap.filter((c) => !clientId || c.clientId === clientId));
  }
  async createSapConnection(input: SapConnectionInput) {
    await this.latency();
    this.assertSap(input, true);
    const { password, ...rest } = input;
    const c: SapConnection = { ...rest, id: this.id("sap"), hasPassword: !!password, createdAt: now(), updatedAt: now() };
    this.store.sap.push(c); this.persist(); this.audit("connection.created", "sapConnection", c.id, c.name, { host: c.params.ashost }); return clone(c);
  }
  async updateSapConnection(id: string, input: SapConnectionInput) {
    await this.latency();
    const c = this.store.sap.find((x) => x.id === id);
    if (!c) throw new ApiError(404, "NOT_FOUND", "SAP connection not found.");
    this.assertSap(input, false);
    const { password, ...rest } = input;
    Object.assign(c, rest, { hasPassword: c.hasPassword || !!password, updatedAt: now(), lastTest: password ? undefined : c.lastTest });
    this.persist(); this.audit("connection.updated", "sapConnection", c.id, c.name, { passwordChanged: !!password }); return clone(c);
  }
  async deleteSapConnection(id: string) {
    await this.latency();
    const used = this.store.pipelines.filter((p) => p.source.connectionId === id);
    if (used.length) throw new ApiError(409, "IN_USE", `Connection is used by ${used.length} pipeline(s): ${used.map((p) => p.name).join(", ")}.`, "Point those pipelines to another connection first.");
    const gone = this.store.sap.find((c) => c.id === id);
    this.store.sap = this.store.sap.filter((c) => c.id !== id); this.persist();
    this.audit("connection.deleted", "sapConnection", id, gone?.name ?? id);
  }
  private assertSap(i: SapConnectionInput, requirePassword: boolean) {
    if (!i.name.trim()) throw new ApiError(422, "VALIDATION_FAILED", "Connection name is required.");
    if (!i.user.trim()) throw new ApiError(422, "VALIDATION_FAILED", "SAP user is required.");
    if (requirePassword && !i.password) throw new ApiError(422, "VALIDATION_FAILED", "Password is required for a new connection.");
  }
  async testSapConnectionParams(input: SapConnectionInput) {
    await this.latency(700, 1400);
    return this.simulateSapTest(input, !!input.password, input.password);
  }
  async testSapConnection(id: string) {
    await this.latency(700, 1400);
    const c = this.store.sap.find((x) => x.id === id);
    if (!c) throw new ApiError(404, "NOT_FOUND", "SAP connection not found.");
    const r = this.simulateSapTest({ ...c, password: undefined }, c.hasPassword, undefined);
    c.lastTest = r; this.persist();
    return clone(r);
  }
  private simulateSapTest(i: SapConnectionInput, hasPassword: boolean, password?: string): ConnectionTestResult {
    const base = { testedAt: now(), simulated: true };
    const cap = capabilitiesFor(MockApiService.getProfile()).sapConnectors.find((c) => c.value === i.connectorType);
    if (cap && cap.status !== "supported")
      return { ...base, ok: false, errorCode: "NOT_SUPPORTED", message: `${cap.label} is not supported by the current backend.`, hint: cap.note };
    const p = i.params;
    const missing: string[] = [];
    if (i.connectorType === "RFC_ASHOST") { if (!p.ashost) missing.push("application server"); if (!p.sysnr) missing.push("system number"); }
    if (i.connectorType === "RFC_MSHOST") { if (!p.mshost) missing.push("message server"); if (!p.sysid) missing.push("system ID"); if (!p.group) missing.push("logon group"); }
    if (i.connectorType === "HANA_SQL") { if (!p.hanaHost) missing.push("HANA host"); if (!p.sqlPort) missing.push("SQL port"); }
    if (i.connectorType !== "HANA_SQL" && !p.client) missing.push("client");
    if (!i.user) missing.push("user");
    if (!hasPassword) missing.push("password");
    if (missing.length) return { ...base, ok: false, errorCode: "INVALID_PARAMS", message: `Missing: ${missing.join(", ")}.` };
    const host = (p.ashost ?? p.mshost ?? p.hanaHost ?? "").toLowerCase();
    if (host.includes("unreachable") || host.includes("invalid"))
      return { ...base, ok: false, errorCode: "COMMUNICATION_FAILURE", latencyMs: 15000,
        message: `Simulated: partner '${host}:33${p.sysnr ?? "00"}' not reached (WSAECONNREFUSED / timeout).`,
        hint: "Check the host, the SAP router string and that port 33<sysnr> (or 3299 for the router) is open from the backend server." };
    if (password === "wrong")
      return { ...base, ok: false, errorCode: "LOGON_FAILURE", latencyMs: 410,
        message: "Simulated: Name or password is incorrect (repeat logon).",
        hint: "Check the user in SU01 (locked? password expired?) and that it is a System or Communication user." };
    const sid = p.sysid || (i.systemType === "HANA" ? "S4P" : "ECP");
    return {
      ...base, ok: true, latencyMs: 160 + (hash(host) % 220),
      message: `Simulated: RFC_PING succeeded on ${host} (sysnr ${p.sysnr}, client ${p.client}). No real SAP call was made.`,
      details: { SID: sid, Release: i.systemType === "HANA" ? "S/4HANA 2022 (demo)" : "ECC 6.0 EhP8 (demo)", "Read function": "BBP_RFC_READ_TABLE", Mode: "mock" },
    };
  }

  /* -- PostgreSQL connections -- */
  async listPgConnections(clientId?: string) {
    await this.latency();
    return clone(this.store.pg.filter((c) => !clientId || c.clientId === null || c.clientId === clientId));
  }
  async createPgConnection(input: PgConnectionInput) {
    await this.latency();
    this.assertPg(input, true);
    const { password, ...rest } = input;
    const c: PgConnection = { ...rest, id: this.id("pg"), hasPassword: !!password, createdAt: now(), updatedAt: now() };
    this.store.pg.push(c); this.persist(); this.audit("connection.created", "pgConnection", c.id, c.name, { host: c.host }); return clone(c);
  }
  async updatePgConnection(id: string, input: PgConnectionInput) {
    await this.latency();
    const c = this.store.pg.find((x) => x.id === id);
    if (!c) throw new ApiError(404, "NOT_FOUND", "PostgreSQL connection not found.");
    this.assertPg(input, false);
    const { password, ...rest } = input;
    Object.assign(c, rest, { hasPassword: c.hasPassword || !!password, updatedAt: now() });
    this.persist(); this.audit("connection.updated", "pgConnection", c.id, c.name, { passwordChanged: !!password }); return clone(c);
  }
  async deletePgConnection(id: string) {
    await this.latency();
    const used = this.store.pipelines.filter((p) => p.target.connectionId === id);
    if (used.length) throw new ApiError(409, "IN_USE", `Connection is used by ${used.length} pipeline(s).`, "Point those pipelines to another target first.");
    const gone = this.store.pg.find((c) => c.id === id);
    this.store.pg = this.store.pg.filter((c) => c.id !== id); this.persist();
    this.audit("connection.deleted", "pgConnection", id, gone?.name ?? id);
  }
  private assertPg(i: PgConnectionInput, requirePassword: boolean) {
    if (!i.name.trim() || !i.host.trim() || !i.database.trim() || !i.user.trim())
      throw new ApiError(422, "VALIDATION_FAILED", "Name, host, database and user are required.");
    if (requirePassword && !i.password) throw new ApiError(422, "VALIDATION_FAILED", "Password is required for a new connection.");
  }
  async testPgConnectionParams(input: PgConnectionInput, schema?: string) {
    await this.latency(500, 1000);
    return this.simulatePgTest(input, !!input.password, input.password, schema);
  }
  async testPgConnection(id: string, schema?: string, _tableLike?: string) {
    await this.latency(500, 1000);
    const c = this.store.pg.find((x) => x.id === id);
    if (!c) throw new ApiError(404, "NOT_FOUND", "PostgreSQL connection not found.");
    const r = this.simulatePgTest(c, c.hasPassword, undefined, schema);
    c.lastTest = r; this.persist();
    return clone(r);
  }
  private simulatePgTest(i: PgConnectionInput, hasPassword: boolean, password: string | undefined, schema?: string): ConnectionTestResult {
    const base = { testedAt: now(), simulated: true };
    if (!i.host || !i.database || !i.user || !hasPassword)
      return { ...base, ok: false, errorCode: "INVALID_PARAMS", message: "Host, database, user and password are required." };
    if (i.host.includes("unreachable"))
      return { ...base, ok: false, errorCode: "COMMUNICATION_FAILURE", message: `Simulated: could not connect to ${i.host}:${i.port} (connection timed out).`,
        hint: "Check pg_hba.conf, the firewall and that PostgreSQL listens on this address." };
    if (password === "wrong")
      return { ...base, ok: false, errorCode: "AUTH_FAILED", message: `Simulated: password authentication failed for user "${i.user}".` };
    const s = schema || i.defaultSchema;
    const known = ["sap_stg_hana", "sap_stg_ecc", "public"];
    const exists = known.includes(s);
    return {
      ...base, ok: true, latencyMs: 40 + (hash(i.host) % 60),
      message: exists
        ? `Simulated: connected to ${i.database}; schema ${s} exists and the user can CREATE and TRUNCATE in it.`
        : `Simulated: connected to ${i.database}; schema ${s} does not exist yet. The loader needs CREATE privilege on the database to create it.`,
      details: { Server: "PostgreSQL 16 (demo)", Schema: exists ? `${s} (exists)` : `${s} (missing)`, Mode: "mock" },
    };
  }

  /* -- SAP metadata -- */
  private systemOf(connectionId: string): SapSystemType {
    const c = this.store.sap.find((x) => x.id === connectionId);
    if (!c) throw new ApiError(404, "NOT_FOUND", "SAP connection not found.", "Save the source connection first.");
    return c.systemType;
  }
  private allTables(system: SapSystemType): TableSummary[] {
    const byName = new Map<string, TableSummary>();
    for (const e of CATALOGUE) {
      if (!e.systems.includes(system)) continue;
      byName.set(e.name, { name: e.name, description: e.description, module: e.module, systems: e.systems, tableClass: "TRANSP", catalogued: true, catalogueRole: e.role });
    }
    for (const [name, t] of Object.entries(DEMO_DDIC)) {
      if (!t.systems.includes(system) || byName.has(name)) continue;
      byName.set(name, { name, description: t.description, module: t.module, systems: t.systems, tableClass: "TRANSP", catalogued: false });
    }
    return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name));
  }
  async searchTables(p: TableSearchParams): Promise<TableSearchResult> {
    await this.latency(250, 600);
    const system = this.systemOf(p.connectionId);
    const q = (p.query ?? "").trim().toUpperCase();
    const where = p.searchIn ?? "both";
    let items = this.allTables(system);
    if (p.module) items = items.filter((t) => t.module === p.module);
    if (p.cataloguedOnly) items = items.filter((t) => t.catalogued);
    if (q) {
      items = items.filter((t) =>
        (where !== "description" && t.name.includes(q)) ||
        (where !== "name" && t.description.toUpperCase().includes(q)));
      items.sort((a, b) => Number(!a.name.startsWith(q)) - Number(!b.name.startsWith(q)) || a.name.localeCompare(b.name));
    }
    const total = items.length;
    const off = p.offset ?? 0;
    return { items: clone(items.slice(off, off + (p.limit ?? 50))), total, source: "demo" };
  }
  async getTableMetadata(connectionId: string, table: string): Promise<TableMeta> {
    await this.latency(300, 700);
    return this.metaSync(connectionId, table);
  }
  private metaSync(connectionId: string, table: string): TableMeta {
    const system = this.systemOf(connectionId);
    const name = table.toUpperCase();
    const demo = parseDemoColumns(name, system);
    const cat = CATALOGUE.find((c) => c.name === name);
    if (demo) {
      const d = DEMO_DDIC[name];
      return {
        name, description: cat?.description ?? d.description, module: cat?.module ?? d.module, systems: d.systems,
        tableClass: "TRANSP", catalogued: !!cat, catalogueRole: cat?.role, columns: demo, metadataSource: "demo",
        estimatedRows: 1000 + (hash(name) % 900000),
      };
    }
    if (cat) {
      return {
        name, description: cat.description, module: cat.module, systems: cat.systems, tableClass: "TRANSP", catalogued: true,
        catalogueRole: cat.role, metadataSource: "catalogue",
        columns: cat.fields.map((f, i) => ({ name: f, position: i + 1, description: "", dataType: null, length: null, decimals: null, isKey: false })),
      };
    }
    throw new ApiError(404, "TABLE_NOT_FOUND", `Table ${name} was not found in the ${system} data dictionary.`, "Check the spelling, or that the RFC user has S_TABU_DIS / S_TABU_NAM authorisation for it.");
  }

  /* -- pipelines -- */
  async listPipelines(f?: PipelineListFilter) {
    await this.latency();
    this.refreshExecutions();
    let list = this.store.pipelines;
    if (f?.clientId) list = list.filter((p) => p.clientId === f.clientId);
    if (f?.status) list = list.filter((p) => p.status === f.status);
    if (f?.module) list = list.filter((p) => p.module === f.module);
    if (f?.q) { const q = f.q.toLowerCase(); list = list.filter((p) => p.name.toLowerCase().includes(q) || p.tcode.toLowerCase().includes(q)); }
    return clone([...list].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)));
  }
  async getPipeline(id: string) {
    await this.latency();
    this.refreshExecutions();
    return clone(this.findPipeline(id));
  }
  private findPipeline(id: string) {
    const p = this.store.pipelines.find((x) => x.id === id);
    if (!p) throw new ApiError(404, "NOT_FOUND", "Pipeline not found.");
    return p;
  }
  private serverValidate(input: PipelineInput, pipelineId?: string): ValidationResult {
    const metadata: Record<string, TableMeta | undefined> = {};
    for (const t of input.tables) {
      try { metadata[t.sapTable] = this.metaSync(input.source.connectionId, t.sapTable); } catch { metadata[t.sapTable] = undefined; }
    }
    const r = validatePipelineInput(input, {
      capabilities: capabilitiesFor(MockApiService.getProfile()),
      metadata,
      sapConnections: this.store.sap,
      pgConnections: this.store.pg,
      otherPipelineNames: this.store.pipelines.filter((p) => p.clientId === input.clientId && p.id !== pipelineId).map((p) => p.name),
      template: input.templateId ? this.templates().find((t) => t.id === input.templateId) ?? null : null,
    });
    return { ...r, source: "server" };
  }
  async validatePipeline(input: PipelineInput, opts?: { pipelineId?: string }) {
    await this.latency(400, 900);
    return this.serverValidate(input, opts?.pipelineId);
  }
  private checkSave(input: PipelineInput, opts: SavePipelineOptions, pipelineId?: string) {
    if (!input.clientId || !input.name.trim()) throw new ApiError(422, "VALIDATION_FAILED", "A client and a pipeline name are required, even for drafts.");
    const r = this.serverValidate(input, pipelineId);
    const dupName = r.issues.find((i) => i.field === "name" && i.level === "error");
    if (dupName) throw new ApiError(409, "CONFLICT", dupName.message);
    if (opts.activate && !r.activatable)
      throw new ApiError(422, "NOT_ACTIVATABLE",
        r.valid ? "The configuration is valid but uses features the backend cannot run yet." : "The configuration has errors.",
        "Saved nothing. Fix the issues, or use Save as Draft.", r.issues);
  }
  async createPipeline(input: PipelineInput, opts: SavePipelineOptions) {
    await this.latency();
    this.checkSave(input, opts);
    const p: Pipeline = { ...clone(input), id: this.id("pl"), status: opts.activate ? "active" : "draft", version: 1, createdAt: now(), updatedAt: now() };
    this.store.pipelines.push(p); this.persist(); return clone(p);
  }
  async updatePipeline(id: string, input: PipelineInput, opts: SavePipelineOptions) {
    await this.latency();
    const p = this.findPipeline(id);
    if (this.store.executions.some((e) => e.summary.pipelineId === id && (e.summary.status === "running" || e.summary.status === "queued")))
      throw new ApiError(409, "RUNNING", "The pipeline is running. Wait for it to finish or cancel it before editing.");
    this.checkSave(input, opts, id);
    Object.assign(p, clone(input), {
      status: opts.activate ? "active" : p.status === "active" ? "draft" : p.status,
      version: p.version + 1, updatedAt: now(),
    });
    this.persist(); return clone(p);
  }
  async setPipelineStatus(id: string, status: PipelineStatus) {
    await this.latency();
    const p = this.findPipeline(id);
    if (status === "active") {
      const r = this.serverValidate(p, id);
      if (!r.activatable) throw new ApiError(422, "NOT_ACTIVATABLE", "The pipeline cannot be activated.", "Open the pipeline and run Validate to see the issues.", r.issues);
    }
    p.status = status; p.updatedAt = now(); this.persist(); return clone(p);
  }

  /* -- executions (simulated) -- */
  async startExecution(pipelineId: string, opts?: { tables?: string[]; loadMode?: "auto" | "full" }) {
    await this.latency();
    const p = this.findPipeline(pipelineId);
    if (p.status !== "active") throw new ApiError(409, "NOT_ACTIVE", `Pipeline is ${p.status}; only active pipelines can be executed.`, p.status === "draft" ? "Validate and activate the pipeline first." : "Enable the pipeline first.");
    this.refreshExecutions();
    if (this.store.executions.some((e) => e.summary.pipelineId === pipelineId && (e.summary.status === "running" || e.summary.status === "queued")))
      throw new ApiError(409, "ALREADY_RUNNING", "This pipeline is already running.", "Wait for the current run to finish or cancel it.");
    const id = this.id("ex");
    const selected = opts?.tables?.length ? p.tables.filter((t) => opts.tables!.includes(t.sapTable)) : p.tables;
    const plan = planFor({ ...p, tables: selected }, id);
    const summary: ExecutionSummary = {
      id, pipelineId, pipelineName: p.name, clientId: p.clientId, status: "queued", trigger: "manual",
      startedAt: now(), finishedAt: null, durationMs: null, rowsLoaded: null, simulated: true,
    };
    const tables: TableRun[] = selected.map((t) => ({ sapTable: t.sapTable, targetTable: t.targetTable, status: "pending", rowsExtracted: null, rowsLoaded: null, durationMs: null }));
    this.store.executions.push({ summary, tables, plan });
    p.lastExecution = summary;
    this.persist();
    return this.execView(this.store.executions[this.store.executions.length - 1]);
  }
  async getExecution(id: string) {
    await this.latency(120, 260);
    this.refreshExecutions();
    const e = this.store.executions.find((x) => x.summary.id === id);
    if (!e) throw new ApiError(404, "NOT_FOUND", "Execution not found.");
    return this.execView(e);
  }
  // ---- scheduler (demo: shows the configuration; nothing runs on its own)
  private schedSettings: SchedulerSettings = { enabled: true, maxConcurrent: 2, catchUpMissed: false };
  private notif: NotificationSettings = { enabled: false, recipients: [], smtpHost: "", smtpPort: 587, security: "starttls",
    username: "", fromAddress: "", portalUrl: "http://localhost:5173", notifyMissed: true, notifyFailures: true, verifyTls: true, hasPassword: false };
  async getPipelineSchedule(pipelineId: string): Promise<PipelineScheduleView> {
    await this.latency();
    const p = this.store.pipelines.find((x) => x.id === pipelineId);
    if (!p) throw new ApiError(404, "NOT_FOUND", "Pipeline not found.");
    return { timezone: "IST (UTC+05:30)", description: describeSchedule(p.schedule), schedule: p.schedule,
      active: p.schedule.frequency !== "manual" && !p.schedule.paused && p.status === "active", nextRuns: [],
      schedulerRunning: false, schedulerEnabled: true, events: [] };
  }
  async setSchedulePaused(pipelineId: string, paused: boolean) {
    const p = this.store.pipelines.find((x) => x.id === pipelineId);
    if (p) { p.schedule = { ...p.schedule, paused }; this.persist(); }
    return this.getPipelineSchedule(pipelineId);
  }
  async getScheduler(): Promise<SchedulerOverview> {
    await this.latency();
    return { timezone: "IST (UTC+05:30)", now: new Date().toISOString(), running: false, lastTick: null, lastError: null,
      settings: this.schedSettings, queue: [], active: [], events: [],
      pipelines: this.store.pipelines.filter((p) => p.schedule.frequency !== "manual").map((p) => ({ pipelineId: p.id,
        pipelineName: p.name, status: p.status, schedule: describeSchedule(p.schedule), paused: !!p.schedule.paused, nextRun: null })) };
  }
  async saveSchedulerSettings(s: SchedulerSettings) { this.schedSettings = { ...s }; return this.getScheduler(); }
  async getNotifications() { await this.latency(); return { ...this.notif }; }
  async saveNotifications(s: NotificationSettingsInput) {
    const { password, clearPassword, ...rest } = s;
    this.notif = { ...this.notif, ...rest, hasPassword: clearPassword ? false : (!!password || !!this.notif.hasPassword) };
    return { ...this.notif };
  }
  async testNotifications(): Promise<NotificationSettings> {
    throw new ApiError(409, "NOT_AVAILABLE", "The demo API cannot send e-mail.", "Use the live portal API.");
  }

  async cancelExecution(id: string) {
    await this.latency();
    this.refreshExecutions();
    const e = this.store.executions.find((x) => x.summary.id === id);
    if (!e) throw new ApiError(404, "NOT_FOUND", "Execution not found.");
    if (e.summary.status === "running" || e.summary.status === "queued") {
      e.cancelledAt = now();
      this.advance(e);
      this.persist();
    }
    return this.execView(e);
  }
  async listExecutions(f?: ExecutionListFilter) {
    await this.latency();
    this.refreshExecutions();
    let list = this.sortedSummaries();
    if (f?.pipelineId) list = list.filter((e) => e.pipelineId === f.pipelineId);
    if (f?.clientId) list = list.filter((e) => e.clientId === f.clientId);
    if (f?.status) list = list.filter((e) => e.status === f.status);
    return clone(list.slice(0, f?.limit ?? 100));
  }
  async listLogs(f?: LogFilter) {
    await this.latency();
    this.refreshExecutions();
    let ex = this.store.executions;
    if (f?.executionId) ex = ex.filter((e) => e.summary.id === f.executionId);
    if (f?.pipelineId) ex = ex.filter((e) => e.summary.pipelineId === f.pipelineId);
    let logs = ex.flatMap((e) => this.logsFor(e));
    if (f?.level) {
      const order = ["DEBUG", "INFO", "WARNING", "ERROR"];
      logs = logs.filter((l) => order.indexOf(l.level) >= order.indexOf(f.level!));
    }
    if (f?.q) { const q = f.q.toLowerCase(); logs = logs.filter((l) => l.message.toLowerCase().includes(q) || (l.table ?? "").toLowerCase().includes(q)); }
    logs.sort((a, b) => b.ts.localeCompare(a.ts));
    return logs.slice(0, f?.limit ?? 500);
  }

  private sortedSummaries() {
    return this.store.executions.map((e) => e.summary).sort((a, b) => b.startedAt.localeCompare(a.startedAt));
  }
  private refreshExecutions() {
    let changed = false;
    for (const e of this.store.executions) {
      if (e.summary.status === "running" || e.summary.status === "queued") { this.advance(e); changed = true; }
    }
    if (changed) this.persist();
  }
  /** Derive state from elapsed time (queued 1.2 s, then each table in sequence). */
  private advance(e: StoredExecution) {
    const start = Date.parse(e.summary.startedAt);
    const stopAt = e.cancelledAt ? Date.parse(e.cancelledAt) : Date.now();
    let t = stopAt - start - 1200;
    if (t < 0 && !e.cancelledAt) { e.summary.status = "queued"; return; }
    let rows = 0;
    let allDone = true;
    e.tables.forEach((tr, i) => {
      const d = e.plan.durations[i];
      if (t >= d) {
        tr.status = "succeeded"; tr.rowsExtracted = e.plan.rows[i]; tr.rowsLoaded = e.plan.rows[i]; tr.durationMs = d;
        rows += e.plan.rows[i]; t -= d;
      } else if (t > 0) {
        tr.status = e.cancelledAt ? "skipped" : "running";
        tr.rowsExtracted = Math.round(e.plan.rows[i] * (t / d)); tr.rowsLoaded = null; tr.durationMs = null;
        t = 0; allDone = false;
      } else {
        tr.status = e.cancelledAt ? "skipped" : "pending"; allDone = false;
      }
    });
    if (e.cancelledAt) {
      e.summary.status = "cancelled";
      e.summary.finishedAt = e.cancelledAt;
      e.summary.durationMs = Date.parse(e.cancelledAt) - start;
      e.summary.rowsLoaded = rows;
    } else if (allDone) {
      e.summary.status = "succeeded";
      const total = e.plan.durations.reduce((a, b) => a + b, 0) + 1200;
      e.summary.finishedAt = new Date(start + total).toISOString();
      e.summary.durationMs = total;
      e.summary.rowsLoaded = rows;
    } else {
      e.summary.status = "running";
    }
    const p = this.store.pipelines.find((x) => x.id === e.summary.pipelineId);
    if (p?.lastExecution?.id === e.summary.id) p.lastExecution = { ...e.summary };
  }
  private execView(e: StoredExecution): Execution {
    const done = e.tables.filter((t) => t.status === "succeeded" || t.status === "failed" || t.status === "skipped").length;
    const running = e.tables.findIndex((t) => t.status === "running");
    let progress = e.tables.length ? (done / e.tables.length) * 100 : 100;
    if (running >= 0) progress += ((e.tables[running].rowsExtracted ?? 0) / Math.max(1, e.plan.rows[running])) * (100 / e.tables.length);
    if (e.summary.status === "succeeded" || e.summary.status === "failed" || e.summary.status === "cancelled") progress = 100;
    const failed = e.summary.status === "failed";
    return clone({
      ...e.summary,
      tables: e.tables,
      transforms: e.transforms,
      progress: Math.min(100, Math.round(progress)),
      error: failed ? { code: e.plan.failCode ?? "FAILED", message: e.plan.failMessage ?? "Execution failed.", hint: e.plan.failHint } : undefined,
    });
  }
  private logsFor(e: StoredExecution): LogEntry[] {
    const s = e.summary;
    const base = { executionId: s.id, pipelineId: s.pipelineId, pipelineName: s.pipelineName };
    const start = Date.parse(s.startedAt);
    const out: LogEntry[] = [{ ...base, ts: s.startedAt, level: "INFO", message: `[SIMULATED] Run ${s.id} ${s.trigger === "manual" ? "started manually" : "started by schedule"}.` }];
    let t = start + 1200;
    if (s.status !== "queued") out.push({ ...base, ts: new Date(t).toISOString(), level: "INFO", message: "Connected to SAP via RFC (BBP_RFC_READ_TABLE) and PostgreSQL." });
    e.tables.forEach((tr, i) => {
      if (tr.status === "pending") return;
      out.push({ ...base, ts: new Date(t + 5).toISOString(), level: "INFO", table: tr.sapTable, message: `Extracting ${tr.sapTable} → ${tr.targetTable}` });
      if (tr.status === "succeeded") {
        t += e.plan.durations[i] * (s.simulated && e.summary.id.startsWith("ex_seed") ? 60 : 1);
        out.push({ ...base, ts: new Date(t).toISOString(), level: "INFO", table: tr.sapTable, message: `${tr.rowsLoaded?.toLocaleString()} rows loaded into ${tr.targetTable}.` });
      } else if (tr.status === "failed") {
        t += e.plan.durations[i] * 60;
        out.push({ ...base, ts: new Date(t).toISOString(), level: "ERROR", table: tr.sapTable, message: tr.error ?? "Failed." });
      } else if (tr.status === "skipped") {
        out.push({ ...base, ts: new Date(t + 10).toISOString(), level: "WARNING", table: tr.sapTable, message: `${tr.sapTable} skipped.` });
      }
    });
    if (s.finishedAt) {
      const lvl = s.status === "succeeded" ? "INFO" : s.status === "cancelled" ? "WARNING" : "ERROR";
      out.push({ ...base, ts: s.finishedAt, level: lvl, message: `Run ${s.status}. ${s.rowsLoaded?.toLocaleString() ?? 0} rows in ${Math.round((s.durationMs ?? 0) / 1000)} s.` });
    }
    return out;
  }
}


/* ---------------------------------------------------------------- T-code Analyser demo data */
function demoTcodeSource(tcode: string): Record<string, string> {
  const prog = /^[ZY]/.test(tcode) ? tcode : `Z${tcode}`.slice(0, 20);
  return {
    [prog]: `REPORT ${prog.toLowerCase()}.\nINCLUDE ${prog.toLowerCase()}_top.\nINCLUDE ${prog.toLowerCase()}_form.\n\nSTART-OF-SELECTION.\n  PERFORM get_data.\n  PERFORM display.\n`,
    [`${prog}_TOP`]: "TABLES: mkpf, mseg.\nDATA: gt_final TYPE STANDARD TABLE OF zst_final,\n      gs_final TYPE zst_final.\nSELECT-OPTIONS: s_budat FOR mkpf-budat.\n",
    [`${prog}_FORM`]: "FORM get_data.\n  SELECT mblnr mjahr budat xblnr FROM mkpf INTO TABLE gt_mkpf\n    WHERE budat IN s_budat.\n  SELECT * FROM mseg INTO TABLE gt_mseg\n    FOR ALL ENTRIES IN gt_mkpf WHERE mblnr = gt_mkpf-mblnr.\n  SELECT * FROM zmill_info INTO TABLE gt_mill.\nENDFORM.\n",
  };
}

function demoTcodeAnalysis(tcode: string, system: string, schema: string, sapSystemType: SapSystemType): TcodeAnalysis {
  const sx = system.toLowerCase();
  const base = { tcode, system, stagingSchema: schema, sapSystemType, simulated: true,
    registry: { header: `${schema}.sap_${sx}_tcode_registry`, dependencies: `${schema}.sap_${sx}_tcode_dependencies`, metadata: `${schema}.sap_${sx}_metadata` } };
  if (tcode.startsWith("NOPE")) return { ...base, status: "not_found", error: { code: "TCODE_NOT_FOUND", message: `${tcode} is not in TSTC on ${system}.`, hint: "Check the exact name in SE16N, table TSTC." } };
  const src = demoTcodeSource(tcode);
  const prog = Object.keys(src)[0];
  const tables: [string, string, boolean][] = [["MKPF", "Header: Material Document", true], ["MSEG", "Document Segment: Material", true],
    ["EKKO", "Purchasing Document Header", true], ["EKPO", "Purchasing Document Item", true], ["ZMILL_INFO", "Mill details per GR", false], ["T024X", "Defect Classes", false]];
  const deps: TcodeDependency[] = [
    { dep_type: "PROGRAM", dep_name: prog, dep_class: "1", dep_source: "TSTC" },
    { dep_type: "INCLUDE", dep_name: `${prog}_TOP`, dep_source: "D010INC" },
    { dep_type: "INCLUDE", dep_name: `${prog}_FORM`, dep_source: "D010INC" },
    ...tables.map(([n, d, k]): TcodeDependency => ({ dep_type: "TABLE", dep_name: n, dep_class: "TRANSP", dep_desc: d, dep_source: `D010TAB,SCAN:${prog}_FORM`,
      extra: { access: "READ", key_fields: ["MANDT"] }, in_metadata_registry: k })),
    { dep_type: "VIEW", dep_name: "V_T024X", dep_class: "VIEW", dep_desc: "Defect classes view", dep_source: "D010TAB" },
    { dep_type: "FUNCTION", dep_name: "READ_TEXT", dep_class: "RFC", dep_desc: "SAPscript: Read text", dep_source: `SCAN:${prog}_FORM`, extra: { function_group: "STXD", rfc_enabled: true } },
    { dep_type: "RELATION", dep_name: "MSEG.MBLNR->MKPF", dep_class: "KEY", dep_source: "DD08L/DD05S", extra: { cardinality: "1:CN", join_conditions: ["MSEG.MBLNR = MKPF.MBLNR"] } },
    { dep_type: "AUTH_OBJECT", dep_name: "M_MSEG_WMB", dep_class: "Y", dep_desc: "Goods movements", dep_source: "USOBX_C" },
  ];
  return { ...base, status: "succeeded", sourceConnectionId: system, dependencies: deps, registrySaved: true, metadataRegistryRead: true,
    missingTables: tables.filter((t) => !t[2]).map((t) => t[0]).sort(), warnings: [], seconds: 1.6,
    sourceDir: `Claude outputs\\tcode_source\\${system}\\${tcode}`,
    sourceFiles: Object.entries(src).map(([name, s]) => ({ name, lines: s.split("\n").length, bytes: s.length })),
    header: { tcode, tcode_desc: `${tcode} report (demo)`, program_name: prog, effective_program: prog, screen_no: "1000", tcode_package: "Z001",
      tcode_author: "DEVELOPER", program_package: "Z001", package_desc: "Custom developments", program_type: "1", program_created_by: "DEVELOPER",
      program_created_on: "2024-04-01", program_changed_by: "DEVELOPER", program_changed_on: "2026-06-15", include_count: 2,
      table_count: tables.length, view_count: 1, function_count: 1, auth_object_count: 1, role_count: 0,
      source_connection_id: system, sap_system_type: system, sap_language: "EN", metadata_sync_ts: new Date().toISOString() } };
}
