-- 架空の原稿・報告に対する手動の記録。通常の移行には含めない。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

-- 閲覧を継続したまま追記だけ再許可した場合も、古い要求の再送を区別する。
CREATE TABLE action_grants (
    grant_id bigint PRIMARY KEY REFERENCES strait.work_grants(grant_id) ON DELETE CASCADE,
    permission_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE
);

-- 表示の可否だけを返す。記録するときは改めて現在の両方の許可を照合する。
CREATE FUNCTION strait_lab.may_record_action() RETURNS boolean
LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,strait_lab,pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM strait.current_grant() g
        JOIN action_grants a USING (grant_id)
        WHERE g.entry='web' AND g.operation='read_work'
          AND g.purpose IN ('acquisition','client_operations')
    );
$$;
REVOKE ALL ON FUNCTION strait_lab.may_record_action() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.may_record_action() TO strait_app;

CREATE TABLE action_receipts (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL CHECK (purpose IN ('acquisition','client_operations')),
    work_id uuid NOT NULL,
    action_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    implementation_id uuid,
    review_at strait.recorded_time,
    actor_id uuid NOT NULL,
    request_id uuid NOT NULL,
    grant_id bigint NOT NULL,
    permission_id bigint NOT NULL,
    UNIQUE (business_id, actor_id, request_id),
    FOREIGN KEY (business_id, purpose, work_id, decision_id) REFERENCES strait.decisions,
    FOREIGN KEY (business_id, purpose, work_id, implementation_id) REFERENCES strait.implementations
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON action_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER reserve_action AFTER INSERT ON action_receipts
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('record_action');

ALTER TABLE action_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_actions ON action_receipts FOR SELECT TO strait_app
    USING (strait.has_access(business_id,purpose,work_id,'read_work'));
GRANT SELECT (event_id,business_id,purpose,work_id,action_id,decision_id,implementation_id,review_at)
    ON action_receipts TO strait_app;

-- 呼出側の行制限を使い、理由・実施日時・対象の版は当時の判断と実施から読む。
CREATE VIEW action_events WITH (security_invoker=true) AS
    SELECT r.event_id,r.business_id,r.purpose,r.work_id,r.action_id,
           d.artifact_id,d.artifact_revision AS revision,d.decision_id,d.disposition,
           d.reason AS note,d.decided_at::timestamptz AS recorded_at,
           i.implementation_id,i.performed_at::timestamptz AS performed_at,r.review_at::timestamptz AS review_at
    FROM action_receipts r
    JOIN strait.decisions d USING (business_id,purpose,work_id,decision_id)
    LEFT JOIN strait.implementations i
        ON (i.business_id,i.purpose,i.work_id,i.decision_id,i.implementation_id)
         = (r.business_id,r.purpose,r.work_id,r.decision_id,r.implementation_id);
GRANT SELECT ON action_events TO strait_app;

CREATE FUNCTION record_action(req uuid, artifact uuid, ver integer, action_id uuid,
                              disposition text, note text, performed_at timestamptz, review_at timestamptz)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g strait.work_grants;
    permission bigint;
    previous action_events;
    receipt bigint;
    decision uuid := gen_random_uuid();
    implementation uuid;
    recorded timestamptz;
    empty_id constant uuid := '00000000-0000-0000-0000-000000000000';
BEGIN
    SELECT * INTO g FROM strait.current_grant()
        WHERE entry='web' AND operation='read_work' AND purpose IN ('acquisition','client_operations');
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT permission_id INTO permission FROM action_grants WHERE grant_id=g.grant_id FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;

    -- 施策 ID は仕事単位。別の版を指定した同時要求も同じ行で待つ。
    PERFORM 1 FROM strait.works w
        WHERE (w.business_id,w.purpose,w.work_id)=(g.business_id,g.purpose,g.work_id)
        FOR NO KEY UPDATE OF w;
    IF NOT FOUND THEN RETURN NULL; END IF;

    -- 待ち合わせ後、現在の進捗より先に元の受付と照合する。
    SELECT e.event_id INTO receipt FROM action_receipts r JOIN action_events e USING (event_id)
        WHERE (r.business_id,r.actor_id,r.request_id,r.grant_id,r.permission_id)
              =(g.business_id,g.actor_id,req,g.grant_id,permission)
          AND (e.purpose,e.work_id,e.artifact_id,e.revision,e.action_id,e.disposition,
               e.note,e.performed_at,e.review_at)
              IS NOT DISTINCT FROM (g.purpose,g.work_id,artifact,ver,record_action.action_id,
                                    record_action.disposition,record_action.note,
                                    record_action.performed_at,record_action.review_at);
    IF receipt IS NULL AND EXISTS (SELECT FROM strait_jobs.request_keys k
               WHERE (k.business_id,k.actor_id,k.request_id)=(g.business_id,g.actor_id,req)) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
    END IF;

    -- 読取は仕事の原稿・報告を一括で復元する。未対応の観測引用が一つでもあれば、
    -- 新規の追記も元の受付の返却も止める。異なる仕事の履歴には依存しない。
    IF EXISTS (
        SELECT FROM strait.artifact_outcomes o
        JOIN strait.artifacts a USING (business_id,purpose,work_id,artifact_id)
        WHERE (a.business_id,a.purpose,a.work_id)=(g.business_id,g.purpose,g.work_id)
          AND a.kind IN ('article','social','site','report')
    ) THEN RETURN NULL; END IF;
    IF receipt IS NOT NULL THEN RETURN receipt; END IF;

    -- 未保存の版に変更された再送も、使用済みの要求 ID なら上で競合とする。
    PERFORM 1 FROM strait.artifacts a
        JOIN strait.draft_receipts d USING (business_id,purpose,work_id,artifact_id)
        WHERE (a.business_id,a.purpose,a.work_id,a.artifact_id,d.revision)
              =(g.business_id,g.purpose,g.work_id,artifact,ver)
          AND ((a.purpose='acquisition' AND a.kind IN ('article','social','site'))
             OR (a.purpose='client_operations' AND a.kind='report'));
    IF NOT FOUND THEN RETURN NULL; END IF;

    recorded := clock_timestamp();
    IF req IS NULL OR req=empty_id OR action_id IS NULL OR action_id=empty_id
        OR note IS NULL OR char_length(note)>2000
        OR btrim(note,E' \t\n\r\f\013\u0085\u00A0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200A\u2028\u2029\u202F\u205F\u3000')=''
        -- 読み戻す API で表現できる UTC の年に限る。
        OR (performed_at IS NOT NULL AND
            (performed_at < timestamptz '0001-01-01 00:00:00+00' OR performed_at >= timestamptz '10000-01-01 00:00:00+00'))
        OR (review_at IS NOT NULL AND
            (review_at < timestamptz '0001-01-01 00:00:00+00' OR review_at >= timestamptz '10000-01-01 00:00:00+00'))
        OR NOT (CASE disposition
            WHEN 'deferred' THEN performed_at IS NULL AND review_at IS NOT NULL AND isfinite(review_at)
            WHEN 'accepted' THEN performed_at IS NOT NULL AND isfinite(performed_at) AND performed_at<=recorded
                              AND review_at IS NOT NULL AND isfinite(review_at) AND review_at>performed_at
            WHEN 'rejected' THEN performed_at IS NULL AND review_at IS NULL
            ELSE false
        END) THEN RETURN NULL;
    END IF;

    SELECT e.* INTO previous FROM action_events e
        WHERE (e.business_id,e.purpose,e.work_id,e.action_id)
              =(g.business_id,g.purpose,g.work_id,record_action.action_id)
        ORDER BY e.event_id DESC LIMIT 1;
    IF FOUND AND (previous.disposition<>'deferred' OR disposition='deferred'
        OR (previous.artifact_id,previous.revision)<>(artifact,ver)) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
    END IF;

    INSERT INTO strait.decisions (business_id,purpose,work_id,decision_id,artifact_id,artifact_revision,
                                  disposition,reason,decided_at)
        VALUES (g.business_id,g.purpose,g.work_id,decision,artifact,ver,disposition,note,recorded);
    IF disposition='accepted' THEN
        implementation := gen_random_uuid();
        INSERT INTO strait.implementations (business_id,purpose,work_id,implementation_id,decision_id,
                                            performed_at,description)
            VALUES (g.business_id,g.purpose,g.work_id,implementation,decision,performed_at,note);
    END IF;
    INSERT INTO action_receipts (business_id,purpose,work_id,action_id,decision_id,implementation_id,
                                 review_at,actor_id,request_id,grant_id,permission_id)
        VALUES (g.business_id,g.purpose,g.work_id,action_id,decision,implementation,review_at,
                g.actor_id,req,g.grant_id,permission)
        RETURNING event_id INTO receipt;
    RETURN receipt;
EXCEPTION WHEN unique_violation THEN
    -- 他の仕事・操作が同時に要求 ID を確保した場合も、この受付全体を取り消す。
    RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
END;
$$;
REVOKE ALL ON FUNCTION record_action(uuid,uuid,integer,uuid,text,text,timestamptz,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION record_action(uuid,uuid,integer,uuid,text,text,timestamptz,timestamptz) TO strait_app;
COMMIT;
