"""繰り返しごとに人工のカードを作り、事前スクリーニングの核を通して、候補の線ごとに分類する（D46
§7.2）。

1 回の繰り返し（`run_replicate`）で、使う人工の値動きの種類ごとに並みを 1 本作り、その上で
「組 × 合図の数の段」ごとに人工のカードを 1 枚作る。カードの試行は、同じ並みの上の独立に引いた
合図の組（`trials_per_card` 個）。各試行を事前スクリーニングの核の `screen_trial` で比べ、
候補の線ごとに `build_screening`（扱いの形は「線で落とす」）でカードを分類する。
分類は人工のカードの数え上げにだけ使い、どこにも反映しない。

種（すべてツール全体の種から決まる。同じ設定なら同じ結果）:

- 人工の値動き: `(種, 繰り返し, 値動きの種類)`。
- 合図: `(種, 繰り返し, 組, 合図の数の段, 試行)`。
- ランダムな並み: 事前スクリーニングの核の `screening_seed`（カード = 人工のカードの名前、
  実験 = ツールの種の名前、試行の番号、事前スクリーニングの版 1）。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Final

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.money import PriceOffset, decimal_from_int, kernel_context
from odyssey_fx.evaluation.domain.screening import (
    CandidatePool,
    ScreeningLine,
    ScreeningMode,
    ScreeningVerdict,
    TrialScreening,
    build_screening,
    merge_close_signals,
    screen_trial,
    screening_seed,
)
from tools.screening_synthetic.config import GroupKind, SyntheticConfig
from tools.screening_synthetic.market import generate_market, points_to_price
from tools.screening_synthetic.signals import (
    draw_signals,
    group_choices,
    signal_count,
    trailing_r,
)

__all__ = [
    "SCREENING_VERSION",
    "CardRow",
    "ReplicateResult",
    "TrialRow",
    "run_replicate",
    "run_replicates",
    "synthetic_seed",
]

#: 人工のカードの事前スクリーニングの版（種の材料。本物の事前スクリーニングの版とは別）。
SCREENING_VERSION: Final = 1

#: 出口の参考の列を測る組（出口に優位性のある組と、比べる元のでたらめな組）。
_TRAILING_GROUPS: Final = (GroupKind.EXIT_EDGE, GroupKind.RANDOM)


def synthetic_seed(purpose: str, **labels: int | str) -> int:
    """ツールの種（材料の正規化エンコードの sha256 の先頭 64 ビット）。"""
    payload: dict[str, int | str] = {"purpose": f"D46 PR3 synthetic {purpose}", **labels}
    return int(digest(payload).hex[:16], 16)


@dataclass(frozen=True, slots=True)
class TrialRow:
    """人工のカードの試行 1 つの結果（事前スクリーニングの核の結果と、出口の参考の列）。"""

    group: str
    level: str
    replicate: int
    trial: int
    screening: TrialScreening
    trailing_mean_r: Decimal | None
    trailing_count: int


@dataclass(frozen=True, slots=True)
class CardRow:
    """人工のカード 1 枚の、候補の線ごとの分類と試行ごとの線に当たったか。"""

    group: str
    level: str
    replicate: int
    verdicts: tuple[ScreeningVerdict, ...]
    line_hits: tuple[tuple[bool | None, ...], ...]


@dataclass(frozen=True, slots=True)
class ReplicateResult:
    """1 回の繰り返しの結果。"""

    replicate: int
    trials: tuple[TrialRow, ...]
    cards: tuple[CardRow, ...]
    seconds: float


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    with localcontext(kernel_context()):
        total = decimal_from_int(0)
        for value in values:
            total += value
        return total / decimal_from_int(len(values))


def _card(
    config: SyntheticConfig,
    pool: CandidatePool,
    card_trials: Sequence[TrialScreening],
    *,
    group: str,
    level: str,
    replicate: int,
) -> CardRow:
    """人工のカードを候補の線ごとに分類する（扱いの形は「線で落とす」。事前スクリーニングの核の分類）。"""
    verdicts: list[ScreeningVerdict] = []
    hits: list[tuple[bool | None, ...]] = []
    for value in config.lines:
        result = build_screening(
            screening_version=SCREENING_VERSION,
            pool=pool,
            permutation_count=config.permutation_count,
            mode=ScreeningMode.DROP,
            line=ScreeningLine(value),
            trials=card_trials,
        )
        verdicts.append(result.verdict)
        hits.append(result.line_hits)
    return CardRow(
        group=group,
        level=level,
        replicate=replicate,
        verdicts=tuple(verdicts),
        line_hits=tuple(hits),
    )


def run_replicate(config: SyntheticConfig, replicate: int) -> ReplicateResult:
    """繰り返し 1 回（値動きの種類ごとに並みを 1 本作り、その上で組と段ごとにカードを作る）。"""
    started = time.perf_counter()
    trials: list[TrialRow] = []
    cards: list[CardRow] = []
    spread = PriceOffset(points_to_price(config.market.spread_points))
    bias_up = config.market.bias_points_per_minute >= 0
    by_key: dict[tuple[str, str], CardRow] = {}
    rows_by_key: dict[tuple[str, str], list[TrialRow]] = {}
    for kind in config.path_kinds():
        market = generate_market(
            config.market,
            config.period,
            kind,
            synthetic_seed("path", seed=config.seed, replicate=replicate, path=kind.value),
        )
        pool = market.candidate_pool()
        measure = market.measure()
        for group in config.groups:
            if group.path_kind is not kind:
                continue
            choices = group_choices(market, group, config.market.bias_session)
            for level in config.count_levels:
                count = signal_count(level, config.period)
                card_name = f"synthetic-{group.name}-{level.name}-r{replicate}"
                found: list[TrialRow] = []
                for trial in range(config.trials_per_card):
                    signals = draw_signals(
                        market,
                        group,
                        choices,
                        count,
                        synthetic_seed(
                            "signals",
                            seed=config.seed,
                            replicate=replicate,
                            group=group.name,
                            level=level.name,
                            trial=trial,
                        ),
                        config.signal,
                        bias_up,
                    )
                    screening = screen_trial(
                        trial_index=trial,
                        seed=screening_seed(
                            card_id=card_name,
                            experiment_id=f"screening-synthetic-seed-{config.seed}",
                            trial_index=trial,
                            screening_version=SCREENING_VERSION,
                        ),
                        signals=signals,
                        pool=pool,
                        measure=measure,
                        spread=spread,
                        permutation_count=config.permutation_count,
                    )
                    trailing: list[Decimal] = []
                    if group.kind in _TRAILING_GROUPS:
                        kept, _ = merge_close_signals(signals)
                        for signal in kept:
                            value = trailing_r(market, signal, config.signal)
                            if value is not None:
                                trailing.append(value)
                    found.append(
                        TrialRow(
                            group=group.name,
                            level=level.name,
                            replicate=replicate,
                            trial=trial,
                            screening=screening,
                            trailing_mean_r=_mean(trailing),
                            trailing_count=len(trailing),
                        )
                    )
                rows_by_key[(group.name, level.name)] = found
                by_key[(group.name, level.name)] = _card(
                    config,
                    pool,
                    [row.screening for row in found],
                    group=group.name,
                    level=level.name,
                    replicate=replicate,
                )
        del market, pool, measure
    # 結果は設定の組と段の順に並べる（値動きの種類の順に作っても、並びは設定の順）。
    for group in config.groups:
        for level in config.count_levels:
            trials.extend(rows_by_key[(group.name, level.name)])
            cards.append(by_key[(group.name, level.name)])
    return ReplicateResult(
        replicate=replicate,
        trials=tuple(trials),
        cards=tuple(cards),
        seconds=time.perf_counter() - started,
    )


def _run_one(args: tuple[SyntheticConfig, int]) -> ReplicateResult:
    config, replicate = args
    return run_replicate(config, replicate)


def run_replicates(
    config: SyntheticConfig,
    *,
    workers: int = 1,
    progress: Callable[[ReplicateResult], None] | None = None,
) -> tuple[ReplicateResult, ...]:
    """全部の繰り返し（`workers` > 1 なら別のプロセスで並べる。結果は繰り返しの番号の順）。"""
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("workers must be an int >= 1")
    jobs = [(config, replicate) for replicate in range(config.replicates)]
    results: list[ReplicateResult] = []
    if workers == 1:
        for job in jobs:
            result = _run_one(job)
            results.append(result)
            if progress is not None:
                progress(result)
    else:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            for result in executor.map(_run_one, jobs):
                results.append(result)
                if progress is not None:
                    progress(result)
    return tuple(sorted(results, key=lambda item: item.replicate))
