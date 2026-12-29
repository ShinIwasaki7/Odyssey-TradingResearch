"""生成のツールが研究ポリシー第 6 版の比較の前提を写す（D34 §10、§12 の PV6-15、仮置き 15。
実装 PR 6-1）。

- 登録簿の用途 `STANDARD` の最大の版が第 6 版の形（比較の前提に `swap` を持つ）なら、実験設定に
  `swap_table: {version_id, research_part_digest}` を `snapshots`（と `conversion_snapshots`）の
  後に書き、手数料は比較の前提の 0 を写す。生成物は照合 C1〜C8 を通る。
- 最大の版が第 5 版なら、生成物は 6-1 の前の main（4073d37）のツールと同じバイト列（生成の印の行を
  除く）。固定値は 4073d37 の木で同じ作業場とカードから記録した。

第 6 版はテスト用（作業場の中だけ。本物の第 5 版の本文から版の番号・手数料・`swap` だけを変えた
もの。値の版の識別子は人工の値）。snapshot も値の版も成績も読まない。
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.config.experiment_v2 import load_experiment_v2
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.app.config.research_policy import research_policy_registry_path
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.marketdata.domain.swap_table import SwapTableRef
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.evaluation.research_policies import append_registry_entry
from tests.fixtures.hypothesis_cards import card_bytes, card_data, workspace
from tools.ops.hypothesis_cards.generate import generate
from tools.ops.hypothesis_cards.repo import DirView

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

#: 生成物の本文（生成の印の行を除く）の SHA-256。4073d37 のツールで記録した（モジュールの説明）。
V5_BODIES: Final = {
    "configs/experiments/c_h20261120_dual_ema_gbpusd.yaml": (
        "1cdb9e50ef912ca51a6327d11e362e9ab267396cde20436751958597d578cc69"
    ),
    "configs/strategies/c_h20261120_dual_ema_gbpusd_v1.yaml": (
        "482b94e96493b1ce53edddc65329fdc21cc0006f6090815cf96f4a895ab3f458"
    ),
    "configs/experiments/c_h20261120_dual_ema_usdjpy.yaml": (
        "65926bd4ba89ed040041db17a5324bf54fabc82f80b0d760c231e9113d75fa3d"
    ),
    "configs/strategies/c_h20261120_dual_ema_usdjpy_v1.yaml": (
        "9b03080919ccccdd206b27783634f480b9e7eb08b1d15ffe5aea7316d4585975"
    ),
}
#: テスト用の第 6 版の値の版の参照（人工の値）。
SWAP_REF: Final = SwapTableRef(version_id="5" * 64, research_part_digest="6" * 64)
_POLICY_V5: Final = "configs/policies/research/research_policy_v5.yaml"
_POLICY_V6: Final = "configs/policies/research/research_policy_v6.yaml"


def _registry_up_to_5(root: Path) -> None:
    """作業場の登録簿を版 5 までにする（第 6 版の登録の後もこのテストの前提を保つ）。"""
    registry = research_policy_registry_path(root)
    lines = registry.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [
        line
        for line in lines
        if not (line.lstrip().startswith("- {id: research_policy, version: ") and _over_5(line))
    ]
    registry.write_text("".join(kept), encoding="utf-8")


def _over_5(line: str) -> bool:
    version = line.split("version: ", 1)[1].split(",", 1)[0]
    return int(version) > 5


def _install_test_v6(root: Path) -> None:
    """テスト用の第 6 版（本物の第 5 版の本文の版の番号・手数料・`swap` だけを変えたもの）。"""
    text = (root / _POLICY_V5).read_text(encoding="utf-8")
    replacements = (
        ("\nversion: 5\n", "\nversion: 6\n"),
        ('    commission_per_unit: "0.001"\n', '    commission_per_unit: "0"\n'),
        (
            "\n  split:\n",
            "\n    swap:\n"
            f'      version_id: "{SWAP_REF.version_id}"\n'
            f'      research_part_digest: "{SWAP_REF.research_part_digest}"\n'
            '      early_period_method: "R"\n'
            "  split:\n",
        ),
    )
    for old, new in replacements:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (root / _POLICY_V6).write_text("# テスト用。研究ポリシーではない。\n" + text, encoding="utf-8")
    append_registry_entry(root, "research_policy", 6)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    built = workspace(tmp_path)
    _registry_up_to_5(built)
    return built


def _body(raw: bytes) -> bytes:
    return raw.split(b"\n", 1)[1]


@pytest.mark.parametrize("symbol", ["GBPUSD", "USDJPY"])
def test_pv6_15_under_v5_the_generated_bytes_are_unchanged(root: Path, symbol: str) -> None:
    # 4073d37 の木には比較の基準の定義が無かった。生成の時点の基準の定義の版の項目
    # `baseline_definition`（D45 §5.2、実装 A-3b）は定義があるときだけ足され、ほかのバイト列を
    # 変えない（`test_hypothesis_cards_generate.py` が確かめる）ので、ここでは定義を除いて比べる。
    shutil.rmtree(root / "configs/baselines")
    prereg = generate(DirView(root), card=card_bytes(card_data(symbol=symbol)), version=1)
    observed = {path: hashlib.sha256(_body(raw)).hexdigest() for path, raw in prereg.files.items()}
    assert observed == {path: V5_BODIES[path] for path in observed}
    assert b"swap_table" not in prereg.files[prereg.experiment_path]


@pytest.mark.parametrize("symbol", ["GBPUSD", "USDJPY"])
def test_pv6_15_under_v6_the_swap_table_and_zero_commission_are_copied(
    root: Path, symbol: str
) -> None:
    raw = card_bytes(card_data(symbol=symbol))
    v5 = generate(DirView(root), card=raw, version=1)
    _install_test_v6(root)
    v6 = generate(DirView(root), card=raw, version=1)
    for path, body in v6.files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    payload = load_yaml_mapping(root / v6.experiment_path)
    assert payload["research_policy"]["version"] == 6
    assert payload["swap_table"] == {
        "version_id": SWAP_REF.version_id,
        "research_part_digest": SWAP_REF.research_part_digest,
    }
    assert payload["cost_model"]["commission_per_unit"] == "0"
    keys = list(payload)
    previous = "conversion_snapshots" if "conversion_snapshots" in payload else "snapshots"
    assert keys.index("swap_table") == keys.index(previous) + 1
    # 第 5 版の生成物との違いは、版の番号・手数料・`swap_table` の行だけ（戦略の宣言は同じ）。
    assert _body(v6.files[v6.strategy_path]) == _body(v5.files[v5.strategy_path])
    added = set(_body(v6.files[v6.experiment_path]).decode().splitlines()) - set(
        _body(v5.files[v5.experiment_path]).decode().splitlines()
    )
    assert all(
        "version: 6" in line
        or "commission_per_unit" in line
        or "swap_table" in line
        or SWAP_REF.version_id in line
        or SWAP_REF.research_part_digest in line
        for line in added
    ), added
    loaded = load_experiment_v2(
        root / v6.experiment_path,
        repo_root=root,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    assert loaded.body.swap_table_ref == SWAP_REF
    assert loaded.body.cost_model.swap_modeled is True
