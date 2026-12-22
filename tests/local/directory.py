"""地域・業種で架空の本支店を比較し、提案を保存して訂正前の引用を読み直す。"""
import json
from subprocess import PIPE, run
import sys

from discover import McpClient, assert_sources, denied_audits, refuse_import
from lab import SCOPE, laboratory, uid
from registry import _registrations, comparison, find
from sales import DENIED, LIST, READ, SAVE, result


REGION, INDUSTRY = "架空市", "自転車修理"


def inspect(lab, registrations, *, region=REGION, industry=INDUSTRY):
    request = {"target": {"region": region, "industry": industry}, "registrations": registrations}
    response = run([lab.path / "strait-local", "--inspect-sales"],
                   env={**lab.scope, "STRAIT_WEB_ACTOR": uid(26)},
                   input=json.dumps(request), encoding="utf-8", stdout=PIPE, stderr=PIPE,
                   timeout=15)
    if response.returncode != 0:
        assert response.stdout == "", "拒否された探索が標準出力を返しました"
        return None
    entries = json.loads(response.stdout)
    assert isinstance(entries, list), "探索の応答が配列ではありません"
    return entries


def check_observations(lab, head, branch, by_registration, candidates):
    # サイトの確認結果は営業候補の名簿版を変えない。
    site = branch["sites"][0]
    observation = {
        "registration_id": branch["registration_id"],
        "registration_source": branch["evidence"]["source"],
        "site_id": site["site_id"],
        "retrieval": "retrieved",
        "reported_registration_id": branch["registration_id"],
        "evidence": {**branch["evidence"], "source": {"source_id": uid(815), "revision": 1},
                     "locator": site["url"], "acquired_at": "2026-12-16T01:00:00Z"},
    }

    def with_observations(records):
        return [head, {**branch, "sites": [{**site, "observations": records}]}]

    for retrieval, reported, identity in (
        ("retrieved", branch["registration_id"], "official"),
        ("retrieved", head["registration_id"], "conflict"),
        ("retrieved", None, "unconfirmed"),
        *((status, None, "unconfirmed") for status in
          ("denied", "rate_limited", "unavailable", "unexpected_content")),
    ):
        record = {**observation, "retrieval": retrieval, "reported_registration_id": reported}
        observed = with_observations([record, record])
        actual = inspect(lab, observed)
        assert actual is not None and len(actual) == 2
        actual_by_registration = {entry["registration_id"]: entry for entry in actual}
        assert actual_by_registration[head["registration_id"]] == by_registration[head["registration_id"]]
        summary = {key: record[key] for key in ("retrieval", "reported_registration_id", "evidence")}
        assert actual_by_registration[branch["registration_id"]] == {
            **by_registration[branch["registration_id"]],
            "sites": [{**site, "identity": identity, "observations": [summary]}],
        }
        assert find(lab, REGION, INDUSTRY, registrations=observed) == candidates

    same_batch = {**observation, "evidence": {
        **observation["evidence"], "acquired_at": branch["evidence"]["acquired_at"],
    }}
    assert find(lab, REGION, INDUSTRY, registrations=with_observations([same_batch])) == candidates

    for invalid in (
        {**observation, "registration_id": head["registration_id"]},
        {**observation, "registration_source": head["evidence"]["source"]},
        {**observation, "registration_source": {**branch["evidence"]["source"], "revision": 2}},
        {**observation, "site_id": head["sites"][0]["site_id"]},
        {**observation, "retrieval": "denied"},
        {**observation, "evidence": {**observation["evidence"], "locator": head["sites"][0]["url"]}},
        {**observation, "evidence": {**observation["evidence"], "acquired_at": "2026-12-16T00:19:59Z"}},
        {**observation, "evidence": {**observation["evidence"], "source": branch["evidence"]["source"]}},
        {**observation, "evidence": {**observation["evidence"], "usage_terms": "架空の別許諾"}},
    ):
        assert inspect(lab, with_observations([invalid])) is None
        assert find(lab, REGION, INDUSTRY, registrations=with_observations([invalid])) is None

    conflicting = {**observation, "reported_registration_id": head["registration_id"]}
    assert inspect(lab, with_observations([observation, conflicting])) is None
    assert find(lab, REGION, INDUSTRY,
                registrations=with_observations([observation, conflicting])) is None

    return observation


def exercise(lab):
    assert lab.sql("SELECT count(*) FROM strait.companies") == "0"
    head, branch = _registrations()
    company = {"company_id": uid(810), "company_name": "架空の青社"}
    head.update(company, establishment="head_office",
                excerpt="架空の青店本店。架空市で自転車を修理する。",
                sites=[{"site_id": uid(811), "url": "https://blue.example.invalid/registry"}])
    branch.update(company, name=head["name"], establishment="branch",
                  head_office_id=head["registration_id"],
                  excerpt="架空の青店支店。架空町に所在し架空市で出張修理に対応する。",
                  sites=[{"site_id": uid(812), "url": "https://blue.example.invalid/contact"}])
    registrations = [head, branch]

    entries = inspect(lab, registrations)
    assert entries is not None and len(entries) == 2
    by_registration = {entry["registration_id"]: entry for entry in entries}
    assert set(by_registration) == {head["registration_id"], branch["registration_id"]}
    for row in registrations:
        entry = by_registration[row["registration_id"]]
        candidate = entry["comparison"]
        assert entry == {
            **company,
            "comparison": candidate,
            "registration_id": row["registration_id"],
            "region_match": "location" if row is head else "service_region",
            "establishment": row["establishment"],
            "head_office_id": row.get("head_office_id"),
            "sites": [{**site, "identity": "unconfirmed"} for site in row["sites"]],
        }
        assert candidate["candidate_id"] == row["candidate_id"]
        assert candidate["name"] == head["name"]
        assert (candidate["region"], candidate["industry"]) == (REGION, INDUSTRY)
        assert candidate["proposal_basis"] == row["excerpt"]
        assert candidate["evidence"] == [row["evidence"]]
    candidates = [entry["comparison"] for entry in entries]
    assert candidates == find(lab, REGION, INDUSTRY, registrations=registrations)

    observation = check_observations(lab, head, branch, by_registration, candidates)

    assert inspect(lab, registrations, industry="架空の別業種") == []
    in_town, = inspect(lab, registrations, region="架空町")
    branch_entry = by_registration[branch["registration_id"]]
    assert in_town == {**branch_entry, "region_match": "location",
                       "comparison": {**branch_entry["comparison"], "region": "架空町"}}
    both, = inspect(lab, [{**head, "service_regions": [REGION]}])
    assert both == {**by_registration[head["registration_id"]], "region_match": "both"}

    independent, _ = _registrations()
    missing_url, = inspect(lab, [independent])
    assert missing_url == {
        "comparison": missing_url["comparison"], "registration_id": independent["registration_id"],
        "company_id": None, "company_name": None, "establishment": "independent",
        "region_match": "location",
        "head_office_id": None, "sites": [],
    }
    assert inspect(lab, [{**independent, "sites": []}]) == [missing_url]

    unlisted_site = {**branch, "sites": [{**branch["sites"][0], "url": "https://blue.example.invalid/unlisted"}]}
    for invalid_branch in (unlisted_site, {**branch, "company_id": uid(813)}):
        assert inspect(lab, [head, invalid_branch]) is None
        assert find(lab, REGION, INDUSTRY, registrations=[head, invalid_branch]) is None
    assert lab.sql("SELECT count(*) FROM strait.companies") == "0"
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "0"
    print("PASS: 地域と業種、同名本支店、共有ホストの別サイト、URL未登録と拒否を確認")

    lab.ingest(comparison(REGION, INDUSTRY, candidates))
    recipient = by_registration[branch["registration_id"]]["comparison"]
    save = {**SAVE, "draft": {
        **SAVE["draft"], "candidate_id": recipient["candidate_id"],
        "proposal": "架空の青店支店へ、出張修理の予約案内の見直しを提案する。",
        "source_versions": [branch["evidence"]["source"]],
    }}
    with McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        with lab.http():
            initial = result(lab.post("work", READ))
            assert initial["candidates"] == sorted(candidates, key=lambda item: item["candidate_id"])
            assert initial["drafts"] == []
            saved = result(lab.post("work", save))
            assert saved["revision"] == 1
            web = lab.post("work", READ)
            assert client.read_work(SCOPE) == web
            original, = result(web)["drafts"]
            assert original["artifact_id"] == saved["artifact_id"]
            assert original["draft"] == save["draft"]
            assert original["cited_sources"] == [branch["evidence"]]

        revised = {
            **branch, "candidate_id": uid(44),
            "sites": [{"site_id": uid(814), "url": "https://green.example.invalid/contact"}],
            "excerpt": "架空の青店支店。架空市への出張予約は事前申込が必要。",
            "evidence": {**branch["evidence"], "acquired_at": "2026-12-17T00:20:00Z",
                         "source": {**branch["evidence"]["source"], "revision": 2}},
        }
        old_version_record = {**observation, "evidence": {
            **observation["evidence"], "acquired_at": "2026-12-17T01:00:00Z",
        }}
        stale_observation = {**revised, "sites": [{**branch["sites"][0], "observations": [old_version_record]}]}
        assert inspect(lab, [head, stale_observation]) is None
        assert find(lab, REGION, INDUSTRY, registrations=[head, stale_observation]) is None
        revised_head = {**head, "candidate_id": uid(43)}
        revised_entries = inspect(lab, [revised_head, revised])
        assert revised_entries is not None and len(revised_entries) == 2
        updated_branch = next(entry for entry in revised_entries
                              if entry["registration_id"] == branch["registration_id"])
        assert updated_branch["company_id"] == company["company_id"]
        assert updated_branch["head_office_id"] == head["registration_id"]
        assert updated_branch["sites"] == [{**revised["sites"][0], "identity": "unconfirmed"}]
        updated_recipient = updated_branch["comparison"]
        assert updated_recipient["candidate_id"] == revised["candidate_id"]
        assert updated_recipient["proposal_basis"] == revised["excerpt"]
        assert updated_recipient["evidence"] == [revised["evidence"]]
        revised_candidates = [entry["comparison"] for entry in revised_entries]
        correction = comparison(REGION, INDUSTRY, revised_candidates)
        correction.update(run_id=uid(41), recorded_at="2026-12-17T02:00:00Z")
        correction["input"]["request_id"] = uid(42)
        lab.ingest(correction)
        assert_sources(lab, candidates + [updated_recipient])

        with lab.http():
            web = lab.post("work", READ)
            assert client.read_work(SCOPE) == web
            after = result(web)
            assert after["drafts"] == [original]
            assert [item for item in after["candidates"] if item["in_comparison"]] == sorted(
                revised_candidates, key=lambda item: item["candidate_id"],
            )
            assert [item for item in after["candidates"] if not item["in_comparison"]] == [
                {**recipient, "in_comparison": False},
            ]
            assert result(lab.post("contact", LIST)) == {"events": []}
            print("PASS: HTTP と専用MCPで訂正後の比較と保存時の支店・名簿版を確認")

            lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work'")
            before = denied_audits(lab)
            assert inspect(lab, [revised_head, revised]) is None
            assert find(lab, REGION, INDUSTRY, registrations=[revised_head, revised]) is None
            assert denied_audits(lab) == before + 2
            refuse_import(lab, correction)
            assert lab.post("work", READ) == lab.post("work", save) == DENIED
            assert client.read_work(SCOPE) == web
            lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp' AND operation='read_work'")
            assert client.read_work(SCOPE) == DENIED

    assert lab.sql("SELECT count(*) FROM strait_lab.imports") == "2"
    assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
    assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 閲覧撤回後の探索・再読・再保存を拒否し、接触記録と実行依頼は0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    if len(sys.argv) != 2:
        raise SystemExit("使い方: python3 -B tests/local/directory.py <バイナリのディレクトリ>")
    with laboratory(sys.argv[1], seed_sales=False) as instance:
        exercise(instance)
