use std::num::NonZeroU32;

use strait_contract::{Evidence, Id, Text};
use strait_policy::{Grant, Operation, Session, WorkScope, authorize};

use crate::{Discovery, FetchFailure, LinkObservation, Retrieval, SiteIdentity, site_identity};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MonitorTarget {
    pub candidate_id: Id,
    pub site_id: Id,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CollectionMethod {
    Http,
    Render,
    Interact,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MonitorRequest {
    pub target: MonitorTarget,
    pub method: CollectionMethod,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CollectionRight {
    Allowed,
    Unknown,
    Denied,
    Revoked,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Cost {
    Free,
    Unknown,
    Metered,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SitePermission {
    pub scope: WorkScope,
    pub request: MonitorRequest,
    pub right: CollectionRight,
    pub cost: Cost,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AttemptBudget {
    pub remaining: u32,
    pub required: NonZeroU32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MonitorBlocked {
    Denied,
    NoOfficialSite,
    NoMatchingPermission,
    CollectionRight(CollectionRight),
    Cost(Cost),
    UnknownBudget,
    OverBudget,
}

/// 保存側で明示された1組について、現在の業務許可・サイト条件・残枠を照合する。
/// 合格後の枠の確保と、実際の取得直前の確認は取得側が行う。
pub fn check_monitoring(
    session: Session,
    current_read: Option<Grant>,
    current_research: Option<Grant>,
    discovery: &Discovery,
    request: MonitorRequest,
    permission: Option<SitePermission>,
    budget: Option<AttemptBudget>,
) -> Result<(), MonitorBlocked> {
    check_monitoring_permission(
        session,
        current_read,
        current_research,
        discovery,
        request,
        permission,
    )?;

    let budget = budget.ok_or(MonitorBlocked::UnknownBudget)?;
    if budget.required.get() > budget.remaining {
        return Err(MonitorBlocked::OverBudget);
    }
    Ok(())
}

fn check_monitoring_permission(
    session: Session,
    current_read: Option<Grant>,
    current_research: Option<Grant>,
    discovery: &Discovery,
    request: MonitorRequest,
    permission: Option<SitePermission>,
) -> Result<(), MonitorBlocked> {
    authorize(session, discovery.scope, Operation::ReadWork, current_read)
        .and_then(|_| {
            authorize(
                session,
                discovery.scope,
                Operation::RequestResearch,
                current_research,
            )
        })
        .map_err(|_| MonitorBlocked::Denied)?;

    if !discovery.candidates().iter().any(|candidate| {
        candidate.registration.candidate_id == request.target.candidate_id
            && candidate.sites.iter().any(|site| {
                site.site_id == request.target.site_id && site.identity == SiteIdentity::Official
            })
    }) {
        return Err(MonitorBlocked::NoOfficialSite);
    }

    let permission = permission
        .filter(|permission| permission.scope == discovery.scope && permission.request == request)
        .ok_or(MonitorBlocked::NoMatchingPermission)?;
    if permission.right != CollectionRight::Allowed {
        return Err(MonitorBlocked::CollectionRight(permission.right));
    }
    if permission.cost != Cost::Free {
        return Err(MonitorBlocked::Cost(permission.cost));
    }
    Ok(())
}

/// 取得側が仕事・対象と結び付けた観測。取得済み本文が保存されていれば一緒に渡す。
#[derive(Debug, Clone, Copy)]
pub struct RecheckObservation<'a> {
    pub link: &'a LinkObservation,
    pub body: Option<&'a Text>,
}

#[derive(Debug, Clone, Copy)]
pub struct RecheckRequest<'a> {
    pub monitor: MonitorRequest,
    pub previous: Option<RecheckObservation<'a>>,
    pub current: Option<RecheckObservation<'a>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RecheckBlocked {
    Monitoring(MonitorBlocked),
    ObservationOutsideTarget,
    ConflictingIdentity,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ObservationIssue {
    Missing,
    NotAttempted,
    Failed(FetchFailure),
    UnconfirmedIdentity,
    MissingBody,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Incomparable {
    Observation {
        previous: Option<ObservationIssue>,
        current: Option<ObservationIssue>,
    },
    DifferentSources,
    ConflictingVersion,
    OutOfOrder,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BodyChange {
    Changed,
    Unchanged,
    Incomparable(Incomparable),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RecheckResult<'a> {
    pub target: MonitorTarget,
    pub previous_evidence: Option<&'a Evidence>,
    pub current_evidence: Option<&'a Evidence>,
    pub change: BodyChange,
}

/// 現在の許可を確かめ、明示した公式サイトの取得済み観測から本文と根拠版を比較する。
pub fn recheck<'a>(
    session: Session,
    current_read: Option<Grant>,
    current_research: Option<Grant>,
    discovery: &Discovery,
    request: RecheckRequest<'a>,
    permission: Option<SitePermission>,
) -> Result<RecheckResult<'a>, RecheckBlocked> {
    recheck_bound(
        session,
        current_read,
        current_research,
        discovery,
        request.monitor,
        permission,
        || Ok([request.previous, request.current]),
    )
}

// 許可を先に確認し、名簿の場合は登録版との照合後にだけ本文や根拠を扱う。
pub(super) fn recheck_bound<'a>(
    session: Session,
    current_read: Option<Grant>,
    current_research: Option<Grant>,
    discovery: &Discovery,
    monitor: MonitorRequest,
    permission: Option<SitePermission>,
    bind: impl FnOnce() -> Result<[Option<RecheckObservation<'a>>; 2], RecheckBlocked>,
) -> Result<RecheckResult<'a>, RecheckBlocked> {
    check_monitoring_permission(
        session,
        current_read,
        current_research,
        discovery,
        monitor,
        permission,
    )
    .map_err(RecheckBlocked::Monitoring)?;

    let target = monitor.target;
    let observations = bind()?;
    for observation in observations.into_iter().flatten() {
        let link = observation.link;
        if link.scope != discovery.scope
            || link.candidate_id != target.candidate_id
            || link.site_id != target.site_id
            || link.method != monitor.method
        {
            return Err(RecheckBlocked::ObservationOutsideTarget);
        }
    }

    let [previous, current] = observations.map(|observation| usable_body(target, observation));
    let change = match (previous?, current?) {
        (Ok(previous), Ok(current)) => compare_bodies(previous, current),
        (previous, current) => BodyChange::Incomparable(Incomparable::Observation {
            previous: previous.err(),
            current: current.err(),
        }),
    };

    Ok(RecheckResult {
        target,
        previous_evidence: observations[0].map(|observation| &observation.link.evidence),
        current_evidence: observations[1].map(|observation| &observation.link.evidence),
        change,
    })
}

fn usable_body<'a>(
    target: MonitorTarget,
    observation: Option<RecheckObservation<'a>>,
) -> Result<Result<(&'a Evidence, &'a Text), ObservationIssue>, RecheckBlocked> {
    let Some(observation) = observation else {
        return Ok(Err(ObservationIssue::Missing));
    };
    let link = observation.link;
    match link.retrieval {
        Retrieval::NotAttempted => return Ok(Err(ObservationIssue::NotAttempted)),
        Retrieval::Failed(failure) => return Ok(Err(ObservationIssue::Failed(failure))),
        Retrieval::Retrieved => {}
    }

    match site_identity(target.candidate_id, std::slice::from_ref(link)) {
        SiteIdentity::Conflict => Err(RecheckBlocked::ConflictingIdentity),
        SiteIdentity::Unconfirmed => Ok(Err(ObservationIssue::UnconfirmedIdentity)),
        SiteIdentity::Official => Ok(observation
            .body
            .map(|body| (&link.evidence, body))
            .ok_or(ObservationIssue::MissingBody)),
    }
}

fn compare_bodies(previous: (&Evidence, &Text), current: (&Evidence, &Text)) -> BodyChange {
    let (previous_evidence, previous_body) = previous;
    let (current_evidence, current_body) = current;
    let previous_source = previous_evidence.source;
    let current_source = current_evidence.source;
    if previous_source.source_id != current_source.source_id {
        return BodyChange::Incomparable(Incomparable::DifferentSources);
    }

    let previous_time = previous_evidence.acquired_at.as_datetime();
    let current_time = current_evidence.acquired_at.as_datetime();
    if previous_source.revision == current_source.revision {
        return if previous == current {
            BodyChange::Unchanged
        } else if previous_body == current_body && current_time < previous_time {
            BodyChange::Incomparable(Incomparable::OutOfOrder)
        } else {
            BodyChange::Incomparable(Incomparable::ConflictingVersion)
        };
    }
    if current_time <= previous_time
        || i32::from(current_source.revision) < i32::from(previous_source.revision)
    {
        return BodyChange::Incomparable(Incomparable::OutOfOrder);
    }

    if previous_body == current_body {
        BodyChange::Unchanged
    } else {
        BodyChange::Changed
    }
}
