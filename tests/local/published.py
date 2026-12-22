"""明細の取込から顧客報告への反映を、HTTP と stdio MCP の入口で確かめる。"""

from pathlib import Path
import sys

from actions import allow_actions, check_event, defer, receipt as action_receipt
from folio import configure, save
from intake import (COST, RECEPTIONS, discard_response_body, grant_intake, json_bytes,
                    receipt, request, row)
from lab import OTHER, laboratory, uid
from sales import DENIED, result
from unit_cost import calculated, check_unit_cost, measured

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
from client import McpClient


def prepare(lab):
    scope = configure(lab, "client_operations")
    lab.sql("", "-f", "db/fixtures/intake.sql")
    lab.sql("", "-f", "db/fixtures/publication.sql")
    grant_intake(lab, scope)
    return {"operation": "read_work", "scope": scope}


def enable_publication(lab):
    lab.sql("""
        INSERT INTO strait_lab.publication_grants(grant_id, permission_id)
        SELECT grant_id, permission_id FROM strait_lab.intake_grants
    """)


def read_report(lab, client, read, *, can_record_action=False):
    web = result(lab.post("work", read))
    assert web["can_record_action"] is can_record_action
    assert result(client.read_work(read["scope"])) == {**web, "can_record_action": False}
    return web


def check_waiting(work):
    assert work["current_status"] == "waiting"
    assert work["sources"] == []
    assert work["comparison"] is None
    assert "unit_cost" not in work


def check_publication(work, revision, cost_revision, receptions_revision, cost, receptions, expected):
    assert "current_status" not in work
    return check_unit_cost(work, revision, cost_revision, receptions_revision, cost, receptions, expected)


def without_publication_grant(lab):
    read = prepare(lab)
    scope = read["scope"]
    incoming = request(scope, 0x901, "both", row(COST, 1, "円", "12000"),
                       row(RECEPTIONS, 1, "件", "8"))
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        original = read_report(lab, client, read)
        assert "current_status" not in original and "unit_cost" not in original
        assert original["sources"][-1]["evidence"]["source"]["revision"] == 1
        assert lab.post("intake", incoming) == receipt(incoming, 1, ["first", "first"])
        assert read_report(lab, client, read) == original
    print("PASS: 取込だけが許可された仕事では、明細を受領しても元の報告を維持")


def report_workflow(lab):
    read = prepare(lab)
    scope = read["scope"]
    enable_publication(lab)
    cost = measured(12000)
    six, eight, five = measured(6, "provisional"), measured(8), measured(5)

    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        partial = request(scope, 0x902, "both", row(COST, 1, "円", "12000"))
        partial_receipt = receipt(partial, 1, ["first"], [RECEPTIONS])
        partial_receipt["result"]["absent"] = [RECEPTIONS]
        assert lab.post("intake", partial) == partial_receipt
        check_waiting(read_report(lab, client, read))

        provisional = request(scope, 0x903, "receptions", row(RECEPTIONS, 1, "件", "6", "provisional"))
        assert lab.post("intake", provisional) == receipt(provisional, 2, ["first"])
        current = read_report(lab, client, read)
        provisional_unit = check_publication(current, 2, 1, 1, cost, six, calculated(2000, "provisional"))
        assert current["comparison"]["assessment"] == "both_decreased_cause_unknown"

        confirmed_row = row(RECEPTIONS, 2, "件", "8")
        confirmation = request(scope, 0x904, "receptions", confirmed_row)
        confirmed_receipt = receipt(confirmation, 3, ["updated"])
        assert lab.post("intake", confirmation) == confirmed_receipt
        current = read_report(lab, client, read)
        final_unit = check_publication(current, 3, 1, 2, cost, eight, calculated(1500))
        assert current["comparison"]["assessment"] == "check_measurement"
        assert final_unit["cost"] == provisional_unit["cost"]

        report = save(scope)
        report["draft"]["after"] = current["sources"][-1]["evidence"]["source"]
        saved = result(lab.post("work", report))
        allowance = defer(saved)
        allow_actions(lab, scope)
        assert result(lab.post("action", allowance)) == action_receipt(allowance)
        final_work = read_report(lab, client, read, can_record_action=True)
        draft, = final_work["drafts"]
        action, = final_work["actions"]
        check_event(action, allowance)
        assert draft["artifact_id"] == saved["artifact_id"] and draft["revision"] == saved["revision"] == 1
        assert draft["draft"] == report["draft"] and draft["unit_cost"] == final_unit
        assert draft["cited_sources"] == [source["evidence"] for source in current["sources"]]
        assert draft["cited_content"] == [source["content"] for source in current["sources"]]
        assert draft["comparison"] == current["comparison"]
        print("PASS: 未着から暫定6件・確定8件に進み、確定時の報告と施策を両入口で参照")

        conflict = request(scope, 0x905, "receptions", row(RECEPTIONS, 2, "件", "99"))
        assert lab.post("intake", conflict) == receipt(conflict, 4, ["conflict"], [RECEPTIONS])
        waiting = read_report(lab, client, read, can_record_action=True)
        check_waiting(waiting)
        assert waiting["drafts"] == [draft] and waiting["actions"] == [action]
        assert result(lab.post("work", report)) == saved
        assert lab.post("intake", confirmation) == confirmed_receipt
        assert read_report(lab, client, read, can_record_action=True) == waiting

        corrected_conflict = request(scope, 0x906, "receptions", confirmed_row)
        assert lab.post("intake", corrected_conflict) == receipt(corrected_conflict, 5, ["replay"])
        assert read_report(lab, client, read, can_record_action=True) == final_work
        print("PASS: 同版競合で最新比較を止め、元要求の再送は待機を維持、正規行の再取込で同版へ復帰")

    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        assert read_report(lab, client, read, can_record_action=True) == final_work
        correction = request(scope, 0x907, "receptions", row(RECEPTIONS, 3, "件", "5"))
        wire = json_bytes(correction)
        discard_response_body(lab, wire)
        corrected_work = read_report(lab, client, read, can_record_action=True)
        corrected_unit = check_publication(corrected_work, 4, 1, 3, cost, five, calculated(2400))
        assert corrected_work["comparison"]["assessment"] == "both_decreased_cause_unknown"
        assert corrected_work["drafts"] == [draft] and corrected_work["actions"] == [action]
        assert lab.post("intake", wire) == receipt(correction, 6, ["updated"])
        assert lab.post("intake", confirmation) == confirmed_receipt
        assert result(lab.post("work", report)) == saved
        assert read_report(lab, client, read, can_record_action=True) == corrected_work

        revised_cost = request(scope, 0x908, "cost", row(COST, 2, "円", "13001"))
        assert lab.post("intake", revised_cost) == receipt(revised_cost, 7, ["updated"])
        latest = read_report(lab, client, read, can_record_action=True)
        latest_unit = check_publication(latest, 5, 2, 3, measured(13001), five, calculated(2600, remainder=1))
        assert latest_unit["receptions"] == corrected_unit["receptions"]
        assert latest["drafts"] == [draft] and latest["actions"] == [action]
        print("PASS: 受付訂正と費用だけの訂正を反映し、再接続と応答消失後の再送でも保存版を維持")

        other = {**scope, "business_id": OTHER}
        new_request = request(scope, 0x909, "receptions", row(RECEPTIONS, 4, "件", "7"))
        other_request = request(other, 0x909, "receptions", *new_request["file"]["rows"])
        assert lab.post("intake", other_request) == DENIED
        assert lab.post("work", {**read, "scope": other}) == client.read_work(other) == DENIED
        assert read_report(lab, client, read, can_record_action=True) == latest

        lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' AND entry='mcp'")
        assert client.read_work(scope) == DENIED
        assert result(lab.post("work", read)) == latest
        lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' AND entry='web'")
        assert lab.post("intake", new_request) == lab.post("intake", wire) == DENIED
        assert lab.post("work", read) == lab.post("work", report) == DENIED
        assert lab.post("action", allowance) == DENIED
        print("PASS: 別事業の取込・読取と、接続中の許可撤回後の読取・新規取込・再送を拒否")


def out_of_order(lab):
    read = prepare(lab)
    scope = read["scope"]
    enable_publication(lab)
    cost = measured(12000)
    first = request(scope, 0x910, "both", row(COST, 1, "円", "12000"), row(RECEPTIONS, 1, "件", "6"))
    third = request(scope, 0x911, "receptions", row(RECEPTIONS, 3, "件", "5"))
    second = request(scope, 0x912, "receptions", row(RECEPTIONS, 2, "件", "8"))

    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        assert lab.post("intake", first) == receipt(first, 1, ["first", "first"])
        check_publication(read_report(lab, client, read), 2, 1, 1, cost, measured(6), calculated(2000))
        assert lab.post("intake", third) == receipt(third, 2, ["updated"])
        check_waiting(read_report(lab, client, read))
        assert lab.post("intake", second) == receipt(second, 3, ["late"])
        check_publication(read_report(lab, client, read), 3, 1, 3, cost, measured(5), calculated(2400))
        print("PASS: 受付の版1→3→2では欠番中は待機し、到着後は明細版3だけを次の報告に反映")


def check_acquisition_time(lab, outside, boundary, utc):
    read = prepare(lab)
    scope = read["scope"]
    enable_publication(lab)
    count = row(RECEPTIONS, 1, "件", "8")
    invalid = request(scope, 0x921, "both", row(COST, 1, "円", "12000"),
                      {**count, "acquired_at": outside})
    fixed = request(scope, 0x922, "receptions", {**count, "acquired_at": boundary})
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        for _ in range(2):
            assert lab.post("intake", invalid) == receipt(invalid, 1, ["first", "invalid"], [RECEPTIONS])
            check_waiting(read_report(lab, client, read))
        assert lab.post("intake", fixed) == receipt(fixed, 2, ["first"])
        unit = check_publication(read_report(lab, client, read), 2, 1, 1, measured(12000), measured(8), calculated(1500))
        assert unit["receptions"]["evidence"]["acquired_at"] == utc
    print("PASS: UTCに直せない受付取得日時だけ保留し、費用を維持して同じ受付版で再開", utc)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    for check in (without_publication_grant, report_workflow, out_of_order):
        with laboratory(sys.argv[1]) as instance:
            check(instance)
    for stamps in (
        ("0001-01-01T00:00:00+09:00", "0001-01-01T09:00:00+09:00", "0001-01-01T00:00:00Z"),
        ("9999-12-31T23:59:59-01:00", "9999-12-31T22:59:59.999999-01:00", "9999-12-31T23:59:59.999999Z"),
    ):
        with laboratory(sys.argv[1]) as instance:
            check_acquisition_time(instance, *stamps)
