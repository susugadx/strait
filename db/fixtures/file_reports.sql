-- 本人の自社集客用。通常移行や他の仕事の閲覧には含めない。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
SET LOCAL search_path = strait_lab, pg_catalog, pg_temp;

-- 対象と両端を含む観測期間は所有側で登録する。変更は別の出典とする。
CREATE TABLE file_report_sources (
    source_id uuid PRIMARY KEY CHECK (source_id <> '00000000-0000-0000-0000-000000000000'),
    actor_id uuid NOT NULL,
    business_id uuid NOT NULL,
    purpose strait.work_purpose NOT NULL CHECK (purpose = 'acquisition'),
    work_id uuid NOT NULL,
    medium text NOT NULL CHECK (medium IN ('search_console', 'ga4')),
    property_id text NOT NULL CHECK (btrim(property_id) <> ''),
    period_start date NOT NULL CHECK (isfinite(period_start)),
    period_end date NOT NULL CHECK (isfinite(period_end) AND period_start <= period_end),
    retain_until strait.recorded_time NOT NULL,
    FOREIGN KEY (business_id, purpose, work_id) REFERENCES strait.works
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON file_report_sources
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();

-- 操作の期限と、取込時に版へ固定する保有期限を分ける。撤回は削除で行う。
CREATE TABLE file_report_grants (
    permission_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    grant_id bigint NOT NULL REFERENCES strait.work_grants(grant_id) ON DELETE CASCADE,
    source_id uuid NOT NULL REFERENCES file_report_sources,
    operation text NOT NULL CHECK (operation IN ('import', 'read')),
    expires_at strait.recorded_time NOT NULL,
    version_retain_until strait.recorded_time,
    UNIQUE (grant_id, source_id, operation),
    CHECK ((operation = 'import') = (version_retain_until IS NOT NULL))
);
CREATE TRIGGER immutable_permission BEFORE UPDATE ON file_report_grants
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();

-- 本文は取込側が検証・正規化した版全体。原文や個別の拒否値は渡さない。
CREATE TABLE file_report_versions (
    source_id uuid NOT NULL REFERENCES file_report_sources,
    revision integer NOT NULL CHECK (revision > 0),
    permission_id bigint NOT NULL,
    acquired_at strait.recorded_time NOT NULL,
    stored_at strait.recorded_time NOT NULL,
    stored_by xid8 NOT NULL DEFAULT pg_current_xact_id(),
    retain_until strait.recorded_time NOT NULL,
    payload bytea NOT NULL CHECK (octet_length(payload) > 0),
    PRIMARY KEY (source_id, revision),
    CHECK (acquired_at <= stored_at AND stored_at < retain_until)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON file_report_versions
    FOR EACH STATEMENT EXECUTE FUNCTION strait.reject_history_rewrite();
REVOKE ALL ON file_report_sources, file_report_grants, file_report_versions FROM PUBLIC, strait_app;

-- begin_access の仕事の閲覧許可と、要求の発行番号に対応する追加許可を照合する。
-- 初回取込も出典で直列化し、待機後の別の文で保存版と現在時刻を調べる。
CREATE FUNCTION lock_file_report(src uuid, permission bigint, action text)
RETURNS TABLE (medium text, property_id text, period_start date, period_end date,
               expires_at timestamptz, retain_until timestamptz)
LANGUAGE plpgsql SET search_path = pg_catalog, strait_lab, pg_temp AS $$
BEGIN
    RETURN QUERY
        SELECT s.medium, s.property_id, s.period_start, s.period_end, p.expires_at::timestamptz,
               least(s.retain_until, p.version_retain_until)::timestamptz
        FROM strait.current_grant() g
        JOIN file_report_grants p ON p.grant_id = g.grant_id
        JOIN file_report_sources s ON s.source_id = p.source_id
            AND (s.actor_id, s.business_id, s.purpose, s.work_id)
              = (g.actor_id, g.business_id, g.purpose, g.work_id)
        WHERE g.entry = 'web' AND g.operation = 'read_work' AND g.purpose = 'acquisition'
          AND (p.source_id, p.permission_id, p.operation) = (src, permission, action)
        FOR SHARE OF p FOR NO KEY UPDATE OF s;
END;
$$;
REVOKE ALL ON FUNCTION lock_file_report(uuid, bigint, text) FROM PUBLIC;

CREATE FUNCTION store_file_report(src uuid, permission bigint, medium text, property_id text,
                                  period_start date, period_end date, rev integer,
                                  acquired timestamptz, body bytea)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    scope record;
    prior file_report_versions;
    at_store timestamptz;
BEGIN
    SELECT * INTO scope FROM lock_file_report(src, permission, 'import');
    IF NOT FOUND OR (scope.medium, scope.property_id, scope.period_start, scope.period_end)
        IS DISTINCT FROM (medium, property_id, period_start, period_end)
        OR rev IS NULL OR rev <= 0 OR acquired IS NULL OR NOT isfinite(acquired)
        OR (acquired AT TIME ZONE 'UTC')::date <= scope.period_end
        OR body IS NULL OR octet_length(body) = 0 THEN
        RETURN false;
    END IF;

    SELECT * INTO prior FROM file_report_versions v WHERE v.source_id = src AND v.revision = rev;
    at_store := clock_timestamp();
    IF at_store >= scope.expires_at OR at_store >= scope.retain_until OR acquired > at_store THEN
        RETURN false;
    END IF;
    IF FOUND THEN
        -- 再取得しても初回の時刻と保有期限を保ち、取込許可だけでは値を返さない。
        RETURN at_store < prior.retain_until AND prior.payload = body;
    END IF;
    INSERT INTO file_report_versions (source_id, revision, permission_id, acquired_at,
                                      stored_at, retain_until, payload)
        VALUES (src, rev, permission, acquired, at_store, scope.retain_until, body);
    RETURN true;
END;
$$;

CREATE FUNCTION read_file_report(src uuid, permission bigint, as_of timestamptz, rev integer DEFAULT NULL)
RETURNS TABLE (source_id uuid, medium text, property_id text, period_start date, period_end date,
               revision integer, acquired_at timestamptz, available_at timestamptz, payload bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, strait_lab, pg_temp AS $$
DECLARE
    scope record;
    chosen file_report_versions;
    committed timestamptz;
    at_read timestamptz;
BEGIN
    SELECT * INTO scope FROM lock_file_report(src, permission, 'read');
    IF NOT FOUND OR as_of IS NULL OR NOT isfinite(as_of) THEN RETURN; END IF;
    -- 締切はコミット記録との比較だけに使う。当時の入力の再読には実際に採用した出典と版を指定する。
    -- 時刻が不明な版を飛ばして旧版に戻らない。未確定の保存も同じ取引では読めない。
    IF current_setting('track_commit_timestamp') <> 'on' THEN RETURN; END IF;
    FOR chosen IN SELECT v.* FROM file_report_versions v
        WHERE v.source_id = src AND (rev IS NULL OR v.revision = rev)
        ORDER BY v.revision DESC
    LOOP
        IF chosen.stored_by = pg_current_xact_id() THEN RETURN; END IF;
        committed := pg_xact_commit_timestamp(chosen.stored_by::xid);
        IF committed IS NULL OR committed < chosen.stored_at THEN RETURN; END IF;
        IF committed > as_of THEN CONTINUE; END IF;
        at_read := clock_timestamp();
        IF as_of > at_read OR at_read >= scope.expires_at OR at_read >= scope.retain_until
            OR at_read >= chosen.retain_until THEN RETURN; END IF;
        RETURN QUERY SELECT src, scope.medium, scope.property_id, scope.period_start, scope.period_end,
            chosen.revision, chosen.acquired_at::timestamptz, committed, chosen.payload;
        RETURN;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION store_file_report(uuid, bigint, text, text, date, date, integer, timestamptz, bytea),
    read_file_report(uuid, bigint, timestamptz, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION store_file_report(uuid, bigint, text, text, date, date, integer, timestamptz, bytea),
    read_file_report(uuid, bigint, timestamptz, integer) TO strait_app;
COMMIT;
