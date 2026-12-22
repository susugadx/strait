-- 架空の顧客運用の明細受付。通常の移行には含めない。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

CREATE TABLE intake_grants (
    grant_id bigint PRIMARY KEY REFERENCES strait.work_grants(grant_id) ON DELETE CASCADE,
    permission_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE
);

-- 撤回後も当時の発行番号と応答を維持する。原文や拒否した値は受け取らない。
CREATE TABLE intake_receipts (
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL CHECK (purpose = 'client_operations'),
    work_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    request_id uuid NOT NULL,
    grant_id bigint NOT NULL,
    permission_id bigint NOT NULL,
    fingerprint bytea NOT NULL CHECK (octet_length(fingerprint) = 32),
    generation bigint NOT NULL CHECK (generation > 0),
    response jsonb NOT NULL CHECK (jsonb_typeof(response) = 'object'),
    PRIMARY KEY (business_id, actor_id, request_id),
    UNIQUE (business_id, purpose, work_id, generation),
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES strait.works
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON intake_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER reserve_intake AFTER INSERT ON intake_receipts
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('intake');

-- 最新の状態だけを持つ。許可の再発行や担当の変更では初期化しない。
CREATE TABLE intake_checkpoints (
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL,
    work_id uuid NOT NULL,
    generation bigint NOT NULL,
    checkpoint bytea NOT NULL CHECK (octet_length(checkpoint) > 0),
    PRIMARY KEY (business_id, purpose, work_id),
    FOREIGN KEY (business_id, purpose, work_id, generation) REFERENCES intake_receipts
        (business_id, purpose, work_id, generation)
);
REVOKE ALL ON intake_grants, intake_receipts, intake_checkpoints FROM PUBLIC, strait_app;

-- begin_access が閲覧許可をロック済み。同じ取引の最新の判定に対応する
-- 取込許可と仕事を確保する。初回で状態がまだない仕事もここで直列化する。
CREATE FUNCTION lock_intake(req uuid, digest bytea)
RETURNS TABLE (actor_id uuid, business_id uuid, purpose strait.work_purpose, work_id uuid,
               grant_id bigint, permission_id bigint)
LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    RETURN QUERY
        SELECT g.actor_id, g.business_id, g.purpose, g.work_id, g.grant_id, i.permission_id
        FROM strait.current_grant() g
        JOIN intake_grants i ON i.grant_id = g.grant_id
        JOIN strait.works w ON (w.business_id, w.purpose, w.work_id) = (g.business_id, g.purpose, g.work_id)
        WHERE g.entry = 'web' AND g.operation = 'read_work' AND g.purpose = 'client_operations'
        FOR SHARE OF i FOR NO KEY UPDATE OF w;
    IF FOUND AND (req IS NULL OR req = '00000000-0000-0000-0000-000000000000'
                  OR octet_length(digest) IS DISTINCT FROM 32) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION lock_intake(uuid, bytea) FROM PUBLIC;

-- 仕事のロックを取得した後に呼ぶ。履歴がある仕事を初回扱いに戻さない。
CREATE FUNCTION intake_state(b uuid, p strait.work_purpose, w uuid)
RETURNS TABLE (generation bigint, checkpoint bytea)
LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    latest bigint;
BEGIN
    SELECT max(r.generation) INTO latest FROM intake_receipts r
        WHERE (r.business_id, r.purpose, r.work_id) = (b, p, w);
    SELECT c.generation, c.checkpoint INTO generation, checkpoint FROM intake_checkpoints c
        WHERE (c.business_id, c.purpose, c.work_id) = (b, p, w);
    IF generation IS DISTINCT FROM latest THEN
        RAISE EXCEPTION 'intake state unavailable' USING ERRCODE = '55000';
    END IF;
    generation := coalesce(generation, 0);
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION intake_state(uuid, strait.work_purpose, uuid) FROM PUBLIC;

CREATE FUNCTION intake_begin(request_id uuid, fingerprint bytea)
RETURNS TABLE (generation bigint, checkpoint bytea, replay jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g record;
BEGIN
    SELECT * INTO g FROM lock_intake(request_id, fingerprint);
    IF NOT FOUND THEN RETURN; END IF;

    -- 待ち合わせの後、最新状態を読む前に元の受付を探す。
    RETURN QUERY
        SELECT r.generation, NULL::bytea, r.response FROM intake_receipts r
        WHERE (r.business_id, r.actor_id, r.request_id, r.purpose, r.work_id,
               r.grant_id, r.permission_id, r.fingerprint)
            = (g.business_id, g.actor_id, intake_begin.request_id, g.purpose, g.work_id,
               g.grant_id, g.permission_id, intake_begin.fingerprint);
    IF FOUND THEN RETURN; END IF;
    IF EXISTS (SELECT FROM strait_jobs.request_keys k
               WHERE (k.business_id, k.actor_id, k.request_id)
                   = (g.business_id, g.actor_id, intake_begin.request_id)) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
    END IF;

    RETURN QUERY SELECT s.generation, s.checkpoint, NULL::jsonb
        FROM intake_state(g.business_id, g.purpose, g.work_id) s;
END;
$$;

CREATE FUNCTION intake_commit(request_id uuid, fingerprint bytea, expected_generation bigint,
                              next_checkpoint bytea, response jsonb)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g record;
    previous bigint;
    next_generation bigint;
BEGIN
    SELECT * INTO g FROM lock_intake(request_id, fingerprint);
    IF NOT FOUND THEN RETURN NULL; END IF;

    SELECT s.generation INTO previous FROM intake_state(g.business_id, g.purpose, g.work_id) s;
    IF expected_generation IS DISTINCT FROM previous
        OR expected_generation = 9223372036854775807
        OR next_checkpoint IS NULL OR octet_length(next_checkpoint) = 0
        OR jsonb_typeof(response) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
    END IF;

    next_generation := expected_generation + 1;
    INSERT INTO intake_receipts (business_id, purpose, work_id, actor_id, request_id,
                                 grant_id, permission_id, fingerprint, generation, response)
        VALUES (g.business_id, g.purpose, g.work_id, g.actor_id, request_id,
                g.grant_id, g.permission_id, fingerprint, next_generation, response);
    INSERT INTO intake_checkpoints (business_id, purpose, work_id, generation, checkpoint)
        VALUES (g.business_id, g.purpose, g.work_id, next_generation, next_checkpoint)
        ON CONFLICT (business_id, purpose, work_id) DO UPDATE
            SET generation = excluded.generation, checkpoint = excluded.checkpoint;
    RETURN next_generation;
EXCEPTION WHEN unique_violation THEN
    -- 他の仕事や操作で同時に要求 ID が使われたときも、受付ごと取り消す。
    RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
END;
$$;

REVOKE ALL ON FUNCTION intake_begin(uuid, bytea), intake_commit(uuid, bytea, bigint, bytea, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION intake_begin(uuid, bytea), intake_commit(uuid, bytea, bigint, bytea, jsonb) TO strait_app;
COMMIT;
