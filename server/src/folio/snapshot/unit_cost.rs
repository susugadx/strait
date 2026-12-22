use super::*;
use report::unit_cost::{Input, calculate};

pub(super) fn observation(source: &Material) -> Result<report::Observation, ErrorCode> {
    let value: report::Observation =
        serde_json::from_value(source.content.clone()).map_err(|_| Denied)?;
    if source.evidence.locator.as_str() != "架空の受付集計"
        || Some(value.period()) != source.evidence.period
    {
        return Err(Denied);
    }
    Ok(value)
}

fn input(source: &Material, expected: &str) -> Result<Input, ErrorCode> {
    if source.evidence.locator.as_str() != expected {
        return Err(Denied);
    }
    serde_json::from_value(source.content.clone()).map_err(|_| Denied)
}

impl Snapshot {
    pub(super) fn resolve_report(
        &self,
        run: Uuid,
        refs: Option<&[SourceRef]>,
    ) -> Result<Resolved<'_>, ErrorCode> {
        let sources = match refs {
            Some(refs) => self.cited(run, refs).ok_or(Denied)?,
            None => {
                // 最新表示は SQL の期間順。複数の集計から任意の2版を推測しない。
                let mut summaries = Vec::new();
                for m in self.materials.iter().filter(|m| m.run_id == run) {
                    match m.evidence.locator.as_str() {
                        "架空の受付集計" => summaries.push(m),
                        "架空の費用明細" | "架空の実受付明細" => {}
                        _ => return Err(Denied),
                    }
                }
                summaries
            }
        };
        let [first, second] = sources.as_slice() else {
            return Err(Denied);
        };
        let before = observation(first)?;
        let after = observation(second)?;
        let comparison = report::compare(&before, &after)?;
        if before.unit_cost_sources().is_some() {
            return Err(Denied);
        }

        // 旧版も同居できる。明細は後期が指定した版だけを同じ実行から取る。
        let unit_cost = if let Some(basis) = after.unit_cost_sources() {
            let details = self
                .cited(run, &[basis.cost, basis.receptions])
                .ok_or(Denied)?;
            let [cost, receptions] = details.as_slice() else {
                return Err(Denied);
            };
            Some(
                calculate(
                    &after,
                    &second.evidence,
                    &cost.evidence,
                    &input(cost, "架空の費用明細")?,
                    &receptions.evidence,
                    &input(receptions, "架空の実受付明細")?,
                )
                .map_err(|_| Denied)?,
            )
        } else {
            None
        };
        Ok(Resolved {
            sources,
            comparison: Some(comparison),
            unit_cost,
        })
    }
}
