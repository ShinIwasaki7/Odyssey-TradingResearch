"""事前スクリーニングを後から当てる相手と、当てられるかの検査（決定 D46-N2・D46-N13）。

`done/` のカードごとに、事前登録した版 1 の実験設定をそのまま読む（書き直さない）。設定が読めない・
事前スクリーニングの期間が違う・価格データが無いカードは「当てられない」とし、理由の区分を付ける。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.screening_artifact import DecodedScreening, decode_screening
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.screening_moves import screening_period
from odyssey_fx.evaluation.domain.search import enumerate_assignments
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tools.ops.hypothesis_cards.card import CARD_ID_PATTERN, CardFormatError, parse_card
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import HYPOTHESES_DIR, ToolFailure
from tools.ops.research_runner.compute import load_compute
from tools.ops.research_runner.screening import ARTIFACT_JSON, SCREENING_DIR

__all__ = [
    "BACKFILL_DIR",
    "BAD_CARD",
    "BAD_CONFIG",
    "NO_CONFIG",
    "NO_PRICES",
    "OTHER_PERIOD",
    "PERIOD_DATES",
    "Setting",
    "Target",
    "done_targets",
    "read_result",
    "read_setting",
    "runner_result",
]

#: 後から当てた結果の保存先（版の保存先の外。決定 D46-N1）。
BACKFILL_DIR: Final = "runs/screening_backfill"
#: 事前スクリーニングの期間（最初の選定区間。決定 D46-3）の始まりと終わりの日付。
PERIOD_DATES: Final = ("2017-03-25", "2019-03-23")

# 「当てられない」の理由の区分（件数の表に出す文。カードの名前と値を含めない）。
BAD_CARD: Final = "カードのファイルを読めない"
NO_CONFIG: Final = "版 1 の実験設定が無い"
BAD_CONFIG: Final = "版 1 の実験設定を読めない"
OTHER_PERIOD: Final = "事前スクリーニングの期間が違う"
NO_PRICES: Final = "価格データが手元に無い"


@dataclass(frozen=True, slots=True)
class Target:
    """`done/` のカード 1 枚。`experiment` が `None` ならカードを読めない。"""

    card_id: str
    experiment: str | None


@dataclass(frozen=True, slots=True)
class Setting:
    """版 1 の実験設定から読んだこと。`problem` が `None` なら事前スクリーニングを当てられる。

    `policy_version` は研究ポリシーの版（件数の表の行。読めなければ `None`）。
    """

    policy_version: int | None
    trials: int
    problem: str | None


def done_targets(repo: Path) -> tuple[Target, ...]:
    """`done/` のカード（識別子の順）。終わり方の記録 `*.outcome.yaml` は読まない。"""
    found: list[Target] = []
    directory = repo / HYPOTHESES_DIR / "done"
    if not directory.is_dir():
        return ()
    for path in sorted(directory.iterdir()):
        card_id = path.name.removesuffix(".yaml")
        if path.suffix != ".yaml" or CARD_ID_PATTERN.fullmatch(card_id) is None:
            continue
        try:
            if path.is_symlink():
                raise OSError("symlink")
            experiment = parse_card(path.read_bytes(), path=path.name).experiment_id
        except (OSError, CardFormatError):
            found.append(Target(card_id, None))
            continue
        found.append(Target(card_id, experiment))
    return tuple(found)


def _has_prices(snapshots: Path, snapshot_id: str) -> bool:
    """価格データの版の足のファイルが手元にあるか（中身は開かない。manifest だけなら無い）。"""
    directory = snapshots / snapshot_id
    try:
        return any(directory.rglob("bars.parquet"))
    except OSError:
        return False


def _load(repo: Path, experiment: str) -> ExperimentV2:
    return load_experiment_v2(
        repo / experiment_path(experiment, 1),
        repo_root=repo,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )


def read_setting(repo: Path, snapshots: Path | None, target: Target) -> Setting:
    """版 1 の実験設定を、`experiment run` と同じ読込で読んで確かめる。

    `snapshots` が `None` なら価格データの有無を見ない（件数の表で、結果が既にあるカード）。
    """
    if target.experiment is None:
        return Setting(None, 0, BAD_CARD)
    if not (repo / experiment_path(target.experiment, 1)).is_file():
        return Setting(None, 0, NO_CONFIG)
    try:
        loaded = _load(repo, target.experiment)
        search = loaded.search
        if (
            search is None
            or loaded.body.experiment_id != target.experiment
            or loaded.body.version != 1
        ):
            return Setting(None, 0, BAD_CONFIG)
        policy = int(loaded.research_policy.version)
        trials = sum(1 for _ in enumerate_assignments(search.plan))
        period = screening_period(search.split.folds)
    except (ValueError, TypeError, LookupError, OSError, ArithmeticError, RecursionError):
        # 設定の読込の誤り（`ConfigError`・`KernelValueError`・YAML の誤り）は `ValueError` 系。
        return Setting(None, 0, BAD_CONFIG)
    if (str(period.start)[:10], str(period.end)[:10]) != PERIOD_DATES:
        return Setting(policy, trials, OTHER_PERIOD)
    if snapshots is not None:
        needed = [search.snapshots.of(Variant.STANDARD)]
        if search.conversion_snapshots is not None:
            needed.append(search.conversion_snapshots.of(Variant.STANDARD))
        if not all(_has_prices(snapshots, str(ref.snapshot_id)) for ref in needed):
            return Setting(policy, trials, NO_PRICES)
    return Setting(policy, trials, None)


def read_result(path: Path, experiment: str) -> DecodedScreening | None:
    """この実験の版 1 の `screening.json`（無い・形が違う・ほかの物・期間が違うなら `None`）。"""
    try:
        found = decode_screening(path.read_bytes())
    except (OSError, KernelValueError):
        return None
    same = (found.experiment_name, found.experiment_version) == (experiment, 1)
    dates = (found.period_start[:10], found.period_end[:10])
    return found if same and dates == PERIOD_DATES else None


def _result_roots(repo: Path) -> tuple[Path, ...]:
    """版の保存先を持つルートディレクトリ: 手元と、研究の保存先の作業用の写し（設定にあるときだ
    け）。"""
    try:
        aws = load_compute(repo / "configs" / "runner" / "compute.yaml").aws
    except (ToolFailure, OSError, ValueError):
        return (repo,)
    if aws is None or aws.research_bucket is None or aws.workcopy_root is None:
        return (repo,)
    return (repo, aws.workcopy_root)


def runner_result(repo: Path, experiment: str) -> DecodedScreening | None:
    """Voyager Research Engine が事前スクリーニングを実行したカードの結果（版の保存先。読むだけ）。
    無ければ `None`。"""
    relative = Path("runs/experiments") / experiment / "v1" / SCREENING_DIR / ARTIFACT_JSON
    for root in _result_roots(repo):
        found = read_result(root / relative, experiment)
        if found is not None:
            return found
    return None
