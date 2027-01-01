"""Voyager Research Engine が書く文の型: 定型 PR のブランチ・題・本文（D25 §6.2）、関所 1 の
PR（§6.5）、関所 2 の問いの issue と答えの読み方（§4.7）、週の要約（§7）。

定型 PR の本文は CI の検査 7（`tools.ops.runner_ci.routine.check_body`）が読む型どおりに書く:
項目は `種類`・`カード`・`版`・`実験`・`時刻`・`件数`・定型の文・`SHA-256:` と、足した・変えた
ファイルごとの `- <パス>: <SHA-256>` だけ。台帳の行（判定の値を含む）を本文に写さない（決定 110）。

どの文にも成績の数値・判定の値を書かない（件数・時間・合否・識別子だけ）。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from typing import Any, Final
from zoneinfo import ZoneInfo

from tools.ops.hypothesis_cards.card import IDEA_KINDS, RATIONALE_LABELS, Card
from tools.ops.research_runner.ideas import DISCARD_LABELS, DISCARD_REASONS
from tools.ops.research_runner.ports import RequiredCheck
from tools.ops.research_runner.reasons import Option, shown_identifier
from tools.ops.research_runner.state import MAIN_CI_HALT, MAIN_CI_WAIT, parse_time
from tools.ops.runner_ci.routine import FIXED_SENTENCE, Kind

__all__ = [
    "Answer",
    "CLOCK_END",
    "CLOCK_WAIT",
    "MAIN_CI_FAILED_TITLE",
    "MAIN_CI_WAIT_TITLE",
    "NOTICE_LABEL",
    "NOTICE_TITLE",
    "MIRROR_TITLE",
    "PLACE_NOTICE_INTRO",
    "PLACE_NOTICE_TITLE",
    "REPRO_NOTICE_COMMAND",
    "REPRO_NOTICE_ENVIRONMENT",
    "REPRO_NOTICE_INTRO",
    "REPRO_NOTICE_MISMATCH",
    "REPRO_NOTICE_NOT_LAUNCHED",
    "REPRO_NOTICE_TITLE",
    "REPRO_NOTICE_VANISHED",
    "SCREENING_CONFIG_NOTICE_INTRO",
    "SCREENING_CONFIG_NOTICE_TITLE",
    "SCREENING_NOTICE_INTRO",
    "SCREENING_NOTICE_TITLE",
    "SCREENING_STUCK_NOTICE_INTRO",
    "SCREENING_STUCK_NOTICE_TITLE",
    "STAGE_NOTICE_INTRO",
    "STAGE_NOTICE_TITLE",
    "STORAGE_CONFIG_NOTICE_INTRO",
    "STORAGE_CONFIG_NOTICE_TITLE",
    "STORAGE_NOTICE_INTRO",
    "STORAGE_NOTICE_TITLE",
    "STEP_FAILED_NOTICE_TITLE",
    "EXEC_SEND_NOTICE_INTRO",
    "EXEC_SEND_NOTICE_TITLE",
    "LAUNCH_GIT_NOTICE_INTRO",
    "LAUNCH_GIT_NOTICE_TITLE",
    "since_line",
    "stage_notice_line",
    "storage_notice_line",
    "storage_timeout_line",
    "step_failed_body",
    "STRAY_TITLE",
    "PR_KIND_NAMES",
    "PullText",
    "REASON_HEADING",
    "SEALED_IMAGE_BEFORE_MERGE",
    "BASELINE_FAILURE_WORDS",
    "STOP_LABEL",
    "WEEKLY_LABEL",
    "WEEKLY_TITLE",
    "WeeklyCounts",
    "baseline_failure_text",
    "baseline_prereg_pull",
    "baseline_question_body",
    "baseline_question_title",
    "card_reason_lines",
    "cards_pull",
    "exec_pull",
    "final_pull",
    "fix_pull",
    "main_ci_failed_again",
    "main_ci_failed_body",
    "main_ci_passed_but_stale",
    "main_ci_resumed",
    "main_ci_wait_body",
    "main_ci_wait_failed",
    "merge_hold_text",
    "mirror_body",
    "mirror_line",
    "conversion_question",
    "missing_component_lines",
    "notice_body",
    "notice_line",
    "stray_body",
    "stray_line",
    "parse_answer",
    "place_label",
    "place_notice_line",
    "repro_notice_line",
    "screening_notice_line",
    "repro_redo_added",
    "repro_redo_refused",
    "repro_take_added",
    "repro_take_refused",
    "prereg_pull",
    "question_body",
    "question_title",
    "report_pull",
    "stall_lines",
    "stall_question",
    "weekly_body",
]

STOP_LABEL: Final = "runner-stop"
WEEKLY_LABEL: Final = "runner-weekly"
WEEKLY_TITLE: Final = "[runner] 週の要約"
#: 答えを求めない知らせの issue（D33 の決定 11・仮置き 15）。止まりの issue とは別のラベル。
NOTICE_LABEL: Final = "runner-notice"
NOTICE_TITLE: Final = "[runner] 知らせ: 迂回か確かめられなかった merge"
#: Voyager Research Engine の記録に無い目印の AWS の計算機の知らせ（D37 §5.6・仮置き 28。
#: 答えを求めない。ラベルは `NOTICE_LABEL`）。
STRAY_TITLE: Final = "[runner] 知らせ: 実行器の記録に無い AWS の計算機"
#: Mac の結果の写しの食い違いの知らせ（D40 §4.6、H9 (a)。答えを求めない。ラベルは
#: `NOTICE_LABEL`）。
MIRROR_TITLE: Final = "[runner] 知らせ: Mac の結果の写しを止めたカード"
#: 終わったカードの再現が失敗で終わった知らせ（D40 §0.5.12 の人間の決定「仮置き 2 は a」。答えを
#: 求めない。ラベルは `NOTICE_LABEL`）。
REPRO_NOTICE_TITLE: Final = "[runner] 知らせ: 終わったカードの再現が失敗で終わった"
#: その知らせの issue の本文の書き出し（行の前に置く）。
REPRO_NOTICE_INTRO: Final = (
    "終わったカード（棄却などで終わりの段に入ったカード）に残っていた元の実験の再現が、カードが"
    "終わった後に失敗で終わったか、起動の前に止まった知らせ（設計書 D40 の第0.5.12節・第8.7節、"
    "D56 の第5.9節）。結果が一致しないときだけ、再現の結果を「不一致」と記録した。元の計算と"
    "プログラムか環境が違って実行できなかった・コマンドが失敗した・途中で消えた（終了コードを"
    "書かずに処理が無くなった）・起動の前に止まったときは、結果を比べていないので記録しない"
    "（未記録のまま）。どれも、再現の予約と「実行中」の印を消した。"
    "カードの段・判定・台帳は動かさず、やり直さない。印が消えたので、Mac の結果の保存先の正本を"
    "研究の保存先（S3）に切り替える待ちは外れる。答えは要らない（Voyager Research Engine はこの "
    "issue のコメントを読まない）。開いている間は同じ issue に追記し、閉じた後に新しく起きたら"
    "新しい issue を作る。成績の数値・判定の値は書かない。"
)
#: 場所の記録を読めないカードの知らせ（D40 §8.7 の DA4。人間の決定 2026-12-13「確認 4 は 1」。
#: 答えを求めない。ラベルは `NOTICE_LABEL`）。
PLACE_NOTICE_TITLE: Final = "[runner] 知らせ: 場所の記録を読めないカード"
#: その知らせの issue の本文の書き出し（行の前に置く）。
PLACE_NOTICE_INTRO: Final = (
    "カードの場所の記録（runs/runner/state/cloud/places/<カード>.json。Mac か AWS かを固定した"
    "ファイル）を読めないカードの知らせ（設計書 D40 の第0.5.13節・第8.7節の DA0〜DA9）。読めない"
    "間、Voyager Research Engine はそのカードを Mac の枠にも AWS の台数にも 1 つ使っていると数え、"
    "起動せず、片づけでも消さない（1 歩は止めない）。そのカードの実行記録が送りの待ち行列の"
    "先頭にあると、送りが詰まり、Mac のカードの新しい起動も待つ。場所の記録を直すと、"
    "次の 1 歩から元の扱いに戻る。答えは要らない（Voyager Research Engine はこの issue のコメントを"
    "読まない）。同じカードは、読める記録に直った後にまた読めなくなるまで書き足さない。"
    "開いている間は同じ issue に追記し、閉じた後に新しく起きたら新しい issue を作る。"
    "成績の数値・判定の値は書かない。"
)


#: カードの実行の場所の表示（D40 §3.5、仮置き 6）。値はカードの場所の記録の `place`。
_PLACE_LABELS: Final = {"mac": "Mac", "aws": "AWS"}


def place_label(place: str | None) -> str:
    """場所の表示の名前（`None`・知らない値は「不明」。場所の記録を読めないとき）。"""
    return _PLACE_LABELS.get(place or "", "不明")


@dataclass(frozen=True, slots=True)
class PullText:
    branch: str
    title: str
    body: str


def _hash_lines(files: Mapping[str, bytes]) -> list[str]:
    return [f"- {path}: {hashlib.sha256(data).hexdigest()}" for path, data in sorted(files.items())]


def _routine_body(
    *,
    kind: Kind,
    card: str,
    version: int | None,
    experiment: str | None,
    at: str,
    counts: Sequence[str],
    files: Mapping[str, bytes],
) -> str:
    lines = [f"種類: {kind.value}", f"カード: {card}"]
    if version is not None:
        lines.append(f"版: {version}")
    if experiment is not None:
        lines.append(f"実験: {experiment}")
    lines += [f"時刻: {at}", f"件数: {'、'.join(counts)}", FIXED_SENTENCE, "SHA-256:"]
    lines += _hash_lines(files)
    return "\n".join(lines) + "\n"


def prereg_pull(
    *, card: str, version: int, experiment: str, at: str, trials: int, files: Mapping[str, bytes]
) -> PullText:
    """事前登録の定型 PR（`files` は足した・変えたファイル。移動の先のカードを含む）。"""
    return PullText(
        branch=f"runner/prereg-{card}-v{version}",
        title=f"[runner] {Kind.PREREG.value} {card} v{version}",
        body=_routine_body(
            kind=Kind.PREREG,
            card=card,
            version=version,
            experiment=experiment,
            at=at,
            counts=[f"試行 {trials}"],
            files=files,
        ),
    )


def cards_pull(
    *, stamp: str, cards: Sequence[str], at: str, files: Mapping[str, bytes]
) -> PullText:
    """発想役のカードだけの事前登録の定型 PR（ブランチ `runner/cards-<時刻>`）。"""
    return PullText(
        branch=f"runner/cards-{stamp}",
        title=f"[runner] {Kind.PREREG.value} cards-{stamp}",
        body=_routine_body(
            kind=Kind.PREREG,
            card=", ".join(sorted(cards)),
            version=None,
            experiment=None,
            at=at,
            counts=[f"カード {len(cards)}"],
            files=files,
        ),
    )


def exec_pull(
    *, card: str, version: int, experiment: str, at: str, lines: int, files: Mapping[str, bytes]
) -> PullText:
    """実行記録の定型 PR（ブランチ `runner/exec`。台帳の追記と数値なしの実行記録）。"""
    return PullText(
        branch="runner/exec",
        title=f"[runner] {Kind.EXEC.value} {card} v{version}",
        body=_routine_body(
            kind=Kind.EXEC,
            card=card,
            version=version,
            experiment=experiment,
            at=at,
            counts=[f"行 {lines}"],
            files=files,
        ),
    )


def final_pull(
    *,
    card: str,
    version: int,
    experiment: str,
    execution: int,
    at: str,
    lines: int,
    files: Mapping[str, bytes],
) -> PullText:
    """最終検証の台帳の行の定型 PR（ブランチ `runner/final-<実験>-<実行番号>`。仮置き 22）。"""
    return PullText(
        branch=f"runner/final-{experiment}-{execution}",
        title=f"[runner] {Kind.EXEC.value} {card} v{version}",
        body=_routine_body(
            kind=Kind.EXEC,
            card=card,
            version=version,
            experiment=experiment,
            at=at,
            counts=[f"行 {lines}"],
            files=files,
        ),
    )


def report_pull(
    *, card: str, version: int, experiment: str, at: str, files: Mapping[str, bytes]
) -> PullText:
    """一巡の報告の定型 PR（棄却・終えたカードの移動と終わり方も同じ種類。

    版 0 は実行せずに終えたカード）。
    """
    return PullText(
        branch=f"runner/report-{card}",
        title=f"[runner] {Kind.REPORT.value} {card} v{version}",
        body=_routine_body(
            kind=Kind.REPORT,
            card=card,
            version=version,
            experiment=experiment,
            at=at,
            counts=["カード 1"],
            files=files,
        ),
    )


#: 関所 1 の PR の本文の、カードの理由の欄の見出し（D47 §3.5、決定 D47-1）。
REASON_HEADING: Final = (
    "カードの理由の欄（結果を見る前にカードに書いた文。数字なし。判定には使わない）:"
)


def card_reason_lines(card: Card | None) -> list[str]:
    """関所 1 の PR の本文に写すカードの種類の札と理由の欄（D47 §3.5、決定 D47-1）。

    版 3 のカードは種類の札と 3 つの文（改行は空白にする）。版 1・2 のカードは「無い」の 1 行
    （決定 D47-P11）、カードが読めなければ「読めなかった」の 1 行。どれも数字の無い文だけ
    （理由の欄は書式の検査で数字を落とす）。
    """
    if card is None:
        return [REASON_HEADING, "- カードが読めなかった（理由の欄を写せない）"]
    if card.rationale is None or card.idea_kind is None:
        return [REASON_HEADING, "- 無い（書式の版 1・2 のカード）"]
    lines = [REASON_HEADING, f"- 案の種類: {IDEA_KINDS[card.idea_kind]}"]
    lines += [
        f"- {RATIONALE_LABELS[key]}: {' '.join(text.split())}"
        for key, text in card.rationale.items()
    ]
    return lines


#: 関所 1 の PR の本文に足す、merge の前の人間の操作（D71 第3.12節の 7）。
SEALED_IMAGE_BEFORE_MERGE: Final = (
    "【merge の前に】封印のデータを暗号化したイメージに置いているなら、暗号化したイメージを開く。"
    "閉じたままだと、最終検証は封印を使わずに止まる。最終検証が終わったら閉じる。"
)


def fix_pull(
    *,
    card: str,
    experiment: str,
    execution: int,
    at: str,
    check_lines: Sequence[str],
    reason_lines: Sequence[str] = (),
) -> PullText:
    """関所 1 の固定の記録の PR（定型でない。自動 merge を付けない。Codex を求めない。D25 §6.5）。

    `check_lines` は固定の前の検査の出力（日数・合否・理由の識別子だけ。D09 §9.11.10）。
    `reason_lines` はカードの種類の札と理由の欄（`card_reason_lines`。D47 §3.5、決定 D47-1）。
    """
    body = [
        "【何を決めるか】この候補の最終検証を始めてよいか。merge で固定時点が決まり、"
        "封印の期間を 1 つ使う（元に戻せない）。",
        f"【背景】カード {card}・実験 {experiment}・実行 {execution}・{at}。"
        "審査が「進める」になり、"
        "固定の前の機械の検査（9 項目）を通った。",
        SEALED_IMAGE_BEFORE_MERGE,
        "1. merge する（推奨） — 最終検証が始まる（関所 1。決定 143）",
        "2. merge せずに閉じる — 候補を進めずに、このカードの一巡を終える",
        "返信は不要（merge か閉じるかで答える）。成績の数値・判定の値は書いていない。",
        "",
        *((*reason_lines, "") if reason_lines else ()),
        "固定の前の検査の出力:",
        "```",
        *check_lines,
        "```",
        "",
        "本 PR は Voyager Research Engine が作った関所 1 の PR（D25 §6.5）。Codex のレビューは"
        "求めない（決定 187）。",
    ]
    return PullText(
        branch=f"candidate-fix/{experiment}-{execution}",
        title=f"[関所 1] {experiment} 実行 {execution} の候補の固定（merge = 最終検証の go）",
        body="\n".join(body) + "\n",
    )


# --- 関所 2 の問い（D25 §4.7） ----------------------------------------------------------

#: 理由ごとに、問いの背景の後に足す文。最終検証は、封印のデータを入れた暗号化したディスクイメージが
#: 閉じていると、封印を使わずに止まる（D71 第3.12節の 4、仮決定 29）。
_REASON_NOTES: Final[Mapping[str, str]] = {
    "FINAL_VALIDATION_FAILED": (
        "封印のデータを暗号化したイメージに置いているなら、閉じたままだと最終検証は始まらない"
        "（封印は使わずに止まる）。暗号化したイメージを開いてから、起動し直す答えを選ぶ。"
        "最終検証が終わったら閉じる。"
    ),
}


def question_title(reason: str, card: str | None) -> str:
    return f"[runner] 止まった: {shown_identifier(reason)} {card if card is not None else '全体'}"


#: 換算が原因の失敗の種類（記録票の `reason_kind`）の言葉。上限の超過と、レートが無い物。
_CONVERSION_LIMITS: Final = {
    "CONVERSION_STALENESS_EXCEEDED": "レートの観測が古い",
    "CONVERSION_SKEW_EXCEEDED": "2 つのレートの観測の時刻がずれている",
}
_CONVERSION_NO_RATE: Final = {
    "CONVERSION_NO_ROUTE": "換算の経路が無い",
    "CONVERSION_NO_OBSERVATION": "レートの観測が無い",
}


def conversion_question(periods: Mapping[str, Set[str]]) -> str:
    """`CONVERSION_STALE` の問い（D25 §4.6・§4.7）。`periods` は理由の種類ごとの期間の集まり。

    原因を、上限の超過・レートが無い・記録が無く確かめられない、に分けて言う。書くのは種類と期間の
    数だけ（日付・値・識別子は書かない）。
    """

    def part(words: Mapping[str, str]) -> tuple[int, str]:
        found = [(words[kind], periods[kind]) for kind in words if periods.get(kind)]
        total = len(set().union(*(names for _, names in found)))
        return total, "、".join(f"{word} {len(names)}" for word, names in found)

    lines = []
    count, kinds = part(_CONVERSION_LIMITS)
    if count:
        lines.append(
            f"円への換算の上限を超えて失敗したバックテストの期間が {count} ある（{kinds}）"
        )
    count, kinds = part(_CONVERSION_NO_RATE)
    if count:
        lines.append(
            f"円への換算のレートが無くて失敗したバックテストの期間が {count} ある（{kinds}）"
        )
    known = {*_CONVERSION_LIMITS, *_CONVERSION_NO_RATE}
    unknown = set().union(*(names for kind, names in periods.items() if kind not in known))
    if unknown:
        lines.append(
            f"データの誤りで失敗したバックテストの期間が {len(unknown)} あり、原因の記録が"
            "無いので、円への換算が原因かを確かめられない"
        )
    return (
        "。".join(lines) + "。この版の結果を分析・報告に使う前に止めた（失敗したバックテストも"
        "試行に数える）。このカードをどうするか"
    )


def missing_component_lines(reason_id: str, missing: str | None) -> list[str]:
    """分析役が規則で決められない判断で止まったときに、問いの背景の後に足す行（D49 §5.5 の 3、
    決定 D49-P9、D49 実装 PR 2 の選択 3）。

    1 行目は分析役の理由の識別子（例: 部品の不足 `NEEDS_COMPONENT`）。2 行目は、
    Voyager Research Engine が受け取った足りない部品の文（数字なし）があるときだけ。理由の識別子が
    空なら何も足さない。
    """
    if not reason_id:
        return []
    lines = [f"分析役の理由: {reason_id}"]
    if missing:
        lines.append(f"足りない部品: {missing}")
    return lines


def question_body(
    *,
    question: str,
    reason: str,
    card: str | None,
    stage: str,
    version: int | None,
    at: str,
    options: Sequence[Option],
    appendix: Sequence[str] = (),
    place: str | None = None,
) -> str:
    """無人運転の取り決め §2 の様式の問い（背景はカード・場所・段・版・時刻・理由の識別子だけ）。

    `appendix` は背景の後に足す行（ディスク不足の問いの消してよい候補の一覧。名前・大きさ・件数
    だけ。D32 の決定 5）。`place` はカードの実行の場所の表示（`place_label`。D40 §3.5、仮置き 6。
    `None` なら書かない）。
    """
    background = [
        f"カード {card}" if card is not None else "全体",
        *([f"場所 {place}"] if place is not None else []),
        stage,
        *([f"版 {version}"] if version else []),
        at,
        shown_identifier(reason),
    ]
    lines = [f"【何を決めるか】{question}", f"【背景】{'・'.join(background)}", *appendix]
    if (note := _REASON_NOTES.get(reason)) is not None:
        lines.append(note)
    lines += [
        f"{index}. {option.label} — {option.impact}" for index, option in enumerate(options, 1)
    ]
    lines.append(
        "返信は番号だけで可。「他:」で始めれば自由記述を受け付ける（Voyager Research Engine は"
        "自由記述を読めないので、止まったまま司令塔・設計役の作業になる）。"
    )
    return "\n".join(lines) + "\n"


# --- 比較の基準（D45 §5.2 の表 2-B。実装 A-2） -----------------------------------------------


def baseline_prereg_pull(
    *, baseline: str, at: str, trials: int, files: Mapping[str, bytes]
) -> PullText:
    """比較の基準の実験の事前登録の定型 PR（ブランチ `runner/baseline-<基準の実験>`。通知 A2-N2）。
    本文の型はカードの事前登録と同じ（「カード」の項目に基準の実験の識別子を書く）。"""
    return PullText(
        branch=f"runner/baseline-{baseline}",
        title=f"[runner] {Kind.PREREG.value} {baseline} v1",
        body=_routine_body(
            kind=Kind.PREREG,
            card=baseline,
            version=1,
            experiment=baseline,
            at=at,
            counts=[f"試行 {trials}"],
            files=files,
        ),
    )


#: 基準の試みが失敗・中断した理由の平易な言葉（B4 の問いと状態の表示に使う。仮置き A2-Q4）。
BASELINE_FAILURE_WORDS: Final = {
    "RUN_FAILED": "バックテストが失敗した・途中で消えた",
    "RUN_OVER_ESTIMATE": "見積りの 2 倍の時間を超えたので止めた",
    "TOOL_FAILURE": "ツールの失敗が 2 回続いた（git・GitHub・AWS・データの検査など）",
    "CI_FAILED": "事前登録の PR が自動の検査に 2 回落ちた、または閉じられた",
    "MERGE_STALLED": "事前登録の PR が merge されないまま時間が過ぎた",
    "BASELINE_PREREG_REJECTED": (
        "作った実験設定が読込・全試行のコンパイル・準備の検査のどれかに通らない"
    ),
    "VERSION_DIR_CONFLICT": "結果のフォルダの中身が記録と食い違った",
    "RUN_ARTIFACT_CONFLICT": "結果の保存先に、ほかの起動の物があった",
}


def baseline_failure_text(reason: str) -> str:
    """失敗の理由の平易な言葉（表に無い理由は識別子のまま。言い換えを推し量らない）。"""
    return BASELINE_FAILURE_WORDS.get(reason, reason)


def baseline_question_title(baseline: str) -> str:
    return f"[runner] 比較の基準を作れない {baseline}"


def baseline_question_body(
    *, baseline: str, symbol: str, place: str | None, at: str, failures: Sequence[Mapping[str, str]]
) -> str:
    """B4 の問い（D45 §5.2 の表 2-B。仮置き A2-Q4）。Voyager Research Engine は止まっていないことを
    先に書く。"""
    lines = [
        "【何を決めるか】比較の基準（同じ通貨のカードと並べて比べる単純なブレイクアウトの戦略の"
        f"バックテスト）を、{symbol} の分だけ 2 回続けて作れなかった。もう一度作るか、作らずに"
        "置くかを決める。",
        "【止まっているもの】ありません。カードの取り出しと一巡はそのまま続きます。この通貨の"
        "カードのレポートの比べの欄は「基準が作れない」になります。",
        f"【背景】基準の実験 {baseline}・場所 {place_label(place)}・{at}",
        "【失敗した試み】",
        *(
            f"- {item.get('at', '')} {baseline_failure_text(str(item.get('reason', '')))}"
            for item in failures
        ),
        "1. もう一度作る（推奨） — 次にこの通貨のカードを取り出す前に、1 回だけ作り直す。"
        "また失敗したら、この形でもう一度問う。",
        "2. 作らずに置く — この鍵の基準は作らない。カードのレポートの比べの欄は「基準が作れない」"
        "のまま。研究ポリシー・定義・データが変わって別の鍵になれば、そのときは新しく作る。",
        "返信は番号だけで可。",
    ]
    return "\n".join(lines) + "\n"


def repro_take_added(*, job: str, options: Sequence[Option]) -> str:
    """再現の仕事の食い違いの止まり（印の無いまま立った止まり）に、答え 3「1 回目の再現の結果を
    採って続ける」を足したと書く追記（D37 §5.3.8 の確認 4。1 回だけ書く）。"""
    lines = [
        "追記: この止まりは元の実験の再現の仕事（外の仕事 "
        f"{job}）の版のフォルダの食い違いなので、答えを 1 つ足す（D37 §5.3.8）。"
        "答えの番号を次のとおりに改める（1・2 は変えない）:",
        *(f"{index}. {option.label} — {option.impact}" for index, option in enumerate(options, 1)),
        "3 を選ぶ前に、食い違った物の名前（done.json の食い違いの欄）が分析メモだけかを確かめる"
        "（実行器は名前を読まない）。",
    ]
    return "\n".join(lines)


def repro_take_refused(*, job: str, problems: Sequence[str]) -> str:
    """答え 3「1 回目の再現の結果を採って続ける」を当てなかった理由（D37 §5.3.8 の確認 5。答え
    1 つにつき 1 回書く。文末の次に取れる答えは仮置き 5 の人間の決定 2026-12-14）。"""
    return (
        f"答え 3（1 回目の再現の結果を採って続ける）は当てなかった。止まりは残る。"
        f"1 回目の再現の仕事 {job} の記録: {'；'.join(problems)}。"
        "答え 1・2 は今のまま使える。もう一度 3 と書けば確かめ直す"
    )


def repro_redo_added(*, options: Sequence[Option]) -> str:
    """環境違いで止まった再現の、答えが 2 つの古い止まりに、答え 3「元のプログラムで再現をやり直す」
    を足したと書く追記（D56 §6.4。1 回だけ書く）。"""
    lines = [
        "追記: この止まりは、結果が違ったのではなく、元の計算とプログラム・依存・環境のどれかが"
        "違って再現を走らせられなかった物なので、答えを 1 つ足す（D56 §6.4）。答えの番号を次の"
        "とおりに改める（1・2 は変えない。この追記より前に書かれた「3」は読まない）:",
        *(f"{index}. {option.label} — {option.impact}" for index, option in enumerate(options, 1)),
    ]
    return "\n".join(lines)


def repro_redo_refused(problems: Sequence[str]) -> str:
    """答え 3「元のプログラムで再現をやり直す」を当てなかった理由（D56 §6.1。答え 1 つにつき
    1 回書く）。"""
    return (
        "答え 3（元のプログラムで再現をやり直す）は当てなかった。止まりは残る。"
        f"理由: {'；'.join(problems)}。"
        "答え 1・2 は今のまま使える。もう一度 3 と書けば確かめ直す"
    )


#: 「合格なのに merge されない」の時計（D33 の仮置き 4・14）: 終わりの時計（決定 3）と待ちの時計
#: （決定 10）。
CLOCK_END: Final = "end"
CLOCK_WAIT: Final = "wait"

#: Voyager Research Engine が merge を頼む PR の種類の名前（D33 第3.9節の表の行の名前。
#: `MERGE_STALLED` の問い）。
PR_KIND_NAMES: Final = {
    "prereg": "事前登録",
    "report": "一巡の報告",
    "done": "終わり・棄却",
    "final": "最終検証の台帳",
    "exec": "実行記録",
    "cards": "発想役のカード",
}

_REQUIRED_WORDS: Final = {
    RequiredCheck.READY: "合格",
    RequiredCheck.PENDING: "まだ（待ち・実行中）",
    RequiredCheck.MISSING: "まだ（一覧に無い）",
    RequiredCheck.FAILED: "落ち",
    RequiredCheck.STALE_FAILURE: "合格（同じ名前の取り消し以外の古い落ちが残る）",
}


def stall_question(*, clock: str, number: int, minutes: int) -> str:
    """`MERGE_STALLED` の【何を決めるか】（止まった時計で分ける。D33 §3.6）。"""
    if clock == CLOCK_WAIT:
        return (
            f"必須の検査が待ち・実行中のまま {minutes} 分終わらず、PR #{number} が merge されて"
            "いない。止めたまま原因を調べるか"
        )
    return (
        f"検査は終わって落ちと読めていないのに、PR #{number} が {minutes} 分 merge されていない。"
        "止めたまま原因を調べるか"
    )


def stall_lines(
    *,
    clock: str,
    number: int,
    kind: str,
    head: str | None,
    required: Sequence[tuple[str, RequiredCheck]],
    mergeable: bool,
    auto_merge: bool,
    merge_state: str | None,
    asked: int,
    refusal: str | None,
    not_asked: str | None = None,
) -> list[str]:
    """`MERGE_STALLED` の問いの背景の後に足す行（D33 §3.6）。成績の数値・判定の値は書かない。

    `not_asked` は、merge できると読めても Voyager Research Engine が頼まない理由（開き直された PR・
    出来事の歴史を読めない。後片付けの PR）。必須の検査に古い落ちが残る PR でも書く
    （D33 第15.4節の 1）。
    """
    which = (
        "検査が終わらない（待ち・実行中が 90 分。待ちの時計）"
        if clock == CLOCK_WAIT
        else "検査は終わったが merge されない（30 分。終わりの時計）"
    )
    reads = "、".join(f"{name} = {_REQUIRED_WORDS[verdict]}" for name, verdict in required)
    if mergeable and not_asked:
        readable = f"読めた（実行器は merge を頼まない: {not_asked}）"
    elif mergeable:
        readable = "読めた（実行器は merge を頼んだ）"
    else:
        problems = [name for name, verdict in required if verdict is not RequiredCheck.READY]
        readable = f"読めない（{'、'.join(problems) or '必須の検査の読みが無い'}）"
        if not_asked and any(verdict is RequiredCheck.STALE_FAILURE for _, verdict in required):
            readable += f"。実行器は merge を頼まない: {not_asked}"
    return [
        f"止まった時計: {which}",
        f"PR: #{number}（{PR_KIND_NAMES.get(kind, kind)}）・head {(head or '不明')[:7]}",
        f"必須の検査の読み: {reads or '無い'}",
        f"merge できると読めたか: {readable}",
        "自動 merge の"
        f"指定: {'あり（Voyager Research Engine は指定しない）' if auto_merge else 'なし'}",
        f"GitHub の merge の可否の表示（mergeStateStatus）: {merge_state or '読めない'}",
        f"Voyager Research Engine が merge を頼んだ回数: {asked}"
        + (f"・最後の拒否の文の最初の 1 行: {refusal}" if refusal else ""),
    ]


def notice_line(*, pr: int, commit: str, at: str, why: str) -> str:
    """知らせの issue の 1 行（PR の番号・merge のコミットの先頭 7 桁・時刻・理由。仮置き 15）。"""
    return f"- PR #{pr}・merge のコミット {commit[:7]}・{at}・{why}"


def stray_line(*, instance: str, state: str, job: str | None, at: str) -> str:
    """取り残しの知らせの 1 行（計算機の識別子・状態・仕事の識別子のタグ・見つけた時刻）。"""
    return f"- 計算機 {instance}・状態 {state}・仕事の識別子のタグ {job or '（無い）'}・{at}"


def mirror_line(*, card: str, count: int, at: str) -> str:
    """写しの食い違いの知らせの 1 行（カードの名前・食い違った物の数・時刻だけ。人間の確認 5 の
    1。物の名前は Voyager Research Engine の状態の下の層 2 の記録 `mirrored_results/<カード>.json`
    の `conflict`）。"""
    return f"- カード {card}・食い違った物 {count} 個・{at}"


#: 事前スクリーニングの設定（`configs/runner/screening.yaml`）の形が違うので、カードを
#: 取り出していない知らせ（答えを求めない。ラベルは `NOTICE_LABEL`）。
SCREENING_CONFIG_NOTICE_TITLE: Final = (
    "[runner] 知らせ: 前さばきの設定の形が違うので取り出していない"
)
SCREENING_CONFIG_NOTICE_INTRO: Final = (
    "事前スクリーニングの設定（configs/runner/screening.yaml）の形が違う（知らないキー・表示だけ"
    "以外の扱い・線の値・読めない YAML など）ので、Voyager Research Engine は新しいカードを"
    "取り出していない知らせ（設計書 D46 の第8.2節。口ごとの上限の設定 intake.yaml の壊れた形と"
    "同じ扱い）。実行中のカードは進む。設定を直す PR を merge すると、次の 1 歩から取り出しが戻る。"
    "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。"
    "同じ中身のファイルには 1 回だけ書く。"
)
#: 事前スクリーニング（D46）が 2 回続けて失敗し、そのカードを事前スクリーニングなしで起動待ちへ
#: 進めた知らせ（決定 D46-P14。答えを求めない。ラベルは `NOTICE_LABEL`）。
SCREENING_NOTICE_TITLE: Final = "[runner] 知らせ: 前さばきなしで起動待ちへ進めたカード"
#: その知らせの issue の本文の書き出し（行の前に置く）。
SCREENING_NOTICE_INTRO: Final = (
    "事前スクリーニング（カードの版 1 のバックテストの前に、エントリーの合図の後の値動きを同じ"
    "条件のランダムな時刻と比べる検査。判定に使わない表示だけ。設計書 D46）が 2 回続けて失敗した"
    "（終了コードが 0 でない・途中で消えた・時間の上限（見積りの 2 倍）を超えて止めた・成果物が"
    "読めない）か、起動できなかった（空きディスクが足りないなど）ので、そのカードを"
    "事前スクリーニングなしで起動待ちへ進めた知らせ（決定 D46-P14）。事前スクリーニングは"
    "見込みを確かめる補助なので、事前スクリーニングの不具合で研究を止めない。"
    "Voyager Research Engine の全体の失敗の連続の数えと棄却の連続の数えには入れていない。"
    "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。"
    "開いている間は同じ issue に追記し、閉じた後に新しく起きたら新しい issue を作る。成績の数値・"
    "判定の値は書かない。"
)

#: 段の比較（D45 §22）の、答えの要らない知らせ（ラベルは `NOTICE_LABEL`）。
STAGE_NOTICE_TITLE: Final = "[runner] 知らせ: 段の比較を進められない所がある"
STAGE_NOTICE_INTRO: Final = (
    "段の比較（カードの戦略から入る条件だけを減らした戦略を実行し、足した条件が何を変えたかを表に"
    "並べる。判定に使わない表示だけ。設計書 D45）で、次のどれかが起きた知らせ: 段を 2 時間より長く"
    "起動できずに待っている・段を起動する設定（configs/runner/stages.yaml）を読めない・止めた段が終わら"
    "ない・作業用のフォルダを消せない・表かレポートを作れなかった。待っている間、そのカードの分析は"
    "始まらない。表を作れなかったカードは、表なしで分析へ進めた。答えは要らない（Voyager Research "
    "Engine はこの issue のコメントを読まない）。開いている間は同じ issue に追記する。成績の数値・"
    "判定の値は書かない。"
)


#: 研究が使うディスクの量が目安を超えた知らせ（D70 §3.3、仮決定 6。答えを求めない。ラベルは
#: `NOTICE_LABEL`）。
STORAGE_NOTICE_TITLE: Final = "[runner] 知らせ: 研究が使うディスクの量が目安を超えた"
STORAGE_NOTICE_INTRO: Final = (
    "研究が使うディスクの量か、版のディレクトリの数が、目安（configs/runner/storage.yaml）を"
    "超えたか、測れなかった知らせ（設計書 D70 の第3.2節・第3.3節）。Voyager Research Engine が"
    "1 日 1 回測る。研究は止めず、この知らせをきっかけに何かを消すこともない。"
    "「残している run の詳細」は、"
    "runs/<run_id>/（バックテスト 1 回ごとの出力）のうち、進行中のカードの分を除いた物で、候補の"
    "カード・比較の基準・失敗した版の出力などが入る。減らすときは、人間が要らない物を選んで消す。"
    "版のディレクトリの数が超えたら、まとめる実装（D70 の第3.2節）を入れる時期である。"
    "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。項目ごとに"
    "1 回だけ書き、目安の下に戻った後にまた超えたら、もう 1 行書く。成績の数値・判定の値は"
    "書かない。"
)


#: その目安の設定の形が違う知らせ（D70 の仮決定 26。答えを求めない。ラベルは `NOTICE_LABEL`）。
STORAGE_CONFIG_NOTICE_TITLE: Final = (
    "[runner] 知らせ: ディスクの量の目安の設定の形が違うので測っていない"
)
STORAGE_CONFIG_NOTICE_INTRO: Final = (
    "研究が使うディスクの量の目安の設定（configs/runner/storage.yaml）の形が違う（知らないキー・"
    "足りないキー・1 以上の整数でない値・読めない YAML など）ので、Voyager Research Engine は"
    "ディスクの量を測っていない知らせ（設計書 D70 の第3.3節・第8.2節）。"
    "その間は、目安を超えても知らせが出ない。研究は止めていない。"
    "設定を直す PR を merge すると、次の 1 歩から測る。"
    "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。"
    "同じ中身が続く間は 1 回だけ書く。"
)


#: 終わったカードの再現の知らせの行の「何が起きたか」（D40 §0.5.12、D56 §5.9 の決定 11）。
REPRO_NOTICE_VANISHED: Final = "途中で消えた（未記録のまま）"
REPRO_NOTICE_MISMATCH: Final = "結果が一致しない（「不一致」と記録）"
REPRO_NOTICE_ENVIRONMENT: Final = "環境が違い、実行できなかった（未記録のまま）"
REPRO_NOTICE_COMMAND: Final = "コマンドが失敗した（未記録のまま）"
REPRO_NOTICE_NOT_LAUNCHED: Final = "起動の前に止まり、実行しなかった（未記録のまま）"


def repro_notice_line(*, card: str, what: str, at: str) -> str:
    """終わったカードの再現の知らせの 1 行（カードの名前・何が起きたか（上の `REPRO_NOTICE_*`）・
    時刻だけ。形は写しの食い違いの知らせの行 `mirror_line` にそろえる。終了コードの値は
    書かない）。"""
    return f"- カード {card}・{what}・{at}"


def place_notice_line(*, card: str, at: str) -> str:
    """場所の記録を読めないカードの知らせの 1 行（カードの名前・読めないこと・時刻だけ。形は写しの
    食い違いの知らせの行 `mirror_line` にそろえる）。"""
    return f"- カード {card}・場所の記録を読めない・{at}"


def mirror_body(lines: Sequence[str]) -> str:
    """写しの食い違いの知らせの issue の本文（答えを求めない。D40 §4.6、H9 (a)）。"""
    return (
        "Mac のカードの結果のファイル（版のディレクトリ）を研究の保存先（S3）に写す途中で、"
        "Voyager Research Engine が自分で写していない別の中身の物が S3 にあったので、そのカードの"
        "写しだけを止めた知らせ（設計書 D40 の第4.6節）。カードは進み、結果は手元に残る（手元が"
        "正本のまま。S3 を正本に切り替えない）。試行と台帳の行を結ぶ記録（束縛の記録）の写しは"
        "止めていない。Voyager Research Engine は S3 の物を書き換えも消しもしない。人間が S3 の物と"
        "手元を、名前と中身の指紋（SHA-256。中身から計算する値で、同じ中身なら同じ値）で見比べ、"
        "S3 の物を消すか手元と同じ中身にすれば、次の 1 歩で写しが続く。"
        "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。"
        "開いている間は同じ issue に追記し、閉じた後に新しく止めたら"
        "新しい issue を作る。成績の数値・判定の値は書かない。\n\n" + "\n".join(lines) + "\n"
    )


def stray_body(lines: Sequence[str]) -> str:
    """取り残しの知らせの issue の本文（答えを求めない。D37 §5.6・仮置き 28）。"""
    return (
        "目印（Project=odyssey-compute）のある AWS の計算機のうち、Voyager Research Engine の外の"
        "仕事の記録（runs/runner/state/cloud/jobs/）に無いものの知らせ（D37 §5.6・§7、仮置き 28）。"
        "Voyager Research Engine は消さず、止まらずに進んでいる。人間が手で出した仕事（手で "
        "1 本出すツール）や AWS の上の検証なら、そのままでよい。心当たりが無ければ、AWS の画面で"
        "確かめて人間が消す。どの計算機も自分の電源を切る予約で消える（D37 の仮置き 27）。"
        "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。"
        "開いている間は同じ issue に追記し、閉じた後に新しく見つけたら新しい issue を作る。"
        "成績の数値・判定の値は書かない。\n\n" + "\n".join(lines) + "\n"
    )


def notice_body(line: str) -> str:
    """知らせの issue の本文（答えを求めない。D33 の決定 11・仮置き 15）。"""
    return (
        "Voyager Research Engine が頼んで入った merge のうち、main の規則の評価の記録で「迂回"
        "（bypass）でなかった」ことを merge から 1 時間のうちに確かめられなかったものの知らせ"
        "（D33 の決定 11）。Voyager Research Engine は止まらずに進んでいる。"
        "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。"
        "開いている間は同じ issue に 1 行ずつ追記し、閉じた後に新しく起きたら新しい issue を作る。"
        "成績の数値・判定の値は書かない。\n\n" + line + "\n"
    )


#: main の全部のテストが落ちた・結果が長く出ない知らせの題（D33 第14.8節。ラベルは
#: `NOTICE_LABEL`。結果が出たら Voyager Research Engine が閉じる）。
MAIN_CI_FAILED_TITLE: Final = "[runner] 知らせ: main の全部のテストが落ちたので、merge を止めた"
MAIN_CI_WAIT_TITLE: Final = (
    "[runner] 知らせ: main の全部のテストの結果が出ないので、merge を待っている"
)
_JST: Final = ZoneInfo("Asia/Tokyo")
#: merge を控えている理由の短い言葉（D33 第14.9節。画面・状態のコマンド・週の要約で同じ）。
_HOLD_WORDS: Final = {
    MAIN_CI_HALT: "main のテストが落ちた",
    MAIN_CI_WAIT: "main の結果を待っている",
}


def merge_hold_words(hold: str) -> str:
    return f"控えている（{_HOLD_WORDS.get(hold, hold)}）"


def merge_hold_text(hold: str, *, launch_waits_record: bool) -> str:
    """画面と状態のコマンドの 1 行（後ろの文は、実行記録の PR が開いている間だけ）。"""
    tail = "。計算の記録の PR を待っていて、新しい計算は始まらない" if launch_waits_record else ""
    return merge_hold_words(hold) + tail


def _launch_line(waits: bool) -> str:
    """知らせの「新しい計算」の行（issue を作った時点のもの）。"""
    if waits:
        return "- 新しい計算: 計算の記録の PR が入るのを待っていて、始まりません"
    return (
        "- 新しい計算: 今は始められます。計算が 1 本終わって記録の PR が出ると、"
        "再開まで始まらなくなります"
    )


def _jst(at: str) -> str:
    return parse_time(at).astimezone(_JST).strftime("%Y-%m-%d %H:%M JST")


def main_ci_failed_body(cause: Mapping[str, Any], *, launch_waits_record: bool) -> str:
    """落ちの知らせの本文（D33 第14.8節。`cause` は状態の原因の実行）。"""
    return "\n".join(
        [
            "main の全部のテストの実行が落ちました。Voyager Research Engine は、"
            "定型 PR（Voyager Research Engine が作り、CI の検査だけで入る PR）の merge を頼むのを"
            "止めています。",
            "",
            f"- 落ちた実行: {cause['url']}（番号 {cause['number']}、main の版 "
            f"{str(cause['head'])[:7]}、終わった時刻 {_jst(str(cause['finished_at']))}）",
            "- 止めているもの: 定型 PR の merge だけ。実行中の計算と PR の作成は続きます。",
            _launch_line(launch_waits_record),
            "- お願い: Claude のセッションに「main の落ちを直して」と頼んでください。元に戻さず、"
            "直す PR を出します。",
            "- 外れ方: この実行の再実行か、これより新しい main の全部のテストが合格すると、"
            "自動で外れてこの issue を閉じます。",
            "",
            "この issue への答えは要りません（Voyager Research Engine はコメントを読みません）。",
            "",
        ]
    )


def main_ci_wait_body(
    *, minutes: int, why: str, last: Mapping[str, Any] | None, launch_waits_record: bool
) -> str:
    """長い待ちの知らせの本文（D33 第14.8節。`last` は最後に読めた実行）。"""
    hours, rest = divmod(minutes, 60)
    span = f"{hours} 時間" + (f" {rest} 分" if rest else "")
    seen = (
        "無し"
        if last is None
        else f"{last['url']}（番号 {last['number']}、"
        f"終わった時刻 {_jst(str(last['finished_at']))}）"
    )
    return "\n".join(
        [
            f"main の全部のテストの新しい結果を {span} 待っています。Voyager Research Engine は、"
            "定型 PR の merge を頼まずに待っています（落ちたのではありません）。",
            "",
            f"- 待っている理由: {why}",
            f"- 最後に読めた結果: {seen}",
            _launch_line(launch_waits_record),
            "- 見る所: GitHub の Actions の画面で、main の「CI」が起動しているか、止まって"
            "いないか。",
            "",
            "新しい結果が出ると、自動で再開してこの issue を閉じます。この issue への答えは"
            "要りません（Voyager Research Engine はコメントを読みません）。",
            "",
        ]
    )


def main_ci_failed_again(cause: Mapping[str, Any]) -> str:
    return (
        f"追記: 新しい実行 {cause['url']}（番号 {cause['number']}、main の版 "
        f"{str(cause['head'])[:7]}）も落ちた。止まりはそのまま。"
    )


def main_ci_resumed(run: Mapping[str, Any]) -> str:
    return f"追記: 実行 {run['url']}（番号 {run['number']}）が合格した。merge の頼みを再開した。"


def main_ci_passed_but_stale(run: Mapping[str, Any]) -> str:
    return (
        f"追記: 実行 {run['url']}（番号 {run['number']}）が合格した。その後に main が進んでいて"
        "結果が古いので、次の結果が出るまで merge を待っている。"
    )


def main_ci_wait_failed(cause: Mapping[str, Any]) -> str:
    return (
        f"追記: 実行 {cause['url']}（番号 {cause['number']}）が落ちた。"
        "落ちの知らせの issue に移る。"
    )


@dataclass(frozen=True, slots=True)
class Answer:
    comment: str
    number: int
    at: str


_NUMBER_ONLY: Final = re.compile(r"[1-9]")


def parse_answer(body: str, *, choices: int) -> int | None:
    """本文が番号 1 つだけ（前後の空白は許す）なら番号、そうでなければ `None`。

    「他:」で始まる自由記述も `None`（答えとして扱わない）。
    """
    text = body.strip()
    if _NUMBER_ONLY.fullmatch(text) is None:
        return None
    number = int(text)
    return number if 1 <= number <= choices else None


# --- 週の要約（D25 §7） ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WeeklyCounts:
    taken_human: int = 0
    taken_ai: int = 0
    #: 取り出したカードの場所ごとの数（出来事 `card_taken` の `place`。D40 §3.5、仮置き 6）。
    #: 場所を書いていない古い出来事は数えない。`None`・空なら行の文はいまのまま。
    taken_places: Mapping[str, int] | None = None
    finished: int = 0
    rejected: int = 0
    queue_human: int = 0
    queue_ai: int = 0
    runs_done: int = 0
    runs_failed: int = 0
    runs_paused: int = 0
    run_hours: float = 0.0
    gate_pass: int = 0
    gate_fail: int = 0
    entrance_pass: int = 0
    entrance_fail: int = 0
    review_advance: int = 0
    review_not: int = 0
    review_deferred: int = 0
    stops_new: Mapping[str, int] | None = None
    stops_waiting: int = 0
    #: 答え待ちのうち、AWS の起動だけを止めている理由の数（`CLOUD_BUDGET`。全体の停止ではない。
    #: D40 §3.3.1）。0 なら行の文はいまのまま。
    stops_waiting_aws_launch: int = 0
    ideator_runs: int = 0
    cards_written: int = 0
    cards_discarded: int = 0
    #: その週に受け取った兄弟のカードの組と枚数（D47 §11.5 の PR4-18。書いたカードの内数）。
    sibling_groups: int = 0
    sibling_cards: int = 0
    #: 捨てたカードの理由ごとの件数（D47 §9。識別子は `ideas.DISCARD_REASONS`）。理由を書いていない
    #: 古い出来事の分は「理由の記録なし」に出す。
    discard_reasons: Mapping[str, int] | None = None
    #: main の AI のカードの発想の種類ごとの数（D47 §5.3 の 3 の (b)。兄弟は 1 つ）。`None` なら 0。
    idea_kinds: Mapping[str, int] | None = None
    #: その週に受け取った書けない種類と足りない部品の文（D47 §5.4。受け取った順）と、形が合わず
    #: 使わなかった記録の数。各要素は（発想役の起動の識別子, 種類, 足りない部品の文）。
    #: 起動の識別子は行の末尾に添える（D49 §5.5 の 1・第8.1節の 7a、実装 PR 2 の選択 4）。
    unwritable: tuple[tuple[str, str, str], ...] = ()
    unwritable_rejected: int = 0
    disk_free_gb: float = 0.0
    deleted_files: int = 0
    deleted_gb: float = 0.0
    four_weeks: bool = False
    needs_declaration: int = 0
    #: merge の後の検証（D33 の決定 6・11、仮置き 6）: 迂回だった・確かめられなかった件数。
    merges_bypassed: int = 0
    merges_unverified: int = 0
    #: main の実行の見張り（D33 の決定 23・仮置き 25）: 止まった・待ちに入った件数と、書いた時点で
    #: merge を控えている理由（`GlobalState.merge_hold`）、新しい計算が実行記録の PR を
    #: 待っているか。
    main_ci_failed: int = 0
    main_ci_waited: int = 0
    merge_hold: str | None = None
    launch_waits_record: bool = False
    #: AWS の月の費用の数え（D37 §12 の順 7。Voyager Research Engine に AWS の口があるときだけ。
    #: ドル）。`None` なら行を出さない（いまの動き）。
    cloud_month: str | None = None
    cloud_used_usd: float = 0.0
    cloud_reserved_usd: float = 0.0
    cloud_storage_usd: float = 0.0
    cloud_budget_usd: float = 0.0
    #: その週に研究の保存先（S3）で自動で消した物の数と大きさ（D37 の仮置き 33）。
    s3_deleted_files: int = 0
    s3_deleted_gb: float = 0.0


_DISCARD_ORDER: Final = {reason: index for index, reason in enumerate(DISCARD_REASONS)}


def _discard_breakdown(counts: WeeklyCounts) -> str:
    """捨てたカードの理由ごとの件数（D47 §9。0 枚なら何も足さない）。"""
    if not counts.cards_discarded:
        return ""
    given = counts.discard_reasons or {}
    parts = [
        f"{DISCARD_LABELS.get(reason, reason)} {value}"
        for reason, value in sorted(
            given.items(), key=lambda item: (_DISCARD_ORDER.get(item[0], 99), item[0])
        )
        if value
    ]
    unknown = counts.cards_discarded - sum(given.values())
    if unknown > 0:
        parts.append(f"理由の記録なし {unknown}")
    return f"（{'・'.join(parts)}）" if parts else ""


def _idea_kinds(kinds: Mapping[str, int]) -> str:
    """発想役の行に足す種類ごとの数（D47 §5.3 の 3 の (b)。件数と種類の名前だけ）。"""
    counted = "・".join(f"{name} {kinds.get(kind, 0)}" for kind, name in IDEA_KINDS.items())
    return f"、種類ごとの数（main の AI のカード。兄弟は 1 つ）{counted}"


def _unwritable_lines(counts: WeeklyCounts) -> list[str]:
    """その週の書けない種類と足りない部品の文（D47 §5.4。数字なしの文）。各行の末尾に、
    その文を書いた発想役の起動の識別子を添える（D49 §5.5 の 1。集める側が同じ起動の重複を
    1 にまとめる）。"""
    rejected = (
        f"（形が合わず使わなかった記録 {counts.unwritable_rejected}）"
        if counts.unwritable_rejected
        else ""
    )
    if not counts.unwritable:
        return [f"書けなかった種類: なし{rejected}"]
    lines = [f"書けなかった種類: {len(counts.unwritable)} 件{rejected}"]
    lines += [
        f"- {IDEA_KINDS.get(kind, kind)}: 足りない部品 {missing}（発想役の起動 {launch}）"
        for launch, kind, missing in counts.unwritable
    ]
    return lines


def weekly_body(*, start: str, end: str, counts: WeeklyCounts) -> str:
    """週の要約のコメント（型どおり。件数・時間・合否だけ）。"""
    stops = counts.stops_new or {}
    stop_items = "、".join(f"{key} {value}" for key, value in sorted(stops.items())) or "なし"
    waiting = f"答え待ち {counts.stops_waiting}"
    if counts.stops_waiting_aws_launch:
        waiting += (
            f"（うち AWS の起動だけの止まり {counts.stops_waiting_aws_launch}。"
            "全体の停止ではなく、Mac のカード・エージェント・発想役は続く）"
        )
    taken = counts.taken_human + counts.taken_ai
    places = ""
    if counts.taken_places:
        # 場所ごとの数（D40 §3.5）。場所を書いていない古い出来事の分は「記録なし」に出す。
        parts = [
            f"{label} {counts.taken_places.get(place, 0)}" for place, label in _PLACE_LABELS.items()
        ]
        unknown = taken - sum(counts.taken_places.values())
        if unknown > 0:
            parts.append(f"記録なし {unknown}")
        places = f"／場所 {'・'.join(parts)}"
    hold = "控えていない" if counts.merge_hold is None else merge_hold_words(counts.merge_hold)
    launches = (
        "計算の記録の PR を待っていて始まらない" if counts.launch_waits_record else "始められる"
    )
    lines = [
        f"週: {start}〜{end}",
        f"カード: 取り出した {taken}（人間 {counts.taken_human}・"
        f"AI {counts.taken_ai}{places}）、終えた {counts.finished}、棄却 {counts.rejected}、"
        f"仮説カードキュー 人間 {counts.queue_human}・AI {counts.queue_ai}",
        f"実験: 完了 {counts.runs_done}、失敗 {counts.runs_failed}、一時停止 {counts.runs_paused}、"
        f"計算時間 合計 {counts.run_hours:.1f} 時間",
        f"関門（段 8）: 合格 {counts.gate_pass}、不合格 {counts.gate_fail}",
        f"審査の入口: 通った {counts.entrance_pass}、通らない {counts.entrance_fail}／審査: 進める "
        f"{counts.review_advance}、進めない {counts.review_not}、保留 {counts.review_deferred}",
        f"止まり: 新しく {sum(stops.values())}（{stop_items}）、{waiting}",
        f"main の全部のテスト: 止まり {counts.main_ci_failed}、待ち {counts.main_ci_waited}。"
        f"今: {hold}。新しい計算: {launches}",
        f"発想役: 起動 {counts.ideator_runs}、書いたカード {counts.cards_written}、"
        f"捨てたカード {counts.cards_discarded}{_discard_breakdown(counts)}"
        f"、受け取った兄弟 {counts.sibling_groups} 組・{counts.sibling_cards} 枚"
        f"{_idea_kinds(counts.idea_kinds or {})}",
        *_unwritable_lines(counts),
        f"ディスク: 空き {counts.disk_free_gb:.1f} GB、自動で消した {counts.deleted_files}・"
        f"{counts.deleted_gb:.1f} GB",
    ]
    if counts.cloud_month is not None:
        total = counts.cloud_used_usd + counts.cloud_reserved_usd + counts.cloud_storage_usd
        lines.append(
            f"AWS: 月の費用の数え（{counts.cloud_month}。UTC。Voyager Research Engine の数え）"
            f"{total:.2f} ドル／上限 {counts.cloud_budget_usd:g} ドル（使った分 "
            f"{counts.cloud_used_usd:.2f}・実行中の仕事の残りの"
            f"予約 {counts.cloud_reserved_usd:.2f}・保存先の"
            f"見込み {counts.cloud_storage_usd:.2f}）、S3 で自動で"
            f"消した {counts.s3_deleted_files}・{counts.s3_deleted_gb:.1f} GB"
        )
    if counts.needs_declaration:
        lines.append(f"申告の撤去を待つ審査: {counts.needs_declaration}")
    if counts.merges_bypassed or counts.merges_unverified:
        lines.append(
            f"merge の後の検証: 迂回 {counts.merges_bypassed}、"
            f"確かめられなかった {counts.merges_unverified}"
        )
    if counts.four_weeks:
        lines.append("前の関所の答えから 4 週が経った")
    return "\n".join(lines) + "\n"


#: Voyager Research Engine の 1 歩が進まない知らせ（D25 §2.4 の 2026-12-26 の注記、D46 第0.13節の
#: 決定 D46-U2。答えを求めない。ラベルは `NOTICE_LABEL`）。ほかの知らせと違い、手元の記録を使わずに
#: 書く（`step_failure`）。
STEP_FAILED_NOTICE_TITLE: Final = "[runner] 知らせ: 実行器の 1 歩が進まない"
#: 起動の前の git の操作の失敗が 2 時間続いた知らせ（決定 D46-U3）。
LAUNCH_GIT_NOTICE_TITLE: Final = "[runner] 知らせ: 起動の前の git の操作が失敗し続けている"
LAUNCH_GIT_NOTICE_INTRO: Final = (
    "Voyager Research Engine が Mac の計算（事前スクリーニング・バックテストなど）を起動する前に、"
    "手元の git で台帳の行が残っていないかを見て、worktree を最新にする操作が、2 時間続けて失敗した"
    "知らせ（設計書 D46 の第0.13節・D25 の第4.4節）。カードは止めず、1 歩ごとにやり直している。"
    "失敗が続く間、Mac の新しい計算は始まらない。原因が消えれば、答えなしで進む。見る所は、"
    "Voyager Research Engine のログ（runs/runner/log/launchd.out.log）と、実行用の worktree"
    "（.claude/worktrees/runner-exec）の git の様子（ロックのファイルが残っていないかなど）。"
    "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。直ったら人間が"
    "閉じる。同じ 1 回の失敗の続きには 1 回だけ書く。開いている間に別の続きが起きたら同じ issue に"
    "追記し、閉じた後なら新しい issue を作る。"
)
#: 時間の上限で止めた事前スクリーニングが、止める合図の後も 2 時間終わらない知らせ（決定 D46-U4）。
SCREENING_STUCK_NOTICE_TITLE: Final = "[runner] 知らせ: 止める合図の後も終わらない前さばき"
SCREENING_STUCK_NOTICE_INTRO: Final = (
    "時間の上限（見積りの 2 倍）を超えた事前スクリーニング（設計書 D46）に、"
    "Voyager Research Engine が終わりの合図を送ったが、2 時間たっても終わらない知らせ（D46 の"
    "第0.13節・第8.3節）。Voyager Research Engine は強制終了をせず、終わったことを確かめるまで"
    "待っている。その間、次のカードは取り出されず、Mac の枠を 1 つ使い続ける。お願い: その処理を"
    "手で終わらせる（処理の番号は runs/runner/state/cards/<カード>.json の procs.screening.pid）。"
    "終わると、次の 1 歩で事前スクリーニングの失敗に数えて先へ進む。"
    "答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。直ったら人間が"
    "閉じる。開いている間は同じ issue に追記し、閉じた後に新しく起きたら新しい issue を作る。"
    "成績の数値・判定の値は書かない。"
)
#: 台帳の行を main に入れる実行記録の PR を 2 時間送れない知らせ（決定 D46-U4）。
EXEC_SEND_NOTICE_TITLE: Final = "[runner] 知らせ: 台帳の PR を送れない"
EXEC_SEND_NOTICE_INTRO: Final = (
    "試行台帳などの行を main に入れる実行記録の PR（ブランチ runner/exec）を、2 時間続けて送れない"
    "知らせ（設計書 D46 の第0.13節・D25 の第6.1節。コミット・push・PR の作成などのどれかの操作が"
    "失敗している）。カードは止めず、1 歩ごとに送り直している。送れるまで、Mac の新しい計算は"
    "始まらない。見る所は、Voyager Research Engine のログ（runs/runner/log/launchd.out.log）。"
    "原因が消えれば、答えなしで進む。答えは要らない（Voyager Research Engine はこの issue の"
    "コメントを読まない）。直ったら人間が閉じる。同じ 1 回の失敗の続きには 1 回だけ書く。"
    "開いている間に別の続きが起きたら同じ issue に追記し、閉じた後なら新しい issue を作る。"
    "成績の数値・判定の値は書かない。"
)


def step_failed_body(*, what: str, at: str) -> str:
    """1 歩が進まない知らせの本文（時刻と失敗の種類だけ。例外の文・成績は書かない）。"""
    return (
        "Voyager Research Engine の 1 歩（Mac が 5 分ごとに起こす 1 回の処理）が、最後まで進まずに"
        "終わった知らせ（設計書 D25 の第2.4節・D46 の第0.13節）。直るまで次の 1 歩も同じ所で"
        "終わり、カードが進まないことがある。\n\n"
        f"- 失敗の種類: {what}\n"
        f"- 時刻: {at}\n"
        "- 見る所: Voyager Research Engine のログ（runs/runner/log/launchd.err.log）。"
        "Mac のディスクの空きと権限、実行用の worktree（.claude/worktrees/runner-exec）、"
        "git と GitHub への接続。\n"
        "- お願い: 原因を直し、この issue を閉じる。開いている間は、同じ題の知らせを増やさない。\n"
        "\n答えは要らない（Voyager Research Engine はこの issue のコメントを読まない）。\n"
    )


def since_line(*, since: str, at: str, card: str | None = None) -> str:
    """続いている失敗・待ちの知らせの 1 行（カードの名前と時刻だけ）。"""
    head = "" if card is None else f"カード {card}・"
    return f"- {head}{since} から続いている・{at}"


def screening_notice_line(*, card: str, detail: str, at: str) -> str:
    """事前スクリーニングなしで起動待ちへ進めた知らせの 1 行（カードの名前・理由・時刻だけ。
    形は再現の失敗の知らせの行 `repro_notice_line` にそろえる）。"""
    return f"- カード {card}・{detail}・{at}"


def storage_notice_line(*, what: str, used: str | None, limit: str, at: str) -> str:
    """研究が使うディスクの量の知らせの 1 行（項目・測った値・目安・時刻だけ）。`used` が
    `None` なら測れなかった。"""
    head = f"{what}を測れなかった" if used is None else f"{what}が目安を超えた: {used}"
    return f"- {head}（目安 {limit}）・{at}"


def storage_timeout_line(*, what: str, seconds: int, at: str) -> str:
    """ディスクの量の測定が時間の上限を超えた知らせの 1 行（測れなかった項目・上限・時刻だけ）。"""
    return f"- {what}を測れなかった（時間切れ。上限 {seconds} 秒）・{at}"


def stage_notice_line(*, card: str, what: str, at: str) -> str:
    """段の比較の知らせの 1 行（カードの名前・起きたこと・時刻だけ）。"""
    return f"- カード {card}・{what}・{at}"
