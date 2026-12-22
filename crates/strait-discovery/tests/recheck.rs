use std::num::{NonZeroU32, NonZeroU128};

use strait_contract::{Evidence, Id, ResearchTarget, SourceRef, Text};
use strait_discovery::monitoring::{
    BodyChange, Incomparable, ObservationIssue, RecheckBlocked, RecheckObservation, RecheckRequest,
    RecheckResult, recheck,
};
use strait_discovery::{
    AttemptBudget, CollectionMethod, CollectionRight, Cost, Discovery, Establishment, FetchFailure,
    LinkEvidence, LinkObservation, MonitorBlocked, MonitorRequest, MonitorTarget, Registration,
    Retrieval, SitePermission, check_monitoring, discover,
};
use strait_policy::{Entry, Grant, Operation, Purpose, Session, WorkScope};

fn id(n: u64) -> Id {
    format!("00000000-0000-4000-8000-{n:012x}")
        .try_into()
        .unwrap()
}

fn text(value: &str) -> Text {
    value.to_owned().try_into().unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: NonZeroU128::new(1).unwrap(),
        purpose: Purpose::Sales,
        work_id: NonZeroU128::new(2).unwrap(),
    }
}

fn evidence(revision: i32, acquired_at: &str) -> Evidence {
    Evidence {
        source: SourceRef {
            source_id: id(31),
            revision: revision.try_into().unwrap(),
        },
        acquired_at: acquired_at.to_owned().try_into().unwrap(),
        locator: text("架空工房の公式案内"),
        published_at: None,
        period: None,
        usage_terms: text("架空の業務内で照合"),
    }
}

fn observation(revision: i32, acquired_at: &str) -> LinkObservation {
    LinkObservation {
        scope: scope(),
        candidate_id: id(11),
        site_id: id(21),
        method: CollectionMethod::Http,
        link_evidence: LinkEvidence::RegisteredOfficialLink,
        retrieval: Retrieval::Retrieved,
        evidence: evidence(revision, acquired_at),
    }
}

fn pair() -> [LinkObservation; 2] {
    [
        observation(1, "2026-12-01T09:00:00+09:00"),
        observation(2, "2026-12-02T09:00:00+09:00"),
    ]
}

fn captured<'a>(link: &'a LinkObservation, body: &'a Text) -> Option<RecheckObservation<'a>> {
    Some(RecheckObservation {
        link,
        body: Some(body),
    })
}

struct Case {
    session: Session,
    read: Option<Grant>,
    research: Option<Grant>,
    discovery: Discovery,
    permission: SitePermission,
}

impl Case {
    fn new() -> Self {
        let session = Session {
            actor_id: NonZeroU128::new(3).unwrap(),
            selected_business_id: scope().business_id,
            entry: Entry::Worker,
        };
        let grant = |operation| {
            Some(Grant {
                actor_id: session.actor_id,
                entry: session.entry,
                scope: scope(),
                operation,
            })
        };
        let [previous, _] = pair();
        let criteria = ResearchTarget {
            region: text("架空市"),
            industry: text("架空の修理業"),
        };
        let registration = Registration {
            scope: scope(),
            candidate_id: previous.candidate_id,
            name: text("架空の青工房"),
            industry: criteria.industry.clone(),
            establishment: Establishment::Independent,
            location: Some(criteria.region.clone()),
            service_regions: Vec::new(),
            excerpt: text("架空市にある修理工房の公式案内です。"),
            evidence: previous.evidence.clone(),
        };
        let discovered = discover(
            session,
            scope(),
            grant(Operation::ReadWork),
            &criteria,
            &[registration],
            &[
                previous.clone(),
                LinkObservation {
                    site_id: id(22),
                    ..previous
                },
            ],
        )
        .unwrap();
        Self {
            session,
            read: grant(Operation::ReadWork),
            research: grant(Operation::RequestResearch),
            discovery: discovered,
            permission: SitePermission {
                scope: scope(),
                request: MonitorRequest {
                    target: MonitorTarget {
                        candidate_id: id(11),
                        site_id: id(21),
                    },
                    method: CollectionMethod::Http,
                },
                right: CollectionRight::Allowed,
                cost: Cost::Free,
            },
        }
    }

    fn run<'a>(
        &self,
        previous: Option<RecheckObservation<'a>>,
        current: Option<RecheckObservation<'a>>,
    ) -> Result<RecheckResult<'a>, RecheckBlocked> {
        recheck(
            self.session,
            self.read,
            self.research,
            &self.discovery,
            RecheckRequest {
                monitor: self.permission.request,
                previous,
                current,
            },
            Some(self.permission),
        )
    }
}

#[test]
fn compares_only_the_selected_official_body_and_preserves_both_evidence_versions() {
    let case = Case::new();
    let [previous, mut current] = pair();
    current.link_evidence = LinkEvidence::FirstPartyIdentity {
        reported_candidate_id: current.candidate_id,
    };
    let before = text("架空工房の案内");
    let after = text("架空工房の新しい案内");

    for (now, expected) in [
        (&after, BodyChange::Changed),
        (&before, BodyChange::Unchanged),
    ] {
        let result = case
            .run(captured(&previous, &before), captured(&current, now))
            .unwrap();
        assert_eq!(
            result,
            RecheckResult {
                target: case.permission.request.target,
                previous_evidence: Some(&previous.evidence),
                current_evidence: Some(&current.evidence),
                change: expected,
            }
        );
    }

    let replay = captured(&previous, &before);
    assert_eq!(
        case.run(replay, replay).unwrap().change,
        BodyChange::Unchanged
    );
}

#[test]
fn reports_conflicting_evidence_for_the_same_version_and_body() {
    let case = Case::new();
    let [previous, later] = pair();
    let body = text("架空工房の案内");

    for (field, evidence) in [
        (
            "locator",
            Evidence {
                locator: text("架空工房の別の案内"),
                ..previous.evidence.clone()
            },
        ),
        (
            "acquired_at",
            Evidence {
                acquired_at: later.evidence.acquired_at,
                ..previous.evidence.clone()
            },
        ),
        (
            "usage_terms",
            Evidence {
                usage_terms: text("架空の社内だけで保管"),
                ..previous.evidence.clone()
            },
        ),
    ] {
        let current = LinkObservation {
            evidence,
            ..previous.clone()
        };
        let result = case
            .run(captured(&previous, &body), captured(&current, &body))
            .unwrap();
        assert_eq!(
            result,
            RecheckResult {
                target: case.permission.request.target,
                previous_evidence: Some(&previous.evidence),
                current_evidence: Some(&current.evidence),
                change: BodyChange::Incomparable(Incomparable::ConflictingVersion),
            },
            "{field}"
        );
    }
}

#[test]
fn reports_missing_not_attempted_and_failed_by_side_without_losing_evidence() {
    let case = Case::new();
    let [previous, mut current] = pair();
    let body = text("架空工房の案内");

    for (retrieval, problem) in [
        (Retrieval::NotAttempted, ObservationIssue::NotAttempted),
        (
            Retrieval::Failed(FetchFailure::RateLimited),
            ObservationIssue::Failed(FetchFailure::RateLimited),
        ),
    ] {
        current.retrieval = retrieval;
        let result = case.run(None, captured(&current, &body)).unwrap();
        assert_eq!(result.previous_evidence, None);
        assert_eq!(result.current_evidence, Some(&current.evidence));
        assert_eq!(
            result.change,
            BodyChange::Incomparable(Incomparable::Observation {
                previous: Some(ObservationIssue::Missing),
                current: Some(problem),
            })
        );
    }

    current.retrieval = Retrieval::Retrieved;
    let result = case
        .run(
            Some(RecheckObservation {
                link: &previous,
                body: None,
            }),
            captured(&current, &body),
        )
        .unwrap();
    assert_eq!(
        result.change,
        BodyChange::Incomparable(Incomparable::Observation {
            previous: Some(ObservationIssue::MissingBody),
            current: None,
        })
    );
}

#[test]
fn refuses_other_work_and_candidate_or_site_on_both_sides() {
    let case = Case::new();
    let [previous, current] = pair();
    let body = text("架空工房の案内");
    let wrong_work = LinkObservation {
        scope: WorkScope {
            work_id: NonZeroU128::new(90).unwrap(),
            ..scope()
        },
        ..current.clone()
    };
    let wrong_candidate = LinkObservation {
        candidate_id: id(12),
        ..current.clone()
    };
    let other_official_site = LinkObservation {
        site_id: id(22),
        ..current.clone()
    };

    for foreign in [&wrong_work, &wrong_candidate, &other_official_site] {
        let foreign = captured(foreign, &body);
        for (before, after) in [
            (foreign, captured(&current, &body)),
            (captured(&previous, &body), foreign),
        ] {
            assert_eq!(
                case.run(before, after),
                Err(RecheckBlocked::ObservationOutsideTarget)
            );
        }
    }
}

#[test]
fn rechecks_live_grants_and_site_permission_before_returning_evidence() {
    let mut case = Case::new();
    let [previous, current] = pair();
    let body = text("架空工房の案内");
    let (before, after) = (captured(&previous, &body), captured(&current, &body));
    assert!(case.run(before, after).is_ok());

    let read = case.read.take();
    assert_eq!(
        case.run(before, after),
        Err(RecheckBlocked::Monitoring(MonitorBlocked::Denied))
    );
    case.read = read;

    let research = case.research.take();
    assert_eq!(
        case.run(before, after),
        Err(RecheckBlocked::Monitoring(MonitorBlocked::Denied))
    );
    case.research = research;
    case.permission.right = CollectionRight::Revoked;
    assert_eq!(
        case.run(before, after),
        Err(RecheckBlocked::Monitoring(MonitorBlocked::CollectionRight(
            CollectionRight::Revoked
        )))
    );
}

#[test]
fn compares_only_observations_from_the_permitted_collection_method() {
    let mut case = Case::new();
    let body = text("架空工房の案内");
    let methods = [
        CollectionMethod::Http,
        CollectionMethod::Render,
        CollectionMethod::Interact,
    ];
    for permitted in methods {
        case.permission.request.method = permitted;
        for previous_method in methods {
            for current_method in methods {
                let [mut previous, mut current] = pair();
                previous.method = previous_method;
                current.method = current_method;
                let result = case.run(captured(&previous, &body), captured(&current, &body));
                if previous_method == permitted && current_method == permitted {
                    assert_eq!(result.unwrap().change, BodyChange::Unchanged);
                } else {
                    assert_eq!(result, Err(RecheckBlocked::ObservationOutsideTarget));
                }
            }
        }
    }
}

#[test]
fn after_the_last_attempt_rejects_new_acquisition_and_reports_captured_results() {
    let case = Case::new();
    let check_acquisition = |remaining| {
        check_monitoring(
            case.session,
            case.read,
            case.research,
            &case.discovery,
            case.permission.request,
            Some(case.permission),
            Some(AttemptBudget {
                remaining,
                required: NonZeroU32::MIN,
            }),
        )
    };
    assert_eq!(check_acquisition(1), Ok(()));

    let [previous, current] = pair();
    let before = text("架空工房の案内");
    let after = text("架空工房の新しい案内");
    assert_eq!(check_acquisition(0), Err(MonitorBlocked::OverBudget));
    assert_eq!(
        case.run(captured(&previous, &before), captured(&current, &after)),
        Ok(RecheckResult {
            target: case.permission.request.target,
            previous_evidence: Some(&previous.evidence),
            current_evidence: Some(&current.evidence),
            change: BodyChange::Changed,
        })
    );

    let failed = LinkObservation {
        retrieval: Retrieval::Failed(FetchFailure::RateLimited),
        ..current
    };
    assert_eq!(
        case.run(
            captured(&previous, &before),
            Some(RecheckObservation {
                link: &failed,
                body: None,
            }),
        ),
        Ok(RecheckResult {
            target: case.permission.request.target,
            previous_evidence: Some(&previous.evidence),
            current_evidence: Some(&failed.evidence),
            change: BodyChange::Incomparable(Incomparable::Observation {
                previous: None,
                current: Some(ObservationIssue::Failed(FetchFailure::RateLimited)),
            }),
        })
    );
}

#[test]
fn third_party_listing_cannot_supply_official_text_and_conflicting_identity_blocks() {
    let case = Case::new();
    let [previous, mut current] = pair();
    let body = text("架空工房の案内");
    current.link_evidence = LinkEvidence::ThirdPartyListing;
    let result = case
        .run(captured(&previous, &body), captured(&current, &body))
        .unwrap();
    assert_eq!(
        result.change,
        BodyChange::Incomparable(Incomparable::Observation {
            previous: None,
            current: Some(ObservationIssue::UnconfirmedIdentity),
        })
    );

    current.link_evidence = LinkEvidence::FirstPartyIdentity {
        reported_candidate_id: id(12),
    };
    assert_eq!(
        case.run(captured(&previous, &body), captured(&current, &body)),
        Err(RecheckBlocked::ConflictingIdentity)
    );
}

#[test]
fn does_not_report_change_for_other_sources_conflicting_versions_or_wrong_order() {
    let case = Case::new();
    let [previous, current] = pair();
    let before = text("架空工房の案内");
    let after = text("架空工房の新しい案内");
    let other_source = LinkObservation {
        evidence: Evidence {
            source: SourceRef {
                source_id: id(32),
                ..current.evidence.source
            },
            ..current.evidence.clone()
        },
        ..current.clone()
    };
    let same_version = observation(1, "2026-12-02T09:00:00+09:00");
    let earlier_same_version = observation(1, "2026-11-30T09:00:00+09:00");
    let same_instant = observation(2, "2026-12-01T00:00:00Z");
    let older_version_with_later_time = observation(1, "2026-12-03T09:00:00+09:00");

    for (previous, current, current_body, expected) in [
        (
            &previous,
            &other_source,
            &after,
            Incomparable::DifferentSources,
        ),
        (
            &previous,
            &same_version,
            &after,
            Incomparable::ConflictingVersion,
        ),
        (
            &previous,
            &earlier_same_version,
            &after,
            Incomparable::ConflictingVersion,
        ),
        (
            &previous,
            &earlier_same_version,
            &before,
            Incomparable::OutOfOrder,
        ),
        (&current, &previous, &after, Incomparable::OutOfOrder),
        (&previous, &same_instant, &after, Incomparable::OutOfOrder),
        (
            &current,
            &older_version_with_later_time,
            &after,
            Incomparable::OutOfOrder,
        ),
    ] {
        assert_eq!(
            case.run(captured(previous, &before), captured(current, current_body))
                .unwrap()
                .change,
            BodyChange::Incomparable(expected)
        );
    }
}
