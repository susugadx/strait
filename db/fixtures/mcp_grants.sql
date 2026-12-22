-- 明示的に接続別の許可を試す使い捨て DB 専用。通常の移行・架空例には含めない。
BEGIN;
SET LOCAL search_path = pg_catalog, strait_lab, pg_temp;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;

-- 発行時の仕事と主体を固定する。撤回済みの ID を再発行しないために行を残す。
CREATE TABLE strait_lab.mcp_issuances (
    issuance uuid PRIMARY KEY DEFAULT gen_random_uuid()
        CHECK (issuance <> '00000000-0000-0000-0000-000000000000'),
    issuance_no bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    grant_id bigint REFERENCES strait.work_grants(grant_id) ON DELETE SET NULL,
    can_save boolean NOT NULL DEFAULT false,
    can_record_contact boolean NOT NULL DEFAULT false,
    actor_id uuid NOT NULL,
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL,
    work_id uuid NOT NULL
);
REVOKE ALL ON strait_lab.mcp_issuances FROM PUBLIC, strait_app;

CREATE FUNCTION strait_lab.guard_mcp_issuance() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT actor_id, business_id, purpose, work_id
        INTO NEW.actor_id, NEW.business_id, NEW.purpose, NEW.work_id
        FROM strait.work_grants
        WHERE grant_id = NEW.grant_id AND entry = 'mcp' AND operation = 'read_work'
          AND purpose IN ('sales', 'acquisition', 'client_operations')
          AND (NOT NEW.can_record_contact OR purpose = 'sales')
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'MCP read grant required' USING ERRCODE = '23514';
        END IF;
    ELSIF (NEW.issuance, NEW.issuance_no, NEW.actor_id, NEW.business_id, NEW.purpose, NEW.work_id)
          IS DISTINCT FROM
          (OLD.issuance, OLD.issuance_no, OLD.actor_id, OLD.business_id, OLD.purpose, OLD.work_id)
       OR (NEW.grant_id IS NOT NULL AND NEW.grant_id IS DISTINCT FROM OLD.grant_id)
       OR (NEW.can_save AND NOT OLD.can_save)
       OR (NEW.can_record_contact AND NOT OLD.can_record_contact) THEN
        RAISE EXCEPTION 'new issuance required' USING ERRCODE = '23514';
    END IF;
    IF NEW.grant_id IS NULL THEN
        NEW.can_save := false;
        NEW.can_record_contact := false;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION strait_lab.guard_mcp_issuance() FROM PUBLIC;
CREATE TRIGGER guard_mcp_issuance BEFORE INSERT OR UPDATE ON strait_lab.mcp_issuances
    FOR EACH ROW EXECUTE FUNCTION strait_lab.guard_mcp_issuance();
CREATE TRIGGER keep_mcp_issuance BEFORE DELETE OR TRUNCATE ON strait_lab.mcp_issuances
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();

-- 閲覧許諾の番号とは別に、接続を選ぶ UUID を含まない発行番号を成功時だけ記録する。
ALTER TABLE strait.access_audit ADD COLUMN mcp_issuance_no bigint
    REFERENCES strait_lab.mcp_issuances(issuance_no);

-- 失敗行を除外する前に最新の判定を決める。以前の設定だけを戻しても再利用できない。
CREATE FUNCTION strait_lab.latest_access() RETURNS SETOF strait.access_audit
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT a.* FROM (
        SELECT * FROM strait.access_audit
        WHERE transaction_id = pg_current_xact_id_if_assigned()
        ORDER BY access_id DESC LIMIT 1
    ) a WHERE a.access_id::text = current_setting('strait.access_id', true)
$$;
REVOKE ALL ON FUNCTION strait_lab.latest_access() FROM PUBLIC;

-- begin_mcp が共有ロックした閲覧許諾と発行行を使う。同じ親の別接続では代用できない。
CREATE OR REPLACE FUNCTION strait_lab.mcp_contact_allowed(read_id bigint) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM strait_lab.latest_access() a
        JOIN strait_lab.mcp_issuances i ON i.issuance_no = a.mcp_issuance_no AND i.grant_id = a.grant_id
        WHERE a.grant_id = read_id AND a.entry = 'mcp' AND a.operation = 'read_work'
          AND i.can_record_contact
    )
$$;

CREATE FUNCTION strait_lab.begin_mcp(
    p_issuance uuid, p_actor_id uuid, p_business_id uuid, p_purpose text,
    p_work_id uuid, p_operation text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    read_id bigint;
    matched_no bigint;
    decision_id bigint;
BEGIN
    -- 閲覧許諾の削除と同じく親の許諾、接続の順でロックする。
    SELECT grant_id INTO read_id FROM strait.work_grants
    WHERE actor_id = p_actor_id AND business_id = p_business_id
      AND purpose = p_purpose AND work_id = p_work_id
      AND entry = 'mcp' AND operation = 'read_work'
      AND current_setting('transaction_isolation') = 'read committed'
    FOR SHARE;
    IF FOUND THEN
        SELECT issuance_no INTO matched_no FROM strait_lab.mcp_issuances i
        WHERE issuance = p_issuance AND grant_id = read_id
          AND actor_id = p_actor_id AND business_id = p_business_id
          AND purpose = p_purpose AND work_id = p_work_id
          AND (p_operation = 'read_work' OR (p_operation = 'save_draft' AND can_save AND EXISTS (
              SELECT FROM strait_lab.latest_access() a
              WHERE a.entry = 'mcp' AND a.operation = 'read_work'
                AND a.grant_id = read_id AND a.mcp_issuance_no = i.issuance_no
          )))
        FOR SHARE;
    END IF;

    INSERT INTO strait.access_audit
        (actor_id, business_id, purpose, work_id, entry, operation, grant_id, mcp_issuance_no)
    VALUES (p_actor_id, p_business_id,
        CASE WHEN p_purpose IN ('sales', 'acquisition', 'client_operations', 'exploration')
            THEN p_purpose END,
        p_work_id, 'mcp',
        CASE WHEN p_operation IN ('read_work', 'save_draft', 'request_research',
            'external_send', 'cross_business_aggregate', 'shared_training') THEN p_operation END,
        CASE WHEN matched_no IS NOT NULL THEN read_id END, matched_no)
    RETURNING access_id INTO decision_id;
    PERFORM set_config('strait.access_id', decision_id::text, true);
    RETURN matched_no IS NOT NULL;
END;
$$;
REVOKE ALL ON FUNCTION strait_lab.begin_mcp(uuid, uuid, uuid, text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.begin_mcp(uuid, uuid, uuid, text, uuid, text) TO strait_app;

-- 0002 の最新判定を保ち、専用入口の成功だけ同じ発行番号と閲覧許諾に照合する。
-- 既存の RLS、主体判定、受付済み要求の確認で同じ操作を返す。
CREATE OR REPLACE FUNCTION strait.current_grant() RETURNS SETOF strait.work_grants
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT g.actor_id, g.business_id, g.purpose, g.work_id, g.entry, a.operation, g.grant_id
    FROM strait_lab.latest_access() a
    JOIN strait.work_grants g USING (grant_id, actor_id, business_id, purpose, work_id, entry)
    WHERE (
        (a.mcp_issuance_no IS NULL AND a.operation = g.operation)
        OR (g.entry = 'mcp' AND g.operation = 'read_work' AND EXISTS (
            SELECT FROM strait_lab.mcp_issuances i
            WHERE i.issuance_no = a.mcp_issuance_no AND i.grant_id = g.grant_id
              AND (a.operation = 'read_work' OR (a.operation = 'save_draft' AND i.can_save))
        ))
      )
$$;
COMMIT;
