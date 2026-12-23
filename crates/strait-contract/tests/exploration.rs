use serde_json::{Value, json};
use strait_contract::{
    ErrorCode, Id, WorkScope,
    exploration::{Decision, Finding, Record, SourceRevision, Update},
};

const RECORD: &str = include_str!("fixtures/exploration/record.json");

fn fixture() -> Value {
    serde_json::from_str(RECORD).unwrap()
}

fn rejects(input: Value, message: &str) {
    let error = serde_json::from_value::<Record>(input).unwrap_err();
    assert!(error.to_string().contains(message), "{error}");
}

#[test]
fn restores_same_named_options_and_exact_versions_after_correction() {
    let original: Record = serde_json::from_str(RECORD).unwrap();
    let saved = serde_json::to_string(&original).unwrap();
    let restored: Record = serde_json::from_str(&saved).unwrap();
    assert_eq!(serde_json::to_value(&restored).unwrap(), fixture());

    let [old, revised, rental] = restored.options() else {
        panic!("expected two options and one corrected revision");
    };
    assert_eq!(old.name, rental.name);
    assert_ne!(old.option.option_id, rental.option.option_id);
    assert_eq!(old.option.option_id, revised.option.option_id);
    assert_eq!(i32::from(old.option.revision), 1);
    assert_eq!(i32::from(revised.option.revision), 2);
    assert_eq!(
        rental
            .expected_gross_profit
            .as_ref()
            .unwrap()
            .value
            .as_str(),
        "-2000"
    );
    assert_eq!(
        old.estimated_work_time.as_ref().unwrap().unit.as_str(),
        "時間"
    );
    assert!(revised.estimated_work_time.is_none());

    let [changed, declined] = restored.results() else {
        panic!("expected two results");
    };
    assert_eq!(changed.decision, Decision::Change);
    assert_eq!(changed.option, old.option);
    assert_ne!(changed.option, revised.option);
    assert_ne!(old.test_plan, revised.test_plan);
    assert_eq!(declined.decision, Decision::Decline);
    assert_eq!(declined.option, rental.option);
    assert_eq!(
        serde_json::to_value(declined.reevaluate_at).unwrap(),
        json!("2027-01-15T10:00:00+09:00")
    );

    let Finding::Observed {
        source_versions, ..
    } = &old.complaints
    else {
        panic!("expected evidence of complaints");
    };
    assert_eq!(source_versions, &[restored.sources()[0].evidence.source]);
    assert_eq!(restored.sources()[0].region.as_str(), "架空の港町");
    assert_eq!(
        serde_json::to_value(restored.sources()[0].observed_at).unwrap(),
        json!("2026-11-30T10:00:00+09:00")
    );
    assert_eq!(i32::from(restored.sources()[0].evidence.source.revision), 1);
    assert_eq!(i32::from(restored.sources()[1].evidence.source.revision), 2);
    assert_eq!(old.willingness_to_pay, Finding::Unchecked {});
    assert_eq!(rental.complaints, Finding::Unchecked {});
    assert!(matches!(
        rental.willingness_to_pay,
        Finding::Observed { .. }
    ));
}

#[test]
fn estimated_work_time_is_unsigned_but_gross_profit_can_be_negative() {
    let mut input = fixture();
    for invalid in ["-4.5", "-0", "-0.00000000000000000001"] {
        input["options"][0]["estimated_work_time"]["value"] = json!(invalid);
        rejects(input.clone(), "expected unsigned work time");
    }
    input["options"][0]["estimated_work_time"]["value"] = json!("0");
    let saved = serde_json::from_value::<Record>(input.clone()).unwrap();
    assert_eq!(
        saved.options()[2]
            .expected_gross_profit
            .as_ref()
            .unwrap()
            .value
            .as_str(),
        "-2000"
    );
    assert_eq!(serde_json::to_value(saved).unwrap(), input);
}

#[test]
fn recurring_burden_must_be_present_even_when_unknown() {
    let mut input = fixture();
    input["options"][0]["recurring_burden"] = Value::Null;
    let record = serde_json::from_value::<Record>(input.clone()).unwrap();
    assert!(record.options()[0].recurring_burden.is_none());
    assert_eq!(serde_json::to_value(&record).unwrap(), input);

    input["options"][0]
        .as_object_mut()
        .unwrap()
        .remove("recurring_burden");
    rejects(input, "missing field `recurring_burden`");
}

#[test]
fn keeps_unchecked_findings_and_pending_plans_without_inventing_sources() {
    let mut pending = fixture();
    let options = pending["options"].as_array_mut().unwrap();
    options.remove(1);
    for option in options {
        option["complaints"] = json!({"state": "unchecked"});
        option["willingness_to_pay"] = json!({"state": "unchecked"});
        option["source_versions"] = json!([]);
    }
    pending["options"][1]["test_plan"] = Value::Null;
    pending["sources"] = json!([]);
    pending["results"] = json!([]);

    let record: Record = serde_json::from_value(pending.clone()).unwrap();
    let scope: WorkScope = serde_json::from_value(pending["scope"].clone()).unwrap();
    assert_eq!(record.validate_for_work(scope, []), Ok(()));
    assert_eq!(serde_json::to_value(record).unwrap(), pending);
}

#[test]
fn records_a_later_result_without_erasing_the_earlier_decision() {
    let mut compared = fixture();
    let mut later = compared["results"][0].clone();
    later["result_id"] = json!("00000000-0000-4000-8000-0000000000b3");
    later["period"] = json!({
        "start_at": "2026-12-21T09:00:00+09:00",
        "end_at": "2026-12-22T09:00:00+09:00",
        "time_zone": "+09:00"
    });
    later["decided_at"] = json!("2026-12-22T10:00:00+09:00");
    later["reevaluate_at"] = json!("2027-01-09T10:00:00+09:00");
    later["observed"] = json!("架空の参加者5名のうち3名が予約を選んだ。");
    later["decision"] = json!("continue");
    later["reason"] = json!("同じ提示条件で基準を満たした。");
    compared["results"].as_array_mut().unwrap().push(later);

    let restored: Record = serde_json::from_value(compared.clone()).unwrap();
    let (scope, sources) = authorized_sources();
    let mut saved: Record = serde_json::from_str(RECORD).unwrap();
    let allowed = sources.iter().map(|source| (scope, source));
    assert_eq!(
        saved.append_snapshot(scope, allowed, restored.clone()),
        Ok(Update::Appended)
    );
    assert_eq!(saved, restored);
    let [first, _, second] = restored.results() else {
        panic!("expected three results");
    };
    assert_eq!(first.option, second.option);
    assert_ne!(first.result_id, second.result_id);
    assert_eq!(first.decision, Decision::Change);
    assert_eq!(second.decision, Decision::Continue);
    assert_eq!(serde_json::to_value(restored).unwrap(), compared);
}

#[test]
fn requires_distinct_option_ids_and_plans_for_the_exact_result_revision() {
    let mut record = fixture();
    record["options"].as_array_mut().unwrap().remove(2);
    rejects(record, "expected two distinct options");

    let mut record = fixture();
    let duplicate = record["options"][0].clone();
    record["options"].as_array_mut().unwrap().push(duplicate);
    rejects(record, "duplicate option revision");

    let mut record = fixture();
    record["results"][0]["option"]["revision"] = json!(3);
    rejects(record, "test result needs the plan");

    let mut record = fixture();
    record["options"][1]["test_plan"] = Value::Null;
    record["results"][0]["option"]["revision"] = json!(2);
    rejects(record, "test result needs the plan");
}

#[test]
fn requires_each_options_own_history_but_only_cited_sources() {
    let mut record = fixture();
    record["options"][1]["option"]["revision"] = json!(3);
    rejects(record, "missing option revision");

    let mut record = fixture();
    record["options"][2]["option"]["revision"] = json!(2);
    record["results"][1]["option"]["revision"] = json!(2);
    rejects(record, "missing option revision");

    let mut record = fixture();
    record["options"][1]["option"]["revision"] = json!(i32::MAX);
    rejects(record, "missing option revision");

    // 参照する資料の版は飛び飛びでもよい。案の版と違い、引用しない資料は含めない。
    let mut record = fixture();
    record["sources"][1]["evidence"]["source"]["revision"] = json!(3);
    record["options"][1]["complaints"]["source_versions"][0]["revision"] = json!(3);
    record["options"].as_array_mut().unwrap().reverse();
    let saved: Record = serde_json::from_value(record).unwrap();
    assert_eq!(saved.options().len(), 3);
}

#[test]
fn a_decision_can_only_use_sources_already_available_for_that_version() {
    // 訂正版は後日の別案版で参照できる。貸出資料は試験終了後、判断前の取得。
    let input = fixture();
    serde_json::from_value::<Record>(input.clone()).unwrap();
    let correction = input["sources"][1]["evidence"]["source"].clone();
    let mut direct = input.clone();
    direct["results"][0]["source_versions"] = json!([correction]);
    rejects(direct.clone(), "source unavailable at decision");

    let mut inherited = input.clone();
    inherited["results"][0]["option"]["revision"] = json!(2);
    rejects(inherited, "source unavailable at decision");
    for path in [
        "/options/0/source_versions",
        "/options/0/complaints/source_versions",
    ] {
        let mut changed = input.clone();
        *changed.pointer_mut(path).unwrap() = json!([correction]);
        // 案の旧版の資料も引き続き引用する。
        changed["options"][0]["willingness_to_pay"] = input["options"][0]["complaints"].clone();
        rejects(changed, "source unavailable at decision");
    }
    let mut changed = input.clone();
    changed["options"][0]["willingness_to_pay"] = input["options"][1]["complaints"].clone();
    rejects(changed, "source unavailable at decision");

    direct["sources"][1]["evidence"]["acquired_at"] = json!("2026-12-03T01:00:00Z");
    serde_json::from_value::<Record>(direct.clone()).unwrap();
    direct["sources"][1]["evidence"]["acquired_at"] = json!("2026-12-03T01:00:00.000001Z");
    rejects(direct, "source unavailable at decision");
}

#[test]
fn a_later_observation_cannot_support_an_earlier_decision() {
    let mut input = fixture();
    // 取得は判断より前。公開日や対象期間は観測時点の代用にはしない。
    input["sources"][0]["observed_at"] = json!("2026-12-03T01:00:00Z");
    input["sources"][0]["evidence"]["published_at"] = json!("2026-12-10T01:00:00Z");
    serde_json::from_value::<Record>(input.clone()).unwrap();
    input["sources"][0]["observed_at"] = json!("2026-12-03T01:00:00.000001Z");
    rejects(input, "source unavailable at decision");

    let mut direct = fixture();
    direct["results"][0]["source_versions"] = json!([direct["sources"][2]["evidence"]["source"]]);
    direct["sources"][2]["evidence"]["acquired_at"] = json!("2026-12-03T00:30:00Z");
    direct["sources"][2]["observed_at"] = json!("2026-12-03T01:01:00Z");
    rejects(direct, "source unavailable at decision");
}

#[test]
fn rejects_duplicate_or_inconsistent_results() {
    let mut record = fixture();
    record["results"][1]["result_id"] = record["results"][0]["result_id"].clone();
    rejects(record, "duplicate test result");

    let mut record = fixture();
    record["results"][0]["decided_at"] = json!("2026-12-03T08:59:59+09:00");
    rejects(record, "invalid test result chronology");

    let mut record = fixture();
    record["results"][0]["reevaluate_at"] = json!("2026-12-03T09:59:59+09:00");
    rejects(record, "invalid test result chronology");

    let mut record = fixture();
    record["results"][0]["reason"] = json!(" ");
    rejects(record, "invalid text");
}

#[test]
fn requires_independent_findings_with_their_cited_source_versions() {
    let mut record = fixture();
    record["options"][0]["complaints"]["source_versions"] = json!([]);
    rejects(record, "an observation needs a source");

    let mut record = fixture();
    record["options"][0]["complaints"]["source_versions"][0]["revision"] = json!(3);
    rejects(record, "source versions must match citations");

    let mut record = fixture();
    let duplicate = record["sources"][0].clone();
    record["sources"].as_array_mut().unwrap().push(duplicate);
    rejects(record, "source versions must match citations");

    let mut record = fixture();
    record["sources"][0]["evidence"]["source"]["revision"] = json!(3);
    rejects(record, "source versions must match citations");

    let mut record = fixture();
    record["options"][0]["willingness_to_pay"]["detail"] = json!("推測");
    rejects(record, "unknown field");

    let mut record = fixture();
    record["options"][0]
        .as_object_mut()
        .unwrap()
        .remove("willingness_to_pay");
    rejects(record, "missing field");
}

fn authorized_sources() -> (WorkScope, Vec<SourceRevision>) {
    let trusted = fixture();
    (
        serde_json::from_value(trusted["scope"].clone()).unwrap(),
        serde_json::from_value(trusted["sources"].clone()).unwrap(),
    )
}

#[test]
fn changing_only_the_offset_cannot_replace_recorded_evidence_or_decisions() {
    let mut input = fixture();
    input["sources"][0]["evidence"]["published_at"] = json!("2026-11-30T09:00:00+09:00");
    let mut stored: Record = serde_json::from_value(input.clone()).unwrap();
    let (scope, _) = authorized_sources();
    let sources = stored.sources().to_owned();
    let allowed = || sources.iter().map(|s| (scope, s));
    assert_eq!(stored.validate_for_work(scope, allowed()), Ok(()));
    for (path, utc) in [
        ("/sources/0/evidence/acquired_at", "2026-11-30T02:00:00Z"),
        ("/sources/0/observed_at", "2026-11-30T01:00:00Z"),
        ("/sources/0/evidence/published_at", "2026-11-30T00:00:00Z"),
    ] {
        let mut changed = input.clone();
        *changed.pointer_mut(path).unwrap() = json!(utc);
        let altered: Record = serde_json::from_value(changed).unwrap();
        assert_eq!(
            altered.validate_for_work(scope, allowed()),
            Err(ErrorCode::Denied)
        );
        assert_eq!(
            stored.append_snapshot(scope, allowed(), altered),
            Err(ErrorCode::Denied)
        );
    }
    for (field, utc) in [
        ("decided_at", "2026-12-03T01:00:00Z"),
        ("reevaluate_at", "2026-12-21T01:00:00Z"),
    ] {
        let mut changed = input.clone();
        changed["results"][0][field] = json!(utc);
        let altered: Record = serde_json::from_value(changed).unwrap();
        assert_eq!(
            stored.append_snapshot(scope, allowed(), altered),
            Err(ErrorCode::Conflict)
        );
    }
    let original = serde_json::from_value(input).unwrap();
    assert_eq!(
        stored.append_snapshot(scope, allowed(), original),
        Ok(Update::Unchanged)
    );
}

#[test]
fn appends_new_versions_once_and_keeps_the_original_order() {
    let (scope, sources) = authorized_sources();
    let allowed = || sources.iter().map(|source| (scope, source));
    let mut initial = fixture();
    initial["options"].as_array_mut().unwrap().remove(1);
    initial["sources"].as_array_mut().unwrap().remove(1);
    initial["results"].as_array_mut().unwrap().pop();
    let mut saved: Record = serde_json::from_value(initial).unwrap();
    let stale = saved.clone();
    let mut incoming = fixture();
    for list in ["options", "sources", "results"] {
        incoming[list].as_array_mut().unwrap().reverse();
    }
    let incoming: Record = serde_json::from_value(incoming).unwrap();
    assert_eq!(
        saved.append_snapshot(scope, allowed(), incoming.clone()),
        Ok(Update::Appended)
    );
    assert_eq!(&saved.options()[..2], stale.options());
    assert_eq!(&saved.sources()[..2], stale.sources());
    assert_eq!(saved.options()[2], incoming.options()[1]);
    assert_eq!(saved.sources()[2], incoming.sources()[1]);
    assert_eq!(
        saved.results(),
        &[stale.results()[0].clone(), incoming.results()[0].clone()]
    );
    let encoded = serde_json::to_vec(&saved).unwrap();
    let mut reopened: Record = serde_json::from_slice(&encoded).unwrap();
    assert_eq!(
        reopened.append_snapshot(scope, allowed(), incoming),
        Ok(Update::Unchanged)
    );
    assert_eq!(
        reopened.append_snapshot(scope, allowed(), stale),
        Err(ErrorCode::Conflict)
    );
    assert_eq!(serde_json::to_vec(&reopened).unwrap(), encoded);
}

#[test]
fn does_not_replace_a_previous_experiment_or_lose_a_decision_on_conflict() {
    let (scope, sources) = authorized_sources();
    let allowed = || sources.iter().map(|source| (scope, source));
    let original: Record = serde_json::from_str(RECORD).unwrap();
    let mut saved = original.clone();
    for field in ["question", "plan", "reason", "omission"] {
        let mut incoming = fixture();
        let mut next = incoming["options"][1].clone();
        next["option"]["revision"] = json!(3);
        incoming["options"].as_array_mut().unwrap().push(next);
        match field {
            "question" => incoming["question"] = json!("別の調査"),
            "plan" => incoming["options"][0]["test_plan"]["criteria"] = json!("違う基準"),
            "reason" => incoming["results"][1]["reason"] = json!("新しい理由で上書き"),
            _ => {
                incoming["results"].as_array_mut().unwrap().pop();
            }
        }
        let incoming: Record = serde_json::from_value(incoming).unwrap();
        assert_eq!(
            saved.append_snapshot(scope, allowed(), incoming),
            Err(ErrorCode::Conflict),
            "{field}"
        );
        assert_eq!(saved, original);
    }
}

#[test]
fn rechecks_both_stored_and_new_evidence_before_comparing_history() {
    let (scope, sources) = authorized_sources();
    let mut subset = fixture();
    subset["options"].as_array_mut().unwrap().remove(1);
    subset["sources"].as_array_mut().unwrap().remove(1);
    let subset: Record = serde_json::from_value(subset).unwrap();
    let complete: Record = serde_json::from_str(RECORD).unwrap();
    let other = WorkScope {
        work_id: Id::try_from("00000000-0000-4000-8000-0000000000a9".to_owned()).unwrap(),
        ..scope
    };
    for (previous, next) in [(&subset, &complete), (&complete, &subset)] {
        let mut saved = previous.clone();
        let revoked = [
            (scope, &sources[0]),
            (other, &sources[1]),
            (scope, &sources[2]),
        ];
        assert_eq!(
            saved.append_snapshot(scope, revoked, next.clone()),
            Err(ErrorCode::Denied)
        );
        assert_eq!(
            saved.append_snapshot(other, [], next.clone()),
            Err(ErrorCode::Denied)
        );
        assert_eq!(&saved, previous);
    }
}

#[test]
fn checks_the_authorized_work_and_each_currently_allowed_exact_source_revision() {
    let (scope, sources) = authorized_sources();
    let record: Record = serde_json::from_str(RECORD).unwrap();
    let allowed = || sources.iter().map(|source| (scope, source));
    assert_eq!(record.validate_for_work(scope, allowed()), Ok(()));

    let other_id = Id::try_from("00000000-0000-4000-8000-0000000000a9".to_owned()).unwrap();
    for other in [
        WorkScope {
            work_id: other_id,
            ..scope
        },
        WorkScope {
            business_id: other_id,
            ..scope
        },
    ] {
        assert_eq!(
            record.validate_for_work(other, allowed()),
            Err(ErrorCode::Denied)
        );
        let wrong_work = [
            (other, &sources[0]),
            (scope, &sources[1]),
            (scope, &sources[2]),
        ];
        assert_eq!(
            record.validate_for_work(scope, wrong_work),
            Err(ErrorCode::Denied)
        );
    }
    assert_eq!(
        record.validate_for_work(scope, allowed().skip(1)),
        Err(ErrorCode::Denied)
    );
    assert_eq!(
        record.validate_for_work(scope, allowed().chain([(scope, &sources[0])])),
        Err(ErrorCode::Denied)
    );

    let mut altered = fixture();
    altered["sources"][0]["region"] = json!("別の地域");
    let altered: Record = serde_json::from_value(altered).unwrap();
    assert_eq!(
        altered.validate_for_work(scope, allowed()),
        Err(ErrorCode::Denied)
    );
}

#[test]
fn source_metadata_requires_explicit_unknowns_and_object_shape() {
    let mut input = fixture();
    input["sources"][0]["evidence"]["period"] = Value::Null;
    let record = serde_json::from_value::<Record>(input.clone()).unwrap();
    assert_eq!(serde_json::to_value(&record).unwrap(), input);

    for key in ["published_at", "period"] {
        let mut missing = input.clone();
        missing["sources"][0]["evidence"]
            .as_object_mut()
            .unwrap()
            .remove(key);
        rejects(missing, &format!("missing field `{key}`"));
    }
    let mut invalid = input.clone();
    invalid["sources"][0]["evidence"] = json!([]);
    rejects(invalid, "expected a JSON object");
    let duplicated = RECORD.replacen(
        r#""published_at": null"#,
        r#""published_at": null, "published_at": null"#,
        1,
    );
    assert!(
        serde_json::from_str::<Record>(&duplicated)
            .unwrap_err()
            .to_string()
            .contains("duplicate field `published_at`")
    );
}

#[test]
fn checks_envelopes_and_rejects_ambiguous_json_before_conversion() {
    let mut record = fixture();
    record["scope"]["purpose"] = json!("sales");
    rejects(record, "expected an exploration scope");

    let mut record = fixture();
    record["options"][0]["estimated_work_time"]["value"] = json!(4.5);
    rejects(record, "expected a string");

    let mut record = fixture();
    record["options"][0]["estimated_work_time"]
        .as_object_mut()
        .unwrap()
        .remove("period");
    rejects(record, "missing field");

    let mut record = fixture();
    record["options"][0]["option"] = json!(["00000000-0000-4000-8000-000000000091", 1]);
    rejects(record, "expected a JSON object");

    let text = RECORD.replacen(r#""revision": 1"#, r#""revision": 2, "revision": 1"#, 1);
    let error = serde_json::from_str::<Record>(&text).unwrap_err();
    assert!(
        error.to_string().contains("duplicate field `revision`"),
        "{error}"
    );

    let text = RECORD.replacen(
        r#""state": "unchecked""#,
        r#""state": "unchecked", "state": "unchecked""#,
        1,
    );
    let error = serde_json::from_str::<Record>(&text).unwrap_err();
    assert!(
        error.to_string().contains("duplicate field `state`"),
        "{error}"
    );
}
