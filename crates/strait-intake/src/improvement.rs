//! 元の仕事の出典版1件について、改善結果の回収と再取込を結び付ける。
pub mod resume;

use strait_contract::{Id, Revision, Timestamp, WorkScope};

use crate::{
    Definition, Error as IntakeError, Intake, Observation, Receipt, file,
    qualification::{Fault, Handoff, Hold, RenameTrial, Review, Source, Unresolved},
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RequestKey {
    /// 信頼側で新規に割り当てる相関用 ID。
    pub request_id: Id,
    pub revision: Revision,
}

/// 開発側に渡せる相関情報と固定の架空例。
#[derive(Debug, PartialEq, Eq)]
pub struct Request {
    pub key: RequestKey,
    pub handoff: Handoff,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Report {
    Fixed,
    Unresolved,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Status {
    AwaitingReport,
    Overdue,
    AwaitingVerification,
    AwaitingRecovery,
    Unresolved,
    /// 対象の実測を復旧済み。報告の発行可否は別途 publication::plan で確認する。
    Resolved,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Deadline,
    CorrelationId,
    WrongRequest,
    WrongRevision,
    ConflictingReport,
    ReportRequired,
    VerificationRequired,
    /// 保存した依頼の追試は、開始記録を確定する resume::verify だけで行う。
    SavedRequest,
    Collection(Unresolved),
}

impl From<Unresolved> for Error {
    fn from(error: Unresolved) -> Self {
        Self::Collection(error)
    }
}

pub enum Started<'a> {
    Recovered(Receipt),
    AwaitingImprovement(Improvement<'a>),
}

enum Progress {
    AwaitingReport,
    Reported(Report, Timestamp),
    Verified {
        passed: bool,
        received_at: Timestamp,
    },
    Resolved(Receipt),
}

/// 元の設定と取込先を保持する。呼出側が毎回現在の許可と時刻を照合する。
pub struct Improvement<'a> {
    source: &'a mut Source,
    intake: &'a mut Intake,
    scope: WorkScope,
    definition: Definition,
    key: RequestKey,
    deadline: Timestamp,
    fault: Fault,
    correction: Option<Revision>,
    progress: Progress,
    saved: bool,
}

fn needs_correction(series: &crate::Series, revision: Revision) -> bool {
    series.head.map(|s| s.revision) == Some(revision)
        && series
            .versions
            .get(&revision)
            .is_some_and(|entry| !matches!(entry.observation, Observation::Measured { .. }))
}

fn can_correct(series: &crate::Series, original: Revision, correction: Revision) -> bool {
    needs_correction(series, original)
        && i32::from(correction) > i32::from(original)
        && !series.is_late(correction)
        && !series.versions.contains_key(&correction)
}

fn check_id(scope: WorkScope, definition: Definition, key: RequestKey) -> Result<(), Error> {
    if [
        scope.business_id,
        scope.work_id,
        definition.source_id,
        definition.subject_id,
        definition.usage_terms_id,
    ]
    .contains(&key.request_id)
    {
        return Err(Error::CorrelationId);
    }
    Ok(())
}

fn check_revision(series: &crate::Series, revision: Revision) -> Result<(), Error> {
    if series.is_late(revision) {
        return Err(Unresolved::Quarantined(Fault::NotCurrent).into());
    }
    if i32::from(revision) == i32::MAX && needs_correction(series, revision) {
        return Err(Error::WrongRevision);
    }
    Ok(())
}

impl<'a> Improvement<'a> {
    /// 元の設定で対象版を取り込み、隔離されたときだけ改善依頼を作る。
    pub fn start(
        source: &'a mut Source,
        intake: &'a mut Intake,
        review: Review,
        key: RequestKey,
        now: Timestamp,
        deadline: Timestamp,
        bytes: &[u8],
    ) -> Result<Started<'a>, Error> {
        let Review {
            scope, definition, ..
        } = review;
        review.check(scope, definition)?;
        if due(now, deadline) {
            return Err(Error::Deadline);
        }
        check_id(scope, definition, key)?;
        check_input(scope, definition, key.revision, bytes)?;
        let series = source.checked_series(review, intake)?;
        check_revision(series, key.revision)?;
        let fault = match source.recover(review, intake, key.revision, bytes) {
            Ok(receipt) => return Ok(Started::Recovered(receipt)),
            Err(Unresolved::Quarantined(fault)) => fault,
            Err(error) => return Err(error.into()),
        };
        Ok(Started::AwaitingImprovement(Self {
            source,
            intake,
            scope,
            definition,
            key,
            deadline,
            fault,
            correction: None,
            progress: Progress::AwaitingReport,
            saved: false,
        }))
    }

    /// 同じ依頼を読み戻す。発行済みかどうかを判定する入口ではない。
    pub fn request(&self, review: Review) -> Result<Request, Error> {
        review.check_existing(self.scope, self.definition)?;
        Ok(Request {
            key: self.key,
            handoff: self.fault.handoff(),
        })
    }

    pub fn status(&self, review: Review, key: RequestKey, now: Timestamp) -> Result<Status, Error> {
        self.check(review, key)?;
        Ok(match self.progress {
            Progress::AwaitingReport if due(now, self.deadline) => Status::Overdue,
            Progress::AwaitingReport => Status::AwaitingReport,
            Progress::Reported(Report::Fixed, _) => Status::AwaitingVerification,
            Progress::Verified { passed: true, .. } => Status::AwaitingRecovery,
            Progress::Reported(Report::Unresolved, _)
            | Progress::Verified { passed: false, .. } => Status::Unresolved,
            Progress::Resolved(_) => Status::Resolved,
        })
    }

    /// 対象と期限を照合して結果を回収する。同内容の再確認は状態を進めない。
    pub fn receive(
        &mut self,
        review: Review,
        key: RequestKey,
        now: Timestamp,
        report: Report,
    ) -> Result<(), Error> {
        self.check(review, key)?;
        let saved = match self.progress {
            Progress::AwaitingReport => {
                if due(now, self.deadline) {
                    return Err(Error::Deadline);
                }
                self.progress = Progress::Reported(report, now);
                return Ok(());
            }
            Progress::Reported(saved, _) => saved,
            Progress::Verified { .. } | Progress::Resolved(_) => Report::Fixed,
        };
        if saved != report {
            return Err(Error::ConflictingReport);
        }
        Ok(())
    }

    /// 未保存の依頼の追試、または確定結果の照会。保存した依頼の追試は resume::verify を使う。
    pub fn verify(
        &mut self,
        review: Review,
        key: RequestKey,
        check_fix: impl FnOnce(RenameTrial<'_>, Review) -> bool,
    ) -> Result<bool, Error> {
        self.check(review, key)?;
        match self.progress {
            Progress::Reported(Report::Fixed, received_at) => {
                check_verification(review)?;
                if self.saved {
                    return Err(Error::SavedRequest);
                }
                Ok(self.run_verification(review, received_at, check_fix))
            }
            Progress::Verified { passed, .. } => Ok(passed),
            Progress::Resolved(_) => Ok(true),
            Progress::AwaitingReport | Progress::Reported(Report::Unresolved, _) => {
                Err(Error::ReportRequired)
            }
        }
    }

    fn run_verification(
        &mut self,
        review: Review,
        received_at: Timestamp,
        check_fix: impl FnOnce(RenameTrial<'_>, Review) -> bool,
    ) -> bool {
        let passed = self.source.verify_change(review, check_fix);
        self.progress = Progress::Verified {
            passed,
            received_at,
        };
        passed
    }

    /// 初回の応答を失ったときの照会。見直し対象を再登録せず、当時の判定を返す。
    pub fn receipt(&self, review: Review, key: RequestKey) -> Result<Option<&Receipt>, Error> {
        self.check(review, key)?;
        match &self.progress {
            Progress::Resolved(saved) => Ok(Some(saved)),
            _ => Ok(None),
        }
    }

    /// 現行の非実測だけを、新しい版で訂正する。復旧先は信頼側が追試後に指定する。
    pub fn authorize_correction(
        &mut self,
        review: Review,
        key: RequestKey,
        revision: Revision,
    ) -> Result<(), Error> {
        self.check(review, key)?;
        if let Some(saved) = self.correction {
            return if revision == saved {
                Ok(())
            } else {
                Err(Error::WrongRevision)
            };
        }
        if !matches!(self.progress, Progress::Verified { passed: true, .. }) {
            return Err(Error::VerificationRequired);
        }
        review.check_quota()?;
        review.check_meaning()?;
        let series = &self.intake.series[&self.definition.source_id];
        if !can_correct(series, key.revision, revision) {
            return Err(Error::WrongRevision);
        }
        self.correction = Some(revision);
        Ok(())
    }

    /// 元の取込先で指定版が現行の実測になったときだけ解決する。
    /// 同値の再送では None を返す。初回の判定は receipt で確認できる。
    pub fn recover(
        &mut self,
        review: Review,
        key: RequestKey,
        bytes: &[u8],
    ) -> Result<Option<&Receipt>, Error> {
        self.check(review, key)?;
        if !matches!(self.progress, Progress::Resolved(_)) {
            review.check_quota()?;
        }
        let revision = self.correction.unwrap_or(key.revision);
        check_input(self.scope, self.definition, revision, bytes)?;
        match self.progress {
            Progress::Resolved(_) => {
                self.source.confirm_replay(review, self.intake, bytes)?;
                Ok(None)
            }
            Progress::Verified { passed: true, .. } => {
                let receipt = self.source.recover(review, self.intake, revision, bytes)?;
                self.progress = Progress::Resolved(receipt);
                self.receipt(review, key)
            }
            _ => Err(Error::VerificationRequired),
        }
    }

    fn check(&self, review: Review, key: RequestKey) -> Result<(), Error> {
        review.check_existing(self.scope, self.definition)?;
        if key != self.key {
            return Err(Error::WrongRequest);
        }
        Ok(())
    }
}

fn check_verification(review: Review) -> Result<(), Unresolved> {
    review.check_quota()?;
    review.check_meaning()
}

fn due(now: Timestamp, deadline: Timestamp) -> bool {
    now.as_datetime() >= deadline.as_datetime()
}

// 版違いを明細取込に渡すと依頼先の版が保留になり得る。対象を先に照合する。
fn check_input(
    scope: WorkScope,
    definition: Definition,
    revision: Revision,
    bytes: &[u8],
) -> Result<(), Error> {
    let format = Unresolved::Quarantined(Fault::Format);
    let wrong_scope = Unresolved::Held(Hold::Scope);
    let rows = file::rows(scope, bytes).map_err(|error| match error {
        IntakeError::Scope => wrong_scope,
        _ => format,
    })?;
    let [row] = rows.as_slice() else {
        return Err(format.into());
    };
    let (id, version) = file::key(row).ok_or(format)?;
    if id != definition.source_id {
        return Err(wrong_scope.into());
    }
    if version.ok_or(format)? != revision {
        return Err(Error::WrongRevision);
    }
    Ok(())
}
