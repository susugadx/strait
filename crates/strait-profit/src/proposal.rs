//! 採算と成約率で選んだ注文版に、明示的に対応する営業提案の保存版を付ける。

use std::collections::{BTreeMap, BTreeSet};
use std::num::NonZeroU32;

use super::{Detail, Entry, Id, Query, Report, cohort};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Scope {
    pub business_id: Id,
    pub work_id: Id,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct OrderVersion {
    pub order_id: Id,
    pub revision: NonZeroU32,
}

impl OrderVersion {
    pub fn of(entry: &Entry) -> Self {
        Self {
            order_id: entry.order_id,
            revision: entry.revision,
        }
    }

    fn of_cohort(row: &cohort::Row) -> Self {
        Self {
            order_id: row.order_id,
            revision: row.revision,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct ProposalVersion {
    pub proposal_id: Id,
    pub revision: NonZeroU32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SourceVersion {
    pub source_id: Id,
    pub revision: NonZeroU32,
}

#[derive(Debug, PartialEq, Eq)]
pub struct SavedProposal {
    pub scope: Scope,
    pub version: ProposalVersion,
    pub candidate_id: Id,
    pub sources: Vec<SourceVersion>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Link {
    pub scope: Scope,
    pub order: OrderVersion,
    pub proposal: ProposalVersion,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    Profit(super::Error),
    Cohort(cohort::Error),
    ScopeMismatch,
    UnknownOrderVersion,
    UnknownProposalVersion,
    ConflictingProposal,
    ConflictingLink,
}

#[derive(Debug, PartialEq, Eq)]
pub struct WithProposals<'a, T> {
    pub result: T,
    /// 選択された注文版のうち、対応が確認できた版だけを収録する。
    pub proposals: BTreeMap<OrderVersion, &'a SavedProposal>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct OrderTrail<'a> {
    profit: Report<'a>,
    cohort: cohort::Cohort,
    proposals: BTreeMap<OrderVersion, &'a SavedProposal>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct OrderDetail<'report, 'input> {
    pub profit: &'report Detail<'input>,
    pub cohort: &'report cohort::Row,
    pub proposal: Option<&'input SavedProposal>,
}

impl OrderDetail<'_, '_> {
    /// 記録済みの受注日が採算の対象期間に入り、この注文を集計に含めたか。
    pub fn included_in_profit(&self) -> bool {
        self.profit.metrics.is_some()
    }
}

impl<'a> OrderTrail<'a> {
    pub fn profit(&self) -> &Report<'a> {
        &self.profit
    }

    pub fn cohort(&self) -> &cohort::Cohort {
        &self.cohort
    }

    /// 注文の選択版のみを取得する。受付や提案との対応が未確認でも注文は返す。
    pub fn order(&self, version: OrderVersion) -> Option<OrderDetail<'_, 'a>> {
        let profit = self
            .profit
            .details
            .binary_search_by_key(&version, |detail| OrderVersion::of(detail.source))
            .ok()?;
        let cohort = self
            .cohort
            .rows
            .binary_search_by_key(&version, OrderVersion::of_cohort)
            .ok()?;
        Some(OrderDetail {
            profit: &self.profit.details[profit],
            cohort: &self.cohort.rows[cohort],
            proposal: self.proposals.get(&version).copied(),
        })
    }
}

/// 信頼する呼出側が、現在の許諾と同じ営業の仕事への帰属を入力全体で確認する。
/// 注文の選択に必要な版と、明示された対応および保存時の候補・出典を揃えて渡す。
pub struct SalesWork<'a> {
    pub scope: Scope,
    pub entries: &'a [Entry],
    pub proposals: &'a [SavedProposal],
    pub links: &'a [Link],
}

impl<'a> SalesWork<'a> {
    pub fn calculate(&self, query: Query) -> Result<WithProposals<'a, Report<'a>>, Error> {
        let result = super::calculate(query, self.entries).map_err(Error::Profit)?;
        let selected = result
            .details
            .iter()
            .map(|detail| OrderVersion::of(detail.source));
        let proposals = self.proposals_for(query.business_id, selected)?;
        Ok(WithProposals { result, proposals })
    }

    /// 受付は該当する注文版について明示的に記録したものを渡す。
    pub fn conversion(
        &self,
        query: Query,
        as_of_us: i64,
        days: u32,
        receptions: &[cohort::Reception],
    ) -> Result<WithProposals<'a, cohort::Cohort>, Error> {
        let result = cohort::conversion(query, as_of_us, days, self.entries, receptions)
            .map_err(Error::Cohort)?;
        let selected = result.rows.iter().map(OrderVersion::of_cohort);
        let proposals = self.proposals_for(query.business_id, selected)?;
        Ok(WithProposals { result, proposals })
    }

    /// 同じ現地日付の範囲で、受注日の採算と受付日の成約率を照合する。
    /// 現在の集計・明細の許諾と、受付を含む入力の仕事への帰属は呼出側が確認する。
    pub fn order_trail(
        &self,
        query: Query,
        as_of_us: i64,
        days: u32,
        receptions: &[cohort::Reception],
    ) -> Result<OrderTrail<'a>, Error> {
        let cohort = cohort::conversion(query, as_of_us, days, self.entries, receptions)
            .map_err(Error::Cohort)?;
        let profit = super::calculate(query, self.entries).map_err(Error::Profit)?;
        let selected = cohort.rows.iter().map(OrderVersion::of_cohort);
        let proposals = self.proposals_for(query.business_id, selected)?;
        Ok(OrderTrail {
            profit,
            cohort,
            proposals,
        })
    }

    fn proposals_for(
        &self,
        business_id: Id,
        selected: impl Iterator<Item = OrderVersion>,
    ) -> Result<BTreeMap<OrderVersion, &'a SavedProposal>, Error> {
        if self.scope.business_id != business_id {
            return Err(Error::ScopeMismatch);
        }
        let mut proposals = BTreeMap::new();
        for proposal in self.proposals {
            if proposal.scope != self.scope {
                return Err(Error::ScopeMismatch);
            }
            if let Some(previous) = proposals.insert(proposal.version, proposal)
                && previous != proposal
            {
                return Err(Error::ConflictingProposal);
            }
        }

        let orders: BTreeSet<_> = self.entries.iter().map(OrderVersion::of).collect();
        let mut links = BTreeMap::new();
        for link in self.links {
            if link.scope != self.scope {
                return Err(Error::ScopeMismatch);
            }
            if !orders.contains(&link.order) {
                return Err(Error::UnknownOrderVersion);
            }
            let proposal = proposals
                .get(&link.proposal)
                .copied()
                .ok_or(Error::UnknownProposalVersion)?;
            if let Some(previous) = links.insert(link.order, proposal)
                && previous.version != proposal.version
            {
                return Err(Error::ConflictingLink);
            }
        }

        Ok(selected
            .filter_map(|order| links.get(&order).map(|&proposal| (order, proposal)))
            .collect())
    }
}
