"""候補の線で分けた枚数と、版 1 の判定の突き合わせの表（D46 §7.3、決定 D46-N2・N17・N23 など）。

出すのは枚数と、事前スクリーニングの時間・最大メモリだけ。順位・平均などの成績の数値と、カードの
名前は出さない。分類は事前スクリーニングの計算の核（`classify_screening`）をそのまま使う（同じ定義を
2 か所に書かない）。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.screening_artifact import DecodedScreening
from odyssey_fx.evaluation.domain.screening import (
    ScreeningLine,
    ScreeningMode,
    ScreeningVerdict,
    classify_screening,
)
from tools.ops.research_runner.ledger_rows import latest_verdicts
from tools.ops.research_runner.screening import ARTIFACT_JSON
from tools.ops.screening_backfill.cards import (
    done_targets,
    read_result,
    read_setting,
    runner_result,
)
from tools.ops.screening_backfill.execute import DONE, FAILED, Record, card_directory, read_record

__all__ = ["NO_VERDICT", "VERDICT_LABELS", "LineError", "build_table", "parse_lines"]

TRIAL_LEDGER: Final = "research/trial_ledger.jsonl"
#: 判定の区分の列（台帳の語彙 → 表の見出し）。探索のカードに出ない機構の確認の語彙は「判定なし」。
VERDICT_LABELS: Final = (
    ("MEETS_STANDARD", "満たす"),
    ("BELOW_STANDARD", "満たさない"),
    ("INSUFFICIENT_EVIDENCE", "証拠不足"),
    ("INCOMPLETE", "判定できない"),
)
NO_VERDICT: Final = "判定なし"
_COLUMNS: Final = (*(label for _, label in VERDICT_LABELS), NO_VERDICT)
_CLASSES: Final[tuple[tuple[ScreeningVerdict | None, str], ...]] = (
    (ScreeningVerdict.DROP, "落ちる"),
    (ScreeningVerdict.PASS, "通る"),
    (ScreeningVerdict.UNDECIDABLE, "判定できない（件数が少ない）"),
    # 比べを作れず「出せない（理由）」で終わったカード。3 つの分類に混ぜない（決定 D46-N23）。
    (None, "値を出せない"),
)
FAILED_TWICE: Final = "事前スクリーニングが 2 回失敗した"


class LineError(ValueError):
    """候補の線の書き方の誤り（使い方の誤り）。"""


@dataclass(frozen=True, slots=True)
class _Row:
    policy: int
    verdict: str
    result: DecodedScreening


def parse_lines(text: str) -> tuple[ScreeningLine, ...]:
    """`0.25,0.5` の形の候補の線（順位の境。0 と 1 の間。重なりは誤り）。"""
    found: list[ScreeningLine] = []
    for part in text.split(","):
        try:
            found.append(ScreeningLine(Decimal(part.strip())))
        except (ArithmeticError, KernelValueError) as exc:
            raise LineError(
                "候補の線は 0 より大きく 1 より小さい数を「,」で並べる（例: 0.25,0.5）"
            ) from exc
    if len({line.rank_threshold for line in found}) != len(found):
        raise LineError("同じ候補の線が 2 つある")
    return tuple(sorted(found, key=lambda line: line.rank_threshold))


def _markdown(head: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    return [
        "| " + " | ".join(head) + " |",
        "|" + "---|" * len(head),
        *("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows),
    ]


def _class_of(result: DecodedScreening, line: ScreeningLine) -> ScreeningVerdict | None:
    """この線での分類。値を出せなかった結果は、線によらず `None`（「値を出せない」の行）。"""
    if not result.trials:
        return None
    return classify_screening(result.trials, ScreeningMode.DROP, line)


def _line_table(line: ScreeningLine, rows: Sequence[_Row]) -> list[str]:
    counts: Counter[tuple[int, ScreeningVerdict | None, str]] = Counter(
        (row.policy, _class_of(row.result, line), row.verdict) for row in rows
    )
    policies = sorted({row.policy for row in rows})
    body: list[list[object]] = []
    for policy in (*policies, None):
        for verdict, label in _CLASSES:
            cells = [
                sum(
                    count
                    for (version, found, column), count in counts.items()
                    if policy in (None, version) and found is verdict and column == name
                )
                for name in _COLUMNS
            ]
            title = "合計" if policy is None else f"版 {policy}"
            body.append([title, label, *cells, sum(cells)])
    head = ["研究ポリシー", "この線での分類", *_COLUMNS, "計"]
    return ["", f"## 候補の線: 順位 {line.rank_threshold:f} 以下", "", *_markdown(head, body)]


def _measures(records: Sequence[Record]) -> list[str]:
    seconds = [record.seconds for record in records if record.seconds is not None]
    memory = [record.max_rss_bytes for record in records if record.max_rss_bytes is not None]
    if not seconds or not memory:
        return ["- 後から当てたときの時間と最大メモリ: まだ無い"]
    gib = 1024**3
    return [
        f"- 後から当てたときの時間（{len(seconds)} 枚）: 中央値 {median(seconds) / 60:.1f} 分、"
        f"最大 {max(seconds) / 60:.1f} 分",
        f"- 後から当てたときの最大メモリ（{len(memory)} 枚）: 中央値"
        f" {median(memory) / gib:.1f} GiB、最大 {max(memory) / gib:.1f} GiB",
    ]


def build_table(repo: Path, snapshots: Path, lines: Sequence[ScreeningLine]) -> str:
    """件数の表（Markdown）。試行台帳を読めなければ `OSError`。

    結果の無いカードには、実行する側と同じ検査（価格データの有無を含む）を当て、当てられない理由を
    数える（決定 D46-N2）。結果のあるカードは、価格データが後で無くなっても表に残す。
    """
    verdicts, broken = latest_verdicts((repo / TRIAL_LEDGER).read_bytes())
    names = dict(VERDICT_LABELS)
    rows: list[_Row] = []
    records: list[Record] = []
    unfit: Counter[str] = Counter()
    waiting = 0
    targets = done_targets(repo)
    for target in targets:
        setting = read_setting(repo, None, target)
        if target.experiment is None or setting.problem is not None:
            unfit[str(setting.problem)] += 1
            continue
        directory = card_directory(repo, target.experiment)
        record = read_record(directory)
        result = runner_result(repo, target.experiment)
        if result is None and record is not None and record.state == DONE:
            result = read_result(directory / ARTIFACT_JSON, target.experiment)
        if record is not None and record.state == DONE:
            records.append(record)
        if result is None:
            if record is not None and record.state == FAILED:
                unfit[FAILED_TWICE] += 1
            elif (problem := read_setting(repo, snapshots, target).problem) is not None:
                unfit[problem] += 1
            else:
                waiting += 1
            continue
        verdict = names.get(verdicts.get((target.experiment, 1)) or "", NO_VERDICT)
        rows.append(_Row(int(setting.policy_version or 0), verdict, result))
    text = [
        "# 事前スクリーニングの分類と、版 1 の判定の突き合わせ（枚数だけ）",
        "",
        f"- 終わったカード: {len(targets)} 枚（表に入れた {len(rows)} 枚、当てられない"
        f" {sum(unfit.values())} 枚、まだ当てていない {waiting} 枚）",
    ]
    for line in lines:
        text.extend(_line_table(line, rows))
    text.extend(["", "## 読み方と内訳", ""])
    text.append("- 枚数が少ないうちは割合として読まない（落とす誤りの例があるかだけを見る）。")
    text.append(
        "- 研究ポリシーの版が違うと判定の物差しが違うので、版ごとの行を分けた。合計は物差しの"
        "違う判定を足した枚数。"
    )
    text.append(
        "- 「満たす」のほかの判定は、版によって決め方が少し違う（候補の組 = 時刻の直し方の仮定だけ"
        "が違う 2 つ目のデータを実行していない版は、標準の組だけで決める。「満たす」は、どの版も両"
        "方の組が満たすとき）。"
    )
    text.append(
        "- 「値を出せない」は、事前スクリーニングが比べを作れずに終わったカード"
        "（1 分足の系列が無いなど）。"
        "分類の枚数に入れず、どの候補の線でも同じ枚数になる。"
    )
    text.extend(f"- 当てられない: {reason} {count} 枚" for reason, count in sorted(unfit.items()))
    if broken:
        text.append(f"- 試行台帳の読めない行: {broken} 行（判定が古いか「判定なし」になりうる）")
    text.extend(_measures(records))
    return "\n".join(text) + "\n"
