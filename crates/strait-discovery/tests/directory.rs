use std::{
    collections::HashMap,
    num::{NonZeroU32, NonZeroU128},
};

use strait_contract::{Evidence, Id, ResearchTarget, SourceRef, Text};
use strait_discovery::{
    AttemptBudget, CollectionMethod, CollectionRight, Cost, DiscoveryError, Establishment,
    FetchFailure, LinkEvidence, LinkObservation, MonitorBlocked, MonitorRequest, MonitorTarget,
    RegionMatch, Registration, Retrieval, SiteIdentity, SitePermission,
    directory::{
        Capture, CaptureVersion, Company, DirectoryCandidate, DirectoryDiscovery,
        DirectoryObservation, DirectoryPermission, DirectoryRegistration, SavedCapture, Site,
        compare, discover,
    },
    monitoring::{BodyChange, Incomparable, ObservationIssue, RecheckBlocked},
    sales,
};
use strait_policy::{Entry, Grant, Operation, Purpose, Session, WorkScope};

fn id(value: u64) -> Id {
    Id::try_from(format!("00000000-0000-4000-8000-{value:012x}")).unwrap()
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
        entry: Entry::Web,
    }
}

fn read() -> Grant {
    Grant {
        actor_id: session().actor_id,
        entry: session().entry,
        scope: scope(),
        operation: Operation::ReadWork,
    }
}

fn target() -> ResearchTarget {
    ResearchTarget {
        region: text("架空市"),
        industry: text("架空の修理業"),
    }
}

fn evidence(source_id: u64, revision: i32) -> Evidence {
    let day = revision;
    Evidence {
        source: SourceRef {
            source_id: id(source_id),
            revision: revision.try_into().unwrap(),
        },
        acquired_at: format!("2026-12-{day:02}T00:00:00Z").try_into().unwrap(),
        locator: text("架空資料"),
        published_at: None,
        period: None,
        usage_terms: text("架空の仕事内で照合"),
    }
}

fn row(registration_id: u64) -> DirectoryRegistration {
    DirectoryRegistration {
        registration: Registration {
            scope: scope(),
            candidate_id: id(registration_id),
            name: text("架空の青工房"),
            industry: target().industry,
            establishment: Establishment::Independent,
            location: Some(target().region),
            service_regions: vec![],
            excerpt: text("架空名簿の店舗欄"),
            evidence: evidence(100 + registration_id, 1),
        },
        company: None,
        sites: vec![],
    }
}

fn site(site_id: u64, url: &str) -> Site {
    Site {
        site_id: id(site_id),
        url: text(url),
    }
}

fn observe(
    row: &DirectoryRegistration,
    site: &Site,
    source_id: u64,
    link_evidence: LinkEvidence,
    retrieval: Retrieval,
) -> DirectoryObservation {
    DirectoryObservation {
        registration_source: row.registration.evidence.source,
        observation: LinkObservation {
            scope: row.registration.scope,
            candidate_id: row.registration.candidate_id,
            site_id: site.site_id,
            method: CollectionMethod::Http,
            link_evidence,
            retrieval,
            evidence: Evidence {
                locator: site.url.clone(),
                ..evidence(source_id, 1)
            },
        },
    }
}

fn search(
    grant: Option<Grant>,
    rows: &[DirectoryRegistration],
    observations: &[DirectoryObservation],
    ids: &HashMap<Id, Id>,
) -> Result<Vec<DirectoryCandidate>, DiscoveryError> {
    compare(
        session(),
        scope(),
        grant,
        &target(),
        rows,
        observations,
        ids,
    )
}

fn http_permission(
    registration_id: Id,
    site: &Site,
    registration_source: SourceRef,
) -> DirectoryPermission<'_> {
    DirectoryPermission {
        registration_source,
        url: &site.url,
        permission: SitePermission {
            scope: scope(),
            request: MonitorRequest {
                target: MonitorTarget {
                    candidate_id: registration_id,
                    site_id: site.site_id,
                },
                method: CollectionMethod::Http,
            },
            right: CollectionRight::Allowed,
            cost: Cost::Free,
        },
    }
}

fn budget(remaining: u32) -> Option<AttemptBudget> {
    Some(AttemptBudget {
        remaining,
        required: NonZeroU32::new(1).unwrap(),
    })
}

fn check(
    discovery: &DirectoryDiscovery<'_>,
    read_grant: Option<Grant>,
    research_grant: Option<Grant>,
    request: MonitorRequest,
    permission: DirectoryPermission<'_>,
) -> Result<(), MonitorBlocked> {
    discovery.check_monitoring(
        session(),
        read_grant,
        research_grant,
        request,
        Some(permission),
        budget(1),
    )
}

fn research() -> Grant {
    Grant {
        operation: Operation::RequestResearch,
        ..read()
    }
}

fn keep_capture(
    row: &DirectoryRegistration,
    page: &Site,
    record: &DirectoryObservation,
    body: Option<&Text>,
) -> SavedCapture {
    let scope = row.registration.scope;
    let read = Grant { scope, ..read() };
    let research = Grant {
        scope,
        ..research()
    };
    let mut permission = http_permission(
        row.registration.candidate_id,
        page,
        record.registration_source,
    );
    permission.permission.scope = scope;
    permission.permission.request.method = record.observation.method;
    discover(
        session(),
        scope,
        Some(read),
        &target(),
        std::slice::from_ref(row),
        std::slice::from_ref(record),
    )
    .unwrap()
    .save_capture(
        session(),
        Some(read),
        Some(research),
        permission.permission.request,
        Some(permission),
        Capture {
            record,
            url: &page.url,
            body,
        },
    )
    .unwrap()
}

fn saved_version(saved: &SavedCapture) -> CaptureVersion<'_> {
    CaptureVersion {
        source: saved.observation().observation.evidence.source,
        saved: Some(saved),
    }
}

#[test]
fn compares_same_named_stores_with_explicit_companies_and_sites() {
    let head_page = site(30, "https://shops.example/head");
    let branch_page = site(31, "https://shops.example/branch");
    let shared_listing = site(32, "https://shops.example/directory");
    let mut head = row(10);
    head.registration.establishment = Establishment::HeadOffice;
    head.company = Some(Company {
        company_id: id(20),
        name: Some(text("架空の青工房")),
    });
    head.sites = vec![head_page.clone(), shared_listing.clone()];

    let mut branch = row(11);
    branch.registration.establishment = Establishment::Branch {
        head_office_id: id(10),
    };
    branch.registration.location = Some(text("架空隣町"));
    branch.registration.service_regions = vec![target().region];
    branch.company = Some(Company {
        company_id: id(20),
        name: None,
    });
    branch.sites = vec![branch_page.clone(), shared_listing.clone()];

    let mut independent = row(12);
    independent.company = Some(Company {
        company_id: id(21),
        name: Some(text("架空の青工房")),
    });
    let unnamed = row(13);
    let mut outside = row(14);
    outside.registration.industry = text("架空の異業種");

    let official = observe(
        &head,
        &head_page,
        150,
        LinkEvidence::RegisteredOfficialLink,
        Retrieval::NotAttempted,
    );
    let listing = observe(
        &head,
        &shared_listing,
        151,
        LinkEvidence::ThirdPartyListing,
        Retrieval::Retrieved,
    );
    let unrelated_claim = observe(
        &branch,
        &branch_page,
        152,
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id(10),
        },
        Retrieval::Retrieved,
    );
    let rows = [head, branch, independent, unnamed, outside];
    let ids = HashMap::from([
        (id(10), id(40)),
        (id(11), id(41)),
        (id(12), id(42)),
        (id(13), id(43)),
    ]);
    let found = search(
        Some(read()),
        &rows,
        &[official, listing, unrelated_claim],
        &ids,
    )
    .unwrap();

    let registrations: Vec<_> = rows.iter().map(|row| row.registration.clone()).collect();
    let baseline = sales::compare(
        session(),
        scope(),
        Some(read()),
        &target(),
        &registrations,
        &ids,
    )
    .unwrap();
    assert_eq!(found.len(), 4);
    for ((candidate, row), comparison) in found.iter().zip(&rows).zip(baseline) {
        assert_eq!(candidate.comparison, comparison);
        assert_eq!(candidate.registration_id, row.registration.candidate_id);
        assert_eq!(candidate.company, row.company);
        assert_eq!(candidate.establishment, row.registration.establishment);
        assert_eq!(
            candidate.comparison.evidence,
            [row.registration.evidence.clone()]
        );
    }
    assert_eq!(found[0].region_match, RegionMatch::Location);
    assert_eq!(found[1].region_match, RegionMatch::ServiceRegion);
    assert_eq!(found[0].sites[0].site, head_page);
    assert_eq!(found[0].sites[0].identity, SiteIdentity::Official);
    assert_eq!(found[1].sites[0].site, branch_page);
    assert_eq!(found[1].sites[0].identity, SiteIdentity::Conflict);
    assert_eq!(found[0].sites[1].site, shared_listing);
    assert_eq!(found[1].sites[1].site, shared_listing);
    assert_eq!(found[0].sites[1].identity, SiteIdentity::Unconfirmed);
    assert_eq!(found[1].sites[1].identity, SiteIdentity::Unconfirmed);
    assert!(found[1].sites[1].observations.is_empty());
    assert!(found[2].sites.is_empty());
    assert!(found[3].sites.is_empty());
}

#[test]
fn recheck_binds_both_bodies_to_the_selected_registration_and_url() {
    let mut selected = row(10);
    selected.registration.evidence = evidence(110, 2);
    let current = site(30, "https://shops.example/after");
    let old = site(30, "https://shops.example/before");
    selected.sites = vec![current.clone()];
    let mut first = observe(
        &selected,
        &current,
        150,
        LinkEvidence::RegisteredOfficialLink,
        Retrieval::Retrieved,
    );
    first.observation.evidence = Evidence {
        locator: current.url.clone(),
        ..evidence(150, 3)
    };
    let mut second = first.clone();
    second.observation.evidence = Evidence {
        locator: current.url.clone(),
        ..evidence(150, 4)
    };
    let mut before = first.clone();
    before.registration_source = evidence(110, 1).source;
    before.observation.evidence = Evidence {
        locator: old.url.clone(),
        ..evidence(150, 1)
    };
    let directory = discover(
        session(),
        scope(),
        Some(read()),
        &target(),
        std::slice::from_ref(&selected),
        &[before.clone(), first.clone(), second.clone()],
    )
    .unwrap();
    let permission = http_permission(id(10), &current, selected.registration.evidence.source);
    let request = permission.permission.request;
    let original = text("毎週水曜日は休業");
    let revised = text("毎週木曜日は休業");
    let a = Capture {
        record: &first,
        url: &current.url,
        body: Some(&original),
    };
    let b = Capture {
        record: &second,
        url: &current.url,
        body: Some(&revised),
    };
    let mut revoked = permission;
    revoked.permission.right = CollectionRight::Revoked;
    let mut metered = permission;
    metered.permission.cost = Cost::Metered;
    let mut wrong_method = permission;
    wrong_method.permission.request.method = CollectionMethod::Render;
    let stale = http_permission(id(10), &old, before.registration_source);
    for (invalid, expected) in [
        (stale, MonitorBlocked::NoMatchingPermission),
        (
            DirectoryPermission {
                url: &current.url,
                ..stale
            },
            MonitorBlocked::NoMatchingPermission,
        ),
        (
            DirectoryPermission {
                url: &old.url,
                ..permission
            },
            MonitorBlocked::NoMatchingPermission,
        ),
        (wrong_method, MonitorBlocked::NoMatchingPermission),
        (
            revoked,
            MonitorBlocked::CollectionRight(CollectionRight::Revoked),
        ),
        (metered, MonitorBlocked::Cost(Cost::Metered)),
    ] {
        for (grant, reason) in [(Some(read()), expected), (None, MonitorBlocked::Denied)] {
            assert_eq!(
                check(&directory, grant, Some(research()), request, invalid),
                Err(reason)
            );
            assert_eq!(
                directory.recheck(
                    session(),
                    grant,
                    Some(research()),
                    request,
                    Some(invalid),
                    [Some(a), Some(b)]
                ),
                Err(RecheckBlocked::Monitoring(reason))
            );
        }
    }
    assert_eq!(
        check(
            &directory,
            Some(read()),
            Some(research()),
            request,
            permission
        ),
        Ok(())
    );
    assert_eq!(
        directory.check_monitoring(
            session(),
            Some(read()),
            Some(research()),
            request,
            Some(permission),
            budget(0)
        ),
        Err(MonitorBlocked::OverBudget)
    );
    let compare = |grant, left, right| {
        directory.recheck(
            session(),
            grant,
            Some(research()),
            request,
            Some(permission),
            [Some(left), Some(right)],
        )
    };
    let result = compare(Some(read()), a, b).unwrap();
    assert_eq!(result.change, BodyChange::Changed);
    assert_eq!(result.previous_evidence, Some(&first.observation.evidence));
    assert_eq!(
        compare(Some(read()), a, a).unwrap().change,
        BodyChange::Unchanged
    );

    let wrong_version = DirectoryObservation {
        registration_source: before.registration_source,
        ..first.clone()
    };
    let mut unselected = first.clone();
    unselected.observation.evidence = Evidence {
        locator: current.url.clone(),
        ..evidence(150, 5)
    };
    for mismatch in [
        Capture {
            record: &before,
            url: &old.url,
            ..a
        },
        Capture {
            record: &wrong_version,
            ..a
        },
        Capture { url: &old.url, ..a },
        Capture {
            record: &unselected,
            ..a
        },
    ] {
        for pair in [(mismatch, b), (a, mismatch)] {
            assert_eq!(
                compare(Some(read()), pair.0, pair.1),
                Err(RecheckBlocked::ObservationOutsideTarget)
            );
        }
        assert_eq!(
            compare(None, mismatch, b),
            Err(RecheckBlocked::Monitoring(MonitorBlocked::Denied))
        );
    }
}

#[test]
fn reopens_exact_saved_versions_with_their_evidence_and_observation_state() {
    let page = site(30, "https://shops.example/store");
    let mut registered = row(10);
    registered.sites = vec![page.clone()];

    let [before, after, failed, pending, conflicting] = {
        let save = |revision, retrieval, body: Option<&str>| {
            let mut record = observe(
                &registered,
                &page,
                150,
                LinkEvidence::RegisteredOfficialLink,
                retrieval,
            );
            record.observation.evidence = Evidence {
                locator: page.url.clone(),
                ..evidence(150, revision)
            };
            keep_capture(&registered, &page, &record, body.map(text).as_ref())
        };
        [
            save(2, Retrieval::Retrieved, Some("案内の受付時間は9時")),
            save(3, Retrieval::Retrieved, Some("案内の受付時間は10時")),
            save(4, Retrieval::Failed(FetchFailure::RateLimited), None),
            save(5, Retrieval::NotAttempted, None),
            save(2, Retrieval::Retrieved, Some("案内の受付時間は11時")),
        ]
    };
    let observations =
        [&pending, &failed, &after, &before, &before].map(|saved| saved.observation().clone());
    let reopened = discover(
        session(),
        scope(),
        Some(read()),
        &target(),
        std::slice::from_ref(&registered),
        &observations,
    )
    .unwrap();
    let permission = http_permission(id(10), &page, registered.registration.evidence.source);
    let selection = reopened
        .select_monitoring(
            session(),
            Some(read()),
            Some(research()),
            permission.permission.request,
            Some(permission),
            budget(1),
        )
        .unwrap();
    let compare = |versions| {
        let direct = reopened.recheck_saved(
            session(),
            Some(read()),
            Some(research()),
            permission.permission.request,
            Some(permission),
            versions,
        );
        assert_eq!(
            selection.recheck_saved(
                &reopened,
                session(),
                Some(read()),
                Some(research()),
                Some(permission),
                versions
            ),
            direct
        );
        direct
    };

    let pair = [saved_version(&before), saved_version(&after)];
    let changed = compare(pair).unwrap();
    assert_eq!(changed.target, permission.permission.request.target);
    assert_eq!(changed.change, BodyChange::Changed);
    assert_eq!(
        changed.previous_evidence,
        Some(&before.observation().observation.evidence)
    );
    assert_eq!(
        changed.current_evidence,
        Some(&after.observation().observation.evidence)
    );
    assert_eq!(compare(pair), Ok(changed));
    for (end, expected) in [
        (&before, BodyChange::Unchanged),
        (
            &conflicting,
            BodyChange::Incomparable(Incomparable::ConflictingVersion),
        ),
    ] {
        assert_eq!(
            compare([saved_version(&before), saved_version(end)])
                .unwrap()
                .change,
            expected
        );
    }
    for (end, issue) in [
        (
            saved_version(&failed),
            ObservationIssue::Failed(FetchFailure::RateLimited),
        ),
        (saved_version(&pending), ObservationIssue::NotAttempted),
        (
            CaptureVersion {
                source: evidence(150, 6).source,
                saved: None,
            },
            ObservationIssue::Missing,
        ),
    ] {
        let result = compare([saved_version(&before), end]).unwrap();
        assert_eq!(
            result.change,
            BodyChange::Incomparable(Incomparable::Observation {
                previous: None,
                current: Some(issue)
            })
        );
        assert_eq!(
            result.current_evidence,
            end.saved
                .map(|saved| &saved.observation().observation.evidence)
        );
    }

    let wrong_version = CaptureVersion {
        source: evidence(150, 6).source,
        saved: Some(&after),
    };
    assert_eq!(
        compare([saved_version(&before), wrong_version]),
        Err(RecheckBlocked::ObservationOutsideTarget)
    );
}

fn official_directory(row: &DirectoryRegistration) -> DirectoryDiscovery<'_> {
    let scope = row.registration.scope;
    let link = observe(
        row,
        &row.sites[0],
        150,
        LinkEvidence::RegisteredOfficialLink,
        Retrieval::NotAttempted,
    );
    discover(
        session(),
        scope,
        Some(Grant { scope, ..read() }),
        &target(),
        std::slice::from_ref(row),
        &[link],
    )
    .unwrap()
}

#[test]
fn selection_requires_current_permission_and_only_fetching_needs_new_budget() {
    let mut store = row(10);
    store.sites = vec![site(30, "https://shops.example/store")];
    let directory = official_directory(&store);
    let permission = http_permission(id(10), &store.sites[0], store.registration.evidence.source);
    let select = |budget| {
        directory.select_monitoring(
            session(),
            Some(read()),
            Some(research()),
            permission.permission.request,
            Some(permission),
            budget,
        )
    };
    assert_eq!(select(budget(0)), Err(MonitorBlocked::OverBudget));
    let selected = select(budget(1)).unwrap();
    let reopened = official_directory(&store);
    let missing = CaptureVersion {
        source: evidence(150, 2).source,
        saved: None,
    };
    let mut revoked = permission;
    revoked.permission.right = CollectionRight::Revoked;
    for (view, research, grant, expected) in [
        (None, Some(research()), permission, MonitorBlocked::Denied),
        (Some(read()), None, permission, MonitorBlocked::Denied),
        (
            Some(read()),
            Some(research()),
            revoked,
            MonitorBlocked::CollectionRight(CollectionRight::Revoked),
        ),
    ] {
        assert_eq!(
            selected.check_monitoring(&reopened, session(), view, research, Some(grant), budget(1)),
            Err(expected)
        );
        assert_eq!(
            selected.recheck_saved(
                &reopened,
                session(),
                view,
                research,
                Some(grant),
                [missing; 2]
            ),
            Err(RecheckBlocked::Monitoring(expected))
        );
    }
    for (available, expected) in [
        (None, Err(MonitorBlocked::UnknownBudget)),
        (budget(0), Err(MonitorBlocked::OverBudget)),
        (budget(1), Ok(())),
    ] {
        assert_eq!(
            selected.check_monitoring(
                &reopened,
                session(),
                Some(read()),
                Some(research()),
                Some(permission),
                available
            ),
            expected
        );
    }
}

#[test]
fn selection_cannot_follow_a_new_permission_even_without_saved_observations() {
    let mut store = row(10);
    store.sites = vec![site(30, "https://shops.example/store")];
    let permission = http_permission(id(10), &store.sites[0], store.registration.evidence.source);
    let selected = official_directory(&store)
        .select_monitoring(
            session(),
            Some(read()),
            Some(research()),
            permission.permission.request,
            Some(permission),
            budget(1),
        )
        .unwrap();
    let mut other_work = store.clone();
    other_work.registration.scope.work_id = NonZeroU128::new(90).unwrap();
    let mut other_source = store.clone();
    other_source.registration.evidence.source = evidence(111, 1).source;
    let mut corrected = store.clone();
    corrected.registration.evidence.source = evidence(110, 2).source;
    let mut moved = store.clone();
    moved.sites[0].url = text("https://shops.example/after");
    let mut other_store = store.clone();
    other_store.registration.candidate_id = id(11);
    let mut other_site = store.clone();
    other_site.sites[0].site_id = id(31);
    let missing = CaptureVersion {
        source: evidence(150, 2).source,
        saved: None,
    };
    let mismatch = MonitorBlocked::NoMatchingPermission;
    let absent = MonitorBlocked::NoOfficialSite;
    for (row, method, blocked) in [
        (&other_work, CollectionMethod::Http, mismatch),
        (&other_source, CollectionMethod::Http, mismatch),
        (&corrected, CollectionMethod::Http, mismatch),
        (&moved, CollectionMethod::Http, mismatch),
        (&other_store, CollectionMethod::Http, absent),
        (&other_site, CollectionMethod::Http, absent),
        (&store, CollectionMethod::Render, mismatch),
    ] {
        let current = official_directory(row);
        let scope = row.registration.scope;
        let view = Some(Grant { scope, ..read() });
        let research = Some(Grant {
            scope,
            ..research()
        });
        let mut grant = http_permission(
            row.registration.candidate_id,
            &row.sites[0],
            row.registration.evidence.source,
        );
        grant.permission.scope = scope;
        grant.permission.request.method = method;
        let fresh = current
            .select_monitoring(
                session(),
                view,
                research,
                grant.permission.request,
                Some(grant),
                budget(1),
            )
            .unwrap();
        assert_eq!(
            selected.check_monitoring(&current, session(), view, research, Some(grant), budget(1)),
            Err(blocked)
        );
        assert_eq!(
            selected.recheck_saved(
                &current,
                session(),
                view,
                research,
                Some(grant),
                [missing; 2]
            ),
            Err(RecheckBlocked::Monitoring(blocked))
        );
        let result = fresh
            .recheck_saved(
                &current,
                session(),
                view,
                research,
                Some(grant),
                [missing; 2],
            )
            .unwrap();
        assert_eq!(result.target, grant.permission.request.target);
        assert_eq!(
            result.change,
            BodyChange::Incomparable(Incomparable::Observation {
                previous: Some(ObservationIssue::Missing),
                current: Some(ObservationIssue::Missing),
            })
        );
    }
}

#[test]
fn saved_captures_do_not_override_current_permission_or_the_selected_target() {
    let page = site(30, "https://shops.example/after");
    let mut head = row(10);
    head.registration.establishment = Establishment::HeadOffice;
    head.sites = vec![page.clone()];
    let old_site = site(30, "https://shops.example/before");
    let mut old = head.clone();
    old.sites = vec![old_site.clone()];
    head.registration.evidence = evidence(110, 2);

    let mut branch = row(11);
    branch.registration.establishment = Establishment::Branch {
        head_office_id: id(10),
    };
    branch.sites = vec![page.clone()];
    let mut other_work = head.clone();
    other_work.registration.scope.work_id = NonZeroU128::new(90).unwrap();
    let body = text("架空店舗の案内");
    let record = |row: &DirectoryRegistration, site, source_id| {
        let mut record = observe(
            row,
            site,
            source_id,
            LinkEvidence::RegisteredOfficialLink,
            Retrieval::Retrieved,
        );
        record.observation.evidence.acquired_at = evidence(source_id, 3).acquired_at;
        record
    };
    let valid = record(&head, &page, 150);
    let branch_record = record(&branch, &page, 150);
    let mut rendered = record(&head, &page, 151);
    rendered.observation.method = CollectionMethod::Render;
    let wrong_target = [
        keep_capture(
            &other_work,
            &page,
            &record(&other_work, &page, 150),
            Some(&body),
        ),
        keep_capture(&branch, &page, &branch_record, Some(&body)),
        keep_capture(&head, &page, &rendered, Some(&body)),
        keep_capture(&old, &old_site, &record(&old, &old_site, 150), Some(&body)),
    ];
    let saved = keep_capture(&head, &page, &valid, Some(&body));
    let permission = http_permission(id(10), &page, head.registration.evidence.source);
    let request = permission.permission.request;
    let rows = [head, branch];
    let observations = [valid, branch_record, rendered];
    let reopened = discover(
        session(),
        scope(),
        Some(read()),
        &target(),
        &rows,
        &observations,
    )
    .unwrap();
    let same_version = saved_version(&saved);
    assert_eq!(
        reopened
            .recheck_saved(
                session(),
                Some(read()),
                Some(research()),
                request,
                Some(permission),
                [same_version; 2]
            )
            .unwrap()
            .change,
        BodyChange::Unchanged
    );
    for wrong in &wrong_target {
        assert_eq!(
            reopened.recheck_saved(
                session(),
                Some(read()),
                Some(research()),
                request,
                Some(permission),
                [same_version, saved_version(wrong)]
            ),
            Err(RecheckBlocked::ObservationOutsideTarget)
        );
    }

    let capture = Capture {
        record: &observations[0],
        url: &page.url,
        body: Some(&body),
    };
    let mut revoked = permission;
    revoked.permission.right = CollectionRight::Revoked;
    let stale = http_permission(id(10), &old_site, old.registration.evidence.source);
    for (read_grant, research_grant, site_permission, reason) in [
        (None, Some(research()), permission, MonitorBlocked::Denied),
        (Some(read()), None, permission, MonitorBlocked::Denied),
        (
            Some(read()),
            Some(research()),
            revoked,
            MonitorBlocked::CollectionRight(CollectionRight::Revoked),
        ),
        (
            Some(read()),
            Some(research()),
            stale,
            MonitorBlocked::NoMatchingPermission,
        ),
    ] {
        let blocked = RecheckBlocked::Monitoring(reason);
        assert_eq!(
            reopened.save_capture(
                session(),
                read_grant,
                research_grant,
                request,
                Some(site_permission),
                capture
            ),
            Err(blocked)
        );
        let wrong_version = CaptureVersion {
            source: evidence(150, 2).source,
            saved: Some(&saved),
        };
        assert_eq!(
            reopened.recheck_saved(
                session(),
                read_grant,
                research_grant,
                request,
                Some(site_permission),
                [same_version, wrong_version]
            ),
            Err(blocked)
        );
    }
}

#[test]
fn reject_misattributed_records_before_assigning_official_status() {
    let mut selected = row(10);
    selected.registration.evidence = evidence(110, 2);
    let current = site(30, "https://shops.example/after");
    selected.sites = vec![current.clone()];
    let valid = observe(
        &selected,
        &current,
        150,
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id(10),
        },
        Retrieval::Retrieved,
    );
    let mut same_time = valid.clone();
    same_time.observation.evidence.acquired_at = selected.registration.evidence.acquired_at;
    let mut wrong_url = same_time.clone();
    wrong_url.observation.evidence.locator = text("https://shops.example/before");
    let mut listing_as_observation = same_time.clone();
    listing_as_observation.observation.evidence.source = selected.registration.evidence.source;
    let rows = [selected];
    let ids = HashMap::from([(id(10), id(40))]);
    for invalid in [valid, wrong_url, listing_as_observation] {
        let records = [invalid];
        assert_eq!(
            search(Some(read()), &rows, &records, &ids),
            Err(DiscoveryError::ConflictingRegistration)
        );
        assert_eq!(
            discover(session(), scope(), Some(read()), &target(), &rows, &records),
            Err(DiscoveryError::ConflictingRegistration)
        );
    }
    let result = search(Some(read()), &rows, &[same_time], &ids).unwrap();
    assert_eq!(result[0].sites[0].identity, SiteIdentity::Official);
}

#[test]
fn monitoring_uses_the_selected_registration_and_site() {
    let shared = site(30, "https://shops.example/group");
    let other = site(31, "https://shops.example/head");
    let mut head = row(10);
    head.registration.establishment = Establishment::HeadOffice;
    head.sites = vec![shared.clone(), other.clone()];
    let mut branch = row(11);
    branch.registration.establishment = Establishment::Branch {
        head_office_id: head.registration.candidate_id,
    };
    branch.sites = vec![shared.clone()];

    let observations = [
        observe(
            &head,
            &shared,
            150,
            LinkEvidence::RegisteredOfficialLink,
            Retrieval::NotAttempted,
        ),
        observe(
            &head,
            &other,
            151,
            LinkEvidence::RegisteredOfficialLink,
            Retrieval::NotAttempted,
        ),
    ];
    let rows = [head, branch];
    let ids = HashMap::from([(id(10), id(40)), (id(11), id(41))]);
    let compared = search(Some(read()), &rows, &observations, &ids).unwrap();
    let discovery = discover(
        session(),
        scope(),
        Some(read()),
        &target(),
        &rows,
        &observations,
    )
    .unwrap();
    let source = rows[0].registration.evidence.source;
    let allowed = http_permission(compared[0].registration_id, &shared, source);
    let destination_id = http_permission(compared[0].comparison.candidate_id, &shared, source);
    let branch = http_permission(
        compared[1].registration_id,
        &shared,
        rows[1].registration.evidence.source,
    );
    let unselected = http_permission(compared[0].registration_id, &other, source);
    for (request, permission, expected) in [
        (allowed.permission.request, allowed, Ok(())),
        (
            destination_id.permission.request,
            destination_id,
            Err(MonitorBlocked::NoOfficialSite),
        ),
        (
            branch.permission.request,
            branch,
            Err(MonitorBlocked::NoOfficialSite),
        ),
        (
            unselected.permission.request,
            allowed,
            Err(MonitorBlocked::NoMatchingPermission),
        ),
    ] {
        assert_eq!(
            check(
                &discovery,
                Some(read()),
                Some(research()),
                request,
                permission
            ),
            expected,
            "{request:?}"
        );
    }

    for (read_grant, research_grant) in [(None, Some(research())), (Some(read()), None)] {
        assert_eq!(
            check(
                &discovery,
                read_grant,
                research_grant,
                allowed.permission.request,
                allowed
            ),
            Err(MonitorBlocked::Denied)
        );
    }
}

#[test]
fn new_link_version_does_not_inherit_success_and_keeps_its_fetch_failure() {
    let previous_site = site(30, "https://shops.example/before");
    let current_site = site(30, "https://shops.example/after");
    let removed_site = site(31, "https://shops.example/obsolete");
    let mut previous = row(10);
    previous.sites = vec![previous_site.clone(), removed_site.clone()];
    let mut current = previous.clone();
    current.registration.evidence = evidence(110, 2);
    current.registration.excerpt = text("訂正後の架空名簿の店舗欄");
    current.sites = vec![current_site.clone()];

    let success = observe(
        &previous,
        &previous_site,
        150,
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id(10),
        },
        Retrieval::Retrieved,
    );
    let mut failure = observe(
        &current,
        &current_site,
        151,
        LinkEvidence::FirstPartyIdentity {
            reported_candidate_id: id(10),
        },
        Retrieval::Failed(FetchFailure::RateLimited),
    );
    let mut detached = observe(
        &current,
        &removed_site,
        152,
        LinkEvidence::RegisteredOfficialLink,
        Retrieval::NotAttempted,
    );
    // 名簿の訂正と、訂正後の観測資料の版番号は別々に進む。
    let observed_at = "2026-12-03T00:00:00Z".to_owned().try_into().unwrap();
    failure.observation.evidence.acquired_at = observed_at;
    detached.observation.evidence.acquired_at = observed_at;
    let corrected_at = current.registration.evidence.acquired_at.as_datetime();
    assert!(success.observation.evidence.acquired_at.as_datetime() < corrected_at);
    assert!(failure.observation.evidence.acquired_at.as_datetime() > corrected_at);

    let observations = [failure.clone(), detached, success.clone()];
    let old_result = search(
        Some(read()),
        std::slice::from_ref(&previous),
        &observations,
        &HashMap::from([(id(10), id(40))]),
    )
    .unwrap();
    let current_result = search(
        Some(read()),
        std::slice::from_ref(&current),
        &observations,
        &HashMap::from([(id(10), id(41))]),
    )
    .unwrap();
    for (row, expected) in [
        (&previous, Ok(())),
        (&current, Err(MonitorBlocked::NoOfficialSite)),
    ] {
        let discovery = discover(
            session(),
            scope(),
            Some(read()),
            &target(),
            std::slice::from_ref(row),
            &observations,
        )
        .unwrap();
        let permission = http_permission(
            row.registration.candidate_id,
            &row.sites[0],
            row.registration.evidence.source,
        );
        assert_eq!(
            check(
                &discovery,
                Some(read()),
                Some(research()),
                permission.permission.request,
                permission
            ),
            expected
        );
    }
    let [before] = old_result.as_slice() else {
        panic!("旧版の店舗は1件")
    };
    let [after] = current_result.as_slice() else {
        panic!("新版の店舗は1件")
    };
    assert_eq!(before.registration_id, after.registration_id);
    assert_ne!(
        before.comparison.candidate_id,
        after.comparison.candidate_id
    );
    assert_eq!(before.comparison.evidence, [previous.registration.evidence]);
    assert_eq!(after.comparison.evidence, [current.registration.evidence]);
    assert_eq!(before.sites.len(), 2);
    assert_eq!(before.sites[0].site, previous_site);
    assert_eq!(before.sites[0].identity, SiteIdentity::Official);
    assert_eq!(before.sites[0].observations, [success.observation]);
    assert_eq!(after.sites.len(), 1);
    assert_eq!(after.sites[0].site, current_site);
    assert_eq!(after.sites[0].identity, SiteIdentity::Unconfirmed);
    assert_eq!(after.sites[0].observations, [failure.observation]);
}

#[test]
fn ignores_other_work_and_checks_current_permission_before_conflicts() {
    let mut local = row(10);
    let page = site(30, "https://shops.example/local");
    local.sites = vec![page.clone()];
    let mut foreign = local.clone();
    foreign.registration.scope = WorkScope {
        business_id: NonZeroU128::new(90).unwrap(),
        ..scope()
    };
    foreign.registration.name = text("別の仕事の店舗名");
    foreign.sites[0].url = text("https://shops.example/foreign");
    let foreign_observation = observe(
        &foreign,
        &page,
        150,
        LinkEvidence::RegisteredOfficialLink,
        Retrieval::Retrieved,
    );
    let ids = HashMap::from([(id(10), id(40))]);
    let found = search(
        Some(read()),
        &[foreign.clone(), local.clone()],
        &[foreign_observation],
        &ids,
    )
    .unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!(found[0].comparison.name, local.registration.name);
    assert_eq!(found[0].sites[0].site, page);
    assert_eq!(found[0].sites[0].identity, SiteIdentity::Unconfirmed);

    let foreign_grant = Grant {
        scope: foreign.registration.scope,
        ..read()
    };
    foreign.registration.scope = scope();
    let inconsistent = [foreign, local];
    assert_eq!(
        discover(session(), scope(), None, &target(), &inconsistent, &[]),
        Err(DiscoveryError::Denied)
    );
    assert_eq!(
        search(None, &inconsistent, &[], &ids),
        Err(DiscoveryError::Denied)
    );
    assert_eq!(
        search(Some(foreign_grant), &inconsistent, &[], &ids),
        Err(DiscoveryError::Denied),
    );
    assert_eq!(
        search(Some(read()), &inconsistent, &[], &ids),
        Err(DiscoveryError::ConflictingRegistration),
    );
}

#[test]
fn identical_replays_keep_one_store_and_one_observation() {
    let mut registered = row(10);
    let page = site(30, "https://shops.example/store");
    registered.sites = vec![page.clone()];
    let observed = observe(
        &registered,
        &page,
        150,
        LinkEvidence::ThirdPartyListing,
        Retrieval::Retrieved,
    );
    let ids = HashMap::from([(id(10), id(40))]);
    let rows = [registered.clone(), registered];
    let observations = [observed.clone(), observed];
    let found = search(Some(read()), &rows, &observations, &ids).unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!(found[0].sites[0].observations.len(), 1);

    let mut conflicting = observations;
    conflicting[1].observation.retrieval = Retrieval::Failed(FetchFailure::UnexpectedContent);
    assert_eq!(
        search(Some(read()), &rows, &conflicting, &ids),
        Err(DiscoveryError::ConflictingRegistration),
    );
}

#[test]
fn rejects_conflicting_relationships_and_candidate_id_aliases() {
    let mut head = row(10);
    head.registration.establishment = Establishment::HeadOffice;
    head.company = Some(Company {
        company_id: id(20),
        name: Some(text("架空の青工房")),
    });
    head.sites = vec![site(30, "https://shops.example/group")];
    let mut branch = row(11);
    branch.registration.establishment = Establishment::Branch {
        head_office_id: id(10),
    };
    branch.company = head.company.clone();
    branch.sites = head.sites.clone();
    let ids = HashMap::from([(id(10), id(40)), (id(11), id(41))]);
    assert_eq!(
        search(Some(read()), &[head.clone(), branch.clone()], &[], &ids)
            .unwrap()
            .len(),
        2
    );

    let mut wrong_company = branch.clone();
    wrong_company.company.as_mut().unwrap().company_id = id(21);
    let mut wrong_url = branch.clone();
    wrong_url.sites[0].url = text("https://shops.example/different");
    let mut wrong_role = head.clone();
    wrong_role.registration.establishment = Establishment::Independent;
    for rows in [
        [head.clone(), wrong_company],
        [head.clone(), wrong_url],
        [wrong_role, branch.clone()],
    ] {
        assert_eq!(
            search(Some(read()), &rows, &[], &ids),
            Err(DiscoveryError::ConflictingRegistration),
        );
    }
    let aliases = HashMap::from([(id(10), id(11)), (id(11), id(41))]);
    assert_eq!(
        search(Some(read()), &[head, branch], &[], &aliases),
        Err(DiscoveryError::ConflictingRegistration),
    );
}
