use strait_contract::{
    Evidence, Id, Purpose, SourceRef, Text, WorkScope,
    report::{
        Observation,
        claims::{
            Claim, ClaimValue,
            Metric::{Events, Receptions},
            PublishedObservation,
            Verification::{self, CountMatched, NotAcquired, Unverified},
            verify,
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
        let observation: Observation = serde_json::from_str(contents).unwrap();
        let evidence = Evidence {
            source: SourceRef {
                source_id: id(320),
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
