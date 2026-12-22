"""会社未登録から候補を探し、営業の比較と保存時の引用を読み直す。"""
from datetime import datetime
import json
from pathlib import Path
import sys

from lab import ComparisonDenied, SCOPE, laboratory, uid
from registry import _registrations, comparison, corrected, find
from sales import DENIED, LIST, READ, SAVE, result

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
from client import McpClient


def assert_sources(lab, candidates):
    rows = json.loads(lab.sql("""
        SELECT jsonb_agg(jsonb_build_array(source_id,revision,locator,retrieved_at,content))
        FROM strait.source_revisions WHERE purpose='sales'
    """))
    assert len(rows) == len(candidates)
    actual = {(source_id, revision, locator, datetime.fromisoformat(acquired_at), excerpt)
              for source_id, revision, locator, acquired_at, excerpt in rows}
    expected = set()
    for candidate in candidates:
        evidence, = candidate["evidence"]
        source = evidence["source"]
        expected.add((source["source_id"], source["revision"], evidence["locator"],
                      datetime.fromisoformat(evidence["acquired_at"]), candidate["proposal_basis"]))
    assert actual == expected


def denied_audits(lab):
    return int(lab.sql("""
        SELECT count(*) FROM strait.access_audit
        WHERE actor_id=:'actor' AND business_id=:'business' AND work_id=:'work'
          AND purpose='sales' AND entry='web' AND operation='read_work' AND NOT allowed
    """, "-v", "actor=" + uid(26), "-v", "business=" + SCOPE["business_id"], "-v", "work=" + SCOPE["work_id"]))


def refuse_import(lab, data):
    before = denied_audits(lab)
    try:
        lab.ingest(data)
    except ComparisonDenied:
        assert denied_audits(lab) == before + 1
    else:
        raise AssertionError("撤回後の比較を拒否しなかった")


def check_history(lab):
    region, industry = "架空市", "自転車修理"
    lab.sql("INSERT INTO strait.works VALUES (:'b','sales',:'other','別の営業の仕事')",
            "-v", "b=" + SCOPE["business_id"], "-v", "other=" + uid(750))
    # 2店舗目が衝突したとき、先に挿入した1店舗目も残らない。
    for index, mode in enumerate(("same", "different", "published", "period")):
        blue, green = _registrations()
        source = green["evidence"]
        src = source["source"]["source_id"] = uid(760 + index)
        candidates = find(lab, region, industry, registrations=[blue, green])
        assert [c["candidate_id"] for c in candidates] == [blue["candidate_id"], green["candidate_id"]]
        hidden = mode in ("same", "different")
        lab.sql("""
            INSERT INTO strait.work_runs(business_id,purpose,work_id,run_id,request_id,input)
                VALUES (:'b','sales',:'w',:'run',:'req','{}');
            INSERT INTO strait.sources VALUES(:'b','sales',:'src');
            INSERT INTO strait.source_revisions(business_id,purpose,source_id,revision,locator,
                retrieved_at,usage_terms,content,published_at,period_start,period_end,time_zone)
                VALUES (:'b','sales',:'src',1,:'loc',:'got',:'terms',to_jsonb(:'text'::text),
                    CASE WHEN :'mode'='published' THEN '2026-11-01T00:00:00Z'::timestamptz END,
                    CASE WHEN :'mode'='period' THEN '2026-11-01T00:00:00Z'::timestamptz END,
                    CASE WHEN :'mode'='period' THEN '2026-12-01T00:00:00Z'::timestamptz END,
                    CASE WHEN :'mode'='period' THEN '+00:00' END);
            INSERT INTO strait.run_sources VALUES(:'b','sales',:'w',:'run',:'src',1);
        """, "-v", "b=" + SCOPE["business_id"], "-v", "w=" + (uid(750) if hidden else SCOPE["work_id"]),
            "-v", "run=" + uid(770 + index), "-v", "req=" + uid(780 + index), "-v", "src=" + src,
            "-v", "loc=" + source["locator"], "-v", "got=" + source["acquired_at"],
            "-v", "terms=" + source["usage_terms"], "-v", "mode=" + mode,
            "-v", "text=" + ("別の仕事の本文" if mode == "different" else green["excerpt"]))
        again = find(lab, region, industry, registrations=[blue, green])
        assert again == (candidates if hidden else None)
        try:
            lab.ingest(comparison(region, industry, candidates))
        except ComparisonDenied:
            pass
        else:
            raise AssertionError("既存の出典版との衝突を見逃した")
        assert lab.sql("SELECT count(*) FROM strait_lab.imports") == "0"
        assert lab.sql("SELECT count(*) FROM strait.work_candidates") == "0"
        assert lab.sql("SELECT count(*) FROM strait.source_revisions") == str(index + 1)
    print("PASS: 他の仕事の版は本文にかかわらず再利用せず、選択後の公開日時・期間の食い違いも登録0件")

    candidates = find(lab, region, industry)
    candidates[0]["checked_at"] = "2026-12-15T00:00:00Z"
    candidates[1]["unverified"] = ["別の未確認点"]
    lab.ingest(comparison(region, industry, candidates))
    for registration in _registrations():
        assert find(lab, region, industry, registrations=[registration]) is None
    print("PASS: 保存後の再検索で同じ宛先の確認日時と未確認点を照合")


def exercise(lab):
    region, industry = "架空市", "自転車修理"
    assert lab.sql("SELECT count(*) FROM strait.companies") == "0"
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "0"

    assert find(lab, region, "架空の別業種") == []
    single, = find(lab, "架空町", industry)
    candidates = find(lab, region, industry)
    assert len(candidates) == 2
    by_id = {candidate["candidate_id"]: candidate for candidate in candidates}
    blue, green = _registrations()
    assert by_id.keys() == {blue["candidate_id"], green["candidate_id"]}
    for registration in (blue, green):
        candidate = by_id[registration["candidate_id"]]
        assert candidate["name"] == registration["name"]
        assert candidate["region"] == region and candidate["industry"] == industry
        assert candidate["proposal_basis"] == registration["excerpt"]
        assert candidate["evidence"] == [registration["evidence"]]
    _, town_green = _registrations("架空町")
    assert town_green["registration_id"] == green["registration_id"]
    assert town_green["candidate_id"] != green["candidate_id"]
    assert single == {**by_id[green["candidate_id"]], "region": "架空町",
                      "candidate_id": town_green["candidate_id"]}
    assert find(lab, "架空町", industry) == [single]
    assert "所在地は架空町。対応地域は架空市" in single["proposal_basis"]
    assert "業種は自転車修理。所在地は架空市" in by_id[blue["candidate_id"]]["proposal_basis"]
    revision = {**blue["evidence"]["source"], "revision": 2}
    next_blue = {**blue, "candidate_id": uid(43), "evidence": {**blue["evidence"], "source": revision}}
    assert find(lab, region, industry, registrations=[next_blue, green]) is None
    shared = {**green, "evidence": blue["evidence"]}
    assert find(lab, region, industry, registrations=[blue, shared]) is None
    assert find(lab, region, industry, registrations=[shared, blue]) is None
    only, = find(lab, "架空町", industry, registrations=[blue, shared])
    assert only["proposal_basis"] == green["excerpt"]
    common = "架空市の青店と架空町の緑店は、架空市で自転車修理に対応。"
    pair = find(lab, region, industry, registrations=[{**item, "excerpt": common} for item in (blue, shared)])
    assert len(pair) == 2
    assert all(item["proposal_basis"] == common and item["evidence"] == [blue["evidence"]] for item in pair)
    conflicting_blue = {**blue, "candidate_id": uid(47)}
    assert find(lab, region, industry, registrations=[blue, conflicting_blue, green]) is None
    assert find(lab, region, industry, registrations=[conflicting_blue, blue, green]) is None
    unapproved = {**blue, "evidence": {**blue["evidence"],
                                     "locator": "https://blue.example.invalid/unapproved"}}
    assert find(lab, region, industry, registrations=[unapproved, green]) is None
    data = comparison(region, industry, candidates)
    for stamp in ("0001-01-01T00:01:00+01:00", "9999-12-31T23:30:00-01:00"):
        evidence = {**blue["evidence"], "acquired_at": stamp}
        outside = {**blue, "evidence": evidence}
        assert find(lab, region, industry, registrations=[outside, green]) is None
        for override in ({"checked_at": stamp}, {"evidence": [evidence]}):
            first = {**by_id[blue["candidate_id"]], **override}
            lab.ingest(comparison(region, industry, [first, by_id[green["candidate_id"]]]), "invalid fixture")
    for stamp in ("0001-01-01T01:00:00+01:00", "9999-12-31T22:59:59.999999-01:00"):
        valid = {**blue, "evidence": {**blue["evidence"], "acquired_at": stamp}}
        assert len(find(lab, region, industry, registrations=[valid, green])) == 2
    for field, value in (("published_at", "2026-10-01T00:00:00Z"), ("period", data["input"]["period"])):
        unsupported = {**blue, "evidence": {**blue["evidence"], field: value}}
        assert find(lab, region, industry, registrations=[unsupported, green]) is None
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "0"
    print("PASS: 会社未登録から探索し、0件・1件・2件、比較ごとの宛先と名簿抜粋、割当衝突と未許可資料の拒否を確認")

    lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work'")
    refuse_import(lab, data)
    assert lab.sql("SELECT count(*) FROM strait_lab.imports") == "0"
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "0"
    lab.sql("""
        INSERT INTO strait.work_grants VALUES (:'actor',:'business','sales',:'work','web','read_work')
    """, "-v", "actor=" + uid(26), "-v", "business=" + SCOPE["business_id"], "-v", "work=" + SCOPE["work_id"])
    assert find(lab, region, industry) == candidates
    lab.ingest(data)
    print("PASS: 選択後の撤回で比較の登録なし、拒否監査1件。再許可後の探索と比較は成功")
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "1"
    assert_sources(lab, candidates)
    assert len(find(lab, region, industry, registrations=[next_blue, green])) == 2
    changed_text = {**blue, "candidate_id": uid(43), "excerpt": "同じ出典版で一致しない本文"}
    assert find(lab, region, industry, registrations=[changed_text, green]) is None
    changed_name = {**blue, "name": "同じ宛先IDで異なる名前"}
    assert find(lab, region, industry, registrations=[changed_name, green]) is None
    print("PASS: 前版のない訂正と既存の本文・宛先の不一致を提示前に拒否し、前版の登録後は訂正可能")
    with McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        with lab.http():
            web = lab.post("work", READ)
            assert client.read_work(SCOPE) == web
            before = result(web)
            assert before["target"] == data["input"]["target"]
            assert before["period"] == data["input"]["period"]
            assert before["drafts"] == []
            compared = before["candidates"]
            assert compared == sorted(candidates, key=lambda candidate: candidate["candidate_id"])
            recipient = by_id[SAVE["draft"]["candidate_id"]]
            save = {**SAVE, "draft": {**SAVE["draft"], "source_versions": [
                evidence["source"] for evidence in recipient["evidence"]
            ]}}

            assert lab.post("work", SAVE) == DENIED
            saved = result(lab.post("work", save))
            assert saved["revision"] == 1
            web = lab.post("work", READ)
            assert client.read_work(SCOPE) == web
            original, = result(web)["drafts"]
            assert original["artifact_id"] == saved["artifact_id"]
            assert original["draft"] == save["draft"]
            assert original["cited_sources"] == recipient["evidence"]
            assert result(lab.post("contact", LIST)) == {"events": []}
        print("PASS: 確認した2件をHTTPと専用MCPから比較し、提案と初回連絡文を保存")

        correction = corrected(lab, candidates)
        assert {candidate["candidate_id"] for candidate in correction["candidates"]} == {uid(43), uid(44)}
        assert corrected(lab, candidates) == correction
        lab.ingest(correction)
        assert_sources(lab, candidates + correction["candidates"])
        with lab.http():
            web = lab.post("work", READ)
            assert client.read_work(SCOPE) == web
            after = result(web)
            current, same_name, previous = after["candidates"]
            assert [current, same_name] == correction["candidates"]
            assert current["name"] == same_name["name"] == recipient["name"]
            assert current["candidate_id"] != same_name["candidate_id"]
            assert "旧称・架空の緑店" in same_name["proposal_basis"]
            prior_citation, = original["cited_sources"]
            revised_citation, = current["evidence"]
            assert revised_citation["source"] == {**prior_citation["source"], "revision": 2}
            assert revised_citation["locator"] == prior_citation["locator"]
            assert revised_citation["acquired_at"] != prior_citation["acquired_at"]
            assert current["proposal_basis"] != recipient["proposal_basis"]
            assert previous == {**recipient, "in_comparison": False}
            assert after["drafts"] == [original]
            assert result(lab.post("contact", LIST)) == {"events": []}
            print("PASS: 訂正と同名化の後も両入口で保存時の引用と宛先を確認")

            assert find(lab, region, industry) == candidates
            lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work'")
            before_denial = denied_audits(lab)
            assert find(lab, region, industry) is None
            assert denied_audits(lab) == before_denial + 1
            refuse_import(lab, correction)
            assert lab.post("work", READ) == lab.post("work", save) == DENIED
            assert client.read_work(SCOPE) == web
            lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp' AND operation='read_work'")
            assert client.read_work(SCOPE) == DENIED
            print("PASS: 許可を分けて撤回し、同じ専用MCP接続でも撤回後の候補と引用は0件")

    assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
    assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 撤回後は探索とHTTP読取・保存を拒否、接触記録とジョブの受付は0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    if len(sys.argv) != 2:
        raise SystemExit("使い方: python3 -B tests/local/discover.py <バイナリのディレクトリ>")
    with laboratory(sys.argv[1], seed_sales=False) as instance:
        exercise(instance)
    with laboratory(sys.argv[1], seed_sales=False) as instance:
        check_history(instance)
