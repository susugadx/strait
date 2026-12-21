\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = strait, pg_catalog;

CREATE FUNCTION pg_temp.require(label text, satisfied boolean) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF satisfied IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'FAIL: %', label;
    END IF;
    RAISE NOTICE 'PASS: %', label;
END;
$$;

CREATE FUNCTION pg_temp.expect_error(label text, statement text, expected_state text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE statement;
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE <> expected_state THEN
            RAISE;
        END IF;
        RAISE NOTICE 'PASS: %', label;
        RETURN;
    END;
    RAISE EXCEPTION 'FAIL: % (expected SQLSTATE %)', label, expected_state;
END;
$$;

CREATE FUNCTION pg_temp.id(n integer) RETURNS uuid
LANGUAGE sql IMMUTABLE RETURN ('00000000-0000-4000-8000-' || lpad(n::text, 12, '0'))::uuid;

INSERT INTO businesses VALUES
    (pg_temp.id(1), 'Example sales business'),
    (pg_temp.id(2), 'Example supported business');

INSERT INTO works (business_id, purpose, work_id, objective) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), 'Compare two unknown companies by region and industry'),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), 'Track inquiries for a supported business'),
    (pg_temp.id(1), 'sales', pg_temp.id(20), 'Another sales work'),
    (pg_temp.id(1), 'exploration', pg_temp.id(21), 'Explore a new business');

INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(4), pg_temp.id(7), '{"region":"Example region","industry":"Example industry"}'),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(14), pg_temp.id(17), '{}'),
    (pg_temp.id(1), 'sales', pg_temp.id(20), pg_temp.id(22), pg_temp.id(23), '{}');

SELECT pg_temp.require('work and run start without a company or site',
    EXISTS (SELECT FROM works JOIN work_runs USING (business_id, purpose, work_id)
            WHERE business_id = pg_temp.id(1) AND purpose = 'sales' AND work_id = pg_temp.id(3))
    AND NOT EXISTS (SELECT FROM companies)
    AND NOT EXISTS (SELECT FROM business_sites));

INSERT INTO companies VALUES (pg_temp.id(30));
INSERT INTO business_companies VALUES
    (pg_temp.id(1), pg_temp.id(30), 'prospect', 'Example Company'),
    (pg_temp.id(2), pg_temp.id(30), 'owner', 'Example Company');
INSERT INTO business_sites VALUES
    (pg_temp.id(2), pg_temp.id(31), 'https://supported.example.invalid/', pg_temp.id(30), 'owner');
INSERT INTO work_sites VALUES (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(31));
INSERT INTO work_candidates VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(32), pg_temp.id(4), 'Example Company', 'North', 'Design'),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(33), pg_temp.id(4), 'Example Company', 'South', 'Design');

SELECT pg_temp.require('same company can have distinct roles; same-name candidates start pending',
    (SELECT array_agg(role ORDER BY business_id) = ARRAY['prospect', 'owner']
     FROM business_companies WHERE company_id = pg_temp.id(30))
    AND
    (SELECT count(*) = 2 FROM work_candidates
     LEFT JOIN work_company_links USING (business_id, purpose, work_id, candidate_id)
     WHERE work_id = pg_temp.id(3) AND link_id IS NULL));

INSERT INTO work_company_links (business_id, purpose, work_id, link_id, candidate_id, company_id, company_role)
VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(34), pg_temp.id(32), pg_temp.id(30), 'prospect');

SELECT pg_temp.require('confirming one candidate leaves the other pending',
    (SELECT array_agg(candidate_id) = ARRAY[pg_temp.id(33)]
     FROM work_candidates
     LEFT JOIN work_company_links USING (business_id, purpose, work_id, candidate_id)
     WHERE work_id = pg_temp.id(3) AND link_id IS NULL));

SELECT pg_temp.expect_error('company role from another business', $sql$
    INSERT INTO work_company_links (business_id, purpose, work_id, link_id, candidate_id, company_id, company_role)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(35), pg_temp.id(33), pg_temp.id(30), 'owner')
$sql$, '23503');

SELECT pg_temp.expect_error('candidate from another work in the same purpose', $sql$
    INSERT INTO work_company_links (business_id, purpose, work_id, link_id, candidate_id, company_id, company_role)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(20), pg_temp.id(35), pg_temp.id(33), pg_temp.id(30), 'prospect')
$sql$, '23503');

SELECT pg_temp.expect_error('site from another business', $sql$
    INSERT INTO work_sites VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(31))
$sql$, '23503');

SELECT pg_temp.expect_error('site with an incomplete company relation', $sql$
    INSERT INTO business_sites (business_id, site_id, locator, company_id)
    VALUES (pg_temp.id(1), pg_temp.id(36), 'https://candidate.example.invalid/', pg_temp.id(30))
$sql$, '23514');


INSERT INTO sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(5)),
    (pg_temp.id(2), 'client_operations', pg_temp.id(15)),
    (pg_temp.id(1), 'exploration', pg_temp.id(25));

INSERT INTO source_revisions (business_id, purpose, source_id, revision, locator, retrieved_at, usage_terms, content) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(5), 1, 'https://listing.example.invalid/', '2026-01-12T09:00:00+09:00', 'Example internal use', '{"employees":20}'),
    (pg_temp.id(2), 'client_operations', pg_temp.id(15), 1, 'https://supported.example.invalid/', '2026-01-12T09:30:00+09:00', 'Example internal use', '{"inquiries":0}'),
    (pg_temp.id(1), 'exploration', pg_temp.id(25), 1, 'https://ideas.example.invalid/', '2026-01-12T09:45:00+09:00', 'Example internal use', '{}');

INSERT INTO run_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(4), pg_temp.id(5), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(14), pg_temp.id(15), 1);

SELECT pg_temp.expect_error('source from another business', $sql$
    INSERT INTO run_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(4), pg_temp.id(15), 1)
$sql$, '23503');

SELECT pg_temp.expect_error('source from another purpose in the same business', $sql$
    INSERT INTO run_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(4), pg_temp.id(25), 1)
$sql$, '23503');

SELECT pg_temp.expect_error('run from another work in the same purpose', $sql$
    INSERT INTO run_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(22), pg_temp.id(5), 1)
$sql$, '23503');

SELECT pg_temp.expect_error('nonexistent source revision', $sql$
    INSERT INTO run_sources VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(4), pg_temp.id(5), 2)
$sql$, '23503');

INSERT INTO artifacts VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 'proposal'),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(16), 'proposal');

INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 1, pg_temp.id(4),
        jsonb_build_object('draft', 'Compare two companies', 'candidate_id', pg_temp.id(32))),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(16), 1, pg_temp.id(14), '{"draft":"Track inquiries"}');

INSERT INTO artifact_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 1, pg_temp.id(4), pg_temp.id(5), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(16), 1, pg_temp.id(14), pg_temp.id(15), 1);

INSERT INTO decisions (business_id, purpose, work_id, decision_id, artifact_id, artifact_revision, disposition, reason) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(8), pg_temp.id(6), 1, 'accepted', 'Example fit'),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(18), pg_temp.id(16), 1, 'accepted', 'Example review');

INSERT INTO implementations VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(9), pg_temp.id(8), '2026-01-15T09:00:00+09:00', 'Example sales work performed'),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(19), pg_temp.id(18), '2026-01-15T09:00:00+09:00', 'Example measurement performed');

-- 施策後の計測は提案時の資料から分け、再計測では訂正前の資料も残す。
INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input, is_measurement) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(70), pg_temp.id(71), '{}', true),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(72), pg_temp.id(73), '{}', true),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(74), pg_temp.id(75), '{}', true),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(76), pg_temp.id(77), '{}', true);
INSERT INTO sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(80)),
    (pg_temp.id(2), 'client_operations', pg_temp.id(81)),
    (pg_temp.id(2), 'client_operations', pg_temp.id(82)),
    (pg_temp.id(2), 'client_operations', pg_temp.id(83));
INSERT INTO source_revisions (business_id, purpose, source_id, revision, locator, retrieved_at, usage_terms, content)
SELECT s.business_id, s.purpose, s.source_id, v.rev, 'https://measure.example.invalid/' || v.id,
       '2026-02-01T00:00:00+09:00'::timestamptz + v.rev * interval '1 day', 'Example',
       jsonb_build_object('count', v.amount)
FROM (VALUES (80, 1, 1), (81, 1, 0), (82, 1, 6), (82, 2, 8), (82, 3, 5), (83, 1, 2)) AS v(id, rev, amount)
JOIN sources s ON s.source_id = pg_temp.id(v.id);
INSERT INTO run_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(70), pg_temp.id(80), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(72), pg_temp.id(81), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(72), pg_temp.id(82), 2),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(76), pg_temp.id(82), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(72), pg_temp.id(83), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(74), pg_temp.id(82), 3);

INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id, kind, metric, unit,
                      observation_status, finality, value, period_start, period_end, time_zone,
                      measurement_run_id, source_id, source_revision) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(10), pg_temp.id(9), 'own_order', 'orders', 'count',
     'observed', 'final', 1, '2026-01-15T00:00:00+09:00', '2026-02-01T00:00:00+09:00', '+09:00', pg_temp.id(70), pg_temp.id(80), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(11), pg_temp.id(19), 'supported_business_result', 'inquiries', 'count',
     'observed', 'final', 0, '2026-01-15T00:00:00+09:00', '2026-02-01T00:00:00+09:00', '+09:00', pg_temp.id(72), pg_temp.id(81), 1),
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(12), pg_temp.id(19), 'supported_business_result', 'sessions', 'count',
     'not_collected', NULL, NULL, '2026-01-15T00:00:00+09:00', '2026-02-01T00:00:00+09:00', '+09:00', NULL, NULL, NULL);

SELECT pg_temp.require('own order and supported business result retain separate scope and kind',
    (SELECT sum(value) = 1 FROM current_outcomes
     WHERE business_id = pg_temp.id(1) AND kind = 'own_order')
    AND
    (SELECT sum(value) = 0 FROM current_outcomes
     WHERE business_id = pg_temp.id(2) AND kind = 'supported_business_result')
    AND
    (SELECT count(*) = 1 FROM current_outcomes
     WHERE business_id = pg_temp.id(2) AND observation_status = 'not_collected' AND value IS NULL));

-- 暫定6件、確定8件、訂正5件。同じ条件の別の観測は合算対象に残す。
INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                      kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone, revision,
                      measurement_run_id, source_id, source_revision)
SELECT business_id, purpose, work_id, pg_temp.id(v.id), implementation_id,
       kind, metric, unit, observation_status, v.state, v.amount, period_start, period_end, time_zone, v.rev,
       pg_temp.id(v.run), pg_temp.id(v.source), v.rev
FROM outcomes CROSS JOIN (VALUES
    (60, 6, 1, 76, 82, 'provisional'), (60, 8, 2, 72, 82, 'final'),
    (61, 2, 1, 72, 83, 'final')
) AS v(id, amount, rev, run, source, state)
WHERE outcome_id = pg_temp.id(11);

-- 確定8件の時点で次の提案を作成し、後で観測値を訂正する。
INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input) VALUES
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(101), pg_temp.id(102), '{}');
INSERT INTO artifacts VALUES
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(103), 'proposal');
INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content) VALUES
    (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(103), 1, pg_temp.id(101), '{"cost_jpy":12000}');
INSERT INTO artifact_outcomes
SELECT business_id, purpose, work_id, pg_temp.id(103), 1, outcome_id, revision
FROM current_outcomes WHERE outcome_id = pg_temp.id(60);

INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                      kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone,
                      revision, measurement_run_id, source_id, source_revision)
SELECT business_id, purpose, work_id, outcome_id, implementation_id, kind, metric, unit, observation_status,
       'final', 5, period_start, period_end, time_zone, 3, pg_temp.id(74), source_id, 3
FROM current_outcomes WHERE outcome_id = pg_temp.id(60);

SELECT pg_temp.require('saved proposal retains its confirmed cost after correction',
    (SELECT (a.content->>'cost_jpy')::numeric / o.value = 1500 AND o.finality = 'final'
            AND (a.content->>'cost_jpy')::numeric / latest.value = 2400
     FROM artifact_outcomes r
     JOIN artifact_revisions a ON (a.business_id, a.purpose, a.work_id, a.artifact_id, a.revision)
          = (r.business_id, r.purpose, r.work_id, r.artifact_id, r.artifact_revision)
     JOIN outcomes o ON (o.business_id, o.purpose, o.work_id, o.outcome_id, o.revision)
          = (r.business_id, r.purpose, r.work_id, r.outcome_id, r.outcome_revision)
     JOIN current_outcomes latest ON (latest.business_id, latest.purpose, latest.work_id, latest.outcome_id)
          = (r.business_id, r.purpose, r.work_id, r.outcome_id)
     WHERE r.artifact_id = pg_temp.id(103) AND r.artifact_revision = 1));

SELECT pg_temp.expect_error('proposal cannot cite another business outcome', $sql$
    INSERT INTO artifact_outcomes VALUES
        (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 1, pg_temp.id(60), 2)
$sql$, '23503');
SELECT pg_temp.expect_error('proposal cannot replace a cited outcome', $sql$
    UPDATE artifact_outcomes SET outcome_revision = 3
$sql$, '55000');

SELECT pg_temp.require('provisional, confirmed and corrected values reproduce the unit costs',
    (SELECT array_agg(finality ORDER BY revision) = ARRAY['provisional','final','final']
        AND array_agg(12000 / value ORDER BY revision) = ARRAY[2000,1500,2400]::numeric[]
     FROM outcomes WHERE outcome_id = pg_temp.id(60))
    AND (SELECT finality = 'final' AND revision = 3 FROM current_outcomes WHERE outcome_id = pg_temp.id(60)));

SELECT pg_temp.expect_error('a measured value cannot omit finality', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, value, period_start, period_end, time_zone,
                          measurement_run_id, source_id, source_revision)
    SELECT business_id, purpose, work_id, pg_temp.id(95), implementation_id, kind, metric, unit,
           observation_status, value, period_start, period_end, time_zone, measurement_run_id, source_id, source_revision
    FROM current_outcomes WHERE outcome_id = pg_temp.id(60)
$sql$, '23514');

SELECT pg_temp.expect_error('missing data cannot be confirmed', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, finality, period_start, period_end, time_zone)
    SELECT business_id, purpose, work_id, pg_temp.id(94), implementation_id, kind, metric, unit,
           'missing', 'final', period_start, period_end, time_zone
    FROM current_outcomes WHERE outcome_id = pg_temp.id(60)
$sql$, '23514');

SELECT pg_temp.require('current aggregation counts only the latest version and keeps independent events',
    (SELECT sum(value) = 7 FROM current_outcomes
     WHERE business_id = pg_temp.id(2) AND metric = 'inquiries')
    AND (SELECT value = 8 FROM outcomes WHERE outcome_id = pg_temp.id(60) AND revision = 2)
    AND (SELECT value = 5 FROM current_outcomes WHERE outcome_id = pg_temp.id(60)));

SELECT pg_temp.require('each measurement including zero and the superseded eight resolves its own evidence',
    (SELECT count(*) = 6 AND bool_and(o.value = (s.content->>'count')::numeric
                                   AND s.retrieved_at >= o.period_end)
     FROM outcomes o
     JOIN source_revisions s ON (o.business_id, o.purpose, o.source_id, o.source_revision)
         = (s.business_id, s.purpose, s.source_id, s.revision)
     WHERE o.observation_status = 'observed'));

SELECT pg_temp.expect_error('measured zero requires evidence', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone)
    SELECT business_id, purpose, work_id, pg_temp.id(90), implementation_id,
           kind, metric, unit, 'observed', 'final', 0, period_start, period_end, time_zone
    FROM current_outcomes WHERE outcome_id = pg_temp.id(60)
$sql$, '23514');

SELECT pg_temp.expect_error('proposal evidence cannot stand in for a measurement', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone,
                          measurement_run_id, source_id, source_revision)
    SELECT business_id, purpose, work_id, pg_temp.id(96), implementation_id, kind, metric, unit,
           observation_status, finality, value, period_start, period_end, time_zone, pg_temp.id(4), pg_temp.id(5), 1
    FROM current_outcomes WHERE outcome_id = pg_temp.id(10)
$sql$, '23503');

SELECT pg_temp.expect_error('measurement run cannot be the authoring run', $sql$
    INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content)
    SELECT business_id, purpose, work_id, artifact_id, 2, pg_temp.id(70), content
    FROM artifact_revisions WHERE run_id = pg_temp.id(4)
$sql$, '23503');

SELECT pg_temp.expect_error('an earlier measurement run cannot cite the corrected source', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone,
                          measurement_run_id, source_id, source_revision)
    SELECT business_id, purpose, work_id, pg_temp.id(91), implementation_id,
           kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone,
           pg_temp.id(72), source_id, source_revision
    FROM current_outcomes WHERE outcome_id = pg_temp.id(60)
$sql$, '23503');

SELECT pg_temp.expect_error('source period must have finite boundaries', $sql$
    INSERT INTO source_revisions (business_id, purpose, source_id, revision, locator, retrieved_at,
                                  period_start, period_end, time_zone, usage_terms, content)
    SELECT business_id, purpose, source_id, 2, locator, retrieved_at, retrieved_at, 'infinity', '+09:00', usage_terms, content
    FROM source_revisions WHERE source_id = pg_temp.id(80)
$sql$, '23514');

SELECT pg_temp.expect_error('outcome period must have finite boundaries', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone)
    SELECT business_id, purpose, work_id, pg_temp.id(92), implementation_id,
           kind, metric, unit, 'missing', NULL, NULL, '-infinity', period_end, time_zone
    FROM current_outcomes WHERE outcome_id = pg_temp.id(60)
$sql$, '23514');

SELECT pg_temp.expect_error('outcomes cannot skip a revision', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id,
                          kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone, revision,
                          measurement_run_id, source_id, source_revision)
    SELECT business_id, purpose, work_id, outcome_id, implementation_id,
           kind, metric, unit, observation_status, finality, 3, period_start, period_end, time_zone, 5,
           measurement_run_id, source_id, source_revision
    FROM current_outcomes WHERE outcome_id = pg_temp.id(60)
$sql$, '23503');

SELECT pg_temp.expect_error('missing measurement cannot masquerade as zero', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id, kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone)
    VALUES (pg_temp.id(2), 'client_operations', pg_temp.id(13), pg_temp.id(50), pg_temp.id(19), 'supported_business_result', 'sessions', 'count', 'not_collected', NULL, 0, '2026-01-15T00:00:00+09:00', '2026-02-01T00:00:00+09:00', '+09:00')
$sql$, '23514');

SELECT pg_temp.expect_error('decision cannot refer to a proposal from another business', $sql$
    INSERT INTO decisions (business_id, purpose, work_id, decision_id, artifact_id, artifact_revision, disposition, reason)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(51), pg_temp.id(16), 1, 'accepted', 'Example')
$sql$, '23503');

SELECT pg_temp.expect_error('implementation cannot refer to a decision from another business', $sql$
    INSERT INTO implementations VALUES
        (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(52), pg_temp.id(18), '2026-01-15T09:00:00+09:00', 'Example')
$sql$, '23503');

SELECT pg_temp.expect_error('outcome cannot refer to an implementation from another business', $sql$
    INSERT INTO outcomes (business_id, purpose, work_id, outcome_id, implementation_id, kind, metric, unit, observation_status, finality, value, period_start, period_end, time_zone)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(53), pg_temp.id(19), 'own_order', 'orders', 'count', 'missing', NULL, NULL, '2026-01-15T00:00:00+09:00', '2026-02-01T00:00:00+09:00', '+09:00')
$sql$, '23503');


SELECT pg_temp.expect_error('source revisions cannot skip the preceding revision', $sql$
    INSERT INTO source_revisions (business_id, purpose, source_id, revision, locator, retrieved_at, usage_terms, content)
    VALUES (pg_temp.id(1), 'sales', pg_temp.id(5), 3, 'https://listing.example.invalid/', now(), 'Example internal use', '{}')
$sql$, '23503');

SELECT pg_temp.expect_error('an unknown UTC offset cannot define a period', $sql$
    INSERT INTO source_revisions (
        business_id, purpose, source_id, revision, locator, retrieved_at, period_start, period_end,
        time_zone, usage_terms, content
    ) VALUES (
        pg_temp.id(1), 'sales', pg_temp.id(5), 2, 'https://listing.example.invalid/', now(),
        '2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00', '-00:00', 'Example internal use', '{}'
    )
$sql$, '23514');

INSERT INTO source_revisions (
    business_id, purpose, source_id, revision, locator, retrieved_at, period_start, period_end,
    time_zone, usage_terms, content
) VALUES (
    pg_temp.id(1), 'sales', pg_temp.id(5), 2, 'https://listing.example.invalid/', '2026-01-16T09:00:00+09:00',
    '2026-01-01T00:00:00+09:00', '2026-02-01T00:00:00+09:00', '+09:00', 'Example internal use', '{"employees":12}'
);

INSERT INTO work_runs (business_id, purpose, work_id, run_id, request_id, input) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(40), pg_temp.id(41), '{"reason":"Review corrected evidence"}');
INSERT INTO run_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(40), pg_temp.id(5), 2),
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(4), pg_temp.id(5), 2);
INSERT INTO artifact_revisions (business_id, purpose, work_id, artifact_id, revision, run_id, content) VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 2, pg_temp.id(40), '{"draft":"Reassess with corrected evidence"}');
INSERT INTO artifact_sources VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 2, pg_temp.id(40), pg_temp.id(5), 2);

-- 仕事から当時の採否、成果物、実行、出典へたどる例。
SELECT pg_temp.require('work outcome resolves the original decision, draft, run and exact evidence',
    (SELECT count(*) = 1 AND bool_and(
                decision.disposition = 'accepted'
                AND revision.content->>'draft' = 'Compare two companies'
                AND revision.content->>'candidate_id' = pg_temp.id(32)::text
                AND run.run_id = pg_temp.id(4)
                AND source.content->>'employees' = '20'
                AND source.retrieved_at = '2026-01-12T09:00:00+09:00'::timestamptz)
     FROM works AS work
     JOIN current_outcomes AS outcome USING (business_id, purpose, work_id)
     JOIN implementations AS implementation USING (business_id, purpose, work_id, implementation_id)
     JOIN decisions AS decision USING (business_id, purpose, work_id, decision_id)
     JOIN artifact_revisions AS revision
       ON (decision.business_id, decision.purpose, decision.work_id, decision.artifact_id, decision.artifact_revision)
        = (revision.business_id, revision.purpose, revision.work_id, revision.artifact_id, revision.revision)
     JOIN work_runs AS run
       ON (run.business_id, run.purpose, run.work_id, run.run_id)
        = (revision.business_id, revision.purpose, revision.work_id, revision.run_id)
     JOIN artifact_sources AS citation
       ON (citation.business_id, citation.purpose, citation.work_id, citation.artifact_id, citation.artifact_revision)
        = (revision.business_id, revision.purpose, revision.work_id, revision.artifact_id, revision.revision)
     JOIN source_revisions AS source
       ON (source.business_id, source.purpose, source.source_id, source.revision)
        = (citation.business_id, citation.purpose, citation.source_id, citation.source_revision)
     WHERE work.business_id = pg_temp.id(1) AND work.purpose = 'sales' AND work.work_id = pg_temp.id(3)));

SELECT pg_temp.require('corrected evidence remains readable from the new run and draft',
    (SELECT count(*) = 1 AND bool_and(source.content->>'employees' = '12'
            AND source.period_start = '2026-01-01T00:00:00+09:00'::timestamptz
            AND source.period_end = '2026-02-01T00:00:00+09:00'::timestamptz
            AND source.time_zone = '+09:00')
     FROM artifact_sources AS citation
     JOIN source_revisions AS source
       ON (source.business_id, source.purpose, source.source_id, source.revision)
        = (citation.business_id, citation.purpose, citation.source_id, citation.source_revision)
     WHERE citation.business_id = pg_temp.id(1) AND citation.purpose = 'sales'
       AND citation.work_id = pg_temp.id(3) AND citation.artifact_id = pg_temp.id(6)
       AND citation.artifact_revision = 2 AND citation.run_id = pg_temp.id(40)));

SELECT pg_temp.expect_error('citation cannot select a different run from its artifact revision', $sql$
    INSERT INTO artifact_sources VALUES
        (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 1, pg_temp.id(40), pg_temp.id(5), 2)
$sql$, '23503');

SELECT pg_temp.expect_error('citation cannot select a source revision outside the artifact run', $sql$
    INSERT INTO artifact_sources VALUES
        (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(6), 2, pg_temp.id(40), pg_temp.id(5), 1)
$sql$, '23503');

SELECT pg_temp.expect_error('a saved candidate cannot be rewritten', $sql$
    UPDATE work_candidates SET display_name = 'Changed' WHERE candidate_id = pg_temp.id(32)
$sql$, '55000');
SELECT pg_temp.expect_error('an unlinked candidate cannot disappear', $sql$
    DELETE FROM work_candidates WHERE candidate_id = pg_temp.id(33)
$sql$, '55000');

INSERT INTO work_candidates VALUES
    (pg_temp.id(1), 'sales', pg_temp.id(3), pg_temp.id(42), pg_temp.id(40),
     'Corrected Company', 'North', 'Design');
SELECT pg_temp.require('a new candidate does not change the saved draft target',
    EXISTS (SELECT FROM artifact_revisions a
            JOIN work_candidates c USING (business_id, purpose, work_id)
            WHERE c.candidate_id = (a.content->>'candidate_id')::uuid
              AND c.candidate_id = pg_temp.id(32) AND c.display_name = 'Example Company')
    AND EXISTS (SELECT FROM work_candidates WHERE candidate_id = pg_temp.id(42)
                AND display_name = 'Corrected Company'));

SELECT pg_temp.expect_error('source revision update', $sql$
    UPDATE source_revisions SET content = '{"employees":12}' WHERE business_id = pg_temp.id(1)
$sql$, '55000');

SELECT pg_temp.expect_error('source revision delete', $sql$
    DELETE FROM source_revisions WHERE business_id = pg_temp.id(1) AND revision = 1
$sql$, '55000');

SELECT pg_temp.expect_error('run evidence cannot be retargeted', $sql$
    UPDATE run_sources SET source_revision = 2 WHERE business_id = pg_temp.id(1) AND source_revision = 1
$sql$, '55000');

SELECT pg_temp.expect_error('artifact revision update', $sql$
    UPDATE artifact_revisions SET content = '{"draft":"Replace prior draft"}' WHERE business_id = pg_temp.id(1)
$sql$, '55000');

SELECT pg_temp.expect_error('artifact citation delete', $sql$
    DELETE FROM artifact_sources WHERE business_id = pg_temp.id(1)
$sql$, '55000');

SELECT pg_temp.expect_error('decision cannot be rewritten', $sql$
    UPDATE decisions SET artifact_revision = 2 WHERE business_id = pg_temp.id(1)
$sql$, '55000');

SELECT pg_temp.expect_error('history truncate', $sql$
    TRUNCATE outcomes, artifact_outcomes
$sql$, '55000');

ROLLBACK;
