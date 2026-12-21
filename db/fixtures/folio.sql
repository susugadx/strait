-- 手動の集客・顧客運用を試すための架空資料。通常の移行には含めない。
BEGIN;
SET LOCAL search_path=pg_catalog,strait,pg_temp;
CREATE TEMP TABLE settings ON COMMIT DROP AS
SELECT :'business'::uuid AS business, :'work'::uuid AS task, :'web'::uuid AS web, :'mcp'::uuid AS mcp,
       :'purpose'::text AS purpose, :'revision'::integer AS rev,
       :'before'::jsonb AS first_period, :'after'::jsonb AS second_period;
DO $$
DECLARE
    cfg settings%ROWTYPE := (SELECT s FROM settings s);
    acq boolean := cfg.purpose='acquisition';
    batch uuid := gen_random_uuid();
    date_read timestamptz := '2026-12-16T09:00:00+09:00'::timestamptz + (cfg.rev-1) * interval '1 day';
    prior uuid := '00000000-0000-4000-8000-000000000302';
    changed uuid := CASE WHEN acq THEN '00000000-0000-4000-8000-000000000051'::uuid
                        ELSE '00000000-0000-4000-8000-000000000303'::uuid END;
BEGIN
    IF current_database()<>'strait_lab' OR cfg.purpose NOT IN ('acquisition','client_operations')
       OR cfg.rev NOT IN (1,2) THEN RAISE EXCEPTION 'local fixture only'; END IF;
    IF cfg.rev=1 THEN
        INSERT INTO works (business_id,purpose,work_id,objective)
            VALUES(cfg.business,cfg.purpose,cfg.task,CASE WHEN acq THEN '予約前の疑問に答える'
                   ELSE 'フォームの計測と実受付を確かめる' END);
        INSERT INTO work_grants (actor_id,business_id,purpose,work_id,entry,operation) VALUES
            (cfg.web,cfg.business,cfg.purpose,cfg.task,'web','read_work'),
            (cfg.web,cfg.business,cfg.purpose,cfg.task,'web','save_draft'),
            (cfg.mcp,cfg.business,cfg.purpose,cfg.task,'mcp','read_work');
        INSERT INTO sources VALUES(cfg.business,cfg.purpose,changed);
        IF NOT acq THEN
            INSERT INTO sources VALUES(cfg.business,cfg.purpose,prior);
            INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content,
                                          period_start,period_end,time_zone)
                VALUES(cfg.business,cfg.purpose,prior,1,'架空の受付集計',date_read,'架空資料の比較用',cfg.first_period,
                    '2026-12-01T00:00:00+09:00','2026-12-08T00:00:00+09:00','+09:00');
        END IF;
    END IF;
    IF acq THEN
        INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content)
        VALUES(cfg.business,cfg.purpose,changed,cfg.rev,'架空の相談メモ',date_read,'架空資料の比較用',
               to_jsonb(CASE WHEN cfg.rev=1 THEN '予約前に所要時間と日程の変更方法を知りたい。'
                             ELSE '予約前に所要時間と日程変更の期限を知りたい。' END));
    ELSE
        INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content,
                                      period_start,period_end,time_zone)
        VALUES(cfg.business,cfg.purpose,changed,cfg.rev,'架空の受付集計',date_read,'架空資料の比較用',cfg.second_period,
               '2026-12-08T00:00:00+09:00','2026-12-15T00:00:00+09:00','+09:00');
    END IF;
    INSERT INTO work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
        VALUES(cfg.business,cfg.purpose,cfg.task,batch,gen_random_uuid(),date_read,'{"kind":"editorial_sources"}');
    INSERT INTO run_sources VALUES(cfg.business,cfg.purpose,cfg.task,batch,changed,cfg.rev);
    -- メモの訂正では比較に使える既存の版も、同じ仕事から今回の資料組に含める。
    IF acq THEN
        INSERT INTO run_sources
        SELECT DISTINCT business_id,purpose,work_id,batch,source_id,source_revision
        FROM run_sources
        WHERE (business_id,purpose,work_id,source_id)=(cfg.business,cfg.purpose,cfg.task,changed)
          AND source_revision<cfg.rev;
    END IF;
    IF NOT acq THEN INSERT INTO run_sources VALUES(cfg.business,cfg.purpose,cfg.task,batch,prior,1); END IF;
END $$;
COMMIT;
