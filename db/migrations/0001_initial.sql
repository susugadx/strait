BEGIN;

CREATE SCHEMA strait;
SET LOCAL search_path = strait, pg_catalog;

CREATE DOMAIN work_purpose AS text
    CHECK (VALUE IN ('sales', 'acquisition', 'client_operations', 'exploration'));

CREATE DOMAIN utc_offset AS text
    CHECK (VALUE <> '-00:00' AND VALUE ~ '^[+-]((0[0-9]|1[0-3]):[0-5][0-9]|14:00)$');

CREATE DOMAIN recorded_time AS timestamptz CHECK (isfinite(VALUE));

CREATE TABLE businesses (
    business_id uuid PRIMARY KEY,
    name text NOT NULL CHECK (btrim(name) <> '')
);

-- 共通で保持するのは明示的に選ばれた企業識別子だけ。
CREATE TABLE companies (
    company_id uuid PRIMARY KEY
);

CREATE TABLE business_companies (
    business_id uuid NOT NULL REFERENCES businesses,
    company_id uuid NOT NULL REFERENCES companies,
    role text NOT NULL CHECK (role IN ('owner', 'prospect', 'client', 'competitor', 'partner', 'other')),
    display_name text NOT NULL CHECK (btrim(display_name) <> ''),
    PRIMARY KEY (business_id, company_id, role)
);

CREATE TABLE business_sites (
    business_id uuid NOT NULL REFERENCES businesses,
    site_id uuid NOT NULL,
    locator text NOT NULL CHECK (btrim(locator) <> ''),
    company_id uuid,
    company_role text,
    PRIMARY KEY (business_id, site_id),
    FOREIGN KEY (business_id, company_id, company_role) REFERENCES business_companies,
    CHECK ((company_id IS NULL) = (company_role IS NULL))
);

CREATE TABLE works (
    business_id uuid NOT NULL REFERENCES businesses,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    objective text NOT NULL CHECK (btrim(objective) <> ''),
    created_at recorded_time NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, purpose, work_id)
);

CREATE TABLE work_runs (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    run_id uuid NOT NULL,
    request_id uuid NOT NULL,
    recorded_at recorded_time NOT NULL DEFAULT now(),
    input jsonb NOT NULL CHECK (jsonb_typeof(input) = 'object'),
    is_measurement boolean NOT NULL DEFAULT false,
    PRIMARY KEY (business_id, purpose, work_id, run_id),
    UNIQUE (business_id, purpose, work_id, run_id, is_measurement),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES works
);

CREATE TABLE work_candidates (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    run_id uuid NOT NULL,
    display_name text NOT NULL CHECK (btrim(display_name) <> ''),
    region text,
    industry text,
    PRIMARY KEY (business_id, purpose, work_id, candidate_id),
    FOREIGN KEY (business_id, purpose, work_id, run_id) REFERENCES work_runs
);

-- 候補はこの表に明示的に記録されるまで紐付け保留。
CREATE TABLE work_company_links (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    link_id uuid NOT NULL,
    candidate_id uuid,
    company_id uuid NOT NULL,
    company_role text NOT NULL,
    linked_at recorded_time NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, purpose, work_id, link_id),
    UNIQUE (business_id, purpose, work_id, candidate_id),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES works,
    FOREIGN KEY (business_id, purpose, work_id, candidate_id) REFERENCES work_candidates,
    FOREIGN KEY (business_id, company_id, company_role) REFERENCES business_companies
);

CREATE TABLE work_sites (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    site_id uuid NOT NULL,
    PRIMARY KEY (business_id, purpose, work_id, site_id),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES works,
    FOREIGN KEY (business_id, site_id) REFERENCES business_sites
);

CREATE TABLE sources (
    business_id uuid NOT NULL REFERENCES businesses,
    purpose work_purpose NOT NULL,
    source_id uuid NOT NULL,
    PRIMARY KEY (business_id, purpose, source_id)
);

CREATE TABLE source_revisions (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    source_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    previous_revision integer GENERATED ALWAYS AS (CASE WHEN revision > 1 THEN revision - 1 END) STORED,
    locator text NOT NULL CHECK (btrim(locator) <> ''),
    published_at recorded_time,
    retrieved_at recorded_time NOT NULL,
    period_start recorded_time,
    period_end recorded_time,
    time_zone utc_offset,
    usage_terms text NOT NULL CHECK (btrim(usage_terms) <> ''),
    content jsonb NOT NULL,
    PRIMARY KEY (business_id, purpose, source_id, revision),
    FOREIGN KEY (business_id, purpose, source_id) REFERENCES sources,
    FOREIGN KEY (business_id, purpose, source_id, previous_revision) REFERENCES source_revisions,
    CHECK (
        (period_start IS NULL AND period_end IS NULL AND time_zone IS NULL)
        OR
        (period_start IS NOT NULL AND period_end IS NOT NULL AND time_zone IS NOT NULL AND period_start < period_end)
    )
);

CREATE TABLE run_sources (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    run_id uuid NOT NULL,
    source_id uuid NOT NULL,
    source_revision integer NOT NULL,
    PRIMARY KEY (business_id, purpose, work_id, run_id, source_id, source_revision),
    FOREIGN KEY (business_id, purpose, work_id, run_id) REFERENCES work_runs,
    FOREIGN KEY (business_id, purpose, source_id, source_revision) REFERENCES source_revisions
);

CREATE TABLE artifacts (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    kind text NOT NULL CHECK (btrim(kind) <> ''),
    PRIMARY KEY (business_id, purpose, work_id, artifact_id),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES works
);

CREATE TABLE artifact_revisions (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    previous_revision integer GENERATED ALWAYS AS (CASE WHEN revision > 1 THEN revision - 1 END) STORED,
    run_id uuid NOT NULL,
    content jsonb NOT NULL,
    saved_at recorded_time NOT NULL DEFAULT now(),
    is_measurement boolean GENERATED ALWAYS AS (false) STORED,
    PRIMARY KEY (business_id, purpose, work_id, artifact_id, revision),
    UNIQUE (business_id, purpose, work_id, artifact_id, revision, run_id),
    FOREIGN KEY (business_id, purpose, work_id, artifact_id) REFERENCES artifacts,
    FOREIGN KEY (business_id, purpose, work_id, artifact_id, previous_revision) REFERENCES artifact_revisions,
    FOREIGN KEY (business_id, purpose, work_id, run_id, is_measurement)
        REFERENCES work_runs (business_id, purpose, work_id, run_id, is_measurement)
);

CREATE TABLE artifact_sources (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    artifact_revision integer NOT NULL,
    run_id uuid NOT NULL,
    source_id uuid NOT NULL,
    source_revision integer NOT NULL,
    PRIMARY KEY (business_id, purpose, work_id, artifact_id, artifact_revision, source_id, source_revision),
    FOREIGN KEY (business_id, purpose, work_id, artifact_id, artifact_revision, run_id)
        REFERENCES artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id),
    FOREIGN KEY (business_id, purpose, work_id, run_id, source_id, source_revision) REFERENCES run_sources
);

CREATE TABLE decisions (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    artifact_revision integer NOT NULL,
    disposition text NOT NULL CHECK (disposition IN ('accepted', 'rejected', 'deferred')),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    decided_at recorded_time NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, purpose, work_id, decision_id),
    FOREIGN KEY (business_id, purpose, work_id, artifact_id, artifact_revision) REFERENCES artifact_revisions
);

CREATE TABLE implementations (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    implementation_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    performed_at recorded_time NOT NULL,
    description text NOT NULL CHECK (btrim(description) <> ''),
    PRIMARY KEY (business_id, purpose, work_id, implementation_id),
    FOREIGN KEY (business_id, purpose, work_id, decision_id) REFERENCES decisions
);

CREATE TABLE outcomes (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    outcome_id uuid NOT NULL,
    implementation_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('own_order', 'supported_business_result', 'other')),
    metric text NOT NULL CHECK (btrim(metric) <> ''),
    unit text NOT NULL CHECK (btrim(unit) <> ''),
    observation_status text NOT NULL CHECK (observation_status IN ('observed', 'not_collected', 'failed', 'missing')),
    finality text CHECK (finality IN ('provisional', 'final')),
    value numeric,
    period_start recorded_time NOT NULL,
    period_end recorded_time NOT NULL,
    time_zone utc_offset NOT NULL,
    observed_at recorded_time NOT NULL DEFAULT now(),
    measurement_run_id uuid,
    is_measurement boolean GENERATED ALWAYS AS (true) STORED,
    source_id uuid,
    source_revision integer,
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    previous_revision integer GENERATED ALWAYS AS (CASE WHEN revision > 1 THEN revision - 1 END) STORED,
    PRIMARY KEY (business_id, purpose, work_id, outcome_id, revision),
    UNIQUE (business_id, purpose, work_id, outcome_id, implementation_id, revision),
    FOREIGN KEY (business_id, purpose, work_id, outcome_id, implementation_id, previous_revision)
        REFERENCES outcomes (business_id, purpose, work_id, outcome_id, implementation_id, revision),
    FOREIGN KEY (business_id, purpose, work_id, implementation_id) REFERENCES implementations,
    FOREIGN KEY (business_id, purpose, work_id, measurement_run_id, source_id, source_revision)
        REFERENCES run_sources,
    FOREIGN KEY (business_id, purpose, work_id, measurement_run_id, is_measurement)
        REFERENCES work_runs (business_id, purpose, work_id, run_id, is_measurement),
    CHECK (
        (measurement_run_id IS NOT NULL AND source_id IS NOT NULL AND source_revision IS NOT NULL)
        OR
        (observation_status <> 'observed' AND measurement_run_id IS NULL
         AND source_id IS NULL AND source_revision IS NULL)
    ),
    CHECK (period_start < period_end),
    CHECK ((observation_status = 'observed') = (finality IS NOT NULL)),
    CHECK ((observation_status = 'observed') = (value IS NOT NULL)),
    CHECK (value NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))
);

-- 現在値を選んだ後で、業務ごとの期間や取得状態を絞る。
-- 集計が後で変わっても、提案で使った観測とその版をすべて復元する。
CREATE TABLE artifact_outcomes (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    artifact_revision integer NOT NULL,
    outcome_id uuid NOT NULL,
    outcome_revision integer NOT NULL,
    PRIMARY KEY (business_id, purpose, work_id, artifact_id, artifact_revision, outcome_id, outcome_revision),
    FOREIGN KEY (business_id, purpose, work_id, artifact_id, artifact_revision) REFERENCES artifact_revisions,
    FOREIGN KEY (business_id, purpose, work_id, outcome_id, outcome_revision) REFERENCES outcomes
);

CREATE VIEW current_outcomes WITH (security_invoker = true) AS
    SELECT DISTINCT ON (business_id, purpose, work_id, outcome_id) *
    FROM outcomes
    ORDER BY business_id, purpose, work_id, outcome_id, revision DESC;

CREATE FUNCTION reject_history_rewrite() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'History is append-only: %.%', TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = '55000';
END;
$$;

CREATE TRIGGER work_runs_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON work_runs
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER work_candidates_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON work_candidates
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER source_revisions_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON source_revisions
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER run_sources_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON run_sources
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER artifact_revisions_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON artifact_revisions
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER artifact_sources_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON artifact_sources
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER decisions_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON decisions
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER implementations_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON implementations
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER artifact_outcomes_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON artifact_outcomes
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER outcomes_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON outcomes
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();

COMMIT;
