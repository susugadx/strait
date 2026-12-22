//! 架空の名簿にある明示的な関係だけを読み取る。URL は取得しない。
use super::{Row, object};
use crate::sales::{permitted, permitted_locator};
use serde::Deserialize;
use serde_json::{Value, json, value::RawValue};
use strait_contract::{
    ErrorCode::{self, Denied, InvalidInput},
    Evidence, Id, SourceRef, Text,
};
use strait_discovery::{
    CollectionMethod, Establishment, FetchFailure, LinkEvidence, LinkObservation, RegionMatch,
    Registration, Retrieval, SiteIdentity,
    directory::{Company, DirectoryCandidate, DirectoryObservation, DirectoryRegistration, Site},
};
use strait_policy::WorkScope;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SiteRow {
    site_id: Id,
    url: Text,
    #[serde(default)]
    observations: Vec<Box<RawValue>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ObservationRow {
    registration_id: Id,
    registration_source: Box<RawValue>,
    site_id: Id,
    retrieval: String,
    reported_registration_id: Option<Id>,
    evidence: Box<RawValue>,
}

// この入口では、手元で照合した架空の HTTP 取得記録だけを受け取る。
fn observation(
    raw: &RawValue,
    scope: WorkScope,
    registration_id: Id,
    registration: &Evidence,
    site: &SiteRow,
) -> Result<DirectoryObservation, ErrorCode> {
    let row: ObservationRow = object(raw.get())?;
    let source: SourceRef = object(row.registration_source.get())?;
    let evidence: Evidence = object(row.evidence.get())?;
    if !permitted(&evidence) {
        return Err(Denied);
    }
    if row.registration_id != registration_id
        || source != registration.source
        || row.site_id != site.site_id
    {
        return Err(InvalidInput);
    }
    let retrieval = match row.retrieval.as_str() {
        "retrieved" => Retrieval::Retrieved,
        "denied" => Retrieval::Failed(FetchFailure::Denied),
        "rate_limited" => Retrieval::Failed(FetchFailure::RateLimited),
        "unavailable" => Retrieval::Failed(FetchFailure::Unavailable),
        "unexpected_content" => Retrieval::Failed(FetchFailure::UnexpectedContent),
        _ => return Err(InvalidInput),
    };
    let link_evidence = match row.reported_registration_id {
        Some(id) if retrieval == Retrieval::Retrieved => LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id,
        },
        Some(_) => return Err(InvalidInput),
        None => LinkEvidence::ThirdPartyListing,
    };
    Ok(DirectoryObservation {
        registration_source: source,
        observation: LinkObservation {
            scope,
            candidate_id: registration_id,
            site_id: site.site_id,
            method: CollectionMethod::Http,
            retrieval,
            link_evidence,
            evidence,
        },
    })
}

fn preview_observation(obs: &LinkObservation) -> Value {
    let retrieval = match obs.retrieval {
        Retrieval::Retrieved => "retrieved",
        Retrieval::Failed(FetchFailure::Denied) => "denied",
        Retrieval::Failed(FetchFailure::RateLimited) => "rate_limited",
        Retrieval::Failed(FetchFailure::Unavailable) => "unavailable",
        Retrieval::Failed(FetchFailure::UnexpectedContent) => "unexpected_content",
        Retrieval::NotAttempted => "not_attempted",
    };
    let reported = match obs.link_evidence {
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id,
        } => Some(reported_candidate_id),
        _ => None,
    };
    json!({"retrieval":retrieval,"reported_registration_id":reported,"evidence":obs.evidence})
}

pub(super) fn registration(
    row: Row,
    scope: WorkScope,
    evidence: Evidence,
    observations: &mut Vec<DirectoryObservation>,
) -> Result<DirectoryRegistration, ErrorCode> {
    let company = match (row.company_id, row.company_name) {
        (Some(company_id), name) => Some(Company { company_id, name }),
        (None, None) => None,
        (None, Some(_)) => return Err(InvalidInput),
    };
    let establishment = match (row.establishment.as_deref(), row.head_office_id) {
        (Some("head_office"), None) => Establishment::HeadOffice,
        (Some("branch"), Some(head_office_id)) => Establishment::Branch { head_office_id },
        (None | Some("independent"), None) => Establishment::Independent,
        _ => return Err(InvalidInput),
    };
    let mut sites = Vec::with_capacity(row.sites.len());
    for raw in row.sites {
        let site: SiteRow = object(raw.get())?;
        if !permitted_locator(site.url.as_str()) {
            return Err(Denied);
        }
        for raw in &site.observations {
            observations.push(observation(
                raw,
                scope,
                row.registration_id,
                &evidence,
                &site,
            )?);
        }
        sites.push(Site {
            site_id: site.site_id,
            url: site.url,
        });
    }
    Ok(DirectoryRegistration {
        company,
        sites,
        registration: Registration {
            scope,
            candidate_id: row.registration_id,
            name: row.name,
            industry: row.industry,
            establishment,
            location: row.location,
            service_regions: row.service_regions,
            excerpt: row.excerpt,
            evidence,
        },
    })
}

pub(super) fn preview(row: DirectoryCandidate) -> Value {
    let (establishment, head_office_id) = match row.establishment {
        Establishment::Independent => ("independent", None),
        Establishment::HeadOffice => ("head_office", None),
        Establishment::Branch { head_office_id } => ("branch", Some(head_office_id)),
    };
    let region_match = match row.region_match {
        RegionMatch::Location => "location",
        RegionMatch::ServiceRegion => "service_region",
        RegionMatch::Both => "both",
    };
    let sites: Vec<_> = row
        .sites
        .into_iter()
        .map(|s| {
            let identity = match s.identity {
                SiteIdentity::Unconfirmed => "unconfirmed",
                SiteIdentity::Conflict => "conflict",
                SiteIdentity::Official => "official",
            };
            let mut site = json!({"site_id":s.site.site_id, "url":s.site.url, "identity":identity});
            if !s.observations.is_empty() {
                site["observations"] =
                    Value::Array(s.observations.iter().map(preview_observation).collect());
            }
            site
        })
        .collect();
    json!({
        "comparison":row.comparison, "registration_id":row.registration_id, "region_match":region_match,
        "company_id":row.company.as_ref().map(|c| c.company_id),
        "company_name":row.company.and_then(|c| c.name),
        "establishment":establishment, "head_office_id":head_office_id, "sites":sites
    })
}
