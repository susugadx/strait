-- 公開済みの架空例を投入する。保存側の権限には取込を許可しない。
BEGIN;
SET LOCAL search_path = pg_catalog, strait, pg_temp;
CREATE TEMP TABLE incoming AS SELECT :'packet'::jsonb AS packet, :'web'::uuid AS viewer, false AS denied;
DO $$
DECLARE
    data jsonb := (SELECT packet FROM incoming);
    payload jsonb := data->'input';
    business uuid := (payload#>>'{scope,business_id}')::uuid;
    task uuid := (payload#>>'{scope,work_id}')::uuid;
    run uuid := (data->>'run_id')::uuid;
    c jsonb;
    e jsonb;
    candidate uuid;
    src uuid;
    ver integer;
    old jsonb;
BEGIN
    IF current_database()<>'strait_lab' OR data->'candidates' IS NULL
        OR jsonb_array_length(data->'candidates') IS DISTINCT FROM 2 THEN
        RAISE EXCEPTION 'local fixture only';
    END IF;
    -- 確認待ちの間はロックしない。初回・再送・訂正とも登録直前に許可を取り直す。
    IF NOT strait.begin_access((SELECT viewer FROM incoming),business,'sales',task,'web','read_work') THEN
        UPDATE incoming SET denied=true;
        RETURN;
    END IF;
    INSERT INTO strait_lab.imports VALUES(run,data) ON CONFLICT (run_id) DO NOTHING;
    IF NOT FOUND THEN
        SELECT packet INTO old FROM strait_lab.imports WHERE run_id=run;
        IF old IS DISTINCT FROM data THEN RAISE EXCEPTION 'fixture conflict'; END IF;
        RETURN;
    END IF;
    INSERT INTO work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
        VALUES(business,'sales',task,run,(payload->>'request_id')::uuid,
               (data->>'recorded_at')::timestamptz,payload);
    FOR c IN SELECT jsonb_array_elements(data->'candidates') LOOP
        candidate := (c->>'candidate_id')::uuid;
        IF jsonb_array_length(c->'evidence') IS DISTINCT FROM 1 THEN
            RAISE EXCEPTION 'missing fixture evidence';
        END IF;
        e := c->'evidence'->0;
        src := (e#>>'{source,source_id}')::uuid;
        ver := (e#>>'{source,revision}')::integer;
        IF e->>'usage_terms' IS DISTINCT FROM '架空資料の比較用' OR
            coalesce(e->>'locator', '') NOT IN (
                'https://blue.example.invalid/contact', 'https://green.example.invalid/contact',
                'https://blue.example.invalid/registry', 'https://green.example.invalid/registry')
            OR e->'published_at' IS DISTINCT FROM 'null'::jsonb OR e->'period' IS DISTINCT FROM 'null'::jsonb THEN
            RAISE EXCEPTION 'unapproved fixture';
        END IF;
        INSERT INTO sources VALUES(business,'sales',src) ON CONFLICT DO NOTHING;
        IF e->>'locator'='https://green.example.invalid/contact'
            AND src='00000000-0000-4000-8000-000000000007' AND ver=2 THEN
            -- 緑店の例は版2から参照する。版1は比較に含めない。
            INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content)
                VALUES(business,'sales',src,1,e->>'locator','2026-12-14T00:00:00Z',e->>'usage_terms','{}')
                ON CONFLICT DO NOTHING;
            IF NOT FOUND AND NOT EXISTS (
                SELECT FROM run_sources WHERE (business_id,purpose,work_id,source_id)
                    =(business,'sales',task,src) AND source_revision IN (1,2)
            ) THEN
                RAISE EXCEPTION 'source revision conflict';
            END IF;
        ELSIF ver>1 AND NOT EXISTS (
            SELECT FROM run_sources WHERE (business_id,purpose,work_id,source_id,source_revision)
                =(business,'sales',task,src,ver-1)
        ) THEN
            RAISE EXCEPTION 'source revision conflict';
        END IF;
        INSERT INTO source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content)
            VALUES(business,'sales',src,ver,e->>'locator',(e->>'acquired_at')::timestamptz,
                   e->>'usage_terms',c->'proposal_basis') ON CONFLICT DO NOTHING;
        -- 別の仕事だけにある版を暗黙に取り込まない。本文を照合する前に拒否する。
        IF NOT FOUND AND NOT EXISTS (
            SELECT FROM run_sources WHERE (business_id,purpose,work_id,source_id,source_revision)
                =(business,'sales',task,src,ver)
        ) THEN
            RAISE EXCEPTION 'source revision conflict';
        END IF;
        PERFORM 1 FROM source_revisions WHERE
            published_at IS NULL AND period_start IS NULL AND period_end IS NULL AND time_zone IS NULL
            AND (business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content)
            =(business,'sales',src,ver,e->>'locator',(e->>'acquired_at')::timestamptz,
              e->>'usage_terms',c->'proposal_basis');
        IF NOT FOUND THEN RAISE EXCEPTION 'source revision conflict'; END IF;
        INSERT INTO run_sources VALUES(business,'sales',task,run,src,ver) ON CONFLICT DO NOTHING;
        INSERT INTO work_candidates VALUES(business,'sales',task,candidate,run,c->>'name',c->>'region',c->>'industry');
        INSERT INTO candidate_details VALUES(business,'sales',task,candidate,run,
            (c->>'checked_at')::timestamptz,c->>'proposal_basis',ARRAY(SELECT jsonb_array_elements_text(c->'unverified')),1);
        INSERT INTO candidate_sources VALUES(business,'sales',task,candidate,run,1,src,ver);
    END LOOP;
END $$;
-- 認可で拒否した場合も監査行を確定する。業務処理中の失敗では全体を取り消す。
SELECT 'denied' FROM incoming WHERE denied;
COMMIT;
