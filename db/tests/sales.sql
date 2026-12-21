\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog, strait, pg_temp;

CREATE FUNCTION pg_temp.id(n integer) RETURNS uuid
LANGUAGE sql IMMUTABLE RETURN ('00000000-0000-4000-8000-' || lpad(n::text, 12, '0'))::uuid;

CREATE FUNCTION pg_temp.require(label text, satisfied boolean) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF satisfied IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'FAIL: %', label;
    END IF;
    RAISE NOTICE 'PASS: %', label;
END;
$$;

CREATE FUNCTION pg_temp.research(n integer) RETURNS uuid
LANGUAGE sql AS $$
    SELECT strait_jobs.submit_research(pg_temp.id(7), jsonb_build_object(
        'operation', 'request_research', 'request_id', pg_temp.id(n),
        'scope', jsonb_build_object('business_id',pg_temp.id(1),'purpose','sales','work_id',pg_temp.id(3)),
        'target', jsonb_build_object('region','架空市','industry','修理'),
        'period', jsonb_build_object('start_at','2026-12-01T00:00:00Z',
            'end_at','2027-01-01T00:00:00Z','time_zone','+00:00')))
$$;

SELECT pg_temp.require('共通受付キーはサービスから直接使えない',
    NOT has_table_privilege('strait_app','strait_jobs.request_keys','SELECT,INSERT,UPDATE,DELETE')
    AND NOT has_function_privilege('strait_app','strait.reserve_request()','EXECUTE'));

INSERT INTO businesses VALUES (pg_temp.id(1),'架空事業');
INSERT INTO works (business_id,purpose,work_id,objective) VALUES (pg_temp.id(1),'sales',pg_temp.id(3),'比較');
INSERT INTO work_grants (actor_id,business_id,purpose,work_id,entry,operation) VALUES
    (pg_temp.id(7),pg_temp.id(1),'sales',pg_temp.id(3),'web','save_draft'),
    (pg_temp.id(7),pg_temp.id(1),'sales',pg_temp.id(3),'web','read_work'),
    (pg_temp.id(8),pg_temp.id(1),'sales',pg_temp.id(3),'web','read_work');

SELECT pg_temp.research(9);
SELECT pg_temp.require('追加調査の再送は同じ実行',
    pg_temp.research(9) = (SELECT run_id FROM strait_jobs.outbox WHERE actor_id = pg_temp.id(7)));
INSERT INTO artifacts VALUES (pg_temp.id(1),'sales',pg_temp.id(3),pg_temp.id(11),'proposal');
INSERT INTO artifact_revisions (business_id,purpose,work_id,artifact_id,revision,run_id,content)
    SELECT business_id,purpose,work_id,pg_temp.id(11),1,run_id,'{}'
    FROM strait_jobs.outbox WHERE actor_id = pg_temp.id(7);

SET LOCAL ROLE strait_app;
SELECT pg_temp.require('保存操作を許可',
    begin_access(pg_temp.id(7),pg_temp.id(1),'sales',pg_temp.id(3),'web','save_draft'));
SELECT pg_temp.require('保存前に別操作の要求IDだけが使用済み',
    save_key_used(pg_temp.id(9)) AND NOT save_key_used(pg_temp.id(10)));
DO $$
BEGIN
    BEGIN
        INSERT INTO draft_receipts VALUES
            (pg_temp.id(1),pg_temp.id(8),pg_temp.id(10),'sales',pg_temp.id(3),pg_temp.id(11),1);
        RAISE EXCEPTION '別の主体として受付';
    EXCEPTION WHEN insufficient_privilege THEN
        RAISE NOTICE 'PASS: 別の主体として受付できない';
    END;
    BEGIN
        INSERT INTO draft_receipts VALUES
            (pg_temp.id(1),pg_temp.id(7),pg_temp.id(9),'sales',pg_temp.id(3),pg_temp.id(11),1);
        RAISE EXCEPTION '追加調査と同じキーで保存';
    EXCEPTION WHEN unique_violation THEN
        RAISE NOTICE 'PASS: 追加調査と同じキーでは保存できない';
    END;
END;
$$;

INSERT INTO draft_receipts VALUES
    (pg_temp.id(1),pg_temp.id(7),pg_temp.id(10),'sales',pg_temp.id(3),pg_temp.id(11),1);
SELECT pg_temp.require('保存だけでは受付結果を閲覧できない', NOT EXISTS (SELECT FROM draft_receipts));
SELECT pg_temp.require('同じ仕事への保存後はその要求も使用済み',
    save_key_used(pg_temp.id(10)));
SELECT begin_access(pg_temp.id(7),pg_temp.id(1),'sales',pg_temp.id(3),'web','read_work');
SELECT pg_temp.require('閲覧時は別操作の受付が見えない', NOT save_key_used(pg_temp.id(9)));
SELECT pg_temp.require('本人が元の保存版を確認できる',
    (SELECT (artifact_id,revision) = (pg_temp.id(11),1) FROM draft_receipts WHERE request_id = pg_temp.id(10)));
SELECT begin_access(pg_temp.id(8),pg_temp.id(1),'sales',pg_temp.id(3),'web','read_work');
SELECT pg_temp.require('同じ仕事を読めても他人の受付結果は読めない',
    EXISTS (SELECT FROM artifact_revisions) AND NOT EXISTS (SELECT FROM draft_receipts));

RESET ROLE;
DO $$
BEGIN
    BEGIN
        PERFORM pg_temp.research(10);
        RAISE EXCEPTION '保存と同じキーで追加調査';
    EXCEPTION WHEN SQLSTATE 'P0001' THEN
        PERFORM pg_temp.require('保存と同じキーでの追加調査は競合し、新しい実行を残さない',
            SQLERRM = 'conflict' AND NOT EXISTS (SELECT FROM work_runs WHERE request_id = pg_temp.id(10)));
    END;
END;
$$;
ROLLBACK;
