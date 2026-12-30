"""生成のツールが研究ポリシー第 7 版の幅の表の版を写す（D50 の実装 PR 3 の確認ページの答え
問い 1 = B・軽い確認 問い 5）。

通貨の幅が幅の表の版（`spread_table`）なら、実験設定の最上位の `spread_table` に写し、費用の欄には
固定の幅を書かない。固定の幅の版は今までと同じ形。研究ポリシーの本文はテストのための人工の mapping
（`_comparison_values` が読む欄だけ。表の版の識別子は人工の値）。
"""

from __future__ import annotations

from typing import Any, cast

from tools.ops.hypothesis_cards.generate import PolicyChoice, _comparison_values


def _raw(costs: dict[str, Any]) -> dict[str, Any]:
    return {
        "evaluation_standard": {
            "basis": {
                "symbols": {"USDJPY": {"standard": "s" * 64, "candidate": "c" * 64}},
                "conversion_snapshots": {"standard": "x" * 64, "candidate": "y" * 64},
            },
            "comparison_basis": {
                "symbols": {"USDJPY": costs},
                "account": {"currency": "JPY", "initial_balance": "1000000"},
                "risk_policy": {"trial_risk_rate": "0.02", "account_risk_cap": "0.20"},
                "entry_delay_bars": 0,
                "commission_per_unit": "0",
                "conversion_policy": {"pivot_currency": "USD", "max_observation_skew": "PT15M"},
            },
        }
    }


def _choice(costs: dict[str, Any]) -> PolicyChoice:
    return PolicyChoice(version=7, path="p.yaml", raw=_raw(costs), policy=cast(Any, None))


_COMMON = {"entry_slippage": "0.01", "close_slippage": "0.01", "adverse_fill_limit": "0.05"}


def test_a_table_policy_writes_the_table_at_the_top_and_no_fixed_spread() -> None:
    table = {"version_id": "1" * 64, "research_part_digest": "2" * 64}
    values = _comparison_values(_choice({**_COMMON, "spread_table": table}), "USDJPY")
    assert values["spread_table"] == table
    assert "spread_offset" not in values["cost_model"]
    assert values["cost_model"] == {
        "commission_per_unit": "0",
        "entry_slippage": "0.01",
        "close_slippage": "0.01",
    }


def test_a_fixed_spread_policy_keeps_the_old_shape() -> None:
    values = _comparison_values(_choice({**_COMMON, "spread_offset": "0.02"}), "USDJPY")
    assert values["spread_table"] is None
    assert list(values["cost_model"]) == [
        "commission_per_unit",
        "entry_slippage",
        "close_slippage",
        "spread_offset",
    ]
