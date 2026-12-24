//! 選択した名簿の版から、営業の比較とサイトの再確認に使う店舗・企業・サイトの関係を照合する。

use std::collections::{HashMap, HashSet, hash_map::Entry};

use strait_contract::{Candidate, Id, ResearchTarget, SourceRef, Text};
use strait_policy::{Grant, Operation, Purpose, Session, WorkScope, authorize};

use crate::{
    AttemptBudget, Discovery, DiscoveryError, Establishment, LinkObservation, MonitorBlocked,
    MonitorRequest, RegionMatch, Registration, Retrieval, SiteIdentity, SitePermission,
    monitoring::{self, RecheckBlocked, RecheckObservation, RecheckResult},
    sales::candidates_from_discovery,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Company {
    pub company_id: Id,
    pub name: Option<Text>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Site {
    pub site_id: Id,
    pub url: Text,
}

/// 店舗の登録資料が示す企業とサイトの関係。名前や URL から関係を補わない。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirectoryRegistration {
    pub registration: Registration,
    pub company: Option<Company>,
    pub sites: Vec<Site>,
}

/// 観測時に照合した店舗の登録版と、取得の根拠を分けて保持する。
/// 名簿の観測では根拠の locator が観測先の URL を示す。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirectoryObservation {
    pub registration_source: SourceRef,
    pub observation: LinkObservation,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirectorySite {
    pub site: Site,
    pub identity: SiteIdentity,
    pub observations: Vec<LinkObservation>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirectoryCandidate {
    pub comparison: Candidate,
    pub registration_id: Id,
    pub company: Option<Company>,
    pub establishment: Establishment,
    pub region_match: RegionMatch,
    pub sites: Vec<DirectorySite>,
}

/// 呼び出し元が利用許諾を確認した登録版と観測を渡す。
/// 比較の宛先 ID は呼び出し元が割り当て、保存側で当時の版と照合する。
pub fn compare(
    session: Session,
    scope: WorkScope,
    current_read: Option<Grant>,
    target: &ResearchTarget,
    rows: &[DirectoryRegistration],
    observations: &[DirectoryObservation],
    candidate_ids: &HashMap<Id, Id>,
) -> Result<Vec<DirectoryCandidate>, DiscoveryError> {
    let DirectoryDiscovery {
        discovery,
        selected,
    } = discover(session, scope, current_read, target, rows, observations)?;
    let comparisons = candidates_from_discovery(&discovery, target, candidate_ids)?;
    discovery
        .candidates()
        .iter()
        .zip(comparisons)
        .map(|(found, comparison)| {
            if selected.contains_key(&comparison.candidate_id) {
                return Err(DiscoveryError::ConflictingRegistration);
            }
            let registration_id = found.registration.candidate_id;
            let row = selected[&registration_id];
            let observed_sites: HashMap<_, _> = found
                .sites
                .iter()
                .map(|site| (site.site_id, site))
                .collect();
            let sites = row
                .sites
                .iter()
                .map(|site| {
                    let observed = observed_sites.get(&site.site_id);
                    DirectorySite {
                        site: site.clone(),
                        identity: observed.map_or(SiteIdentity::Unconfirmed, |site| site.identity),
                        observations: observed
                            .map_or_else(Vec::new, |site| site.observations.clone()),
                    }
                })
                .collect();
            Ok(DirectoryCandidate {
                comparison,
                registration_id,
                company: row.company.clone(),
                establishment: row.registration.establishment,
                region_match: found.region_match,
                sites,
            })
        })
        .collect()
}

/// 登録版と選択時の URL を切り離さず、監視の判定と本文の再確認に使う。
#[derive(Debug, PartialEq, Eq)]
pub struct DirectoryDiscovery<'a> {
    discovery: Discovery,
    selected: HashMap<Id, &'a DirectoryRegistration>,
}

/// 取得許可を確認した時点の名簿版と URL。現在の選択から補わない。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DirectoryPermission<'a> {
    pub registration_source: SourceRef,
    pub url: &'a Text,
    pub permission: SitePermission,
}

/// 明示的に選んだ1組。許可・残枠・公式判定は保持しない。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MonitoringSelection {
    scope: WorkScope,
    request: MonitorRequest,
    registration_source: SourceRef,
    url: Text,
}

impl MonitoringSelection {
    // 選択時の対象と現在の名簿を、同じ取得許可に照合する。
    // 店舗・サイト・方法は固定した request で既存の判定に渡す。
    fn selected_permission<'a>(
        &self,
        permission: Option<DirectoryPermission<'a>>,
    ) -> Option<DirectoryPermission<'a>> {
        permission.filter(|grant| {
            grant.permission.scope == self.scope
                && grant.registration_source == self.registration_source
                && grant.url == &self.url
        })
    }

    /// 再取得には現在の許可と残枠が必要。
    pub fn check_monitoring(
        &self,
        directory: &DirectoryDiscovery<'_>,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        permission: Option<DirectoryPermission<'_>>,
        budget: Option<AttemptBudget>,
    ) -> Result<(), MonitorBlocked> {
        directory.check_monitoring(
            session,
            current_read,
            current_research,
            self.request,
            self.selected_permission(permission),
            budget,
        )
    }

    /// 保存済みの比較では残枠を問わず、記録がない場合も選択を照合する。
    pub fn recheck_saved<'a>(
        &self,
        directory: &DirectoryDiscovery<'_>,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        permission: Option<DirectoryPermission<'_>>,
        versions: [CaptureVersion<'a>; 2],
    ) -> Result<RecheckResult<'a>, RecheckBlocked> {
        directory.recheck_saved(
            session,
            current_read,
            current_research,
            self.request,
            self.selected_permission(permission),
            versions,
        )
    }
}

/// 取得側が観測と一緒に記録した URL と本文。
#[derive(Clone, Copy, Debug)]
pub struct Capture<'a> {
    pub record: &'a DirectoryObservation,
    pub url: &'a Text,
    pub body: Option<&'a Text>,
}

/// 信頼する取得側が保持する、照合済みの観測と取得本文。
/// URL は観測の出典に保持する。現在の許可はこの値に含めない。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SavedCapture {
    record: DirectoryObservation,
    body: Option<Text>,
}

impl SavedCapture {
    /// 再読時に利用可能な観測を名簿に渡すための参照。
    pub fn observation(&self) -> &DirectoryObservation {
        &self.record
    }
}

/// 読みたい取得資料の版と、呼び出し元がその版について読み出した観測。
#[derive(Debug, Clone, Copy)]
pub struct CaptureVersion<'a> {
    pub source: SourceRef,
    pub saved: Option<&'a SavedCapture>,
}

impl DirectoryDiscovery<'_> {
    fn matching_permission(
        &self,
        grant: Option<DirectoryPermission<'_>>,
    ) -> Option<SitePermission> {
        let grant = grant?;
        let target = grant.permission.request.target;
        let row = self.selected.get(&target.candidate_id)?;
        (row.registration.evidence.source == grant.registration_source
            && row
                .sites
                .iter()
                .any(|site| site.site_id == target.site_id && &site.url == grant.url))
        .then_some(grant.permission)
    }

    /// 呼び出し元は、選んだ登録版・URL に対する現在の取得許可を渡す。
    pub fn check_monitoring(
        &self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        request: MonitorRequest,
        permission: Option<DirectoryPermission<'_>>,
        budget: Option<AttemptBudget>,
    ) -> Result<(), MonitorBlocked> {
        crate::check_monitoring(
            session,
            current_read,
            current_research,
            &self.discovery,
            request,
            self.matching_permission(permission),
            budget,
        )
    }

    /// 現在の取得判定を通った1組を重点監視の対象にする。枠の確保や消費はしない。
    pub fn select_monitoring(
        &self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        request: MonitorRequest,
        permission: Option<DirectoryPermission<'_>>,
        budget: Option<AttemptBudget>,
    ) -> Result<MonitoringSelection, MonitorBlocked> {
        self.check_monitoring(
            session,
            current_read,
            current_research,
            request,
            permission,
            budget,
        )?;
        let grant = permission.ok_or(MonitorBlocked::NoMatchingPermission)?;
        Ok(MonitoringSelection {
            scope: grant.permission.scope,
            request,
            registration_source: grant.registration_source,
            url: grant.url.clone(),
        })
    }

    /// 現在の名簿に採用した観測だけで前回と今回の本文を比べる。
    pub fn recheck<'a>(
        &self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        monitor: MonitorRequest,
        permission: Option<DirectoryPermission<'_>>,
        captures: [Option<Capture<'a>>; 2],
    ) -> Result<RecheckResult<'a>, RecheckBlocked> {
        self.recheck_captures(
            session,
            current_read,
            current_research,
            monitor,
            permission,
            || Ok(captures),
        )
    }

    /// 取得側が保持できる値を、選択済みの名簿・観測・現在の許可から作る。
    pub fn save_capture(
        &self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        monitor: MonitorRequest,
        permission: Option<DirectoryPermission<'_>>,
        capture: Capture<'_>,
    ) -> Result<SavedCapture, RecheckBlocked> {
        self.recheck(
            session,
            current_read,
            current_research,
            monitor,
            permission,
            [None, Some(capture)],
        )?;
        Ok(SavedCapture {
            record: capture.record.clone(),
            body: capture
                .body
                .filter(|_| capture.record.observation.retrieval == Retrieval::Retrieved)
                .cloned(),
        })
    }

    /// 選択した2版を、現在の許可と名簿に照合してから再読する。
    pub fn recheck_saved<'a>(
        &self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        monitor: MonitorRequest,
        permission: Option<DirectoryPermission<'_>>,
        [previous, current]: [CaptureVersion<'a>; 2],
    ) -> Result<RecheckResult<'a>, RecheckBlocked> {
        let capture = |version: CaptureVersion<'a>| {
            version
                .saved
                .map(|saved| {
                    let evidence = &saved.record.observation.evidence;
                    if evidence.source != version.source {
                        return Err(RecheckBlocked::ObservationOutsideTarget);
                    }
                    Ok(Capture {
                        record: &saved.record,
                        url: &evidence.locator,
                        body: saved.body.as_ref(),
                    })
                })
                .transpose()
        };
        self.recheck_captures(
            session,
            current_read,
            current_research,
            monitor,
            permission,
            || Ok([capture(previous)?, capture(current)?]),
        )
    }

    fn recheck_captures<'a>(
        &self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        monitor: MonitorRequest,
        permission: Option<DirectoryPermission<'_>>,
        captures: impl FnOnce() -> Result<[Option<Capture<'a>>; 2], RecheckBlocked>,
    ) -> Result<RecheckResult<'a>, RecheckBlocked> {
        let bind = |capture: Capture<'a>| {
            let link = &capture.record.observation;
            let registration = self
                .selected
                .get(&link.candidate_id)
                .ok_or(RecheckBlocked::ObservationOutsideTarget)?;
            if registration.registration.evidence.source != capture.record.registration_source
                || &link.evidence.locator != capture.url
                || !self
                    .discovery
                    .candidates()
                    .iter()
                    .filter(|candidate| candidate.registration.candidate_id == link.candidate_id)
                    .flat_map(|candidate| &candidate.sites)
                    .any(|site| site.site_id == link.site_id && site.observations.contains(link))
            {
                return Err(RecheckBlocked::ObservationOutsideTarget);
            }
            Ok(RecheckObservation {
                link,
                body: capture.body,
            })
        };
        monitoring::recheck_bound(
            session,
            current_read,
            current_research,
            &self.discovery,
            monitor,
            self.matching_permission(permission),
            || {
                let [previous, current] = captures()?;
                Ok([
                    previous.map(bind).transpose()?,
                    current.map(bind).transpose()?,
                ])
            },
        )
    }
}

/// 現在の営業の閲覧許可を確認し、指定された登録版と照合した観測で探索する。
pub fn discover<'a>(
    session: Session,
    scope: WorkScope,
    current_read: Option<Grant>,
    target: &ResearchTarget,
    rows: &'a [DirectoryRegistration],
    observations: &[DirectoryObservation],
) -> Result<DirectoryDiscovery<'a>, DiscoveryError> {
    if scope.purpose != Purpose::Sales {
        return Err(DiscoveryError::Denied);
    }
    authorize(session, scope, Operation::ReadWork, current_read)
        .map_err(|_| DiscoveryError::Denied)?;

    let selected = select_registrations(scope, rows)?;
    let observations = select_observations(scope, &selected, observations)?;
    let registrations: Vec<_> = rows
        .iter()
        .filter(|row| row.registration.scope == scope)
        .map(|row| row.registration.clone())
        .collect();
    let discovery = crate::discover(
        session,
        scope,
        current_read,
        target,
        &registrations,
        &observations,
    )?;
    Ok(DirectoryDiscovery {
        discovery,
        selected,
    })
}

fn select_registrations(
    scope: WorkScope,
    rows: &[DirectoryRegistration],
) -> Result<HashMap<Id, &DirectoryRegistration>, DiscoveryError> {
    let mut selected = HashMap::new();
    let mut company_names = HashMap::new();
    let mut site_urls = HashMap::new();
    for row in rows.iter().filter(|row| row.registration.scope == scope) {
        match selected.entry(row.registration.candidate_id) {
            Entry::Occupied(previous) if *previous.get() == row => continue,
            Entry::Occupied(_) => return Err(DiscoveryError::ConflictingRegistration),
            Entry::Vacant(slot) => {
                slot.insert(row);
            }
        }
        if let Some(company) = &row.company
            && let Some(name) = &company.name
            && company_names
                .insert(company.company_id, name)
                .is_some_and(|previous| previous != name)
        {
            return Err(DiscoveryError::ConflictingRegistration);
        }
        let mut related_sites = HashSet::new();
        for site in &row.sites {
            if !related_sites.insert(site.site_id)
                || site_urls
                    .insert(site.site_id, &site.url)
                    .is_some_and(|previous| previous != &site.url)
            {
                return Err(DiscoveryError::ConflictingRegistration);
            }
        }
    }

    for (&registration_id, row) in &selected {
        if let Establishment::Branch { head_office_id } = row.registration.establishment
            && (registration_id == head_office_id
                || selected.get(&head_office_id).is_some_and(|head| {
                    head.registration.establishment != Establishment::HeadOffice
                        || matches!((&row.company, &head.company), (Some(branch), Some(head)) if branch.company_id != head.company_id)
                }))
        {
            return Err(DiscoveryError::ConflictingRegistration);
        }
    }
    Ok(selected)
}

fn select_observations(
    scope: WorkScope,
    selected: &HashMap<Id, &DirectoryRegistration>,
    observations: &[DirectoryObservation],
) -> Result<Vec<LinkObservation>, DiscoveryError> {
    let listings: HashSet<_> = selected
        .values()
        .map(|row| row.registration.evidence.source.source_id)
        .collect();
    let mut sources = HashMap::new();
    let mut seen = HashSet::new();
    let mut active = Vec::new();
    for record in observations {
        let observation = &record.observation;
        if observation.scope != scope {
            continue;
        }
        let Some(row) = selected.get(&observation.candidate_id) else {
            continue;
        };
        if row.registration.evidence.source != record.registration_source {
            continue;
        }
        let Some(site) = row
            .sites
            .iter()
            .find(|site| site.site_id == observation.site_id)
        else {
            continue;
        };
        // 登録版に結び付く観測だけを公式判定と本文の再確認の両方に使う。
        let evidence = &observation.evidence;
        if evidence.locator != site.url
            || evidence.acquired_at.checked_utc().is_none()
            || evidence.acquired_at.as_datetime()
                < row.registration.evidence.acquired_at.as_datetime()
            || listings.contains(&evidence.source.source_id)
        {
            return Err(DiscoveryError::ConflictingRegistration);
        }
        // 共有サイトでも同じ取得資料の版に異なる内容を割り当てない。
        let facts = (
            observation.site_id,
            observation.method,
            observation.retrieval,
            observation.link_evidence,
            evidence,
        );
        if sources
            .insert(evidence.source, facts)
            .is_some_and(|old| old != facts)
        {
            return Err(DiscoveryError::ConflictingRegistration);
        }
        if seen.insert((observation.candidate_id, evidence.source)) {
            active.push(observation.clone());
        }
    }
    Ok(active)
}
