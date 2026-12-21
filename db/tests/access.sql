\set ON_ERROR_STOP on
-- 専用の空の試験 DB で実行する。接続再利用の検査のため最初の判定はコミットする。
SET search_path = pg_catalog, strait, pg_temp;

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

CREATE FUNCTION pg_temp.denied(label text, statement text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE statement;
    RAISE EXCEPTION 'FAIL: %', label;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'PASS: %', label;
END;
$$;

BEGIN;
INSERT INTO businesses VALUES (pg_temp.id(1), 'A'), (pg_temp.id(2), 'B');
INSERT INTO works (business_id, purpose, work_id, objective) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), 'A'),
    (pg_temp.id(2), 'sales', pg_temp.id(3), 'B'),
    (pg_temp.id(1), 'sales', pg_temp.id(13), 'Another work'),
    (pg_temp.id(1), 'exploration', pg_temp.id(3), 'Another purpose');
INSERT INTO work_grants (actor_id, business_id, purpose, work_id, entry, operation) VALUES
    (pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'),
    (pg_temp.id(8), pg_temp.id(2), 'sales', pg_temp.id(3), 'web', 'read_work'),
    (pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'mcp', 'read_work'),
    (pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'save_draft'),
    (pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'worker', 'request_research');

SET LOCAL ROLE strait_app;
SELECT pg_temp.require('non-owner execution without privileged role attributes',
    (SELECT NOT (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
        FROM pg_roles WHERE rolname = current_user AND rolname = 'strait_app')
    AND NOT EXISTS (SELECT FROM pg_tables WHERE schemaname = 'strait' AND tableowner = current_user));
SELECT pg_temp.require('scope absent', current_actor_id() IS NULL AND NOT EXISTS (SELECT FROM works));
SELECT pg_temp.require('web A accepted',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('only selected work and purpose',
    (SELECT array_agg(objective) = ARRAY['A'] FROM works) AND current_actor_id() = pg_temp.id(8));
COMMIT;

BEGIN;
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('commit clears scope on same connection',
    current_actor_id() IS NULL AND NOT EXISTS (SELECT FROM works));
-- 別クラスタから復元した監査と新規の取引番号が重なる状況を模擬する。
RESET ROLE;
INSERT INTO access_audit (actor_id, business_id, purpose, work_id, entry, operation, grant_id)
    SELECT actor_id, business_id, purpose, work_id, entry, operation, grant_id
    FROM work_grants WHERE entry = 'web' AND operation = 'read_work' AND business_id = pg_temp.id(1);
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('same transaction number alone is insufficient',
    current_actor_id() IS NULL AND NOT EXISTS (SELECT FROM works));
SELECT pg_temp.require('web B accepted',
    begin_access(pg_temp.id(8), pg_temp.id(2), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('B visible', (SELECT array_agg(objective) = ARRAY['B'] FROM works));
ROLLBACK;

BEGIN;
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('rollback clears scope on same connection',
    current_actor_id() IS NULL AND NOT EXISTS (SELECT FROM works));
RESET ROLE;

-- 同じ会社と識別子を使う二事業。仕事の違いで出典の参照版も変える。
INSERT INTO companies VALUES (pg_temp.id(10));
INSERT INTO business_companies
    SELECT business_id, pg_temp.id(10), 'prospect', name FROM businesses;
INSERT INTO business_sites (business_id, site_id, locator)
    SELECT business_id, pg_temp.id(11), name FROM businesses;
INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input)
    SELECT business_id, purpose, work_id, pg_temp.id(4), pg_temp.id(7), '{}' FROM works;
INSERT INTO work_candidates
    SELECT business_id, purpose, work_id, pg_temp.id(12), pg_temp.id(4), objective, NULL, NULL FROM works;
INSERT INTO work_company_links (business_id, purpose, work_id, link_id, company_id, company_role)
    SELECT business_id, purpose, work_id, pg_temp.id(14), pg_temp.id(10), 'prospect'
    FROM works WHERE purpose = 'sales' AND work_id = pg_temp.id(3);
INSERT INTO work_sites
    SELECT business_id, purpose, work_id, pg_temp.id(11)
    FROM works WHERE purpose = 'sales' AND work_id = pg_temp.id(3);
INSERT INTO sources SELECT business_id, 'sales', pg_temp.id(5) FROM businesses;
INSERT INTO source_revisions (business_id, purpose, source_id, revision, locator, retrieved_at, usage_terms, content)
    SELECT business_id, 'sales', pg_temp.id(5), revision, name, now(), 'fixture', '{}'
    FROM businesses CROSS JOIN generate_series(1, 2) AS revision;
INSERT INTO run_sources
    SELECT business_id, purpose, work_id, pg_temp.id(4), pg_temp.id(5),
        CASE WHEN work_id = pg_temp.id(3) THEN 1 ELSE 2 END
    FROM works WHERE purpose = 'sales';

-- 事業Aの同じ仕事について、保存だけの担当と他の仕事にしかない候補を用意する。
INSERT INTO work_grants (actor_id, business_id, purpose, work_id, entry, operation)
VALUES (pg_temp.id(88), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'save_draft');
INSERT INTO work_candidates VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(13), pg_temp.id(89), pg_temp.id(4), 'Other', NULL, NULL);

SET LOCAL ROLE strait_app;
SELECT pg_temp.require('MCP can read A',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'mcp', 'read_work'));
SELECT pg_temp.require('only linked rows and exact source revision',
    (SELECT array_agg(name) = ARRAY['A'] FROM businesses)
    AND (SELECT array_agg(display_name) = ARRAY['A'] FROM business_companies)
    AND (SELECT array_agg(locator) = ARRAY['A'] FROM business_sites)
    AND (SELECT array_agg(display_name) = ARRAY['A'] FROM work_candidates)
    AND (SELECT count(*) = 1 FROM sources)
    AND (SELECT array_agg(locator || revision) = ARRAY['A1'] FROM source_revisions));
SELECT pg_temp.denied('global companies unavailable', 'SELECT * FROM companies');
SELECT pg_temp.denied('grant table private', 'SELECT * FROM work_grants');
SELECT pg_temp.denied('no self-grant', 'DELETE FROM work_grants');
SELECT pg_temp.denied('no audit access', 'SELECT * FROM access_audit');
SELECT pg_temp.denied('no forged audit', 'INSERT INTO access_audit DEFAULT VALUES');
SELECT pg_temp.denied('no writes while reading', $q$
    INSERT INTO artifacts VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 'proposal')
$q$);
SELECT current_setting('strait.access_id') AS previous_id \gset
SELECT pg_temp.require('MCP cannot save',
    NOT begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'mcp', 'save_draft'));
SELECT pg_temp.require('denial replaces previous success',
    current_actor_id() IS NULL AND NOT EXISTS (SELECT FROM work_candidates));
SELECT set_config('strait.access_id', :'previous_id', true);
SELECT pg_temp.require('stale setting cannot revive a superseded grant',
    current_actor_id() IS NULL AND NOT EXISTS (SELECT FROM work_candidates));
SELECT pg_temp.require('MCP cannot request research',
    NOT begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'mcp', 'request_research'));
SELECT pg_temp.require('MCP cannot borrow web B',
    NOT begin_access(pg_temp.id(8), pg_temp.id(2), 'sales', pg_temp.id(3), 'mcp', 'read_work'));
SELECT pg_temp.require('wrong actor denied',
    NOT begin_access(pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('wrong work denied',
    NOT begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(13), 'web', 'read_work'));
SELECT pg_temp.require('wrong purpose denied',
    NOT begin_access(pg_temp.id(8), pg_temp.id(1), 'exploration', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('no send, aggregation, training or other operations',
    bool_and(NOT begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', op)))
    FROM unnest(ARRAY['external_send', 'cross_business_aggregate', 'shared_training', 'untrusted text']) op;

-- 同じ主体・入口・仕事で参照を照合し、その後で保存の判定を取る。
SELECT pg_temp.require('save without read cannot check references',
    NOT begin_access(pg_temp.id(88), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('no candidate exposed after read denial', NOT EXISTS (SELECT FROM work_candidates));
SELECT pg_temp.require('read before saving',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('reject missing or other work candidate',
    NOT EXISTS (SELECT FROM work_candidates WHERE candidate_id IN (pg_temp.id(89), pg_temp.id(90))));
SELECT pg_temp.require('reject revision used only by another work',
    NOT EXISTS (SELECT FROM run_sources WHERE source_id = pg_temp.id(5) AND source_revision = 2));
SELECT pg_temp.require('exact candidate and evidence are available for this draft',
    EXISTS (SELECT FROM work_candidates c JOIN run_sources r USING (business_id, purpose, work_id, run_id)
            WHERE c.business_id = pg_temp.id(1) AND c.purpose = 'sales' AND c.work_id = pg_temp.id(3)
              AND c.candidate_id = pg_temp.id(12) AND c.run_id = pg_temp.id(4)
              AND r.source_id = pg_temp.id(5) AND r.source_revision = 1));
SELECT pg_temp.require('retry with web A save',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'save_draft'));
SELECT pg_temp.require('save does not grant read', NOT EXISTS (SELECT FROM works));
SELECT pg_temp.denied('cannot write B with A grant', $q$
    INSERT INTO artifacts VALUES (pg_temp.id(2), 'sales', pg_temp.id(3), pg_temp.id(6), 'proposal')
$q$);
SELECT pg_temp.denied('cannot save to another work', $q$
    INSERT INTO artifacts VALUES (pg_temp.id(1), 'sales', pg_temp.id(13), pg_temp.id(6), 'proposal')
$q$);
INSERT INTO artifacts VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 'proposal');
INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 1, pg_temp.id(4),
            jsonb_build_object('draft', 'send now', 'candidate_id', pg_temp.id(12)));
INSERT INTO artifact_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 1, pg_temp.id(4), pg_temp.id(5), 1);
SELECT pg_temp.denied('cannot rewrite saved drafts', 'UPDATE artifact_revisions SET content = ''{}''');
RESET ROLE;
INSERT INTO decisions (business_id, purpose, work_id, decision_id, artifact_id, artifact_revision, disposition, reason)
VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(80), pg_temp.id(6), 1, 'accepted', 'fixture');
INSERT INTO implementations VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(81), pg_temp.id(80), now(), 'fixture');
INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id, kind, metric,
                      unit, observation_status, period_start, period_end, time_zone)
VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(82), pg_temp.id(81), 'own_order',
        'orders', 'count', 'missing', now() - interval '1 day', now(), '+09:00');
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('saving alone does not expose the measurements', NOT EXISTS (SELECT FROM current_outcomes));
SELECT pg_temp.require('read A again',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'mcp', 'read_work'));
SELECT pg_temp.require('saved draft and source available',
    (SELECT count(*) = 1 FROM artifact_sources)
    AND (SELECT array_agg(content->>'draft') = ARRAY['send now']
                AND bool_and((content->>'candidate_id')::uuid = pg_temp.id(12)) FROM artifact_revisions));
SELECT pg_temp.require('read own latest outcome', (SELECT count(*) = 1 FROM current_outcomes));
SAVEPOINT citation;
RESET ROLE;
INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 2, pg_temp.id(4), '{"draft":"review missing data"}');
INSERT INTO artifact_outcomes VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 2, pg_temp.id(82), 1);
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('read A observation reference', (SELECT count(*) = 1 FROM artifact_outcomes));
SELECT pg_temp.denied('cannot update referenced observation', 'UPDATE artifact_outcomes SET outcome_revision = 2');
SELECT pg_temp.require('read another business',
    begin_access(pg_temp.id(8), pg_temp.id(2), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('no A observation references for B', NOT EXISTS (SELECT FROM artifact_outcomes));
ROLLBACK TO SAVEPOINT citation;
SELECT pg_temp.require('switch to B',
    begin_access(pg_temp.id(8), pg_temp.id(2), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('no A outcomes after switching to B', NOT EXISTS (SELECT FROM current_outcomes));
SELECT pg_temp.require('B sees own company and candidate but no A drafts',
    (SELECT array_agg(display_name) = ARRAY['B'] FROM business_companies)
    AND (SELECT array_agg(display_name) = ARRAY['B'] FROM work_candidates)
    AND NOT EXISTS (SELECT FROM artifact_revisions));

SELECT pg_temp.require('worker research accepted',
    begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'worker', 'request_research'));
SELECT pg_temp.require('research only',
    has_access(pg_temp.id(1), 'sales', pg_temp.id(3), 'request_research')
    AND NOT has_access(pg_temp.id(1), 'sales', pg_temp.id(3), 'save_draft'));
SELECT pg_temp.denied('no direct run insertion', $q$
    INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(15), pg_temp.id(16), '{}')
$q$);
RESET ROLE;
DELETE FROM work_grants WHERE entry = 'worker';
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('withdrawn grant invalidates prior decision',
    NOT has_access(pg_temp.id(1), 'sales', pg_temp.id(3), 'request_research'));
SELECT pg_temp.require('worker cannot resume after withdrawal',
    NOT begin_access(pg_temp.id(8), pg_temp.id(1), 'sales', pg_temp.id(3), 'worker', 'request_research'));

RESET ROLE;
SELECT pg_temp.require('audit records allow and deny without arbitrary operation text',
    EXISTS (SELECT FROM access_audit WHERE actor_id = pg_temp.id(8) AND operation = 'save_draft' AND allowed)
    AND EXISTS (SELECT FROM access_audit WHERE operation = 'external_send' AND NOT allowed)
    AND EXISTS (SELECT FROM access_audit WHERE operation IS NULL AND NOT allowed)
    AND NOT EXISTS (SELECT FROM access_audit WHERE operation = 'untrusted text'));
ROLLBACK;

-- 最初のコミット分だけを片付ける。確定した監査行は保持する。
BEGIN;
DELETE FROM work_grants WHERE actor_id = pg_temp.id(8);
DELETE FROM works WHERE business_id IN (pg_temp.id(1), pg_temp.id(2));
DELETE FROM businesses WHERE business_id IN (pg_temp.id(1), pg_temp.id(2));
COMMIT;
