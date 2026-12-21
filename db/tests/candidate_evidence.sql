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

CREATE FUNCTION pg_temp.expect_error(label text, statement text, expected_state text, expected_constraint text DEFAULT NULL)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    actual_state text;
    actual_constraint text;
BEGIN
    BEGIN
        EXECUTE statement;
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS actual_state = RETURNED_SQLSTATE, actual_constraint = CONSTRAINT_NAME;
    END;
    PERFORM pg_temp.require(label, actual_state = expected_state
        AND (expected_constraint IS NULL OR actual_constraint = expected_constraint));
END;
$$;

INSERT INTO businesses VALUES (pg_temp.id(1), '架空事業A'), (pg_temp.id(2), '架空事業B');
INSERT INTO works (business_id, purpose, work_id, objective) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), '営業比較'),
    (pg_temp.id(1), 'sales', pg_temp.id(4), '別の仕事'),
    (pg_temp.id(1), 'exploration', pg_temp.id(3), '別の目的'),
    (pg_temp.id(2), 'sales', pg_temp.id(3), '別の事業');
INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input)
    SELECT business_id, purpose, work_id, pg_temp.id(5), pg_temp.id(7), '{}' FROM works;
INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), pg_temp.id(8), '{}');

-- 同じ表示名と識別子をスコープをまたいで再利用し、結合条件の欠落を検出する。
INSERT INTO work_candidates (business_id, purpose, work_id, candidate_id, run_id, display_name)
    SELECT business_id, purpose, work_id, pg_temp.id(11), pg_temp.id(5), '架空の青店' FROM works;
INSERT INTO work_candidates (business_id, purpose, work_id, candidate_id, run_id, display_name) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(12), pg_temp.id(5), '架空の青店'),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(13), pg_temp.id(6), '架空の青店'),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(14), pg_temp.id(5), '旧候補'),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(15), pg_temp.id(5), '根拠未登録');

INSERT INTO sources (business_id, purpose, source_id)
    SELECT DISTINCT business_id, purpose, pg_temp.id(21) FROM works;
INSERT INTO sources (business_id, purpose, source_id) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(22)),
    (pg_temp.id(1), 'sales', pg_temp.id(23)),
    (pg_temp.id(1), 'sales', pg_temp.id(24));
INSERT INTO source_revisions
    (business_id, purpose, source_id, revision, locator, retrieved_at, usage_terms, content)
    SELECT business_id, purpose, source_id, 1, 'https://source.example.invalid/first',
        '2026-12-15T10:00:00+09:00', '架空資料の比較用', '{}' FROM sources;
INSERT INTO source_revisions
    (business_id, purpose, source_id, revision, locator, retrieved_at, usage_terms, content)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(21), 2, 'https://source.example.invalid/corrected',
        '2026-12-17T10:00:00+09:00', '架空資料の比較用', '{}');
INSERT INTO run_sources
    SELECT business_id, purpose, work_id, pg_temp.id(5), pg_temp.id(21), 1 FROM works;
INSERT INTO run_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(5), pg_temp.id(22), 1),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(5), pg_temp.id(23), 1),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), pg_temp.id(21), 2),
    (pg_temp.id(1), 'sales', pg_temp.id(4), pg_temp.id(5), pg_temp.id(24), 1);

INSERT INTO candidate_details
    SELECT business_id, purpose, work_id, pg_temp.id(11), pg_temp.id(5), '2026-12-15T10:30:00+09:00',
        '公開案内に電話予約の記載がある。', ARRAY['オンライン予約の導入状況'],
        CASE WHEN (business_id,purpose,work_id) = (pg_temp.id(1),'sales',pg_temp.id(3)) THEN 2 ELSE 1 END
    FROM works;
INSERT INTO candidate_details VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(12), pg_temp.id(5),
        '2026-12-16T10:30:00+09:00', '公開案内に予約フォームの記載がある。', ARRAY['予約受付件数'], 1),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(13), pg_temp.id(6),
        '2026-12-17T10:30:00+09:00', '予約窓口は訂正版を参照。', ARRAY[]::text[], 1),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(15), pg_temp.id(5),
        '2026-12-17T10:30:00+09:00', '仮説の根拠は未登録。', ARRAY[]::text[], 0);

INSERT INTO candidate_sources
    SELECT business_id, purpose, work_id, pg_temp.id(11), pg_temp.id(5), source_count, pg_temp.id(21), 1
    FROM candidate_details WHERE candidate_id = pg_temp.id(11);
INSERT INTO candidate_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(11), pg_temp.id(5), 1, pg_temp.id(23), 1),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(12), pg_temp.id(5), 1, pg_temp.id(22), 1),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(13), pg_temp.id(6), 1, pg_temp.id(21), 2);

SET CONSTRAINTS candidate_evidence_complete IMMEDIATE;
SELECT pg_temp.expect_error('必要な出典が足りないまま確定できない', $case$
    INSERT INTO candidate_details VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(14), pg_temp.id(5),
        '2026-12-17T10:30:00+09:00', '架空の根拠', ARRAY[]::text[], 1)
$case$, '23514');
SELECT pg_temp.expect_error('確定後に同じ実行内の別候補の根拠を追加できない', $case$
    INSERT INTO candidate_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(11), pg_temp.id(5),
        3, pg_temp.id(22), 1)
$case$, '23514');
SELECT pg_temp.expect_error('補足情報を候補と別の実行に置けない', $case$
    INSERT INTO candidate_details VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(14), pg_temp.id(6),
        '2026-12-17T10:30:00+09:00', '架空の根拠', ARRAY[]::text[], 0)
$case$, '23503', 'candidate_details_candidate_fk');
SELECT pg_temp.expect_error('根拠を候補と別の実行に置けない', $case$
    INSERT INTO candidate_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(11), pg_temp.id(6),
        3, pg_temp.id(21), 2)
$case$, '23503', 'candidate_sources_candidate_fk');
SELECT pg_temp.expect_error('候補の実行で使っていない出典版を引用できない', $case$
    INSERT INTO candidate_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(11), pg_temp.id(5),
        3, pg_temp.id(21), 2)
$case$, '23503', 'candidate_sources_run_source_fk');
SELECT pg_temp.expect_error('実行 ID が同じ別の仕事の出典を引用できない', $case$
    INSERT INTO candidate_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(11), pg_temp.id(5),
        3, pg_temp.id(24), 1)
$case$, '23503', 'candidate_sources_run_source_fk');
SELECT pg_temp.expect_error('候補内の出典位置を重複できない', $case$
    INSERT INTO candidate_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(11), pg_temp.id(5),
        1, pg_temp.id(22), 1)
$case$, '23505', 'candidate_sources_pkey');
SELECT pg_temp.expect_error('既存候補の確認内容を更新できない', $case$
    UPDATE candidate_details SET proposal_basis = '更新'
$case$, '55000');
SELECT pg_temp.expect_error('既存候補の出典との対応を削除できない', $case$
    DELETE FROM candidate_sources
$case$, '55000');

-- 0003 までの列だけで保存された旧宛先への提案と、補足のある候補への提案が同居する。
INSERT INTO artifacts VALUES
    (pg_temp.id(1),'sales',pg_temp.id(3),pg_temp.id(41),'proposal'),
    (pg_temp.id(1),'sales',pg_temp.id(3),pg_temp.id(42),'proposal');
INSERT INTO artifact_revisions (business_id,purpose,work_id,artifact_id,revision,run_id,content)
    SELECT business_id,purpose,work_id,artifact_id,1,pg_temp.id(5),
        jsonb_build_object('candidate_id',CASE WHEN artifact_id=pg_temp.id(41) THEN pg_temp.id(14)
                                              ELSE pg_temp.id(11) END,'proposal','当時の提案')
    FROM artifacts;
INSERT INTO artifact_sources
    SELECT business_id,purpose,work_id,artifact_id,1,pg_temp.id(5),pg_temp.id(21),1 FROM artifacts;

INSERT INTO work_grants (actor_id, business_id, purpose, work_id, entry, operation) VALUES
    (pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'),
    (pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'save_draft');

SET LOCAL ROLE strait_app;
SELECT pg_temp.require('判定前は補足情報・出典・ビューを読めない',
    NOT EXISTS (SELECT FROM candidate_details) AND NOT EXISTS (SELECT FROM candidate_sources)
    AND NOT EXISTS (SELECT FROM work_candidate_evidence));
SELECT pg_temp.require('別の入口では閲覧許可を使えない',
    NOT begin_access(pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'mcp', 'read_work'));
SELECT pg_temp.require('Web の仕事の閲覧を許可',
    begin_access(pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));
SELECT pg_temp.require('旧提案も残して、補足不足の宛先を識別できる',
    (SELECT count(*) = 2 AND count(source_count) = 1 AND count(candidate_id) = 2
         FROM saved_sales_recipients)
    AND (SELECT r.candidate_id = pg_temp.id(14) AND r.display_name = '旧候補' AND r.source_count IS NULL
              AND r.content->>'proposal' = '当時の提案' AND s.source_id = pg_temp.id(21) AND s.source_revision = 1
         FROM saved_sales_recipients r JOIN artifact_sources s
         ON (s.business_id,s.purpose,s.work_id,s.artifact_id,s.artifact_revision)
          = (r.business_id,r.purpose,r.work_id,r.artifact_id,r.revision)
         WHERE r.artifact_id = pg_temp.id(41) AND r.revision = 1));
SELECT pg_temp.require('補足情報・出典・ビューは選んだ事業・目的・仕事だけ',
    (SELECT count(*) = 4 FROM candidate_details)
    AND (SELECT count(*) = 4 FROM candidate_sources)
    AND (SELECT count(*) = 5 AND bool_and((business_id, purpose, work_id) = (pg_temp.id(1), 'sales', pg_temp.id(3)))
         FROM work_candidate_evidence));
SELECT pg_temp.require('同一実行の同名候補でも補足情報と対応する出典が異なる',
    (SELECT array_agg(source_id ORDER BY position) = ARRAY[pg_temp.id(23), pg_temp.id(21)]
            AND bool_and(display_name = '架空の青店'
                AND checked_at = '2026-12-15T10:30:00+09:00'
                AND proposal_basis = '公開案内に電話予約の記載がある。'
                AND unverified = ARRAY['オンライン予約の導入状況'])
         FROM work_candidate_evidence WHERE candidate_id = pg_temp.id(11))
    AND (SELECT (display_name, run_id, checked_at, proposal_basis, unverified, position, source_id) =
            ('架空の青店', pg_temp.id(5), '2026-12-16T10:30:00+09:00',
             '公開案内に予約フォームの記載がある。', ARRAY['予約受付件数'], 1, pg_temp.id(22))
         FROM work_candidate_evidence WHERE candidate_id = pg_temp.id(12)));
SELECT pg_temp.require('訂正後も旧 ID の出典版・取得日時を復元できる',
    (SELECT (source_revision, acquired_at, locator) = (1, '2026-12-15T10:00:00+09:00',
                'https://source.example.invalid/first')
         FROM work_candidate_evidence WHERE candidate_id = pg_temp.id(11) AND source_id = pg_temp.id(21))
    AND (SELECT (source_id, source_revision, acquired_at, locator) =
            (pg_temp.id(21), 2, '2026-12-17T10:00:00+09:00', 'https://source.example.invalid/corrected')
         FROM work_candidate_evidence WHERE candidate_id = pg_temp.id(13)));
SELECT pg_temp.require('旧候補の不足情報を推測しない',
    (SELECT count(*) = 2 FROM work_candidates WHERE candidate_id IN (pg_temp.id(14), pg_temp.id(15)))
    AND NOT EXISTS (SELECT FROM work_candidate_evidence WHERE candidate_id = pg_temp.id(14)));
SELECT pg_temp.require('出典0件と記録した候補は補足情報を読み戻せる',
    (SELECT source_count = 0 AND position IS NULL AND source_id IS NULL AND source_revision IS NULL
          AND locator IS NULL AND acquired_at IS NULL AND proposal_basis = '仮説の根拠は未登録。'
          AND checked_at = '2026-12-17T10:30:00+09:00' AND unverified = ARRAY[]::text[]
     FROM work_candidate_evidence WHERE candidate_id = pg_temp.id(15)));
SELECT pg_temp.require('アプリは新しい表とビューを変更できない',
    NOT EXISTS (
        SELECT FROM (VALUES ('candidate_details'), ('candidate_sources'), ('work_candidate_evidence'),
                            ('saved_sales_recipients')) AS objects(name)
        WHERE has_table_privilege(name, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
    ));
SELECT pg_temp.expect_error('閲覧の許可で補足情報を追加できない', $case$
    INSERT INTO candidate_details VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(14), pg_temp.id(5),
        '2026-12-17T10:30:00+09:00', '架空の根拠', ARRAY[]::text[], 0)
$case$, '42501');
SELECT pg_temp.require('下書き保存は許可',
    begin_access(pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'save_draft'));
SELECT pg_temp.require('下書き保存の許可では補足情報・出典・ビューを読めない',
    NOT EXISTS (SELECT FROM candidate_details) AND NOT EXISTS (SELECT FROM candidate_sources)
    AND NOT EXISTS (SELECT FROM work_candidate_evidence));
SELECT pg_temp.require('撤回前の再読取が可能',
    begin_access(pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));

RESET ROLE;
DELETE FROM work_grants WHERE actor_id = pg_temp.id(9) AND operation = 'read_work';
SET LOCAL ROLE strait_app;
SELECT pg_temp.require('閲覧の撤回後は以前の許可で補足情報・出典・ビューを読めない',
    NOT EXISTS (SELECT FROM saved_sales_recipients) AND
    NOT EXISTS (SELECT FROM candidate_details) AND NOT EXISTS (SELECT FROM candidate_sources)
    AND NOT EXISTS (SELECT FROM work_candidate_evidence));
SELECT pg_temp.require('閲覧の撤回後は仕事を開き直せない',
    NOT begin_access(pg_temp.id(9), pg_temp.id(1), 'sales', pg_temp.id(3), 'web', 'read_work'));

ROLLBACK;
