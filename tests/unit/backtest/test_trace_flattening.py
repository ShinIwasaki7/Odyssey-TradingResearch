"""判断履歴の列と文字列を、作り直す前の書き方と比べる（D65 第3.1節の 3・4、第5.5節）。

記録の書き方は、行の型ごとに列を1回だけ決めて使い回す形にした。書き出すファイルは1バイトも
変えない約束なので、**前の書き方の写し**（`_Before`）をこのファイルに置き、同じ値を両方へ渡して、
列の名前・並び・物理的な型・値・例外を比べる。

比べる型は手で選ばない。表の行の型は `TraceTable` の全件、レコードの型は `odyssey_fx` の全部の
dataclass と列挙を機械で集める。値は型の注釈から人工に作る（構築時の検査は通さない。平坦化は
値の意味を見ないため）。
"""

from __future__ import annotations

import importlib
import pkgutil
import random
import sys
import types
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum, StrEnum
from functools import cache
from typing import Any, Final

import pytest

import odyssey_fx
from odyssey_fx.backtest.admission.admission import AttemptAccepted, AttemptRejected
from odyssey_fx.backtest.admission.risk_assessment import RiskAssessment
from odyssey_fx.backtest.domain.fills import FillRecord
from odyssey_fx.backtest.domain.policies import ConversionPath, ResolutionHierarchy
from odyssey_fx.backtest.execution.protection_hits import IntrabarResolution, hierarchy_checks
from odyssey_fx.backtest.portfolio.ledger import LedgerSnapshot
from odyssey_fx.backtest.trace import recorder
from odyssey_fx.backtest.trace.manifest import config_mapping
from odyssey_fx.backtest.trace.recorder import (
    CompositeRow,
    ManagementApplication,
    SubstitutionOwner,
    TraceTable,
    canonical_text,
    column_kinds,
    column_names,
    flatten,
    flatten_row,
    plain_decimal,
    table_column_kinds,
    table_columns,
    trace_tables_for,
)
from odyssey_fx.common.canonical import CanonicalScalar, digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import OrderId
from odyssey_fx.common.money import CurrencyCode, Money, Price, PriceOffset, Quantity
from odyssey_fx.common.reason import Reason, ReasonCode, ReasonDetail, RunEndDetail
from odyssey_fx.common.time import PhaseRank, UtcTime
from odyssey_fx.strategy.runtime.confirmation import ConfirmationAttempt
from odyssey_fx.strategy.runtime.opportunities import OpportunityTransition, ValidityRecheck
from odyssey_fx.strategy.runtime.requests import (
    EvaluationRecord,
    ManagementRequest,
    SubstitutedInput,
)
from odyssey_fx.strategy.runtime.waiting import WaitEvent
from tests.fixtures.backtest.harness import (
    EXECUTION_SERIES,
    FakeIntrabarSeries,
    bars,
    run_backtest,
)
from tests.fixtures.backtest.paths import CONFLICT_BAR, RUN_INTERVAL, execution_bars, signal_bars
from tests.fixtures.synthetic.market import USDJPY, series

# --- 前の書き方の写し ---------------------------------------------------------


class _Before:
    """行ごと・値ごとに型を調べ直していた、前の書き方（2026-12-28 の main の写し）。

    変えていない関数（`plain_decimal`・注釈を読む `_is_optional` など）は今の物を使う。
    `common` の `encode` の新旧は `tests/unit/common/test_canonical_rules.py` で比べる。
    """

    @classmethod
    def canonical_text(cls, value: object) -> str:
        return encode(cls._payload(value)).decode("utf-8")

    @classmethod
    def _payload(cls, value: object) -> Any:
        if isinstance(value, timedelta):
            return f"{value.total_seconds():.6f}"
        if isinstance(value, (tuple, list)):
            return [cls._payload(item) for item in value]
        if isinstance(value, Mapping):
            return {key: cls._payload(item) for key, item in value.items()}
        if (
            is_dataclass(value)
            and not isinstance(value, type)
            and not isinstance(value, CanonicalScalar)
        ):
            return {item.name: cls._payload(getattr(value, item.name)) for item in fields(value)}
        return value

    @classmethod
    def _scalar(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, Price):
            return plain_decimal(value.value)
        if isinstance(value, PriceOffset):
            return plain_decimal(value.value)
        if isinstance(value, Quantity):
            return plain_decimal(value.units)
        if isinstance(value, Decimal):
            return plain_decimal(value)
        if isinstance(value, Enum):
            return value.value
        if isinstance(value, timedelta):
            return f"{value.total_seconds():.6f}"
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            return value
        if isinstance(value, CanonicalScalar):
            return value.canonical_str()
        if is_dataclass(value) and not isinstance(value, type):
            return cls.canonical_text(value)
        return str(value)

    @classmethod
    def _item(cls, item: object) -> object:
        if isinstance(item, CanonicalScalar):
            return item.canonical_str()
        if is_dataclass(item) and not isinstance(item, type):
            return cls.canonical_text(item)
        scalar = cls._scalar(item)
        return scalar if isinstance(scalar, str) else str(scalar)

    @classmethod
    def _expand(
        cls, annotation: Any, value: Any, name: str, kinds: dict[str, str] | None = None
    ) -> dict[str, object]:
        join = recorder._join
        _, inner = recorder._is_optional(annotation)

        def mark(column: str, kind: str) -> None:
            if kinds is not None:
                kinds.setdefault(column, kind)

        variants = recorder._variants(inner)
        if variants:
            columns: dict[str, object] = {join(name, "kind"): None}
            mark(join(name, "kind"), "string")
            for variant in variants:
                for field_name, hint in recorder._hints(variant).items():
                    if field_name != "kind":
                        columns.update(cls._expand(hint, None, join(name, field_name), kinds))
            if value is not None:
                columns[join(name, "kind")] = cls._scalar(
                    getattr(value, "kind", type(value).__name__)
                )
                for field_name, hint in recorder._hints(type(value)).items():
                    if field_name != "kind":
                        child = getattr(value, field_name)
                        columns.update(cls._expand(hint, child, join(name, field_name), kinds))
            return columns

        if typing.get_origin(inner) in (tuple, list, Sequence):
            items = () if value is None else tuple(value)
            mark(name, "list")
            return {name: [cls._item(item) for item in items]}

        if inner is Reason or isinstance(value, Reason):
            reason = value if isinstance(value, Reason) else None
            mark(join(name, "code"), "string")
            mark(join(name, "detail"), "string")
            return {
                join(name, "code"): None if reason is None else reason.code.value,
                join(name, "detail"): (
                    None
                    if reason is None or reason.detail is None
                    else cls.canonical_text(reason.detail)
                ),
            }

        if inner is PhaseRank or isinstance(value, PhaseRank):
            mark(name, "string")
            return {name: None if value is None else str(value)}

        if isinstance(inner, type) and issubclass(inner, (Decimal, str, bool, int)):
            mark(name, cls._scalar_kind(inner))
            return {name: cls._scalar(value)}

        if isinstance(inner, type) and issubclass(inner, Enum):
            mark(name, "string")
            return {name: None if value is None else cls._scalar(value)}

        if isinstance(inner, type) and is_dataclass(inner) and not cls._is_scalar_record(inner):
            columns = {}
            for field_name, hint in recorder._hints(inner).items():
                child = None if value is None else getattr(value, field_name)
                columns.update(cls._expand(hint, child, join(name, field_name), kinds))
            return columns

        mark(name, "string")
        return {name: cls._scalar(value)}

    @staticmethod
    def _scalar_kind(inner: type) -> str:
        if issubclass(inner, bool):
            return "bool"
        if issubclass(inner, int):
            return "int"
        return "string"

    @staticmethod
    def _is_scalar_record(cls: type) -> bool:
        return hasattr(cls, "canonical_str") or issubclass(cls, (Price, PriceOffset, Quantity))

    @classmethod
    def flatten(cls, row: object) -> dict[str, object]:
        columns: dict[str, object] = {}
        for field_name, hint in recorder._hints(type(row)).items():
            columns.update(cls._expand(hint, getattr(row, field_name), field_name))
        return columns

    @classmethod
    def flatten_row(cls, row: object) -> dict[str, object]:
        if not isinstance(row, CompositeRow):
            columns = cls.flatten(row)
            if isinstance(row, FillRecord):
                columns.update(recorder.cost_columns(row))
            return columns
        if row.variants:
            columns = {"kind": None}
            for variant in row.variants:
                for field_name, hint in recorder._hints(variant).items():
                    if field_name != "kind":
                        columns.update(cls._expand(hint, None, field_name))
            columns["kind"] = cls._scalar(getattr(row.primary, "kind", type(row.primary).__name__))
            for field_name, hint in recorder._hints(type(row.primary)).items():
                if field_name != "kind":
                    child = getattr(row.primary, field_name)
                    columns.update(cls._expand(hint, child, field_name))
            return columns
        columns = cls.flatten(row.primary)
        for prefix, part_type, value in row.parts:
            for field_name, hint in recorder._hints(part_type).items():
                child = None if value is None else getattr(value, field_name)
                columns.update(cls._expand(hint, child, recorder._join(prefix, field_name)))
        return columns

    @classmethod
    def column_names(
        cls,
        row_type: type,
        *,
        secondaries: Sequence[tuple[str, type]] = (),
        variants: Sequence[type] = (),
    ) -> tuple[str, ...]:
        columns: dict[str, object] = {}
        if variants:
            columns["kind"] = None
            for variant in variants:
                for field_name, hint in recorder._hints(variant).items():
                    if field_name != "kind":
                        columns.update(cls._expand(hint, None, field_name))
            return tuple(columns)
        for prefix, part_type in (("", row_type), *secondaries):
            for field_name, hint in recorder._hints(part_type).items():
                columns.update(cls._expand(hint, None, recorder._join(prefix, field_name)))
        return tuple(columns)

    @classmethod
    def column_kinds(
        cls, row_type: type, *, secondaries: Sequence[tuple[str, type]] = ()
    ) -> dict[str, str]:
        kinds: dict[str, str] = {}
        for prefix, part_type in (("", row_type), *secondaries):
            for field_name, hint in recorder._hints(part_type).items():
                cls._expand(hint, None, recorder._join(prefix, field_name), kinds)
        names = cls.column_names(row_type, secondaries=secondaries)
        return {name: kinds.get(name, "string") for name in names}

    @classmethod
    def table_column_kinds(cls, table: TraceTable) -> dict[str, str]:
        names = table_columns(table)
        if table in recorder._BORROWED_COLUMNS:
            declared = recorder._BORROWED_KINDS.get(table, {})
            return {name: declared.get(name, "string") for name in names}
        row_type, secondaries = recorder._TABLE_TYPES[table]
        kinds = cls.column_kinds(row_type, secondaries=secondaries)
        return {name: kinds.get(name, "string") for name in names}


# --- 比べる型を集める -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _RowShape:
    """表の1行の形（主の型・従の型・行そのものが union のときの変種）。"""

    primary: type
    parts: tuple[tuple[str, type], ...] = ()
    variants: tuple[type, ...] = ()


#: 記録層が型を参照できない11表の行の形（`engine/loop.py` が書く形）。型の取り違えと取りこぼしは、
#: `test_every_table_has_a_row_shape` が列の名前の一致で見つける。
_BORROWED_SHAPES: Final[Mapping[TraceTable, _RowShape]] = {
    TraceTable.EVALUATIONS: _RowShape(EvaluationRecord),
    TraceTable.OPPORTUNITY_TRANSITIONS: _RowShape(OpportunityTransition),
    TraceTable.ATTEMPT_DECISIONS: _RowShape(
        AttemptAccepted, variants=(AttemptAccepted, AttemptRejected)
    ),
    TraceTable.RISK_ASSESSMENTS: _RowShape(RiskAssessment),
    TraceTable.MANAGEMENT_APPLICATIONS: _RowShape(
        ManagementRequest, parts=(("application", ManagementApplication),)
    ),
    TraceTable.INTRABAR_RESOLUTIONS: _RowShape(IntrabarResolution),
    TraceTable.LEDGER_SNAPSHOTS: _RowShape(LedgerSnapshot),
    TraceTable.WAIT_EVENTS: _RowShape(WaitEvent),
    TraceTable.INPUT_SUBSTITUTIONS: _RowShape(SubstitutionOwner, parts=(("", SubstitutedInput),)),
    TraceTable.CONFIRMATION_ATTEMPTS: _RowShape(ConfirmationAttempt),
    TraceTable.VALIDITY_RECHECKS: _RowShape(ValidityRecheck),
}

_SHAPES: Final[Mapping[TraceTable, _RowShape]] = {
    **{table: _RowShape(*types_of) for table, types_of in recorder._TABLE_TYPES.items()},
    **_BORROWED_SHAPES,
}


@cache
def _package_classes() -> tuple[type, ...]:
    """`odyssey_fx` の全部のモジュールが持つ型（名前の順）。"""
    found: set[type] = set()
    for module_info in pkgutil.walk_packages(odyssey_fx.__path__, "odyssey_fx."):
        if module_info.name.rpartition(".")[2] == "__main__":
            continue
        for value in vars(importlib.import_module(module_info.name)).values():
            if isinstance(value, type) and value.__module__.startswith("odyssey_fx"):
                found.add(value)
    return tuple(sorted(found, key=lambda cls: (cls.__module__, cls.__qualname__)))


def _package_records() -> tuple[type, ...]:
    return tuple(cls for cls in _package_classes() if is_dataclass(cls))


@cache
def _field_hints(cls: type) -> Mapping[str, Any]:
    """値を作るための注釈（`TYPE_CHECKING` の下の名前も、集めた型の名前で引く）。"""
    names = {item.__name__: item for item in _package_classes()}
    names.update(vars(sys.modules[cls.__module__]))
    hints = typing.get_type_hints(cls, localns=names)
    return {item.name: hints[item.name] for item in fields(cls)}


@cache
def _records_of(base: type) -> tuple[type, ...]:
    """基底の型・`Protocol` で書いた注釈に入るレコード（理由の型付き詳細は全種類）。"""
    if base is ReasonDetail:
        return tuple(
            cls for cls in _package_records() if isinstance(vars(cls).get("code"), ReasonCode)
        )
    return tuple(cls for cls in _package_records() if base in cls.__mro__)


# --- 人工の値 ------------------------------------------------------------------

_MOMENT: Final = datetime(2026, 1, 6, 9, 0, tzinfo=UTC)
_TEXTS: Final = ("", "abc", "円と通貨", 'a"b\\c', "\x00\t\n\x1f\x7f", "\u2028é", "🙂")
_DECIMALS: Final = tuple(
    Decimal(text)
    for text in ("0", "-0", "0.00", "1.500", "-2.50", "150.00", "1E+6", "5E-7", "1234567890.123")
)
_LEAVES: Final[Mapping[type, tuple[object, ...]]] = {
    bool: (True, False),
    int: (0, 1, -7, 10**20),
    float: (0.1, -0.0, 1.0, 1e300, 5e-324),
    str: _TEXTS,
    Decimal: _DECIMALS,
    timedelta: (
        timedelta(0),
        timedelta(seconds=1.5),
        timedelta(microseconds=-1),
        timedelta(days=40, microseconds=1),
    ),
    datetime: (_MOMENT, _MOMENT.replace(microsecond=120)),
    date: (_MOMENT.date(),),
}
#: 値が例外になる物（非有限の数・固定小数で書けない大きさ・UTF-8 で書けない文字列・順序の
#: 定まらない集合・文字列でないキー・規則の無い型）。
_BROKEN: Final[tuple[object, ...]] = (
    Decimal("NaN"),
    Decimal("-Infinity"),
    Decimal("1E+5000"),
    float("nan"),
    float("inf"),
    chr(0xD800),
    {1, 2},
    frozenset({"a"}),
    {1: "a"},
    {"a": {None: 1}},
    b"bytes",
    object(),
    int,
)
#: 注釈から型が決まらない所（`object`・`Any`）に入れる物。列の数が値で変わる `Reason`・
#: `PhaseRank` と、期間を深い所に持つレコードを入れる。
_ANYTHING: Final[tuple[object, ...]] = (
    None,
    True,
    1,
    0.5,
    "text",
    Decimal("1.50"),
    timedelta(seconds=90),
    ReasonCode.RUN_END,
    OrderId(3),
    CurrencyCode("JPY"),
    Money(Decimal("-0.0"), CurrencyCode("JPY")),
    Price(Decimal("150.10")),
    PriceOffset(Decimal("-0.10")),
    Quantity(Decimal("1000")),
    PhaseRank(3, "ADMISSION"),
    Reason(ReasonCode.RUN_END),
    Reason(ReasonCode.RUN_END, RunEndDetail(run_end=UtcTime(_MOMENT))),
    (1, (timedelta(seconds=2), None), ["円"]),
    {"b": 1, "a": (timedelta(minutes=1),)},
    types.MappingProxyType({"円": timedelta(0), "A": None}),
)


class _Maker:
    """型の注釈から人工の値を作る。

    選べる物（省略可能な所の `None`・union の変種・列挙の要素・空の並びなど）は、所ごとに順番を
    混ぜた一巡で配るので、作る数が選べる物の数より多ければ、必ず全部が1回は出る。
    """

    def __init__(self, seed: int, *, broken_every: int | None = None) -> None:
        self._random = random.Random(seed)
        self._broken_every = broken_every
        self._waiting: dict[str, list[Any]] = {}
        self._all_seen: set[str] = set()

    def unseen(self) -> list[str]:
        """選べる物をまだ配り切っていない所。"""
        return sorted(set(self._waiting) - self._all_seen)

    def _pick(self, place: str, options: Sequence[Any]) -> Any:
        waiting = self._waiting.setdefault(place, [])
        if not waiting:
            waiting.extend(options)
            self._random.shuffle(waiting)
        chosen = waiting.pop()
        if not waiting:
            self._all_seen.add(place)
        return chosen

    def record(self, cls: type, depth: int = 0) -> Any:
        """構築時の検査を通さずに作ったレコード（どのフィールドにも人工の値が入る）。"""
        instance: Any = object.__new__(cls)
        for name, hint in _field_hints(cls).items():
            place = f"{cls.__module__}.{cls.__qualname__}.{name}"
            object.__setattr__(instance, name, self.value(hint, place, depth + 1))
        return instance

    def value(self, annotation: Any, place: str, depth: int = 0) -> Any:
        if self._broken_every is not None and self._random.randrange(self._broken_every) == 0:
            return self._random.choice((*_BROKEN, *_ANYTHING))
        origin = typing.get_origin(annotation)
        arguments = typing.get_args(annotation)
        if origin in (types.UnionType, typing.Union):
            if depth > 6 and type(None) in arguments:
                return None
            chosen = self._pick(place, arguments)
            return self.value(chosen, f"{place}|{chosen}", depth)
        if origin is typing.Literal:
            return self._pick(place, arguments)
        if origin in (tuple, list, Sequence):
            return self._sequence(annotation, place, depth)
        if isinstance(origin, type) and issubclass(origin, Mapping):
            key_type, value_type = (*(arguments or (str,)), object)[:2]
            made: dict[Any, Any] = {}
            for _ in range(0 if depth > 4 else self._pick(place, (0, 1, 3))):
                key = self.value(key_type, f"{place}[key]", depth + 1)
                if _is_hashable(key):
                    made[key] = self.value(value_type, f"{place}[value]", depth + 1)
            return types.MappingProxyType(made) if self._random.random() < 0.5 else made
        if origin in (set, frozenset):
            element = self.value(arguments[0], f"{place}[]", depth + 1)
            return frozenset({element} if _is_hashable(element) else ())
        cls: Any = origin or annotation
        if cls is type(None):
            return None
        if isinstance(cls, type):
            if cls in _LEAVES:
                return self._pick(place, _LEAVES[cls])
            if issubclass(cls, Enum):
                return self._pick(place, tuple(cls))
            if is_dataclass(cls):
                return self.record(cls, depth)
            if cls not in (object, Any):
                records = _records_of(origin or annotation)
                return self.record(self._pick(place, records), depth) if records else object()
        return self._pick(place, _ANYTHING)

    def _sequence(self, annotation: Any, place: str, depth: int) -> Any:
        arguments = typing.get_args(annotation)
        container = tuple if typing.get_origin(annotation) is not list else list
        if container is tuple and len(arguments) > 1 and arguments[-1] is not Ellipsis:
            return tuple(
                self.value(item, f"{place}[{index}]", depth + 1)
                for index, item in enumerate(arguments)
            )
        size = 0 if depth > 4 else self._pick(place, (0, 1, 2))
        element = arguments[0] if arguments else object
        return container(self.value(element, f"{place}[]", depth + 1) for _ in range(size))

    def row(self, shape: _RowShape) -> object:
        """その表の1行（`CompositeRow` は従の値が無い行も作る）。"""
        if shape.variants:
            chosen = self._pick("variants", shape.variants)
            return CompositeRow(primary=self.record(chosen), variants=shape.variants)
        if not shape.parts:
            return self.record(shape.primary)
        return CompositeRow(
            primary=self.record(shape.primary),
            parts=tuple(
                (prefix, cls, self.record(cls) if self._pick(prefix, (True, False)) else None)
                for prefix, cls in shape.parts
            ),
        )


def _type_name(value: object) -> str:
    """テストの名前（値そのものを使うと、番地や集合の並びで、実行するたびに名前が変わる）。"""
    return type(value).__name__


def _is_hashable(value: object) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _outcome(function: Callable[..., Any], *arguments: Any, **named: Any) -> tuple[str, str]:
    """答え、または例外の型と文面（`True` と `1`、並びの違いも見分けられる形）。"""
    try:
        answer = function(*arguments, **named)
    except RecursionError:
        return ("error", "RecursionError")  # 文面は、どこで尽きたかで変わる
    except Exception as error:
        return (type(error).__name__, str(error))
    return ("ok", repr(list(answer.items()) if isinstance(answer, dict) else answer))


# --- 表の行 --------------------------------------------------------------------


def test_every_table_has_a_row_shape() -> None:
    """比べる行の形は全部の表にあり、その列は、書き出す表の列と名前も並びも一致する。"""
    assert set(_SHAPES) == set(TraceTable)
    for table, shape in _SHAPES.items():
        names = _Before.column_names(
            shape.primary, secondaries=shape.parts, variants=shape.variants
        )
        costs = tuple(
            name
            for name in table_columns(table)
            if table is TraceTable.FILLS and name.startswith("cost_")
        )
        assert table_columns(table) == (
            "run_id",
            *(name for name in names if name != "run_id"),
            *costs,
        ), table.value


@pytest.mark.parametrize("table", TraceTable, ids=lambda table: table.value)
def test_the_rows_flatten_as_before(table: TraceTable) -> None:
    """全部の表の行で、列の名前・並び・値が前の書き方と同じ。

    省略可能な全部の所の `None`、union の全変種、列挙の全要素、空と空でない並びが、必ず出る。
    """
    maker = _Maker(seed=1)
    made = 0
    while made < 120 or maker.unseen():
        made += 1
        assert made < 5000, maker.unseen()
        row = maker.row(_SHAPES[table])
        before = _outcome(_Before.flatten_row, row)
        assert _outcome(flatten_row, row) == before
        if table is not TraceTable.FILLS:  # 費用の列は、口座通貨の額を足せる値が要る
            assert before[0] == "ok", before


@pytest.mark.parametrize("table", TraceTable, ids=lambda table: table.value)
def test_the_rows_fail_as_before(table: TraceTable) -> None:
    """注釈と違う値・書けない値が混ざった行も、同じ列か、同じ例外（型と文面）になる。"""
    maker = _Maker(seed=2, broken_every=12)
    outcomes = set()
    for _ in range(200):
        row = maker.row(_SHAPES[table])
        before = _outcome(_Before.flatten_row, row)
        assert _outcome(flatten_row, row) == before
        outcomes.add(before[0])
    assert {"ok", "KernelValueError"} <= outcomes


def test_the_columns_and_their_kinds_are_as_before() -> None:
    """列の名前・並び・物理的な型が、全部の表と、`odyssey_fx` の全部のレコードで前と同じ。"""
    for table, shape in _SHAPES.items():
        assert list(table_column_kinds(table).items()) == list(
            _Before.table_column_kinds(table).items()
        )
        assert column_names(shape.primary, secondaries=shape.parts) == _Before.column_names(
            shape.primary, secondaries=shape.parts
        )
        assert list(column_kinds(shape.primary, secondaries=shape.parts).items()) == list(
            _Before.column_kinds(shape.primary, secondaries=shape.parts).items()
        )
    for cls in _package_records():
        assert _outcome(column_names, cls) == _outcome(_Before.column_names, cls), cls
        assert _outcome(column_kinds, cls) == _outcome(_Before.column_kinds, cls), cls


def test_every_record_of_the_package_flattens_as_before() -> None:
    """`odyssey_fx` の全部のレコードを、行としても、複合表の従の型としても、前と同じ列へ開く。

    注釈を解決できない型は行にならない（どちらの書き方も `NameError`）。その型では、値の側の誤りを
    混ぜない（列の手順を先に決めるので、2つの誤りが重なったときに先に出る方が前と違う）。
    """
    for seed, cls in enumerate(_package_records()):
        is_row = _outcome(_Before.column_names, cls)[0] == "ok"
        maker = _Maker(seed, broken_every=40 if is_row else None)
        for _ in range(2):
            row = maker.record(cls)
            assert _outcome(flatten, row) == _outcome(_Before.flatten, row), cls
        composite = CompositeRow(
            primary=_Nested(b=None, a=None), parts=(("p", cls, maker.record(cls)),)
        )
        assert _outcome(flatten_row, composite) == _outcome(_Before.flatten_row, composite), cls


def _engine_rows() -> Iterator[object]:
    output = run_backtest(
        signal_bars=signal_bars(),
        execution_bars=execution_bars(conflict=CONFLICT_BAR),
        run_interval=RUN_INTERVAL,
    )
    for table in trace_tables_for(swap_modeled=False):
        yield from output.rows(table)


def test_the_rows_of_a_real_run_flatten_as_before() -> None:
    """人工の足で実行したバックテストの全部の行が、前と同じ列になる。"""
    rows = list(_engine_rows())
    assert len(rows) > 50
    for row in rows:
        assert _outcome(flatten_row, row) == _outcome(_Before.flatten_row, row)


def test_the_list_columns_are_not_shared_between_rows() -> None:
    """行ごとに別の `list` を作る（列の手順は使い回すが、書いた値は使い回さない）。"""
    row = _Maker(seed=0).record(EvaluationRecord)
    first, second = flatten(row), flatten(row)
    lists = [name for name, value in first.items() if isinstance(value, list)]
    assert lists
    for name in lists:
        assert first[name] is not second[name], name


def test_what_is_remembered_is_bounded_by_the_types() -> None:
    """覚えるのは型ごとの決まりだけで、行の数では増えない（D65 第3.5節）。"""
    remembered = (
        recorder._RESOLVED_HINTS,
        recorder._TEXT_RULES,
        recorder._COLUMN_RULES,
        recorder._COLUMN_PLANS,
    )
    rows = list(_engine_rows())
    for row in rows:
        flatten_row(row)
    sizes = [len(entries) for entries in remembered]
    for _ in range(3):
        for row in rows:
            flatten_row(row)
    assert [len(entries) for entries in remembered] == sizes


def test_a_decided_rule_is_not_decided_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """同じ型の 2 行目からは、決まりを決め直さない（黙って前の遅い形に戻っていないこと）。"""
    rows = list(_engine_rows())
    written = [flatten_row(row) for row in rows]

    def decided_again(*_: object, **__: object) -> Any:
        raise AssertionError("a rule remembered for the type was decided again")

    for name in ("text_rule", "_column_rule", "_build_plan"):
        monkeypatch.setattr(recorder, name, decided_again)
    assert [flatten_row(row) for row in rows] == written


# --- 正規化エンコードの文字列 ----------------------------------------------------


def test_every_record_and_enum_is_written_as_before() -> None:
    """`odyssey_fx` の全部のレコードと列挙の文字列が、前と同じ（例外の型と文面も）。"""
    written = 0
    for seed, cls in enumerate(_package_records()):
        for maker in (_Maker(seed), _Maker(seed, broken_every=30)):
            for _ in range(3):
                value = maker.record(cls)
                before = _outcome(_Before.canonical_text, value)
                assert _outcome(canonical_text, value) == before, cls
                written += before[0] == "ok"
    assert written > 2000
    for cls in _package_classes():
        for member in cls if issubclass(cls, Enum) else ():
            assert canonical_text(member) == _Before.canonical_text(member)


def test_the_run_configuration_is_written_as_before() -> None:
    """記録票に入る実行の設定・銘柄の参照・整合検査・階層の検査の文字列が、前と同じ。"""
    manifest = run_backtest(
        signal_bars=signal_bars(), execution_bars=execution_bars(), run_interval=RUN_INTERVAL
    ).manifest
    # 最初の親の足 3 本だけを覆う子の足（合格と不合格の両方の記録が出る）。
    child = series(USDJPY, "5m")
    price = ("150", "150", "150", "150")
    children = bars(child, execution_bars()[0].bar_start, timedelta(minutes=5), [price] * 9)
    checks = tuple(
        hierarchy_checks(
            ResolutionHierarchy(levels=(EXECUTION_SERIES, child)),
            execution_bars(),
            FakeIntrabarSeries({child: children}).bars_in,
        )
    )
    assert {check.passed for check in checks} == {True, False}
    for value in (
        config_mapping(manifest.config),
        manifest.symbol_spec_ref,
        *manifest.capability_report.integrity.results,
        *checks,
    ):
        assert canonical_text(value) == _Before.canonical_text(value)


class _StrEnum(StrEnum):
    NAME = "名"


class _IntEnum(int, Enum):
    ONE = 1


@dataclass(frozen=True, slots=True)
class _Nested:
    """期間・列挙・真偽と整数・十進数を深い所に持つレコード。"""

    b: object
    a: object


@pytest.mark.parametrize(
    "value",
    [
        *_ANYTHING,
        *_BROKEN,
        *_TEXTS,
        *_DECIMALS,
        *_LEAVES[float],
        *_LEAVES[timedelta],
        _StrEnum.NAME,
        _IntEnum.ONE,
        {_StrEnum.NAME: _IntEnum.ONE, "a": True},
        _Nested(b=(timedelta(seconds=1), {"k": timedelta(0)}), a=[_IntEnum.ONE, True, 1]),
        _Nested(b=_Nested(b=Decimal("NaN"), a=b""), a=1),
        _Nested(b={2: timedelta(0)}, a={"z": {1}, "y": Decimal("Infinity")}),
        _Nested,
        [],
        (),
        {},
    ],
    ids=_type_name,
)
def test_the_edges_are_written_as_before(value: object) -> None:
    """端の値（単独・レコードの中・並びの中・単一の列）が、前と同じ文字列か、同じ例外になる。"""
    for shaped in (value, _Nested(b=value, a=None), (value, value), {"k": value}):
        assert _outcome(canonical_text, shaped) == _outcome(_Before.canonical_text, shaped)
    assert _outcome(recorder._list_item, value) == _outcome(_Before._item, value)
    row = _Nested(b=value, a=value)
    assert _outcome(flatten, row) == _outcome(_Before.flatten, row)


def test_durations_are_written_in_seconds() -> None:
    """D06 §9.1: 期間は秒数の十進文字列。レコードの中では文字列リテラル、列では素の文字列。"""
    value = timedelta(minutes=1, microseconds=5)
    assert canonical_text(value) == '"60.000005"'
    assert canonical_text((value, {"k": value})) == '["60.000005",{"k":"60.000005"}]'
    assert flatten(_Nested(b=value, a=None)) == {"b": "60.000005", "a": None}


def test_the_digest_still_refuses_durations() -> None:
    """D02 §9.3: 記録が期間の書き方を覚えた後も、`common` の `encode` と `digest` は期間を拒む。"""
    path = _Maker(seed=0).record(ConversionPath)
    durations = [item for item in fields(ConversionPath) if "timedelta" in str(item.type)]
    assert durations
    object.__setattr__(path, durations[0].name, timedelta(seconds=3))
    for value in (timedelta(seconds=3), path, _Nested(b=[{"k": path}], a=None)):
        assert '"3.000000"' in canonical_text(value)
        for refuse in (encode, digest):
            with pytest.raises(KernelValueError, match="a value of type timedelta"):
                refuse(value)


def test_no_type_depends_on_the_order_of_the_two_former_steps() -> None:
    """前の書き方は、器（並び・mapping・レコード）を写してから型の規則を当てていた。

    今は型の規則だけを当てる。答えが違いうるのは、器でもあり、器より先に判定する型（列挙・数・
    文字列など）でもある型だけで、そういう型は `odyssey_fx` に無い。足すときは、書き方を決めて
    からこのテストを直す。
    """
    earlier = (Enum, Decimal, int, float, str, set, frozenset)
    for cls in _package_classes():
        container = issubclass(cls, (tuple, list, Mapping, timedelta)) or is_dataclass(cls)
        assert not (container and issubclass(cls, earlier)), cls
        if issubclass(cls, (tuple, list, Mapping, timedelta)):
            assert not is_dataclass(cls) and not hasattr(cls, "canonical_str"), cls
    for cls in _package_classes():
        if issubclass(cls, Enum):
            assert all(isinstance(member.value, (str, int)) for member in cls), cls
