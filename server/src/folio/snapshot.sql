-- 閲覧を許可された仕事で、現在の入力と保存時の根拠を一つの時点で読む。
WITH inputs AS (
    SELECT r.* FROM strait.work_runs r
    WHERE r.business_id=$1 AND r.purpose=$2 AND r.work_id=$3
      AND NOT r.is_measurement AND r.input->>'kind'='editorial_sources'
), status AS (
    -- 発行の待機と解除には資料の変更を伴わないことがある。受付の世代順を使う。
    SELECT input FROM strait.work_runs
    WHERE business_id=$1 AND purpose=$2 AND work_id=$3 AND purpose='client_operations'
      AND NOT is_measurement AND input->>'kind'='intake_status'
    ORDER BY (input->>'generation')::bigint DESC LIMIT 1
), latest AS (
    SELECT i.run_id,
           CASE WHEN s.input IS NULL THEN false ELSE (s.input->>'waiting')::boolean END AS waiting
    FROM inputs i LEFT JOIN status s ON true
    WHERE s.input IS NULL OR i.run_id=(s.input->>'report_run_id')::uuid
    ORDER BY i.recorded_at DESC,i.run_id DESC LIMIT 1
), materials AS (
    SELECT r.run_id, r.recorded_at, s.source_id, s.revision,
           jsonb_build_object(
               'source',jsonb_build_object('source_id',s.source_id,'revision',s.revision),
               'acquired_at',s.retrieved_at::timestamptz,'published_at',s.published_at::timestamptz,
               'locator',s.locator,'usage_terms',s.usage_terms,
               'period',CASE WHEN s.time_zone IS NOT NULL THEN jsonb_build_object(
                  'start_at',(to_jsonb((s.period_start AT TIME ZONE 'UTC') + s.time_zone::interval) #>> '{}') || s.time_zone,
                  'end_at',(to_jsonb((s.period_end AT TIME ZONE 'UTC') + s.time_zone::interval) #>> '{}') || s.time_zone,
                  'time_zone',s.time_zone) END) AS evidence,
           s.content, s.period_start,
           s.revision=max(s.revision) OVER (PARTITION BY r.run_id,s.source_id) AS newest
    FROM inputs r JOIN strait.run_sources l USING (business_id,purpose,work_id,run_id)
    JOIN strait.source_revisions s
      ON (s.business_id,s.purpose,s.source_id,s.revision)=(l.business_id,l.purpose,l.source_id,l.source_revision)
), drafts AS (
    SELECT a.artifact_id,a.revision,a.run_id,a.content,k.kind,d.request_id IS NOT NULL AS replay,
           EXISTS (SELECT FROM strait.artifact_outcomes o
                   WHERE (o.business_id,o.purpose,o.work_id,o.artifact_id,o.artifact_revision)
                        =(a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision)) AS has_outcomes,
           ARRAY(SELECT jsonb_build_object('source_id',x.source_id,'revision',x.source_revision)
                 FROM strait.artifact_sources x
                 WHERE (x.business_id,x.purpose,x.work_id,x.artifact_id,x.artifact_revision)
                      =(a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision)) AS citations
    FROM strait.artifact_revisions a
    JOIN strait.artifacts k USING (business_id,purpose,work_id,artifact_id)
    LEFT JOIN strait.draft_receipts d
      ON (d.business_id,d.purpose,d.work_id,d.artifact_id,d.revision)
        =(a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision)
      AND d.request_id=$4
    WHERE a.business_id=$1 AND a.purpose=$2 AND a.work_id=$3
      AND k.kind IN ('article','social','site','report')
)
SELECT w.objective,latest.run_id,latest.waiting,
       to_jsonb(ARRAY(SELECT jsonb_build_object('run_id',m.run_id,'newest',m.newest,'evidence',m.evidence,'content',m.content)
                      FROM materials m
                      ORDER BY m.recorded_at DESC,m.run_id DESC,m.period_start,m.source_id,m.revision)) AS materials,
       to_jsonb(ARRAY(SELECT to_jsonb(d) FROM drafts d ORDER BY d.artifact_id,d.revision)) AS drafts,
       strait_lab.may_record_outcome() AS can_record_outcome,
       to_jsonb(ARRAY(SELECT jsonb_build_object(
           'implementation_id',o.implementation_id,'outcome_id',o.outcome_id,'revision',o.revision,
           'kind',o.kind,'metric',o.metric,'unit',o.unit,
           'period',jsonb_build_object(
               'start_at',(to_jsonb((o.period_start AT TIME ZONE 'UTC') + o.time_zone::interval) #>> '{}') || o.time_zone,
               'end_at',(to_jsonb((o.period_end AT TIME ZONE 'UTC') + o.time_zone::interval) #>> '{}') || o.time_zone,
               'time_zone',o.time_zone),
           'observation_status',o.observation_status,'finality',o.finality,'value',o.value,'note',o.note,
           'observed_at',o.observed_at,'measurement_run_id',o.measurement_run_id,
           'source_id',o.source_id,'source_revision',o.source_revision)
           FROM strait_lab.outcome_events o
           WHERE o.business_id=$1 AND o.purpose=$2 AND o.work_id=$3 ORDER BY o.event_id)) AS outcomes,
       strait_lab.may_record_action() AS can_record_action,
       to_jsonb(ARRAY(SELECT jsonb_build_object(
           'action_id',e.action_id,'artifact_id',e.artifact_id,'revision',e.revision,
           'disposition',e.disposition,'note',e.note,'recorded_at',e.recorded_at,
           'implementation_id',e.implementation_id,'performed_at',e.performed_at,'review_at',e.review_at)
           FROM strait_lab.action_events e
           WHERE e.business_id=$1 AND e.purpose=$2 AND e.work_id=$3 ORDER BY e.event_id)) AS actions
FROM strait.works w CROSS JOIN latest
WHERE w.business_id=$1 AND w.purpose=$2 AND w.work_id=$3;
