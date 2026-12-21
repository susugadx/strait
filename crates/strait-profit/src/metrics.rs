use crate::{DirectCost, Entry, Error, Work};

/// 正確な分数。分母は常に正。表示の丸めは行わない。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Fraction {
    pub numerator: i128,
    pub denominator: i128,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Metric {
    total: usize,
    included: usize,
    numerator: i128,
    denominator: i128,
}

impl Metric {
    pub fn total(self) -> usize {
        self.total
    }

    /// 分子・分母の両方の入力が揃う件数。分母の合計が0なら値は保留。
    pub fn included(self) -> usize {
        self.included
    }

    pub fn excluded(self) -> usize {
        self.total - self.included
    }

    pub fn value(self) -> Option<Fraction> {
        (self.included > 0 && self.denominator > 0).then_some(Fraction {
            numerator: self.numerator,
            denominator: self.denominator,
        })
    }

    fn empty(total: usize) -> Self {
        Self {
            total,
            included: 0,
            numerator: 0,
            denominator: 0,
        }
    }

    fn single(input: Option<(i128, i128)>) -> Self {
        match input {
            Some((numerator, denominator)) => Self {
                total: 1,
                included: 1,
                numerator,
                denominator,
            },
            None => Self::empty(1),
        }
    }

    // 円や分は単位を固定して分子だけを足す。率・単位当たりは分母も足す。
    fn add_sum(&mut self, item: Self) -> Result<(), Error> {
        if item.included > 0 {
            self.numerator = add(self.numerator, item.numerator)?;
            self.denominator = item.denominator;
            self.included += 1;
        }
        Ok(())
    }

    fn add_ratio(&mut self, item: Self) -> Result<(), Error> {
        let denominator = add(self.denominator, item.denominator)?;
        self.add_sum(item)?;
        self.denominator = denominator;
        Ok(())
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct Metrics {
    /// 選択基準の金額。売上計上を選んだ場合だけ売上を表す。
    pub amount: Metric,
    pub direct_cost: Metric,
    pub gross_profit: Metric,
    /// 粗利÷選択基準の金額。70%なら 7/10 相当。
    pub gross_margin: Metric,
    pub minutes: Metric,
    pub gross_per_hour: Metric,
    pub gross_per_day: Metric,
    pub labor_cost: Metric,
    pub after_labor: Metric,
}

fn add(a: i128, b: i128) -> Result<i128, Error> {
    a.checked_add(b).ok_or(Error::Overflow)
}

impl DirectCost {
    fn yen(self) -> i128 {
        [
            self.materials,
            self.purchases,
            self.subcontracting,
            self.expenses,
        ]
        .into_iter()
        .map(i128::from)
        .sum()
    }
}

impl Work {
    fn minutes(self) -> i128 {
        [
            self.sales,
            self.estimate,
            self.proposal,
            self.production,
            self.revision,
            self.maintenance,
        ]
        .into_iter()
        .map(i128::from)
        .sum()
    }
}

// 単価不明でも工数は利用できる。円未満を保つため労務費は60倍したまま集計。
fn effort(entry: &Entry) -> Result<(Option<i128>, Option<i128>), Error> {
    let Some(work) = &entry.work else {
        return Ok((None, None));
    };
    let mut minutes = 0;
    let mut labor = Some(0);
    for person in work.values() {
        let time = person.minutes();
        if time == 0 {
            continue;
        }
        minutes = add(minutes, time)?;
        labor = match (labor, person.hourly_yen) {
            (Some(cost), Some(rate)) => Some(add(cost, time * i128::from(rate))?),
            _ => None,
        };
    }
    Ok((Some(minutes), labor))
}

impl Metrics {
    pub(super) fn empty(total: usize) -> Self {
        let empty = Metric::empty(total);
        Self {
            amount: empty,
            direct_cost: empty,
            gross_profit: empty,
            gross_margin: empty,
            minutes: empty,
            gross_per_hour: empty,
            gross_per_day: empty,
            labor_cost: empty,
            after_labor: empty,
        }
    }

    pub(super) fn for_entry(entry: &Entry, yen: u64, day_minutes: u16) -> Result<Self, Error> {
        let amount = i128::from(yen);
        let cost = entry.direct.map(DirectCost::yen);
        let gross = cost.map(|v| amount - v);
        let (minutes, labor) = effort(entry)?;
        // 単一案件の粗利の絶対値は u64 4個分以内。1人工は最大1,440分。
        let per = |unit: i128| {
            Metric::single(
                gross
                    .zip(minutes.filter(|&m| m > 0))
                    .map(|(g, m)| (g * unit, m)),
            )
        };
        let after = match gross.zip(labor) {
            Some((g, l)) => Some((add(g * 60, -l)?, 60)),
            None => None,
        };
        Ok(Self {
            amount: Metric::single(Some((amount, 1))),
            direct_cost: Metric::single(cost.map(|c| (c, 1))),
            gross_profit: Metric::single(gross.map(|g| (g, 1))),
            gross_margin: Metric::single(gross.map(|g| (g, amount))),
            minutes: Metric::single(minutes.map(|m| (m, 1))),
            gross_per_hour: per(60),
            gross_per_day: per(i128::from(day_minutes)),
            labor_cost: Metric::single(labor.map(|l| (l, 60))),
            after_labor: Metric::single(after),
        })
    }

    pub(super) fn include(&mut self, item: &Self) -> Result<(), Error> {
        self.amount.add_sum(item.amount)?;
        self.direct_cost.add_sum(item.direct_cost)?;
        self.gross_profit.add_sum(item.gross_profit)?;
        self.gross_margin.add_ratio(item.gross_margin)?;
        self.minutes.add_sum(item.minutes)?;
        self.gross_per_hour.add_ratio(item.gross_per_hour)?;
        self.gross_per_day.add_ratio(item.gross_per_day)?;
        self.labor_cost.add_sum(item.labor_cost)?;
        self.after_labor.add_sum(item.after_labor)
    }
}
