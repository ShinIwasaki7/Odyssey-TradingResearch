"""人間への確認の効果を、PR ごとに記録して数える（D66 第6節。数え方の正本は方針 §6.2・§6.6）。

使い方（worktree のルートディレクトリから。`<件>` は確認ページの保存先のフォルダの名前で、1 つの PR
に 1 つ）:

    uv run python .claude/skills/decision-page/scripts/confirmation_log.py \
        ask --topic <件> --stage start|merge|midway|other --individual <数> --provisional <数> \
        [--pr <番号>] [--at "YYYY-MM-DD HH:MM"]
    … answer --topic <件> [--changed-individual <数>] [--changed-provisional <数>] [--at …]
    … rework --topic <件> --items <数> --minutes <分>
    … unneeded --topic <件> --items <数> [--at …]
    … defect --topic <件> [--pr <番号>]
    … reclassify --topic <件> --items <数> --name "<番号> <短い名前>" [--name …] \
        --reason wording --source <フォルダ>/answers_….md
    … recount --topic <件> --items <数> --name "<番号> <短い名前>" [--name …] \
        --source <フォルダ>/answers_….md
    … summary [--topic <件>]

- 記録は追記だけの 1 行 1 件の JSON。保存先は `~/odyssey_decision_pages/confirmation_log.jsonl`
  （リポジトリの外。どの命令でも `--log` で変えられる）。人間の言葉・問いの文・成績は書かない。
- 時刻は日本時間の分まで。省けば今の時刻。
- `ask` の無い `answer`・時刻の逆転・負の数などは、書かずに断る（終了コード 1）。
- 言葉の選び方の変更（方針 §6.6）は「すぐ戻す条件」の「人間が変えた物」に数えない。`answer` には
  全部の数を書き、人間が「外してよい」と答えた物だけを `reclassify` で外す（`--source` は、
  その答えの記録）。`recount` は、外した物を数えに戻す。`--name` は件数と同じ数だけ書く。この 2 つの
  行は、記録の隣の別のファイル（`confirmation_log_reclassify.jsonl`）にだけ書く。記録のファイルは、別の
  worktree の前の版のスクリプトも読み書きするので、前の版が知らない種類の行や欄を入れない。
  外した件数と名前は、`summary` に必ず出る。
- 記録のファイルに読めない行が 1 つでもあれば、合計を出さず、書き足しもせずに止まる
  （終了コード 1）。隣のファイルの誤りは、合計と `reclassify`・`recount` だけを止める
  （`ask` などは書ける）。
- 標準ライブラリだけを使う。`odyssey_fx` を import しない。
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Final

DEFAULT_LOG: Final = "~/odyssey_decision_pages/confirmation_log.jsonl"
JST: Final = timezone(timedelta(hours=9))
AT_FORMAT: Final = "%Y-%m-%d %H:%M"
AT_FORM: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}")
# 保存先のフォルダの名前だけを受ける（問いの文や人間の言葉が記録に入らないように）。
TOPIC_FORM: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# 人間の答えの記録。効果の記録のファイルと同じ保存先からの相対のパスだけを受ける。
SOURCE_FORM: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/answers_[A-Za-z0-9._-]*\.md")
# 外した・戻した物の名前。PR 本文の仮置きの番号と、短い名前（問いの文や人間の言葉は書かない）。
NAME_FORM: Final = re.compile(r"[0-9][0-9A-Za-z.-]* [^\s](?:[^\r\n]{0,38}[^\s])?")
WORDING: Final = "wording"  # 数えから外してよい理由は、言葉の選び方の変更の 1 種類だけ（方針 §6.6）
NUMBER_MAX: Final = 99_999  # 打ち間違いの桁を止める上限
NIGHT_END: Final = time(8, 30)  # 夜は 0:00〜8:30（日本時間。方針 §6.6）

OTHER: Final = "other"
MERGE: Final = "merge"
STAGES: Final = {
    "start": "始める前",
    MERGE: "merge の前",
    "midway": "途中",
    OTHER: "上限に数えない問い",
}
COUNT_LIMIT: Final = 2  # 確認は通して原則 2 回まで（方針 §6.2）
REVIEW_AFTER: Final = 10  # 見直しを伺う PR の本数（方針 §6.6）
REVERT_MIN: Final = 20  # 戻す条件 1 を見始める仮決定の件数（方針 §6.6）
REVERT_PERCENT: Final = 5  # 人間が変えた仮決定の割合が、これを超えたら戻す（方針 §6.6）

COMMON_FIELDS: Final = frozenset({"kind", "topic", "at"})
# 命令ごとの数の欄。
COUNT_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "ask": ("individual", "provisional"),
    "answer": ("changed_individual", "changed_provisional"),
    "rework": ("items", "minutes"),
    "unneeded": ("items",),
    "defect": (),
    "reclassify": ("items",),
    "recount": ("items",),
}
OTHER_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "ask": ("stage", "pr"),
    "defect": ("pr",),
    "reclassify": ("names", "reason", "source"),
    "recount": ("names", "source"),
}
# 隣の別のファイルにだけ書く種類。記録のファイルに入れると、前の版のスクリプトが止まる。
SIDE_KINDS: Final = frozenset({"reclassify", "recount"})
LOG_KINDS: Final = frozenset(COUNT_FIELDS) - SIDE_KINDS

Record = dict[str, Any]


class LogError(Exception):
    """書かずに・合計を出さずに止める誤り。文は人間と司令塔に見せる。"""


@dataclass(frozen=True)
class Wait:
    """返事待ち 1 回（分）。"""

    minutes: int
    daytime: int  # 夜を除いた分


@dataclass
class Topic:
    """1 つの PR（保存先）の記録をたどった今の姿。"""

    name: str
    pr: int | None = None
    last: datetime | None = None  # 最後に問うたか、返事が届いた時刻
    asks: list[Record] = field(default_factory=list)
    waiting: list[Record] = field(default_factory=list)  # 返事の無い問い
    waits: list[Wait] = field(default_factory=list)
    judged: int = 0  # 人間が目を通した仮決定の数（一番多い回の数）
    merge_answered: bool = False
    changed_individual: int = 0
    changed_provisional: int = 0
    # 変えた仮決定のうち、言葉の選び方の変更として数えから外した物の名前
    wording_names: list[str] = field(default_factory=list)
    wording_sources: list[str] = field(default_factory=list)  # 外した・戻した記録の短い文
    unneeded: int = 0
    rework_items: int = 0
    rework_minutes: int = 0
    defects: int = 0

    @property
    def count(self) -> int:
        """上限に数える確認の回数。"""
        return sum(ask["stage"] != OTHER for ask in self.asks)

    @property
    def individual(self) -> int:
        return sum(ask["individual"] for ask in self.asks)

    @property
    def wording(self) -> int:
        """数えから外した数。"""
        return len(self.wording_names)

    @property
    def counted_provisional(self) -> int:
        """「すぐ戻す条件」に数える、人間が変えた仮決定の数（方針 §6.6）。"""
        return self.changed_provisional - self.wording


# ---------- 時刻 ----------


def parse_at(text: str) -> datetime | None:
    if not AT_FORM.fullmatch(text):
        return None
    try:
        return datetime.strptime(text, AT_FORMAT)
    except ValueError:
        return None


def jst_now() -> datetime:
    return datetime.now(JST).replace(tzinfo=None, second=0, microsecond=0)


def night_minutes(start: datetime, end: datetime) -> int:
    """start から end までのうち、夜（0:00〜8:30）に入る分。"""
    total = timedelta()
    day = start.date()
    while day <= end.date():
        begin = max(start, datetime.combine(day, time()))
        stop = min(end, datetime.combine(day, NIGHT_END))
        total += max(stop - begin, timedelta())
        day += timedelta(days=1)
    return int(total.total_seconds()) // 60


def wait_between(start: datetime, end: datetime) -> Wait:
    minutes = int((end - start).total_seconds()) // 60
    return Wait(minutes=minutes, daytime=minutes - night_minutes(start, end))


# ---------- 1 件の記録 ----------


def _count_ok(value: object, least: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and least <= value <= NUMBER_MAX


def record_problem(raw: object, kinds: frozenset[str]) -> str | None:
    """記録 1 件の形の誤り。正しければ None。`kinds` は、そのファイルに書いてよい種類。"""
    if not isinstance(raw, dict):
        return "物（{...}）でない"
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in kinds:
        names = " / ".join(name for name in COUNT_FIELDS if name in kinds)
        return f"このファイルの種類（kind）は {names} のどれか"
    counts = COUNT_FIELDS[kind]
    expected = COMMON_FIELDS | set(counts) | set(OTHER_FIELDS.get(kind, ()))
    if set(raw) != expected:
        return f"{kind} の欄は {'・'.join(sorted(expected))}"
    topic, at = raw["topic"], raw["at"]
    if not isinstance(topic, str) or not TOPIC_FORM.fullmatch(topic):
        return "件（topic）は保存先のフォルダの名前（英数字と `.` `_` `-`）で書く"
    if not isinstance(at, str) or parse_at(at) is None:
        return "時刻（at）は日本時間の YYYY-MM-DD HH:MM で書く"
    if "stage" in raw and not (isinstance(raw["stage"], str) and raw["stage"] in STAGES):
        return f"いつの確認か（stage）は {' / '.join(STAGES)} のどれか"
    if raw.get("pr") is not None and not _count_ok(raw["pr"], 1):
        return "PR の番号（pr）は 1 以上の整数"
    if "reason" in raw and raw["reason"] != WORDING:
        return f"数えから外す理由（reason）は {WORDING}（言葉の選び方の変更）だけ"
    if "source" in raw and not (
        isinstance(raw["source"], str) and SOURCE_FORM.fullmatch(raw["source"])
    ):
        return "人間の答えの記録（source）は <フォルダ>/answers_….md で書く"
    for name in counts:
        # 直した物・不要な確認は、0 件なら書く物が無い。
        least = 1 if name == "items" else 0
        if not _count_ok(raw[name], least):
            return f"{name} は {least}〜{NUMBER_MAX} の整数"
    return _names_problem(raw["names"], raw["items"]) if "names" in raw else None


def _names_problem(names: object, items: int) -> str | None:
    if not isinstance(names, list) or not all(
        isinstance(name, str) and NAME_FORM.fullmatch(name) for name in names
    ):
        return "名前（names）は「<仮置きの番号> <40 字以内の短い名前>」の並びで書く"
    if len(set(names)) != len(names):
        return "名前（names）が重なっている"
    if len(names) != items:
        return f"名前の数（{len(names)} 件）が、件数（items。{items} 件）と違う"
    return None


def apply(topics: dict[str, Topic], record: Record) -> str | None:
    """形の正しい記録を 1 件たどる。つじつまが合わなければ、何も変えずに理由を返す。"""
    kind = record["kind"]
    name = record["topic"]
    at = parse_at(record["at"])
    assert at is not None  # noqa: S101 — record_problem が確かめた後
    topic = topics.get(name)
    if topic is None:
        if kind != "ask":
            return f"「{name}」には、問うた記録（ask）が無い"
        topic = Topic(name)
    # 問いと返事は、時刻の順にしか書けない。ほかの記録は後から分かった時に書くので、
    # 初めの問いより前でなければよい。
    timed = kind in ("ask", "answer")
    floor = topic.last if timed or not topic.asks else parse_at(topic.asks[0]["at"])
    if floor is not None and at < floor:
        return (
            f"時刻が逆転している（{record['at']} は、「{name}」の前の記録 "
            f"{floor.strftime(AT_FORMAT)} より前）"
        )
    problem = _APPLY[kind](topic, record, at)
    if problem is None:
        topic.last = at if timed else topic.last
        topics[name] = topic
    return problem


def _apply_ask(topic: Topic, record: Record, at: datetime) -> str | None:
    pr = record["pr"]
    if pr is not None and topic.pr is not None and pr != topic.pr:
        return (
            f"「{topic.name}」は PR #{topic.pr} の記録なので、PR #{pr} の問いを書けない"
            "（保存先は 1 つの PR に 1 つ）"
        )
    topic.pr = topic.pr if pr is None else pr
    topic.asks.append(record)
    topic.waiting.append(record)
    return None


def _apply_answer(topic: Topic, record: Record, at: datetime) -> str | None:
    if not topic.waiting:
        return f"「{topic.name}」には、返事を待っている問い（ask）が無い"
    for name, label in (("individual", "個別に問う項目"), ("provisional", "仮決定")):
        asked = sum(ask[name] for ask in topic.waiting)
        if record[f"changed_{name}"] > asked:
            return f"違う答えの数が、問うた{label}の数（{asked} 件）より多い"
    # 返事待ちは、初めに問うた時刻から次の返事まで。返事の前に問い直しても、二重に数えない。
    begin = parse_at(topic.waiting[0]["at"])
    assert begin is not None  # noqa: S101
    topic.waits.append(wait_between(begin, at))
    # 同じ仮決定を始める前と merge の前の両方で見せるので、足さずに、一番多い回の数を使う。
    topic.judged = max(topic.judged, *(ask["provisional"] for ask in topic.waiting))
    topic.merge_answered |= any(ask["stage"] == MERGE for ask in topic.waiting)
    topic.waiting = []
    topic.changed_individual += record["changed_individual"]
    topic.changed_provisional += record["changed_provisional"]
    return None


def _apply_rework(topic: Topic, record: Record, at: datetime) -> str | None:
    topic.rework_items += record["items"]
    topic.rework_minutes += record["minutes"]
    return None


def _apply_unneeded(topic: Topic, record: Record, at: datetime) -> str | None:
    if topic.unneeded + record["items"] > topic.individual:
        return f"不要な確認の数が、問うた個別に問う項目の数（{topic.individual} 件）より多い"
    topic.unneeded += record["items"]
    return None


def _apply_defect(topic: Topic, record: Record, at: datetime) -> str | None:
    topic.defects += 1
    return None


def _source_note(done: str, record: Record) -> str:
    return (
        f"{done} {record['items']} 件（{'・'.join(record['names'])}）"
        f"の元になった答え {record['source']}"
    )


def _apply_reclassify(topic: Topic, record: Record, at: datetime) -> str | None:
    if record["items"] > topic.counted_provisional:
        return (
            "数えから外す数が、人間が変えた仮決定のうち今数えている物"
            f"（{topic.counted_provisional} 件）より多い"
        )
    again = [name for name in record["names"] if name in topic.wording_names]
    if again:
        return f"もう数えから外してある: {'・'.join(again)}"
    topic.wording_names += record["names"]
    topic.wording_sources.append(_source_note("外した", record))
    return None


def _apply_recount(topic: Topic, record: Record, at: datetime) -> str | None:
    unknown = [name for name in record["names"] if name not in topic.wording_names]
    if unknown:
        return f"数えから外した物の中に無い: {'・'.join(unknown)}"
    topic.wording_names = [n for n in topic.wording_names if n not in record["names"]]
    topic.wording_sources.append(_source_note("数えに戻した", record))
    return None


_APPLY: Final = {
    "ask": _apply_ask,
    "answer": _apply_answer,
    "rework": _apply_rework,
    "unneeded": _apply_unneeded,
    "defect": _apply_defect,
    "reclassify": _apply_reclassify,
    "recount": _apply_recount,
}


# ---------- ファイル ----------


def side_path(path: Path) -> Path:
    """数えから外す・戻す行を書く、記録のファイルの隣のファイル。"""
    return path.with_name(f"{path.stem}_reclassify{path.suffix}")


def _parse_line(line: str, kinds: frozenset[str]) -> tuple[Record | None, str | None]:
    try:
        raw = json.loads(line)
    except (ValueError, RecursionError):
        return None, "JSON として読めない"
    problem = record_problem(raw, kinds)
    return (raw, None) if problem is None else (None, problem)


def follow(path: Path, topics: dict[str, Topic], kinds: frozenset[str]) -> bool:
    """ファイルを頭からたどり、`topics` に足す。返すのは、最後の行が改行で終わっているか。

    読めない行・つじつまの合わない行が 1 つでもあれば、全部を並べて LogError（既定の基準2）。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LogError(f"記録のファイル {path} を読めない: {exc}") from exc
    problems: list[str] = []
    lines = text.split("\n")
    ends = lines[-1] == ""
    for number, line in enumerate(lines[:-1] if ends else lines, 1):
        record, problem = _parse_line(line, kinds)
        if record is not None:
            problem = apply(topics, record)
        if problem is not None:
            problems.append(f" - {number} 行目: {problem}")
    if problems:
        raise LogError(
            f"記録のファイル {path} に、読めない行が {len(problems)} つある。"
            "直すまで、合計を出さず、書き足しもしない:\n" + "\n".join(problems)
        )
    return ends


def write(path: Path, record: Record, now: datetime) -> Topic:
    """記録を 1 件確かめて書き足す。断るときは LogError（何も書かない）。"""
    side = record["kind"] in SIDE_KINDS
    kinds = SIDE_KINDS if side else LOG_KINDS
    problem = record_problem(record, kinds)
    if problem is not None:
        raise LogError(problem)
    at = parse_at(record["at"])
    if at is None or at > now:
        # 先の時刻を書くと、追記だけの記録なので、その後の本当の時刻がすべて逆転になる。
        raise LogError(f"時刻 {record['at']} が、今（{now.strftime(AT_FORMAT)}）より先")
    topics: dict[str, Topic] = {}
    ends = True
    if path.exists():
        ends = follow(path, topics, LOG_KINDS)
    elif not path.parent.is_dir():
        raise LogError(f"記録の保存先 {path.parent} が無い")
    target = path
    if side:
        # 記録のファイルには触れない。隣のファイルが壊れていても、ask や answer は書ける。
        target = side_path(path)
        ends = follow(target, topics, SIDE_KINDS) if target.exists() else True
    problem = apply(topics, record)
    if problem is not None:
        raise LogError(problem)
    source = record.get("source")
    if source is not None and not (path.parent / source).is_file():
        raise LogError(f"人間の答えの記録 {path.parent / source} が無い")
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line if ends else "\n" + line)
    except OSError as exc:
        raise LogError(f"記録のファイル {target} に書けない: {exc}") from exc
    return topics[record["topic"]]


# ---------- まとめ ----------


def _span(minutes: float) -> str:
    whole = round(minutes)
    hours, rest = divmod(whole, 60)
    return f"{hours} 時間 {rest} 分" if hours else f"{rest} 分"


def _percent(part: int, whole: int) -> str:
    return f"{part * 100 / whole:.1f}%" if whole else "—"


def _topic_lines(topic: Topic) -> list[str]:
    stages = "・".join(
        f"{label} {n}"
        for stage, label in STAGES.items()
        if stage != OTHER and (n := sum(ask["stage"] == stage for ask in topic.asks))
    )
    outside = len(topic.asks) - topic.count
    waited = sum(w.minutes for w in topic.waits)
    daytime = sum(w.daytime for w in topic.waits)
    waiting = f"。待ち中（{topic.waiting[0]['at']} から）" if topic.waiting else ""
    wording = f"（うち言葉の選び方の変更 {topic.wording} 件）" if topic.wording else ""
    pr = f"PR #{topic.pr}" if topic.pr is not None else "PR の番号なし"
    return [
        f"## {topic.name}（{pr}）",
        f"- 確認の回数: {topic.count} 回"
        + (f"（{stages}）" if stages else "")
        # 上限に数えない問いは、別の欄に出す（方針 §6.6）。
        + f"。上限に数えない問い: {outside} 回",
        f"- 個別の回答が要る項目: {topic.individual} 件"
        f"（うち不要な確認 {topic.unneeded} 件）。今の形と違う答え: {topic.changed_individual} 件",
        f"- 返事待ち: {_span(waited)}（夜を除くと {_span(daytime)}）{waiting}",
        f"- 仮決定: 見せた {topic.judged} 件のうち、"
        f"変えた物 {topic.changed_provisional} 件{wording}。"
        f"手戻り: {topic.rework_items} 件・{_span(topic.rework_minutes)}。"
        f"main に入った不具合: {topic.defects} 件",
    ]


def _total_lines(topics: Sequence[Topic]) -> list[str]:
    waits = [wait for topic in topics for wait in topic.waits]
    count = sum(t.count for t in topics)
    individual = sum(t.individual for t in topics)
    changed = sum(t.changed_individual for t in topics)
    middle = daytime = "まだ無い"
    if waits:
        middle = _span(statistics.median(w.minutes for w in waits))
        daytime = _span(statistics.median(w.daytime for w in waits))
    return [
        f"## 全体（{len(topics)} 件）",
        f"- 確認の回数: 合計 {count} 回、1 件あたり {count / len(topics):.1f} 回（前は 2.4 回）。"
        f"上限に数えない問い: {sum(len(t.asks) - t.count for t in topics)} 回",
        f"- 個別の回答が要る項目: {individual} 件"
        f"（うち不要な確認 {sum(t.unneeded for t in topics)} 件）。"
        f"今の形と違う答え: {changed} 件・{_percent(changed, individual)}"
        "（前は、2 回目以降で推奨と違う答えが 約 3%）",
        f"- 返事待ち: 合計 {_span(sum(w.minutes for w in waits))}"
        f"（夜を除くと {_span(sum(w.daytime for w in waits))}）、"
        f"中央値 {middle}（夜を除くと {daytime}。前は 26 分）。"
        f"待ち中: {sum(bool(t.waiting) for t in topics)} 件",
        f"- 仮決定による手戻り: {sum(t.rework_items for t in topics)} 件・"
        f"{_span(sum(t.rework_minutes for t in topics))}。"
        f"main に入った不具合: {sum(t.defects for t in topics)} 件",
    ]


def revert_reasons(judged: int, changed: int, defects: int) -> list[str]:
    """すぐ戻す条件のうち、当たる物（方針 §6.6）。割合が 5% ちょうどのときは当たらない。"""
    reasons = []
    if judged >= REVERT_MIN and changed * 100 > judged * REVERT_PERCENT:
        reasons.append(
            f"仮決定 {judged} 件のうち、人間が変えた物が {changed} 件"
            f"（{_percent(changed, judged)}）で、{REVERT_PERCENT}% を超えた"
        )
    if defects:
        reasons.append(f"仮決定が原因の不具合が、{defects} 件 main に入った")
    return reasons


def _wording_lines(topics: Sequence[Topic], judged: int) -> list[str]:
    """数えから外した物の行。外したか戻した記録があれば、必ず出す（黙って消さない）。"""
    touched = [t for t in topics if t.wording or t.wording_sources]
    if not touched:
        return []
    changed = sum(t.changed_provisional for t in topics)
    lines = [
        f"  - 数えから外した物: {sum(t.wording for t in topics)} 件"
        "（理由: 言葉の選び方の変更。方針 §6.6）。"
        f"外さなければ、変えた物 {changed} 件・{_percent(changed, judged)}"
    ]
    for topic in touched:
        notes = "".join(f"。{note}" for note in topic.wording_sources)
        lines.append(f"    - {topic.name}: {topic.wording} 件{notes}")
    return lines


def _judgement_lines(topics: Sequence[Topic]) -> list[str]:
    over = [t for t in topics if t.count > COUNT_LIMIT]
    judged = sum(t.judged for t in topics)
    changed = sum(t.counted_provisional for t in topics)
    finished = sum(t.merge_answered for t in topics)
    reasons = revert_reasons(judged, changed, sum(t.defects for t in topics))
    names = "・".join(f"{t.name}（{t.count} 回）" for t in over) or "無し"
    lines = [
        "## 判定（いつも全部の件で見る）",
        f"- 上限（{COUNT_LIMIT} 回）を超えた PR: {names}",
        f"- 見直し（方針 §6.6）: merge の前の確認まで終えた PR {finished} 本／{REVIEW_AFTER} 本。"
        + ("**次の merge の前の確認で伺う**" if finished >= REVIEW_AFTER else "まだ"),
    ]
    if reasons:
        lines.append(f"- すぐ戻す条件（方針 §6.6）: **当たる**。{'。'.join(reasons)}")
        lines.append("  - すること: 次の PR から、仮決定をすべて個別に問う項目として扱う")
    else:
        early = f"。割合は {REVERT_MIN} 件たまってから見る" if judged < REVERT_MIN else ""
        lines.append(
            f"- すぐ戻す条件（方針 §6.6）: 当たらない（仮決定 {judged} 件のうち、変えた物 "
            f"{changed} 件・{_percent(changed, judged)}{early}）"
        )
    return lines + _wording_lines(topics, judged)


def summary(path: Path, name: str | None = None) -> list[str]:
    """まとめの行。読めない行があれば LogError（合計を出さない）。"""
    topics: dict[str, Topic] = {}
    follow(path, topics, LOG_KINDS)
    if not topics:
        raise LogError(f"記録のファイル {path} に、記録が 1 件も無い")
    side = side_path(path)
    if side.exists():
        follow(side, topics, SIDE_KINDS)
    if name is not None and name not in topics:
        raise LogError(f"「{name}」の記録が無い（ある物: {'・'.join(topics)}）")
    shown = list(topics.values()) if name is None else [topics[name]]
    blocks = [_topic_lines(topic) for topic in shown]
    if name is None:
        blocks.append(_total_lines(shown))
    blocks.append(_judgement_lines(list(topics.values())))
    return "\n\n".join("\n".join(block) for block in blocks).split("\n")


# ---------- 起動 ----------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="confirmation_log.py",
        description="人間への確認の効果を PR ごとに記録して数える（D66 第6節）。",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="kind", required=True)

    def command(name: str, text: str, *, at: bool = False, pr: bool = False) -> Any:
        sub = commands.add_parser(name, help=text, description=text, allow_abbrev=False)
        sub.add_argument("--log", default=DEFAULT_LOG, help=f"記録のファイル（既定 {DEFAULT_LOG}）")
        sub.add_argument(
            "--topic", required=name != "summary", help="確認ページの保存先のフォルダの名前"
        )
        if at:
            sub.add_argument("--at", help='日本時間の "YYYY-MM-DD HH:MM"。省けば今の時刻')
        if pr:
            sub.add_argument("--pr", type=int, help="PR の番号")
        return sub

    ask = command(
        "ask",
        "問うた直後に書く。同じ時に出したページとチャットは、合わせて 1 回だけ書く",
        at=True,
        pr=True,
    )
    ask.add_argument("--stage", required=True, choices=list(STAGES), help="いつの確認か")
    ask.add_argument("--individual", type=int, required=True, help="個別に問う項目の数")
    ask.add_argument("--provisional", type=int, required=True, help="一覧で見せた仮決定の数")
    answer = command("answer", "返事を記録した直後に書く", at=True)
    answer.add_argument(
        "--changed-individual", type=int, default=0, help="個別に問う項目で、今の形と違う答えの数"
    )
    answer.add_argument("--changed-provisional", type=int, default=0, help="人間が変えた仮決定の数")
    rework = command("rework", "変えられた仮決定を直して push した後に書く")
    rework.add_argument("--items", type=int, required=True, help="直した仮決定の数")
    rework.add_argument("--minutes", type=int, required=True, help="直しにかかった分")
    unneeded = command("unneeded", "レビューが「不要な確認」と指摘したときに書く", at=True)
    unneeded.add_argument("--items", type=int, required=True, help="不要な確認とされた項目の数")
    command("defect", "main に入った不具合の原因が仮決定だと分かったときに書く", pr=True)
    name_help = "「<仮置きの番号> <短い名前>」。1 件に 1 つ、件数と同じ数だけ書く"
    source_help = "人間の答えの記録。効果の記録と同じ保存先からの <フォルダ>/answers_….md"
    reclassify = command(
        "reclassify",
        "人間が「外してよい」と答えた、言葉の選び方の変更を、数えから外すときに書く",
        at=True,
    )
    reclassify.add_argument("--items", type=int, required=True, help="数えから外す数")
    reclassify.add_argument("--name", dest="names", action="append", required=True, help=name_help)
    reclassify.add_argument("--reason", required=True, choices=[WORDING], help="外す理由")
    reclassify.add_argument("--source", required=True, help=source_help)
    recount = command("recount", "数えから外した物を、数えに戻すときに書く", at=True)
    recount.add_argument("--items", type=int, required=True, help="数えに戻す数")
    recount.add_argument("--name", dest="names", action="append", required=True, help=name_help)
    recount.add_argument("--source", required=True, help=source_help)
    command("summary", "PR ごとの数と、全体の合計と、戻す条件に当たるかを出す")
    return parser


def _record(args: argparse.Namespace, now: datetime) -> Record:
    kind: str = args.kind
    names = (*COUNT_FIELDS[kind], *OTHER_FIELDS.get(kind, ()))
    given = getattr(args, "at", None)
    return {
        "kind": kind,
        "topic": args.topic,
        "at": now.strftime(AT_FORMAT) if given is None else given,
        **{name: getattr(args, name) for name in names},
    }


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    args = _parser().parse_args(argv)
    path = Path(args.log).expanduser()
    current = jst_now() if now is None else now
    if args.kind == "summary":
        try:
            lines = summary(path, args.topic)
        except LogError as exc:
            print(f"止めました。合計は出していません。\n{exc}")
            return 1
        print("\n".join(lines))
        return 0
    record = _record(args, current)
    try:
        topic = write(path, record, current)
    except LogError as exc:
        print(f"断りました。何も書いていません。\n{exc}")
        return 1
    print(f"記録しました: {args.kind} {topic.name} {record['at']}")
    if args.kind == "ask" and record["stage"] != OTHER:
        over = f"（上限 {COUNT_LIMIT} 回を超えた）" if topic.count > COUNT_LIMIT else ""
        print(f"この PR の {topic.count} 回目の確認{over}。返事を記録したら answer を書く。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
