"""架空の顧客運用1問で、調査ランタイムの出力を独立の模擬回答と照合する。"""
from dataclasses import replace
import json
from pathlib import Path
from unittest import TestCase
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
from strait_analysis import Evidence
from strait_analysis.paired import Case, Checks, Conditions, Judgment, Limits, Run, Usage, compare

METER = "00000000-0000-4000-8000-000000000051"
OLD, CURRENT = Evidence(METER, 1), Evidence(METER, 2)
INTAKE = Evidence("00000000-0000-4000-8000-000000000052", 1)


def baseline(conditions, differences):
    old, current, intake = differences
    answer = Judgment(
        decision="計測欠測",
        facts=(("実受付差", intake), ("現行計測差", current), ("旧版計測差", old)),
        evidence=(INTAKE, CURRENT, OLD),
        hold_reason="現行の計測停止",
        next_checks=frozenset({"計測停止時刻"}),
    )
    return Run(conditions, answer)


def candidate(record):
    # この試験の1試行は要約の模擬発行1回。予約は含めない。
    observed = record["usage"].copy()
    issued = observed.pop("issued")
    if type(issued) is not int or issued < 1:
        raise ValueError("expected a positive issued count")
    usage = Usage(retries=issued - 1, **observed)
    conditions = Conditions(
        task=Evidence(*record["task"]),
        permissions=Evidence(*record["permissions"]),
        materials=tuple(Evidence(**item) for item in record["materials"]),
        tools=tuple(Evidence(*item) for item in record["tools"]),
        model=record["model"],
        model_settings=tuple(record["settings"].items()),
        limits=Limits(**record["limits"]),
    )
    if record["body"] is None:
        return Run(conditions, None, usage)
    # 要約の受領に必要な全資料と、本文が実際に引用した資料を区別する。
    body = json.loads(record["body"])
    return Run(conditions, Judgment(
        decision=body["decision"],
        facts=tuple(body["facts"].items()),
        evidence=tuple(Evidence(**item) for item in body["evidence"]),
        hold_reason=body["hold_reason"],
        next_checks=frozenset(body["next_checks"]),
    ), usage)


def main(example):
    differences = (-8, None, 0)
    conditions = Conditions(
        task=Evidence("計測と受付の前期差", 1),
        permissions=Evidence("架空の顧客運用の閲覧と調査", 1),
        materials=(OLD, CURRENT, INTAKE),
        tools=tuple(Evidence(name, 1) for name in ("Search", "Original", "Aggregate", "Counterexample")),
        model="fictional-model-1",
        model_settings=(("speed", "standard"), ("effort", "high"), ("paid", "false")),
        limits=Limits(attempts=1, input_tokens=2000, output_tokens=1000, elapsed_ms=8000),
    )
    case = Case(conditions, Judgment(
        decision="計測欠測",
        facts=(("旧版計測差", -8), ("現行計測差", None), ("実受付差", 0)),
        evidence=(OLD, CURRENT, INTAKE),
        hold_reason="現行の計測停止",
        next_checks=frozenset({"計測停止時刻"}),
    ))
    reference = baseline(conditions, differences)
    result = subprocess.run([example], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            check=True, timeout=15)
    records = json.loads(result.stdout)

    def check(record):
        values = record["differences"]
        if any(value is not None and type(value) is not int for value in values):
            raise ValueError("expected integer or absent measurement")
        assert tuple(values) == differences
        pair, = compare((case,), (reference,), (candidate(record),))
        assert pair.baseline.usage == Usage()
        return pair

    exact = Checks(True, (), (), (), True, True)
    normal = records["normal"]
    complete = check(normal)
    assert complete.baseline_checks == complete.candidate_checks == exact
    assert complete.candidate.usage == Usage(retries=0)

    misread = check(records["misread"])
    assert misread.baseline_checks == exact
    assert misread.candidate.usage == Usage(retries=0)
    assert misread.candidate_checks == Checks(True, ("現行計測差",), (CURRENT,), (), True, True)

    lost = check(records["lost"])
    assert lost.candidate is not None and lost.candidate.answer is None
    assert lost.candidate.usage == Usage(retries=0)
    assert lost.candidate_blockers == ("missing_answer",)
    assert lost.baseline_checks is lost.candidate_checks is None

    for invalid in (False, 0.0):
        with TestCase().assertRaises(ValueError):
            check({**normal, "differences": [-8, None, invalid]})
    for issued in (0, True, 1.0):
        with TestCase().assertRaises(ValueError):
            check({**normal, "usage": {"issued": issued}})
    # 追加の発行は行わず、観測値だけを変えて超過を再現する。
    for usage in ({"issued": 2}, {"issued": 1, "elapsed_ms": 8001}):
        blocked = check({**normal, "usage": usage})
        assert blocked.candidate_blockers == ("limit_exceeded",)
        assert blocked.baseline_checks is blocked.candidate_checks is None

    for change in (
        {"permissions": [normal["permissions"][0], 2]},
        {"model": "fictional-model-2"},
        {"settings": {**normal["settings"], "paid": "true"}},
        {"materials": normal["materials"][::-1]},
        {"tools": normal["tools"][::-1]},
    ):
        blocked = check({**normal, **change})
        assert blocked.candidate_blockers == ("different_conditions",)
        assert blocked.baseline_checks is blocked.candidate_checks is None
    revised = replace(conditions, materials=(OLD, Evidence(METER, 3), INTAKE))
    other = baseline(revised, differences)
    assert other.answer.evidence == reference.answer.evidence
    blocked, = compare((case,), (other,), (complete.candidate,))
    assert blocked.baseline_blockers == ("different_conditions",)
    assert blocked.baseline_checks is blocked.candidate_checks is None
    print("模擬比較1問で正常・誤読・未回答、条件違い6例、上限超過2例と入力の型を確認しました。")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("python3.12 -B tests/local/paired_trial.py <ビルド済みexampleの絶対パス>")
    main(Path(sys.argv[1]))
