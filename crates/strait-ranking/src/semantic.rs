use std::collections::HashMap;
use strait_contract::{SourceRef, Text, WorkScope};

use crate::Document;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Model {
    pub name: Text,
    pub version: Text,
    pub dimensions: usize,
}

#[derive(Clone)]
pub struct Embedding {
    pub model: Model,
    pub values: Vec<f32>,
}

pub struct Vectors {
    pub query: Embedding,
    pub sources: HashMap<(WorkScope, SourceRef), Embedding>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum FullTextReason {
    Stopped,
    InvalidQueryVector,
    NoCompatibleVector,
}

#[derive(Debug, PartialEq, Eq)]
pub enum SearchMode {
    FullTextOnly(FullTextReason),
    Hybrid {
        model: Model,
        compared: usize,
        skipped: usize,
    },
}

impl Embedding {
    // f32 の乗算前に拡張し、極端な大きさの有限値も扱う。
    fn norm(&self) -> Option<f64> {
        if self.values.len() != self.model.dimensions {
            return None;
        }
        let length = dot(self, self).sqrt();
        (length.is_finite() && length > 0.0).then_some(length)
    }
}

fn dot(a: &Embedding, b: &Embedding) -> f64 {
    a.values
        .iter()
        .zip(&b.values)
        .map(|(&x, &y)| f64::from(x) * f64::from(y))
        .sum()
}

/// 仕事と出典版を合わせ、検索条件を満たした原文のベクトルだけを比較する。
/// 距離が1以上の場合も、比較できた原文のコサイン距離を返す。
pub(super) fn compare(
    docs: &[&Document],
    vectors: Option<&Vectors>,
) -> (SearchMode, Vec<(usize, f64)>) {
    let only = |reason| (SearchMode::FullTextOnly(reason), Vec::new());
    let Some(vectors) = vectors else {
        return only(FullTextReason::Stopped);
    };
    let query = &vectors.query;
    let Some(norm) = query.norm() else {
        return only(FullTextReason::InvalidQueryVector);
    };
    let mut comparisons = Vec::new();
    for (index, doc) in docs.iter().enumerate() {
        let key = (doc.scope, doc.evidence.source);
        let Some(vector) = vectors.sources.get(&key).filter(|v| v.model == query.model) else {
            continue;
        };
        let Some(length) = vector.norm() else {
            continue;
        };
        let cosine = dot(query, vector) / (norm * length);
        // ほぼ直交する組も SQL と同じく、倍精度の距離で境界と同点を判定する。
        comparisons.push((index, 1.0 - cosine.clamp(-1.0, 1.0)));
    }
    let compared = comparisons.len();
    if compared == 0 {
        return only(FullTextReason::NoCompatibleVector);
    }
    let mode = SearchMode::Hybrid {
        model: query.model.clone(),
        compared,
        skipped: docs.len() - compared,
    };
    (mode, comparisons)
}
