-- 使い捨てクラスタ用。通常の移行には含めない。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
CREATE ROLE strait_local LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
GRANT strait_app TO strait_local;
CREATE SCHEMA strait_lab;
REVOKE ALL ON SCHEMA strait_lab FROM PUBLIC;
GRANT USAGE ON SCHEMA strait_lab TO strait_app;
CREATE TABLE strait_lab.imports (run_id uuid PRIMARY KEY, packet jsonb NOT NULL);

-- 閲覧を撤回してから再許可した場合、以前の追記許可は失効したまま。
CREATE TABLE strait_lab.record_grants (
    grant_id bigint PRIMARY KEY REFERENCES strait.work_grants(grant_id) ON DELETE CASCADE
);

CREATE TABLE strait_lab.contact_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_id uuid NOT NULL,
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL CHECK (purpose='sales'),
    work_id uuid NOT NULL,
    request_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    revision integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('contacted','no_reply','replied','lost')),
    note text NOT NULL CHECK (char_length(note) <= 2000),
    recorded_at strait.recorded_time NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (business_id, actor_id, request_id),
    FOREIGN KEY (business_id, purpose, work_id, artifact_id, revision)
        REFERENCES strait.artifact_revisions
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON strait_lab.contact_events
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER reserve_result AFTER INSERT ON strait_lab.contact_events
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('record_contact');

ALTER TABLE strait_lab.contact_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_sales ON strait_lab.contact_events FOR SELECT TO strait_app
    USING (strait.has_access(business_id,purpose,work_id,'read_work'));
GRANT SELECT ON strait_lab.contact_events TO strait_app;

-- 接続別の許可を導入した試験だけがこの判定を置き換える。
CREATE FUNCTION strait_lab.mcp_contact_allowed(read_id bigint) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT false
$$;
REVOKE ALL ON FUNCTION strait_lab.mcp_contact_allowed(bigint) FROM PUBLIC;

-- 呼出元から主体や事業を受け取らない。閲覧の許諾と専用の追記許諾をともに保持する。
CREATE FUNCTION strait_lab.record_contact(req uuid, recipient uuid, ver integer, action text, memo text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,strait_lab,pg_temp AS $$
DECLARE
    g strait.work_grants;
    prev contact_events;
    last_kind text;
    inserted bigint;
BEGIN
    SELECT * INTO g FROM strait.current_grant()
        WHERE entry IN ('web','mcp') AND operation='read_work' AND purpose='sales';
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF g.entry='web' THEN
        PERFORM 1 FROM record_grants WHERE grant_id=g.grant_id FOR SHARE;
        IF NOT FOUND THEN RETURN NULL; END IF;
    ELSIF NOT mcp_contact_allowed(g.grant_id) THEN
        RETURN NULL;
    END IF;
    IF EXISTS (SELECT FROM strait_jobs.request_keys k
        WHERE (k.business_id,k.actor_id,k.request_id)=(g.business_id,g.actor_id,req))
        AND NOT EXISTS (SELECT FROM contact_events c
            WHERE (c.business_id,c.actor_id,c.request_id,c.work_id,c.artifact_id,c.revision)
                =(g.business_id,g.actor_id,req,g.work_id,recipient,ver)) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
    END IF;
    -- 版ごとの接触履歴を直列化し、待機後の行で状態と再送を確認する。
    PERFORM 1 FROM strait.artifact_revisions r
        JOIN strait.artifacts a USING (business_id,purpose,work_id,artifact_id)
        WHERE (r.business_id,r.purpose,r.work_id,r.artifact_id,r.revision)
            =(g.business_id,g.purpose,g.work_id,recipient,ver) AND a.kind='proposal'
        FOR NO KEY UPDATE OF r;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO prev FROM contact_events
        WHERE (business_id,actor_id,request_id)=(g.business_id,g.actor_id,req);
    IF FOUND THEN
        IF (prev.work_id,prev.artifact_id,prev.revision,prev.kind,prev.note)
            IS DISTINCT FROM (g.work_id,recipient,ver,action,memo) THEN
            RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
        END IF;
        RETURN prev.event_id;
    END IF;
    SELECT kind INTO last_kind FROM contact_events
        WHERE (business_id,purpose,work_id,artifact_id,revision)
            =(g.business_id,g.purpose,g.work_id,recipient,ver)
        ORDER BY event_id DESC LIMIT 1;
    IF (last_kind IS NULL AND action<>'contacted')
        OR (last_kind IS NOT NULL AND action='contacted')
        OR last_kind='lost' OR (last_kind='replied' AND action='no_reply') THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
    END IF;
    INSERT INTO contact_events(actor_id,business_id,purpose,work_id,request_id,artifact_id,revision,kind,note)
        VALUES (g.actor_id,g.business_id,g.purpose,g.work_id,req,recipient,ver,action,memo)
        RETURNING event_id INTO inserted;
    RETURN inserted;
END;
$$;
REVOKE ALL ON FUNCTION strait_lab.record_contact(uuid,uuid,integer,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.record_contact(uuid,uuid,integer,text,text) TO strait_app;
COMMIT;
