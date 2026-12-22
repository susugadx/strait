//! 保存本文は信頼せず、出典の登録内容と日ごとの値を版全体で照合する。
use super::{Medium, matches_input};
use serde::{Deserialize, Serialize};
use strait_contract::{Finality, Id, Revision, Timestamp};

pub(super) const MAX_BYTES: i32 = 4 * 1024 * 1024;

// DB が認可・選択した版。本文で出典や観測期間を差し替えない。
pub(super) struct Version<'a> {
    pub source_id: Id,
    pub medium: Medium,
    pub revision: i32,
    pub property_id: &'a str,
    pub period_start: &'a str,
    pub period_end: &'a str,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Report {
    format: u8,
    source_id: Id,
    revision: Revision,
    medium: Medium,
    property_id: String,
    region: String,
    period_start: String,
    period_end: String,
    days: Vec<Day>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Day {
    day: String,
    total: Option<Cell>,
    impressions: Option<Cell>,
    details: Vec<Detail>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Detail {
    label: String,
    cell: Cell,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Cell {
    value: Option<String>,
    finality: Option<Finality>,
}

impl Cell {
    // 欠測だけが None。実測ゼロや不正な件数とは区別する。
    fn count(&self) -> Result<Option<i64>, ()> {
        match (&self.value, self.finality) {
            (None, None) => Ok(None),
            (Some(text), Some(_)) => {
                let n = text.parse::<i64>().map_err(|_| ())?;
                if n < 0 || n.to_string() != *text {
                    return Err(());
                }
                Ok(Some(n))
            }
            _ => Err(()),
        }
    }
}

fn valid_name(text: &str) -> bool {
    (1..=256).contains(&text.chars().count())
        && text.trim() == text
        && !text.chars().any(char::is_control)
}

impl Day {
    fn check(&self, has_impressions: bool) -> Result<(), ()> {
        if self.impressions.is_some() != has_impressions
            || (self.total.is_none() && self.details.is_empty())
        {
            return Err(());
        }
        let total = self.total.as_ref().map(Cell::count).transpose()?.flatten();
        if let Some(impressions) = &self.impressions {
            impressions.count()?;
            if self.total.is_none() || !self.details.is_empty() {
                return Err(());
            }
        }
        // 1万件がそれぞれ i64 の最大でも合計は i128 の範囲内。
        let mut known = 0_i128;
        let mut previous = None;
        for detail in &self.details {
            let label = detail.label.as_str();
            if !valid_name(label) || previous.is_some_and(|last| last >= label) {
                return Err(());
            }
            previous = Some(label);
            if let Some(n) = detail.cell.count()? {
                known += i128::from(n);
            }
        }
        if total.is_some_and(|count| i128::from(count) < known) {
            return Err(());
        }
        Ok(())
    }
}

impl Version<'_> {
    pub(super) fn check(&self, payload: &[u8]) -> Option<Report> {
        if payload.len() > MAX_BYTES as usize {
            return None;
        }
        let report: Report = serde_json::from_slice(payload).ok()?;
        if report.format != 1
            || report.region != "JP"
            || report.source_id != self.source_id
            || i32::from(report.revision) != self.revision
            || report.medium != self.medium
            || report.property_id != self.property_id
            || !valid_name(&report.property_id)
            || report.period_start != self.period_start
            || report.period_end != self.period_end
        {
            return None;
        }
        let has_impressions = report.days.first()?.impressions.is_some();
        if has_impressions && self.medium != Medium::SearchConsole {
            return None;
        }
        // 期間両端は SQL で日付範囲と日数を確認済み。欠けた日は補完しない。
        let mut previous = None;
        let mut detail_count = 0;
        for day in &report.days {
            let date = day.day.as_str();
            detail_count += day.details.len();
            if detail_count > 10_000
                || date.len() != 10
                || date < self.period_start
                || date > self.period_end
                || previous.is_some_and(|last| last >= date)
                || Timestamp::try_from(format!("{date}T00:00:00Z")).is_err()
            {
                return None;
            }
            previous = Some(date);
            day.check(has_impressions).ok()?;
        }
        // 取込時の確度は欠測を除いてファイル全体で一つ。
        let mut levels = report.days.iter().flat_map(|day| {
            day.total
                .iter()
                .chain(&day.impressions)
                .chain(day.details.iter().map(|detail| &detail.cell))
                .filter_map(|cell| cell.finality)
        });
        if let Some(first) = levels.next()
            && levels.any(|level| level != first)
        {
            return None;
        }
        matches_input(payload, &report).then_some(report)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    const SOURCE: &str = "00000000-0000-4000-8000-00000000000a";

    fn sample() -> (Version<'static>, Value) {
        let version = Version {
            source_id: Id::try_from(SOURCE.to_owned()).unwrap(),
            medium: Medium::SearchConsole,
            revision: 1,
            property_id: "example",
            period_start: "2020-01-01",
            period_end: "2020-03-01",
        };
        let report = json!({
            "format":1,"source_id":SOURCE,"medium":"search_console","region":"JP",
            "revision":1,"property_id":"example","period_start":"2020-01-01","period_end":"2020-03-01",
            "days":[
                {"day":"2020-01-01","total":{"value":"9","finality":"final"},"impressions":null,
                 "details":[{"label":"架空","cell":{"value":"4","finality":"final"}}]},
                {"day":"2020-02-29","total":{"value":"0","finality":"final"},"impressions":null,"details":[]},
                {"day":"2020-03-01","total":{"value":null,"finality":null},"impressions":null,"details":[]}
            ]
        });
        (version, report)
    }

    fn checked(version: &Version<'_>, value: &Value) -> Option<Value> {
        let report = version.check(&serde_json::to_vec(value).unwrap())?;
        Some(serde_json::to_value(report).unwrap())
    }

    #[test]
    fn preserves_missing_cells_zero_and_gaps_only_for_the_selected_version() {
        let (version, body) = sample();
        assert_eq!(checked(&version, &body).as_ref(), Some(&body));
        for (key, value) in [
            ("format", json!(2)),
            ("source_id", json!("00000000-0000-4000-8000-00000000000b")),
            ("medium", json!("ga4")),
            ("region", json!("XX")),
            ("property_id", json!("other")),
            ("revision", json!(2)),
            ("period_start", json!("2019-12-31")),
            ("period_end", json!("2020-03-02")),
            ("days", json!([])),
            ("raw", json!("private")),
        ] {
            let mut other = body.clone();
            other[key] = value;
            assert!(checked(&version, &other).is_none(), "{key}");
        }
        let duplicate = body
            .to_string()
            .replacen("\"format\":1", "\"format\":2,\"format\":1", 1);
        assert!(version.check(duplicate.as_bytes()).is_none());
        assert!(version.check(&[0xff]).is_none());
    }

    #[test]
    fn rejects_invalid_rows_shapes_counts_and_dates() {
        let (version, body) = sample();
        for (path, value) in [
            ("/days/1/day", json!("2020-02-30")),
            ("/days/1/day", json!("2020-01-01")),
            ("/days/2/day", json!("2020-03-02")),
            ("/days/1/total", json!(null)),
            ("/days/2/total", json!({"value":null})),
            ("/days/2/total", json!([null, null])),
            ("/days/2/total/finality", json!("final")),
            ("/days/1/total/finality", json!("provisional")),
            ("/days/0/details/0/cell/finality", json!("provisional")),
            ("/days/0/details/0/label", json!(" 架空")),
            ("/days/0/details/0/label", json!("架\n空")),
            ("/days/0/details/0/cell/value", json!("10")),
            ("/days/0/details/0/cell/value", json!("04")),
            ("/days/0/details/0/cell/value", json!("-1")),
            ("/days/0/total/value", json!("9223372036854775808")),
            ("/days/0/total/value", json!(9)),
            ("/days/0/total/finality", json!(null)),
        ] {
            let mut other = body.clone();
            *other.pointer_mut(path).unwrap() = value;
            assert!(checked(&version, &other).is_none(), "{path}");
        }
    }

    #[test]
    fn detail_only_days_keep_order_and_totals_cannot_overflow() {
        let (mut version, mut body) = sample();
        version.medium = Medium::Ga4;
        body["medium"] = json!("ga4");
        let day = &mut body["days"][0];
        day["total"] = Value::Null;
        let cell = json!({"value":"9223372036854775807","finality":"final"});
        day["details"] = json!([{"label":"a","cell":cell},{"label":"b","cell":cell}]);
        assert!(checked(&version, &body).is_some());
        body["days"][0]["total"] = cell;
        assert!(checked(&version, &body).is_none());
        body["days"][0]["total"] = Value::Null;
        for label in ["a".to_owned(), "0".to_owned(), "あ".repeat(257)] {
            body["days"][0]["details"][1]["label"] = json!(label);
            assert!(checked(&version, &body).is_none());
        }
    }

    #[test]
    fn impressions_are_a_whole_search_report_with_consistent_finality() {
        let (mut version, mut body) = sample();
        body["days"][0]["details"] = json!([]);
        for day in body["days"].as_array_mut().unwrap() {
            day["impressions"] = json!({"value":"9","finality":"final"});
        }
        assert!(checked(&version, &body).is_some());
        body["days"][0]["total"]["finality"] = json!("provisional");
        assert!(checked(&version, &body).is_none());
        body["days"][0]["total"]["finality"] = json!("final");
        body["days"][1]["impressions"] = Value::Null;
        assert!(checked(&version, &body).is_none());
        body["days"].as_array_mut().unwrap().truncate(1);
        version.medium = Medium::Ga4;
        body["medium"] = json!("ga4");
        assert!(checked(&version, &body).is_none());
    }
}
