//! 同じ仕事の登録情報と観測から、地域・業種に合う比較候補を組み立てる。

pub mod budget;
pub mod directory;
pub mod monitoring;
pub mod sales;

use std::collections::{HashMap, hash_map::Entry};

use strait_contract::{Evidence, Id, ResearchTarget, Text};
use strait_policy::{Grant, Operation, Session, WorkScope, authorize};

pub use monitoring::{
    AttemptBudget, CollectionMethod, CollectionRight, Cost, MonitorBlocked, MonitorRequest,
    MonitorTarget, SitePermission, check_monitoring,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Establishment {
    Independent,
    HeadOffice,
    Branch { head_office_id: Id },
}

/// 仕事内で入力版を選び、利用許諾を確認した登録情報。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Registration {
    pub scope: WorkScope,
    /// 登録の照合とサイト監視で使う ID。
    pub candidate_id: Id,
    pub name: Text,
    pub industry: Text,
    pub establishment: Establishment,
    pub location: Option<Text>,
    pub service_regions: Vec<Text>,
    /// 所在地・対応地域・業種を照合した資料版の抜粋。
    pub excerpt: Text,
    pub evidence: Evidence,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LinkEvidence {
    RegisteredOfficialLink,
    FirstPartyIdentity { reported_candidate_id: Id },
    ThirdPartyListing,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FetchFailure {
    Denied,
    RateLimited,
    Unavailable,
    UnexpectedContent,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Retrieval {
    NotAttempted,
    Retrieved,
    Failed(FetchFailure),
}

/// site_id は取得境界で管理するサイトの識別子。根拠資料の所在は evidence が持つ。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LinkObservation {
    pub scope: WorkScope,
    pub candidate_id: Id,
    pub site_id: Id,
    /// 取得に使った方法。未実行の記録は予定した方法を示す。
    pub method: CollectionMethod,
    pub link_evidence: LinkEvidence,
    pub retrieval: Retrieval,
    pub evidence: Evidence,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RegionMatch {
    Location,
    ServiceRegion,
    Both,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SiteIdentity {
    Official,
    Unconfirmed,
    Conflict,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DiscoveredSite {
    pub site_id: Id,
    pub identity: SiteIdentity,
    pub observations: Vec<LinkObservation>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DiscoveredCandidate {
    pub registration: Registration,
    pub region_match: RegionMatch,
    pub sites: Vec<DiscoveredSite>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Discovery {
    scope: WorkScope,
    candidates: Vec<DiscoveredCandidate>,
}

impl Discovery {
    pub fn candidates(&self) -> &[DiscoveredCandidate] {
        &self.candidates
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DiscoveryError {
    Denied,
    ConflictingRegistration,
}

/// 現在の閲覧許可を確認し、同じ仕事のレコードだけを照合する。
/// 地域・業種は取込側でそろえた値を使い、地理的な包含や同義語は推測しない。
pub fn discover(
    session: Session,
    scope: WorkScope,
    current_read: Option<Grant>,
    target: &ResearchTarget,
    registrations: &[Registration],
    observations: &[LinkObservation],
) -> Result<Discovery, DiscoveryError> {
    authorize(session, scope, Operation::ReadWork, current_read)
        .map_err(|_| DiscoveryError::Denied)?;

    let mut known = HashMap::new();
    let mut source_versions = HashMap::new();
    let mut candidates = Vec::new();
    let mut candidate_indices = HashMap::new();
    for registration in registrations.iter().filter(|record| record.scope == scope) {
        let id = registration.candidate_id;
        match known.entry(id) {
            Entry::Occupied(previous) if *previous.get() == registration => continue,
            Entry::Occupied(_) => return Err(DiscoveryError::ConflictingRegistration),
            Entry::Vacant(slot) => {
                slot.insert(registration);
            }
        }
        let evidence = &registration.evidence;
        let previous = source_versions.entry(evidence.source).or_insert(evidence);
        if *previous != evidence {
            return Err(DiscoveryError::ConflictingRegistration);
        }
        if registration.industry == target.industry
            && let Some(region_match) = region_match(registration, &target.region)
        {
            candidate_indices.insert(id, candidates.len());
            candidates.push(DiscoveredCandidate {
                registration: registration.clone(),
                region_match,
                sites: Vec::new(),
            });
        }
    }

    let mut site_indices = HashMap::new();
    for observation in observations.iter().filter(|record| record.scope == scope) {
        let Some(&index) = candidate_indices.get(&observation.candidate_id) else {
            continue;
        };
        let sites = &mut candidates[index].sites;
        let site_index = site_indices
            .entry((observation.candidate_id, observation.site_id))
            .or_insert_with(|| {
                let index = sites.len();
                sites.push(DiscoveredSite {
                    site_id: observation.site_id,
                    identity: SiteIdentity::Unconfirmed,
                    observations: Vec::new(),
                });
                index
            });
        sites[*site_index].observations.push(observation.clone());
    }

    for candidate in &mut candidates {
        for site in &mut candidate.sites {
            site.identity = site_identity(candidate.registration.candidate_id, &site.observations);
        }
    }
    Ok(Discovery { scope, candidates })
}

fn region_match(registration: &Registration, region: &Text) -> Option<RegionMatch> {
    match (
        registration.location.as_ref() == Some(region),
        registration.service_regions.contains(region),
    ) {
        (true, true) => Some(RegionMatch::Both),
        (true, false) => Some(RegionMatch::Location),
        (false, true) => Some(RegionMatch::ServiceRegion),
        (false, false) => None,
    }
}

fn site_identity(candidate_id: Id, observations: &[LinkObservation]) -> SiteIdentity {
    let mut identity = SiteIdentity::Unconfirmed;
    for observation in observations {
        match (observation.link_evidence, observation.retrieval) {
            (
                LinkEvidence::FirstPartyIdentity {
                    reported_candidate_id,
                },
                Retrieval::Retrieved,
            ) if reported_candidate_id != candidate_id => {
                return SiteIdentity::Conflict;
            }
            (LinkEvidence::FirstPartyIdentity { .. }, Retrieval::Retrieved)
            | (LinkEvidence::RegisteredOfficialLink, _) => identity = SiteIdentity::Official,
            _ => {}
        }
    }
    identity
}
