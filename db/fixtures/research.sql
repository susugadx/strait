-- 架空の営業用。contacts.sql に続けて試験専用 DB にだけ設置する。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;

-- 許可の撤回後にも受付当時の発行番号を残す。実行の許可には使わない。
CREATE TABLE strait_lab.research_inputs (
    run_id uuid PRIMARY KEY REFERENCES strait_jobs.outbox,
    comparison_run_id uuid NOT NULL REFERENCES strait_lab.imports,
    read_grant_id bigint NOT NULL,
    research_grant_id bigint NOT NULL,
    source_versions jsonb NOT NULL,
    settings text NOT NULL CHECK (settings = 'fixture-only-v1')
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON strait_lab.research_inputs
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();

-- 現在の許可は追加調査だけ。直前の閲覧判定を取り出してから、両方の発行番号と対象を照合する。
CREATE FUNCTION strait_lab.research_access()
RETURNS TABLE(actor_id uuid, business_id uuid, work_id uuid, read_grant_id bigint, research_grant_id bigint)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT g.actor_id, g.business_id, g.work_id, r.grant_id, g.grant_id
    FROM strait.current_grant() g
    JOIN strait.work_grants r USING (actor_id, business_id, purpose, work_id, entry)
    JOIN (
        SELECT * FROM strait.access_audit
        WHERE transaction_id = pg_current_xact_id_if_assigned()
        ORDER BY access_id DESC LIMIT 1 OFFSET 1
    ) a ON (a.grant_id,a.actor_id,a.business_id,a.purpose,a.work_id,a.entry,a.operation)
         = (r.grant_id,r.actor_id,r.business_id,r.purpose,r.work_id,r.entry,r.operation)
    WHERE g.entry='web' AND g.purpose='sales' AND g.operation='request_research'
      AND r.operation='read_work'
$$;
REVOKE ALL ON FUNCTION strait_lab.research_access() FROM PUBLIC;

-- 0003 は新規と再送に同じ ID を返す。新規行が入ったときだけ比較を固定し、
-- 所有者が単独で登録した実行や同時に確定した実行に後から資料を付けない。
CREATE FUNCTION strait_lab.freeze_research()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g record;
    comparison strait.work_runs;
    evidence jsonb;
BEGIN
    SELECT a.* INTO g FROM research_access() a
    JOIN strait_jobs.outbox o USING (actor_id,business_id,work_id)
    WHERE (o.business_id,o.purpose,o.work_id,o.run_id,o.request_id)
        = (NEW.business_id,NEW.purpose,NEW.work_id,NEW.run_id,NEW.request_id);
    IF NOT FOUND THEN RETURN NULL; END IF;

    -- snapshot.sql と同じ最新比較。新しい比較が条件に合わないときに旧版へ戻らない。
    SELECT r.* INTO comparison FROM strait.work_runs r
    WHERE (r.business_id,r.purpose,r.work_id)=(g.business_id,'sales',g.work_id)
      AND NOT r.is_measurement AND EXISTS (
          SELECT FROM strait.candidate_details d
          WHERE (d.business_id,d.purpose,d.work_id,d.run_id)
              = (r.business_id,r.purpose,r.work_id,r.run_id))
    ORDER BY r.recorded_at DESC,r.run_id DESC LIMIT 1;
    IF NOT FOUND OR (comparison.input - 'request_id') IS DISTINCT FROM (NEW.input - 'request_id') THEN
        RAISE EXCEPTION 'denied' USING ERRCODE='42501';
    END IF;

    -- 取込で検証済みの2社と照合。両社が同じ出典版を使う場合は1件だけ残す。
    SELECT jsonb_agg(DISTINCT c #> '{evidence,0,source}') INTO evidence
    FROM imports i CROSS JOIN LATERAL jsonb_array_elements(i.packet->'candidates') c
    JOIN strait.candidate_sources s
      ON (s.business_id,s.purpose,s.work_id,s.run_id,s.position)
       = (g.business_id,'sales',g.work_id,comparison.run_id,1)
     AND s.candidate_id::text = c->>'candidate_id'
     AND jsonb_build_object('source_id',s.source_id,'revision',s.source_revision)
       = c #> '{evidence,0,source}'
    WHERE i.run_id=comparison.run_id AND i.packet->'input'=comparison.input
    HAVING count(*)=2;
    IF NOT FOUND THEN RAISE EXCEPTION 'denied' USING ERRCODE='42501'; END IF;
    INSERT INTO research_inputs VALUES (
        NEW.run_id, comparison.run_id, g.read_grant_id, g.research_grant_id, evidence, 'fixture-only-v1');
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION strait_lab.freeze_research() FROM PUBLIC;
CREATE TRIGGER freeze_research AFTER INSERT ON strait.work_runs
    FOR EACH ROW WHEN (NEW.purpose='sales' AND NOT NEW.is_measurement
                       AND NEW.input->>'operation'='request_research')
    EXECUTE FUNCTION strait_lab.freeze_research();

CREATE FUNCTION strait_lab.request_research(req jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g record;
    accepted uuid;
BEGIN
    SELECT * INTO g FROM research_access();
    IF NOT FOUND OR req->>'operation' IS DISTINCT FROM 'request_research'
       OR req->'scope' IS DISTINCT FROM jsonb_build_object(
           'business_id',g.business_id,'purpose','sales','work_id',g.work_id)
    THEN RETURN NULL; END IF;

    accepted := strait_jobs.submit_research(g.actor_id,req);
    PERFORM FROM research_inputs i WHERE (i.run_id,i.read_grant_id,i.research_grant_id)
        = (accepted,g.read_grant_id,g.research_grant_id);
    IF NOT FOUND THEN RAISE EXCEPTION 'conflict' USING ERRCODE='P0001'; END IF;
    RETURN accepted;
END;
$$;
REVOKE ALL ON FUNCTION strait_lab.request_research(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.request_research(jsonb) TO strait_app;
COMMIT;
