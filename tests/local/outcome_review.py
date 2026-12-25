"""HTTP で記録した観測を期間目標と照合し、専用 MCP から保存版を再確認する。"""

from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
import sys
from unittest import TestCase

from actions import check_event as check_action, receipt as action_receipt
from folio import configure
from lab import laboratory, uid
from outcomes import McpClient, allow_outcomes, check_event_fields, observation, receipt, save_implementation
from sales import DENIED, result

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
from strait_analysis.effects import Execution
from strait_analysis.file_effects import issue_file_plan
from strait_analysis.file_forecast import EvaluationPermission
from strait_analysis.file_metrics import FileReport, parse_file_report
from strait_analysis.observations import Evidence, Period, Scope
from strait_analysis.outcome_review import (
    Target, TargetKey, compare, compare_history, compare_revisions, compare_saved_target_revisions,
    compare_saved_targets, issue_target, restore_target,
)
from strait_analysis.recorded_effects import FileImplementation, review_recorded_file


EVIDENCE_FIELDS = ("source_id", "source_revision", "measurement_run_id", "observed_at")


def plan_for(key, request, work, *, goal=1):
    target = Target(**asdict(key), metric=request["metric"], **request["period"], goal=goal)
    return issue_target(target, work)


def record_and_compare(lab, read, key, saved, request, revision, status):
    assert lab.post("outcome", request) == receipt(request, revision)
    work = result(lab.post("work", read))
    event, = (
        row for row in work["outcomes"]
        if (row["outcome_id"], row["revision"]) == (request["outcome_id"], revision)
    )
    check_event_fields(event, request, revision)
    target = restore_target(saved, key, work)
    decision = compare(target, work)
    assert decision.target == target and target.goal == 1
    assert (decision.revision, decision.status, decision.value, decision.finality) == (
        revision, status, request["value"], request["finality"],
    )
    assert tuple(getattr(decision, key) for key in EVIDENCE_FIELDS) == tuple(event[key] for key in EVIDENCE_FIELDS)
    return decision


def file_reviews(scope, action, read_http):
    """実施記録の読取は各入口を使う。UTC 日次のファイルとその許可・時計は架空。"""
    target = Scope(**scope, region="JP")
    proposal = Evidence(action["artifact_id"], action["revision"])
    implementation = action["implementation_id"]
    attempted = datetime.fromisoformat(action["performed_at"]).astimezone(UTC)
    recorded = datetime.fromisoformat(action["recorded_at"]).astimezone(UTC)
    issued_at = datetime(2025, 2, 1, 0, 30, tzinfo=UTC)
    old = FileReport(
        target, "架空のサイト", "search_console", Period(date(2025, 1, 29), date(2025, 1, 31)), "先月",
    )
    new = replace(old, period=Period(date(2025, 2, 2), date(2025, 2, 3)), source_id="今月")
    acquired = max(recorded, datetime(2025, 2, 4, tzinfo=UTC))

    def permit(when):
        def allowed(report, operation):
            if report not in (old, new):
                return None
            return EvaluationPermission(report, operation, when, acquired + timedelta(days=4), "架空サイト全体・UTC")
        return allowed

    def parse(report, csv, revision, loaded):
        return parse_file_report(
            report, "Date,Clicks\n" + csv, revision=revision, acquired_at=loaded,
            available_at=loaded, finality="final", allowed=permit(loaded),
        )

    training = parse(old, "2025-01-29,10\n2025-01-30,20\n2025-01-31,30", 1, issued_at)
    plan = issue_file_plan(
        old, [training], new, proposal=proposal, goal=23,
        now=issued_at, allowed=permit(issued_at),
    )
    binding = FileImplementation(
        plan, implementation, lambda requested: result(read_http()) if requested == target else None,
        lambda: datetime.now(UTC),
    )
    assert binding.recorded_at == recorded
    first = max(binding.read_at, acquired)
    second = first + timedelta(days=1)
    now = second + timedelta(days=1)
    execution = Execution(target, proposal, Evidence(implementation, 1), first, "implemented",
                          attempted, "季節性は未確認", "他施策は未確認")
    days = "2025-02-02,20\n2025-02-03,"
    original = parse(new, days + "0", 1, acquired)
    corrected = parse(new, days + "5", 2, second)

    def check(read, denied=False):
        def current(requested):
            assert requested == target
            response = read()
            if response == DENIED:
                return None
            return result(response)

        def score(cutoff, history, pin=None):
            return review_recorded_file(
                binding, replace(execution, as_of=cutoff), history, now=now,
                read_work=current, allowed=permit(now), actual_evidence=pin,
            )

        def untouched():
            raise AssertionError("閲覧不可または受付前に実績を参照した")
            yield

        if denied:
            with TestCase().assertRaises(PermissionError):
                score(first, untouched())
            return
        with TestCase().assertRaises(ValueError):
            score(recorded - timedelta(microseconds=1), untouched())
        with TestCase().assertRaises(ValueError):
            score(binding.read_at - timedelta(microseconds=1), untouched())
        for cutoff, revision, expected, status in (
            (first, 1, 20, "below_goal"), (second, 2, 25, "achieved"), (first, 1, 20, "below_goal"),
        ):
            checked = score(cutoff, [corrected, original, original])
            assert checked.recorded_at == recorded
            assert checked.binding.implementation_id == implementation
            assert checked.result.review.plan.prediction is plan.plan.prediction
            assert checked.result.actuals.evidence == Evidence(new.source_id, revision)
            assert (checked.result.review.outcome, checked.result.review.status) == (expected, status)
        saved = score(second, [corrected, original], original.evidence).result
        assert saved.actuals.evidence == original.evidence
        assert saved.review.outcome == 20 and saved.review.status == "below_goal"

    return check


def workflow(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    with lab.http():
        implementation, work = save_implementation(lab, scope)
        first = observation(scope, implementation)
        performed = work["actions"][1]
        # 施策を実施した原稿の初版と、観測前の目標を固定する。
        selection = TargetKey(
            **scope, artifact_id=performed["artifact_id"], revision=1,
            implementation_id=implementation, outcome_id=first["outcome_id"],
        )
        saved = plan_for(selection, first, work)
        other_metric = "receptions" if first["metric"] == "visits" else "visits"
        second_metric = {
            **first, "request_id": uid(750), "outcome_id": uid(754), "metric": other_metric,
            "observation_status": "observed", "finality": "provisional", "value": 3,
            "note": "架空の別指標の暫定3件。",
        }
        second_selection = replace(selection, outcome_id=second_metric["outcome_id"])
        second_saved = plan_for(second_selection, second_metric, work, goal=3)
        plans = {first["metric"]: (saved, selection), other_metric: (second_saved, second_selection)}
        saved_visits, expected_visits = plans["visits"]
        saved_receptions, expected_receptions = plans["receptions"]
        saved_targets = {
            "saved_visits": saved_visits, "expected_visits": expected_visits,
            "saved_receptions": saved_receptions, "expected_receptions": expected_receptions,
        }

        def compare_both(snapshot):
            return compare_saved_targets(snapshot, **saved_targets)

        def compare_both_revisions(snapshot, first_revision, second_revision):
            revisions = {first["metric"]: first_revision, other_metric: second_revision}
            return compare_saved_target_revisions(
                snapshot, **saved_targets, visits_revision=revisions["visits"], receptions_revision=revisions["receptions"],
            )

        target = restore_target(saved, selection, work)
        check_file = file_reviews(scope, performed, lambda: lab.post("work", read))
        check_file(lambda: lab.post("work", read))
        waiting = compare(target, work)
        assert waiting.target == target and waiting.status == "waiting"
        assert all(getattr(waiting, key) is None for key in ("revision", "value", "finality", *EVIDENCE_FIELDS))
        waiting_history = compare_history(target, work)
        assert waiting_history.latest == waiting and waiting_history.revisions == ()
        waiting_pair = compare_both(work)
        assert (waiting_pair.visits.latest.status, waiting_pair.receptions.latest.status) == ("waiting", "waiting")
        with TestCase().assertRaisesRegex(ValueError, "observation revision not found"):
            compare_revisions(target, work, revision=1)

        allow_outcomes(lab, purpose)
        failed = {**first, "request_id": uid(742), "expected_revision": 1, "observation_status": "failed",
                  "note": "架空の集計を取得できなかった。"}
        missing = {**first, "request_id": uid(743), "expected_revision": 2, "observation_status": "missing",
                   "note": "架空の集計の対象期間が欠けていた。"}
        provisional = {**first, "request_id": uid(744), "expected_revision": 3, "observation_status": "observed",
                       "finality": "provisional", "value": 0, "note": "架空の集計では暫定0件。"}
        final = {**provisional, "request_id": uid(745), "expected_revision": 4,
                 "finality": "final", "value": 2, "note": "架空の集計で2件と確定した。"}
        requests = [first, failed, missing, provisional, final]
        statuses = ("missing", "missing", "missing", "below_goal", "achieved")
        reviews = [
            record_and_compare(lab, read, selection, saved, request, revision, status)
            for revision, (request, status) in enumerate(zip(requests, statuses, strict=True), start=1)
        ]

        # 同じ施策・指標・期間でも、後から記録した別の観測を混ぜない。
        separate = {**final, "request_id": uid(746), "outcome_id": uid(752), "expected_revision": 0,
                    "value": 0, "note": "架空の別の観測では確定0件。"}
        separate_key = replace(selection, outcome_id=separate["outcome_id"])
        before = result(lab.post("work", read))
        with TestCase().assertRaises(ValueError):
            issue_target(replace(target, goal=2), before)
        separate_plan = plan_for(separate_key, separate, before)
        other = record_and_compare(lab, read, separate_key, separate_plan, separate, 1, "below_goal")
        assert other.source_id != reviews[-1].source_id

        next_action = {
            "operation": "record_action", "scope": scope, "request_id": uid(747), "action_id": uid(731),
            "artifact_id": performed["artifact_id"], "revision": 2, "disposition": "accepted",
            "note": "改訂版でも架空の施策を手動で実施した。",
            "performed_at": performed["performed_at"], "review_at": performed["review_at"],
        }
        assert result(lab.post("action", next_action)) == action_receipt(next_action)
        revised = result(lab.post("work", read))
        second_action = revised["actions"][-1]
        check_action(second_action, next_action)
        separate_implementation = {
            **separate, "request_id": uid(748), "outcome_id": uid(753),
            "implementation_id": second_action["implementation_id"], "value": 99,
            "note": "改訂版の架空の観測では確定99件。",
        }
        revised_key = replace(selection, revision=2, implementation_id=second_action["implementation_id"],
                              outcome_id=separate_implementation["outcome_id"])
        revised_plan = plan_for(revised_key, separate_implementation, revised)
        other_revision = record_and_compare(
            lab, read, revised_key, revised_plan, separate_implementation, 1, "achieved",
        )

        correction = {**final, "request_id": uid(749), "expected_revision": 5, "value": 0,
                      "note": "架空の確定件数を0件に訂正した。"}
        requests.append(correction)
        reviews.append(record_and_compare(lab, read, selection, saved, correction, 6, "below_goal"))

    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        # 各入口の1回の再読取で、片側の最新版ともう一方の待機を一緒に表示できる。
        for response in (lab.post("work", read), client.read_work(scope)):
            snapshot = result(response)
            one = compare_both(snapshot)
            assert getattr(one, first["metric"]).latest == reviews[-1]
            assert getattr(one, other_metric) == getattr(waiting_pair, other_metric)
            with TestCase().assertRaisesRegex(ValueError, "observation revision not found"):
                compare_both_revisions(snapshot, 5, 1)

        assert lab.post("outcome", second_metric) == receipt(second_metric, 1)
        confirmed_second = {
            **second_metric, "request_id": uid(755), "expected_revision": 1, "finality": "final", "value": 4,
            "note": "架空の別指標を確定4件に訂正した。",
        }
        assert lab.post("outcome", confirmed_second) == receipt(confirmed_second, 2)
        corrected_second = {
            **confirmed_second, "request_id": uid(756), "expected_revision": 2, "value": 5,
            "note": "架空の別指標を確定5件に訂正した。",
        }
        assert lab.post("outcome", corrected_second) == receipt(corrected_second, 3)
        # 比較に渡すのは、それぞれの入口で1回だけ取得した応答。
        web, mcp = result(lab.post("work", read)), result(client.read_work(scope))
        assert mcp == {**web, "can_record_action": False, "can_record_outcome": False}
        check_file(lambda: client.read_work(scope))
        expected_entries = list(zip(
            [request["observation_status"] for request in requests],
            ("waiting", "missing", "missing", "missing", "below_goal", "achieved"),
            reviews, strict=True,
        ))
        for reopened in (web, mcp):
            target = restore_target(saved, selection, reopened)
            with TestCase().assertRaises(ValueError):
                restore_target(separate_plan, selection, reopened)
            with TestCase().assertRaises(ValueError):
                restore_target(revised_plan, selection, reopened)
            history = compare_history(target, reopened)
            assert history.latest == compare(target, reopened) == reviews[-1]
            assert [(entry.observation_status, entry.previous_status, entry.review)
                    for entry in history.revisions] == expected_entries
            both = compare_both(reopened)
            assert getattr(both, first["metric"]) == history
            second_history = getattr(both, other_metric)
            assert second_history.latest.target.goal == 3
            assert second_history.latest.target.outcome_id == second_selection.outcome_id
            assert [(entry.review.value, entry.review.finality, entry.review.status)
                    for entry in second_history.revisions] == [
                        (3, "provisional", "achieved"), (4, "final", "achieved"), (5, "final", "achieved"),
                    ]
            for revision, request in enumerate((second_metric, confirmed_second, corrected_second), start=1):
                event, = (row for row in reopened["outcomes"]
                          if (row["outcome_id"], row["revision"]) == (second_selection.outcome_id, revision))
                check_event_fields(event, request, revision)
                review = second_history.revisions[revision - 1].review
                assert tuple(getattr(review, key) for key in EVIDENCE_FIELDS) == tuple(event[key] for key in EVIDENCE_FIELDS)
            for review in reviews:
                assert compare(target, reopened, revision=review.revision) == review
            for revision, goal_difference, value_difference in (
                (2, None, None), (4, None, None), (5, 1, -2), (6, -1, None),
            ):
                pair = compare_revisions(target, reopened, revision=revision)
                assert (pair.selected, pair.latest) == (history.revisions[revision - 1], history.revisions[-1])
                assert (pair.selected_goal_difference, pair.latest_goal_difference, pair.value_difference) == (
                    goal_difference, -1, value_difference,
                )
                assert pair.same_revision == (revision == 6)
            with TestCase().assertRaisesRegex(ValueError, "observation revision not found"):
                compare_revisions(target, reopened, revision=7)
            another_target = restore_target(revised_plan, revised_key, reopened)
            assert compare_history(another_target, reopened).latest == other_revision

            corrected = compare_both_revisions(reopened, 5, 2)
            for pair, selected, latest, differences in (
                (getattr(corrected, first["metric"]), history.revisions[4], history.revisions[5], (1, -1, -2)),
                (getattr(corrected, other_metric), second_history.revisions[1], second_history.revisions[2], (1, 2, 1)),
            ):
                assert (pair.selected, pair.latest) == (selected, latest)
                assert pair.selected.review.source_id != pair.latest.review.source_id
                assert not pair.same_revision
                assert (pair.selected_goal_difference, pair.latest_goal_difference, pair.value_difference) == differences

            for foreign_plan in (separate_plan, revised_plan):
                substituted = {**saved_targets, f"saved_{first['metric']}": foreign_plan}
                with TestCase().assertRaisesRegex(ValueError, "target key mismatch"):
                    compare_saved_target_revisions(
                        reopened, **substituted,
                        visits_revision=corrected.visits.selected.review.revision,
                        receptions_revision=corrected.receptions.selected.review.revision,
                    )

            pending = compare_both_revisions(reopened, 1, 1)
            unavailable = getattr(pending, first["metric"])
            tentative = getattr(pending, other_metric)
            assert (unavailable.selected, tentative.selected) == (history.revisions[0], second_history.revisions[0])
            assert unavailable.selected.observation_status == "not_collected"
            assert tentative.selected.review.finality == "provisional"
            assert unavailable.selected_goal_difference is None and unavailable.value_difference is None
            assert tentative.selected_goal_difference is None and tentative.value_difference is None

            same = compare_both_revisions(reopened, 6, 2)
            unchanged = getattr(same, first["metric"])
            assert unchanged.same_revision and unchanged.selected == unchanged.latest == history.revisions[5]
            assert (unchanged.selected_goal_difference, unchanged.latest_goal_difference,
                    unchanged.value_difference) == (-1, -1, None)
            assert getattr(same, other_metric) == getattr(corrected, other_metric)
            for first_version, second_version in ((7, 2), (5, 4)):
                with TestCase().assertRaisesRegex(ValueError, "observation revision not found"):
                    compare_both_revisions(reopened, first_version, second_version)

        other_scope = {**scope, "work_id": uid(757)}
        for response in (lab.post("work", {**read, "scope": other_scope}), client.read_work(other_scope)):
            assert response == DENIED
            with TestCase().assertRaises(ValueError):
                compare_both_revisions(response.get("result"), 5, 2)

        lab.sql("""
            DELETE FROM strait.work_grants
            WHERE business_id=:'business' AND purpose=:'purpose' AND work_id=:'work'
              AND entry IN ('web','mcp') AND operation='read_work';
        """, "-v", "business=" + scope["business_id"], "-v", "purpose=" + scope["purpose"],
                "-v", "work=" + scope["work_id"])
        for response in (lab.post("work", read), client.read_work(scope)):
            assert response == DENIED
            with TestCase().assertRaises(ValueError):
                restore_target(saved, selection, response.get("result"))
            with TestCase().assertRaises(ValueError):
                compare_history(target, response.get("result"))
            with TestCase().assertRaises(ValueError):
                compare_revisions(target, response.get("result"), revision=5)
            with TestCase().assertRaises(ValueError):
                compare_both(response.get("result"))
            with TestCase().assertRaises(ValueError):
                compare_both_revisions(response.get("result"), 5, 2)
        check_file(lambda: lab.post("work", read), denied=True)
        check_file(lambda: client.read_work(scope), denied=True)

    print(f"PASS: {purpose} HTTP と MCP で計画の復元・待ち・判定履歴・2指標の指定版と最新版の照合・閲覧の撤回")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
