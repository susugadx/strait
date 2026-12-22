-- 探索結果を表示する前に、同じ仕事から参照できる履歴だけを照合する。
-- 登録までの間に変更される場合があるので、取込側の照合と制約も残す。
WITH selected AS (
    SELECT c, c->'evidence'->0 AS e,
           (c#>>'{evidence,0,source,source_id}')::uuid AS src,
           (c#>>'{evidence,0,source,revision}')::integer AS ver
    FROM jsonb_array_elements($3::jsonb) AS entries(c)
)
SELECT NOT EXISTS (
    SELECT FROM selected
    WHERE (ver > 1 AND NOT EXISTS (
        SELECT FROM strait.source_revisions r
        WHERE (r.business_id,r.purpose,r.source_id,r.revision) = ($1,'sales',src,ver-1)
    )) OR EXISTS (
        SELECT FROM strait.source_revisions r
        WHERE (r.business_id,r.purpose,r.source_id,r.revision) = ($1,'sales',src,ver)
          AND ((r.locator,r.retrieved_at,r.usage_terms,r.content)
               IS DISTINCT FROM (e->>'locator',(e->>'acquired_at')::timestamptz,
                                 e->>'usage_terms',c->'proposal_basis')
               OR r.published_at IS NOT NULL OR r.period_start IS NOT NULL
               OR r.period_end IS NOT NULL OR r.time_zone IS NOT NULL)
    ) OR EXISTS (
        SELECT FROM strait.work_candidates w
        WHERE (w.business_id,w.purpose,w.work_id,w.candidate_id)
            = ($1,'sales',$2,(c->>'candidate_id')::uuid)
          AND NOT EXISTS (
              SELECT FROM strait.work_candidate_evidence d
              WHERE (d.business_id,d.purpose,d.work_id,d.candidate_id)
                  = (w.business_id,w.purpose,w.work_id,w.candidate_id)
                AND (d.source_count,d.source_id,d.source_revision,d.display_name,
                     d.region,d.industry,d.proposal_basis,d.checked_at,to_jsonb(d.unverified))
                  = (1,src,ver,c->>'name',c->>'region',c->>'industry',c->>'proposal_basis',
                     (c->>'checked_at')::timestamptz,c->'unverified')
          )
    )
)
