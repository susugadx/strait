use std::time::{Duration, Instant};

use strait_contract::{Evidence, Id, Period, Purpose, SourceRef, Text, WorkScope};
use strait_ranking::rerank::{
    Provenance::{self, Measured, Official, Primary},
    SourceProvenance, search_with_preference,
};
use strait_ranking::{
    Access, Candidates, Document, Embedding, Kind, Model, Query, SearchResult, Vectors, search,
};

type Key = (usize, i32);

const OLD_MONTHLY: Key = (1, 1);
const MONTHLY: Key = (1, 2);
const DESK: Key = (2, 1);
const CLICKS: Key = (3, 1);
const PRACTICE: Key = (4, 1);
const GUIDE: Key = (5, 1);
const OTHER_CUSTOMER: Key = (6, 1);

const BEFORE: &[Key] = &[OLD_MONTHLY, DESK, CLICKS, PRACTICE, GUIDE];
const CORRECTED: &[Key] = &[MONTHLY, DESK, CLICKS, PRACTICE, GUIDE];
const WITHDRAWN: &[Key] = &[DESK, CLICKS, PRACTICE, GUIDE];
const MONTHLY_TERMS: &[&str] = &["電話予約", "前月比"];

struct Case {
    name: &'static str,
    permitted: &'static [Key],
    terms: &'static [&'static str],
    direction: [f32; 2],
    required: &'static [Key],
    missing_top_two: [&'static [Key]; 2],
    reranked_missing_top_two: &'static [Key],
    preferred: &'static [Provenance],
    expected_order: [&'static [Key]; 3],
}

const CASES: &[Case] = &[
    Case {
        name: "訂正前",
        expected_order: [
            &[OLD_MONTHLY, CLICKS],
            &[OLD_MONTHLY, DESK, CLICKS],
            &[DESK, OLD_MONTHLY, CLICKS],
        ],
        permitted: BEFORE,
        terms: MONTHLY_TERMS,
        direction: [1., 0.],
        required: &[OLD_MONTHLY, DESK],
        missing_top_two: [&[DESK], &[]],
        reranked_missing_top_two: &[],
        preferred: &[Primary],
    },
    Case {
        name: "訂正後",
        expected_order: [
            &[MONTHLY, CLICKS],
            &[MONTHLY, DESK, CLICKS],
            &[DESK, MONTHLY, CLICKS],
        ],
        permitted: CORRECTED,
        terms: MONTHLY_TERMS,
        direction: [1., 0.],
        required: &[MONTHLY, DESK],
        missing_top_two: [&[DESK], &[]],
        reranked_missing_top_two: &[],
        preferred: &[Primary],
    },
    Case {
        name: "祝日",
        expected_order: [
            &[MONTHLY, CLICKS],
            &[MONTHLY, DESK, CLICKS],
            &[MONTHLY, DESK, CLICKS],
        ],
        permitted: CORRECTED,
        terms: &["祝日", "電話予約"],
        direction: [1., 0.],
        required: &[],
        missing_top_two: [&[], &[]],
        reranked_missing_top_two: &[],
        preferred: &[Measured],
    },
    Case {
        name: "月報撤回",
        expected_order: [&[CLICKS], &[DESK, CLICKS], &[DESK, CLICKS]],
        permitted: WITHDRAWN,
        terms: MONTHLY_TERMS,
        direction: [1., 0.],
        required: &[],
        missing_top_two: [&[], &[]],
        reranked_missing_top_two: &[],
        preferred: &[Primary],
    },
    Case {
        name: "夜間",
        expected_order: [&[], &[], &[]],
        permitted: CORRECTED,
        terms: &["夜間受付", "経路別内訳"],
        direction: [0., -1.],
        required: &[],
        missing_top_two: [&[], &[]],
        reranked_missing_top_two: &[],
        preferred: &[Measured],
    },
];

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
        business_id: id(11),
        work_id: id(12),
        purpose: Purpose::ClientOperations,
    }
}

fn source((number, revision): Key) -> SourceRef {
    SourceRef {
        source_id: id(number),
        revision: revision.try_into().unwrap(),
    }
}

fn corpus() -> [(Document, [f32; 2]); 7] {
    let period = Period::new(
        "2026-04-01T00:00:00+09:00".to_owned().try_into().unwrap(),
        "2026-05-01T00:00:00+09:00".to_owned().try_into().unwrap(),
        "+09:00".to_owned().try_into().unwrap(),
    )
    .unwrap();
    [
        (
            OLD_MONTHLY,
            "4月の電話予約は前月比8件減。旧集計。",
            [1., 0.],
        ),
        (
            MONTHLY,
            "4月の電話予約は前月比で減っていない。祝日分は未集計。",
            [2., 1.],
        ),
        (
            DESK,
            "4月、電話での申込みは前月と同数。平日の窓口台帳。",
            [1., 0.],
        ),
        (CLICKS, "電話予約フォームのクリック数は減った。", [0., 1.]),
        (PRACTICE, "練習用。4月の電話予約は前月比で減少。", [1., 0.]),
        (GUIDE, "日曜の案内を更新。予約実績の記録はない。", [0., 1.]),
        (OTHER_CUSTOMER, "祝日の電話予約は半減した。", [1., 0.]),
    ]
    .map(|(key, body, vector)| {
        let mut doc_scope = scope();
        if key == OTHER_CUSTOMER {
            doc_scope.business_id = id(21);
        }
        let acquired_day = if key == MONTHLY { "03" } else { "02" };
        (
            Document {
                scope: doc_scope,
                evidence: Evidence {
                    source: source(key),
                    acquired_at: format!("2026-05-{acquired_day}T09:00:00+09:00")
                        .try_into()
                        .unwrap(),
                    locator: text(&format!("架空資料{}", key.0)),
                    published_at: None,
                    period: Some(period),
                    usage_terms: text("架空資料の比較用"),
                },
                region: text("北区"),
                kind: Kind::Original,
                original: text(body),
            },
            vector,
        )
    })
}

fn embedding(values: [f32; 2]) -> Embedding {
    Embedding {
        model: Model {
            name: text("固定ベクトル"),
            version: text("1"),
            dimensions: 2,
        },
        values: values.to_vec(),
    }
}

fn timed<T>(read: impl FnOnce() -> T) -> (T, Duration) {
    let start = Instant::now();
    let value = read();
    (value, start.elapsed())
}

fn version_labels(keys: impl IntoIterator<Item = Key>) -> String {
    keys.into_iter()
        .map(|(number, revision)| format!("{number}v{revision}"))
        .collect::<Vec<_>>()
        .join(", ")
}

fn report(
    case: &Case,
    route: &str,
    candidates: &[(Key, &str)],
    limit: usize,
    elapsed: Duration,
) -> Vec<Key> {
    let inspected = &candidates[..limit.min(candidates.len())];
    let missing: Vec<_> = case
        .required
        .iter()
        .copied()
        .filter(|key| !inspected.iter().any(|(found, _)| found == key))
        .collect();
    let extra: Vec<_> = inspected
        .iter()
        .map(|&(key, _)| key)
        .filter(|key| !case.required.contains(key))
        .collect();
    let chars: usize = inspected.iter().map(|(_, body)| body.chars().count()).sum();
    println!(
        "{} / {route} | 正解={} | 候補順={} | 読取={}件 {chars}文字 | 漏れ={}件 [{}] | 余分={}件 [{}] | 処理={} ns",
        case.name,
        version_labels(case.required.iter().copied()),
        version_labels(candidates.iter().map(|&(key, _)| key)),
        inspected.len(),
        missing.len(),
        version_labels(missing.iter().copied()),
        extra.len(),
        version_labels(extra),
        elapsed.as_nanos(),
    );
    missing
}

fn assert_same_candidates(before: &SearchResult<'_>, after: &SearchResult<'_>, case: &Case) {
    assert_eq!(before.scope, after.scope, "{}", case.name);
    assert_eq!(before.mode, after.mode, "{}", case.name);
    match (&before.candidates, &after.candidates) {
        (Candidates::Hold, Candidates::Hold) => {}
        (Candidates::ForReview(before), Candidates::ForReview(after)) => {
            assert_eq!(before.len(), after.len(), "{}", case.name);
            for hit in before {
                assert!(
                    after.contains(hit),
                    "{} / 内容を維持していない出典 {:?}",
                    case.name,
                    hit.evidence.source,
                );
            }
        }
        _ => panic!("{} / 再順位付けで候補の有無が変わった", case.name),
    }
}

#[test]
fn compare_japanese_citation_coverage_with_direct_reading() {
    let (documents, directions): (Vec<_>, Vec<_>) = corpus().into_iter().unzip();
    // 原文の来歴を固定する。採点キーも、各問いで正解とする出典の一覧も参照しない。
    let provenance = SourceProvenance::from([
        ((scope(), source(OLD_MONTHLY)), vec![Measured]),
        ((scope(), source(MONTHLY)), vec![Measured]),
        ((scope(), source(DESK)), vec![Primary, Measured]),
        ((scope(), source(CLICKS)), vec![Measured]),
        ((scope(), source(GUIDE)), vec![Official]),
    ]);
    for case in CASES {
        // 直接読む原文の一覧を先に固定し、検索にも同じ版の許可を渡す。
        let direct: Vec<_> = case
            .permitted
            .iter()
            .map(|&key| {
                let doc = documents
                    .iter()
                    .find(|doc| doc.evidence.source == source(key))
                    .unwrap();
                assert_eq!(doc.scope, scope(), "{}", case.name);
                (key, doc)
            })
            .collect();
        let access = Access {
            scope: scope(),
            current: direct
                .iter()
                .map(|(_, doc)| (doc.evidence.source.source_id, doc.evidence.source.revision))
                .collect(),
        };
        // 順位を付けない直接参照でも、検索と同じ除外語を適用する。
        const EXCLUDED: &str = "練習用";
        let (read, direct_elapsed) = timed(|| {
            direct
                .iter()
                .filter(|(_, doc)| !doc.original.as_str().contains(EXCLUDED))
                .map(|(key, doc)| (*key, doc.original.as_str()))
                .collect::<Vec<_>>()
        });
        assert!(
            !read.iter().any(|(key, _)| *key == PRACTICE)
                && report(case, "直接参照", &read, read.len(), direct_elapsed).is_empty(),
            "{}",
            case.name
        );

        let query = Query {
            scope: scope(),
            terms: case.terms.iter().map(|term| text(term)).collect(),
            region: Some(text("北区")),
            exclude: vec![text(EXCLUDED)],
        };
        let vectors = Vectors {
            query: embedding(case.direction),
            sources: documents
                .iter()
                .zip(&directions)
                .map(|(doc, &values)| ((doc.scope, doc.evidence.source), embedding(values)))
                .collect(),
        };

        let (lexical, lexical_elapsed) =
            timed(|| search(&query, Some(&access), &documents, None).unwrap());
        let (hybrid, hybrid_elapsed) =
            timed(|| search(&query, Some(&access), &documents, Some(&vectors)).unwrap());
        let (preferred, preferred_elapsed) = timed(|| {
            search_with_preference(
                &query,
                Some(&access),
                &documents,
                Some(&vectors),
                case.preferred,
                &provenance,
            )
            .unwrap()
        });
        assert_same_candidates(&hybrid, &preferred, case);

        for (route, result, missing, elapsed, order) in [
            (
                "部分文字列",
                lexical,
                case.missing_top_two[0],
                lexical_elapsed,
                case.expected_order[0],
            ),
            (
                "ベクトル併用",
                hybrid,
                case.missing_top_two[1],
                hybrid_elapsed,
                case.expected_order[1],
            ),
            (
                "再順位付け",
                preferred,
                case.reranked_missing_top_two,
                preferred_elapsed,
                case.expected_order[2],
            ),
        ] {
            let ranked: Vec<_> = match result.candidates {
                Candidates::Hold => vec![],
                Candidates::ForReview(hits) => {
                    assert!(!hits.is_empty(), "{} / {route}", case.name);
                    hits.into_iter()
                        .map(|hit| {
                            let (key, doc) = direct
                                .iter()
                                .find(|(_, doc)| doc.evidence.source == hit.evidence.source)
                                .unwrap_or_else(|| panic!("{} / {route} に許可外の版", case.name));
                            assert_ne!(*key, PRACTICE, "{} / {route}", case.name);
                            assert_eq!(hit.evidence, &doc.evidence);
                            assert_eq!(hit.original, doc.original.as_str());
                            assert!(!hit.spans.is_empty());
                            for span in hit.spans {
                                assert!(
                                    hit.original.get(span).is_some_and(|part| !part.is_empty())
                                );
                            }
                            (*key, hit.original)
                        })
                        .collect()
                }
            };
            assert_eq!(
                ranked.iter().map(|(key, _)| *key).collect::<Vec<_>>(),
                order,
                "{} / {route} の候補順",
                case.name
            );
            assert_eq!(
                report(case, route, &ranked, 2, elapsed),
                missing,
                "{} / {route}",
                case.name
            );
        }
    }
}
