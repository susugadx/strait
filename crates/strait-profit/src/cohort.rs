//! 受付から同じ日数を経過した案件の成約率を集計する。

use std::collections::{BTreeMap, BTreeSet};
use std::num::NonZeroU32;

use super::{Basis, Entry, Event, Fraction, Id, Query, latest, validate_query};

const DAY_US: i128 = 86_400_000_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Reception {
    pub business_id: Id,
    pub order_id: Id,
    pub revision: NonZeroU32,
    pub received_us: i64,
    /// 受付以降の成約の有無を漏れなく照合した最終時点。
    pub checked_through_us: Option<i64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    Outside,
    InProgress,
    Missing,
    Won,
    NotWon,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Row {
    pub order_id: Id,
    pub revision: NonZeroU32,
    pub order: Event,
    /// 判定した注文と同じ版の受付。旧版の受付は引き継がない。
    pub reception: Option<Reception>,
    pub state: State,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Cohort {
    pub query: Query,
    pub as_of_us: i64,
    pub days: u32,
    /// 注文IDの昇順。各注文の最新版を1行返す。
    pub rows: Vec<Row>,
    pub won: usize,
    /// 成約と、期間内の未成約を確認できた件数の合計。
    pub compared: usize,
    pub in_progress: usize,
    pub missing: usize,
    pub outside: usize,
    /// 比較対象がない場合は None。成約0件の分数とは区別する。
    pub compared_rate: Option<Fraction>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    OrderBasisRequired,
    InvalidDays,
    Profit(super::Error),
    ReceptionBusinessMismatch,
    UnmatchedReception,
    ConflictingReception,
    InvalidTimeline,
}

fn index_receptions(
    query: Query,
    entries: &[Entry],
    receptions: &[Reception],
) -> Result<BTreeMap<(Id, NonZeroU32), Reception>, Error> {
    let order_versions: BTreeSet<_> = entries
        .iter()
        .map(|entry| (entry.order_id, entry.revision))
        .collect();
    let mut history = BTreeMap::new();
    for &reception in receptions {
        if reception.business_id != query.business_id {
            return Err(Error::ReceptionBusinessMismatch);
        }
        let key = (reception.order_id, reception.revision);
        if !order_versions.contains(&key) {
            return Err(Error::UnmatchedReception);
        }
        if let Some(previous) = history.insert(key, reception)
            && previous != reception
        {
            return Err(Error::ConflictingReception);
        }
    }
    Ok(history)
}

fn classify(
    query: Query,
    as_of_us: i64,
    duration_us: i128,
    order: Event,
    reception: Option<&Reception>,
) -> Result<State, Error> {
    if let Event::Recorded { at_us, .. } = order
        && (at_us > as_of_us || reception.is_some_and(|row| at_us < row.received_us))
    {
        return Err(Error::InvalidTimeline);
    }

    let Some(reception) = reception else {
        return Ok(State::Missing);
    };
    let received_us = reception.received_us;
    if received_us > as_of_us
        || reception
            .checked_through_us
            .is_some_and(|checked| !(received_us..=as_of_us).contains(&checked))
    {
        return Err(Error::InvalidTimeline);
    }
    if !query.contains(received_us) {
        return Ok(State::Outside);
    }

    let deadline = i128::from(received_us) + duration_us;
    if i128::from(as_of_us) < deadline {
        return Ok(State::InProgress);
    }
    Ok(match order {
        Event::Recorded { at_us, .. } if i128::from(at_us) < deadline => State::Won,
        Event::Recorded { .. } => State::NotWon,
        Event::Unconfirmed { .. } | Event::AwaitingResult { .. } => {
            if reception
                .checked_through_us
                .is_some_and(|checked| i128::from(checked) >= deadline)
            {
                State::NotWon
            } else {
                State::Missing
            }
        }
        Event::NotApplicable => State::Missing,
    })
}

/// 一事業の注文と受付を集計する。認可は呼出側が行う。
/// 過去の再計算でも、集計前と結果を返す直前に集計と明細の閲覧に対する現在の許諾を確認する。
/// 当時に固定するのは集計条件と入力版だけであり、許可がなければ集計値も明細も返さない。
/// 観測期間は受付を含み、受付から指定日数が経過した時刻を含まない。
pub fn conversion(
    query: Query,
    as_of_us: i64,
    days: u32,
    entries: &[Entry],
    receptions: &[Reception],
) -> Result<Cohort, Error> {
    if query.basis != Basis::Order {
        return Err(Error::OrderBasisRequired);
    }
    if days == 0 {
        return Err(Error::InvalidDays);
    }
    validate_query(query).map_err(Error::Profit)?;
    let selected = latest(query, entries).map_err(Error::Profit)?;
    let reception_history = index_receptions(query, entries, receptions)?;
    let duration_us = i128::from(days) * DAY_US;

    let mut cohort = Cohort {
        query,
        as_of_us,
        days,
        rows: Vec::with_capacity(selected.len()),
        won: 0,
        compared: 0,
        in_progress: 0,
        missing: 0,
        outside: 0,
        compared_rate: None,
    };
    for entry in selected.into_values() {
        let key = (entry.order_id, entry.revision);
        let reception = reception_history.get(&key);
        let state = classify(query, as_of_us, duration_us, entry.order, reception)?;
        match state {
            State::Won => {
                cohort.won += 1;
                cohort.compared += 1;
            }
            State::NotWon => cohort.compared += 1,
            State::InProgress => cohort.in_progress += 1,
            State::Missing => cohort.missing += 1,
            State::Outside => cohort.outside += 1,
        }
        cohort.rows.push(Row {
            order_id: entry.order_id,
            revision: entry.revision,
            order: entry.order,
            reception: reception.copied(),
            state,
        });
    }
    cohort.compared_rate = (cohort.compared > 0).then(|| Fraction {
        numerator: cohort.won as i128,
        denominator: cohort.compared as i128,
    });
    Ok(cohort)
}
