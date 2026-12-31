"""研究の画面の戦略のページの「同じ発想の作り方」の表（D47 §6.4・表 2、§11.5。D47 実装 PR 4）。

同じ発想の識別子 `idea_id` を持つカード（兄弟のカード。発想役が 1 回の起動で、同じ理由を別の配線で
書いたもの）を並べ、作り方の要点・状態・版 1 の判定・版 1 の結果の向きを出す。**判定には使わない
表示**（D47 §6.4）。

- **置き場所**（§11.5 の PR4-7 = A）: 「戦略」のタブの閉じた折りたたみ（「仮説」の下）。割れたときは
  見出しに「作り方で向きが割れた」を添える。
- **並べる版**（PR4-6 = B）: 各兄弟の版 1（発想役が結果を見る前に書いた作り方どうしを比べる）。
- **向き**（PR4-5 = C）: 研究期間の経路の純損益（費用を引いた損益。結末記録の組ごとの経路の指標
  `NET_RETURN_RATE` の符号）の正負。割れ = 正負か判定の区分のどちらかが兄弟で違う。
- **2 回目の確認ページの決定**（D47 §11.5 の PR4-15〜PR4-17）:
  証拠不足・判定できない・正負が 0・読めない・組で割れた兄弟は割れの比べから外す（PR4-15）。
  向きは両方の組の正負が同じならその正負、違えば「組で割れた」（PR4-16）。終わったのに版 1 の判定が
  無い兄弟は「判定なし」、実行した版が 1 つも無ければ「判定なし（版 1 を実行せずに終わった）」
  （PR4-17。段 1 の棄却と人間の停止は、終わり方の記録を画面が開かないので見分けない。D43 §10）。
- **3 回目の確認ページの決定**（D47 §11.5 の PR4-22〜PR4-27）: 兄弟がすべて終わり、正負でも判定の
  区分でも比べられる兄弟が 2 枚未満なら、見出しに「比べられる作り方が足りない」と添える（PR4-22）。
  片方の組だけ値が無い兄弟は向きなし（PR4-23）。割れの定義の文（`DEFINITION_TEXT`）は発想役の
  指示文にも同じ字句で書く（PR4-24）。審査の後の段の兄弟も「終わった」（PR4-25）。「条件をすべて
  満たした」は満たすと同じ区分（PR4-26）。版 1 に判定が無ければ後の版にあっても「判定なし」
  （PR4-27）。
- **4 回目の確認ページの決定**（D47 §11.5 の PR4-28〜PR4-32）: 比べられる兄弟が足りない発想の書き
  直しは止めない（PR4-28。指示文に何も書かない）。片方の比べだけ足りない発想の見出しには何も添えない
  （PR4-29）。「向きなし」の行に理由を添える（PR4-30）。判定の区分は版 1 の判定のまま比べる
  （PR4-31）。定義の文がずれないことをテストで確かめる（PR4-32）。
- 割れの印は兄弟がすべて終わってから出す（表 2 の I2）。終わっていない兄弟は「まだ」（表 2 の I1）。
  受け取りで 1 枚に減った発想は「作り方 1 つ」と添える。

成績の数値は出さない（判定の名前と正負の言葉だけ）。読むのは、研究の画面が既に読んでいる版の結果
（`experiment_outcome.json`）とカードのファイルだけ。
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey

__all__ = [
    "BELOW",
    "MEETS",
    "DEFINITION_TEXT",
    "SHORT_TEXT",
    "SIBLINGS_TITLE",
    "SPLIT_TEXT",
    "Way",
    "direction_of",
    "fold_html",
    "is_short",
    "is_split",
    "recipe_of",
    "verdict_class",
]

#: 折りたたみの見出しと、割れたときの添え書き（D47 §6.4）。
SIBLINGS_TITLE: Final = "同じ発想の作り方"
SPLIT_TEXT: Final = "作り方で向きが割れた"
#: 比べられる兄弟が足りないときの添え書き（D47 §11.5 の PR4-22）。
SHORT_TEXT: Final = "比べられる作り方が足りない"
#: 割れの定義の文（D47 §11.5 の PR4-24）。発想役の指示文（`.claude/agents/ideator.md`）にも同じ
#: 字句で書き、テストが突き合わせる（PR4-32）。
DEFINITION_TEXT: Final = (
    "兄弟（エージェント入力用ディレクトリの records/ のカードで idea_id が同じカード）の向きは、"
    "各兄弟の版 1 の研究期間の経路の純損益（費用を引いた損益）の正負で見る。両方の組"
    "（標準・候補）の正負が同じならその正負、違えば"
    "「組で割れた」で向きなし。片方の組に値が無い・純損益が 0 の兄弟も向きなし。判定の区分は版 1 の"
    "判定の「満たす」（「条件をすべて満たした」を含む）と「満たさない」。証拠不足・判定できない・"
    "判定なしの兄弟は判定の区分の比べから、向きなしの兄弟は正負の比べから外す。兄弟がすべて終わり、"
    "比べられる兄弟の正負か判定の区分が違えば「作り方で向きが割れた」、正負でも判定の区分でも"
    "比べられる兄弟が 2 枚未満なら「比べられる作り方が足りない」。"
)
LEAD_TEXT: Final = (
    "同じ理由の文で、発想役が同じ起動の中で書いた別の作り方のカード。判定には使わない表示。"
    "並べるのは各カードの版 1 の結果。"
)
FOOT_TEXT: Final = DEFINITION_TEXT
ONE_WAY_TEXT: Final = "作り方 1 つ（ほかの作り方は受け取られなかった）。"
NOT_YET: Final = "まだ"
NO_VERDICT: Final = "判定なし"
NOT_RUN: Final = "判定なし（版 1 を実行せずに終わった）"
NO_DIRECTION: Final = "向きなし"
#: 向きなしの理由（D47 §11.5 の PR4-30）。組で割れたは `GROUPS_SPLIT`。
NO_VALUE: Final = "向きなし（片方の組に値が無い）"
CANDIDATE_NOT_RUN: Final = "向きなし（候補の組を実行していない）"
ZERO: Final = "向きなし（純損益が 0）"
GROUPS_SPLIT: Final = "組で割れた（向きなし）"
PLUS: Final = "プラス"
MINUS: Final = "マイナス"
#: 判定の区分（割れの比べに使う 2 つ。証拠不足・判定できないは比べに入れない）。
MEETS: Final = "meets"
BELOW: Final = "below"
_CLASSES: Final[Mapping[str, str]] = {
    "MEETS_STANDARD": MEETS,
    "MET_IN_MECHANISM_CHECK": MEETS,
    "BELOW_STANDARD": BELOW,
}
_PLACE_TEXT: Final[Mapping[str, str]] = {"queue": "待ち", "taken": "進行中", "done": "終わった"}


@dataclass(frozen=True, slots=True)
class Way:
    """兄弟のカード 1 枚（表の 1 行の材料）。

    `place` はカードの保存先（`queue`・`taken`・`done`）、`ran` は実行した版があるか、`verdict` は
    版 1 の判定（`SearchVerdict` の値）、`signs` は版 1 の組ごとの純損益の正負（1・-1・0、読めな
    ければ `None`。版 1 の結果が無ければ `None`）、`verdict_label` は判定の表示名、`file` は戦略の
    ページ。
    """

    card_id: str
    label: str
    file: str
    place: str | None
    ran: bool
    verdict: str | None
    verdict_label: str | None
    signs: tuple[int | None, ...] | None
    recipe: str
    #: 版 1 が候補の組を実行していないか（標準の組が満たさなかった版。D68 §3.3）。
    candidate_not_run: bool = False


def verdict_class(verdict: str | None) -> str | None:
    """割れの比べに使う判定の区分（満たす・満たさない。ほかは `None`。PR4-15・PR4-26）。"""
    return None if verdict is None else _CLASSES.get(verdict)


def direction_of(way: Way) -> tuple[str, int | None]:
    """向きの言葉と、割れの比べに使う正負（比べに入れなければ `None`。PR4-15・PR4-16・PR4-23・
    PR4-30）。候補の組を実行していない版は、片方の組に値が無い版と同じ「向きなし」。"""
    if way.signs is None:
        return (NOT_YET if way.place != "done" else NO_DIRECTION), None
    signs = set(way.signs)
    if signs == {1}:
        return PLUS, 1
    if signs == {-1}:
        return MINUS, -1
    if {1, -1} <= signs:
        return GROUPS_SPLIT, None
    if way.candidate_not_run:
        return CANDIDATE_NOT_RUN, None
    if None in signs:
        return (NO_DIRECTION if signs == {None} else NO_VALUE), None
    if 0 in signs:
        return ZERO, None
    return NO_DIRECTION, None


def _verdict_text(way: Way) -> str:
    if way.verdict_label is not None:
        return way.verdict_label
    if way.place != "done":
        return NOT_YET
    return NO_VERDICT if way.ran else NOT_RUN


def is_split(ways: Sequence[Way]) -> bool:
    """兄弟がすべて終わり、比べられる兄弟の向きか判定の区分が違うか（表 2 の I2、PR4-5 = C）。"""
    if len(ways) < 2 or any(way.place != "done" for way in ways):
        return False
    classes = {verdict_class(way.verdict) for way in ways} - {None}
    signs = {direction_of(way)[1] for way in ways} - {None}
    return len(classes) > 1 or len(signs) > 1


def is_short(ways: Sequence[Way]) -> bool:
    """兄弟がすべて終わり、正負でも判定の区分でも比べられる兄弟が 2 枚未満か（D47 §11.5 の PR4-22。
    片方の比べだけ足りないときは添えない。PR4-29）。"""
    if not ways or any(way.place != "done" for way in ways):
        return False
    classes = [way for way in ways if verdict_class(way.verdict) is not None]
    signs = [way for way in ways if direction_of(way)[1] is not None]
    return len(classes) < 2 and len(signs) < 2


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def fold_html(ways: Sequence[Way], current: str) -> str:
    """「同じ発想の作り方（n 個）」の閉じた折りたたみ（`current` はこのページのカード）。兄弟が
    無ければ空。"""
    if not ways:
        return ""
    badge = ""
    if is_split(ways):
        badge = f" <span class='badge warn split-ways'>{_esc(SPLIT_TEXT)}</span>"
    elif is_short(ways):
        badge = f" <span class='badge none short-ways'>{_esc(SHORT_TEXT)}</span>"
    rows: list[str] = []
    for way in ways:
        here = way.card_id == current
        name = (
            f"{_esc(way.label)} <span class='muted'>（このページ）</span>"
            if here
            else f"<a href='{_esc(way.file)}'>{_esc(way.label)}</a>"
        )
        rows.append(
            f"<tr{' class=here' if here else ''}><td>{name}</td><td>{_esc(way.recipe)}</td>"
            f"<td>{_esc(_PLACE_TEXT.get(way.place or '', NOT_YET))}</td>"
            f"<td>{_esc(_verdict_text(way))}</td><td>{_esc(direction_of(way)[0])}</td></tr>"
        )
    one = f"<p class='muted'>{_esc(ONE_WAY_TEXT)}</p>" if len(ways) == 1 else ""
    return (
        f"<details class='sec fold siblings'><summary>{_esc(SIBLINGS_TITLE)}（{len(ways)} 個）"
        f"{badge}</summary><div class='body'><p class='muted'>{_esc(LEAD_TEXT)}</p>{one}"
        "<div class='table-wrap'><table><thead><tr><th>作り方（戦略のページへ）</th>"
        "<th>作り方の要点</th><th>状態</th><th>判定（版 1）</th><th>向き（版 1）</th></tr>"
        f"</thead><tbody>{''.join(rows)}</tbody></table></div>"
        f"<p class='muted'>{_esc(FOOT_TEXT)}</p></div></details>"
    )


def recipe_of(strategy: Mapping[str, Any]) -> str:
    """作り方の要点（D47 §11.5 の PR4-13）: 戦略の部品の名前（カタログの短い名前）を宣言の順に
    重ねずに「・」でつないだ文（仮置き PR4-P12）。カタログに名前の無い部品は部品の識別子のまま。"""
    names: list[str] = []
    for component in strategy.get("components") or ():
        if not isinstance(component, Mapping):
            continue
        name, version = component.get("component"), component.get("component_version")
        if not isinstance(name, str) or not isinstance(version, int) or isinstance(version, bool):
            continue
        try:
            registration = INITIAL_CATALOG.get(ContractKey(name, version))
        except KernelValueError:
            registration = None
        description = None if registration is None else registration.contract.description
        label = name if description is None else description.name
        if label not in names:
            names.append(label)
    return "・".join(names)
