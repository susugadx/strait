use strait_contract::{Id, Purpose, Request, SourceRef, WorkScope};

use std::collections::HashSet;

use crate::Stop;

/// 各道具は対象のどの出典版を実際に確認できたかを返す。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Check {
    Search,
    Original,
    Aggregate,
    Counterexample,
    FollowUp,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Receipt {
    pub scope: WorkScope,
    pub request_id: Id,
    pub check: Check,
    pub versions: Vec<SourceRef>,
    pub conflict: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pending {
    pub check: Check,
    pub versions: Vec<SourceRef>,
}

/// 確認が進んだ記録、確認を進められなかった矛盾、中断を発生順に残す。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Observation {
    /// Report の receipts を 0 から数えた位置。
    Recorded {
        receipt_index: usize,
    },
    Unresolved(Receipt),
    Interrupted(Pending),
}

#[derive(PartialEq)]
pub(super) struct Evidence {
    all: HashSet<SourceRef>,
    // 手順の順序は固定し、各手順でまだ確認の必要な版だけを持つ。
    remaining: Vec<(Check, HashSet<SourceRef>)>,
    pub(super) receipts: Vec<Receipt>,
    pub(super) history: Vec<Observation>,
}

pub(super) fn required(request: &Request) -> &'static [Check] {
    use Check::*;
    match request.scope().purpose {
        Purpose::ClientOperations => &[Search, Original, Aggregate, Counterexample, FollowUp],
        _ => &[Original, FollowUp],
    }
}

impl Evidence {
    pub(super) fn new(request: &Request, versions: &[SourceRef]) -> Self {
        let all: HashSet<_> = versions.iter().copied().collect();
        let mut remaining = Vec::new();
        for &check in required(request) {
            let pending = if check == Check::FollowUp {
                HashSet::new()
            } else {
                all.clone()
            };
            remaining.push((check, pending));
        }
        Self {
            all,
            remaining,
            receipts: Vec::new(),
            history: Vec::new(),
        }
    }

    fn open(&self) -> impl Iterator<Item = &(Check, HashSet<SourceRef>)> {
        self.remaining.iter().filter(|(_, set)| !set.is_empty())
    }

    // 集合の順序は使わず、命令や表示に必要な分だけを受付順に並べる。
    pub(super) fn pending<'a>(
        &'a self,
        versions: &'a [SourceRef],
    ) -> impl Iterator<Item = Pending> + 'a {
        self.open().map(|(check, set)| Pending {
            check: *check,
            versions: versions
                .iter()
                .copied()
                .filter(|v| set.contains(v))
                .collect(),
        })
    }

    pub(super) fn record(
        &mut self,
        request: &Request,
        versions: &[SourceRef],
        result: Result<Receipt, &Pending>,
    ) -> Result<(), Stop> {
        let receipt = match result {
            Err(next) => {
                if self.pending(versions).next().as_ref() != Some(next) {
                    return Err(Stop::InvalidReceipt);
                }
                self.history.push(Observation::Interrupted(next.clone()));
                return Err(Stop::Interrupted);
            }
            Ok(receipt) => receipt,
        };
        let Some((check, missing)) = self.open().next() else {
            return Err(Stop::InvalidReceipt);
        };
        receipt.validate(request, &self.all, *check)?;
        let advances = receipt.versions.iter().any(|v| missing.contains(v));
        if receipt.conflict {
            let Some((_, follow_up)) = self
                .remaining
                .iter_mut()
                .find(|(c, _)| *c == Check::FollowUp)
            else {
                return Err(Stop::InvalidReceipt);
            };
            if receipt.check != Check::FollowUp || receipt.versions.is_empty() {
                follow_up.clone_from(&self.all);
            } else {
                follow_up.extend(&receipt.versions);
            }
            if receipt.check == Check::FollowUp || !advances {
                self.history.push(Observation::Unresolved(receipt));
                return Err(Stop::UnresolvedConflict);
            }
        }
        if !advances {
            return Err(Stop::NoProgress);
        }
        for (check, missing) in &mut self.remaining {
            if *check == receipt.check {
                for version in &receipt.versions {
                    missing.remove(version);
                }
            }
        }
        self.history.push(Observation::Recorded {
            receipt_index: self.receipts.len(),
        });
        self.receipts.push(receipt);
        Ok(())
    }
}

pub(super) fn unique(versions: &[SourceRef]) -> bool {
    let mut seen = HashSet::new();
    versions.iter().all(|v| seen.insert(v))
}

impl Receipt {
    fn validate(
        &self,
        request: &Request,
        versions: &HashSet<SourceRef>,
        expected: Check,
    ) -> Result<(), Stop> {
        if self.scope != request.scope()
            || Some(self.request_id) != request.request_id()
            || self.check != expected
            || !unique(&self.versions)
            || self.versions.iter().any(|v| !versions.contains(v))
        {
            return Err(Stop::InvalidReceipt);
        }
        Ok(())
    }
}
