"""隔離 DB とローカル HTTP で手動確認の再開を試し、既定の MCP で営業の読取と区別する。"""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

from lab import OTHER, SCOPE, laboratory, packet, uid
from sales import CONFLICT, DENIED

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/mcp"), str(ROOT / "db/tests")]
from access_concurrency import connection
from client import McpClient, tool_response
from smoke import check_tool_list, expect_rpc_error


BUSINESS = SCOPE["business_id"]
WORK, OTHER_WORK = uid(500), uid(501)
WEB, SECOND, MCP = uid(26), uid(502), uid(27)
OLD_RUN, NEW_RUN = uid(503), uid(504)
VIEW, OTHER_VIEW, BATCH = uid(505), uid(506), uid(507)
REGION, INDUSTRY = "架空市", "架空業種"
READ, RESEARCH = "read_work", "request_research"
TX = "BEGIN; SET LOCAL ROLE strait_app; SET LOCAL statement_timeout='10s';"


def access(operation, *, actor=WEB, business=BUSINESS, work=WORK, entry="web"):
    return f"SELECT strait.begin_access('{actor}','{business}','sales','{work}','{entry}','{operation}')"


def begin(**scope):
    return f"{TX} {access(READ, **scope)}; {access(RESEARCH, **scope)}"


def query(lab, sql, **scope):
    first, second, *results = lab.sql(f"{begin(**scope)}; {sql}; COMMIT;").splitlines()
    assert (first, second) == ("t", "t"), (scope, first, second)
    return results


def save(view=VIEW, region=REGION, industry=INDUSTRY):
    return f"SELECT strait_lab.save_selection('{view}','{region}','{industry}')"


def rows(read):
    return f"""
        SELECT coalesce(jsonb_agg(jsonb_build_array(candidate_id,run_id,source_id,source_revision)
                                  ORDER BY candidate_id),'[]')
        FROM strait_lab.{read}
    """


def members(view=VIEW):
    return rows(f"selection_members('{view}')")


def pending(batch=BATCH):
    return rows(f"pending_selection('{batch}')")


def freeze(ids, *, view=VIEW, batch=BATCH):
    group = "NULL" if ids is None else "ARRAY[" + ",".join(f"'{c}'" if c else "NULL" for c in ids) + "]"
    return f"SELECT strait_lab.freeze_selection('{view}','{batch}',{group}::uuid[])"


def finish(candidate, batch=BATCH):
    return f"SELECT strait_lab.finish_selection('{batch}','{candidate}')"


def work_grant(lab, operation, *, actor=WEB, business=BUSINESS, work=WORK, entry="web", revoke=False):
    sql = f"""
        DELETE FROM strait.work_grants WHERE (actor_id,business_id,purpose,work_id,entry,operation)
            = ('{actor}','{business}','sales','{work}','{entry}','{operation}')
    """ if revoke else f"""
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation)
        VALUES ('{actor}','{business}','sales','{work}','{entry}','{operation}')
    """
    return int(lab.sql(sql + " RETURNING grant_id;"))


def source_grant(lab, source, revision, *, work=WORK, revoke=False):
    sql = """
        DELETE FROM strait_lab.selection_grants WHERE (actor_id,business_id,work_id,source_id,source_revision)
            = (:'web',:'business',:'work',:'source',:'rev')
    """ if revoke else """
        INSERT INTO strait_lab.selection_grants(actor_id,business_id,work_id,source_id,source_revision)
        VALUES (:'web',:'business',:'work',:'source',:'rev')
    """
    return int(lab.sql(sql + " RETURNING grant_id;", "-v", "web=" + WEB, "-v", "business=" + BUSINESS,
                       "-v", "work=" + work, "-v", "source=" + source, "-v", "rev=" + str(revision)))


def candidate(number, evidence, *, name=None, region=REGION, industry=INDUSTRY, allow=True):
    return {"candidate_id": uid(number), "display_name": name or f"架空候補{number}",
            "region": region, "industry": industry,
            "sources": [{"source_id": uid(source), "revision": revision, "allowed": allow}
                        for source, revision in evidence]}


def insert_comparison(lab, candidates, run, at, *, business=BUSINESS, work=WORK):
    # 既存の二社取込はそのまま使い、この試験の仕事にだけ比較結果を用意する。
    lab.sql("""
        BEGIN;
        CREATE TEMP TABLE selected_fixture ON COMMIT DROP AS
            SELECT c.* FROM jsonb_to_recordset(:'items'::jsonb)
            AS c(candidate_id uuid,display_name text,region text,industry text,sources jsonb,
                 checked_at timestamptz,proposal_basis text,unverified text[]);
        CREATE TEMP TABLE selected_sources ON COMMIT DROP AS
            SELECT c.candidate_id, e.position, (e.source->>'source_id')::uuid AS source_id,
                   (e.source->>'revision')::integer AS revision, (e.source->>'allowed')::boolean AS allowed
            FROM selected_fixture c CROSS JOIN LATERAL jsonb_array_elements(c.sources)
                WITH ORDINALITY e(source,position);
        INSERT INTO strait.work_runs(business_id,purpose,work_id,run_id,request_id,recorded_at,input)
            VALUES (:'business','sales',:'work',:'run',:'run',:'at','{}');
        INSERT INTO strait.sources(business_id,purpose,source_id)
            SELECT DISTINCT :'business'::uuid,'sales'::strait.work_purpose,source_id FROM selected_sources
            ON CONFLICT DO NOTHING;
        INSERT INTO strait.source_revisions(business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content)
            SELECT DISTINCT :'business'::uuid,'sales'::strait.work_purpose,source_id,revision,
                'https://selection.example.invalid/' || source_id,:'at'::timestamptz,'架空資料の比較用','{}'::jsonb
            FROM selected_sources ON CONFLICT DO NOTHING;
        INSERT INTO strait.run_sources(business_id,purpose,work_id,run_id,source_id,source_revision)
            SELECT DISTINCT :'business'::uuid,'sales',:'work'::uuid,:'run'::uuid,source_id,revision
            FROM selected_sources;
        INSERT INTO strait.work_candidates(business_id,purpose,work_id,candidate_id,run_id,display_name,region,industry)
            SELECT :'business','sales',:'work',candidate_id,:'run',display_name,region,industry
            FROM selected_fixture;
        INSERT INTO strait.candidate_details(
            business_id,purpose,work_id,candidate_id,run_id,checked_at,proposal_basis,unverified,source_count)
            SELECT :'business','sales',:'work',candidate_id,:'run',coalesce(checked_at,:'at'::timestamptz),
                   coalesce(proposal_basis,'架空候補の比較'),coalesce(unverified,ARRAY[]::text[]),
                   jsonb_array_length(sources)
            FROM selected_fixture;
        INSERT INTO strait.candidate_sources(business_id,purpose,work_id,candidate_id,run_id,position,source_id,source_revision)
            SELECT :'business','sales',:'work',candidate_id,:'run',position,source_id,revision FROM selected_sources;
        COMMIT;
    """, "-v", "items=" + json.dumps(candidates, ensure_ascii=False), "-v", "business=" + business,
        "-v", "work=" + work, "-v", "run=" + run, "-v", "at=" + at)


def grant_sources(lab, candidates, *, actor=WEB, business=BUSINESS, work=WORK):
    sources = {(s["source_id"], s["revision"]) for c in candidates for s in c["sources"] if s["allowed"]}
    values = ",".join(f"('{actor}','{business}','{work}','{s}',{r})" for s, r in sorted(sources))
    lab.sql("INSERT INTO strait_lab.selection_grants(actor_id,business_id,work_id,source_id,source_revision) VALUES "
            + values)


def expected(candidates, run):
    return [[c["candidate_id"], run, c["sources"][0]["source_id"], c["sources"][0]["revision"]]
            for c in candidates]


def prepare(lab):
    lab.sql("""
        INSERT INTO strait.works(business_id,purpose,work_id,objective) VALUES
            (:'business','sales',:'work','架空候補の比較'),
            (:'business','sales',:'another','同じ地域の別仕事'),
            (:'other','sales',:'work','同じ仕事 ID の別事業');
    """, "-v", "business=" + BUSINESS, "-v", "work=" + WORK, "-v", "another=" + OTHER_WORK, "-v", "other=" + OTHER)
    for operation in (READ, RESEARCH):
        work_grant(lab, operation)
        work_grant(lab, operation, actor=SECOND)
        work_grant(lab, operation, work=OTHER_WORK)
        work_grant(lab, operation, business=OTHER)
        work_grant(lab, operation, entry="worker")
    work_grant(lab, READ, actor=MCP, entry="mcp")
    work_grant(lab, "save_draft")
    matching = [candidate(1000 + i, [(2000 + i, 1)], name="同名の架空候補" if i < 2 else None)
                for i in range(100)]
    excluded = [
        candidate(1100, [(2100, 1)], region="別の架空市"),
        candidate(1101, [(2101, 1)], industry="別の架空業種"),
        candidate(1102, [(2102, 1)], allow=False),
        candidate(1103, []),
        candidate(1104, [(2104, 1), (2105, 1)]),
    ]
    insert_comparison(lab, matching + excluded, OLD_RUN, "2026-12-20T00:00:00Z")
    foreign = [candidate(1105, [(2106, 1)])]
    insert_comparison(lab, foreign, uid(508), "2026-12-21T00:00:00Z", work=OTHER_WORK)
    other_business = [candidate(1106, [(2107, 1)])]
    insert_comparison(lab, other_business, uid(509), "2026-12-21T00:00:00Z", business=OTHER)
    return matching, excluded, foreign, other_business


def first_selection(lab, matching, excluded, foreign, other_business):
    assert query(lab, save()) == ["t"]
    assert query(lab, f"{save()}; {save(region='別の架空市')}; {save(industry='別の架空業種')}") == ["t", "f", "f"]
    listing, = query(lab, members())
    assert json.loads(listing) == expected(matching, OLD_RUN)
    selected = [c["candidate_id"] for c in matching[:3]]
    invalid = [c["candidate_id"] for c in excluded + foreign + other_business]
    for group in (None, [], [selected[0], None], [selected[0], selected[0]],
                  *([selected[0], item] for item in invalid)):
        assert query(lab, f"{freeze(group)}; {pending()}") == ["f", "[]"], group
    assert query(lab, freeze(selected)) == ["t"]
    assert query(lab, f"{save(OTHER_VIEW)}; {freeze(selected, view=OTHER_VIEW)}; {freeze(selected[:2])}; "
                 f"{freeze(selected[::-1])}") == ["t", "f", "f", "t"]
    opened, = query(lab, pending())
    assert json.loads(opened) == expected(matching[:3], OLD_RUN)
    print("PASS: 対象100件と同名の2件を ID・版で照合、混在や重複は全件拒否、3件だけ固定")
    return selected


def restricted(lab, selected, matching, foreign, other_business):
    first = selected[0]
    denied = f"{members()}; {freeze(selected)}; {pending()}; {finish(first)}"
    grant_sources(lab, matching[:3], actor=SECOND)
    for view, scope, own in ((uid(510), {"work": OTHER_WORK}, expected(foreign, uid(508))),
                             (uid(512), {"business": OTHER}, expected(other_business, uid(509))),
                             (uid(513), {"actor": SECOND}, expected(matching[:3], OLD_RUN))):
        saved, listing = query(lab, f"{save(view)}; {members(view)}", **scope)
        assert saved == "t" and json.loads(listing) == own
        assert query(lab, denied, **scope) == ["[]", "f", "[]", "f"]
    assert query(lab, denied, entry="worker") == ["[]", "f", "[]", "f"]
    for checks, decisions in (
        ([access(READ, actor=MCP, entry="mcp")], ["t"]),
        ([access(RESEARCH)], ["t"]),
        ([access(READ), access("save_draft")], ["t", "t"]),
        ([access(READ, actor=SECOND), access(RESEARCH)], ["t", "t"]),
        ([access(READ, work=OTHER_WORK), access(RESEARCH)], ["t", "t"]),
        ([access(RESEARCH), access(READ)], ["t", "t"]),
    ):
        script = "; ".join([*checks, save(uid(511)), denied])
        assert lab.sql(f"{TX} {script}; COMMIT;").splitlines() == [*decisions, "f", "[]", "f", "[]", "f"]
    assert query(lab, f"{finish(matching[3]['candidate_id'])}; {finish(first)}; {finish(first)}") == ["f", "t", "f"]
    assert json.loads(query(lab, pending())[0]) == expected(matching[1:3], OLD_RUN)
    print("PASS: 同じ仕事 ID の別事業、別仕事、別主体、別入口と操作順を検査し、正当な本人だけ1件完了")


def reopen(lab, chosen, matching):
    _, second, third = chosen
    revoked, old_source = expected(matching[1:3], OLD_RUN)
    first_grant = source_grant(lab, revoked[2], revoked[3], revoke=True)
    assert query(lab, finish(second)) == ["f"]
    assert json.loads(query(lab, pending())[0]) == [old_source]
    latest = [candidate(3000 + i, [(4000 + i, 1)] if i else [(2002, 2)]) for i in range(101)]
    insert_comparison(lab, latest, NEW_RUN, "2026-12-22T00:00:00Z")
    grant_sources(lab, latest)
    assert source_grant(lab, revoked[2], revoked[3]) != first_grant
    fresh, saved = query(lab, f"{members()}; {pending()}")
    assert json.loads(fresh) == expected(latest, NEW_RUN)
    assert json.loads(saved) == [old_source]
    assert old_source == [third, OLD_RUN, uid(2002), 1]
    assert query(lab, f"{freeze(chosen[::-1])}; {freeze([latest[0]['candidate_id']])}; "
                 f"{finish(latest[0]['candidate_id'])}; {finish(second)}") == ["t", "f", "f", "f"]
    print("PASS: 別接続で最新101件と旧版の未完了1件を照合、資料許可の再発行で旧受付は復活しない")
    return latest


def concurrent_finish(lab, candidate_id):
    # 同時に開始するだけでなく、後の接続の更新が前の取引を実際に待つことを確かめる。
    with patch.dict(os.environ, {**lab.pg, "PGDATA": str(Path(lab.pg["PGHOST"]) / "cluster")}, clear=True):
        with connection() as first, connection() as second:
            for client in (first, second):
                client.send(begin())
                assert [client.receive(), client.receive()] == ["t", "t"]
            first.expect(finish(candidate_id), "t")
            second.send(finish(candidate_id))
            first.wait_for_blocked(second)
            first.expect("COMMIT; SELECT 1", "1")
            assert second.receive() == "f"
            second.expect("COMMIT; SELECT 1", "1")
    assert query(lab, pending()) == ["[]"]
    print("PASS: 完了は別の2接続で実際に競合し、受付は1件だけ")


def concurrent_revoke(lab, latest):
    # 別の候補を1件ずつ使い、両方の順序で資料版の許諾を先に取得した取引を確かめる。
    for i, revoke_first in enumerate((True, False)):
        batch = uid(530 + i)
        candidate_id, _, source, revision = expected(latest[i:i + 1], NEW_RUN)[0]
        assert query(lab, freeze([candidate_id], batch=batch)) == ["t"]
        revoke = f"""
            DELETE FROM strait_lab.selection_grants
            WHERE (actor_id,business_id,work_id,source_id,source_revision)
                = ('{WEB}','{BUSINESS}','{WORK}','{source}',{revision}) RETURNING true
        """
        with patch.dict(os.environ, {**lab.pg, "PGDATA": str(Path(lab.pg["PGHOST"]) / "cluster")}, clear=True):
            with connection() as owner, connection() as reviewer:
                owner.expect("BEGIN; SELECT 1", "1")
                reviewer.send(begin())
                assert [reviewer.receive(), reviewer.receive()] == ["t", "t"]
                operations = [(owner, revoke), (reviewer, finish(candidate_id, batch))]
                if not revoke_first:
                    operations.reverse()
                (first, start), (second, wait) = operations
                first.expect(start, "t")
                second.send(wait)
                first.wait_for_blocked(second)
                first.expect("COMMIT; SELECT 1", "1")
                assert second.receive() == ("f" if revoke_first else "t")
                second.expect("COMMIT; SELECT 1", "1")

        finished = lab.sql(f"SELECT finished FROM strait_lab.selection_items WHERE batch_id='{batch}';")
        assert finished == ("f" if revoke_first else "t")
        source_grant(lab, source, revision)
        assert query(lab, f"{pending(batch)}; {finish(candidate_id, batch)}") == ["[]", "f"]
    print("PASS: 資料の撤回が先なら完了は拒否、完了が先なら撤回が確定を待つ。再発行後も元の受付は復活しない")


def revoke_web(lab, latest):
    candidate_id = latest[0]["candidate_id"]
    for i, operation in enumerate((READ, RESEARCH)):
        batch = uid(520 + i)
        accepted, waiting = query(lab, f"{freeze([candidate_id], batch=batch)}; {pending(batch)}")
        assert accepted == "t" and json.loads(waiting) == expected(latest[:1], NEW_RUN)
        former = work_grant(lab, operation, revoke=True)
        denied = f"{members()}; {freeze([candidate_id], batch=batch)}; {pending(batch)}; {finish(candidate_id, batch)}"
        decisions = ["f", "t"] if operation == READ else ["t", "f"]
        assert lab.sql(f"{begin()}; {denied}; COMMIT;").splitlines() == [*decisions, "[]", "f", "[]", "f"]
        assert work_grant(lab, operation) != former
        assert query(lab, f"{freeze([candidate_id], batch=batch)}; {pending(batch)}; {finish(candidate_id, batch)}"
                     ) == ["f", "[]", "f"]
        assert json.loads(query(lab, members())[0]) == expected(latest, NEW_RUN)
    print("PASS: 両方の Web 許可をそれぞれ撤回し、再発行後も元の一括受付は再開不可")


def privileges(lab):
    assert lab.sql("""
        SELECT count(*), bool_and(has_function_privilege('strait_app',p.oid,'EXECUTE')),
               count(*) FILTER (WHERE EXISTS (
                   SELECT FROM pg_catalog.aclexplode(coalesce(p.proacl,acldefault('f',p.proowner)))
                   WHERE grantee=0 AND privilege_type='EXECUTE'
               ))
        FROM pg_catalog.pg_proc p WHERE p.oid IN (
            'strait_lab.save_selection(uuid,text,text)'::regprocedure,
            'strait_lab.selection_members(uuid)'::regprocedure,
            'strait_lab.freeze_selection(uuid,uuid,uuid[])'::regprocedure,
            'strait_lab.pending_selection(uuid)'::regprocedure,
            'strait_lab.finish_selection(uuid,uuid)'::regprocedure,
            'strait_lab.selection_display(uuid,boolean)'::regprocedure
        );
    """) == "6|t|0"
    for table in ("selection_grants", "selection_views", "selection_batches", "selection_items"):
        lab.sql(f"{TX} SELECT * FROM strait_lab.{table};", "-v", "VERBOSITY=sqlstate", reject="42501")
    print("PASS: 実行ロールから専用関数6件を利用でき、PUBLIC と専用表への直接読取は拒否")


HTTP_SCOPE = {**SCOPE, "work_id": WORK}
HTTP_VIEW, HTTP_BATCH = uid(540), uid(541)
INVALID = {"status": "error", "code": "invalid_input"}
UNAVAILABLE = {"status": "error", "code": "unavailable"}


def request(operation, **fields):
    return {"operation": operation, "scope": HTTP_SCOPE, **fields}


def success(body, listing=None):
    result = {k: body[k] for k in ("operation", "scope", "view_id", "batch_id", "candidate_id") if k in body}
    if listing is not None:
        result["members"] = listing
    return {"status": "ok", "result": result}


def displayed(candidates, run):
    return [{"candidate_id": c["candidate_id"], "display_name": c["display_name"], "run_id": run,
             "source_id": c["sources"][0]["source_id"], "source_revision": c["sources"][0]["revision"]}
            for c in candidates]


def detail_reply(body, candidate, run, acquired_at, *, checked_at=None, basis="架空候補の比較", unverified=()):
    reply = success(body)
    reply["result"]["detail"] = {
        **displayed([candidate], run)[0], "checked_at": checked_at or acquired_at, "acquired_at": acquired_at,
        "proposal_basis": basis, "unverified": list(unverified),
    }
    return reply


@contextmanager
def selection_server(lab, **options):
    with patch.dict(lab.scope, {"STRAIT_WORK_ID": WORK, "STRAIT_WEB_SELECTION_DEMO": "1", **options}), lab.http():
        yield


def lose_reply(lab, body):
    # 本文を一切読まずに切断し、再送前に DB への反映を別途照合する。
    with closing(HTTPConnection("127.0.0.1", urlsplit(lab.url).port, timeout=16)) as conn:
        conn.request("POST", "/api/selection", json.dumps(body).encode(),
                     {"Content-Type": "application/json", "Authorization": "Bearer " + lab.token})
        with conn.getresponse() as reply:
            assert reply.status == 200 and reply.getheader("Content-Type").split(";")[0] == "application/json"


def http_modes(lab, save_view):
    with lab.http():
        assert lab.post("context", {}) == {"scope": SCOPE}
        assert lab.post("selection", save_view, 403) == DENIED
    with selection_server(lab, STRAIT_WEB_SELECTION_DEMO="true"):
        assert lab.post("context", {}) == {"scope": HTTP_SCOPE}
        assert lab.post("selection", save_view, 403) == DENIED
    with selection_server(lab, STRAIT_WEB_RESEARCH_DEMO="1"):
        for path in ("context", "work", "selection", "research"):
            assert lab.post(path, save_view, 403) == DENIED
    with selection_server(lab, STRAIT_PURPOSE="acquisition"):
        assert lab.post("context", {}) == DENIED
        assert lab.post("selection", save_view) == DENIED
    with selection_server(lab):
        assert lab.post("context", {}) == {"scope": HTTP_SCOPE, "selection_demo": True}
        assert lab.post("context", {"scope": HTTP_SCOPE}) == INVALID
        for path in ("work", "research", "contact", "outcome", "action", "intake", "file-report"):
            assert lab.post(path, {}, 403) == DENIED
        for headers in ({"Authorization": ""}, {"Origin": "https://other.invalid"}, {"Host": "other.invalid"},
                        {"Content-Type": "text/plain"}):
            assert lab.post("selection", save_view, 403, **headers) == DENIED
        assert lab.post("selection", json.dumps(save_view).encode().ljust(65537), 413) == INVALID
    print("PASS: HTTP の通常・専用・設定競合・目的違いと認証を検査し、他の業務操作を遮断")


def invalid_http(lab, save_view, freeze_group):
    raw = json.dumps(save_view).encode()
    for body in (
        [], {}, {**save_view, "scope": list(HTTP_SCOPE.values())}, {**save_view, "operation": "request_research"},
        {**save_view, "scope": {**HTTP_SCOPE, "entry": "web"}}, {**save_view, "actor_id": WEB},
        {**save_view, "view_id": uid(999).upper()}, {**save_view, "view_id": "00000000-0000-0000-0000-000000000000"},
        raw.replace(b'"scope": {', b'"scope": {"purpose":"sales",'),
        raw.replace(b'"region":', b'"region":"x","region":'),
        b'{"operation":"save_selection",' + raw[1:],
        *({**save_view, key: value} for key in ("region", "industry") for value in (" \t", "\0", "市" * 257, 1)),
        *({**freeze_group, "candidate_ids": ids} for ids in ([], [None], [uid(1000)] * 2,
                                                              [uid(i) for i in range(1001)])),
    ):
        assert lab.post("selection", body) == INVALID
    for key, value in (("business_id", OTHER), ("work_id", OTHER_WORK), ("purpose", "client_operations")):
        assert lab.post("selection", {**save_view, "scope": {**HTTP_SCOPE, key: value}}) == DENIED
    assert lab.sql(f"SELECT count(*) FROM strait_lab.selection_views WHERE view_id='{HTTP_VIEW}'") == "0"
    exact = {**save_view, "view_id": uid(542), "region": "市" * 256, "industry": "店" * 256}
    assert lab.post("selection", exact) == success(exact)
    print("PASS: HTTP の重複・未知項目、別範囲、形式と件数を拒否し、条件は256文字まで受理")


def first_http(lab, matching, chosen):
    save_view = request("save_selection", view_id=HTTP_VIEW, region=REGION, industry=INDUSTRY)
    listing = request("selection_members", view_id=HTTP_VIEW)
    freeze_group = request("freeze_selection", view_id=HTTP_VIEW, batch_id=HTTP_BATCH, candidate_ids=chosen)
    waiting = request("pending_selection", batch_id=HTTP_BATCH)
    complete = request("finish_selection", batch_id=HTTP_BATCH, candidate_id=chosen[0])
    current = request("selection_detail", view_id=HTTP_VIEW, candidate_id=chosen[0])
    frozen = request("pending_detail", batch_id=HTTP_BATCH, candidate_id=chosen[0])
    http_modes(lab, save_view)
    # 候補・実行・出典と版を同じにしても、他の仕事・事業の表示名は渡さない。
    for scope in ({"work": OTHER_WORK}, {"business": OTHER}):
        insert_comparison(lab, [candidate(1000, [(2000, 1)], name="別範囲の架空名")], OLD_RUN,
                          "2026-12-19T00:00:00Z", **scope)
    with selection_server(lab):
        invalid_http(lab, save_view, freeze_group)
        assert lab.post("selection", listing) == success(listing, [])
        assert lab.post("selection", current) == DENIED
        lose_reply(lab, save_view)
        assert lab.sql(f"SELECT count(*) FROM strait_lab.selection_views WHERE view_id='{HTTP_VIEW}'") == "1"
        assert lab.post("selection", save_view) == success(save_view)
        assert lab.post("selection", {**save_view, "region": REGION + " "}) == CONFLICT
        assert lab.post("selection", listing) == success(listing, displayed(matching, OLD_RUN))
        for item in matching[:2]:
            body = {**current, "candidate_id": item["candidate_id"]}
            assert lab.post("selection", body) == detail_reply(body, item, OLD_RUN, "2026-12-20T00:00:00Z")
        for excluded in range(1100, 1107):
            assert lab.post("selection", {**current, "candidate_id": uid(excluded)}) == DENIED
        assert lab.post("selection", frozen) == DENIED
        assert lab.post("selection", {**freeze_group, "candidate_ids": chosen + [uid(1102)]}) == CONFLICT
        assert lab.post("selection", waiting) == success(waiting, [])
        lose_reply(lab, freeze_group)
        assert lab.sql(f"SELECT count(*) FROM strait_lab.selection_items WHERE batch_id='{HTTP_BATCH}'") == "3"
        assert lab.post("selection", {**freeze_group, "candidate_ids": chosen[::-1]}) == success(freeze_group)
        assert lab.post("selection", {**freeze_group, "candidate_ids": chosen[:1]}) == CONFLICT
        assert lab.post("selection", waiting) == success(waiting, displayed(matching[:3], OLD_RUN))
        assert lab.post("selection", frozen) == detail_reply(frozen, matching[0], OLD_RUN, "2026-12-20T00:00:00Z")
        assert lab.post("selection", {**frozen, "candidate_id": uid(1003)}) == DENIED
        for body in (current, frozen):
            raw = json.dumps(body).encode()
            for invalid in (
                {**body, "source_revision": 1}, {**body, "run_id": OLD_RUN}, {**body, "candidate_id": None},
                {**current, **frozen, "operation": body["operation"]},
                {k: v for k, v in body.items() if k != "candidate_id"},
                raw.replace(b'"candidate_id":', b'"candidate_id":"' + chosen[1].encode() + b'","candidate_id":'),
            ):
                assert lab.post("selection", invalid) == INVALID
            assert lab.post("selection", {**body, "scope": {**HTTP_SCOPE, "business_id": OTHER}}) == DENIED
    with selection_server(lab, STRAIT_WORK_ID=OTHER_WORK):
        other = {**HTTP_SCOPE, "work_id": OTHER_WORK}
        assert lab.post("context", {}) == {"scope": other, "selection_demo": True}
        for body in (current, frozen):
            assert lab.post("selection", body) == DENIED
            assert lab.post("selection", {**body, "scope": other}) == DENIED
        for body in (save_view, listing, freeze_group, waiting, complete):
            assert lab.post("selection", body) == DENIED
            foreign = {**body, "scope": other}
            assert lab.post("selection", foreign) == (success(foreign, []) if body in (listing, waiting) else CONFLICT)
    with selection_server(lab):
        lose_reply(lab, complete)
        assert lab.post("selection", waiting) == success(waiting, displayed(matching[1:3], OLD_RUN))
        assert lab.post("selection", frozen) == DENIED
        assert lab.post("selection", current) == detail_reply(current, matching[0], OLD_RUN, "2026-12-20T00:00:00Z")
        assert lab.post("selection", complete) == CONFLICT
    print("PASS: HTTP の保存・固定・完了の応答を破棄し、再送と再照会を照合。別仕事での流用を拒否")


def reopen_http(lab, matching, latest, chosen):
    listing = request("selection_members", view_id=HTTP_VIEW)
    waiting = request("pending_selection", batch_id=HTTP_BATCH)
    freeze_group = request("freeze_selection", view_id=HTTP_VIEW, batch_id=HTTP_BATCH, candidate_ids=chosen)
    with selection_server(lab):
        assert lab.post("selection", listing) == success(listing, displayed(latest, NEW_RUN))
        assert lab.post("selection", waiting) == success(waiting, displayed(matching[2:3], OLD_RUN))
        assert lab.post("selection", freeze_group) == success(freeze_group)
        current_id = latest[0]["candidate_id"]
        current = request("selection_detail", view_id=HTTP_VIEW, candidate_id=current_id)
        frozen = request("pending_detail", batch_id=HTTP_BATCH, candidate_id=chosen[2])
        assert lab.post("selection", current) == detail_reply(current, latest[0], NEW_RUN, "2026-12-22T00:00:00Z")
        assert lab.post("selection", frozen) == detail_reply(frozen, matching[2], OLD_RUN, "2026-12-20T00:00:00Z")
        assert lab.post("selection", {**current, "candidate_id": chosen[2]}) == DENIED
        for excluded in (chosen[0], chosen[1], current_id):
            assert lab.post("selection", {**frozen, "candidate_id": excluded}) == DENIED
        assert lab.post("selection", {**freeze_group, "candidate_ids": [current_id]}) == CONFLICT
        for candidate_id in (chosen[1], current_id, chosen[2]):
            complete = request("finish_selection", batch_id=HTTP_BATCH, candidate_id=candidate_id)
            assert lab.post("selection", complete) == (success(complete) if candidate_id == chosen[2] else CONFLICT)
        assert lab.post("selection", waiting) == success(waiting, [])
        assert lab.post("selection", frozen) == DENIED
    print("PASS: HTTP 再起動後に最新101件と選択時の未完了1件を区別し、旧版だけを完了")


def revoke_http(lab, latest):
    save_view = request("save_selection", view_id=HTTP_VIEW, region=REGION, industry=INDUSTRY)
    listing = request("selection_members", view_id=HTTP_VIEW)
    candidate_id = latest[0]["candidate_id"]
    with selection_server(lab):
        for i, operation in enumerate((READ, RESEARCH)):
            batch = uid(550 + i)
            freeze_group = request("freeze_selection", view_id=HTTP_VIEW, batch_id=batch, candidate_ids=[candidate_id])
            waiting = request("pending_selection", batch_id=batch)
            complete = request("finish_selection", batch_id=batch, candidate_id=candidate_id)
            current = request("selection_detail", view_id=HTTP_VIEW, candidate_id=candidate_id)
            frozen = request("pending_detail", batch_id=batch, candidate_id=candidate_id)
            assert lab.post("selection", freeze_group) == success(freeze_group)
            assert lab.post("selection", waiting) == success(waiting, displayed(latest[:1], NEW_RUN))
            assert lab.post("selection", frozen) == detail_reply(frozen, latest[0], NEW_RUN, "2026-12-22T00:00:00Z")
            original = work_grant(lab, operation, revoke=True)
            assert lab.post("context", {}) == DENIED
            for body in (save_view, listing, freeze_group, waiting, complete, current, frozen):
                assert lab.post("selection", body) == DENIED
            assert work_grant(lab, operation) != original
            assert lab.post("selection", listing) == success(listing, displayed(latest, NEW_RUN))
            assert lab.post("selection", waiting) == success(waiting, [])
            assert lab.post("selection", current) == detail_reply(current, latest[0], NEW_RUN, "2026-12-22T00:00:00Z")
            assert lab.post("selection", frozen) == DENIED
            assert lab.post("selection", freeze_group) == CONFLICT
            assert lab.post("selection", complete) == CONFLICT
            assert lab.sql(f"SELECT finished FROM strait_lab.selection_items WHERE batch_id='{batch}'") == "f"
    print("PASS: HTTP の仕事の両許可を個別に撤回。再発行しても旧受付の再送・再開・完了は不可")


def http_limits(lab):
    # 同じ比較に別地域の候補を加える。大きな名前は DB 内で生成し引数に含めない。
    exact_view = request("selection_members", view_id=uid(561))
    exact_item = displayed([candidate(10002, [(2002, 2)])], NEW_RUN)[0]
    exact_item["display_name"] = ""
    limit = 4 * 1024 * 1024
    length = limit - len(json.dumps(success(exact_view, [exact_item]), separators=(",", ":")).encode())
    detail = request("selection_detail", view_id=uid(565), candidate_id=uid(10005))
    pair = [candidate(i, [(2002, 2)], name="架空候補") for i in (10005, 10006)]
    exact = detail_reply(detail, pair[0], NEW_RUN, "2026-12-22T00:00:00Z",
                         checked_at="2026-12-22T00:01:00Z", basis="")
    detail_length = limit - len(json.dumps(exact, ensure_ascii=False, separators=(",", ":")).encode())
    lab.sql("""
        BEGIN;
        CREATE TEMP TABLE more ON COMMIT DROP AS
            SELECT :'business'::uuid AS business_id, 'sales'::strait.work_purpose AS purpose,
                   :'work'::uuid AS work_id, :'run'::uuid AS run_id,
                   ('00000000-0000-4000-8000-' || lpad(to_hex(i),12,'0'))::uuid AS candidate_id,
                   CASE i WHEN 10002 THEN repeat('a',:length)
                          WHEN 10003 THEN repeat('"',:length / 2 + 1)
                          WHEN 10004 THEN repeat('あ',1400000) ELSE '架空候補' END AS display_name,
                   CASE i WHEN 10002 THEN '上限' WHEN 10003 THEN '引用符' WHEN 10004 THEN '超過'
                          WHEN 10005 THEN '根拠' WHEN 10006 THEN '根拠'
                          ELSE '件数' END AS region
            FROM generate_series(9001,10006) i;
        INSERT INTO strait.work_candidates(business_id,purpose,work_id,run_id,candidate_id,display_name,region,industry)
            SELECT *,:'industry' FROM more;
        INSERT INTO strait.candidate_details(
                business_id,purpose,work_id,candidate_id,run_id,checked_at,proposal_basis,unverified,source_count)
            SELECT business_id,purpose,work_id,candidate_id,run_id,
                   CASE WHEN region='根拠' THEN '2026-12-22T00:01:00Z'::timestamptz ELSE now() END,
                   CASE WHEN region='根拠' THEN repeat('b',:detail_length + (candidate_id=:'over')::int)
                        ELSE '架空の比較' END,ARRAY[]::text[],1 FROM more;
        INSERT INTO strait.candidate_sources(business_id,purpose,work_id,candidate_id,run_id,position,source_id,source_revision)
            SELECT business_id,purpose,work_id,candidate_id,run_id,1,
                   CASE WHEN candidate_id=:'last' THEN :'extra'::uuid ELSE :'source'::uuid END,
                   CASE WHEN candidate_id=:'last' THEN 1 ELSE 2 END FROM more;
        COMMIT;
    """, "-v", "business=" + BUSINESS, "-v", "work=" + WORK, "-v", "run=" + NEW_RUN, "-v", "industry=" + INDUSTRY,
        "-v", "source=" + uid(2002), "-v", "extra=" + uid(4001), "-v", "last=" + uid(10001), "-v", f"length={length}",
        "-v", f"detail_length={detail_length}", "-v", "over=" + uid(10006))
    with selection_server(lab):
        for i, region in enumerate(("件数", "上限", "引用符", "超過")):
            body = request("save_selection", view_id=uid(560 + i), region=region, industry=INDUSTRY)
            assert lab.post("selection", body) == success(body)
        for view in (560, 562, 563):
            assert lab.post("selection", request("selection_members", view_id=uid(view))) == UNAVAILABLE
        exact_item["display_name"] = "a" * length
        assert lab.post("selection", exact_view) == success(exact_view, [exact_item])
        assert lab.post("selection", request("selection_detail", view_id=uid(561), candidate_id=uid(10002))) == UNAVAILABLE
        save_view = request("save_selection", view_id=uid(565), region="根拠", industry=INDUSTRY)
        assert lab.post("selection", save_view) == success(save_view)
        listing = request("selection_members", view_id=uid(565))
        assert lab.post("selection", listing) == success(listing, displayed(pair, NEW_RUN))
        exact["result"]["detail"]["proposal_basis"] = "b" * detail_length
        assert lab.post("selection", detail) == exact
        assert lab.post("selection", {**detail, "candidate_id": uid(10006)}) == UNAVAILABLE
        source_grant(lab, uid(4001), 1, revoke=True)
        listing = request("selection_members", view_id=uid(560))
        group = [candidate(i, [(2002, 2)], name="架空候補") for i in range(9001, 10001)]
        assert lab.post("selection", listing) == success(listing, displayed(group, NEW_RUN))
        freeze_group = request("freeze_selection", view_id=uid(560), batch_id=uid(564),
                               candidate_ids=[c["candidate_id"] for c in group])
        assert lab.post("selection", freeze_group) == success(freeze_group)
        waiting = request("pending_selection", batch_id=uid(564))
        assert lab.post("selection", waiting) == success(waiting, displayed(group, NEW_RUN))
        # 1行だけ元の候補と実行の対応を欠くテスト用の受付にする。残り999行を部分表示しない。
        lab.sql(f"UPDATE strait_lab.selection_items SET run_id='{OLD_RUN}' "
                f"WHERE batch_id='{uid(564)}' AND candidate_id='{uid(9001)}'")
        assert lab.post("selection", waiting) == UNAVAILABLE
        assert lab.post("selection", request("pending_detail", batch_id=uid(564), candidate_id=uid(9001))) == UNAVAILABLE
    print("PASS: HTTP の1000件と4 MiBの境界、JSON化後の超過、出典照合の不一致を検査")


def detail_http(lab):
    first_run, second_run, batch = uid(570), uid(571), uid(572)
    before, after = "2026-12-23T00:00:00Z", "2026-12-24T01:00:00Z"
    name = "同名の架空店"
    old = [
        {**candidate(5000, [(6000, 1)], name=name), "checked_at": "2026-12-23T09:01:00.123456+09:00",
         "proposal_basis": "架空本店の案内", "unverified": ["窓口", "予約の要否"]},
        {**candidate(5001, [(6001, 1)], name=name), "proposal_basis": "架空支店の案内"},
        {**candidate(5002, [(6002, 1)]), "proposal_basis": "\t"},
        {**candidate(5003, [(6003, 1)]), "unverified": ["項目", " "]},
    ]
    insert_comparison(lab, old, first_run, before)
    grant_sources(lab, old)
    current = request("selection_detail", view_id=HTTP_VIEW, candidate_id=uid(5000))
    frozen = request("pending_detail", batch_id=batch, candidate_id=uid(5000))
    original = dict(checked_at="2026-12-23T00:01:00.123456Z", basis="架空本店の案内", unverified=["窓口", "予約の要否"])
    with selection_server(lab):
        assert lab.post("selection", current) == detail_reply(current, old[0], first_run, before, **original)
        second = {**current, "candidate_id": uid(5001)}
        assert lab.post("selection", second) == detail_reply(second, old[1], first_run, before, basis="架空支店の案内")
        for invalid in (5002, 5003):
            assert lab.post("selection", {**current, "candidate_id": uid(invalid)}) == UNAVAILABLE
        freeze_one = request("freeze_selection", view_id=HTTP_VIEW, batch_id=batch, candidate_ids=[uid(5000)])
        assert lab.post("selection", freeze_one) == success(freeze_one)
        corrected = {**candidate(5004, [(6000, 2)], name=name), "proposal_basis": "架空本店の訂正版"}
        insert_comparison(lab, [corrected], second_run, after)
        grant_sources(lab, [corrected])
        latest = {**current, "candidate_id": uid(5004)}
        revised = detail_reply(latest, corrected, second_run, after, basis="架空本店の訂正版")
        assert lab.post("selection", latest) == revised
        assert lab.post("selection", current) == DENIED
        assert lab.post("selection", frozen) == detail_reply(frozen, old[0], first_run, before, **original)
        previous = source_grant(lab, uid(6000), 1, revoke=True)
        assert lab.post("selection", frozen) == DENIED
        assert lab.post("selection", latest) == revised
        assert source_grant(lab, uid(6000), 1) != previous
        assert lab.post("selection", frozen) == DENIED
        previous = source_grant(lab, uid(6000), 2, revoke=True)
        assert lab.post("selection", latest) == DENIED
        assert source_grant(lab, uid(6000), 2) != previous
        assert lab.post("selection", latest) == revised
    print("PASS: 同名の詳細を9項目で照合し、時刻・根拠・未確認事項と訂正前後の許諾を区別")


def selection_state(lab):
    # 閲覧の監査と許可の撤回は除き、保存内容・完了状態と営業の実行、連絡の件数を照合する。
    return lab.sql("""
        SELECT (SELECT jsonb_agg(v ORDER BY view_id) FROM strait_lab.selection_views v),
               (SELECT jsonb_agg(b ORDER BY batch_id) FROM strait_lab.selection_batches b),
               (SELECT jsonb_agg(i ORDER BY batch_id,candidate_id) FROM strait_lab.selection_items i),
               (SELECT count(*) FROM strait.work_runs),
               (SELECT count(*) FROM strait_lab.contact_events);
    """)


def reject_selection_tools(client, bodies):
    for body in bodies:
        arguments = {k: v for k, v in body.items() if k != "operation"}
        call = {"name": body["operation"], "arguments": arguments}
        expect_rpc_error(client.request("tools/call", call), -32602)
        reply = client.request("tools/call", {"name": READ, "arguments": arguments})
        assert tool_response(reply) == INVALID, body["operation"]


def selection_and_mcp(lab):
    # 通常の営業2社を両入口で開く。地域・業種は元の比較にもあるため、保存前の応答全体を基準にする。
    sales = packet()
    work, view, batch = SCOPE["work_id"], uid(580), uid(581)
    read = request(READ, scope=SCOPE)
    with lab.http():
        original = lab.post("work", read)
        assert original["status"] == "ok" and original["result"]["scope"] == SCOPE
        assert original["result"]["operation"] == READ
    work_grant(lab, RESEARCH, work=work)
    members = []
    for item in sales["candidates"]:
        source = item["evidence"][0]["source"]
        source_grant(lab, source["source_id"], source["revision"], work=work)
        members.append({"candidate_id": item["candidate_id"], "display_name": item["name"],
                        "run_id": sales["run_id"], "source_id": source["source_id"],
                        "source_revision": source["revision"]})
    first, second = ids = [m["candidate_id"] for m in members]
    assert [c["candidate_id"] for c in original["result"]["candidates"]] == ids
    save_view = request("save_selection", scope=SCOPE, view_id=view, **sales["input"]["target"])
    listing = request("selection_members", scope=SCOPE, view_id=view)
    group = request("freeze_selection", scope=SCOPE, view_id=view, batch_id=batch, candidate_ids=ids)
    waiting = request("pending_selection", scope=SCOPE, batch_id=batch)
    complete = request("finish_selection", scope=SCOPE, batch_id=batch, candidate_id=first)
    with selection_server(lab, STRAIT_WORK_ID=work):
        assert lab.post("selection", save_view) == success(save_view)
        assert lab.post("selection", listing) == success(listing, members)
        assert lab.post("selection", group) == success(group)
        assert lab.post("selection", waiting) == success(waiting, members)
        assert lab.post("selection", complete) == success(complete)
        assert lab.post("selection", waiting) == success(waiting, members[1:])

    saved = selection_state(lab)
    with McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        check_tool_list(client)
        assert client.read_work(SCOPE) == original
        reject_selection_tools(client, (
            save_view, listing, group, waiting, {**complete, "candidate_id": second},
            request("selection_detail", scope=SCOPE, view_id=view, candidate_id=second),
            request("pending_detail", scope=SCOPE, batch_id=batch, candidate_id=second),
        ))
        assert client.read_work(SCOPE) == original
        work_grant(lab, READ, actor=MCP, work=work, entry="mcp", revoke=True)
        assert client.read_work(SCOPE) == DENIED
        with selection_server(lab, STRAIT_WORK_ID=work):
            assert lab.post("selection", listing) == success(listing, members)
            assert lab.post("selection", waiting) == success(waiting, members[1:])
            work_grant(lab, RESEARCH, work=work, revoke=True)
            assert lab.post("selection", waiting) == DENIED
        with lab.http():
            assert lab.post("work", read) == original
        assert client.read_work(SCOPE) == DENIED
    assert selection_state(lab) == saved


def main(binaries):
    with laboratory(binaries) as lab:
        for fixture in ("research", "selection"):
            lab.sql("", "-f", f"db/fixtures/{fixture}.sql")
        privileges(lab)
        selection_and_mcp(lab)
        matching, excluded, foreign, other_business = prepare(lab)
        grant_sources(lab, matching + excluded)
        grant_sources(lab, foreign, work=OTHER_WORK)
        grant_sources(lab, other_business, business=OTHER)
        chosen = first_selection(lab, matching, excluded, foreign, other_business)
        first_http(lab, matching, chosen)
        restricted(lab, chosen, matching, foreign, other_business)
        latest = reopen(lab, chosen, matching)
        reopen_http(lab, matching, latest, chosen)
        concurrent_finish(lab, chosen[2])
        concurrent_revoke(lab, latest)
        revoke_web(lab, latest)
        revoke_http(lab, latest)
        http_limits(lab)
        detail_http(lab)
        assert lab.sql("""
            SELECT (SELECT count(*) FROM strait_jobs.outbox),
                   (SELECT count(*) FROM strait_lab.research_inputs),
                   (SELECT count(*) FROM strait.artifacts);
        """) == "0|0|0"
        print("PASS: 手動確認で後続ジョブ・追加調査受付・派生成果物は0件")
    print("PASS: Web の保存条件と未確認分を既定の MCP に開示せず、営業の再読と同一接続での撤回を確認")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    main(sys.argv[1])
