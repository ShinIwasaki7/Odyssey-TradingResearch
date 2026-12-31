"""出来高不明の足の出来高を読む戦略を、実行の前に止める能力検査（D06 §10.5 の手順2b）。

戦略の部品へは、足そのものは渡らない。渡るのは宣言した項目へ射影した値だけなので（D05 §6.3）、
出来高を読むかどうかは、解決済みの入力の接続元が項目 `VOLUME` を指すかだけで決まる。出来高から
計算した値を読む部品の上流にも、必ずその入力がある。

約定・費用・リスクの規則は、出来高を読まない（`tests/architecture/test_volume_readers.py` が、
足の `volume` を読むモジュールを固定する）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from odyssey_fx.backtest.trace.manifest import UNKNOWN_VOLUME_REASON
from odyssey_fx.common.time import Interval
from odyssey_fx.marketdata.domain.bar import Bar, volume_is_known
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.compiler.compiled import (
    CompiledStrategy,
    InputPlan,
    ResolvedMarketSource,
)
from odyssey_fx.strategy.declarations.refs import MarketDataField

__all__ = ["VolumeBars", "unknown_volume_reasons", "volume_inputs"]

#: 系列と入力の計画と run 区間から、その入力が run の中で読みうる足（履歴窓が run の開始より前へ
#: 遡る分を含む）を返す関数。範囲を決められなければ `None`。合成（`app`）が作る。
VolumeBars = Callable[[SeriesId, InputPlan, Interval], tuple[Bar, ...] | None]

_RULE: Final = "(D03 §14.20 の 8, D06 §10.5 の手順2b)"


def volume_inputs(compiled: CompiledStrategy) -> tuple[tuple[str, InputPlan, SeriesId], ...]:
    """出来高を読む入力の全部（部品の使用箇所の名前、入力の計画、系列）。"""
    return tuple(
        (component.instance_id, plan, source.series)
        for component in compiled.components
        for plan in component.input_plans.values()
        for source in plan.sources
        if isinstance(source, ResolvedMarketSource) and source.field is MarketDataField.VOLUME
    )


def unknown_volume_reasons(
    compiled: CompiledStrategy, run_interval: Interval, volume_bars: VolumeBars | None
) -> tuple[str, ...]:
    """出来高不明の足による不合格の理由（出来高を読まない戦略と合格は空）。

    足の本数と時刻は書かない（最終検証の run では、封印の期間の件数と時刻になるため）。
    """
    reasons: list[str] = []
    for instance_id, plan, series in volume_inputs(compiled):
        where = f"{instance_id}.{plan.input_name} reads {series}"
        bars = None if volume_bars is None else volume_bars(series, plan, run_interval)
        if bars is None:
            reasons.append(
                f"{UNKNOWN_VOLUME_REASON}: {where}, and the bars it reads cannot be determined"
                f" {_RULE}"
            )
            continue
        unknown = sorted(
            {
                name
                for name in {bar.provenance.kind.value for bar in bars}
                if not volume_is_known(name)
            }
        )
        if unknown:
            reasons.append(
                f"{UNKNOWN_VOLUME_REASON}: {where}, and the range it reads holds bars of"
                f" unknown volume (provenance: {', '.join(unknown)}) {_RULE}"
            )
    return tuple(reasons)
