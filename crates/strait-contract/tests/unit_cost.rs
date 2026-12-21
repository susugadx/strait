use serde_json::{Value, from_str, from_value, json, to_value};
use strait_contract::{
    ErrorCode,
    report::{
        Draft, Observation, compare,
        unit_cost::{Input, calculate},
    },
};

const AFTER: &str = include_str!("fixtures/report/after.json");
const DRAFT: &str = include_str!("fixtures/report/draft.json");

fn sample(revision: i32, count: &str, finality: &str) -> Value {
    let mut after: Value = from_str(AFTER).unwrap();
    after["receptions"]["value"] = json!(count);
    after["unit_cost_sources"] = json!({
        "cost":{"source_id":"00000000-0000-4000-8000-000000000304","revision":1},
        "receptions":{"source_id":"00000000-0000-4000-8000-000000000305","revision":revision}
    });
    let evidence = |source: &Value, locator: &str| {
        json!({
            "source":source, "locator":locator, "period":after["period"],
            "usage_terms":"架空資料の比較用","published_at":null, "acquired_at":"2026-12-16T09:00:00+09:00"
        })
    };
    let input = |unit: &str, value: &str, status: &str| {
        json!({
            "subject_id":after["subject_id"],"reception_definition":after["reception_definition"],
            "unit":unit, "observation":{"state":"measured","value":value,"finality":status}
        })
    };
    let mut draft: Value = from_str(DRAFT).unwrap();
    draft["after"]["revision"] = json!(revision);
    json!({
        "after":{"evidence":evidence(&draft["after"],"架空の受付集計"),"content":after},
        "cost":{"evidence":evidence(&after["unit_cost_sources"]["cost"],"架空の費用"),
                "content":input("円","12000","final")},
        "receptions":{"evidence":evidence(&after["unit_cost_sources"]["receptions"],"架空の受付台帳"),
                      "content":input("件",count,finality)}
    })
}

fn run(data: &Value) -> Result<Value, ErrorCode> {
    let result = calculate(
        &from_value(data["after"]["content"].clone()).unwrap(),
        &from_value(data["after"]["evidence"].clone()).unwrap(),
        &from_value(data["cost"]["evidence"].clone()).unwrap(),
        &from_value(data["cost"]["content"].clone()).unwrap(),
        &from_value(data["receptions"]["evidence"].clone()).unwrap(),
        &from_value(data["receptions"]["content"].clone()).unwrap(),
    )?;
    Ok(to_value(result).unwrap())
}

#[test]
fn historical_references_survive_both_reception_and_cost_updates() {
    let provisional = sample(1, "6", "provisional");
    let confirmed = sample(2, "8", "final");
    let corrected = sample(3, "5", "final");
    let mut cost_only = corrected.clone();
    cost_only["cost"]["evidence"]["source"]["revision"] = json!(2);
    cost_only["cost"]["content"]["observation"]["value"] = json!("12500");
    cost_only["after"]["evidence"]["source"]["revision"] = json!(4);
    cost_only["after"]["content"]["unit_cost_sources"]["cost"]["revision"] = json!(2);

    for (data, yen, status) in [
        (&provisional, "2000", "provisional"),
        (&confirmed, "1500", "final"),
        (&corrected, "2400", "final"),
        (&cost_only, "2500", "final"),
    ] {
        let after: Observation = from_value(data["after"]["content"].clone()).unwrap();
        assert_eq!(to_value(&after).unwrap(), data["after"]["content"]);
        let refs = after.unit_cost_sources().unwrap();
        assert_eq!(
            to_value(refs.cost).unwrap(),
            data["cost"]["evidence"]["source"]
        );
        assert_eq!(
            to_value(refs.receptions).unwrap(),
            data["receptions"]["evidence"]["source"]
        );
        assert_eq!(
            run(data).unwrap(),
            json!({
                "cost":data["cost"], "receptions":data["receptions"],
                "result":{"state":"calculated","quotient_yen":yen,"remainder_yen":"0","finality":status}
            })
        );
    }

    let mut draft: Value = from_str(DRAFT).unwrap();
    draft["after"]["revision"] = json!(2);
    let saved: Draft = from_value(draft.clone()).unwrap();
    assert_eq!(to_value(&saved).unwrap(), draft);
    let [_, after] = saved.source_versions();
    assert_eq!(
        to_value(after).unwrap(),
        confirmed["after"]["evidence"]["source"]
    );
    assert_eq!(run(&confirmed).unwrap()["result"]["quotient_yen"], "1500");
    for (saved, recent, field) in [
        (&confirmed, &corrected, "receptions"),
        (&corrected, &cost_only, "cost"),
    ] {
        let mut mixed = saved.clone();
        mixed[field] = recent[field].clone();
        assert_eq!(run(&mixed), Err(ErrorCode::InvalidInput));
    }
}

#[test]
fn exact_division_keeps_remainders_and_both_inputs_determine_finality() {
    let mut data = sample(2, "2", "final");
    data["cost"]["content"]["observation"]["finality"] = json!("provisional");
    for (cost, quotient, remainder) in [
        ("0", "0", "0"),
        ("1", "0", "1"),
        ("18446744073709551615", "9223372036854775807", "1"),
    ] {
        data["cost"]["content"]["observation"]["value"] = json!(cost);
        assert_eq!(
            run(&data).unwrap()["result"],
            json!({
                "state":"calculated", "quotient_yen":quotient,"remainder_yen":remainder,"finality":"provisional"
            })
        );
    }
}

#[test]
fn zero_and_not_acquired_hold_the_price_without_losing_the_reason_or_sources() {
    let missing = json!({"state":"not_acquired"});
    for (cost_missing, count, state) in [
        (false, Some("0"), "zero_receptions"),
        (false, None, "not_acquired"),
        (true, Some("5"), "not_acquired"),
        (true, Some("0"), "not_acquired"),
        (true, None, "not_acquired"),
    ] {
        let mut data = sample(1, count.unwrap_or("0"), "final");
        if cost_missing {
            data["cost"]["content"]["observation"] = missing.clone();
        }
        if count.is_none() {
            data["receptions"]["content"]["observation"] = missing.clone();
            data["after"]["content"]["receptions"] = missing.clone();
        }
        assert_eq!(
            run(&data).unwrap(),
            json!({
                "cost":data["cost"],"receptions":data["receptions"],"result":{"state":state}
            })
        );
    }
}

#[test]
fn exact_sources_subject_terms_period_and_units_are_required_even_while_pending() {
    let mut held = sample(1, "0", "final");
    held["cost"]["content"]["observation"] = json!({"state":"not_acquired"});
    let other_id = json!("00000000-0000-4000-8000-000000000309");
    for base in [sample(2, "8", "final"), held] {
        assert!(run(&base).is_ok());
        for field in ["cost", "receptions"] {
            for (path, value) in [
                ("evidence/source/revision", json!(3)),
                ("evidence/source/source_id", other_id.clone()),
                ("content/subject_id", other_id.clone()),
                ("content/reception_definition", json!("受注件数")),
                (
                    "content/unit",
                    json!(if field == "cost" { "件" } else { "円" }),
                ),
                ("evidence/usage_terms", json!("別の利用条件")),
            ] {
                let mut data = base.clone();
                *data[field].pointer_mut(&format!("/{path}")).unwrap() = value;
                assert_eq!(run(&data), Err(ErrorCode::InvalidInput), "{field} {path}");
            }
            let mut data = base.clone();
            data["after"]["evidence"]["source"]["source_id"] =
                data[field]["evidence"]["source"]["source_id"].clone();
            assert_eq!(run(&data), Err(ErrorCode::InvalidInput));
        }
        for field in ["after", "cost", "receptions"] {
            for period in [
                Value::Null,
                json!({"start_at":"2026-12-07T23:00:00+08:00","end_at":"2026-12-14T23:00:00+08:00","time_zone":"+08:00"}),
                json!({"start_at":"2026-12-08T00:00:00+09:00","end_at":"2026-12-15T00:00:00.000001+09:00","time_zone":"+09:00"}),
            ] {
                let mut data = base.clone();
                data[field]["evidence"]["period"] = period;
                assert_eq!(run(&data), Err(ErrorCode::InvalidInput), "{field}");
            }
        }
        for count in [
            json!({"state":"measured","value":"10"}),
            json!({"state":"not_acquired"}),
        ] {
            let mut data = base.clone();
            data["after"]["content"]["receptions"] = count;
            assert_eq!(run(&data), Err(ErrorCode::InvalidInput));
        }
    }
}

#[test]
fn optional_pair_is_strict_and_does_not_change_the_report_comparison() {
    let mut data = sample(1, "4", "final");
    let record = &data["after"]["content"];
    let old: Observation = from_str(AFTER).unwrap();
    let before: Observation = from_str(include_str!("fixtures/report/before.json")).unwrap();
    assert_eq!(old.unit_cost_sources(), None);
    assert_eq!(
        compare(&before, &old).unwrap(),
        compare(&before, &from_value(record.clone()).unwrap()).unwrap()
    );
    let refs = &record["unit_cost_sources"];
    let cost = &refs["cost"];
    let receptions = &refs["receptions"];
    for invalid in [
        Value::Null,
        json!([cost, receptions]),
        json!({"cost":cost}),
        json!({"receptions":receptions}),
        json!({"cost":null,"receptions":receptions}),
        json!({"cost":[cost["source_id"],1],"receptions":receptions}),
        json!({"cost":cost,"receptions":cost}),
        json!({"cost":cost,"receptions":{"source_id":cost["source_id"],"revision":2}}),
        json!({"cost":cost,"receptions":receptions,"other":cost}),
        json!({"cost":cost,"receptions":{"source_id":receptions["source_id"],"revision":1,"unit":"件"}}),
    ] {
        let mut input = record.clone();
        input["unit_cost_sources"] = invalid;
        assert!(from_value::<Observation>(input).is_err());
    }
    for (key, value) in [
        ("unit_cost_sources", refs.clone()),
        ("cost", cost.clone()),
        ("revision", json!(1)),
    ] {
        let key = format!(r#""{key}":"#);
        let duplicate = record
            .to_string()
            .replacen(&key, &format!("{key}{value},{key}"), 1);
        assert!(from_str::<Observation>(&duplicate).is_err());
    }
    data["after"]["content"] = to_value(&old).unwrap();
    assert_eq!(run(&data), Err(ErrorCode::InvalidInput));
}

#[test]
fn inputs_reject_inexact_numbers_unavailable_states_and_unexpected_fields() {
    let data = sample(1, "6", "provisional");
    let base = &data["cost"]["content"];
    for invalid in [
        json!(0),
        json!("+1"),
        json!("01"),
        json!("-1"),
        json!("1.0"),
        json!("1e1"),
        json!("18446744073709551616"),
    ] {
        let mut input = base.clone();
        input["observation"]["value"] = invalid;
        assert!(from_value::<Input>(input).is_err());
    }
    for invalid in [
        Value::Null,
        json!(["measured", "0", "final"]),
        json!({"state":"measured","value":"0"}),
        json!({"state":"measured","value":"0","finality":{"final":null}}),
        json!({"state":"measured","value":"0","finality":"final","extra":1}),
        json!({"state":"not_acquired","value":"0"}),
        json!({"state":"missing"}),
        json!({"state":"failed"}),
        json!({"state":"imputed","value":"6","finality":"provisional"}),
    ] {
        let mut input = base.clone();
        input["observation"] = invalid;
        assert!(from_value::<Input>(input).is_err());
    }
    let mut extra = base.clone();
    extra["quotient_yen"] = json!("0");
    assert!(from_value::<Input>(extra).is_err());
    let array = json!([
        base["subject_id"],
        base["reception_definition"],
        base["unit"],
        base["observation"]
    ]);
    assert!(from_value::<Input>(array).is_err());
    for key in ["unit", "state", "value", "finality"] {
        let key = format!(r#""{key}":"#);
        let duplicate = base
            .to_string()
            .replacen(&key, &format!(r#"{key}"x",{key}"#), 1);
        assert!(from_str::<Input>(&duplicate).is_err());
    }
}
