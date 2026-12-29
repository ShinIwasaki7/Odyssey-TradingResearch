"""基準との比べの値の型と計算（D45 §5.3・§7.1・§14、実装 A-3。判定に使わない）。

同じ通貨・同じ研究ポリシーの版・同じ研究用 snapshot の組・同じ基準の定義の版（基準の鍵。D45 §5.2）で
実行した単純なブレイクアウトの探索の実験（基準）と、カードの版の探索の実験を、組（標準・候補）ごとに
並べるための値（D45 §5.3）。

- 差の項目（仮置き 11 の決定）: 経路の純収益率・経路の最大ドローダウン率・年率化下側偏差比率・
  経路のプロフィットファクター・取引件数の 5 つを「カード − 基準」で出す。fold ごとの差も並べる
  （fold ごとの値は、各 fold の選ばれた試行の検証区間の run の指標。実装 A-3 の仮置き）。定義は今の
  指標のまま（新しい指標を作らない）。
- 日ごとの損益の相関（仮置き 10 の決定）: 組ごとに、両方の経路の日次の収益率が揃う取引日だけで取る
  ピアソンの相関。
- 両方に建玉のある日の割合（重なりの割合。決定 D45-7）: 揃う取引日のうち、両方の経路がその取引日の
  どこかで建玉を持っていた日の割合（実装 A-3 の仮置き）。
- 似すぎの印を付ける線は置かない（決定 D45-7）。値だけを出す。

**判定に使わない**（決定 D45-8）: 本モジュールの型は判定・選定の関数（`domain.search`）の引数にも、
判定の結果の型の項目にも現れない（取引の診断・局面と同じ守り。
`tests/unit/evaluation/test_baseline_comparison_not_judged.py`）。研究ポリシーにも審査の規則にも、
この値を条件として書く語彙は無い。

どれも実時計・乱数・ファイルを読まない純粋関数である（十進数だけで計算し `float` を使わない）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from typing import Final

from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.metrics import MetricId, MetricUnavailableReason
from odyssey_fx.evaluation.domain.variant import Variant

__all__ = [
    "BASELINE_COMPARISON_SCHEMA_VERSION",
    "BASELINE_EXPERIMENT_PREFIX",
    "NO_RECORDED_VERSION",
    "COMPARED_METRICS",
    "BaselineComparisonReport",
    "BaselineKeyView",
    "BaselineState",
    "ComparedValue",
    "DailyComparison",
    "DayPoint",
    "FoldComparison",
    "PathProfile",
    "ValueMissing",
    "baseline_comparison_digest",
    "compare_profiles",
    "compare_value",
    "daily_comparison",
    "is_baseline_experiment",
    "pearson_correlation",
]

#: 成果物 `search/baseline_comparison_<組>.json` の形式の版。
BASELINE_COMPARISON_SCHEMA_VERSION: Final = 1

#: 基準の実験の識別子の頭（D45 §15.2 の通知 A2-N1。`tools/ops/baselines/prereg.py` の
#: `EXPERIMENT_PREFIX` と同じ字。テストが同じことを確かめる）。基準の実験そのものには比べを
#: 作らない。
BASELINE_EXPERIMENT_PREFIX: Final = "baseline_"

#: 定義はあるのに、事前登録の記録（実験設定の `baseline_definition`）に定義の版が無いときの理由の文
#: （状態は「出せない」。D45 §17.2 の決定 A3b-2・仮置き 9 = B。基準の定義が 1 つも無いときは
#: 今までどおり「基準がまだ無い」で、この文を使わない）。レポートは、この理由のときだけ鍵の行を
#: 「基準の定義の版が事前登録の記録に無い」と書く。
NO_RECORDED_VERSION: Final = "事前登録の記録に版が無い"

#: 差を出す 5 つの項目（仮置き 11 の決定）。並びはレポートの表の列の順。
COMPARED_METRICS: Final[tuple[MetricId, ...]] = (
    MetricId.NET_RETURN_RATE,
    MetricId.MAX_DRAWDOWN_MTM_RATE_PEAK,
    MetricId.ANNUALIZED_DOWNSIDE_RATIO,
    MetricId.PROFIT_FACTOR,
    MetricId.TRADE_COUNT,
)


def is_baseline_experiment(name: str) -> bool:
    """実験の識別子が基準の実験のものか（頭 `baseline_`）。"""
    return isinstance(name, str) and name.startswith(BASELINE_EXPERIMENT_PREFIX)


class ValueMissing(Enum):
    """値が無い理由のうち、指標の値なしの理由（`MetricUnavailableReason`）でないもの。

    値が無い理由は文字の符号で持つ（`MetricUnavailableReason` の値か、本列挙の値）。
    """

    #: 経路が判定できないで終わった（経路の指標が無い。D13 §4.6）。
    PATH_INCOMPLETE = "PATH_INCOMPLETE"
    #: その fold に選ばれた試行が無い。
    NO_SELECTION = "NO_SELECTION"
    #: 記録に無い（その指標が指標集合に無い・研究ポリシーの版 5 より前の経路の要約で取引の集合が
    #: 無い・相手の側にその fold が無い）。
    NOT_RECORDED = "NOT_RECORDED"


_MISSING_CODES: Final = frozenset(
    {item.value for item in ValueMissing} | {item.value for item in MetricUnavailableReason}
)


def _require_missing(code: object, label: str) -> None:
    if not isinstance(code, str) or code not in _MISSING_CODES:
        raise KernelValueError(f"{label} must be a known missing-value code, got {code!r}")


def _require_finite(value: object, label: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise KernelValueError(f"{label} must be a finite Decimal")


def _require_count(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KernelValueError(f"{label} must be a non-negative int")


class BaselineState(Enum):
    """基準との比べの状態（D45 §5.2 の表 2-B の F5 の列）。"""

    #: 鍵の一致する基準と比べた（表 2-B の B2）。
    COMPARED = "COMPARED"
    #: 基準がまだ無い（B0。基準の定義が無い・定義にこの通貨が無い・この実験の成果物の
    #: ルートディレクトリに鍵の一致する基準の実験が無い。仮置き 15 の決定）。
    NO_BASELINE = "NO_BASELINE"
    #: 基準がまだ無い（作っている途中。B1。基準の実験の結末記録がまだ無い）。
    IN_PROGRESS = "IN_PROGRESS"
    #: 基準が作れない（理由）（B3・B4。基準の実験の結末が完了でない）。
    NOT_MADE = "NOT_MADE"
    #: 出せない（理由）（基準かカードの記録を読めない。判定は変わらない）。
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class ComparedValue:
    """1 つの項目の「カード」「基準」「差（カード − 基準）」（D45 §5.3）。

    値が無い側は `None` で、理由の符号を `*_missing` に持つ（0 や平均で埋めない）。差は両方に値が
    あるときだけ持つ。件数（`TRADE_COUNT`）も十進数で持つ（整数の値）。
    """

    metric: MetricId
    card: Decimal | None
    baseline: Decimal | None
    difference: Decimal | None
    card_missing: str | None
    baseline_missing: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.metric, MetricId) or self.metric not in COMPARED_METRICS:
            raise KernelValueError("ComparedValue.metric must be one of COMPARED_METRICS")
        for side in ("card", "baseline"):
            value = getattr(self, side)
            missing = getattr(self, f"{side}_missing")
            if (value is None) == (missing is None):
                raise KernelValueError(f"ComparedValue.{side}: 値か値なしの理由の一方だけを持つ")
            if value is not None:
                _require_finite(value, f"ComparedValue.{side}")
            else:
                _require_missing(missing, f"ComparedValue.{side}_missing")
        both = self.card is not None and self.baseline is not None
        if both != (self.difference is not None):
            raise KernelValueError("ComparedValue.difference は両方に値があるときだけ持つ")
        if self.difference is not None:
            _require_finite(self.difference, "ComparedValue.difference")


@dataclass(frozen=True, slots=True)
class FoldComparison:
    """fold 1 つの差（各 fold の選ばれた試行の検証区間の run の指標。実装 A-3 の仮置き）。"""

    fold_index: int
    values: tuple[ComparedValue, ...]

    def __post_init__(self) -> None:
        _require_count(self.fold_index, "FoldComparison.fold_index")
        if not isinstance(self.values, tuple) or [
            item.metric for item in self.values if isinstance(item, ComparedValue)
        ] != list(COMPARED_METRICS):
            raise KernelValueError("FoldComparison.values は COMPARED_METRICS の順に 1 つずつ")


@dataclass(frozen=True, slots=True)
class DailyComparison:
    """日ごとの損益の相関と、両方に建玉のある日の割合（D45 §5.3・決定 D45-7）。

    - `common_days`: 両方の経路の日次の収益率が揃う取引日の数。
    - `card_days_missing` / `baseline_days_missing`: その側の日次の系列が作れない理由（作れれば
      `None`）。どちらかが作れなければ揃う日は 0。
    - `correlation`: 揃う日のピアソンの相関（値が出なければ `None` と理由 `correlation_missing`）。
    - `both_held_days` / `overlap_ratio`: 揃う日のうち両方に建玉のあった日の数と割合（揃う日が
      0 なら割合は `None` と理由 `overlap_missing`）。
    """

    common_days: int
    card_days_missing: str | None
    baseline_days_missing: str | None
    correlation: Decimal | None
    correlation_missing: str | None
    both_held_days: int
    overlap_ratio: Decimal | None
    overlap_missing: str | None

    def __post_init__(self) -> None:
        _require_count(self.common_days, "DailyComparison.common_days")
        _require_count(self.both_held_days, "DailyComparison.both_held_days")
        if self.both_held_days > self.common_days:
            raise KernelValueError("DailyComparison: 両方に建玉のある日が揃う日を超える")
        for label in ("card_days_missing", "baseline_days_missing"):
            value = getattr(self, label)
            if value is not None:
                _require_missing(value, f"DailyComparison.{label}")
        if (
            self.card_days_missing is not None or self.baseline_days_missing is not None
        ) and self.common_days:
            raise KernelValueError("DailyComparison: 系列が作れない側があれば揃う日は 0")
        for value_label, missing_label in (
            ("correlation", "correlation_missing"),
            ("overlap_ratio", "overlap_missing"),
        ):
            value = getattr(self, value_label)
            missing = getattr(self, missing_label)
            if (value is None) == (missing is None):
                raise KernelValueError(
                    f"DailyComparison.{value_label}: 値と値なしの理由のどちらか一方を持つ"
                )
            if value is None:
                _require_missing(missing, f"DailyComparison.{missing_label}")
            else:
                _require_finite(value, f"DailyComparison.{value_label}")


@dataclass(frozen=True, slots=True)
class BaselineKeyView:
    """比べに使った（使おうとした）基準の鍵（D45 §5.2。表に必ず出す）。

    基準の定義が無いときは `definition` と `definition_version` と `experiment_name` が `None`。
    """

    symbol: str
    research_policy_version: int
    standard_snapshot: str
    candidate_snapshot: str
    definition: str | None
    definition_version: int | None
    experiment_name: str | None

    def __post_init__(self) -> None:
        for label in ("symbol", "standard_snapshot", "candidate_snapshot"):
            if not isinstance(getattr(self, label), str) or not getattr(self, label):
                raise KernelValueError(f"BaselineKeyView.{label} must be a non-empty str")
        _require_count(self.research_policy_version, "BaselineKeyView.research_policy_version")
        known = (self.definition, self.definition_version, self.experiment_name)
        if any(item is None for item in known) and any(item is not None for item in known):
            raise KernelValueError("BaselineKeyView: 定義の名前・版・実験の識別子はそろって持つ")
        if self.definition is not None and not isinstance(self.definition, str):
            raise KernelValueError("BaselineKeyView.definition must be a str")
        if self.definition_version is not None:
            _require_count(self.definition_version, "BaselineKeyView.definition_version")
        if self.experiment_name is not None and not is_baseline_experiment(self.experiment_name):
            raise KernelValueError("BaselineKeyView.experiment_name must be a baseline experiment")


@dataclass(frozen=True, slots=True)
class DayPoint:
    """経路の 1 取引日（日次の収益率と、その取引日のどこかで建玉を持っていたか）。"""

    day_end: UtcTime
    daily_return: Decimal
    held: bool

    def __post_init__(self) -> None:
        if not isinstance(self.day_end, UtcTime):
            raise KernelValueError("DayPoint.day_end must be a UtcTime")
        _require_finite(self.daily_return, "DayPoint.daily_return")
        if not isinstance(self.held, bool):
            raise KernelValueError("DayPoint.held must be a bool")


#: 1 つの項目の値（十進数）か、値が無い理由の符号。
type ProfileValue = Decimal | str


@dataclass(frozen=True, slots=True)
class PathProfile:
    """組 1 つの比べの材料（保存しない。`evaluation.application.baseline_comparison` が作る）。

    - `path`: 経路の 5 つの項目（`COMPARED_METRICS` の順）。
    - `folds`: fold ごとの 5 つの項目（fold の番号の昇順）。
    - `days`: 経路の取引日ごとの点（日の昇順）か、作れない理由の符号。
    """

    path: tuple[tuple[MetricId, ProfileValue], ...]
    folds: tuple[tuple[int, tuple[tuple[MetricId, ProfileValue], ...]], ...]
    days: tuple[DayPoint, ...] | str

    def __post_init__(self) -> None:
        _require_items(self.path, "PathProfile.path")
        indices = [item[0] for item in self.folds]
        if indices != sorted(set(indices)):
            raise KernelValueError("PathProfile.folds は fold の番号の昇順に 1 つずつ")
        for index, values in self.folds:
            _require_count(index, "PathProfile.folds index")
            _require_items(values, f"PathProfile.folds[{index}]")
        if isinstance(self.days, str):
            _require_missing(self.days, "PathProfile.days")
        else:
            ends = [item.day_end for item in self.days if isinstance(item, DayPoint)]
            if len(ends) != len(self.days) or any(
                later <= earlier for earlier, later in zip(ends, ends[1:], strict=False)
            ):
                raise KernelValueError("PathProfile.days は日の昇順の DayPoint")


def _require_items(items: object, label: str) -> None:
    if not isinstance(items, tuple) or [
        item[0] for item in items if isinstance(item, tuple) and len(item) == 2
    ] != list(COMPARED_METRICS):
        raise KernelValueError(f"{label} は COMPARED_METRICS の順に 1 つずつ")
    for _, value in items:
        if isinstance(value, str):
            _require_missing(value, label)
        else:
            _require_finite(value, label)


@dataclass(frozen=True, slots=True)
class BaselineComparisonReport:
    """組 1 つの基準との比べの成果物（`search/baseline_comparison_<組>.json`。D45 §7.1・§14）。

    状態が `COMPARED` のときだけ、基準を作ったコードの版（基準の実験の記録票の `git_commit`。
    git の外で実行した実験では空の文字）・
    経路の差・fold ごとの差・日ごとの比べを持つ。それ以外は理由の文 `detail` を持ち、値は空。
    """

    schema_version: int
    variant: Variant
    state: BaselineState
    detail: str | None
    key: BaselineKeyView
    baseline_git_commit: str | None
    path: tuple[ComparedValue, ...]
    folds: tuple[FoldComparison, ...]
    daily: DailyComparison | None

    def __post_init__(self) -> None:
        if self.schema_version != BASELINE_COMPARISON_SCHEMA_VERSION:
            raise KernelValueError("BaselineComparisonReport.schema_version is not supported")
        if not isinstance(self.variant, Variant):
            raise KernelValueError("BaselineComparisonReport.variant must be a Variant")
        if not isinstance(self.state, BaselineState):
            raise KernelValueError("BaselineComparisonReport.state must be a BaselineState")
        if not isinstance(self.key, BaselineKeyView):
            raise KernelValueError("BaselineComparisonReport.key must be a BaselineKeyView")
        if self.state is BaselineState.COMPARED:
            if self.detail is not None:
                raise KernelValueError("比べた成果物は理由の文を持たない")
            if self.key.experiment_name is None:
                raise KernelValueError("比べた成果物は基準の実験の識別子を持つ")
            if not isinstance(self.baseline_git_commit, str):
                raise KernelValueError(
                    "比べた成果物は基準を作ったコードの版（記録票の git_commit。git の外なら"
                    "空）を持つ"
                )
            if not isinstance(self.path, tuple) or [
                item.metric for item in self.path if isinstance(item, ComparedValue)
            ] != list(COMPARED_METRICS):
                raise KernelValueError("比べた成果物の経路の差は COMPARED_METRICS の順")
            if not isinstance(self.folds, tuple) or not all(
                isinstance(item, FoldComparison) for item in self.folds
            ):
                raise KernelValueError("比べた成果物の fold ごとの差は FoldComparison の組")
            indices = [item.fold_index for item in self.folds]
            if indices != sorted(set(indices)):
                raise KernelValueError("比べた成果物の fold ごとの差は fold の番号の昇順")
            if not isinstance(self.daily, DailyComparison):
                raise KernelValueError("比べた成果物は日ごとの比べを持つ")
        else:
            if not isinstance(self.detail, str) or not self.detail:
                raise KernelValueError("比べていない成果物は理由の文を持つ")
            if self.baseline_git_commit is not None or self.path or self.folds:
                raise KernelValueError("比べていない成果物は値を持たない")
            if self.daily is not None:
                raise KernelValueError("比べていない成果物は日ごとの比べを持たない")


def baseline_comparison_digest(report: BaselineComparisonReport) -> ContentDigest:
    """成果物の正規化エンコードのダイジェスト（結末記録に入れる値。D45 §7.1）。"""
    if not isinstance(report, BaselineComparisonReport):
        raise KernelValueError("baseline_comparison_digest requires a BaselineComparisonReport")
    return digest(report)


# --- 計算 ----------------------------------------------------------------------------------


def compare_value(metric: MetricId, card: ProfileValue, baseline: ProfileValue) -> ComparedValue:
    """1 つの項目の差（カード − 基準）。どちらかが値なしなら差も無い。"""
    card_value = card if isinstance(card, Decimal) else None
    base_value = baseline if isinstance(baseline, Decimal) else None
    difference = None
    if card_value is not None and base_value is not None:
        with localcontext(kernel_context()):
            difference = card_value - base_value
    return ComparedValue(
        metric=metric,
        card=card_value,
        baseline=base_value,
        difference=difference,
        card_missing=card if isinstance(card, str) else None,
        baseline_missing=baseline if isinstance(baseline, str) else None,
    )


def pearson_correlation(
    pairs: Sequence[tuple[Decimal, Decimal]],
) -> Decimal | MetricUnavailableReason:
    """ピアソンの相関（仮置き 10 の決定）。各演算をカーネル精度で行う。

    `Σ(x−x̄)(y−ȳ) ÷ √(Σ(x−x̄)² × Σ(y−ȳ)²)`。2 組未満なら `NO_OBSERVATIONS`、どちらかの
    ばらつきが 0（毎日同じ収益率。建玉の無い経路など）なら `UNDEFINED_DENOMINATOR`（値を作らない）。
    """
    for x, y in pairs:
        _require_finite(x, "pearson_correlation x")
        _require_finite(y, "pearson_correlation y")
    count = len(pairs)
    if count < 2:
        return MetricUnavailableReason.NO_OBSERVATIONS
    zero = decimal_from_int(0)
    with localcontext(kernel_context()):
        n = decimal_from_int(count)
        mean_x = sum((x for x, _ in pairs), zero) / n
        mean_y = sum((y for _, y in pairs), zero) / n
        cross = zero
        square_x = zero
        square_y = zero
        for x, y in pairs:
            dx = x - mean_x
            dy = y - mean_y
            cross = cross + dx * dy
            square_x = square_x + dx * dx
            square_y = square_y + dy * dy
        if square_x == 0 or square_y == 0:
            return MetricUnavailableReason.UNDEFINED_DENOMINATOR
        return cross / (square_x * square_y).sqrt()


def daily_comparison(
    card: tuple[DayPoint, ...] | str, baseline: tuple[DayPoint, ...] | str
) -> DailyComparison:
    """日ごとの損益の相関と重なりの割合（仮置き 10 の決定・決定 D45-7。揃う取引日だけを使う）。

    揃う取引日は、両方の系列にある取引日の終わりの時刻が同じ日である（欠けた日は使わない。0 で
    埋めない）。
    """
    card_missing = card if isinstance(card, str) else None
    base_missing = baseline if isinstance(baseline, str) else None
    pairs: list[tuple[DayPoint, DayPoint]] = []
    if not isinstance(card, str) and not isinstance(baseline, str):
        others = {point.day_end: point for point in baseline}
        pairs = [(point, others[point.day_end]) for point in card if point.day_end in others]
    correlation = pearson_correlation([(a.daily_return, b.daily_return) for a, b in pairs])
    both = sum(1 for a, b in pairs if a.held and b.held)
    ratio: Decimal | None = None
    overlap_missing: str | None = MetricUnavailableReason.NO_OBSERVATIONS.value
    if pairs:
        with localcontext(kernel_context()):
            ratio = decimal_from_int(both) / decimal_from_int(len(pairs))
        overlap_missing = None
    return DailyComparison(
        common_days=len(pairs),
        card_days_missing=card_missing,
        baseline_days_missing=base_missing,
        correlation=correlation if isinstance(correlation, Decimal) else None,
        correlation_missing=None if isinstance(correlation, Decimal) else correlation.value,
        both_held_days=both,
        overlap_ratio=ratio,
        overlap_missing=overlap_missing,
    )


def compare_profiles(
    card: PathProfile, baseline: PathProfile
) -> tuple[tuple[ComparedValue, ...], tuple[FoldComparison, ...], DailyComparison]:
    """カードと基準の組 1 つの材料から、経路の差・fold ごとの差・日ごとの比べを作る。

    fold はカードの fold の並びで出す（同じ研究ポリシーの版なので fold は同じ。基準の側に無い
    fold は基準の値を「記録に無い」にする）。
    """
    if not isinstance(card, PathProfile) or not isinstance(baseline, PathProfile):
        raise KernelValueError("compare_profiles requires two PathProfile values")
    base_path = dict(baseline.path)
    path = tuple(compare_value(metric, value, base_path[metric]) for metric, value in card.path)
    base_folds = dict(baseline.folds)
    folds: list[FoldComparison] = []
    for index, values in card.folds:
        others = dict(base_folds.get(index, ()))
        folds.append(
            FoldComparison(
                fold_index=index,
                values=tuple(
                    compare_value(
                        metric, value, others.get(metric, ValueMissing.NOT_RECORDED.value)
                    )
                    for metric, value in values
                ),
            )
        )
    return path, tuple(folds), daily_comparison(card.days, baseline.days)
