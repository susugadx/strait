from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from strait_analysis import Evidence, Features, LabeledExample, Scope, classify


SCOPE = Scope("business-example", "marketing", "work-example", "JP")


def at(day):
    return datetime(2026, 5, day, tzinfo=timezone.utc)


def features(term, *tokens, available_at=at(1)):
    return Features(SCOPE, term, frozenset(tokens), available_at, Evidence(f"特徴-{term}", 1))


def example(term, label, *tokens, available_at=at(1), label_available_at=at(2)):
    return LabeledExample(
        features(term, *tokens, available_at=available_at),
        label,
        label_available_at,
        Evidence(f"ラベル-{term}", 1),
    )


class ClassificationTests(unittest.TestCase):
    def test_feature_label_and_classification_use_fixed_utc(self):
        when = at(2).replace(tzinfo=timezone(timedelta(0), "地方時"), fold=1)
        ref = example("比較例", "施設", "予約", available_at=when, label_available_at=when)
        result = classify(features("対象", "予約"), (ref,), as_of=when)
        self.assertEqual(result.label, "施設")
        for stamp in (ref.features.available_at, ref.label_available_at, result.as_of):
            self.assertIs(stamp.tzinfo, timezone.utc)
            self.assertEqual(stamp.fold, 0)

    def test_target_features_and_labels_require_independent_evidence(self):
        ref = example("比較例", "施設", "予約")
        for missing in (None, "出典版なし"):
            with self.assertRaises(ValueError):
                replace(ref.features, evidence=missing)
            with self.assertRaises(ValueError):
                replace(ref, label_evidence=missing)
        with self.assertRaises(ValueError):
            replace(ref.features, scope=None)
        with self.assertRaises(ValueError):
            replace(ref, features=None)

    def test_only_independently_available_features_and_labels_can_classify_new_target(self):
        target = features("架空リハーサル室", "楽器", "練習", "予約")
        reference = example("架空練習室", "施設", "楽器", "練習")
        future_label = example("架空機材屋", "機材", *target.tokens, label_available_at=at(5))
        future_features = example("架空の別事例", "事例", *target.tokens, available_at=at(6))
        self_label = example(target.term, "自己照合", *target.tokens)
        references = (future_label, future_features, reference, self_label, reference)
        early = classify(target, references, as_of=at(2))
        self.assertEqual((early.label, early.considered_count, early.closest), ("施設", 1, (reference,)))
        self.assertAlmostEqual(early.similarity, 2 / 3)
        self.assertEqual(early.target_evidence, target.evidence)
        self.assertEqual(early.closest[0].label_evidence, reference.label_evidence)

        on_boundary = classify(target, references, as_of=at(5))
        self.assertEqual(
            (on_boundary.label, on_boundary.considered_count, on_boundary.closest),
            ("機材", 2, (future_label,)),
        )
        known_earlier = replace(future_label, label_available_at=at(2))
        self.assertEqual(classify(target, (known_earlier,), as_of=at(2)).label, "機材")

    def test_replay_keeps_competitors_and_excludes_unavailable_examples(self):
        target = features("対象", "楽器", "練習")
        match = example("同種", "施設", "楽器", "練習")
        second = example("別種", "機材", "楽器")
        later = example("後日確定", "機材", "楽器", "練習", label_available_at=at(4))
        current = classify(target, (second, later, match, match), as_of=at(3), minimum_similarity=0.9)
        self.assertEqual(current.target, target)
        self.assertEqual(current.closest, (match,))
        self.assertEqual(set(current.examples), {match, second})
        self.assertEqual(current.considered_count, 2)
        self.assertEqual(
            classify(current.target, current.examples, as_of=current.as_of,
                     minimum_similarity=current.minimum_similarity),
            current,
        )
        revised = classify(target, (match, second, later), as_of=at(5))
        self.assertEqual(revised.reason, "ambiguous_label")
        self.assertEqual(current.label, "施設")

    def test_low_similarity_and_disagreeing_nearest_labels_are_pending(self):
        target = features("架空文書", "楽器", "練習")
        facility = example("施設の例", "施設", "楽器")
        equipment = example("機材の例", "機材", "楽器")
        pending = classify(target, (facility, equipment), as_of=at(3))
        reversed_result = classify(target, (equipment, facility), as_of=at(3))
        self.assertIsNone(pending.label)
        self.assertEqual((pending.similarity, pending.reason), (0.5, "ambiguous_label"))
        self.assertEqual(pending, reversed_result)

        confirmed = classify(target, (facility, replace(equipment, label="施設")), as_of=at(3))
        self.assertEqual(confirmed.label, "施設")
        weak = classify(target, (facility,), as_of=at(3), minimum_similarity=0.6)
        self.assertEqual((weak.label, weak.reason), (None, "low_similarity"))

        five = features("別の架空文書", "a", "b", "c", "d", "e")
        four = example("比較対象", "施設", "a", "b", "c", "d")
        boundary = classify(five, (four,), as_of=at(3), minimum_similarity=0.8)
        self.assertEqual((boundary.label, boundary.similarity), ("施設", 0.8))

    def test_pending_excludes_future_target_evidence_and_rejects_mixed_work(self):
        available = features("架空の対象", "楽器")
        future = replace(available, available_at=at(4))
        reference = example("架空の根拠", "施設", "楽器")
        pending = classify(future, (reference,), as_of=at(3))

        self.assertEqual((pending.term, pending.reason), (future.term, "target_features_unavailable"))
        self.assertIsNone(pending.target_evidence)
        self.assertIsNone(pending.target)
        self.assertEqual(pending.examples, ())
        self.assertEqual(pending.closest, ())
        self.assertEqual(classify(available, (), as_of=at(3)).reason, "no_labeled_features")

        other = replace(reference, features=replace(reference.features, scope=replace(SCOPE, work_id="別の仕事")))
        with self.assertRaisesRegex(ValueError, "scope mismatch"):
            classify(available, (other,), as_of=at(3))
        conflicting = replace(reference, label="異なるラベル")
        with self.assertRaisesRegex(ValueError, "one fixed"):
            classify(available, (reference, conflicting), as_of=at(3))
