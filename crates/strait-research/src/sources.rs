//! 認可済みの Local が、同じ依頼の検索から保存原文へ戻るための記録。
use std::{collections::HashMap, ops::Range};

use strait_contract::{Evidence, Request, SourceRef};
use strait_ranking::rerank::{Provenance, SourceProvenance, search_with_preference};
use strait_ranking::{Access, Candidates, Document, Kind, Query, Vectors};

use crate::{Check, Interrupted, Pending};

struct Located {
    evidence: Evidence,
    body: String,
    spans: Vec<Range<usize>>,
}

/// 一つの実行に限って使う。許可の取得と失効時の破棄は呼出側の責務。
pub struct SearchTrail {
    request: Request,
    preferred: Vec<Provenance>,
    preferred_sources: SourceProvenance,
    located: HashMap<SourceRef, Located>,
}

/// 一致箇所だけでなく、前後の文脈を含む保存原文を参照できる。
pub struct Original<'a> {
    pub document: &'a Document,
    pub spans: &'a [Range<usize>],
}

impl SearchTrail {
    pub fn new(request: &Request) -> Result<Self, Interrupted> {
        Self::with_preference(request, &[], SourceProvenance::new())
    }

    /// 信頼する呼出側が照合した出典版の由来と、先に読む由来を実行に固定する。
    pub fn with_preference(
        request: &Request,
        preferred: &[Provenance],
        mut provenance: SourceProvenance,
    ) -> Result<Self, Interrupted> {
        if !matches!(request, Request::RequestResearch { .. }) {
            return Err(Interrupted);
        }
        let scope = request.scope();
        // 検索と原文確認の両方で使う優先対象を、仕事と出典版で固定する。
        provenance.retain(|(work, _), labels| {
            *work == scope && labels.iter().any(|label| preferred.contains(label))
        });
        Ok(Self {
            request: request.clone(),
            preferred: preferred.to_vec(),
            preferred_sources: provenance,
            located: HashMap::new(),
        })
    }

    /// 現在の許可と未確認版の共通範囲で順位を計算する。
    pub fn locate(
        &mut self,
        request: &Request,
        pending: &Pending,
        query: &Query,
        current: &Access,
        documents: &[Document],
        vectors: Option<&Vectors>,
    ) -> Result<Vec<SourceRef>, Interrupted> {
        let Request::RequestResearch { target, .. } = request else {
            return Err(Interrupted);
        };
        if request != &self.request
            || pending.check != Check::Search
            || query.scope != request.scope()
            || query.region.as_ref() != Some(&target.region)
        {
            return Err(Interrupted);
        }
        // 上位の確認済み資料で、次に調べる原文が押し出されないようにする。
        let remaining = Access {
            scope: current.scope,
            current: pending
                .versions
                .iter()
                .filter(|v| current.current.get(&v.source_id) == Some(&v.revision))
                .map(|v| (v.source_id, v.revision))
                .collect(),
        };
        let result = search_with_preference(
            query,
            Some(&remaining),
            documents,
            vectors,
            &self.preferred,
            &self.preferred_sources,
        )
        .map_err(|_| Interrupted)?;
        let Candidates::ForReview(hits) = result.candidates else {
            return Ok(Vec::new());
        };
        if hits.iter().any(|hit| {
            self.located
                .get(&hit.evidence.source)
                .is_some_and(|first| first.evidence != *hit.evidence || first.body != hit.original)
        }) {
            return Err(Interrupted);
        }
        let mut found = Vec::new();
        for hit in hits {
            let source = hit.evidence.source;
            // 受領済みの版は pending に含まれない。中断した検索の位置は再試行で更新する。
            self.located.insert(
                source,
                Located {
                    evidence: hit.evidence.clone(),
                    body: hit.original.to_owned(),
                    spans: hit.spans,
                },
            );
            found.push(source);
        }
        Ok(found)
    }

    /// 訂正後も保存版の利用が許されている場合に限り、検索当時の出典と全文を照合する。
    pub fn originals<'a>(
        &'a self,
        request: &Request,
        pending: &Pending,
        readable: &[SourceRef],
        archive: &'a [Document],
    ) -> Result<Vec<Original<'a>>, Interrupted> {
        let Request::RequestResearch { target, .. } = request else {
            return Err(Interrupted);
        };
        if request != &self.request
            || pending.check != Check::Original
            || !pending.versions.iter().all(|v| readable.contains(v))
        {
            return Err(Interrupted);
        }
        let scope = request.scope();
        let mut verified = Vec::new();
        for source in &pending.versions {
            let Some(hit) = self.located.get(source) else {
                continue;
            };
            let mut matching = archive
                .iter()
                .filter(|doc| doc.scope == scope && doc.evidence.source == *source);
            let Some(document) = matching.next() else {
                continue;
            };
            // 同じ版に異なる内容があれば、保存順で正本を決めない。
            if document.kind == Kind::Original
                && document.region == target.region
                && document.evidence == hit.evidence
                && document.original.as_str() == hit.body
                && matching.all(|other| other == document)
            {
                verified.push(Original {
                    document,
                    spans: &hit.spans,
                });
            }
        }
        if !self.preferred_sources.is_empty() {
            verified.sort_by_key(|entry| {
                !self
                    .preferred_sources
                    .contains_key(&(scope, entry.document.evidence.source))
            });
        }
        Ok(verified)
    }
}
