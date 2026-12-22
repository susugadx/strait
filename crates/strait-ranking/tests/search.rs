use strait_contract::{Evidence, Id, Purpose, SourceRef, Text, WorkScope};
use strait_ranking::{
    Access, Candidates, Document, Embedding, FullTextReason, Hit, Kind, Model, Query, SearchError,
    SearchMode, SearchResult, Vectors, search,
};

fn id(n: usize) -> Id {
    format!("00000000-0000-0000-0000-{n:012}")
        .try_into()
        .unwrap()
}

fn text(s: &str) -> Text {
    s.to_owned().try_into().unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: id(1),
        work_id: id(2),
        purpose: Purpose::ClientOperations,
    }
}

fn query() -> Query {
    Query {
        scope: scope(),
        terms: vec![text("受付"), text("減少")],
        region: Some(text("北区")),
        exclude: vec![text("練習用")],
    }
}

fn document(n: usize, body: &str) -> Document {
    Document {
        scope: scope(),
        region: text("北区"),
        kind: Kind::Original,
        original: text(body),
        evidence: Evidence {
            source: SourceRef {
                source_id: id(n),
                revision: 2.try_into().unwrap(),
            },
            acquired_at: "2026-06-02T09:00:00+09:00".to_owned().try_into().unwrap(),
            locator: text(&format!("架空資料第{n}号")),
            published_at: None,
            period: None,
            usage_terms: text("架空資料の比較用"),
        },
    }
}

fn access(docs: &[Document]) -> Access {
    let current = docs
        .iter()
        .map(|doc| {
            let source = doc.evidence.source;
            (source.source_id, source.revision)
        })
        .collect();
    Access {
        scope: scope(),
        current,
    }
}

fn vector(values: [f32; 2]) -> Embedding {
    Embedding {
        model: Model {
            name: text("架空"),
            version: text("1"),
            dimensions: 2,
        },
        values: values.to_vec(),
    }
}

fn vectors(rows: &[(&Document, [f32; 2])]) -> Vectors {
    Vectors {
        query: vector([1., 0.]),
        sources: rows
            .iter()
            .map(|(doc, values)| ((doc.scope, doc.evidence.source), vector(*values)))
            .collect(),
    }
}

fn hits<'a, 'b>(result: &'a SearchResult<'b>) -> &'a [Hit<'b>] {
    let Candidates::ForReview(hits) = &result.candidates else {
        panic!("候補なし")
    };
    hits
}

fn ids(result: &SearchResult) -> Vec<Id> {
    hits(result)
        .iter()
        .map(|hit| hit.evidence.source.source_id)
        .collect()
}

#[test]
fn distance_rounded_to_one_does_not_enter_semantic_ranks() {
    let docs = [
        document(110, "比較だけ。"),
        document(111, "受付。"),
        document(112, "窓口の相談件数。"),
    ];
    let allowed = access(&docs);
    let embeddings = vectors(&[
        (&docs[0], [1e-20, 1.]),
        (&docs[1], [1e-20, 1.]),
        (&docs[2], [1e-6, 1.]),
    ]);
    let result = search(&query(), Some(&allowed), &docs, Some(&embeddings)).unwrap();
    assert_eq!(ids(&result), [id(111), id(112)]);
    assert!(hits(&result)[0].semantic_compared);
    assert_eq!(hits(&result)[0].semantic_rank, None);
    assert_eq!(hits(&result)[1].semantic_rank, Some(1));
}

#[test]
fn japanese_recall_and_exact_context_on_the_same_documents() {
    let docs = [
        document(
            101,
            "先月分。受付は減少していない。ただし祝日は未集計。受付台帳より。",
        ),
        document(102, "窓口への相談件数は横ばい。"),
        document(103, "計測イベントは減少。"),
    ];
    let allowed = access(&docs);
    let embeddings = vectors(&[
        (&docs[0], [3., 4.]),
        (&docs[1], [1., 0.]),
        (&docs[2], [0., 1.]),
    ]);
    let lookup = |v| search(&query(), Some(&allowed), &docs, v).unwrap();
    let lexical = lookup(None);
    assert_eq!(
        lexical.mode,
        SearchMode::FullTextOnly(FullTextReason::Stopped)
    );
    assert_eq!(ids(&lexical), [id(101), id(103)]);
    let result = lookup(Some(&embeddings));
    assert_eq!(ids(&result), [id(101), id(102), id(103)]);
    let ranked = hits(&result);
    let first = &ranked[0];
    assert_eq!(
        (first.full_text_rank, first.semantic_rank),
        (Some(1), Some(2))
    );
    assert_eq!(first.score, 1.0 / 61.0 + 1.0 / 62.0);
    assert_eq!(first.evidence, &docs[0].evidence);
    assert_eq!(first.original, docs[0].original.as_str());
    let words: Vec<_> = first
        .spans
        .iter()
        .map(|r| &first.original[r.clone()])
        .collect();
    assert_eq!(words, ["受付", "減少", "受付"]);
    assert_eq!(&first.original[..first.spans[0].start], "先月分。");
    assert_eq!(
        &first.original[first.spans[1].end..],
        "していない。ただし祝日は未集計。受付台帳より。"
    );
    assert_eq!(
        (ranked[1].full_text_rank, ranked[1].semantic_rank),
        (None, Some(1))
    );
    assert_eq!(
        ranked[1].spans.as_slice(),
        &[0..docs[1].original.as_str().len()]
    );
    assert_eq!(
        (ranked[2].full_text_rank, ranked[2].semantic_rank),
        (Some(2), None)
    );
}

#[test]
fn swapping_the_only_comparable_source_changes_candidate_diagnostics() {
    let docs = [document(10, "受付の減少。"), document(11, "受付の記録。")];
    let allowed = access(&docs);
    let query = query();
    let first_only = vectors(&[(&docs[0], [0., 1.])]);
    let second_only = vectors(&[(&docs[1], [0., 1.])]);
    let run = |v: &Vectors| search(&query, Some(&allowed), &docs, Some(v)).unwrap();
    let first = run(&first_only);
    let second = run(&second_only);

    for (result, compared) in [(&first, [true, false]), (&second, [false, true])] {
        assert_eq!(result.scope, query.scope);
        assert_eq!(
            result.mode,
            SearchMode::Hybrid {
                model: first_only.query.model.clone(),
                compared: 1,
                skipped: 1,
            }
        );
        assert_eq!(ids(result), [id(10), id(11)]);
        for (i, hit) in hits(result).iter().enumerate() {
            let rank = i + 1;
            assert_eq!(hit.semantic_compared, compared[i]);
            assert_eq!(hit.full_text_rank, Some(rank));
            assert_eq!(hit.semantic_rank, None);
            assert_eq!(hit.score, 1.0 / (60.0 + rank as f64));
            assert_eq!(hit.evidence, &docs[i].evidence);
            assert_eq!(hit.original, docs[i].original.as_str());
        }
    }
    for (left, right) in hits(&first).iter().zip(hits(&second)) {
        assert_eq!(left.spans, right.spans);
    }
    assert_ne!(first, second);
}

#[test]
fn no_semantic_ranks_can_mean_no_comparisons_or_all_comparisons() {
    let docs = [document(10, "受付。"), document(11, "受付の記録。")];
    let allowed = access(&docs);
    let absent = vectors(&[]);
    let nonpositive = vectors(&[(&docs[0], [0., 1.]), (&docs[1], [-1., 0.])]);
    let run = |v: &Vectors| search(&query(), Some(&allowed), &docs, Some(v)).unwrap();
    let none = run(&absent);
    let all = run(&nonpositive);
    assert_eq!(
        none.mode,
        SearchMode::FullTextOnly(FullTextReason::NoCompatibleVector)
    );
    assert_eq!(
        all.mode,
        SearchMode::Hybrid {
            model: nonpositive.query.model.clone(),
            compared: 2,
            skipped: 0,
        }
    );
    for (result, compared) in [(&none, false), (&all, true)] {
        assert_eq!(ids(result), [id(10), id(11)]);
        for (i, hit) in hits(result).iter().enumerate() {
            assert_eq!(hit.semantic_compared, compared);
            assert_eq!(hit.semantic_rank, None);
            assert_eq!(hit.full_text_rank, Some(i + 1));
            assert_eq!(hit.score, 1.0 / (61.0 + i as f64));
        }
    }
}

#[test]
fn top_eight_and_ties_are_per_route_before_fusion() {
    let mut docs: Vec<_> = (10..20).rev().map(|n| document(n, "受付")).collect();
    let allowed = access(&docs);
    let embeddings = vectors(
        &docs
            .iter()
            .enumerate()
            .map(|(i, d)| (d, [1., i as f32]))
            .collect::<Vec<_>>(),
    );
    let run = |docs: &[Document]| {
        let result = search(&query(), Some(&allowed), docs, Some(&embeddings)).unwrap();
        for hit in hits(&result) {
            let n = (10..20)
                .find(|n| id(*n) == hit.evidence.source.source_id)
                .unwrap();
            assert_eq!(hit.full_text_rank, (n <= 17).then_some(n - 9));
            assert!(hit.semantic_compared);
            assert_eq!(hit.semantic_rank, (n >= 12).then_some(20 - n));
        }
        ids(&result)
    };
    let expected = [12, 17, 13, 16, 14, 15, 10, 19, 11, 18].map(id);
    assert_eq!(run(&docs), expected);
    docs.reverse();
    assert_eq!(run(&docs), expected);
}

#[test]
fn semantic_ties_use_source_order_at_the_cutoff() {
    let docs: Vec<_> = (10..=18)
        .rev()
        .map(|n| {
            let original = if n == 18 {
                "受付が減少。"
            } else {
                "受付。"
            };
            document(n, original)
        })
        .collect();
    let allowed = access(&docs);
    let embeddings = vectors(&docs.iter().map(|doc| (doc, [1., 0.])).collect::<Vec<_>>());
    let result = search(&query(), Some(&allowed), &docs, Some(&embeddings)).unwrap();
    assert_eq!(ids(&result), [10, 11, 12, 13, 14, 15, 16, 18, 17].map(id));
    for (i, hit) in hits(&result).iter().enumerate() {
        assert!(hit.semantic_compared);
        assert_eq!(
            hit.semantic_rank,
            match i {
                7 => None,
                8 => Some(8),
                _ => Some(i + 1),
            }
        );
    }
    let outside = &hits(&result)[7];
    assert_eq!(outside.full_text_rank, Some(1));
    assert_eq!(outside.score, 1.0 / 61.0);
}

#[test]
fn excluded_leaders_do_not_change_either_ranking_or_diagnostics() {
    let keep = document(10, "受付の記録。");
    let baseline = [keep.clone()];
    let mut docs = vec![keep];
    let mut allowed = access(&docs);
    let mut embeddings = vectors(&[(&docs[0], [1., 2.])]);
    let q = query();
    for n in 100..120 {
        let mut blocked = document(n, "受付は減少。");
        let source = blocked.evidence.source;
        if n % 10 != 0 {
            allowed.current.insert(source.source_id, source.revision);
        }
        match n % 10 {
            0 => (), // 未許可
            1 => blocked.scope.business_id = id(3),
            2 => blocked.scope.work_id = id(4),
            3 => blocked.scope.purpose = Purpose::Sales,
            4 => blocked.evidence.source.revision = 1.try_into().unwrap(),
            5 => blocked.region = text("北区西"),
            6 => blocked.original = text("受付の減少（練習用）"),
            7 => blocked.kind = Kind::Reprint,
            8 => blocked.kind = Kind::Hypothesis,
            _ => blocked.region = text("南区"),
        }
        embeddings
            .sources
            .insert((blocked.scope, blocked.evidence.source), vector([1., 0.]));
        docs.push(blocked.clone());
        blocked.original = text("別記録。受付が減少（練習用）");
        docs.push(blocked);
    }
    for route in [Some(&embeddings), None] {
        let expected = search(&q, Some(&allowed), &baseline, route).unwrap();
        assert_eq!(ids(&expected), [id(10)]);
        assert_eq!(search(&q, Some(&allowed), &docs, route).unwrap(), expected);
    }
}

#[test]
fn a_source_id_and_revision_are_not_enough_to_share_vectors_between_customers() {
    let own = document(10, "相談窓口。");
    let mut docs = vec![own.clone()];
    let allowed = access(&docs);
    let mut embeddings = vectors(&[]);
    for n in 100..110 {
        let mut other = document(10, "受付が減少。");
        other.scope.business_id = id(n);
        embeddings
            .sources
            .insert((other.scope, other.evidence.source), vector([1., 0.]));
        docs.push(other);
    }
    let run = |v: &Vectors| search(&query(), Some(&allowed), &docs, Some(v)).unwrap();
    assert_eq!(run(&embeddings).candidates, Candidates::Hold);
    embeddings
        .sources
        .insert((own.scope, own.evidence.source), vector([1., 2.]));
    let result = run(&embeddings);
    assert_eq!(ids(&result), [id(10)]);
    assert_eq!(hits(&result)[0].original, "相談窓口。");
    assert_eq!(hits(&result)[0].semantic_rank, Some(1));
}

#[test]
fn authorization_and_current_revision_are_read_again_even_with_cached_vectors() {
    let mut old = document(10, "受付が減少。");
    old.evidence.source.revision = 1.try_into().unwrap();
    let docs = [old, document(10, "相談は横ばい。")];
    let embeddings = vectors(&[(&docs[0], [1., 0.])]);
    let mut allowed = access(&docs[..1]);
    let run = |a: Option<&Access>| search(&query(), a, &docs, Some(&embeddings));
    assert_eq!(
        hits(&run(Some(&allowed)).unwrap())[0].evidence,
        &docs[0].evidence
    );
    allowed
        .current
        .insert(id(10), docs[1].evidence.source.revision);
    let corrected = run(Some(&allowed)).unwrap();
    assert_eq!(corrected.candidates, Candidates::Hold);
    assert_eq!(
        corrected.mode,
        SearchMode::FullTextOnly(FullTextReason::NoCompatibleVector)
    );
    let mut q = query();
    q.terms = vec![text("横ばい")];
    let found = search(&q, Some(&allowed), &docs, None).unwrap();
    assert_eq!(hits(&found)[0].evidence, &docs[1].evidence);
    allowed.current.clear();
    assert_eq!(
        search(&q, Some(&allowed), &docs, None).unwrap().candidates,
        Candidates::Hold
    );
    assert_eq!(run(Some(&allowed)).unwrap().candidates, Candidates::Hold);
    allowed.scope.work_id = id(9);
    assert_eq!(run(Some(&allowed)), Err(SearchError::Denied));
    assert_eq!(run(None), Err(SearchError::Denied));
}

#[test]
fn repeated_mentions_and_reprints_do_not_add_votes_and_conflicts_fail_closed() {
    let original = document(10, "受付。受付。");
    let mut copy = document(11, "受付。受付。");
    copy.kind = Kind::Reprint;
    let mut hypothesis = document(12, "受付が減少したのかもしれない。");
    hypothesis.kind = Kind::Hypothesis;
    let mut docs = vec![
        original.clone(),
        copy,
        hypothesis,
        original,
        document(13, "受付が減少。"),
    ];
    let allowed = access(&docs);
    let mut q = query();
    q.terms.push(text("受付"));
    let result = search(&q, Some(&allowed), &docs, None).unwrap();
    assert_eq!(ids(&result), [id(13), id(10)]);
    assert_eq!(hits(&result)[1].score, 1.0 / 62.0);
    assert_eq!(
        search(&q, Some(&allowed), &docs[1..3], None)
            .unwrap()
            .candidates,
        Candidates::Hold
    );
    docs[3].original = text("訂正した原文。");
    assert_eq!(
        search(&q, Some(&allowed), &docs, None),
        Err(SearchError::ConflictingSource)
    );
    docs[3].region = text("南区");
    assert_eq!(
        ids(&search(&q, Some(&allowed), &docs, None).unwrap()),
        [id(13), id(10)]
    );
    q.terms.clear();
    assert_eq!(
        search(&q, Some(&allowed), &docs, None),
        Err(SearchError::MissingTerms)
    );
}

#[test]
fn incompatible_or_invalid_vectors_never_replace_lexical_matches() {
    let docs = [document(10, "受付。"), document(11, "相談窓口。")];
    let allowed = access(&docs);
    let mut embeddings = vectors(&[(&docs[0], [1., 0.]), (&docs[1], [1., 1.])]);
    let key = (scope(), docs[0].evidence.source);
    for i in 0..8 {
        let mut bad = vector([1., 0.]);
        match i {
            0 => bad.model.name = text("別モデル"),
            1 => bad.model.version = text("2"),
            2 => bad.model.dimensions = 3,
            3 => bad.values.push(1.),
            4 => bad.values.truncate(1),
            5 => bad.values = vec![0., 0.],
            6 => bad.values[0] = f32::NAN,
            _ => bad.values[0] = f32::INFINITY,
        }
        embeddings.sources.insert(key, bad);
        let result = search(&query(), Some(&allowed), &docs, Some(&embeddings)).unwrap();
        assert_eq!(
            result.mode,
            SearchMode::Hybrid {
                model: embeddings.query.model.clone(),
                compared: 1,
                skipped: 1
            }
        );
        assert_eq!(ids(&result), [id(10), id(11)]);
        assert!(!hits(&result)[0].semantic_compared);
        assert!(hits(&result)[1].semantic_compared);
        assert_eq!(hits(&result)[0].semantic_rank, None);
    }
    embeddings.query.values = vec![0., 0.];
    let only = search(&query(), Some(&allowed), &docs, Some(&embeddings)).unwrap();
    assert_eq!(
        only.mode,
        SearchMode::FullTextOnly(FullTextReason::InvalidQueryVector)
    );
    assert_eq!(ids(&only), [id(10)]);
    assert!(!hits(&only)[0].semantic_compared);
}
