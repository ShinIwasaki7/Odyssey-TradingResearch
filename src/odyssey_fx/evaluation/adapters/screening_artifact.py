"""事前スクリーニングの成果物のファイル（`screening.json` と `screening.md`。D46 §9.1・§9.2。実装
PR 2）。

- `screening.json`: 機械が読む形（Voyager Research Engine・レポートの書き手）。事前スクリーニングの
  版・期間・組・試行ごとの件数・時点ごとの平均・順位・有利な向きの割合・並びの回数と乱数の種・分類、
  または「出せない（理由）」。合図ごとの値は持たない（決定 D46-I10）。十進数は指数を使わない文字列で
  書き、キーは並べて書く（同じ中身なら同じバイト列）。実行の時間のような毎回変わる値は書かない。
- `screening.md`: 人とエージェントが読む形（見本 `docs/design/D46_mockup/screening_sample.html` の
  形）。

書き方は「新しく作るだけ」で、同じ保存先に前の成果物があれば何も書かずに `FileExistsError`
（Voyager Research Engine は試みごとに新しい保存先を渡す。D46 §8.2）。書きかけのファイルを
読まれないよう、一時の名前に書いてから名前を付け替え、`screening.json` を最後に置く
（`screening.json` があれば両方そろっている）。

値はすべて事前スクリーニングの計算（`evaluation.domain.screening`）の結果のままで、ここでは表示の
形に直すだけである（判定に使わない。D46 §3.8 の 5）。

読み取り（実装 PR 5）: 版 1 のレポートは `read_stored_screening` で版の保存先の 2 つのファイルを
読み、表をそのまま写す（計算し直さない。決定 D46-N5）。後から当てるツールは `decode_screening` で
試行ごとの結果に戻し、候補の線を当てる。どちらも、形の違うファイルで例外の種類を増やさない
（前者は理由の文、後者は `KernelValueError`）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from pathlib import Path
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int, decimal_from_str, kernel_context
from odyssey_fx.evaluation.application.screening_stage import (
    SCREENING_ARTIFACT_SCHEMA,
    ScreeningArtifact,
    ScreeningTrialFacts,
)
from odyssey_fx.evaluation.domain.screening import (
    MIN_SCREENING_SIGNALS,
    HorizonScreening,
    ScreeningMode,
    ScreeningTrialStatus,
    ScreeningVerdict,
    TrialScreening,
)
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "SCREENING_JSON_NAME",
    "SCREENING_DIRECTORY",
    "SCREENING_MARKDOWN_NAME",
    "DecodedScreening",
    "StoredScreening",
    "decode_screening",
    "read_stored_screening",
    "screening_json_bytes",
    "screening_markdown",
    "write_screening",
]

#: 版の保存先の下の事前スクリーニングの保存先の名前（決定 D46-P17）。
SCREENING_DIRECTORY: Final = "screening"
SCREENING_JSON_NAME: Final = "screening.json"
SCREENING_MARKDOWN_NAME: Final = "screening.md"

_HORIZON_NAMES: Final[dict[int, str]] = {15: "15 分", 60: "1 時間", 240: "4 時間", 1440: "24 時間"}
_VARIANT_NAMES: Final[dict[Variant, str]] = {
    Variant.STANDARD: "標準の組",
    Variant.CANDIDATE: "候補の組",
}
_MODE_NAMES: Final[dict[ScreeningMode, str]] = {
    ScreeningMode.DISPLAY_ONLY: "表示だけ（線はまだ無い）",
    ScreeningMode.DROP: "線で落とす",
    ScreeningMode.ASK: "線に当たったら人間に問う",
}
_VERDICT_NAMES: Final[dict[ScreeningVerdict, str]] = {
    ScreeningVerdict.DISPLAY_ONLY: "表示だけ",
    ScreeningVerdict.PASS: "通す",
    ScreeningVerdict.UNDECIDABLE: "判定できない",
    ScreeningVerdict.DROP: "落とす",
}
_FEW: Final = f"件数が少ない（{MIN_SCREENING_SIGNALS} 件未満）"


# --- screening.json ------------------------------------------------------------------------------


def _number(value: Decimal | None) -> str | None:
    """十進数を指数を使わない文字列にする（`None` はそのまま）。"""
    return None if value is None else format(value, "f")


def _horizon_json(item: HorizonScreening) -> dict[str, object]:
    return {
        "horizon_minutes": item.horizon_minutes,
        "measured_count": item.measured_count,
        "r_count": item.r_count,
        "atr_count": item.atr_count,
        "past_period_end_count": item.past_period_end_count,
        "no_record_count": item.no_record_count,
        "signal_mean_r": _number(item.signal_mean_r),
        "random_median_r": _number(item.random_median_r),
        "rank_r": _number(item.rank_r),
        "signal_mean_atr": _number(item.signal_mean_atr),
        "random_median_atr": _number(item.random_median_atr),
        "rank_atr": _number(item.rank_atr),
        "signal_favorable_share": _number(item.signal_favorable_share),
        "random_favorable_share": _number(item.random_favorable_share),
    }


def _trial_json(
    facts: ScreeningTrialFacts, trial: TrialScreening | None, line_hit: bool | None
) -> dict[str, object]:
    found: dict[str, object] = {
        "trial_index": facts.trial_index,
        "assignment": facts.assignment,
        "run_id": str(facts.run_id),
        "entry_request_count": facts.entry_request_count,
        "outside_period_count": facts.outside_period_count,
    }
    if trial is None:
        return found
    found.update(
        {
            "seed": str(trial.seed),
            "permutation_count": trial.permutation_count,
            "signal_count": trial.signal_count,
            "merged_count": trial.merged_count,
            "atr_undecided_count": trial.atr_undecided_count,
            "thin_stratum_count": trial.thin_stratum_count,
            "compared_count": trial.compared_count,
            "status": trial.status.value,
            "horizons": [_horizon_json(item) for item in trial.horizons],
            "edge_count": trial.edge_count,
            "edge_ratio_signal": _number(trial.edge_ratio_signal),
            "edge_ratio_random": _number(trial.edge_ratio_random),
            "round_trip_cost_r": _number(trial.round_trip_cost_r),
            "line_hit": line_hit,
        }
    )
    return found


def screening_json_bytes(artifact: ScreeningArtifact) -> bytes:
    """`screening.json` のバイト列（キーを並べ、UTF-8、末尾に改行）。"""
    if not isinstance(artifact, ScreeningArtifact):
        raise TypeError("screening_json_bytes requires a ScreeningArtifact")
    result = artifact.result
    screened = {} if result is None else {trial.trial_index: trial for trial in result.trials}
    hits: dict[int, bool | None] = {}
    if result is not None:
        for trial, hit in zip(result.trials, result.line_hits, strict=True):
            hits[trial.trial_index] = hit
    payload: dict[str, object] = {
        "schema": SCREENING_ARTIFACT_SCHEMA,
        "card_id": artifact.card_id,
        "experiment_name": artifact.experiment_name,
        "experiment_version": artifact.experiment_version,
        "screening_version": artifact.screening_version,
        "attempt": artifact.attempt,
        "launch_id": artifact.launch_id,
        "variant": artifact.variant.value,
        "period": {"start": str(artifact.period.start), "end": str(artifact.period.end)},
        "mode": artifact.mode.value,
        "line": None
        if result is None or result.line is None
        else {"rank_threshold": _number(result.line.rank_threshold)},
        "permutation_count": artifact.permutation_count,
        "candidate_count": artifact.candidate_count,
        "tier_bounds": None
        if result is None
        else {
            "lower": _number(result.tier_bounds.lower),
            "upper": _number(result.tier_bounds.upper),
        },
        "rejected_trials": list(artifact.rejected_trials),
        "status": "UNAVAILABLE" if result is None else "AVAILABLE",
        "unavailable_reason": artifact.unavailable_reason,
        "verdict": None if result is None else result.verdict.value,
        "trials": [
            _trial_json(facts, screened.get(facts.trial_index), hits.get(facts.trial_index))
            for facts in artifact.trials
        ],
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    return (text + "\n").encode("utf-8")


# --- screening.md --------------------------------------------------------------------------------


def _fixed(value: Decimal, places: int = 2) -> str:
    """表示の丸め（固定の Decimal の文脈で行い、呼び出し元の文脈に左右されない）。"""
    with localcontext(kernel_context()):
        quantum = decimal_from_int(1).scaleb(-places)
        rounded = value.quantize(quantum, rounding=ROUND_HALF_EVEN)
        if rounded == 0:
            # 丸めて 0 になった負の値に符号を付けない（「−0.00」と出さない）。
            rounded = abs(rounded)
    return format(rounded, "f").replace("-", "−")


def _percent(value: Decimal) -> str:
    with localcontext(kernel_context()):
        scaled = value * 100
    return f"{_fixed(scaled, 0)}%"


def _trial_label(facts: ScreeningTrialFacts) -> str:
    return (
        f"試行 {facts.trial_index}（{facts.assignment}）"
        if facts.assignment
        else f"試行 {facts.trial_index}"
    )


def _horizon_row(label: str, item: HorizonScreening, compared: int) -> str:
    name = _HORIZON_NAMES.get(item.horizon_minutes, f"{item.horizon_minutes} 分")
    counted = f"{compared}（{item.measured_count}）"
    if item.r_values_shown and item.signal_mean_r is not None:
        mean = _fixed(item.signal_mean_r)
        median = "—" if item.random_median_r is None else _fixed(item.random_median_r)
        rank = "—" if item.rank_r is None else _percent(item.rank_r)
    else:
        mean = median = rank = _FEW
    if item.signal_favorable_share is not None and item.random_favorable_share is not None:
        share = f"{_percent(item.signal_favorable_share)} / {_percent(item.random_favorable_share)}"
    else:
        share = _FEW
    return f"| {label} | {name} | {counted} | {mean} | {median} | {rank} | {share} |"


def _atr_row(label: str, item: HorizonScreening) -> str:
    name = _HORIZON_NAMES.get(item.horizon_minutes, f"{item.horizon_minutes} 分")
    if item.signal_mean_atr is None:
        return f"| {label} | {name} | {item.atr_count} | {_FEW} | {_FEW} | {_FEW} |"
    median = "—" if item.random_median_atr is None else _fixed(item.random_median_atr)
    rank = "—" if item.rank_atr is None else _percent(item.rank_atr)
    return (
        f"| {label} | {name} | {item.atr_count} | {_fixed(item.signal_mean_atr)} | {median}"
        f" | {rank} |"
    )


def _status_text(trial: TrialScreening, hit: bool | None) -> str:
    """試行の分類の表示（件数が少ない・表示だけ・線に当たる・線に当たらない）。"""
    if trial.status is ScreeningTrialStatus.FEW_SIGNALS:
        return "判定できない（件数が少ない）"
    if hit is None:
        return "表示だけ"
    return "線に当たる" if hit else "線に当たらない"


def _edge_text(trial: TrialScreening) -> str:
    if trial.edge_ratio_signal is None and trial.edge_ratio_random is None:
        return _FEW if trial.edge_count < MIN_SCREENING_SIGNALS else "—（最大含み損の平均が 0）"
    signal = "—" if trial.edge_ratio_signal is None else _fixed(trial.edge_ratio_signal)
    random = "—" if trial.edge_ratio_random is None else _fixed(trial.edge_ratio_random)
    return f"{signal} / {random}"


def _date(text: str) -> str:
    return text[:10]


def screening_markdown(artifact: ScreeningArtifact) -> str:
    """`screening.md` の本文（見本 `D46_mockup/screening_sample.html` の形。平易な日本語）。"""
    if not isinstance(artifact, ScreeningArtifact):
        raise TypeError("screening_markdown requires a ScreeningArtifact")
    result = artifact.result
    period = f"{_date(str(artifact.period.start))}〜{_date(str(artifact.period.end))}"
    lines = [
        f"# 事前スクリーニング（判定に使わない）— {_MODE_NAMES[artifact.mode]}",
        "",
        "エントリーの合図（注文の要求まで進んだ取引機会）の後の値動きを、同じ時間帯・同じ変動の"
        "大きさの段・同じ向きのランダムな時刻の後の値動きと比べた。出口（ストップロス・利確・"
        "トレーリングストップ）の良し悪しは見ていない。",
        "",
        f"- カード: `{artifact.card_id}`（実験 `{artifact.experiment_name}` の版"
        f" {artifact.experiment_version}）",
        f"- 期間: {period}（最初の選定区間。どの検証区間にも入らない）",
        f"- 組: {_VARIANT_NAMES[artifact.variant]}（候補の組は使わない）",
        f"- 試行: {len(artifact.trials)}（格子の全試行のうち run を作れたもの）",
    ]
    if artifact.rejected_trials:
        rejected = "、".join(str(item) for item in artifact.rejected_trials)
        lines.append(f"- コンパイルが通らず run を作らなかった試行: {rejected}")
    lines += [
        f"- ランダムな並びを作った回数: {artifact.permutation_count:,} 回",
        f"- 事前スクリーニングの版: {artifact.screening_version}",
        f"- 扱いの形: {_MODE_NAMES[artifact.mode]}",
    ]
    if artifact.candidate_count is not None:
        lines.append(f"- ランダムな時刻の候補: {artifact.candidate_count:,} 個")
    if result is None:
        lines += [
            "",
            "## 事前スクリーニングを出せなかった",
            "",
            f"理由: {artifact.unavailable_reason}",
            "",
            "事前スクリーニングは判定に使わないので、カードの判定は変わらない。",
        ]
        return "\n".join(lines) + "\n"
    lines += [
        f"- カードの分類: {_VERDICT_NAMES[result.verdict]}",
        f"- 変動の大きさの段の境（1 時間足の ATR）: {format(result.tier_bounds.lower, 'f')}"
        f" / {format(result.tier_bounds.upper, 'f')}",
        "",
        "単位: R = 合図の起点の価格から最初のストップロスまでの距離。ランダムな時刻は、引いた元の"
        "合図の R を引き継ぐ。順位 = 合図の平均が、ランダムの平均を"
        f" {artifact.permutation_count:,} 回作った並びの中で、下から何 % の位置にあるか（50% なら"
        "ランダムとほぼ同じ）。確率としては読まない。",
        "",
        "## 試行ごと・時点ごとの比べ",
        "",
        "| 試行 | 時点 | 合図（測れた件数） | 合図の平均（R） | ランダムの平均の中央値（R）"
        " | 順位 | 有利な向き 合図 / ランダム |",
        "|---|---|---|---|---|---|---|",
    ]
    facts = {item.trial_index: item for item in artifact.trials}
    for trial in result.trials:
        label = _trial_label(facts[trial.trial_index])
        for item in trial.horizons:
            lines.append(_horizon_row(label, item, trial.compared_count))
    lines += [
        "",
        "「合図」は比べた合図の数（近い合図をまとめた後）。「測れた件数」は、時点が期間の終わりを"
        "越えず、その時点までに 1 分足の記録がある合図の数。起点は 1 分足の始値から作る入る側の"
        "価格（買いは bid ＋ その 1 分足の幅（固定の幅か、時刻で変わる幅の表の値）、売りは bid）"
        "で、取引の診断の約定価格（スリッページを含む）とは違う。この表の値動きには、スリッページと手数料は入っていない（合図とランダムに同じ）。",
        "",
        "## 試行ごとのまとめ",
        "",
        "| 試行 | 注文の要求 | 近い合図として外した | 変動の大きさが決まらない | 段の候補が足りない"
        " | 比べた合図 | 事前スクリーニングの分類 | 参考: エッジ比（24 時間まで） 合図 / ランダム"
        " | 参考: 1 往復の費用（R） |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for trial, hit in zip(result.trials, result.line_hits, strict=True):
        fact = facts[trial.trial_index]
        cost = _FEW if trial.round_trip_cost_r is None else f"{_fixed(trial.round_trip_cost_r)} R"
        lines.append(
            f"| {_trial_label(fact)} | {fact.entry_request_count} | {trial.merged_count}"
            f" | {trial.atr_undecided_count} | {trial.thin_stratum_count}"
            f" | {trial.compared_count} | {_status_text(trial, hit)}"
            f" | {_edge_text(trial)} | {cost} |"
        )
    lines += [
        "",
        "「注文の要求」は判断履歴の新規エントリーの要求の数（期間の終わりちょうどの要求も含む。"
        "比べには入れない）。エッジ比 = 24 時間までの最大含み益の平均 ÷ 最大含み損の平均（どちらも"
        "その時刻の ATR で割る。Faith の形）。参考の列で、分類にも線にも使わない。",
        "",
        "## 副の物差し: ATR の倍数での比べ（参考）",
        "",
        "| 試行 | 時点 | 測れた合図 | 合図の平均（ATR の倍数） | ランダムの平均の中央値 | 順位 |",
        "|---|---|---|---|---|---|",
    ]
    for trial in result.trials:
        label = _trial_label(facts[trial.trial_index])
        for item in trial.horizons:
            lines.append(_atr_row(label, item))
    comparisons = len(result.trials) * len(result.trials[0].horizons) if result.trials else 0
    lines += [
        "",
        "## 読み方の注意",
        "",
        "- 判定に使わない。カードの判定は、今のまま全期間の探索の実験だけで決まる。",
        "- 事前スクリーニングは入場の予測の力だけを見る。出口で利益を伸ばす戦略は、合図が"
        "ランダムと同じでも全期間で勝ちうる。",
        f"- 期間は {period}（最初の選定区間）だけ。1 つの相場の局面に寄りうる。",
        f"- この表は {comparisons} 個の比べを並べている。比べが多いほど、偶然ランダムより上に"
        "見える比べが 1 つ以上出やすい。",
        f"- 扱いの形は「{_MODE_NAMES[artifact.mode]}」。線（落とす境目）は、人工のデータでの誤りの"
        "割合と本物のカードの突き合わせの後に、人間が決める（D46 第5節）。",
    ]
    return "\n".join(lines) + "\n"


# --- 書き出し ------------------------------------------------------------------------------------


def _place(directory: Path, name: str, data: bytes) -> Path:
    """一時の名前に書いてから、まだ無い名前へ付け替える（あれば `FileExistsError`）。"""
    target = directory / name
    temporary = directory / f".{name}.writing"
    with temporary.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        # 付け替えの直前にも確かめる（`os.link` は付け替え先があれば失敗する）。
        os.link(temporary, target)
    finally:
        temporary.unlink()
    return target


def write_screening(directory: Path, artifact: ScreeningArtifact) -> tuple[Path, Path]:
    """`directory` に `screening.md` と `screening.json` を新しく書く（`screening.json` を最後）。

    どちらかが既にあれば何も書かずに `FileExistsError`。返すのは `(screening.json, screening.md)`。
    """
    directory.mkdir(parents=True, exist_ok=True)
    for name in (SCREENING_JSON_NAME, SCREENING_MARKDOWN_NAME):
        if (directory / name).exists():
            raise FileExistsError(f"{directory / name} already exists (D46 §8.2)")
    markdown = _place(directory, SCREENING_MARKDOWN_NAME, screening_markdown(artifact).encode())
    data = _place(directory, SCREENING_JSON_NAME, screening_json_bytes(artifact))
    return data, markdown


# --- 読み取り（実装 PR 5）------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredScreening:
    """版の保存先の事前スクリーニングの結果（`screening.md` の文と、2 つのファイルの SHA-256）。"""

    markdown: str
    json_sha256: str
    markdown_sha256: str


@dataclass(frozen=True, slots=True)
class DecodedScreening:
    """`screening.json` から戻した結果。`trials` が空なら「出せない（理由）」の成果物。"""

    experiment_name: str
    experiment_version: int
    period_start: str
    period_end: str
    trials: tuple[TrialScreening, ...]


def _json_mapping(data: bytes) -> Mapping[str, object]:
    try:
        found = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise KernelValueError(f"{SCREENING_JSON_NAME} is not readable JSON") from exc
    if not isinstance(found, dict):
        raise KernelValueError(f"{SCREENING_JSON_NAME} is not a JSON object")
    if found.get("schema") != SCREENING_ARTIFACT_SCHEMA:
        raise KernelValueError(f"{SCREENING_JSON_NAME} is not {SCREENING_ARTIFACT_SCHEMA}")
    return found


def _identity(data: Mapping[str, object]) -> tuple[str, int]:
    name, version = data.get("experiment_name"), data.get("experiment_version")
    if not isinstance(name, str) or isinstance(version, bool) or not isinstance(version, int):
        raise KernelValueError(f"{SCREENING_JSON_NAME} has no experiment name and version")
    return name, version


def _decimal_of(item: Mapping[str, object], key: str) -> Decimal | None:
    value = item[key]
    if value is None:
        return None
    if not isinstance(value, str) or _PLAIN_NUMBER.fullmatch(value) is None:
        raise KernelValueError(f"{SCREENING_JSON_NAME}: {key} is not a plain decimal string")
    return decimal_from_str(value)


#: `_number` が書く形（指数の無い十進数）。
_PLAIN_NUMBER: Final = re.compile(r"-?[0-9]+(?:\.[0-9]+)?", re.ASCII)
_HORIZON_COUNTS: Final = (
    "horizon_minutes",
    "measured_count",
    "r_count",
    "atr_count",
    "past_period_end_count",
    "no_record_count",
)
_TRIAL_COUNTS: Final = (
    "trial_index",
    "permutation_count",
    "signal_count",
    "merged_count",
    "atr_undecided_count",
    "thin_stratum_count",
    "compared_count",
    "edge_count",
)


def _int_of(item: Mapping[str, object], key: str) -> int:
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise KernelValueError(f"{SCREENING_JSON_NAME}: {key} is not an integer")
    return value


def _items_of(item: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    value = item[key]
    if not isinstance(value, list) or not all(isinstance(entry, dict) for entry in value):
        raise KernelValueError(f"{SCREENING_JSON_NAME}: {key} is not a list of objects")
    return value


def _horizon_of(item: Mapping[str, object]) -> HorizonScreening:
    counts = {key: _int_of(item, key) for key in _HORIZON_COUNTS}
    return HorizonScreening(
        **counts,
        signal_mean_r=_decimal_of(item, "signal_mean_r"),
        random_median_r=_decimal_of(item, "random_median_r"),
        rank_r=_decimal_of(item, "rank_r"),
        signal_mean_atr=_decimal_of(item, "signal_mean_atr"),
        random_median_atr=_decimal_of(item, "random_median_atr"),
        rank_atr=_decimal_of(item, "rank_atr"),
        signal_favorable_share=_decimal_of(item, "signal_favorable_share"),
        random_favorable_share=_decimal_of(item, "random_favorable_share"),
    )


def _trial_of(item: Mapping[str, object]) -> TrialScreening:
    seed = item["seed"]
    if not isinstance(seed, str) or re.fullmatch(r"[0-9]{1,20}", seed, re.ASCII) is None:
        raise KernelValueError(f"{SCREENING_JSON_NAME}: seed is not a decimal string")
    status = item["status"]
    if not isinstance(status, str):
        raise KernelValueError(f"{SCREENING_JSON_NAME}: status is not a string")
    counts = {key: _int_of(item, key) for key in _TRIAL_COUNTS}
    return TrialScreening(
        **counts,
        seed=int(seed),
        horizons=tuple(_horizon_of(entry) for entry in _items_of(item, "horizons")),
        edge_ratio_signal=_decimal_of(item, "edge_ratio_signal"),
        edge_ratio_random=_decimal_of(item, "edge_ratio_random"),
        round_trip_cost_r=_decimal_of(item, "round_trip_cost_r"),
        status=ScreeningTrialStatus(status),
    )


def decode_screening(data: bytes) -> DecodedScreening:
    """`screening.json` のバイト列を試行ごとの結果に戻す。形が違えば `KernelValueError`。

    値の間の約束（件数の和・件数の守り）は、戻す先の型の検査がそのまま当たる。
    """
    payload = _json_mapping(data)
    try:
        name, version = _identity(payload)
        period = payload["period"]
        if (
            not isinstance(period, dict)
            or not isinstance(period.get("start"), str)
            or not isinstance(period.get("end"), str)
        ):
            raise KernelValueError(f"{SCREENING_JSON_NAME}: period is not a pair of times")
        status = payload["status"]
        if status not in ("AVAILABLE", "UNAVAILABLE"):
            raise KernelValueError(f"{SCREENING_JSON_NAME}: status is unknown")
        trials: tuple[TrialScreening, ...] = ()
        if status == "AVAILABLE":
            trials = tuple(_trial_of(entry) for entry in _items_of(payload, "trials"))
            indexes = [trial.trial_index for trial in trials]
            if not indexes or indexes != sorted(set(indexes)):
                raise KernelValueError(f"{SCREENING_JSON_NAME}: the trials are not in order")
    except KernelValueError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise KernelValueError(f"{SCREENING_JSON_NAME}: a field is missing or malformed") from exc
    return DecodedScreening(name, version, period["start"], period["end"], trials)


def read_stored_screening(
    version_directory: Path, *, experiment_name: str, experiment_version: int
) -> StoredScreening | str | None:
    """版の保存先の事前スクリーニングの結果（決定 D46-N3・D46-N5・D46-N6）。

    2 つのファイルがどちらも無ければ `None`（小見出しを出さない）。片方だけ・読めない・この版の
    物でないときは理由の文を返す（レポート作りを止めない）。理由にファイルの中身とパスを写さない。
    """
    directory = version_directory / SCREENING_DIRECTORY
    raw: dict[str, bytes | None] = {}
    for name in (SCREENING_JSON_NAME, SCREENING_MARKDOWN_NAME):
        path = directory / name
        try:
            if not os.path.lexists(path):
                raw[name] = None
                continue
            if directory.is_symlink() or path.is_symlink() or not path.is_file():
                return f"`{name}` が普通のファイルでない"
            raw[name] = path.read_bytes()
        except OSError:
            return f"`{name}` を読めない"
    data, text = raw[SCREENING_JSON_NAME], raw[SCREENING_MARKDOWN_NAME]
    if data is None and text is None:
        return None
    if data is None:
        return f"`{SCREENING_JSON_NAME}` が無い"
    if text is None:
        return f"`{SCREENING_MARKDOWN_NAME}` が無い"
    try:
        found = _identity(_json_mapping(data))
    except KernelValueError:
        return f"`{SCREENING_JSON_NAME}` の形が違う"
    if found != (experiment_name, experiment_version):
        return f"`{SCREENING_JSON_NAME}` の実験の名前か版が、この版と違う"
    try:
        markdown = text.decode("utf-8")
    except UnicodeDecodeError:
        return f"`{SCREENING_MARKDOWN_NAME}` が UTF-8 でない"
    return StoredScreening(
        markdown=markdown,
        json_sha256=hashlib.sha256(data).hexdigest(),
        markdown_sha256=hashlib.sha256(text).hexdigest(),
    )
