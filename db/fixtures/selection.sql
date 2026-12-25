-- research.sql の後に隔離 DB の所有者が設置する。手動確認だけを扱う。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;

-- 資料版の追加調査への利用だけを許す。撤回は削除、再発行は新しい行。
CREATE TABLE strait_lab.selection_grants (
    actor_id uuid NOT NULL,
    business_id uuid NOT NULL,
    work_id uuid NOT NULL,
    source_id uuid NOT NULL,
    source_revision integer NOT NULL CHECK (source_revision > 0),
    grant_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    PRIMARY KEY (actor_id,business_id,work_id,source_id,source_revision)
);

CREATE TABLE strait_lab.selection_views (
    view_id uuid PRIMARY KEY,
    actor_id uuid NOT NULL,
    business_id uuid NOT NULL,
    work_id uuid NOT NULL,
    region text NOT NULL,
    industry text NOT NULL
);

CREATE TABLE strait_lab.selection_batches (
    batch_id uuid PRIMARY KEY,
    view_id uuid NOT NULL REFERENCES strait_lab.selection_views,
    read_grant_id bigint NOT NULL,
    research_grant_id bigint NOT NULL
);

-- 許諾を削除しても、元の受付と発行番号を残す。
CREATE TABLE strait_lab.selection_items (
    batch_id uuid NOT NULL REFERENCES strait_lab.selection_batches,
    candidate_id uuid NOT NULL,
    run_id uuid NOT NULL,
    source_id uuid NOT NULL,
    source_revision integer NOT NULL,
    grant_id bigint NOT NULL,
    finished boolean NOT NULL DEFAULT false,
    PRIMARY KEY (batch_id,candidate_id)
);

CREATE VIEW strait_lab.accessible_selections AS
    SELECT * FROM strait_lab.research_access()
    JOIN strait_lab.selection_views USING (actor_id,business_id,work_id);

-- 表示と新規受付の対象をそろえる。snapshot.sql と同じ順で最新の比較を
-- 選んでから絞り込む。該当がなくても過去の比較に戻らない。
CREATE VIEW strait_lab.eligible_selection_items AS
    SELECT v.view_id,v.read_grant_id,v.research_grant_id,
           e.candidate_id,e.run_id,e.source_id,e.source_revision,g.grant_id
    FROM strait_lab.accessible_selections v
    CROSS JOIN LATERAL (
        SELECT r.run_id FROM strait.work_runs r
        WHERE (r.business_id,r.purpose,r.work_id)=(v.business_id,'sales',v.work_id)
          AND NOT r.is_measurement AND EXISTS (
              SELECT FROM strait.candidate_details d
              WHERE (d.business_id,d.purpose,d.work_id,d.run_id)
                  = (r.business_id,r.purpose,r.work_id,r.run_id))
        ORDER BY r.recorded_at DESC,r.run_id DESC LIMIT 1
    ) latest
    -- 統計のない取込直後も候補ごとに出典を照合する。OFFSET 0 で結合を内側に保つ。
    JOIN strait.work_candidates c
      ON (c.business_id,c.purpose,c.work_id,c.run_id)
       = (v.business_id,'sales',v.work_id,latest.run_id)
     AND c.region=v.region AND c.industry=v.industry
    CROSS JOIN LATERAL (
        SELECT x.candidate_id,x.run_id,x.source_id,x.source_revision
        FROM strait.work_candidate_evidence x
        WHERE (x.business_id,x.purpose,x.work_id,x.candidate_id,x.run_id)
            = (c.business_id,c.purpose,c.work_id,c.candidate_id,c.run_id)
          AND x.source_count=1
        OFFSET 0
    ) e
    JOIN strait_lab.selection_grants g
      ON (g.actor_id,g.business_id,g.work_id,g.source_id,g.source_revision)
       = (v.actor_id,v.business_id,v.work_id,e.source_id,e.source_revision)
    FOR SHARE OF g;

-- 再送は受付時の Web の両許可まで、再開と完了は対象ごとの資料許諾まで照合する。
CREATE VIEW strait_lab.accessible_selection_batches AS
    SELECT * FROM strait_lab.accessible_selections
    JOIN strait_lab.selection_batches USING (view_id,read_grant_id,research_grant_id);

CREATE VIEW strait_lab.pending_selection_items AS
    SELECT i.batch_id,i.candidate_id,i.run_id,i.source_id,i.source_revision
    FROM strait_lab.accessible_selection_batches b
    JOIN strait_lab.selection_items i USING (batch_id)
    JOIN strait_lab.selection_grants g
      ON (g.actor_id,g.business_id,g.work_id,g.source_id,g.source_revision,g.grant_id)
       = (b.actor_id,b.business_id,b.work_id,i.source_id,i.source_revision,i.grant_id)
    WHERE NOT i.finished
    FOR SHARE OF g;

CREATE FUNCTION strait_lab.save_selection(p_view uuid,p_region text,p_industry text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    IF p_view IS NULL OR p_view='00000000-0000-0000-0000-000000000000'
       OR p_region IS NULL OR p_region !~ '[^[:space:]]'
       OR p_industry IS NULL OR p_industry !~ '[^[:space:]]'
    THEN RETURN false; END IF;

    INSERT INTO selection_views
        SELECT p_view,actor_id,business_id,work_id,p_region,p_industry FROM research_access()
        ON CONFLICT DO NOTHING;
    IF FOUND THEN RETURN true; END IF;
    RETURN EXISTS (SELECT FROM accessible_selections
                   WHERE (view_id,region,industry)=(p_view,p_region,p_industry));
END;
$$;

CREATE FUNCTION strait_lab.selection_members(p_view uuid)
RETURNS TABLE(candidate_id uuid,run_id uuid,source_id uuid,source_revision integer)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
    SELECT candidate_id,run_id,source_id,source_revision
    FROM eligible_selection_items WHERE view_id=p_view
$$;

CREATE FUNCTION strait_lab.freeze_selection(p_view uuid,p_batch uuid,p_candidates uuid[])
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    IF p_batch IS NULL OR p_batch='00000000-0000-0000-0000-000000000000'
       OR array_ndims(p_candidates) IS DISTINCT FROM 1 OR cardinality(p_candidates)=0
    THEN RETURN false; END IF;

    -- 候補ごとに最大1行。重複、NULL、対象外のいずれも入力件数に届かない。
    WITH matched AS MATERIALIZED (
        SELECT * FROM eligible_selection_items
        WHERE view_id=p_view AND candidate_id=ANY(p_candidates)
    ), accepted AS (
        INSERT INTO selection_batches
            SELECT p_batch,p_view,read_grant_id,research_grant_id
            FROM matched GROUP BY read_grant_id,research_grant_id
            HAVING count(*)=cardinality(p_candidates)
            ON CONFLICT DO NOTHING RETURNING batch_id
    )
    INSERT INTO selection_items (batch_id,candidate_id,run_id,source_id,source_revision,grant_id)
        SELECT batch_id,candidate_id,run_id,source_id,source_revision,grant_id
        FROM accepted CROSS JOIN matched;
    IF FOUND THEN RETURN true; END IF;

    -- 同時受付が確定した場合も、次の文で当時の集合全体を照合する。
    RETURN EXISTS (
        SELECT FROM accessible_selection_batches b
        JOIN selection_items i USING (batch_id)
        WHERE b.batch_id=p_batch AND b.view_id=p_view
        HAVING array_agg(i.candidate_id ORDER BY i.candidate_id)
             = ARRAY(SELECT id FROM unnest(p_candidates) id ORDER BY id)
    );
END;
$$;

CREATE FUNCTION strait_lab.pending_selection(p_batch uuid)
RETURNS TABLE(candidate_id uuid,run_id uuid,source_id uuid,source_revision integer)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
    SELECT candidate_id,run_id,source_id,source_revision
    FROM pending_selection_items WHERE batch_id=p_batch
$$;

-- 名前だけを追加する。候補や出典を外から指定させず、既存関数が許した組に限定する。
-- 対応が欠けた行も残す。HTTP 側で NULL を検出し、部分的な一覧を返さない。
CREATE FUNCTION strait_lab.selection_display(p_id uuid,p_pending boolean)
RETURNS TABLE(candidate_id uuid,run_id uuid,source_id uuid,source_revision integer,display_name text)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
    WITH permitted AS (
        SELECT * FROM selection_members(p_id) WHERE NOT p_pending
        UNION ALL
        SELECT * FROM pending_selection(p_id) WHERE p_pending
    )
    SELECT m.candidate_id,m.run_id,m.source_id,m.source_revision,e.display_name
    FROM permitted m
    CROSS JOIN research_access() a
    -- 全候補との組合せを避け、許可済みの候補と版ごとに照合する。
    LEFT JOIN LATERAL (
        SELECT x.display_name FROM strait.work_candidate_evidence x
        WHERE (x.business_id,x.purpose,x.work_id,x.candidate_id,x.run_id,x.source_id,x.source_revision)
            = (a.business_id,'sales',a.work_id,m.candidate_id,m.run_id,m.source_id,m.source_revision)
          AND x.source_count=1
        OFFSET 0
    ) e ON true
$$;

CREATE FUNCTION strait_lab.finish_selection(p_batch uuid,p_candidate uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    -- 同時完了で待ったときも、更新先の行で未完了を再確認する。
    UPDATE selection_items SET finished=true
    WHERE batch_id=p_batch AND candidate_id=p_candidate AND NOT finished
      AND EXISTS (SELECT FROM pending_selection_items
                  WHERE batch_id=p_batch AND candidate_id=p_candidate);
    RETURN FOUND;
END;
$$;

REVOKE ALL ON FUNCTION strait_lab.save_selection(uuid,text,text), strait_lab.selection_members(uuid),
    strait_lab.freeze_selection(uuid,uuid,uuid[]), strait_lab.pending_selection(uuid),
    strait_lab.finish_selection(uuid,uuid), strait_lab.selection_display(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION strait_lab.save_selection(uuid,text,text), strait_lab.selection_members(uuid),
    strait_lab.freeze_selection(uuid,uuid,uuid[]), strait_lab.pending_selection(uuid),
    strait_lab.finish_selection(uuid,uuid), strait_lab.selection_display(uuid,boolean) TO strait_app;
COMMIT;
