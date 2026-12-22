//! 複数の観測期間を既存の明細形式で受領し、期間順に状態を確認する。
use std::collections::HashSet;

use strait_contract::{Id, WorkScope};

use crate::{Current, Definition, Error, Intake, MAX_ROWS, Receipt};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PeriodStatus {
    pub definition: Definition,
    pub current: Current,
}

fn checked_sources(
    intake: &Intake,
    scope: WorkScope,
    expected: &[Definition],
) -> Result<Vec<Id>, Error> {
    intake.check(scope)?;
    if expected.is_empty() || expected.len() > MAX_ROWS {
        return Err(Error::Plan);
    }

    let mut seen = HashSet::new();
    let mut sources = Vec::with_capacity(expected.len());
    for &definition in expected {
        let id = definition.source_id;
        if !seen.insert(id) || intake.definition(scope, id)? != definition {
            return Err(Error::Plan);
        }

        // 差分が別ファイルに分かれても、同じ対象と指標の観測期間を重ねない。
        let overlaps = intake.series.values().any(|series| {
            let other = series.definition;
            other.source_id != id
                && other.subject_id == definition.subject_id
                && other.metric == definition.metric
                && other.period.start_at().as_datetime() < definition.period.end_at().as_datetime()
                && definition.period.start_at().as_datetime() < other.period.end_at().as_datetime()
        });
        if overlaps {
            return Err(Error::Plan);
        }
        sources.push(id);
    }
    Ok(sources)
}

/// 呼出側が現在の取込許可を照合し、今回の入力に対応する出典定義を渡す。
pub fn import(
    intake: &mut Intake,
    scope: WorkScope,
    expected: &[Definition],
    bytes: &[u8],
) -> Result<Receipt, Error> {
    let sources = checked_sources(intake, scope, expected)?;
    intake.import(scope, &sources, bytes)
}

/// 呼出側が現在の閲覧許可を照合し、閲覧できる出典定義を渡す。
/// 観測期間の開始順に返す。同時刻に始まる場合は指定順を維持する。
pub fn current(
    intake: &Intake,
    scope: WorkScope,
    expected: &[Definition],
) -> Result<Vec<PeriodStatus>, Error> {
    let sources = checked_sources(intake, scope, expected)?;
    let mut periods = Vec::with_capacity(expected.len());
    for (id, &definition) in sources.into_iter().zip(expected) {
        periods.push(PeriodStatus {
            definition,
            current: intake.current(scope, id)?,
        });
    }
    periods.sort_by_key(|item| item.definition.period.start_at().as_datetime());
    Ok(periods)
}
