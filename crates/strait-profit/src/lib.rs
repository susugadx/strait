//! 認可済みの一事業の台帳から、選択した基準の案件別採算を計算する。
//! 金額は円、日時は Unix 時刻（UTC、マイクロ秒）。権限の確認と版の保存は呼出側が担う。

use std::collections::BTreeMap;
use std::num::{NonZeroU32, NonZeroU128};

pub mod cohort;
mod metrics;
pub mod proposal;
pub use metrics::{Fraction, Metric, Metrics};

pub type Id = NonZeroU128;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Basis {
    Prospect,
    Order,
    Revenue,
    Payment,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Attribution {
    First,
    Last,
    Equal,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Event {
    /// この基準の日時と金額が揃った。見込みの金額は実績に転用しない。
    Recorded {
        at_us: i64,
        yen: u64,
    },
    Unconfirmed {
        due_us: Option<i64>,
    },
    AwaitingResult {
        due_us: Option<i64>,
    },
    NotApplicable,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Query {
    pub business_id: Id,
    pub basis: Basis,
    pub attribution: Attribution,
    /// 現地暦の1970年1月1日を0とした開始日と終了日（終了日は含まない）。
    pub start_day: i32,
    pub end_day: i32,
    pub utc_offset_minutes: i16,
    /// 1人工の分数。未指定時は8時間。
    pub minutes_per_day: Option<u16>,
}

impl Query {
    pub fn day_minutes(self) -> u16 {
        self.minutes_per_day.unwrap_or(8 * 60)
    }

    fn contains(self, at_us: i64) -> bool {
        let local = i128::from(at_us) + i128::from(self.utc_offset_minutes) * 60_000_000;
        let day = local.div_euclid(86_400_000_000);
        (i128::from(self.start_day)..i128::from(self.end_day)).contains(&day)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Touch {
    pub id: Id,
    pub at_us: i64,
    pub channel: Option<Id>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DirectCost {
    pub materials: u64,
    pub purchases: u64,
    pub subcontracting: u64,
    pub expenses: u64,
}

/// 担当者一人の工数（分）と、この版で使う労務単価（円/時間）。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Work {
    pub sales: u32,
    pub estimate: u32,
    pub proposal: u32,
    pub production: u32,
    pub revision: u32,
    pub maintenance: u32,
    pub hourly_yen: Option<u32>,
}

/// 1案件1注文の全量スナップショット。同じ案件の訂正には新しい版を使う。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    pub business_id: Id,
    pub order_id: Id,
    pub revision: NonZeroU32,
    pub prospect: Event,
    pub order: Event,
    pub revenue: Event,
    pub payment: Event,
    pub touches: Vec<Touch>,
    /// 内訳に不明がある場合は None。共通費は含めない。
    pub direct: Option<DirectCost>,
    /// 未取得は None。工数なしと確認した場合は空の表を指定できる。
    pub work: Option<BTreeMap<Id, Work>>,
}

impl Entry {
    fn event(&self, basis: Basis) -> Event {
        match basis {
            Basis::Prospect => self.prospect,
            Basis::Order => self.order,
            Basis::Revenue => self.revenue,
            Basis::Payment => self.payment,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    InvalidPeriod,
    InvalidDayLength,
    BusinessMismatch,
    ConflictingRevision,
    ConflictingTouch,
    Overflow,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Share {
    pub touch: Option<Touch>,
    pub yen: u64,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Detail<'a> {
    pub source: &'a Entry,
    /// 期間外は Recorded のまま日時を保持する。対象外の行には配分も指標もない。
    pub event: Event,
    pub shares: Vec<Share>,
    pub metrics: Option<Metrics>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Report<'a> {
    pub query: Query,
    /// 案件ID順に最新版を1行ずつ。対象外も内訳の確認用に残す。
    pub details: Vec<Detail<'a>>,
    /// 経路不明は None に合算する。
    pub by_channel: BTreeMap<Option<Id>, i128>,
    pub totals: Metrics,
}

/// 期間判定より前に訂正を適用する。同じ版の相違は、より新しい版があっても拒否。
fn latest(query: Query, entries: &[Entry]) -> Result<BTreeMap<Id, &Entry>, Error> {
    let mut history = BTreeMap::new();
    for entry in entries {
        if entry.business_id != query.business_id {
            return Err(Error::BusinessMismatch);
        }
        let key = (entry.order_id, entry.revision);
        if let Some(previous) = history.insert(key, entry)
            && previous != entry
        {
            return Err(Error::ConflictingRevision);
        }
    }
    let mut selected = BTreeMap::new();
    for ((id, _), entry) in history {
        selected.insert(id, entry);
    }
    Ok(selected)
}

fn allocate(
    touches: &[Touch],
    at_us: i64,
    yen: u64,
    attribution: Attribution,
) -> Result<Vec<Share>, Error> {
    let mut unique = BTreeMap::new();
    // 同じ案件でも、受注後の接点は受注時の配分や重複判定に含めない。
    for &touch in touches.iter().filter(|t| t.at_us <= at_us) {
        if let Some(previous) = unique.insert(touch.id, touch)
            && previous != touch
        {
            return Err(Error::ConflictingTouch);
        }
    }
    let mut ordered: Vec<_> = unique.into_values().collect();
    if ordered.is_empty() {
        return Ok(vec![Share { touch: None, yen }]);
    }
    ordered.sort_unstable_by_key(|t| (t.at_us, t.id));
    let selected = match attribution {
        Attribution::First => &ordered[..1],
        Attribution::Last => &ordered[ordered.len() - 1..],
        Attribution::Equal => &ordered[..],
    };
    let n = selected.len() as u64;
    // 余りは時刻、同時刻ならIDの昇順で1円ずつ配る。
    Ok(selected
        .iter()
        .enumerate()
        .map(|(i, &touch)| Share {
            touch: Some(touch),
            yen: yen / n + u64::from((i as u64) < yen % n),
        })
        .collect())
}

fn validate_query(query: Query) -> Result<(), Error> {
    if query.start_day >= query.end_day || query.utc_offset_minutes.unsigned_abs() > 14 * 60 {
        return Err(Error::InvalidPeriod);
    }
    if !(1..=24 * 60).contains(&query.day_minutes()) {
        return Err(Error::InvalidDayLength);
    }

    Ok(())
}

/// 金額・原価・工数は採用案件単位で集計する。接点への配分は金額のみの別集計。
pub fn calculate(query: Query, entries: &[Entry]) -> Result<Report<'_>, Error> {
    validate_query(query)?;
    let selected = latest(query, entries)?;
    let mut details = Vec::with_capacity(selected.len());
    let mut by_channel = BTreeMap::<_, i128>::new();
    let mut totals = Metrics::empty(selected.len());
    for source in selected.into_values() {
        let event = source.event(query.basis);
        let mut detail = Detail {
            source,
            event,
            shares: vec![],
            metrics: None,
        };
        if let Event::Recorded { at_us, yen } = event
            && query.contains(at_us)
        {
            detail.shares = allocate(&source.touches, at_us, yen, query.attribution)?;
            for share in &detail.shares {
                let sum = by_channel
                    .entry(share.touch.and_then(|t| t.channel))
                    .or_default();
                *sum = sum
                    .checked_add(i128::from(share.yen))
                    .ok_or(Error::Overflow)?;
            }
            let metrics = Metrics::for_entry(source, yen, query.day_minutes())?;
            totals.include(&metrics)?;
            detail.metrics = Some(metrics);
        }
        details.push(detail);
    }
    Ok(Report {
        query,
        details,
        by_channel,
        totals,
    })
}
