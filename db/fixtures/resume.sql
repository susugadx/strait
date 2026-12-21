-- research.sql に続けて使い捨て DB だけで実行する。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;

-- 世代の有効性は 0003 の outbox で判断する。ここには予約時の許可番号を残す。
CREATE TABLE strait_lab.research_leases (
    run_id uuid REFERENCES strait_lab.research_inputs,
    generation bigint,
    read_grant_id bigint NOT NULL,
    research_grant_id bigint NOT NULL,
    PRIMARY KEY (run_id, generation)
);
CREATE TABLE strait_lab.research_results (
    run_id uuid PRIMARY KEY,
    generation bigint NOT NULL,
    candidate_count integer NOT NULL,
    source_count integer NOT NULL,
    FOREIGN KEY (run_id, generation) REFERENCES strait_lab.research_leases
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON strait_lab.research_leases
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON strait_lab.research_results
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();

-- worker の直前と現在の判定は begin_access がロック済み。
-- Web の許可は受付当時の発行番号と対象の両方を確認し、確定まで撤回と直列化する。
CREATE FUNCTION strait_lab.checked_research(p_run uuid)
RETURNS TABLE(job strait_jobs.job_key, worker_read bigint, worker_research bigint,
              candidate_count integer, source_count integer)
LANGUAGE sql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
    SELECT ROW(o.actor_id,o.business_id,o.purpose,o.work_id,o.run_id)::strait_jobs.job_key,
           r.grant_id, g.grant_id, evidence.candidates, jsonb_array_length(evidence.versions)
    FROM strait.current_grant() g
    JOIN strait.work_grants r USING (actor_id,business_id,purpose,work_id,entry)
    JOIN (
        SELECT * FROM strait.access_audit
        WHERE transaction_id = pg_current_xact_id_if_assigned()
        ORDER BY access_id DESC LIMIT 1 OFFSET 1
    ) a ON (a.grant_id,a.actor_id,a.business_id,a.purpose,a.work_id,a.entry,a.operation)
         = (r.grant_id,r.actor_id,r.business_id,r.purpose,r.work_id,r.entry,r.operation)
    JOIN strait_jobs.outbox o ON (o.actor_id,o.business_id,o.purpose,o.work_id)
        = (g.actor_id,g.business_id,g.purpose,g.work_id)
    JOIN research_inputs i ON i.run_id=o.run_id
    JOIN strait.work_grants wr ON (wr.grant_id,wr.actor_id,wr.business_id,wr.purpose,wr.work_id,wr.entry,wr.operation)
        = (i.read_grant_id,o.actor_id,o.business_id,o.purpose,o.work_id,'web','read_work')
    JOIN strait.work_grants ws ON (ws.grant_id,ws.actor_id,ws.business_id,ws.purpose,ws.work_id,ws.entry,ws.operation)
        = (i.research_grant_id,o.actor_id,o.business_id,o.purpose,o.work_id,'web','request_research')
    JOIN strait.work_runs request ON (request.business_id,request.purpose,request.work_id,request.run_id,request.request_id)
        = (o.business_id,o.purpose,o.work_id,o.run_id,o.request_id)
    JOIN strait.work_runs comparison ON (comparison.business_id,comparison.purpose,comparison.work_id,comparison.run_id)
        = (o.business_id,o.purpose,o.work_id,i.comparison_run_id)
    -- 受付後に新しい比較があっても、当時の候補に結び付いた版だけを数える。
    CROSS JOIN LATERAL (
        SELECT count(DISTINCT s.candidate_id)::integer AS candidates,
               jsonb_agg(DISTINCT jsonb_build_object('source_id',s.source_id,'revision',s.source_revision)) AS versions
        FROM strait.candidate_sources s
        WHERE (s.business_id,s.purpose,s.work_id,s.run_id)
            = (o.business_id,o.purpose,o.work_id,i.comparison_run_id)
        HAVING count(*)=2
    ) evidence
    WHERE o.run_id=p_run AND o.state IN ('pending','leased')
      AND g.entry='worker' AND g.purpose='sales' AND g.operation='request_research' AND r.operation='read_work'
      AND i.settings='fixture-only-v1' AND NOT request.is_measurement AND NOT comparison.is_measurement
      AND (request.input - 'request_id') = (comparison.input - 'request_id')
      AND evidence.candidates=2
      -- 出典の順序は不問。重複を除いた正本と同じ集合、かつ同じ件数とする。
      AND CASE WHEN jsonb_typeof(i.source_versions)='array' THEN
          jsonb_array_length(i.source_versions)=jsonb_array_length(evidence.versions)
          AND i.source_versions @> evidence.versions AND i.source_versions <@ evidence.versions
      ELSE false END
    FOR SHARE OF wr, ws
$$;
REVOKE ALL ON FUNCTION strait_lab.checked_research(uuid) FROM PUBLIC;

CREATE FUNCTION strait_lab.claim_research(p_run uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    checked record;
    reserved bigint;
BEGIN
    SELECT * INTO checked FROM checked_research(p_run);
    IF NOT FOUND THEN RETURN NULL; END IF;
    reserved := strait_jobs.claim(checked.job, 30);
    IF reserved IS NOT NULL THEN
        INSERT INTO research_leases VALUES (p_run, reserved, checked.worker_read, checked.worker_research);
    END IF;
    RETURN reserved;
END;
$$;

CREATE FUNCTION strait_lab.finish_research(p_run uuid, p_generation bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    checked record;
BEGIN
    SELECT c.* INTO checked FROM checked_research(p_run) c
    JOIN research_leases l ON (l.run_id,l.generation,l.read_grant_id,l.research_grant_id)
        = (p_run,p_generation,c.worker_read,c.worker_research);
    IF NOT FOUND THEN RETURN false; END IF;
    IF NOT strait_jobs.finish(checked.job, p_generation, 'done') THEN RETURN false; END IF;
    INSERT INTO research_results VALUES (p_run, p_generation, checked.candidate_count, checked.source_count);
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION strait_lab.claim_research(uuid), strait_lab.finish_research(uuid,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.claim_research(uuid), strait_lab.finish_research(uuid,bigint) TO strait_app;
COMMIT;
