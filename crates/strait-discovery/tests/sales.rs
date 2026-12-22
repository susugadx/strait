use std::collections::HashMap;
use std::num::NonZeroU128;
use std::slice;

use strait_contract::{Candidate, Evidence, Id, ResearchTarget, SourceRef, Text};
use strait_discovery::{DiscoveryError, Establishment, Registration, sales::compare};
use strait_policy::{Entry, Grant, Operation, Purpose, Session, WorkScope};

fn key(value: u128) -> NonZeroU128 {
    NonZeroU128::new(value).unwrap()
}

fn id(value: u64) -> Id {
    Id::try_from(format!("00000000-0000-4000-8000-{value:012x}")).unwrap()
}

fn text(value: &str) -> Text {
    Text::try_from(value.to_owned()).unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: key(1),
        purpose: Purpose::Sales,
        work_id: key(2),
    }
}

fn session() -> Session {
    Session {
        actor_id: key(3),
        selected_business_id: scope().business_id,
        entry: Entry::Web,
    }
}

fn read(actor: Session, scope: WorkScope) -> Grant {
    Grant {
        actor_id: actor.actor_id,
        entry: actor.entry,
        scope,
        operation: Operation::ReadWork,
    }
}

fn target() -> ResearchTarget {
    ResearchTarget {
        region: text("架空市"),
        industry: text("架空の修理業"),
    }
}

fn registration(candidate: u64) -> Registration {
    Registration {
        scope: scope(),
        candidate_id: id(candidate),
        name: text("架空の青工房"),
        industry: target().industry,
        establishment: Establishment::Independent,
        location: Some(target().region),
        service_regions: vec![],
        excerpt: text("架空市に所在する、架空の修理業の工房です。"),
        evidence: Evidence {
            source: SourceRef {
                source_id: id(100 + candidate),
                revision: 1.try_into().unwrap(),
            },
            acquired_at: "2026-12-01T09:00:00+09:00".to_owned().try_into().unwrap(),
            locator: text("架空資料の登録欄"),
            published_at: Some("2026-11-30T09:00:00+09:00".to_owned().try_into().unwrap()),
            period: None,
            usage_terms: text("架空の仕事内で照合"),
        },
    }
}

fn search(
    records: &[Registration],
    candidate_ids: &HashMap<Id, Id>,
) -> Result<Vec<Candidate>, DiscoveryError> {
    compare(
        session(),
        scope(),
        Some(read(session(), scope())),
        &target(),
        records,
        candidate_ids,
    )
}

#[test]
fn compares_same_name_candidates_in_input_order_and_keeps_each_source() {
    let local = registration(10);
    let service = Registration {
        location: Some(text("架空の隣町")),
        service_regions: vec![target().region],
        excerpt: text("架空の隣町にある修理工房として、架空市にも出張します。"),
        ..registration(12)
    };
    let both = Registration {
        service_regions: vec![target().region],
        excerpt: text("架空市で修理工房を営み、市内への出張も承ります。"),
        ..registration(11)
    };
    let other_industry = Registration {
        industry: text("架空の製造業"),
        excerpt: text("架空市にある製造業の工房です。"),
        ..registration(14)
    };
    let ids = HashMap::from([(id(10), id(20)), (id(11), id(21)), (id(12), id(22))]);
    let found = search(
        &[
            service.clone(),
            other_industry,
            local.clone(),
            both.clone(),
            local.clone(),
        ],
        &ids,
    )
    .unwrap();
    assert_eq!(found.len(), 3);
    for (actual, (record, expected_id)) in
        found
            .iter()
            .zip([(&service, id(22)), (&local, id(20)), (&both, id(21))])
    {
        assert_eq!(actual.candidate_id, expected_id);
        assert_eq!(actual.name, record.name);
        assert_eq!(actual.region.as_ref(), Some(&target().region));
        assert_eq!(actual.industry.as_ref(), Some(&target().industry));
        assert!(actual.in_comparison);
        assert_eq!(actual.proposal_basis, record.excerpt);
        assert_eq!(actual.checked_at, record.evidence.acquired_at);
        assert_eq!(
            actual.evidence.as_slice(),
            slice::from_ref(&record.evidence)
        );
        assert!(
            actual
                .unverified
                .iter()
                .any(|item| item.as_str() == "公式サイト")
        );
        assert!(
            actual
                .unverified
                .iter()
                .any(|item| item.as_str() == "発注意向")
        );
    }
}

#[test]
fn different_search_regions_use_distinct_ids_and_keep_the_same_source_excerpt() {
    let service = text("架空の隣町");
    let record = Registration {
        service_regions: vec![service.clone()],
        excerpt: text("架空市にある修理工房で、架空の隣町にも出張します。"),
        ..registration(10)
    };
    let other_target = ResearchTarget {
        region: service,
        ..target()
    };
    let records = slice::from_ref(&record);
    let local = search(records, &HashMap::from([(id(10), id(20))])).unwrap();
    let remote = compare(
        session(),
        scope(),
        Some(read(session(), scope())),
        &other_target,
        records,
        &HashMap::from([(id(10), id(21))]),
    )
    .unwrap();

    assert_eq!(local[0].candidate_id, id(20));
    assert_eq!(remote[0].candidate_id, id(21));
    assert_eq!(local[0].region.as_ref(), Some(&target().region));
    assert_eq!(remote[0].region.as_ref(), Some(&other_target.region));
    assert_eq!(local[0].evidence, [record.evidence]);
    assert_eq!(remote[0].evidence, local[0].evidence);
    assert_eq!(local[0].proposal_basis, record.excerpt);
    assert_eq!(remote[0].proposal_basis, local[0].proposal_basis);
}

#[test]
fn returns_no_candidates_when_records_are_absent_or_outside_the_target_region() {
    let outside = Registration {
        location: Some(text("架空市の隣町")),
        excerpt: text("架空市の隣町にある修理工房です。"),
        ..registration(10)
    };
    let ids = HashMap::new();
    assert!(search(&[], &ids).unwrap().is_empty());
    assert!(search(&[outside], &ids).unwrap().is_empty());
}

#[test]
fn skips_records_from_other_businesses_works_and_purposes_with_the_same_id() {
    let own = registration(10);
    let other_scopes = [
        WorkScope {
            business_id: key(11),
            ..scope()
        },
        WorkScope {
            work_id: key(12),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Acquisition,
            ..scope()
        },
    ];
    let mut records = other_scopes
        .into_iter()
        .map(|other| Registration {
            scope: other,
            name: text("架空の他事業の工房"),
            excerpt: text("架空市にある他事業の修理工房です。"),
            ..own.clone()
        })
        .collect::<Vec<_>>();
    records.push(own.clone());
    let found = search(&records, &HashMap::from([(id(10), id(20))])).unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!(found[0].candidate_id, id(20));
    assert_eq!(found[0].name, own.name);
    assert_eq!(found[0].evidence, [own.evidence]);
}

#[test]
fn requires_the_current_read_grant_for_the_entry_and_a_sales_scope() {
    let web = session();
    let mcp = Session {
        entry: Entry::Mcp,
        ..web
    };
    let elsewhere = Session {
        selected_business_id: key(22),
        ..web
    };
    let records = [registration(10)];
    let ids = HashMap::from([(id(10), id(20))]);
    let missing_ids = HashMap::new();
    for (actor, grant) in [
        (web, Some(read(web, scope()))),
        (mcp, Some(read(mcp, scope()))),
    ] {
        assert_eq!(
            compare(actor, scope(), grant, &target(), &records, &ids)
                .unwrap()
                .len(),
            1
        );
    }
    for (actor, grant) in [
        (web, None),
        (mcp, Some(read(web, scope()))),
        (elsewhere, Some(read(elsewhere, scope()))),
        (
            web,
            Some(Grant {
                operation: Operation::RequestResearch,
                ..read(web, scope())
            }),
        ),
    ] {
        assert_eq!(
            compare(actor, scope(), grant, &target(), &records, &missing_ids),
            Err(DiscoveryError::Denied)
        );
    }

    let acquisition = WorkScope {
        purpose: Purpose::Acquisition,
        ..scope()
    };
    let acquisition_records = [Registration {
        scope: acquisition,
        ..registration(10)
    }];
    assert_eq!(
        compare(
            web,
            acquisition,
            Some(read(web, acquisition)),
            &target(),
            &acquisition_records,
            &missing_ids,
        ),
        Err(DiscoveryError::Denied)
    );
}

#[test]
fn preserves_distinct_excerpts_for_a_shared_source_version() {
    let original = registration(10);
    let other = Registration {
        candidate_id: id(11),
        name: text("架空の二番工房"),
        excerpt: text("架空資料の別掲載箇所に記載された、架空市の修理工房です。"),
        ..original.clone()
    };
    let outside = Registration {
        candidate_id: id(12),
        location: Some(text("架空の別市")),
        excerpt: text("架空の別市で営業する修理工房です。"),
        ..original.clone()
    };
    let ids = HashMap::from([(id(10), id(20)), (id(11), id(21))]);
    let found = search(&[outside, original.clone(), other.clone()], &ids).unwrap();

    assert_eq!(found.len(), 2);
    for (actual, (record, expected_id)) in found.iter().zip([(original, id(20)), (other, id(21))]) {
        assert_eq!(actual.candidate_id, expected_id);
        assert_eq!(actual.name, record.name);
        assert_eq!(actual.proposal_basis, record.excerpt);
        assert_eq!(actual.evidence, [record.evidence]);
    }
}

#[test]
fn rejects_conflicting_source_versions_even_when_the_conflicting_record_is_not_selected() {
    let original = registration(10);
    let outside = Registration {
        candidate_id: id(11),
        location: Some(text("架空の別市")),
        excerpt: text("架空の別市で営業する修理工房です。"),
        ..original.clone()
    };
    let ids = HashMap::from([(id(10), id(20)), (id(11), id(21))]);

    assert_eq!(
        search(&[original.clone(), outside.clone()], &ids)
            .unwrap()
            .len(),
        1
    );
    for conflicting_evidence in [
        Evidence {
            locator: text("別の架空資料の登録欄"),
            ..outside.evidence.clone()
        },
        Evidence {
            acquired_at: "2026-12-02T10:00:00+09:00".to_owned().try_into().unwrap(),
            ..outside.evidence.clone()
        },
    ] {
        let conflicting = Registration {
            evidence: conflicting_evidence,
            ..outside.clone()
        };
        assert_eq!(
            search(&[original.clone(), conflicting.clone()], &ids),
            Err(DiscoveryError::ConflictingRegistration)
        );
        assert_eq!(
            search(&[conflicting, original.clone()], &ids),
            Err(DiscoveryError::ConflictingRegistration)
        );
    }
}

#[test]
fn rejects_incomplete_or_colliding_destination_ids() {
    let records = [registration(10), registration(11)];
    for ids in [
        HashMap::from([(id(10), id(20))]),
        HashMap::from([(id(10), id(20)), (id(11), id(11))]),
        HashMap::from([(id(10), id(20)), (id(11), id(20))]),
    ] {
        assert_eq!(
            search(&records, &ids),
            Err(DiscoveryError::ConflictingRegistration)
        );
        assert_eq!(
            search(&[records[1].clone(), records[0].clone()], &ids),
            Err(DiscoveryError::ConflictingRegistration)
        );
    }
}

#[test]
fn selected_correction_preserves_the_earlier_result_and_conflicting_versions_fail() {
    let original = registration(10);
    let mut corrected = original.clone();
    corrected.name = text("架空の改称工房");
    corrected.excerpt = text("架空市の青工房は改称後も修理業を続けます。");
    corrected.evidence.source.revision = 2.try_into().unwrap();
    corrected.evidence.acquired_at = "2026-12-02T10:00:00+09:00".to_owned().try_into().unwrap();
    let before_ids = HashMap::from([(id(10), id(20))]);
    let after_ids = HashMap::from([(id(10), id(21))]);
    let before = search(slice::from_ref(&original), &before_ids).unwrap();
    let after = search(slice::from_ref(&corrected), &after_ids).unwrap();
    let replaced_excerpt = Registration {
        excerpt: corrected.excerpt.clone(),
        ..original.clone()
    };
    assert_eq!(
        search(&[original.clone(), replaced_excerpt], &before_ids),
        Err(DiscoveryError::ConflictingRegistration)
    );
    assert_eq!(
        search(&[original.clone(), corrected.clone()], &before_ids),
        Err(DiscoveryError::ConflictingRegistration)
    );
    assert_eq!(
        search(&[corrected.clone(), original.clone()], &after_ids),
        Err(DiscoveryError::ConflictingRegistration)
    );
    assert_eq!(
        compare(
            session(),
            scope(),
            None,
            &target(),
            &[original.clone(), corrected.clone()],
            &before_ids,
        ),
        Err(DiscoveryError::Denied)
    );
    for (result, record, expected_id) in [(before, original, id(20)), (after, corrected, id(21))] {
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].candidate_id, expected_id);
        assert_eq!(result[0].name, record.name);
        assert_eq!(result[0].proposal_basis, record.excerpt);
        assert_eq!(result[0].checked_at, record.evidence.acquired_at);
        assert_eq!(result[0].evidence, [record.evidence]);
    }
}
