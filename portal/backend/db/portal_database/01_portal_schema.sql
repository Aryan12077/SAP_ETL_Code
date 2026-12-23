/* =============================================================================
   01_portal_schema.sql - the SAP Integration Portal's own database.

   Run it with:  python db\portal_database\setup_database.py      (creates the database, then runs this file)
   It can be run more than once. It only creates objects in the schema "portal"; it needs no EVA tables.

   Conventions
     * One table per kind of record. The API's field names are camelCase, the columns snake_case
       (mapping: portal_api/repository/postgres_store.py).
     * seq          the order the records were saved in (the API lists them in this order).
     * extra_fields fields of the record that have no column here (or an empty value a column cannot show),
                    so a record always comes back exactly as it was saved. {"set": {path: value}, "drop": [path]};
                    changing the column in SQL overrides it.
     * No passwords. Connections hold a secret_ref: env:<VARIABLE> or keyring:<id>.
   ============================================================================= */
BEGIN;

CREATE SCHEMA IF NOT EXISTS portal;

CREATE TABLE IF NOT EXISTS portal.schema_info (
    version     integer PRIMARY KEY,
    applied_at  timestamptz NOT NULL DEFAULT now()
);

-- One counter per kind of record, raised by triggers on every change. The API keeps what it read in memory
-- and reads again only when the counter moved, so changes made directly in SQL are seen too.
CREATE TABLE IF NOT EXISTS portal.store_version (
    collection       text PRIMARY KEY,
    version          bigint NOT NULL DEFAULT 0,     -- any change
    rewrite_version  bigint NOT NULL DEFAULT 0      -- any change other than adding new records
);

-- ---------------------------------------------------------------- clients and connections
CREATE TABLE IF NOT EXISTS portal.client (
    client_id     text PRIMARY KEY,
    client_code   text NOT NULL CHECK (client_code ~ '^[A-Z0-9_]{2,20}$'),
    client_name   text NOT NULL CHECK (btrim(client_name) <> ''),
    description   text,
    is_active     boolean,
    created_at    timestamptz,
    extra_fields  jsonb,
    seq           bigint GENERATED ALWAYS AS IDENTITY
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_client_code ON portal.client (client_code);
CREATE UNIQUE INDEX IF NOT EXISTS ux_client_name ON portal.client (lower(client_name));

CREATE TABLE IF NOT EXISTS portal.sap_connection (
    connection_id    text PRIMARY KEY,
    client_id        text NOT NULL REFERENCES portal.client (client_id),
    connection_name  text NOT NULL,
    system_type      text,                          -- ECC, HANA
    connector_type   text,
    params           jsonb,                         -- ashost, sysnr, client, saprouter, lang
    user_name        text,
    secret_ref       text CHECK (secret_ref ~ '^[a-z]+:'),
    env_profile      text,
    staging_schema   text,                          -- own staging schema (sap_stg_ups); empty = by system type
    last_test        json,
    created_at       timestamptz,
    updated_at       timestamptz,
    extra_fields     jsonb,
    seq              bigint GENERATED ALWAYS AS IDENTITY,
    CONSTRAINT ck_sap_connection_no_password CHECK (params IS NULL OR NOT (params ?| ARRAY['passwd', 'password']))
);
-- version 2: staging_schema got its own column (a database of version 1 kept it in extra_fields)
ALTER TABLE portal.sap_connection ADD COLUMN IF NOT EXISTS staging_schema text;
DO $$
BEGIN
    IF (SELECT max(version) FROM portal.schema_info) = 1 THEN
        UPDATE portal.sap_connection
        SET staging_schema = extra_fields #>> '{set,/stagingSchema}', extra_fields = extra_fields #- '{set,/stagingSchema}'
        WHERE extra_fields #> '{set,/stagingSchema}' IS NOT NULL;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS ix_sap_connection_client ON portal.sap_connection (client_id);

CREATE TABLE IF NOT EXISTS portal.pg_connection (
    connection_id    text PRIMARY KEY,
    client_id        text REFERENCES portal.client (client_id),      -- empty = shared by all clients
    connection_name  text NOT NULL,
    host             text,
    port             integer,
    database_name    text,
    default_schema   text,
    ssl_mode         text,
    user_name        text,
    secret_ref       text CHECK (secret_ref ~ '^[a-z]+:'),
    env_profile      text,
    last_test        json,
    created_at       timestamptz,
    updated_at       timestamptz,
    extra_fields     jsonb,
    seq              bigint GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX IF NOT EXISTS ix_pg_connection_client ON portal.pg_connection (client_id);

-- ---------------------------------------------------------------- pipelines
CREATE TABLE IF NOT EXISTS portal.pipeline (
    pipeline_id           text PRIMARY KEY,
    client_id             text NOT NULL REFERENCES portal.client (client_id),
    pipeline_name         text NOT NULL CHECK (btrim(pipeline_name) <> ''),
    module                text,
    tcode                 text,
    report                text,
    template_id           text,                     -- no link: a pipeline outlives the template it started from
    description           text,
    status                text NOT NULL CHECK (status IN ('draft', 'active', 'disabled')),
    version               integer NOT NULL CHECK (version >= 1),
    source_connection_id  text REFERENCES portal.sap_connection (connection_id),
    source_system         text,
    target_connection_id  text REFERENCES portal.pg_connection (connection_id),
    target_schema         text,
    table_name_pattern    text,
    staging_prefix        text,
    load_procedure        text,
    unit_type             text,                     -- company_code, plant ...
    units                 text[],
    date_from             text,                     -- as entered; may be a date or empty
    date_to               text,
    language              text,
    period_split          text,
    schedule_frequency    text,                     -- times are IST
    schedule_time         text,
    schedule_weekday      integer,
    schedule_day_of_month integer,
    schedule_paused       boolean,
    load_mode             text,                     -- full, incremental
    load_document_key     text,
    load_lookback_days    integer,
    load_max_documents    bigint,
    load_signals          jsonb,                    -- tables that show which documents changed
    last_watermark        text,
    last_load_mode        text,
    last_load_run_id      text,
    last_load_at          timestamptz,
    created_at            timestamptz,
    updated_at            timestamptz,
    extra_fields          jsonb,
    seq                   bigint GENERATED ALWAYS AS IDENTITY
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_pipeline_client_name ON portal.pipeline (client_id, lower(btrim(pipeline_name)));
CREATE INDEX IF NOT EXISTS ix_pipeline_source ON portal.pipeline (source_connection_id);
CREATE INDEX IF NOT EXISTS ix_pipeline_target ON portal.pipeline (target_connection_id);
CREATE INDEX IF NOT EXISTS ix_pipeline_tcode  ON portal.pipeline (tcode);

CREATE TABLE IF NOT EXISTS portal.pipeline_table (
    pipeline_id       text NOT NULL REFERENCES portal.pipeline (pipeline_id) ON DELETE CASCADE,
    position          integer NOT NULL,             -- order in the wizard
    sap_table         text,
    description       text,
    metadata_source   text,
    all_columns       boolean,                      -- "Entire table"
    extraction_order  integer,
    parent_table      text,                         -- key chaining: read only rows whose child_field
    parent_field      text,                         -- is in parent_table.parent_field
    child_field       text,
    filters           jsonb,                        -- values or parameters, never SQL
    load_type         text,
    full_mode         text,
    incremental       jsonb,
    frequency         text,
    target_table      text,
    extra_fields      jsonb,
    PRIMARY KEY (pipeline_id, position)
);
CREATE INDEX IF NOT EXISTS ix_pipeline_table_sap_table ON portal.pipeline_table (sap_table);

CREATE TABLE IF NOT EXISTS portal.pipeline_table_column (
    pipeline_id      text NOT NULL,
    table_position   integer NOT NULL,
    column_position  integer NOT NULL,
    column_name      text NOT NULL,
    PRIMARY KEY (pipeline_id, table_position, column_position),
    FOREIGN KEY (pipeline_id, table_position) REFERENCES portal.pipeline_table (pipeline_id, position) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_pipeline_table_column_name ON portal.pipeline_table_column (column_name);

CREATE TABLE IF NOT EXISTS portal.pipeline_version (
    version_id    text PRIMARY KEY,                 -- <pipeline_id>@<version>
    pipeline_id   text NOT NULL REFERENCES portal.pipeline (pipeline_id) ON DELETE CASCADE,
    version       integer NOT NULL,
    status        text,
    snapshot      json NOT NULL,                    -- the whole pipeline as saved
    saved_at      timestamptz,
    extra_fields  jsonb,
    seq           bigint GENERATED ALWAYS AS IDENTITY,
    UNIQUE (pipeline_id, version)
);

-- ---------------------------------------------------------------- SQL templates and steps
CREATE TABLE IF NOT EXISTS portal.sql_template (
    template_id       text PRIMARY KEY,
    template_name     text NOT NULL,
    report            text,
    module            text,
    systems           text[],                       -- ECC, HANA
    tcode             text,
    description       text,
    grain             text,
    sql_text          text NOT NULL,
    params            jsonb,
    source_tables     jsonb,                        -- SAP tables and columns found in the SQL
    pipeline_filters  jsonb,
    output_table      text,
    version           integer,
    template_kind     text CHECK (template_kind IN ('predefined', 'custom')),
    is_built_in       boolean,
    source            text,
    owner_id          text,                         -- no link: the template outlives its owner's account
    owner_name        text,
    client_id         text REFERENCES portal.client (client_id),
    base_template_id  text,
    base_version      integer,
    copied_from_id    text,
    shared_with       text[],
    shared_with_all   boolean,
    shared_by         text,
    shared_at         timestamptz,
    created_at        timestamptz,
    created_by        text,
    updated_at        timestamptz,
    updated_by        text,
    extra_fields      jsonb,
    seq               bigint GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE IF NOT EXISTS portal.pipeline_sql_step (
    step_id           text PRIMARY KEY,
    pipeline_id       text NOT NULL REFERENCES portal.pipeline (pipeline_id) ON DELETE CASCADE,
    step_order        integer NOT NULL,
    step_name         text NOT NULL,
    description       text,
    sql_text          text NOT NULL,                -- the step's own copy; a template change never alters it
    params            json,
    param_defs        jsonb,
    template_id       text,
    template_version  integer,
    step_kind         text CHECK (step_kind IN ('template', 'sql')),
    output_schema     text NOT NULL,
    output_table      text NOT NULL,
    output_mode       text CHECK (output_mode IN ('table', 'view')),
    unique_key        text[],
    is_active         boolean,
    version           integer,
    last_run_at       timestamptz,
    last_run_status   text,
    last_run_rows     bigint,
    last_run_ms       bigint,
    last_run_error    text,
    created_at        timestamptz,
    created_by        text,
    updated_at        timestamptz,
    updated_by        text,
    extra_fields      jsonb,
    seq               bigint GENERATED ALWAYS AS IDENTITY,
    CONSTRAINT ux_pipeline_sql_step_output UNIQUE (output_schema, output_table)
);
CREATE INDEX IF NOT EXISTS ix_pipeline_sql_step_pipeline ON portal.pipeline_sql_step (pipeline_id, step_order);

CREATE TABLE IF NOT EXISTS portal.sql_step_version (
    step_id        text NOT NULL REFERENCES portal.pipeline_sql_step (step_id) ON DELETE CASCADE,
    position       integer NOT NULL,                -- 0 = the most recent earlier version
    version        integer,
    sql_text       text,
    params         json,
    output_schema  text,
    output_table   text,
    output_mode    text,
    unique_key     text[],
    saved_at       timestamptz,
    saved_by       text,
    extra_fields   jsonb,
    PRIMARY KEY (step_id, position)
);

-- ---------------------------------------------------------------- runs and logs
CREATE TABLE IF NOT EXISTS portal.run (
    run_id                text PRIMARY KEY,
    pipeline_id           text NOT NULL,            -- no link: run history stays when a pipeline is deleted
    pipeline_name         text,
    pipeline_version      integer,
    client_id             text,
    status                text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    trigger_type          text CHECK (trigger_type IN ('manual', 'schedule', 'transform')),
    phase                 text,
    runner_kind           text,
    uses_portal_config    boolean,
    script_path           text,
    started_by            text,
    started_at            timestamptz,
    finished_at           timestamptz,
    duration_ms           bigint,
    extract_duration_ms   bigint,
    rows_loaded           bigint,
    progress              integer,
    simulated             boolean,
    params                json,
    load_info             json,                     -- incremental runs: mode, reason, watermark, changed documents
    error_code            text,
    error_message         text,
    error_hint            text,
    extra_fields          jsonb,
    seq                   bigint GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX IF NOT EXISTS ix_run_pipeline ON portal.run (pipeline_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_run_started  ON portal.run (started_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS ux_run_one_active ON portal.run (pipeline_id) WHERE status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS portal.run_table (
    run_id          text NOT NULL REFERENCES portal.run (run_id) ON DELETE CASCADE,
    position        integer NOT NULL,
    sap_table       text,
    target_table    text,
    status          text,
    rows_extracted  bigint,
    rows_loaded     bigint,
    duration_ms     bigint,
    error           text,
    extra_fields    jsonb,
    PRIMARY KEY (run_id, position)
);

CREATE TABLE IF NOT EXISTS portal.run_sql_step (
    run_id        text NOT NULL REFERENCES portal.run (run_id) ON DELETE CASCADE,
    position      integer NOT NULL,
    step_id       text,
    step_name     text,
    output        text,
    output_mode   text,
    status        text,
    rows_written  bigint,
    duration_ms   bigint,
    error         text,
    extra_fields  jsonb,
    PRIMARY KEY (run_id, position)
);

CREATE TABLE IF NOT EXISTS portal.run_log (
    log_id         text PRIMARY KEY,
    run_id         text NOT NULL REFERENCES portal.run (run_id) ON DELETE CASCADE,
    pipeline_id    text,
    pipeline_name  text,
    logged_at      timestamptz,
    level          text,
    sap_table      text,
    message        text,
    extra_fields   jsonb,
    seq            bigint GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX IF NOT EXISTS ix_run_log_run ON portal.run_log (run_id, seq);
CREATE UNIQUE INDEX IF NOT EXISTS ux_run_log_seq ON portal.run_log (seq);

-- ---------------------------------------------------------------- users, sessions, activity, settings
CREATE TABLE IF NOT EXISTS portal.app_user (
    user_id               text PRIMARY KEY,
    user_name             text NOT NULL UNIQUE,
    display_name          text,
    email                 text,
    role                  text NOT NULL CHECK (role IN ('admin', 'superuser', 'user')),
    can_create            boolean,
    can_alter             boolean,
    can_delete            boolean,
    can_execute           boolean,
    is_active             boolean,
    must_change_password  boolean,
    password_hash         text NOT NULL CHECK (password_hash LIKE '%$%'),    -- never a plain password
    last_login_at         timestamptz,
    last_login_ip         text,
    created_at            timestamptz,
    updated_at            timestamptz,
    extra_fields          jsonb,
    seq                   bigint GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE IF NOT EXISTS portal.app_session (
    token_hash    text PRIMARY KEY,                 -- SHA-256 of the cookie, never the cookie
    user_id       text NOT NULL REFERENCES portal.app_user (user_id) ON DELETE CASCADE,
    created_at    timestamptz,
    expires_at    timestamptz NOT NULL,
    last_seen_at  timestamptz,
    ip            text,
    user_agent    text,
    extra_fields  jsonb,
    seq           bigint GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE IF NOT EXISTS portal.activity_log (
    activity_id   text PRIMARY KEY,
    logged_at     timestamptz,
    action        text NOT NULL,
    outcome       text,
    user_id       text,                             -- no link: the history outlives the account
    user_name     text,
    display_name  text,
    ip            text,
    user_agent    text,
    entity_type   text,
    entity_id     text,
    entity_name   text,
    details       json,
    extra_fields  jsonb,
    seq           bigint GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX IF NOT EXISTS ix_activity_log_time ON portal.activity_log (logged_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS ux_activity_log_seq ON portal.activity_log (seq);

-- scheduler settings, state and events, alert settings, start-up markers
CREATE TABLE IF NOT EXISTS portal.app_setting (
    setting_key    text PRIMARY KEY,
    setting_value  json,
    updated_at     timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- rules enforced by the database
CREATE OR REPLACE FUNCTION portal.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is history: % is not allowed', TG_TABLE_NAME, TG_OP USING ERRCODE = 'restrict_violation';
END $$;

DROP TRIGGER IF EXISTS trg_pipeline_version_history ON portal.pipeline_version;
CREATE TRIGGER trg_pipeline_version_history BEFORE UPDATE ON portal.pipeline_version
    FOR EACH ROW EXECUTE FUNCTION portal.refuse_change();       -- deleted only together with the pipeline
DROP TRIGGER IF EXISTS trg_activity_log_history ON portal.activity_log;
CREATE TRIGGER trg_activity_log_history BEFORE UPDATE OR DELETE ON portal.activity_log
    FOR EACH ROW EXECUTE FUNCTION portal.refuse_change();

-- BEFORE the statement, so writers of one collection queue up before they take their seq numbers.
CREATE OR REPLACE FUNCTION portal.raise_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO portal.store_version AS v (collection, version, rewrite_version) VALUES (TG_ARGV[0], 1, 1)
    ON CONFLICT (collection) DO UPDATE
        SET version = v.version + 1,
            rewrite_version = v.rewrite_version + CASE WHEN TG_OP = 'INSERT' AND TG_ARGV[1] = 'record' THEN 0 ELSE 1 END;
    RETURN NULL;
END $$;

DO $$
DECLARE
    x text[];
BEGIN
    FOREACH x SLICE 1 IN ARRAY ARRAY[
        ['client', 'clients', 'record'], ['sap_connection', 'sapConnections', 'record'],
        ['pg_connection', 'pgConnections', 'record'], ['pipeline', 'pipelines', 'record'],
        ['pipeline_table', 'pipelines', 'part'], ['pipeline_table_column', 'pipelines', 'part'],
        ['pipeline_version', 'pipelineVersions', 'record'], ['sql_template', 'sqlTemplates', 'record'],
        ['pipeline_sql_step', 'transformations', 'record'], ['sql_step_version', 'transformations', 'part'],
        ['run', 'executions', 'record'], ['run_table', 'executions', 'part'], ['run_sql_step', 'executions', 'part'],
        ['run_log', 'logs', 'record'], ['app_user', 'users', 'record'], ['app_session', 'sessions', 'record'],
        ['activity_log', 'activity', 'record'], ['app_setting', 'meta', 'record']]
    LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS trg_store_version ON portal.%I', x[1]);
        EXECUTE format('CREATE TRIGGER trg_store_version BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON portal.%I '
                       'FOR EACH STATEMENT EXECUTE FUNCTION portal.raise_version(%L, %L)', x[1], x[2], x[3]);
    END LOOP;
END $$;

-- ---------------------------------------------------------------- views for reading in SQL / BI
CREATE OR REPLACE VIEW portal.v_pipeline_overview AS
SELECT p.pipeline_id, c.client_name, p.pipeline_name, p.tcode, p.module, p.status, p.version,
       s.connection_name AS sap_connection, p.source_system, t.connection_name AS target_connection, p.target_schema,
       (SELECT count(*) FROM portal.pipeline_table x WHERE x.pipeline_id = p.pipeline_id)    AS sap_tables,
       (SELECT count(*) FROM portal.pipeline_sql_step x WHERE x.pipeline_id = p.pipeline_id) AS sql_steps,
       p.schedule_frequency, p.schedule_time, p.schedule_paused, p.load_mode,
       r.run_id AS last_run_id, r.status AS last_run_status, r.started_at AS last_run_at, r.rows_loaded AS last_run_rows
FROM portal.pipeline p
JOIN portal.client c USING (client_id)
LEFT JOIN portal.sap_connection s ON s.connection_id = p.source_connection_id
LEFT JOIN portal.pg_connection t  ON t.connection_id = p.target_connection_id
LEFT JOIN LATERAL (SELECT * FROM portal.run r WHERE r.pipeline_id = p.pipeline_id
                   ORDER BY r.started_at DESC, r.seq DESC LIMIT 1) r ON true;

CREATE OR REPLACE VIEW portal.v_pipeline_column AS
SELECT p.pipeline_id, p.pipeline_name, p.tcode, p.source_system, t.sap_table, c.column_name, c.column_position,
       t.target_table
FROM portal.pipeline p
JOIN portal.pipeline_table t USING (pipeline_id)
JOIN portal.pipeline_table_column c ON c.pipeline_id = t.pipeline_id AND c.table_position = t.position;

INSERT INTO portal.store_version (collection)
SELECT unnest(ARRAY['clients', 'sapConnections', 'pgConnections', 'pipelines', 'pipelineVersions', 'executions', 'logs',
                    'users', 'sessions', 'activity', 'sqlTemplates', 'transformations', 'meta'])
ON CONFLICT DO NOTHING;

INSERT INTO portal.schema_info (version) VALUES (2) ON CONFLICT DO NOTHING;
COMMIT;
