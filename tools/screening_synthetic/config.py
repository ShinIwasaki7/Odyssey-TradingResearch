"""人工のデータの母数・合図の組・候補の線・走らせ方（D46 §7.2、§11.1 の S-12）。

値はすべて人工の母数で、相場の値ではない。どの値も実装 PR 3 の仮置き（PR の本文の一覧）で、人間が
決めるまでは「出発点の形」である。**候補の線は既定値を持たない**（呼び出す側が渡す。D46 §5.2）。

- 期間の日付はラベル（時間帯と夏時間を決めるためだけに使う）。既定は前さばきの期間と同じ
  2017-03-25〜2019-03-23（D46 §3.5）。2024-01-01 以降に届く期間は作らずに止める（ADR-0037）。
- 価格は「点」（0.001）の整数で作る（例: 110.000 は 110000 点）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Final

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.domain.screening import ATR_PERIOD, PERMUTATION_COUNT
from odyssey_fx.evaluation.domain.trade_excursions import RESEARCH_PERIOD_END
from odyssey_fx.evaluation.domain.trade_segments import TradingSession

__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULT_COUNT_LEVELS",
    "DEFAULT_EDGE_LEVELS_R",
    "DEFAULT_PERIOD",
    "CountLevel",
    "GroupKind",
    "MarketParams",
    "PathKind",
    "SignalGroup",
    "SignalParams",
    "SyntheticConfig",
    "SyntheticConfigError",
    "config_hash",
    "default_groups",
]

#: 設定の文書の形の版。
CONFIG_SCHEMA: Final = 1

#: 既定の期間（ラベル）。前さばきの期間（最初の選定区間。D46 §3.5）と同じ日付。
DEFAULT_PERIOD: Final = Interval(
    UtcTime.parse("2017-03-25T00:00:00Z"), UtcTime.parse("2019-03-23T00:00:00Z")
)

#: 入場に優位性のある合図に足す向きの大きさ（R の倍数。人工の段。仮置き）。
DEFAULT_EDGE_LEVELS_R: Final = (Decimal("0.1"), Decimal("0.25"), Decimal("0.5"))


class SyntheticConfigError(ValueError):
    """人工のデータの設定が使えない（期間が研究期間の外に届く・値の範囲の外など）。"""


class PathKind(Enum):
    """人工の値動きの種類（合図の組が使う値動き）。"""

    #: 時間帯ごとの振れと、振れの大きい時期が続くくせだけ（向きの偏りも流れも無い）。
    BASE = "base"
    #: BASE に、ある時間帯だけ決まった向きに動くくせを足す。
    SESSION_BIAS = "session_bias"
    #: BASE に、続く流れ（ゆっくり変わる向き）を足す。
    TREND = "trend"


class GroupKind(Enum):
    """人工の合図の組（D46 §7.2 の 2）。"""

    #: でたらめな合図（時刻と向きをランダムに置き、値動きに何も足さない）。
    RANDOM = "random"
    #: 入場に優位性のある合図（合図の後の一定時間に、決まった大きさの向きを足す）。
    ENTRY_EDGE = "entry_edge"
    #: 時間帯のくせに乗っただけの合図（向きの偏った時間帯にだけ、その向きで置く）。
    SESSION_BIAS = "session_bias"
    #: 出口に優位性のある合図（合図はでたらめ。値動きに続く流れがあり、トレーリングストップで
    #: 利益を伸ばす形。前さばきが落とすのが「正しい挙動」の組ではない）。
    EXIT_EDGE = "exit_edge"


_PATH_OF_GROUP: Final = {
    GroupKind.RANDOM: PathKind.BASE,
    GroupKind.ENTRY_EDGE: PathKind.BASE,
    GroupKind.SESSION_BIAS: PathKind.SESSION_BIAS,
    GroupKind.EXIT_EDGE: PathKind.TREND,
}


@dataclass(frozen=True, slots=True)
class SignalGroup:
    """合図の組 1 つ（入場に優位性のある組は、足す大きさ `edge_r` ごとに別の組）。"""

    kind: GroupKind
    edge_r: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, GroupKind):
            raise SyntheticConfigError("SignalGroup.kind must be a GroupKind")
        if self.kind is GroupKind.ENTRY_EDGE:
            if not isinstance(self.edge_r, Decimal) or not self.edge_r.is_finite():
                raise SyntheticConfigError("the entry-edge group needs a finite Decimal edge_r")
            if self.edge_r <= 0:
                raise SyntheticConfigError("the entry-edge group needs edge_r > 0")
        elif self.edge_r is not None:
            raise SyntheticConfigError("only the entry-edge group has edge_r")

    @property
    def name(self) -> str:
        """組の名前（結果の行の鍵）。"""
        if self.edge_r is None:
            return self.kind.value
        return f"{self.kind.value}_{self.edge_r}"

    @property
    def path_kind(self) -> PathKind:
        """この組が使う人工の値動き。"""
        return _PATH_OF_GROUP[self.kind]


@dataclass(frozen=True, slots=True)
class CountLevel:
    """合図の数の段（1 年あたりの合図の数。D46 §7.2 の 2 の「年数回・月数回・週数回」）。"""

    name: str
    label: str
    per_year: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.isidentifier():
            raise SyntheticConfigError("CountLevel.name must be an identifier")
        if not isinstance(self.label, str) or not self.label:
            raise SyntheticConfigError("CountLevel.label must be a non-empty str")
        if isinstance(self.per_year, bool) or not isinstance(self.per_year, int):
            raise SyntheticConfigError("CountLevel.per_year must be an int")
        if self.per_year < 1:
            raise SyntheticConfigError("CountLevel.per_year must be >= 1")


#: 合図の数の段（仮置き）。年 4 回・月 3 回（年 36 回）・週 3 回（年 156 回）。
DEFAULT_COUNT_LEVELS: Final = (
    CountLevel("yearly", "年数回（年 4 回）", 4),
    CountLevel("monthly", "月数回（月 3 回）", 36),
    CountLevel("weekly", "週数回（週 3 回）", 156),
)


def default_groups(
    edge_levels_r: tuple[Decimal, ...] = DEFAULT_EDGE_LEVELS_R,
) -> tuple[SignalGroup, ...]:
    """既定の合図の組（でたらめ・入場に優位性（大きさごと）・時間帯のくせ・出口に優位性）。"""
    return (
        SignalGroup(GroupKind.RANDOM),
        *(SignalGroup(GroupKind.ENTRY_EDGE, edge) for edge in edge_levels_r),
        SignalGroup(GroupKind.SESSION_BIAS),
        SignalGroup(GroupKind.EXIT_EDGE),
    )


#: 時間帯ごとの振れの倍率（人工。仮置き）。
_DEFAULT_SESSION_MULTIPLIERS: Final = (
    (TradingSession.TOKYO, 0.8),
    (TradingSession.LONDON, 1.2),
    (TradingSession.LONDON_NEW_YORK, 1.5),
    (TradingSession.NEW_YORK, 1.0),
    (TradingSession.OTHER, 0.5),
)


def _positive(value: float, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise SyntheticConfigError(f"{label} must be a number > 0")


def _within(value: float, low: float, high: float, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise SyntheticConfigError(f"{label} must be within [{low}, {high}]")


@dataclass(frozen=True, slots=True)
class MarketParams:
    """人工の 1 分足の母数（D46 §7.2 の 1。値は人工の仮置き）。

    - 1 分の値動き（点）= 振れ × 時間帯の倍率 × 振れの大きさの時期 × 正規分布に近い乱数
      ＋ 時間帯の向きの偏り（SESSION_BIAS の値動きだけ）＋ 続く流れ（TREND の値動きだけ）。
    - 振れの大きさの時期（1 時間ごと）: `v ← 1 + 持続 × (v − 1) + 揺れ × 乱数` を
      `[下限, 上限]` に収める（振れの大きい時期が続くくせ）。
    - 続く流れ（1 時間ごと）: `d ← 持続 × d + 揺れ × 乱数`（点 / 分）。
    - 土曜と日曜（UTC）は市場が閉じている（足を作らない）。
    """

    start_points: int = 110_000
    sigma_points: float = 8.0
    session_multipliers: tuple[tuple[TradingSession, float], ...] = _DEFAULT_SESSION_MULTIPLIERS
    cluster_persistence: float = 0.98
    cluster_noise: float = 0.1
    cluster_floor: float = 0.4
    cluster_cap: float = 2.5
    wick_fraction: float = 0.5
    bias_session: TradingSession = TradingSession.LONDON
    bias_points_per_minute: float = 0.6
    trend_persistence: float = 0.95
    trend_noise_points: float = 0.15
    spread_points: int = 5
    atr_period: int = ATR_PERIOD

    def __post_init__(self) -> None:
        if isinstance(self.start_points, bool) or not isinstance(self.start_points, int):
            raise SyntheticConfigError("start_points must be an int")
        if self.start_points < 10_000:
            raise SyntheticConfigError("start_points must be >= 10000")
        _positive(self.sigma_points, "sigma_points")
        sessions = [session for session, _ in self.session_multipliers]
        if sorted(sessions, key=lambda item: item.value) != sorted(
            TradingSession, key=lambda item: item.value
        ):
            raise SyntheticConfigError("session_multipliers has every TradingSession once")
        for session, value in self.session_multipliers:
            _positive(value, f"session_multipliers[{session.value}]")
        _within(self.cluster_persistence, 0.0, 1.0, "cluster_persistence")
        _within(self.cluster_noise, 0.0, 10.0, "cluster_noise")
        _positive(self.cluster_floor, "cluster_floor")
        if not self.cluster_floor <= 1.0 <= self.cluster_cap:
            raise SyntheticConfigError("cluster_floor <= 1 <= cluster_cap")
        _within(self.wick_fraction, 0.0, 10.0, "wick_fraction")
        if not isinstance(self.bias_session, TradingSession):
            raise SyntheticConfigError("bias_session must be a TradingSession")
        _within(self.bias_points_per_minute, -1000.0, 1000.0, "bias_points_per_minute")
        _within(self.trend_persistence, 0.0, 1.0, "trend_persistence")
        _within(self.trend_noise_points, 0.0, 1000.0, "trend_noise_points")
        if isinstance(self.spread_points, bool) or not isinstance(self.spread_points, int):
            raise SyntheticConfigError("spread_points must be an int")
        if self.spread_points < 0:
            raise SyntheticConfigError("spread_points must be >= 0")
        if isinstance(self.atr_period, bool) or not isinstance(self.atr_period, int):
            raise SyntheticConfigError("atr_period must be an int")
        if self.atr_period < 1:
            raise SyntheticConfigError("atr_period must be >= 1")

    def multiplier(self, session: TradingSession) -> float:
        """時間帯の振れの倍率。"""
        return dict(self.session_multipliers)[session]

    def document(self) -> dict[str, Any]:
        return {
            "start_points": self.start_points,
            "sigma_points": repr(self.sigma_points),
            "session_multipliers": {
                session.value: repr(value) for session, value in self.session_multipliers
            },
            "cluster_persistence": repr(self.cluster_persistence),
            "cluster_noise": repr(self.cluster_noise),
            "cluster_floor": repr(self.cluster_floor),
            "cluster_cap": repr(self.cluster_cap),
            "wick_fraction": repr(self.wick_fraction),
            "bias_session": self.bias_session.value,
            "bias_points_per_minute": repr(self.bias_points_per_minute),
            "trend_persistence": repr(self.trend_persistence),
            "trend_noise_points": repr(self.trend_noise_points),
            "spread_points": self.spread_points,
            "atr_period": self.atr_period,
        }


@dataclass(frozen=True, slots=True)
class SignalParams:
    """人工の合図の母数（値は人工の仮置き）。

    - `stop_atr_multiple`: 合図の価格の R（ストップロスまでの距離）= 判断時刻に公開済みの 1 時間足の
      ATR × この倍数（点に丸める）。
    - `edge_window_minutes`: 入場に優位性のある合図の向きを足す長さ。足す量は時点 h で
      `大きさ × R × min(h / 長さ, 1)`（長さの後は一定）。
    - `trail_r`・`max_hold_minutes`: 出口の参考の列（トレーリングストップの平均 R）の形。最初の
      ストップロスは R、以後は最も有利な終値から `trail_r` × R の位置へ寄せる。最長の保有の後は
      終値で閉じる。
    """

    stop_atr_multiple: Decimal = Decimal("1")
    edge_window_minutes: int = 240
    trail_r: Decimal = Decimal("1")
    max_hold_minutes: int = 4320

    def __post_init__(self) -> None:
        for name in ("stop_atr_multiple", "trail_r"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise SyntheticConfigError(f"{name} must be a finite Decimal > 0")
        for name in ("edge_window_minutes", "max_hold_minutes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise SyntheticConfigError(f"{name} must be an int >= 1")

    def document(self) -> dict[str, Any]:
        return {
            "stop_atr_multiple": str(self.stop_atr_multiple),
            "edge_window_minutes": self.edge_window_minutes,
            "trail_r": str(self.trail_r),
            "max_hold_minutes": self.max_hold_minutes,
        }


#: 期間の最短（候補の時刻を作るには、24 時間の時点と ATR の本数ぶんの長さが要る）。
_MIN_PERIOD: Final = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class SyntheticConfig:
    """道具 1 回の走らせ方（D46 §7.2）。

    - `lines`: 候補の線（R の順位の境。0 より大きく 1 より小さい。**既定値を持たない**）。
    - `replicates`: 組と合図の数の段ごとに作る人工のカードの数。
    - `trials_per_card`: カード 1 枚の試行の数（D46 の格子は 4〜6 試行。決定 D46-9 で全試行を
      検査する）。人工のカードの試行は、同じ人工の値動きの上の、独立に引いた合図の組。
    - `permutation_count`: ランダムな並びの回数（既定は前さばきと同じ 1,000 回。決定 D46-P7）。
    - `seed`: 道具全体の種（人工の値動き・合図・並びの種はここから決まる）。
    """

    lines: tuple[Decimal, ...]
    replicates: int
    period: Interval = DEFAULT_PERIOD
    trials_per_card: int = 4
    permutation_count: int = PERMUTATION_COUNT
    seed: int = 0
    groups: tuple[SignalGroup, ...] = field(default_factory=default_groups)
    count_levels: tuple[CountLevel, ...] = DEFAULT_COUNT_LEVELS
    market: MarketParams = field(default_factory=MarketParams)
    signal: SignalParams = field(default_factory=SignalParams)

    def __post_init__(self) -> None:
        if not isinstance(self.lines, tuple) or not self.lines:
            raise SyntheticConfigError("give one or more candidate lines (no default line)")
        for line in self.lines:
            if not isinstance(line, Decimal) or not line.is_finite() or not 0 < line < 1:
                raise SyntheticConfigError("each candidate line is a Decimal in (0, 1)")
        if list(self.lines) != sorted(set(self.lines)):
            raise SyntheticConfigError("the candidate lines are ascending and distinct")
        for name, minimum in (
            ("replicates", 1),
            ("trials_per_card", 1),
            ("permutation_count", 1),
            ("seed", 0),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise SyntheticConfigError(f"{name} must be an int >= {minimum}")
        if not isinstance(self.period, Interval):
            raise SyntheticConfigError("period must be an Interval")
        if self.period.end > RESEARCH_PERIOD_END:
            raise SyntheticConfigError(
                f"the period end {self.period.end} reaches {RESEARCH_PERIOD_END} or later; the"
                " tool makes no date from 2024-01-01 (ADR-0037)"
            )
        for moment in (self.period.start, self.period.end):
            if moment.value.second or moment.value.microsecond or moment.value.minute:
                raise SyntheticConfigError("the period starts and ends on whole hours")
        if self.period.end - self.period.start < _MIN_PERIOD:
            raise SyntheticConfigError("the period is at least 7 days long")
        if not isinstance(self.groups, tuple) or not self.groups:
            raise SyntheticConfigError("give one or more signal groups")
        if not all(isinstance(group, SignalGroup) for group in self.groups):
            raise SyntheticConfigError("groups must be SignalGroup values")
        names = [group.name for group in self.groups]
        if len(names) != len(set(names)):
            raise SyntheticConfigError("the signal groups have distinct names")
        if not isinstance(self.count_levels, tuple) or not self.count_levels:
            raise SyntheticConfigError("give one or more count levels")
        if not all(isinstance(level, CountLevel) for level in self.count_levels):
            raise SyntheticConfigError("count_levels must be CountLevel values")
        level_names = [level.name for level in self.count_levels]
        if len(level_names) != len(set(level_names)):
            raise SyntheticConfigError("the count levels have distinct names")
        if not isinstance(self.market, MarketParams) or not isinstance(self.signal, SignalParams):
            raise SyntheticConfigError("market and signal must be MarketParams and SignalParams")

    def path_kinds(self) -> tuple[PathKind, ...]:
        """走らせる組が使う人工の値動きの種類（`PathKind` の宣言の順）。"""
        used = {group.path_kind for group in self.groups}
        return tuple(kind for kind in PathKind if kind in used)

    def document(self) -> dict[str, Any]:
        """設定の文書（結果のファイルと設定のハッシュの入力）。"""
        return {
            "schema": CONFIG_SCHEMA,
            "design": "D46 §7.2 (実装 PR 3)",
            "synthetic_only": True,
            "period": {"start": str(self.period.start), "end": str(self.period.end)},
            "lines": [str(line) for line in self.lines],
            "replicates": self.replicates,
            "trials_per_card": self.trials_per_card,
            "permutation_count": self.permutation_count,
            "seed": self.seed,
            "groups": [
                {
                    "name": group.name,
                    "kind": group.kind.value,
                    "edge_r": None if group.edge_r is None else str(group.edge_r),
                    "path": group.path_kind.value,
                }
                for group in self.groups
            ],
            "count_levels": [
                {"name": level.name, "label": level.label, "per_year": level.per_year}
                for level in self.count_levels
            ],
            "market": self.market.document(),
            "signal": self.signal.document(),
        }


def config_hash(document: dict[str, Any]) -> str:
    """設定のハッシュ（キーを並べた JSON の SHA-256）。"""
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
