-- contacts.sql に続けて隔離 DB だけに置く。通常の移行と営業の資料は変更しない。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

-- DB 所有者が架空の原本と許諾を別々に登録する。訂正は別の版にする。
CREATE TABLE exploration_sources (
    business_id uuid NOT NULL,
    work_id uuid NOT NULL,
    source_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    source jsonb NOT NULL,
    purpose strait.work_purpose NOT NULL DEFAULT 'exploration' CHECK (purpose = 'exploration'),
    PRIMARY KEY (business_id, work_id, source_id, revision),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES strait.works,
    CHECK ((source #> '{evidence,source}') IS NOT DISTINCT FROM
        jsonb_build_object('source_id', source_id, 'revision', revision))
);
CREATE TABLE exploration_grants (
    actor_id uuid NOT NULL,
    business_id uuid NOT NULL,
    work_id uuid NOT NULL,
    source_id uuid NOT NULL,
    revision integer NOT NULL,
    may_read boolean NOT NULL,
    may_save boolean NOT NULL,
    PRIMARY KEY (actor_id, business_id, work_id, source_id, revision),
    FOREIGN KEY (business_id, work_id, source_id, revision) REFERENCES exploration_sources
);

CREATE TABLE exploration_snapshots (
    business_id uuid NOT NULL,
    work_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    record jsonb NOT NULL CHECK (jsonb_typeof(record) = 'object'),
    purpose strait.work_purpose NOT NULL DEFAULT 'exploration' CHECK (purpose = 'exploration'),
    PRIMARY KEY (business_id, work_id, revision),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES strait.works,
    CHECK ((record->'scope') IS NOT DISTINCT FROM
        jsonb_build_object('business_id', business_id, 'purpose', purpose, 'work_id', work_id))
);
-- 同じ保存版への別要求もある。受信時の配列順を確定後の順から推測しない。
CREATE TABLE exploration_receipts (
    business_id uuid NOT NULL,
    work_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    request_id uuid NOT NULL CHECK (request_id <> '00000000-0000-0000-0000-000000000000'),
    revision integer NOT NULL,
    record jsonb NOT NULL CHECK (jsonb_typeof(record) = 'object'),
    PRIMARY KEY (business_id, actor_id, request_id),
    FOREIGN KEY (business_id, work_id, revision) REFERENCES exploration_snapshots
);
CREATE TRIGGER reserve_exploration AFTER INSERT ON exploration_receipts
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('save_draft');
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON exploration_sources
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON exploration_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON exploration_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();

ALTER TABLE exploration_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE exploration_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE exploration_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE exploration_receipts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON exploration_sources, exploration_grants, exploration_snapshots, exploration_receipts
    FROM PUBLIC, strait_app;

-- 閲覧だけなら最新の判定、保存と再送では同じ取引の直前の閲覧判定も必要。
-- begin_access が各許可を保持している間に、未保存の仕事も含めて直列化する。
CREATE FUNCTION exploration_state(req uuid, incoming jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g strait.work_grants;
    latest exploration_snapshots;
    receipt jsonb;
    allowed jsonb;
BEGIN
    SELECT * INTO g FROM strait.current_grant()
        WHERE entry = 'web' AND purpose = 'exploration'
          AND operation = CASE WHEN req IS NULL THEN 'read_work' ELSE 'save_draft' END;
    IF NOT FOUND OR (req IS NULL) <> (incoming IS NULL) THEN RETURN NULL; END IF;
    IF req IS NOT NULL AND (
        incoming->'scope' IS DISTINCT FROM jsonb_build_object(
            'business_id',g.business_id,'purpose',g.purpose,'work_id',g.work_id)
        OR jsonb_typeof(incoming->'sources') IS DISTINCT FROM 'array'
    ) THEN RETURN NULL; END IF;
    IF req IS NOT NULL AND NOT EXISTS (
        SELECT FROM (
            SELECT * FROM strait.access_audit
            WHERE transaction_id = pg_current_xact_id_if_assigned()
            ORDER BY access_id DESC LIMIT 1 OFFSET 1
        ) a JOIN strait.work_grants r USING (grant_id, actor_id, business_id, purpose, work_id, entry, operation)
        WHERE (r.actor_id,r.business_id,r.purpose,r.work_id,r.entry,r.operation)
            = (g.actor_id,g.business_id,g.purpose,g.work_id,'web','read_work')
    ) THEN RETURN NULL; END IF;
    PERFORM 1 FROM strait.works w
        WHERE (w.business_id,w.purpose,w.work_id) = (g.business_id,g.purpose,g.work_id)
        FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;

    -- 待機前の版で追記や再送を判定しない。
    SELECT * INTO latest FROM exploration_snapshots s
        WHERE (s.business_id,s.work_id) = (g.business_id,g.work_id)
        ORDER BY s.revision DESC LIMIT 1;
    SELECT jsonb_build_object('revision',r.revision,'original',r.record,'confirmed',s.record)
        INTO receipt FROM exploration_receipts r
        JOIN exploration_snapshots s USING (business_id,work_id,revision)
        WHERE (r.business_id,r.work_id,r.actor_id,r.request_id)
            = (g.business_id,g.work_id,g.actor_id,req);

    -- 参照の集合だけを入力から取る。原本は必ず所有者の登録から取り、撤回と競合させる。
    WITH wanted AS (
        SELECT DISTINCT item #> '{evidence,source}' AS ref
        FROM jsonb_array_elements(
            coalesce(latest.record->'sources','[]') || coalesce(incoming->'sources','[]')
            || coalesce(receipt #> '{confirmed,sources}','[]')
        ) item
    ), permitted AS (
        SELECT s.source FROM exploration_sources s
        JOIN exploration_grants p USING (business_id,work_id,source_id,revision)
        JOIN wanted w ON w.ref = s.source #> '{evidence,source}'
        WHERE (p.actor_id,p.business_id,p.work_id) = (g.actor_id,g.business_id,g.work_id)
          AND p.may_read AND (req IS NULL OR p.may_save)
          AND s.source #>> '{evidence,usage_terms}' = '架空の例として閲覧と探索保存を許可。'
          AND (s.source #>> '{evidence,locator}') COLLATE "C" ~ '^https://notes[.]example[.]invalid/[a-zA-Z0-9-]+$'
        ORDER BY p.source_id,p.revision FOR SHARE OF p
    )
    SELECT coalesce(jsonb_agg(source),'[]') INTO allowed FROM permitted
        HAVING count(*) = (SELECT count(*) FROM wanted);
    IF allowed IS NULL THEN RETURN NULL; END IF;
    RETURN jsonb_build_object(
        'latest', CASE WHEN latest.revision IS NOT NULL THEN
            jsonb_build_object('revision',latest.revision,'record',latest.record) END,
        'receipt',receipt,'sources',allowed);
END;
$$;

-- Rust が承認した追記だけを保存する。並べ替えだけなら受付を既存の版に結ぶ。
CREATE FUNCTION save_exploration(req uuid, incoming jsonb, base integer, appended jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g strait.work_grants;
    state jsonb;
    ver integer;
BEGIN
    IF req IS NULL THEN RETURN NULL; END IF;
    state := exploration_state(req, incoming);
    IF state IS NULL THEN RETURN NULL; END IF;
    SELECT * INTO STRICT g FROM strait.current_grant();
    ver := coalesce((state #>> '{latest,revision}')::integer, 0);
    IF ver IS DISTINCT FROM base OR state->'receipt' <> 'null'::jsonb THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
    END IF;
    -- 確定側に別の仕事や未照合の出典版を持ち込ませない。内容は契約型で照合する。
    IF appended IS NOT NULL AND (
        appended->'scope' IS DISTINCT FROM incoming->'scope'
        OR jsonb_typeof(appended->'sources') IS DISTINCT FROM 'array'
        OR ARRAY(SELECT item #> '{evidence,source}' FROM jsonb_array_elements(appended->'sources') item ORDER BY 1)
        <> ARRAY(SELECT item #> '{evidence,source}' FROM jsonb_array_elements(incoming->'sources') item ORDER BY 1)
    ) THEN RETURN NULL; END IF;
    IF appended IS NOT NULL THEN
        ver := ver + 1;
        INSERT INTO exploration_snapshots (business_id,work_id,revision,record)
            VALUES (g.business_id,g.work_id,ver,appended);
    END IF;
    INSERT INTO exploration_receipts (business_id,work_id,actor_id,request_id,revision,record)
        VALUES (g.business_id,g.work_id,g.actor_id,req,ver,incoming);
    RETURN ver;
END;
$$;
REVOKE ALL ON FUNCTION exploration_state(uuid,jsonb), save_exploration(uuid,jsonb,integer,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION exploration_state(uuid,jsonb), save_exploration(uuid,jsonb,integer,jsonb) TO strait_app;
COMMIT;
