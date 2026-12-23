"""Request bodies. Field names are camelCase to match the JSON contract
(frontend src/types/domain.ts). Responses are plain dicts in the same shape."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing_extensions import Annotated


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


SapSystemType = Literal["ECC", "HANA"]
SapConnectorType = Literal["RFC_ASHOST", "RFC_MSHOST", "HANA_SQL"]


class ClientInput(_In):
    name: str
    code: str
    description: Optional[str] = None
    active: bool = True


class SapParams(_In):
    ashost: Optional[str] = None
    sysnr: Optional[str] = None
    client: Optional[str] = None
    sysid: Optional[str] = None
    saprouter: Optional[str] = None
    lang: Optional[str] = None
    mshost: Optional[str] = None
    msserv: Optional[str] = None
    group: Optional[str] = None
    hanaHost: Optional[str] = None
    instanceNumber: Optional[str] = None
    sqlPort: Optional[int] = None
    tenantDatabase: Optional[str] = None
    dbSchema: Optional[str] = None


class SapConnectionInput(_In):
    clientId: str
    name: str
    systemType: SapSystemType
    connectorType: SapConnectorType
    params: SapParams = Field(default_factory=SapParams)
    user: str
    password: Optional[str] = None  # write-only
    #: PostgreSQL staging schema of this source (e.g. sap_stg_ups); the Query Tool uses it and the registry next to
    #: it (sap_stg_ups.sap_ups_metadata). None = by system type (sap_stg_ecc / sap_stg_hana).
    stagingSchema: Optional[Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]{0,62}$")]] = None

    def public(self) -> dict:
        d = self.model_dump(exclude={"password"})
        d["params"] = {k: v for k, v in d["params"].items() if v not in (None, "")}
        if not d.get("stagingSchema"):
            d.pop("stagingSchema", None)   # an edit without it keeps the schema already stored
        return d


class PgConnectionInput(_In):
    clientId: Optional[str] = None
    name: str
    host: str
    port: int = 5432
    database: str
    defaultSchema: str = "public"
    user: str
    sslMode: Literal["disable", "prefer", "require", "verify-full"] = "prefer"
    password: Optional[str] = None  # write-only

    def public(self) -> dict:
        return self.model_dump(exclude={"password"})


class PgTestInput(PgConnectionInput):
    schema_: Optional[str] = Field(default=None, alias="schema")


class SchemaOnly(_In):
    schema_: Optional[str] = Field(default=None, alias="schema")
    # LIKE pattern of staging table names to look for (wizard step 3: tables another loader already fills)
    tableLike: Optional[str] = Field(default=None, max_length=120)


# -- pipelines ------------------------------------------------------------
class TableFilter(_In):
    id: str = ""
    field: str
    operator: Literal["EQ", "NE", "IN", "GE", "LE", "BETWEEN"]
    values: Optional[List[str]] = None
    param: Optional[Literal["units", "dateFrom", "dateTo", "language"]] = None


class TableDependency(_In):
    parentTable: str
    parentField: str
    childField: str


class FullLoadConfig(_In):
    mode: Literal["truncate_reload", "append"] = "truncate_reload"


class IncrementalConfig(_In):
    watermarkColumn: str = ""
    watermarkType: Literal["date", "timestamp", "numeric"] = "date"
    lookbackDays: int = 1
    initialExtractionDate: str = ""
    condition: Literal["GE", "GT"] = "GE"
    mergeStrategy: Literal["upsert", "merge", "append"] = "upsert"
    primaryKey: List[str] = Field(default_factory=list)
    deleteHandling: Literal["ignore", "soft_delete", "periodic_full_reconcile"] = "ignore"


class TableConfig(_In):
    sapTable: str
    description: str = ""
    metadataSource: Literal["registry", "DD03L", "catalogue", "demo"] = "registry"
    selectedColumns: List[str] = Field(default_factory=list)
    #: "Entire table": every registry field at run time (selectedColumns mirrors today's fields)
    allColumns: bool = False
    extractionOrder: int = 1
    dependsOn: Optional[TableDependency] = None
    filters: List[TableFilter] = Field(default_factory=list)
    loadType: Literal["full", "incremental"] = "full"
    full: FullLoadConfig = Field(default_factory=FullLoadConfig)
    incremental: Optional[IncrementalConfig] = None
    frequency: Literal["pipeline", "manual", "hourly", "daily", "weekly", "monthly"] = "pipeline"
    targetTable: str = ""


class PipelineSource(_In):
    connectionId: str = ""
    systemType: SapSystemType = "ECC"


class PipelineTarget(_In):
    connectionId: str = ""
    schema_: str = Field(default="", alias="schema")
    tableNamePattern: str = "stg_sap_{prefix}_{table}"
    prefix: str = ""
    loadProcedure: str = ""

    def dump(self) -> dict:
        return self.model_dump(by_alias=True)


class PipelineSelection(_In):
    unitType: Literal["company_code", "plant", "none"] = "none"
    units: List[str] = Field(default_factory=list)
    dateFrom: str = ""
    dateTo: str = ""
    language: str = "E"
    periodSplit: Literal["none", "fortnight", "month"] = "none"


class SignalCondition(_In):
    id: str = ""
    field: str
    operator: Literal["EQ", "NE", "IN"] = "EQ"
    values: List[str] = Field(default_factory=list)


class ChangeSignal(_In):
    """One way SAP shows that a document was created or changed: rows of `table` with `dateField` >= the
    watermark minus the lookback; `keyField` holds the document key (VBFA.VBELV, CDHDR.OBJECTID …)."""
    id: str = ""
    table: str
    dateField: str
    keyField: str
    label: str = ""
    optional: bool = False
    conditions: List[SignalCondition] = Field(default_factory=list)


class PipelineLoad(_In):
    """Pipeline-wide load mode. "incremental" = change-driven document replace (extractor 1.1)."""
    mode: Literal["full", "incremental"] = "full"
    documentKey: str = ""
    lookbackDays: int = 2
    maxDocuments: int = 100000
    signals: List[ChangeSignal] = Field(default_factory=list)


class PipelineSchedule(_In):
    """Times are IST. Hourly runs at the minute of `time` past every hour."""
    frequency: Literal["manual", "hourly", "daily", "weekly", "monthly"] = "manual"
    time: str = Field(default="02:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int = Field(default=0, ge=0, le=6)          # weekly: 0 = Monday … 6 = Sunday
    dayOfMonth: int = Field(default=1, ge=1, le=28)      # monthly
    paused: bool = False


class PipelineInput(_In):
    clientId: str = ""
    name: str = ""
    module: str = ""
    tcode: str = ""
    description: str = ""
    #: report the pipeline was built for (template "report" name, "" = none) and the template used for its system
    report: str = ""
    templateId: Optional[str] = None
    source: PipelineSource = Field(default_factory=PipelineSource)
    target: PipelineTarget = Field(default_factory=PipelineTarget)
    selection: PipelineSelection = Field(default_factory=PipelineSelection)
    schedule: PipelineSchedule = Field(default_factory=PipelineSchedule)
    load: PipelineLoad = Field(default_factory=PipelineLoad)
    tables: List[TableConfig] = Field(default_factory=list)

    def wire(self) -> dict:
        return self.model_dump(by_alias=True)


class ValidateRequest(_In):
    pipeline: PipelineInput
    pipelineId: Optional[str] = None


class StatusChange(_In):
    status: Literal["active", "disabled", "draft"]


class StartExecution(_In):
    tables: Optional[List[str]] = None
    #: incremental pipelines: "auto" = changes since the watermark (a full load the first time), "full" = full reload
    loadMode: Literal["auto", "full"] = "auto"


# -- auth & admin ---------------------------------------------------------------
class LoginInput(_In):
    username: str
    password: str


class SetupInput(_In):
    username: str
    displayName: Optional[str] = None
    password: str


class PasswordChange(_In):
    currentPassword: str
    newPassword: str


class PermissionsInput(_In):
    create: bool = False
    alter: bool = False
    delete: bool = False
    execute: bool = False


class UserCreate(_In):
    username: str
    displayName: Optional[str] = None
    email: Optional[str] = None
    role: Literal["admin", "superuser", "user"] = "user"
    permissions: Optional[PermissionsInput] = None
    active: bool = True
    password: str
    mustChangePassword: bool = True


class UserUpdate(_In):
    displayName: Optional[str] = None
    email: Optional[str] = None
    role: Literal["admin", "superuser", "user"] = "user"
    permissions: Optional[PermissionsInput] = None
    active: bool = True


class PasswordReset(_In):
    password: str
    mustChangePassword: bool = True


# ---------------------------------------------------------------- transformations
class TemplateParam(_In):
    name: str
    label: str = ""
    default: Optional[str] = ""


class TemplateInput(_In):
    name: str
    module: str = "Other"
    systems: List[SapSystemType] = Field(default_factory=lambda: ["ECC", "HANA"])
    tcode: Optional[str] = None
    description: str = ""
    grain: str = ""
    sql: str
    params: List[TemplateParam] = Field(default_factory=list)
    outputTable: Optional[str] = None
    baseTemplateId: Optional[str] = None
    clientId: Optional[str] = None
    rebase: bool = False
    #: filters a pipeline should have for this query; a custom template inherits its base's when not given
    pipelineFilters: Optional[List[Dict[str, Any]]] = None

    def wire(self) -> dict:
        d = self.model_dump(exclude_unset=False)
        d["params"] = [p.model_dump() for p in self.params]
        if "clientId" not in self.model_fields_set:
            d.pop("clientId")
        return d


class ShareInput(_In):
    userIds: List[str] = Field(default_factory=list)
    everyone: bool = False


class StepOutput(_In):
    schema_: Optional[str] = Field(default=None, alias="schema")
    table: str
    mode: Literal["table", "view"] = "table"
    uniqueKey: List[str] = Field(default_factory=list)


class StepInput(_In):
    name: str
    description: str = ""
    sql: str
    params: Dict[str, Optional[str]] = Field(default_factory=dict)
    paramDefs: List[TemplateParam] = Field(default_factory=list)
    templateId: Optional[str] = None
    templateVersion: Optional[int] = None
    edited: bool = False
    output: StepOutput
    active: bool = True

    def wire(self) -> dict:
        d = self.model_dump()
        d["output"] = {"schema": self.output.schema_, "table": self.output.table, "mode": self.output.mode,
                       "uniqueKey": self.output.uniqueKey}
        d["paramDefs"] = [p.model_dump() for p in self.paramDefs]
        return d


class SqlCheckInput(_In):
    pipelineId: str
    sql: str
    params: Dict[str, Optional[str]] = Field(default_factory=dict)
    paramDefs: List[TemplateParam] = Field(default_factory=list)
    limit: int = 100


class ReorderInput(_In):
    ids: List[str]


class ActiveInput(_In):
    active: bool


class ConvertInput(_In):
    sql: str


_UNIT = r"^[A-Za-z0-9_/-]{1,10}$"


class QueryToolInput(_In):
    """SAP Query Tool: test a query on a live SAP sample (no pipeline run)."""
    sapConnectionId: str
    pgConnectionId: Optional[str] = None
    sql: str = Field(min_length=1, max_length=200_000)
    mode: Literal["check", "preview"] = "preview"
    rows: int = Field(10, ge=1, le=1000)
    sampleRows: int = Field(100, ge=1, le=5000)
    #: staging schema + its metadata registry; None = the SAP connection's own, else by system type
    stagingSchema: Optional[Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]{0,62}$")]] = None
    companyCodes: List[Annotated[str, StringConstraints(pattern=_UNIT)]] = Field(default_factory=list, max_length=50)
    plants: List[Annotated[str, StringConstraints(pattern=_UNIT)]] = Field(default_factory=list, max_length=50)
    params: Dict[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,40}$")], Optional[str]] = \
        Field(default_factory=dict)


class TcodeAnalyseInput(_In):
    """SAP T-code Analyser: backtrack one t-code (reads SAP repository tables over RFC, writes the t-code registry)."""
    sapConnectionId: str
    pgConnectionId: Optional[str] = None
    tcode: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_/]{1,20}$")]
    #: staging schema the registry sits next to (sap_stg_ups -> sap_ups_tcode_*); None = the connection's default
    stagingSchema: Optional[Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]{0,62}$")]] = None
    includeRoles: bool = True
    #: extra programs / includes to read and scan, e.g. a user exit (MV45AFZZ)
    scanIncludes: List[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_/]{1,40}$")]] = \
        Field(default_factory=list, max_length=20)
