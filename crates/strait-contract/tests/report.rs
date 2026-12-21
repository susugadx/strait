use serde_json::{Value, from_str, from_value, json, to_value};
use strait_contract::{
    ErrorCode,
    report::{Draft, Observation, compare},
};

const DRAFT: &str = include_str!("fixtures/report/draft.json");
const BEFORE: &str = include_str!("fixtures/report/before.json");
const AFTER: &str = include_str!("fixtures/report/after.json");
const STEADY_RECEPTIONS: &str = include_str!("fixtures/report/steady_receptions.json");
const UNAVAILABLE: &str = include_str!("fixtures/report/unavailable.json");
const ZERO: &str = include_str!("fixtures/report/zero.json");
const UNCHANGED: &str = include_str!("fixtures/report/unchanged.json");
const CORRECTED: &str = include_str!("fixtures/report/corrected.json");

fn value(input: &str) -> Value {
    from_str(input).unwrap()
}

fn observation(input: &str) -> Observation {
    let record: Observation = from_str(input).unwrap();
    assert_eq!(to_value(&record).unwrap(), value(input));
    assert_eq!(to_value(record.period()).unwrap(), value(input)["period"]);
    record
}

fn comparison(before: &Value, after: &Value) -> Value {
    let result = compare(
        &from_value(before.clone()).unwrap(),
        &from_value(after.clone()).unwrap(),
    );
    to_value(result.unwrap()).unwrap()
}

#[test]
fn evidence_changes_are_reported_separately_without_assuming_a_cause() {
    let before = observation(BEFORE);
    let both_down = "both_decreased_cause_unknown";
    for (input, events, receptions, assessment) in [
        (AFTER, "decreased", "decreased", both_down),
        (
            STEADY_RECEPTIONS,
            "decreased",
            "unchanged",
            "check_measurement",
        ),
        (UNAVAILABLE, "decreased", "unknown", "pending"),
        (ZERO, "decreased", "decreased", both_down),
        (UNCHANGED, "unchanged", "unchanged", "unchanged"),
        (CORRECTED, "decreased", "decreased", both_down),
    ] {
        assert_eq!(
            to_value(compare(&before, &observation(input)).unwrap()).unwrap(),
            json!({"events":events, "receptions":receptions, "assessment":assessment}),
            "{input}"
        );
    }
}

#[test]
fn missing_either_period_holds_judgement_but_retains_the_other_change() {
    let missing = json!({"state":"not_acquired"});
    let mut before = value(BEFORE);
    let mut after = value(AFTER);
    after["events"] = missing.clone();
    assert_eq!(
        comparison(&before, &after),
        json!({"events":"unknown", "receptions":"decreased", "assessment":"pending"})
    );
    before["receptions"] = missing.clone();
    assert_eq!(
        comparison(&before, &after),
        json!({"events":"unknown", "receptions":"unknown", "assessment":"pending"})
    );
    before["events"] = missing;
    assert_eq!(
        comparison(&before, &value(UNCHANGED)),
        json!({"events":"unknown", "receptions":"unknown", "assessment":"pending"})
    );
}

#[test]
fn numeric_order_is_exact_and_other_changes_are_neutral() {
    let mut before = value(BEFORE);
    let mut after = value(AFTER);
    before["events"]["value"] = json!("9");
    after["receptions"]["value"] = json!("0");
    assert_eq!(
        comparison(&before, &after),
        json!({"events":"increased", "receptions":"decreased", "assessment":"other_changes"})
    );
    before["events"]["value"] = json!("9007199254740992");
    after["events"]["value"] = json!("9007199254740993");
    after["receptions"]["value"] = json!(u64::MAX.to_string());
    assert_eq!(
        comparison(&before, &after),
        json!({"events":"increased", "receptions":"increased", "assessment":"other_changes"})
    );
    after["events"]["value"] = json!("10");
    assert_eq!(
        comparison(&value(BEFORE), &after),
        json!({"events":"decreased", "receptions":"increased", "assessment":"other_changes"})
    );
}

#[test]
fn comparison_requires_the_same_subject_and_both_definitions_even_if_data_is_unavailable() {
    let before = observation(BEFORE);
    for (field, change) in [
        ("subject_id", "00000000-0000-4000-8000-000000000304"),
        ("event_definition", "フォームの表示回数"),
        ("reception_definition", "受注件数"),
    ] {
        let mut after = value(UNAVAILABLE);
        after[field] = json!(change);
        assert_eq!(
            compare(&before, &from_value(after).unwrap()),
            Err(ErrorCode::InvalidInput)
        );
    }
}

#[test]
fn periods_may_touch_or_have_a_gap_but_must_be_ordered_equal_and_in_the_same_zone() {
    let before = observation(BEFORE);
    let after = observation(AFTER);
    assert!(compare(&before, &after).is_ok());
    assert_eq!(compare(&after, &before), Err(ErrorCode::InvalidInput));
    assert_eq!(compare(&before, &before), Err(ErrorCode::InvalidInput));
    let period = |start: &str, end: &str, offset: &str| {
        let mut record = value(AFTER);
        record["period"] = json!({
            "start_at":format!("2026-12-{start}{offset}"),
            "end_at":format!("2026-12-{end}{offset}"),
            "time_zone":offset
        });
        from_value::<Observation>(record).unwrap()
    };
    assert!(compare(&before, &period("09T00:00:00", "16T00:00:00", "+09:00")).is_ok());
    for invalid in [
        period("07T23:59:59.999999", "14T23:59:59.999999", "+09:00"),
        period("08T00:00:00", "15T00:00:00.000001", "+09:00"),
        period("08T00:00:00", "15T00:00:00", "+08:00"),
    ] {
        assert_eq!(compare(&before, &invalid), Err(ErrorCode::InvalidInput));
    }
}

#[test]
fn editable_text_and_ordered_source_versions_survive_a_correction() {
    let draft: Draft = from_str(DRAFT).unwrap();
    assert_eq!(to_value(&draft).unwrap(), value(DRAFT));
    let [before, after] = draft.source_versions();
    assert_eq!(to_value(before).unwrap(), value(DRAFT)["before"]);
    assert_eq!(to_value(after).unwrap(), value(DRAFT)["after"]);
    let mut revision = value(DRAFT);
    revision["body"] = json!("訂正後も受付件数は前期を下回っています。");
    revision["after"]["revision"] = json!(2);
    let updated: Draft = from_value(revision.clone()).unwrap();
    assert_eq!(to_value(&updated).unwrap(), revision);
    assert_eq!(updated.source_versions()[0], before);
    assert_eq!(i32::from(updated.source_versions()[1].revision), 2);
    assert_eq!(i32::from(draft.source_versions()[1].revision), 1);
    assert_eq!(value(AFTER)["receptions"]["value"], "4");
    assert_eq!(value(CORRECTED)["receptions"]["value"], "5");
}

#[test]
fn draft_rejects_incomplete_text_repeated_references_and_injected_results() {
    for field in ["body", "uncertainties", "next_steps"] {
        let mut draft = value(DRAFT);
        draft[field] = json!(" 　");
        assert!(from_value::<Draft>(draft).is_err());
    }
    let mut draft = value(DRAFT);
    draft["after"] = draft["before"].clone();
    assert!(from_value::<Draft>(draft.clone()).is_err());
    draft["after"]["revision"] = json!(2);
    assert!(from_value::<Draft>(draft).is_ok());
    for field in ["events", "receptions", "loss", "assessment", "send"] {
        let mut draft = value(DRAFT);
        draft[field] = json!(1);
        assert!(from_value::<Draft>(draft).is_err());
    }
}

#[test]
fn every_field_is_required_and_positional_arrays_are_rejected() {
    fn assert_required<T: serde::de::DeserializeOwned>(input: &str) {
        for key in value(input).as_object().unwrap().keys() {
            let mut record = value(input);
            record.as_object_mut().unwrap().remove(key);
            assert!(from_value::<T>(record).is_err(), "{key}");
        }
    }
    assert_required::<Draft>(DRAFT);
    assert_required::<Observation>(AFTER);
    let mut draft = value(DRAFT);
    assert!(
        from_value::<Draft>(json!([
            draft["body"],
            draft["uncertainties"],
            draft["next_steps"],
            draft["before"],
            draft["after"]
        ]))
        .is_err()
    );
    draft["before"] = json!([draft["before"]["source_id"], 1]);
    assert!(from_value::<Draft>(draft).is_err());
    let mut record = value(AFTER);
    assert!(
        from_value::<Observation>(json!([
            record["subject_id"],
            record["period"],
            record["event_definition"],
            record["reception_definition"],
            record["unit"],
            record["events"],
            record["receptions"]
        ]))
        .is_err()
    );
    let period = &record["period"];
    record["period"] = json!([period["start_at"], period["end_at"], period["time_zone"]]);
    assert!(from_value::<Observation>(record).is_err());
}

#[test]
fn duplicate_keys_are_rejected_before_json_normalization() {
    for duplicate in [
        DRAFT.replacen('{', r#"{"body":"別の本文","#, 1),
        DRAFT.replacen(r#""revision":"#, r#""revision":2,"revision":"#, 1),
    ] {
        assert!(from_str::<Draft>(&duplicate).is_err());
    }
    for (field, repeated) in [
        ("unit", "件"),
        ("start_at", "2026-12-08T00:00:00+09:00"),
        ("state", "measured"),
        ("value", "10"),
    ] {
        let key = format!(r#""{field}":"#);
        let duplicate = AFTER.replacen(&key, &format!(r#"{key}"{repeated}",{key}"#), 1);
        assert!(from_str::<Observation>(&duplicate).is_err(), "{field}");
    }
}

#[test]
fn only_explicit_acquisition_states_and_integer_counts_in_cases_are_valid() {
    for invalid in [
        json!(null),
        json!(["measured", "1"]),
        json!({"state":"not_acquired", "value":"0"}),
        json!({"state":"measured"}),
        json!({"state":"failed"}),
        json!({"state":"measured", "value":"2", "loss":"10"}),
        json!({"state":"measured", "value":1}),
    ] {
        let mut record = value(AFTER);
        record["events"] = invalid;
        assert!(from_value::<Observation>(record).is_err());
    }
    for invalid in [
        "",
        "-1",
        "+1",
        "01",
        "0.0",
        "1e1",
        " 1",
        "18446744073709551616",
    ] {
        let mut record = value(AFTER);
        record["receptions"]["value"] = json!(invalid);
        assert!(from_value::<Observation>(record).is_err(), "{invalid}");
    }
    for (field, invalid) in [
        ("unit", "円"),
        ("event_definition", " "),
        ("reception_definition", ""),
        ("loss", "0"),
    ] {
        let mut record = value(AFTER);
        record[field] = json!(invalid);
        assert!(from_value::<Observation>(record).is_err());
    }
}
