"""合成観測と仮想時刻だけで行う通知の隔離演習。"""
from contextlib import closing
from itertools import product
from multiprocessing import get_context
from pathlib import Path
from sqlite3 import SQLITE_BUSY, IntegrityError, OperationalError, connect
from tempfile import TemporaryDirectory
from unittest import TestCase, main

CAUSES = ("heartbeat", "capacity", "backup")
HEALTHY = (("heartbeat", 0, None), ("capacity", 0, 8), ("backup", 0, 0))
FAULTS = (("capacity", 5, 3), ("backup", 5, 1))


def severity(cause, now, observed_at, value):
    if cause == "heartbeat":
        age = now - observed_at
        return int(age >= 5) + int(age >= 10)
    if cause == "capacity":
        return int(value <= 3) + int(value <= 1)
    return min(value, 2)


def begin_check(db, contention):
    statement = "BEGIN IMMEDIATE"
    if contention is None:
        db.execute(statement)
        return
    position, locked, collided = contention
    if position == 0:
        db.execute(statement)
        locked.set()
        if not collided.wait(timeout=10):
            raise TimeoutError("後続の書き込み競合を確認できなかった")
        return

    if not locked.wait(timeout=10):
        raise TimeoutError("先行の書き込み取引を確認できなかった")
    # 最初だけ即時失敗にし、同じ接続で通常の待機に戻してから再試行する。
    db.execute("PRAGMA busy_timeout = 0")
    try:
        db.execute(statement)
    except OperationalError as error:
        if error.sqlite_errorcode != SQLITE_BUSY:
            raise
    else:
        raise AssertionError("先行取引と競合せず書き込みを開始した")
    db.execute("PRAGMA busy_timeout = 5000")
    collided.set()
    db.execute(statement)


def record_active_alarm(db, now, cause, observed_at, level, notified, due):
    # 期限の行にはこの確認時刻に入る前の通知段階を保持する。復旧後の初回は別の異常。
    if notified:
        current = db.execute(
            """
            SELECT rowid, observed_at, deadline_baseline FROM notices
            WHERE checked_at = ? AND cause = ? ORDER BY observed_at DESC LIMIT 1
            """,
            (now, cause),
        ).fetchone()
        if current and current[2] is not None:
            row_id, previous_observation, baseline = current
            if observed_at > previous_observation:
                reason = "worsened" if level > baseline else "hold_expired"
                db.execute(
                    "UPDATE notices SET observed_at = ?, reason = ?, level = ? WHERE rowid = ?",
                    (observed_at, reason, level, row_id),
                )
                return level
            return notified

    if not notified:
        reason = "initial"
    elif level > notified:
        reason = "worsened"
    elif due:
        reason = "hold_expired"
    else:
        return notified
    db.execute(
        "INSERT INTO notices VALUES (?, ?, ?, ?, ?, ?)",
        (now, cause, observed_at, reason, level, notified if due else None),
    )
    return level


def accept_check(db, now, postpone_until):
    last = db.execute("SELECT checked_at, last_hold_at FROM exercise_clock").fetchone()
    if last is not None and now < last[0]:
        # 時刻を巻き戻さず、古い保留だけを捨てる。観測の新旧は原因ごとに判定する。
        return last[0], None

    last_hold_at = last[1] if last is not None else None
    if postpone_until is not None and postpone_until > now and last_hold_at != now:
        # 同じ確認時刻の一括保留は1指示。全原因が正常でも受理を記録する。
        last_hold_at = now
    else:
        postpone_until = None
    db.execute("""
        INSERT INTO exercise_clock VALUES (1, ?, ?)
        ON CONFLICT (id) DO UPDATE SET
            checked_at = excluded.checked_at, last_hold_at = excluded.last_hold_at
    """, (now, last_hold_at))
    return now, postpone_until


def accepted_samples(observed_at, value, samples):
    # 到着順で受理する。既に受理した復旧は、同じ確認に再発が続いても取り消さない。
    changed = False
    for at, sample in samples:
        if observed_at is None or at > observed_at:
            observed_at = at
            changed = True
            yield at, sample
    if not changed:
        # 新しい観測がなくても、心拍の経過時間と保留期限を判定する。
        yield observed_at, value


def check_alarms(path, now, observations=(), postpone_until=None, contention=None):
    with closing(connect(path)) as db, db:
        # 状態を読む前に書き込みを直列化し、模擬通知と状態を一度に確定する。
        begin_check(db, contention)
        now, postpone_until = accept_check(db, now, postpone_until)
        saved = {
            cause: state for cause, *state in db.execute(
                "SELECT cause, observed_at, value, hold_until, notified_level FROM alarms"
            )
        }
        grouped = {cause: [] for cause in saved}
        for cause, at, sample in observations:
            grouped.setdefault(cause, []).append((at, sample))

        for cause, samples in grouped.items():
            observed_at, value, hold, notified = saved.get(cause, (None, None, None, 0))
            for observed_at, value in accepted_samples(observed_at, value, samples):
                level = severity(cause, now, observed_at, value)
                if level == 0:
                    hold, notified = None, 0
                    continue
                due = hold is not None and now >= hold
                notified = record_active_alarm(db, now, cause, observed_at, level, notified, due)
                if due:
                    hold = None

            # 一括保留は全観測を反映した時点で続いている異常だけに掛ける。
            if notified and postpone_until is not None:
                hold = postpone_until
            db.execute(
                """
                INSERT INTO alarms (cause, observed_at, value, hold_until, notified_level)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (cause) DO UPDATE SET
                    observed_at = excluded.observed_at, value = excluded.value,
                    hold_until = excluded.hold_until, notified_level = excluded.notified_level
                """,
                (cause, observed_at, value, hold, notified),
            )


class NotificationExercise(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(prefix="strait-notifications-"))
        self.path = Path(directory) / "exercise.db"
        with closing(connect(self.path)) as db:
            db.executescript(
                """
                CREATE TABLE exercise_clock (
                    id INTEGER PRIMARY KEY CHECK (id = 1), checked_at INTEGER NOT NULL, last_hold_at INTEGER
                );
                CREATE TABLE alarms (
                    cause TEXT PRIMARY KEY, observed_at INTEGER NOT NULL, value INTEGER,
                    hold_until INTEGER, notified_level INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE notices (
                    checked_at INTEGER NOT NULL, cause TEXT NOT NULL, observed_at INTEGER NOT NULL,
                    reason TEXT NOT NULL, level INTEGER NOT NULL, deadline_baseline INTEGER,
                    PRIMARY KEY (checked_at, cause, observed_at)
                );
                """
            )

    def check(self, now, observations=(), postpone_until=None, *, processes=1):
        with closing(connect(self.path)) as db:
            before = db.execute("SELECT coalesce(max(rowid), 0) FROM notices").fetchone()[0]
            self.assertIn(processes, (1, 2))
            context = get_context("spawn")
            signals = (context.Event(), context.Event()) if processes == 2 else None
            workers = []
            try:
                for position in range(processes):
                    contention = (position, *signals) if signals else None
                    worker = context.Process(
                        target=check_alarms, args=(self.path, now, observations, postpone_until, contention)
                    )
                    worker.start()
                    workers.append(worker)
                for worker in workers:
                    worker.join(timeout=15)
                    self.assertEqual(worker.exitcode, 0, f"仮想時刻 {now} の子プロセス")
                if signals:
                    self.assertTrue(all(event.is_set() for event in signals), "書き込み競合の証拠がない")
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                    if worker.is_alive():
                        worker.kill()
                        worker.join(timeout=5)
                    worker.close()
            # 新規行の原因、理由、レベルを照合し、件数の一致だけで成功にしない。
            return db.execute(
                "SELECT cause, reason, level FROM notices WHERE rowid > ? ORDER BY cause",
                (before,),
            ).fetchall()

    def initial_faults(self):
        self.assertEqual(self.check(0, HEALTHY), [])
        self.assertEqual(self.check(4), [])
        self.assertEqual(self.check(5, FAULTS), sorted((cause, "initial", 1) for cause in CAUSES))

    def test_hold_deadline_after_restart(self):
        self.initial_faults()
        self.assertEqual(self.check(6, postpone_until=8), [])
        self.assertEqual(self.check(7), [])
        self.assertEqual(
            self.check(8, processes=2),
            sorted((cause, "hold_expired", 1) for cause in CAUSES),
        )
        self.assertEqual(self.check(8, FAULTS), [])
        self.assertEqual(self.check(9), [])

    def test_delayed_check_does_not_reset_hold(self):
        self.initial_faults()
        self.assertEqual(self.check(6, postpone_until=8), [])
        self.assertEqual(self.check(4, postpone_until=12), [])
        self.assertEqual(self.check(5), [])
        self.assertEqual(self.check(7), [])
        self.assertEqual(
            self.check(8, processes=2),
            sorted((cause, "hold_expired", 1) for cause in CAUSES),
        )
        self.assertEqual(self.check(8), [])

    def test_delayed_check_can_carry_a_newer_heartbeat(self):
        self.assertEqual(self.check(0, (("heartbeat", 0, None),)), [])
        self.assertEqual(self.check(5, postpone_until=8), [("heartbeat", "initial", 1)])
        self.assertEqual(self.check(6), [])
        self.assertEqual(self.check(4, (("heartbeat", 1, None),)), [])
        with closing(connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT observed_at, hold_until, notified_level FROM alarms").fetchall(),
                [(1, 8, 1)],
            )
        # 受理済みの時刻6から見ても新しい心拍なら、正常復帰して保留が解除される。
        self.assertEqual(self.check(4, (("heartbeat", 4, None),)), [])
        self.assertEqual(self.check(8), [])
        self.assertEqual(self.check(9), [("heartbeat", "initial", 1)])

    def test_worsening_recovery_and_recurrence(self):
        self.initial_faults()
        self.assertEqual(self.check(6, postpone_until=17), [])
        self.assertEqual(
            self.check(7, (("capacity", 7, 1), ("backup", 7, 2))),
            [("backup", "worsened", 2), ("capacity", "worsened", 2)],
        )
        self.assertEqual(self.check(9), [])
        self.assertEqual(self.check(10), [("heartbeat", "worsened", 2)])
        self.assertEqual(
            self.check(11, (("heartbeat", 11, None), ("capacity", 11, 8), ("backup", 11, 0))), []
        )
        self.assertEqual(
            self.check(12, (("heartbeat", 0, None), ("capacity", 7, 1), ("backup", 11, 2))), []
        )
        self.assertEqual(
            self.check(16, (("capacity", 16, 3), ("backup", 16, 1))),
            sorted((cause, "initial", 1) for cause in CAUSES),
        )
        self.assertEqual(self.check(17), [])

    def test_failed_second_notice_preserves_all_three_holds_for_retry(self):
        self.initial_faults()
        self.assertEqual(self.check(6, postpone_until=8), [])
        # 原因の処理順には依存せず、期限に2件目を書き込んだ時点で失敗させる。
        with closing(connect(self.path)) as db:
            db.execute("""
                CREATE TRIGGER fail_second AFTER INSERT ON notices
                WHEN NEW.checked_at = 8 AND (SELECT count(*) FROM notices WHERE checked_at = 8) = 2
                BEGIN
                    SELECT RAISE(ABORT, 'second notice interrupted');
                END
            """)
        with self.assertRaisesRegex(IntegrityError, "second notice interrupted"):
            check_alarms(self.path, 8)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notices").fetchone(), (3,))
            self.assertEqual(db.execute("SELECT checked_at FROM exercise_clock").fetchone(), (6,))
            self.assertEqual(
                db.execute("SELECT cause, hold_until, notified_level FROM alarms ORDER BY cause").fetchall(),
                sorted((cause, 8, 1) for cause in CAUSES),
            )
        self.assertEqual(
            self.check(9, processes=2),
            sorted((cause, "hold_expired", 1) for cause in CAUSES),
        )
        self.assertEqual(self.check(9), [])
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notices").fetchone(), (6,))

    def test_new_observations_at_one_check_time(self):
        self.assertEqual(self.check(7, (("capacity", 5, 3),)), [("capacity", "initial", 1)])
        newer = (("capacity", 7, 1),)
        self.assertEqual(self.check(7, newer, processes=2), [("capacity", "worsened", 2)])
        self.assertEqual(self.check(7, newer, postpone_until=7), [])
        self.assertEqual(self.check(7, (("capacity", 6, 8),)), [])
        with closing(connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT checked_at, cause, observed_at, level FROM notices ORDER BY rowid").fetchall(),
                [(7, "capacity", 5, 1), (7, "capacity", 7, 2)],
            )
            self.assertEqual(
                db.execute("SELECT observed_at, value, notified_level FROM alarms").fetchall(),
                [(7, 1, 2)],
            )

    def test_replayed_hold_cannot_follow_recurrence(self):
        self.assertEqual(self.check(8, FAULTS, 12), [("backup", "initial", 1), ("capacity", "initial", 1)])
        self.assertEqual(self.check(8, (("capacity", 6, 8),)), [])
        self.assertEqual(self.check(8, (("capacity", 7, 3),)), [("capacity", "initial", 1)])
        self.assertEqual(self.check(8, FAULTS, 12), [])
        self.assertEqual(self.check(8, (("capacity", 8, 1),), 12, processes=2), [("capacity", "worsened", 2)])
        self.assertEqual(self.check(12), [("backup", "hold_expired", 1)])
        self.assertEqual(self.check(13, postpone_until=15), [])
        self.assertEqual(self.check(15), [("backup", "hold_expired", 1), ("capacity", "hold_expired", 2)])

    def test_hold_while_healthy_is_not_applied_to_a_later_fault(self):
        self.assertEqual(self.check(8, (("capacity", 6, 8),), 12), [])
        self.assertEqual(self.check(8, (("capacity", 7, 3),)), [("capacity", "initial", 1)])
        self.assertEqual(self.check(8, postpone_until=12), [])
        self.assertEqual(self.check(12), [])

    def test_recovery_in_a_batch_ends_only_the_recovered_alarm(self):
        self.check(5, FAULTS, 12)
        batch = (("capacity", 8, 8), ("backup", 9, 1), ("capacity", 9, 3))
        self.assertEqual(self.check(10, batch, processes=2), [("capacity", "initial", 1)])
        self.assertEqual(self.notices_at(10), [("capacity", 9, "initial", 1)])
        self.assertEqual(self.check(10, batch), [])
        self.assertEqual(self.check(12), [("backup", "hold_expired", 1)])

    def test_stale_recovery_in_a_batch_does_not_end_the_alarm(self):
        self.check(5, (("capacity", 5, 3),), 12)
        batch = (("capacity", 9, 3), ("capacity", 8, 8))
        self.assertEqual(self.check(10, batch), [])
        self.assertEqual(self.check(12), [("capacity", "hold_expired", 1)])

    def test_new_hold_applies_after_batched_recurrence_at_deadline(self):
        self.check(5, FAULTS, 10)
        batch = (("capacity", 8, 8), ("capacity", 9, 3), ("backup", 10, 0))
        self.assertEqual(self.check(10, batch, 14), [("capacity", "initial", 1)])
        self.assertEqual(self.check(10, batch, 14), [])
        self.assertEqual(self.check(14), [("capacity", "hold_expired", 1)])

    def test_failed_check_does_not_consume_hold(self):
        capacity = (("capacity", 5, 3),)
        with closing(connect(self.path)) as db:
            db.execute("""
                CREATE TRIGGER fail_first BEFORE INSERT ON notices
                BEGIN
                    SELECT RAISE(ABORT, 'first notice interrupted');
                END
            """)
        with self.assertRaisesRegex(IntegrityError, "first notice interrupted"):
            check_alarms(self.path, 8, capacity, 12)
        with closing(connect(self.path)) as db:
            self.assertIsNone(db.execute("SELECT * FROM exercise_clock").fetchone())
            self.assertIsNone(db.execute("SELECT * FROM alarms").fetchone())
            db.execute("DROP TRIGGER fail_first")
        self.assertEqual(self.check(8, capacity, 12, processes=2), [("capacity", "initial", 1)])
        self.assertEqual(self.check(12), [("capacity", "hold_expired", 1)])

    def test_new_hold_preserves_due_notice(self):
        self.assertEqual(self.check(5, (("capacity", 5, 3),)), [("capacity", "initial", 1)])
        self.assertEqual(self.check(6, postpone_until=8), [])
        expired = [("capacity", "hold_expired", 1)]
        self.assertEqual(self.check(8, postpone_until=12, processes=2), expired)
        self.assertEqual(self.check(8, postpone_until=12), [])
        self.assertEqual(self.check(11), [])
        self.assertEqual(self.check(12, processes=2), expired)
        self.assertEqual(self.check(12, postpone_until=12), [])

    def notices_at(self, now):
        with closing(connect(self.path)) as db:
            return db.execute(
                "SELECT cause, observed_at, reason, level FROM notices WHERE checked_at = ? ORDER BY rowid",
                (now,),
            ).fetchall()

    def test_latest_observation_at_deadline_uses_pre_deadline_level(self):
        # 同じ段階でも別の観測。2段階の全組み合わせを両順で照合する。
        for baseline, earlier, latest, reverse, batched in product((1, 2), (1, 2), (1, 2), (False, True), (False, True)):
            with self.subTest(baseline=baseline, earlier=earlier, latest=latest, reverse=reverse, batched=batched):
                with closing(connect(self.path)) as db, db:
                    for statement in ("DELETE FROM notices", "DELETE FROM alarms", "DELETE FROM exercise_clock"):
                        db.execute(statement)
                check_alarms(self.path, 5, (("backup", 5, baseline),), 8)
                rows = (("backup", 7, earlier), ("backup", 8, latest))
                if reverse:
                    rows = rows[::-1]
                if batched:
                    check_alarms(self.path, 8, rows)
                else:
                    for row in rows:
                        check_alarms(self.path, 8, (row,))
                expected = "worsened" if latest > baseline else "hold_expired"
                self.assertEqual(self.notices_at(8), [("backup", 8, expected, latest)])
                check_alarms(self.path, 9, (("backup", 9, 2),))
                subsequent = [("backup", 9, "worsened", 2)] if latest == 1 else []
                self.assertEqual(self.notices_at(9), subsequent)

    def test_expiry_then_worsening_at_same_time(self):
        self.assertEqual(self.check(5, (("capacity", 5, 3),), 8), [("capacity", "initial", 1)])
        self.assertEqual(self.check(8, postpone_until=12), [("capacity", "hold_expired", 1)])
        # 確定済みの1行を更新するため、追加行はない。更新後の内容を別に照合する。
        self.assertEqual(self.check(8, (("capacity", 8, 1),), processes=2), [])
        self.assertEqual(self.notices_at(8), [("capacity", 8, "worsened", 2)])
        self.assertEqual(self.check(11), [])
        self.assertEqual(self.check(12), [("capacity", "hold_expired", 2)])

    def test_worsening_before_separate_expiry_check(self):
        self.assertEqual(self.check(5, (("capacity", 5, 3),), 8), [("capacity", "initial", 1)])
        self.assertEqual(self.check(8, (("capacity", 8, 1),)), [("capacity", "worsened", 2)])
        self.assertEqual(self.check(8, postpone_until=12), [])
        self.assertEqual(self.notices_at(8), [("capacity", 8, "worsened", 2)])
        self.assertEqual(self.check(12), [("capacity", "hold_expired", 2)])

    def test_recurrence_keeps_previous_expiry_at_same_time(self):
        self.assertEqual(self.check(5, (("capacity", 5, 3),), 8), [("capacity", "initial", 1)])
        self.assertEqual(self.check(8), [("capacity", "hold_expired", 1)])
        self.assertEqual(self.check(8, (("capacity", 6, 8),)), [])
        self.assertEqual(self.check(8, (("capacity", 7, 3),)), [("capacity", "initial", 1)])
        self.assertEqual(self.check(8, (("capacity", 8, 1),)), [("capacity", "worsened", 2)])
        self.assertEqual(self.notices_at(8), [
            ("capacity", 5, "hold_expired", 1),
            ("capacity", 7, "initial", 1),
            ("capacity", 8, "worsened", 2),
        ])

    def test_worsening_at_deadline_notifies_once(self):
        self.initial_faults()
        self.assertEqual(self.check(6, postpone_until=10), [])
        self.assertEqual(
            self.check(10),
            [("backup", "hold_expired", 1), ("capacity", "hold_expired", 1),
             ("heartbeat", "worsened", 2)],
        )
        self.assertEqual(self.check(11), [])


if __name__ == "__main__":
    main()
