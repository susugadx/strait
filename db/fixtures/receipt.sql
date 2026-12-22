-- resume.sql に続けて使い捨て DB にだけ設置する。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;

CREATE FUNCTION strait_lab.research_receipt(p_run uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    -- Web の直前の閲覧と現在の追加調査を、受付時の両許可に結び付ける。
    SELECT CASE
        WHEN o.state IN ('pending','leased','unknown') THEN jsonb_build_object('state',o.state)
        -- 受領 ID だけで完了した処理や、別世代の結果は返さない。
        WHEN o.state='done' AND r.run_id IS NOT NULL THEN
            jsonb_build_object('state',o.state,'candidate_count',r.candidate_count,'source_count',r.source_count)
    END
    FROM strait_lab.research_access() g
    JOIN strait_jobs.outbox o ON (o.actor_id,o.business_id,o.purpose,o.work_id)
        = (g.actor_id,g.business_id,'sales',g.work_id)
    JOIN strait_lab.research_inputs i ON (i.run_id,i.read_grant_id,i.research_grant_id)
        = (o.run_id,g.read_grant_id,g.research_grant_id)
    LEFT JOIN strait_lab.research_results r ON (r.run_id,r.generation)=(o.run_id,o.generation)
    WHERE o.run_id=p_run
$$;
REVOKE ALL ON FUNCTION strait_lab.research_receipt(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.research_receipt(uuid) TO strait_app;
COMMIT;
