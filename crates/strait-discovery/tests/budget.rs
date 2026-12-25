use std::num::{NonZeroU32, NonZeroU128};

use strait_contract::{Evidence, Id, ResearchTarget, SourceRef, Text};
use strait_discovery::{
    CollectionMethod, CollectionRight, Cost, Establishment, LinkEvidence, LinkObservation,
    MonitorBlocked, MonitorRequest, MonitorTarget, Registration, Retrieval, SitePermission,
    budget::{
        Hold, MediumBudget, Period, Planner, Progress, Purpose, RetryWindow, Selection, plan,
    },
    directory::{
        DirectoryDiscovery, DirectoryObservation, DirectoryPermission, DirectoryRegistration, Site,
        discover,
    },
};
use strait_policy::{Entry, Grant, Operation, Session, WorkScope};

const OVER: Result<(), Hold> = Err(Hold::Monitoring(MonitorBlocked::OverBudget));
const UNKNOWN: Result<(), Hold> = Err(Hold::Monitoring(MonitorBlocked::UnknownBudget));
const NOW: u64 = 100;

fn failed(count: u32, failed_at_secs: u64, wait_secs: u64, max_wait_secs: u64) -> Progress {
    Progress::Failed {
        count: NonZeroU32::new(count).unwrap(),
        retry: Some(RetryWindow {
            failed_at_secs,
            wait_secs,
            max_wait_secs,
        }),
    }
}

fn immediate_failure(count: u32) -> Progress {
    failed(count, NOW, 0, 0)
}

fn id(value: u32) -> Id {
    Id::try_from(format!("00000000-0000-4000-8000-{value:012x}")).unwrap()
}

fn text(value: &str) -> Text {
    Text::try_from(value.to_owned()).unwrap()
}

fn session() -> Session {
    Session {
        actor_id: NonZeroU128::new(1).unwrap(),
        selected_business_id: NonZeroU128::new(2).unwrap(),
        entry: Entry::Worker,
    }
}

fn grant(operation: Operation) -> Grant {
    Grant {
        actor_id: session().actor_id,
        entry: session().entry,
        scope: WorkScope {
            business_id: session().selected_business_id,
            purpose: strait_policy::Purpose::Sales,
            work_id: NonZeroU128::new(3).unwrap(),
        },
        operation,
    }
}

fn evidence(source: u32, locator: Text) -> Evidence {
    Evidence {
        source: SourceRef {
            source_id: id(source),
            revision: 1.try_into().unwrap(),
        },
        acquired_at: "2026-12-01T00:00:00Z".to_owned().try_into().unwrap(),
        locator,
        published_at: None,
        period: None,
        usage_terms: text("架空の仕事内で照合"),
    }
}

fn rows() -> [DirectoryRegistration; 3] {
    [1, 2, 3].map(|n| DirectoryRegistration {
        registration: Registration {
            scope: grant(Operation::ReadWork).scope,
            candidate_id: id(n),
            name: text("架空の青工房"),
            industry: text("修理業"),
            establishment: Establishment::Independent,
            location: Some(text("架空市")),
            service_regions: vec![],
            excerpt: text("架空名簿の店舗欄"),
            evidence: evidence(10 + n, text("架空名簿")),
        },
        company: None,
        sites: vec![Site {
            site_id: id(20 + n),
            url: text(&format!("https://shops.example/{n}")),
        }],
    })
}

fn select(row: &DirectoryRegistration) -> Selection<'_> {
    let request = MonitorRequest {
        target: MonitorTarget {
            candidate_id: row.registration.candidate_id,
            site_id: row.sites[0].site_id,
        },
        method: CollectionMethod::Http,
    };
    Selection {
        request,
        permission: Some(DirectoryPermission {
            registration_source: row.registration.evidence.source,
            url: &row.sites[0].url,
            permission: SitePermission {
                scope: row.registration.scope,
                request,
                right: CollectionRight::Allowed,
                cost: Cost::Free,
            },
        }),
        medium_id: id(50),
        purpose: Purpose::Mandatory,
        quality_verified: true,
        required: NonZeroU32::MIN,
        progress: Progress::Initial,
        attempt_limit: Some(2),
    }
}

fn directory(rows: &[DirectoryRegistration; 3]) -> DirectoryDiscovery<'_> {
    let original = grant(Operation::ReadWork);
    let records = std::array::from_fn::<_, 3, _>(|i| {
        let row = &rows[i];
        DirectoryObservation {
            registration_source: row.registration.evidence.source,
            observation: LinkObservation {
                scope: original.scope,
                candidate_id: row.registration.candidate_id,
                site_id: row.sites[0].site_id,
                method: CollectionMethod::Http,
                retrieval: Retrieval::NotAttempted,
                link_evidence: LinkEvidence::RegisteredOfficialLink,
                evidence: evidence(30 + i as u32, row.sites[0].url.clone()),
            },
        }
    });
    discover(
        session(),
        original.scope,
        Some(original),
        &ResearchTarget {
            region: text("架空市"),
            industry: text("修理業"),
        },
        rows,
        &records,
    )
    .unwrap()
}

fn evaluate(
    rows: &[DirectoryRegistration; 3],
    budgets: &[MediumBudget],
    items: &[Selection<'_>],
    read: Option<Grant>,
    research: Option<Grant>,
) -> Vec<Result<(), Hold>> {
    plan(
        session(),
        read,
        research,
        &directory(rows),
        budgets,
        Some(NOW),
        items,
    )
}

fn batch(planner: &mut Planner<'_>, items: &[Selection<'_>]) -> Vec<Result<(), Hold>> {
    batch_at(planner, Some(NOW), items)
}

fn batch_at(
    planner: &mut Planner<'_>,
    now: Option<u64>,
    items: &[Selection<'_>],
) -> Vec<Result<(), Hold>> {
    planner.plan(
        session(),
        Some(grant(Operation::ReadWork)),
        Some(grant(Operation::RequestResearch)),
        now,
        items,
    )
}

fn check(
    rows: &[DirectoryRegistration; 3],
    budgets: &[MediumBudget],
    items: &[Selection<'_>],
) -> Vec<Result<(), Hold>> {
    evaluate(
        rows,
        budgets,
        items,
        Some(grant(Operation::ReadWork)),
        Some(grant(Operation::RequestResearch)),
    )
}

fn budget(total: u32, mandatory: u32, exploration: u32) -> MediumBudget {
    let day = Period {
        total: Some(total),
        mandatory: Some(mandatory),
        exploration: Some(exploration),
    };
    MediumBudget {
        medium_id: id(50),
        day,
        month: day,
    }
}

#[test]
fn limits_both_periods_in_selection_order_without_spending_on_rejection() {
    let rows = rows();
    let [mut a, b, _] = rows.each_ref().map(select);
    for monthly in [true, false] {
        let mut limits = budget(3, 3, 0);
        let period = if monthly {
            &mut limits.month
        } else {
            &mut limits.day
        };
        period.total = Some(1);
        a.required = NonZeroU32::MIN;
        assert_eq!(check(&rows, &[limits], &[b, a]), [Ok(()), OVER]);
        a.required = NonZeroU32::new(2).unwrap();
        assert_eq!(check(&rows, &[limits], &[a, b]), [OVER, Ok(())]);
    }
    assert_eq!(check(&rows, &[budget(2, 2, 0)], &[a, b]), [Ok(()), OVER]);
}

#[test]
fn exploration_preserves_mandatory_capacity_in_each_period() {
    let rows = rows();
    let [mut a, mut b, c] = rows.each_ref().map(select);
    a.purpose = Purpose::Exploration;
    b.purpose = Purpose::Exploration;
    for (day, month) in [(2, 3), (3, 2)] {
        let mut limits = budget(day, 1, u32::MAX);
        limits.month.total = Some(month);
        assert_eq!(check(&rows, &[limits], &[a, b, c]), [Ok(()), OVER, Ok(())]);
        assert_eq!(check(&rows, &[limits], &[c, a, b]), [Ok(()), Ok(()), OVER]);
    }
    let mut limits = budget(4, 1, 1);
    assert_eq!(check(&rows, &[limits], &[a, b, c]), [Ok(()), OVER, Ok(())]);
    limits.month.exploration = Some(0);
    assert_eq!(check(&rows, &[limits], &[a, c]), [OVER, Ok(())]);
    limits.month.exploration = None;
    assert_eq!(check(&rows, &[limits], &[a, c]), [UNKNOWN, Ok(())]);
    limits.day.mandatory = None;
    assert_eq!(check(&rows, &[limits], &[a, c]), [UNKNOWN, UNKNOWN]);
    assert_eq!(
        check(&rows, &[budget(1, u32::MAX, 1)], &[a, c]),
        [OVER, Ok(())]
    );
}

#[test]
fn unknown_and_duplicate_budgets_are_isolated_by_medium() {
    let rows = rows();
    let [a, b, mut c] = rows.each_ref().map(select);
    c.medium_id = id(51);
    let first = budget(3, 1, 1);
    let second = MediumBudget {
        medium_id: c.medium_id,
        ..first
    };
    assert_eq!(
        check(&rows, &[first, second], &[a, b, c]),
        [Ok(()), OVER, Ok(())]
    );
    for limits in [
        vec![second],
        vec![first, second, budget(3, 3, 1)],
        vec![first, first, second],
    ] {
        assert_eq!(check(&rows, &limits, &[a, c]), [UNKNOWN, Ok(())]);
    }
    let mut unknown = first;
    unknown.day.total = None;
    assert_eq!(check(&rows, &[unknown], &[a]), [UNKNOWN]);
}

#[test]
fn a_duplicate_selection_cannot_change_its_medium_or_retry_state() {
    let rows = rows();
    let [a, b, _] = rows.each_ref().map(select);
    let mut other = a;
    other.medium_id = id(51);
    other.progress = Progress::OutcomeUnknown;
    let limits = budget(1, 1, 0);
    let budgets = [
        limits,
        MediumBudget {
            medium_id: id(51),
            ..limits
        },
    ];
    let duplicate = Err(Hold::DuplicateSelection);
    for copy in [a, other] {
        assert_eq!(
            check(&rows, &budgets, &[a, copy, b]),
            [duplicate, duplicate, Ok(())]
        );
    }
    let mut render = a;
    render.request.method = CollectionMethod::Render;
    render.permission.as_mut().unwrap().permission.request = render.request;
    assert_eq!(
        check(&rows, &[budget(2, 2, 0)], &[a, render]),
        [Ok(()), Ok(())]
    );
}

#[test]
fn retry_counts_one_attempt_and_requires_the_full_amount_again() {
    let rows = rows();
    let [mut a, b, _] = rows.each_ref().map(select);
    let limits = budget(2, 2, 0);
    for (progress, limit, reason) in [
        (Progress::Initial, None, Hold::UnknownLimit),
        (Progress::Initial, Some(0), Hold::AttemptLimit),
        (Progress::Completed, Some(2), Hold::Completed),
        (Progress::OutcomeUnknown, Some(2), Hold::OutcomeUnknown),
        (immediate_failure(1), Some(1), Hold::AttemptLimit),
        (
            immediate_failure(u32::MAX),
            Some(u32::MAX),
            Hold::AttemptLimit,
        ),
    ] {
        a.progress = progress;
        a.attempt_limit = limit;
        assert_eq!(
            check(&rows, &[budget(1, 1, 0)], &[a, b]),
            [Err(reason), Ok(())]
        );
    }
    a.attempt_limit = Some(2);
    a.progress = immediate_failure(1);
    a.required = NonZeroU32::new(2).unwrap();
    assert_eq!(check(&rows, &[limits], &[a, b]), [Ok(()), OVER]);
    assert_eq!(check(&rows, &[budget(1, 1, 0)], &[a, b]), [OVER, Ok(())]);
    a.required = NonZeroU32::MAX;
    assert_eq!(
        check(&rows, &[budget(u32::MAX, u32::MAX, 0)], &[a, b]),
        [Ok(()), OVER]
    );
}

#[test]
fn one_shot_retries_require_a_known_bounded_wait_and_a_reached_deadline() {
    let rows = rows();
    let [mut a, b, _] = rows.each_ref().map(select);
    let limits = [budget(1, 1, 0)];
    for (progress, reason) in [
        (failed(1, 91, 10, 10), Hold::Waiting),
        (failed(1, 101, 0, 0), Hold::InvalidTiming),
        (failed(1, 1, 11, 10), Hold::WaitLimit),
        (failed(1, 1, u64::MAX, u64::MAX), Hold::InvalidTiming),
        (
            Progress::Failed {
                count: NonZeroU32::MIN,
                retry: None,
            },
            Hold::UnknownTiming,
        ),
    ] {
        a.progress = progress;
        assert_eq!(check(&rows, &limits, &[a, b]), [Err(reason), Ok(())]);
    }
    for at in [89, 90] {
        a.progress = failed(1, at, 10, 10);
        assert_eq!(check(&rows, &limits, &[a, b]), [Ok(()), OVER]);
    }
}

#[test]
fn waiting_preserves_capacity_and_the_deadline_allows_only_one_retry() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, b, c] = rows.each_ref().map(select);
    let mut planner = Planner::new(&directory, &[budget(4, 4, 0)]);
    assert_eq!(
        batch_at(&mut planner, None, &[a]),
        [Err(Hold::UnknownTiming)]
    );
    assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
    a.progress = failed(1, 100, 10, 10);
    assert_eq!(
        batch_at(&mut planner, None, &[a]),
        [Err(Hold::UnknownTiming)]
    );
    assert_eq!(
        batch_at(&mut planner, Some(109), &[a, b]),
        [Err(Hold::Waiting), Ok(())]
    );
    let mut revoked = a;
    revoked.permission.as_mut().unwrap().permission.right = CollectionRight::Revoked;
    assert_eq!(
        batch_at(&mut planner, Some(110), &[revoked]),
        [Err(Hold::Monitoring(MonitorBlocked::CollectionRight(
            CollectionRight::Revoked
        )))]
    );
    let mut capped = a;
    capped.attempt_limit = Some(1);
    assert_eq!(
        batch_at(&mut planner, Some(110), &[capped]),
        [Err(Hold::AttemptLimit)]
    );
    assert_eq!(batch_at(&mut planner, Some(110), &[a]), [Ok(())]);
    assert_eq!(
        batch_at(&mut planner, Some(110), &[a, c]),
        [Err(Hold::DuplicateSelection), Ok(())]
    );
}

#[test]
fn the_same_failure_cannot_be_rescheduled_by_changing_the_selection() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, b, _] = rows.each_ref().map(select);
    a.progress = failed(1, 100, 10, 10);
    let mut other = a;
    other.medium_id = id(51);
    other.purpose = Purpose::Exploration;
    let mut planner = Planner::new(&directory, &[budget(1, 1, 0)]);
    assert_eq!(batch(&mut planner, &[other]), [UNKNOWN]);
    for changed in [
        failed(1, 90, 10, 10),
        failed(1, 100, 0, 10),
        failed(1, 100, 10, 20),
    ] {
        let altered = Selection {
            progress: changed,
            ..a
        };
        assert_eq!(
            batch_at(&mut planner, Some(110), &[altered]),
            [Err(Hold::InvalidTiming)]
        );
    }
    assert_eq!(batch_at(&mut planner, Some(110), &[a, b]), [Ok(()), OVER]);
}

#[test]
fn later_failures_cannot_predate_a_wait_or_the_actual_reservation() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, b, _] = rows.each_ref().map(select);
    let mut planner = Planner::new(&directory, &[budget(2, 2, 0)]);
    a.attempt_limit = Some(4);
    a.progress = failed(1, 100, 10, 10);
    let duplicate = Err(Hold::DuplicateSelection);
    assert_eq!(batch(&mut planner, &[a, a]), [duplicate; 2]);
    a.progress = failed(2, 109, 0, 0);
    assert_eq!(
        batch_at(&mut planner, Some(109), &[a]),
        [Err(Hold::InvalidTiming)]
    );
    a.progress = failed(2, 110, 1, 1);
    assert_eq!(batch_at(&mut planner, Some(115), &[a]), [Ok(())]);
    a.progress = failed(3, 111, 0, 0);
    assert_eq!(
        batch_at(&mut planner, Some(115), &[a]),
        [Err(Hold::InvalidTiming)]
    );
    a.progress = failed(3, 115, 0, 0);
    assert_eq!(batch_at(&mut planner, Some(115), &[a, b]), [Ok(()), OVER]);
}

#[test]
fn unresolved_waits_cannot_be_skipped_by_increasing_the_failure_count() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, b, _] = rows.each_ref().map(select);
    a.attempt_limit = Some(3);
    let missing = Progress::Failed {
        count: NonZeroU32::MIN,
        retry: None,
    };
    for (progress, reason) in [
        (missing, Hold::UnknownTiming),
        (failed(1, 90, 10, 9), Hold::WaitLimit),
        (failed(1, 1, u64::MAX, u64::MAX), Hold::InvalidTiming),
    ] {
        let mut planner = Planner::new(&directory, &[budget(1, 1, 0)]);
        a.progress = progress;
        assert_eq!(batch(&mut planner, &[a]), [Err(reason)]);
        a.progress = immediate_failure(2);
        assert_eq!(
            batch(&mut planner, &[a, b]),
            [Err(Hold::InvalidTiming), Ok(())]
        );
    }
    let mut planner = Planner::new(&directory, &[budget(1, 1, 0)]);
    a.progress = missing;
    assert_eq!(batch(&mut planner, &[a]), [Err(Hold::UnknownTiming)]);
    a.progress = failed(1, 90, 10, 10);
    assert_eq!(batch(&mut planner, &[a, b]), [Ok(()), OVER]);
}

#[test]
fn checks_current_quality_permission_and_registration_before_spending() {
    let rows = rows();
    let [a, b, _] = rows.each_ref().map(select);
    let limits = [budget(1, 1, 0)];
    let mut retry = a;
    retry.progress = immediate_failure(1);
    retry.quality_verified = false;
    assert_eq!(
        check(&rows, &limits, &[retry, b]),
        [Err(Hold::QualityUnverified), Ok(())]
    );
    retry.quality_verified = true;
    let mut revoked = retry;
    revoked.permission.as_mut().unwrap().permission.right = CollectionRight::Revoked;
    let mut metered = retry;
    metered.permission.as_mut().unwrap().permission.cost = Cost::Metered;
    let mut stale = retry;
    stale
        .permission
        .as_mut()
        .unwrap()
        .registration_source
        .revision = 2.try_into().unwrap();
    let mut wrong_url = retry;
    wrong_url.permission.as_mut().unwrap().url = &rows[1].sites[0].url;
    let mut wrong_method = retry;
    wrong_method.request.method = CollectionMethod::Render;
    for (item, reason) in [
        (
            revoked,
            MonitorBlocked::CollectionRight(CollectionRight::Revoked),
        ),
        (metered, MonitorBlocked::Cost(Cost::Metered)),
        (stale, MonitorBlocked::NoMatchingPermission),
        (wrong_url, MonitorBlocked::NoMatchingPermission),
        (wrong_method, MonitorBlocked::NoMatchingPermission),
    ] {
        assert_eq!(
            check(&rows, &limits, &[item, b]),
            [Err(Hold::Monitoring(reason)), Ok(())]
        );
    }
    let denied = Err(Hold::Monitoring(MonitorBlocked::Denied));
    for (read, research) in [
        (None, Some(grant(Operation::RequestResearch))),
        (Some(grant(Operation::ReadWork)), None),
    ] {
        assert_eq!(
            evaluate(&rows, &[], &[a, a, revoked], read, research),
            [denied; 3]
        );
    }
}

#[test]
fn split_batches_share_both_periods_and_preserve_mandatory_capacity() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, mut b, c] = rows.each_ref().map(select);
    a.purpose = Purpose::Exploration;
    b.purpose = Purpose::Exploration;
    for (day, month) in [(2, 4), (4, 2)] {
        let mut limits = budget(day, 1, 3);
        limits.month.total = Some(month);
        let mut planner = Planner::new(&directory, &[limits]);
        assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
        assert_eq!(batch(&mut planner, &[b]), [OVER]);
        assert_eq!(batch(&mut planner, &[c]), [Ok(())]);
        let mandatory = select(&rows[1]);
        assert_eq!(batch(&mut planner, &[mandatory]), [OVER]);
        // 単発の試算は渡した残量から始まる。
        assert_eq!(check(&rows, &[limits], &[b, c]), [Ok(()), Ok(())]);
    }
}

#[test]
fn changing_medium_or_purpose_cannot_reserve_the_same_attempt_twice() {
    let rows = rows();
    let directory = directory(&rows);
    let [a, b, _] = rows.each_ref().map(select);
    let other = MediumBudget {
        medium_id: id(51),
        ..budget(2, 1, 1)
    };
    let mut planner = Planner::new(&directory, &[budget(2, 1, 1), other]);
    assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
    let mut switched = a;
    switched.purpose = Purpose::Exploration;
    assert_eq!(
        batch(&mut planner, &[switched]),
        [Err(Hold::DuplicateSelection)]
    );
    switched.medium_id = other.medium_id;
    assert_eq!(
        batch(&mut planner, &[switched]),
        [Err(Hold::DuplicateSelection)]
    );
    switched.request.method = CollectionMethod::Render;
    switched.permission.as_mut().unwrap().permission.request = switched.request;
    assert_eq!(batch(&mut planner, &[switched]), [Ok(())]);
    let mut explore = b;
    explore.purpose = Purpose::Exploration;
    assert_eq!(batch(&mut planner, &[explore]), [Ok(())]);
}

#[test]
fn each_batch_requires_current_grants_and_only_authorized_progress_survives() {
    let rows = rows();
    let directory = directory(&rows);
    let [a, b, c] = rows.each_ref().map(select);
    let mut planner = Planner::new(&directory, &[budget(2, 2, 0)]);
    assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
    let mut completed = b;
    completed.progress = Progress::Completed;
    let read = grant(Operation::ReadWork);
    let research = grant(Operation::RequestResearch);
    let mut other = research;
    other.scope.work_id = NonZeroU128::new(4).unwrap();
    for (read, research) in [
        (None, Some(research)),
        (Some(read), None),
        (Some(read), Some(other)),
    ] {
        assert_eq!(
            planner.plan(session(), read, research, Some(NOW), &[a, completed]),
            [Err(Hold::Monitoring(MonitorBlocked::Denied)); 2]
        );
    }
    let mut wrong = completed;
    wrong.permission = c.permission;
    let mut revoked = completed;
    revoked.permission.as_mut().unwrap().permission.right = CollectionRight::Revoked;
    for (item, reason) in [
        (wrong, MonitorBlocked::NoMatchingPermission),
        (
            revoked,
            MonitorBlocked::CollectionRight(CollectionRight::Revoked),
        ),
    ] {
        assert_eq!(
            batch(&mut planner, &[item]),
            [Err(Hold::Monitoring(reason))]
        );
    }
    assert_eq!(batch(&mut planner, &[b, c]), [Ok(()), OVER]);
    assert_eq!(
        planner.plan(session(), None, Some(research), Some(NOW), &[c]),
        [Err(Hold::Monitoring(MonitorBlocked::Denied))]
    );
}

#[test]
fn only_new_confirmed_failures_allow_retry_and_each_attempt_costs_the_full_amount() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, b, c] = rows.each_ref().map(select);
    a.required = NonZeroU32::new(2).unwrap();
    a.attempt_limit = Some(3);
    let mut planner = Planner::new(&directory, &[budget(7, 7, 0)]);
    assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
    a.progress = immediate_failure(1);
    assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
    assert_eq!(batch(&mut planner, &[a]), [Err(Hold::DuplicateSelection)]);
    let mut unknown = a;
    unknown.progress = Progress::OutcomeUnknown;
    assert_eq!(batch(&mut planner, &[unknown]), [Err(Hold::OutcomeUnknown)]);
    assert_eq!(batch(&mut planner, &[a]), [Err(Hold::OutcomeUnknown)]);
    a.progress = immediate_failure(2);
    a.attempt_limit = Some(2);
    assert_eq!(batch(&mut planner, &[a]), [Err(Hold::AttemptLimit)]);
    a.attempt_limit = Some(3);
    assert_eq!(batch(&mut planner, &[a]), [Ok(())]);
    assert_eq!(batch(&mut planner, &[a, b, c]), [OVER, Ok(()), OVER]);
}

#[test]
fn terminal_and_unknown_reports_survive_duplicates_and_missing_or_exhausted_balances() {
    let rows = rows();
    let directory = directory(&rows);
    let [a, b, c] = rows.each_ref().map(select);
    let zero = MediumBudget {
        medium_id: id(51),
        ..budget(0, 0, 0)
    };
    let mut planner = Planner::new(&directory, &[budget(1, 1, 0), zero]);
    let mut completed = a;
    completed.medium_id = zero.medium_id;
    completed.progress = Progress::Completed;
    let mut unknown = b;
    unknown.medium_id = id(52);
    unknown.progress = Progress::OutcomeUnknown;
    let mut duplicate = c;
    duplicate.progress = Progress::Completed;
    let repeated = Err(Hold::DuplicateSelection);
    assert_eq!(
        batch(&mut planner, &[completed, unknown, c, duplicate]),
        [OVER, UNKNOWN, repeated, repeated]
    );
    assert_eq!(
        batch(&mut planner, &[a, b, c]),
        [
            Err(Hold::Completed),
            Err(Hold::OutcomeUnknown),
            Err(Hold::Completed)
        ]
    );
    let [retry_a, retry_b, retry_c] = [a, b, c].map(|mut item| {
        item.progress = immediate_failure(1);
        item
    });
    assert_eq!(
        batch(&mut planner, &[retry_a, retry_c, retry_b]),
        [Err(Hold::Completed), Err(Hold::Completed), Ok(())]
    );
}

#[test]
fn a_failed_count_cannot_go_backwards_even_after_a_rejected_batch() {
    let rows = rows();
    let directory = directory(&rows);
    let [mut a, b, _] = rows.each_ref().map(select);
    let mut planner = Planner::new(&directory, &[budget(1, 1, 0)]);
    a.attempt_limit = Some(4);
    a.progress = immediate_failure(3);
    let mut too_large = a;
    too_large.required = NonZeroU32::new(2).unwrap();
    assert_eq!(batch(&mut planner, &[too_large]), [OVER]);
    let mut older = a;
    older.progress = immediate_failure(1);
    assert_eq!(
        batch(&mut planner, &[older]),
        [Err(Hold::DuplicateSelection)]
    );
    assert_eq!(batch(&mut planner, &[a, b]), [Ok(()), OVER]);
}
