"""隔離した営業の試験とデモで使う架空の名簿。"""
import json
from subprocess import PIPE, run

from lab import ComparisonDenied, packet, uid


BLUE_ID, GREEN_ID = uid(11), uid(12)


def _registrations(region="架空市"):
    blue_id, green_id = (uid(45), uid(46)) if region == "架空町" else (BLUE_ID, GREEN_ID)
    return [
        {
            "registration_id": uid(registration_id),
            "candidate_id": candidate_id,
            "name": name,
            "industry": "自転車修理",
            "location": location,
            "service_regions": service_regions,
            "excerpt": excerpt,
            "evidence": {
                "source": {"source_id": uid(source_id), "revision": 1},
                "locator": f"https://{shop}.example.invalid/registry",
                "published_at": None,
                "period": None,
                "usage_terms": "架空資料の比較用",
                "acquired_at": acquired_at,
            },
        }
        for registration_id, candidate_id, name, location, service_regions, excerpt, source_id, shop, acquired_at in (
            (210, blue_id, "架空の青店", "架空市", [],
             "架空の青店。業種は自転車修理。所在地は架空市。対応地域の別記なし。",
             110, "blue", "2026-12-16T00:10:00Z"),
            (211, green_id, "架空の緑店", "架空町", ["架空市"],
             "架空の緑店。業種は自転車修理。所在地は架空町。対応地域は架空市。",
             111, "green", "2026-12-16T00:20:00Z"),
        )
    ]


def find(lab, region, industry, *, registrations=None):
    request = {
        "target": {"region": region, "industry": industry},
        "registrations": _registrations(region) if registrations is None else registrations,
    }
    response = run([lab.path / "strait-local", "--find-sales"],
                   env={**lab.scope, "STRAIT_WEB_ACTOR": uid(26)},
                   input=json.dumps(request), encoding="utf-8", stdout=PIPE, stderr=PIPE,
                   timeout=15)
    if response.returncode != 0:
        if response.stdout:
            raise RuntimeError("拒否された探索が標準出力を返しました")
        return None
    candidates = json.loads(response.stdout)
    if not isinstance(candidates, list):
        raise ValueError("探索の応答が候補の配列ではありません")
    return candidates


def comparison(region, industry, candidates):
    if len(candidates) != 2:
        raise ValueError("営業の比較に進むには確認済みの候補が2件必要です")
    data = packet()
    data["input"]["target"] = {"region": region, "industry": industry}
    data["candidates"] = candidates
    return data


def corrected(lab, candidates):
    originals = {candidate["candidate_id"]: candidate for candidate in candidates}
    if set(originals) != {BLUE_ID, GREEN_ID}:
        raise ValueError("訂正例には架空市で確認した2件が必要です")
    blue = originals[BLUE_ID]
    region, industry = blue["region"], blue["industry"]
    registrations = _registrations(region)
    for row, candidate_id, acquired_at, service_regions, excerpt in (
        (registrations[0], uid(43), "2026-12-17T00:10:00Z", ["架空村"],
         "架空の青店。業種は自転車修理。所在地は架空市。対応地域に架空村を追加。"),
        (registrations[1], uid(44), "2026-12-17T00:20:00Z", ["架空市"],
         "架空の青店（旧称・架空の緑店）。業種は自転車修理。所在地は架空町。対応地域は架空市。"),
    ):
        row.update(candidate_id=candidate_id, name=blue["name"],
                   service_regions=service_regions, excerpt=excerpt)
        row["evidence"]["acquired_at"] = acquired_at
        row["evidence"]["source"]["revision"] = 2
    revised = find(lab, region, industry, registrations=registrations)
    if revised is None:
        raise ComparisonDenied("訂正した名簿と閲覧許可を再確認してください。")
    data = comparison(region, industry, revised)
    data.update(run_id=uid(41), recorded_at="2026-12-17T02:00:00Z")
    data["input"]["request_id"] = uid(42)
    return data
