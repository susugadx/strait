"""架空の実績を本人の自社集客の仕事から版を指定して開く。"""

from datetime import UTC, date, datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import sys

import file_reports as db
from folio import configure
from lab import OTHER, laboratory
from sales import DENIED

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report
from strait_analysis.file_payload import encode_file_report
from strait_analysis.observations import Period, Scope

LONG_QUERY = "𠮷" * 256
OLD = f"""day,kind,detail,search_clicks
2020-01-01,total,,9
2020-01-01,detail,"架空,地域",4
2020-01-02,total,,0
2020-01-03,total,,
2020-01-03,detail,{LONG_QUERY},
"""
# 同じ内容を別の行順とゼロ埋めで再送する。
HEADER, *ROWS = OLD.splitlines()
REPLAY = "\n".join([HEADER, *reversed(ROWS)]).replace("total,,9", "total,,00000000000000000009")
CORRECTED = "Date,Clicks\n2020-01-01,6\n2020-01-02,\n"
VIEWS = "日付,表示回数\n2020-01-01,12\n2020-01-02,0\n2020-01-03,09223372036854775807\n"
UNAVAILABLE = {"status": "error", "code": "unavailable"}
INVALID = {"status": "error", "code": "invalid_input"}


def encode(csv, source, medium, revision, acquired, finality, *, end=db.END):
    report = FileReport(Scope(db.BUSINESS, "acquisition", db.WORK, "JP"), "example", medium,
                        Period(date.fromisoformat(db.START), date.fromisoformat(end)), source)

    # 取込ライブラリには架空の操作許可だけを渡す。DB は実際の発行番号を別に照合する。
    def import_only(candidate, operation):
        assert candidate == report and operation == "import"
        now = datetime.now(UTC)
        return FilePermission(report, operation, now, now + timedelta(days=1))

    data = parse_file_report(report, BytesIO(csv.encode("utf-8-sig")), revision=revision,
                             acquired_at=datetime.fromisoformat(acquired), available_at=datetime.now(UTC),
                             finality=finality, allowed=import_only)
    return encode_file_report(data)


def setup_reports(lab):
    scope = configure(lab, "acquisition")
    db.install_sources(lab)
    for medium, source, setting, inputs in [
        ("search_console", db.SEARCH, "STRAIT_FILE_SEARCH", [
            (OLD, 1, db.ACQUIRED, "provisional"), (CORRECTED, 2, db.CORRECTED, "final"),
            (REPLAY, 1, db.CORRECTED, "provisional"),
        ]),
        ("ga4", db.GA, "STRAIT_FILE_VIEWS", [(VIEWS, 1, db.ACQUIRED, "final")]),
    ]:
        writer = db.allow(lab, "import", source)
        for csv, version, acquired, finality in inputs:
            payload = encode(csv, source, medium, version, acquired, finality)
            assert db.app(lab, db.store(writer, version, payload, source=source,
                                        medium=medium, acquired=acquired)) == "t"
        lab.sql(db.revoke(writer))
        reader = db.allow(lab, "read", source)
        lab.scope[setting] = f"{source}:{reader}"
        if source == db.SEARCH:
            search_read_id = reader
    assert lab.sql("SELECT count(*) FROM strait_lab.file_report_versions") == "3"
    return scope, search_read_id


def verify(lab, request, reader, source, pinned=None):
    result = lab.post("file-report", request)
    assert result["status"] == "ok"
    content = result["result"]
    record, = json.loads(db.app(lab, db.read(reader, source=source, revision=pinned or "NULL")))
    expected = json.loads(bytes.fromhex(record[8]))
    acquired = datetime.fromisoformat(record[6]).replace(tzinfo=UTC)
    available = datetime.fromisoformat(record[7]).astimezone(UTC)
    assert content == {
        "scope": request["scope"], "operation": request["operation"], "report": expected,
        "acquired_at": acquired.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "available_at": available.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    return content["report"]


def exercise(lab):
    scope, reader = setup_reports(lab)
    request = {"operation": "read_file_report", "medium": "search_console", "scope": scope}
    old = {**request, "revision": 1}
    views = {**request, "medium": "ga4"}
    work = {"operation": "read_work", "scope": scope}
    with lab.http():
        before = lab.post("work", work)
        assert before["status"] == "ok" and "file_report" not in json.dumps(before)
        current = verify(lab, request, reader, db.SEARCH)
        assert current["revision"] == 2
        assert [row["total"]["value"] for row in current["days"]] == ["6", None]
        assert all(row["details"] == [] for row in current["days"])
        prior = verify(lab, old, reader, db.SEARCH, 1)
        assert [row["total"]["value"] for row in prior["days"]] == ["9", "0", None]
        assert prior["days"][0]["details"] == [
            {"label": "架空,地域", "cell": {"value": "4", "finality": "provisional"}},
        ]
        assert lab.post("file-report", old)["result"]["acquired_at"] == "2020-01-04T00:00:00.000000Z"
        view_reader = int(lab.scope["STRAIT_FILE_VIEWS"].split(":")[1])
        page = verify(lab, views, view_reader, db.GA)
        assert [item["total"]["value"] for item in page["days"]] == ["12", "0", str(2**63 - 1)]
        assert prior["days"][2]["details"][0]["label"] == LONG_QUERY
        assert lab.post("file-report", {**request, "revision": 999}) == UNAVAILABLE
        for change in ({"business_id": OTHER}, {"purpose": "client_operations"}, {"work_id": db.OTHER_WORK}):
            assert lab.post("file-report", {**old, "scope": {**scope, **change}}) == DENIED
        for change in ({"permission_id": reader}, {"source_id": db.SEARCH}, {"revision": None}):
            assert lab.post("file-report", {**request, **change}) == INVALID
        print("PASS: 架空CSVの訂正と旧版再送後に、Webの指定版と最新版を初回の取得時刻・保存値と照合")

        lab.sql(db.revoke(reader))
        assert lab.post("file-report", request) == UNAVAILABLE
        reader = db.allow(lab, "read")
        assert lab.post("file-report", old) == UNAVAILABLE
        assert lab.post("work", work) == before
        assert verify(lab, views, view_reader, db.GA) == page
    lab.scope["STRAIT_FILE_SEARCH"] = f"{db.SEARCH}:{reader}"
    with lab.http():
        assert verify(lab, request, reader, db.SEARCH) == current
        # DB では扱わない本文の矛盾をWebが検出し、旧版を最新として返さない。
        writer = db.allow(lab, "import")
        broken = {**current, "revision": 3, "property_id": "別の架空対象"}
        assert db.app(lab, db.store(writer, 3, json.dumps(broken).encode(), acquired=db.CORRECTED)) == "t"
        assert lab.post("file-report", request) == UNAVAILABLE
        assert verify(lab, old, reader, db.SEARCH, 1) == prior
        lab.sql(f"DELETE FROM strait.work_grants WHERE grant_id=({db.GRANT})")
        for item in (old, views, request):
            assert lab.post("file-report", item) == DENIED
        assert lab.post("work", work) == DENIED
        print("PASS: 別の仕事、許可の再発行、不一致の最新版、撤回後の過去版と全体の閲覧を区別")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with laboratory(sys.argv[1], track_commits=True) as lab:
        exercise(lab)
