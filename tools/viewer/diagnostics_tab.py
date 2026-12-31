"""研究の画面の戦略のページの「診断」のタブ（D48 §3〜§7。実装 PR 2）。

選んだ版について、負けた原因の手がかりを、結果を見る前に決めた 4 つの問いと診断の値で並べる
（決定 D48-1）。その下に一番良い・悪い区分の枠（決定 D48-2）と、組ごとの細かい表の閉じた
折りたたみ（決定 D48-4）を置く。版を並べて比べるのは「版の比較」に任せる（決定 D48-3）。判定に
使わない表示である（D44 §5.1）。

- **材料**: 要点の値・一番良い・悪い区分・無い理由は `tools.viewer.diagnostics_data` が診断の
  ファイルから写した値だけを使う（前提の決定 7）。この部品は新しい値（割合・差・合計）を計算せず、
  丸めと符号の文字と単位を付けて HTML にするだけ。件数の守りは材料の印（`Guarded.shown`）に従い、
  30 という数を持たない（下限は評価の側の定数 `MIN_SEGMENT_TRADES` だけが正本。前提の決定 8）。
- **負の値の赤い文字**（前提の決定 7）: 要点の表と一番良い・悪い区分の枠の中の数だけ、ファイルの
  値が 0 未満なら文字を研究の画面の今の赤（`--bad`）にする。符号「−」は消さない。正の値・0・
  割合・件数には色を付けず、緑は使わない。細かい表は「結果」と同じ見た目のまま（色を付けない）。
- **細かい表**（前提の決定 13）: `report.md` の文（HTML に直す前）の「9. 診断」の中の、組ごとの
  小見出し「取引の診断（判定に使わない）」を見出しの文字で切り出し、「結果」と同じ変換
  （`markdown_html.convert`）で HTML にする。表を画面の側で作り直さない。見つからなければ
  「細かい表は『結果』の 9. 診断にあります」の 1 文を出す。
- **費用の前提の注記**（D48 第9.6節）: 時刻で変わる幅の表を使った版だけ、見出しのすぐ下に灰色の枠で
  出す（混ざる版・確かめられない版は別の文）。固定の幅の版と、理由の 1 文だけのタブには出さない。
- **層の決まり**（D48 §8.2）: 評価の側から使うのは型と定数だけ（`tests/unit/tools/
  test_d48_diagnostics_tab.py` が import を確かめる）。
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import Final

from odyssey_fx.backtest.domain.orders import OrderSide
from odyssey_fx.evaluation.domain.trade_diagnostics import MIN_SEGMENT_TRADES
from odyssey_fx.evaluation.domain.trade_excursions import POST_ENTRY_HORIZON_MINUTES
from odyssey_fx.evaluation.domain.trade_segments import SegmentKind, TradingSession, TradingWeekday
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from tools.viewer.diagnostics_data import (
    CostPremise,
    DiagnosticsState,
    DiagnosticsSummary,
    ExcursionPoints,
    Guarded,
    Missing,
    PickedSegment,
    SegmentPicks,
    VariantDiagnostics,
    VersionDiagnostics,
)
from tools.viewer.markdown_html import convert

__all__ = [
    "DETAIL_HEADING",
    "DIAGNOSTICS_CSS",
    "FEW_TEXT",
    "TAB_KEY",
    "detail_tables",
    "tab_html",
]

#: タブの鍵（URL の `#v<版>/diagnostics`。前提の決定 3）。
TAB_KEY: Final = "diagnostics"

#: 細かい表を切り出す小見出しの文字（レポートの書き手 `search_report.py` の小見出しと同じ字句。
#: 字句が変わったら `tests/unit/tools/test_d48_diagnostics_tab.py` の固定の期待値のテストが
#: 落ちる）。
DETAIL_HEADING: Final = "取引の診断（判定に使わない）"
#: 細かい表のある節（レポートの `## ` の見出しの書き出し）。
_DIAGNOSIS_SECTION: Final = "9. 診断"

#: 件数の守りで値を出さないときの文（レポートと同じ字句。下限は評価の側の定数）。
FEW_TEXT: Final = f"件数が少ない（{MIN_SEGMENT_TRADES} 件未満）"
_NO_VALUE: Final = "値なし"
_DASH: Final = "―"

_GROUP_LABELS: Final[Mapping[Variant, str]] = {
    Variant.STANDARD: "標準の組",
    Variant.CANDIDATE: "候補の組",
}

#: 組の列の短い状態の言葉（対象の行で、要点を出さない組の件数の代わりに出す）。
_STATE_WORDS: Final[Mapping[DiagnosticsState, str]] = {
    DiagnosticsState.STOPPED: "途中で止まった",
    DiagnosticsState.BEFORE: "取引の診断の無い版",
    DiagnosticsState.UNREADABLE: "読めない",
    DiagnosticsState.UNAVAILABLE: "出せなかった",
    DiagnosticsState.NOT_RUN: "実行していない",
}

#: 一番良い・悪い区分の表の名前（区分の名前の後ろに括弧で添える）。
_KIND_LABELS: Final[Mapping[SegmentKind, str]] = {
    SegmentKind.SESSION: "時間帯",
    SegmentKind.SIDE: "向き",
    SegmentKind.WEEKDAY: "曜日",
}

#: 区分の名前（枠の中の短い名前。窓の時刻は細かい表に書いてある）。知らない鍵はそのまま出す。
_SEGMENT_NAMES: Final[Mapping[SegmentKind, Mapping[str, str]]] = {
    SegmentKind.SESSION: {
        TradingSession.TOKYO.value: "東京",
        TradingSession.LONDON.value: "ロンドン",
        TradingSession.LONDON_NEW_YORK.value: "ロンドン・ニューヨークの重なり",
        TradingSession.NEW_YORK.value: "ニューヨーク",
        TradingSession.OTHER.value: "どれにも入らない",
    },
    SegmentKind.SIDE: {OrderSide.BUY.value: "買い", OrderSide.SELL.value: "売り"},
    SegmentKind.WEEKDAY: {
        TradingWeekday.MONDAY.value: "月曜",
        TradingWeekday.TUESDAY.value: "火曜",
        TradingWeekday.WEDNESDAY.value: "水曜",
        TradingWeekday.THURSDAY.value: "木曜",
        TradingWeekday.FRIDAY.value: "金曜",
        TradingWeekday.SATURDAY.value: "土曜",
        TradingWeekday.SUNDAY.value: "日曜",
    },
}

# --- 数の文字（丸めは表示だけ。保存値は変えない）--------------------------------------------

_R_QUANTUM: Final = Decimal("0.01")
_PERCENT_QUANTUM: Final = Decimal("0.1")
_YEN: Final = "JPY"
_MINUS: Final = "−"


def _esc(value: object) -> str:
    return html.escape(str(value))


def _few(text: str) -> str:
    return f'<span class="diag-few">{_esc(text)}</span>'


def _context(value: Decimal) -> Context:
    """表示の計算（絶対値・百分率への変換・丸め）の明示の Decimal context。

    呼び出し元の Decimal context（精度など）に依らず、同じ保存値はいつも同じ表示になる。精度は
    値の桁と小数の桁が収まる大きさ（既定の 28 桁より小さくしない）。
    """
    return Context(prec=max(28, value.adjusted() + 12), rounding=ROUND_HALF_EVEN)


def _number(value: Decimal, quantum: Decimal, *, plus: bool, grouped: bool = False) -> str:
    """符号の文字（「−」と、`plus` なら「+」）と丸めた数。符号はファイルの値で決める（丸めで
    0 になる負の値も「−」を残す。D48 §4.3）。"""
    context = _context(value)
    shown = context.abs(value).quantize(quantum, rounding=ROUND_HALF_EVEN, context=context)
    text = f"{shown:,f}" if grouped else format(shown, "f")
    if value < 0:
        return _MINUS + text
    return ("+" + text) if plus and value > 0 else text


def _colored(text: str, value: Decimal) -> str:
    """ファイルの値が 0 未満なら、数（単位を含む）の文字だけを赤にする（前提の決定 7）。"""
    escaped = _esc(text)
    return f'<span class="diag-neg">{escaped}</span>' if value < 0 else escaped


def _mean_r(value: Decimal) -> str:
    """1 件あたり平均・エントリーの後の平均（符号つき。例「+0.09 R」「−0.21 R」）。"""
    return _colored(_number(value, _R_QUANTUM, plus=True) + " R", value)


def _median_r(value: Decimal) -> str:
    """最大含み益・最大含み損の中央値（どちらも 0 以上の量なので「+」を付けない）。"""
    return _colored(_number(value, _R_QUANTUM, plus=False) + " R", value)


def _percent(value: Decimal) -> str:
    """割合（0〜1）を百分率（小数第 1 位。レポートと同じ丸め）にする。"""
    hundred = _context(value).multiply(value, Decimal(100))
    return _colored(_number(hundred, _PERCENT_QUANTUM, plus=False) + "%", value)


def _money(value: Decimal, currency: str | None) -> str:
    """合計の額（円は 1 円単位で 3 桁ごとに区切る。ほかの通貨は小数第 2 位と通貨の記号）。"""
    if currency in (None, _YEN):
        return _colored(_number(value, Decimal(1), plus=True, grouped=True) + " 円", value)
    text = _number(value, _R_QUANTUM, plus=True, grouped=True)
    return _colored(f"{text} {currency}", value)


def _guarded(value: Guarded, render: Callable[[Decimal], str]) -> str:
    """件数の守りを当てた値（前提の決定 8）。守りで出さない値は「件数が少ない」。"""
    if not value.shown:
        return _few(FEW_TEXT)
    return _NO_VALUE if value.value is None else render(value.value)


def _horizon_name(minutes: int) -> str:
    if minutes % 60:
        return f"{minutes} 分"
    return f"{minutes // 60} 時間"


# --- 要点の表（決定 D48-1、前提の決定 5・6・9）-------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Question:
    """要点の問い 1 つ（D44 §4.1 の読み方の表の行を平易に言い直した文。前提の決定 9）。

    `label` と `target` は「表を開く」の文字と、移る先の表の印（細かい表の見出しの番号）。
    """

    number: int
    title: str
    sub: str
    after: str
    label: str
    target: str


_QUESTIONS: Final[tuple[_Question, ...]] = (
    _Question(
        1,
        "費用で負けたか",
        "費用を引く前は勝っていて、引いた後に負けていないか（結果を見る前に決めた目安: 費用の前の"
        "合計が正で、後が負か）。",
        "取引の頻度・時間足の見直し",
        "表 1",
        "t1",
    ),
    _Question(
        2,
        "含み益を逃したか",
        "一度は利益が出たのに、最後に負けた取引が多くないか。",
        "利確・追従決済の見直し",
        "表 2・3",
        "t2",
    ),
    _Question(
        3,
        "エントリーの後に有利に動いたか",
        "エントリーの直後から逆行していないか（結果を見る前に決めた目安: 15 分・1 時間の平均が"
        "負で、有利な向きに動いた割合が半分を下回るか）。",
        "エントリー条件の見直し",
        "表 4",
        "t4",
    ),
    _Question(
        4,
        "ストップロスの幅は合っているか",
        "勝った取引がどこまで逆行したか（負けの多くがストップロスで終わるかは、細かい表の 6. 決済の"
        "理由で見る）。",
        "ストップロスの水準の見直し（狭める・広げる）",
        "表 2・3",
        "t2",
    ),
)

#: 要点の 1 行の値を組の材料から作る関数（組が要点を出せるときだけ呼ぶ）。
_Cell = Callable[[DiagnosticsSummary], str]


def _cost_cell(summary: DiagnosticsSummary, net: bool) -> str:
    costs = summary.costs
    mean = costs.net_mean_r if net else costs.gross_mean_r
    total = costs.net_total if net else costs.gross_total
    if not mean.shown and not total.shown:
        return _few(FEW_TEXT)
    money = _guarded(total, lambda value: _money(value, costs.currency))
    return f"{_guarded(mean, _mean_r)}（合計 {money}）"


def _flip_cell(summary: DiagnosticsSummary) -> str:
    costs = summary.costs
    return f"{costs.flipped_count} 件 / {costs.trade_count} 件"


def _excursion(render: Callable[[ExcursionPoints], str]) -> _Cell:
    def cell(summary: DiagnosticsSummary) -> str:
        found = summary.excursions
        if isinstance(found, Missing):
            return _few(found.message)
        return render(found)

    return cell


def _lost(points: ExcursionPoints) -> str:
    share = points.reached_loss_share
    if not share.shown:
        return f"{points.reached_loss_count} 件（割合は{_few(FEW_TEXT)}）"
    if share.value is None:
        return f"{points.reached_loss_count} 件（割合は{_NO_VALUE}）"
    return f"{points.reached_loss_count} 件（R が決まる負けの {_percent(share.value)}）"


def _pair(win: Guarded, loss: Guarded) -> str:
    """勝ち・負けの中央値の組。両方とも件数の守りで出さないなら「件数が少ない」の 1 つにする。"""
    if not win.shown and not loss.shown:
        return _few(FEW_TEXT)
    return f"勝ち {_guarded(win, _median_r)} / 負け {_guarded(loss, _median_r)}"


def _horizon(minutes: int) -> Callable[[ExcursionPoints], str]:
    def render(points: ExcursionPoints) -> str:
        point = next((item for item in points.post_entry if item.horizon_minutes == minutes), None)
        if point is None:
            return _NO_VALUE
        if not point.mean_r.shown and not point.favorable_share.shown:
            return _few(FEW_TEXT)
        mean = _guarded(point.mean_r, _mean_r)
        favorable = _guarded(point.favorable_share, _percent)
        return f"平均 {mean}・有利な向き {favorable}"

    return render


def _horizons(diagnostics: VersionDiagnostics) -> list[int]:
    """エントリーの後の値動きの時点（評価の側の定数の時点と、ファイルにある時点）。"""
    found = set(POST_ENTRY_HORIZON_MINUTES)
    for item in diagnostics.variants:
        if item.summary is not None and isinstance(item.summary.excursions, ExcursionPoints):
            found.update(point.horizon_minutes for point in item.summary.excursions.post_entry)
    return sorted(found)


def _rows(diagnostics: VersionDiagnostics) -> list[tuple[_Question, list[tuple[str, _Cell]]]]:
    """問いごとの行（見る値の名前と、値を作る関数）。前提の決定 6 の値。"""
    return [
        (
            _QUESTIONS[0],
            [
                ("費用を引く前の 1 件あたり平均", lambda s: _cost_cell(s, net=False)),
                ("費用を引いた後の 1 件あたり平均", lambda s: _cost_cell(s, net=True)),
                ("費用の前は勝ちで、後は負けになった取引", _flip_cell),
            ],
        ),
        (
            _QUESTIONS[1],
            [
                ("最大含み益が 1 R 以上に届いたのに負けた取引", _excursion(_lost)),
                (
                    "最大含み益の中央値",
                    _excursion(lambda p: _pair(p.win_mfe_median_r, p.loss_mfe_median_r)),
                ),
            ],
        ),
        (
            _QUESTIONS[2],
            [
                (f"{_horizon_name(minutes)}後（全取引）", _excursion(_horizon(minutes)))
                for minutes in _horizons(diagnostics)
            ],
        ),
        (
            _QUESTIONS[3],
            [
                (
                    "最大含み損の中央値",
                    _excursion(lambda p: _pair(p.win_mae_median_r, p.loss_mae_median_r)),
                ),
                (
                    "勝った取引のうち、最大含み損が 0.75 R 以上",
                    _excursion(lambda p: _guarded(p.win_mae_share, _percent)),
                ),
            ],
        ),
    ]


def _open_button(label: str, target: str) -> str:
    return (
        f'<button type="button" class="diag-open" data-diag-open="{_esc(target)}">'
        f"{_esc(label)}を開く</button>"
    )


#: 組の列の中に出す、読めない・出せなかった理由の文（見本の形「この組の…」。人間の決定
#: 2026-12-18、PR 2 の問い 4）。括弧の中の理由の字句は材料のまま（PR 1 の決定 P3）。両方の組が
#: 同じ「無い」状態で 1 文にまとめるとき（途中で止まった・診断を作る前の版）の文は材料の文のまま。
_COLUMN_MESSAGES: Final[Mapping[DiagnosticsState, str]] = {
    DiagnosticsState.UNREADABLE: (
        "この組の診断のファイルを読めません（{reason}）。判定は変わりません。"
    ),
    DiagnosticsState.UNAVAILABLE: (
        "この組の取引の診断は出せませんでした（理由: {reason}）。判定は変わりません。"
    ),
}


def _column_message(item: VariantDiagnostics) -> str:
    """組の列の一番上に出す、その組の状態の文。"""
    template = _COLUMN_MESSAGES.get(item.state)
    if template is not None:
        return template.format(reason=item.reason)
    return item.message or ""


def _group_cell(item: VariantDiagnostics, first: bool, render: _Cell) -> str:
    """組の列の 1 つのセル。要点を出さない組は、表の最初の行に状態の文、ほかの行に「―」。"""
    if item.summary is None:
        return _few(_column_message(item)) if first else _DASH
    return render(item.summary)


def _summary_table(diagnostics: VersionDiagnostics) -> str:
    head = (
        "<tr><th>読み方の問い</th><th>見る値</th>"
        + "".join(f"<th>{_GROUP_LABELS[variant]}</th>" for variant in VARIANTS)
        + "<th>細かい表</th></tr>"
    )
    body: list[str] = []
    first = True
    for question, rows in _rows(diagnostics):
        for index, (name, render) in enumerate(rows):
            cells: list[str] = []
            if index == 0:
                cells.append(
                    f'<td class="diag-q" rowspan="{len(rows)}"><b>{question.number}. '
                    f'{_esc(question.title)}</b><span class="diag-sub">{_esc(question.sub)}</span>'
                    f'<span class="diag-next">当てはまるときに次に確かめること: '
                    f"{_esc(question.after)}</span></td>"
                )
            cells.append(f"<td>{_esc(name)}</td>")
            cells.extend(
                f'<td class="diag-v">{_group_cell(diagnostics.of(variant), first, render)}</td>'
                for variant in VARIANTS
            )
            if index == 0:
                cells.append(
                    f'<td class="diag-link" rowspan="{len(rows)}">'
                    f"{_open_button(question.label, question.target)}</td>"
                )
            body.append("<tr>" + "".join(cells) + "</tr>")
            first = False
    return (
        '<div class="table-wrap"><table class="diag-summary"><thead>'
        + head
        + "</thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


# --- 一番良い・悪い区分の枠（決定 D48-2、前提の決定 17〜24）-------------------------------------


def _segment_name(item: PickedSegment) -> str:
    name = _SEGMENT_NAMES.get(item.kind, {}).get(item.key, item.key)
    return f"{name}（{_KIND_LABELS.get(item.kind, item.kind.value)}）"


def _picked(item: PickedSegment) -> str:
    count = f"{item.trade_count} 件"
    if item.r_count != item.trade_count:
        count += f"。R が決まる {item.r_count} 件"
    return f"<div>{_esc(_segment_name(item))}<br>{_mean_r(item.mean_r)}（{count}）</div>"


def _not_enough(picks: SegmentPicks) -> str:
    return _few(
        f"選べる区分が足りない（件数 {MIN_SEGMENT_TRADES} 以上の区分が {picks.eligible} 個）"
    )


def _segment_cell(item: VariantDiagnostics, which: str) -> str:
    if item.summary is None:
        return _few("―（この組は上の理由で出せない）")
    picks = item.summary.segments
    if isinstance(picks, Missing):
        return _few(picks.message)
    if not picks.enough:
        return _not_enough(picks)
    chosen: Sequence[PickedSegment] = picks.best if which == "best" else picks.worst
    return "".join(_picked(segment) for segment in chosen)


def _segment_count(item: VariantDiagnostics) -> str:
    if item.summary is None or isinstance(item.summary.segments, Missing):
        return _DASH
    picks = item.summary.segments
    if not picks.enough:
        return _DASH
    return f"{picks.eligible} 個（全 {picks.total} 個）"


def _caveat(eligible: int, total: int) -> str:
    return (
        f"件数 {MIN_SEGMENT_TRADES} 以上の {eligible} 個の区分（全 {total} 個。決済の理由は除く）"
        "から、1 件あたり平均（R）がいちばん大きい区分と小さい区分を選んだ値です。区分が多いほど、"
        "偶然の偏りが 1 つ以上見つかりやすくなります。判定には使いません。"
    )


def _caveats(diagnostics: VersionDiagnostics) -> str:
    """添える文（前提の決定 23）。M と N は組ごとに数え、組ごとに 1 文（2 つの組で同じなら 1 文）。
    選べる区分が足りない組の文は出さない（D48 §4.5）。"""
    counts: list[tuple[Variant, int, int]] = []
    for item in diagnostics.variants:
        if item.summary is None:
            continue
        picks = item.summary.segments
        if isinstance(picks, SegmentPicks) and picks.enough:
            counts.append((item.variant, picks.eligible, picks.total))
    if not counts:
        return ""
    if len(counts) == len(VARIANTS) and len({(m, n) for _, m, n in counts}) == 1:
        _, eligible, total = counts[0]
        return f'<p class="diag-cav">{_caveat(eligible, total)}</p>'
    return "".join(
        f'<p class="diag-cav">{_GROUP_LABELS[variant]}: {_caveat(eligible, total)}</p>'
        for variant, eligible, total in counts
    )


def _segment_box(diagnostics: VersionDiagnostics) -> str:
    groups = "".join(f"<th>{_GROUP_LABELS[variant]}</th>" for variant in VARIANTS)

    def row(name: str, render: Callable[[VariantDiagnostics], str], tail: str = "") -> str:
        cells = "".join(
            f'<td class="diag-v">{render(diagnostics.of(variant))}</td>' for variant in VARIANTS
        )
        return f"<tr><td>{_esc(name)}</td>{cells}{tail}</tr>"

    link = f'<td class="diag-link" rowspan="3">{_open_button("表 5・7・9 ", "t5")}</td>'
    rows = (
        row(
            "1 件あたり平均（R）がいちばん大きい区分",
            lambda item: _segment_cell(item, "best"),
            link,
        )
        + row("1 件あたり平均（R）がいちばん小さい区分", lambda item: _segment_cell(item, "worst"))
        + row(f"選ぶ対象にした区分（件数 {MIN_SEGMENT_TRADES} 以上）", _segment_count)
    )
    return (
        '<div class="diag-ext"><h3>一番良い区分・一番悪い区分'
        '<span class="diag-chip">判定に使わない表示</span></h3>'
        '<div class="table-wrap"><table class="diag-summary"><thead><tr>'
        f"<th>区分（時間帯・向き・曜日）</th>{groups}<th>細かい表</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
        f"{_caveats(diagnostics)}"
        '<p class="diag-cav">次に確かめること: その区分に頼っていないか（偶然の可能性が高い。'
        "偶然かどうかは封印した期間の最終検証で初めて分かる）。</p></div>"
    )


# --- 細かい表（決定 D48-4、前提の決定 13）---------------------------------------------------------

_HEADING: Final = re.compile(r"^(#{1,6}) (.*)$")
#: 細かい表の見出し（`<h6>1. …`・`<h6>2・3. …`）。最初の番号で移る先の印を付ける。
_TABLE_HEADING: Final = re.compile(r"<h6>(\d+)((?:・\d+)*)\. ")


def _variant_of_heading(title: str) -> Variant | None:
    """組の見出し（`標準の組（standard）` など）の組。見出しの末尾の括弧の中の組の名前で決める。"""
    for variant in VARIANTS:
        if title.endswith(f"（{variant.value}）"):
            return variant
    return None


def _detail_markdown(report: str) -> dict[Variant, list[str]]:
    """`report.md` の文から、組ごとの「取引の診断（判定に使わない）」の小見出しの中身の行を取り
    出す（小見出しの行の次から、同じ深さ以上の次の見出しの前まで）。"""
    found: dict[Variant, list[str]] = {}
    in_section = False
    variant: Variant | None = None
    collecting: Variant | None = None
    for line in report.splitlines():
        heading = _HEADING.match(line)
        if heading is not None:
            level, title = len(heading.group(1)), heading.group(2).strip()
            if level <= 4:
                collecting = None
            if level <= 2:
                in_section = level == 2 and title.startswith(_DIAGNOSIS_SECTION)
                variant = None
            elif level == 3:
                variant = _variant_of_heading(title) if in_section else None
            elif level == 4 and variant is not None and title == DETAIL_HEADING:
                if variant not in found:
                    collecting = variant
                    found[variant] = []
                continue
        if collecting is not None:
            found[collecting].append(line)
    return found


def detail_tables(report: str) -> dict[Variant, str]:
    """組ごとの細かい表の HTML（見つからない組は入らない）。

    変換は「結果」と同じ `markdown_html.convert`。表ごとの見出しに、要点の「表を開く」で移る先の
    印（`id="diag-<組>-t<表の最初の番号>"`）を付ける。
    """
    tables: dict[Variant, str] = {}
    for variant, lines in _detail_markdown(report).items():
        converted = convert("\n".join(lines)).preamble
        tables[variant] = _TABLE_HEADING.sub(_table_anchor(variant), converted)
    return tables


def _table_anchor(variant: Variant) -> Callable[[re.Match[str]], str]:
    def anchor(match: re.Match[str]) -> str:
        first, rest = match.group(1), match.group(2)
        return f'<h6 id="diag-{variant.value}-t{first}">{first}{rest}. '

    return anchor


_NUMBERED: Final = re.compile(r'<h6 id="diag-[a-z]+-t\d+">([\d・]+)\. ')


def _table_range(detail: str) -> str:
    """折りたたみの題に添える表の番号の範囲（例「（1〜10）」。見出しの番号から数えるだけ）。"""
    numbers = [int(number) for found in _NUMBERED.findall(detail) for number in found.split("・")]
    if not numbers:
        return ""
    return f"（{min(numbers)}〜{max(numbers)}）"


def _detail_part(diagnostics: VersionDiagnostics, details: Mapping[Variant, str]) -> str:
    folds: list[str] = []
    for variant in VARIANTS:
        label = _GROUP_LABELS[variant]
        if diagnostics.of(variant).state is DiagnosticsState.NOT_RUN:
            folds.append(
                f'<p class="diag-note">{label}は実行していないので、細かい表はありません。</p>'
            )
            continue
        detail = details.get(variant)
        if detail is None:
            folds.append(
                f'<p class="diag-note">{label}の細かい表は「結果」の 9. 診断にあります。</p>'
            )
            continue
        folds.append(
            f'<details class="sec diag-fold" id="diag-fold-{variant.value}"><summary>{label}の'
            f"細かい表{_table_range(detail)}</summary>"
            '<div class="body"><p class="diag-note">レポートの「9. 診断」の取引の診断と同じ表です'
            f"（画面では作り直さない）。</p>{detail}</div></details>"
        )
    return '<h3 class="diag-h3">細かい表</h3>' + "".join(folds)


# --- タブ全体 --------------------------------------------------------------------------------


def _count_text(item: VariantDiagnostics) -> str:
    label = _GROUP_LABELS[item.variant]
    if item.summary is None:
        return f"{label} ―（{_STATE_WORDS.get(item.state, '')}）"
    return f"{label} {item.summary.costs.trade_count} 件"


def _basis(diagnostics: VersionDiagnostics) -> str:
    counts = "・".join(_count_text(item) for item in diagnostics.variants)
    missing = "・".join(
        f"{_GROUP_LABELS[item.variant]} {item.summary.r_unavailable_count} 件"
        for item in diagnostics.variants
        if item.summary is not None
    )
    excluded = f"R が決まらない取引は R の値から外します（{missing}）。" if missing else ""
    return (
        f'<p class="diag-basis">対象: 各 fold で選ばれた試行の、検証区間の完了取引 — {counts}。'
        f"{excluded}R = エントリーのときの、エントリー価格から最初のストップロスまでの損失の"
        "見込みの額。損益を「最初に取ったリスクの何倍か」でそろえた値です。2 つの組は、日足の"
        "区切りなど時刻の扱いの仮説だけが違う実行です。</p>"
    )


_LEAD: Final = (
    '<p class="diag-lead">負けた原因の手がかりを、結果を見る前に決めた 4 つの問いで並べます。値は'
    "レポートの「9. 診断」の取引の診断と同じ値で、この画面は合否や印を付けません。</p>"
)
_TAIL: Final = (
    '<p class="diag-note">前の版と並べて見るときは「版の比較」を開きます（レポートの 9. 診断が'
    "左右に並びます）。</p>"
)


#: 費用の前提の注記の題と文（D48 第9.6節。人間が見た見本の字句）。固定の幅の版には無い。
_PREMISE_NOTES: Final[Mapping[CostPremise, tuple[str, str]]] = {
    CostPremise.TIME_TABLE: (
        "費用は時刻で変わる幅（仮定付き）",
        "スプレッドを、時刻と曜日で変わる幅の表で計算した版です。「仮定付き」は、表の幅を実際の"
        "取引との照合でまだ確かめていない、という意味です。固定の幅で計算した版とは費用の前提が"
        "違うので、数字を並べて比べないでください（表の版は「結果」の 7. 比較の前提にあります）。",
    ),
    CostPremise.MIXED: (
        "費用の前提が混ざっています",
        "この版には、時刻と曜日で変わる幅の表（仮定付き）で計算した実行と、固定の幅で計算した実行の"
        "両方があります。「仮定付き」は、表の幅を実際の取引との照合でまだ確かめていない、という意味"
        "です。ほかの版と数字を並べて比べないでください（本数は「結果」の 7. 比較の前提にあり"
        "ます）。",
    ),
    CostPremise.UNKNOWN: (
        "費用の前提を確かめられません",
        "時刻で変わる幅の表を使ったかどうかが、設定と記録で食い違うか、記録を読めません。ほかの版と"
        "数字を並べて比べないでください。判定は変わりません。",
    ),
}


def _premise_note(premise: CostPremise) -> str:
    found = _PREMISE_NOTES.get(premise)
    if found is None:
        return ""
    title, text = found
    return f'<div class="diag-cost"><b>{_esc(title)}</b><p>{_esc(text)}</p></div>'


def tab_html(
    version: int,
    diagnostics: VersionDiagnostics,
    details: Mapping[Variant, str],
    premise: CostPremise = CostPremise.FIXED,
) -> str:
    """版 1 つの「診断」のタブの中身（D48 §3.3 の順）。`premise` は費用の前提（D48 第9.6節）。

    両方の組が同じ「無い」状態（途中で止まった・実装の前）なら、見出しと理由の 1 文だけ
    （D48 §7.1）。それ以外は、組ごとの状態で 2 列に出す（要点を出さない組は、その列に理由の文）。
    """
    head = (
        f'<h2 class="diag-h2">診断 — 版 {version} の負け方の要点'
        '<span class="diag-chip">判定に使わない表示</span></h2>'
    )
    shared = diagnostics.shared_message
    if shared is not None:
        return f'<div class="diag">{head}<div class="diag-box">{_esc(shared)}</div></div>'
    return (
        '<div class="diag">'
        + head
        + _premise_note(premise)
        + _LEAD
        + _basis(diagnostics)
        + _summary_table(diagnostics)
        + _segment_box(diagnostics)
        + _detail_part(diagnostics, details)
        + _TAIL
        + "</div>"
    )


#: 「診断」のタブの見た目（見本 `D48_mockup/diagnostics_tab_sample.html` の形を、研究の画面の今の
#: 色の変数で書いた）。赤は `--bad` の文字色だけ（前提の決定 7）。緑（`--good`）は使わない。
DIAGNOSTICS_CSS: Final = """
.diag h2.diag-h2 { font-size: 19px; margin: 0 0 6px; font-weight: 800; }
.diag-chip { display: inline-block; background: var(--soft); border: 1px solid var(--line);
  border-radius: 999px; padding: 1px 10px; font-size: 12px; color: var(--muted);
  margin-left: 8px; font-weight: 600; vertical-align: 3px; }
.diag-cost { border: 1px solid var(--line); border-left: 4px solid var(--muted);
  border-radius: 4px; background: var(--soft); padding: 10px 14px; margin: 10px 0 14px;
  max-width: 70em; }
.diag-cost b { display: block; font-size: 15px; }
.diag-cost p { margin: 3px 0 0; font-size: 13.5px; }
.diag-lead { margin: 4px 0 6px; max-width: 60em; }
.diag-basis { font-size: 13px; color: var(--muted); margin: 0 0 14px; max-width: 70em; }
table.diag-summary { width: 100%; font-size: 14px; }
table.diag-summary th, table.diag-summary td { padding: 6px 10px; }
table.diag-summary tbody tr td { background: none; }
table.diag-summary td.diag-v { text-align: right; white-space: nowrap; }
table.diag-summary td.diag-q { width: 27%; background: color-mix(in srgb, var(--soft) 60%,
  transparent); }
.diag-q b { display: block; font-size: 15px; }
.diag-q .diag-sub { display: block; font-size: 13px; margin-top: 2px; }
.diag-q .diag-next { display: block; font-size: 12.5px; color: var(--muted); margin-top: 6px; }
.diag-few { color: var(--muted); font-size: 13px; white-space: normal; }
.diag-neg { color: var(--bad); }
td.diag-link { white-space: nowrap; font-size: 13px; }
.diag-open { border: 0; background: none; padding: 0; font: inherit; color: var(--accent);
  cursor: pointer; }
.diag-open:hover { text-decoration: underline; }
.diag-ext { border: 1px solid var(--line); border-radius: 8px; padding: 12px 16px;
  margin: 16px 0 0; background: var(--panel); }
.diag-ext h3 { font-size: 15px; margin: 0 0 4px; }
.diag-cav { font-size: 13px; color: var(--muted); margin: 8px 0 0; }
.diag-note { font-size: 13px; color: var(--muted); margin: 10px 0; }
.diag h3.diag-h3 { font-size: 16px; margin: 22px 0 8px; }
.diag-box { border-left: 4px solid var(--warn-dot); background: var(--warn-soft);
  padding: 10px 14px; margin: 12px 0; font-size: 14px; }
"""
