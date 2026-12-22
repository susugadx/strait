-- 隔離 DB の顧客運用で、明細の受付と同時にだけ報告用の集計を発行する。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

ALTER TABLE intake_grants ADD UNIQUE (grant_id, permission_id);
CREATE TABLE publication_grants (
    grant_id bigint PRIMARY KEY,
    permission_id bigint NOT NULL,
    FOREIGN KEY (grant_id, permission_id) REFERENCES intake_grants (grant_id, permission_id)
        ON DELETE CASCADE
);

-- 発行許可の初回追加も、既存の lock_intake が取る FOR SHARE と直列化する。
-- 外部キーの検査だけでは共有ロック中に許可を追加でき、受付途中で発行要否が変わる。
CREATE FUNCTION lock_publication_grant() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    PERFORM FROM intake_grants i
        WHERE (i.grant_id,i.permission_id)=(NEW.grant_id,NEW.permission_id) AND NOT i.history_only
        FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown intake permission' USING ERRCODE='23503';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER publication_grant_order BEFORE INSERT OR UPDATE ON publication_grants
    FOR EACH ROW EXECUTE FUNCTION lock_publication_grant();

-- 仕事ごとに未消化の受付は高々1件。受付の一意キーから主体と権限を照合する。
CREATE TABLE publication_pending (
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL,
    work_id uuid NOT NULL,
    generation bigint NOT NULL,
    PRIMARY KEY (business_id, purpose, work_id),
    FOREIGN KEY (business_id, purpose, work_id, generation)
        REFERENCES intake_receipts (business_id, purpose, work_id, generation)
);
REVOKE ALL ON publication_grants, publication_pending FROM PUBLIC, strait_app;

-- intake_begin / intake_commit の lock_intake が仕事を確保した後に判定する。
CREATE FUNCTION publication_ready() RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g record;
BEGIN
    SELECT a.*, i.permission_id INTO g FROM strait.current_grant() a
        JOIN intake_grants i USING (grant_id)
        WHERE a.entry='web' AND a.operation='read_work' AND a.purpose='client_operations'
        FOR SHARE OF i;
    IF NOT FOUND THEN RETURN false; END IF;

    PERFORM FROM publication_grants p
        WHERE (p.grant_id,p.permission_id)=(g.grant_id,g.permission_id) FOR SHARE;
    IF FOUND THEN RETURN true; END IF;
    -- 待機を含め、発行を開始した仕事では受領だけを先へ進めない。
    IF EXISTS (SELECT FROM strait.work_runs r
        WHERE (r.business_id,r.purpose,r.work_id)=(g.business_id,g.purpose,g.work_id)
          AND r.input->>'kind'='intake_status') THEN
        RAISE EXCEPTION 'denied' USING ERRCODE='42501';
    END IF;
    RETURN false;
END;
$$;

CREATE FUNCTION queue_publication() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    IF publication_ready() THEN
        INSERT INTO publication_pending VALUES (NEW.business_id,NEW.purpose,NEW.work_id,NEW.generation);
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER publication_required AFTER INSERT ON intake_receipts
    FOR EACH ROW EXECUTE FUNCTION queue_publication();

-- 古い受付や別取引から発行する余地を残さない。処理を省略したら受付ごと取り消す。
CREATE FUNCTION require_publication() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT FROM publication_pending p
        WHERE (p.business_id,p.purpose,p.work_id)=(NEW.business_id,NEW.purpose,NEW.work_id)) THEN
        RAISE EXCEPTION 'conflict';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER publication_complete AFTER INSERT ON publication_pending
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION require_publication();

-- 明細の連番と、集計が引用する末尾の版を突き合わせる。内容の判定は取込側で行う。
CREATE FUNCTION append_details(base strait.source_revisions, detail_id uuid, locator text, unit text,
                               previous integer, additions jsonb, citation jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    item jsonb;
    ver integer := previous;
BEGIN
    IF jsonb_typeof(additions) IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'conflict'; END IF;
    IF previous=0 THEN
        INSERT INTO strait.sources VALUES (base.business_id,base.purpose,detail_id);
    END IF;
    FOR item IN SELECT value FROM jsonb_array_elements(additions) LOOP
        ver := ver + 1;
        IF item->'revision' IS DISTINCT FROM to_jsonb(ver)
           OR jsonb_typeof(item->'observation') IS DISTINCT FROM 'object'
           OR jsonb_typeof(item->'acquired_at') IS DISTINCT FROM 'string' THEN
            RAISE EXCEPTION 'conflict';
        END IF;
        INSERT INTO strait.source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,
                                              usage_terms,content,period_start,period_end,time_zone)
        VALUES (base.business_id,base.purpose,detail_id,ver,locator,(item->>'acquired_at')::timestamptz,
                base.usage_terms,jsonb_build_object('subject_id',base.content->'subject_id',
                    'reception_definition',base.content->'reception_definition',
                    'unit',unit,'observation',item->'observation'),
                base.period_start,base.period_end,base.time_zone);
    END LOOP;
    IF ver=0 OR citation IS DISTINCT FROM jsonb_build_object('source_id',detail_id,'revision',ver) THEN
        RAISE EXCEPTION 'conflict';
    END IF;
    RETURN ver;
END;
$$;

CREATE FUNCTION publish_intake(req uuid, generation bigint, mode text, changes jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g record;
    prior_id constant uuid := '00000000-0000-4000-8000-000000000302';
    report_id constant uuid := '00000000-0000-4000-8000-000000000303';
    cost_id constant uuid := '00000000-0000-4000-8000-000000000304';
    receptions_id constant uuid := '00000000-0000-4000-8000-000000000305';
    report_run uuid;
    previous_status jsonb;
    base strait.source_revisions;
    refs record;
    cost_rev integer;
    receptions_rev integer;
    issued_at timestamptz;
    report jsonb := changes->'after';
BEGIN
    -- 受付トリガで確保した発行許可と、今の閲覧許可が同じ受付に結び付くこと。
    SELECT a.*, p.permission_id INTO g FROM strait.current_grant() a
        JOIN publication_grants p USING (grant_id)
        WHERE a.entry='web' AND a.operation='read_work' AND a.purpose='client_operations';
    IF NOT FOUND THEN RETURN false; END IF;
    DELETE FROM publication_pending p USING intake_receipts r
        WHERE (p.business_id,p.purpose,p.work_id,p.generation)
            = (r.business_id,r.purpose,r.work_id,r.generation)
          AND (r.business_id,r.purpose,r.work_id,r.actor_id,r.grant_id,r.permission_id,r.request_id,r.generation)
            = (g.business_id,g.purpose,g.work_id,g.actor_id,g.grant_id,g.permission_id,req,publish_intake.generation);
    IF NOT FOUND THEN RAISE EXCEPTION 'conflict'; END IF;

    SELECT r.input INTO previous_status FROM strait.work_runs r
        WHERE (r.business_id,r.purpose,r.work_id)=(g.business_id,g.purpose,g.work_id)
          AND r.input->>'kind'='intake_status'
        ORDER BY (r.input->>'generation')::bigint DESC LIMIT 1;
    SELECT r.run_id, greatest(clock_timestamp(), r.recorded_at + interval '1 microsecond')
        INTO report_run, issued_at FROM strait.work_runs r
        WHERE (r.business_id,r.purpose,r.work_id)=(g.business_id,g.purpose,g.work_id)
          AND NOT r.is_measurement AND r.input->>'kind'='editorial_sources'
        ORDER BY r.recorded_at DESC,r.run_id DESC LIMIT 1;
    IF NOT FOUND OR (previous_status IS NOT NULL AND
        (previous_status->'report_run_id' IS DISTINCT FROM to_jsonb(report_run)
         OR previous_status->'generation' IS DISTINCT FROM to_jsonb(generation-1))) THEN
        RAISE EXCEPTION 'conflict';
    END IF;

    -- 初回は folio.sql の2資料、以後は前回の資料組だけを基点にする。
    SELECT count(*) AS total, max(source_revision) FILTER (WHERE source_id=prior_id) AS prior,
           max(source_revision) FILTER (WHERE source_id=report_id) AS report,
           coalesce(max(source_revision) FILTER (WHERE source_id=cost_id),0) AS cost,
           coalesce(max(source_revision) FILTER (WHERE source_id=receptions_id),0) AS receptions
        INTO refs FROM strait.run_sources
        WHERE (business_id,purpose,work_id,run_id)=(g.business_id,g.purpose,g.work_id,report_run);
    IF refs.prior IS DISTINCT FROM 1 OR refs.report IS NULL
       OR (refs.report=1 AND refs.total<>2)
       OR (refs.report>1 AND (previous_status IS NULL OR refs.total<>4 OR refs.cost=0 OR refs.receptions=0))
       OR EXISTS (SELECT FROM strait.run_sources
           WHERE (business_id,purpose)=(g.business_id,g.purpose) AND work_id<>g.work_id
             AND source_id IN (prior_id,report_id,cost_id,receptions_id)) THEN
        RAISE EXCEPTION 'conflict';
    END IF;

    IF mode='publish' THEN
        SELECT * INTO STRICT base FROM strait.source_revisions
            WHERE (business_id,purpose,source_id,revision)=(g.business_id,g.purpose,report_id,refs.report);
        IF changes->'revision' IS DISTINCT FROM to_jsonb(base.revision+1)
           OR report - 'receptions' - 'unit_cost_sources'
              IS DISTINCT FROM base.content - 'receptions' - 'unit_cost_sources' THEN
            RAISE EXCEPTION 'conflict';
        END IF;
        cost_rev := append_details(base,cost_id,'架空の費用明細','円',refs.cost,
            changes->'cost',report#>'{unit_cost_sources,cost}');
        receptions_rev := append_details(base,receptions_id,'架空の実受付明細','件',refs.receptions,
            changes->'receptions',report#>'{unit_cost_sources,receptions}');
        IF (cost_rev,receptions_rev)=(refs.cost,refs.receptions) THEN RAISE EXCEPTION 'conflict'; END IF;

        INSERT INTO strait.source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,
                                              usage_terms,content,period_start,period_end,time_zone)
        VALUES (g.business_id,g.purpose,report_id,base.revision+1,base.locator,issued_at,base.usage_terms,
                report,base.period_start,base.period_end,base.time_zone);
        report_run := gen_random_uuid();
        INSERT INTO strait.work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
        VALUES (g.business_id,g.purpose,g.work_id,report_run,req,issued_at,'{"kind":"editorial_sources"}');
        INSERT INTO strait.run_sources
        SELECT g.business_id,g.purpose,g.work_id,report_run,id,ver FROM (VALUES
            (prior_id,1),(report_id,base.revision+1),(cost_id,cost_rev),(receptions_id,receptions_rev)
        ) AS citations(id,ver);
    ELSIF changes IS NOT NULL OR mode IS NULL OR mode NOT IN ('waiting','unchanged')
          OR (mode='unchanged' AND refs.report=1) THEN
        RAISE EXCEPTION 'conflict';
    END IF;

    INSERT INTO strait.work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
    VALUES (g.business_id,g.purpose,g.work_id,gen_random_uuid(),req,issued_at,
            jsonb_build_object('kind','intake_status','generation',generation,
                               'waiting',mode='waiting','report_run_id',report_run));
    RETURN true;
EXCEPTION WHEN unique_violation OR data_exception THEN
    RAISE EXCEPTION 'conflict';
END;
$$;

REVOKE ALL ON FUNCTION lock_publication_grant(), queue_publication(), require_publication(),
    append_details(strait.source_revisions,uuid,text,text,integer,jsonb,jsonb),
    publication_ready(), publish_intake(uuid,bigint,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION publication_ready(), publish_intake(uuid,bigint,text,jsonb) TO strait_app;
COMMIT;
