"""段の戦略を作り、入る条件だけを減らしたかを確かめる（D45 §4.1〜§4.3・§19。実装 B-1）。

段の操作（`stage_format`）をカードの戦略に当て、コンパイルの前に分かる検査を当てる。部品のカタログ・
つながり・履歴窓・読み込みと組み立てと複雑さは `screening.build_stages` が続けて当てる。どの検査に
落ちても外れるのは**その段だけ**で、カードは止めない（決定 D45-2 と 2026-12-24 の決定）。

検査の順（最初に落ちた所の理由を 1 つ残す）:

1. 操作を当てる（`STAGE_NOT_APPLICABLE`）。カードに無い部品を指す・格子の軸の値を変える・カードの
   部品の名前を使い回す・カードが読まない通貨や時間足の系列を読む、も当てられない扱い。
2. 入口・注文・損切り・決済の 4 つの役割から入力をさかのぼった部品・つなぎ・値が、カードと 1 つも
   違わない（`STAGE_NOT_ENTRY_ONLY`）。注文の前の確認が読む条件は、**つなぎだけ**を比べない（部品の
   設定の値は比べる。人間の決定 2026-12-25、5 回目の 1 = A）。
   格子の軸の値はカードの宣言の値どうしで比べる（段は軸の値を変えられない）。
3. 売買の向きと、入る条件が増えていない（`STAGE_ENTRY_WIDENED`）。比べる相手はカードで、段どうしは
   比べない。値を変えたこと・「どれか 1 つ」の条件を減らして厳しくなることは見つけない。
4. つなぎ替えた入力が、条件をまとめる所と受け取る所だけである（`STAGE_CONDITION_REWIRED`）。条件の
   中身を別の条件に変える段を外す（人間の決定 2026-12-24、4 回目の 1 = A）。設定の値を変えたことは
   見つけない。
5. カードや前の段とまったく同じ段でない（`STAGE_SAME_AS_OTHER`）。

固定済みのカードの段の別のファイル（`research/hypotheses/stages/<カード>.yaml`）と、その隣の要約値の
記録（`<カード>.digests.yaml`。D45 §20.2）の形もここに置く。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.declarations.datatypes import CONDITION_STATE_V1
from tools.ops.hypothesis_cards.card import Axis
from tools.ops.hypothesis_cards.changes import ChangeRejected, apply_strategy_operation
from tools.ops.hypothesis_cards.frozen import freeze, plain_problems, thaw
from tools.ops.hypothesis_cards.repo import STAGES_DIR
from tools.ops.hypothesis_cards.stage_format import Stage, parse_stages, stage_list_problems

__all__ = [
    "CONFIRMATION_NOTE",
    "DIGEST_KIND",
    "STAGE_BUILD_REJECTED",
    "STAGE_COMPONENT_UNCONNECTED",
    "STAGE_COMPONENT_UNKNOWN",
    "STAGE_CONDITION_REWIRED",
    "STAGE_ENTRY_WIDENED",
    "STAGE_FILE_CARDS",
    "STAGE_HISTORY_TOO_LONG",
    "STAGE_NOT_APPLICABLE",
    "STAGE_NOT_ENTRY_ONLY",
    "STAGE_REASON_WORDS",
    "STAGE_SAME_AS_OTHER",
    "STALE_NOTE",
    "StageDraft",
    "StageFile",
    "StageFileError",
    "StageResult",
    "draft_stages",
    "frozen_stages_record",
    "registered_problem",
    "stage_digests_path",
    "parse_stage_file",
    "stage_file_path",
    "stage_strategy_id",
    "stages_record",
]

STAGE_NOT_APPLICABLE: Final = "STAGE_NOT_APPLICABLE"
STAGE_NOT_ENTRY_ONLY: Final = "STAGE_NOT_ENTRY_ONLY"
STAGE_ENTRY_WIDENED: Final = "STAGE_ENTRY_WIDENED"
STAGE_CONDITION_REWIRED: Final = "STAGE_CONDITION_REWIRED"
STAGE_SAME_AS_OTHER: Final = "STAGE_SAME_AS_OTHER"
STAGE_COMPONENT_UNKNOWN: Final = "STAGE_COMPONENT_UNKNOWN"
STAGE_COMPONENT_UNCONNECTED: Final = "STAGE_COMPONENT_UNCONNECTED"
STAGE_HISTORY_TOO_LONG: Final = "STAGE_HISTORY_TOO_LONG"
STAGE_BUILD_REJECTED: Final = "STAGE_BUILD_REJECTED"
#: 作れない理由の識別子 → 人に見せる言葉（検査の順）。
STAGE_REASON_WORDS: Final[Mapping[str, str]] = {
    STAGE_NOT_APPLICABLE: "書かれた操作をカードの戦略に当てられません",
    STAGE_NOT_ENTRY_ONLY: "入口・注文・損切り・決済のどれかがカードと違います",
    STAGE_ENTRY_WIDENED: "カードに無い売買の向きか、入る条件が増えています",
    STAGE_CONDITION_REWIRED: "残した条件の部品が、カードと違う物を読んでいます",
    STAGE_SAME_AS_OTHER: "カードか前の段とまったく同じです",
    STAGE_COMPONENT_UNKNOWN: "部品が部品のカタログに無いか、部品の版が合いません",
    STAGE_COMPONENT_UNCONNECTED: "どこにもつながらない部品が残っています（要らない部品は外します）",
    STAGE_HISTORY_TOO_LONG: "部品が見る過去の長さ（履歴窓）が長すぎるか、測れません",
    STAGE_BUILD_REJECTED: "段の戦略が、読み込み・組み立て・複雑さの検査を通りません",
}
#: 損切りか決済がまだ読んでいる部品の条件を外した段の注意（決定 2026-12-24、1 回目の 9）。
STALE_NOTE: Final = "損切りか決済の元の値が古いことがあります"
#: 注文の前の確認の条件を変えた段の注意（D45 §19.3 の 19）。
CONFIRMATION_NOTE: Final = (
    "注文の前の確認が取れる時点と、損切りが元の値を読む時点が、カードと違うことがあります"
)
#: 段の要約値の種類（戦略の中身の指紋 `StrategyRef` の `strategy_digest`。D04 §13.2。決定
#: 2026-12-24、2 回目の 1）。格子の軸は宣言の値（各軸の先頭の値）を入れて計算する。
DIGEST_KIND: Final = "strategy_digest"
#: 段の一覧を別のファイルに置けるカード: 固定済みの押し目の戦略の 1 枚だけ（決定 D45-10）。
STAGE_FILE_CARDS: Final = ("h-20261204-h4-dow-fib-pullback",)

_OUTPUT: Final = "output:"
_MARKET: Final = "market:"
_FOUR_ROLES: Final = ("trigger", "order", "protection", "exit")
_SIDES: Final = {"long_allowed": "買い", "short_allowed": "売り"}
_PERMISSION: Final = "permission_from_condition"
#: 注文の前の確認の部品と、条件を受け取る入力。
_FILTER: Final = "condition_filter"
_FILTER_INPUT: Final = "condition"
#: 段でつなぎ替えてよい入力（部品の名前 → 入力の名前）: 条件をまとめる所（「すべて成り立つ」
#: 「どれか 1 つ」）と、条件を受け取る所（「取引の許可」・注文の前の確認）だけ（人間の決定
#: 2026-12-24、4 回目の 1 = A）。部品の版は問わない。ここに無い部品のつなぎ替えは段を外す。
_REWIRABLE: Final[Mapping[str, tuple[str, ...]]] = {
    "all_conditions": ("conditions",),
    "any_condition": ("conditions",),
    _PERMISSION: tuple(_SIDES),
    _FILTER: (_FILTER_INPUT,),
}
_HEX64: Final = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class StageDraft:
    """操作を当てた段 1 つと、コンパイルの前に分かる検査の結果。"""

    number: int
    name: str
    strategy_id: str
    reason: str | None
    problems: tuple[str, ...] = ()
    #: 段の戦略の宣言の本体（当てられなかった段は `None`）。
    strategy: Mapping[str, Any] | None = None
    #: 段が使う格子の軸と、部品が外れたので使わない軸。
    axes: tuple[Axis, ...] = ()
    dropped_axes: tuple[tuple[str, str], ...] = ()
    #: 外した条件の部品のうち、損切りか決済がまだ読んでいる使用箇所。
    stale_sources: tuple[str, ...] = ()
    #: 注文の前の確認の条件がカードと違うか（注意の印）。
    confirmation_changed: bool = False


@dataclass(frozen=True, slots=True)
class StageResult:
    """段 1 つの検査の結果。`reason` が `None` なら作れる（`digest` は戦略の中身の指紋）。"""

    number: int
    name: str
    strategy_id: str
    reason: str | None
    problems: tuple[str, ...] = ()
    digest: str | None = None
    dropped_axes: tuple[tuple[str, str], ...] = ()
    stale_sources: tuple[str, ...] = ()
    #: 注文の前の確認の条件がカードと違うか（注意の印）。
    confirmation_changed: bool = False
    #: 段の戦略の宣言の本体と格子の軸（作れる段だけ。段を実行する側（B-2）が使う）。
    strategy: Mapping[str, Any] | None = field(default=None, repr=False)
    axes: tuple[Axis, ...] = ()

    @property
    def buildable(self) -> bool:
        return self.reason is None


def stage_strategy_id(experiment_id: str, number: int) -> str:
    """段の戦略の識別子（実験の識別子と段の番号から機械が付ける。番号は 0 から）。"""
    return f"{experiment_id}_stage{number}"


def stages_record(results: Sequence[StageResult]) -> dict[str, Any]:
    """事前登録の注記の項目 `stages`（要約値と検査の結果。文と成績は入れない）。"""
    return {
        "digest_kind": DIGEST_KIND,
        "items": [
            {
                "number": result.number,
                "strategy_id": result.strategy_id,
                "reason": result.reason,
                "digest": result.digest,
                "dropped_axes": [
                    {"instance": instance, "parameter": parameter}
                    for instance, parameter in result.dropped_axes
                ],
                "stale_sources": list(result.stale_sources),
                "confirmation_changed": result.confirmation_changed,
            }
            for result in results
        ],
    }


def registered_problem(result: StageResult, registered: object) -> str | None:
    """作り直した段が、事前登録の記録 `registered`（`stages_record` の形）と違えば、その理由の文。

    比べるのは、番号・識別子・作れない理由・要約値・使わない軸。注意の印は比べない（段の戦略は
    変わらず、印の付け方の直しで段を捨てないため）。記録に段が無い・記録が読めないのも違う扱い。
    """
    keys = ("number", "strategy_id", "reason", "digest", "dropped_axes")
    listed = registered.get("items") if isinstance(registered, Mapping) else None
    if not isinstance(registered, Mapping) or registered.get("digest_kind") != DIGEST_KIND:
        return "事前登録の記録に段の要約値が無いか、要約値の種類が違う"
    found = [
        item
        for item in (listed if isinstance(listed, list) else [])
        if isinstance(item, Mapping) and item.get("number") == result.number
    ]
    if len(found) != 1:
        return f"事前登録の記録に、段 {result.number} がちょうど 1 つ無い"
    built = stages_record([result])["items"][0]
    different = [key for key in keys if found[0].get(key) != built[key]]
    return f"事前登録と違う（{'・'.join(different)}）" if different else None


# --- 戦略の宣言のたどり方 ----------------------------------------------------------------


def _canonical(value: object) -> str:
    """型まで含めて比べる字面（`1` と `1.0` と `true` を区別する）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _by_instance(strategy: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["instance_id"]: item for item in strategy["components"]}


def _sources(item: Mapping[str, Any], name: str | None = None) -> list[str]:
    """使用箇所の入力（`name` を渡せばその入力だけ）の接続元の並び。"""
    inputs = item.get("inputs") or {}
    listed = [inputs.get(name)] if name is not None else list(inputs.values())
    return [source for value in listed for source in (value if isinstance(value, list) else [])]


def _instance(source: str) -> str | None:
    """接続元が部品の出力なら、その使用箇所の名前。"""
    if not source.startswith(_OUTPUT):
        return None
    return source[len(_OUTPUT) :].partition(".")[0]


def _upstream(components: Mapping[str, Mapping[str, Any]], starts: Iterable[str]) -> frozenset[str]:
    """`starts` の接続元と、そこから入力をさかのぼって着く接続元の全部。"""
    found: set[str] = set()
    pending = list(starts)
    while pending:
        source = pending.pop()
        if source in found:
            continue
        found.add(source)
        instance = _instance(source)
        if instance is not None and instance in components:
            pending += _sources(components[instance])
    return frozenset(found)


def _instances(sources: Iterable[str]) -> frozenset[str]:
    return frozenset(name for source in sources if (name := _instance(source)) is not None)


def _role(strategy: Mapping[str, Any], role: str) -> list[str]:
    reference = strategy["roles"].get(role)
    return [f"{_OUTPUT}{reference}"] if reference is not None else []


def _series(strategy: Mapping[str, Any]) -> frozenset[str]:
    """戦略が読む系列（`<通貨>/<時間足>/<価格基準>`。入力の市場データと、足の確定の起動）。"""
    found: set[str] = set()
    for item in strategy["components"]:
        found |= {
            source[len(_MARKET) :].partition(":")[0]
            for source in _sources(item)
            if source.startswith(_MARKET)
        }
        triggers = item.get("triggers")
        for trigger in triggers if isinstance(triggers, list) else []:
            series = trigger.get("series") if isinstance(trigger, dict) else None
            if isinstance(series, str):
                found.add(series)
    return frozenset(found)


# --- 個々の検査 --------------------------------------------------------------------------


def _apply(
    card: Mapping[str, Any], axes: Sequence[Axis], stage: Stage
) -> tuple[dict[str, Any], str | None]:
    """段の操作を書いた順に当てる。戻り値は戦略の本体と、足した「いつも成り立つ条件」の名前。"""
    strategy: dict[str, Any] = thaw(card)
    known = set(_by_instance(card))
    added: str | None = None
    for index, frozen_operation in enumerate(stage.operations):
        operation = thaw(frozen_operation)
        where = f"操作 {index + 1}"
        if operation["op"] == "add_component":
            added = operation["component"]["instance_id"]
            if added in known:
                raise ChangeRejected(
                    STAGE_NOT_APPLICABLE, [f"{where}: 足す部品の名前がカードの部品と同じ"]
                )
        apply_strategy_operation(strategy, axes, operation, where, keep_axis_components=False)
    if _series(strategy) - _series(card):
        raise ChangeRejected(
            STAGE_NOT_APPLICABLE, ["カードが読まない系列（通貨・時間足）を読んでいる"]
        )
    return strategy, added


def _without_wiring(item: Mapping[str, Any], names: Iterable[str] | None = None) -> dict[str, Any]:
    """使用箇所から、入力のつなぎ（`names` を渡せばその入力だけ）を除いた写し。"""
    inputs = item.get("inputs") or {}
    dropped = set(inputs) if names is None else set(names)
    kept = {key: value for key, value in inputs.items() if key not in dropped}
    return {key: value for key, value in item.items() if key != "inputs"} | {"inputs": kept}


def _order_filter(strategy: Mapping[str, Any]) -> str | None:
    """注文の前の確認の役割の使用箇所（条件を受け取る確認の部品でなければ `None`）。"""
    name = next(iter(_instances(_role(strategy, "execution_filter"))), None)
    item = _by_instance(strategy).get(name) if name is not None else None
    return name if item is not None and item.get("component") == _FILTER else None


def _not_entry_only(card: Mapping[str, Any], stage: Mapping[str, Any]) -> list[str]:
    """入口・注文・損切り・決済からさかのぼった部品・つなぎ・値の、カードとの違い。

    注文と損切りは注文の前の確認の結果を読むので、確認が読む条件も注文の上流に入る。確認の条件も
    入る条件なので、そこから**だけ**着く部品は、外すこととつなぎの違いを数えない（つなぎは検査 3・4
    が見る）。残っていれば設定の値はカードと同じこと。確認の部品そのもの・ほかの道でも読まれる部品は
    今までどおり全部を比べる（人間の決定 2026-12-25、5 回目の 1 = A。D45 §19.3 の 17・18）。
    注文も損切りも確認の結果を読まない形のカードでも同じに比べるよう、確認の役割もたどり始めに
    入れる。
    """
    before, after = _by_instance(card), _by_instance(stage)
    roles = (*_FOUR_ROLES, "execution_filter")
    starts = [source for role in roles for source in _role(card, role)]
    whole = _instances(_upstream(before, starts))
    order_filter = _order_filter(card)
    # 確認が条件を読まないとみなしたときに着く部品 = ほかの道で読まれる部品。
    cut = {
        name: _without_wiring(item, (_FILTER_INPUT,)) if name == order_filter else item
        for name, item in before.items()
    }
    fixed = _instances(_upstream(cut, starts))
    problems: list[str] = []
    for name in sorted(whole):
        old, new = before.get(name), after.get(name)
        if name == order_filter and old is not None and new is not None:
            old, new = (_without_wiring(item, (_FILTER_INPUT,)) for item in (old, new))
        elif name not in fixed:
            if old is None or new is None:
                continue
            if _canonical(_without_wiring(old)) != _canonical(_without_wiring(new)):
                problems.append(f"使用箇所 {name}（注文の前の確認の条件）の設定の値がカードと違う")
            continue
        if _canonical(old) != _canonical(new):
            problems.append(f"使用箇所 {name} が外れているか、つなぎか値がカードと違う")
    return problems


def _confirmation_changed(card: Mapping[str, Any], stage: Mapping[str, Any]) -> bool:
    """注文の前の確認が読む条件（さかのぼった全部）が、カードと違うか。

    違えば、確認が取れる時点と、損切りが元の値を読む時点が変わりうる（注意の印。D45 §19.3 の 19）。
    """
    name = _order_filter(card)
    if name is None:
        return False

    def read(strategy: Mapping[str, Any]) -> str:
        components = _by_instance(strategy)
        starts = _sources(components[name], _FILTER_INPUT)
        found = sorted(_instances(_upstream(components, starts)))
        return _canonical([starts, [components.get(each) for each in found]])

    return read(card) != read(stage)


def _fixed_value(
    components: Mapping[str, Mapping[str, Any]],
    axes: Sequence[Axis],
    source: str,
    visiting: frozenset[str] = frozenset(),
) -> bool | None:
    """接続元の条件がいつも同じ値なら、その値（つなぎから分からなければ `None`）。"""
    instance = _instance(source)
    item = components.get(instance) if instance is not None else None
    if item is None or instance is None or instance in visiting:
        return None
    if item.get("component") == "constant_condition":
        if any(axis.instance == instance for axis in axes):
            return None
        value = ((item.get("parameters") or {}).get("value") or {}).get("value")
        return value if isinstance(value, bool) else None
    if item.get("component") not in ("all_conditions", "any_condition"):
        return None
    deciding: bool = item.get("component") == "any_condition"
    values = [
        _fixed_value(components, axes, each, visiting | {instance}) for each in _sources(item)
    ]
    if deciding in values:
        return deciding
    return (not deciding) if values and None not in values else None


def _entry_parts(strategy: Mapping[str, Any]) -> dict[str, list[str]]:
    """入る条件の部分ごとの出発点の接続元（買い・売り・注文の前の確認・有効に保つ条件）。"""
    components = _by_instance(strategy)
    parts: dict[str, list[str]] = {}
    permission = next(iter(_instances(_role(strategy, "market_state"))), None)
    if permission is not None:
        item = components.get(permission, {})
        parts |= {label: _sources(item, name) for name, label in _SIDES.items()}
    parts["注文の前の確認"] = _role(strategy, "execution_filter")
    bindings = strategy["opportunity_validity"].get("bindings") or []
    parts["取引機会を有効に保つ条件"] = [f"{_OUTPUT}{b['source']}" for b in bindings]
    return parts


def _widened(
    card: Mapping[str, Any], stage: Mapping[str, Any], axes: Sequence[Axis], added: str | None
) -> list[str]:
    """カードに無い売買の向き・入る条件が増えていないか（決定 2026-12-24、2 回目の 3 = C）。"""
    before, after = _by_instance(card), _by_instance(stage)
    problems: list[str] = []
    for name in _instances(_role(card, "market_state")):
        if before[name].get("component") != _PERMISSION:
            return ["取引してよい向きを決める部品を読めないので、向きを確かめられない"]
        without = [
            {key: value for key, value in item.items() if key != "inputs"}
            for item in (before[name], after.get(name, {}))
        ]
        if _canonical(without[0]) != _canonical(without[1]):
            return ["取引してよい向きを決める部品が外れているか、カードと違う"]
    card_parts, stage_parts = _entry_parts(card), _entry_parts(stage)
    allowed = frozenset({f"{_OUTPUT}{added}.condition"} if added is not None else ())
    for label, starts in card_parts.items():
        new = stage_parts[label]
        extra = _upstream(after, new) - _upstream(before, starts) - allowed
        if extra:
            problems.append(f"{label}: カードのこの部分に無い接続元を使っている（{len(extra)} 件）")
        if label not in _SIDES.values():
            continue
        if [_fixed_value(before, axes, source) for source in starts] != [False]:
            continue
        direct = before[str(_instance(starts[0]))]
        same = new == starts and _canonical(direct) == _canonical(
            after.get(str(_instance(starts[0])))
        )
        if direct.get("component") == "constant_condition":
            if not same:
                problems.append(f"{label}: カードで許していない向きのつなぎか値が変わっている")
        elif [_fixed_value(after, axes, source) for source in new] != [False]:
            problems.append(f"{label}: カードで許していない向きを許しうる")
    return problems


def _rewired(card: Mapping[str, Any], stage: Mapping[str, Any]) -> list[str]:
    """カードと段の両方にある部品のうち、つなぎ替えてよい所のほかの入力が変わったもの。"""
    before, after = _by_instance(card), _by_instance(stage)
    problems: list[str] = []
    for name in sorted(before.keys() & after.keys()):
        allowed = _REWIRABLE.get(str(before[name].get("component")), ())
        old, new = before[name].get("inputs") or {}, after[name].get("inputs") or {}
        problems += [
            f"使用箇所 {name} の入力 {key} のつなぎがカードと違う"
            for key in sorted(old.keys() | new.keys())
            if key not in allowed and _canonical(old.get(key)) != _canonical(new.get(key))
        ]
    return problems


def _is_condition(components: Mapping[str, Mapping[str, Any]], source: str) -> bool:
    item = components.get(_instance(source) or "")
    if item is None:
        return False
    try:
        registration = INITIAL_CATALOG.get(
            ContractKey(str(item.get("component")), item["component_version"])
        )
    except (KernelValueError, KeyError):
        return False
    port = source.partition(".")[2]
    output = registration.contract.outputs.get(port) if registration is not None else None
    return output is not None and output.data_type == CONDITION_STATE_V1


def _stale_sources(card: Mapping[str, Any], stage: Mapping[str, Any]) -> tuple[str, ...]:
    """条件の出力を入る条件から外したのに、損切りか決済がまだ読んでいる使用箇所。

    つなぎだけから見つけるので、実際には値が古くならない段にも印が付きうる（決定 2026-12-24、
    1 回目の 9 = A の説明のとおり）。
    """
    before, after = _by_instance(card), _by_instance(stage)
    card_parts, stage_parts = _entry_parts(card), _entry_parts(stage)
    removed = {
        source
        for label, starts in card_parts.items()
        for source in _upstream(before, starts) - _upstream(after, stage_parts[label])
        if _is_condition(before, source)
    }
    starts = [source for role in ("protection", "exit") for source in _role(stage, role)]
    return tuple(sorted(_instances(removed) & _instances(_upstream(after, starts))))


def _identity(strategy: Mapping[str, Any], added: str | None) -> str:
    """まったく同じ戦略かを比べる字面（部品の並びの順と、足した条件の名前の違いは数えない）。"""
    body = thaw(strategy)
    if added is not None:
        placeholder = "\0added"
        for item in body["components"]:
            if item["instance_id"] == added:
                item["instance_id"] = placeholder
            for sources in (item.get("inputs") or {}).values():
                sources[:] = [
                    f"{_OUTPUT}{placeholder}.{source.partition('.')[2]}"
                    if _instance(source) == added
                    else source
                    for source in sources
                ]
    body["components"].sort(key=lambda item: item["instance_id"])
    return _canonical(body)


def draft_stages(
    strategy: Mapping[str, Any],
    axes: Sequence[Axis],
    stages: Sequence[Stage],
    *,
    experiment_id: str,
) -> tuple[StageDraft, ...]:
    """段ごとに操作を当て、コンパイルの前に分かる検査 1〜5 を当てる。

    `strategy`・`axes` は、読込とコンパイルを通ったカードの戦略と格子（カードの検査の後に呼ぶ）。
    """
    card = thaw(strategy)
    seen = {_identity(card, None)}
    drafts: list[StageDraft] = []
    for number, stage in enumerate(stages):
        base = (number, stage.name, stage_strategy_id(experiment_id, number))
        try:
            built, added = _apply(card, axes, stage)
        except ChangeRejected as exc:
            drafts.append(StageDraft(*base, STAGE_NOT_APPLICABLE, exc.problems))
            continue
        problems = _not_entry_only(card, built)
        reason = STAGE_NOT_ENTRY_ONLY if problems else None
        if reason is None and (problems := _widened(card, built, axes, added)):
            reason = STAGE_ENTRY_WIDENED
        if reason is None and (problems := _rewired(card, built)):
            reason = STAGE_CONDITION_REWIRED
        identity = _identity(built, added)
        if reason is None and identity in seen:
            reason, problems = STAGE_SAME_AS_OTHER, ["カードか前の段とまったく同じ戦略になる"]
        seen.add(identity)
        if reason is not None:
            drafts.append(StageDraft(*base, reason, tuple(problems)))
            continue
        kept = _by_instance(built)
        drafts.append(
            StageDraft(
                *base,
                None,
                (),
                freeze(built),
                tuple(axis for axis in axes if axis.instance in kept),
                tuple(
                    (axis.instance, axis.parameter) for axis in axes if axis.instance not in kept
                ),
                _stale_sources(card, built),
                _confirmation_changed(card, built),
            )
        )
    return tuple(drafts)


# --- 固定済みのカードの段の別のファイル -------------------------------------------------------


class StageFileError(ValueError):
    """段の別のファイルが書式に合わない（`problems` に食い違いを並べる）。"""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True, slots=True)
class StageFile:
    """固定済みのカードの段の一覧（カードの識別子と、カードのファイルの SHA-256 で結ぶ）。"""

    card_id: str
    card_sha256: str
    stages: tuple[Stage, ...]


def stage_file_path(card_id: str) -> str:
    return f"{STAGES_DIR}/{card_id}.yaml"


def stage_digests_path(card_id: str) -> str:
    """固定済みのカードの段の要約値の記録（段の一覧のファイルの隣。D45 §20.2）。"""
    return f"{STAGES_DIR}/{card_id}.digests.yaml"


def frozen_stages_record(
    listed: StageFile, raw: bytes, results: Sequence[StageResult]
) -> dict[str, Any]:
    """固定済みのカードの段の要約値の記録の中身（`raw` は段の一覧のファイルのバイト列）。

    `stages` は、ほかのカードの事前登録の注記の項目 `stages` と同じ形。文と成績は入れない。
    """
    return {
        "schema_version": 1,
        "card": listed.card_id,
        "card_sha256": listed.card_sha256,
        "stages_sha256": hashlib.sha256(raw).hexdigest(),
        "stages": stages_record(results),
    }


def parse_stage_file(raw: bytes, *, path: str | None = None) -> StageFile:
    """`research/hypotheses/stages/<カード>.yaml` を読む（形の誤りは `StageFileError`）。

    項目は `schema_version`（1）・`card`・`card_sha256`・`stages`（カードの版 4 の欄と同じ形）。
    """
    try:
        data = load_yaml_mapping(Path(path or "stages.yaml"), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError):
        raise StageFileError(["YAML として読めない"]) from None
    problems = plain_problems(data, "stages")
    if problems:
        raise StageFileError(problems)
    if set(data) != {"schema_version", "card", "card_sha256", "stages"}:
        raise StageFileError(["`schema_version`・`card`・`card_sha256`・`stages` の 4 項目でない"])
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        problems.append("`schema_version`: 1 でない")
    card_id, digest = data["card"], data["card_sha256"]
    if card_id not in STAGE_FILE_CARDS:
        problems.append("`card`: 段を別のファイルに書けるカードでない（決定 D45-10）")
    elif path is not None and Path(path).name != f"{card_id}.yaml":
        problems.append("ファイル名が `card` と違う")
    if not isinstance(digest, str) or _HEX64.fullmatch(digest) is None:
        problems.append("`card_sha256`: SHA-256（16 進 64 文字の小文字）でない")
    problems += stage_list_problems(data["stages"])
    if problems:
        raise StageFileError(problems)
    return StageFile(card_id, digest, parse_stages(data["stages"]))
