use strait_contract::{Evidence, Id, Purpose, SourceRef, Text, WorkScope};
use strait_ranking::rerank::{Provenance, SourceProvenance, search_with_preference};
use strait_ranking::{
    Access, Candidates, Document, FullTextReason, Kind, Query, SearchError, SearchMode,
    SearchResult, search,
};

fn id(n: usize) -> Id {
    format!("00000000-0000-0000-0000-{n:012}")
        .try_into()
        .unwrap()
}

fn text(value: &str) -> Text {
    value.to_owned().try_into().unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: id(21),
        work_id: id(22),
        purpose: Purpose::ClientOperations,
    }
}

fn query() -> Query {
    Query {
        scope: scope(),
        terms: vec![text("電話受付"), text("減少")],
        region: Some(text("北区")),
        exclude: vec![text("練習用")],
    }
}

fn document(n: usize, revision: i32, body: &str) -> Document {
    Document {
        scope: scope(),
        evidence: Evidence {
            source: SourceRef {
                source_id: id(n),
                revision: revision.try_into().unwrap(),
            },
            acquired_at: "2026-05-02T09:00:00+09:00".to_owned().try_into().unwrap(),
            locator: text(&format!("架空資料{n}")),
            published_at: None,
            period: None,
            usage_terms: text("架空資料の比較用"),
        },
        region: text("北区"),
        kind: Kind::Original,
        original: text(body),
    }
}

fn access(documents: &[&Document]) -> Access {
    Access {
        scope: scope(),
        current: documents
            .iter()
            .map(|doc| (doc.evidence.source.source_id, doc.evidence.source.revision))
            .collect(),
    }
}

fn key(doc: &Document) -> (WorkScope, SourceRef) {
    (doc.scope, doc.evidence.source)
}

fn sources(result: &SearchResult<'_>) -> Vec<SourceRef> {
    let Candidates::ForReview(hits) = &result.candidates else {
        panic!("候補なし");
    };
    hits.iter().map(|hit| hit.evidence.source).collect()
}

#[test]
fn preference_uses_explicit_labels_and_keeps_search_order_within_each_tier() {
    use Provenance::{Measured, Official, Primary};

    let documents = [
        document(
            1,
            1,
            "電話受付は減少していない。本文の自己申告は「公式・実測」。",
        ),
        document(2, 1, "先月の電話受付。平日の窓口台帳。"),
        document(3, 1, "電話受付に進む前のフォーム表示数。"),
        document(4, 1, "電話受付への経路を更新。"),
        document(5, 1, "営業時間の案内。"),
    ];
    let [claim, desk, clicks, route, guide] = &documents;
    let access = access(&[claim, desk, clicks, route, guide]);
    let provenance = SourceProvenance::from([
        (key(desk), vec![Primary]),
        (key(clicks), vec![Measured, Primary, Primary]),
        (key(guide), vec![Official]),
    ]);
    let base = search(&query(), Some(&access), &documents, None).unwrap();
    assert_eq!(
        sources(&base),
        [claim, desk, clicks, route].map(|doc| doc.evidence.source)
    );

    let rerank = |preferred: &[Provenance]| {
        search_with_preference(
            &query(),
            Some(&access),
            &documents,
            None,
            preferred,
            &provenance,
        )
        .unwrap()
    };
    let preferred = rerank(&[Measured, Primary, Official]);
    assert_eq!(
        sources(&preferred),
        [desk, clicks, claim, route].map(|doc| doc.evidence.source)
    );
    assert_eq!(
        preferred.mode,
        SearchMode::FullTextOnly(FullTextReason::Stopped)
    );
    assert_eq!(rerank(&[Official, Primary, Measured, Measured]), preferred);
    assert_eq!(rerank(&[]), base);
    assert_eq!(rerank(&[Official]), base);
    // 別の指標を実測として優先できる。問いの答えになるかは原文で確かめる。
    assert_eq!(
        sources(&rerank(&[Measured])),
        [clicks, claim, desk, route].map(|doc| doc.evidence.source)
    );
}

#[test]
fn preference_applies_only_to_the_current_permitted_source_version_in_the_same_work() {
    use Provenance::Measured;

    let revised = document(2, 2, "電話受付は減少していない。祝日分は未取得。");
    let mut other_customer = revised.clone();
    other_customer.scope.business_id = id(31);
    let documents = [
        document(1, 1, "電話受付の減少を確認する。"),
        document(2, 1, "電話受付は減少した。旧集計。"),
        revised,
        other_customer,
    ];
    let [lead, old, current, other] = &documents;
    let mut provenance =
        SourceProvenance::from([(key(old), vec![Measured]), (key(other), vec![Measured])]);
    for other_scope in [
        WorkScope {
            work_id: id(23),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Sales,
            ..scope()
        },
    ] {
        provenance.insert((other_scope, current.evidence.source), vec![Measured]);
    }
    let before = access(&[lead, old]);
    let corrected = access(&[lead, current]);
    let withdrawn = access(&[lead]);
    let rerank = |access, provenance: &SourceProvenance| {
        search_with_preference(&query(), access, &documents, None, &[Measured], provenance)
    };

    assert_eq!(
        sources(&rerank(Some(&before), &provenance).unwrap()),
        [old, lead].map(|doc| doc.evidence.source)
    );
    assert_eq!(
        rerank(Some(&corrected), &provenance).unwrap(),
        search(&query(), Some(&corrected), &documents, None).unwrap()
    );
    provenance.insert(key(current), vec![Measured]);
    let result = rerank(Some(&corrected), &provenance).unwrap();
    assert_eq!(
        sources(&result),
        [current, lead].map(|doc| doc.evidence.source)
    );
    let Candidates::ForReview(hits) = result.candidates else {
        panic!("候補なし");
    };
    assert_eq!(hits[0].evidence, &current.evidence);
    assert_eq!(hits[0].original, current.original.as_str());
    assert!(
        hits[0]
            .original
            .contains("減少していない。祝日分は未取得。")
    );
    assert_eq!(
        sources(&rerank(Some(&withdrawn), &provenance).unwrap()),
        [lead.evidence.source]
    );
    assert_eq!(rerank(None, &provenance), Err(SearchError::Denied));
}

#[test]
fn preference_respects_exclusion_deduplication_and_search_errors() {
    use Provenance::Primary;

    let original = document(1, 1, "電話受付の台帳。");
    let mut reprint = document(2, 1, "電話受付が減少したという転載。");
    reprint.kind = Kind::Reprint;
    let mut hypothesis = document(3, 1, "電話受付が減少したという仮説。");
    hypothesis.kind = Kind::Hypothesis;
    let excluded = document(4, 1, "練習用。電話受付が減少した。");
    let documents = [original.clone(), reprint, hypothesis, excluded, original];
    let all = access(&documents.iter().collect::<Vec<_>>());
    let provenance = documents
        .iter()
        .map(|doc| (key(doc), vec![Primary]))
        .collect();
    let rerank = |query: &Query| {
        search_with_preference(query, Some(&all), &documents, None, &[Primary], &provenance)
    };
    assert_eq!(
        sources(&rerank(&query()).unwrap()),
        [documents[0].evidence.source]
    );
    let mut no_match = query();
    no_match.terms = vec![text("夜間受付")];
    assert_eq!(rerank(&no_match).unwrap().candidates, Candidates::Hold);
    no_match.terms.clear();
    assert_eq!(rerank(&no_match), Err(SearchError::MissingTerms));

    let mut conflicting = documents.clone();
    conflicting[4].original = text("電話受付の台帳に別の内容がある。");
    assert_eq!(
        search_with_preference(
            &query(),
            Some(&all),
            &conflicting,
            None,
            &[Primary],
            &provenance,
        ),
        Err(SearchError::ConflictingSource)
    );
}
