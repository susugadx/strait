//! 認可済みの Local が、同じ依頼の検索から保存原文へ戻るための記録。
pub mod contrast;

use std::{
    cell::Cell,
    collections::{HashMap, HashSet},
    ops::Range,
    sync::Arc,
};

use strait_contract::{Evidence, Id, Request, SourceRef, report::claims::Claim};
use strait_policy::{Denied, Session};
use strait_ranking::rerank::{Provenance, SourceProvenance, search_with_preference};
use strait_ranking::{Access, Candidates, Document, Kind, Query, Vectors};

use crate::{
    Check, Command, Interrupted, Local, Model, Pending, Receipt, Reply, Report, Run, Settings,
    State, Ticket,
    aggregate::{CountCheck, CountReport, CountSource, Publication},
    evidence::required,
    progress::{Frozen, SearchProgress, SearchResumeError},
};

struct Located {
    evidence: Evidence,
    body: String,
    spans: Vec<Range<usize>>,
    has_text_match: bool,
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

/// 保存版の抜粋。位置はすべて元の原文に対する UTF-8 バイトの半開区間。
#[derive(Debug)]
pub struct OriginalContext<'a> {
    pub evidence: &'a Evidence,
    pub text: &'a str,
    pub range: Range<usize>,
    pub matched: Range<usize>,
}

impl<'a> Original<'a> {
    fn context(
        &self,
        matched: Range<usize>,
        before: usize,
        after: usize,
    ) -> Option<OriginalContext<'a>> {
        if matched.is_empty() || !self.spans.contains(&matched) {
            return None;
        }
        let body = self.document.original.as_str();
        let start = body
            .get(..matched.start)?
            .char_indices()
            .rev()
            .take(before)
            .last()
            .map_or(matched.start, |(offset, _)| offset);
        let end = body
            .get(matched.end..)?
            .char_indices()
            .nth(after)
            .map_or(body.len(), |(offset, _)| matched.end + offset);
        let range = start..end;
        Some(OriginalContext {
            evidence: &self.document.evidence,
            text: body.get(range.clone())?,
            range,
            matched,
        })
    }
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

    /// 受領前に中断した検索の資料も、現在の許可を確認した受付版に限る。
    pub(super) fn within(&self, request: &Request, versions: &[SourceRef]) -> bool {
        let allowed: HashSet<_> = versions.iter().copied().collect();
        request == &self.request && self.located.keys().all(|v| allowed.contains(v))
    }

    /// どの版が確認済みかは実行の受領だけで決める。原文の照合はまだ行わない。
    pub(super) fn covers_searches(&self, receipts: &[Receipt]) -> bool {
        receipts
            .iter()
            .filter(|r| r.check == Check::Search)
            .flat_map(|r| &r.versions)
            .all(|v| self.located.contains_key(v))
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
            // 意味検索だけの全域と、原文全体が検索語に一致した場合を区別する。
            let has_text_match = hit.spans.as_slice() != [0..hit.original.len()]
                || query.terms.iter().any(|term| term.as_str() == hit.original);
            // 受領済みの版は pending に含まれない。中断した検索の位置は再試行で更新する。
            self.located.insert(
                source,
                Located {
                    evidence: hit.evidence.clone(),
                    body: hit.original.to_owned(),
                    spans: hit.spans,
                    has_text_match,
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

/// この検索命令に対する現在の検索条件と資料。受領は実行側で作る。
pub struct SearchIndex<'a> {
    pub query: Query,
    pub current: &'a Access,
    pub documents: &'a [Document],
    pub vectors: Option<&'a Vectors>,
}

pub trait SearchSource: Local {
    fn index(
        &mut self,
        request: &Request,
        pending: &Pending,
    ) -> Result<SearchIndex<'_>, Interrupted>;

    /// 現在参照できる保存資料。確認済みの原文を読み返すときにも照合する。
    fn archive(&self, request: &Request, pending: &Pending) -> Result<&[Document], Interrupted>;
}

/// 検索から原文確認まで、発行時に作った記録だけを使う。
pub struct SearchRun {
    run: Run,
    marker: Arc<()>,
    // 同じ接続で撤回を検出したら破棄する。この実行への再設定はできない。
    trail: Option<SearchTrail>,
}

/// 発行ごとの照合用の印。接続側が退避とは別に保管する。許可や排他は保証しない。
pub struct SearchMarker(Arc<()>);

/// 元の実行にだけ戻せる退避。通常の SearchProgress と交換できない。
pub struct PausedSearch {
    progress: SearchProgress,
    marker: Arc<()>,
}

pub enum HandoffError<T> {
    /// 現在の許可を確認できず、記録を破棄した。
    Unavailable,
    /// 応答待ちや照合不一致。元の実行または退避を保持する。
    Retained(Box<T>),
}

impl<T> HandoffError<T> {
    fn map_retained<U>(self, wrap: impl FnOnce(T) -> U) -> HandoffError<U> {
        match self {
            Self::Unavailable => HandoffError::Unavailable,
            Self::Retained(search) => HandoffError::Retained(Box::new(wrap(*search))),
        }
    }
}

impl SearchRun {
    pub fn issue(
        request: Request,
        versions: Vec<SourceRef>,
        settings: Settings,
        local: &impl SearchSource,
    ) -> Result<(Self, SearchMarker), Denied> {
        Self::issue_with_preference(
            request,
            versions,
            settings,
            local,
            &[],
            SourceProvenance::new(),
        )
    }

    /// 信頼する接続側が指定した由来の優先順を、退避・再開を通して保持する。
    pub fn issue_with_preference(
        request: Request,
        versions: Vec<SourceRef>,
        settings: Settings,
        local: &impl SearchSource,
        preferred: &[Provenance],
        provenance: SourceProvenance,
    ) -> Result<(Self, SearchMarker), Denied> {
        if !required(&request).contains(&Check::Search) {
            return Err(Denied);
        }
        let run = Run::issue(request, versions, settings, local)?;
        Self::from_run(run, preferred, provenance)
    }

    fn from_run(
        run: Run,
        preferred: &[Provenance],
        provenance: SourceProvenance,
    ) -> Result<(Self, SearchMarker), Denied> {
        let trail = SearchTrail::with_preference(&run.request, preferred, provenance)
            .map_err(|_| Denied)?;
        let marker = Arc::new(());
        Ok((
            Self {
                run,
                marker: Arc::clone(&marker),
                trail: Some(trail),
            },
            SearchMarker(marker),
        ))
    }

    /// Run 内で照合したその時点の撤回を記録する。後で許可を取り直して代用しない。
    fn connected<'a, L: SearchSource, T>(
        &'a mut self,
        local: &mut L,
        operation: impl FnOnce(&'a mut Run, &mut Connection<'_, L>) -> Result<T, Denied>,
    ) -> Result<T, Denied> {
        let mut connection = Connection {
            local,
            trail: self.trail.as_mut().ok_or(Denied)?,
            session: self.run.session,
            versions: self.run.versions.clone(),
            revoked: Cell::new(false),
            aggregate: false,
        };
        let result = operation(&mut self.run, &mut connection);
        if connection.revoked.get() {
            self.trail = None;
            return Err(Denied);
        }
        result
    }

    pub fn advance(&mut self, local: &mut impl SearchSource) -> Result<State, Denied> {
        self.connected(local, |run, source| Ok(run.advance(source)?.state))
    }

    pub fn report(&mut self, local: &mut impl SearchSource) -> Result<Report<'_>, Denied> {
        self.connected(local, |run, source| run.report(source))
    }

    pub fn reconcile(
        &mut self,
        local: &mut impl SearchSource,
        ticket: &Ticket,
    ) -> Result<State, Denied> {
        self.connected(local, |run, source| run.reconcile(source, ticket))
    }

    /// 原文確認を受領済みの版だけを、読取時の許可と保存資料で再照合する。
    pub fn originals<'a>(
        &'a mut self,
        local: &'a mut impl SearchSource,
    ) -> Result<Vec<Original<'a>>, Denied> {
        self.read_originals(local, |_, _| Ok(()))
    }

    fn read_originals<'a, L: SearchSource>(
        &'a mut self,
        local: &'a mut L,
        authorize: impl Fn(&Request, &L) -> Result<(), Denied>,
    ) -> Result<Vec<Original<'a>>, Denied> {
        let report = self.report(local)?;
        authorize(report.request, local)?;
        let confirmed = Pending {
            check: Check::Original,
            versions: report
                .receipts
                .iter()
                .filter(|r| r.check == Check::Original)
                .flat_map(|r| r.versions.iter().copied())
                .collect(),
        };
        if confirmed.versions.is_empty() {
            return Ok(Vec::new());
        }
        let archive = local.archive(report.request, &confirmed);
        let access = match inspect(
            local,
            self.run.session,
            &self.run.request,
            &self.run.versions,
        ) {
            Ok(Some(access)) => access,
            Ok(None) => return Err(Denied),
            Err(Denied) => {
                self.trail = None;
                return Err(Denied);
            }
        };
        authorize(&self.run.request, local)?;
        self.trail
            .as_ref()
            .ok_or(Denied)?
            .originals(
                &self.run.request,
                &confirmed,
                access.versions,
                archive.map_err(|_| Denied)?,
            )
            .map_err(|_| Denied)
    }

    /// 照合済みの版から、指定した文字列一致の前後を Unicode スカラー値の数で読む。
    /// 未確認の版、不一致、意味検索だけの候補、記録にない位置には抜粋を返さない。
    pub fn original_context<'a>(
        &'a mut self,
        local: &'a mut impl SearchSource,
        source: SourceRef,
        matched: Range<usize>,
        before: usize,
        after: usize,
    ) -> Result<Option<OriginalContext<'a>>, Denied> {
        self.read_context(local, source, matched, before, after, |_, _| Ok(()))
    }

    fn read_context<'a, L: SearchSource>(
        &'a mut self,
        local: &'a mut L,
        source: SourceRef,
        matched: Range<usize>,
        before: usize,
        after: usize,
        authorize: impl Fn(&Request, &L) -> Result<(), Denied>,
    ) -> Result<Option<OriginalContext<'a>>, Denied> {
        let has_text_match = self
            .trail
            .as_ref()
            .and_then(|trail| trail.located.get(&source))
            .is_some_and(|hit| hit.has_text_match);
        let originals = self.read_originals(local, authorize)?;
        if !has_text_match {
            return Ok(None);
        }
        Ok(originals
            .into_iter()
            .find(|original| original.document.evidence.source == source)
            .and_then(|original| original.context(matched, before, after)))
    }

    pub fn into_progress(
        self,
        local: &impl SearchSource,
    ) -> Result<PausedSearch, HandoffError<Self>> {
        let trail = self.trail.ok_or(HandoffError::Unavailable)?;
        match self.run.into_search_progress(trail, local) {
            Ok(progress) => Ok(PausedSearch {
                progress,
                marker: self.marker,
            }),
            Err(kept) => {
                let (run, trail) = *kept;
                if trail.is_none() {
                    return Err(HandoffError::Unavailable);
                }
                Err(HandoffError::Retained(Box::new(Self {
                    run,
                    marker: self.marker,
                    trail,
                })))
            }
        }
    }

    /// 全版の検索・原文確認を終えたら、検索記録を手放して同じ実行だけを集計へ渡す。
    pub fn into_run(mut self, local: &mut impl SearchSource) -> Result<Run, HandoffError<Self>> {
        let count = self.run.versions.len();
        if self.report(local).is_ok_and(|report| {
            report.awaiting.is_none()
                && report
                    .pending
                    .first()
                    .is_some_and(|p| p.check == Check::Aggregate)
        }) && self.originals(local).is_ok_and(|docs| docs.len() == count)
        {
            Ok(self.run)
        } else if self.trail.is_some() {
            Err(HandoffError::Retained(Box::new(self)))
        } else {
            Err(HandoffError::Unavailable)
        }
    }
}

impl PausedSearch {
    /// 再退避したときも、発行時に別に渡した印を使う。
    pub fn resume(
        self,
        marker: &SearchMarker,
        frozen: &Frozen<'_>,
        local: &impl SearchSource,
    ) -> Result<SearchRun, HandoffError<Self>> {
        self.resume_if(marker, frozen, local, |_| true)
    }

    fn resume_if(
        self,
        marker: &SearchMarker,
        frozen: &Frozen<'_>,
        local: &impl SearchSource,
        authorize: impl FnOnce(&Request) -> bool,
    ) -> Result<SearchRun, HandoffError<Self>> {
        let same_issue = Arc::ptr_eq(&self.marker, &marker.0);
        match self
            .progress
            .resume_if(frozen, local, same_issue, authorize)
        {
            Ok((run, trail)) => Ok(SearchRun {
                run,
                marker: self.marker,
                trail: Some(trail),
            }),
            Err(SearchResumeError::Mismatch(kept)) => Err(HandoffError::Retained(Box::new(Self {
                progress: *kept,
                marker: self.marker,
            }))),
            Err(SearchResumeError::Unavailable(_)) => Err(HandoffError::Unavailable),
        }
    }
}

/// 件数を確かめる専用の検索。退避も含め、途中で主張を変更したり Run を取り出したりしない。
pub struct CountSearch<T = SearchRun> {
    search: T,
    count: CountCheck,
}

impl<T> CountSearch<T> {
    fn handoff<U>(
        self,
        change: impl FnOnce(T, &CountCheck) -> Result<U, HandoffError<T>>,
    ) -> Result<CountSearch<U>, HandoffError<Self>> {
        let count = self.count;
        match change(self.search, &count) {
            Ok(search) => Ok(CountSearch { search, count }),
            Err(error) => Err(error.map_retained(|search| Self { search, count })),
        }
    }
}

impl CountSearch {
    pub fn issue(
        request: Request,
        claim: Claim,
        publication_run_id: Id,
        settings: Settings,
        local: &(impl SearchSource + CountSource),
    ) -> Result<(Self, SearchMarker), Denied> {
        let (run, count) = CountCheck::issue(request, claim, publication_run_id, settings, local)?;
        let (search, marker) = SearchRun::from_run(run, &[], SourceProvenance::new())?;
        Ok((Self { search, count }, marker))
    }

    pub fn report(
        &mut self,
        local: &mut (impl SearchSource + CountSource),
    ) -> Result<CountReport<'_>, Denied> {
        self.count.report(self.search.report(local)?, local)
    }

    pub fn originals<'a>(
        &'a mut self,
        local: &'a mut (impl SearchSource + CountSource),
    ) -> Result<Vec<Original<'a>>, Denied> {
        self.search.read_originals(local, |request, source| {
            self.count.authorize(request, source)
        })
    }

    /// 発行元の利用許可を再確認して、通常の検索と同じ範囲で原文を抜粋する。
    pub fn original_context<'a>(
        &'a mut self,
        local: &'a mut (impl SearchSource + CountSource),
        source: SourceRef,
        matched: Range<usize>,
        before: usize,
        after: usize,
    ) -> Result<Option<OriginalContext<'a>>, Denied> {
        self.search
            .read_context(local, source, matched, before, after, |request, local| {
                self.count.authorize(request, local)
            })
    }

    fn require_original<'a>(
        &'a mut self,
        local: &'a mut (impl SearchSource + CountSource),
    ) -> Result<&'a Evidence, Denied> {
        // 受付版は主張の一版だけ。受領済みで保存原文が一致する版だけが返る。
        let originals = self.originals(local)?;
        let [original] = originals.as_slice() else {
            return Err(Denied);
        };
        Ok(&original.document.evidence)
    }

    /// 一度に一命令。未反映の応答があれば prepare は新しい命令を作らない。
    pub fn advance(
        &mut self,
        local: &mut (impl SearchSource + CountSource),
    ) -> Result<State, Denied> {
        let aggregate = self
            .report(local)?
            .progress
            .pending
            .first()
            .is_some_and(|p| p.check == Check::Aggregate);
        let original = if aggregate {
            let ready = self.search.connected(local, |run, source| {
                source.aggregate = true;
                run.can_prepare(&self.count.connect(source, None))
            })?;
            if !ready {
                return Ok(self.report(local)?.progress.state);
            }
            Some(self.require_original(local)?.clone())
        } else {
            None
        };
        self.search.connected(local, |run, source| {
            source.aggregate = original.is_some();
            let mut connection = self.count.connect(source, original);
            if let Some(step) = run.prepare(&connection)? {
                run.execute(&mut connection, step)?;
            }
            Ok(run.report(&connection)?.state)
        })
    }

    pub fn reconcile(
        &mut self,
        local: &mut (impl SearchSource + CountSource),
        ticket: &Ticket,
    ) -> Result<State, Denied> {
        if matches!(ticket.command(), Command::Check(p) if p.check == Check::Aggregate) {
            self.require_original(local)?;
        }
        self.search.connected(local, |run, source| {
            // 発行行の照合は実行時に済んでおり、保存原文の再確認後に元の応答だけを反映する。
            run.reconcile(&self.count.connect(source, None), ticket)
        })
    }

    pub fn into_progress(
        self,
        local: &(impl SearchSource + CountSource),
    ) -> Result<CountSearch<PausedSearch>, HandoffError<Self>> {
        if self.search.trail.is_none() || self.search.run.current(local).is_err() {
            return Err(HandoffError::Unavailable);
        }
        if self
            .count
            .authorize(&self.search.run.request, local)
            .is_err()
        {
            return Err(HandoffError::Retained(Box::new(self)));
        }
        self.handoff(|search, _| search.into_progress(local))
    }
}

impl CountSearch<PausedSearch> {
    pub fn resume(
        self,
        marker: &SearchMarker,
        frozen: &Frozen<'_>,
        local: &(impl SearchSource + CountSource),
    ) -> Result<CountSearch, HandoffError<Self>> {
        self.handoff(|paused, count| {
            paused.resume_if(marker, frozen, local, |request| {
                count.authorize(request, local).is_ok()
            })
        })
    }
}

// 接続を確認できない間は保留。同じ接続で必須許可や受付版を失ったら撤回とする。
fn inspect<'a>(
    local: &'a impl Local,
    session: Session,
    request: &Request,
    versions: &[SourceRef],
) -> Result<Option<crate::Access<'a>>, Denied> {
    let access = local
        .access()
        .filter(|a| a.session == session && a.request == request);
    if let Some(current) = &access {
        current.verify(request, versions)?;
    }
    Ok(access)
}

struct Connection<'a, L> {
    local: &'a mut L,
    trail: &'a mut SearchTrail,
    session: Session,
    versions: Vec<SourceRef>,
    revoked: Cell<bool>,
    aggregate: bool,
}

// 基礎許可の失効はこの接続で観測し、発行元の許可と行の照合は CountCheck に任せる。
impl<L: SearchSource + CountSource> CountSource for Connection<'_, L> {
    fn authorize_publication(
        &self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<(), Denied> {
        self.local.authorize_publication(request, run_id, source)
    }

    fn publication(
        &mut self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<Publication<'_>, Interrupted> {
        self.local.publication(request, run_id, source)
    }
}

impl<L: SearchSource> Connection<'_, L> {
    fn verified_access(&self) -> Option<crate::Access<'_>> {
        let mut access = match inspect(
            self.local,
            self.session,
            &self.trail.request,
            &self.versions,
        ) {
            Ok(access) => access?,
            Err(Denied) => {
                self.revoked.set(true);
                return None;
            }
        };
        access.model_allowed = false;
        Some(access)
    }
}

impl<L: SearchSource> Local for Connection<'_, L> {
    fn access(&self) -> Option<crate::Access<'_>> {
        let mut access = self.verified_access()?;
        if self.aggregate {
            access.checks = if access.checks.contains(&Check::Aggregate) {
                &[Check::Aggregate]
            } else {
                &[]
            };
            return Some(access);
        }
        access.checks = match (
            access.checks.contains(&Check::Search),
            access.checks.contains(&Check::Original),
        ) {
            (true, true) => &[Check::Search, Check::Original],
            (true, false) => &[Check::Search],
            (false, true) => &[Check::Original],
            (false, false) => &[],
        };
        Some(access)
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        let versions = match pending.check {
            Check::Search => {
                let index = self.local.index(request, pending)?;
                self.trail.locate(
                    request,
                    pending,
                    &index.query,
                    index.current,
                    index.documents,
                    index.vectors,
                )?
            }
            Check::Original => {
                // dispatch で全受付版の利用許可を確認済み。反映前にも Run が再確認する。
                let archive = self.local.archive(request, pending)?;
                self.trail
                    .originals(request, pending, &pending.versions, archive)?
                    .into_iter()
                    .map(|o| o.document.evidence.source)
                    .collect()
            }
            _ => return Err(Interrupted),
        };
        Ok(Receipt {
            scope: request.scope(),
            request_id: request.request_id().ok_or(Interrupted)?,
            check: pending.check,
            versions,
            conflict: false,
        })
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        Reply::Unknown
    }
}
