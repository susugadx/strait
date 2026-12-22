"""架空の明細受付と保留を、DB の復元後に HTTP から再開する。"""
from contextlib import contextmanager

from intake import COST, RECEPTIONS, grant_intake, receipt, request, row
from sales import CONFLICT, DENIED


@contextmanager
def _http(lab, scope):
    previous = lab.scope
    lab.scope = {**previous, "STRAIT_PURPOSE": scope["purpose"]}
    try:
        with lab.http():
            yield
    finally:
        lab.scope = previous


def _permission(lab):
    grant, permission = lab.sql("SELECT grant_id, permission_id FROM strait_lab.intake_grants").split("|")
    return int(grant), int(permission)


def prepare(lab, scope):
    lab.sql("", "-f", "db/fixtures/intake.sql")
    grant_intake(lab, scope)
    cost = row(COST, 1, "円", "12000")
    receptions = row(RECEPTIONS, 1, "件", "6")
    first = request(scope, 0x901, "both", cost, receptions)
    holding = request(scope, 0x902, "receptions", row(RECEPTIONS, 1, "件", "9"))
    with _http(lab, scope):
        assert lab.post("intake", first) == receipt(first, 1, ["first", "first"])
        assert lab.post("intake", holding) == receipt(holding, 2, ["conflict"], [RECEPTIONS])
    return {"first": first, "holding": holding, "permission": _permission(lab)}


def reissue(lab, case):
    grant, previous = case["permission"]
    args = ("-v", f"grant={grant}")
    reissued = int(lab.sql("""
        BEGIN;
        DELETE FROM strait_lab.intake_grants WHERE grant_id=:'grant';
        INSERT INTO strait_lab.intake_grants (grant_id) VALUES (:'grant') RETURNING permission_id;
        COMMIT;
    """, *args))
    # 同じ閲覧許可を使い、次の発行はロールバックして採番だけを進める。
    rolled_back = int(lab.sql("""
        BEGIN;
        DELETE FROM strait_lab.intake_grants WHERE grant_id=:'grant';
        INSERT INTO strait_lab.intake_grants (grant_id) VALUES (:'grant') RETURNING permission_id;
        ROLLBACK;
    """, *args))
    assert previous < reissued < rolled_back
    assert _permission(lab) == (grant, reissued)
    assert lab.sql("SELECT last_value FROM strait_lab.intake_grants_permission_id_seq") == str(rolled_back)


def resume(lab, case, last_intake):
    first, holding = case["first"], case["holding"]
    scope = first["scope"]
    cost, receptions = first["file"]["rows"]
    cost_only = request(scope, 0x903, "cost", cost)
    correction = request(scope, 0x904, "receptions", receptions)

    with _http(lab, scope):
        for body in (first, holding, cost_only):
            assert lab.post("intake", body) == DENIED
        grant_intake(lab, scope)
        grant, permission = _permission(lab)
        assert grant == case["permission"][0] and permission > last_intake
        for old in (first, holding):
            assert lab.post("intake", old) == CONFLICT

        assert lab.post("intake", cost_only) == receipt(cost_only, 3, ["replay"], [RECEPTIONS])
        assert lab.post("intake", correction) == receipt(correction, 4, ["replay"])
    assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "4"
