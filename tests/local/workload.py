"""隔離した営業 HTTP と日次集計の混在負荷を計測する。"""
import argparse
import json
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from math import ceil
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from statistics import median
import sys
from time import perf_counter_ns, process_time_ns

from lab import fixture, laboratory, uid


REVISIONS = 6
TRIALS = 2 * REVISIONS
ROWS = 20_000
POST_DEADLINE_S = 16
MIXED_DEADLINE_S = 20
NS_PER_S = 1_000_000_000


def analysis_load(connection, deadline):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
    from strait_analysis import Evidence, Observation, Period, Scope, Series, Snapshot, summarize

    scope = Scope("架空事業", "acquisition", "架空の日次集計", "JP")
    series = Series("架空の比較語", "search_volume", "count", "架空資料")
    first = date(1970, 1, 1)
    days = tuple(first + timedelta(days=i) for i in range(ROWS))
    rows = tuple(
        Observation(scope, series, day, datetime.combine(day, time(), timezone.utc) + timedelta(days=1),
                    Evidence(f"架空-{i}", 1), "measured", 2 * (i % 2), "final")
        for i, day in enumerate(days)
    )
    snapshot = Snapshot(scope, series, Period(first, days[-1]), rows[-1].available_at, rows)

    intervals = []
    cpu_ns = 0
    for trial in range(1, TRIALS + 1):
        connection.send(("ready", trial))
        if receive(connection, deadline) != trial:
            raise RuntimeError("営業 HTTP の開始通知が不正")
        cpu_start = process_time_ns()
        start = perf_counter_ns()
        summary = summarize(snapshot)
        end = perf_counter_ns()
        cpu_ns += process_time_ns() - cpu_start
        intervals.append((start, end))
        observed = (summary.measured_count, summary.estimated_count, summary.missing_count,
                    summary.minimum, summary.maximum, summary.mean, summary.median,
                    summary.population_stdev)
        if observed != (ROWS, 0, 0, 0, 2, 1.0, 1.0, 1.0):
            raise RuntimeError("架空の日次集計が期待値と一致しない")
    connection.send((intervals, cpu_ns, getrusage(RUSAGE_SELF).ru_maxrss))


def remaining_seconds(deadline):
    return max(0, deadline - perf_counter_ns()) / NS_PER_S


def check_mixed_deadline(deadline, at):
    if at > deadline:
        raise TimeoutError("混在試行の計測期限を超過")


def receive(connection, deadline):
    if not connection.poll(remaining_seconds(deadline)):
        raise TimeoutError("混在試行の同期・結果取得で計測期限を超過")
    try:
        message = connection.recv()
    except EOFError as error:
        raise RuntimeError("混在試行の相手プロセスとの通信が終了") from error
    check_mixed_deadline(deadline, perf_counter_ns())
    return message


def timed_post(lab, request, step, deadline=None):
    start = perf_counter_ns()
    if deadline is not None and start >= deadline:
        raise TimeoutError("営業 HTTP を始める前に混在試行の計測期限に到達")
    actual = lab.post("work", request)
    end = perf_counter_ns()
    if end - start > POST_DEADLINE_S * NS_PER_S:
        raise TimeoutError(f"営業 HTTP の応答期限超過 ({step})")
    if deadline is not None:
        check_mixed_deadline(deadline, end)
    return actual, start, end


def measure_post(lab, request, expected, trial, deadline=None):
    actual, start, end = timed_post(lab, request, f"{trial}回目", deadline)
    if actual != expected:
        raise RuntimeError(f"営業 HTTP の応答が期待値と一致しない ({trial}回目)")
    return start, end


def mixed_posts(lab, requests):
    if len(requests) != TRIALS:
        raise ValueError("集計と HTTP の試行回数が異なる")
    context = get_context("spawn")
    parent, child = context.Pipe()
    with parent, child:
        deadline = perf_counter_ns() + MIXED_DEADLINE_S * NS_PER_S
        analysis = context.Process(target=analysis_load, args=(child, deadline))
        analysis.start()
        try:
            child.close()
            posts = []
            for trial, (request, expected) in enumerate(requests, 1):
                if receive(parent, deadline) != ("ready", trial):
                    raise RuntimeError("集計プロセスの準備通知が不正")
                parent.send(trial)
                posts.append(measure_post(lab, request, expected, trial, deadline))
            intervals, cpu_ns, peak_rss_kib = receive(parent, deadline)
            analysis.join(remaining_seconds(deadline))
            exitcode = analysis.exitcode
            check_mixed_deadline(deadline, perf_counter_ns())
            if exitcode is None:
                raise TimeoutError("集計プロセスが期限内に終了しなかった")
            if exitcode != 0:
                raise RuntimeError("集計プロセスが異常終了した")
            return posts, (intervals, cpu_ns, peak_rss_kib)
        finally:
            if analysis.is_alive():
                analysis.terminate()
                analysis.join(2)
            if analysis.is_alive():
                analysis.kill()
                analysis.join(2)
            if analysis.is_alive():
                raise RuntimeError("集計プロセスを停止できなかった")
            analysis.close()


def latencies(intervals):
    durations = sorted((end - start) / 1_000_000 for start, end in intervals)
    return {"count": len(durations), "median_ms": round(median(durations), 3),
            "p95_ms": round(durations[ceil(.95 * len(durations)) - 1], 3),
            "max_ms": round(durations[-1], 3)}


def overlap_only(posts, summaries):
    overlapping = [(start, end) for start, end in posts
                   if any(max(start, a) < min(end, b) for a, b in summaries)]
    if not overlapping:
        raise RuntimeError("営業 HTTP と日次集計の実測区間が重ならなかった")
    return overlapping


def utc_timestamp(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def prepare_read(lab, read):
    save = fixture("save_draft.request")
    saved, _, _ = timed_post(lab, save, "初版保存")
    if saved["status"] != "ok":
        raise RuntimeError("架空の営業下書きを保存できなかった")
    artifact = saved["result"]["artifact_id"]
    if saved["result"] != {
        "operation": save["operation"], "scope": save["scope"], "request_id": save["request_id"],
        "artifact_id": artifact, "revision": 1,
    }:
        raise RuntimeError("初版の受付が保存要求と一致しない")

    # 実際の候補と保存時の引用が同時に誤っても検出できるよう、架空例から復元する。
    candidates = fixture("read_work.response")["result"]["candidates"]
    for row in candidates:
        row["checked_at"] = utc_timestamp(row["checked_at"])
        for item in row["evidence"]:
            item["acquired_at"] = utc_timestamp(item["acquired_at"])
    candidate, = (row for row in candidates if row["candidate_id"] == save["draft"]["candidate_id"])
    cited = []
    for version in save["draft"]["source_versions"]:
        evidence, = (item for item in candidate["evidence"] if item["source"] == version)
        cited.append(evidence)
    research = fixture("request_research.request")
    expected = {"status": "ok", "result": {
        "operation": read["operation"], "scope": read["scope"], "target": research["target"],
        "period": research["period"], "metrics": [], "candidates": candidates,
        "drafts": [{
            "artifact_id": artifact, "revision": 1, "draft": save["draft"],
            "cited_sources": cited, "cited_metrics": [],
        }],
    }}
    actual, _, _ = timed_post(lab, read, "予備読取")
    if actual != expected:
        raise RuntimeError("仕事・比較候補・出典・下書き・保存時の引用が架空例と一致しない")
    return expected


def analysis_metrics(intervals, cpu_ns, peak_rss_kib):
    return {
        **latencies(intervals), "rows_per_summary": ROWS,
        "cpu_ms_per_summary": round(cpu_ns / (len(intervals) * 1_000_000), 3),
        "worker_peak_rss_kib": peak_rss_kib,
    }


def storage_metrics(lab, versions):
    storage = json.loads(lab.sql("""
        SELECT json_build_object(
            'draft_revisions', (SELECT count(*) FROM strait.artifact_revisions),
            'draft_receipts', (SELECT count(*) FROM strait.draft_receipts),
            'draft_jsonb_bytes', (SELECT sum(pg_column_size(content)) FROM strait.artifact_revisions),
            'contacts', (SELECT count(*) FROM strait_lab.contact_events),
            'outbox_jobs', (SELECT count(*) FROM strait_jobs.outbox),
            'database_bytes', pg_database_size(current_database()));
    """))
    if (storage["draft_revisions"] != versions or storage["draft_receipts"] != versions
            or storage["contacts"] != 0 or storage["outbox_jobs"] != 0 or not storage["draft_jsonb_bytes"]):
        raise RuntimeError("下書きの保存版・受付・接触・外部ジョブの状態が期待値と一致しない")
    return storage


def revisions(original):
    first, = original["result"]["drafts"]
    save = fixture("save_draft.request")
    artifact = first["artifact_id"]
    for base in range(1, REVISIONS + 1):
        request = {
            **save, "request_id": uid(0x810 + base),
            "target": {"mode": "revise", "artifact_id": artifact, "revision": base},
            "draft": {**first["draft"], "proposal": f"架空の予約案内を改訂 {base}"},
        }
        expected = {"status": "ok", "result": {
            "operation": "save_draft", "scope": save["scope"], "request_id": request["request_id"],
            "artifact_id": artifact, "revision": base + 1,
        }}
        yield request, expected


def check_restart(lab, read, original, changes):
    # 改訂時の応答を受け取れなかった想定で、最新から逆順に同一要求を送る。
    for request, receipt in reversed(changes):
        if timed_post(lab, request, "再起動後の再送")[0] != receipt:
            raise RuntimeError("再起動後の再送で最初の受付を確認できなかった")
        changed = {**request, "draft": {**request["draft"], "proposal": "内容違いの要求"}}
        if timed_post(lab, changed, "再起動後の競合確認")[0] != {"status": "error", "code": "conflict"}:
            raise RuntimeError("同じ要求 ID での異なる改訂を拒否できなかった")
    first, = original["result"]["drafts"]
    history = [first] + [{**first, "draft": request["draft"], "revision": receipt["result"]["revision"]}
                         for request, receipt in changes]
    expected = {**original, "result": {**original["result"], "drafts": history}}
    if timed_post(lab, read, "再起動後の履歴読取")[0] != expected:
        raise RuntimeError("再起動後の営業と保存した全版の本文・引用が一致しない")


def http_peak_kib(status):
    records = [line.split() for line in status.splitlines() if line.startswith("VmHWM:")]
    match records:
        case [["VmHWM:", value, "kB"]] if value.isdecimal() and int(value) > 0:
            return int(value)
    raise RuntimeError("HTTP の最大常駐量を確認できない")


@contextmanager
def http_session(lab, peaks):
    # 試験自身の起動スレッドが追加した HTTP の子だけを対象にする。
    children = Path("/proc/thread-self/children")
    if peaks is not None:
        before = set(children.read_text().split())
    with lab.http():
        if peaks is not None:
            added = set(children.read_text().split()) - before
            if len(added) != 1:
                raise RuntimeError("この試験で起動した HTTP を一意に確認できない")
            process = Path("/proc") / added.pop()

        def record(stage):
            if peaks is not None:
                if not (process / "exe").samefile(lab.path / "strait-local"):
                    raise RuntimeError("HTTP の実行ファイルが試験対象と異なる")
                peaks[stage] = http_peak_kib((process / "status").read_text())

        yield record


def measure(lab, *, http_memory=False):
    read = fixture("read_work.request")
    peaks = {} if http_memory else None
    with http_session(lab, peaks) as record:
        original = prepare_read(lab, read)
        baseline = [measure_post(lab, read, original, trial) for trial in range(1, TRIALS + 1)]
        record("after_read_only")
        mixed, analysis = mixed_posts(lab, [(read, original)] * TRIALS)
        overlapping = overlap_only(mixed, analysis[0])
        record("after_mixed_read")
        storage = storage_metrics(lab, 1)

        changes = list(revisions(original))
        # 改訂直後に同じ要求を再送する。初回と再送は別々に計測する。
        requests = [pair for pair in changes for _ in range(2)]
        intervals, during_write = mixed_posts(lab, requests)
        writes, retries = intervals[::2], intervals[1::2]
        write_overlap = overlap_only(writes, during_write[0])
        retry_overlap = overlap_only(retries, during_write[0])
        record("after_revisions_and_retries")

    with http_session(lab, peaks) as record:
        check_restart(lab, read, original, changes)
        record("new_server_after_restart_checks")
    return {
        **({"http_server_peak_rss_kib": peaks} if peaks is not None else {}),
        "read_deadline_s": POST_DEADLINE_S,
        "analysis_process_deadline_s": MIXED_DEADLINE_S,
        "http_read_only": latencies(baseline),
        "http_mixed": latencies(mixed),
        "http_overlapping_analysis": latencies(overlapping),
        "analysis": analysis_metrics(*analysis),
        "storage": storage,
        "revision_run": {
            "post_deadline_s": POST_DEADLINE_S,
            "http_revise": latencies(writes), "http_retry": latencies(retries),
            "overlapping_revise": latencies(write_overlap), "overlapping_retry": latencies(retry_overlap),
            "analysis": analysis_metrics(*during_write),
            "storage_after_restart": storage_metrics(lab, len(changes) + 1),
        },
        "unit_cost": None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, help="ビルド済み strait-local のあるディレクトリ")
    parser.add_argument("--http-memory", action="store_true",
                        help="Linux の /proc で試験用 HTTP の起動後の最大常駐量も調べる")
    args = parser.parse_args()
    with laboratory(args.binaries) as lab:
        metrics = measure(lab, http_memory=args.http_memory)
    print(json.dumps(metrics, indent=2))
