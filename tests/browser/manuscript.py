"""架空の集客原稿を実 HTTP で保存し、375 px の Chromium で出力を照合する。"""
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from publications import assert_revisions, expect, read_work
from folio import configure, correct, save
from lab import fixture, laboratory, uid


DENIED = {"status": "error", "code": "denied"}
ARTICLE_BODY = """保存した初稿です。

# 本文中の見出し行
``````
~~~~~~~
<strong data-fixture="plain-text">HTML も架空の文字列です</strong>
![架空の画像](urn:strait-fixture:image)

空行の後も初稿の本文です。"""
UNSAVED = "保存していない架空の編集内容"


def save_version(lab, scope, draft, request_id, previous=None):
    request = save(scope)
    target = {"mode": "revise", **previous} if previous else {"mode": "create"}
    response = lab.post("work", {**request, "draft": draft, "request_id": uid(request_id), "target": target})
    assert response["status"] == "ok"
    return {key: response["result"][key] for key in ("artifact_id", "revision")}


def saved_versions(lab, scope):
    article = {**fixture("acquisition/article"), "body": ARTICLE_BODY}
    original = save_version(lab, scope, article, 500)
    baseline = read_work(lab, scope)["drafts"][0]
    references = {"original": original}
    for request_id, kind in enumerate(("social", "site"), start=501):
        draft = {**fixture("acquisition/" + kind), "article": original}
        references[kind] = save_version(lab, scope, draft, request_id)
    correct(lab, scope)
    revised = {**article, "headline": "架空の記事の改訂見出し", "body": "保存した改訂後の本文\r\n\r\n続き\r別の行\n末尾  \n",
               "source_versions": [{**article["source_versions"][0], "revision": 2}, *article["source_versions"]]}
    references["revised"] = save_version(lab, scope, revised, 503, original)
    work = read_work(lab, scope)
    versions = {}
    for name, ref in references.items():
        versions[name], = [item for item in work["drafts"] if all(item[key] == value for key, value in ref.items())]
    assert versions["original"] == baseline
    assert versions["revised"]["revision"] == 2
    assert versions["revised"]["draft"] == revised
    assert [item["source"]["revision"] for item in versions["revised"]["cited_sources"]] == [2, 1]
    for kind in ("social", "site"):
        assert versions[kind]["draft"]["article"] == original
        assert versions[kind]["cited_sources"] == baseline["cited_sources"]
    return work, versions


def revoke_read(lab, scope):
    # 使い捨て DB の対象の Web 閲覧許可だけを撤回する。
    count = lab.sql("""
        WITH revoked AS (
            DELETE FROM strait.work_grants
            WHERE business_id=:'business' AND purpose=:'purpose' AND work_id=:'work'
              AND entry='web' AND operation='read_work'
            RETURNING 1
        )
        SELECT count(*) FROM revoked;
    """, "-v", "business=" + scope["business_id"], "-v", "purpose=" + scope["purpose"],
        "-v", "work=" + scope["work_id"])
    assert count == "1"
    assert lab.post("work", {"operation": "read_work", "scope": scope}) == DENIED


def exercise(lab):
    scope = configure(lab, "acquisition")
    with lab.http():
        work, versions = saved_versions(lab, scope)
        assert_revisions(lab, scope, 4)
        with Popen(["node", str(Path(__file__).with_name("manuscript.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
            try:
                expect(browser, "open", {
                    "origin": lab.url, "token": lab.token, "scope": scope, "versions": versions,
                    "objective": work["objective"], "unsaved": UNSAVED,
                })
                expect(browser, "ready-to-revoke")
                revoke_read(lab, scope)
                expect(browser, "revoked")
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
        assert_revisions(lab, scope, 4)
        for table in ("strait.implementations", "strait.outcomes", "strait_jobs.outbox",
                      "strait_lab.contact_events"):
            assert lab.sql(f"SELECT count(*) FROM {table}") == "0"
    print("PASS: 実 Chromium 375 px・隔離 DB・実 HTTP で、選択した保存版4件のプレビューと"
          "Markdown 3件、版切替と撤回後の出力0件を確認。本文コピー2件は書込窓口のみ模擬。")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as lab:
        exercise(lab)
