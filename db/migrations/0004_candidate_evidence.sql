BEGIN;
SET LOCAL search_path = pg_catalog, strait, pg_temp;

-- 既存の候補の列は変えず、発見時の実行も含めて補足情報を対応付ける。
ALTER TABLE work_candidates
    ADD UNIQUE (business_id, purpose, work_id, candidate_id, run_id);

CREATE TABLE strait.candidate_details (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    run_id uuid NOT NULL,
    checked_at recorded_time NOT NULL,
    proposal_basis text NOT NULL CHECK (btrim(proposal_basis) <> ''),
    unverified text[] NOT NULL,
    source_count integer NOT NULL CHECK (source_count >= 0),
    PRIMARY KEY (business_id, purpose, work_id, candidate_id),
    UNIQUE (business_id, purpose, work_id, candidate_id, run_id),
    CONSTRAINT candidate_details_candidate_fk
        FOREIGN KEY (business_id, purpose, work_id, candidate_id, run_id)
        REFERENCES work_candidates (business_id, purpose, work_id, candidate_id, run_id)
);

-- 実行全体ではなく、この候補に使った出典版だけを順に記録する。
CREATE TABLE strait.candidate_sources (
    business_id uuid NOT NULL,
    purpose work_purpose NOT NULL,
    work_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    run_id uuid NOT NULL,
    position integer NOT NULL CHECK (position > 0),
    source_id uuid NOT NULL,
    source_revision integer NOT NULL,
    PRIMARY KEY (business_id, purpose, work_id, candidate_id, position),
    UNIQUE (business_id, purpose, work_id, candidate_id, source_id, source_revision),
    CONSTRAINT candidate_sources_candidate_fk
        FOREIGN KEY (business_id, purpose, work_id, candidate_id, run_id)
        REFERENCES candidate_details (business_id, purpose, work_id, candidate_id, run_id),
    CONSTRAINT candidate_sources_run_source_fk
        FOREIGN KEY (business_id, purpose, work_id, run_id, source_id, source_revision)
        REFERENCES run_sources
);

-- 候補の確定時に 1..source_count の全位置が埋まる。件数と対応は確定後に変更できない。
CREATE FUNCTION strait.check_candidate_evidence() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, strait, pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME = 'candidate_details' THEN
        IF NEW.source_count <> (
            SELECT count(*) FROM candidate_sources
            WHERE (business_id, purpose, work_id, candidate_id)
                = (NEW.business_id, NEW.purpose, NEW.work_id, NEW.candidate_id)
        ) THEN
            RAISE EXCEPTION 'incomplete candidate evidence' USING ERRCODE = '23514';
        END IF;
    ELSIF NOT EXISTS (
        SELECT FROM candidate_details
        WHERE (business_id, purpose, work_id, candidate_id)
            = (NEW.business_id, NEW.purpose, NEW.work_id, NEW.candidate_id)
          AND NEW.position <= source_count
    ) THEN
        RAISE EXCEPTION 'unexpected evidence position' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION strait.check_candidate_evidence() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER candidate_evidence_complete
    AFTER INSERT ON candidate_details DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION strait.check_candidate_evidence();
CREATE TRIGGER candidate_evidence_position
    AFTER INSERT ON candidate_sources
    FOR EACH ROW EXECUTE FUNCTION strait.check_candidate_evidence();

CREATE TRIGGER candidate_details_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON candidate_details
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();
CREATE TRIGGER candidate_sources_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON candidate_sources
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_rewrite();

ALTER TABLE candidate_details ENABLE ROW LEVEL SECURITY;
ALTER TABLE candidate_sources ENABLE ROW LEVEL SECURITY;

CREATE POLICY read_work ON candidate_details FOR SELECT TO strait_app
    USING (strait.has_access(business_id, purpose, work_id, 'read_work'));
CREATE POLICY read_work ON candidate_sources FOR SELECT TO strait_app
    USING (strait.has_access(business_id, purpose, work_id, 'read_work'));

-- 補足情報のある候補を返す。出典0件なら位置と資料の列を NULL にする。
CREATE VIEW strait.work_candidate_evidence WITH (security_invoker = true) AS
    SELECT c.business_id, c.purpose, c.work_id, c.candidate_id, c.run_id,
        c.display_name, c.region, c.industry, d.checked_at, d.proposal_basis, d.unverified,
        d.source_count, s.position, s.source_id, s.source_revision, r.retrieved_at AS acquired_at,
        r.locator, r.published_at, r.period_start, r.period_end, r.time_zone, r.usage_terms
    FROM work_candidates AS c
    JOIN candidate_details AS d USING (business_id, purpose, work_id, candidate_id, run_id)
    LEFT JOIN candidate_sources AS s USING (business_id, purpose, work_id, candidate_id, run_id)
    LEFT JOIN source_revisions AS r
        ON (s.business_id, s.purpose, s.source_id, s.source_revision)
         = (r.business_id, r.purpose, r.source_id, r.revision)
    WHERE d.source_count = 0 OR r.source_id IS NOT NULL;

-- 旧提案を補足の有無で落とさない。保存済みの版から当時の宛先を引く。
CREATE VIEW strait.saved_sales_recipients WITH (security_invoker = true) AS
    SELECT a.business_id, a.purpose, a.work_id, a.artifact_id, a.revision,
           a.content, a.saved_at, c.candidate_id, c.display_name, c.region, c.industry,
           d.source_count
    FROM artifact_revisions AS a
    JOIN artifacts AS f USING (business_id, purpose, work_id, artifact_id)
    LEFT JOIN work_candidates AS c
        ON (c.business_id, c.purpose, c.work_id, c.candidate_id::text)
         = (a.business_id, a.purpose, a.work_id, a.content->>'candidate_id')
    LEFT JOIN candidate_details AS d
        ON (d.business_id, d.purpose, d.work_id, d.candidate_id)
         = (c.business_id, c.purpose, c.work_id, c.candidate_id)
    WHERE a.purpose = 'sales' AND f.kind = 'proposal';

GRANT SELECT ON candidate_details, candidate_sources, work_candidate_evidence,
    saved_sales_recipients TO strait_app;

COMMIT;
