"""発想の種類ごとの数と直近の並び・捨てたカードの理由・書けない種類の記録（D47 実装 PR 3）。

- **種類ごとの数**（D47 §5.3、決定 D47-5・D47-P5・D47-P11）: `origin/main` の AI の口のカード
  （仮説カードキュー・取り出し済み・終わりのすべて）のうち、種類の札（`idea_kind`）を持つもの
  （書式の版 3）だけを数える。人間の口のカードは数えない。兄弟のカード（同じ発想の識別子 `idea_id`
  を持つもの）は発想ごとに 1 つと数える。種類の札の無い古いカード（版 1・2）と、読めないカードは
  飛ばす。数は毎回 main のカードのファイルから作り直し、Voyager Research Engine の状態に持たない
  （§5.3 の 4）。
- **直近の並び**（§5.3 の 2）: 発想を、カードのファイルが main の first-parent の履歴に初めて現れた
  コミットの時刻（同じなら識別子の辞書順）で並べ、新しい方から `RECENT_LIMIT` 個を古い順に出す。
  兄弟の発想の位置はその中でいちばん早いカード。時刻を読めなければ並びは出さない（数は出す）。
- **出す所**（§5.3 の 3）: 発想役の起動の文（`kinds_prompt`）と週の要約（`texts.weekly_body`）。
  どちらも件数と種類の名前だけで、成績を含まない。**種類の札でカードを捨てない・止めない**（決定
  D47-5）。
- **捨てた理由**（D47 §9 の週の要約の行、§11.1 の 4）: 発想役のカードの受け取りで捨てた理由の
  識別子（`DISCARD_REASONS`）。止まりの理由ではない（止まりは増やさない）。
- **兄弟の決まり**（D47 §6.2・§6.3・表 2、決定 D47-6・D47-P6・D47-P9、D47 §11.5 の決定。D47
  実装 PR 4）: 発想役は同じ発想の別の作り方（兄弟のカード）に、起動の中だけの組の名前
  （`GROUP_FIELD`）を書く。Voyager Research Engine は受け取りで、空き → 今の検査 1〜6 → 兄弟の
  決まりの順に当てる（`plan_siblings`）。組の枚数は発想役が書いた枚数で見る。兄弟は同じ通貨・
  同じ種類の札・同じ理由の文を持ち、兄弟どうしの配線（重なりの検査と同じ要約の値）が違う（PR4-3 =
  B）。決まりに外れた組は組のカードを全部捨てる（理由 `DISCARD_SIBLING_RULE`。PR4-4 = A）。
  検査で減って 1 枚になった組は「作り方 1 つ」として受け取る。組の名前は検査の前に外し
  （`strip_group`）、受け取った組には発想の識別子 `ideator-<起動の時刻を英小文字に>-<組の名前>` を
  付ける（`idea_id_of`・`with_idea_id`。PR4-2 = A）。
- **書けない種類**（D47 §5.4、決定 D47-P10、§11.1 の 6）: 発想役は `out/unwritable_kinds.yaml` に
  「種類」と「足りない部品（普通のトレードの言葉。数字なし）」を書ける。Voyager Research Engine は
  形を検査し、起動ごとに版管理の外の `runs/runner/unwritable_kinds/<起動>.json` に残し、週の要約に
  出す。形が合わなければ中身を使わず、合わなかったことだけを残す（カードの受け取りは変えない。
  止まりも増やさない）。
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import yaml

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import (
    CARD_ID_PATTERN,
    IDEA_ID_PATTERN,
    IDEA_KINDS,
    RATIONALE_SCHEMA_VERSIONS,
    has_digit,
)
from tools.ops.hypothesis_cards.normalize import NormalizationError, rule_digest
from tools.ops.hypothesis_cards.repo import CARD_PLACES, HYPOTHESES_DIR, RepoView, ToolFailure
from tools.ops.research_runner.state import parse_time

__all__ = [
    "DISCARD_CHECK_FAILED",
    "DISCARD_LABELS",
    "DISCARD_OVER_CAPACITY",
    "DISCARD_REASONS",
    "DISCARD_SIBLING_RULE",
    "GROUP_FIELD",
    "GROUP_PATTERN",
    "IDEA_ID_PREFIX",
    "MISSING_TEXT_LIMIT",
    "RECENT_LIMIT",
    "SIBLINGS_MAX",
    "SIBLINGS_MIN",
    "UNWRITABLE_DIR",
    "UNWRITABLE_OUTPUT",
    "AcceptedCard",
    "Idea",
    "KindCard",
    "SiblingPlan",
    "Unwritable",
    "UnwritableRecord",
    "ai_kind_cards",
    "idea_id_of",
    "ideas_of",
    "kind_counts",
    "kinds_for_launch",
    "kinds_prompt",
    "parse_unwritable",
    "plan_siblings",
    "read_group",
    "read_unwritable_records",
    "recent_kinds",
    "sibling_problems",
    "strip_group",
    "with_idea_id",
    "write_unwritable_record",
]

#: 起動の文に出す直近の並びの長さ（発想の数。本 PR の仮置き）。
RECENT_LIMIT: Final = 5
#: 発想役の `out/` の書けない種類のファイル（D47 §5.4、§11.1 の 6。本 PR の仮置き）。
UNWRITABLE_OUTPUT: Final = "unwritable_kinds.yaml"
#: 書けない種類の記録の保存先（`runs/runner/` の下。版管理の外。D47 §5.4、本 PR の仮置き）。
UNWRITABLE_DIR: Final = "unwritable_kinds"
#: 足りない部品の文の長さの上限（文字。週の要約の大きさを抑える。本 PR の仮置き）。
MISSING_TEXT_LIMIT: Final = 200
#: 捨てた理由の識別子（D47 §9 の週の要約の「理由ごとの件数」、§11.1 の 4）。並びは §9 の
#: 「形が合わない・兄弟の決まり・空きを超えた」の順（週の要約の並び）。兄弟の決まりの理由は
#: 検査ごとに分けず 1 つにまとめる（D47 §11.5 の PR4-10。PR3-2 で分けない形に合わせる）。
DISCARD_CHECK_FAILED: Final = "CHECK_FAILED"
DISCARD_SIBLING_RULE: Final = "SIBLING_RULE"
DISCARD_OVER_CAPACITY: Final = "OVER_CAPACITY"
DISCARD_REASONS: Final = (DISCARD_CHECK_FAILED, DISCARD_SIBLING_RULE, DISCARD_OVER_CAPACITY)
DISCARD_LABELS: Final[Mapping[str, str]] = {
    DISCARD_CHECK_FAILED: "検査に落ちた",
    DISCARD_SIBLING_RULE: "兄弟の決まりに外れた",
    DISCARD_OVER_CAPACITY: "空きを超えた",
}
#: 発想役が兄弟のカードに書く、起動の中だけの組の名前の欄と形（D47 §6.2。欄の名前と形は D47 実装
#: PR 4。D47 §11.5 の PR4-8・PR4-9）。Voyager Research Engine が検査の前に外すので、
#: main のカードには残らない。
GROUP_FIELD: Final = "idea_group"
GROUP_PATTERN: Final = re.compile(r"g[1-9]")
#: 兄弟の枚数（D47 §6.2、決定 D47-P9）。発想役が書いた枚数で見る（D47 §11.5 の PR4-11）。
SIBLINGS_MIN: Final = 2
SIBLINGS_MAX: Final = 3
#: 兄弟が同じでなければならない項目（D47 §6.2: 同じ種類の札・同じ理由の文。通貨は D47 §11.5 の
#: PR4-3 = B）。通貨はカードの `symbol` の欄で比べる（D47 §11.5 の仮置き PR4-P8）。
_SIBLING_SAME: Final = ("symbol", "idea_kind", "rationale")
#: 発想の識別子の頭（D47 §11.5 の PR4-2 = A。書けない種類の記録の起動の名前と同じ頭）。
IDEA_ID_PREFIX: Final = "ideator-"
_STAMP: Final = "%Y%m%dT%H%M%SZ"
_UNWRITABLE_KEYS: Final = frozenset({"schema_version", "kinds"})
_ENTRY_KEYS: Final = frozenset({"idea_kind", "missing"})
_SPACE: Final = re.compile(r"\s+")
_LAUNCH: Final = re.compile(r"[a-z0-9][a-z0-9TZ-]{0,63}")


# --- 種類ごとの数と直近の並び（D47 §5.3） ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KindCard:
    """種類の札を持つ AI の口のカード 1 枚（数え方に要る項目だけ）。"""

    card_id: str
    idea_kind: str
    idea_id: str | None


@dataclass(frozen=True, slots=True)
class Idea:
    """1 つの発想（兄弟のカードの集まり。兄弟でないカードは 1 枚の発想）。

    `idea_kind` は識別子の辞書順で最初のカードの種類（兄弟は同じ種類を持つ。D47 §6.2）。
    """

    cards: tuple[str, ...]
    idea_kind: str


def _light_card(raw: bytes) -> dict[str, Any] | None:
    """main のカードを軽く読む（書式の全部の検査は当てない。main のカードは CI を通っている）。"""
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def ai_kind_cards(view: RepoView) -> tuple[KindCard, ...]:
    """`view` の仮説カードキュー・取り出し済み・終わりの、種類の札を持つ AI の口のカード（識別子の
    順）。

    数えるのは、ファイル名が AI の口のカードの識別子で、`mouth: ai`・書式の版 3 か 4・種類の札が
    語彙の中のものだけ。人間の口・版 1・2・読めないカード・終わり方の別ファイルは飛ばす。
    """
    found: dict[str, KindCard] = {}
    for place in CARD_PLACES:
        prefix = f"{HYPOTHESES_DIR}/{place}/"
        for path in view.list(prefix):
            rest = path[len(prefix) :]
            if "/" in rest or not rest.endswith(".yaml"):
                continue
            card_id = rest[: -len(".yaml")]
            matched = CARD_ID_PATTERN.fullmatch(card_id)
            if matched is None or matched["mouth"] != "a" or card_id in found:
                continue
            raw = view.read(path)
            data = None if raw is None else _light_card(raw)
            if data is None or data.get("mouth") != "ai":
                continue
            version = data.get("schema_version")
            if isinstance(version, bool) or version not in RATIONALE_SCHEMA_VERSIONS:
                continue
            kind = data.get("idea_kind")
            if not isinstance(kind, str) or kind not in IDEA_KINDS:
                continue
            idea = data.get("idea_id")
            if not isinstance(idea, str) or IDEA_ID_PATTERN.fullmatch(idea) is None:
                idea = None
            found[card_id] = KindCard(card_id, kind, idea)
    return tuple(found[card_id] for card_id in sorted(found))


def ideas_of(cards: Sequence[KindCard]) -> tuple[Idea, ...]:
    """カードを発想にまとめる（同じ `idea_id` は 1 つ。無ければカード 1 枚が 1 つ）。"""
    groups: dict[str, list[KindCard]] = {}
    for card in cards:
        key = f"idea:{card.idea_id}" if card.idea_id is not None else f"card:{card.card_id}"
        groups.setdefault(key, []).append(card)
    ideas = []
    for members in groups.values():
        ordered = sorted(members, key=lambda card: card.card_id)
        ideas.append(Idea(tuple(card.card_id for card in ordered), ordered[0].idea_kind))
    return tuple(sorted(ideas, key=lambda idea: idea.cards[0]))


def kind_counts(ideas: Sequence[Idea]) -> dict[str, int]:
    """種類ごとの発想の数（語彙の順。0 の種類も出す）。"""
    counts = dict.fromkeys(IDEA_KINDS, 0)
    for idea in ideas:
        counts[idea.idea_kind] += 1
    return counts


def recent_kinds(
    ideas: Sequence[Idea], first_seen: Mapping[str, int], *, limit: int = RECENT_LIMIT
) -> tuple[str, ...]:
    """直近の発想の種類（古い順に最大 `limit` 個）。`first_seen` はカード → 初めて現れた時刻。

    発想の位置は、その中のカードの `(初めて現れた時刻, 識別子)` の最小（D25 §3.6 の 3 と同じ鍵）。
    時刻の無いカードがあれば `KeyError`（呼ぶ側が並びを出さない）。
    """
    keyed = sorted(
        (min((first_seen[card], card) for card in idea.cards), idea.idea_kind) for idea in ideas
    )
    tail = keyed[-limit:] if limit > 0 else []
    return tuple(kind for _, kind in tail)


def kinds_prompt(counts: Mapping[str, int], recent: Sequence[str] | None) -> str:
    """起動の文に足す種類ごとの数と直近の並び（件数と種類の名前だけ。D47 §5.3 の 3 の (a)）。"""
    counted = "・".join(f"{IDEA_KINDS[kind]} {counts.get(kind, 0)}" for kind in IDEA_KINDS)
    if recent is None:
        order = "作れなかった（数だけを読む）"
    elif not recent:
        order = "まだ無い"
    else:
        order = " → ".join(IDEA_KINDS[kind] for kind in recent)
    return (
        "main の AI のカードの発想の種類ごとの数（兄弟のカードは 1 つ。種類の札の無い古いカードは"
        f"数えない）: {counted}。"
        f"直近の発想の種類の並び（古い順。最大 {RECENT_LIMIT} つ）: {order}。"
        "同じ種類が続いていれば別の種類を考える（定義の手順 3）。"
    )


def kinds_for_launch(
    view: RepoView, first_seen: Callable[[Sequence[str]], Mapping[str, int]]
) -> tuple[str, str | None]:
    """起動の文の種類ごとの数と直近の並びの文と、並びを作れなかった理由（作れたら `None`）。

    `first_seen` はカードの識別子の並び → 初めて現れた時刻（`ToolFailure` なら並びを出さない）。
    """
    ideas = ideas_of(ai_kind_cards(view))
    counts = kind_counts(ideas)
    if not ideas:
        return kinds_prompt(counts, ()), None
    try:
        times = first_seen([card for idea in ideas for card in idea.cards])
        recent: tuple[str, ...] | None = recent_kinds(ideas, times)
    except (ToolFailure, KeyError) as exc:
        return kinds_prompt(counts, None), f"{type(exc).__name__}: {exc}"
    return kinds_prompt(counts, recent), None


# --- 兄弟の決まり（D47 §6.2・§6.3・表 2） ---------------------------------------------------------

#: 組の欄の行（最上位の 1 行。最後の行で改行が無くてもよい）。
_GROUP_LINE: Final = re.compile(rf"^{GROUP_FIELD}:[^\n]*(?:\n|\Z)", re.MULTILINE)


def read_group(raw: bytes) -> tuple[str | None, str | None]:
    """発想役のカードの組の名前と、形の問題（無ければ `None`）。

    組の欄が無い・カードが読めない（今の検査が落とす）ときは `(None, None)`。欄があり形が合わない
    ときは `(None, 問題)`（書式の不合格として捨てる）。
    """
    data = _light_card(raw)
    if data is None or GROUP_FIELD not in data:
        return None, None
    value = data[GROUP_FIELD]
    if not isinstance(value, str) or GROUP_PATTERN.fullmatch(value) is None:
        return None, f"`{GROUP_FIELD}` の形が合わない（{GROUP_PATTERN.pattern}）"
    return value, None


def _same_except(before: Mapping[str, Any], after: Mapping[str, Any], key: str) -> bool:
    return {k: v for k, v in before.items() if k != key} == {
        k: v for k, v in after.items() if k != key
    }


def strip_group(raw: bytes) -> bytes | None:
    """組の欄の行（最上位の 1 行）を外したバイト列。外した後に読み直して、組の欄のほかが変わらない
    ことを確かめる（確かめられなければ `None`）。"""
    data = _light_card(raw)
    if data is None or GROUP_FIELD not in data:
        return None
    stripped, count = _GROUP_LINE.subn("", raw.decode("utf-8"), count=1)
    after = _light_card(stripped.encode("utf-8"))
    if (
        count != 1
        or after is None
        or set(after) != set(data) - {GROUP_FIELD}
        or not _same_except(data, after, GROUP_FIELD)
    ):
        return None
    return stripped.encode("utf-8")


def with_idea_id(raw: bytes, idea_id: str) -> bytes | None:
    """カードの最後に発想の識別子の行を 1 行足したバイト列（D47 §6.2）。

    識別子の形は書式の検査の形（`IDEA_ID_PATTERN`）だけを見る。既に識別子か組の欄がある・読み直して
    足した行のほかが変わったときは `None`。
    """
    data = _light_card(raw)
    if (
        data is None
        or "idea_id" in data
        or GROUP_FIELD in data
        or IDEA_ID_PATTERN.fullmatch(idea_id) is None
    ):
        return None
    text = raw.decode("utf-8")
    if not text.endswith("\n"):
        text += "\n"
    added = f'{text}idea_id: "{idea_id}"\n'.encode()
    after = _light_card(added)
    if after is None or after.get("idea_id") != idea_id or not _same_except(data, after, "idea_id"):
        return None
    if set(after) != set(data) | {"idea_id"}:
        return None
    return added


def sibling_problems(raws: Sequence[bytes]) -> tuple[str, ...]:
    """受け取った兄弟どうしの決まりの外れ（D47 §6.2、§11.5 の PR4-3 = B）。

    - 同じでなければならない項目（通貨・種類の札・理由の文）の違い。理由の文は 3 つの文がそのまま
      同じか（D47 §6.2「バイト列で同じ」）を見る。
    - 兄弟どうしの配線が同じ（値だけの違い）。今の重なりの検査と同じ要約の値（`rule_digest`）で
      比べる（D47 §6.3）。要約を作れない戦略も外れとする。
    1 枚なら外れは無い。
    """
    if len(raws) < 2:
        return ()
    cards = [_light_card(raw) for raw in raws]
    if any(card is None for card in cards):
        return ("兄弟のカードを読めない",)
    read = [card for card in cards if card is not None]
    problems: list[str] = []
    for key in _SIBLING_SAME:
        values = [card.get(key) for card in read]
        if any(value != values[0] for value in values[1:]):
            problems.append(f"兄弟で `{key}` が違う")
    digests: list[str] = []
    for card in read:
        strategy = card.get("strategy")
        try:
            if not isinstance(strategy, Mapping):
                raise NormalizationError("`strategy` が mapping でない")
            digests.append(rule_digest(strategy))
        except NormalizationError:
            problems.append("兄弟の戦略の配線を比べられない")
            return tuple(problems)
    if len(set(digests)) != len(digests):
        problems.append("兄弟どうしで配線が同じ（値だけの違い）")
    return tuple(problems)


def idea_id_of(started_at: object, group: str) -> str | None:
    """発想の識別子（D47 §6.2、§11.5 の PR4-2 = A）: `ideator-<起動の時刻を英小文字に>-<組の名前>`。

    起動の時刻は、Voyager Research Engine が発想役を起動する前に状態に保存した時刻（`started_at`）。
    読めなければ `None`（今の時刻で代えない。起動し直しで値が変わらないように。D47 §11.5 の
    PR4-19）。
    """
    if not isinstance(started_at, str) or GROUP_PATTERN.fullmatch(group) is None:
        return None
    try:
        stamp = parse_time(started_at).strftime(_STAMP).lower()
    except ValueError:
        return None
    value = f"{IDEA_ID_PREFIX}{stamp}-{group}"
    return value if IDEA_ID_PATTERN.fullmatch(value) is not None else None


@dataclass(frozen=True, slots=True)
class AcceptedCard:
    """受け取ったカード 1 枚（`raw` は組の欄を外し、識別子を付け替えた後の、検査に通したバイト列）。

    `group` は組の名前（兄弟でなければ `None`）。発想の識別子は呼び出し側が付ける
    （`with_idea_id`）。
    """

    card_id: str
    raw: bytes
    group: str | None


@dataclass(frozen=True, slots=True)
class SiblingPlan:
    """発想役の 1 回の起動の受け取りの結果（受け取った順のカードと、捨てた理由ごとの件数）。"""

    accepted: tuple[AcceptedCard, ...]
    reasons: Mapping[str, int]

    def groups(self) -> dict[str, tuple[AcceptedCard, ...]]:
        """組の名前 → 受け取った兄弟（1 枚の組は「作り方 1 つ」。表 2 の I0 の E1）。"""
        found: dict[str, list[AcceptedCard]] = {}
        for card in self.accepted:
            if card.group is not None:
                found.setdefault(card.group, []).append(card)
        return {group: tuple(cards) for group, cards in found.items()}


def plan_siblings(
    written: Sequence[bytes],
    capacity: int,
    check: Callable[[bytes, Mapping[str, bytes]], tuple[str, bytes] | None],
) -> SiblingPlan:
    """発想役のカード（`out/cards/` の順）を、空き → 今の検査 1〜6 → 兄弟の決まりの順に受け取る。

    - 組の欄の形が合わない・外せないカードは検査に落ちたものとして捨てる。
    - 残りは今までどおり空きまで、`check`（組の欄を外したバイト列と受け取り済みのカード → 識別子と
      バイト列、落ちれば `None`。Voyager Research Engine の第3.5節の 1〜6）を当てる。
    - その後に兄弟の決まりを当てる（D47 §11.5 の PR4-11）。組の枚数は発想役が書いた枚数で見て、
      `SIBLINGS_MIN`〜`SIBLINGS_MAX` 枚でない組と、受け取った兄弟の通貨・種類の札・理由の文が違う
      組と、受け取った兄弟の中に配線（重なりの検査と同じ要約の値）が同じ 2 枚がある組は、その組の
      受け取ったカードを全部捨てる（PR4-3・PR4-4。空いた枠は埋め直さない）。空きか検査で 1 枚に
      減った組は「作り方 1 つ」として受け取る。
    """
    reasons: dict[str, int] = {}

    def drop(reason: str) -> None:
        reasons[reason] = reasons.get(reason, 0) + 1

    bodies: list[tuple[str | None, bytes]] = []
    # 組の枚数は発想役が書いた枚数（PR4-11）: 組の名前を読めたカードは、欄を外せず検査に落ちても
    # 数える。
    sizes: Counter[str] = Counter()
    for raw in written:
        group, problem = read_group(raw)
        if problem is not None:
            drop(DISCARD_CHECK_FAILED)
            continue
        if group is not None:
            sizes[group] += 1
        body = raw if group is None else strip_group(raw)
        if body is None:
            drop(DISCARD_CHECK_FAILED)
            continue
        bodies.append((group, body))
    broken = {group for group, size in sizes.items() if not SIBLINGS_MIN <= size <= SIBLINGS_MAX}
    accepted: dict[str, AcceptedCard] = {}
    for group, body in bodies:
        if len(accepted) >= capacity:
            drop(DISCARD_OVER_CAPACITY)
            continue
        result = check(body, {card_id: card.raw for card_id, card in accepted.items()})
        if result is None:
            drop(DISCARD_CHECK_FAILED)
            continue
        accepted[result[0]] = AcceptedCard(result[0], result[1], group)
    members: dict[str, list[str]] = {}
    for card in accepted.values():
        if card.group is not None:
            members.setdefault(card.group, []).append(card.card_id)
    for group, card_ids in members.items():
        if group in broken or sibling_problems([accepted[card_id].raw for card_id in card_ids]):
            for card_id in card_ids:
                del accepted[card_id]
                drop(DISCARD_SIBLING_RULE)
    return SiblingPlan(tuple(accepted.values()), dict(sorted(reasons.items())))


# --- 書けない種類（D47 §5.4） -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Unwritable:
    """今の部品で書けない種類 1 つと、足りない部品の文（数字なし）。"""

    idea_kind: str
    missing: str


def parse_unwritable(raw: bytes) -> tuple[tuple[Unwritable, ...], str | None]:
    """書けない種類のファイルの形を検査する（合えば `(中身, None)`、違えば `((), 問題)`）。

    形: `schema_version: 1` と `kinds`（1〜6 個の `{idea_kind, missing}`）だけ。種類は種類の札の
    語彙で重ならない。`missing` は空でない文字列で、数字が無く、`MISSING_TEXT_LIMIT` 字以内（空白の
    並びは 1 つにまとめる）。中身の良し悪しは見ない（D25 §5.6）。
    """
    try:
        data = load_yaml_mapping(Path(UNWRITABLE_OUTPUT), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError):
        return (), "YAML として読めない"
    if set(data) != _UNWRITABLE_KEYS or data.get("schema_version") != 1:
        return (), "項目が schema_version: 1 と kinds でない"
    if isinstance(data["schema_version"], bool):
        return (), "項目が schema_version: 1 と kinds でない"
    kinds = data["kinds"]
    if not isinstance(kinds, list) or not 1 <= len(kinds) <= len(IDEA_KINDS):
        return (), f"kinds が 1〜{len(IDEA_KINDS)} 個の並びでない"
    entries: list[Unwritable] = []
    for item in kinds:
        if not isinstance(item, dict) or set(item) != _ENTRY_KEYS:
            return (), "kinds の要素が idea_kind と missing の mapping でない"
        kind, missing = item["idea_kind"], item["missing"]
        if not isinstance(kind, str) or kind not in IDEA_KINDS:
            return (), "idea_kind が種類の札の語彙にない"
        if any(entry.idea_kind == kind for entry in entries):
            return (), "同じ idea_kind が 2 つある"
        if not isinstance(missing, str):
            return (), "missing が文字列でない"
        text = _SPACE.sub(" ", missing).strip()
        if not text:
            return (), "missing が空"
        if has_digit(text):
            return (), "missing に数字がある"
        if len(text) > MISSING_TEXT_LIMIT:
            return (), f"missing が {MISSING_TEXT_LIMIT} 字を超える"
        entries.append(Unwritable(kind, text))
    return tuple(entries), None


@dataclass(frozen=True, slots=True)
class UnwritableRecord:
    """起動 1 回の書けない種類の記録（`problem` があれば中身を使っていない）。"""

    launch: str
    at: str
    kinds: tuple[Unwritable, ...]
    problem: str | None


def write_unwritable_record(directory: Path, record: UnwritableRecord) -> Path:
    """記録を `directory/<起動>.json` に書く（同じ起動は同じ名前で置き換える。版管理の外）。"""
    if _LAUNCH.fullmatch(record.launch) is None:
        raise ToolFailure(f"起動の識別子の形でない: {record.launch!r}")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{record.launch}.json"
    body = {
        "launch": record.launch,
        "at": record.at,
        "kinds": [{"idea_kind": item.idea_kind, "missing": item.missing} for item in record.kinds],
        "problem": record.problem,
    }
    tmp = directory / f".{record.launch}.json.tmp"
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def _record(path: Path) -> UnwritableRecord | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        kinds = tuple(
            Unwritable(str(item["idea_kind"]), str(item["missing"])) for item in data["kinds"]
        )
        problem = data.get("problem")
        return UnwritableRecord(
            str(data["launch"]),
            str(data["at"]),
            kinds,
            None if problem is None else str(problem),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_unwritable_records(
    directory: Path, start: datetime, end: datetime
) -> Iterator[UnwritableRecord]:
    """`[start, end)` に受け取った記録（起動の名前の順。読めない記録は飛ばす）。"""
    if not directory.is_dir():
        return
    for path in sorted(directory.glob("*.json")):
        record = _record(path)
        if record is None:
            continue
        try:
            at = parse_time(record.at)
        except ValueError:
            continue
        if start <= at < end:
            yield record
