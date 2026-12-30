"""型ごとの規則を引く口 `text_rule` と、作り直す前の符号化との比較（D02 §9.3、D65 第3.1節の 3）。

規則を型ごとに引く形にしても、`encode` の答えは1バイトも、拒むときの例外も変えない約束なので、
**前の符号化の写し**（`_before_to_text`）をこのファイルに置き、人工の値を両方へ渡して比べる。
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from types import MappingProxyType
from typing import Any, Final

import pytest

from odyssey_fx.common import canonical
from odyssey_fx.common.canonical import CanonicalScalar, digest, encode, encode_decimal, text_rule
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import OrderId, RunId
from odyssey_fx.common.money import CurrencyCode, Money
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef

# --- 前の符号化の写し（2026-12-28 の main）--------------------------------------


def _before_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _before_mapping(value: Mapping[Any, Any]) -> str:
    items: list[tuple[str, Any]] = []
    for key, item in value.items():
        if not isinstance(key, str):
            raise KernelValueError(f"canonical mapping keys must be str, got {type(key).__name__}")
        items.append((key, item))
    items.sort(key=lambda pair: pair[0])
    body = ",".join(f"{_before_str(key)}:{_before_to_text(item)}" for key, item in items)
    return f"{{{body}}}"


def _before_to_text(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return _before_to_text(value.value)
    if isinstance(value, Decimal):
        return _before_str(encode_decimal(value))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise KernelValueError(f"cannot canonically encode a non-finite float: {value!r}")
        return repr(value)
    if isinstance(value, str):
        return _before_str(value)
    if isinstance(value, (set, frozenset)):
        raise KernelValueError("cannot canonically encode a set (its order is undefined)")
    if isinstance(value, CanonicalScalar):
        return _before_str(value.canonical_str())
    if isinstance(value, Mapping):
        return _before_mapping(value)
    if isinstance(value, (tuple, list)):
        return "[" + ",".join(_before_to_text(item) for item in value) + "]"
    if is_dataclass(value) and not isinstance(value, type):
        return _before_mapping({item.name: getattr(value, item.name) for item in fields(value)})
    raise KernelValueError(f"cannot canonically encode a value of type {type(value).__name__}")


# --- 人工の値 ------------------------------------------------------------------


class _Word(StrEnum):
    NAME = "名"


class _Number(IntEnum):
    ONE = 1


class _Mixed(int, Enum):
    """`str()` が値の文字にならない、整数を混ぜた列挙（判定の順が変わると書き方が変わる）。"""

    ONE = 1


class _MixedText(str, Enum):  # noqa: UP042  `StrEnum` は `str()` が値の文字になるので使わない
    NAME = "名"


class _Holder(Enum):
    """値が文字列でも整数でもない列挙。"""

    PAIR = (1, "a")
    NOTHING = None
    DECIMAL = Decimal("1.50")
    DURATION = timedelta(seconds=1)


class _Subtext(str):
    """`str` の派生型。"""


@dataclass(frozen=True, slots=True)
class _Pair:
    """フィールドの順がキーの順と違うレコード。"""

    b: object
    a: object
    B: object = None


_MOMENT: Final = UtcTime(datetime(2026, 1, 6, 9, 0, tzinfo=UTC))
_GOOD: Final[tuple[object, ...]] = (
    None,
    True,
    False,
    0,
    1,
    -(10**30),
    0.1,
    -0.0,
    1e300,
    5e-324,
    "",
    "abc",
    "円と通貨🙂",
    "\u2028é",
    'a"b\\c/',
    "".join(chr(code) for code in range(0x21)) + "\x7f",
    _Subtext('s"'),
    *(Decimal(text) for text in ("0", "-0", "0.00", "1.500", "-2.50", "1E+6", "5E-7", "1E+5000")),
    _Word.NAME,
    _Number.ONE,
    _Mixed.ONE,
    _MixedText.NAME,
    _Holder.PAIR,
    _Holder.NOTHING,
    _Holder.DECIMAL,
    _MOMENT,
    Interval(_MOMENT, _MOMENT + timedelta(hours=1)),
    OrderId(3),
    RunId(ContentDigest.sha256("a" * 64)),
    ContentDigest.sha256("b" * 64),
    Symbol("USDJPY"),
    CurrencyCode("JPY"),
    TimeframeRef("15m", 1),
    Money(Decimal("-0.50"), CurrencyCode("JPY")),
)
_BAD: Final[tuple[object, ...]] = (
    timedelta(seconds=1),
    _Holder.DURATION,
    Decimal("NaN"),
    Decimal("-Infinity"),
    float("nan"),
    float("-inf"),
    {1, 2},
    frozenset(),
    {1: "a"},
    {"a": 1, None: 2},
    {(1,): timedelta(0)},
    b"bytes",
    object(),
    int,
    _Pair,
    chr(0xD800),
)


def _nested(generator: random.Random, leaves: Sequence[object], depth: int) -> object:
    """`leaves` を深さ `depth` までの入れ子（並び・mapping・レコード）に入れた値。"""
    shape = generator.randrange(6) if depth else 0
    if shape <= 1:
        return generator.choice(leaves)
    items = [_nested(generator, leaves, depth - 1) for _ in range(generator.randrange(4))]
    if shape == 2:
        return tuple(items)
    if shape == 3:
        return items
    if shape == 4:
        keys = generator.sample(("b", "a", "A", "", "円", "a\n", _Word.NAME), len(items))
        made = dict(zip(keys, items, strict=True))
        return MappingProxyType(made) if generator.random() < 0.5 else made
    return _Pair(*(items + [None, None])[:3])


def _type_name(value: object) -> str:
    """テストの名前（値そのものを使うと、番地や集合の並びで、実行するたびに名前が変わる）。"""
    return type(value).__name__


def _outcome(function: Any, value: object) -> object:
    try:
        return function(value)
    except Exception as error:
        return (type(error), str(error))


def _before(value: object) -> bytes:
    return _before_to_text(value).encode("utf-8")


# --- 新旧の比較 -----------------------------------------------------------------


@pytest.mark.parametrize("value", [*_GOOD, *_BAD, (), [], {}], ids=_type_name)
def test_each_type_is_encoded_as_before(value: object) -> None:
    for shaped in (value, (value,), [value, None], {"k": value}, _Pair(b=1, a=value, B=value)):
        assert _outcome(encode, shaped) == _outcome(_before, shaped)


def test_nested_values_are_encoded_as_before() -> None:
    """入れ子の人工の値 6,000 件で、バイト列も、拒むときの例外の型と文面も同じ。

    誤りが2つ以上ある値では、どの誤りが先に出るか（調べる順）も同じになる。
    """
    generator = random.Random(0)
    refused = 0
    for index in range(6000):
        leaves = _GOOD if index % 3 else (*_GOOD, *_BAD)
        value = _nested(generator, leaves, depth=4)
        before = _outcome(_before, value)
        assert _outcome(encode, value) == before
        refused += not isinstance(before, bytes)
    assert refused > 200


# --- 規則を引く口 ----------------------------------------------------------------


def test_the_rule_depends_only_on_the_type_and_the_child_function() -> None:
    """入れ子の中の値は `child` で書き、そのほかの値は `encode` と同じ規則で書く。"""
    seen: list[object] = []

    def child(value: Any) -> str:
        seen.append(value)
        return "?"

    assert text_rule(tuple, child)((1, "a")) == "[?,?]"
    assert text_rule(dict, child)({"b": 1, "a": 2}) == '{"a":?,"b":?}'
    assert text_rule(_Pair, child)(_Pair(b="b", a="a", B="B")) == '{"B":?,"a":?,"b":?}'
    assert seen == [1, "a", 2, 1, "B", "a", "b"]
    for value in _GOOD:
        if not isinstance(value, (tuple, list, Mapping, Interval, ContentDigest, Money)):
            assert text_rule(type(value), child)(value).encode("utf-8") == encode(value)
    assert len(seen) == 7


@pytest.mark.parametrize("cls", [set, frozenset, timedelta, bytes, object, type])
def test_a_type_without_a_rule_is_refused_when_the_rule_is_looked_up(cls: type) -> None:
    with pytest.raises(KernelValueError, match="cannot canonically encode"):
        text_rule(cls, str)


@pytest.mark.parametrize("refuse", [encode, digest])
@pytest.mark.parametrize(
    "value",
    [
        timedelta(0),
        (timedelta(0),),
        [1, [timedelta(0)]],
        {"k": {"k": timedelta(0)}},
        _Pair(b=1, a=timedelta(0)),
        _Pair(b=(_Pair(b={"k": [timedelta(0)]}, a=1),), a=1),
        _Holder.DURATION,
    ],
    ids=_type_name,
)
def test_durations_are_refused_at_any_depth(refuse: Any, value: object) -> None:
    """D02 §9.3（v1.6 の人間の決定）: 期間は符号化しない。深い所にあっても拒む。

    期間の列の書き方は判断履歴の記録（D06 §9.1）だけの規則で、`text_rule` の `child` に渡す関数を
    通してしか使えない。ほかの所が何を渡しても、`encode` と `digest` の答えは変わらない。
    """

    def child(value: Any) -> str:
        if isinstance(value, timedelta):
            return '"0"'
        return text_rule(type(value), child)(value)

    if not isinstance(value, (Enum, timedelta)):
        assert child(value)
    with pytest.raises(KernelValueError, match="a value of type timedelta"):
        refuse(value)


def test_nothing_is_remembered_in_common() -> None:
    """D02 第1節の 2・D65 第3.5節: 引いた規則を `common` に覚えない（可変の物を置かない）。"""
    encode(_Pair(b=[_MOMENT], a={"k": Decimal(1)}))
    kept = {
        name
        for name, value in vars(canonical).items()
        if isinstance(value, (dict, list, set)) or hasattr(value, "cache_info")
    }
    assert kept <= {"__all__", "__annotations__", "__builtins__", "__path__"}
    assert text_rule(_Pair, str) is not text_rule(_Pair, str)
