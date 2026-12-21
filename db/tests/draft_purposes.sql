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

CREATE FUNCTION pg_temp.save_receipt(target_purpose text, target_work integer, actor integer, request integer)
RETURNS void LANGUAGE sql AS $$
    INSERT INTO draft_receipts (business_id, actor_id, request_id, purpose, work_id, artifact_id, revision)
    VALUES (pg_temp.id(1), pg_temp.id(actor), pg_temp.id(request), target_purpose,
            pg_temp.id(target_work), pg_temp.id(20), 1)
$$;

CREATE FUNCTION pg_temp.require_save_error(
    label text, target_purpose text, target_work integer, actor integer, request integer, expected text
) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        PERFORM pg_temp.save_receipt(target_purpose, target_work, actor, request);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE <> expected THEN
            RAISE;
        END IF;
        PERFORM pg_temp.require(label, true);
        RETURN;
    END;
    PERFORM pg_temp.require(label, false);
END;
$$;

INSERT INTO businesses VALUES (pg_temp.id(1), '架空事業');
-- 用途が違っても仕事 ID と成果物 ID は同じ値を使う。
INSERT INTO works (business_id, purpose, work_id, objective) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), '営業'),
    (pg_temp.id(1), 'acquisition', pg_temp.id(3), '自社集客'),
    (pg_temp.id(1), 'client_operations', pg_temp.id(3), '顧客運用'),
    (pg_temp.id(1), 'exploration', pg_temp.id(3), '事業探索'),
    (pg_temp.id(1), 'acquisition', pg_temp.id(4), '別の集客');
INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input)
    SELECT business_id, purpose, work_id, pg_temp.id(21), pg_temp.id(22), '{}' FROM works;
INSERT INTO artifacts (business_id, purpose, work_id, artifact_id, kind)
    SELECT business_id, purpose, work_id, pg_temp.id(20), 'proposal' FROM works;
INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content)
    SELECT business_id, purpose, work_id, pg_temp.id(20), 1, pg_temp.id(21),
           jsonb_build_object('objective', objective) FROM works;
INSERT INTO work_grants (actor_id, business_id, purpose, work_id, entry, operation)
    SELECT pg_temp.id(7), business_id, purpose, work_id, 'web', operation
    FROM works CROSS JOIN (VALUES ('read_work'), ('save_draft')) AS operations(operation);
INSERT INTO work_grants (actor_id, business_id, purpose, work_id, entry, operation) VALUES
    (pg_temp.id(8), pg_temp.id(1), 'acquisition', pg_temp.id(3), 'web', 'read_work');

SET LOCAL ROLE strait_app;
DO $$
DECLARE
    target_purpose text;
    request integer;
    expected_objective text;
BEGIN
    FOR target_purpose, request, expected_objective IN VALUES
        ('sales', 10, '営業'), ('acquisition', 11, '自社集客'), ('client_operations', 12, '顧客運用')
    LOOP
        PERFORM pg_temp.require(target_purpose || ' の保存を許可',
            begin_access(pg_temp.id(7), pg_temp.id(1), target_purpose, pg_temp.id(3), 'web', 'save_draft'));
        IF target_purpose <> 'sales' THEN
            PERFORM pg_temp.require(target_purpose || ' の保存時にも営業のキーは使用済み',
                save_key_used(pg_temp.id(10)) AND NOT save_key_used(pg_temp.id(request)));
            PERFORM pg_temp.require_save_error(target_purpose || ' で営業と同じキーは再利用できない',
                target_purpose, 3, 7, 10, '23505');
        END IF;
        PERFORM pg_temp.save_receipt(target_purpose, 3, 7, request);
        PERFORM pg_temp.require(target_purpose || ' の保存許可では受付結果を閲覧できない',
            save_key_used(pg_temp.id(request)) AND NOT EXISTS (SELECT FROM draft_receipts));
        PERFORM pg_temp.require(target_purpose || ' の閲覧を許可',
            begin_access(pg_temp.id(7), pg_temp.id(1), target_purpose, pg_temp.id(3), 'web', 'read_work'));
        PERFORM pg_temp.require(target_purpose || ' の本人は同じ版を一件だけ再読取できる', (
            SELECT count(*) = 1 AND bool_and(r.request_id = pg_temp.id(request)
                AND r.purpose = target_purpose AND a.content->>'objective' = expected_objective)
            FROM draft_receipts r
            JOIN artifact_revisions a USING (business_id, purpose, work_id, artifact_id, revision)));
    END LOOP;
END;
$$;

SELECT pg_temp.require('別の仕事の保存を許可',
    begin_access(pg_temp.id(7), pg_temp.id(1), 'acquisition', pg_temp.id(4), 'web', 'save_draft'));
SELECT pg_temp.require_save_error('別の仕事の許可で元の仕事に保存できない', 'acquisition', 3, 7, 13, '42501');
SELECT pg_temp.require('別の仕事の閲覧を許可',
    begin_access(pg_temp.id(7), pg_temp.id(1), 'acquisition', pg_temp.id(4), 'web', 'read_work'));
SELECT pg_temp.require('別の仕事を閲覧しても元の仕事の受付が見えない',
    EXISTS (SELECT FROM artifact_revisions WHERE work_id = pg_temp.id(4))
    AND NOT EXISTS (SELECT FROM draft_receipts));

SELECT pg_temp.require('本人の保存を許可',
    begin_access(pg_temp.id(7), pg_temp.id(1), 'acquisition', pg_temp.id(3), 'web', 'save_draft'));
SELECT pg_temp.require_save_error('別の主体として保存できない', 'acquisition', 3, 8, 13, '42501');
SELECT pg_temp.require('別の主体に同じ仕事の閲覧を許可',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'acquisition', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('他人が仕事を読めても受付は0件',
    EXISTS (SELECT FROM artifact_revisions) AND NOT EXISTS (SELECT FROM draft_receipts));

SELECT pg_temp.require('探索の仕事で保存権限を照合できる',
    begin_access(pg_temp.id(7), pg_temp.id(1), 'exploration', pg_temp.id(3), 'web', 'save_draft'));
SELECT pg_temp.require_save_error('探索の受付は目的の制約で拒否', 'exploration', 3, 7, 13, '23514');

SELECT pg_temp.require('撤回前の本人の閲覧を許可',
    begin_access(pg_temp.id(7), pg_temp.id(1), 'acquisition', pg_temp.id(3), 'web', 'read_work'));
RESET ROLE;
DELETE FROM work_grants
    WHERE actor_id = pg_temp.id(7) AND business_id = pg_temp.id(1)
      AND purpose = 'acquisition' AND work_id = pg_temp.id(3);
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('撤回後は直前の読取許可でも受付が見えない', NOT EXISTS (SELECT FROM draft_receipts));
SELECT pg_temp.require('撤回後の保存許可を拒否',
    NOT begin_access(pg_temp.id(7), pg_temp.id(1), 'acquisition', pg_temp.id(3), 'web', 'save_draft'));
SELECT pg_temp.require_save_error('撤回後は受付を保存できない', 'acquisition', 3, 7, 13, '42501');
ROLLBACK;
