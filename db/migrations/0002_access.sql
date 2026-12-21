BEGIN;

-- 既存の同名ロールを流用しない。ログインと移行権限は別に管理する。
CREATE ROLE strait_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
    NOREPLICATION NOBYPASSRLS;
SET LOCAL search_path = pg_catalog, strait, pg_temp;
GRANT USAGE ON SCHEMA strait TO strait_app;

CREATE TABLE strait.work_grants (
    actor_id uuid NOT NULL CHECK (actor_id <> '00000000-0000-0000-0000-000000000000'),
    business_id uuid NOT NULL CHECK (business_id <> '00000000-0000-0000-0000-000000000000'),
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL CHECK (work_id <> '00000000-0000-0000-0000-000000000000'),
    entry text NOT NULL CHECK (entry IN ('web', 'mcp', 'worker')),
    operation text NOT NULL CHECK (operation IN ('read_work', 'save_draft', 'request_research')),
    grant_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    PRIMARY KEY (actor_id, business_id, purpose, work_id, entry, operation),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES works,
    CHECK (entry <> 'mcp' OR operation = 'read_work')
);

-- 撤回後も当時の認可判断を残す。任意の入力本文やエラー内容は保持しない。
CREATE TABLE strait.access_audit (
    access_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id uuid,
    business_id uuid,
    purpose work_purpose,
    work_id uuid,
    entry text,
    operation text,
    grant_id bigint,
    allowed boolean GENERATED ALWAYS AS (grant_id IS NOT NULL) STORED
);
CREATE INDEX access_by_transaction ON access_audit (transaction_id, access_id DESC);
CREATE TRIGGER access_audit_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON access_audit
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();

CREATE FUNCTION strait.begin_access(
    p_actor_id uuid, p_business_id uuid, p_purpose text, p_work_id uuid,
    p_entry text, p_operation text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait, pg_temp AS $$
DECLARE
    matched_id bigint;
    decision_id bigint;
BEGIN
    -- 許可の確定から業務処理のコミットまで、撤回と直列化する。
    SELECT grant_id INTO matched_id FROM work_grants
        WHERE actor_id = p_actor_id AND business_id = p_business_id
          AND purpose = p_purpose AND work_id = p_work_id
          AND entry = p_entry AND operation = p_operation
          AND current_setting('transaction_isolation') = 'read committed'
        FOR SHARE;

    INSERT INTO access_audit (actor_id, business_id, purpose, work_id, entry, operation, grant_id)
    VALUES (p_actor_id, p_business_id,
        CASE WHEN p_purpose IN ('sales', 'acquisition', 'client_operations', 'exploration')
            THEN p_purpose END,
        p_work_id,
        CASE WHEN p_entry IN ('web', 'mcp', 'worker') THEN p_entry END,
        CASE WHEN p_operation IN ('read_work', 'save_draft', 'request_research',
            'external_send', 'cross_business_aggregate', 'shared_training') THEN p_operation END,
        matched_id) RETURNING access_id INTO decision_id;
    -- 復元された別クラスタの同一取引番号だけで認可しない。
    PERFORM set_config('strait.access_id', decision_id::text, true);
    RETURN matched_id IS NOT NULL;
END;
$$;

-- 最新行を選んでから照合する。拒否後に過去の成功へ戻らない。
CREATE FUNCTION strait.current_grant() RETURNS SETOF strait.work_grants
LANGUAGE sql STABLE SET search_path = pg_catalog, strait, pg_temp AS $$
    SELECT g.* FROM (
        SELECT * FROM access_audit
        WHERE transaction_id = pg_current_xact_id_if_assigned()
        ORDER BY access_id DESC LIMIT 1
    ) a JOIN work_grants g USING (grant_id, actor_id, business_id, purpose, work_id, entry, operation)
    WHERE a.access_id::text = current_setting('strait.access_id', true)
$$;

CREATE FUNCTION strait.current_actor_id() RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, strait, pg_temp AS $$
    SELECT actor_id FROM current_grant()
$$;

CREATE FUNCTION strait.has_access(
    p_business_id uuid, p_purpose text, p_work_id uuid, p_operation text
) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, strait, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM current_grant()
        WHERE business_id = p_business_id AND purpose = p_purpose
          AND work_id = p_work_id AND operation = p_operation
    )
$$;

REVOKE ALL ON FUNCTION strait.current_grant(),
    strait.begin_access(uuid, uuid, text, uuid, text, text),
    strait.current_actor_id(), strait.has_access(uuid, text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait.begin_access(uuid, uuid, text, uuid, text, text),
    strait.current_actor_id(), strait.has_access(uuid, text, uuid, text) TO strait_app;

-- 仕事単位の表には同じ判定を適用する。新しい表に自動では権限を与えない。
DO $$
DECLARE
    relation_name text;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY[
        'works', 'work_runs', 'work_candidates', 'work_company_links', 'work_sites',
        'run_sources', 'artifacts', 'artifact_revisions', 'artifact_sources',
        'decisions', 'implementations', 'outcomes', 'artifact_outcomes'
    ] LOOP
        EXECUTE format('ALTER TABLE strait.%I ENABLE ROW LEVEL SECURITY', relation_name);
        EXECUTE format('CREATE POLICY read_work ON strait.%I FOR SELECT TO strait_app
            USING (strait.has_access(business_id, purpose, work_id, ''read_work''))', relation_name);
        EXECUTE format('GRANT SELECT ON strait.%I TO strait_app', relation_name);
    END LOOP;
END;
$$;

-- 共通識別子からの全社検索は不可。事業属性は閲覧可能な仕事との関係から絞る。
ALTER TABLE companies ENABLE ROW LEVEL SECURITY;
ALTER TABLE businesses ENABLE ROW LEVEL SECURITY;
ALTER TABLE business_companies ENABLE ROW LEVEL SECURITY;
ALTER TABLE business_sites ENABLE ROW LEVEL SECURITY;
ALTER TABLE sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE source_revisions ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON businesses, business_companies, business_sites, sources, source_revisions TO strait_app;
-- security_invoker ビューを通しても、呼出側が読める観測だけに絞る。
GRANT SELECT ON current_outcomes TO strait_app;

CREATE POLICY read_business ON businesses FOR SELECT TO strait_app USING (
    EXISTS (SELECT FROM works w WHERE w.business_id = businesses.business_id)
);
CREATE POLICY read_company ON business_companies FOR SELECT TO strait_app USING (
    EXISTS (SELECT FROM work_company_links l
        WHERE l.business_id = business_companies.business_id
          AND l.company_id = business_companies.company_id AND l.company_role = business_companies.role)
);
CREATE POLICY read_site ON business_sites FOR SELECT TO strait_app USING (
    EXISTS (SELECT FROM work_sites w
        WHERE w.business_id = business_sites.business_id AND w.site_id = business_sites.site_id)
);
CREATE POLICY read_source ON sources FOR SELECT TO strait_app USING (
    EXISTS (SELECT FROM run_sources r
        WHERE r.business_id = sources.business_id AND r.purpose = sources.purpose
          AND r.source_id = sources.source_id)
);
CREATE POLICY read_source_revision ON source_revisions FOR SELECT TO strait_app USING (
    EXISTS (SELECT FROM run_sources r
        WHERE r.business_id = source_revisions.business_id AND r.purpose = source_revisions.purpose
          AND r.source_id = source_revisions.source_id AND r.source_revision = source_revisions.revision)
);

GRANT INSERT ON artifacts, artifact_revisions, artifact_sources TO strait_app;
CREATE POLICY save_draft ON artifacts FOR INSERT TO strait_app
    WITH CHECK (strait.has_access(business_id, purpose, work_id, 'save_draft'));
CREATE POLICY save_draft ON artifact_revisions FOR INSERT TO strait_app
    WITH CHECK (strait.has_access(business_id, purpose, work_id, 'save_draft'));
CREATE POLICY save_draft ON artifact_sources FOR INSERT TO strait_app
    WITH CHECK (strait.has_access(business_id, purpose, work_id, 'save_draft'));
-- 追加調査は後続処理と一緒に確定するため、work_runs への直接追加は許可しない。

COMMIT;
