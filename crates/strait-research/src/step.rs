use std::sync::Arc;

use strait_contract::SourceRef;
use strait_policy::Denied;

use crate::{
    Access, Interrupted, Local, Model, Pending, Receipt, Reply, Run, State, Stop, Summary, Usage,
};

#[derive(Debug, PartialEq, Eq)]
pub enum Command {
    Check(Pending),
    Summarize {
        model: Model,
        versions: Vec<SourceRef>,
    },
}

impl Command {
    fn blocked(&self, access: &Access<'_>) -> Option<Stop> {
        match self {
            Self::Check(next) => {
                (!access.checks.contains(&next.check)).then_some(Stop::CheckNotAllowed)
            }
            Self::Summarize { model, .. } => {
                if !access.model_allowed {
                    return Some(Stop::ModelNotAllowed);
                }
                if model.paid {
                    return Some(Stop::PaidRoute);
                }
                if !access.supported.contains(model) {
                    return Some(Stop::Unsupported);
                }
                match access.remaining {
                    None => Some(Stop::QuotaUnknown),
                    Some(0) => Some(Stop::QuotaExhausted),
                    Some(_) => None,
                }
            }
        }
    }
}

/// 同一プロセス内で一つの命令と応答を結ぶ。内容が同じ再試行も別の命令になる。
#[derive(Clone, Debug)]
pub struct Ticket(Arc<Command>, Usage);

impl Ticket {
    pub fn command(&self) -> &Command {
        &self.0
    }

    /// この命令までの累積消費。
    pub fn usage(&self) -> Usage {
        self.1
    }
}

/// 実行に一度だけ使える。照会用の Ticket からは作れない。
#[derive(Debug)]
pub struct Step(Ticket);

pub(super) struct Awaiting {
    pub(super) ticket: Ticket,
    delivery: Delivery,
}

// 未使用の実行権と反映待ちの応答が同時に存在しないようにする。
enum Delivery {
    // 別の接続に渡そうとして拒否されたときだけ元の Step を預かる。
    Prepared(Option<Step>),
    Dispatched,
    Checked(Result<Receipt, Interrupted>),
    Summarized(Summary),
}

impl Step {
    pub fn ticket(&self) -> &Ticket {
        &self.0
    }
}

enum Preparation<'a> {
    New(Command),
    Retry(&'a mut Option<Step>),
}

impl Run {
    fn preparation(&mut self, local: &impl Local) -> Result<Option<Preparation<'_>>, Denied> {
        let access = self.current(local)?;
        if let Some(current) = &mut self.awaiting {
            // 新規発行はしない。元の接続にだけ、確保済みの同じ命令を返せる。
            if self.usage.checks + self.usage.model_calls > access.limit
                || current.ticket.command().blocked(&access).is_some()
            {
                return Ok(None);
            }
            return Ok(match &mut current.delivery {
                Delivery::Prepared(returned) if returned.is_some() => {
                    Some(Preparation::Retry(returned))
                }
                _ => None,
            });
        }
        if self.state == State::Complete {
            return Ok(None);
        }
        if self.usage.checks + self.usage.model_calls >= access.limit {
            self.state = State::Paused(Stop::Limit);
            return Ok(None);
        }
        let command = match self.evidence.pending(&self.versions).next() {
            Some(next) => Command::Check(next),
            None => Command::Summarize {
                model: self.model.clone(),
                versions: self.versions.clone(),
            },
        };
        if let Some(reason) = command.blocked(&access) {
            self.state = State::Paused(reason);
            return Ok(None);
        }
        Ok(Some(Preparation::New(command)))
    }

    /// 保存原文の再照合前に停止理由だけを反映する。消費も確保済みの命令も動かさない。
    pub(super) fn can_prepare(&mut self, local: &impl Local) -> Result<bool, Denied> {
        Ok(self.preparation(local)?.is_some())
    }

    /// 次の命令一つの消費を確保する。反映待ち、停止、完了なら発行しない。
    pub fn prepare(&mut self, local: &impl Local) -> Result<Option<Step>, Denied> {
        let command = match self.preparation(local)? {
            Some(Preparation::New(command)) => command,
            Some(Preparation::Retry(returned)) => return Ok(returned.take()),
            None => return Ok(None),
        };
        match command {
            Command::Check(_) => {
                self.usage.checks += 1;
                self.state = State::Ready;
            }
            Command::Summarize { .. } => {
                self.usage.model_calls += 1;
                self.state = State::Paused(Stop::ResultUnknown);
            }
        }
        let ticket = Ticket(Arc::new(command), self.usage);
        self.awaiting = Some(Awaiting {
            ticket: ticket.clone(),
            delivery: Delivery::Prepared(None),
        });
        Ok(Some(Step(ticket)))
    }

    /// 同じ内容であっても、別の命令の受領は使わない。
    fn delivery(&self, ticket: &Ticket) -> Result<&Delivery, Denied> {
        let current = self.awaiting.as_ref().ok_or(Denied)?;
        if !Arc::ptr_eq(&current.ticket.0, &ticket.0) {
            return Err(Denied);
        }
        Ok(&current.delivery)
    }

    /// 実行直前に再照合し、Step を消費する。戻り値は結果照合用で再実行には使えない。
    pub fn dispatch(&mut self, local: &impl Local, step: Step) -> Result<Ticket, Denied> {
        if !matches!(self.delivery(step.ticket())?, Delivery::Prepared(None)) {
            return Err(Denied);
        }
        let Ok(access) = self.connection(local) else {
            self.awaiting.as_mut().ok_or(Denied)?.delivery = Delivery::Prepared(Some(step));
            return Err(Denied);
        };
        let ticket = step.0;
        let command = ticket.command();
        let permitted = access.verify(&self.request, &self.versions).is_ok()
            && self.usage.checks + self.usage.model_calls <= access.limit
            && command.blocked(&access).is_none();
        if !permitted {
            // 道具は消費を戻さず再調査を許す。要約の再発行は認めない。
            if matches!(command, Command::Check(_)) {
                self.awaiting = None;
            }
            return Err(Denied);
        }
        if matches!(command, Command::Summarize { .. })
            && self.state != State::Paused(Stop::ResultUnknown)
        {
            return Err(Denied);
        }
        self.awaiting.as_mut().ok_or(Denied)?.delivery = Delivery::Dispatched;
        Ok(ticket)
    }

    /// 分割実行と同じ入口で実行権を渡し、模擬呼出しと応答の反映まで行う。
    pub fn execute(&mut self, local: &mut impl Local, step: Step) -> Result<State, Denied> {
        let ticket = self.dispatch(local, step)?;
        let delivery = match ticket.command() {
            Command::Check(next) => Delivery::Checked(local.check(&self.request, next)),
            Command::Summarize { model, .. } => {
                match local.summarize(&self.request, model, &self.evidence.receipts) {
                    Reply::Finished(summary) => Delivery::Summarized(summary),
                    Reply::Unknown => {
                        self.current(local)?;
                        return Ok(self.state);
                    }
                }
            }
        };
        self.awaiting.as_mut().ok_or(Denied)?.delivery = delivery;
        self.reconcile(local, &ticket)
    }

    /// 一括実行で受け取った応答だけを再照合する。権限が戻るまで取り出さない。
    pub fn reconcile(&mut self, local: &impl Local, ticket: &Ticket) -> Result<State, Denied> {
        let access = self.current(local)?;
        match self.delivery(ticket)? {
            Delivery::Checked(_) => {}
            Delivery::Summarized(_) if access.model_allowed => {}
            _ => return Err(Denied),
        }
        let pending = self.awaiting.as_mut().ok_or(Denied)?;
        let response = std::mem::replace(&mut pending.delivery, Delivery::Dispatched);
        match (ticket.command(), response) {
            (Command::Check(next), Delivery::Checked(result)) => self.apply_check(next, result),
            (Command::Summarize { model, .. }, Delivery::Summarized(summary)) => {
                self.apply_summary(model, summary)
            }
            _ => Err(Denied),
        }
    }

    /// 同じ命令の確認結果または中断を一度だけ反映する。
    pub fn record_check(
        &mut self,
        local: &impl Local,
        ticket: &Ticket,
        result: Result<Receipt, Interrupted>,
    ) -> Result<State, Denied> {
        self.current(local)?;
        // 実行を見送った道具の中断は、引渡し前でも確定できる。
        match self.delivery(ticket)? {
            Delivery::Dispatched => {}
            Delivery::Prepared(_) if result.is_err() => {}
            _ => return Err(Denied),
        }
        let Command::Check(next) = ticket.command() else {
            return Err(Denied);
        };
        self.apply_check(next, result)
    }

    fn apply_check(
        &mut self,
        next: &Pending,
        result: Result<Receipt, Interrupted>,
    ) -> Result<State, Denied> {
        self.awaiting = None;
        self.state =
            match self
                .evidence
                .record(&self.request, &self.versions, result.map_err(|_| next))
            {
                Ok(()) => State::Ready,
                Err(reason) => State::Paused(reason),
            };
        Ok(self.state)
    }

    /// 接続側が照会し、同じ発行に対する受領と確認した結果だけを渡す。
    /// 新規発行のための残枠は再度要求しない。
    pub fn confirm_summary(
        &mut self,
        local: &impl Local,
        ticket: &Ticket,
        model: &Model,
        summary: Summary,
    ) -> Result<State, Denied> {
        let access = self.current(local)?;
        if !matches!(self.delivery(ticket)?, Delivery::Dispatched)
            || !access.model_allowed
            || !matches!(ticket.command(), Command::Summarize { .. })
        {
            return Err(Denied);
        }
        self.apply_summary(model, summary)
    }

    fn apply_summary(&mut self, model: &Model, summary: Summary) -> Result<State, Denied> {
        if model != &self.model
            || summary.scope != self.request.scope()
            || Some(summary.request_id) != self.request.request_id()
            || summary.citations.len() != self.versions.len()
            || !self.versions.iter().all(|v| summary.citations.contains(v))
        {
            self.state = State::Paused(Stop::InvalidSummary);
        } else {
            self.awaiting = None;
            self.summary = Some(summary);
            self.state = State::Complete;
        }
        Ok(self.state)
    }
}
