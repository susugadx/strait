use std::collections::BTreeMap;

use strait_profit::cohort::{self, Reception, State};
use strait_profit::proposal::{
    Error, Link, OrderVersion, ProposalVersion, SalesWork, SavedProposal, Scope, SourceVersion,
};
use strait_profit::{
    Attribution, Basis, DirectCost, Entry, Event, Fraction, Id, Query, Touch, Work, calculate,
};

const DAY: i64 = 86_400_000_000;

fn id(value: u128) -> Id {
    Id::new(value).unwrap()
}

fn scope() -> Scope {
    Scope {
        business_id: id(1),
        work_id: id(2),
    }
}

fn query() -> Query {
    Query {
        business_id: scope().business_id,
        basis: Basis::Order,
        attribution: Attribution::Equal,
        start_day: 0,
        end_day: 1,
        utc_offset_minutes: 0,
        minutes_per_day: None,
    }
}

fn entry(order_id: u128, revision: u32, order: Event) -> Entry {
    Entry {
        business_id: scope().business_id,
        order_id: id(order_id),
        revision: revision.try_into().unwrap(),
        prospect: Event::NotApplicable,
        order,
        revenue: Event::NotApplicable,
        payment: Event::NotApplicable,
        touches: vec![],
        direct: None,
        work: None,
    }
}

fn proposal(proposal_id: u128, revision: u32, candidate_id: u128) -> SavedProposal {
    SavedProposal {
        scope: scope(),
        version: ProposalVersion {
            proposal_id: id(proposal_id),
            revision: revision.try_into().unwrap(),
        },
        candidate_id: id(candidate_id),
        sources: vec![SourceVersion {
            source_id: id(candidate_id + 100),
            revision: revision.try_into().unwrap(),
        }],
    }
}

fn link(order: &Entry, proposal: &SavedProposal) -> Link {
    Link {
        scope: scope(),
        order: OrderVersion {
            order_id: order.order_id,
            revision: order.revision,
        },
        proposal: proposal.version,
    }
}

fn reception(entry: &Entry, checked_through_us: Option<i64>) -> Reception {
    Reception {
        business_id: entry.business_id,
        order_id: entry.order_id,
        revision: entry.revision,
        received_us: 0,
        checked_through_us,
    }
}

#[test]
fn both_calculations_preserve_the_saved_proposal_and_explicit_reception() {
    let zero = Event::Recorded { at_us: 1, yen: 0 };
    let entries = [
        entry(10, 1, zero),
        entry(20, 1, zero),
        entry(30, 1, Event::AwaitingResult { due_us: None }),
    ];
    // 2件目は同名の別候補。名前で照合できないので候補IDと出典版を比較する。
    let proposals = [
        proposal(51, 1, 100),
        proposal(52, 1, 101),
        proposal(51, 2, 100),
        proposal(51, 1, 100),
    ];
    let first = link(&entries[0], &proposals[0]);
    let second = link(&entries[1], &proposals[1]);
    let links = [second, first, first];
    let receptions = [
        reception(&entries[0], None),
        reception(&entries[2], Some(DAY)),
    ];
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &links,
    };

    let report = work.calculate(query()).unwrap();
    let conversion = work.conversion(query(), DAY, 1, &receptions).unwrap();
    let expected = BTreeMap::from([(first.order, &proposals[0]), (second.order, &proposals[1])]);
    assert_eq!(report.proposals, expected);
    assert_eq!(conversion.proposals, expected);
    assert_eq!(report.result, calculate(query(), &entries).unwrap());
    let amount = report.result.totals.amount;
    assert_eq!((amount.included(), amount.excluded()), (2, 1));
    assert_eq!(amount.value().unwrap().numerator, 0);
    assert_eq!(
        conversion.result,
        cohort::conversion(query(), DAY, 1, &entries, &receptions).unwrap()
    );
    assert_eq!(conversion.result.rows[0].state, State::Won);
    assert_eq!(conversion.result.rows[1].state, State::Missing);
    assert_eq!(conversion.result.rows[2].state, State::NotWon);
    assert_eq!(
        conversion.result.compared_rate,
        Some(Fraction {
            numerator: 1,
            denominator: 2,
        })
    );
}

#[test]
fn order_trail_keeps_month_boundaries_and_each_profit_input() {
    let query = Query {
        start_day: 31,
        end_day: 59,
        utc_offset_minutes: 9 * 60,
        ..query()
    };
    let february = 31 * DAY - 9 * 3_600_000_000;
    let march = 59 * DAY - 9 * 3_600_000_000;
    let cost = DirectCost {
        materials: 20,
        purchases: 30,
        subcontracting: 40,
        expenses: 10,
    };
    let effort = BTreeMap::from([(
        id(1000),
        Work {
            sales: 10,
            estimate: 5,
            proposal: 15,
            production: 30,
            revision: 0,
            maintenance: 0,
            hourly_yen: Some(600),
        },
    )]);
    let first_touch = Touch {
        id: id(100),
        at_us: february - 1,
        channel: Some(id(5)),
    };
    let last_touch = Touch {
        id: id(101),
        at_us: february,
        channel: Some(id(6)),
    };
    let from_january = Entry {
        direct: Some(cost),
        work: Some(effort),
        touches: vec![last_touch, first_touch, first_touch],
        ..entry(
            30,
            1,
            Event::Recorded {
                at_us: february,
                yen: 1_001,
            },
        )
    };
    let into_march = Entry {
        direct: Some(cost),
        ..entry(
            10,
            1,
            Event::Recorded {
                at_us: march,
                yen: 4_000,
            },
        )
    };
    let zero = Entry {
        work: Some(BTreeMap::new()),
        ..entry(
            20,
            1,
            Event::Recorded {
                at_us: february,
                yen: 0,
            },
        )
    };
    let unmeasured = entry(
        40,
        1,
        Event::Recorded {
            at_us: february,
            yen: 200,
        },
    );
    let pending = Entry {
        prospect: Event::Recorded {
            at_us: february,
            yen: 5_000,
        },
        touches: vec![last_touch],
        ..entry(50, 1, Event::AwaitingResult { due_us: None })
    };
    let entries = [from_january, unmeasured, pending, into_march, zero];
    let proposals = [proposal(51, 1, 100), proposal(51, 2, 101)];
    let inward = link(&entries[0], &proposals[0]);
    let outward = link(&entries[3], &proposals[0]);
    let links = [outward, inward, inward];
    let receptions = [
        Reception {
            received_us: march - 1,
            ..reception(&entries[3], None)
        },
        Reception {
            received_us: february - 1,
            ..reception(&entries[0], None)
        },
        Reception {
            received_us: february,
            ..reception(&entries[4], None)
        },
        Reception {
            received_us: february,
            ..reception(&entries[2], Some(february + DAY))
        },
    ];
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &links,
    };

    let trail = work
        .order_trail(query, march + DAY, 1, &receptions)
        .unwrap();
    assert_eq!(trail.profit(), &work.calculate(query).unwrap().result);
    assert_eq!(
        trail.cohort(),
        &work
            .conversion(query, march + DAY, 1, &receptions)
            .unwrap()
            .result
    );
    assert_eq!(trail.profit().details.len(), entries.len());
    assert_eq!(trail.cohort().rows.len(), entries.len());
    assert_eq!(
        trail.cohort().compared_rate,
        Some(Fraction {
            numerator: 2,
            denominator: 3
        })
    );

    let inward = trail.order(inward.order).unwrap();
    assert!(inward.included_in_profit());
    assert_eq!(inward.cohort.state, State::Outside);
    assert_eq!(inward.cohort.reception, Some(receptions[1]));
    assert_eq!(inward.cohort.order, entries[0].order);
    assert_eq!(inward.profit.source.direct, Some(cost));
    let metrics = inward.profit.metrics.as_ref().unwrap();
    assert_eq!(metrics.direct_cost.value().unwrap().numerator, 100);
    assert_eq!(metrics.gross_profit.value().unwrap().numerator, 901);
    assert_eq!(metrics.minutes.value().unwrap().numerator, 60);
    assert_eq!(inward.proposal, Some(&proposals[0]));
    let shares = &inward.profit.shares;
    assert_eq!(shares.len(), 2);
    assert_eq!((shares[0].touch, shares[0].yen), (Some(first_touch), 501));
    assert_eq!((shares[1].touch, shares[1].yen), (Some(last_touch), 500));

    let outward = trail.order(outward.order).unwrap();
    assert!(!outward.included_in_profit());
    assert_eq!(outward.cohort.state, State::Won);
    assert_eq!(outward.cohort.reception, Some(receptions[0]));
    assert_eq!(outward.profit.event, entries[3].order);
    assert_eq!(outward.profit.source.direct, Some(cost));
    assert!(outward.profit.shares.is_empty());
    assert_eq!(outward.proposal, Some(&proposals[0]));

    let zero = trail.order(OrderVersion::of(&entries[4])).unwrap();
    assert!(zero.included_in_profit());
    assert_eq!(zero.cohort.state, State::Won);
    let zero = zero.profit.metrics.as_ref().unwrap();
    assert_eq!(zero.amount.value().unwrap().numerator, 0);
    assert_eq!(zero.minutes.value().unwrap().numerator, 0);
    let missing = trail.order(OrderVersion::of(&entries[1])).unwrap();
    assert!(missing.included_in_profit());
    assert_eq!(missing.cohort.state, State::Missing);
    assert_eq!(
        missing.profit.metrics.as_ref().unwrap().minutes.value(),
        None
    );
    let pending = trail.order(OrderVersion::of(&entries[2])).unwrap();
    assert!(!pending.included_in_profit());
    assert_eq!(pending.cohort.state, State::NotWon);
    assert_eq!(pending.cohort.order, entries[2].order);

    let totals = &trail.profit().totals;
    assert_eq!(totals.amount.included(), 3);
    assert_eq!(totals.amount.value().unwrap().numerator, 1_201);
    assert_eq!(totals.gross_profit.value().unwrap().numerator, 901);
    assert_eq!(totals.minutes.included(), 2);
    assert_eq!(totals.minutes.value().unwrap().numerator, 60);
    assert_eq!(trail.profit().by_channel.values().sum::<i128>(), 1_201);

    assert_eq!(
        work.order_trail(
            Query {
                basis: Basis::Prospect,
                ..query
            },
            march + DAY,
            1,
            &receptions
        )
        .unwrap_err(),
        Error::Cohort(cohort::Error::OrderBasisRequired)
    );
}

#[test]
fn corrected_order_needs_its_own_link_even_if_the_previous_version_is_replayed() {
    let amount = Event::Recorded { at_us: 1, yen: 10 };
    let entries = [
        entry(10, 2, amount),
        entry(10, 1, amount),
        entry(10, 1, amount),
    ];
    let proposals = [proposal(50, 2, 100), proposal(50, 1, 100)];
    let old = link(&entries[1], &proposals[1]);
    let current = link(&entries[0], &proposals[0]);
    let links = [old, old, current];
    let receptions = [reception(&entries[1], None), reception(&entries[0], None)];
    let at_decision = SalesWork {
        scope: scope(),
        entries: &entries[1..2],
        proposals: &proposals[1..],
        links: &links[..1],
    };
    let original = at_decision.calculate(query()).unwrap();
    assert_eq!(original.proposals[&old.order], &proposals[1]);
    let previous = at_decision
        .conversion(query(), DAY, 1, &receptions[..1])
        .unwrap();
    assert_eq!(previous.proposals[&old.order], &proposals[1]);
    assert_eq!(previous.result.rows[0].state, State::Won);
    let original_trail = at_decision
        .order_trail(query(), DAY, 1, &receptions[..1])
        .unwrap();
    let original_order = original_trail.order(old.order).unwrap();
    assert_eq!(original_order.proposal, Some(&proposals[1]));
    assert_eq!(original_order.cohort.reception, Some(receptions[0]));

    let unlinked = SalesWork {
        entries: &entries,
        proposals: &proposals,
        links: &links[..2],
        ..at_decision
    };
    let report = unlinked.calculate(query()).unwrap();
    assert_eq!(report.result.details[0].source, &entries[0]);
    assert!(report.proposals.is_empty());
    let pending = unlinked
        .conversion(query(), DAY, 1, &receptions[..1])
        .unwrap();
    assert_eq!(pending.result.rows[0].state, State::Missing);
    assert_eq!(pending.result.compared_rate, None);
    assert!(pending.proposals.is_empty());
    let corrected = unlinked
        .order_trail(query(), DAY, 1, &receptions[..1])
        .unwrap();
    assert!(corrected.order(old.order).is_none());
    let corrected = corrected.order(current.order).unwrap();
    assert_eq!(corrected.profit.source, &entries[0]);
    assert_eq!(corrected.cohort.reception, None);
    assert_eq!(corrected.cohort.state, State::Missing);
    assert_eq!(corrected.proposal, None);

    let received = unlinked.conversion(query(), DAY, 1, &receptions).unwrap();
    assert!(received.proposals.is_empty());
    assert_eq!(received.result.rows[0].state, State::Won);

    let relinked = SalesWork {
        links: &links,
        ..unlinked
    };
    let expected = BTreeMap::from([(current.order, &proposals[0])]);
    let report = relinked.calculate(query()).unwrap();
    let conversion = relinked.conversion(query(), DAY, 1, &receptions).unwrap();
    assert_eq!(conversion.result, received.result);
    assert_eq!(report.proposals, expected);
    assert_eq!(conversion.proposals, expected);
    assert_eq!(conversion.result.rows[0].state, State::Won);
    let relinked = relinked.order_trail(query(), DAY, 1, &receptions).unwrap();
    assert!(relinked.order(old.order).is_none());
    let corrected = relinked.order(current.order).unwrap();
    assert_eq!(corrected.cohort.reception, Some(receptions[1]));
    assert_eq!(corrected.cohort.state, State::Won);
    assert_eq!(corrected.proposal, Some(&proposals[0]));
}

fn assert_link_error(work: SalesWork<'_>, expected: Error) {
    assert_eq!(work.calculate(query()).unwrap_err(), expected);
    assert_eq!(work.conversion(query(), DAY, 1, &[]).unwrap_err(), expected);
    assert_eq!(
        work.order_trail(query(), DAY, 1, &[]).unwrap_err(),
        expected
    );
}

#[test]
fn both_calculations_reject_inconsistent_inputs_even_for_a_previous_version() {
    let entries = [
        entry(10, 2, Event::NotApplicable),
        entry(10, 1, Event::NotApplicable),
    ];
    let proposals = [proposal(50, 1, 100), proposal(50, 2, 100)];
    let old = link(&entries[1], &proposals[0]);
    let current = link(&entries[0], &proposals[1]);
    let links = [current, old];
    let valid = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &links,
    };
    assert_eq!(valid.calculate(query()).unwrap().proposals.len(), 1);
    let conversion = valid.conversion(query(), DAY, 1, &[]).unwrap();
    assert_eq!(conversion.proposals.len(), 1);

    let other_work = Scope {
        work_id: id(3),
        ..scope()
    };
    let other_business = Scope {
        business_id: id(3),
        ..scope()
    };
    let wrong_order = OrderVersion {
        revision: 3.try_into().unwrap(),
        ..old.order
    };
    let wrong_proposal = ProposalVersion {
        revision: 3.try_into().unwrap(),
        ..old.proposal
    };
    for (invalid, expected) in [
        (
            Link {
                scope: other_work,
                ..old
            },
            Error::ScopeMismatch,
        ),
        (
            Link {
                scope: other_business,
                ..old
            },
            Error::ScopeMismatch,
        ),
        (
            Link {
                order: wrong_order,
                ..old
            },
            Error::UnknownOrderVersion,
        ),
        (
            Link {
                proposal: wrong_proposal,
                ..old
            },
            Error::UnknownProposalVersion,
        ),
        (
            Link {
                proposal: current.proposal,
                ..old
            },
            Error::ConflictingLink,
        ),
    ] {
        assert_link_error(
            SalesWork {
                links: &[current, old, invalid],
                ..valid
            },
            expected,
        );
    }

    let wrong_scope = SavedProposal {
        scope: other_work,
        ..proposal(50, 1, 100)
    };
    for (invalid, expected) in [
        (wrong_scope, Error::ScopeMismatch),
        (proposal(50, 1, 101), Error::ConflictingProposal),
    ] {
        let supplied = [proposal(50, 1, 100), proposal(50, 2, 100), invalid];
        assert_link_error(
            SalesWork {
                proposals: &supplied,
                ..valid
            },
            expected,
        );
    }
}
