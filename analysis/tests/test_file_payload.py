from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import json
import unittest
from unittest.mock import patch

from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report
from strait_analysis.file_payload import encode_file_report
from strait_analysis.observations import Period, Scope


SOURCE = "abcd0000-0000-4000-8000-000000000001"
PERIOD = Period(date(2026, 5, 1), date(2026, 5, 3))
REPORT = FileReport(Scope("business", "acquisition", "work", "JP"), "架空サイト",
                    "search_console", PERIOD, SOURCE)
ACQUIRED = datetime(2026, 5, 4, tzinfo=UTC)
LOADED = ACQUIRED + timedelta(hours=1)
HEADER = "day,kind,detail,search_clicks\n"
TOTAL = "Date,Clicks\n2026-05-01,5\n"


def import_only(report, operation):
    if operation != "import":
        raise AssertionError("unexpected permission check")
    return FilePermission(report, operation, LOADED, LOADED + timedelta(days=1))


def parse(text, *, report=REPORT, revision=1, acquired_at=ACQUIRED, available_at=LOADED,
          finality="final"):
    return parse_file_report(report, text, revision=revision, acquired_at=acquired_at,
                             available_at=available_at, finality=finality, allowed=import_only)


class FilePayloadTests(unittest.TestCase):
    def test_correction_and_replay_keep_zero_missing_and_absent_distinct(self):
        initial = parse(
            HEADER + "2026-05-03,total,,\n2026-05-01,total,,9\n"
            "2026-05-01,detail,架空,4\n2026-05-02,total,,0\n2026-05-01,detail,a:参考,\n",
            finality="provisional",
        )
        correction = parse(HEADER + "2026-05-02,total,,\n2026-05-01,total,,6\n", revision=2)
        replay = replace(initial, acquired_at=LOADED, available_at=LOADED,
                         details=tuple(reversed(initial.details)), totals=tuple(reversed(initial.totals)))
        original = encode_file_report(initial)
        self.assertEqual(encode_file_report(replay), original)
        missing = {"value": None, "finality": None}
        self.assertEqual(json.loads(original), {
            "format": 1, "source_id": SOURCE, "revision": 1, "medium": "search_console",
            "property_id": "架空サイト", "region": "JP",
            "period_start": "2026-05-01", "period_end": "2026-05-03",
            "days": [
                {
                    "day": "2026-05-01", "total": {"value": "9", "finality": "provisional"},
                    "impressions": None, "details": [
                        {"label": "a:参考", "cell": missing},
                        {"label": "架空", "cell": {"value": "4", "finality": "provisional"}},
                    ],
                },
                {
                    "day": "2026-05-02", "total": {"value": "0", "finality": "provisional"},
                    "impressions": None, "details": [],
                },
                {"day": "2026-05-03", "total": missing, "impressions": None, "details": []},
            ],
        })
        revised = json.loads(encode_file_report(correction))
        self.assertEqual(revised["revision"], 2)
        self.assertEqual(revised["days"], [
            {"day": "2026-05-01", "total": {"value": "6", "finality": "final"},
             "impressions": None, "details": []},
            {"day": "2026-05-02", "total": missing, "impressions": None, "details": []},
        ])

    def test_search_impressions_preserve_missing_and_exact_maximum(self):
        paired = parse("Date,Clicks,Impressions\n2026-05-01,0,9223372036854775807\n2026-05-02,,\n")
        days = json.loads(encode_file_report(paired))["days"]
        self.assertEqual(days[0]["total"], {"value": "0", "finality": "final"})
        self.assertEqual(days[0]["impressions"], {"value": "9223372036854775807", "finality": "final"})
        self.assertEqual(days[1]["impressions"], {"value": None, "finality": None})
        detail = parse(HEADER + "2026-05-01,detail,別の軸,0\n")
        with self.assertRaisesRegex(ValueError, "impressions.*details"):
            encode_file_report(replace(paired, details=detail.details))

    def test_ga4_detail_without_total_or_impressions(self):
        ga4 = replace(REPORT, medium="ga4")
        version = parse("day,kind,detail,page_views\n2026-05-02,detail,/架空,0\n", report=ga4)
        payload = json.loads(encode_file_report(version))
        self.assertEqual(payload["medium"], "ga4")
        self.assertEqual(payload["days"], [
            {"day": "2026-05-02", "total": None, "impressions": None,
             "details": [{"label": "/架空", "cell": {"value": "0", "finality": "final"}}]},
        ])

    def test_display_scope_and_canonical_nonzero_source(self):
        for report in (
            replace(REPORT, scope=replace(REPORT.scope, purpose="sales")),
            replace(REPORT, scope=replace(REPORT.scope, region="US")),
            replace(REPORT, source_id=SOURCE.upper()),
            replace(REPORT, source_id=SOURCE.replace("-", "")),
            replace(REPORT, source_id="00000000-0000-0000-0000-000000000000"),
        ):
            with self.subTest(report=report), self.assertRaises(ValueError):
                encode_file_report(parse(TOTAL, report=report))

    def test_label_scalar_length_and_invalid_text(self):
        label = "🧪" * 256
        report = replace(REPORT, target_id=label)
        row = "2026-05-01,detail,"
        version = parse(HEADER + row + label + ",1\n", report=report)
        payload = json.loads(encode_file_report(version))
        self.assertEqual(payload["property_id"], label)
        self.assertEqual(payload["days"][0]["details"][0]["label"], label)

        for invalid in (" " + label, label + "🧪", "a\x85b", "a\ud800b"):
            with self.subTest(property_id=invalid), self.assertRaisesRegex(ValueError, "display label"):
                encode_file_report(parse(TOTAL, report=replace(REPORT, target_id=invalid)))
        for invalid in (label + "🧪", "a\x85b", "a\ud800b"):
            with self.subTest(detail=invalid), self.assertRaisesRegex(ValueError, "display label"):
                encode_file_report(parse(HEADER + row + invalid + ",1\n"))

    def test_display_period_and_revision_limits_are_inclusive(self):
        longest = Period(PERIOD.end - timedelta(days=3659), PERIOD.end)
        report = replace(REPORT, period=longest)
        max_revision = 2_147_483_647
        version = parse(TOTAL, report=report, revision=max_revision)
        self.assertEqual(json.loads(encode_file_report(version))["revision"], max_revision)
        too_long = replace(report, period=Period(longest.start - timedelta(days=1), longest.end))
        for version in (parse(TOTAL, report=too_long), parse(TOTAL, revision=max_revision + 1)):
            with self.subTest(period=version.report.period, revision=version.evidence.revision):
                with self.assertRaisesRegex(ValueError, "outside display range"):
                    encode_file_report(version)

    def test_display_detail_limit_is_inclusive(self):
        rows = HEADER + "".join(f"2026-05-01,detail,label-{count},0\n" for count in range(10_000))
        payload = json.loads(encode_file_report(parse(rows)))
        self.assertEqual(len(payload["days"][0]["details"]), 10_000)
        with self.assertRaisesRegex(ValueError, "too many"):
            encode_file_report(parse(rows + "2026-05-01,detail,extra,0\n"))

    def test_payload_size_counts_utf8_bytes(self):
        version = parse(TOTAL)
        encoded = encode_file_report(version)
        with patch("strait_analysis.file_payload._MAX_PAYLOAD_BYTES", len(encoded)):
            self.assertEqual(encode_file_report(version), encoded)
        with patch("strait_analysis.file_payload._MAX_PAYLOAD_BYTES", len(encoded.decode("utf-8"))):
            with self.assertRaisesRegex(ValueError, "display size"):
                encode_file_report(version)


if __name__ == "__main__":
    unittest.main()
