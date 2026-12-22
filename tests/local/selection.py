"""隔離 DB で営業の保存条件と手動確認の再開を試す。"""

import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from lab import OTHER, SCOPE, laboratory, uid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
from access_concurrency import connection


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


def source_grant(lab, source, revision, *, revoke=False):
    sql = """
        DELETE FROM strait_lab.selection_grants WHERE (actor_id,business_id,work_id,source_id,source_revision)
            = (:'web',:'business',:'work',:'source',:'rev')
    """ if revoke else """
        INSERT INTO strait_lab.selection_grants(actor_id,business_id,work_id,source_id,source_revision)
        VALUES (:'web',:'business',:'work',:'source',:'rev')
    """
    return int(lab.sql(sql + " RETURNING grant_id;", "-v", "web=" + WEB, "-v", "business=" + BUSINESS,
                       "-v", "work=" + WORK, "-v", "source=" + source, "-v", "rev=" + str(revision)))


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
            AS c(candidate_id uuid,display_name text,region text,industry text,sources jsonb);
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
            SELECT :'business','sales',:'work',candidate_id,:'run',:'at','架空候補の比較',ARRAY[]::text[],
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
            'strait_lab.finish_selection(uuid,uuid)'::regprocedure
        );
    """) == "5|t|0"
    lab.sql(f"{TX} SELECT * FROM strait_lab.selection_grants;", "-v", "VERBOSITY=sqlstate", reject="42501")
    print("PASS: 実行ロールから専用関数5件を利用でき、PUBLIC と許諾表への直接読取は拒否")


def main(binaries):
    with laboratory(binaries) as lab:
        for fixture in ("research", "selection"):
            lab.sql("", "-f", f"db/fixtures/{fixture}.sql")
        privileges(lab)
        matching, excluded, foreign, other_business = prepare(lab)
        grant_sources(lab, matching + excluded)
        grant_sources(lab, foreign, work=OTHER_WORK)
        grant_sources(lab, other_business, business=OTHER)
        chosen = first_selection(lab, matching, excluded, foreign, other_business)
        restricted(lab, chosen, matching, foreign, other_business)
        latest = reopen(lab, chosen, matching)
        concurrent_finish(lab, chosen[2])
        concurrent_revoke(lab, latest)
        revoke_web(lab, latest)
        assert lab.sql("""
            SELECT (SELECT count(*) FROM strait_jobs.outbox),
                   (SELECT count(*) FROM strait_lab.research_inputs),
                   (SELECT count(*) FROM strait.artifacts);
        """) == "0|0|0"
        print("PASS: 手動確認で後続ジョブ・追加調査受付・派生成果物は0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    main(sys.argv[1])
