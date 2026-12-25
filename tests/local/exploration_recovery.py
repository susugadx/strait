"""探索のダンプと現行許可を別に取得し、復元先のログイン前に照合する。"""
from contextlib import contextmanager
from datetime import datetime
import json
import re
from subprocess import CalledProcessError, PIPE, run
from uuid import UUID

from lab import empty_cluster
from recovery import archive_command, permissions, reconcile


def prepare_recovery(lab):
    # 共通の復元手順が扱う許可表も用意する。探索の仕事には追加の許可を発行しない。
    for name in ("actions", "outcomes", "intake"):
        lab.sql("", "-f", f"db/fixtures/{name}.sql")


def _run_archive(lab, name, archive=None):
    command = archive_command(lab, name)
    try:
        return run(command, env=lab.pg, input=archive, stdout=PIPE, stderr=PIPE, check=True).stdout
    except CalledProcessError as error:
        # 診断には失敗した SQL が、標準出力には取得途中のデータが含まれ得る。
        raise CalledProcessError(error.returncode, [name]) from None
    except OSError:
        raise RuntimeError(f"{name} を実行できません") from None


def backup(lab):
    point = lab.sql("SELECT now() AT TIME ZONE 'UTC'")
    archive = _run_archive(lab, "pg_dump")
    print(f"探索の復元点（更新停止中の取得開始） {point} UTC / {len(archive)} bytes")
    return archive


def source_permissions(lab):
    # 原本の JSON 数値を Python の浮動小数点に変換しない。
    return json.loads(lab.sql("""
        SELECT coalesce(jsonb_agg(to_jsonb(g) || jsonb_build_object('document',s.source::text)
           ORDER BY g.actor_id,g.business_id,g.work_id,g.source_id,g.revision), '[]')
        FROM strait_lab.exploration_grants g
        JOIN strait_lab.exploration_sources s USING (business_id,work_id,source_id,revision)
    """))


def current_permissions(lab):
    return {**permissions(lab), "exploration": source_permissions(lab)}


KEY = ("actor_id", "business_id", "work_id", "source_id", "revision")


def grant_key(row):
    return tuple(row[k] for k in KEY)


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate source field")
    return fields


OFFSET = r"(?!-00:00)[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00)"
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2}"
                   rf"(?:\.[0-9]{{1,6}})?([Zz]|{OFFSET})")


def timestamp(value):
    match = STAMP.fullmatch(value)
    if not match:
        raise ValueError("invalid source time")
    zone = match[1]
    if zone in ("Z", "z"):
        zone = "+00:00"
        value = value[:-1] + zone
    return datetime.fromisoformat(value), zone


def source_shape(source):
    evidence = source["evidence"]
    for field in (source["region"], evidence["locator"], evidence["usage_terms"]):
        if not isinstance(field, str) or not field.strip() or "\0" in field:
            return False
        field.encode("utf-8")
    timestamp(source["observed_at"])
    timestamp(evidence["acquired_at"])
    if evidence["published_at"] is not None:
        timestamp(evidence["published_at"])
    period = evidence["period"]
    if period is None:
        return True
    if not isinstance(period, dict) or set(period) != {"start_at", "end_at", "time_zone"}:
        return False
    start, start_zone = timestamp(period["start_at"])
    end, end_zone = timestamp(period["end_at"])
    return start_zone == end_zone == period["time_zone"] and start < end


def grant_shape(row):
    if (not isinstance(row, dict) or set(row) != {*KEY, "document", "may_read", "may_save"}
            or type(row["revision"]) is not int or not 1 <= row["revision"] <= 2147483647
            or not all(type(row[k]) is bool for k in ("may_read", "may_save"))
            or not all(isinstance(row[k], str) for k in (*KEY[:-1], "document"))):
        return False
    try:
        if not all(str(UUID(row[k])) == row[k] and UUID(row[k]).int for k in KEY[:-1]):
            return False
        # DB が出力した JSON の形と識別子だけを確認し、原本照合には元の文字列を使う。
        source = json.loads(row["document"], object_pairs_hook=unique_fields)
        evidence = source["evidence"]
        ref = evidence["source"]
        return (set(source) == {"evidence", "region", "observed_at"}
                and set(evidence) == {"source", "locator", "acquired_at", "published_at", "period", "usage_terms"}
                and type(ref["revision"]) is int
                and ref == {"source_id": row["source_id"], "revision": row["revision"]}
                and source_shape(source))
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def reconcile_sources(lab, current):
    # 同じキーが二度あれば原本や許可のどちらも選べない。空の一覧は全件撤回。
    rows = current.get("exploration") if isinstance(current, dict) else None
    if not isinstance(rows, list):
        return False
    grants = {}
    for row in rows:
        if not grant_shape(row) or grant_key(row) in grants:
            return False
        grants[grant_key(row)] = row

    # 対象は復元済みの行だけ。版と原本が一致しなければ、閲覧も保存も認めない。
    restored = source_permissions(lab)
    if not all(grant_shape(old) for old in restored):
        return False
    for old in restored:
        live = grants.get(grant_key(old))
        same = live is not None and live["document"] == old["document"]
        read = same and live["may_read"]
        save = read and live["may_save"]
        params = [arg for k in KEY for arg in ("-v", f"{k}={old[k]}")]
        changed = lab.sql("""
            UPDATE strait_lab.exploration_grants
            SET may_read = may_read AND :'read'::boolean,
                may_save = may_save AND may_read AND :'save'::boolean
            WHERE actor_id=:'actor_id' AND business_id=:'business_id' AND work_id=:'work_id'
              AND source_id=:'source_id' AND revision=:'revision' RETURNING 1
        """, *params, "-v", f"read={read}", "-v", f"save={save}")
        if changed != "1":
            return False
    # 共通手順だけがログインを有効にする。照合完了まで一時クラスタは専有する。
    return reconcile(lab, current)


@contextmanager
def restore(binaries, archive, current, scope, *, expected_sources=3):
    with empty_cluster(binaries) as lab:
        lab.sql("CREATE ROLE strait_app NOLOGIN NOINHERIT; CREATE ROLE strait_local NOLOGIN NOINHERIT;")
        _run_archive(lab, "pg_restore", archive)
        rows = source_permissions(lab)
        assert len(rows) == expected_sources > 0
        malformed = [{"may_save": None}, {"actor_id": ""}, {"business_id": "unknown"},
                     {"revision": 0}, {"revision": 2147483648}, {"revision": True},
                     {"document": "{"}, {"document": "{}"}, {"actor_id": str(UUID(int=0))}]
        source = json.loads(rows[0]["document"])
        evidence = source["evidence"]
        day = {"start_at": "2026-12-01T00:00:00Z", "end_at": "2026-12-02T00:00:00Z", "time_zone": "+00:00"}
        malformed.append({"document": json.dumps({**source, "observed_at": "2026-02-30T00:00:00Z"})})
        for update in ({"published_at": "unknown"}, {"acquired_at": "2026-12-03T00:00:00-00:00"},
                       {"source": {**evidence["source"], "revision": rows[0]["revision"] + 1}},
                       {"period": {}}, {"period": {**day, "time_zone": "+09:00"}},
                       {"period": {**day, "end_at": day["start_at"]}}):
            malformed.append({"document": json.dumps({**source, "evidence": {**evidence, **update}})})
        for bad in (None, rows + [rows[0]], *([{**rows[0], **change}] for change in malformed)):
            assert not reconcile_sources(lab, {**current, "exploration": bad})
            assert lab.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname='strait_local'") == "f"
        assert source_permissions(lab) == rows
        assert reconcile_sources(lab, current)
        lab.scope.update(STRAIT_PURPOSE="exploration", STRAIT_BUSINESS_ID=scope["business_id"],
                         STRAIT_WORK_ID=scope["work_id"])
        yield lab
