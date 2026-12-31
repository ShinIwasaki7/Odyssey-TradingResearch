"""段の結果のファイル（D45 §7.1・§20.2）。

保存先は `runs/experiments/<カードの実験>/v1/stages/<段の名前>/<結末の記録の SHA-256>.json`。
段は最初の版にだけ作る（D45 §4.4）ので、版は 1 だけ。

- ファイルの名前に、使った最初の版の結末の記録の SHA-256 を使う。最初の版が実行し直されて結末の
  記録が変わると、前の段の結果は引かれなくなり、新しい結果は別の名前で並ぶ（前の結果は消さない。
  仮決定 k）。
- 新しく作るだけで、同じ名前があれば何も書かずに失敗する（R4）。最初の版の記録には触らない。
- 書くときも読むときも、実験の識別子・組・期間ごとの試行の番号が、最初の版の結末の記録と同じことを
  確かめる。
- 読むときは、型から作り直した中身が元と 1 つも違わないことを確かめる。

指標の値だけは正規化エンコード（D02 §9.3）に規則の無い経過時間を含むので、ここで形を決める
（経過時間はマイクロ秒の整数）。ほかは正規化エンコードの形のまま書く。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.common.money import CurrencyCode, Money, PriceOffset, decimal_from_str
from odyssey_fx.common.refs import CodeDigest, ContentDigest, EnvDigest, LockDigest
from odyssey_fx.evaluation.adapters._decode import int_of, keys, list_of, str_of
from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_OUTCOME_FILE,
    _canonical_json,
    _path_summary_of,
    _read_json_value,
    _run_record_of,
    _segment_end_of,
    _trade_diagnostics_of,
    _write_new_json,
    ensure_experiment_directory,
    experiment_directory,
    read_experiment_outcome,
)
from odyssey_fx.evaluation.domain.baseline_comparison import ProfileValue
from odyssey_fx.evaluation.domain.metrics import (
    AmountValue,
    CountValue,
    DurationValue,
    MetricCaveat,
    MetricId,
    MetricKind,
    MetricRecord,
    MetricUnavailableReason,
    MetricValue,
    PriceOffsetValue,
    RatioValue,
    Unavailable,
)
from odyssey_fx.evaluation.domain.stage_run import (
    OpenOpportunities,
    ProgramDigests,
    StageFoldResult,
    StageRow,
    StageRunResult,
    StageVariantResult,
)
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "STAGES_DIRECTORY",
    "STAGE_RESULT_SCHEMA_VERSION",
    "card_outcome_digest",
    "read_stage_result",
    "stage_result_path",
    "write_stage_result",
]

#: 版のディレクトリの下の、段の結果の保存先の名前。
STAGES_DIRECTORY: Final = "stages"
#: 書く書式の番号。番号 1（経路の年率化下側偏差比率が無い）のファイルも読む（D45 §21）。段は最初の版
#: と同じコミットで実行するので、番号 2 より前のプログラムのカードの段は、番号 1 で書かれる。
STAGE_RESULT_SCHEMA_VERSION: Final = 2
_FIRST_SCHEMA_VERSION: Final = 1
_MICROSECOND: Final = timedelta(microseconds=1)
_READ_ERRORS: Final = (KernelValueError, KeyError, TypeError, ValueError, ArithmeticError)


def card_outcome_digest(directory: Path) -> ContentDigest:
    """最初の版の結末の記録のファイルの SHA-256（`directory` は版のディレクトリ）。"""
    path = Path(directory) / EXPERIMENT_OUTCOME_FILE
    if path.is_symlink() or not path.is_file():
        raise KernelValueError(f"{path} is not a readable experiment outcome file")
    return ContentDigest.sha256(hashlib.sha256(path.read_bytes()).hexdigest())


def stage_result_path(directory: Path, row: StageRow, card_outcome: ContentDigest) -> Path:
    """段の結果のファイルの場所（`directory` は最初の版のディレクトリ）。"""
    return Path(directory) / STAGES_DIRECTORY / row.name / f"{card_outcome.hex}.json"


# --- 指標 --------------------------------------------------------------------------------


def _metric_payload(record: MetricRecord) -> dict[str, Any]:
    value = record.value
    body: Any
    match value:
        case AmountValue():
            body = _canonical_json(value.amount)
        case RatioValue():
            body = _canonical_json(value.ratio)
        case CountValue():
            body = value.count
        case DurationValue():
            body = value.duration // _MICROSECOND
        case PriceOffsetValue():
            body = _canonical_json(value.offset.value)
        case Unavailable():
            body = None
    return {
        "metric": record.metric_id.value,
        "kind": value.kind.value,
        "value": body,
        "unavailable_reason": value.reason.value if isinstance(value, Unavailable) else None,
        "caveats": [item.value for item in record.caveats],
        "observation_count": record.observation_count,
        "inputs": [item.value for item in record.inputs],
    }


def _metric_value(kind: MetricKind, body: Any) -> MetricValue:
    match kind:
        case MetricKind.AMOUNT:
            item = keys(body, ("amount", "currency"), "metric.value")
            amount = decimal_from_str(str_of(item["amount"], "metric.value"))
            return AmountValue(Money(amount, CurrencyCode(str_of(item["currency"], "currency"))))
        case MetricKind.RATIO:
            return RatioValue(decimal_from_str(str_of(body, "metric.value")))
        case MetricKind.COUNT:
            return CountValue(int_of(body, "metric.value"))
        case MetricKind.DURATION:
            return DurationValue(int_of(body, "metric.value") * _MICROSECOND)
        case MetricKind.PRICE_OFFSET:
            return PriceOffsetValue(PriceOffset(decimal_from_str(str_of(body, "metric.value"))))


def _metric_of(payload: object) -> MetricRecord:
    names = (
        "metric",
        "kind",
        "value",
        "unavailable_reason",
        "caveats",
        "observation_count",
        "inputs",
    )
    item = keys(payload, names, "metric")
    kind, reason = MetricKind(item["kind"]), item["unavailable_reason"]
    return MetricRecord(
        metric_id=MetricId(item["metric"]),
        value=_metric_value(kind, item["value"])
        if reason is None
        else Unavailable(kind, MetricUnavailableReason(reason)),
        caveats=tuple(MetricCaveat(each) for each in list_of(item["caveats"], "metric.caveats")),
        observation_count=int_of(item["observation_count"], "metric.observation_count"),
        inputs=tuple(TraceTable(each) for each in list_of(item["inputs"], "metric.inputs")),
    )


# --- 結果 --------------------------------------------------------------------------------


def _ratio_payload(item: StageVariantResult) -> dict[str, Any]:
    """経路の年率化下側偏差比率の欄（番号 1 の形には欄が無い）。"""
    ratio = item.path_downside_ratio
    if ratio is None:
        return {}
    has_value = isinstance(ratio, Decimal)
    return {
        "path_downside_ratio": {
            "value": _canonical_json(ratio) if has_value else None,
            "missing": None if has_value else ratio,
        }
    }


def _payload(result: StageRunResult) -> dict[str, Any]:
    first = result.variants[0].path_downside_ratio is None
    return {
        "schema_version": _FIRST_SCHEMA_VERSION if first else STAGE_RESULT_SCHEMA_VERSION,
        "experiment_id": _canonical_json(result.experiment_id),
        "card_outcome_sha256": result.card_outcome.hex,
        "stage": result.row.number,
        "strategy_digest": result.strategy_digest.hex,
        "code_digest": result.program.code.digest.hex,
        "lock_digest": result.program.lock.digest.hex,
        "env_digest": result.program.env.digest.hex,
        "variants": {
            item.variant.value: {
                "folds": [
                    {
                        "fold_index": fold.fold_index,
                        "trial_index": fold.trial_index,
                        "run": _canonical_json(fold.run),
                        "metrics": [_metric_payload(record) for record in fold.metrics],
                        "open_opportunities": _canonical_json(fold.open_opportunities),
                    }
                    for fold in item.folds
                ],
                "segments": _canonical_json(item.segments),
                "segment_open_opportunities": _canonical_json(item.segment_open_opportunities),
                "path": _canonical_json(item.path),
                "trade_diagnostics": _canonical_json(item.trade_diagnostics),
                **_ratio_payload(item),
            }
            for item in result.variants
        },
    }


def _digest(value: object, label: str) -> ContentDigest:
    return ContentDigest.sha256(str_of(value, label))


def _open_of(payload: object) -> OpenOpportunities | None:
    if payload is None:
        return None
    item = keys(payload, ("without_stop", "other"), "open_opportunities")
    return OpenOpportunities(
        without_stop=int_of(item["without_stop"], "open_opportunities.without_stop"),
        other=int_of(item["other"], "open_opportunities.other"),
    )


def _fold_of(payload: object) -> StageFoldResult:
    names = ("fold_index", "trial_index", "run", "metrics", "open_opportunities")
    item = keys(payload, names, "stage fold")
    trial, run = item["trial_index"], item["run"]
    return StageFoldResult(
        fold_index=int_of(item["fold_index"], "stage fold.fold_index"),
        trial_index=None if trial is None else int_of(trial, "stage fold.trial_index"),
        run=None if run is None else _run_record_of(run),
        metrics=tuple(_metric_of(each) for each in list_of(item["metrics"], "stage fold.metrics")),
        open_opportunities=_open_of(item["open_opportunities"]),
    )


def _ratio_of(payload: object) -> ProfileValue:
    item = keys(payload, ("value", "missing"), "path_downside_ratio")
    if item["value"] is None:
        return str_of(item["missing"], "path_downside_ratio.missing")
    return decimal_from_str(str_of(item["value"], "path_downside_ratio.value"))


def _variant_of(name: str, payload: object, version: int) -> StageVariantResult:
    names = ("folds", "segments", "segment_open_opportunities", "path", "trade_diagnostics")
    with_ratio = version != _FIRST_SCHEMA_VERSION
    item = keys(payload, (*names, "path_downside_ratio") if with_ratio else names, "stage variant")
    counted = list_of(item["segment_open_opportunities"], "stage variant.segment_open")
    return StageVariantResult(
        variant=Variant(name),
        folds=tuple(_fold_of(each) for each in list_of(item["folds"], "stage variant.folds")),
        segments=tuple(
            _segment_end_of(each) for each in list_of(item["segments"], "stage variant.segments")
        ),
        segment_open_opportunities=tuple(_open_of(each) for each in counted),
        path=_path_summary_of(item["path"]),
        trade_diagnostics=_trade_diagnostics_of(item["trade_diagnostics"]),
        path_downside_ratio=_ratio_of(item["path_downside_ratio"]) if with_ratio else None,
    )


def _result_of(payload: object) -> StageRunResult:
    names = (
        "schema_version",
        "experiment_id",
        "card_outcome_sha256",
        "stage",
        "strategy_digest",
        "code_digest",
        "lock_digest",
        "env_digest",
        "variants",
    )
    item = keys(payload, names, "stage result")
    version = int_of(item["schema_version"], "schema_version")
    if version not in (_FIRST_SCHEMA_VERSION, STAGE_RESULT_SCHEMA_VERSION):
        raise KernelValueError(f"unknown stage result schema_version {item['schema_version']!r}")
    number, variants = item["stage"], item["variants"]
    if not isinstance(variants, Mapping):
        raise KernelValueError("stage result.variants must be a JSON object")
    result = StageRunResult(
        experiment_id=ExperimentId(_digest(item["experiment_id"], "experiment_id")),
        card_outcome=_digest(item["card_outcome_sha256"], "card_outcome_sha256"),
        row=StageRow(None if number is None else int_of(number, "stage")),
        strategy_digest=_digest(item["strategy_digest"], "strategy_digest"),
        program=ProgramDigests(
            CodeDigest(_digest(item["code_digest"], "code_digest")),
            LockDigest(_digest(item["lock_digest"], "lock_digest")),
            EnvDigest(_digest(item["env_digest"], "env_digest")),
        ),
        variants=tuple(_variant_of(name, each, version) for name, each in variants.items()),
    )
    if json.dumps(_payload(result), sort_keys=True) != json.dumps(payload, sort_keys=True):
        raise KernelValueError("the stage result is not in the form it was saved in")
    return result


def _require_card(directory: Path, result: StageRunResult) -> None:
    """段の結果が、今の最初の版の結末の記録に対する物かを確かめる（違えば `KernelValueError`）。

    ハッシュ値が合っていても、別の実験の結果・最初の版が実行していない組の結果・最初の版が選んだ
    試行と違う結果は、このカードの比べに使えない（決定 B2-2・B2-19、仮決定 e）。
    """
    if card_outcome_digest(directory) != result.card_outcome:
        raise KernelValueError("段が使った結末の記録が、今の最初の版のものと違う")
    outcome = read_experiment_outcome(directory)
    if outcome is None or outcome.search is None:
        raise KernelValueError("最初の版の結末の記録に、組の結果が無い")
    if result.experiment_id != outcome.experiment_id:
        raise KernelValueError(
            f"段の結果は実験 {result.experiment_id} の物で、最初の版の実験"
            f" {outcome.experiment_id} と違う"
        )
    card = [
        (variant, [item.selected_trial_index for item in side.selections])
        for variant, side in outcome.search.variants.items()
    ]
    if card != [
        (side.variant, [fold.trial_index for fold in side.folds]) for side in result.variants
    ]:
        raise KernelValueError("段の結果の組か、期間ごとの試行の番号が、最初の版と違う")


def write_stage_result(root: Path, experiment_name: str, result: StageRunResult) -> Path:
    """段の結果を新しく書き、書いた場所を返す（既にあれば何も書かずに失敗する。R4）。

    今の最初の版の結末の記録に対する結果であることを、書く前に確かめる（`_require_card`）。
    """
    directory = experiment_directory(root, experiment_name, 1)
    if result.variants[0].path_downside_ratio is None:
        raise KernelValueError("年率化下側偏差比率の無い段の結果は、新しく書かない（D45 §21）")
    _require_card(directory, result)
    path = stage_result_path(directory, result.row, result.card_outcome)
    ensure_experiment_directory(root, path.parent)
    _write_new_json(path, _payload(result), "a stage result")
    return path


def read_stage_result(directory: Path, row: StageRow) -> StageRunResult | None:
    """今の最初の版の結末の記録に対する段の結果を読む（無ければ `None`、読めなければ例外）。"""
    outcome = card_outcome_digest(directory)
    path = stage_result_path(directory, row, outcome)
    if not (path.exists() or path.is_symlink()):
        return None
    try:
        result = _result_of(_read_json_value(path, "stage result"))
    except _READ_ERRORS as exc:
        raise KernelValueError(
            f"{path} is not a valid stage result: {type(exc).__name__}: {exc}"
        ) from exc
    if (result.row, result.card_outcome) != (row, outcome):
        raise KernelValueError(f"{path} holds the result of another stage or outcome")
    _require_card(directory, result)
    return result
