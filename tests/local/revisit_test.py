"""同じ隔離 DB に残した3業務の下書きを、Web と専用 MCP から再訪する。"""
from contextlib import contextmanager
from pathlib import Path
import sys

sys.path.extend(str(Path(__file__).resolve().parents[1] / name) for name in ("browser", "mcp"))
from client import McpClient
from folio import save
from lab import OTHER, SCOPE, laboratory, uid
from recovery import recording
from revisit import advance_example, prepare, select_work
from sales import DENIED, SAVE, result
from unit_cost import calculated, check_unit_cost, measured


PURPOSES = ("sales", "acquisition", "client_operations")


@contextmanager
def visit(parent, purpose, previous_tokens):
    scope = {**SCOPE, "purpose": purpose}
    read = {"operation": "read_work", "scope": scope}
    lab = select_work(parent, purpose)
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        for token in previous_tokens:
            assert lab.post("work", read, 403, Authorization="Bearer " + token) == DENIED
        previous_tokens.append(lab.token)
        assert lab.post("context", {}) == {"scope": scope}
        foreign = [{**scope, "business_id": OTHER}]
        foreign.extend({**scope, "purpose": other} for other in PURPOSES if other != purpose)
        for denied_scope in foreign:
            assert lab.post("work", {**read, "scope": denied_scope}) == DENIED
            assert client.read_work(denied_scope) == DENIED
        yield lab, client, read


def read_both(lab, client, read):
    web = lab.post("work", read)
    current = result(web)
    assert current["scope"] == read["scope"]
    if read["scope"]["purpose"] != "sales":
        assert current["can_record_action"] is True
        assert current["can_record_outcome"] is False and current["outcomes"] == []
        web = recording(web, actions=False, outcomes=False)
    assert client.read_work(read["scope"]) == web
    return current


def save_first(lab, client, read, request):
    before = read_both(lab, client, read)
    assert before["drafts"] == []
    assert lab.post("work", {**request, "scope": {**read["scope"], "business_id": OTHER}}) == DENIED
    # 初回保存の応答を破棄し、再訪まで再送しない。
    lab.post("work", request)
    original, = result(lab.post("work", read))["drafts"]
    assert original["revision"] == 1 and original["draft"] == request["draft"]
    if read["scope"]["purpose"] == "sales":
        blue, green = before["candidates"]
        assert blue["name"] != green["name"]
        assert original["cited_sources"] == blue["evidence"]
    else:
        assert original["cited_sources"] == [s["evidence"] for s in before["sources"]]
        assert original["cited_content"] == [s["content"] for s in before["sources"]]
        assert original["comparison"] == before["comparison"]
    assert original["cited_sources"][-1]["source"]["revision"] == 1
    return original


def check_corrected(current, purpose, original):
    assert current["drafts"] == [original]
    if purpose == "sales":
        latest, same_name, previous = current["candidates"]
        assert latest["name"] == same_name["name"] and latest["candidate_id"] != same_name["candidate_id"]
        assert latest["evidence"][0]["source"]["revision"] == 2
        assert previous["candidate_id"] == original["draft"]["candidate_id"]
        assert previous["in_comparison"] is False and previous["evidence"] == original["cited_sources"]
    else:
        latest = current["sources"][-1]
        assert latest["evidence"]["source"] == {**original["cited_sources"][-1]["source"], "revision": 2}
        assert latest["content"] != original["cited_content"][-1]
        if purpose == "client_operations":
            assert original["cited_content"][-1]["receptions"]["value"] == "4"
            assert latest["content"]["receptions"]["value"] == "5"


def check_denied(lab, client, read, request, latest, number):
    assert lab.post("context", {}) == DENIED
    assert lab.post("work", read) == client.read_work(read["scope"]) == DENIED
    assert lab.post("work", request) == DENIED
    fresh = save(read["scope"])
    fresh["request_id"] = uid(number)
    fresh["draft"]["after"] = latest["sources"][-1]["evidence"]["source"]
    assert lab.post("work", fresh) == DENIED


def revoke_report(lab, client, read, request, latest):
    scope = read["scope"]
    lab.sql("""
        DELETE FROM strait.work_grants
        WHERE business_id=:'business' AND purpose=:'purpose' AND work_id=:'work'
          AND entry IN ('web','mcp') AND operation='read_work';
    """, "-v", "business=" + scope["business_id"], "-v", "purpose=" + scope["purpose"],
            "-v", "work=" + scope["work_id"])
    check_denied(lab, client, read, request, latest, 823)


def exercise(parent):
    prepare(parent)
    for operation in (select_work, advance_example):
        try:
            operation(parent, "unknown")
        except ValueError:
            pass
        else:
            raise AssertionError("対象外の業務を選択できた")
    original_scopes = (parent.scope.copy(), parent.mcp_env.copy())
    previous_tokens = []
    requests = {}
    originals = {}
    snapshots = {}
    for index, purpose in enumerate(PURPOSES):
        with visit(parent, purpose, previous_tokens) as (lab, client, read):
            request = {**(SAVE if purpose == "sales" else save(read["scope"])), "request_id": uid(820 + index)}
            requests[purpose] = request
            originals[purpose] = save_first(lab, client, read, request)
        assert advance_example(parent, purpose) is True

    for purpose in PURPOSES:
        assert advance_example(parent, purpose) is False
        with visit(parent, purpose, previous_tokens) as (lab, client, read):
            current = read_both(lab, client, read)
            original = originals[purpose]
            check_corrected(current, purpose, original)
            request = requests[purpose]
            replay = result(lab.post("work", request))
            assert (replay["artifact_id"], replay["revision"]) == (original["artifact_id"], 1)
            assert read_both(lab, client, read) == current
            snapshots[purpose] = current
            if purpose == "client_operations":
                revoke_report(lab, client, read, request, current)
    print("PASS: 3業務の Web と専用 MCP を再起動し、旧 Web キー・別事業・別目的の拒否、下書きと訂正前の出典を照合")

    # 同じ親からの再選択で起動時の権限を設定し直してはいけない。
    prepare(parent)
    scope = {**SCOPE, "purpose": "client_operations"}
    report = select_work(parent, scope["purpose"])
    with report.http(), McpClient([report.path / "strait-mcp"], env=report.mcp_env) as client:
        client.initialize()
        check_denied(report, client, {"operation": "read_work", "scope": scope},
                     requests[scope["purpose"]], snapshots[scope["purpose"]], 824)

    for purpose in ("sales", "acquisition"):
        with visit(parent, purpose, previous_tokens) as (lab, client, read):
            assert read_both(lab, client, read) == snapshots[purpose]
    assert (parent.scope, parent.mcp_env) == original_scopes
    counts = parent.sql("""
        SELECT (SELECT count(*) FROM strait.artifact_revisions),
               (SELECT count(*) FROM strait.draft_receipts),
               (SELECT count(*) FROM strait_lab.contact_events),
               (SELECT count(*) FROM strait_lab.action_receipts),
               (SELECT count(*) FROM strait_jobs.outbox);
    """)
    assert counts == "3|3|0|0|0"
    print("PASS: 顧客運用の撤回後も営業・集客は再開可、下書きは各1版で連絡・施策・外部ジョブなし")


def exercise_unit_cost(parent):
    prepare(parent, unit_cost=True)
    purpose = "client_operations"
    previous_tokens = []
    cost = measured(12000)
    with visit(parent, purpose, previous_tokens) as (lab, client, read):
        pending = read_both(lab, client, read)
        provisional = check_unit_cost(pending, 2, 1, 1, cost, measured(6, "provisional"),
                                      calculated(2000, "provisional"))
        assert pending["drafts"] == []
        assert advance_example(parent, purpose) is True
        confirmed = read_both(lab, client, read)
        final = check_unit_cost(confirmed, 3, 1, 2, cost, measured(8), calculated(1500))
        assert final["cost"] == provisional["cost"]
        request = save(read["scope"])
        request["draft"]["after"] = confirmed["sources"][1]["evidence"]["source"]
        receipt = result(lab.post("work", request))
        original, = read_both(lab, client, read)["drafts"]
        assert original["artifact_id"] == receipt["artifact_id"]
        assert original["revision"] == receipt["revision"] == 1
        assert original["draft"] == request["draft"] and original["unit_cost"] == final
        assert original["cited_sources"] == [source["evidence"] for source in confirmed["sources"]]

    for other in ("sales", "acquisition"):
        assert advance_example(parent, other) is True
        assert advance_example(parent, other) is False
        with visit(parent, other, previous_tokens) as (lab, client, read):
            current = read_both(lab, client, read)
            assert "unit_cost" not in current and current["drafts"] == []

    with visit(parent, purpose, previous_tokens) as (lab, client, read):
        reopened = read_both(lab, client, read)
        assert reopened["unit_cost"] == final and reopened["drafts"] == [original]
        assert advance_example(parent, purpose) is True
        corrected = read_both(lab, client, read)
        latest = check_unit_cost(corrected, 4, 1, 3, cost, measured(5), calculated(2400))
        assert latest["cost"] == final["cost"] and corrected["drafts"] == [original]
        assert advance_example(parent, purpose) is False
        assert result(lab.post("work", request)) == receipt
        assert read_both(lab, client, read) == corrected
        revoke_report(lab, client, read, request, corrected)

    with select_work(parent, purpose).http() as lab, \
            McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        check_denied(lab, client, read, request, corrected, 824)
    assert parent.sql("SELECT count(*) FROM strait.draft_receipts") == "1"
    assert parent.sql("SELECT count(*) FROM strait.work_runs WHERE purpose='client_operations'") == "4"
    assert parent.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
    print("PASS: 単価の暫定・確定・訂正を HTTP と MCP で照合し、業務の切替後も保存版と撤回を維持")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        exercise(instance)
    with laboratory(sys.argv[1]) as instance:
        exercise_unit_cost(instance)
