//! 一つの出典の設定試験と再取込。接続・許諾の取得・枠の予約は行わない。
use std::collections::{BTreeMap, BTreeSet};

use serde::de::{Deserializer, Error as _, MapAccess, Visitor};
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use strait_contract::{Finality, Revision, SourceRef, Timestamp, WorkScope};

use crate::{Current, Decision, Definition, Entry, Error, Intake, Observation, Receipt, file};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Access {
    ExistingFree,
    NewAuthentication,
    NewContract,
    Paid,
    Unsupported,
    Unknown,
}

/// 信頼側で毎回確認する。許可の欠落は false、枠の不明は None とする。
#[derive(Clone, Copy)]
pub struct Review {
    pub scope: WorkScope,
    pub definition: Definition,
    pub active: bool,
    pub automatic_collection: bool,
    pub storage: bool,
    pub processing: bool,
    pub aggregation: bool,
    pub display: bool,
    pub redistribution: bool,
    pub access: Access,
    pub quality_verified: bool,
    pub exploration_remaining: Option<u32>,
    /// 名称だけでは同じ指標とみなさない。対象・集計方法などの意味も確認する。
    pub meaning_verified: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hold {
    Scope,
    Revoked,
    Rights,
    Access(Access),
    Quota,
    Quality,
    NoPreviousSetting,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault {
    Meaning,
    Unit,
    Column,
    Format,
    Missing,
    Mismatch,
    NotCurrent,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Unresolved {
    Held(Hold),
    Quarantined(Fault),
}

use Unresolved::{Held, Quarantined};

/// 改善依頼に使えるのは固定の架空例と確認手順だけ。原文や任意の列名を含めない。
#[derive(Debug, PartialEq, Eq)]
pub struct Handoff {
    pub reproduce: &'static str,
    pub expected: &'static str,
    pub verify: &'static str,
}

impl Fault {
    pub fn handoff(self) -> Handoff {
        let (reproduce, expected, verify) = match self {
            Self::Meaning => (
                "受付を別の指標に変更",
                "意味が変われば停止",
                "対象と定義を照合し、違う指標は別の出典にする",
            ),
            Self::Unit => (
                "件を件／日に変更",
                "元の単位以外は隔離",
                "元の単位に戻した資料だけ受領する",
            ),
            Self::Column => (
                "列を改名して旧設定で読む",
                "対応のない列は停止",
                "明示した対応で新旧の資料を試し、重複列も拒否する",
            ),
            Self::Format => (
                "数値を文字列から配列に変更",
                "明細の形式違いを隔離",
                "正常な1行を対照に型と必須項目を確かめる",
            ),
            Self::Missing => (
                "実測を欠測に変更",
                "実測がなければ未解消",
                "実測ゼロと欠測を別々に取り込む",
            ),
            Self::Mismatch => (
                "同版の5件を99件に変更",
                "期待値や受領済みの版と違えば停止",
                "指定版と値を照合し、以前の引用も確認する",
            ),
            Self::NotCurrent => (
                "新しい版を保留中に旧版を再送",
                "旧版で保留を解除しない",
                "該当版を再取得し、現行の実測として読めるか確認する",
            ),
        };
        Handoff {
            reproduce,
            expected,
            verify,
        }
    }
}

struct Setting {
    column: String,
    tested: Entry,
}

/// 指定した仕事・出典について、試験済みの設定と直前の設定を保持する。
pub struct Source {
    scope: WorkScope,
    definition: Definition,
    active: Setting,
    previous: Option<Setting>,
}

// 改善依頼の内部保存用。試料の原文や試験時の許可は引き継がない。
#[derive(Serialize, Deserialize)]
pub(super) struct SavedSource {
    active: SavedSetting,
    previous: Option<SavedSetting>,
}

#[derive(Serialize, Deserialize)]
struct SavedSetting {
    column: String,
    source: SourceRef,
    #[serde(deserialize_with = "crate::file::acquired_at")]
    acquired_at: Timestamp,
    value: u64,
    finality: Finality,
}

impl SavedSetting {
    fn capture(setting: &Setting) -> Option<Self> {
        let tested = setting.tested;
        let Observation::Measured { value, finality } = tested.observation else {
            return None;
        };
        Some(Self {
            column: setting.column.clone(),
            source: tested.source,
            acquired_at: tested.acquired_at,
            value,
            finality,
        })
    }

    fn load(self, definition: Definition) -> Option<Setting> {
        if self.source.source_id != definition.source_id || !valid_column(&self.column) {
            return None;
        }
        Some(Setting {
            column: self.column,
            tested: Entry {
                source: self.source,
                acquired_at: self.acquired_at,
                observation: Observation::Measured {
                    value: self.value,
                    finality: self.finality,
                },
            },
        })
    }
}

impl SavedSource {
    pub(super) fn capture(source: &Source) -> Option<Self> {
        Some(Self {
            active: SavedSetting::capture(&source.active)?,
            previous: match &source.previous {
                Some(setting) => Some(SavedSetting::capture(setting)?),
                None => None,
            },
        })
    }

    pub(super) fn load(self, scope: WorkScope, definition: Definition) -> Option<Source> {
        let active = self.active.load(definition)?;
        let previous = match self.previous {
            Some(setting) if setting.column == active.column => return None,
            Some(setting) => Some(setting.load(definition)?),
            None => None,
        };
        let source = Source {
            scope,
            definition,
            active,
            previous,
        };
        source.check_tested(source.active.tested).ok()?;
        Some(source)
    }
}

/// 追試中に一度だけ新旧の列を照合できる。設定本体の置き換えは許さない。
///
/// ```compile_fail
/// use strait_intake::qualification::{RenameTrial, Source};
/// fn replace(trial: RenameTrial<'_>, other: Source) {
///     *trial = other;
/// }
/// ```
pub struct RenameTrial<'a> {
    source: &'a Source,
    review: Review,
    candidate: &'a mut Result<Option<Setting>, Unresolved>,
}

impl RenameTrial<'_> {
    pub fn rename(
        self,
        review: Review,
        column: &str,
        old: &[u8],
        new: &[u8],
        expected: Entry,
    ) -> Result<(), Unresolved> {
        // 呼出時に意味を確認できなかった場合、追試内の確認だけでは採用しない。
        *self.candidate = self
            .review
            .check_meaning()
            .and_then(|()| {
                self.source
                    .checked_rename(review, column, old, new, expected)
            })
            .map(Some);
        self.candidate.as_ref().map(|_| ()).map_err(|error| *error)
    }
}

impl Source {
    pub(super) fn verify_change(
        &mut self,
        review: Review,
        check_fix: impl FnOnce(RenameTrial<'_>, Review) -> bool,
    ) -> bool {
        let mut candidate = Ok(None);
        let trial = RenameTrial {
            source: self,
            review,
            candidate: &mut candidate,
        };
        if !check_fix(trial, review) {
            return false;
        }
        match candidate {
            Err(_) => false,
            Ok(None) => true,
            Ok(Some(next)) => {
                self.apply_rename(next);
                true
            }
        }
    }

    /// 採用前に独立した期待値と照合する。試料は実際の履歴には加えない。
    pub fn qualify(
        scope: WorkScope,
        definition: Definition,
        review: Review,
        column: &str,
        sample: &[u8],
        expected: Entry,
    ) -> Result<Self, Unresolved> {
        review.check(scope, definition)?;
        review.test(column, sample, expected)?;
        Ok(Self {
            scope,
            definition,
            active: Setting {
                column: column.to_owned(),
                tested: expected,
            },
            previous: None,
        })
    }

    /// 新旧両方の試験に成功した場合だけ入れ替える。
    pub fn rename(
        &mut self,
        review: Review,
        column: &str,
        old: &[u8],
        new: &[u8],
        expected: Entry,
    ) -> Result<(), Unresolved> {
        let next = self.checked_rename(review, column, old, new, expected)?;
        self.apply_rename(next);
        Ok(())
    }

    fn checked_rename(
        &self,
        review: Review,
        column: &str,
        old: &[u8],
        new: &[u8],
        expected: Entry,
    ) -> Result<Setting, Unresolved> {
        review.check(self.scope, self.definition)?;
        if column == self.active.column {
            return Err(Quarantined(Fault::Column));
        }
        self.check_tested(expected)?;
        review.test(&self.active.column, old, expected)?;
        review.test(column, new, expected)?;
        Ok(Setting {
            column: column.to_owned(),
            tested: expected,
        })
    }

    fn apply_rename(&mut self, next: Setting) {
        self.previous = Some(std::mem::replace(&mut self.active, next));
    }

    pub fn restore(&mut self, review: Review) -> Result<(), Unresolved> {
        review.check(self.scope, self.definition)?;
        review.check_meaning()?;
        self.active = self.previous.take().ok_or(Held(Hold::NoPreviousSetting))?;
        Ok(())
    }

    fn check_tested(&self, entry: Entry) -> Result<(), Unresolved> {
        for setting in [Some(&self.active), self.previous.as_ref()]
            .into_iter()
            .flatten()
        {
            if entry.source == setting.tested.source
                && entry.observation != setting.tested.observation
            {
                return Err(Quarantined(Fault::Mismatch));
            }
        }
        Ok(())
    }

    /// 解決済みの再送は試験用の入力だけを解析し、取込先の現行版や保留を変更しない。
    pub(crate) fn confirm_replay(
        &self,
        review: Review,
        intake: &Intake,
        bytes: &[u8],
    ) -> Result<(), Unresolved> {
        review.check_existing(self.scope, self.definition)?;
        let entry = review.inspect(&self.active.column, review.row(bytes)?)?;
        self.confirm_current(intake, entry)
    }

    fn confirm_current(&self, intake: &Intake, entry: Entry) -> Result<(), Unresolved> {
        let id = self.definition.source_id;
        match intake.current(self.scope, id) {
            Ok(Current::Available(current)) if current.source == entry.source => {
                if current.observation != entry.observation {
                    return Err(Quarantined(Fault::Mismatch));
                }
                Ok(())
            }
            _ => Err(Quarantined(Fault::NotCurrent)),
        }
    }

    pub(super) fn checked_series<'a>(
        &self,
        review: Review,
        intake: &'a Intake,
    ) -> Result<&'a crate::Series, Unresolved> {
        review.check(self.scope, self.definition)?;
        let series = intake
            .series(self.scope, self.definition.source_id)
            .map_err(|_| Held(Hold::Scope))?;
        if series.definition != self.definition {
            return Err(Held(Hold::Scope));
        }
        Ok(series)
    }

    /// 実際の再取込では現在の許可、取込先、対象版と受領後の現行版を照合する。
    pub fn recover(
        &self,
        review: Review,
        intake: &mut Intake,
        revision: Revision,
        bytes: &[u8],
    ) -> Result<Receipt, Unresolved> {
        self.checked_series(review, intake)?;
        let id = self.definition.source_id;
        let row = review.row(bytes)?;
        let result = (|| {
            let entry = review.inspect(&self.active.column, row)?;
            self.check_tested(entry)?;
            if entry.source.revision != revision {
                return Err(Quarantined(Fault::Mismatch));
            }
            let series = intake.series.get_mut(&id).expect("照合済みの出典");
            // 通常取込とは異なり、復旧できない未受領の遅着版を引用可能にしない。
            // 既受領なら先に同じ版の値の競合を検査する。
            if !series.versions.contains_key(&revision) && series.is_late(revision) {
                return Err(Quarantined(Fault::NotCurrent));
            }
            let mut affected = BTreeSet::new();
            let decision = series.receive(entry, &mut affected);
            if decision == Decision::Conflict {
                return Err(Quarantined(Fault::Mismatch));
            }
            self.confirm_current(intake, entry)?;
            Ok(intake.receipt(vec![decision], Vec::new(), affected))
        })();
        // 権限不足や別の範囲からの入力は履歴に触れない。対象版はファイルから決めない。
        if matches!(result, Err(Quarantined(_))) {
            intake
                .series
                .get_mut(&id)
                .expect("照合済みの出典")
                .hold(Some(revision));
        }
        result
    }
}

impl Review {
    pub(crate) fn check(self, scope: WorkScope, definition: Definition) -> Result<(), Unresolved> {
        self.check_existing(scope, definition)?;
        self.check_quota()
    }

    pub(crate) fn check_quota(self) -> Result<(), Unresolved> {
        if self.exploration_remaining.unwrap_or(0) == 0 {
            return Err(Held(Hold::Quota));
        }
        Ok(())
    }

    /// 保存済み依頼の照会・返答受領では新たな探索を実行しない。
    pub(crate) fn check_existing(
        self,
        scope: WorkScope,
        definition: Definition,
    ) -> Result<(), Unresolved> {
        if self.scope != scope || self.definition != definition {
            return Err(Held(Hold::Scope));
        }
        if !self.active {
            return Err(Held(Hold::Revoked));
        }
        if !(self.automatic_collection
            && self.storage
            && self.processing
            && self.aggregation
            && self.display
            && self.redistribution)
        {
            return Err(Held(Hold::Rights));
        }
        if self.access != Access::ExistingFree {
            return Err(Held(Hold::Access(self.access)));
        }
        if !self.quality_verified {
            return Err(Held(Hold::Quality));
        }
        Ok(())
    }

    pub(super) fn check_meaning(self) -> Result<(), Unresolved> {
        if !self.meaning_verified {
            return Err(Quarantined(Fault::Meaning));
        }
        Ok(())
    }

    fn test(self, column: &str, sample: &[u8], expected: Entry) -> Result<(), Unresolved> {
        let entry = self.inspect(column, self.row(sample)?)?;
        if entry != expected {
            return Err(Quarantined(Fault::Mismatch));
        }
        Ok(())
    }

    fn row(self, bytes: &[u8]) -> Result<&RawValue, Unresolved> {
        let rows = file::rows(self.scope, bytes).map_err(reject)?;
        let [row] = rows.as_slice() else {
            return Err(Quarantined(Fault::Format));
        };
        let (id, _) = file::key(row).ok_or(Quarantined(Fault::Format))?;
        if id != self.definition.source_id {
            return Err(Held(Hold::Scope));
        }
        Ok(row)
    }

    fn inspect(self, column: &str, row: &RawValue) -> Result<Entry, Unresolved> {
        self.check_meaning()?;
        if !valid_column(column) {
            return Err(Quarantined(Fault::Column));
        }
        let fields = (&mut serde_json::Deserializer::from_str(row.get()))
            .deserialize_map(Columns(column))
            .map_err(|_| Quarantined(Fault::Column))?;
        // 外枠・容量・深さは元資料の row で検査済み。列名だけを戻して行を検査する。
        let normalized =
            serde_json::value::to_raw_value(&fields).map_err(|_| Quarantined(Fault::Format))?;
        let entry =
            file::parse(&normalized, self.definition.metric).map_err(|reason| match reason {
                Decision::WrongUnit => Quarantined(Fault::Unit),
                _ => Quarantined(Fault::Format),
            })?;
        if !matches!(entry.observation, Observation::Measured { .. }) {
            return Err(Quarantined(Fault::Missing));
        }
        Ok(entry)
    }
}

fn reject(error: Error) -> Unresolved {
    match error {
        Error::Scope | Error::Plan => Held(Hold::Scope),
        _ => Quarantined(Fault::Format),
    }
}

const RESERVED: [&str; 4] = ["source_id", "revision", "acquired_at", "unit"];

fn valid_column(column: &str) -> bool {
    !column.trim().is_empty() && !RESERVED.contains(&column) && column != "observation"
}

// 変換対象は明示された列名だけ。値は重複キーを失わず既存の取込検査へ渡す。
struct Columns<'a>(&'a str);

impl<'de> Visitor<'de> for Columns<'_> {
    type Value = BTreeMap<&'static str, &'de RawValue>;

    fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("明細のオブジェクト")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut fields = BTreeMap::new();
        while let Some(key) = map.next_key::<String>()? {
            let name = if key == self.0 {
                "observation"
            } else {
                RESERVED
                    .into_iter()
                    .find(|&name| name == key)
                    .ok_or_else(|| M::Error::custom("未知の列"))?
            };
            if fields.insert(name, map.next_value()?).is_some() {
                return Err(M::Error::custom("重複する列"));
            }
        }
        if !fields.contains_key("observation") {
            return Err(M::Error::custom("対象列なし"));
        }
        Ok(fields)
    }
}
