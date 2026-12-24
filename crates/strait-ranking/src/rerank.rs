//! 現在の許可で検索した候補を、問いで指定した由来で並べ直す。

use std::collections::HashMap;

use strait_contract::{SourceRef, WorkScope};

use crate::{Access, Candidates, Document, Query, SearchError, SearchResult, Vectors, search};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Provenance {
    Measured,
    Primary,
    Official,
}

/// 信頼する呼出側が仕事と出典版を照合して付けた分類。1つの版に複数の由来を指定できる。
pub type SourceProvenance = HashMap<(WorkScope, SourceRef), Vec<Provenance>>;

/// その時点の許可を渡して毎回検索し、指定した由来がある候補を先に置く。
/// 同じ優先度では検索順を保つ。由来は本文から推定せず、候補の追加や根拠の充足判定にも使わない。
pub fn search_with_preference<'a>(
    query: &Query,
    access: Option<&Access>,
    documents: &'a [Document],
    vectors: Option<&Vectors>,
    preferred: &[Provenance],
    provenance: &SourceProvenance,
) -> Result<SearchResult<'a>, SearchError> {
    let mut result = search(query, access, documents, vectors)?;
    let scope = result.scope;
    if !preferred.is_empty()
        && let Candidates::ForReview(hits) = &mut result.candidates
    {
        hits.sort_by_key(|hit| {
            let matches = provenance
                .get(&(scope, hit.evidence.source))
                .is_some_and(|labels| labels.iter().any(|label| preferred.contains(label)));
            !matches
        });
    }
    Ok(result)
}
