use serde_json::{Value, json};
use strait_contract::{Id, Revision, SourceRef, acquisition::Draft};

const ARTICLE: &str = include_str!("fixtures/acquisition/article.json");
const SOCIAL: &str = include_str!("fixtures/acquisition/social.json");
const SITE: &str = include_str!("fixtures/acquisition/site.json");
const FIXTURES: [(&str, &str); 3] = [("article", ARTICLE), ("social", SOCIAL), ("site", SITE)];
const ARTICLE_ID: &str = "00000000-0000-4000-8000-000000000061";
const SOURCE_ID: &str = "00000000-0000-4000-8000-000000000051";

fn value(input: &str) -> Value {
    serde_json::from_str(input).unwrap()
}

fn assert_invalid(input: Value) {
    assert!(
        serde_json::from_value::<Draft>(input.clone()).is_err(),
        "unexpectedly accepted: {input}"
    );
}

#[test]
fn drafts_round_trip_with_their_exact_source_and_article_revisions() {
    let revision = Revision::try_from(1).unwrap();
    let source = SourceRef {
        source_id: Id::try_from(SOURCE_ID.to_owned()).unwrap(),
        revision,
    };
    let article = Id::try_from(ARTICLE_ID.to_owned()).unwrap();
    for (kind, fixture) in FIXTURES {
        let draft: Draft = serde_json::from_str(fixture).unwrap();
        assert_eq!(draft.kind(), kind);
        assert_eq!(draft.source_versions(), &[source]);
        assert_eq!(
            draft.article(),
            (kind != "article").then_some((article, revision))
        );
        assert_eq!(serde_json::to_value(&draft).unwrap(), value(fixture));
    }

    let mut revised = value(ARTICLE);
    revised["body"] = json!("予約変更の確認方法を追記します。");
    revised["source_versions"][0]["revision"] = json!(2);
    let revised: Draft = serde_json::from_value(revised).unwrap();
    let social: Draft = serde_json::from_str(SOCIAL).unwrap();
    assert_ne!(revised.source_versions(), social.source_versions());
    assert_eq!(social.article(), Some((article, revision)));
}

#[test]
fn every_text_field_is_required_and_nonempty() {
    for (kind, fixture) in FIXTURES {
        let mut fields = vec!["body", "metric"];
        if kind == "article" {
            fields.extend(["theme", "rationale", "demand_hypothesis", "headline"]);
        }
        for field in fields {
            let mut missing = value(fixture);
            missing.as_object_mut().unwrap().remove(field);
            assert_invalid(missing);

            for invalid in [json!(""), json!(" \t\u{3000}"), json!("本文\0"), json!(0)] {
                let mut draft = value(fixture);
                draft[field] = invalid;
                assert_invalid(draft);
            }
        }
    }
}

#[test]
fn citations_require_objects_and_distinct_id_revision_pairs() {
    for (_, fixture) in FIXTURES {
        let draft = value(fixture);
        let citation = &draft["source_versions"][0];
        let mut missing = draft.clone();
        missing.as_object_mut().unwrap().remove("source_versions");
        assert_invalid(missing);

        for citations in [
            json!([]),
            json!([citation, citation]),
            json!([[SOURCE_ID, 1]]),
            json!([{"source_id": SOURCE_ID, "revision": 0}]),
            json!([{"source_id": SOURCE_ID}]),
            json!([{"source_id": SOURCE_ID, "revision": 1, "extra": true}]),
            json!([{"source_id": "not-a-uuid", "revision": 1}]),
            json!(null),
            citation.clone(),
        ] {
            let mut invalid = draft.clone();
            invalid["source_versions"] = citations;
            assert_invalid(invalid);
        }

        let mut separate_revisions = draft.clone();
        separate_revisions["source_versions"] = json!([
            {"source_id": SOURCE_ID, "revision": 2},
            citation
        ]);
        let typed: Draft = serde_json::from_value(separate_revisions.clone()).unwrap();
        assert_eq!(i32::from(typed.source_versions()[0].revision), 2);
        assert_eq!(serde_json::to_value(typed).unwrap(), separate_revisions);
    }
}

#[test]
fn derivative_requires_an_article_id_and_revision_object() {
    for fixture in [SOCIAL, SITE] {
        let draft = value(fixture);
        let mut missing = draft.clone();
        missing.as_object_mut().unwrap().remove("article");
        assert_invalid(missing);

        for article in [
            json!([ARTICLE_ID, 1]),
            json!(ARTICLE_ID),
            json!({"artifact_id": ARTICLE_ID}),
            json!({"revision": 1}),
            json!({"artifact_id": ARTICLE_ID, "revision": 0}),
            json!({"artifact_id": ARTICLE_ID, "revision": "1"}),
            json!({"artifact_id": ARTICLE_ID, "revision": 2147483648_i64}),
            json!({"artifact_id": ARTICLE_ID, "revision": 1, "kind": "article"}),
            json!({"artifact_id": "not-a-uuid", "revision": 1}),
            json!(null),
        ] {
            let mut invalid = draft.clone();
            invalid["article"] = article;
            assert_invalid(invalid);
        }
    }
}

#[test]
fn only_the_fields_for_the_selected_kind_are_allowed() {
    for (kind, fixture) in FIXTURES {
        let draft = value(fixture);
        let mut without_kind = draft.clone();
        without_kind.as_object_mut().unwrap().remove("kind");
        assert_invalid(without_kind);
        assert_invalid(json!([kind, draft]));

        for extra in ["publication_time", "measured_value"] {
            let mut invalid = draft.clone();
            invalid[extra] = json!(0);
            assert_invalid(invalid);
        }

        let mut wrong_kind = draft.clone();
        wrong_kind["kind"] = json!("publication");
        assert_invalid(wrong_kind);

        let mut wrong_fields = draft.clone();
        if kind == "article" {
            wrong_fields["article"] = value(SOCIAL)["article"].clone();
        } else {
            wrong_fields["headline"] = value(ARTICLE)["headline"].clone();
        }
        assert_invalid(wrong_fields);
    }
}

#[test]
fn duplicate_keys_are_rejected_before_conversion_to_json_value() {
    for (kind, fixture) in FIXTURES {
        let tagged = format!(r#""kind": "{kind}""#);
        let source = format!(r#""source_id": "{SOURCE_ID}""#);
        for duplicate in [
            fixture.replacen(&tagged, &format!("{tagged},{tagged}"), 1),
            fixture.replacen(r#""body":"#, r#""body":"duplicate","body":"#, 1),
            fixture.replacen(
                r#""source_versions":"#,
                r#""source_versions":[],"source_versions":"#,
                1,
            ),
            fixture.replacen(&source, &format!("{source},{source}"), 1),
        ] {
            assert_ne!(duplicate, fixture);
            assert!(
                serde_json::from_str::<Draft>(&duplicate).is_err(),
                "unexpectedly accepted: {duplicate}"
            );
        }
        if kind != "article" {
            let artifact = format!(r#""artifact_id": "{ARTICLE_ID}""#);
            let duplicate = fixture.replacen(&artifact, &format!("{artifact},{artifact}"), 1);
            assert_ne!(duplicate, fixture);
            assert!(serde_json::from_str::<Draft>(&duplicate).is_err());
        }
    }
}
