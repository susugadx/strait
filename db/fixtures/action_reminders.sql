-- 使い捨て DB で actions.sql、outcomes.sql の後に一度だけ適用する。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' OR to_regclass('strait_lab.action_events') IS NULL
       OR to_regclass('strait_lab.outcome_events') IS NULL THEN
        RAISE EXCEPTION 'local action and outcome lab required';
    END IF;
    IF to_regclass('strait_lab.action_reminders') IS NOT NULL THEN
        RAISE EXCEPTION 'action reminders already installed';
    END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

-- 保留の判断版は追記専用の受付で識別する。期日と原稿版は元の受付から読む。
CREATE TABLE action_reminders (
    event_id bigint PRIMARY KEY REFERENCES action_receipts(event_id),
    checked_at strait.recorded_time NOT NULL
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON action_reminders
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
ALTER TABLE action_reminders ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_reminders ON action_reminders FOR SELECT TO strait_app USING (
    EXISTS (SELECT FROM action_receipts r WHERE r.event_id=action_reminders.event_id)
);
GRANT SELECT ON action_reminders TO strait_app;

-- 記録と再読で同じ受付順を使う。実施・見送りの後に古い保留へ戻らない。
CREATE VIEW deferred_actions WITH (security_invoker=true) AS
    SELECT e.business_id,e.purpose,e.work_id,e.action_id,e.event_id,e.artifact_id,e.revision,e.review_at,
           e.note,e.recorded_at
    FROM action_events e
    WHERE e.disposition='deferred' AND NOT EXISTS (
        SELECT FROM action_receipts later
        WHERE (later.business_id,later.purpose,later.work_id,later.action_id)
              =(e.business_id,e.purpose,e.work_id,e.action_id)
          AND later.event_id>e.event_id
    );
CREATE VIEW current_action_reminders WITH (security_invoker=true) AS
    SELECT d.business_id,d.purpose,d.work_id,d.action_id,d.event_id,d.artifact_id,d.revision,d.review_at,
           r.checked_at::timestamptz AS checked_at,d.note,d.recorded_at
    FROM deferred_actions d JOIN action_reminders r USING (event_id);
GRANT SELECT ON deferred_actions,current_action_reminders TO strait_app;

-- 結果を記録した後も、期日の来た実施を保存当時の版で確認する。
-- 閲覧できる受付の中で各観測の最新版を選び、未記録の実施も残す。
CREATE VIEW due_effect_reviews WITH (security_invoker=true) AS
    WITH latest AS (
        SELECT DISTINCT ON (business_id,purpose,work_id,outcome_id)
               business_id,purpose,work_id,implementation_id,outcome_id,observation_status,finality
        FROM outcome_events
        ORDER BY business_id,purpose,work_id,outcome_id,revision DESC
    )
    SELECT a.business_id,a.purpose,a.work_id,a.action_id,a.event_id,a.artifact_id,a.revision,
           a.implementation_id,a.performed_at,a.review_at,
           count(o.outcome_id) AS outcome_count,
           count(*) FILTER (WHERE o.observation_status='not_collected') AS not_collected_count,
           count(*) FILTER (WHERE o.observation_status='failed') AS failed_count,
           count(*) FILTER (WHERE o.observation_status='missing') AS missing_count,
           count(*) FILTER (WHERE o.finality='provisional') AS provisional_count,
           count(*) FILTER (WHERE o.finality='final') AS final_count
    FROM action_events a LEFT JOIN latest o USING (business_id,purpose,work_id,implementation_id)
    WHERE a.disposition='accepted' AND a.implementation_id IS NOT NULL AND a.review_at<=statement_timestamp()
    GROUP BY a.business_id,a.purpose,a.work_id,a.action_id,a.event_id,a.artifact_id,a.revision,
             a.implementation_id,a.performed_at,a.review_at;
GRANT SELECT ON due_effect_reviews TO strait_app;

CREATE FUNCTION record_due_actions() RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    g strait.work_grants;
    permission bigint;
    checked timestamptz;
    added bigint;
BEGIN
    -- begin_access が保持する閲覧許可に対応した追記許可、仕事の順で施策記録と直列化する。
    SELECT * INTO g FROM strait.current_grant()
        WHERE entry='web' AND operation='read_work' AND purpose IN ('acquisition','client_operations');
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT permission_id INTO permission FROM action_grants WHERE grant_id=g.grant_id FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    PERFORM 1 FROM strait.works w
        WHERE (w.business_id,w.purpose,w.work_id)=(g.business_id,g.purpose,g.work_id)
        FOR NO KEY UPDATE OF w;
    IF NOT FOUND THEN RETURN NULL; END IF;

    PERFORM 1 FROM strait.current_grant() c JOIN action_grants a USING (grant_id)
        WHERE c=g AND a.permission_id=permission;
    IF NOT FOUND THEN RETURN NULL; END IF;

    checked := clock_timestamp();
    INSERT INTO action_reminders (event_id,checked_at)
        SELECT d.event_id,checked FROM deferred_actions d
        WHERE (d.business_id,d.purpose,d.work_id)=(g.business_id,g.purpose,g.work_id)
          AND d.review_at<=checked
        ON CONFLICT (event_id) DO NOTHING;
    GET DIAGNOSTICS added = ROW_COUNT;
    RETURN added;
END;
$$;
REVOKE ALL ON FUNCTION record_due_actions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION record_due_actions() TO strait_app;
COMMIT;
