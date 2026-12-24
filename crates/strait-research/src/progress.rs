//! 同じプロセスで、命令の反映を終えた一実行を引き継ぐ。
use strait_contract::{Request, SourceRef};
use strait_policy::Session;

use crate::{
    Check, Local, Model, Observation, Receipt, Run, State, Stop, Usage,
    evidence::{Evidence, required},
    sources::SearchTrail,
};

/// 接続側が同じ実行について別に固定した記録。利用者やモデルからは受け取らない。
/// versions は受付時の順序、usage は履歴に載らない失敗分も含む。
pub struct Frozen<'a> {
    pub session: Session,
    pub request: &'a Request,
    pub versions: &'a [SourceRef],
    pub model: &'a Model,
    pub usage: Usage,
    pub receipts: &'a [Receipt],
    pub history: &'a [Observation],
}

/// 退避した実行。複製や外部入力からの構築は提供しない。
pub struct Progress(Run);

/// 同じ実行の進捗と検索記録。再開の照合が済むまで資料を取り出せない。
pub struct SearchProgress {
    progress: Progress,
    trail: SearchTrail,
}

pub enum SearchResumeError {
    /// 現在の許可を確認できず、検索記録を破棄した。
    Unavailable(Box<Progress>),
    /// 接続側の記録が一致しない。元の組で照合し直せる。
    Mismatch(Box<SearchProgress>),
}

impl Run {
    fn can_pause(&self) -> bool {
        self.awaiting.is_none()
            && self.usage.model_calls == 0
            && self.summary.is_none()
            && !matches!(
                self.state,
                State::Complete | State::Paused(Stop::ResultUnknown | Stop::InvalidSummary)
            )
    }

    /// 実行を手放して退避する。照合不能・反映待ち・モデル命令確保後なら元の実行を返す。
    pub fn into_progress(self, local: &impl Local) -> Result<Progress, Box<Self>> {
        if self.current(local).is_err() || !self.can_pause() {
            return Err(Box::new(self));
        }
        Ok(Progress(self))
    }

    /// 検索が必要な実行とその検索記録を一緒に退避する。
    /// 失敗時は実行を返す。依頼や全資料の許可を確認できなければ検索記録は破棄する。
    pub fn into_search_progress(
        self,
        trail: SearchTrail,
        local: &impl Local,
    ) -> Result<SearchProgress, Box<(Self, Option<SearchTrail>)>> {
        if self.current(local).is_err() || !trail.within(&self.request, &self.versions) {
            return Err(Box::new((self, None)));
        }
        if !self.can_pause()
            || !required(&self.request).contains(&Check::Search)
            || !trail.covers_searches(&self.evidence.receipts)
        {
            return Err(Box::new((self, Some(trail))));
        }
        Ok(SearchProgress {
            progress: Progress(self),
            trail,
        })
    }
}

impl Progress {
    fn matches(&self, frozen: &Frozen<'_>) -> bool {
        let run = &self.0;
        frozen.session == run.session
            && frozen.request == &run.request
            && frozen.versions == run.versions
            && frozen.model == &run.model
            && frozen.usage == run.usage
            && frozen.receipts == run.evidence.receipts
            && frozen.history == run.evidence.history
            && frozen.history.len() <= frozen.usage.checks as usize
            && valid_history(frozen.request, frozen.versions, &run.evidence)
    }

    /// 照合に成功したときだけ実行を戻す。失敗時は元の進捗を保持できる。
    /// 実行 ID、予約の世代・期限と排他は接続側で確認する。
    pub fn resume(self, frozen: &Frozen<'_>, local: &impl Local) -> Result<Run, Box<Self>> {
        if self.0.current(local).is_err() || !self.matches(frozen) {
            return Err(Box::new(self));
        }
        Ok(self.0)
    }
}

impl SearchProgress {
    /// 組を作った後は進捗も検索記録も変更できない。全受付版の許可を改めて確認する。
    pub fn resume(
        self,
        frozen: &Frozen<'_>,
        local: &impl Local,
    ) -> Result<(Run, SearchTrail), SearchResumeError> {
        self.resume_if(frozen, local, true, |_| true)
    }

    /// 同じ実行を照合できない場合も、現在の許可を失っていれば記録を破棄する。
    pub(super) fn resume_if(
        self,
        frozen: &Frozen<'_>,
        local: &impl Local,
        same_issue: bool,
        authorize: impl FnOnce(&Request) -> bool,
    ) -> Result<(Run, SearchTrail), SearchResumeError> {
        if self.progress.0.current(local).is_err() {
            return Err(SearchResumeError::Unavailable(Box::new(self.progress)));
        }
        // 別実行や不一致の記録で発行元に照会しない。照会には元の依頼だけを使う。
        if !same_issue || !self.progress.matches(frozen) || !authorize(&self.progress.0.request) {
            return Err(SearchResumeError::Mismatch(Box::new(self)));
        }
        Ok((self.progress.0, self.trail))
    }
}

/// 道具は呼ばず、各時点の未確認分に実行時と同じ規則で応答を適用する。
fn valid_history(request: &Request, versions: &[SourceRef], saved: &Evidence) -> bool {
    let mut replay = Evidence::new(request, versions);
    for event in &saved.history {
        let result = match event {
            Observation::Recorded { receipt_index } => {
                let Some(receipt) = saved.receipts.get(*receipt_index) else {
                    return false;
                };
                Ok(receipt.clone())
            }
            Observation::Unresolved(receipt) => Ok(receipt.clone()),
            Observation::Interrupted(next) => Err(next),
        };
        match replay.record(request, versions, result) {
            Ok(()) | Err(Stop::Interrupted | Stop::UnresolvedConflict) => {}
            Err(_) => return false,
        }
    }
    // 記録位置、未解決の分類、中断当時の対象、履歴にない余分な受領も照合する。
    &replay == saved
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Check, Pending};

    #[test]
    fn replay_checks_the_pending_set_at_the_time_of_interruption_and_receipt_order() {
        let request = Request::from_json(include_bytes!(
            "../../strait-contract/tests/fixtures/request_research.request.json"
        ))
        .unwrap();
        let source = |n: u32| SourceRef {
            source_id: format!("00000000-0000-4000-8000-{n:012}")
                .try_into()
                .unwrap(),
            revision: 1.try_into().unwrap(),
        };
        let versions = [source(1), source(2)];
        let receipt = |version| Receipt {
            scope: request.scope(),
            request_id: request.request_id().unwrap(),
            check: Check::Original,
            versions: vec![version],
            conflict: false,
        };
        let interrupted = |version| {
            Observation::Interrupted(Pending {
                check: Check::Original,
                versions: vec![version],
            })
        };
        let mut saved = Evidence::new(&request, &versions);
        for version in versions {
            saved
                .record(&request, &versions, Ok(receipt(version)))
                .unwrap();
        }
        saved.history.insert(1, interrupted(versions[1]));
        assert!(valid_history(&request, &versions, &saved));
        saved.history[1] = interrupted(versions[0]);
        assert!(!valid_history(&request, &versions, &saved));
        saved.history.swap(0, 2);
        assert!(!valid_history(&request, &versions, &saved));
        saved.history[0] = Observation::Recorded {
            receipt_index: usize::MAX,
        };
        assert!(!valid_history(&request, &versions, &saved));
    }
}
