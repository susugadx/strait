//! 認可済みの仕事の短い原文を検索する。認証・許可の取得は呼出側で毎回行う。

use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    ops::Range,
};
use strait_contract::{Evidence, Id, Revision, SourceRef, Text, WorkScope};

pub mod rerank;
mod semantic;
pub use semantic::{Embedding, FullTextReason, Model, SearchMode, Vectors};

// 架空資料の比較条件。先行試験の値に合わせる。
const DEPTH: usize = 8;
const RRF_K: f64 = 60.0;

/// 信頼できる読取処理が渡す現在の許可。撤回・削除済み資料を含めない。
pub struct Access {
    pub scope: WorkScope,
    pub current: HashMap<Id, Revision>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Kind {
    Original,
    Reprint,
    Hypothesis,
}

/// 取込時に由来を判定した短い資料。抜粋ごとに分割せず、版ごとに原文全体を渡す。
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Document {
    pub scope: WorkScope,
    pub evidence: Evidence,
    pub region: Text,
    pub kind: Kind,
    pub original: Text,
}

pub struct Query {
    pub scope: WorkScope,
    pub terms: Vec<Text>,
    pub region: Option<Text>,
    pub exclude: Vec<Text>,
}

#[derive(Debug, PartialEq)]
pub struct Hit<'a> {
    pub evidence: &'a Evidence,
    pub original: &'a str,
    /// UTF-8 バイト位置の半開区間。意味だけで一致した場合は原文全体。
    pub spans: Vec<Range<usize>>,
    pub full_text_rank: Option<usize>,
    /// この候補のベクトルを比較できたか。順位が付かない場合も比較済みなら true。
    pub semantic_compared: bool,
    pub semantic_rank: Option<usize>,
    pub score: f64,
}

#[derive(Debug, PartialEq)]
pub struct SearchResult<'a> {
    pub scope: WorkScope,
    pub mode: SearchMode,
    pub candidates: Candidates<'a>,
}

#[derive(Debug, PartialEq)]
pub enum Candidates<'a> {
    Hold,
    /// 主張と根拠の対応は未判定。
    ForReview(Vec<Hit<'a>>),
}

#[derive(Debug, PartialEq, Eq)]
pub enum SearchError {
    Denied,
    MissingTerms,
    ConflictingSource,
}

// 許可外の行は重複・矛盾の判定にも使わない。出典 ID 順を同点時の共通順にする。
fn eligible<'a>(
    query: &Query,
    access: &Access,
    documents: &'a [Document],
) -> Result<Vec<&'a Document>, SearchError> {
    let mut selected = BTreeMap::new();
    for doc in documents {
        let SourceRef {
            source_id,
            revision,
        } = doc.evidence.source;
        if doc.scope != query.scope
            || access.current.get(&source_id) != Some(&revision)
            || doc.kind != Kind::Original
            || query.region.as_ref().is_some_and(|r| r != &doc.region)
            || query
                .exclude
                .iter()
                .any(|word| doc.original.as_str().contains(word.as_str()))
        {
            continue;
        }
        if selected
            .insert(String::from(source_id), doc)
            .is_some_and(|previous| previous != doc)
        {
            return Err(SearchError::ConflictingSource);
        }
    }
    Ok(selected.into_values().collect())
}

fn keyword_matches(text: &str, terms: &BTreeSet<&str>) -> (usize, Vec<Range<usize>>) {
    let mut spans = Vec::new();
    let mut matched = 0;
    for term in terms {
        let before = spans.len();
        for (start, word) in text.match_indices(term) {
            spans.push(start..start + word.len());
        }
        matched += usize::from(spans.len() > before);
    }
    spans.sort_by_key(|span| span.start);
    if spans.is_empty() {
        spans.push(0..text.len());
    }
    (matched, spans)
}

fn ranks(mut scores: Vec<(usize, f64)>) -> impl Iterator<Item = (usize, usize)> {
    scores.sort_by(|(_, left), (_, right)| right.total_cmp(left));
    scores
        .into_iter()
        .take(DEPTH)
        .enumerate()
        .map(|(i, (index, _))| (index, i + 1))
}

/// 同じ絞り込み結果から両順位を計算し、出典ごとに各経路から最大一票を足す。
pub fn search<'a>(
    query: &Query,
    access: Option<&Access>,
    documents: &'a [Document],
    vectors: Option<&Vectors>,
) -> Result<SearchResult<'a>, SearchError> {
    let access = access
        .filter(|a| a.scope == query.scope)
        .ok_or(SearchError::Denied)?;
    let terms: BTreeSet<_> = query.terms.iter().map(Text::as_str).collect();
    if terms.is_empty() {
        return Err(SearchError::MissingTerms);
    }
    let docs = eligible(query, access, documents)?;
    let mut hits = Vec::new();
    let mut lexical = Vec::new();
    for (index, doc) in docs.iter().enumerate() {
        let original = doc.original.as_str();
        let (count, spans) = keyword_matches(original, &terms);
        if count > 0 {
            lexical.push((index, count as f64));
        }
        hits.push(Hit {
            evidence: &doc.evidence,
            original,
            spans,
            full_text_rank: None,
            semantic_compared: false,
            semantic_rank: None,
            score: 0.0,
        });
    }
    let (mode, mut semantic) = semantic::compare(&docs, vectors);
    for &(index, _) in &semantic {
        hits[index].semantic_compared = true;
    }
    // ranks は大きい値を先に並べるため、採用した距離の符号を反転する。
    semantic.retain(|&(_, distance)| distance < 1.0);
    for (_, distance) in &mut semantic {
        *distance = -*distance;
    }
    for (index, rank) in ranks(lexical) {
        hits[index].full_text_rank = Some(rank);
    }
    for (index, rank) in ranks(semantic) {
        hits[index].semantic_rank = Some(rank);
    }
    hits.retain_mut(|hit| {
        hit.score = [hit.full_text_rank, hit.semantic_rank]
            .into_iter()
            .flatten()
            .map(|rank| 1.0 / (RRF_K + rank as f64))
            .sum();
        hit.score > 0.0
    });
    hits.sort_by(|left, right| right.score.total_cmp(&left.score));
    let candidates = if hits.is_empty() {
        Candidates::Hold
    } else {
        Candidates::ForReview(hits)
    };
    Ok(SearchResult {
        scope: query.scope,
        mode,
        candidates,
    })
}
