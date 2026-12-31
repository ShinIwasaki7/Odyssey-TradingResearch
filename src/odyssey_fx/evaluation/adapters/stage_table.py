"""段の比較の表の成果物（D45 §4.6・§7.1・§21、実装 B-3）。

保存先は `runs/experiments/<カードの実験>/v1/stages/table/` の下の
`<結末の記録の SHA-256>.<組>.<番号>.json`。最初の版の記録（結末の記録を含む）は 1 バイトも変えず、
試行台帳にも書かない（人間の決定 2026-12-31。D45 §21.1 の 3 = A）。表の記録の読み書きは、この
モジュールだけが行う。

- 表は上書きしない。中身が変わったら次の番号で新しく書き、一番大きい番号の表を使う。
- 表は、材料（段の一覧と「出せない」理由など。表の中に残す）・段の結果のファイル・最初の版の記録・
  試行台帳から作る。レポートは同じ材料から作り直し、保存した表と 1 つでも違えば「一致しない」とする
  （`checked_stage_table`）。
- 段の結果は、**試行台帳に合う終わりの行がある物だけ**を使う。
- 段の名前・作れない理由・要約値・注意の印は、事前登録の記録と照らす（合成が渡す口
  `StageTableSources`）。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_str
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters._decode import int_of, keys, list_of, str_of
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    _canonical_json,
    _read_json_value,
    _write_new_json,
    ensure_experiment_directory,
    experiment_directory,
    read_experiment_manifest,
    read_experiment_outcome,
    read_path_records,
    read_selections,
    read_trade_diagnostics,
    read_unit_records,
    run_directory,
)
from odyssey_fx.evaluation.adapters.stage_artifact import (
    STAGES_DIRECTORY,
    card_outcome_digest,
    read_stage_result,
    stage_result_path,
)
from odyssey_fx.evaluation.application.baseline_comparison import path_downside_ratio
from odyssey_fx.evaluation.application.stage_execution import open_opportunities
from odyssey_fx.evaluation.application.stage_ledger import recorded_stage_end, stage_stopped_midway
from odyssey_fx.evaluation.domain.baseline_comparison import ProfileValue, ValueMissing
from odyssey_fx.evaluation.domain.experiment import ExperimentManifest, ExperimentOutcome
from odyssey_fx.evaluation.domain.search import (
    StageLedgerResult,
    TrialLedgerLine,
    TrialPhase,
    TrialUnitKey,
    VariantOutcome,
)
from odyssey_fx.evaluation.domain.splits import SplitSpec
from odyssey_fx.evaluation.domain.stage_comparison import (
    CARD_ROW_KEY,
    REGISTERED_DIFFERS,
    STAGE_TABLE_SCHEMA_VERSION,
    CardMeasured,
    CellMissing,
    ListedStage,
    RowFound,
    StageCaution,
    StageListing,
    StageRowState,
    StageTable,
    StageTableInputs,
    UnavailableReason,
    build_stage_table,
    card_figures,
    same_result,
    stage_figures,
    sum_open,
)
from odyssey_fx.evaluation.domain.stage_run import (
    CARD_RERUN,
    OpenOpportunities,
    ProgramDigests,
    StageRefusal,
    StageRow,
    StageRunResult,
    plan_stage,
)
from odyssey_fx.evaluation.domain.trade_diagnostics import trade_diagnostics_digest
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar

__all__ = [
    "CheckedStageTable",
    "RegisteredStage",
    "RegisteredStages",
    "StageCard",
    "StageTableSources",
    "StagesNotSettled",
    "assemble_stage_table",
    "checked_stage_table",
    "has_stage_table",
    "measure_card",
    "read_stage_card",
    "version_refusal",
    "write_checked_tables",
]

#: `v1/stages/` の下の、表の保存先の名前。
_TABLE_DIRECTORY: Final = "table"
_NAME: Final = re.compile(
    r"(?P<outcome>[0-9a-f]{64})\.(?P<variant>[a-z]+)\.(?P<number>[1-9]\d*)\.json"
)
_READ_ERRORS: Final = (KernelValueError, KeyError, TypeError, ValueError, ArithmeticError)


class StagesNotSettled(KernelValueError):
    """結果も「出せない」理由も無い段が残っているので、表を作らない（D45 §7.2 の全段の決着）。"""


@dataclass(frozen=True, slots=True)
class RegisteredStage:
    """事前登録の記録にある段 1 つ（名前は、段の一覧の本文から読む）。"""

    number: int
    name: str
    strategy_digest: str | None
    not_buildable: str | None
    cautions: tuple[StageCaution, ...]


@dataclass(frozen=True, slots=True)
class RegisteredStages:
    """事前登録の記録にある、カードの段の全部。

    `rerun` は、カードの行も実行し直すカードか。段の一覧が、カードの中でなく別のファイルにあるカード
    （固定済みの押し目の 1 枚。決定 B1-1・B2-1）だけが真になる。
    """

    rerun: bool
    stages: tuple[RegisteredStage, ...]


@dataclass(frozen=True, slots=True)
class StageTableSources:
    """合成が渡す、レポートの照合の材料。

    - `protection`: カードの戦略の、ストップロスの部品の使用箇所の名前。
    - `registered`: カードの識別子から、事前登録の記録にある段の全部を読む（読めない・この実験の
      記録でないなら `KernelValueError`）。
    """

    protection: str
    registered: Callable[[str], RegisteredStages]


@dataclass(frozen=True, slots=True)
class StageCard:
    """表に使う、カードの最初の版の記録。"""

    root: Path
    directory: Path
    manifest: ExperimentManifest
    outcome: ExperimentOutcome
    outcome_digest: ContentDigest


@dataclass(frozen=True, slots=True)
class CheckedStageTable:
    """材料から作り直して同じだった表（確かめられた値だけを持つ）。

    `withheld` は、カードの行に、計算し直して確かめられないので「記録に無い」に替えた値があるか。
    最初の版の計算の詳細が片づけられた後の、年率化下側偏差比率と、残った取引機会の数だけがそうなる
    （D45 §21.2 の 33）。
    """

    table: StageTable
    withheld: bool


def read_stage_card(root: Path, directory: Path) -> StageCard | None:
    """最初の版の記録を読む（結末の記録に組の結果が無ければ `None`）。"""
    outcome = read_experiment_outcome(directory)
    if outcome is None or outcome.search is None:
        return None
    return StageCard(
        root=Path(root),
        directory=Path(directory),
        manifest=read_experiment_manifest(directory),
        outcome=outcome,
        outcome_digest=card_outcome_digest(directory),
    )


# --- 材料から表を作る --------------------------------------------------------------------------


def _side(card: StageCard, variant: Variant) -> VariantOutcome:
    side = None if card.outcome.search is None else card.outcome.search.variants.of(variant)
    if side is None:
        raise KernelValueError(f"最初の版は組 {variant.value} を実行していない")
    return side


def version_refusal(card: StageCard) -> StageRefusal | None:
    """最初の版そのものが比べに使えない理由（段を実行する時と同じ検査。D45 §7.2）。"""
    split = card.manifest.split
    if not isinstance(split, SplitSpec) or card.outcome.search is None:
        raise KernelValueError("段の比較は、探索の実験の最初の版にだけ作る（D45 §4.4）")
    recorded = {
        variant: read_selections(card.directory, variant)
        for variant, _ in card.outcome.search.variants.items()
    }
    plan = plan_stage(card.outcome, recorded, split.folds, card.manifest.trials, ())
    return plan if isinstance(plan, StageRefusal) else None


def measure_card(
    card: StageCard, variant: Variant, *, calendar: TradingCalendar | None, protection: str
) -> CardMeasured:
    """最初の版の計算の詳細から、カードの行の年率化下側偏差比率と、残った取引機会の数を計算する。

    詳細（`runs/<run_id>/`）が 1 つでも片づけられていれば「記録に無い」。あるのに読めなければ、
    比率は「読めない」、数は `None`。
    """
    side = _side(card, variant)
    repository = FileSystemResultRepository(root=card.root)
    _, ends = read_path_records(card.directory, variant)
    _, units = read_unit_records(card.directory, variant)
    path_runs = [end.run_id for _, end in sorted(ends.items())]
    validation_runs = [
        units[TrialUnitKey(variant, item.fold_index, TrialPhase.VALIDATION, trial)].run_id
        for item in side.selections
        if (trial := item.selected_trial_index) is not None
    ]

    def kept(runs: Sequence[object]) -> bool:
        return all(run_directory(card.root, run).is_dir() for run in runs)

    def counted(runs: Sequence[Any]) -> OpenOpportunities | None:
        if not kept(runs):
            return None
        try:
            return sum_open([open_opportunities(repository, run, protection) for run in runs])
        except KernelValueError:
            return None

    ratio: ProfileValue
    if not kept(path_runs):
        ratio = ValueMissing.NOT_RECORDED.value
    else:
        try:
            ratio = path_downside_ratio(side.path, ends, repository, calendar)
        except KernelValueError:
            ratio = CellMissing.UNREADABLE.value
    return CardMeasured(ratio, counted(path_runs), counted(validation_runs))


def _usable_result(
    card: StageCard, row: StageRow, strategy: ContentDigest, lines: Sequence[TrialLedgerLine]
) -> tuple[StageRunResult, str] | UnavailableReason:
    """台帳に合う終わりの行がある結果と、ファイルの SHA-256（使えなければ、まだ無い物の名前）。"""
    result = read_stage_result(card.directory, row)
    if result is None:
        return UnavailableReason.STOPPED_MIDWAY
    path = stage_result_path(card.directory, row, card.outcome_digest)
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    ended = recorded_stage_end(
        lines,
        card=card.manifest.experiment_id,
        card_outcome=card.outcome_digest,
        stage=row.name,
        strategy=result.strategy_digest,
        result_digest=ContentDigest.sha256(sha256),
    )
    if ended is None:
        return UnavailableReason.RESULT_NOT_RECORDED
    if (ended is StageLedgerResult.AVAILABLE) != (result.failure is None):
        raise KernelValueError(f"{row.name}: 試行台帳の終わり方が、結果のファイルと違う")
    if result.strategy_digest != strategy:
        raise KernelValueError(f"{row.name}: 結果の戦略の要約値が、事前登録の値と違う")
    return result, sha256


def _require_possible_reason(
    card: StageCard,
    row: StageRow,
    strategy: ContentDigest,
    declared: str,
    usable: UnavailableReason,
    lines: Sequence[TrialLedgerLine],
    label: str,
) -> None:
    """「出せない」理由が、結果のファイルの有無・台帳の行と食い違わないか（D45 §21.2 の 30）。

    - 結果のファイルがあれば、「合う終わりの行が無い」だけ。無ければ、それは書けない。
    - 「計算が途中で止まった」は、この段の始めの行が台帳にあり、終わりの行が無いときだけ（まだ実行
      していない段を「出せない」にしない。D45 §7.2 の全段の決着）。
    """
    unrecorded = UnavailableReason.RESULT_NOT_RECORDED
    if (usable is unrecorded) != (declared == unrecorded.value):
        there = "ある" if usable is unrecorded else "無い"
        raise KernelValueError(
            f"{label} の「出せない」理由 {declared} が、結果のファイルが{there}ことと食い違う"
        )
    if declared == UnavailableReason.STOPPED_MIDWAY.value and not stage_stopped_midway(
        lines,
        card=card.manifest.experiment_id,
        card_outcome=card.outcome_digest,
        stage=row.name,
        strategy=strategy,
    ):
        raise KernelValueError(
            f"{label} を「計算が途中で止まった」とは書けない: 試行台帳に、始めの行だけの記録が無い"
        )


def _row_found(
    card: StageCard,
    variant: Variant,
    row: StageRow,
    strategy: ContentDigest,
    declared: str | None,
    lines: Sequence[TrialLedgerLine],
) -> tuple[RowFound, StageRunResult | None]:
    label = "カードの行（実行し直し）" if row == CARD_RERUN else f"段 {row.number}"
    usable = _usable_result(card, row, strategy, lines)
    if isinstance(usable, UnavailableReason):
        if declared is None:
            missing = (
                "結果のファイルが無い"
                if usable is UnavailableReason.STOPPED_MIDWAY
                else "結果のファイルに合う終わりの行が、読んだ試行台帳に無い"
            )
            raise StagesNotSettled(f"{label} がまだ決まっていない: {missing}")
        _require_possible_reason(card, row, strategy, declared, usable, lines, label)
        return RowFound(StageRowState.UNAVAILABLE, declared), None
    result, sha256 = usable
    if declared is not None:
        raise KernelValueError(f"{label} には結果があるので、「出せない」とは書けない")
    if result.failure is not None:
        failed = UnavailableReason.CALCULATION_FAILED.value
        return RowFound(StageRowState.UNAVAILABLE, failed, result.failure, sha256), None
    (side,) = (item for item in result.variants if item.variant is variant)
    figures = stage_figures(side)
    return RowFound(StageRowState.AVAILABLE, None, None, sha256, figures), result


def _diagnostics(card: StageCard, variant: Variant) -> Any:
    """最初の版の取引の診断（結末の記録のダイジェストと照らす）。"""
    report = read_trade_diagnostics(card.directory, variant)
    recorded = {item.variant: item.digest for item in card.outcome.trade_diagnostics}
    if (None if report is None else trade_diagnostics_digest(report)) != recorded.get(variant):
        raise KernelValueError("最初の版の取引の診断が、結末の記録のダイジェストと一致しない")
    return report


def assemble_stage_table(
    card: StageCard,
    variant: Variant,
    inputs: StageTableInputs,
    lines: Sequence[TrialLedgerLine],
) -> StageTable:
    """材料・段の結果・最初の版の記録・試行台帳の行 `lines` から、組 1 つの表を作る。

    まだ決まっていない段があれば `StagesNotSettled`、記録どうしが食い違えば `KernelValueError`。
    """
    side = _side(card, variant)
    listing = inputs.listing
    refused = version_refusal(card)
    found: list[RowFound] = []
    results: list[StageRunResult] = []
    same: bool | None = None
    if refused is None:
        for stage in listing.stages:
            if stage.strategy_digest is None:
                found.append(RowFound(StageRowState.NOT_BUILDABLE, stage.not_buildable))
                continue
            item, result = _row_found(
                card,
                variant,
                StageRow(stage.number),
                ContentDigest.sha256(stage.strategy_digest),
                inputs.reason_for(str(stage.number)),
                lines,
            )
            found.append(item)
            results += [result] if result is not None else []
        program = ProgramDigests.of_outcome(card.outcome)
        if listing.rerun:
            strategy = card.manifest.strategy_ref.digest
            declared = inputs.reason_for(CARD_ROW_KEY)
            item, again = _row_found(card, variant, CARD_RERUN, strategy, declared, lines)
            found.append(item)
            if again is None and results:
                raise KernelValueError("カードの行が「出せない」のに、段の結果がある")
            if again is not None:
                program = again.program
                (rerun,) = (each for each in again.variants if each.variant is variant)
                same = same_result(side.path, rerun.path)
        else:
            if inputs.measured is None:
                raise KernelValueError("カードの行の値が、表の材料に無い")
            figures = card_figures(side.path, _diagnostics(card, variant), inputs.measured)
            found.append(RowFound(StageRowState.AVAILABLE, figures=figures))
        if any(result.program.differences(program) for result in results):
            raise KernelValueError("段の結果を作ったプログラムか環境が、カードの行と違う")
    return build_stage_table(
        experiment_id=card.manifest.experiment_id,
        card_outcome=card.outcome_digest,
        variant=variant,
        inputs=inputs,
        rested_folds=sum(item.selected_trial_index is None for item in side.selections),
        found=found,
        same_as_first=same,
        refusal=None if refused is None else refused.reason.value,
    )


# --- 成果物の書き読み --------------------------------------------------------------------------


def _payload(table: StageTable) -> dict[str, Any]:
    return {"schema_version": STAGE_TABLE_SCHEMA_VERSION, "table": _canonical_json(table)}


def _latest(card: StageCard, variant: Variant) -> tuple[Path, int] | None:
    """今の結末の記録に対する、一番大きい番号の表の場所と番号。"""
    place = card.directory / STAGES_DIRECTORY / _TABLE_DIRECTORY
    if place.is_symlink() or place.parent.is_symlink():
        raise KernelValueError(f"{place} がリンクなので読まない")
    if not place.is_dir():
        return None
    numbers = [
        int(match["number"])
        for path in place.iterdir()
        if (match := _NAME.fullmatch(path.name)) is not None
        and (match["outcome"], match["variant"]) == (card.outcome_digest.hex, variant.value)
    ]
    if not numbers:
        return None
    return _table_path(card, variant, max(numbers)), max(numbers)


def has_stage_table(card: StageCard, variant: Variant) -> bool:
    """今の結末の記録に対する表があるか。"""
    return _latest(card, variant) is not None


def _table_path(card: StageCard, variant: Variant, number: int) -> Path:
    name = f"{card.outcome_digest.hex}.{variant.value}.{number}.json"
    return card.directory / STAGES_DIRECTORY / _TABLE_DIRECTORY / name


def _write_new_table(card: StageCard, table: StageTable) -> Path:
    latest = _latest(card, table.variant)
    payload = _payload(table)
    if latest is not None and _read_json_value(latest[0], "stage table") == payload:
        return latest[0]
    path = _table_path(card, table.variant, 1 if latest is None else latest[1] + 1)
    ensure_experiment_directory(card.root, path.parent)
    _write_new_json(path, payload, "a stage table")
    return path


def _optional_text(value: object, label: str) -> str | None:
    return None if value is None else str_of(value, label)


def _open_of(value: object) -> OpenOpportunities | None:
    if value is None:
        return None
    item = keys(value, ("without_stop", "other"), "open opportunities")
    return OpenOpportunities(
        int_of(item["without_stop"], "without_stop"), int_of(item["other"], "other")
    )


def _measured_of(value: object) -> CardMeasured | None:
    if value is None:
        return None
    item = keys(value, ("downside_ratio", "path_open", "validation_open"), "measured")
    text = str_of(item["downside_ratio"], "downside_ratio")
    ratio: ProfileValue = decimal_from_str(text) if text[:1] in "-0123456789" else text
    return CardMeasured(ratio, _open_of(item["path_open"]), _open_of(item["validation_open"]))


def _listing_of(value: object) -> StageListing:
    item = keys(value, ("card_id", "rerun", "stages", "card_added"), "listing")
    names = ("number", "name", "added", "strategy_digest", "not_buildable", "cautions")
    stages = []
    for each in list_of(item["stages"], "listing.stages"):
        stage = keys(each, names, "listed stage")
        stages.append(
            ListedStage(
                number=int_of(stage["number"], "number"),
                name=str_of(stage["name"], "name"),
                added=tuple(str_of(text, "added") for text in list_of(stage["added"], "added")),
                strategy_digest=_optional_text(stage["strategy_digest"], "strategy_digest"),
                not_buildable=_optional_text(stage["not_buildable"], "not_buildable"),
                cautions=tuple(StageCaution(x) for x in list_of(stage["cautions"], "cautions")),
            )
        )
    return StageListing(
        card_id=str_of(item["card_id"], "card_id"),
        rerun=item["rerun"],
        stages=tuple(stages),
        card_added=tuple(str_of(x, "card_added") for x in list_of(item["card_added"], "added")),
    )


def _inputs_of(payload: object) -> StageTableInputs:
    """保存した表から、材料だけを読む（ほかの欄は、作り直した表と丸ごと比べる）。"""
    whole = keys(payload, ("schema_version", "table"), "stage table")
    if int_of(whole["schema_version"], "schema_version") != STAGE_TABLE_SCHEMA_VERSION:
        raise KernelValueError(f"unknown stage table schema_version {whole['schema_version']!r}")
    table = whole["table"]
    if not isinstance(table, Mapping):
        raise KernelValueError("stage table must be a JSON object")
    item = keys(table.get("inputs"), ("listing", "declared", "measured"), "stage table.inputs")
    declared = []
    for each in list_of(item["declared"], "declared"):
        key, reason = list_of(each, "declared")
        declared.append((str_of(key, "declared"), str_of(reason, "declared")))
    return StageTableInputs(
        listing=_listing_of(item["listing"]),
        declared=tuple(declared),
        measured=_measured_of(item["measured"]),
    )


def _registered_view(listing: StageListing) -> list[tuple[object, ...]]:
    return [
        (item.number, item.name, item.strategy_digest, item.not_buildable, item.cautions)
        for item in listing.stages
    ]


def _require_registered(listing: StageListing, registered: RegisteredStages) -> None:
    """表の段の名前・作れない理由・要約値・注意の印と、カードの行も実行し直すカードかの印が、事前登録の
    記録と同じか。

    「事前登録と違う」とした段だけは、記録と違うこと自体が理由なので、番号と名前だけを比べる。
    """
    written = {
        item.number: item for item in listing.stages if item.not_buildable == REGISTERED_DIFFERS
    }
    recorded: list[tuple[object, ...]] = [
        (item.number, item.name, None, REGISTERED_DIFFERS, written[item.number].cautions)
        if item.number in written
        else (item.number, item.name, item.strategy_digest, item.not_buildable, item.cautions)
        for item in registered.stages
    ]
    if _registered_view(listing) != recorded:
        raise KernelValueError("段の名前か作れない理由が、事前登録の記録と違う")
    if listing.rerun != registered.rerun:
        raise KernelValueError(
            "カードの行も実行し直すカードかの印が、事前登録の記録（段の一覧の場所）と違う"
        )


def _require_same_measure(kept: CardMeasured, again: CardMeasured) -> None:
    """計算の詳細から計算し直せた値が、表の値と同じか（違えば `KernelValueError`）。

    詳細が片づけられて計算し直せない値は、ここでは比べない（呼び出し側が「記録に無い」にする）。
    """
    gone = ValueMissing.NOT_RECORDED.value
    for saved, found in (
        (kept.downside_ratio, None if again.downside_ratio == gone else again.downside_ratio),
        (kept.path_open, again.path_open),
        (kept.validation_open, again.validation_open),
    ):
        if found is not None and saved != found:
            raise KernelValueError("カードの行の値が、最初の版の計算の詳細から計算した値と違う")


def _checked_payload(
    card: StageCard,
    variant: Variant,
    payload: object,
    *,
    lines: Sequence[TrialLedgerLine],
    calendar: TradingCalendar | None,
    sources: StageTableSources,
) -> CheckedStageTable:
    """表の成果物の中身 `payload` を、事前登録の記録と、材料から作り直した表に照らす。"""
    try:
        inputs = _inputs_of(payload)
    except _READ_ERRORS as exc:
        raise KernelValueError(f"段の比較の表の形が違う（{type(exc).__name__}）") from exc
    _require_registered(inputs.listing, sources.registered(inputs.listing.card_id))
    table = assemble_stage_table(card, variant, inputs, lines)
    if json.dumps(_payload(table), sort_keys=True) != json.dumps(payload, sort_keys=True):
        raise KernelValueError("保存した表が、段の結果と最初の版の記録から作り直した表と違う")
    if inputs.measured is None or table.refusal is not None:
        return CheckedStageTable(table, withheld=False)
    again = measure_card(card, variant, calendar=calendar, protection=sources.protection)
    _require_same_measure(inputs.measured, again)
    if again == inputs.measured:
        return CheckedStageTable(table, withheld=False)
    shown = assemble_stage_table(card, variant, replace(inputs, measured=again), lines)
    return CheckedStageTable(shown, withheld=True)


def checked_stage_table(
    card: StageCard,
    variant: Variant,
    *,
    lines: Sequence[TrialLedgerLine],
    calendar: TradingCalendar | None,
    sources: StageTableSources,
) -> CheckedStageTable:
    """一番新しい表を読み、材料から作り直した表と照らす。

    無い・読めない・一致しないときは `KernelValueError`（表を使わない）。カードの行の値のうち、
    計算の詳細が片づけられて計算し直せない物は、表を作る時と同じに「記録に無い」にする。
    """
    latest = _latest(card, variant)
    if latest is None:
        raise KernelValueError("段の比較の表が無い")
    return _checked_payload(
        card,
        variant,
        _read_json_value(latest[0], "stage table"),
        lines=lines,
        calendar=calendar,
        sources=sources,
    )


def write_checked_tables(
    card: StageCard,
    tables: Sequence[StageTable],
    *,
    lines: Sequence[TrialLedgerLine],
    calendar: TradingCalendar | None,
    sources: StageTableSources,
) -> tuple[Path, ...]:
    """全部の組の表を新しい番号で書き、場所を返す（一番新しい表と中身が同じ組は、何も書かない）。

    **書く前に**、レポートが読む時と同じ照合を全部の組に当てる。1 つでも合わなければ例外
    （`KernelValueError`）で、ファイルを 1 つも書かない。
    """
    expected = experiment_directory(card.root, card.manifest.experiment_name, 1)
    if card.directory != expected:
        raise KernelValueError("段の比較の表は、最初の版のディレクトリにだけ書く（D45 §4.4）")
    for table in tables:
        _checked_payload(
            card,
            table.variant,
            _payload(table),
            lines=lines,
            calendar=calendar,
            sources=sources,
        )
    return tuple(_write_new_table(card, table) for table in tables)
