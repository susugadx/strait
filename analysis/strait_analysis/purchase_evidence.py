"""事業案の一つの版について、元の取引ごとに支払いの根拠をたどる。"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, get_args

from .observations import Evidence, Scope, fixed_utc, require_text


Stage = Literal["complaint", "workaround", "search", "budget", "similar_payment", "paid_trial", "renewal", "unknown"]
Kind = Literal[Stage, "discount_request", "job", "notice", "award", "contract", "bundle"]
AmountKind = Literal["requested_price", "salary", "advertised", "award", "contract", "budget", "paid"]


@dataclass(frozen=True)
class Amount:
    value: Decimal
    currency: str
    meaning: AmountKind

    def __post_init__(self) -> None:
        require_text(self.currency)
        if not isinstance(self.value, Decimal) or not self.value.is_finite() or self.value < 0:
            raise ValueError("expected nonnegative amount")
        if self.meaning not in get_args(AmountKind) or (self.meaning == "paid" and self.value == 0):
            raise ValueError("invalid amount meaning or payment")


# 金額が書かれていても、募集額、予算、契約額、決済額を相互に読み替えない。
_AMOUNT_BY_KIND = {
    "discount_request": "requested_price", "job": "salary", "notice": "advertised",
    "award": "award", "contract": "contract", "bundle": "contract", "budget": "budget",
    "similar_payment": "paid", "paid_trial": "paid", "renewal": "paid",
}


@dataclass(frozen=True)
class Fact:
    """元の公募・契約・決済の識別子を使う。掲載先の識別子は含めない。"""

    original_id: str | None
    buyer_id: str | None
    subject: str | None
    kind: Kind
    user_role: str | None = None
    decision_role: str | None = None
    region: str | None = None
    observed_at: datetime | None = None
    amount: Amount | None = None
    burden: str | None = None

    def __post_init__(self) -> None:
        for value in (self.original_id, self.buyer_id, self.subject, self.user_role,
                      self.decision_role, self.region, self.burden):
            if value is not None:
                require_text(value)
                if value.strip() != value:
                    raise ValueError("expected normalized identifier or subject")
        if self.kind not in get_args(Kind):
            raise ValueError("unknown transaction kind")
        if self.amount is not None and (
            not isinstance(self.amount, Amount) or self.amount.meaning != _AMOUNT_BY_KIND.get(self.kind)
        ):
            raise ValueError("amount does not match evidence")
        if self.observed_at is not None:
            object.__setattr__(self, "observed_at", fixed_utc(self.observed_at))


@dataclass(frozen=True)
class Extraction:
    """一つの出典版を確認した全明細。転載や伝聞は indirect に入れる。"""

    scope: Scope
    option: Evidence
    source: Evidence
    direct: frozenset[Fact]
    indirect: frozenset[Fact]

    def __post_init__(self) -> None:
        if not (isinstance(self.scope, Scope) and isinstance(self.option, Evidence)
                and isinstance(self.source, Evidence)):
            raise ValueError("expected work, option and source version")
        for group in (self.direct, self.indirect):
            if not isinstance(group, frozenset) or not all(isinstance(item, Fact) for item in group):
                raise ValueError("expected extracted facts")
        if self.direct & self.indirect:
            raise ValueError("conflicting attribution")


@dataclass(frozen=True)
class PurchaseAccess:
    scope: Scope
    option: Evidence
    checked_at: datetime
    valid_until: datetime
    current: frozenset[Evidence]
    allowed: frozenset[Evidence]


@dataclass(frozen=True)
class Transaction:
    fact: Fact
    sources: frozenset[Evidence]
    direct_sources: frozenset[Evidence]

    @property
    def stage(self) -> Stage:
        fact = self.fact
        if not self.direct_sources or fact.original_id is None or fact.subject is None:
            return "unknown"
        if fact.kind == "notice":
            return "search"
        if fact.kind == "workaround" and fact.burden is None:
            return "unknown"
        if fact.kind == "budget" and fact.amount is None:
            return "unknown"
        if fact.kind in ("similar_payment", "paid_trial", "renewal") and fact.buyer_id is None:
            return "unknown"
        return fact.kind if fact.kind in get_args(Stage) else "unknown"

    @property
    def paid(self) -> bool:
        return self.stage in ("paid_trial", "renewal")


@dataclass(frozen=True)
class PurchaseReport:
    scope: Scope
    option: Evidence
    checked_at: datetime
    reviewed: frozenset[Evidence]
    transactions: tuple[Transaction, ...]
    unidentified: frozenset[tuple[Evidence, Fact]]

    @property
    def payments(self) -> tuple[Transaction, ...]:
        return tuple(row for row in self.transactions if row.paid)

    @property
    def buyers(self) -> frozenset[str]:
        return frozenset(row.fact.buyer_id for row in self.payments if row.fact.buyer_id is not None)


AccessCheck = Callable[[Scope, Evidence, datetime], PurchaseAccess | None]


def _access(scope: Scope, option: Evidence, now: datetime, check: AccessCheck) -> PurchaseAccess:
    try:
        grant = check(scope, option, now)
        if (
            isinstance(grant, PurchaseAccess) and grant.scope == scope and grant.option == option
            and fixed_utc(grant.checked_at) == now < fixed_utc(grant.valid_until)
            and isinstance(grant.current, frozenset) and isinstance(grant.allowed, frozenset)
            and grant.current <= grant.allowed and all(isinstance(ref, Evidence) for ref in grant.allowed)
        ):
            # 現行版は呼出元で確定する。撤回した版を除いた残りから選び直さない。
            versions = {ref.source_id: ref.revision for ref in grant.current}
            if len(versions) == len(grant.current) and all(
                ref.revision <= versions[ref.source_id] for ref in grant.allowed if ref.source_id in versions
            ):
                return grant
    except Exception:
        # 照合先の情報を例外に含めない。
        pass
    raise PermissionError("purchase evidence unavailable")


def purchase_report(
    scope: Scope, option: Evidence, extracts: tuple[Extraction, ...], *, now: datetime, check: AccessCheck,
) -> PurchaseReport:
    """選択した現行版の全明細がそろった場合だけ、同じ元取引をまとめる。"""
    if not isinstance(scope, Scope) or scope.purpose != "exploration" or not isinstance(option, Evidence):
        raise ValueError("expected exploration and option version")
    now = fixed_utc(now)
    access = _access(scope, option, now, check)
    selected = {ref.source_id for ref in access.current}
    known: dict[Evidence, Extraction] = {}
    for row in extracts:
        if not isinstance(row, Extraction) or row.scope != scope or row.option != option:
            raise ValueError("mismatched purchase evidence")
        if row.source not in access.allowed or row.source.source_id not in selected:
            raise PermissionError("purchase evidence unavailable")
        if known.setdefault(row.source, row) != row:
            raise ValueError("conflicting extraction")
    if not access.current <= known.keys():
        raise ValueError("missing current extraction")

    facts: dict[str, Fact] = {}
    sources: dict[str, set[Evidence]] = {}
    direct: dict[str, set[Evidence]] = {}
    unidentified = set()
    for source in access.current:
        extract = known[source]
        for fact in extract.direct | extract.indirect:
            if fact.observed_at is not None and fact.observed_at > now:
                raise ValueError("future observation")
            key = fact.original_id
            if key is None:
                unidentified.add((source, fact))
                continue
            if facts.setdefault(key, fact) != fact:
                raise ValueError("conflicting transaction")
            sources.setdefault(key, set()).add(source)
            if fact in extract.direct:
                direct.setdefault(key, set()).add(source)
    transactions = tuple(
        Transaction(facts[key], frozenset(sources[key]), frozenset(direct.get(key, ())))
        for key in sorted(facts)
    )
    return PurchaseReport(scope, option, now, access.current, transactions, frozenset(unidentified))
