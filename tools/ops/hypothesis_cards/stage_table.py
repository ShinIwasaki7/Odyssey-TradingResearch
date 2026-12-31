"""固定済みのカードの段の比較の表を作るコマンドの本体（`write-stage-table`。D45 §21）。

段を作り直して事前登録の記録（main に入った物）と照らし、段の名前・1 つ前の行から足した条件・作れ
ない理由を並べて `odyssey_fx.app.stage_table` に渡す。**成績の値は表示しない**。
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.composition import ExecutionLocked
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.stage_table import write_stage_tables
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.stage_table import StagesNotSettled
from odyssey_fx.evaluation.domain.stage_comparison import (
    REGISTERED_DIFFERS,
    ListedStage,
    StageCaution,
    StageListing,
)
from odyssey_fx.evaluation.domain.stage_run import StageRefusal
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey
from tools.ops.hypothesis_cards.card import CardFormatError, parse_card
from tools.ops.hypothesis_cards.frozen import thaw
from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
from tools.ops.hypothesis_cards.run_stage import LOCKED
from tools.ops.hypothesis_cards.screening import frozen_card
from tools.ops.hypothesis_cards.stages import (
    STAGE_FILE_CARDS,
    StageResult,
    _by_instance,
    _entry_parts,
    _instance,
    _is_condition,
    _upstream,
    registered_problem,
)

__all__ = ["added_conditions", "stage_listing", "write_card_stage_table"]

#: 条件をまとめるだけの部品と、いつも成り立つ条件（「足した条件」に数えない）。
_NOT_CONDITIONS: Final = ("all_conditions", "any_condition", "constant_condition")


def _conditions(strategy: Mapping[str, Any]) -> dict[str, frozenset[str]]:
    """入る条件の部分（買い・売りなど）ごとの、条件の接続元。"""
    components = _by_instance(strategy)
    return {
        label: frozenset(
            source
            for source in _upstream(components, starts)
            if _is_condition(components, source)
            and components[str(_instance(source))].get("component") not in _NOT_CONDITIONS
        )
        for label, starts in _entry_parts(strategy).items()
    }


def _condition_name(strategy: Mapping[str, Any], source: str) -> str:
    """部品のカタログの短い名前と、使用箇所の名前（例: `終値の比較（h4_trend）`）。"""
    instance = str(_instance(source))
    component = _by_instance(strategy)[instance]
    key = ContractKey(str(component["component"]), component["component_version"])
    registration = INITIAL_CATALOG.get(key)
    description = None if registration is None else registration.contract.description
    name = str(component["component"]) if description is None else description.name
    return f"{name}（{instance}）"


def _by_source(
    strategy: Mapping[str, Any], first: Mapping[str, frozenset[str]], other: Any
) -> list[str]:
    """`first` にだけある条件を、同じ条件の部分をまとめて並べる。"""
    parts: dict[str, list[str]] = {}
    for label, sources in first.items():
        for source in sources - other.get(label, frozenset()):
            parts.setdefault(source, []).append(label)
    return [
        f"{'・'.join(labels)}: {_condition_name(strategy, source)}"
        for source, labels in sorted(parts.items())
    ]


def added_conditions(
    previous: Mapping[str, Any] | None, strategy: Mapping[str, Any] | None, *, first: bool = False
) -> tuple[str, ...]:
    """1 つ前の行の戦略から足した条件と、外した条件の文（D45 §4.6 の 1）。

    `first` は最初の行（比べる前の行が無いので、残っている条件を並べる）。どちらかの戦略が作れない
    ときは、その旨の 1 文。
    """
    if strategy is None:
        return ("作れない段なので、足した条件を並べない",)
    after = _conditions(strategy)
    if first:
        return tuple(_by_source(strategy, after, {})) or ("なし（入る条件を全部外した段）",)
    if previous is None:
        return ("1 つ前の段が作れないので、足した条件を並べない",)
    before = _conditions(previous)
    texts = _by_source(strategy, after, before)
    texts += [f"外した条件 — {text}" for text in _by_source(previous, before, after)]
    return tuple(texts) or ("条件の数は同じ（条件の設定の値か、まとめ方だけが違う）",)


def _cautions(
    result: StageResult, registered: object, *, differs: bool
) -> tuple[StageCaution, ...]:
    """表に書く、段の注意の印。

    事前登録の記録の印を写す。印の付け方を後で直しても、実行済みの段の表を作れるように、作り直した
    印との違いは見ない（決定 B2-29 と同じ向き。D45 §21.2 の 29）。「事前登録と違う」とした段だけは、
    記録を使えないので、作り直した印を書く。
    """
    stale, changed = bool(result.stale_sources), result.confirmation_changed
    if not differs and isinstance(registered, Mapping):
        # 「事前登録と違う」でない段は、記録にこの番号がちょうど 1 つある（`registered_problem`）。
        (item,) = (each for each in registered["items"] if each["number"] == result.number)
        stale, changed = bool(item["stale_sources"]), bool(item["confirmation_changed"])
    marks = ((StageCaution.STALE_SOURCES, stale), (StageCaution.CONFIRMATION_CHANGED, changed))
    return tuple(caution for caution, marked in marks if marked)


def stage_listing(
    card_id: str,
    card_strategy: Mapping[str, Any],
    results: Sequence[StageResult],
    registered: object,
) -> StageListing:
    """作り直した段と事前登録の記録から、表に使う段の一覧を作る。"""
    stages = []
    previous: Mapping[str, Any] | None = None
    for result in results:
        reason = result.reason
        differs = registered_problem(result, registered) is not None
        if differs:
            reason = REGISTERED_DIFFERS
        strategy = None if reason is not None or result.strategy is None else thaw(result.strategy)
        stages.append(
            ListedStage(
                number=result.number,
                name=result.name,
                added=added_conditions(previous, strategy, first=result.number == 0),
                strategy_digest=None if reason is not None else result.digest,
                not_buildable=reason,
                cautions=_cautions(result, registered, differs=differs),
            )
        )
        previous = strategy
    return StageListing(
        card_id=card_id,
        rerun=card_id in STAGE_FILE_CARDS,
        stages=tuple(stages),
        card_added=added_conditions(previous, thaw(card_strategy)),
    )


def _declared(values: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """`--unavailable <段の番号か card>=<理由の識別子>` の並び。"""
    found = []
    for value in values:
        key, mark, reason = value.partition("=")
        if not mark:
            raise ToolFailure(f"--unavailable は <段の番号か card>=<理由の識別子>: {value!r}")
        found.append((key, reason))
    return tuple(sorted(found))


def write_card_stage_table(
    repo: Path,
    card_id: str,
    results: Sequence[StageResult],
    registered: object,
    *,
    unavailable: Sequence[str],
    artifacts_root: Path,
) -> int:
    """表を書き、終了コードを返す（0 = 書いた、1 = まだ作れない・出せない、2 = 入力・ツールの誤り、
    3 = 最初の版のロックをほかの処理が持っている）。"""
    try:
        card = parse_card(frozen_card(DirView(repo), card_id))
        outcome = write_stage_tables(
            card.experiment_id,
            stage_listing(card_id, card.strategy, results, registered),
            _declared(unavailable),
            artifacts_root=artifacts_root,
            repo_root=repo,
        )
    except ExecutionLocked as exc:
        print(f"LOCKED: {exc}", file=sys.stderr)
        return LOCKED
    except StagesNotSettled as exc:
        print(f"段の比較の表: まだ作れない — {exc}")
        return 1
    except (CardFormatError, ConfigError, KernelValueError, OSError, ToolFailure) as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    refusal = outcome if isinstance(outcome, StageRefusal) else outcome.refusal
    if refusal is not None:
        print(f"段の比較の表: 出せない — {refusal.detail}（{refusal.reason.value}）")
    if isinstance(outcome, StageRefusal):
        return 1
    for path in outcome.paths:
        print(f"段の比較の表: {path}")
    print("次: `odyssey-fx experiment report` で、最初の版のレポートを作り直す")
    return 0
