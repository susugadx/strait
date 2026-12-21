\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog, strait_jobs, strait, pg_temp;

CREATE FUNCTION pg_temp.require(label text, satisfied boolean) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF satisfied IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'FAIL: %', label;
    END IF;
    RAISE NOTICE 'PASS: %', label;
END;
$$;

CREATE FUNCTION pg_temp.id(n integer) RETURNS uuid
LANGUAGE sql IMMUTABLE RETURN ('00000000-0000-4000-8000-' || lpad(n::text, 12, '0'))::uuid;

CREATE FUNCTION pg_temp.research() RETURNS jsonb
LANGUAGE sql IMMUTABLE RETURN '{
    "operation":"request_research",
    "scope":{"business_id":"00000000-0000-4000-8000-000000000001",
             "purpose":"sales","work_id":"00000000-0000-4000-8000-000000000003"},
    "request_id":"00000000-0000-4000-8000-000000000009",
    "target":{"region":"架空市","industry":"自転車修理"},
    "period":{"start_at":"2026-12-01T00:00:00+09:00",
              "end_at":"2027-01-01T00:00:00+09:00","time_zone":"+09:00"}
}'::jsonb;

CREATE FUNCTION pg_temp.expect_conflict(label text, changed jsonb) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        PERFORM submit_research(pg_temp.id(7), changed);
    EXCEPTION WHEN SQLSTATE 'P0001' THEN
        PERFORM pg_temp.require(label, SQLERRM = 'conflict');
        RETURN;
    END;
    RAISE EXCEPTION 'FAIL: %', label;
END;
$$;

-- PUBLIC と、認可の移行を適用済みならアプリロールも確認する。
SELECT pg_temp.require('private schema and outbox', NOT EXISTS (
    SELECT FROM pg_namespace n JOIN pg_class c ON c.relnamespace = n.oid
    WHERE n.nspname = 'strait_jobs' AND c.relname = 'outbox'
      AND (has_schema_privilege(0::oid, n.oid, 'USAGE')
           OR has_table_privilege(0::oid, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
           OR has_schema_privilege(to_regrole('strait_app')::oid, n.oid, 'USAGE')
           OR has_table_privilege(to_regrole('strait_app')::oid, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'))
));
SELECT pg_temp.require('private functions', NOT EXISTS (
    SELECT FROM pg_proc p WHERE p.pronamespace = 'strait_jobs'::regnamespace AND
        (has_function_privilege(0::oid, p.oid, 'EXECUTE')
         OR has_function_privilege(to_regrole('strait_app')::oid, p.oid, 'EXECUTE'))
));

INSERT INTO businesses VALUES (pg_temp.id(1), 'Example one'), (pg_temp.id(2), 'Example two');
INSERT INTO works (business_id, purpose, work_id, objective) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), 'Compare'),
    (pg_temp.id(1), 'sales', pg_temp.id(4), 'Other'),
    (pg_temp.id(1), 'exploration', pg_temp.id(3), 'Explore'),
    (pg_temp.id(2), 'sales', pg_temp.id(3), 'Compare');

SAVEPOINT before_accept;
SELECT submit_research(pg_temp.id(7), pg_temp.research());
ROLLBACK TO before_accept;
SELECT pg_temp.require('aborted before commit', NOT EXISTS (TABLE work_runs) AND NOT EXISTS (TABLE outbox));

DO $$
BEGIN
    BEGIN
        PERFORM submit_research(pg_temp.id(7),
            jsonb_set(pg_temp.research(), '{scope,work_id}', to_jsonb(pg_temp.id(99))));
        RAISE EXCEPTION 'accepted missing work';
    EXCEPTION WHEN foreign_key_violation THEN
        PERFORM pg_temp.require('no orphan job on failure',
            NOT EXISTS (TABLE outbox) AND NOT EXISTS (TABLE work_runs));
    END;
END;
$$;

DO $$
DECLARE
    actor uuid := pg_temp.id(7);
    req jsonb := pg_temp.research();
    original uuid := submit_research(actor, req);
    next_run uuid;
    k job_key := ROW(actor, pg_temp.id(1), 'sales', pg_temp.id(3), original);
    other job_key;
    gen bigint;
BEGIN
    PERFORM pg_temp.require('same result on replay', submit_research(actor, req) = original);
    PERFORM pg_temp.expect_conflict('changed input', jsonb_set(req, '{target,region}', '"別の架空市"'));
    PERFORM pg_temp.expect_conflict('changed period', jsonb_set(req, '{period,end_at}', '"2027-02-01T00:00:00+09:00"'));
    PERFORM pg_temp.expect_conflict('changed work', jsonb_set(req, '{scope,work_id}', to_jsonb(pg_temp.id(4))));
    PERFORM pg_temp.expect_conflict('changed purpose', jsonb_set(req, '{scope,purpose}', '"exploration"'));
    PERFORM pg_temp.expect_conflict('changed operation', jsonb_set(req, '{operation}', '"save_draft"'));
    PERFORM pg_temp.require('one run and one pending job',
        (SELECT count(*) = 1 AND bool_and(run_id = original AND input = req) FROM work_runs)
        AND (SELECT count(*) = 1 AND bool_and(run_id = original AND state = 'pending') FROM outbox));

    PERFORM pg_temp.require('other actor', submit_research(pg_temp.id(8), req) <> original);
    PERFORM pg_temp.require('other business',
        submit_research(actor, jsonb_set(req, '{scope,business_id}', to_jsonb(pg_temp.id(2)))) <> original);
    next_run := submit_research(actor, jsonb_set(req, '{request_id}', to_jsonb(pg_temp.id(10))));
    PERFORM pg_temp.require('new request', next_run <> original AND (SELECT count(*) = 4 FROM outbox));

    other := k;
    other.business_id := pg_temp.id(2);
    PERFORM pg_temp.require('no claim across businesses', claim(other, 60) IS NULL);
    BEGIN
        PERFORM claim(k, 0);
        RAISE EXCEPTION 'accepted invalid lease';
    EXCEPTION WHEN invalid_parameter_value THEN
        PERFORM pg_temp.require('invalid lease rejected', true);
    END;
    gen := claim(k, 60);
    PERFORM pg_temp.require('first lease', gen = 1 AND claim(k, 60) IS NULL);
    PERFORM pg_temp.require('wrong business cannot finish', NOT finish(other, gen, 'done'));
    other := k;
    other.actor_id := pg_temp.id(8);
    PERFORM pg_temp.require('wrong actor cannot finish', NOT finish(other, gen, 'done'));
    PERFORM pg_temp.require('no premature confirmation', NOT confirm_receipt(k, original, pg_temp.id(11)));

    -- 時間による揺れを避け、期限だけを過去に設定する。
    UPDATE outbox SET lease_until = clock_timestamp() - interval '1 second' WHERE run_id = original;
    PERFORM pg_temp.require('expired before recovery', NOT finish(k, gen, 'done'));
    PERFORM pg_temp.require('reclaimed', claim(k, 60) = 2);
    PERFORM pg_temp.require('old generation cannot finish', NOT finish(k, gen, 'done'));
    PERFORM pg_temp.require('old generation cannot authorize dispatch', NOT finish(k, gen, 'unknown'));
    PERFORM pg_temp.require('current generation can finish', finish(k, 2, 'done'));
    PERFORM pg_temp.require('done is final', NOT finish(k, 2, 'done') AND claim(k, 60) IS NULL);
    PERFORM pg_temp.require('replay preserves progress', submit_research(actor, req) = original
        AND (SELECT state = 'done' AND generation = 2 FROM outbox WHERE run_id = original));

    k.run_id := next_run;
    gen := claim(k, 60);
    PERFORM pg_temp.require('hold before dispatch', finish(k, gen, 'unknown'));
    PERFORM pg_temp.require('no repeated dispatch', NOT finish(k, gen, 'unknown'));
    PERFORM pg_temp.require('not found stays on hold', NOT confirm_receipt(k, next_run, NULL));
    PERFORM pg_temp.require('unrelated receipt', NOT confirm_receipt(k, original, pg_temp.id(11)));
    PERFORM pg_temp.require('no retry while unknown', claim(k, 60) IS NULL AND NOT finish(k, gen, 'done'));
    PERFORM pg_temp.require('positive receipt', confirm_receipt(k, next_run, pg_temp.id(11)));
    PERFORM pg_temp.require('receipt cannot be replaced', NOT confirm_receipt(k, next_run, pg_temp.id(12)));
    PERFORM pg_temp.require('recovered once', claim(k, 60) IS NULL
        AND (SELECT state = 'done' AND receipt_id = pg_temp.id(11) FROM outbox WHERE run_id = next_run));
END;
$$;
ROLLBACK;
