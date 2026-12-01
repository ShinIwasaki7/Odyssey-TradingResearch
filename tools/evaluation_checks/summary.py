"""検査の組ごとの要約（D31 §4.1。`summary.json` の中身。すべて人工の値から出た数）。

- 4 値（満たす・満たさない・証拠不足・判定できない）の回数と割合。
- 合格（組の判定が「満たす」。D31 の仮置き 3）の割合と、ウィルソンの 95% の幅（割合の推定の幅の
  標準的な求め方。D31 の仮置き 4）。
- 保留の印（証拠不足だが収益性とリスクは満たす側）の回数と割合（D31 の仮置き 3）。
- 落ちた条件の内訳（条件ごとに、その条件を満たさなかった繰り返しの回数）と、証拠不足の理由の内訳。
- D31 §3.6 の参照値（選定なしの単純な検定の検出力 `Φ(s√n − z)`）。衰えの組は参照値を持たない。
- 衰えの組は「衰えなし」の同じ組との合格の割合の差。

95% と片側 5% は D31 の仮置き 4 と §3.6 が決めた統計の約束で、研究ポリシーの閾値ではない（研究
ポリシーの値は読んだ評価基準からだけ取る。D31 の仮置き 5）。
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from statistics import NormalDist
from typing import Final

from odyssey_fx.evaluation.domain.search import EvaluationStandardV5, SearchVerdict
from odyssey_fx.evaluation.domain.splits import generate_folds
from tools.evaluation_checks.generator import win_probability
from tools.evaluation_checks.grid import GridScenario, Group, Mode
from tools.evaluation_checks.judge import ReplicateRecord, verdict_hash

__all__ = [
    "INTERVAL_CONFIDENCE",
    "REFERENCE_ONE_SIDED_LEVEL",
    "SUMMARY_SCHEMA",
    "VERDICTS",
    "build_summary",
    "expected_validation_trades",
    "net_edge",
    "reference_power",
    "validation_days",
    "wilson_interval",
]

#: `summary.json` の形の版。
SUMMARY_SCHEMA: Final = 1

#: 合格の割合の幅の信頼の水準（D31 の仮置き 4。研究ポリシーの閾値ではない）。
INTERVAL_CONFIDENCE: Final = 0.95
#: 参照値の検定の片側の有意水準（D31 §3.6「片側 5% の検定」。研究ポリシーの閾値ではない）。
REFERENCE_ONE_SIDED_LEVEL: Final = 0.05

#: 数える 4 値の並び（D31 §4.1）。他の値が出たら並びの後ろに足す。
VERDICTS: Final = (
    SearchVerdict.MEETS_STANDARD.value,
    SearchVerdict.BELOW_STANDARD.value,
    SearchVerdict.INSUFFICIENT_EVIDENCE.value,
    SearchVerdict.INCOMPLETE.value,
)

_PASS: Final = SearchVerdict.MEETS_STANDARD.value
_DAYS_PER_YEAR: Final = 365
_STANDARD_NORMAL: Final = NormalDist()


def wilson_interval(
    successes: int, total: int, *, confidence: float = INTERVAL_CONFIDENCE
) -> tuple[float, float]:
    """割合 `successes ÷ total` のウィルソンの区間（両側。`total` = 0 なら `(0, 1)`）。

    `z` を標準正規分布の上側 `(1 − confidence) ÷ 2` の点として、
    中心 `(p̂ + z²/2n) ÷ (1 + z²/n)`、半幅 `z√(p̂(1 − p̂)/n + z²/4n²) ÷ (1 + z²/n)`。
    """
    for label, value in (("successes", successes), ("total", total)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{label} must be an int >= 0")
    if successes > total:
        raise ValueError("successes must be <= total")
    if not (0.0 < confidence < 1.0):
        raise ValueError("confidence must be within (0, 1)")
    if total == 0:
        return (0.0, 1.0)
    z = _STANDARD_NORMAL.inv_cdf(1.0 - (1.0 - confidence) / 2.0)
    n = float(total)
    rate = successes / n
    denominator = 1.0 + z * z / n
    center = (rate + z * z / (2.0 * n)) / denominator
    half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / denominator
    return (max(0.0, center - half), min(1.0, center + half))


def validation_days(standard: EvaluationStandardV5) -> float:
    """fold の検証の区間の日数の合計（D31 §3.6 の「検証の合計」。第 5 版で 1,743 日）。"""
    total = timedelta(0)
    for fold in generate_folds(standard.split):
        total += fold.validation.duration
    return total / timedelta(days=1)


def expected_validation_trades(trades_per_year: float, days: float) -> float:
    """検証の合計の取引の件数の期待値 `n = f × 検証の合計の日数 ÷ 365`（D31 §3.6）。"""
    return trades_per_year * days / _DAYS_PER_YEAR


def net_edge(edge: Decimal, reward_risk: Decimal, cost: Decimal) -> float:
    """費用を引いた 1 取引あたりのシャープ比 `(E[X] − c) ÷ sd(X)`（D31 §3.1）。

    費用は平均だけを動かし、ばらつき `sd(X) = (b + 1)√(p(1 − p))` は変えない。
    """
    probability = win_probability(edge, reward_risk)
    spread = (float(reward_risk) + 1.0) * math.sqrt(probability * (1.0 - probability))
    return float(edge) - float(cost) / spread


def reference_power(
    edge: float, expected_trades: float, *, level: float = REFERENCE_ONE_SIDED_LEVEL
) -> float:
    """選定なしの単純な検定の検出力 `Φ(s√n − z)`（D31 §3.6。`z` は片側 `level` の点）。"""
    if expected_trades < 0:
        raise ValueError("expected_trades must be >= 0")
    z = _STANDARD_NORMAL.inv_cdf(1.0 - level)
    return _STANDARD_NORMAL.cdf(edge * math.sqrt(expected_trades) - z)


def _rate(count: int, total: int) -> float:
    return count / total if total else 0.0


def _counts(records: Sequence[ReplicateRecord]) -> dict[str, int]:
    found = Counter(item.combined_verdict for item in records)
    ordered = {verdict: found.get(verdict, 0) for verdict in VERDICTS}
    for verdict in sorted(found):
        if verdict not in ordered:
            ordered[verdict] = found[verdict]
    return ordered


def _breakdown(items: Sequence[Sequence[str]]) -> dict[str, int]:
    """各繰り返しの一覧（重複なし）から、項目ごとの回数（回数の降順、同数は名前の順）。"""
    found: Counter[str] = Counter()
    for labels in items:
        found.update(set(labels))
    return dict(sorted(found.items(), key=lambda pair: (-pair[1], pair[0])))


def _scenario_summary(
    item: GridScenario, records: Sequence[ReplicateRecord], days: float
) -> dict[str, object]:
    total = len(records)
    verdicts = _counts(records)
    passed = verdicts[_PASS]
    low, high = wilson_interval(passed, total)
    holds = sum(1 for record in records if record.hold is True)
    scenario = item.scenario
    trades = expected_validation_trades(float(scenario.trades_per_year), days)
    reference: float | None = None
    if item.group is not Group.DECLINE:
        reference = reference_power(
            net_edge(item.center_edge, scenario.reward_risk, scenario.cost), trades
        )
    return {
        "index": item.index,
        "name": item.name,
        "group": item.group.value,
        "level": item.level.token,
        "shape": item.shape.value,
        "center_edge": str(item.center_edge),
        "reward_risk": str(scenario.reward_risk),
        "cost": str(scenario.cost),
        "trades_per_year": str(scenario.trades_per_year),
        "trial_count": scenario.trial_count,
        "decline_from_fold": scenario.decline_from_fold,
        "baseline": item.baseline,
        "replicates": total,
        "verdicts": verdicts,
        "verdict_rates": {key: _rate(value, total) for key, value in verdicts.items()},
        "pass": {"count": passed, "rate": _rate(passed, total), "low": low, "high": high},
        "hold": {"count": holds, "rate": _rate(holds, total)},
        "failed_conditions": _breakdown([record.failed_conditions for record in records]),
        "shortfalls": _breakdown([record.shortfalls for record in records]),
        "expected_validation_trades": trades,
        "mean_validation_trades": _rate(sum(r.validation_trades for r in records), total),
        "reference": reference,
        "verdict_hash": verdict_hash(records),
    }


def build_summary(
    grid: Sequence[GridScenario],
    records: Mapping[str, Sequence[ReplicateRecord]],
    *,
    standard: EvaluationStandardV5,
    mode: Mode,
    replicates: int,
    base_seed: int,
    policy: Mapping[str, object],
    config_hash: str,
) -> dict[str, object]:
    """格子の全組の要約（`summary.json`）。`records` は組の名前ごとの繰り返しの行（番号の順）。"""
    missing = [item.name for item in grid if item.name not in records]
    if missing:
        raise ValueError(f"records are missing for scenarios {missing}")
    days = validation_days(standard)
    scenarios = [_scenario_summary(item, records[item.name], days) for item in grid]
    by_name = {str(entry["name"]): entry for entry in scenarios}
    declines: list[dict[str, object]] = []
    for item in grid:
        if item.group is not Group.DECLINE or item.baseline is None:
            continue
        own = by_name[item.name]
        base = by_name.get(item.baseline)
        if base is None:
            raise ValueError(f"the baseline {item.baseline} of {item.name} is not in the grid")
        own_rate = _pass_rate(own)
        base_rate = _pass_rate(base)
        declines.append(
            {
                "name": item.name,
                "decline_from_fold": item.scenario.decline_from_fold,
                "baseline": item.baseline,
                "verdicts": own["verdicts"],
                "baseline_verdicts": base["verdicts"],
                "pass_rate": own_rate,
                "baseline_pass_rate": base_rate,
                "difference": own_rate - base_rate,
            }
        )
    ordered = [record for item in grid for record in records[item.name]]
    return {
        "schema": SUMMARY_SCHEMA,
        "design": "D31",
        "mode": mode.name.lower(),
        "replicates_per_scenario": replicates,
        "base_seed": base_seed,
        "policy": dict(policy),
        "config_hash": config_hash,
        "validation_days": days,
        "interval_confidence": INTERVAL_CONFIDENCE,
        "reference_one_sided_level": REFERENCE_ONE_SIDED_LEVEL,
        "verdict_hash": verdict_hash(ordered),
        "scenarios": scenarios,
        "declines": declines,
    }


def _pass_rate(entry: Mapping[str, object]) -> float:
    found = entry["pass"]
    if not isinstance(found, Mapping):
        raise TypeError("pass must be a mapping")
    rate = found["rate"]
    if not isinstance(rate, float):
        raise TypeError("pass.rate must be a float")
    return rate
