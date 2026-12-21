"""顧客報告の CSV・PNG を隔離した Web と専用 MCP で照合する。"""
import csv
import os
import time
from unittest.mock import patch
from io import StringIO
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from publications import McpClient, assert_revisions, expect, read_work
from folio import _load, configure, correct, save
from lab import OTHER, fixture, laboratory, uid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
from access_concurrency import connection


CELLS = ("before.events", "before.receptions", "after.events", "after.receptions")
PARTIAL = ("before.events", "after.receptions")
RECEPTION = ("after.receptions",)
CSV_HEADER = (
    "事業ID", "目的", "仕事ID", "報告ID", "報告版", "対象ID", "時期", "指標", "指標定義",
    "開始日時（以上）", "終了日時（未満）", "UTCオフセット", "出典ID", "出典版", "所在", "取得日時",
    "公開日時", "利用条件", "単位", "状態", "値",
)
DENIED = {"status": "error", "code": "denied"}


def csv_and_rows(work, draft, cells):
    """MCP の保存時の引用を正本とし、CSV は標準ライブラリで組み立てる。"""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CSV_HEADER)
    scope = work["scope"]
    shown = []
    for cell in cells:
        phase, metric = cell.split(".")
        index = ("before", "after").index(phase)
        observation = draft["cited_content"][index]
        evidence = draft["cited_sources"][index]
        period = observation["period"]
        count = observation[metric]
        value = count.get("value", "")
        events = metric == "events"
        writer.writerow((
            scope["business_id"], scope["purpose"], scope["work_id"], draft["artifact_id"],
            draft["revision"], observation["subject_id"], ("前期", "後期")[index],
            "イベント" if events else "実受付",
            observation["event_definition" if events else "reception_definition"],
            period["start_at"], period["end_at"], "UTC" + period["time_zone"],
            evidence["source"]["source_id"], evidence["source"]["revision"], evidence["locator"],
            evidence["acquired_at"], evidence["published_at"], evidence["usage_terms"],
            observation["unit"], count["state"], value,
        ))
        shown.append({"cell": cell, "text": f"{value} 件" if value else "未取得"})
    return {"csv": output.getvalue(), "rows": shown}


def save_report(lab, scope, previous=None):
    request = save(scope)
    if previous:
        request.update(request_id=uid(504), target={"mode": "revise", **previous})
        request["draft"]["after"]["revision"] = 2
        request["draft"]["body"] = "比較ファイルに含めない架空の改訂本文"
    response = lab.post("work", request)
    assert response["status"] == "ok"
    return response["result"]


def seed_other(lab, scope):
    # 同じ仕事IDと目的に別事業の報告がある場合を用意する。
    other = {**scope, "business_id": OTHER}
    after = fixture("report/after")
    after["receptions"]["value"] = "987654321"
    _load(lab, other, 1, after)
    lab.scope["STRAIT_BUSINESS_ID"] = OTHER
    try:
        with lab.http():
            save_report(lab, other)
            assert_revisions(lab, other, 1)
    finally:
        lab.scope["STRAIT_BUSINESS_ID"] = scope["business_id"]
    lab.sql("UPDATE strait.work_grants SET actor_id=:'other_actor' "
            "WHERE business_id=:'other' AND purpose='client_operations';",
            "-v", "other_actor=" + uid(901), "-v", "other=" + OTHER)
    return other


def read_saved(lab, client, scope, versions):
    response = client.read_work(scope)
    assert response["status"] == "ok"
    work = response["result"]
    assert work == read_work(lab, scope)
    assert work["scope"] == scope
    assert {item["revision"] for item in work["drafts"]} == set(versions)
    assert len(work["drafts"]) == len(versions)
    by_revision = {draft["revision"]: draft for draft in work["drafts"]}
    for revision, reception in versions.items():
        draft = by_revision[revision]
        assert draft["cited_content"][1]["receptions"] == reception
        assert draft["cited_sources"][1]["source"]["revision"] == revision
    return work, by_revision


def blocked_by(holder):
    """時刻の前後だけで判断せず、この接続を待つ相手の PID を確認する。"""
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        holder.send("SELECT coalesce((SELECT DISTINCT pid FROM pg_locks "
                    f"WHERE NOT granted AND {holder.pid} = ANY(pg_blocking_pids(pid))),0)")
        pid = int(holder.receive())
        if pid:
            return pid
        time.sleep(0.02)
    raise RuntimeError("読取と撤回の競合を確認できませんでした")


def race(lab, browser, scope, read_first):
    # 使い捨て DB の対象の Web・MCP 閲覧許可だけを特定する。
    ids = lab.sql("SELECT grant_id FROM strait.work_grants WHERE business_id=:'business' "
                  "AND purpose=:'purpose' AND work_id=:'work' AND operation='read_work';",
                  "-v", "business=" + scope["business_id"], "-v", "purpose=" + scope["purpose"],
                  "-v", "work=" + scope["work_id"]).splitlines()
    assert len(ids) == 2
    remove = f"WITH d AS (DELETE FROM strait.work_grants WHERE grant_id IN ({int(ids[0])},{int(ids[1])}) RETURNING 1) SELECT count(*) FROM d"
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as owner, connection() as gate:
        if read_first:
            # 閲覧の認可後、明細の取得直前で待たせる。撤回は同じ読取を待つ。
            gate.expect("BEGIN; LOCK strait.work_runs IN ACCESS EXCLUSIVE MODE; SELECT 1", "1")
            expect(browser, "saving")
            reader = blocked_by(gate)
            owner.send(remove)
            deadline = time.monotonic() + 4
            while True:
                gate.send(f"SELECT {reader} = ANY(pg_blocking_pids({owner.pid}))")
                if gate.receive() == "t":
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("撤回が保存用の読取を待ちませんでした")
                time.sleep(0.02)
            gate.expect("COMMIT; SELECT 1", "1")
            assert owner.receive() == "2"
            expect(browser, "corrected-exported")
            expect(browser, "revoked")
        else:
            # 最初の保存は許可済み。次の保存は未確定の撤回を待ってから拒否される。
            expect(browser, "saving")
            expect(browser, "corrected-exported")
            owner.expect("BEGIN; " + remove, "2")
            expect(browser, "revoked")
            blocked_by(owner)
            owner.expect("COMMIT; SELECT 1", "1")


def exercise(lab, original_fixture, corrected_fixture, full_selection):
    scope = configure(lab, "client_operations", original_fixture)
    other = seed_other(lab, scope) if full_selection else None
    original_count = fixture("report/" + original_fixture)["receptions"]
    revised_count = fixture("report/" + corrected_fixture)["receptions"]
    with lab.http(), McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
        client.initialize()
        if other:
            request = {"operation": "read_work", "scope": other}
            assert lab.post("work", request) == client.read_work(other) == DENIED
        first = save_report(lab, scope)
        work, versions = read_saved(lab, client, scope, {1: original_count})
        first_snapshot = versions[1]
        selected = PARTIAL if full_selection else RECEPTION
        with Popen(["node", str(Path(__file__).with_name("exports.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
            try:
                expect(browser, "open", {
                    "origin": lab.url, "token": lab.token, "artifact": first["artifact_id"],
                    "all": csv_and_rows(work, first_snapshot, CELLS) if full_selection else None,
                    "selected": csv_and_rows(work, first_snapshot, selected),
                })
                expect(browser, "original-exported")
                assert_revisions(lab, scope, 1)

                correct(lab, scope, corrected_fixture)
                revised = save_report(lab, scope, {
                    "artifact_id": first["artifact_id"], "revision": first["revision"],
                })
                assert revised["artifact_id"] == first["artifact_id"] and revised["revision"] == 2
                work, versions = read_saved(lab, client, scope, {1: original_count, 2: revised_count})
                assert versions[1] == first_snapshot
                expect(browser, "corrected", {
                    "original": csv_and_rows(work, versions[1], selected),
                    "revised": csv_and_rows(work, versions[2], selected),
                })
                expect(browser, "ready")
                assert_revisions(lab, scope, 2)
                race(lab, browser, scope, full_selection)
                assert client.read_work(scope) == DENIED
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
        assert_revisions(lab, scope, 2)
        if other:
            assert_revisions(lab, other, 1)
        for table in ("strait.decisions", "strait.implementations", "strait.outcomes",
                      "strait_jobs.outbox", "strait_lab.contact_events"):
            assert lab.sql(f"SELECT count(*) FROM {table}") == "0"
    print("PASS: 読取が先で撤回は待機" if full_selection else "PASS: 撤回が先で次の読取は待機後に拒否")
    print(f"PASS: 顧客報告の {original_fixture} → {corrected_fixture}、CSV・PNG と MCP、閲覧撤回と追記なし")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for original, corrected, full in (("after", "corrected", True), ("zero", "unavailable", False)):
        with laboratory(sys.argv[1]) as lab:
            exercise(lab, original, corrected, full)
