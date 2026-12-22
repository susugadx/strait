-- 架空の施策に対する本人申告。actions.sql に続けて使い捨て DB にだけ適用する。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' OR to_regclass('strait_lab.action_events') IS NULL THEN
        RAISE EXCEPTION 'local action lab required';
    END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

-- 実施を記録する許可と、結果を記録する許可は別々に発行・撤回する。
CREATE TABLE outcome_grants (
    grant_id bigint PRIMARY KEY REFERENCES strait.work_grants(grant_id) ON DELETE CASCADE,
    permission_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE
);

CREATE FUNCTION may_record_outcome() RETURNS boolean
LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, strait_lab, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM strait.current_grant() g
        JOIN outcome_grants p USING (grant_id)
        WHERE g.entry='web' AND g.operation='read_work'
          AND g.purpose IN ('acquisition','client_operations')
    );
$$;
REVOKE ALL ON FUNCTION may_record_outcome() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION may_record_outcome() TO strait_app;

CREATE TABLE outcome_receipts (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL CHECK (purpose IN ('acquisition','client_operations')),
    work_id uuid NOT NULL,
    outcome_id uuid NOT NULL,
    revision integer NOT NULL,
    actor_id uuid NOT NULL,
    request_id uuid NOT NULL,
    grant_id bigint NOT NULL,
    permission_id bigint NOT NULL,
    UNIQUE (business_id, actor_id, request_id),
    UNIQUE (business_id, purpose, work_id, outcome_id, revision),
    FOREIGN KEY (business_id, purpose, work_id, outcome_id, revision) REFERENCES strait.outcomes
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON outcome_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER reserve_outcome AFTER INSERT ON outcome_receipts
    FOR EACH ROW EXECUTE FUNCTION strait.reserve_request('record_outcome');

ALTER TABLE outcome_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_outcomes ON outcome_receipts FOR SELECT TO strait_app
    USING (strait.has_access(business_id,purpose,work_id,'read_work'));
GRANT SELECT (event_id,business_id,purpose,work_id,outcome_id,revision)
    ON outcome_receipts TO strait_app;

-- 受付済みの版だけを返す。注記はこの版専用の申告資料から読む。
CREATE VIEW outcome_events WITH (security_invoker=true) AS
    SELECT r.event_id,r.business_id,r.purpose,r.work_id,o.implementation_id,r.outcome_id,r.revision,
           o.kind,o.metric,o.unit,o.period_start::timestamptz AS period_start,
           o.period_end::timestamptz AS period_end,o.time_zone::text AS time_zone,
           o.observation_status,o.finality,o.value::bigint AS value,s.content->>'note' AS note,
           o.observed_at::timestamptz AS observed_at,o.measurement_run_id,o.source_id,o.source_revision
    FROM outcome_receipts r
    JOIN strait.outcomes o USING (business_id,purpose,work_id,outcome_id,revision)
    JOIN strait.source_revisions s
      ON (s.business_id,s.purpose,s.source_id,s.revision)
       = (o.business_id,o.purpose,o.source_id,o.source_revision);
GRANT SELECT ON outcome_events TO strait_app;

CREATE FUNCTION record_outcome(req uuid, implementation uuid, outcome uuid, expected_revision integer,
                               metric text, period_start timestamptz, period_end timestamptz, zone text,
                               status text, finality text, amount bigint, note text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, strait_lab, pg_temp
SET TimeZone = 'UTC' AS $$
DECLARE
    g strait.work_grants;
    permission bigint;
    receipt bigint;
    performed timestamptz;
    recorded timestamptz;
    previous strait.current_outcomes;
    next_revision integer;
    outcome_kind text;
    measurement uuid := gen_random_uuid();
    source uuid := gen_random_uuid();
    empty_id constant uuid := '00000000-0000-0000-0000-000000000000';
BEGIN
    SELECT * INTO g FROM strait.current_grant()
        WHERE entry='web' AND operation='read_work' AND purpose IN ('acquisition','client_operations');
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT permission_id INTO permission FROM outcome_grants WHERE grant_id=g.grant_id FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;

    -- 施策の受付と同じ仕事の行で待ち合わせ、確定済みの受付と最新版を順に確認する。
    PERFORM 1 FROM strait.works w
        WHERE (w.business_id,w.purpose,w.work_id)=(g.business_id,g.purpose,g.work_id)
        FOR NO KEY UPDATE OF w;
    IF NOT FOUND THEN RETURN NULL; END IF;

    SELECT e.event_id INTO receipt FROM outcome_receipts r JOIN outcome_events e USING (event_id)
        WHERE (r.business_id,r.actor_id,r.request_id,r.grant_id,r.permission_id)
              =(g.business_id,g.actor_id,req,g.grant_id,permission)
          AND (e.purpose,e.work_id,e.implementation_id,e.outcome_id,e.revision-1,e.metric,
               e.period_start,e.period_end,e.time_zone,e.observation_status,e.finality,e.value,e.note)
              IS NOT DISTINCT FROM
              (g.purpose,g.work_id,implementation,outcome,expected_revision,record_outcome.metric,
               record_outcome.period_start,record_outcome.period_end,zone,status,record_outcome.finality,
               amount,record_outcome.note);
    IF receipt IS NULL AND EXISTS (SELECT FROM strait_jobs.request_keys k
        WHERE (k.business_id,k.actor_id,k.request_id)=(g.business_id,g.actor_id,req)) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
    END IF;

    -- 実施の受付と同様、原稿・報告で未対応の観測引用があれば再送も止める。
    IF EXISTS (
        SELECT FROM strait.artifact_outcomes o
        JOIN strait.artifacts a USING (business_id,purpose,work_id,artifact_id)
        WHERE (a.business_id,a.purpose,a.work_id)=(g.business_id,g.purpose,g.work_id)
          AND a.kind IN ('article','social','site','report')
    ) THEN RETURN NULL; END IF;
    IF receipt IS NOT NULL THEN RETURN receipt; END IF;

    SELECT e.performed_at INTO performed FROM action_events e
        WHERE (e.business_id,e.purpose,e.work_id,e.implementation_id)
              =(g.business_id,g.purpose,g.work_id,implementation)
          AND e.disposition='accepted';
    IF performed IS NULL THEN RETURN NULL; END IF;

    recorded := clock_timestamp();
    IF req IS NULL OR req=empty_id OR implementation=empty_id OR outcome IS NULL OR outcome=empty_id
        OR expected_revision IS NULL OR expected_revision<0
        OR metric IS NULL OR metric NOT IN ('receptions','visits')
        OR period_start IS NULL OR period_end IS NULL OR zone IS NULL
        OR period_start < timestamptz '0001-01-01 00:00:00+00'
        OR period_end >= timestamptz '10000-01-01 00:00:00+00'
        OR period_start>=period_end OR period_end>recorded
        OR note IS NULL OR char_length(note)>2000
        OR btrim(note,E' \t\n\r\f\013\u0085\u00A0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200A\u2028\u2029\u202F\u205F\u3000')=''
        OR NOT (CASE
            WHEN status='observed' THEN finality IS NOT NULL AND finality IN ('provisional','final')
                                      AND amount IS NOT NULL AND amount BETWEEN 0 AND 2147483647
            WHEN status IN ('not_collected','failed','missing') THEN finality IS NULL AND amount IS NULL
            ELSE false
        END) THEN RETURN NULL;
    END IF;
    BEGIN
        PERFORM zone::strait.utc_offset;
    EXCEPTION WHEN check_violation THEN
        RETURN NULL;
    END;

    IF (period_start AT TIME ZONE 'UTC') + zone::interval < timestamp '0001-01-01 00:00:00'
        OR (period_end AT TIME ZONE 'UTC') + zone::interval >= timestamp '10000-01-01 00:00:00'
    THEN RETURN NULL; END IF;

    -- 全経路を含む最新版を先に選ぶ。直前版がこの受付を経ていない履歴には追記しない。
    SELECT o.* INTO previous FROM strait.current_outcomes o
        WHERE (o.business_id,o.purpose,o.work_id,o.outcome_id)=(g.business_id,g.purpose,g.work_id,outcome);
    IF expected_revision<>coalesce(previous.revision,0) OR expected_revision=2147483647
        OR (previous.revision IS NOT NULL AND (
            (previous.implementation_id,previous.metric,previous.period_start,previous.period_end,previous.time_zone)
              IS DISTINCT FROM (implementation,metric,period_start,period_end,zone)
            OR NOT EXISTS (
                SELECT FROM outcome_receipts r
                WHERE (r.business_id,r.purpose,r.work_id,r.outcome_id,r.revision)
                     =(g.business_id,g.purpose,g.work_id,outcome,previous.revision)
            )
        )) THEN
        RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
    END IF;
    IF period_start<performed THEN RETURN NULL; END IF;
    next_revision := expected_revision+1;
    outcome_kind := CASE WHEN g.purpose='client_operations' THEN 'supported_business_result' ELSE 'other' END;

    -- 測定実行は閲覧できるので受付用の要求 ID を流用しない。
    INSERT INTO strait.work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input,is_measurement)
        VALUES (g.business_id,g.purpose,g.work_id,measurement,gen_random_uuid(),recorded,
                jsonb_build_object('kind','manual_outcome','implementation_id',implementation,
                                   'outcome_id',outcome,'revision',next_revision),true);
    INSERT INTO strait.sources (business_id,purpose,source_id) VALUES (g.business_id,g.purpose,source);
    INSERT INTO strait.source_revisions (business_id,purpose,source_id,revision,locator,retrieved_at,
                                         period_start,period_end,time_zone,usage_terms,content)
        VALUES (g.business_id,g.purpose,source,1,'manual_outcome',recorded,
                period_start,period_end,zone,'架空の施策結果の手動記録用',
                jsonb_build_object('kind','manual_outcome','implementation_id',implementation,
                                   'outcome_id',outcome,'revision',next_revision,'outcome_kind',outcome_kind,
                                   'metric',metric,'unit','count','period_start',period_start,
                                   'period_end',period_end,'time_zone',zone,'observation_status',status,
                                   'finality',finality,'value',amount,'note',note));
    INSERT INTO strait.run_sources (business_id,purpose,work_id,run_id,source_id,source_revision)
        VALUES (g.business_id,g.purpose,g.work_id,measurement,source,1);
    INSERT INTO strait.outcomes (business_id,purpose,work_id,outcome_id,implementation_id,revision,
                                 kind,metric,unit,period_start,period_end,time_zone,observation_status,
                                 finality,value,observed_at,measurement_run_id,source_id,source_revision)
        VALUES (g.business_id,g.purpose,g.work_id,outcome,implementation,next_revision,
                outcome_kind,metric,'count',period_start,period_end,zone,status,
                finality,amount,recorded,measurement,source,1);
    INSERT INTO outcome_receipts (business_id,purpose,work_id,outcome_id,revision,
                                  actor_id,request_id,grant_id,permission_id)
        VALUES (g.business_id,g.purpose,g.work_id,outcome,next_revision,
                g.actor_id,req,g.grant_id,permission)
        RETURNING event_id INTO receipt;
    RETURN receipt;
EXCEPTION WHEN unique_violation THEN
    -- 別の操作・仕事と同時に要求 ID を使った場合も、実行と出典を含めて取り消す。
    RAISE EXCEPTION 'conflict' USING ERRCODE='P0001';
END;
$$;
REVOKE ALL ON FUNCTION record_outcome(uuid,uuid,uuid,integer,text,timestamptz,timestamptz,text,text,text,bigint,text)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION record_outcome(uuid,uuid,uuid,integer,text,timestamptz,timestamptz,text,text,text,bigint,text)
    TO strait_app;
COMMIT;
