"""架空の営業提案への接触記録を、発行した接続ごとに隔離 DB で検査する。"""
import sys
from pathlib import Path
from uuid import UUID

from folio import configure
from lab import OTHER, laboratory, uid
from mcp_grants import ACTOR, GRANT, READ, SALES, SAVE, app, begin, check, issuance_no, issue


PROPOSAL = uid(710)
WEB = f"SELECT strait.begin_access('{uid(26)}',{SALES},'web','read_work')"
ORDINARY = f"SELECT strait.begin_access('{ACTOR}',{SALES},'mcp','read_work')"
CONTACT = f"SELECT strait_lab.record_contact('{uid(711)}','{PROPOSAL}',1,'contacted','')"
REPLY = f"SELECT strait_lab.record_contact('{uid(712)}','{PROPOSAL}',1,'replied','')"
CHANGED = f"SELECT strait_lab.record_contact('{uid(712)}','{PROPOSAL}',1,'lost','')"


def recorder(lab, *, save=False):
    return UUID(lab.sql(f"""
        INSERT INTO strait_lab.mcp_issuances(grant_id, can_record_contact, can_save)
        VALUES (({GRANT}), true, :'save') RETURNING issuance
    """, "-v", f"save={save}", "-v", "VERBOSITY=sqlstate"))


def no_promotion(lab, key):
    number = issuance_no(lab, key)
    lab.sql(f"UPDATE strait_lab.mcp_issuances SET can_record_contact=true WHERE issuance_no={number}",
            "-v", "VERBOSITY=sqlstate", reject="23514")


def prepare(lab):
    lab.sql(f"""
        INSERT INTO strait.artifacts VALUES ({SALES},'{PROPOSAL}','proposal');
        INSERT INTO strait.artifact_revisions
            (business_id,purpose,work_id,artifact_id,revision,run_id,content)
        SELECT business_id,purpose,work_id,'{PROPOSAL}',1,run_id,'{{}}' FROM strait.work_runs
    """)
    assert app(lab, f"{ORDINARY}; {CONTACT} IS NULL") == "t\nt"
    assert app(lab, f"{WEB}; {CONTACT} IS NOT NULL") == "t\nt"
    lab.sql("", "-f", "db/fixtures/mcp_grants.sql")
    assert app(lab, f"{WEB}; {CONTACT} IS NOT NULL") == "t\nt"
    app(lab, "SELECT strait_lab.mcp_contact_allowed(1)", reject="42501")
    for purpose in ("acquisition", "client_operations"):
        configure(lab, purpose)
        lab.sql("""
            INSERT INTO strait_lab.mcp_issuances(grant_id, can_record_contact)
            SELECT grant_id, true FROM strait.work_grants WHERE entry='mcp' AND purpose=:'purpose'
        """, "-v", "purpose=" + purpose, "-v", "VERBOSITY=sqlstate", reject="23514")
    print("PASS: 追加前後の Web 追記、通常 MCP の拒否、非公開の判定、営業以外の発行拒否")


def boundaries(lab):
    reader, writer, key = issue(lab), issue(lab, save=True), recorder(lab)
    no_promotion(lab, writer)
    check(lab, key, SAVE, False)
    lab.sql("DELETE FROM strait_lab.record_grants")
    # 同じ親に追記できる接続があっても、直前の認可だけを使う。
    for access in (WEB, ORDINARY, begin(reader, READ), begin(writer, READ)):
        assert app(lab, f"{begin(key, READ)}; {access}; {REPLY} IS NULL") == "t\nt\nt"
    assert app(lab, f"""
        {begin(key, READ)};
        SELECT current_setting('strait.access_id') AS saved \\gset
        {begin(key, READ, business=OTHER)};
        SET LOCAL strait.access_id=:'saved';
        {REPLY} IS NULL
    """) == "t\nf\nt"
    assert app(lab, f"{begin(key, READ)}; {REPLY} IS NOT NULL") == "t\nt"
    app(lab, f"{begin(key, READ)}; {CHANGED}", reject="P0001")
    assert app(lab, f"{begin(writer, READ)}; {CHANGED} IS NULL") == "t\nt"
    print("PASS: 接続・入口の分離、拒否後の失効、追記許可を確かめてから競合を判定")


def lifecycle(lab):
    both = recorder(lab, save=True)
    number = issuance_no(lab, both)
    assert app(lab, f"{begin(both, READ)}; {begin(both, SAVE)}; {REPLY} IS NULL") == "t\nt\nt"
    assert app(lab, f"{begin(both, READ)}; {REPLY} IS NOT NULL") == "t\nt"
    lab.sql(f"UPDATE strait_lab.mcp_issuances SET can_record_contact=false WHERE issuance_no={number}")
    check(lab, both, SAVE, True)
    no_promotion(lab, both)
    assert app(lab, f"{begin(both, READ)}; {REPLY} IS NULL") == "t\nt"
    old = recorder(lab)
    lab.sql(f"""
        DELETE FROM strait.work_grants WHERE grant_id=({GRANT});
        INSERT INTO strait.work_grants VALUES ('{ACTOR}',{SALES},'mcp','read_work')
    """)
    assert lab.sql("SELECT bool_and(grant_id IS NULL AND NOT can_record_contact AND NOT can_save) "
                   "FROM strait_lab.mcp_issuances") == "t"
    fresh = recorder(lab)
    assert app(lab, f"{begin(old, READ)}; {REPLY} IS NULL") == "f\nt"
    assert app(lab, f"{begin(fresh, READ)}; {REPLY} IS NOT NULL") == "t\nt"
    assert lab.sql("SELECT kind FROM strait_lab.contact_events ORDER BY event_id") == "contacted\nreplied"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 追記だけの撤回、親の再発行、旧資格の拒否、新しい許可での再送も返信1件、外部依頼0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with laboratory(sys.argv[1]) as instance:
        prepare(instance)
        boundaries(instance)
        lifecycle(instance)
        issued = instance.sql("SELECT issuance FROM strait_lab.mcp_issuances").splitlines()
        log = Path(instance.pg["PGHOST"], "postgres.log").read_bytes().lower()
        assert issued and log and not any(key.encode("ascii") in log for key in issued)
        print("PASS: 発行した全 UUID が試験用 DB のログにない")
