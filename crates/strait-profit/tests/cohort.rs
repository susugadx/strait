use strait_profit::cohort::{Reception, Row, State, conversion};
use strait_profit::{Attribution, Basis, Entry, Event, Fraction, Id, Query, calculate};

const DAY: i64 = 86_400_000_000;
const START: i64 = -9 * 3_600_000_000;

fn query() -> Query {
    Query {
        business_id: Id::new(1).unwrap(),
        basis: Basis::Order,
        attribution: Attribution::Equal,
        start_day: 0,
        end_day: 1,
        utc_offset_minutes: 9 * 60,
        minutes_per_day: None,
    }
}

fn entry(order_id: u128, revision: u32, order: Event) -> Entry {
    Entry {
        business_id: query().business_id,
        order_id: Id::new(order_id).unwrap(),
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

fn recorded(at_us: i64) -> Event {
    Event::Recorded { at_us, yen: 0 }
}

fn reception(source: &Entry, received_us: i64, checked_through_us: Option<i64>) -> Reception {
    Reception {
        business_id: source.business_id,
        order_id: source.order_id,
        revision: source.revision,
        received_us,
        checked_through_us,
    }
}

fn row(source: &Entry, state: State, reception: Option<Reception>) -> Row {
    Row {
        order_id: source.order_id,
        revision: source.revision,
        order: source.order,
        reception,
        state,
    }
}

#[test]
fn local_reception_day_and_equal_observation_window_determine_the_rate() {
    let as_of = START + DAY;
    let won = entry(1, 1, recorded(as_of - 1));
    let at_deadline = entry(2, 1, recorded(as_of));
    let still_maturing = entry(3, 1, recorded(as_of - 1));
    let checked = entry(4, 1, Event::Unconfirmed { due_us: None });
    let checked_too_early = entry(
        5,
        1,
        Event::AwaitingResult {
            due_us: Some(START),
        },
    );
    let not_applicable = entry(6, 1, Event::NotApplicable);
    let no_reception = entry(7, 1, recorded(as_of - 1));
    let before_local_day = entry(8, 1, recorded(START));
    let after_local_day = entry(9, 1, Event::Unconfirmed { due_us: None });
    let checked_while_waiting = entry(10, 1, Event::AwaitingResult { due_us: None });
    let unchecked = entry(
        11,
        1,
        Event::Unconfirmed {
            due_us: Some(START),
        },
    );

    let late = reception(&after_local_day, as_of, None);
    let early = reception(&before_local_day, START - 1, None);
    let pending = reception(&still_maturing, as_of - 1, None);
    let success = reception(&won, START, None);
    let boundary = reception(&at_deadline, START, None);
    let complete = reception(&checked, START, Some(as_of));
    let incomplete = reception(&checked_too_early, START, Some(as_of - 1));
    let excluded = reception(&not_applicable, START, Some(as_of));
    let waiting = reception(&checked_while_waiting, START, Some(as_of));
    let unknown = reception(&unchecked, START, None);
    let mut receptions = [
        late, early, pending, success, boundary, complete, incomplete, excluded, waiting, unknown,
    ];
    let expected = [
        row(&won, State::Won, Some(success)),
        row(&at_deadline, State::NotWon, Some(boundary)),
        row(&still_maturing, State::InProgress, Some(pending)),
        row(&checked, State::NotWon, Some(complete)),
        row(&checked_too_early, State::Missing, Some(incomplete)),
        row(&not_applicable, State::Missing, Some(excluded)),
        row(&no_reception, State::Missing, None),
        row(&before_local_day, State::Outside, Some(early)),
        row(&after_local_day, State::Outside, Some(late)),
        row(&checked_while_waiting, State::NotWon, Some(waiting)),
        row(&unchecked, State::Missing, Some(unknown)),
    ];
    let entries = [
        unchecked,
        checked_while_waiting,
        after_local_day,
        before_local_day,
        no_reception,
        not_applicable,
        checked_too_early,
        checked,
        still_maturing,
        at_deadline,
        won,
    ];

    let result = conversion(query(), as_of, 1, &entries, &receptions).unwrap();
    assert_eq!(
        (result.query, result.as_of_us, result.days),
        (query(), as_of, 1)
    );
    assert_eq!(result.rows, expected);
    assert_eq!((result.won, result.compared), (1, 4));
    receptions.reverse();
    assert_eq!(
        conversion(query(), as_of, 1, &entries, &receptions).unwrap(),
        result
    );
    assert_eq!(
        (result.in_progress, result.missing, result.outside),
        (1, 4, 2)
    );
    assert_eq!(
        result.compared_rate,
        Some(Fraction {
            numerator: 1,
            denominator: 4,
        })
    );
}

#[test]
fn the_same_reception_can_have_different_rates_for_different_horizons() {
    let accepted = entry(1, 1, recorded(START + DAY));
    let receptions = [reception(&accepted, START, None)];
    let expected_short = row(&accepted, State::NotWon, Some(receptions[0]));
    let expected_long = row(&accepted, State::Won, Some(receptions[0]));
    let entries = [accepted];
    let as_of = START + 2 * DAY;

    let short = conversion(query(), as_of, 1, &entries, &receptions).unwrap();
    assert_eq!(short.rows, [expected_short]);
    assert_eq!(
        short.compared_rate,
        Some(Fraction {
            numerator: 0,
            denominator: 1
        })
    );

    let long = conversion(query(), as_of, 2, &entries, &receptions).unwrap();
    assert_eq!(long.rows, [expected_long]);
    assert_eq!(
        long.compared_rate,
        Some(Fraction {
            numerator: 1,
            denominator: 1
        })
    );

    let immature = conversion(query(), as_of - 1, 2, &entries, &receptions).unwrap();
    assert_eq!(
        immature.rows,
        [row(&entries[0], State::InProgress, Some(receptions[0]))]
    );
    assert_eq!(
        (immature.won, immature.compared, immature.compared_rate),
        (0, 0, None)
    );
}

#[test]
fn both_calculations_select_the_same_order_versions_without_reusing_an_old_reception() {
    let old = entry(1, 1, recorded(START + DAY * 4));
    let current = entry(1, 2, recorded(START));
    let other = entry(2, 1, recorded(START));
    let entries = [other.clone(), current.clone(), old.clone(), current.clone()];
    let old_reception = reception(&old, START + DAY * 3, Some(START + DAY * 4));
    let other_reception = reception(&other, START, None);
    let mut receptions = vec![other_reception, old_reception, other_reception];

    let report = calculate(query(), &entries).unwrap();
    assert_eq!(report.details[0].source, &current);
    assert_eq!(report.details[1].source, &other);
    let result = conversion(query(), START + DAY, 1, &entries, &receptions).unwrap();
    assert_eq!(
        result.rows,
        [
            row(&current, State::Missing, None),
            row(&other, State::Won, Some(other_reception))
        ]
    );
    let selected_versions: Vec<_> = report
        .details
        .iter()
        .map(|detail| (detail.source.order_id, detail.source.revision))
        .collect();
    assert_eq!(
        result
            .rows
            .iter()
            .map(|row| (row.order_id, row.revision))
            .collect::<Vec<_>>(),
        selected_versions
    );

    receptions.push(reception(&current, START, None));
    let result = conversion(query(), START + DAY, 1, &entries, &receptions).unwrap();
    assert_eq!(
        result.rows,
        [
            row(&current, State::Won, Some(reception(&current, START, None))),
            row(&other, State::Won, Some(other_reception))
        ]
    );
    assert_eq!(
        result.compared_rate,
        Some(Fraction {
            numerator: 2,
            denominator: 2
        })
    );
}

#[test]
fn keep_unconfirmed_receptions_visible_and_reproduce_a_previous_decision() {
    let due = START + DAY;
    let won = entry(1, 1, recorded(START));
    let pending = entry(2, 1, Event::AwaitingResult { due_us: None });
    let checked = entry(2, 2, pending.order);
    let corrected = entry(2, 3, recorded(due - 1));
    let ledger = [won, pending, checked, corrected];
    let receipts = [
        reception(&ledger[0], START, None),
        reception(&ledger[1], START, None),
        reception(&ledger[2], START, Some(due)),
        reception(&ledger[3], START, Some(due)),
    ];
    let at_version = |n: usize| conversion(query(), due, 1, &ledger[..n], &receipts[..n]).unwrap();
    let partial = at_version(2);
    assert_eq!((partial.won, partial.compared, partial.missing), (1, 1, 1));
    assert_eq!(partial.rows[1].state, State::Missing);
    let previous = at_version(3);
    assert_eq!(
        (previous.won, previous.compared, previous.missing),
        (1, 2, 0)
    );
    assert_eq!(previous.rows[1].reception, Some(receipts[2]));
    assert_eq!(previous.rows[1].state, State::NotWon);
    let latest = at_version(4);
    assert_eq!((latest.won, latest.compared, latest.missing), (2, 2, 0));
    assert_eq!(latest.rows[1].order, recorded(due - 1));
    assert_eq!(latest.rows[1].reception, Some(receipts[3]));
    assert_eq!(previous, at_version(3));
}

#[test]
fn correcting_the_reception_day_moves_the_same_win_out_of_the_cohort() {
    let as_of = START + 3 * DAY;
    let stable = entry(1, 1, recorded(START + 2 * DAY));
    let original = entry(2, 1, recorded(START + DAY + 1));
    let corrected = entry(2, 2, original.order);
    let orders = [stable, original.clone(), corrected, original];
    let receipts = [
        reception(&orders[0], START, None),
        reception(&orders[1], START + DAY - 1, None),
        reception(&orders[2], START + DAY, None),
        reception(&orders[3], START + DAY - 1, None),
    ];
    let snapshot = |n: usize| conversion(query(), as_of, 2, &orders[..n], &receipts[..n]).unwrap();

    let before = snapshot(2);
    assert_eq!((before.won, before.compared, before.outside), (1, 2, 0));
    assert_eq!(before.rows[1].state, State::Won);
    let after = snapshot(3);
    assert_eq!((after.won, after.compared, after.outside), (0, 1, 1));
    assert_eq!(
        after.rows[1],
        row(&orders[2], State::Outside, Some(receipts[2]))
    );
    assert_eq!(after, snapshot(4));
    assert_eq!(before, snapshot(2));
}

#[test]
fn incomplete_evidence_leaves_the_rate_unknown() {
    let source = entry(
        1,
        1,
        Event::Unconfirmed {
            due_us: Some(START),
        },
    );
    let accepted = reception(&source, START, None);
    let entries = [source];
    let result = conversion(query(), START + DAY, 1, &entries, &[accepted]).unwrap();
    assert_eq!(
        result.rows,
        [row(&entries[0], State::Missing, Some(accepted))]
    );
    assert_eq!(
        (
            result.won,
            result.compared,
            result.missing,
            result.compared_rate
        ),
        (0, 0, 1, None)
    );

    let empty = conversion(query(), START + DAY, 1, &[], &[]).unwrap();
    assert!(empty.rows.is_empty());
    assert_eq!((empty.compared, empty.compared_rate), (0, None));
}

#[test]
fn rejects_mixed_businesses_unmatched_receptions_and_conflicting_versions() {
    let old = entry(1, 1, recorded(START));
    let current = entry(1, 2, recorded(START));
    let entries = [current.clone(), old.clone()];
    let old_reception = reception(&old, START, None);
    let current_reception = reception(&current, START, None);
    let foreign = Id::new(2).unwrap();
    let as_of = START + DAY;

    for (case, invalid) in [
        (
            "別事業の受付",
            Reception {
                business_id: foreign,
                ..old_reception
            },
        ),
        (
            "注文のない受付",
            Reception {
                order_id: foreign,
                ..old_reception
            },
        ),
        (
            "対応する版のない受付",
            Reception {
                revision: 3.try_into().unwrap(),
                ..old_reception
            },
        ),
        (
            "内容が衝突する旧版の受付",
            Reception {
                checked_through_us: Some(as_of),
                ..old_reception
            },
        ),
    ] {
        assert!(
            conversion(
                query(),
                as_of,
                1,
                &entries,
                &[current_reception, old_reception, invalid]
            )
            .is_err(),
            "{case}"
        );
    }

    for (case, invalid) in [
        (
            "別事業の旧注文",
            Entry {
                business_id: foreign,
                ..old.clone()
            },
        ),
        (
            "内容が衝突する旧版の注文",
            Entry {
                order: recorded(START + 1),
                ..old.clone()
            },
        ),
    ] {
        let ledger = [current.clone(), old.clone(), invalid];
        assert!(calculate(query(), &ledger).is_err(), "{case}");
        assert!(
            conversion(query(), as_of, 1, &ledger, &[]).is_err(),
            "{case}"
        );
    }

    let repeated = [current_reception, old_reception, old_reception];
    let result = conversion(query(), as_of, 1, &entries, &repeated).unwrap();
    assert_eq!(
        result.rows,
        [row(&current, State::Won, Some(current_reception))]
    );
}

#[test]
fn rejects_inconsistent_timestamps_in_the_current_version() {
    let as_of = START + DAY;
    for (case, order, received_us, checked_through_us) in [
        ("受注が受付より前", recorded(START - 1), START, None),
        ("受注が集計時点より後", recorded(as_of + 1), START, None),
        (
            "受付が集計時点より後",
            Event::NotApplicable,
            as_of + 1,
            None,
        ),
        (
            "照合が受付より前",
            Event::NotApplicable,
            START,
            Some(START - 1),
        ),
        (
            "照合が集計時点より後",
            recorded(START),
            START,
            Some(as_of + 1),
        ),
    ] {
        let source = entry(1, 2, order);
        let accepted = reception(&source, received_us, checked_through_us);
        assert!(
            conversion(query(), as_of, 1, &[source], &[accepted]).is_err(),
            "{case}"
        );
    }

    let future_order = entry(1, 2, recorded(as_of + 1));
    assert!(conversion(query(), as_of, 1, &[future_order], &[]).is_err());

    let current = entry(1, 2, recorded(as_of));
    let accepted = reception(&current, START, Some(as_of));
    let expected = row(&current, State::NotWon, Some(accepted));
    let result = conversion(query(), as_of, 1, &[current], &[accepted]).unwrap();
    assert_eq!(result.rows, [expected]);
}

#[test]
fn rejects_unsupported_basis_horizon_and_query_settings() {
    let valid = query();
    for basis in [Basis::Prospect, Basis::Revenue, Basis::Payment] {
        let invalid = Query { basis, ..valid };
        assert!(calculate(invalid, &[]).is_ok());
        assert!(
            conversion(invalid, START, 1, &[], &[]).is_err(),
            "{basis:?}"
        );
    }
    assert!(conversion(valid, START, 0, &[], &[]).is_err());

    for invalid in [
        Query {
            end_day: valid.start_day,
            ..valid
        },
        Query {
            start_day: valid.end_day + 1,
            ..valid
        },
        Query {
            utc_offset_minutes: 841,
            ..valid
        },
        Query {
            utc_offset_minutes: -841,
            ..valid
        },
        Query {
            minutes_per_day: Some(0),
            ..valid
        },
        Query {
            minutes_per_day: Some(1441),
            ..valid
        },
    ] {
        assert!(calculate(invalid, &[]).is_err(), "{invalid:?}");
        assert!(
            conversion(invalid, START, 1, &[], &[]).is_err(),
            "{invalid:?}"
        );
    }
    for (utc_offset_minutes, minutes_per_day) in [(-840, Some(1)), (840, Some(1440))] {
        let boundary = Query {
            utc_offset_minutes,
            minutes_per_day,
            ..valid
        };
        assert!(calculate(boundary, &[]).is_ok());
        assert!(conversion(boundary, START, 1, &[], &[]).is_ok());
    }
}

#[test]
fn deadline_comparison_handles_the_full_timestamp_range_without_clamping() {
    let query = Query {
        start_day: i32::MIN,
        end_day: i32::MAX,
        ..query()
    };
    let as_of = i64::MAX;
    let matures_at_max = entry(1, 1, recorded(as_of - DAY));
    let matures_after_max = entry(2, 1, recorded(as_of - DAY + 1));
    let receptions = [
        reception(&matures_at_max, as_of - DAY, None),
        reception(&matures_after_max, as_of - DAY + 1, None),
    ];
    let expected = [
        row(&matures_at_max, State::Won, Some(receptions[0])),
        row(&matures_after_max, State::InProgress, Some(receptions[1])),
    ];
    let entries = [matures_after_max, matures_at_max];
    assert_eq!(
        conversion(query, as_of, 1, &entries, &receptions)
            .unwrap()
            .rows,
        expected
    );

    let earliest = entry(1, 1, recorded(i64::MIN));
    let accepted = reception(&earliest, i64::MIN, None);
    let expected = row(&earliest, State::InProgress, Some(accepted));
    let result = conversion(query, as_of, u32::MAX, &[earliest], &[accepted]).unwrap();
    assert_eq!(result.rows, [expected]);
    assert_eq!(result.compared_rate, None);
}
