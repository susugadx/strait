use strait_contract::{Id, Purpose, Request, SourceRef, WorkScope};

use crate::{Interrupted, Stop};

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

#[derive(Default)]
pub(super) struct Evidence {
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
    pub(super) fn record(
        &mut self,
        request: &Request,
        versions: &[SourceRef],
        next: &Pending,
        result: Result<Receipt, Interrupted>,
    ) -> Result<(), Stop> {
        let Ok(receipt) = result else {
            self.history.push(Observation::Interrupted(next.clone()));
            return Err(Stop::Interrupted);
        };
        receipt.validate(request, versions, next)?;
        let advances = receipt.versions.iter().any(|v| next.versions.contains(v));
        if receipt.conflict && (receipt.check == Check::FollowUp || !advances) {
            self.history.push(Observation::Unresolved(receipt));
            return Err(Stop::UnresolvedConflict);
        }
        if !advances {
            return Err(Stop::NoProgress);
        }
        self.history.push(Observation::Recorded {
            receipt_index: self.receipts.len(),
        });
        self.receipts.push(receipt);
        Ok(())
    }

    pub(super) fn missing(&self, request: &Request, versions: &[SourceRef]) -> Vec<Pending> {
        let mut pending = vec![];
        for &check in required(request) {
            let missing: Vec<_> = versions
                .iter()
                .copied()
                .filter(|v| match check {
                    Check::FollowUp => self.needs_follow_up(v),
                    _ => !self
                        .receipts
                        .iter()
                        .any(|r| r.check == check && r.versions.contains(v)),
                })
                .collect();
            if !missing.is_empty() {
                pending.push(Pending {
                    check,
                    versions: missing,
                });
            }
        }
        pending
    }

    fn needs_follow_up(&self, version: &SourceRef) -> bool {
        // 通常の手順での矛盾は全版を対象にする。その後は版ごとの最後の追加確認で判断する。
        for event in self.history.iter().rev() {
            let receipt = match event {
                Observation::Recorded { receipt_index } => &self.receipts[*receipt_index],
                Observation::Unresolved(receipt) => receipt,
                Observation::Interrupted(_) => continue,
            };
            // どの版か特定できない矛盾は、確認済みの版も含めて解消する。
            if receipt.conflict && receipt.versions.is_empty() {
                return true;
            }
            if receipt.check == Check::FollowUp {
                if receipt.versions.contains(version) {
                    return receipt.conflict;
                }
            } else if receipt.conflict {
                return true;
            }
        }
        false
    }
}

pub(super) fn unique(versions: &[SourceRef]) -> bool {
    let mut seen = std::collections::HashSet::new();
    versions.iter().all(|v| seen.insert(v))
}

impl Receipt {
    fn validate(
        &self,
        request: &Request,
        versions: &[SourceRef],
        pending: &Pending,
    ) -> Result<(), Stop> {
        if self.scope != request.scope()
            || Some(self.request_id) != request.request_id()
            || self.check != pending.check
            || !unique(&self.versions)
            || self.versions.iter().any(|v| !versions.contains(v))
        {
            return Err(Stop::InvalidReceipt);
        }
        Ok(())
    }
}
