"""確認済みの例と特徴が似た対象を、根拠付きで仮分類する。"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from .observations import Evidence, Scope, fixed_utc, require_number, require_text


@dataclass(frozen=True)
class Features:
    scope: Scope
    term: str
    tokens: frozenset[str]
    available_at: datetime
    evidence: Evidence

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.evidence, Evidence):
            raise ValueError("expected feature scope and evidence")
        require_text(self.term)
        object.__setattr__(self, "available_at", fixed_utc(self.available_at))
        if not isinstance(self.tokens, frozenset):
            raise ValueError("expected a frozen set of comparable tokens")
        for token in self.tokens:
            require_text(token)


@dataclass(frozen=True)
class LabeledExample:
    features: Features
    label: str
    label_available_at: datetime
    label_evidence: Evidence

    def __post_init__(self) -> None:
        if not isinstance(self.features, Features) or not isinstance(self.label_evidence, Evidence):
            raise ValueError("expected features and label evidence")
        require_text(self.label)
        object.__setattr__(self, "label_available_at", fixed_utc(self.label_available_at))


@dataclass(frozen=True)
class Classification:
    scope: Scope
    term: str
    as_of: datetime
    minimum_similarity: float
    label: str | None
    target: Features | None = None
    examples: tuple[LabeledExample, ...] = ()
    similarity: float | None = None
    closest: tuple[LabeledExample, ...] = ()
    reason: str | None = None
    kind: str = "inferred_label"
    method: str = "jaccard_nearest_label_v1"

    @property
    def considered_count(self) -> int:
        return len(self.examples)

    @property
    def target_evidence(self) -> Evidence | None:
        return self.target.evidence if self.target else None


def classify(
    target: Features,
    examples: tuple[LabeledExample, ...],
    *,
    as_of: datetime,
    minimum_similarity: float = 0.5,
) -> Classification:
    if not isinstance(target, Features):
        raise ValueError("expected classification target")
    as_of = fixed_utc(as_of)
    require_number(minimum_similarity)
    if not 0 < minimum_similarity <= 1:
        raise ValueError("expected similarity threshold greater than 0 and at most 1")

    known: dict[str, LabeledExample] = {}
    for example in examples:
        if not isinstance(example, LabeledExample):
            raise ValueError("expected labeled example")
        ref = example.features
        if ref.scope != target.scope:
            raise ValueError("classification scope mismatch")
        if ref.term == target.term or max(ref.available_at, example.label_available_at) > as_of:
            continue
        if known.setdefault(ref.term, example) != example:
            raise ValueError("expected one fixed labeled example per term")

    metadata = target.scope, target.term, as_of, minimum_similarity
    if target.available_at > as_of:
        return Classification(*metadata, None, reason="target_features_unavailable")
    if not target.tokens:
        return Classification(*metadata, None, target, reason="target_features_unavailable")

    scores = {}
    for term, example in known.items():
        tokens = example.features.tokens
        if tokens:
            scores[term] = Fraction(len(target.tokens & tokens), len(target.tokens | tokens))
    if not scores:
        return Classification(*metadata, None, target, reason="no_labeled_features")

    best_score = max(scores.values())
    closest = tuple(known[term] for term in sorted(scores) if scores[term] == best_score)
    similarity = float(best_score)
    labels = {example.label for example in closest}
    reason = None
    if similarity < minimum_similarity:
        reason = "low_similarity"
    elif len(labels) != 1:
        reason = "ambiguous_label"
    return Classification(
        *metadata,
        label=closest[0].label if reason is None else None,
        target=target,
        examples=tuple(known[term] for term in sorted(scores)),
        similarity=similarity,
        closest=closest,
        reason=reason,
    )
