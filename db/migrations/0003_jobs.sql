BEGIN;

-- 認可と接続するまでは、所有者だけが使う内部処理。
CREATE SCHEMA strait_jobs;
SET LOCAL search_path = pg_catalog, strait_jobs, pg_temp;

-- 追加調査は一実行につき後続処理が一件。run_id を受け手の重複防止にも使う。
CREATE TABLE strait_jobs.outbox (
    run_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_id uuid NOT NULL CHECK (actor_id <> '00000000-0000-0000-0000-000000000000'),
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL,
    work_id uuid NOT NULL,
    request_id uuid NOT NULL,
    UNIQUE (business_id, actor_id, request_id),
    FOREIGN KEY (business_id, purpose, work_id, run_id) REFERENCES strait.work_runs,
    state text NOT NULL DEFAULT 'pending',
    generation bigint NOT NULL DEFAULT 0,
    lease_until timestamptz,
    receipt_id uuid,
    CHECK (state IN ('pending', 'leased', 'unknown', 'done')),
    CHECK (generation >= 0 AND (state = 'pending') = (generation = 0)),
    CHECK ((state = 'leased') = (lease_until IS NOT NULL)),
    CHECK (state = 'done' OR receipt_id IS NULL)
);

-- 呼出元が認可し、Request 型から再シリアライズした要求を渡す。
CREATE FUNCTION strait_jobs.submit_research(p_actor uuid, p_request jsonb)
RETURNS uuid LANGUAGE plpgsql SET search_path = pg_catalog, strait_jobs, pg_temp AS $$
DECLARE
    business uuid := (p_request #>> '{scope,business_id}')::uuid;
    request_key uuid := (p_request ->> 'request_id')::uuid;
    accepted_run uuid;
    prior_input jsonb;
BEGIN
    -- 一意キーを取れた要求だけが同じ文で業務行も作る。
    WITH accepted AS (
        INSERT INTO outbox (actor_id, business_id, purpose, work_id, request_id)
        SELECT p_actor, business, p_request #>> '{scope,purpose}',
               (p_request #>> '{scope,work_id}')::uuid, request_key
        WHERE p_request ->> 'operation' = 'request_research'
        ON CONFLICT (business_id, actor_id, request_id) DO NOTHING
        RETURNING *
    )
    INSERT INTO strait.work_runs (business_id, purpose, work_id, run_id, request_id, input)
    SELECT business_id, purpose, work_id, run_id, request_id, p_request FROM accepted
    RETURNING run_id INTO accepted_run;

    IF FOUND THEN
        RETURN accepted_run;
    END IF;

    -- READ COMMITTED で競合相手の確定後の行を別の文から読む。
    SELECT r.run_id, r.input INTO accepted_run, prior_input
    FROM outbox o JOIN strait.work_runs r USING (business_id, purpose, work_id, run_id)
    WHERE o.business_id = business AND o.actor_id = p_actor AND o.request_id = request_key;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unsupported request' USING ERRCODE = '22023';
    ELSIF prior_input IS DISTINCT FROM p_request THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE = 'P0001';
    END IF;
    RETURN accepted_run;
END;
$$;

CREATE TYPE strait_jobs.job_key AS (
    actor_id uuid,
    business_id uuid,
    purpose strait.work_purpose,
    work_id uuid,
    run_id uuid
);

-- ロック待ちの間に期限が過ぎても、取得後の時刻で判定する。
CREATE FUNCTION strait_jobs.lock_job(k job_key)
RETURNS outbox LANGUAGE sql SET search_path = pg_catalog, strait_jobs, pg_temp AS $$
    SELECT o.* FROM outbox o
    WHERE o.run_id = (k).run_id AND o.actor_id = (k).actor_id
      AND o.business_id = (k).business_id AND o.purpose = (k).purpose
      AND o.work_id = (k).work_id
    FOR UPDATE
$$;

CREATE FUNCTION strait_jobs.claim(k job_key, lease_seconds integer)
RETURNS bigint LANGUAGE plpgsql SET search_path = pg_catalog, strait_jobs, pg_temp AS $$
DECLARE
    job outbox;
BEGIN
    IF lease_seconds IS NULL OR lease_seconds <= 0 THEN
        RAISE EXCEPTION 'invalid lease' USING ERRCODE = '22023';
    END IF;
    job := lock_job(k);
    IF job.state = 'pending' OR (job.state = 'leased' AND job.lease_until <= clock_timestamp()) THEN
        UPDATE outbox
        SET state = 'leased', generation = generation + 1,
            lease_until = clock_timestamp() + make_interval(secs => lease_seconds)
        WHERE run_id = job.run_id
        RETURNING generation INTO job.generation;
        RETURN job.generation;
    END IF;
    RETURN NULL;
END;
$$;

-- 内部処理の完了、または外部処理に先立つ保留。後者は必ず発行前にコミットする。
CREATE FUNCTION strait_jobs.finish(k job_key, expected_generation bigint, outcome text)
RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, strait_jobs, pg_temp AS $$
DECLARE
    job outbox := lock_job(k);
BEGIN
    IF job.state = 'leased' AND job.generation = expected_generation
       AND job.lease_until > clock_timestamp() AND outcome IN ('done', 'unknown') THEN
        UPDATE outbox SET state = outcome, lease_until = NULL WHERE run_id = job.run_id;
        RETURN FOUND;
    END IF;
    RETURN false;
END;
$$;

-- 別途照会で検証した受領記録のみ。照会不能、未検出、別の処理は保留を維持。
CREATE FUNCTION strait_jobs.confirm_receipt(k job_key, receipt_run_id uuid, receipt uuid)
RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, strait_jobs, pg_temp AS $$
DECLARE
    job outbox := lock_job(k);
BEGIN
    IF job.state = 'unknown' AND job.run_id = receipt_run_id AND receipt IS NOT NULL THEN
        UPDATE outbox SET state = 'done', receipt_id = receipt WHERE run_id = job.run_id;
        RETURN FOUND;
    END IF;
    RETURN false;
END;
$$;

REVOKE ALL ON SCHEMA strait_jobs FROM PUBLIC;
REVOKE ALL ON TYPE strait_jobs.job_key FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA strait_jobs FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA strait_jobs FROM PUBLIC;

COMMIT;
