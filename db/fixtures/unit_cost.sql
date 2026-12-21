-- 顧客報告の架空の費用・受付明細。folio.sql で用意した隔離 DB に続く版を足す。
BEGIN;
SET LOCAL search_path=pg_catalog,strait,pg_temp;
DO $$ BEGIN
    IF current_database()<>'strait_lab' THEN RAISE EXCEPTION 'local fixture only'; END IF;
END $$;
CREATE TEMP TABLE unit_cost_settings ON COMMIT DROP AS
SELECT :'business'::uuid AS business, :'work'::uuid AS work, :'revision'::integer AS rev,
       :'before_id'::uuid AS before_id, :'after_id'::uuid AS after_id, :'after'::jsonb AS report,
       :'cost_id'::uuid AS cost_id, :'cost_revision'::integer AS cost_rev, :'cost'::jsonb AS cost,
       :'receptions_id'::uuid AS receptions_id, :'receptions_revision'::integer AS receptions_rev,
       :'receptions'::jsonb AS receptions, :'link_cost'::boolean AS link_cost;
DO $$
DECLARE
    cfg unit_cost_settings%ROWTYPE := (SELECT s FROM unit_cost_settings s);
    goal work_purpose := 'client_operations';
    batch uuid := gen_random_uuid();
    date_read timestamptz := '2026-12-16T09:00:00+09:00'::timestamptz + (cfg.rev-1) * interval '1 day';
    period jsonb := cfg.report->'period';
    detail record;
    reception_observation jsonb;
    after_report jsonb;
BEGIN
    FOR detail IN SELECT * FROM (VALUES
        (cfg.cost_id,cfg.cost_rev,'架空の費用明細','円',cfg.cost),
        (cfg.receptions_id,cfg.receptions_rev,'架空の実受付明細','件',cfg.receptions)
    ) AS d(id,rev,locator,unit,observation) WHERE observation<>'null'::jsonb LOOP
        IF detail.rev=1 THEN
            INSERT INTO sources (business_id,purpose,source_id) VALUES(cfg.business,goal,detail.id);
        END IF;
        INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,
                                      content,period_start,period_end,time_zone)
        VALUES(cfg.business,goal,detail.id,detail.rev,detail.locator,date_read,'架空資料の比較用',
               jsonb_build_object('subject_id',cfg.report->'subject_id',
                                  'reception_definition',cfg.report->'reception_definition',
                                  'unit',detail.unit,'observation',detail.observation),
               (period->>'start_at')::timestamptz,(period->>'end_at')::timestamptz,period->>'time_zone');
    END LOOP;

    SELECT (content->'observation') - 'finality' INTO STRICT reception_observation
      FROM source_revisions WHERE (business_id,purpose,source_id,revision)
        =(cfg.business,goal,cfg.receptions_id,cfg.receptions_rev);
    after_report := cfg.report || jsonb_build_object(
        'receptions',reception_observation,
        'unit_cost_sources',jsonb_build_object(
            'cost',jsonb_build_object('source_id',cfg.cost_id,'revision',cfg.cost_rev),
            'receptions',jsonb_build_object('source_id',cfg.receptions_id,'revision',cfg.receptions_rev)));
    INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,
                                  content,period_start,period_end,time_zone)
    VALUES(cfg.business,goal,cfg.after_id,cfg.rev,'架空の受付集計',date_read,'架空資料の比較用',after_report,
           (period->>'start_at')::timestamptz,(period->>'end_at')::timestamptz,period->>'time_zone');

    INSERT INTO work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
    VALUES(cfg.business,goal,cfg.work,batch,gen_random_uuid(),date_read,'{"kind":"editorial_sources"}');
    INSERT INTO run_sources (business_id,purpose,work_id,run_id,source_id,source_revision)
    SELECT cfg.business,goal,cfg.work,batch,source_id,source_revision FROM (VALUES
        (cfg.before_id,1,true),(cfg.after_id,cfg.rev,true),
        (cfg.receptions_id,cfg.receptions_rev,true),(cfg.cost_id,cfg.cost_rev,cfg.link_cost)
    ) AS refs(source_id,source_revision,in_run) WHERE in_run;
END $$;
COMMIT;
