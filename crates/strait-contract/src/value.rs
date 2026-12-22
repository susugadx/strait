use std::{fmt, marker::PhantomData};

use serde::{
    Deserialize, Deserializer, Serialize, Serializer,
    de::{MapAccess, Visitor, value::MapAccessDeserializer},
};
use time::{
    OffsetDateTime, UtcOffset, format_description::well_known::Rfc3339, macros::format_description,
};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct Id(Uuid);

impl TryFrom<String> for Id {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        let id = Uuid::parse_str(&value).map_err(|_| "invalid UUID")?;
        if id.is_nil() || id.hyphenated().to_string() != value {
            return Err("invalid UUID");
        }
        Ok(Self(id))
    }
}

impl From<Id> for String {
    fn from(value: Id) -> Self {
        value.0.hyphenated().to_string()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(try_from = "i32", into = "i32")]
pub struct Revision(i32);

impl TryFrom<i32> for Revision {
    type Error = &'static str;

    fn try_from(value: i32) -> Result<Self, Self::Error> {
        if value < 1 {
            return Err("invalid revision");
        }
        Ok(Self(value))
    }
}

impl From<Revision> for i32 {
    fn from(value: Revision) -> Self {
        value.0
    }
}

/// PostgreSQL の numeric の十進表現。JSON の浮動小数点数を経由しない。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String")]
pub struct Decimal(String);

impl Decimal {
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl TryFrom<String> for Decimal {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        let unsigned = value.strip_prefix('-').unwrap_or(&value);
        let (whole, fraction) = match unsigned.split_once('.') {
            Some((whole, fraction)) => (whole, Some(fraction)),
            None => (unsigned, None),
        };
        let digits = |s: &str| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit());
        if !digits(whole)
            || (whole.len() > 1 && whole.starts_with('0'))
            || fraction.is_some_and(|s| !digits(s))
        {
            return Err("invalid decimal");
        }
        Ok(Self(value))
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String")]
pub struct Text(String);

impl Text {
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl TryFrom<String> for Text {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        if value.trim().is_empty() || value.contains('\0') {
            return Err("invalid text");
        }
        Ok(Self(value))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String")]
pub struct Timestamp(#[serde(with = "time::serde::rfc3339")] OffsetDateTime);

impl Timestamp {
    pub fn as_datetime(self) -> OffsetDateTime {
        self.0
    }

    /// UTC で保存・再読する用途では、変換後も同じ日時形式で表せる必要がある。
    pub fn checked_utc(self) -> Option<OffsetDateTime> {
        self.0
            .checked_to_offset(UtcOffset::UTC)
            .filter(|dt| (1..=9999).contains(&dt.year()))
    }
}

impl TryFrom<String> for Timestamp {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        let fraction_too_long = value.as_bytes().get(19) == Some(&b'.')
            && value
                .bytes()
                .skip(20)
                .take_while(u8::is_ascii_digit)
                .count()
                > 6;
        // 日付と時刻の区切りは、期間目標の照合でも解釈できる表記に限る。
        if !matches!(value.as_bytes().get(10), Some(b'T' | b't' | b' '))
            || value.as_bytes().get(17..19) == Some(b"60")
            || value.ends_with("-00:00")
            || fraction_too_long
        {
            return Err("invalid timestamp");
        }
        let datetime = OffsetDateTime::parse(&value, &Rfc3339).map_err(|_| "invalid timestamp")?;
        if datetime.year() == 0 || !valid_offset(datetime.offset()) {
            return Err("invalid timestamp");
        }
        Ok(Self(datetime))
    }
}

fn valid_offset(offset: UtcOffset) -> bool {
    offset.whole_minutes().abs() <= 14 * 60
}

const OFFSET_FORMAT: &[time::format_description::BorrowedFormatItem<'_>] =
    format_description!("[offset_hour sign:mandatory]:[offset_minute]");

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(try_from = "String")]
pub struct TimeZone(UtcOffset);

impl TryFrom<String> for TimeZone {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        if value.len() != 6 || value == "-00:00" {
            return Err("invalid UTC offset");
        }
        let offset = UtcOffset::parse(&value, OFFSET_FORMAT).map_err(|_| "invalid UTC offset")?;
        if !valid_offset(offset) {
            return Err("invalid UTC offset");
        }
        Ok(Self(offset))
    }
}

impl Serialize for TimeZone {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.0
            .format(OFFSET_FORMAT)
            .map_err(serde::ser::Error::custom)?
            .serialize(serializer)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "PeriodInput")]
pub struct Period {
    start_at: Timestamp,
    end_at: Timestamp,
    time_zone: TimeZone,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PeriodInput {
    start_at: Timestamp,
    end_at: Timestamp,
    time_zone: TimeZone,
}

impl Period {
    pub fn new(
        start_at: Timestamp,
        end_at: Timestamp,
        time_zone: TimeZone,
    ) -> Result<Self, &'static str> {
        if start_at.0.offset() != time_zone.0 || end_at.0.offset() != time_zone.0 {
            return Err("period offsets differ");
        }
        if start_at.0 >= end_at.0 {
            return Err("invalid period bounds");
        }
        Ok(Self {
            start_at,
            end_at,
            time_zone,
        })
    }

    pub fn start_at(self) -> Timestamp {
        self.start_at
    }

    pub fn end_at(self) -> Timestamp {
        self.end_at
    }

    pub fn time_zone(self) -> TimeZone {
        self.time_zone
    }
}

impl TryFrom<PeriodInput> for Period {
    type Error = &'static str;

    fn try_from(value: PeriodInput) -> Result<Self, Self::Error> {
        Self::new(value.start_at, value.end_at, value.time_zone)
    }
}

// JSON のオブジェクト形を必須にし、重複キーは各型のデシリアライザで検出する。
pub(crate) fn object<'de, D, T>(deserializer: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    struct Object<T>(PhantomData<T>);

    impl<'de, T: Deserialize<'de>> Visitor<'de> for Object<T> {
        type Value = T;

        fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            formatter.write_str("a JSON object")
        }

        fn visit_map<M: MapAccess<'de>>(self, map: M) -> Result<T, M::Error> {
            T::deserialize(MapAccessDeserializer::new(map))
        }
    }

    deserializer.deserialize_map(Object(PhantomData))
}

pub(crate) fn objects<'de, D, T>(deserializer: D) -> Result<Vec<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    #[derive(Deserialize)]
    struct Object<T>(#[serde(deserialize_with = "object", bound = "T: Deserialize<'de>")] T);

    Vec::<Object<T>>::deserialize(deserializer)
        .map(|items| items.into_iter().map(|item| item.0).collect())
}

pub(crate) fn unique_objects<'de, D, T>(deserializer: D) -> Result<Vec<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de> + Eq + std::hash::Hash,
{
    let items = objects::<D, T>(deserializer)?;
    let mut seen = std::collections::HashSet::new();
    if !items.iter().all(|reference| seen.insert(reference)) {
        return Err(serde::de::Error::custom("duplicate reference"));
    }
    Ok(items)
}

pub(crate) fn optional_object<'de, D, T>(deserializer: D) -> Result<Option<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    #[derive(Deserialize)]
    struct Object<T>(#[serde(deserialize_with = "object", bound = "T: Deserialize<'de>")] T);
    Option::<Object<T>>::deserialize(deserializer).map(|item| item.map(|p| p.0))
}

pub(crate) fn string_enum<'de, D, T>(deserializer: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    let input = String::deserialize(deserializer)?;
    T::deserialize(serde::de::value::StringDeserializer::new(input))
}
