"""同じ実行で見つけた二社の出典を分け、保存後に別の接続で当時版を開く。"""

import json
from pathlib import Path
from uuid import UUID, uuid4

from access_concurrency import connection


def fixture(name):
    folder = Path(__file__).resolve().parents[2] / "crates/strait-contract/tests/fixtures"
    return json.loads((folder / name).read_text(encoding="utf-8"))


def literal(value):
    # psql のコマンドや変数として解釈されないよう、架空の本文は UTF-8 のバイト列で渡す。
    return f"convert_from(decode('{value.encode().hex()}', 'hex'), 'UTF8')"


def run():
    example = fixture("read_work.response.json")["result"]
    draft = fixture("save_draft.request.json")["draft"]
    business, actor, work, run_id, artifact = (uuid4() for _ in range(5))
    scope = f"'{business}', 'sales', '{work}'"
    access = f"SELECT strait.begin_access('{actor}', {scope}, "
    grant = f"'{actor}', {scope}"
    sql = [
        "BEGIN",
        "SET LOCAL search_path = pg_catalog, strait, pg_temp",
        f"INSERT INTO businesses VALUES ('{business}', 'Fixture')",
        f"INSERT INTO works (business_id,purpose,work_id,objective) VALUES ({scope},'Compare')",
        "INSERT INTO work_grants (actor_id,business_id,purpose,work_id,entry,operation) "
        f"VALUES ({grant},'web','read_work'), ({grant},'web','save_draft'), ({grant},'mcp','read_work')",
        "INSERT INTO work_runs (business_id,purpose,work_id,run_id,request_id,input) "
        f"VALUES ({scope},'{run_id}',gen_random_uuid(),'{{}}')",
    ]
    for candidate in example["candidates"]:
        evidence, = candidate["evidence"]
        source = UUID(evidence["source"]["source_id"])
        version = int(evidence["source"]["revision"])
        cid = UUID(candidate["candidate_id"])
        row = f"{scope},'{cid}','{run_id}'"
        sql.append(f"INSERT INTO sources VALUES ('{business}','sales','{source}')")
        for revision in range(1, version + 1):
            location = evidence["locator"] if revision == version else "fixture predecessor"
            sql.append(
                "INSERT INTO source_revisions "
                "(business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content) "
                f"VALUES ('{business}','sales','{source}',{revision},{literal(location)},"
                f"{literal(evidence['acquired_at'])}::timestamptz,{literal(evidence['usage_terms'])},'{{}}')"
            )
        unknown = ",".join(literal(item) for item in candidate["unverified"])
        sql.extend([
            f"INSERT INTO run_sources VALUES ({scope},'{run_id}','{source}',{version})",
            f"INSERT INTO work_candidates VALUES ({row},{literal(candidate['name'])},"
            f"{literal(candidate['region'])},{literal(candidate['industry'])})",
            f"INSERT INTO candidate_details VALUES ({row},{literal(candidate['checked_at'])}::timestamptz,"
            f"{literal(candidate['proposal_basis'])},ARRAY[{unknown}]::text[],1)",
            f"INSERT INTO candidate_sources VALUES ({row},1,'{source}',{version})",
        ])

    recipient = UUID(draft["candidate_id"])
    citation, = draft["source_versions"]
    sid = UUID(citation["source_id"])
    rev = int(citation["revision"])
    body = literal(json.dumps(draft, ensure_ascii=False))
    legacy = uuid4()
    sql.append(
        f"INSERT INTO work_candidates VALUES ({scope},'{legacy}','{run_id}','Legacy',NULL,NULL)"
    )

    def can_restore(candidate_id):
        return (
            "SELECT EXISTS (SELECT FROM strait.work_candidate_evidence "
            f"WHERE candidate_id='{candidate_id}' GROUP BY candidate_id,source_count "
            "HAVING count(source_id)=source_count) AND EXISTS ("
            "SELECT FROM strait.run_sources r JOIN strait.source_revisions s "
            "ON (r.business_id,r.purpose,r.source_id,r.source_revision) = "
            "(s.business_id,s.purpose,s.source_id,s.revision) "
            f"WHERE r.run_id='{run_id}' AND r.source_id='{sid}' AND r.source_revision={rev})"
        )

    with connection() as web:
        web.expect("; ".join(sql + ["COMMIT", "SELECT 1"]), "1")
        web.expect("BEGIN; SET LOCAL ROLE strait_app; " + access + "'web','read_work')", "t")
        web.expect(f"SELECT count(*) FROM strait.work_candidates WHERE candidate_id='{legacy}'", "1")
        web.expect(can_restore(legacy), "f")
        web.expect("SELECT count(*) FROM strait.artifacts", "0")
        print("PASS: legacy recipient lacking its details fails the pre-save check")
        web.expect(can_restore(recipient), "t")
        web.expect(access + "'web','save_draft')", "t")
        web.expect(
            f"INSERT INTO strait.artifacts VALUES ({scope},'{artifact}','proposal'); "
            "INSERT INTO strait.artifact_revisions "
            "(business_id,purpose,work_id,artifact_id,revision,run_id,content) "
            f"VALUES ({scope},'{artifact}',1,'{run_id}',{body}::jsonb); "
            f"INSERT INTO strait.artifact_sources VALUES ({scope},'{artifact}',1,'{run_id}','{sid}',{rev}); "
            "COMMIT; SELECT 1", "1",
        )

    corrected, later_run = uuid4(), uuid4()
    with connection() as importer:
        importer.expect(
            "BEGIN; "
            "INSERT INTO strait.source_revisions "
            "(business_id,purpose,source_id,revision,locator,retrieved_at,usage_terms,content) "
            f"VALUES ('{business}','sales','{sid}',{rev + 1},'correction',now(),'fixture','{{}}'); "
            "INSERT INTO strait.work_runs (business_id,purpose,work_id,run_id,request_id,input) "
            f"VALUES ({scope},'{later_run}',gen_random_uuid(),'{{}}'); "
            f"INSERT INTO strait.run_sources VALUES ({scope},'{later_run}','{sid}',{rev + 1}); "
            "INSERT INTO strait.work_candidates "
            f"SELECT {scope},'{corrected}','{later_run}',display_name,'Corrected',industry "
            f"FROM strait.work_candidates WHERE business_id='{business}' AND candidate_id='{recipient}'; "
            "INSERT INTO strait.candidate_details "
            f"VALUES ({scope},'{corrected}','{later_run}',now(),'Corrected',ARRAY[]::text[],1); "
            "INSERT INTO strait.candidate_sources "
            f"VALUES ({scope},'{corrected}','{later_run}',1,'{sid}',{rev + 1}); COMMIT; SELECT 1", "1",
        )

    with connection() as reader:
        reader.expect("BEGIN; SET LOCAL ROLE strait_app; " + access + "'mcp','read_work')", "t")
        reader.expect("SELECT count(*) FROM strait.work_candidate_evidence", "3")
        reader.expect(
            "SELECT count(*) FROM strait.work_candidate_evidence "
            f"WHERE candidate_id='{corrected}' AND source_revision={rev + 1} AND region='Corrected'", "1",
        )
        for candidate in example["candidates"]:
            evidence, = candidate["evidence"]
            reader.expect(
                "SELECT count(*) FROM strait.work_candidate_evidence "
                f"WHERE candidate_id='{UUID(candidate['candidate_id'])}' AND position=1 "
                f"AND source_id='{UUID(evidence['source']['source_id'])}' "
                f"AND source_revision={int(evidence['source']['revision'])} "
                f"AND locator={literal(evidence['locator'])} AND display_name={literal(candidate['name'])} "
                f"AND checked_at={literal(candidate['checked_at'])}::timestamptz "
                f"AND proposal_basis={literal(candidate['proposal_basis'])} "
                f"AND to_jsonb(unverified)={literal(json.dumps(candidate['unverified']))}::jsonb", "1",
            )
        print("PASS: each candidate keeps its own facts, questions and source revision")
        reader.expect(
            "SELECT count(*) FROM strait.artifact_revisions a "
            "JOIN strait.artifact_sources s ON (a.business_id,a.purpose,a.work_id,a.artifact_id,a.revision) "
            "= (s.business_id,s.purpose,s.work_id,s.artifact_id,s.artifact_revision) "
            "JOIN strait.work_candidate_evidence c ON (c.business_id,c.purpose,c.work_id,c.candidate_id) "
            "= (a.business_id,a.purpose,a.work_id,(a.content->>'candidate_id')::uuid) "
            f"WHERE a.artifact_id='{artifact}' AND a.revision=1 AND a.content={body}::jsonb "
            f"AND c.candidate_id='{recipient}' AND c.run_id='{run_id}' AND c.region<>'Corrected' "
            "AND (c.source_id,c.source_revision)=(s.source_id,s.source_revision) "
            f"AND s.source_id='{sid}' AND s.source_revision={rev}", "1",
        )
        reader.expect(access + "'mcp','save_draft')", "f")
        reader.expect("SELECT count(*) FROM strait.work_candidate_evidence", "0")
        reader.expect("COMMIT; SELECT 1", "1")
        print("PASS: new session reads the original draft after correction and cannot save via MCP")


if __name__ == "__main__":
    run()
