"""提示価格の幅（D06 §7.2）。

段階2の受入れデータは bid のみなので、ask は `SpreadModel` から導く。**spread を価格にも
費用にも重複して加算しない**ため、価格を作る経路はここ（と `domain.policies` の
`FixedSpread.ask_from_bid`）だけにする。金額としての記録は `CostKind.SPREAD_IN_PRICE` の
参考値で行い、残高からは控除しない。

**時刻で変わる幅**（D50 第4.3節。実装 PR 3）: 幅の表を使う run では、幅は「その場面で bid を
取った足（または約定の分）が入っているマス」で決まる。`RunSpread` は時刻からその時刻のマスの
固定の幅（`FixedSpread`）を作り、エンジンはそれを今までの関数に渡す。固定の幅の run では、
`RunSpread` は費用モデルの幅と費用モデルそのものを**同じ物のまま**返す（結果・記録・識別子を
1 バイトも変えない。D50 第11.1節の (1) の 14）。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.backtest.domain.policies import CostModel, FixedSpread, SpreadModel, TimeTableSpread
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import Price, PriceOffset
from odyssey_fx.common.time import UtcTime
from odyssey_fx.common.trading_slot import SLOT_LENGTH
from odyssey_fx.marketdata.domain.spread_table import SpreadTable

__all__ = ["RunSpread", "ask", "bid", "quote_for_side", "slot_block_of", "uses_spread"]

_SLOT_SECONDS = int(SLOT_LENGTH.total_seconds())
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def slot_block_of(moment: UtcTime) -> int:
    """時刻を含む UTC の 15 分の区切りの番号（エポックからの数）。

    ニューヨークの時差は時間の単位なので、同じ区切りの分はどれも同じマスに入る（D50 第4.2節
    【導出】）。マスの引き直しを区切りごとに 1 回にするための鍵。
    """
    seconds = int((moment.value - _EPOCH).total_seconds())
    return seconds // _SLOT_SECONDS


@dataclass(slots=True)
class RunSpread:
    """run の幅を時刻で引く（D50 第4.3節）。

    - 固定の幅の費用モデル: `at` は費用モデルの `FixedSpread` を、`cost_at` は費用モデルそのものを
      返す（時刻を見ない）。
    - 幅の表の費用モデル（`TimeTableSpread`）: 渡された表の、執行の通貨のマスの値を固定の幅にして
      返す。マスが無ければ組み立ての誤り（固定の幅に落とさない。値は実行前の能力検査 (4) で
      確かめ済み）。値はエラーの文に書かない（決定 P9）。
    """

    cost_model: CostModel
    table: SpreadTable | None = None
    symbol: str = ""
    _cells: dict[int, CostModel] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        model = self.cost_model.spread_model
        if isinstance(model, TimeTableSpread):
            if self.table is None or self.table.ref != model.ref:
                raise KernelValueError(
                    "a time-table spread needs the table of the version it refers to (D50 §6.1)"
                )
            if not self.symbol:
                raise KernelValueError("a time-table spread needs the traded symbol")
        elif self.table is not None:
            raise KernelValueError("a spread table was supplied to a fixed-spread cost model")

    @property
    def uses_table(self) -> bool:
        """幅の表を使う run か。"""
        return self.table is not None

    def cost_at(self, moment: UtcTime) -> CostModel:
        """その時刻のマスの幅にした費用モデル（固定の幅なら費用モデルそのもの）。"""
        table = self.table
        if table is None:
            return self.cost_model
        block = slot_block_of(moment)
        cached = self._cells.get(block)
        if cached is not None:
            return cached
        cell = table.cell_at(self.symbol, moment)
        if cell is None:
            raise KernelValueError(
                f"the spread table {table.ref.version_id} has no cell for {self.symbol} at"
                f" {moment} (D50 §4.3; the capability check (4) should have stopped the run)"
            )
        resolved = replace(
            self.cost_model, spread_model=FixedSpread(offset=PriceOffset(Decimal(cell.value)))
        )
        self._cells[block] = resolved
        return resolved

    def at(self, moment: UtcTime) -> FixedSpread:
        """その時刻のマスの幅（固定の幅なら費用モデルの幅）。"""
        return self.cost_at(moment).fixed_spread()


def bid(observed_bid: Price) -> Price:
    """bid 系列の値をそのまま bid として読む。"""
    if not isinstance(observed_bid, Price):
        raise KernelValueError("bid requires a Price")
    return observed_bid


def ask(observed_bid: Price, model: SpreadModel) -> Price:
    """bid から ask を導く（D06 §7.2）。"""
    return model.ask_from_bid(observed_bid)


def uses_spread(side: OrderSide) -> bool:
    """その売買方向が ask を使うか（買いだけ真）。

    bid のみの系列では、**買い側の約定にだけ**提示価格の幅が費用として立つ
    （D06 §7.6・T01 §9.3）。
    """
    if not isinstance(side, OrderSide):
        raise KernelValueError("uses_spread requires an OrderSide")
    return side is OrderSide.BUY


def quote_for_side(observed_bid: Price, side: OrderSide, model: SpreadModel) -> Price:
    """売買方向に対応する提示価格（買いは ask、売りは bid。上位設計書 §4.7.11）。"""
    return ask(observed_bid, model) if uses_spread(side) else bid(observed_bid)
