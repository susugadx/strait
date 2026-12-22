\set ON_ERROR_STOP on
\encoding UTF8
BEGIN;
SET LOCAL search_path = pg_catalog, pg_temp;

DO $$
BEGIN
    IF current_database() <> 'strait_rank_lab' THEN
        RAISE EXCEPTION '架空試験専用の strait_rank_lab に接続してください';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_extension AS e
        JOIN pg_namespace AS n ON n.oid = e.extnamespace
        WHERE e.extname = 'vector' AND n.nspname = 'public'
    ) THEN
        RAISE EXCEPTION '試験用 DB の public スキーマに vector 拡張を用意してください';
    END IF;
END;
$$;

CREATE FUNCTION pg_temp.require(label text, satisfied boolean) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF satisfied IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'FAIL: %', label;
    END IF;
    RAISE NOTICE 'PASS: %', label;
END;
$$;

-- Rust の架空試験で末尾をゼロ埋めした ID を整数で表す。
CREATE TEMP TABLE ranking_documents (
    business_id integer NOT NULL,
    work_id integer NOT NULL,
    purpose text NOT NULL,
    source_id integer NOT NULL,
    revision integer NOT NULL,
    region text NOT NULL,
    kind text NOT NULL,
    original text NOT NULL,
    model_version text NOT NULL,
    embedding public.vector(2) NOT NULL,
    PRIMARY KEY (business_id, work_id, purpose, source_id, revision)
);

-- 呼出側から渡される仕事と利用可能な版を架空の表で表す。
CREATE TEMP TABLE ranking_access (
    business_id integer NOT NULL,
    work_id integer NOT NULL,
    purpose text NOT NULL,
    source_id integer NOT NULL,
    revision integer NOT NULL,
    allowed boolean NOT NULL DEFAULT true,
    PRIMARY KEY (business_id, work_id, purpose, source_id)
);
CREATE TEMP TABLE ranking_query (work_id integer PRIMARY KEY);
INSERT INTO ranking_query VALUES (2);

CREATE TEMP VIEW ranking_results AS
WITH eligible AS MATERIALIZED (
    SELECT d.source_id, d.revision, d.original, d.model_version, d.embedding
    FROM ranking_documents AS d
    JOIN ranking_query AS q USING (work_id)
    JOIN ranking_access AS a USING (business_id, work_id, purpose, source_id, revision)
    WHERE d.business_id = 1 AND d.purpose = 'client_operations' AND a.allowed
      AND d.region = '北区' AND d.kind = 'original' AND strpos(d.original, '練習用') = 0
),
full_text_scores AS (
    SELECT e.source_id, (
        SELECT count(DISTINCT term)
        FROM (VALUES ('受付'), ('減少')) AS terms(term)
        WHERE strpos(e.original, term) > 0
    ) AS matches
    FROM eligible AS e
),
full_text_ranks AS (
    SELECT source_id, row_number() OVER (ORDER BY matches DESC, source_id) AS rank
    FROM full_text_scores WHERE matches > 0
    ORDER BY rank LIMIT 8
),
-- 架空モデルを一つに固定し、版が一致する原文だけで距離を計算する。
compatible AS MATERIALIZED (
    SELECT source_id, embedding FROM eligible WHERE model_version = '1'
),
comparisons AS MATERIALIZED (
    SELECT source_id, embedding OPERATOR(public.<=>) '[1,0]'::public.vector(2) AS distance
    FROM compatible
),
usable_distances AS (
    SELECT source_id, distance FROM comparisons WHERE distance BETWEEN 0 AND 2
),
semantic_ranks AS (
    SELECT source_id, row_number() OVER (ORDER BY distance, source_id) AS rank
    FROM usable_distances WHERE distance < 1.0
    ORDER BY rank LIMIT 8
)
SELECT e.source_id, e.revision, e.original, f.rank AS full_text_rank,
       c.source_id IS NOT NULL AS semantic_compared, s.rank AS semantic_rank,
       coalesce(1.0::double precision / (60 + f.rank), 0.0)
         + coalesce(1.0::double precision / (60 + s.rank), 0.0) AS score
FROM eligible AS e
LEFT JOIN full_text_ranks AS f USING (source_id)
LEFT JOIN usable_distances AS c USING (source_id)
LEFT JOIN semantic_ranks AS s USING (source_id);

INSERT INTO ranking_documents VALUES
    (1, 2, 'client_operations', 101, 2, '北区', 'original',
        '先月分。受付は減少していない。ただし祝日は未集計。受付台帳より。', '1', '[3,4]'),
    (1, 2, 'client_operations', 102, 2, '北区', 'original', '窓口への相談件数は横ばい。', '1', '[1,0]'),
    (1, 2, 'client_operations', 103, 2, '北区', 'original', '計測イベントは減少。', '1', '[0,1]');
INSERT INTO ranking_access (business_id, work_id, purpose, source_id, revision)
SELECT business_id, work_id, purpose, source_id, revision FROM ranking_documents;

DO $$
BEGIN
    PERFORM pg_temp.require('部分文字列の全文順位は 101、103', ARRAY(
        SELECT source_id FROM ranking_results WHERE full_text_rank IS NOT NULL ORDER BY full_text_rank
    ) = ARRAY[101, 103]);
    PERFORM pg_temp.require('正のコサイン類似度の順位は 102、101', ARRAY(
        SELECT source_id FROM ranking_results WHERE semantic_rank IS NOT NULL ORDER BY semantic_rank
    ) = ARRAY[102, 101]);
    PERFORM pg_temp.require('103 は比較済みで意味順位なし', (
        SELECT semantic_compared AND semantic_rank IS NULL FROM ranking_results WHERE source_id = 103
    ));
    PERFORM pg_temp.require('RRF 順位は 101、102、103', ARRAY(
        SELECT source_id FROM ranking_results WHERE score > 0 ORDER BY score DESC, source_id
    ) = ARRAY[101, 102, 103]);
    PERFORM pg_temp.require('101 は第2版の原文と両経路の得点を返す', (
        SELECT revision = 2 AND original = '先月分。受付は減少していない。ただし祝日は未集計。受付台帳より。'
            AND score = 1.0::double precision / 61 + 1.0::double precision / 62
        FROM ranking_results WHERE source_id = 101
    ));
END;
$$;
CREATE TEMP TABLE ranking_baseline AS SELECT * FROM ranking_results;

-- 別事業、別仕事、別目的、旧版、未許可、地域違い、除外語、転載、仮説。
-- どの行も意味類似度は最高で、絞り込みを省くと順位や比較結果が変わる。
INSERT INTO ranking_documents VALUES
    (2, 2, 'client_operations', 101, 2, '北区', 'original', '受付は減少。', '1', '[1,0]'),
    (1, 3, 'client_operations', 101, 2, '北区', 'original', '受付は減少。', '1', '[1,0]'),
    (1, 2, 'sales',             101, 2, '北区', 'original', '受付は減少。', '1', '[1,0]'),
    (1, 2, 'client_operations', 101, 1, '北区', 'original', '受付は減少。', '1', '[1,0]'),
    (1, 2, 'client_operations', 104, 2, '北区', 'original', '受付は減少。', '1', '[1,0]'),
    (1, 2, 'client_operations', 105, 2, '北区西', 'original', '受付は減少。', '1', '[1,0]'),
    (1, 2, 'client_operations', 106, 2, '北区', 'original', '受付は減少（練習用）。', '1', '[1,0]'),
    (1, 2, 'client_operations', 107, 2, '北区', 'reprint', '受付は減少。', '1', '[1,0]'),
    (1, 2, 'client_operations', 108, 2, '北区', 'hypothesis', '受付は減少。', '1', '[1,0]');
INSERT INTO ranking_access (business_id, work_id, purpose, source_id, revision)
SELECT business_id, work_id, purpose, source_id, revision FROM ranking_documents
WHERE source_id BETWEEN 105 AND 108 OR business_id = 2 OR work_id = 3 OR purpose = 'sales';

DO $$
BEGIN
    PERFORM pg_temp.require('対象外の追加後も原文・順位・比較可否が同じ', NOT EXISTS (
        (SELECT * FROM ranking_results EXCEPT ALL SELECT * FROM ranking_baseline)
        UNION ALL
        (SELECT * FROM ranking_baseline EXCEPT ALL SELECT * FROM ranking_results)
    ));
END;
$$;

UPDATE ranking_documents SET model_version = '2'
WHERE business_id = 1 AND work_id = 2 AND purpose = 'client_operations' AND source_id = 101 AND revision = 2;
DO $$
BEGIN
    PERFORM pg_temp.require('モデル版が異なる 101 は全文1位のまま比較しない', (
        SELECT full_text_rank = 1 AND NOT semantic_compared AND semantic_rank IS NULL
        FROM ranking_results WHERE source_id = 101
    ));
END;
$$;
UPDATE ranking_documents SET model_version = '1'
WHERE business_id = 1 AND work_id = 2 AND purpose = 'client_operations' AND source_id = 101 AND revision = 2;

-- 全文には一致するが、長さがゼロのベクトルから距離は求められない。
UPDATE ranking_documents SET embedding = '[0,0]'
WHERE business_id = 1 AND work_id = 2 AND purpose = 'client_operations' AND source_id = 101 AND revision = 2;
DO $$
BEGIN
    PERFORM pg_temp.require('ゼロベクトルの 101 は全文1位を保ち、比較済みには数えない', (
        SELECT full_text_rank = 1 AND NOT semantic_compared AND semantic_rank IS NULL
            AND score = 1.0::double precision / 61
        FROM ranking_results WHERE source_id = 101
    ));
END;
$$;
UPDATE ranking_documents SET embedding = '[3,4]'
WHERE business_id = 1 AND work_id = 2 AND purpose = 'client_operations' AND source_id = 101 AND revision = 2;

-- 原文とベクトルを残したまま、再検索時の利用許可だけを撤回する。
UPDATE ranking_access SET allowed = false
WHERE business_id = 1 AND work_id = 2 AND purpose = 'client_operations' AND source_id = 102;
DO $$
BEGIN
    PERFORM pg_temp.require('撤回した 102 は結果と比較から外れ、101 が意味1位になる', ARRAY(
        SELECT source_id FROM ranking_results ORDER BY score DESC, source_id
    ) = ARRAY[101, 103] AND (
        SELECT semantic_rank = 1 FROM ranking_results WHERE source_id = 101
    ));
END;
$$;
UPDATE ranking_access SET allowed = false
WHERE business_id = 1 AND work_id = 2 AND purpose = 'client_operations';
DO $$
BEGIN
    PERFORM pg_temp.require('同じ仕事の全出典を撤回すると結果0件', NOT EXISTS (
        SELECT 1 FROM ranking_results
    ));
END;
$$;

-- 9件が意味同点。全文で1位の 18 は意味の上位8件から外れても比較済み。
UPDATE ranking_query SET work_id = 4;
INSERT INTO ranking_documents
SELECT 1, 4, 'client_operations', n, 2, '北区', 'original',
       CASE WHEN n = 18 THEN '受付が減少。' ELSE '受付。' END, '1', '[1,0]'::public.vector(2)
FROM generate_series(18, 10, -1) AS ids(n);
INSERT INTO ranking_access (business_id, work_id, purpose, source_id, revision)
SELECT business_id, work_id, purpose, source_id, revision FROM ranking_documents WHERE work_id = 4;

DO $$
BEGIN
    PERFORM pg_temp.require('全文の上位8件は 18、10 から16', ARRAY(
        SELECT source_id FROM ranking_results WHERE full_text_rank IS NOT NULL ORDER BY full_text_rank
    ) = ARRAY[18, 10, 11, 12, 13, 14, 15, 16]);
    PERFORM pg_temp.require('意味同点9件を比較し出典順で 10 から17に順位を付ける', ARRAY(
        SELECT source_id FROM ranking_results WHERE semantic_rank IS NOT NULL ORDER BY semantic_rank
    ) = ARRAY[10, 11, 12, 13, 14, 15, 16, 17] AND (
        SELECT count(*) = 9 AND bool_and(semantic_compared) FROM ranking_results
    ));
    PERFORM pg_temp.require('意味順位なしの 18 も全文の得点で RRF に残る', ARRAY(
        SELECT source_id FROM ranking_results WHERE score > 0 ORDER BY score DESC, source_id
    ) = ARRAY[10, 11, 12, 13, 14, 15, 16, 18, 17] AND (
        SELECT full_text_rank = 1 AND semantic_rank IS NULL AND score = 1.0::double precision / 61
        FROM ranking_results WHERE source_id = 18
    ));
END;
$$;

-- 直交付近。正の内積があっても距離が 1 に丸まれば意味順位に入らない。
UPDATE ranking_query SET work_id = 5;
INSERT INTO ranking_documents VALUES
    (1,5,'client_operations',110,2,'北区','original','比較だけ。','1','[1e-20,1]'),
    (1,5,'client_operations',111,2,'北区','original','受付。','1','[1e-20,1]'),
    (1,5,'client_operations',112,2,'北区','original','窓口の相談件数。','1','[1e-6,1]');
INSERT INTO ranking_access (business_id, work_id, purpose, source_id, revision)
SELECT business_id, work_id, purpose, source_id, revision FROM ranking_documents WHERE work_id = 5;

DO $$
BEGIN
    PERFORM pg_temp.require('距離1への丸めと語句一致を区別する', (
        SELECT count(*) = 3 AND bool_and(semantic_compared)
            AND array_agg(source_id ORDER BY source_id) FILTER (WHERE score > 0) = ARRAY[111,112]
            AND array_agg(source_id) FILTER (WHERE semantic_rank IS NOT NULL) = ARRAY[112]
        FROM ranking_results
    ));
END;
$$;

ROLLBACK;
