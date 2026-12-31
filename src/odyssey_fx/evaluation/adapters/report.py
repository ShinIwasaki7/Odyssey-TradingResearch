"""人間向けレポート（D07 §22）。

保存済みの成果物（記録票・結末記録・run manifest・評価 manifest・評価の表）**だけ**から、
実験ごとに Markdown のファイル1つ（`runs/experiments/<名前>/v<版>/report.md`）を作る。

- **状態と理由を先頭に置く**（D07 §22.1）。数値の表だけを見て失敗に気づかない読み方を防ぐ
  ため、結論（採用できる結果かどうか）→ なぜそうなったか → 値なしの指標 → 指標 → 集計 →
  設定と入力の特定、の順に並べる。
- **決定論**: 壁時計の時刻・絶対パスを入れない。同じ成果物からは同じバイト列が出る。レポートは
  結果ダイジェストの対象に入れない（成果物から導いた表示であり、正本ではない）。
- **表示の桁**: 比率は小数第6位まで `ROUND_HALF_EVEN` で表示し、金額は保存値をそのまま出す。
  保存値は変えない（D07 §5.1 の Q2 決定: 表示の桁は報告の関心）。

run と評価の成果物は、実験の版のディレクトリと同じ成果物のルートディレクトリ
（`<ルートディレクトリ>/runs/<run_id>/`）から読む。読めない成果物は例外にせず「読めない」とレポート
に書く（読めないこと自体が説明の対象である）。記録票が読めないとき、結末記録があるのに
読めないときだけ `KernelValueError` で止める（何の実験のレポートかを決められないため）。

Parquet を開くのはこのモジュールと `fs_store` だけである（D01 §5・ADR-0025）。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, localcontext
from enum import Enum
from pathlib import Path
from typing import Any, Final

import polars as pl

from odyssey_fx.backtest.trace.manifest import RunManifest
from odyssey_fx.backtest.trace.recorder import HistoryResetRow, column_names
from odyssey_fx.backtest.trace.result import SpreadMaterialCounts
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.money import decimal_from_str, kernel_context
from odyssey_fx.common.refs import CompiledStrategyRef, ConfigDigest, ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_OUTCOME_FILE,
    REPORT_FILE,
    FileSystemResultRepository,
    ensure_experiment_directory,
    keep_previous_report,
    read_experiment_manifest,
    read_experiment_outcome,
    write_new_file,
)
from odyssey_fx.evaluation.application.manifest import EvaluationTable
from odyssey_fx.evaluation.application.ports import ManifestReadFailure
from odyssey_fx.evaluation.domain.experiment import (
    ExperimentManifest,
    ExperimentOutcome,
    ExperimentStatus,
    all_allowed_partitions,
)
from odyssey_fx.evaluation.domain.metrics import (
    CategoryCount,
    MetricId,
    MetricRecord,
    TradeRecord,
)
from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult
from odyssey_fx.evaluation.domain.status import (
    CheckOutcome,
    ConsistencyCheckResult,
    EvaluationStatus,
)
from odyssey_fx.marketdata.domain.unobservable import (
    UNOBSERVABLE_ITEMS,
    UNOBSERVABLE_TITLE,
    unobservable_identity,
)

__all__ = [
    "ReportWrite",
    "build_report",
    "write_report",
    "write_report_text",
]

#: 参考値の指標（D07 §5.2 の表で「参考値」とした5件。§5.3・§5.4。指標集合 v4 の #22 も参考値。
#: D24 §6・決定 138）。残りは採用指標。
_REFERENCE_METRICS: Final = frozenset(
    {
        MetricId.MAX_DRAWDOWN_BALANCE.value,
        MetricId.MAX_DRAWDOWN_BALANCE_RATE.value,
        MetricId.COST_PRICE_EMBEDDED_TOTAL.value,
        MetricId.END_EQUITY_MTM.value,
        MetricId.HYPOTHETICAL_CLOSED_PROFIT.value,
        MetricId.AVERAGE_WIN_LOSS_RATIO.value,
    }
)

#: 指標の日本語名（表示だけに使う。識別子は `MetricId` のまま併記する）。
_METRIC_LABELS: Final[Mapping[str, str]] = {
    "NET_PROFIT": "純損益",
    "CLOSED_TRADE_PROFIT": "完了取引の損益",
    "TRADE_COUNT": "完了取引数",
    "WIN_RATE": "勝率",
    "MAX_DRAWDOWN_MTM": "最大ドローダウン（含み損益込み）",
    "MAX_DRAWDOWN_MTM_RATE": "最大ドローダウン率（含み損益込み）",
    "MAX_DRAWDOWN_BALANCE": "最大ドローダウン（確定損益）",
    "MAX_DRAWDOWN_BALANCE_RATE": "最大ドローダウン率（確定損益）",
    "EXPOSURE_RATE": "建玉保有時間の割合",
    "COST_CHARGED_TOTAL": "控除した費用の合計",
    "COST_PRICE_EMBEDDED_TOTAL": "価格に反映済みの費用の合計",
    "MAX_ADVERSE_FILL_OFFSET": "最大の不利約定幅",
    "END_EQUITY_MTM": "含み損益込みの最終資産",
    "HYPOTHETICAL_CLOSED_PROFIT": "仮決済損益",
    "NET_RETURN_RATE": "純収益率",
    "ANNUALIZED_RETURN": "年率化リターン",
    "ANNUALIZED_SHARPE_RATIO": "年率化シャープレシオ",
    "PROFIT_FACTOR": "プロフィットファクター",
    "AVERAGE_TRADE_PROFIT": "平均取引損益",
    # 指標集合 v4（D24 §6）。
    "NET_RETURN_RATE_CLOSED_OUT": "区間末の評価を含む純収益率",
    "AVERAGE_WIN_LOSS_RATIO": "平均利益 ÷ 平均損失",
    "ANNUALIZED_DOWNSIDE_RATIO": "年率化下側偏差比率",
}

#: 比率の表示の桁（小数第6位。D07 §22.1）。
_RATIO_QUANTUM: Final = decimal_from_str("0.000001")


class ReportWrite(Enum):
    """`write_report` の結果（D07 §22.1 の書き込み規則）。"""

    #: `report.md` が無かったので書いた。
    CREATED = "CREATED"
    #: 既存の `report.md` と内容が同じなので何もしなかった。
    UNCHANGED = "UNCHANGED"
    #: 既存の `report.md` と内容が違うので `report.<n>.md` へ退避してから書いた。
    REPLACED = "REPLACED"


# --- 読み出し -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Evaluation:
    """評価 manifest と3表（読めた場合）。"""

    manifest: Mapping[str, Any]
    tables: Mapping[EvaluationTable, tuple[Mapping[str, str | None], ...]]


def _read_rows(path: Path) -> tuple[Mapping[str, str | None], ...]:
    frame = pl.read_parquet(path)
    rows: list[Mapping[str, str | None]] = []
    for record in frame.iter_rows(named=True):
        rows.append(
            {name: (None if value is None else _cell_text(value)) for name, value in record.items()}
        )
    return tuple(rows)


def _cell_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "|".join(str(item) for item in value)
    return str(value)


#: レポートが読む3表の行の型（列の顔ぶれは平坦化の規則で型から決まる。D06 §9.1、D07 §8.1）。
_TABLE_ROW_TYPES: Final[Mapping[EvaluationTable, type]] = {
    EvaluationTable.METRICS: MetricRecord,
    EvaluationTable.CATEGORY_COUNTS: CategoryCount,
    EvaluationTable.CONSISTENCY_CHECKS: ConsistencyCheckResult,
}


def _swap_modeled(manifest: Mapping[str, Any]) -> bool:
    """評価 manifest が swap / rollover を計上した run の評価か（D29 §5.4。`true` のときだけ）。"""
    return manifest.get("swap_modeled") is True


def _tables_to_read(manifest: Mapping[str, Any]) -> Mapping[EvaluationTable, type]:
    """レポートが読む評価の表。計上した run だけ取引表も読む（スワップの表示。D29 §5.4）。

    計上しない run は今までの3表だけを読む（読む成果物を変えない。D07 §22.2）。
    """
    if not _swap_modeled(manifest):
        return _TABLE_ROW_TYPES
    return {**_TABLE_ROW_TYPES, EvaluationTable.TRADES: TradeRecord}


def _evaluation_mismatch(manifest: Mapping[str, Any], outcome: ExperimentOutcome) -> str | None:
    """評価 manifest が結末記録の指す評価そのものかを確かめる。違えば理由を返す。

    項目が欠けた・別の評価の manifest を「読めた」として数値を出すと、取り違えた成果物が
    「採用可」の表示になる（PR #48 の Codex 第3巡）。結末記録は評価の識別子・状態・結果の
    ダイジェストを持つので、それと照合する。
    """
    expected: dict[str, object] = {
        "run_id": None if outcome.run_id is None else outcome.run_id.hex,
        "run_evaluation_id": None
        if outcome.run_evaluation_id is None
        else outcome.run_evaluation_id.hex,
        "result_digest": None if outcome.result_digest is None else outcome.result_digest.hex,
        "status": None if outcome.evaluation_status is None else outcome.evaluation_status.value,
    }
    for key, value in expected.items():
        if key not in manifest:
            return f"evaluation.json に項目 {key} が無い"
        if manifest[key] != value:
            return (
                f"evaluation.json の {key} が {manifest[key]!r} で、結末記録の {value!r} と"
                "一致しない（別の評価の成果物か、書き換えられている）"
            )
    return None


def _linked_element(root: Path, parts: tuple[str, ...]) -> str | None:
    """`runs/` より下の経路の要素のうち、リンク（リンク切れを含む）の最初のものを返す。

    成果物のルートディレクトリ `runs/` より下のリンクは辿らない（D06 §9.1、R4。PR #48 の Codex
    第2系列の第4巡）。リンク越しに読んだ成果物を「読めた」とすると、別の場所の成果物で「採用可」を
    出す。返す文は `runs/` からの相対の経路で、絶対パスを入れない。
    """
    current = Path(root) / "runs"
    for index, part in enumerate(parts):
        current = current / part
        if current.is_symlink():
            return "runs/" + "/".join(parts[: index + 1])
    return None


def _read_evaluation(root: Path, outcome: ExperimentOutcome) -> _Evaluation | str:
    """結末記録が指す評価の成果物を読む。読めなければ理由（絶対パスを含めない文）を返す。

    読めたことにするのは、評価 manifest が結末記録と一致し（`_evaluation_mismatch`）、3表が
    必要な列をすべて持つときだけである。
    """
    if outcome.run_id is None or outcome.run_evaluation_id is None:  # pragma: no cover
        raise KernelValueError("the outcome has no evaluation to read")
    run_id = outcome.run_id.hex
    run_evaluation_id = outcome.run_evaluation_id.hex
    relative = f"runs/{run_id}/eval/{run_evaluation_id}"
    directory = Path(root) / "runs" / run_id / "eval" / run_evaluation_id
    linked: str | None = None
    for name in ("evaluation.json", *(f"{table.value}.parquet" for table in _TABLE_ROW_TYPES)):
        linked = linked or _linked_element(root, (run_id, "eval", run_evaluation_id, name))
    if linked is not None:
        return (
            f"{linked} がシンボリックリンクである"
            "（成果物のルートディレクトリより下のリンクは辿らない。R4）"
        )
    if not directory.is_dir():
        return f"{relative}/ が無い（またはディレクトリではない）"
    try:
        manifest = json.loads((directory / "evaluation.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, Mapping):
            return f"{relative}/evaluation.json が JSON のオブジェクトではない"
        mismatch = _evaluation_mismatch(manifest, outcome)
        if mismatch is not None:
            return f"{relative}/: {mismatch}"
        tables: dict[EvaluationTable, tuple[Mapping[str, str | None], ...]] = {}
        for table, row_type in _tables_to_read(manifest).items():
            if table not in _TABLE_ROW_TYPES:
                linked = _linked_element(
                    root, (run_id, "eval", run_evaluation_id, f"{table.value}.parquet")
                )
                if linked is not None:
                    return (
                        f"{linked} がシンボリックリンクである"
                        "（成果物のルートディレクトリより下のリンクは辿らない。R4）"
                    )
            path = directory / f"{table.value}.parquet"
            present = pl.read_parquet_schema(path)
            missing = [name for name in column_names(row_type) if name not in present]
            if missing:
                return f"{relative}/{table.value}.parquet に列 {missing} が無い"
            tables[table] = _read_rows(path)
    except OSError as exc:
        return f"{relative}/ の成果物を読めない: {type(exc).__name__}: {exc.strerror}"
    except (ValueError, pl.exceptions.PolarsError) as exc:
        return f"{relative}/ の成果物を読めない: {type(exc).__name__}"
    return _Evaluation(manifest=manifest, tables=tables)


def _read_run_manifest(root: Path, outcome: ExperimentOutcome) -> RunManifest | str:
    """結末記録が指す run manifest を読む。読めない・別の run のものなら理由を返す。"""
    if outcome.run_id is None:  # pragma: no cover - 呼び出し側で検査済み
        raise KernelValueError("the outcome has no run to read")
    run_id = outcome.run_id
    linked = _linked_element(root, (run_id.hex, "manifest.json"))
    if linked is not None:
        return (
            f"{linked} がシンボリックリンクである"
            "（成果物のルートディレクトリより下のリンクは辿らない。R4）"
        )
    read = FileSystemResultRepository(root=Path(root)).read_manifest(run_id)
    if isinstance(read, ManifestReadFailure):
        return f"runs/{run_id}/manifest.json を読めない: {read.detail}"
    if read.run_id != run_id:
        return f"runs/{run_id}/manifest.json は別の run {read.run_id} のものである"
    recorded = None if outcome.run_status is None else outcome.run_status.value
    if read.status != recorded:
        return (
            f"runs/{run_id}/manifest.json の run の状態 {read.status!r} が結末記録の"
            f" {recorded!r} と一致しない"
        )
    return read


def _read_history_resets(
    root: Path, run_id: RunId, run_manifest: RunManifest | str
) -> tuple[Mapping[str, str | None], ...] | str:
    """準備のやり直しの表（表22）を読む。読めなければ理由（絶対パスを含めない文）を返す。

    ファイルが無いことを「読めない」とするのは MT5 経路の run だけである。MT5 経路でない run
    には、この表を足す前に作った、ファイルの無い成果物がある（行を持たない表なので、出す一覧も
    無い）。
    """
    name = "HISTORY_RESETS.parquet"
    relative = f"runs/{run_id.hex}/{name}"
    linked = _linked_element(root, (run_id.hex, name))
    if linked is not None:
        return (
            f"{linked} がシンボリックリンクである"
            "（成果物のルートディレクトリより下のリンクは辿らない。R4）"
        )
    path = Path(root) / "runs" / run_id.hex / name
    if not path.exists():
        recorded = (
            isinstance(run_manifest, RunManifest)
            and run_manifest.capability_report.coverage is not None
        )
        return f"{relative} が無い" if recorded else ()
    try:
        present = pl.read_parquet_schema(path)
        missing = [column for column in column_names(HistoryResetRow) if column not in present]
        if missing:
            return f"{relative} に列 {missing} が無い"
        return _read_rows(path)
    except OSError as exc:
        return f"{relative}: {type(exc).__name__}: {exc.strerror}"
    except (ValueError, pl.exceptions.PolarsError) as exc:
        return f"{relative}: {type(exc).__name__}"


# --- 表示の補助関数 ---------------------------------------------------------------


def _code(text: object) -> str:
    return f"`{text}`"


def _cell(text: object) -> str:
    """表のセル。縦棒と改行を逃がす（Markdown の表を壊さない）。"""
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    lines.extend("| " + " | ".join(_cell(item) for item in row) + " |" for row in rows)
    return lines


def _ratio_text(text: str) -> str:
    """比率の表示（小数第6位まで `ROUND_HALF_EVEN`。保存値は変えない）。"""
    try:
        value = decimal_from_str(text)
    except KernelValueError:
        return text
    # 表示の丸めに要る桁数は値の整数部の桁数 + 小数6桁。カーネルの28桁では整数部の大きい値
    # （`1e22` など）の quantize が InvalidOperation になるので、表示のためだけに精度を足す
    # （保存値と指標の計算の精度は変えない。PR #48 の Codex 第2系列の第5巡）。
    context = kernel_context()
    context.prec = max(context.prec, value.adjusted() + 1 + 6 + 1)
    shown = value.quantize(_RATIO_QUANTUM, rounding=ROUND_HALF_EVEN, context=context)
    return format(shown, "f")


def _metric_value_text(row: Mapping[str, str | None]) -> str:
    kind = row.get("value_kind")
    if row.get("value_reason"):
        return f"値なし（{row['value_reason']}）"
    if kind == "AMOUNT":
        return f"{row.get('value_amount_amount')} {row.get('value_amount_currency')}"
    if kind == "RATIO":
        return _ratio_text(str(row.get("value_ratio")))
    if kind == "COUNT":
        return str(row.get("value_count"))
    if kind == "DURATION":
        return str(row.get("value_duration"))
    if kind == "PRICE_OFFSET":
        return str(row.get("value_offset"))
    return "（読めない値）"


def _metric_name(metric_id: str) -> str:
    label = _METRIC_LABELS.get(metric_id)
    return metric_id if label is None else f"{label}（{metric_id}）"


def _caveats(row: Mapping[str, str | None]) -> str:
    text = row.get("caveats") or ""
    return "、".join(item for item in text.split("|") if item) or "なし"


def _policy_rows(checks: Sequence[PolicyCheckResult]) -> list[list[str]]:
    return [
        [item.check.value, item.stage.value, item.outcome.value, item.expected, item.observed]
        for item in checks
        if item.outcome is not CheckOutcome.PASSED
    ]


# --- 本文 -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Inputs:
    manifest: ExperimentManifest
    outcome: ExperimentOutcome | None
    run_manifest: RunManifest | str | None
    evaluation: _Evaluation | str | None
    experiment_dir_text: str
    #: 判断履歴の表22（準備のやり直し）の行（D07 §28.3）。読めなければ理由の文（D07 §22.2）。
    history_resets: tuple[Mapping[str, str | None], ...] | str = ()


def _conclusion(inputs: _Inputs) -> str:
    """結論の1文（D07 §22.1 の順1。`COMPLETED` かつ評価 `COMPLETED` のときだけ「採用可」）。"""
    outcome = inputs.outcome
    if outcome is None:
        return (
            "**採用不可**: 結末記録が無い＝途中で止まった実験である"
            "（記録票だけが残っている。D07 §19.4）。"
        )
    if outcome.status is ExperimentStatus.REJECTED_BY_POLICY:
        return "**採用不可**: 研究ポリシーの事前検査に合格しなかったので run していない。"
    if outcome.status is ExperimentStatus.FAILED_POST_RUN_CHECK:
        return (
            "**採用不可**: 研究ポリシーの事後検査に合格しなかった"
            "（成果物は残すが採用しない。D07 §19.4）。"
        )
    # **レポートが読む成果物が1つでも読めなければ採用可にしない**（PR #48 の Codex 第4巡）。
    # 結末記録が指す run manifest・評価の成果物・準備のやり直しの表は、結果の根拠である。
    # 読めないまま「採用可」と書くと、後段の「読めない」の説明と先頭の結論が食い違う。
    if isinstance(inputs.run_manifest, str):
        return f"**採用不可**: run manifest を読めない（{inputs.run_manifest}）。"
    if isinstance(inputs.evaluation, str):
        return f"**採用不可**: 評価の成果物を読めない（{inputs.evaluation}）。"
    if isinstance(inputs.history_resets, str):
        return f"**採用不可**: 準備のやり直しの表を読めない（{inputs.history_resets}）。"
    if outcome.evaluation_status is EvaluationStatus.COMPLETED:
        return (
            "**採用可**: 研究ポリシーの検査に合格し、run と評価が正常に完了した"
            "（戦略の採否そのものは判断していない）。"
        )
    if outcome.evaluation_status is EvaluationStatus.REJECTED:
        run_status = None if outcome.run_status is None else outcome.run_status.value
        return (
            f"**採用不可**: run が正常完走していない（`{run_status}`）ので、"
            "評価は指標を出していない（D07 §10.1）。"
        )
    status = None if outcome.evaluation_status is None else outcome.evaluation_status.value
    return f"**採用不可**: 評価が正常に完了していない（`{status}`。D07 §10.1）。"


def _status_lines(inputs: _Inputs) -> list[str]:
    outcome = inputs.outcome
    if outcome is None:
        return [
            "- 実験の状態: 結末記録なし（途中で止まった）",
            "- run の状態: 不明（結末記録が無い）",
            "- 評価の状態: 不明（結末記録が無い）",
        ]
    run = "run していない" if outcome.run_status is None else _code(outcome.run_status.value)
    if outcome.run_reused:
        run += "（既存の run 成果物を再利用）"
    evaluation = (
        "評価していない"
        if outcome.evaluation_status is None
        else _code(outcome.evaluation_status.value)
    )
    return [
        f"- 実験の状態: {_code(outcome.status.value)}",
        f"- run の状態: {run}",
        f"- 評価の状態: {evaluation}",
    ]


def _metric_rows(inputs: _Inputs) -> tuple[Mapping[str, str | None], ...]:
    if not isinstance(inputs.evaluation, _Evaluation):
        return ()
    return inputs.evaluation.tables[EvaluationTable.METRICS]


def _zero_trades(inputs: _Inputs) -> bool:
    for row in _metric_rows(inputs):
        if row.get("metric_id") == MetricId.TRADE_COUNT.value:
            return row.get("value_count") == "0"
    return False


def _capability_lines(run_manifest: RunManifest) -> list[str]:
    """実行前のデータ能力検査の結果（run manifest に記録されたもの。D06 §10.5、D07 §23.3）。"""
    report = run_manifest.capability_report
    reason = None if report.reason is None else report.reason.code.value
    lines = [
        "### 実行前のデータ能力検査（run manifest の記録）",
        "",
        f"- 実行可否: {'実行可' if report.runnable else '実行不可'}"
        + ("" if reason is None else f"（理由 {_code(reason)}）"),
        f"- 戦略のコンパイル結果との一致: {'一致' if report.compiled_match else '不一致'}",
    ]
    # 検査報告は snapshot 全体（全銘柄・全期間）のものなので、表には**この run に関わる記録**
    # （run 区間と重なり、執行する銘柄の系列のもの）だけを出し、全体の件数は1行で添える。
    run_interval = run_manifest.config.run_interval
    symbol = run_manifest.config.execution_series.symbol
    results = report.integrity.results
    relevant = [
        result
        for result in results
        if result.series.symbol == symbol and result.interval.overlaps(run_interval)
    ]
    counts = Counter(
        (result.kind.value, result.severity.value, str(result.series)) for result in relevant
    )
    lines.append(
        f"- 完全性検査の記録: snapshot 全体で {len(results)} 件（全銘柄・全期間。run manifest に"
        f"全体のまま残っている）。うち run 区間（{run_interval.start}〜{run_interval.end}）と"
        f"重なる {symbol} の系列の記録は {len(relevant)} 件"
        + ("（種別・重大度・系列ごとの件数は下表）:" if counts else "")
    )
    if counts:
        lines.append("")
        lines.extend(
            _table(
                ["種別", "重大度", "系列", "件数"],
                [
                    [kind, severity, series, count]
                    for (kind, severity, series), count in sorted(counts.items())
                ],
            )
        )
        lines.append("")
    if report.hierarchy_failures:
        lines.append(f"- 下位足の階層の検査で合格でないもの: {len(report.hierarchy_failures)} 件")
    if report.diagnostics:
        lines.append("- 不合格の理由（能力検査の診断）:")
        lines.extend(f"  - {item}" for item in report.diagnostics)
    if report.refused_for_unknown_volume:
        rows: Counter[tuple[str, str, str]] = Counter()
        for source in report.sources:
            for name, count in source.provenance_counts:
                rows[(str(source.symbol), str(source.timeframe), name)] += count
        lines.append(
            "- 原ファイルの足の出所の内訳（snapshot 全体。出来高不明の足による拒否の根拠）:"
        )
        lines.append("")
        lines.extend(
            _table(
                ["銘柄", "時間足", "出所", "行数"],
                [[*key, count] for key, count in sorted(rows.items())],
            )
        )
        lines.append("")
    return lines


_MARK_NAMES: Final = {
    "confirmed": "確認済み",
    "assumed_same": "仮定付き（候補の間で変換が同じ）",
    "assumed_differs": "仮定付き（候補の間で変換が違う）",
}


def _window_text(row: Mapping[str, str | None]) -> str:
    """表22 の窓の表示（D12-127: 種類・本数・末尾から除く本数・経過時間）。"""
    kind = row.get("window_kind") or ""
    exclude = row.get("exclude_latest_bars") or "0"
    suffix = "" if exclude == "0" else f"（末尾から {exclude} 本除く）"
    if kind == "BARS":
        return f"本数 {row.get('window_bars') or ''}{suffix}"
    if kind == "DURATION":
        return f"経過時間 {row.get('window_duration') or ''} 秒{suffix}"
    if kind == "LATEST":
        return "最新足だけ"
    return kind


def _coverage_lines(inputs: _Inputs) -> list[str]:
    """データの被覆（D07 §28.3）。run manifest の能力検査の報告と「再開」群、表22 から作る。

    件数・時刻・ハッシュだけで、価格は書かない（2026-10-17 の指示 4）。
    """
    run_manifest = inputs.run_manifest
    if not isinstance(run_manifest, RunManifest):
        return ["run manifest を読めないので表示しない。"]
    coverage = run_manifest.capability_report.coverage
    if coverage is None:
        return [
            "この run の snapshot は MT5 経路ではない（無記録の分・部分観測の足の記録は無い。"
            "D06 §18.1）。",
            *_unreadable_reset_lines(inputs),
        ]
    table = coverage.time_rule_table
    lines = [
        f"- 時刻の規則の表: {_code(table.table_id)} 版 {table.version}"
        f"（SHA-256 {_code(table.sha256)}）、変換の組 {_code(table.variant.value)}、"
        f"承認済みの一覧での照合: {'承認済み' if coverage.table_approved else '承認済みでない'}"
        f"（一覧の SHA-256 {_code(coverage.approved_list_sha256)}。記録だけ）",
    ]
    if coverage.mark_days:
        lines.append(
            # D12-126: 「実行通貨・run 区間の UTC 暦日数」と明示し、
            # 全入力の確実性を表す数とは扱わない。
            f"- 実行通貨（{_code(str(run_manifest.config.execution_series.symbol))}）・run 区間の"
            " UTC 暦日数（区分の印ごと。執行する通貨の表の行で数えた日数で、戦略が読む全入力の"
            "確実性を表す数ではない）: "
            + "、".join(
                f"{_MARK_NAMES.get(mark, mark)} {days} 日" for mark, days in coverage.mark_days
            )
        )
    counts = run_manifest.resumption_counts
    lines.append(
        f"- 再開の分 {counts.resumptions} 件（ギャップの損切り {counts.stop_gap_fills}・"
        f"ギャップの利確 {counts.take_profit_gap_fills}・"
        f"待っていた成行の約定 {counts.deferred_fills}）、"
        f"無記録の中で期限切れになった注文 {counts.expired_in_unrecorded} 件、"
        f"準備のやり直し {counts.history_resets} 件"
    )
    lines.append("")
    lines.extend(
        _table(
            [
                "系列",
                "区間",
                "無記録の分数",
                "無記録の区間の数",
                "最長（分）",
                "部分観測の足",
                "無記録の足",
                "被覆率の最小",
                "取得不足",
            ],
            [
                [
                    str(item.series),
                    f"{item.interval.start}〜{item.interval.end}",
                    item.unrecorded_minutes,
                    item.unrecorded_runs,
                    item.longest_unrecorded_minutes,
                    item.partial_bars,
                    item.no_record_bars,
                    "—" if item.min_coverage is None else item.min_coverage,
                    len(item.shortfall),
                ]
                for item in coverage.series
            ],
        )
    )
    if isinstance(inputs.history_resets, str):
        lines.extend(_unreadable_reset_lines(inputs))
    elif inputs.history_resets:
        lines.append("")
        lines.append("準備のやり直し（判断履歴の表22）:")
        lines.append("")
        lines.extend(
            _table(
                [
                    "系列",
                    "無記録の足",
                    "窓",
                    "準備不足になった時刻",
                    "準備が再び整った時刻",
                ],
                [
                    [
                        row.get("series") or "",
                        row.get("no_record_bar_key_bar_start") or "",
                        _window_text(row),
                        row.get("insufficient_from") or "",
                        row.get("ready_at") or "データの終わりまで整わない",
                    ]
                    for row in inputs.history_resets
                ],
            )
        )
    lines.extend(_unobservable_lines())
    return lines


def _unreadable_reset_lines(inputs: _Inputs) -> list[str]:
    """準備のやり直しの表（表22）を読めなかったときの 1 行（読めたときは空。D07 §22.2）。"""
    if not isinstance(inputs.history_resets, str):
        return []
    return ["", f"準備のやり直しの表を読めない: {inputs.history_resets}"]


def _unobservable_lines() -> list[str]:
    """節 6 の末尾の「観測できない項目」（D07 §28.3 v2.13。D12-132 (a)）。

    MT5 経路の run だけに出す。文言はコードの固定の一覧（版付き）から出す表示で、run 成果物から
    読まない（D12 §12.8-6 の 3 の決定。原文は D12 §0.1.32）。
    """
    return [
        "",
        f"### {UNOBSERVABLE_TITLE}",
        "",
        unobservable_identity(),
        "",
        *_table(
            ["条件", "観測できない項目"],
            [[item.condition, item.item] for item in UNOBSERVABLE_ITEMS],
        ),
    ]


def _why_lines(inputs: _Inputs) -> list[str]:
    """なぜそうなったか（D07 §22.1 の順2）。合格でない検査は全件、期待値と観測値つきで。"""
    lines: list[str] = []
    checks: list[PolicyCheckResult] = list(inputs.manifest.pre_run_checks)
    if inputs.outcome is not None:
        checks.extend(inputs.outcome.outcome_checks)
    policy = _policy_rows(checks)
    lines.append("### 研究ポリシーの検査で合格でないもの")
    lines.append("")
    if policy:
        lines.extend(_table(["検査", "時点", "結果", "期待値", "観測値"], policy))
    else:
        lines.append("なし（記録された検査はすべて合格）。")
    lines.append("")

    lines.append("### run の失敗理由")
    lines.append("")
    run_manifest = inputs.run_manifest
    if run_manifest is None:
        lines.append("run していない。")
    elif isinstance(run_manifest, str):
        lines.append(f"run manifest を読めない: {run_manifest}")
    else:
        if run_manifest.reason is None:
            lines.append(f"なし（run の状態は {_code(run_manifest.status)}）。")
        else:
            lines.append(
                f"run の状態は {_code(run_manifest.status)}、失敗理由は"
                f" {_code(run_manifest.reason.code.value)}。"
            )
        lines.append("")
        lines.extend(_capability_lines(run_manifest))
    lines.extend(_unreadable_reset_lines(inputs))
    lines.append("")

    lines.append("### 整合検査で合格でないもの（読めなかったものを含む）")
    lines.append("")
    evaluation = inputs.evaluation
    if evaluation is None:
        lines.append("評価していない。")
    elif isinstance(evaluation, str):
        lines.append(f"評価の成果物を読めない: {evaluation}")
    else:
        failed = [
            [
                row.get("check"),
                row.get("level"),
                row.get("outcome"),
                row.get("table") or "",
                row.get("expected"),
                row.get("observed"),
            ]
            for row in evaluation.tables[EvaluationTable.CONSISTENCY_CHECKS]
            if row.get("outcome") != CheckOutcome.PASSED.value
        ]
        if failed:
            lines.extend(_table(["検査", "水準", "結果", "表", "期待値", "観測値"], failed))
        else:
            lines.append("なし（整合検査はすべて合格）。")
    if _zero_trades(inputs):
        lines.append("")
        lines.append("### 0取引")
        lines.append("")
        lines.append(
            "**取引が0件だったので値なしの指標がある**（取引に依存する指標は `NO_TRADES`。"
            "次の節を参照）。"
        )
    return lines


def _no_metrics_reason(inputs: _Inputs) -> str | None:
    """指標の表が無い理由（あれば）。"""
    if inputs.outcome is None:
        return "結末記録が無いので、指標は無い。"
    if inputs.evaluation is None:
        return "評価していないので、指標は無い。"
    if isinstance(inputs.evaluation, str):
        return f"評価の成果物を読めない: {inputs.evaluation}"
    if not _metric_rows(inputs):
        status = inputs.evaluation.manifest.get("status")
        return f"評価が指標を出していない（評価の状態 {_code(status)}。D07 §10.1）。"
    return None


def _unavailable_lines(inputs: _Inputs) -> list[str]:
    reason = _no_metrics_reason(inputs)
    if reason is not None:
        return [reason]
    rows = [
        [_metric_name(str(row.get("metric_id"))), row.get("value_reason")]
        for row in _metric_rows(inputs)
        if row.get("value_reason")
    ]
    if not rows:
        return ["なし（すべての指標に値がある）。"]
    return _table(["指標", "理由"], rows)


def _metric_lines(inputs: _Inputs) -> list[str]:
    reason = _no_metrics_reason(inputs)
    if reason is not None:
        # 幅の表の印の段は、指標の有無によらず表を使う run のレポートに出す（D50 第6.1節、PR 3 の
        # 仮置き 21 = B。能力検査で止まった run・評価が失敗した run も。PR #524 の Codex 3 巡目）。
        return [reason, *_spread_table_lines(inputs)]
    lines: list[str] = []
    for title, reference in (("採用指標", False), ("参考値（採否の判断に使わない）", True)):
        rows = [
            [
                _metric_name(str(row.get("metric_id"))),
                _metric_value_text(row),
                row.get("observation_count"),
                _caveats(row),
            ]
            for row in _metric_rows(inputs)
            if (str(row.get("metric_id")) in _REFERENCE_METRICS) is reference
        ]
        lines.append(f"### {title}")
        lines.append("")
        lines.extend(_table(["指標", "値", "観測数", "注記"], rows))
        lines.append("")
    lines.append(
        "比率は小数第6位まで表示している（`ROUND_HALF_EVEN`）。保存値は丸めていない"
        "（評価の成果物 `metrics.parquet` が正本）。"
    )
    lines.extend(_swap_lines(inputs))
    lines.extend(_spread_table_lines(inputs))
    return lines


#: 材料の件数が記録に無いときの文（表を読めずに止まった run。評価の記録に件数のキーが無い）。
SPREAD_MATERIALS_ABSENT: Final = "材料の件数は記録に無い（表を読めずに止まった run）。"


def spread_material_note(materials: object, *, absent: str = SPREAD_MATERIALS_ABSENT) -> str:
    """幅の表の仮定付きの印の段の「材料」の行（D50 第6.1節・第14.4節）。

    実装 PR 4 の確認ページ 2 回目の答え 3 = B: 表の材料ごとの件数（評価の記録の
    `spread_table_materials`。run のときに表から写した数）から書く。数え方と言い方（執行の通貨の
    全部のマスの和。マスと取引日の組の数）は PR 4 の仮置き 14（確認ページ 3 回目で確定）。件数が
    記録に無い run（表を読めずに止まった run）は、その旨を書く（`absent`。探索の実験の版で run に
    よって件数が違うときは、呼び出し側が理由の文を渡す）。単一実行と探索の実験の版の
    レポートで同じ文を使う（答えで替えやすいよう 1 か所に置く）。
    """
    head = "表のマスはすべて仮定付き（実際の取引との照合で確かめていない）。"
    if not isinstance(materials, Mapping) or set(materials) != {"tick", "column", "both"}:
        return head + absent
    tick, column, both = (materials[name] for name in ("tick", "column", "both"))
    return (
        head + "この通貨の表の材料（マスと取引日の組の数。値ではない）: "
        f"tick だけ {tick:,}・1 分足のスプレッドの列（補正つき）だけ {column:,}・両方 {both:,}。"
    )


#: 最終検証の run の、封印の期間の部分の材料の文（件数は出さない。D50 第6.3.1節の v0.10 の注記）。
SPREAD_SEALED_MATERIAL_NOTE: Final = (
    "封印の期間の部分は、8 通貨とも 1 分足のスプレッドの列（補正つき）から作った。件数は出さない。"
)

#: 固定の幅の結果と並べて比べない旨（D50 の PR 3 の仮置き 21 = B。研究ポリシーの版によらず出す）。
SPREAD_TABLE_COMPARE_NOTE: Final = (
    "固定の幅で走った結果（研究ポリシー第 6 版以前の固定の幅など）とは費用の前提が違うので、"
    "並べて比べない。"
)


def final_spread_lines(version_id: str, materials: SpreadMaterialCounts | None) -> tuple[str, ...]:
    """最終検証の組の run の、幅の表の仮定付きの印の行（D50 第6.3.1節の B8・v0.10 の注記）。

    件数は研究期間の部分だけ（`materials`。封印の期間の件数は持たない）。
    """
    counts = (
        None
        if materials is None
        else {"tick": materials.tick, "column": materials.column, "both": materials.both}
    )
    return (
        f"幅: 時刻と曜日で変わる幅の表（表の版 {_code(version_id)}）",
        f"研究期間の部分: {spread_material_note(counts)}",
        SPREAD_SEALED_MATERIAL_NOTE,
        SPREAD_TABLE_COMPARE_NOTE,
    )


def _spread_table_lines(inputs: _Inputs) -> list[str]:
    """幅の表の仮定付きの印の段（D50 第6.1節。表を使う run の評価だけ。表示だけ）。

    実装 PR 4 の確認ページ 1 回目の答え 1 = A（小見出しと 4 行）・軽い確認 a（「4. 指標」の節の
    スワップの小見出しの後）。表の版と件数は評価 manifest から読む（表の値は読まない。決定 P9）。
    固定の幅の run（評価 manifest に件数のキーが無い）には何も足さない（今と同じレポート）。
    """
    evaluation = inputs.evaluation
    if not isinstance(evaluation, _Evaluation):
        return []
    count = evaluation.manifest.get("spread_table_fill_count")
    if count is None:
        return []
    ref = evaluation.manifest.get("spread_table_ref")
    version = (
        _code(ref.get("version_id"))
        if isinstance(ref, Mapping)
        else "不明（run manifest を読めない）"
    )
    return [
        "",
        "### スプレッドの幅の表（時刻と曜日で変わる幅。仮定付き。D50 第6.1節）",
        "",
        f"- 幅: 時刻と曜日で変わる幅の表（表の版 {version}）",
        f"- 表で幅を付けた約定: {count} 件（run 全体。評価の記録）",
        f"- {spread_material_note(evaluation.manifest.get('spread_table_materials'))}",
        f"- {SPREAD_TABLE_COMPARE_NOTE}",
    ]


def _swap_lines(inputs: _Inputs) -> list[str]:
    """スワップの計上の小見出し（D29 §5.4。計上した run の評価だけ。表示だけ）。

    費用の合計（`COST_CHARGED_TOTAL`）にはスワップを入れない（仮置き 16【決定】）ので、費用の
    指標の後に別の小見出しで出す。完了取引の合計は取引表から、run 全体の仮定付きの付与の件数
    （未決済の建玉の付与を含む）は評価 manifest から読む。理由は持たない（仮置き 24【決定】）。
    計上しない run には何も足さない（今と同じレポート）。
    """
    evaluation = inputs.evaluation
    if not isinstance(evaluation, _Evaluation) or not _swap_modeled(evaluation.manifest):
        return []
    trades = evaluation.tables.get(EvaluationTable.TRADES, ())
    try:
        with localcontext(kernel_context()):
            total = sum(
                (decimal_from_str(str(row.get("swap_total_amount"))) for row in trades),
                decimal_from_str("0"),
            )
        accruals = sum(int(str(row.get("swap_accrual_count"))) for row in trades)
        assumed = sum(int(str(row.get("swap_assumed_count"))) for row in trades)
    except (ValueError, ArithmeticError):
        # 計上した run の取引表は swap の3列が必ず埋まる（D07 §29.2）。埋まっていない表は
        # 壊れた成果物なので、例外にせず「読めない」と書く（レポートの読み方。D07 §22.2）。
        return [
            "",
            "### スワップ（swap / rollover）の計上（費用の合計には入れない。D29 §5.4）",
            "",
            "- 取引表のスワップの列を読めない（空の値か、数として読めない値がある）。",
        ]
    ref = evaluation.manifest.get("swap_table_ref")
    version = (
        _code(ref.get("version_id"))
        if isinstance(ref, Mapping)
        else "不明（run manifest を読めない）"
    )
    currency = evaluation.manifest.get("account_currency") or ""
    return [
        "",
        "### スワップ（swap / rollover）の計上（費用の合計には入れない。D29 §5.4）",
        "",
        f"- 計上: あり（値の版 {version}）",
        f"- 完了取引 {len(trades)} 件のスワップの合計: {format(total, 'f')} {currency}".rstrip(),
        f"- 完了取引の付与の回数: {accruals} 回（うち仮定付きの値の付与 {assumed} 回）",
        "- run 全体の仮定付きの値の付与の回数（未決済の建玉の付与を含む。評価 manifest）: "
        f"{evaluation.manifest.get('swap_assumed_count')} 回",
        "- 仮定付きの値は、値が無い日・値が 0 の日を 0 で埋めた付与である（理由は持たない。"
        "金額の合計には見えず、回数でだけ見える）。",
    ]


def _category_lines(inputs: _Inputs) -> list[str]:
    evaluation = inputs.evaluation
    if evaluation is None:
        return ["評価していないので、集計は無い。" if inputs.outcome else "結末記録が無い。"]
    if isinstance(evaluation, str):
        return [f"評価の成果物を読めない: {evaluation}"]
    rows = [
        [row.get("category"), row.get("key"), row.get("count")]
        for row in evaluation.tables[EvaluationTable.CATEGORY_COUNTS]
    ]
    if not rows:
        status = _code(evaluation.manifest.get("status"))
        return [f"評価が集計を出していない（評価の状態 {status}）。"]
    return _table(["集計", "鍵", "件数"], rows)


def _optional_hex(value: ContentDigest | None) -> str:
    return "なし" if value is None else _code(value.hex)


def _ref_hex(ref: ConfigDigest | CompiledStrategyRef | None) -> str:
    """単数の識別の16進表示。探索の実験の記録票は単数の値を持たない（D09 §10.2）。"""
    return "（試行ごと）" if ref is None else _code(ref.digest.hex)


def _identity_lines(inputs: _Inputs) -> list[str]:
    """設定と入力の特定（D07 §22.1 の順6）。"""
    manifest = inputs.manifest
    outcome = inputs.outcome
    policy = manifest.research_policy_ref
    partitions = all_allowed_partitions(manifest)
    access = Counter(item.value for item in partitions.values())
    lines = [
        f"- 記録票の識別子（experiment_id）: {_code(manifest.experiment_id.hex)}",
        f"- 実験: {_code(manifest.experiment_name)} 版 {manifest.experiment_version}"
        f"（書式 v{manifest.schema_version}）",
        f"- 仮説: {manifest.hypothesis}",
        f"- 研究ポリシー: {_code(policy.policy_id)} 版 {policy.version}"
        f"（ダイジェスト {_code(policy.digest.hex)}）",
        f"- 指標集合の版: {manifest.metric_set_version}",
        f"- 探索計画・分割: {_code(manifest.search_plan)}・{_code(manifest.split)}",
        f"- snapshot: {_code(manifest.snapshot_id)}",
        "- 許可した partition: "
        + f"{len(partitions)} 件（"
        + "、".join(f"{name} {count} 件" for name, count in sorted(access.items()))
        + "）",
        f"- 設定のダイジェスト（ConfigDigest。記録票の予測値）:"
        f" {_ref_hex(manifest.expected_config_digest)}",
        f"- 戦略定義のハッシュ: {_code(manifest.strategy_ref.digest.hex)}",
        f"- コンパイル結果のハッシュ: {_ref_hex(manifest.compiled_ref)}",
    ]
    if outcome is None:
        lines.append("- 実行の識別子（run_id）: 結末記録が無いので不明")
    else:
        lines.extend(
            [
                "- 予測した実行の識別子（expected_run_id）: "
                + _optional_hex(
                    None if outcome.expected_run_id is None else outcome.expected_run_id.digest
                ),
                "- 実行の識別子（run_id）: "
                + ("run していない" if outcome.run_id is None else _code(outcome.run_id.hex)),
                f"- 評価の識別子（run_evaluation_id）: {_optional_hex(outcome.run_evaluation_id)}",
                f"- 結果のダイジェスト（result_digest）: {_optional_hex(outcome.result_digest)}",
                f"- この実行のコードのダイジェスト: {_code(outcome.code_digest.digest.hex)}",
                f"- この実行の依存 lock のダイジェスト: {_code(outcome.lock_digest.digest.hex)}",
                f"- この実行の環境のダイジェスト: {_code(outcome.env_digest.digest.hex)}",
                f"- git: {_code(outcome.git_commit or '（不明）')}"
                f"（未コミットの変更 {'あり' if outcome.git_dirty else 'なし'}）",
            ]
        )
    run_manifest = inputs.run_manifest
    if isinstance(run_manifest, RunManifest):
        lines.append(
            f"- run manifest の設定のダイジェスト: {_code(run_manifest.config_digest.digest.hex)}"
        )
    lines.append("- 記録票に保存した解決済みの設定ファイル（役割と SHA-256）:")
    lines.append("")
    lines.extend(
        _table(
            ["役割", "SHA-256"],
            [[item.role, _code(item.sha256)] for item in manifest.resolved_files],
        )
    )
    lines.append("")
    if outcome is not None and outcome.result_digest is not None:
        command = (
            "odyssey-fx experiment reproduce --experiment-dir "
            f"{inputs.experiment_dir_text} --snapshots <snapshot の基点>"
            " --out <別の出力の基点> --repo-root <リポジトリのルートディレクトリ>"
        )
        lines.append(f"再現のコマンド（成果物のルートディレクトリで実行する）: `{command}`")
    else:
        lines.append(
            "再現のコマンド: 再現する結果（run と評価）が無いので無い（D07 §21.2 の手順1）。"
        )
    return lines


def _render(inputs: _Inputs) -> str:
    manifest = inputs.manifest
    sections: list[list[str]] = [
        [
            f"# 実験レポート: {manifest.experiment_name} 版 {manifest.experiment_version}",
            "",
            "保存済みの成果物（記録票・結末記録・run manifest・評価の成果物）だけから作った"
            "表示である（D07 §22）。正本はそれらの成果物であり、このファイルは結果の"
            "ダイジェストに入らない。",
        ],
        ["## 1. 結論", "", _conclusion(inputs), "", *_status_lines(inputs)],
        ["## 2. なぜそうなったか", "", *_why_lines(inputs)],
        ["## 3. 値なしの指標", "", *_unavailable_lines(inputs)],
        ["## 4. 指標", "", *_metric_lines(inputs)],
        ["## 5. 集計", "", *_category_lines(inputs)],
        ["## 6. データの被覆", "", *_coverage_lines(inputs)],
        ["## 7. 設定と入力の特定", "", *_identity_lines(inputs)],
    ]
    text = "\n\n".join("\n".join(section).rstrip("\n") for section in sections)
    return text + "\n"


def build_report(experiment_dir: Path, artifacts_root: Path) -> str:
    """実験の版のディレクトリの保存済み成果物からレポートの本文を作る（D07 §22.1）。

    `artifacts_root` は run と評価の成果物のルートディレクトリ
    （`<ルートディレクトリ>/runs/<run_id>/` の `<ルートディレクトリ>`）。記録票が読めないとき、
    結末記録があるのに読めないときは `KernelValueError`。
    """
    directory = Path(experiment_dir)
    manifest = read_experiment_manifest(directory)
    outcome = read_experiment_outcome(directory)
    if outcome is not None and outcome.experiment_id != manifest.experiment_id:
        raise KernelValueError(
            f"{EXPERIMENT_OUTCOME_FILE} belongs to the experiment {outcome.experiment_id}, not to"
            f" the manifest {manifest.experiment_id}; the report would mix two experiments"
        )
    run_manifest: RunManifest | str | None = None
    evaluation: _Evaluation | str | None = None
    resets: tuple[Mapping[str, str | None], ...] | str = ()
    if outcome is not None and outcome.run_id is not None:
        run_manifest = _read_run_manifest(artifacts_root, outcome)
        if outcome.run_evaluation_id is not None:
            evaluation = _read_evaluation(artifacts_root, outcome)
        resets = _read_history_resets(artifacts_root, outcome.run_id, run_manifest)
    return _render(
        _Inputs(
            manifest=manifest,
            outcome=outcome,
            run_manifest=run_manifest,
            evaluation=evaluation,
            experiment_dir_text=(
                f"runs/experiments/{manifest.experiment_name}/v{manifest.experiment_version}"
            ),
            history_resets=resets,
        )
    )


def write_report(experiment_dir: Path, artifacts_root: Path) -> ReportWrite:
    """レポートを書く（D07 §22.1）。

    既存の `report.md` が無ければ書く。あり、内容が同じなら何もしない。違えば
    `report.<n>.md` へ退避してから書く（旧い記録は消さない。R4 の書き込み規則）。
    """
    directory = ensure_experiment_directory(Path(artifacts_root), Path(experiment_dir))
    return write_report_text(directory, build_report(directory, artifacts_root))


def write_report_text(directory: Path, text: str) -> ReportWrite:
    """作ったレポートの本文を `report.md` に書く（D07 §22.1 の書き込み規則。探索の実験も同じ）。

    既存の `report.md` が無ければ書く。あり、内容が同じなら何もしない。違えば
    `report.<n>.md` へ退避してから書く（旧い記録は消さない。R4 の書き込み規則）。
    """
    path = Path(directory) / REPORT_FILE
    result = ReportWrite.CREATED
    if path.exists() or path.is_symlink():
        if not path.is_symlink() and path.is_file() and path.read_text(encoding="utf-8") == text:
            return ReportWrite.UNCHANGED
        keep_previous_report(Path(directory))
        result = ReportWrite.REPLACED
    try:
        write_new_file(path, text)
    except FileExistsError:
        raise KernelValueError(
            f"{REPORT_FILE} appeared while the report was being written; nothing was overwritten"
        ) from None
    return result
