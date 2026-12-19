"""実験設定の任意のキー `baseline_definition`（事前登録の時点の基準の定義。D45 §5.2、実装 A-3b）。

1. 探索の実験に書けば `SearchSetting.baseline_definition` に入り、記録票の識別の入力（実験設定の
   値）に入る。実行の本体（`ConfigDigest` の材料）は書かない実験と同じ（`run_id` を変えない）。
2. 書かなければ `None`（今までの実験設定はそのまま読める）。
3. 単一実行の実験・`null`・名前や版の形の誤り・未宣言の項目は拒否する。

値はどれも人工の値（成績を読まない）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from odyssey_fx.app.config.baselines import BaselineDefinitionRef
from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.evaluation.application.manifest import METRIC_SET_VERSION
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.evaluation.research_policies import append_registry_entry
from tests.fixtures.evaluation.search_experiments import (
    BASE_EXPERIMENT,
    install_policy_v3,
    write_search_experiment,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

_COPIED = (
    "configs/calendars/fx_ny17_v1.yaml",
    "configs/calendars/timeframes_v1.yaml",
    "configs/symbols/USDJPY.yaml",
    "configs/strategies/strategy_b_v1.yaml",
    "configs/policies/research/research_policy_v1.yaml",
    "configs/policies/research/research_policy_v2.yaml",
    BASE_EXPERIMENT,
)

_KEY = 'baseline_definition:\n  definition: "breakout_both_h1"\n  definition_version: 2\n'


def _workspace(tmp_path: Path) -> Path:
    for relative in _COPIED:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REPO_ROOT / relative).read_bytes())
    append_registry_entry(tmp_path, "research_policy", 1)
    append_registry_entry(tmp_path, "research_policy", 2)
    install_policy_v3(tmp_path)
    return tmp_path


def _load(path: Path, root: Path) -> ExperimentV2:
    return load_experiment_v2(
        path,
        repo_root=root,
        registry=INITIAL_CATALOG,
        metric_set_versions=frozenset({METRIC_SET_VERSION}),
    )


def _refused(path: Path, root: Path) -> str:
    with pytest.raises(ConfigError) as caught:
        _load(path, root)
    return str(caught.value)


def _search_with(root: Path, extra: str, name: str = "strategy_b_search.yaml") -> Path:
    path = write_search_experiment(root, name)
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")
    return path


def test_the_written_definition_is_read_and_does_not_change_the_run_body(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    written = _load(_search_with(root, _KEY, "with.yaml"), root)
    plain = _load(_search_with(root, "", "plain.yaml"), root)
    assert written.search is not None and plain.search is not None
    assert written.search.baseline_definition == BaselineDefinitionRef("breakout_both_h1", 2)
    assert plain.search.baseline_definition is None
    # 記録票の識別の入力（実験設定の値）には入る。
    assert dict(written.values["baseline_definition"]) == {
        "definition": "breakout_both_h1",
        "definition_version": 2,
    }
    assert "baseline_definition" not in plain.values
    # 実行の本体（`ConfigDigest` の材料）・探索計画・fold・評価基準は同じ（判定と run_id を
    # 変えない）。
    assert written.body == plain.body
    assert written.search.plan == plain.search.plan
    assert written.search.split == plain.search.split
    assert written.search.standard == plain.search.standard


def test_a_single_run_experiment_cannot_carry_it(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    path = root / BASE_EXPERIMENT
    path.write_text(path.read_text(encoding="utf-8") + _KEY, encoding="utf-8")
    assert "探索の実験だけ" in _refused(path, root)


@pytest.mark.parametrize(
    ("extra", "word"),
    [
        ("baseline_definition: null\n", "null"),
        (
            'baseline_definition:\n  definition: "Breakout"\n  definition_version: 1\n',
            "名前",
        ),
        (
            'baseline_definition:\n  definition: "breakout_both_h1"\n  definition_version: 0\n',
            "版",
        ),
        (
            'baseline_definition:\n  definition: "breakout_both_h1"\n  definition_version: "1"\n',
            "baseline_definition",
        ),
        (
            'baseline_definition:\n  definition: "breakout_both_h1"\n',
            "baseline_definition",
        ),
        (
            'baseline_definition:\n  definition: "breakout_both_h1"\n  definition_version: 1\n'
            "  extra: 1\n",
            "baseline_definition",
        ),
    ],
)
def test_a_wrong_shape_is_refused(tmp_path: Path, extra: str, word: str) -> None:
    root = _workspace(tmp_path)
    message = _refused(_search_with(root, extra), root)
    assert word in message
