"""取り出しのときの場所の振り分けの判定（D40 §3.1。H1 (a) の決まり R1「AWS を先に、溢れたら
Mac」）。

入力の値 → 場所と理由だけを返す純粋な関数。AWS・ファイル・時計に触らない。成績・カードの中身・
通貨の組は入力に無い（D40 §1.2「成績で場所を選ばない」）。

- 判定の表の正本は D40 §3.1.3。行 1〜8 は `place: auto`、行 10・11 は `place: mac`・`place: aws`。
  行 9（設定の形が違う）は設定を読む所（`compute.py` の `parse_compute`）のツールの失敗で、ここには
  来ない。
- 判定の順（D40 §3.1.3）: (1) 設定の形 → (2) 届くか（`auto` のときだけ。H16 (a)）→ (3) 口ごとの
  上限 → (4) 場所の判定。(1) と (3) は呼び手の仕事で、この関数は (2) と (4) を受け持つ。
- `place: mac`・`place: aws` のときの「起動待ちまでの段にカードがあれば取り出さない」は、いまどおり
  場所を問わず 1 枚ずつで、呼び手（`runner.py` の `_intake`）が先に確かめる。場所ごとに数える入口
  （D40 §3.1.2 の d・e）を使うのは `auto` のときだけ（H13 (a)）。

Voyager Research Engine は `place: auto` のときだけ、取り出し（`runner.py` の `_intake`）からこの
判定を呼ぶ（D40 の実装 PR 3）。入力は `_placement_inputs` が既存の式で作る。`mac`・`aws` のときは
呼ばない（いまの動きのまま。D40 §3.1.3 の行 10・11）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "REASON_AWS_FREE",
    "REASON_AWS_LANE_BUSY",
    "REASON_BUDGET_ROOM",
    "REASON_BUDGET_STOP",
    "REASON_FIXED",
    "REASON_MACHINES",
    "REASON_MAC_FULL",
    "REASON_MAC_LANE_BUSY",
    "REASON_UNREACHABLE",
    "REASONS",
    "RULES",
    "RULE_AWS_FIRST",
    "Placement",
    "PlacementInputs",
    "aws_has_room",
    "decide_place",
]

#: 振り分けの決まりの名前（D40 §3.1.1 の R1。H1 (a)）。いまはこの 1 つだけ。
RULE_AWS_FIRST: Final = "aws_first"
RULES: Final = (RULE_AWS_FIRST,)

# 理由の記録（D40 §3.1.3 の表の右端）。
REASON_AWS_FREE: Final = "aws_free"
REASON_BUDGET_ROOM: Final = "budget_room"
REASON_BUDGET_STOP: Final = "budget_stop"
REASON_MACHINES: Final = "machines"
REASON_AWS_LANE_BUSY: Final = "aws_lane_busy"
REASON_MAC_FULL: Final = "mac_full"
REASON_MAC_LANE_BUSY: Final = "mac_lane_busy"
REASON_UNREACHABLE: Final = "unreachable"
REASON_FIXED: Final = "fixed"
REASONS: Final = (
    REASON_AWS_FREE,
    REASON_BUDGET_ROOM,
    REASON_BUDGET_STOP,
    REASON_MACHINES,
    REASON_AWS_LANE_BUSY,
    REASON_MAC_FULL,
    REASON_MAC_LANE_BUSY,
    REASON_UNREACHABLE,
    REASON_FIXED,
)

_MAC: Final = "mac"
_AWS: Final = "aws"
_AUTO: Final = "auto"


@dataclass(frozen=True, slots=True)
class PlacementInputs:
    """判定の入力（D40 §3.1.2 の a〜g。h（設定の形）は読めた時点で満たしている）。

    値はすべて Voyager Research Engine の状態と設定から呼び手が作る。成績は入れない。
    """

    #: a. 予算の止まり（`CLOUD_BUDGET`）が開いているか。
    budget_stop: bool
    #: b. 今月の数え（使った分 ＋ 実行中の仕事の残りの予約 ＋ 保存先の月の見込み。ドル）。
    month_spend_usd: float
    #: b. 探索 1 本（試行 6）の枠の見込み（ドル。H3 (a)）。
    estimate_usd: float
    #: b. 月の上限（`aws.monthly_budget_usd`）。
    monthly_budget_usd: float
    #: c. AWS で進行中（C1〜C13）のカードの枚数（H2 (a)）。
    aws_cards: int
    #: c. 台数の上限（`aws.max_machines`）。
    max_machines: int
    #: d. AWS のカードが起動待ちまでの段（C1〜C3）にいるか。
    aws_lane_busy: bool
    #: e. Mac のカードが起動待ちまでの段（C1〜C3）にいるか。
    mac_lane_busy: bool
    #: f. Mac の使っている重い処理の枠の数。
    mac_used_slots: int
    #: f. Mac の重い処理の枠の上限（`resources.MAX_SLOTS`）。
    mac_max_slots: int
    #: g. この 1 歩で研究の保存先に届いたか（H5 (a)。`auto` のときだけ見る。H16 (a)）。
    reachable: bool

    def __post_init__(self) -> None:
        for name in ("month_spend_usd", "estimate_usd", "monthly_budget_usd"):
            value = getattr(self, name)
            if value != value or value < 0:
                raise ValueError(f"{name} は 0 以上の数: {value!r}")
        for name in ("aws_cards", "mac_used_slots"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} は 0 以上: {getattr(self, name)!r}")
        for name in ("max_machines", "mac_max_slots"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} は 1 以上: {getattr(self, name)!r}")


@dataclass(frozen=True, slots=True)
class Placement:
    """判定の結果。`place` が `None` なら、この 1 歩では取り出さない。"""

    place: str | None
    reason: str
    #: 使った振り分けの決まりの名前（`mac`・`aws` の固定では `None`）。
    rule: str | None


def _budget_room(inputs: PlacementInputs) -> bool:
    """予算の空き: 今月の数え ＋ 見込み ≤ 上限（H3 (a)。上限ちょうどは空きあり）。"""
    return inputs.month_spend_usd + inputs.estimate_usd <= inputs.monthly_budget_usd


def aws_has_room(inputs: PlacementInputs) -> bool:
    """「AWS に空きがある」= 止まりが開いていない かつ 予算に空き かつ 台数に空き（D40 §3.1.2）。"""
    return (
        not inputs.budget_stop and _budget_room(inputs) and inputs.aws_cards < inputs.max_machines
    )


def _aws_full_reason(inputs: PlacementInputs) -> str:
    """AWS に空きが無い理由（a → b → c の順に、最初に当たったもの）。"""
    if inputs.budget_stop:
        return REASON_BUDGET_STOP
    if not _budget_room(inputs):
        return REASON_BUDGET_ROOM
    return REASON_MACHINES


def _mac_has_slot(inputs: PlacementInputs) -> bool:
    return inputs.mac_max_slots - inputs.mac_used_slots >= 1


def _aws_first(inputs: PlacementInputs) -> Placement:
    """R1（D40 §3.1.3 の行 1〜8）。"""
    if not inputs.reachable:
        return Placement(None, REASON_UNREACHABLE, RULE_AWS_FIRST)
    if aws_has_room(inputs):
        if inputs.aws_lane_busy:
            # AWS が使えるのに Mac に回すと R2 と同じになるので待つ（行 5）。
            return Placement(None, REASON_AWS_LANE_BUSY, RULE_AWS_FIRST)
        return Placement(_AWS, REASON_AWS_FREE, RULE_AWS_FIRST)
    if inputs.mac_lane_busy:
        return Placement(None, REASON_MAC_LANE_BUSY, RULE_AWS_FIRST)
    if not _mac_has_slot(inputs):
        return Placement(None, REASON_MAC_FULL, RULE_AWS_FIRST)
    return Placement(_MAC, _aws_full_reason(inputs), RULE_AWS_FIRST)


def decide_place(place: str, rule: str | None, inputs: PlacementInputs) -> Placement:
    """設定の `place`（と `auto` のときの決まり）と入力から、取り出すカードの場所を決める。

    - `auto`: 決まり `rule` で判定する（いまは `aws_first` だけ）。
    - `mac`: Mac に固定（いまのまま。Mac の枠の空きが要る。届くかは見ない）。
    - `aws`: AWS に固定（いまのまま。届くかは見ない）。予算の止まりの間は取り出さない（行 11）。

    知らない `place`・`rule` は `ValueError`（設定を読む所で既に断っているので、ここに来るのは
    呼び手の誤り）。
    """
    if place == _AUTO:
        if rule == RULE_AWS_FIRST:
            return _aws_first(inputs)
        raise ValueError(f"振り分けの決まりは {RULES} のどれか: {rule!r}")
    if place == _MAC:
        if not _mac_has_slot(inputs):
            return Placement(None, REASON_MAC_FULL, None)
        return Placement(_MAC, REASON_FIXED, None)
    if place == _AWS:
        if inputs.budget_stop:
            return Placement(None, REASON_BUDGET_STOP, None)
        return Placement(_AWS, REASON_FIXED, None)
    raise ValueError(f"place は mac・aws・auto のどれか: {place!r}")
