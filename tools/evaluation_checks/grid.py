"""検査の組の格子（D31 §3.4。D31-2 = (a) の 35 組に、D31-8 = (a) の衰えの 2 組を足した 37 組。
すべて人工の値）。

- 主の格子 30 組: 優位性 5 段（なし・費用込みのなし・`s` = 0.1・0.2・0.3）× 頻度 3 段（年 3・12・
  50 回）× 試行数 2 段（6・20）。リスクリワード `b` = 1、滑らかな形、衰えなし。
- 衰え 2 組: `s` = 0.2・年 12 回・試行数 6。変化点は fold 2 と fold 4 の検証の区間の始まり
  （D31 §3.3）。
- 高リスクリワード 2 組: `b` = 3、優位性なしと `s` = 0.2、年 12 回・試行数 6。
- 尖った形 1 組: `s` = 0.2・年 12 回・試行数 6（中央の 1 試行だけ `s`。D31 の仮置き 18）。
- 合格の多い組を元にした衰え 2 組（D31-8 = (a)。人間の 2026-12-02 の決定）: `s` = 0.3・年 50 回・
  試行数 6（比べる元は `main-s0.3-f50-t6`）。変化点は上の衰えの組と同じ fold 2 と fold 4。

組の番号は seed の材料なので、足した 2 組は 35 組の後ろ（番号 35・36）に置く。前の 35 組の定義・
番号・seed は D31 v0.4 の本番の実行（`checks/evaluation_discrimination/20261201T074043Z_befe1bb8/`）
と同じまま変えない。

滑らかな形の下げ方は幾何（中央の優位性 × 0.7 の段数乗）。人間の 2026-12-01 13:14 の決定（D31 §0.5 の
9 行目、§3.2）。試行どうしの共有の割合は 0.5（D31-4 = (a)）。費用込みのなしは 1 取引あたり 0.05 R
（D31 の仮置き 11）。

繰り返しの回数（D31 の仮置き 4、D31-6 = (a)）: 下見は各組 200 回、本番は各組 1000 回。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Final

from tools.evaluation_checks.generator import (
    DecayForm,
    Scenario,
    center_index,
    smooth_edges,
    spike_edges,
)

__all__ = [
    "COST_PER_TRADE",
    "DECAY_FORM",
    "DECAY_STEP",
    "DECLINE_FOLDS",
    "EDGE_LEVELS",
    "FREQUENCIES",
    "SHARED_RATIO",
    "TRIAL_COUNTS",
    "V04_SCENARIO_COUNT",
    "EdgeLevel",
    "GridScenario",
    "Group",
    "Mode",
    "Shape",
    "check_baselines",
    "decision_grid",
    "select_scenarios",
]


class Mode(Enum):
    """走らせ方（D31-6 = (a)）。値は各組の繰り返しの回数（D31 の仮置き 4）。"""

    PILOT = 200
    PRODUCTION = 1000

    @property
    def label(self) -> str:
        return "下見" if self is Mode.PILOT else "本番"


class Group(Enum):
    """検査の組の群（D31 §3.4）。"""

    MAIN = "MAIN"
    DECLINE = "DECLINE"
    HIGH_REWARD = "HIGH_REWARD"
    SPIKE = "SPIKE"

    @property
    def label(self) -> str:
        return {
            Group.MAIN: "主の格子",
            Group.DECLINE: "衰え",
            Group.HIGH_REWARD: "高リスクリワード",
            Group.SPIKE: "尖った形",
        }[self]


class Shape(Enum):
    """格子の中の優位性の形（D31 §3.2）。"""

    SMOOTH = "SMOOTH"
    SPIKE = "SPIKE"

    @property
    def label(self) -> str:
        return "滑らか" if self is Shape.SMOOTH else "尖った"


@dataclass(frozen=True, slots=True)
class EdgeLevel:
    """優位性の段（中央の試行の 1 取引あたりのシャープ比と、1 取引あたりの費用。R 単位）。"""

    token: str
    label: str
    edge: Decimal
    cost: Decimal

    @property
    def has_edge(self) -> bool:
        return self.edge > 0


#: 滑らかな形の下げ方（人間の 2026-12-01 13:14 の決定: 幾何。中央の優位性 × 0.7 の段数乗）。
DECAY_FORM: Final = DecayForm.GEOMETRIC
#: 1 段ごとの下げ幅（幾何では 1 段ごとに `1 − 0.3 = 0.7` 倍。D31 §3.2）。
DECAY_STEP: Final = Decimal("0.3")
#: 試行どうしの共有の割合（D31-4 = (a)）。
SHARED_RATIO: Final = Decimal("0.5")
#: 費用込みの優位性なしの 1 取引あたりの費用（R 単位。D31 の仮置き 11）。
COST_PER_TRADE: Final = Decimal("0.05")

_ZERO: Final = Decimal("0")

#: 主の格子の優位性 5 段（D31 §3.4）。
EDGE_LEVELS: Final = (
    EdgeLevel("none", "優位性なし", _ZERO, _ZERO),
    EdgeLevel("cost", "費用込みの優位性なし（1 取引 −0.05 R）", _ZERO, COST_PER_TRADE),
    EdgeLevel("s0.1", "s = 0.1", Decimal("0.1"), _ZERO),
    EdgeLevel("s0.2", "s = 0.2", Decimal("0.2"), _ZERO),
    EdgeLevel("s0.3", "s = 0.3", Decimal("0.3"), _ZERO),
)
#: 頻度 3 段（1 試行の年あたりの入場の回数。D31 §3.4）。
FREQUENCIES: Final = (Decimal("3"), Decimal("12"), Decimal("50"))
#: 試行数 2 段（D31 §3.4）。
TRIAL_COUNTS: Final = (6, 20)
#: 衰えの変化点（その fold の検証の区間の始まり。fold の番号は 0 から。D31 §3.3）。
DECLINE_FOLDS: Final = (2, 4)

_BASE_REWARD: Final = Decimal("1")
_HIGH_REWARD: Final = Decimal("3")
_SIDE_EDGE: Final = Decimal("0.2")
_SIDE_FREQUENCY: Final = Decimal("12")
_SIDE_TRIALS: Final = 6
#: 合格の多い組を元にした衰えの組の母数（D31-8 = (a)。比べる元 `main-s0.3-f50-t6` と同じ）。
_STRONG_EDGE_TOKEN: Final = "s0.3"
_STRONG_FREQUENCY: Final = Decimal("50")
_STRONG_TRIALS: Final = 6

#: D31 v0.4 の本番の実行が走らせた組の数（格子の前から数える。この組の定義と番号は変えない）。
V04_SCENARIO_COUNT: Final = 35


@dataclass(frozen=True, slots=True)
class GridScenario:
    """格子の 1 組（番号・群・形と、生成器に渡す母数）。

    `index` は組の番号（seed の材料。D31 の仮置き 13）。`baseline` は衰えの組と比べる「衰えなし」の
    同じ組の名前（衰えの組だけ）。
    """

    index: int
    group: Group
    level: EdgeLevel
    shape: Shape
    scenario: Scenario
    baseline: str | None = None

    @property
    def name(self) -> str:
        return self.scenario.name

    @property
    def center_edge(self) -> Decimal:
        """中央の試行の優位性（滑らかな形の最大、尖った形の唯一の優位性）。"""
        return self.scenario.trial_edges[center_index(self.scenario.trial_count)]

    def as_config(self) -> dict[str, object]:
        """`config.yaml` と設定のハッシュに入れる形（文字列と整数だけ）。"""
        scenario = self.scenario
        return {
            "index": self.index,
            "name": scenario.name,
            "group": self.group.value,
            "level": self.level.token,
            "shape": self.shape.value,
            "decay_form": DECAY_FORM.value if self.shape is Shape.SMOOTH else None,
            "trial_edges": [str(edge) for edge in scenario.trial_edges],
            "reward_risk": str(scenario.reward_risk),
            "cost": str(scenario.cost),
            "trades_per_year": str(scenario.trades_per_year),
            "shared_ratio": str(scenario.shared_ratio),
            "decline_from_fold": scenario.decline_from_fold,
            "holding_days": scenario.holding_days,
            "baseline": self.baseline,
        }


def _edges(level: EdgeLevel, trials: int, shape: Shape) -> tuple[Decimal, ...]:
    if shape is Shape.SPIKE:
        return spike_edges(level.edge, trials)
    return smooth_edges(level.edge, trials, step=DECAY_STEP, form=DECAY_FORM)


def _scenario(
    name: str,
    level: EdgeLevel,
    *,
    frequency: Decimal,
    trials: int,
    reward: Decimal = _BASE_REWARD,
    shape: Shape = Shape.SMOOTH,
    decline: int | None = None,
) -> Scenario:
    return Scenario(
        name=name,
        trial_edges=_edges(level, trials, shape),
        reward_risk=reward,
        cost=level.cost,
        trades_per_year=frequency,
        shared_ratio=SHARED_RATIO,
        decline_from_fold=decline,
    )


def _level(token: str) -> EdgeLevel:
    return next(item for item in EDGE_LEVELS if item.token == token)


def _main_name(level: EdgeLevel, frequency: Decimal, trials: int) -> str:
    return f"main-{level.token}-f{frequency}-t{trials}"


def decision_grid() -> tuple[GridScenario, ...]:
    """決定の格子の 37 組（D31 §3.4。並びが組の番号で、seed の材料になる）。

    前の 35 組（番号 0〜34）は D31 v0.4 の本番と同じ。足した衰えの 2 組（D31-8 = (a)）は
    番号 35・36。
    """
    found: list[GridScenario] = []

    def add(
        group: Group, level: EdgeLevel, shape: Shape, scenario: Scenario, baseline: str | None
    ) -> None:
        found.append(
            GridScenario(
                index=len(found),
                group=group,
                level=level,
                shape=shape,
                scenario=scenario,
                baseline=baseline,
            )
        )

    for level in EDGE_LEVELS:
        for frequency in FREQUENCIES:
            for trials in TRIAL_COUNTS:
                name = _main_name(level, frequency, trials)
                add(
                    Group.MAIN,
                    level,
                    Shape.SMOOTH,
                    _scenario(name, level, frequency=frequency, trials=trials),
                    None,
                )
    side = _level("s0.2")
    baseline = _main_name(side, _SIDE_FREQUENCY, _SIDE_TRIALS)
    for fold in DECLINE_FOLDS:
        add(
            Group.DECLINE,
            side,
            Shape.SMOOTH,
            _scenario(
                f"decline-fold{fold}",
                side,
                frequency=_SIDE_FREQUENCY,
                trials=_SIDE_TRIALS,
                decline=fold,
            ),
            baseline,
        )
    for level in (_level("none"), side):
        add(
            Group.HIGH_REWARD,
            level,
            Shape.SMOOTH,
            _scenario(
                f"rr3-{level.token}",
                level,
                frequency=_SIDE_FREQUENCY,
                trials=_SIDE_TRIALS,
                reward=_HIGH_REWARD,
            ),
            None,
        )
    add(
        Group.SPIKE,
        side,
        Shape.SPIKE,
        _scenario(
            f"spike-{side.token}",
            side,
            frequency=_SIDE_FREQUENCY,
            trials=_SIDE_TRIALS,
            shape=Shape.SPIKE,
        ),
        None,
    )
    # ここまでの 35 組は D31 v0.4 の本番と同じ。足す組は必ずこの後ろに置く（番号と seed を保つ）。
    strong = _level(_STRONG_EDGE_TOKEN)
    strong_baseline = _main_name(strong, _STRONG_FREQUENCY, _STRONG_TRIALS)
    for fold in DECLINE_FOLDS:
        add(
            Group.DECLINE,
            strong,
            Shape.SMOOTH,
            _scenario(
                f"decline-{strong_baseline.removeprefix('main-')}-fold{fold}",
                strong,
                frequency=_STRONG_FREQUENCY,
                trials=_STRONG_TRIALS,
                decline=fold,
            ),
            strong_baseline,
        )
    return tuple(found)


def check_baselines(grid: Sequence[GridScenario]) -> None:
    """衰えの組の比べる元が、同じ格子に入っているかを確かめる（無ければ `ValueError`）。"""
    names = {item.name for item in grid}
    missing = sorted(
        f"{item.name} → {item.baseline}"
        for item in grid
        if item.baseline is not None and item.baseline not in names
    )
    if missing:
        raise ValueError(f"the baselines are not in the grid: {missing}")


def select_scenarios(names: Sequence[str]) -> tuple[GridScenario, ...]:
    """決定の格子から名前で組を選ぶ（格子の並びのまま。番号と seed は全体の実行と同じ）。

    知らない名前・重なった名前・比べる元を欠く衰えの組は `ValueError` で止める。
    """
    if not names:
        raise ValueError("no scenario names are given")
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise ValueError(f"scenario names are repeated: {duplicated}")
    grid = decision_grid()
    known = {item.name for item in grid}
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError(f"unknown scenario names: {unknown}")
    wanted = set(names)
    chosen = tuple(item for item in grid if item.name in wanted)
    check_baselines(chosen)
    return chosen
