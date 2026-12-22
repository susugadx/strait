use std::collections::{HashMap, HashSet};

use strait_contract::{Candidate, Id, ResearchTarget, Text};
use strait_policy::{Grant, Purpose, Session, WorkScope};

use crate::{Discovery, DiscoveryError, Registration, discover};

/// 営業の閲覧許可で登録資料を照合し、初回の比較候補を作る。
/// 呼び出し元は比較に使う登録版を選び、登録 ID から営業の宛先 ID を割り当てる。
/// 宛先 ID は登録 ID と区別し、同じ比較で別の宛先と重複させない。
pub fn compare(
    session: Session,
    scope: WorkScope,
    current_read: Option<Grant>,
    target: &ResearchTarget,
    registrations: &[Registration],
    candidate_ids: &HashMap<Id, Id>,
) -> Result<Vec<Candidate>, DiscoveryError> {
    if scope.purpose != Purpose::Sales {
        return Err(DiscoveryError::Denied);
    }
    let discovery = discover(session, scope, current_read, target, registrations, &[])?;
    candidates_from_discovery(&discovery, target, candidate_ids)
}

pub(crate) fn candidates_from_discovery(
    discovery: &Discovery,
    target: &ResearchTarget,
    candidate_ids: &HashMap<Id, Id>,
) -> Result<Vec<Candidate>, DiscoveryError> {
    let mut assigned_ids = HashSet::with_capacity(discovery.candidates.len());
    discovery
        .candidates
        .iter()
        .map(|candidate| {
            let record = &candidate.registration;
            let candidate_id = candidate_ids
                .get(&record.candidate_id)
                .copied()
                .ok_or(DiscoveryError::ConflictingRegistration)?;
            if candidate_id == record.candidate_id || !assigned_ids.insert(candidate_id) {
                return Err(DiscoveryError::ConflictingRegistration);
            }
            Ok(Candidate {
                candidate_id,
                name: record.name.clone(),
                region: Some(target.region.clone()),
                industry: Some(target.industry.clone()),
                in_comparison: true,
                checked_at: record.evidence.acquired_at,
                proposal_basis: record.excerpt.clone(),
                unverified: ["公式サイト", "現在の営業状況", "発注意向"]
                    .into_iter()
                    .map(|item| Text::try_from(item.to_owned()).expect("未確認の項目名"))
                    .collect(),
                evidence: vec![record.evidence.clone()],
            })
        })
        .collect()
}
