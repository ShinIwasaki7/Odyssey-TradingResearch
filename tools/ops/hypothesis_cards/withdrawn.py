"""取り下げの一覧と、出し直しのカードの重なりの検査から外す相手（D38 第13節）。

「取り下げ」は、戦略を否定せずにカードを終え、後で同じ内容を新しいカードで計算し直せるようにする
こと。終える操作は今の「このカードを終える」のままで、本モジュールは終わった後の印だけを扱う。

- 一覧は `configs/runner/withdrawn_cards.yaml`。人間が PR の merge で承認する（定型 PR が変えられる
  置き場の外）。ファイルが無ければ、取り下げたカードは無い。
- 相手から外すのは、一覧に載り、かつ一巡の報告の前に人間が途中で終えた（`ended_midway`）カードと、
  その実験の戦略の宣言。両方を一緒に外す（片方だけ残ると、残った方に当たって落ちる）。
- 宣言は、そのカードの版 1 と同じ規則の物だけを外す（`Released.covers`）。値だけを変えた改善の版は
  版 1 と同じ規則なので外れ、部品・つなぎ方を変えた改善の版は相手のまま残る。
- 外すのは、**同じ内容の人間の口のカード**を調べるときだけ（戦略と格子が、取り下げたカードと
  同じ）。値を変えたカード・AI の口のカードには、今までどおり相手のまま。
- 一覧に足した行は、定型でない PR の CI（`runner_ci.routine`）が `listing_problems` で確かめる。
- 一覧が読めない・形が違うときは、何も外さず（今までどおりの厳しい側）、理由を返す。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import (
    CARD_ID_PATTERN,
    MOUTHS,
    Card,
    CardFormatError,
    parse_card,
)
from tools.ops.hypothesis_cards.frozen import thaw
from tools.ops.hypothesis_cards.normalize import NormalizationError, rule_digest
from tools.ops.hypothesis_cards.repo import (
    HYPOTHESES_DIR,
    STRATEGIES_DIR,
    RepoView,
    ToolFailure,
)

__all__ = [
    "ENDED_MIDWAY_REASONS",
    "WITHDRAWN_PATH",
    "Released",
    "WithdrawnCard",
    "ended_midway",
    "listing_problems",
    "released_for",
    "withdrawn_cards",
]

#: 取り下げの一覧の置き場。
WITHDRAWN_PATH: Final = "configs/runner/withdrawn_cards.yaml"
#: 一巡の報告の前の止まりに、人間が「このカードを終える」と答えたときの、終わり方の記録の `reason`
#: （止まりの理由の名前。実行器の `reasons.REASONS` との一致は試験で確かめる）。機械の検査の棄却・
#: 一巡の報告・審査・関門の不合格で終わったカードの名前は入れない。
ENDED_MIDWAY_REASONS: Final = frozenset(
    {
        "AMBIGUOUS_RULE",
        "CHANGE_OUT_OF_RULES",
        "CHANGE_PREREG_REJECTED",
        "CI_FAILED",
        "CONVERSION_STALE",
        "HUMAN_CARD_STOP",
        "LEDGER_CHECK_FAILED",
        "MERGE_STALLED",
        "REPRO_ENV_MISMATCH",
        "REPRO_MISMATCH",
        "RUN_ARTIFACT_CONFLICT",
        "RUN_FAILED",
        "RUN_OVER_ESTIMATE",
        "TOOL_FAILURE",
        "VALUE_MISSING",
        "VERSION_DIR_CONFLICT",
        "WORKER_FAILED",
    }
)
_TOP_KEYS: Final = frozenset({"schema_version", "cards"})
_REQUIRED: Final = frozenset({"card", "mouth", "withdrawn_on", "reason"})
_OPTIONAL: Final = frozenset({"resubmitted_as"})


@dataclass(frozen=True, slots=True)
class WithdrawnCard:
    """一覧の 1 行。`mouth` は取り下げたカードの口（出し直しは人間の口のカードになるので、元の案が
    だれの物かをここで読めるようにする）。`resubmitted_as` は出し直したカードの識別子（まだ無ければ
    `None`。記録だけに使い、検査では見ない）。"""

    card_id: str
    mouth: str
    withdrawn_on: str
    reason: str
    resubmitted_as: str | None = None


@dataclass(frozen=True, slots=True)
class Released:
    """重なりの相手から外す物。`rules` は、取り下げたカードの実験の識別子 → 版 1 の規則の
    ダイジェスト。`problem` は一覧を使えなかった理由。"""

    cards: frozenset[str] = frozenset()
    rules: Mapping[str, str] = field(default_factory=dict)
    problem: str | None = None

    def covers(self, path: str, digest: str) -> bool:
        """`path` の宣言（規則が `digest`）を相手から外すか。その実験の、版 1 と同じ規則の宣言だけ
        （全部の版を外す形にするなら、変えるのはこの条件だけ）。"""
        if not path.startswith(f"{STRATEGIES_DIR}/"):
            return False
        name = Path(path).name
        return any(
            name.startswith(f"{experiment}_v") and digest == rule
            for experiment, rule in self.rules.items()
        )


def _is_card_id(value: object) -> bool:
    return isinstance(value, str) and CARD_ID_PATTERN.fullmatch(value) is not None


def _is_date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _entry(value: object, where: str) -> WithdrawnCard:
    if not isinstance(value, Mapping):
        raise ToolFailure(f"{where} が対応表でない")
    keys = set(value)
    if not keys >= _REQUIRED or not keys <= _REQUIRED | _OPTIONAL:
        raise ToolFailure(f"{where} の項目が違う")
    card_id, day, reason = value["card"], value["withdrawn_on"], value["reason"]
    successor = value.get("resubmitted_as")
    if not _is_card_id(card_id):
        raise ToolFailure(f"{where} の card がカードの識別子でない")
    mouth = value["mouth"]
    if not isinstance(mouth, str) or not card_id.startswith(f"{MOUTHS.get(mouth)}-"):
        raise ToolFailure(f"{where} の mouth が human・ai でないか、card の口と違う")
    if not _is_date(day):
        raise ToolFailure(f'{where} の withdrawn_on が "YYYY-MM-DD" の文字列でない')
    if not isinstance(reason, str) or not reason.strip():
        raise ToolFailure(f"{where} の reason が空か、文字列でない")
    if successor is not None and (not _is_card_id(successor) or successor == card_id):
        raise ToolFailure(f"{where} の resubmitted_as が別のカードの識別子でない")
    return WithdrawnCard(card_id, mouth, day, reason, successor)


def withdrawn_cards(view: RepoView) -> tuple[WithdrawnCard, ...]:
    """取り下げの一覧（ファイルが無ければ空）。形が違えば `ToolFailure`。"""
    raw = view.read(WITHDRAWN_PATH)
    if raw is None:
        return ()
    try:
        data = load_yaml_mapping(Path(WITHDRAWN_PATH), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{WITHDRAWN_PATH} を読めない: {exc}") from exc
    version = data.get("schema_version")
    if set(data) != _TOP_KEYS or isinstance(version, bool) or version != 1:
        raise ToolFailure(f"{WITHDRAWN_PATH} の項目が違う")
    listed = data["cards"]
    if not isinstance(listed, list):
        raise ToolFailure(f"{WITHDRAWN_PATH} の cards が並びでない")
    entries = tuple(
        _entry(item, f"{WITHDRAWN_PATH} の {number} 件目")
        for number, item in enumerate(listed, start=1)
    )
    if len({entry.card_id for entry in entries}) != len(entries):
        raise ToolFailure(f"{WITHDRAWN_PATH} に同じカードが 2 回ある")
    return entries


def _done_path(card_id: str) -> str:
    return f"{HYPOTHESES_DIR}/done/{card_id}.yaml"


def _taken_path(card_id: str) -> str:
    return f"{HYPOTHESES_DIR}/taken/{card_id}.yaml"


def ended_midway(view: RepoView, card_id: str) -> bool:
    """一巡の報告の前に、人間が途中で終えたカードか（終わり方の記録の `reason` で見る）。まだ途中の
    カード・ほかの終わり方・記録を読めないときは `False`。"""
    if view.read(_done_path(card_id)) is None or view.read(_taken_path(card_id)) is not None:
        return False
    path = f"{HYPOTHESES_DIR}/done/{card_id}.outcome.yaml"
    raw = view.read(path)
    if raw is None:
        return False
    try:
        data = load_yaml_mapping(Path(path), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError):
        return False
    reason = data.get("reason")
    return (
        data.get("card") == card_id and isinstance(reason, str) and reason in ENDED_MIDWAY_REASONS
    )


def listing_problems(base: RepoView | None, head: RepoView) -> list[str]:
    """一覧を変えた PR の食い違い（CI）。形と、足した行のカードを確かめる。

    足してよいのは、途中（`taken/`）のカードと、人間が途中で終えたカードだけ。途中のカードは、
    終わった時の終わり方が合ってから初めて重なりの相手から外れる（`released_for`）。"""
    try:
        entries = withdrawn_cards(head)
    except ToolFailure as exc:
        return [str(exc)]
    try:
        before = {entry.card_id for entry in withdrawn_cards(base)} if base is not None else set()
    except ToolFailure:
        before = set()  # 基点の一覧が壊れていれば、全部の行を足した物として見る
    return [
        f"{WITHDRAWN_PATH}: {entry.card_id} は、途中のカードでも、人間が途中で終えたカードでもない"
        for entry in entries
        if entry.card_id not in before
        and head.read(_taken_path(entry.card_id)) is None
        and not ended_midway(head, entry.card_id)
    ]


def _same_content(candidate: Card, withdrawn: Card) -> bool:
    """戦略と格子（試す値と、その順）が同じか。表題・理由の文などは見ない。"""
    return (
        candidate.symbol == withdrawn.symbol
        and thaw(candidate.strategy) == thaw(withdrawn.strategy)
        and candidate.axes == withdrawn.axes
    )


def released_for(view: RepoView, candidate: Card) -> Released:
    """`candidate` を調べるときに相手から外す、取り下げて終わったカードと実験。

    `candidate` は版 1 のカード（改善の版の検査でも、変更を当てる前のカードを渡す）。"""
    try:
        entries = withdrawn_cards(view)
    except ToolFailure as exc:
        return Released(problem=f"取り下げの一覧を使えないので、どのカードも外していない: {exc}")
    if candidate.mouth != "human":
        return Released()
    cards: set[str] = set()
    rules: dict[str, str] = {}
    for entry in entries:
        raw = view.read(_done_path(entry.card_id))
        if raw is None or not ended_midway(view, entry.card_id):
            continue  # まだ途中のカードと、取り下げでない終わり方のカードは相手のまま
        try:
            withdrawn = parse_card(raw)
            rule = rule_digest(thaw(withdrawn.strategy))
        except (CardFormatError, NormalizationError):
            continue  # 読めないカードとは「同じ内容」を確かめられないので外さない
        if _same_content(candidate, withdrawn):
            cards.add(withdrawn.card_id)
            rules[withdrawn.experiment_id] = rule
    return Released(frozenset(cards), rules)
