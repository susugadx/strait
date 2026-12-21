use std::collections::BTreeMap;

use strait_profit::{Attribution::*, Basis::*, Event::*, *};

const DAY: i64 = 86_400_000_000;
const START: i64 = -9 * 3_600_000_000;

fn id(value: u128) -> Id {
    Id::new(value).unwrap()
}

fn query() -> Query {
    Query {
        business_id: id(1),
        basis: Revenue,
        attribution: Equal,
        start_day: 0,
        end_day: 1,
        utc_offset_minutes: 540,
        minutes_per_day: None,
    }
}

fn person() -> Work {
    Work {
        sales: 60,
        estimate: 30,
        proposal: 45,
        production: 360,
        revision: 90,
        maintenance: 15,
        hourly_yen: Some(3_000),
    }
}

fn entry(order: u128) -> Entry {
    Entry {
        business_id: id(1),
        order_id: id(order),
        revision: 1.try_into().unwrap(),
        prospect: Recorded {
            at_us: START - 2 * DAY,
            yen: 80_000,
        },
        order: Recorded {
            at_us: START - DAY,
            yen: 90_000,
        },
        revenue: Recorded {
            at_us: START,
            yen: 100_000,
        },
        payment: Recorded {
            at_us: START + DAY,
            yen: 99_000,
        },
        touches: vec![],
        direct: Some(DirectCost {
            materials: 5_000,
            purchases: 2_000,
            subcontracting: 20_000,
            expenses: 3_000,
        }),
        work: Some(BTreeMap::from([(id(9), person())])),
    }
}

fn value(metric: Metric, numerator: i128, denominator: i128) {
    let actual = metric.value().unwrap();
    assert!(actual.denominator > 0);
    assert_eq!(
        actual.numerator * denominator,
        numerator * actual.denominator
    );
}

fn counts(metric: Metric, total: usize, included: usize) {
    assert_eq!(
        (metric.total(), metric.included(), metric.excluded()),
        (total, included, total - included)
    );
}

#[test]
fn basis_uses_its_own_date_and_amount() {
    let ledger = [entry(1)];
    for (basis, day, yen) in [
        (Prospect, -2, 80_000),
        (Order, -1, 90_000),
        (Revenue, 0, 100_000),
        (Payment, 1, 99_000),
    ] {
        let in_period = Query {
            basis,
            start_day: day,
            end_day: day + 1,
            ..query()
        };
        let report = calculate(in_period, &ledger).unwrap();
        assert_eq!(report.query, in_period);
        value(report.totals.amount, yen, 1);
        let other = Query {
            start_day: day + 1,
            end_day: day + 2,
            ..in_period
        };
        let excluded = calculate(other, &ledger).unwrap();
        counts(excluded.totals.amount, 1, 0);
        assert!(excluded.totals.amount.value().is_none());
        assert!(excluded.by_channel.is_empty());
    }
}

#[test]
fn local_day_is_half_open_and_uses_the_offset_before_flooring() {
    let mut row = entry(1);
    for (time, included) in [
        (START - 1, 0),
        (START, 1),
        (START + DAY - 1, 1),
        (START + DAY, 0),
        (i64::MIN, 0),
        (i64::MAX, 0),
    ] {
        row.revenue = Recorded {
            at_us: time,
            yen: 1,
        };
        counts(
            calculate(query(), std::slice::from_ref(&row))
                .unwrap()
                .totals
                .amount,
            1,
            included,
        );
    }
    let utc = Query {
        utc_offset_minutes: 0,
        ..query()
    };
    counts(calculate(utc, &[entry(1)]).unwrap().totals.amount, 1, 0);
}

#[test]
fn pending_and_not_applicable_are_traceable_without_dates() {
    let states = [
        Unconfirmed { due_us: None },
        AwaitingResult { due_us: None },
        AwaitingResult {
            due_us: Some(START),
        },
        NotApplicable,
    ];
    let ledger: Vec<_> = states
        .iter()
        .enumerate()
        .map(|(i, &revenue)| Entry {
            revenue,
            ..entry(i as u128 + 1)
        })
        .collect();
    let report = calculate(query(), &ledger).unwrap();
    counts(report.totals.amount, 4, 0);
    for (detail, expected) in report.details.iter().zip(states) {
        assert_eq!(detail.event, expected);
        assert!(detail.metrics.is_none() && detail.shares.is_empty());
    }
}

#[test]
fn replay_is_idempotent_and_equal_prices_do_not_identify_orders() {
    let ledger = [entry(1), entry(2), entry(1)];
    let report = calculate(query(), &ledger).unwrap();
    counts(report.totals.amount, 2, 2);
    value(report.totals.amount, 200_000, 1);
    assert_eq!(report.by_channel, BTreeMap::from([(None, 200_000)]));
    assert_eq!(
        report.details[0].shares,
        [Share {
            touch: None,
            yen: 100_000
        }]
    );
}

#[test]
fn correction_moving_out_of_period_cannot_resurrect_a_previous_version() {
    let corrected = Entry {
        revision: 2.try_into().unwrap(),
        revenue: Recorded {
            at_us: START + DAY,
            yen: 1,
        },
        ..entry(1)
    };
    let old = [entry(1)];
    let before = calculate(query(), &old).unwrap();
    let ledger = [corrected.clone(), entry(1)];
    let after = calculate(query(), &ledger).unwrap();
    counts(after.totals.amount, 1, 0);
    assert_eq!(after.details[0].source, &corrected);
    assert_eq!(calculate(query(), &[entry(1), corrected]).unwrap(), after);
    value(before.totals.amount, 100_000, 1);
}

#[test]
fn conflicting_versions_and_foreign_businesses_are_rejected_even_if_obsolete() {
    let newer = Entry {
        revision: 2.try_into().unwrap(),
        ..entry(1)
    };
    let conflict = Entry {
        revenue: NotApplicable,
        ..entry(1)
    };
    let foreign = Entry {
        business_id: id(2),
        ..entry(1)
    };
    assert_eq!(
        calculate(query(), &[newer.clone(), conflict, entry(1)]),
        Err(Error::ConflictingRevision)
    );
    assert_eq!(
        calculate(query(), &[foreign, newer]),
        Err(Error::BusinessMismatch)
    );
}

fn touch(index: u128, at_us: i64, channel: Option<Id>) -> Touch {
    Touch {
        id: id(index),
        at_us,
        channel,
    }
}

#[test]
fn attribution_methods_are_exclusive_and_use_distinct_touches_in_time_order() {
    let first = touch(2, START - 2, Some(id(10)));
    let last = touch(1, START - 1, None);
    let ledger = [Entry {
        revenue: Recorded {
            at_us: START,
            yen: 100_001,
        },
        touches: vec![last, first, last],
        ..entry(1)
    }];
    for (attribution, expected) in [
        (First, vec![(Some(id(10)), 100_001)]),
        (Last, vec![(None, 100_001)]),
        (Equal, vec![(Some(id(10)), 50_001), (None, 50_000)]),
    ] {
        let report = calculate(
            Query {
                attribution,
                ..query()
            },
            &ledger,
        )
        .unwrap();
        assert_eq!(report.by_channel, expected.into_iter().collect());
        value(report.totals.amount, 100_001, 1);
        value(report.totals.gross_profit, 70_001, 1);
    }
}

#[test]
fn every_yen_is_allocated_even_when_contacts_outnumber_yen_or_share_a_channel() {
    let mut row = entry(1);
    row.touches = vec![
        touch(3, 0, None),
        touch(1, 0, Some(id(4))),
        touch(2, 0, Some(id(4))),
    ];
    for yen in [0, 1, 2, 3, 4, 5, u64::MAX] {
        row.revenue = Recorded { at_us: 1, yen };
        let report = calculate(query(), std::slice::from_ref(&row)).unwrap();
        let shares = &report.details[0].shares;
        assert_eq!(shares.len(), 3);
        assert_eq!(shares[0].touch.unwrap().id, id(1));
        assert_eq!(shares[0].yen, yen.div_ceil(3));
        assert_eq!(shares[2].yen, yen / 3);
        assert_eq!(report.by_channel[&Some(id(4))], i128::from(yen - yen / 3));
        assert_eq!(report.by_channel.values().sum::<i128>(), i128::from(yen));
    }
}

#[test]
fn a_contradictory_touch_does_not_choose_an_arbitrary_channel() {
    let row = Entry {
        touches: vec![touch(1, START, None), touch(1, START, Some(id(2)))],
        ..entry(1)
    };
    assert_eq!(calculate(query(), &[row]), Err(Error::ConflictingTouch));
}

#[test]
fn only_touches_in_scope_can_conflict_with_each_other() {
    let prior = touch(1, START - DAY, Some(id(10)));
    let later = touch(1, START, Some(id(20)));
    for touches in [vec![prior, later], vec![later, prior]] {
        let ledger = [Entry {
            touches,
            ..entry(1)
        }];
        let order = Query {
            basis: Order,
            start_day: -1,
            ..query()
        };
        let report = calculate(order, &ledger).unwrap();
        assert_eq!(report.by_channel, BTreeMap::from([(Some(id(10)), 90_000)]));
        assert_eq!(calculate(query(), &ledger), Err(Error::ConflictingTouch));
    }
}

#[test]
fn attribution_cannot_look_past_the_selected_event() {
    let before = touch(1, START - DAY, Some(id(10)));
    let after = touch(2, START, Some(id(20)));
    let ledger = [Entry {
        touches: vec![after, before],
        ..entry(1)
    }];
    for attribution in [First, Last, Equal] {
        let order = Query {
            basis: Order,
            attribution,
            start_day: -1,
            ..query()
        };
        let report = calculate(order, &ledger).unwrap();
        assert_eq!(report.by_channel, BTreeMap::from([(Some(id(10)), 90_000)]));
        let unknown = calculate(
            Query {
                basis: Prospect,
                start_day: -2,
                ..order
            },
            &ledger,
        )
        .unwrap();
        assert_eq!(unknown.by_channel, BTreeMap::from([(None, 80_000)]));
    }
    let sale = calculate(query(), &ledger).unwrap();
    assert_eq!(
        sale.by_channel,
        BTreeMap::from([(Some(id(10)), 50_000), (Some(id(20)), 50_000)])
    );
}

#[test]
fn zero_minutes_require_no_rate_and_do_not_inflate_gross_per_hour() {
    let mut first = entry(1);
    let idle = Work {
        sales: 0,
        estimate: 0,
        proposal: 0,
        production: 0,
        revision: 0,
        maintenance: 0,
        hourly_yen: None,
    };
    first.work.as_mut().unwrap().insert(id(10), idle);
    let second = Entry {
        work: Some(BTreeMap::from([(id(10), idle)])),
        ..entry(2)
    };
    let third = Entry {
        work: None,
        ..entry(3)
    };
    let ledger = [first, second, third];
    let report = calculate(query(), &ledger).unwrap();
    let totals = report.totals;
    value(totals.gross_profit, 210_000, 1);
    counts(totals.minutes, 3, 2);
    value(totals.minutes, 600, 1);
    counts(totals.labor_cost, 3, 2);
    value(totals.labor_cost, 30_000, 1);
    value(totals.after_labor, 110_000, 1);
    counts(totals.gross_per_hour, 3, 1);
    value(totals.gross_per_hour, 7_000, 1);
    counts(totals.gross_per_day, 3, 1);
    value(totals.gross_per_day, 56_000, 1);
    let zero = report.details[1].metrics.as_ref().unwrap();
    value(zero.labor_cost, 0, 1);
    assert!(zero.gross_per_hour.value().is_none());
}

#[test]
fn gross_profit_and_labor_use_all_cost_and_time_categories() {
    let ledger = [entry(1)];
    let report = calculate(query(), &ledger).unwrap();
    let totals = &report.totals;
    assert_eq!(report.details[0].metrics.as_ref(), Some(totals));
    value(totals.amount, 100_000, 1);
    value(totals.direct_cost, 30_000, 1);
    value(totals.gross_profit, 70_000, 1);
    value(totals.gross_margin, 7, 10);
    value(totals.minutes, 600, 1);
    value(totals.gross_per_hour, 7_000, 1);
    value(totals.gross_per_day, 56_000, 1);
    value(totals.labor_cost, 30_000, 1);
    value(totals.after_labor, 40_000, 1);
    let shorter = Query {
        minutes_per_day: Some(390),
        ..query()
    };
    value(
        calculate(shorter, &ledger).unwrap().totals.gross_per_day,
        45_500,
        1,
    );
}

#[test]
fn known_subtotals_keep_matching_numerators_and_denominators() {
    let no_cost = Entry {
        direct: None,
        ..entry(2)
    };
    let no_time = Entry {
        work: None,
        revenue: Recorded {
            at_us: START,
            yen: 50_000,
        },
        ..entry(3)
    };
    let no_rate = Entry {
        work: Some(BTreeMap::from([(
            id(9),
            Work {
                hourly_yen: None,
                ..person()
            },
        )])),
        ..entry(4)
    };
    let ledger = [
        entry(1),
        no_cost,
        no_time,
        no_rate,
        Entry {
            revenue: NotApplicable,
            ..entry(5)
        },
    ];
    let report = calculate(query(), &ledger).unwrap();
    let totals = report.totals;
    counts(totals.amount, 5, 4);
    value(totals.amount, 350_000, 1);
    counts(totals.gross_profit, 5, 3);
    value(totals.gross_profit, 160_000, 1);
    value(totals.gross_margin, 160_000, 250_000);
    counts(totals.minutes, 5, 3);
    value(totals.minutes, 1_800, 1);
    counts(totals.gross_per_hour, 5, 2);
    value(totals.gross_per_hour, 7_000, 1);
    counts(totals.labor_cost, 5, 2);
    value(totals.labor_cost, 60_000, 1);
    counts(totals.after_labor, 5, 1);
    value(totals.after_labor, 40_000, 1);
    assert!(
        report.details[1]
            .metrics
            .as_ref()
            .unwrap()
            .gross_profit
            .value()
            .is_none()
    );
    assert!(
        report.details[2]
            .metrics
            .as_ref()
            .unwrap()
            .minutes
            .value()
            .is_none()
    );
    assert!(
        report.details[3]
            .metrics
            .as_ref()
            .unwrap()
            .after_labor
            .value()
            .is_none()
    );
}

#[test]
fn explicit_zero_is_known_but_division_by_zero_is_not_a_rate() {
    let zero = Entry {
        direct: Some(DirectCost {
            materials: 0,
            purchases: 0,
            subcontracting: 0,
            expenses: 0,
        }),
        work: Some(BTreeMap::new()),
        revenue: Recorded {
            at_us: START,
            yen: 0,
        },
        ..entry(1)
    };
    let totals = calculate(query(), &[zero]).unwrap().totals;
    for metric in [
        totals.amount,
        totals.direct_cost,
        totals.gross_profit,
        totals.minutes,
        totals.labor_cost,
        totals.after_labor,
    ] {
        counts(metric, 1, 1);
        value(metric, 0, 1);
    }
    counts(totals.gross_margin, 1, 1);
    assert_eq!(totals.gross_margin.value(), None);
    for metric in [totals.gross_per_hour, totals.gross_per_day] {
        counts(metric, 1, 0);
        assert_eq!(metric.value(), None);
    }
}

#[test]
fn loss_and_fractional_labor_are_preserved_per_person() {
    let one_minute = Work {
        sales: 1,
        estimate: 0,
        proposal: 0,
        production: 0,
        revision: 0,
        maintenance: 0,
        hourly_yen: Some(1),
    };
    let row = Entry {
        revenue: Recorded {
            at_us: START,
            yen: 20_000,
        },
        work: Some(BTreeMap::from([(id(1), one_minute), (id(2), person())])),
        ..entry(1)
    };
    let totals = calculate(query(), &[row]).unwrap().totals;
    value(totals.gross_profit, -10_000, 1);
    value(totals.gross_margin, -1, 2);
    value(totals.labor_cost, 1_800_001, 60);
    value(totals.after_labor, -2_400_001, 60);
}

#[test]
fn empty_ledger_does_not_claim_zero_and_invalid_settings_fail() {
    let totals = calculate(query(), &[]).unwrap().totals;
    counts(totals.amount, 0, 0);
    assert_eq!(totals.amount.value(), None);
    for bad in [
        Query {
            end_day: 0,
            ..query()
        },
        Query {
            utc_offset_minutes: -841,
            ..query()
        },
        Query {
            utc_offset_minutes: i16::MIN,
            ..query()
        },
    ] {
        assert_eq!(calculate(bad, &[]), Err(Error::InvalidPeriod));
    }
    for minutes in [0, 1441] {
        let bad = Query {
            minutes_per_day: Some(minutes),
            ..query()
        };
        assert_eq!(calculate(bad, &[]), Err(Error::InvalidDayLength));
    }
}
