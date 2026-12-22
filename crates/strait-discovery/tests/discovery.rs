use std::num::{NonZeroU32, NonZeroU128};

use strait_contract::{Evidence, Id, ResearchTarget, SourceRef, Text};
use strait_discovery::{
    AttemptBudget, CollectionMethod, CollectionRight, Cost, Discovery, DiscoveryError,
    Establishment, FetchFailure, LinkEvidence, LinkObservation, MonitorBlocked, MonitorRequest,
    MonitorTarget, RegionMatch, Registration, Retrieval, SiteIdentity, SitePermission,
    check_monitoring, discover,
};
use strait_policy::{Entry, Grant, Operation, Purpose, Session, WorkScope};

const REGION: &str = "架空市";
const INDUSTRY: &str = "架空の修理業";

fn id(n: u64) -> Id {
    Id::try_from(format!("00000000-0000-4000-8000-{n:012x}")).unwrap()
}

fn text(value: &str) -> Text {
    Text::try_from(value.to_owned()).unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: NonZeroU128::new(1).unwrap(),
        purpose: Purpose::Sales,
        work_id: NonZeroU128::new(2).unwrap(),
    }
}

fn session() -> Session {
    Session {
        actor_id: NonZeroU128::new(3).unwrap(),
        selected_business_id: scope().business_id,
        entry: Entry::Worker,
    }
}

fn grant(session: Session, scope: WorkScope, operation: Operation) -> Option<Grant> {
    Some(Grant {
        actor_id: session.actor_id,
        entry: session.entry,
        scope,
        operation,
    })
}

fn target() -> ResearchTarget {
    ResearchTarget {
        region: text(REGION),
        industry: text(INDUSTRY),
    }
}

fn evidence(source: u64, revision: i32) -> Evidence {
    Evidence {
        source: SourceRef {
            source_id: id(source),
            revision: revision.try_into().unwrap(),
        },
        acquired_at: "2026-12-01T09:00:00+09:00".to_owned().try_into().unwrap(),
        locator: text("架空資料の照合欄"),
        published_at: None,
        period: None,
        usage_terms: text("架空の仕事内で照合"),
    }
}

fn registration(candidate: u64) -> Registration {
    Registration {
        scope: scope(),
        candidate_id: id(candidate),
        name: text("架空の青工房"),
        industry: text(INDUSTRY),
        establishment: Establishment::Independent,
        location: Some(text(REGION)),
        service_regions: Vec::new(),
        excerpt: text("架空市に所在する修理工房です。"),
        evidence: evidence(100 + candidate, 1),
    }
}

fn observation(candidate: u64, site: u64, link_evidence: LinkEvidence) -> LinkObservation {
    LinkObservation {
        scope: scope(),
        candidate_id: id(candidate),
        site_id: id(site),
        method: CollectionMethod::Http,
        link_evidence,
        retrieval: Retrieval::Retrieved,
        evidence: evidence(200 + site, 1),
    }
}

fn search(
    registrations: &[Registration],
    observations: &[LinkObservation],
) -> Result<Discovery, DiscoveryError> {
    discover(
        session(),
        scope(),
        grant(session(), scope(), Operation::ReadWork),
        &target(),
        registrations,
        observations,
    )
}

#[test]
fn region_and_industry_find_same_name_companies_and_a_branch_without_urls() {
    let head = Registration {
        establishment: Establishment::HeadOffice,
        service_regions: vec![text(REGION)],
        ..registration(10)
    };
    let branch = Registration {
        establishment: Establishment::Branch {
            head_office_id: id(10),
        },
        location: Some(text("架空の隣町")),
        service_regions: vec![text(REGION)],
        ..registration(11)
    };
    let other_industry = Registration {
        industry: text("架空の製造業"),
        ..registration(13)
    };
    let other_region = Registration {
        location: Some(text("架空の隣町")),
        ..registration(14)
    };
    let found = search(
        &[
            head.clone(),
            branch.clone(),
            registration(12),
            other_industry,
            other_region,
            head.clone(),
        ],
        &[],
    )
    .unwrap();
    let candidates = found.candidates();
    assert_eq!(candidates.len(), 3);
    assert_eq!(candidates[0].registration, head);
    assert_eq!(candidates[1].registration, branch);
    assert_eq!(candidates[2].registration, registration(12));
    assert_eq!(candidates[0].region_match, RegionMatch::Both);
    assert_eq!(candidates[1].region_match, RegionMatch::ServiceRegion);
    assert_eq!(candidates[2].region_match, RegionMatch::Location);
    assert!(
        candidates
            .iter()
            .all(|candidate| candidate.sites.is_empty())
    );
}

#[test]
fn scope_filters_both_registered_candidates_and_link_observations() {
    let scoped_away = [
        WorkScope {
            business_id: NonZeroU128::new(11).unwrap(),
            ..scope()
        },
        WorkScope {
            work_id: NonZeroU128::new(12).unwrap(),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Acquisition,
            ..scope()
        },
    ];
    let mut registrations = vec![registration(10)];
    let listing = observation(10, 20, LinkEvidence::ThirdPartyListing);
    let mut observations = vec![listing.clone()];
    for other in scoped_away {
        registrations.push(Registration {
            scope: other,
            ..registration(11)
        });
        observations.push(LinkObservation {
            scope: other,
            ..observation(10, 20, LinkEvidence::RegisteredOfficialLink)
        });
    }
    observations.push(observation(11, 21, LinkEvidence::RegisteredOfficialLink));
    let found = search(&registrations, &observations).unwrap();
    assert_eq!(found.candidates().len(), 1);
    let sites = &found.candidates()[0].sites;
    assert_eq!(sites.len(), 1);
    assert_eq!(sites[0].identity, SiteIdentity::Unconfirmed);
    assert_eq!(sites[0].observations, [listing]);
}

#[test]
fn official_registry_link_survives_failed_retrieval_and_keeps_each_source_version() {
    let link = LinkObservation {
        retrieval: Retrieval::NotAttempted,
        ..observation(10, 20, LinkEvidence::RegisteredOfficialLink)
    };
    let failed = LinkObservation {
        retrieval: Retrieval::Failed(FetchFailure::Unavailable),
        evidence: evidence(220, 2),
        ..link.clone()
    };
    let third_party = observation(10, 21, LinkEvidence::ThirdPartyListing);
    let found = search(
        &[registration(10)],
        &[link.clone(), failed.clone(), third_party.clone()],
    )
    .unwrap();
    let sites = &found.candidates()[0].sites;
    assert_eq!(sites[0].identity, SiteIdentity::Official);
    assert_eq!(sites[0].observations, [link, failed]);
    assert_eq!(sites[1].identity, SiteIdentity::Unconfirmed);
    assert_eq!(sites[1].observations, [third_party]);
}

#[test]
fn first_party_identity_requires_a_successful_observation_for_the_exact_branch() {
    let branch = Registration {
        establishment: Establishment::Branch {
            head_office_id: id(10),
        },
        ..registration(11)
    };
    let matching = observation(
        11,
        20,
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id(11),
        },
    );
    let fetched_head = observation(
        11,
        20,
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id(10),
        },
    );
    let unread = LinkObservation {
        retrieval: Retrieval::NotAttempted,
        ..matching.clone()
    };
    for (observations, expected) in [
        (vec![unread], SiteIdentity::Unconfirmed),
        (vec![matching.clone()], SiteIdentity::Official),
        (
            vec![matching.clone(), fetched_head.clone()],
            SiteIdentity::Conflict,
        ),
        (vec![fetched_head, matching], SiteIdentity::Conflict),
    ] {
        let found = search(std::slice::from_ref(&branch), &observations).unwrap();
        assert_eq!(found.candidates()[0].sites[0].identity, expected);
    }
}

#[test]
fn conflicting_registration_versions_are_rejected_and_old_results_retain_their_evidence() {
    let prior = registration(10);
    let corrected = Registration {
        evidence: evidence(110, 2),
        ..prior.clone()
    };
    let original = search(std::slice::from_ref(&prior), &[]).unwrap();
    assert_eq!(
        search(&[prior.clone(), corrected.clone()], &[]),
        Err(DiscoveryError::ConflictingRegistration)
    );
    let newer = search(std::slice::from_ref(&corrected), &[]).unwrap();
    assert_eq!(
        original.candidates()[0].registration.evidence,
        prior.evidence
    );
    assert_eq!(
        newer.candidates()[0].registration.evidence,
        corrected.evidence
    );
}

#[test]
fn discovery_checks_current_read_permission_before_using_records() {
    let own = grant(session(), scope(), Operation::ReadWork);
    let elsewhere = WorkScope {
        work_id: NonZeroU128::new(40).unwrap(),
        ..scope()
    };
    for (current, allowed) in [
        (own, true),
        (None, false),
        (grant(session(), elsewhere, Operation::ReadWork), false),
        (grant(session(), scope(), Operation::RequestResearch), false),
    ] {
        let result = discover(
            session(),
            scope(),
            current,
            &target(),
            &[registration(10)],
            &[],
        );
        if allowed {
            assert_eq!(result.unwrap().candidates().len(), 1);
        } else {
            assert_eq!(result, Err(DiscoveryError::Denied));
        }
    }
}

fn monitoring_case() -> (Discovery, SitePermission, AttemptBudget) {
    let discovery = search(
        &[registration(10), registration(11)],
        &[
            observation(10, 21, LinkEvidence::ThirdPartyListing),
            observation(10, 20, LinkEvidence::RegisteredOfficialLink),
            observation(10, 22, LinkEvidence::RegisteredOfficialLink),
            observation(11, 23, LinkEvidence::RegisteredOfficialLink),
        ],
    )
    .unwrap();
    let site = SitePermission {
        scope: scope(),
        request: MonitorRequest {
            target: MonitorTarget {
                candidate_id: id(10),
                site_id: id(20),
            },
            method: CollectionMethod::Http,
        },
        right: CollectionRight::Allowed,
        cost: Cost::Free,
    };
    let budget = AttemptBudget {
        remaining: 3,
        required: NonZeroU32::new(3).unwrap(),
    };
    (discovery, site, budget)
}

fn check(
    discovery: &Discovery,
    request: MonitorRequest,
    permission: Option<SitePermission>,
    budget: Option<AttemptBudget>,
) -> Result<(), MonitorBlocked> {
    check_monitoring(
        session(),
        grant(session(), scope(), Operation::ReadWork),
        grant(session(), scope(), Operation::RequestResearch),
        discovery,
        request,
        permission,
        budget,
    )
}

#[test]
fn monitoring_checks_the_explicit_candidate_and_site_pair() {
    let (discovery, permit, budget) = monitoring_case();
    assert_eq!(
        check(&discovery, permit.request, Some(permit), Some(budget)),
        Ok(())
    );
    for (candidate, site, reason) in [
        (10, 21, MonitorBlocked::NoOfficialSite),
        (10, 22, MonitorBlocked::NoMatchingPermission),
        (11, 20, MonitorBlocked::NoOfficialSite),
        (11, 23, MonitorBlocked::NoMatchingPermission),
    ] {
        let request = MonitorRequest {
            target: MonitorTarget {
                candidate_id: id(candidate),
                site_id: id(site),
            },
            ..permit.request
        };
        assert_eq!(
            check(&discovery, request, Some(permit), Some(budget)),
            Err(reason)
        );
    }
    let mismatched = SitePermission {
        scope: WorkScope {
            purpose: Purpose::Exploration,
            ..scope()
        },
        ..permit
    };
    assert_eq!(
        check(&discovery, permit.request, Some(mismatched), Some(budget)),
        Err(MonitorBlocked::NoMatchingPermission)
    );
}

#[test]
fn monitoring_rechecks_both_grants_and_disallows_mcp_research_even_with_a_grant() {
    let (discovery, permit, budget) = monitoring_case();
    let actor = session();
    let mcp = Session {
        entry: Entry::Mcp,
        ..actor
    };
    let other_actor = Session {
        actor_id: NonZeroU128::new(88).unwrap(),
        ..actor
    };
    let read = grant(actor, scope(), Operation::ReadWork);
    let research = grant(actor, scope(), Operation::RequestResearch);
    for (actor, read, research, expected) in [
        (actor, read, research, Ok(())),
        (actor, read, None, Err(MonitorBlocked::Denied)),
        (actor, None, research, Err(MonitorBlocked::Denied)),
        (other_actor, read, research, Err(MonitorBlocked::Denied)),
        (
            mcp,
            grant(mcp, scope(), Operation::ReadWork),
            grant(mcp, scope(), Operation::RequestResearch),
            Err(MonitorBlocked::Denied),
        ),
    ] {
        assert_eq!(
            check_monitoring(
                actor,
                read,
                research,
                &discovery,
                permit.request,
                Some(permit),
                Some(budget)
            ),
            expected
        );
    }
}

#[test]
fn http_rendering_and_read_only_interaction_need_independent_permissions() {
    let (discovery, permit, budget) = monitoring_case();
    let methods = [
        CollectionMethod::Http,
        CollectionMethod::Render,
        CollectionMethod::Interact,
    ];
    for requested in methods {
        let request = MonitorRequest {
            method: requested,
            ..permit.request
        };
        for granted in methods {
            let permission = SitePermission {
                request: MonitorRequest {
                    method: granted,
                    ..permit.request
                },
                ..permit
            };
            let expected = if requested == granted {
                Ok(())
            } else {
                Err(MonitorBlocked::NoMatchingPermission)
            };
            assert_eq!(
                check(&discovery, request, Some(permission), Some(budget)),
                expected
            );
        }
    }
}

#[test]
fn monitoring_stops_when_collection_rights_or_free_use_are_unconfirmed() {
    let (discovery, permit, budget) = monitoring_case();
    assert_eq!(
        check(&discovery, permit.request, Some(permit), Some(budget)),
        Ok(())
    );
    assert_eq!(
        check(&discovery, permit.request, None, Some(budget)),
        Err(MonitorBlocked::NoMatchingPermission)
    );
    for right in [
        CollectionRight::Unknown,
        CollectionRight::Denied,
        CollectionRight::Revoked,
    ] {
        let permission = SitePermission { right, ..permit };
        assert_eq!(
            check(&discovery, permit.request, Some(permission), Some(budget)),
            Err(MonitorBlocked::CollectionRight(right))
        );
    }
    for cost in [Cost::Unknown, Cost::Metered] {
        let permission = SitePermission { cost, ..permit };
        assert_eq!(
            check(&discovery, permit.request, Some(permission), Some(budget)),
            Err(MonitorBlocked::Cost(cost))
        );
    }
}

#[test]
fn monitoring_accepts_the_limit_but_stops_before_an_unknown_or_exceeded_budget() {
    let (discovery, permit, budget) = monitoring_case();
    assert_eq!(
        check(&discovery, permit.request, Some(permit), Some(budget)),
        Ok(())
    );
    assert_eq!(
        check(
            &discovery,
            permit.request,
            Some(permit),
            Some(AttemptBudget {
                remaining: 2,
                ..budget
            }),
        ),
        Err(MonitorBlocked::OverBudget)
    );
    assert_eq!(
        check(&discovery, permit.request, Some(permit), None),
        Err(MonitorBlocked::UnknownBudget)
    );
}
