"""1つの隔離 DB で、ブラウザーから3業務の保存版を開き直す。"""
import os
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from browser_steps import expect
from revisit import advance_example, prepare, select_work
from folio import save
from lab import SCOPE, laboratory, uid
from sales import DENIED, SAVE, result


PURPOSES = ("sales", "acquisition", "client_operations")
FIELDS = {
    "sales": ("proposal", "outreach"),
    "acquisition": ("theme", "rationale", "demand_hypothesis", "headline", "body", "metric"),
    "client_operations": ("body", "uncertainties", "next_steps"),
}


def example(purpose):
    scope = {**SCOPE, "purpose": purpose}
    return {**(SAVE if purpose == "sales" else save(scope)), "request_id": uid(840 + PURPOSES.index(purpose))}


def save_example(web, purpose):
    request = example(purpose)
    saved = result(web.post("work", request))
    assert saved["revision"] == 1
    draft = request["draft"]
    return {
        "artifact_id": saved["artifact_id"],
        "fields": {name: draft[name] for name in FIELDS[purpose]},
        "sources": [draft["before"], draft["after"]] if purpose == "client_operations" else draft["source_versions"],
    }


def visit(browser, web, purpose, saved, corrected):
    # ブラウザーに渡すキーでは保存済みの要求も受け付けない。
    assert web.post("work", example(purpose)) == DENIED
    expect(browser, "open", {"origin": web.url, "token": web.token, "purpose": purpose,
                             "corrected": corrected, **saved})
    expect(browser, "visited")


def exercise(lab):
    prepare(lab)
    saved = {}
    for purpose in PURPOSES:
        with select_work(lab, purpose).http() as web:
            saved[purpose] = save_example(web, purpose)
    assert len({item["artifact_id"] for item in saved.values()}) == len(PURPOSES)

    # この試験だけの隔離 DB で、再訪前に Web の書き込み許可を取り除く。
    lab.sql("""
        DELETE FROM strait_lab.record_grants;
        DELETE FROM strait_lab.action_grants;
        DELETE FROM strait.work_grants WHERE entry='web' AND operation='save_draft';
    """)
    env = {key: os.environ[key] for key in ("PATH", "STRAIT_PLAYWRIGHT", "STRAIT_CHROMIUM") if key in os.environ}
    with Popen(["node", str(Path(__file__).with_name("return_visit.mjs"))],
               env=env, stdin=PIPE, stdout=PIPE, encoding="utf-8") as browser:
        try:
            for purpose in PURPOSES:
                with select_work(lab, purpose).http() as web:
                    visit(browser, web, purpose, saved[purpose], corrected=False)

            for purpose in PURPOSES:
                assert advance_example(lab, purpose) is True
            for purpose in PURPOSES:
                with select_work(lab, purpose).http() as web:
                    visit(browser, web, purpose, saved[purpose], corrected=True)

            expect(browser, "done")
            assert browser.wait(timeout=20) == 0
        finally:
            if browser.poll() is None:
                browser.kill()
    print("PASS: 375 px の Chromium で3業務を2巡し、訂正後も各業務の保存版と引用元を開き直した")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        exercise(instance)
