"""取り込みの規則（`configs/swap/oanda_tokyo_v1.yaml`）の読込（D29 §3.8.3、仮置き 34【決定】）。

本体は封印の部分の取り込みの PR（PR 2b-1。D29 §3.9.4）で `odyssey_fx.app.config.swap_rules` へ
移した（封印の部分の取り込みの入口が同じ規則を読むため。設定の読込は `app.config` に置く）。ここは
ツールの中の import の名前を保つための置き換えだけである。
"""

from __future__ import annotations

from odyssey_fx.app.config.swap_rules import (
    RULES_SCHEMA_VERSION,
    Band,
    Rules,
    RulesError,
    load_rules,
)

__all__ = ["RULES_SCHEMA_VERSION", "Band", "Rules", "RulesError", "load_rules"]
