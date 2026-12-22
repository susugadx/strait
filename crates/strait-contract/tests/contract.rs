use serde_json::{Value, json};
use strait_contract::{ErrorCode, Observation, Reply, Request, Response, Submission};

const READ: &str = include_str!("fixtures/read_work.request.json");
const READ_RESULT: &str = include_str!("fixtures/read_work.response.json");
const SAVE: &str = include_str!("fixtures/save_draft.request.json");
const SAVE_RESULT: &str = include_str!("fixtures/save_draft.response.json");
const RESEARCH: &str = include_str!("fixtures/request_research.request.json");
const RESEARCH_RESULT: &str = include_str!("fixtures/request_research.response.json");
const DENIED: &str = include_str!("fixtures/denied.response.json");

const OTHER_BUSINESS: &str = "00000000-0000-4000-8000-000000000002";
const OTHER_REQUEST: &str = "00000000-0000-4000-8000-00000000000a";

fn value(input: &str) -> Value {
    serde_json::from_str(input).unwrap()
}

fn request(input: &str) -> Request {
    Request::from_json(input.as_bytes()).unwrap()
}

fn reply(input: &str) -> Reply {
    match serde_json::from_str(input).unwrap() {
        Response::Ok { result } => result,
        Response::Error { code } => panic!("unexpected error: {code:?}"),
    }
}

fn assert_invalid(input: &Value) {
    assert_eq!(
        Request::from_json(&serde_json::to_vec(input).unwrap()),
        Err(ErrorCode::InvalidInput)
    );
}

#[test]
fn tagged_values_are_never_positional_arrays() {
    let array = json!(["read_work", value(READ)["scope"]]);
    let mut save = value(SAVE);
    save["target"] = json!(["create"]);
    let mut read = value(READ_RESULT);
    read["result"]["metrics"][0]["observation"] = json!(["missing"]);
    let rejected = [
        Request::from_json(array.to_string().as_bytes()).is_err(),
        serde_json::from_value::<Request>(array).is_err(),
        Request::from_json(save.to_string().as_bytes()).is_err(),
        serde_json::from_value::<Response>(read).is_err(),
        serde_json::from_value::<Response>(json!(["error","denied"])).is_err(),
        serde_json::from_value::<Response>(json!({"status":"ok","result":["save_draft",value(SAVE)["scope"], OTHER_REQUEST, OTHER_BUSINESS,1]})).is_err(),
    ];
    assert_eq!(rejected, [true; 6]);
    let mut read = value(READ);
    read["scope"]["purpose"] = json!({"sales":null});
    assert_invalid(&read);
    let mut response = value(DENIED);
    response["code"] = json!({"denied":null});
    assert!(serde_json::from_value::<Response>(response).is_err());
}

#[test]
fn fixtures_round_trip_through_the_shared_boundary() {
    for (input, expected) in [
        (READ, READ_RESULT),
        (SAVE, SAVE_RESULT),
        (RESEARCH, RESEARCH_RESULT),
    ] {
        let typed_request = request(input);
        assert_eq!(serde_json::to_value(&typed_request).unwrap(), value(input));

        let response = Response::for_request(&typed_request, Ok(reply(expected)));
        assert_eq!(serde_json::to_value(response).unwrap(), value(expected));
    }
}

#[test]
fn saved_work_keeps_evidence_at_its_original_revision() {
    let Reply::ReadWork {
        candidates,
        drafts,
        period,
        ..
    } = reply(READ_RESULT)
    else {
        panic!("unexpected operation");
    };
    assert_eq!(candidates.len(), 2);
    assert_eq!(candidates[0].candidate_id, drafts[0].draft.candidate_id);
    assert_ne!(candidates[1].candidate_id, drafts[0].draft.candidate_id);
    assert_eq!(
        candidates[0].evidence[0].source,
        drafts[0].draft.source_versions[0]
    );
    assert_eq!(i32::from(drafts[0].revision), 1);
    assert!(!candidates[0].unverified.is_empty());
    assert_eq!(candidates[0].checked_at.as_datetime().day(), 15);
    assert_eq!(period.start_at().as_datetime().offset().whole_hours(), 9);
    assert_eq!(period.end_at().as_datetime().month() as u8, 1);
}

#[test]
fn candidate_identity_is_retained_even_with_the_same_name_and_evidence() {
    let mut body = value(READ_RESULT);
    for field in ["name", "evidence"] {
        body["result"]["candidates"][1][field] = body["result"]["candidates"][0][field].clone();
    }
    let Reply::ReadWork {
        candidates, drafts, ..
    } = reply(&body.to_string())
    else {
        panic!("unexpected operation");
    };
    assert_eq!(candidates[0].name, candidates[1].name);
    assert_eq!(candidates[0].evidence, candidates[1].evidence);
    assert_eq!(candidates[0].candidate_id, drafts[0].draft.candidate_id);
    assert_ne!(candidates[1].candidate_id, drafts[0].draft.candidate_id);

    let mut save = value(SAVE);
    save["draft"]
        .as_object_mut()
        .unwrap()
        .remove("candidate_id");
    assert_invalid(&save);
}

#[test]
fn evidence_preserves_source_details_at_the_cited_revision() {
    let input = request(READ);
    let mut body = value(READ_RESULT);
    let evidence = &body["result"]["drafts"][0]["cited_sources"][0];
    assert_eq!(evidence["locator"], "https://blue.example.invalid/contact");
    assert_eq!(evidence["source"]["revision"], 1);
    let period = &body["result"]["metrics"][0]["observation"]["evidence"]["period"];
    assert_eq!(period, &body["result"]["period"]);
    for key in ["locator", "usage_terms"] {
        let mut missing = body.clone();
        missing["result"]["drafts"][0]["cited_sources"][0]
            .as_object_mut()
            .unwrap()
            .remove(key);
        assert!(serde_json::from_value::<Response>(missing).is_err());
    }
    body["result"]["drafts"][0]["cited_sources"][0]["locator"] =
        json!("https://green.example.invalid/contact");
    assert_eq!(
        serde_json::to_value(Response::for_request(&input, Ok(reply(&body.to_string())))).unwrap(),
        value(DENIED)
    );
}

#[test]
fn historical_candidate_and_citations_cannot_be_replaced() {
    let read = request(READ);
    let deliver = |body: &Value| {
        serde_json::to_value(Response::for_request(&read, Ok(reply(&body.to_string())))).unwrap()
    };
    let mut body = value(READ_RESULT);
    let mut corrected = body["result"]["candidates"][0].clone();
    corrected["candidate_id"] = json!("00000000-0000-4000-8000-00000000009a");
    corrected["region"] = json!("架空の別地域");
    body["result"]["candidates"][0]["in_comparison"] = json!(false);
    body["result"]["candidates"]
        .as_array_mut()
        .unwrap()
        .push(corrected);
    assert_eq!(deliver(&body), body);
    let mut bad = body.clone();
    bad["result"]["candidates"]
        .as_array_mut()
        .unwrap()
        .remove(0);
    assert_eq!(deliver(&bad), value(DENIED));
    let mut bad = body.clone();
    bad["result"]["candidates"][2]["candidate_id"] =
        body["result"]["candidates"][0]["candidate_id"].clone();
    assert_eq!(deliver(&bad), value(DENIED));
    let mut bad = body.clone();
    bad["result"]["drafts"][0]["cited_sources"][0]["source"]["revision"] = json!(2);
    assert_eq!(deliver(&bad), value(DENIED));
    let duplicate = body["result"]["drafts"][0].clone();
    body["result"]["drafts"]
        .as_array_mut()
        .unwrap()
        .push(duplicate);
    assert_eq!(deliver(&body), value(DENIED));
}

#[test]
fn measured_zero_and_all_unavailable_states_remain_distinct() {
    let Reply::ReadWork { metrics, .. } = reply(READ_RESULT) else {
        panic!("unexpected operation");
    };
    let observations: Vec<_> = metrics.iter().map(|metric| &metric.observation).collect();
    let [
        Observation::Measured {
            value, evidence, ..
        },
        Observation::NotAcquired { record: None },
        Observation::Missing { record: None },
        Observation::NotConnected {},
        Observation::Failed { record: None },
        Observation::Denied {},
    ] = observations.as_slice()
    else {
        panic!("unexpected acquisition states");
    };
    assert_eq!(value.as_str(), "0");
    assert_eq!(i32::from(evidence.source.revision), 2);
    assert_eq!(metrics[0].unit.as_str(), "件");
    for observation in &observations[1..] {
        let body = serde_json::to_value(observation).unwrap();
        assert_eq!(body.as_object().unwrap().len(), 1);
    }
}

#[test]
fn measured_decimals_never_pass_through_float() {
    let mut body = value(READ_RESULT);
    for number in ["0.1234567890123456789", "-9007199254740993.0120", "0"] {
        body["result"]["metrics"][0]["observation"]["value"] = json!(number);
        let result: Response = serde_json::from_str(&body.to_string()).unwrap();
        assert_eq!(serde_json::to_value(result).unwrap(), body);
    }
    for invalid in [
        json!(1.25),
        json!("NaN"),
        json!("-Infinity"),
        json!("1e2"),
        json!("-."),
        json!(""),
        json!("01"),
        json!("1.2.3"),
    ] {
        body["result"]["metrics"][0]["observation"]["value"] = invalid;
        assert!(serde_json::from_str::<Response>(&body.to_string()).is_err());
    }
}

#[test]
fn draft_references_the_selected_observation_after_correction() {
    let mut save = value(SAVE);
    let mut read = value(READ_RESULT);
    let selected = json!([{
        "outcome_id":read["result"]["metrics"][0]["observation"]["outcome_id"], "revision":1
    }]);
    save["draft"]["outcome_versions"] = selected.clone();
    let request = Request::from_json(save.to_string().as_bytes()).unwrap();
    read["result"]["drafts"][0]["draft"] = serde_json::to_value(&request).unwrap()["draft"].clone();
    read["result"]["drafts"][0]["cited_metrics"] = json!([{
        "period":read["result"]["period"], "metric":read["result"]["metrics"][0]
    }]);
    read["result"]["metrics"][0]["observation"]["revision"] = json!(2);
    let response = Response::for_request(
        &Request::from_json(READ.as_bytes()).unwrap(),
        Ok(reply(&read.to_string())),
    );
    assert_eq!(
        serde_json::to_value(response).unwrap()["result"]["drafts"][0]["draft"]["outcome_versions"],
        selected
    );
    save["draft"]["outcome_versions"][0]["revision"] = json!(2);
    let changed = Request::from_json(save.to_string().as_bytes()).unwrap();
    assert_eq!(
        changed.classify_submission(Some(&request)),
        Some(Submission::Conflict)
    );
    save["draft"]["outcome_versions"][0]["revision"] = json!(0);
    assert_invalid(&save);
}

#[test]
fn historical_measurement_and_latest_are_separate() {
    let request = Request::from_json(READ.as_bytes()).unwrap();
    let mut read = value(READ_RESULT);
    let metric = &mut read["result"]["metrics"][0];
    metric["kind"] = json!("supported_business_result");
    metric["observation"]["finality"] = json!("final");
    metric["observation"]["revision"] = json!(2);
    metric["observation"]["value"] = json!("8");
    let cited = metric.clone();
    metric["observation"]["value"] = json!("5");
    metric["observation"]["revision"] = json!(3);
    metric["observation"]["evidence"]["source"]["revision"] = json!(3);
    let mut other = metric.clone();
    other["kind"] = json!("own_order");
    other["observation"] = json!({"state":"missing"});
    read["result"]["metrics"][1] = other;
    let period = read["result"]["period"].clone();
    let draft = &mut read["result"]["drafts"][0];
    draft["draft"]["outcome_versions"] =
        json!([{"outcome_id":cited["observation"]["outcome_id"], "revision":2}]);
    draft["cited_metrics"] = json!([{"period":period, "metric":cited}]);
    let deliver = |body: &Value| {
        serde_json::to_value(Response::for_request(
            &request,
            Ok(reply(&body.to_string())),
        ))
        .unwrap()
    };
    assert_eq!(deliver(&read), read);
    let key = "/result/drafts/0/cited_metrics/0/metric/observation";
    let mut same = read.clone();
    same["result"]["metrics"][0] = cited.clone();
    assert_eq!(deliver(&same), same);
    let mut correction = same.clone();
    let outcome_id = cited["observation"]["outcome_id"].clone();
    let old = &mut correction["result"]["metrics"][1];
    *old = cited.clone();
    old["observation"]["outcome_id"] = json!("00000000-0000-4000-8000-0000000000ab");
    for state in ["missing", "not_acquired", "failed"] {
        correction["result"]["metrics"][0]["observation"] = json!({
            "state":state, "record":{"outcome_id":outcome_id,"revision":3}
        });
        assert_eq!(deliver(&correction), correction);
        correction["result"]["metrics"][0]["observation"]["record"]["revision"] = json!(2);
        assert_eq!(deliver(&correction), value(DENIED));
    }
    for state in ["denied", "not_connected"] {
        let hidden = json!({"state":state,"record":{"outcome_id":outcome_id,"revision":3}});
        assert!(serde_json::from_value::<Observation>(hidden).is_err());
    }
    for (pointer, change) in [
        ("/result/metrics/0/observation/value", json!("5")),
        ("/result/metrics/0/observation/revision", json!(1)),
        (
            "/result/metrics/0/observation/finality",
            json!("provisional"),
        ),
        (
            "/result/metrics/0/observation/evidence/source/revision",
            json!(4),
        ),
        (
            "/result/drafts/0/cited_metrics/0/period/start_at",
            json!("2026-12-02T00:00:00+09:00"),
        ),
        (
            "/result/drafts/0/cited_sources/0/acquired_at",
            json!("2026-12-14T00:00:00+09:00"),
        ),
    ] {
        let mut bad = same.clone();
        *bad.pointer_mut(pointer).unwrap() = change;
        assert_eq!(deliver(&bad), value(DENIED));
    }
    for (field, wrong) in [
        ("revision", json!(3)),
        ("outcome_id", json!(OTHER_BUSINESS)),
    ] {
        let mut bad = read.clone();
        bad.pointer_mut(key).unwrap()[field] = wrong;
        assert_eq!(deliver(&bad), value(DENIED));
    }
    read["result"]["drafts"][0]["cited_metrics"] = json!([]);
    assert_eq!(deliver(&read), value(DENIED));
}

#[test]
fn duplicate_draft_references_are_rejected() {
    let assert_all_reject = |save: &Value| {
        assert_invalid(save);
        assert!(serde_json::from_slice::<Request>(save.to_string().as_bytes()).is_err());
        let mut read = value(READ_RESULT);
        read["result"]["drafts"][0]["draft"] = save["draft"].clone();
        assert!(serde_json::from_value::<Response>(read).is_err());
    };
    let mut save = value(SAVE);
    let original = save["draft"]["source_versions"][0].clone();
    save["draft"]["source_versions"] = json!([original, original]);
    assert_all_reject(&save);
    save["draft"]["source_versions"][1]["revision"] = json!(2);
    assert!(Request::from_json(save.to_string().as_bytes()).is_ok());
    let mut save = value(SAVE);
    let observation = json!({"outcome_id":OTHER_BUSINESS, "revision":1});
    save["draft"]["outcome_versions"] = json!([observation, observation]);
    assert_all_reject(&save);
}

#[test]
fn measurement_and_source_have_independent_revisions() {
    let mut observation = value(READ_RESULT)["result"]["metrics"][0]["observation"].clone();
    assert_eq!(observation["finality"], "provisional");
    assert_eq!(observation["revision"], 1);
    assert_eq!(observation["evidence"]["source"]["revision"], 2);
    for field in ["outcome_id", "revision", "finality", "evidence"] {
        let mut incomplete = observation.clone();
        incomplete.as_object_mut().unwrap().remove(field);
        assert!(serde_json::from_value::<Observation>(incomplete).is_err());
    }
    for state in ["final", "provisional"] {
        observation["finality"] = json!(state);
        let parsed: Observation = serde_json::from_value(observation.clone()).unwrap();
        assert_eq!(serde_json::to_value(parsed).unwrap(), observation);
    }
    observation["finality"] = json!("estimated");
    assert!(serde_json::from_value::<Observation>(observation).is_err());
}

#[test]
fn unavailable_states_reject_measurements_and_provider_details() {
    for state in [
        "not_acquired",
        "missing",
        "not_connected",
        "failed",
        "denied",
    ] {
        for (field, extra) in [
            ("value", json!(0)),
            ("finality", json!("final")),
            ("revision", json!(1)),
            ("detail", json!("内部の架空メッセージ")),
        ] {
            let mut body = json!({ "state": state });
            body[field] = extra;
            assert!(serde_json::from_value::<Observation>(body).is_err());
        }
    }
    assert!(serde_json::from_value::<Observation>(json!({"state":"measured","value":0})).is_err());
    assert!(
        serde_json::from_value::<Response>(json!({
            "status":"error", "code":"denied", "scope":{"business_id":OTHER_BUSINESS}
        }))
        .is_err()
    );
}

#[test]
fn response_guard_refuses_other_business_purpose_work_and_operation() {
    for (field, replaced) in [
        ("business_id", json!(OTHER_BUSINESS)),
        ("purpose", json!("acquisition")),
        ("work_id", json!(OTHER_REQUEST)),
    ] {
        let mut mismatched_reply = value(READ_RESULT);
        mismatched_reply["result"]["scope"][field] = replaced;
        let mismatched_reply = reply(&mismatched_reply.to_string());
        let denied = Response::for_request(&request(READ), Ok(mismatched_reply));
        assert_eq!(serde_json::to_value(denied).unwrap(), value(DENIED));
    }
    let denied = Response::for_request(&request(READ), Ok(reply(RESEARCH_RESULT)));
    assert_eq!(serde_json::to_value(denied).unwrap(), value(DENIED));
}

#[test]
fn mutation_response_guard_refuses_another_request_id() {
    for (input, output) in [(SAVE, SAVE_RESULT), (RESEARCH, RESEARCH_RESULT)] {
        let mut mismatched_reply = value(output);
        mismatched_reply["result"]["request_id"] = json!(OTHER_REQUEST);
        let denied =
            Response::for_request(&request(input), Ok(reply(&mismatched_reply.to_string())));
        assert_eq!(serde_json::to_value(denied).unwrap(), value(DENIED));
    }
}

#[test]
fn replay_uses_the_typed_payload_and_new_ids_start_new_operations() {
    for input in [SAVE, RESEARCH] {
        let original = request(input);
        let reencoded = serde_json::to_string(&value(input)).unwrap();
        assert_eq!(
            request(&reencoded).classify_submission(Some(&original)),
            Some(Submission::Replay)
        );
        assert_eq!(original.classify_submission(None), Some(Submission::New));

        let mut next = value(input);
        next["request_id"] = json!(OTHER_REQUEST);
        assert_eq!(
            request(&next.to_string()).classify_submission(Some(&original)),
            Some(Submission::New)
        );
    }
    assert_eq!(
        request(READ).classify_submission(Some(&request(RESEARCH))),
        None
    );
    assert_eq!(request(READ).classify_submission(None), None);
}

#[test]
fn same_id_with_different_payload_scope_or_operation_is_a_conflict() {
    let prior = request(SAVE);

    for (field, replaced) in [
        ("business_id", json!(OTHER_BUSINESS)),
        ("purpose", json!("client_operations")),
        ("work_id", json!(OTHER_REQUEST)),
    ] {
        let mut changed = value(SAVE);
        changed["scope"][field] = replaced;
        let expected = if field == "business_id" {
            Submission::New
        } else {
            Submission::Conflict
        };
        assert_eq!(
            request(&changed.to_string()).classify_submission(Some(&prior)),
            Some(expected)
        );
    }

    let mut changed = value(SAVE);
    changed["draft"]["outreach"] = json!("改訂した架空の連絡文");
    assert_eq!(
        request(&changed.to_string()).classify_submission(Some(&prior)),
        Some(Submission::Conflict)
    );

    let mut changed = value(RESEARCH);
    changed["request_id"] = value(SAVE)["request_id"].clone();
    assert_eq!(
        request(&changed.to_string()).classify_submission(Some(&prior)),
        Some(Submission::Conflict)
    );

    let prior = request(RESEARCH);
    let mut changed = value(RESEARCH);
    changed["period"]["end_at"] = json!("2027-01-02T00:00:00+09:00");
    assert_eq!(
        request(&changed.to_string()).classify_submission(Some(&prior)),
        Some(Submission::Conflict)
    );
}

#[test]
fn operation_specific_fields_are_required_and_excess_fields_are_rejected() {
    for (input, field, extra) in [
        (READ, "request_id", json!(OTHER_REQUEST)),
        (READ, "target", json!({})),
        (SAVE, "send", json!(true)),
        (RESEARCH, "recipient", json!("架空の宛先")),
    ] {
        let mut body = value(input);
        body[field] = extra;
        assert_invalid(&body);
    }
    for input in [SAVE, RESEARCH] {
        let mut body = value(input);
        body.as_object_mut().unwrap().remove("request_id");
        assert_invalid(&body);
    }
    for operation in ["send", "publish", "resume_or_research"] {
        let mut body = value(RESEARCH);
        body["operation"] = json!(operation);
        assert_invalid(&body);
    }
}

#[test]
fn invalid_and_ambiguous_json_has_a_fixed_error() {
    let duplicate = READ.replace(
        "\"purpose\": \"sales\"",
        "\"purpose\": \"sales\", \"purpose\": \"acquisition\"",
    );
    let escaped_error = SAVE.replace("\"create\"", "\"架空の機密文字列\"");
    for malformed in [duplicate, escaped_error, format!("{READ} null")] {
        let error = Request::from_json(malformed.as_bytes()).unwrap_err();
        let response = Response::Error { code: error };
        assert_eq!(
            serde_json::to_value(response).unwrap(),
            json!({"status":"error","code":"invalid_input"})
        );
    }

    let mut body = value(READ);
    let scope = body["scope"].clone();
    body["scope"] = json!([scope["business_id"], scope["purpose"], scope["work_id"]]);
    assert_invalid(&body);
    for bad in [
        json!(42),
        json!("123"),
        json!("00000000-0000-0000-0000-000000000000"),
    ] {
        let mut body = value(READ);
        body["scope"]["work_id"] = bad;
        assert_invalid(&body);
    }

    let mut body = value(RESEARCH);
    body["target"]["region"] = json!(" \u{3000} ");
    assert_invalid(&body);
}

#[test]
fn revision_is_explicit_and_respects_the_storage_range() {
    let mut input = value(SAVE);
    let artifact_id = value(SAVE_RESULT)["result"]["artifact_id"].clone();
    input["target"] = json!({"mode":"revise","artifact_id":artifact_id,"revision":1});
    assert!(Request::from_json(input.to_string().as_bytes()).is_ok());

    for invalid in [
        json!(0),
        json!(-1),
        json!(2_147_483_648_u64),
        json!("1"),
        json!(null),
    ] {
        input["target"]["revision"] = invalid;
        assert_invalid(&input);
    }
    input["target"]["revision"] = json!(2_147_483_647);
    assert!(Request::from_json(input.to_string().as_bytes()).is_ok());

    input["target"] = json!({"mode":"create","artifact_id":artifact_id});
    assert_invalid(&input);
    input["target"] = json!({"mode":"revise","artifact_id":artifact_id});
    assert_invalid(&input);

    input = value(SAVE);
    input["draft"]["source_versions"][0]["revision"] = json!(0);
    assert_invalid(&input);
}

#[test]
fn rejected_storage_values_do_not_reach_a_write() {
    let mut save = value(SAVE);
    save["draft"]["outreach"] = json!("before\0after");
    assert_invalid(&save);

    let mut research = value(RESEARCH);
    research["period"]["start_at"] = json!("0000-12-01T00:00:00+09:00");
    assert_invalid(&research);
}

#[test]
fn draft_revision_reply_requires_the_same_artifact_and_the_next_revision() {
    let mut body = value(SAVE);
    let artifact_id = value(SAVE_RESULT)["result"]["artifact_id"].clone();
    body["target"] = json!({"mode":"revise","artifact_id":artifact_id,"revision":1});
    let revise = request(&body.to_string());

    let mut response = value(SAVE_RESULT);
    response["result"]["revision"] = json!(2);
    let denied = Response::for_request(&request(SAVE), Ok(reply(&response.to_string())));
    assert_eq!(serde_json::to_value(denied).unwrap(), value(DENIED));
    let accepted = Response::for_request(&revise, Ok(reply(&response.to_string())));
    assert_eq!(serde_json::to_value(accepted).unwrap(), response);

    for (field, invalid_value) in [
        ("artifact_id", json!(OTHER_REQUEST)),
        ("revision", json!(1)),
        ("revision", json!(3)),
    ] {
        let mut invalid = response.clone();
        invalid["result"][field] = invalid_value;
        let denied = Response::for_request(&revise, Ok(reply(&invalid.to_string())));
        assert_eq!(serde_json::to_value(denied).unwrap(), value(DENIED));
    }
    body["target"]["revision"] = json!(2_147_483_647);
    let exhausted = request(&body.to_string());
    let denied = Response::for_request(&exhausted, Ok(reply(&response.to_string())));
    assert_eq!(serde_json::to_value(denied).unwrap(), value(DENIED));
}

#[test]
fn period_has_explicit_consistent_offsets_and_nonempty_bounds() {
    for (field, bad) in [
        ("start_at", "2026-12-01T00:00:00"),
        ("start_at", "2026-11-31T00:00:00+09:00"),
        ("start_at", "2026-12-01X00:00:00+09:00"),
        ("start_at", "2026-12-01\t00:00:00+09:00"),
        ("start_at", "2026-12-01T00:00:60+09:00"),
        ("start_at", "2026-12-01T00:00:00.1234567891+09:00"),
        ("start_at", "2026-12-01T00:00:00+08:00"),
        ("end_at", "2026-11-01T00:00:00+09:00"),
        ("end_at", "2026-12-01T00:00:00+09:00"),
        ("time_zone", "-00:00"),
        ("time_zone", "Asia/Tokyo"),
    ] {
        let mut body = value(RESEARCH);
        body["period"][field] = json!(bad);
        assert_invalid(&body);
    }
    let mut body = value(RESEARCH);
    body["period"] = json!({
        "start_at":"2026-12-31T23:00:00Z","end_at":"2027-01-01T00:00:00Z","time_zone":"+00:00"
    });
    let utc = request(&body.to_string());
    for start in [
        "2026-12-31T23:00:00+00:00",
        "2026-12-31t23:00:00z",
        "2026-12-31 23:00:00Z",
    ] {
        body["period"]["start_at"] = json!(start);
        assert_eq!(
            request(&body.to_string()).classify_submission(Some(&utc)),
            Some(Submission::Replay)
        );
    }
}

#[test]
fn dates_match_storage_offset_bounds_and_microsecond_precision() {
    for offset in ["-14:00", "+14:00"] {
        let mut body = value(RESEARCH);
        body["period"] = json!({
            "start_at":format!("2026-12-01T01:00:00.123456{offset}"),
            "end_at":format!("2026-12-01T01:00:00.123457{offset}"),
            "time_zone":offset
        });
        let typed = request(&body.to_string());
        assert_eq!(serde_json::to_value(&typed).unwrap(), body);
    }

    for offset in ["-14:01", "+14:01", "+15:00"] {
        let mut body = value(RESEARCH);
        body["period"] = json!({
            "start_at":format!("2026-12-01T01:00:00{offset}"),
            "end_at":format!("2026-12-02T01:00:00{offset}"),
            "time_zone":offset
        });
        assert_invalid(&body);
    }

    let mut body = value(RESEARCH);
    body["period"]["start_at"] = json!("2026-12-01T00:00:00.1234567+09:00");
    assert_invalid(&body);
    let mut observed = value(READ_RESULT);
    observed["result"]["candidates"][0]["checked_at"] = json!("2026-12-01T00:00:00.1234567+09:00");
    assert!(serde_json::from_value::<Response>(observed).is_err());
}
