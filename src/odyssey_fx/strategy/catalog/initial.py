"""部品テーブル（段階2の初版 D05 §4.3、Q8 決定。段階3 の部品を D05 §4.5〜§4.10・§9.2 で追加）。

**段階2の5部品**は、検証戦略 A（1時間足の高値突破 → 後続確認なしの成行 → 初期損切り＋
固定リスクリワード比の利確）に必要な最小集合を、**役割ごとに1部品**で揃えたものである。
高値と安値の抽出は1部品にまとめ、使用箇所を2つ置く。

| 部品 | 役割 |
|---|---|
| `extreme_price` | 窓内の高値の最大・安値の最小 |
| `breakout_trigger` | 水準突破の検出（取引機会） |
| `market_order_intent` | 成行の注文意図 |
| `level_stop_loss` | 価格水準型の初期損切り |
| `fixed_rr_take_profit` | 固定リスクリワード比の利確 |

**段階3 で足した登録**（D05 §4.5〜§4.10・§9.2）。部品（実装）は Q12 の決定どおりの件数で、
v2 は同じ実装を別の読み取り条件・起動条件で登録した契約の版である（D05 §9.2）。段階2 の
v1 は検証戦略 A のために残す。

| 部品 | 版 | 役割 |
|---|---|---|
| `ema` | v1・v2 | 指数移動平均（v2 は日足を1本ぶん待つ） |
| `atr` | v1 | 真の値幅の平均 |
| `price_compare` | v1・v2 | 価格比較（v2 は両入力を1本ぶん待つ） |
| `all_conditions` / `any_condition` | v1 | 論理積・論理和 |
| `condition_transition` | v1 | 遷移検出 |
| `permission_from_condition` | v1・v2 | 条件から取引許可（v2 は買いの条件を1本ぶん待つ） |
| `constant_condition` | v1 | 固定値の条件 |
| `condition_filter` | v1 | 条件の成立による後続確認 |
| `trailing_stop` | v1 | 追従する損切り水準の更新 |
| `breakout_trigger` | v2 | 水準突破の検出（水準を1本ぶん待つ） |
| `market_order_intent` / `level_stop_loss` | v2 | 確認結果の配送で起動する版 |

段階3 の部品を載せたのは、コンパイラが後続確認・待機・遡りなどの能力検査を外し、段階3 の
新しい検査（D05 §5.6 の検査 a〜h）を備えた変更と同時である（部品が先に載ると、検査の無い
まま宣言が通る）。**それらを実行時に動かす仕組みはランタイム側の後続の変更で入る**
（D05 §6.7〜§6.12・§7.6・§7.7）。

**D36 で足した登録**（D36 §4。契約の正本は D36 §4 の各節）。

| 部品 | 版 | 役割 |
|---|---|---|
| `buffered_level` | v1 | 価格の水準を値幅（ATR）の何倍かだけ下（上）にずらす（ATR バッファ） |
| `trailing_stop_with_exit` | v1 | 条件が崩れたら成行で手仕舞い、成り立つ間は損切りを追従 |
| `swing_points` | v1 | 覚えた直近の確定した山と谷（状態を持つ。ADR-0049） |
| `dow_trend` | v1 | 上昇（下降）と、守っている押し安値を終値で割っていないか（状態を持つ） |
| `fib_retracement` | v1 | 覚えた直近の波を比率で戻した 2 本の線と押しの最安値（状態を持つ） |

**D45 で足した登録**（D45 §5.1.1。2026-12-17 の人間の決定「部品に「両方の向き」の版を足す」。
契約の正本は D45 §5.1.1）。買いと売りの両方の向きを 1 本の戦略の宣言で扱うための版で、今ある
版（v1・v2）は変えない。どれも計算が今ある版と違うので、実装の識別子を分けた。高値の最大と
安値の最小を同時に出す版は、窓の本数を 1 つにするために足した（人間の決定 A1-1）。

| 部品 | 版 | 役割 |
|---|---|---|
| `extreme_price` | v2 | 窓の高値の最大と安値の最小を同時に出す（窓の本数は 1 つ） |
| `breakout_trigger` | v3 | 上の水準を上抜けたら買い、下の水準を下抜けたら売り（再武装は向きごと） |
| `level_stop_loss` | v3 | 取引機会の向きで、買い用と売り用の水準の片方を初期の損切りにする |
| `trailing_stop` | v2 | 建玉の向きで、買い用と売り用の候補の片方に損切りを追従させる |

**D49 の速い道で足した登録**（契約の正本は仕様票 `docs/components/<部品の名前>_v<版>.md`）。

| 部品 | 版 | 役割 |
|---|---|---|
| `sma` | v1 | 単純移動平均（窓の価格を同じ重みで数える） |
| `bollinger_bands` | v1 | ボリンジャーバンド（単純移動平均と、標準偏差の何倍か離した上下の線） |
| `rsi` | v1 | RSI（値上がりと値下がりの勢いの比を 0〜100 で出す） |
| `threshold_compare` | v1 | 値としきい値の比較（RSI のような 0〜100 の値を、決まった数と比べる） |

**いずれの部品も NumPy を使わない**（D05 §4.1・§4.5 の末尾）。
"""

from __future__ import annotations

from typing import Final

from odyssey_fx.strategy.catalog.conditions import compare, dow, logic, threshold, transition
from odyssey_fx.strategy.catalog.exits import (
    fixed_rr,
    trailing_exit,
    trailing_stop,
    trailing_stop_both,
)
from odyssey_fx.strategy.catalog.features import (
    atr,
    bollinger_bands,
    buffered_level,
    ema,
    extreme,
    extreme_both,
    fib,
    rsi,
    sma,
    swing,
)
from odyssey_fx.strategy.catalog.filters import condition_filter
from odyssey_fx.strategy.catalog.orders import market
from odyssey_fx.strategy.catalog.permissions import from_condition
from odyssey_fx.strategy.catalog.protection import level_stop, level_stop_both
from odyssey_fx.strategy.catalog.registry import ComponentRegistry, build_registry
from odyssey_fx.strategy.catalog.triggers import breakout, breakout_both

__all__ = ["INITIAL_CATALOG"]

#: 部品テーブル（段階2 の5部品 D05 §4.3、段階3 の登録 D05 §4.5〜§4.10・§9.2、D36 の部品 D36 §4、
#: D45 の両方の向きの版 D45 §5.1.1、D49 の速い道の部品 `docs/components/`）。
INITIAL_CATALOG: Final[ComponentRegistry] = build_registry(
    (
        # 段階2 の5部品（D05 §4.3）
        extreme.REGISTRATION,
        breakout.REGISTRATION,
        market.REGISTRATION,
        level_stop.REGISTRATION,
        fixed_rr.REGISTRATION,
        # 段階3 の部品（D05 §4.5〜§4.10）
        ema.REGISTRATION,
        atr.REGISTRATION,
        compare.REGISTRATION,
        logic.ALL_REGISTRATION,
        logic.ANY_REGISTRATION,
        transition.REGISTRATION,
        from_condition.REGISTRATION,
        from_condition.CONSTANT_REGISTRATION,
        condition_filter.REGISTRATION,
        trailing_stop.REGISTRATION,
        # 段階3 の v2 契約（D05 §9.2）
        ema.REGISTRATION_V2,
        compare.REGISTRATION_V2,
        from_condition.REGISTRATION_V2,
        breakout.REGISTRATION_V2,
        market.REGISTRATION_V2,
        level_stop.REGISTRATION_V2,
        # D36 の部品（D36 §4.7・§4.8。実装 PR 3）
        buffered_level.REGISTRATION,
        trailing_exit.REGISTRATION,
        # D36 の部品（D36 §4.4。実装 PR 1）
        swing.REGISTRATION,
        # D36 の部品（D36 §4.5・§4.6。実装 PR 2）
        dow.REGISTRATION,
        fib.REGISTRATION,
        # D45 の両方の向きの版（D45 §5.1.1。実装 A-1）
        extreme_both.REGISTRATION_V2,
        breakout_both.REGISTRATION_V3,
        level_stop_both.REGISTRATION_V3,
        trailing_stop_both.REGISTRATION_V2,
        # D49 の速い道の部品（契約の正本は `docs/components/` の仕様票）
        sma.REGISTRATION,
        bollinger_bands.REGISTRATION,
        rsi.REGISTRATION,
        threshold.REGISTRATION,
    )
)
