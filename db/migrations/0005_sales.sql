BEGIN;
SET LOCAL search_path = pg_catalog, strait, pg_temp;

-- 操作ごとの再送は元の表で処理し、操作をまたぐ要求 ID の流用だけをここで防ぐ。
-- 既存ジョブの転記とトリガーの有効化の隙間に、新しい受付を入れない。
LOCK TABLE strait_jobs.outbox IN SHARE ROW EXCLUSIVE MODE;
CREATE TABLE strait_jobs.request_keys (
    business_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    request_id uuid NOT NULL,
    operation text NOT NULL,
    PRIMARY KEY (business_id, actor_id, request_id)
);
REVOKE ALL ON strait_jobs.request_keys FROM PUBLIC, strait_app;
INSERT INTO strait_jobs.request_keys
    SELECT business_id, actor_id, request_id, 'request_research' FROM strait_jobs.outbox;

CREATE FUNCTION strait.reserve_request() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO strait_jobs.request_keys VALUES (NEW.business_id, NEW.actor_id, NEW.request_id, TG_ARGV[0]);
    RETURN NULL;
EXCEPTION WHEN unique_violation THEN
    IF TG_ARGV[0] = 'request_research' THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
    END IF;
    RAISE;
END;
$$;
REVOKE ALL ON FUNCTION strait.reserve_request() FROM PUBLIC;
CREATE TRIGGER reserve_research AFTER INSERT ON strait_jobs.outbox
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('request_research');

-- 同じ本文を複写せず、追記専用の保存版から元の要求と結果を復元する。
CREATE TABLE strait.draft_receipts (
    business_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    request_id uuid NOT NULL CHECK (request_id <> '00000000-0000-0000-0000-000000000000'),
    purpose work_purpose NOT NULL CHECK (purpose = 'sales'),
    work_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    revision integer NOT NULL,
    PRIMARY KEY (business_id, actor_id, request_id),
    UNIQUE (business_id, purpose, work_id, artifact_id, revision),
    FOREIGN KEY (business_id, purpose, work_id, artifact_id, revision) REFERENCES artifact_revisions
);
CREATE TRIGGER reserve_draft AFTER INSERT ON draft_receipts
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('save_draft');
CREATE TRIGGER draft_receipts_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON draft_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();

ALTER TABLE draft_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_own_receipts ON draft_receipts FOR SELECT TO strait_app USING (
    actor_id = strait.current_actor_id() AND strait.has_access(business_id, purpose, work_id, 'read_work')
);
CREATE POLICY save_own_receipts ON draft_receipts FOR INSERT TO strait_app WITH CHECK (
    actor_id = strait.current_actor_id() AND strait.has_access(business_id, purpose, work_id, 'save_draft')
);
GRANT SELECT, INSERT ON draft_receipts TO strait_app;

-- 保存を許可された主体・事業での受付有無だけを確認する。
-- 他の仕事の内容、対象や操作名は返さない。同時実行時は引き続き一意制約で確定する。
CREATE FUNCTION strait.save_key_used(req uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM strait.current_grant() g
        JOIN strait_jobs.request_keys k USING (actor_id,business_id)
        WHERE g.operation='save_draft' AND k.request_id=req
    )
$$;
REVOKE ALL ON FUNCTION strait.save_key_used(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait.save_key_used(uuid) TO strait_app;

COMMIT;
