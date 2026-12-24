use strait_contract::{
    Evidence, Id, Purpose, SourceRef, Text, WorkScope,
    report::{
        Observation,
        claims::{
            Claim, ClaimValue,
            Metric::{Events, Receptions},
            PublishedObservation,
            Verification::{self, CountMatched, NotAcquired, Unverified},
            verify, verify_with_original,
        },
    },
};

const BEFORE: &str = include_str!("fixtures/report/before.json");
const AFTER: &str = include_str!("fixtures/report/after.json");
const CORRECTED: &str = include_str!("fixtures/report/corrected.json");
const ZERO: &str = include_str!("fixtures/report/zero.json");
const UNAVAILABLE: &str = include_str!("fixtures/report/unavailable.json");

fn id(number: u32) -> Id {
    Id::try_from(format!("00000000-0000-4000-8000-{number:012}")).unwrap()
}

fn text(raw: &str) -> Text {
    Text::try_from(raw.to_owned()).unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: id(310),
        purpose: Purpose::ClientOperations,
        work_id: id(311),
    }
}

struct Material {
    observation: Observation,
    evidence: Evidence,
    rows: [PublishedObservation; 1],
}

fn published(observation: &Observation, evidence: &Evidence) -> PublishedObservation {
    serde_json::from_value(serde_json::json!({
        "evidence": evidence, "content": observation
    }))
    .unwrap()
}

impl Material {
    fn new(contents: &str, revision: i32) -> Self {
        Self::for_source(contents, id(320), revision)
    }

    fn for_source(contents: &str, source_id: Id, revision: i32) -> Self {
        let observation: Observation = serde_json::from_str(contents).unwrap();
        let evidence = Evidence {
            source: SourceRef {
                source_id,
                revision: revision.try_into().unwrap(),
            },
            acquired_at: "2026-12-16T12:00:00+09:00".to_owned().try_into().unwrap(),
            locator: text("架空の受付集計"),
            published_at: None,
            period: Some(observation.period()),
            usage_terms: text("この仕事の報告に利用"),
        };
        let rows = [published(&observation, &evidence)];
        Self {
            observation,
            evidence,
            rows,
        }
    }

    fn check(&self, claim: &Claim) -> Verification<'_> {
        verify(claim, scope(), &self.rows)
    }

    fn receptions(&self, value: ClaimValue) -> Claim {
        Claim {
            scope: scope(),
            subject_id: id(301),
            metric: Receptions,
            definition: text("受付台帳に登録した問い合わせ件数"),
            period: self.observation.period(),
            unit: text("件"),
            source: self.evidence.source,
            value,
        }
    }
}

#[test]
fn verifies_eight_receptions_with_provenance_and_rejects_eighteen() {
    let report = Material::new(BEFORE, 1);
    let mut claim = report.receptions(ClaimValue::Measured(8));
    let CountMatched(evidence) = report.check(&claim) else {
        panic!("架空の受付8件を確認できなかった");
    };
    assert_eq!(evidence.source, claim.source);
    assert_eq!(evidence.locator, text("架空の受付集計"));
    assert_eq!(evidence.acquired_at, report.evidence.acquired_at);

    claim.value = ClaimValue::Measured(18);
    assert_eq!(report.check(&claim), Unverified);
}

#[test]
fn checks_the_selected_metric_even_when_both_counts_match() {
    let same_values = BEFORE.replacen("\"20\"", "\"8\"", 1);
    let report = Material::new(&same_values, 2);
    let mut claim = report.receptions(ClaimValue::Measured(8));
    assert_eq!(report.check(&claim), CountMatched(&report.evidence));

    claim.metric = Events;
    assert_eq!(report.check(&claim), Unverified);
    claim.definition = text("問い合わせフォームの送信完了イベント数");
    assert_eq!(report.check(&claim), CountMatched(&report.evidence));

    let distinct_values = Material::new(BEFORE, 1);
    claim.source = distinct_values.evidence.source;
    assert_eq!(distinct_values.check(&claim), Unverified);
    claim.value = ClaimValue::Measured(20);
    assert_eq!(
        distinct_values.check(&claim),
        CountMatched(&distinct_values.evidence)
    );
}

#[test]
fn checks_subject_definition_unit_period_and_source_id() {
    let report = Material::new(BEFORE, 1);
    let claim = report.receptions(ClaimValue::Measured(8));
    let another_period = Material::new(AFTER, 1).observation.period();
    assert_eq!(report.check(&claim), CountMatched(&report.evidence));

    for (field, changed) in [
        (
            "対象",
            Claim {
                subject_id: id(302),
                ..claim.clone()
            },
        ),
        (
            "定義",
            Claim {
                definition: text("注文台帳に登録した申込件数"),
                ..claim.clone()
            },
        ),
        (
            "単位",
            Claim {
                unit: text("人"),
                ..claim.clone()
            },
        ),
        (
            "期間",
            Claim {
                period: another_period,
                ..claim.clone()
            },
        ),
        (
            "出典ID",
            Claim {
                source: SourceRef {
                    source_id: id(321),
                    ..claim.source
                },
                ..claim.clone()
            },
        ),
    ] {
        assert_eq!(report.check(&changed), Unverified, "{field}");
    }
}

#[test]
fn evidence_must_have_the_period_of_the_observation() {
    let mut report = Material::new(BEFORE, 1);
    let mut claim = report.receptions(ClaimValue::Measured(8));
    assert_eq!(report.check(&claim), CountMatched(&report.evidence));
    let another_period = Material::new(AFTER, 1).observation.period();
    report.evidence.period = Some(another_period);
    report.rows = [published(&report.observation, &report.evidence)];
    assert_eq!(report.check(&claim), Unverified);
    claim.period = another_period;
    assert_eq!(report.check(&claim), Unverified);
    claim.period = report.observation.period();
    report.evidence.period = None;
    report.rows = [published(&report.observation, &report.evidence)];
    assert_eq!(report.check(&claim), Unverified);
}

#[test]
fn verifies_explicit_old_and_corrected_versions_without_substituting_either() {
    let old = Material::new(AFTER, 1);
    let new = Material::new(CORRECTED, 2);
    let mut claim = old.receptions(ClaimValue::Measured(4));
    assert_eq!(old.check(&claim), CountMatched(&old.evidence));
    assert_eq!(new.check(&claim), Unverified);
    claim.source = new.evidence.source;
    assert_eq!(new.check(&claim), Unverified);
    claim.value = ClaimValue::Measured(5);
    assert_eq!(new.check(&claim), CountMatched(&new.evidence));
    assert_eq!(old.check(&claim), Unverified);

    claim.metric = Events;
    claim.definition = text("問い合わせフォームの送信完了イベント数");
    claim.value = ClaimValue::Measured(10);
    assert_eq!(new.check(&claim), CountMatched(&new.evidence));
    assert_eq!(old.check(&claim), Unverified);
    claim.source = old.evidence.source;
    assert_eq!(old.check(&claim), CountMatched(&old.evidence));
    assert_eq!(new.check(&claim), Unverified);
}

#[test]
fn another_work_or_purpose_gets_the_same_result_as_a_wrong_claim() {
    let report = Material::new(BEFORE, 1);
    let mut claim = report.receptions(ClaimValue::Measured(8));
    assert_eq!(report.check(&claim), CountMatched(&report.evidence));
    for other in [
        WorkScope {
            business_id: id(312),
            ..scope()
        },
        WorkScope {
            work_id: id(313),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Sales,
            ..scope()
        },
    ] {
        assert_eq!(verify(&claim, other, &report.rows), Unverified);
    }
    claim.scope.purpose = Purpose::Sales;
    assert_eq!(verify(&claim, claim.scope, &report.rows), Unverified);
}

#[test]
fn measured_zero_and_not_acquired_remain_distinct() {
    let zero = Material::new(ZERO, 2);
    let unavailable = Material::new(UNAVAILABLE, 1);
    let mut claim = zero.receptions(ClaimValue::Measured(0));
    assert_eq!(zero.check(&claim), CountMatched(&zero.evidence));
    claim.source = unavailable.evidence.source;
    assert_eq!(unavailable.check(&claim), Unverified);

    claim.value = ClaimValue::NotAcquired;
    assert_eq!(unavailable.check(&claim), NotAcquired);
    claim.source = zero.evidence.source;
    assert_eq!(zero.check(&claim), Unverified);
    claim.source = unavailable.evidence.source;
    let in_another_work = WorkScope {
        work_id: id(313),
        ..scope()
    };
    assert_eq!(
        verify(&claim, in_another_work, &unavailable.rows),
        Unverified
    );
    claim.definition = text("注文台帳に登録した申込件数");
    assert_eq!(unavailable.check(&claim), Unverified);
}

#[test]
fn the_original_must_match_the_unique_cited_row_even_for_a_missing_count() {
    let report = Material::new(UNAVAILABLE, 1);
    let claim = report.receptions(ClaimValue::NotAcquired);
    let mut other = report.evidence.clone();
    other.usage_terms = text("別の利用条件");
    let mut rows = vec![published(&report.observation, &other)];
    let unverified = |rows: &[PublishedObservation]| {
        verify_with_original(&claim, scope(), rows, &report.evidence) == Unverified
    };
    assert_eq!(verify(&claim, scope(), &rows), NotAcquired);
    assert!(unverified(&rows));
    rows.push(published(&report.observation, &report.evidence));
    assert!(unverified(&rows));
    assert_eq!(
        verify_with_original(&claim, scope(), &rows[1..], &report.evidence),
        NotAcquired
    );
}

#[test]
fn selects_the_whole_cited_row_and_rejects_an_ambiguous_revision() {
    let old = Material::new(AFTER, 1);
    let new = Material::new(CORRECTED, 2);
    let mut claim = new.receptions(ClaimValue::Measured(4));
    let mut rows = vec![
        published(&old.observation, &old.evidence),
        published(&new.observation, &new.evidence),
    ];
    assert_eq!(verify(&claim, scope(), &[]), Unverified);
    assert_eq!(verify(&claim, scope(), &rows), Unverified);
    claim.value = ClaimValue::Measured(5);
    rows.reverse();
    assert_eq!(verify(&claim, scope(), &rows), CountMatched(&new.evidence));
    rows.push(published(&old.observation, &new.evidence));
    assert_eq!(verify(&claim, scope(), &rows), Unverified);
    claim.value = ClaimValue::Measured(4);
    assert_eq!(verify(&claim, scope(), &rows), Unverified);
    claim.source = old.evidence.source;
    assert_eq!(verify(&claim, scope(), &rows), CountMatched(&old.evidence));
}

#[test]
fn separate_or_extra_fields_cannot_supply_a_published_row() {
    let old = Material::new(AFTER, 1);
    let new = Material::new(CORRECTED, 2);
    for invalid in [
        serde_json::json!([old.evidence, old.observation]),
        serde_json::json!({"evidence": old.evidence}),
        serde_json::json!({"content": old.observation}),
        serde_json::json!({"evidence":old.evidence,"content":old.observation,"revision":new.evidence.source.revision}),
    ] {
        assert!(serde_json::from_value::<PublishedObservation>(invalid).is_err());
    }
}

mod pairs {
    use super::*;
    use std::cmp::Ordering::{Equal, Greater, Less};
    use strait_contract::{
        Period,
        report::claims::{MissingCount, PairDecision::*, VerifiedPair, verify_pair},
    };

    const STEADY: &str = include_str!("fixtures/report/steady_receptions.json");
    const UNCHANGED: &str = include_str!("fixtures/report/unchanged.json");

    fn period(start: &str, end: &str, offset: &str) -> Period {
        serde_json::from_value(serde_json::json!({
            "start_at": format!("2026-12-{start}:00:00{offset}"),
            "end_at": format!("2026-12-{end}:00:00{offset}"),
            "time_zone": offset,
        }))
        .unwrap()
    }

    fn requested() -> Period {
        period("01T00", "15T00", "+09:00")
    }

    fn check(before: &str, after: &str) -> Option<VerifiedPair> {
        let first = Material::new(before, 1);
        let last = Material::for_source(after, id(321), 1);
        let sources = [first.evidence.source, last.evidence.source];
        let [a] = first.rows;
        let [b] = last.rows;
        verify_pair(scope(), id(301), requested(), sources, scope(), &[b, a])
    }

    #[test]
    fn tests_the_decline_premise_and_preserves_individual_changes() {
        let more_receptions = AFTER.replace(r#""4""#, r#""9""#);
        let more_events = AFTER.replace(r#""10""#, r#""21""#);
        for (after, events, receptions, decision) in [
            (AFTER, Less, Less, BothDecreasedCauseUnknown),
            (ZERO, Less, Less, BothDecreasedCauseUnknown),
            (STEADY, Less, Equal, Counterexample),
            (more_receptions.as_str(), Less, Greater, Counterexample),
            (UNCHANGED, Equal, Equal, PremiseNotMet),
            (more_events.as_str(), Greater, Less, PremiseNotMet),
        ] {
            let pair = check(BEFORE, after).unwrap();
            assert_eq!(pair.events(), Some(events));
            assert_eq!(pair.receptions(), Some(receptions));
            assert_eq!(pair.decision(), decision);
            assert!(pair.missing().is_empty());
        }
    }

    #[test]
    fn identifies_each_missing_count_once_on_the_cited_revision() {
        let mut first: serde_json::Value = serde_json::from_str(BEFORE).unwrap();
        first["events"] = serde_json::json!({"state":"not_acquired"});
        first["receptions"] = serde_json::json!({"state":"not_acquired"});
        let before = Material::new(&first.to_string(), 2);
        let after = Material::for_source(UNAVAILABLE, id(321), 3);
        let corrected = Material::for_source(ZERO, id(321), 4);
        let a = before.evidence.source;
        let b = after.evidence.source;
        let [first] = before.rows;
        let [second] = after.rows;
        let [zero] = corrected.rows;
        let rows = [zero, second, first];
        let check =
            |last| verify_pair(scope(), id(301), requested(), [a, last], scope(), &rows).unwrap();
        let missing = [
            MissingCount {
                source: a,
                metric: Events,
            },
            MissingCount {
                source: a,
                metric: Receptions,
            },
            MissingCount {
                source: b,
                metric: Receptions,
            },
        ];
        assert_eq!(check(b).missing(), missing);
        assert_eq!(check(corrected.evidence.source).missing(), &missing[..2]);
    }

    #[test]
    fn missing_in_either_period_takes_priority_over_a_conclusion() {
        let mut first: serde_json::Value = serde_json::from_str(BEFORE).unwrap();
        first["events"] = serde_json::json!({"state":"not_acquired"});
        let missing_events = first.to_string();
        let no_decline = UNAVAILABLE.replace(r#""10""#, r#""20""#);
        for (before, after, events, receptions) in [
            (BEFORE, UNAVAILABLE, Some(Less), None),
            (BEFORE, no_decline.as_str(), Some(Equal), None),
            (missing_events.as_str(), AFTER, None, Some(Less)),
            (missing_events.as_str(), UNAVAILABLE, None, None),
        ] {
            let pair = check(before, after).unwrap();
            assert_eq!(pair.events(), events);
            assert_eq!(pair.receptions(), receptions);
            assert_eq!(pair.decision(), Pending);
        }
    }

    #[test]
    fn selects_only_the_ordered_citations_and_preserves_both_complete_records() {
        let before = Material::new(BEFORE, 1);
        let old = Material::for_source(STEADY, id(321), 1);
        let new = Material::for_source(CORRECTED, id(321), 2);
        let [a, b, c] = [
            before.evidence.source,
            old.evidence.source,
            new.evidence.source,
        ];
        let [first] = before.rows;
        let [second] = old.rows;
        let [corrected] = new.rows;
        let mut rows = vec![corrected, first, second];
        let verify = |sources, rows: &[PublishedObservation]| {
            verify_pair(scope(), id(301), requested(), sources, scope(), rows)
        };
        let pair = verify([a, b], &rows).unwrap();
        assert_eq!(pair.decision(), Counterexample);
        assert_eq!(
            pair.evidence(),
            &[before.evidence.clone(), old.evidence.clone()]
        );
        assert_eq!(
            verify([a, c], &rows).unwrap().decision(),
            BothDecreasedCauseUnknown
        );
        assert!(verify([a, b], &rows[..2]).is_none());
        assert!(verify([b, a], &rows).is_none());
        assert!(verify([a, a], &rows).is_none());
        rows.push(published(&old.observation, &old.evidence));
        assert!(verify([a, b], &rows).is_none());
        assert!(verify([a, c], &rows).is_some());
        rows.push(published(&before.observation, &before.evidence));
        assert!(verify([a, c], &rows).is_none());
    }

    #[test]
    fn requires_the_requested_subject_work_purpose_and_exact_outer_period() {
        let first = Material::new(BEFORE, 1);
        let last = Material::for_source(AFTER, id(321), 1);
        let sources = [first.evidence.source, last.evidence.source];
        let [a] = first.rows;
        let [b] = last.rows;
        let rows = [a, b];
        let verify = |request, subject, period, publication| {
            verify_pair(request, subject, period, sources, publication, &rows)
        };
        let work = scope();
        let other = WorkScope {
            work_id: id(322),
            ..work
        };
        let sales = WorkScope {
            purpose: Purpose::Sales,
            ..work
        };
        assert!(verify(work, id(301), requested(), work).is_some());
        assert!(verify(work, id(301), requested(), other).is_none());
        assert!(verify(sales, id(301), requested(), sales).is_none());
        assert!(verify(work, id(302), requested(), work).is_none());
        for invalid in [
            period("01T01", "15T00", "+09:00"),
            period("01T00", "15T01", "+09:00"),
            period("01T01", "15T01", "+10:00"),
        ] {
            assert!(verify(work, id(301), invalid, work).is_none());
        }
    }

    #[test]
    fn requires_each_evidence_period_and_comparable_observations() {
        let first = Material::new(BEFORE, 1);
        let last = Material::for_source(AFTER, id(321), 1);
        let sources = [first.evidence.source, last.evidence.source];
        let verify = |a: &Evidence, b: &Evidence| {
            let rows = [
                published(&first.observation, a),
                published(&last.observation, b),
            ];
            verify_pair(scope(), id(301), requested(), sources, scope(), &rows)
        };
        let mut a = first.evidence.clone();
        let mut b = last.evidence.clone();
        assert!(verify(&a, &b).is_some());
        a.period = None;
        assert!(verify(&a, &b).is_none());
        b.period = first.evidence.period;
        assert!(verify(&first.evidence, &b).is_none());
        assert!(check(BEFORE, &AFTER.replace("受付台帳", "予約台帳")).is_none());
        assert!(check(BEFORE, &AFTER.replace("12-08", "12-09")).is_none());
        let earlier = BEFORE.replace("12-08", "12-07");
        let later = AFTER.replace("12-08", "12-09");
        assert!(check(&earlier, &later).is_some());
    }
}
