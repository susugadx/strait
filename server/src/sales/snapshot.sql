-- READ COMMITTED の一文で比較・過去版・同じ主体の再送結果をそろえる。
-- $1 事業、$2 仕事。表はすべて同じ read_work の行制限を通す。
WITH latest AS (
    SELECT r.run_id, r.input, r.request_id FROM strait.work_runs r
    WHERE r.business_id = $1 AND r.work_id = $2 AND r.purpose = 'sales' AND NOT r.is_measurement
      AND EXISTS (SELECT FROM strait.candidate_details d
                  WHERE (d.business_id,d.purpose,d.work_id,d.run_id)
                      = (r.business_id,r.purpose,r.work_id,r.run_id))
    ORDER BY r.recorded_at DESC, r.run_id DESC LIMIT 1
), proposals AS (
    SELECT a.artifact_id, a.revision, a.content AS draft,
           receipt.request_id IS NOT NULL AS replay,
           ARRAY(SELECT jsonb_build_object('source_id', s.source_id, 'revision', s.source_revision)
                 FROM strait.artifact_sources s
                 WHERE (s.business_id,s.purpose,s.work_id,s.artifact_id,s.artifact_revision)
                     = (a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision)) AS citations,
           EXISTS (SELECT FROM strait.artifact_outcomes o
                   WHERE (o.business_id,o.purpose,o.work_id,o.artifact_id,o.artifact_revision)
                       = (a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision)) AS has_metrics
    FROM strait.saved_sales_recipients p
    JOIN strait.artifact_revisions a USING (business_id,purpose,work_id,artifact_id,revision)
    LEFT JOIN strait.draft_receipts receipt
      ON (receipt.business_id,receipt.purpose,receipt.work_id,receipt.artifact_id,receipt.revision)
       = (a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision)
     AND receipt.request_id = $3
    WHERE a.business_id = $1 AND a.work_id = $2 AND a.purpose = 'sales'
), recipients AS (
    SELECT d.run_id, d.source_count, c.candidate_id, c.display_name AS name, c.region, c.industry,
           d.checked_at::timestamptz, d.proposal_basis, d.unverified,
           d.run_id = latest.run_id AS in_comparison,
           ARRAY(
               SELECT jsonb_build_object(
                   'source', jsonb_build_object('source_id', e.source_id, 'revision', e.source_revision),
                   'acquired_at', e.acquired_at::timestamptz, 'published_at', e.published_at::timestamptz,
                   'locator', e.locator, 'usage_terms', e.usage_terms,
                   'period', CASE WHEN e.time_zone IS NOT NULL THEN jsonb_build_object(
                       'start_at', (to_jsonb((e.period_start AT TIME ZONE 'UTC') + e.time_zone::interval) #>> '{}') || e.time_zone,
                       'end_at', (to_jsonb((e.period_end AT TIME ZONE 'UTC') + e.time_zone::interval) #>> '{}') || e.time_zone,
                       'time_zone', e.time_zone) END)
               FROM strait.work_candidate_evidence e
               JOIN strait.run_sources USING (business_id,purpose,work_id,run_id,source_id,source_revision)
               WHERE (e.business_id,e.purpose,e.work_id,e.candidate_id,e.run_id)
                   = (d.business_id,d.purpose,d.work_id,d.candidate_id,d.run_id)
               ORDER BY e.position
           ) AS evidence
    FROM strait.candidate_details d
    JOIN strait.work_candidates c USING (business_id,purpose,work_id,candidate_id,run_id)
    CROSS JOIN latest
    WHERE d.business_id = $1 AND d.work_id = $2 AND d.purpose = 'sales'
      AND (d.run_id = latest.run_id OR EXISTS (
          SELECT FROM proposals p WHERE p.draft->>'candidate_id' = d.candidate_id::text))
)
SELECT input, request_id,
       to_jsonb(ARRAY(
           SELECT jsonb_build_object('run_id', run_id, 'source_count', source_count,
                                     'candidate', to_jsonb(r) - 'run_id' - 'source_count')
           FROM recipients r ORDER BY in_comparison DESC, candidate_id)) AS candidates,
       to_jsonb(ARRAY(SELECT to_jsonb(p) FROM proposals p ORDER BY artifact_id,revision)) AS drafts
FROM latest
