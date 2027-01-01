"""D48 の実装 PR 2 のテスト（研究の画面の戦略のページの「診断」のタブ）。

すべて人工のデータ（`d48_diagnostics_fixture` の架空の取引、`tools.viewer.demo_diagnostics` の
架空の取引、テストの固定の期待値のレポート `tests/golden/search/expected*/`）。本物の `runs/`・版の
ディレクトリ・キャッシュは開かない（D48 §8.4）。決まった決まり 1 つにつきテスト 1 つ
（赤い文字の範囲・
同じ値の並び・選べる区分が足りない・読めないときの文・キャッシュが無いときも画面が出る・5 分の決まり
（キャッシュで読み直さない））と、D48 §9.2 の照合表 G1〜G10 を確かめる。

ページの中のスクリプトは、node があるときだけ、最小の作り物の DOM の上で動かす（無ければ飛ばす）。
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from decimal import ROUND_DOWN, Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.evaluation.adapters import search_report
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.trade_diagnostics import MIN_SEGMENT_TRADES
from odyssey_fx.evaluation.domain.trade_segments import SegmentKind, TradingSession
from odyssey_fx.evaluation.domain.variant import Variant
from tests.unit.test_research_viewer import (
    REPORT,
    run_viewer,
    strategy_page_text,
    write_run,
)
from tests.unit.tools.d48_diagnostics_fixture import (
    Trade,
    build_report,
    outcome_with,
    unavailable_report,
    write_report,
)
from tools.viewer import demo_diagnostics, diagnostics_data, diagnostics_tab
from tools.viewer import research_viewer as rv
from tools.viewer.diagnostics_data import (
    REASON_MISMATCH,
    CostPremise,
    DiagnosticsState,
    PickedSegment,
    SegmentPicks,
    VariantDiagnostics,
    VersionDiagnostics,
    cache_path,
    read_version_diagnostics,
)
from tools.viewer.diagnostics_tab import (
    DIAGNOSTICS_CSS,
    FEW_TEXT,
    detail_tables,
    tab_html,
)
from tools.viewer.markdown_html import convert

STANDARD, CANDIDATE = Variant.STANDARD, Variant.CANDIDATE
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node が無い")
GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "search"


def _losing_book() -> list[Trade]:
    """勝ち 30 件（+900 円）・負け 30 件（−1,100 円）・費用で負けに替わった 2 件（−50 円）。

    手計算（`test_d48_diagnostics_data.py` と同じ本）: 費用の後の合計 −6,100 円、費用の前の合計
    +100 円、費用の前は勝ちで後は負けの取引 2 件、対象 62 件。
    """
    wins = [Trade(900, mfe_r="2", mae_r="0.8") for _ in range(30)]
    losses = [Trade(-1100, mfe_r="1.2", mae_r="1", moves_r=("-0.1", "-0.3", "-0.5", "-0.9"))] * 30
    flipped = [Trade(-50, mfe_r="0.4", mae_r="0.5")] * 2
    return wins + losses + flipped


def _section(*reports: Any) -> str:
    """レポートの書き手の小見出しの本文で作った「9. 診断」の節（`demo_diagnostics` と同じ作り）。"""
    lines = ["", "## 9. 診断（判定に使わない）", ""]
    for report in reports:
        label = "標準の組（standard）" if report.variant is STANDARD else "候補の組（candidate）"
        lines.extend([f"### {label}", "", "#### 取引の診断（判定に使わない）", ""])
        lines.extend(demo_diagnostics._section_lines(report))
        lines.append("")
    return "\n".join(lines) + "\n"


def _version(tmp_path: Path, *reports: Any) -> tuple[Path, dict[str, Any]]:
    """人工の版のディレクトリ（診断のファイルと、記録の欄と、レポートの「9. 診断」の節）。"""
    directory = tmp_path / "v"
    directory.mkdir(parents=True, exist_ok=True)
    outcome = outcome_with({report.variant: write_report(directory, report) for report in reports})
    (directory / "report.md").write_text(REPORT + _section(*reports), encoding="utf-8")
    return directory, outcome


def _tab(tmp_path: Path, *reports: Any) -> str:
    directory, outcome = _version(tmp_path, *reports)
    diagnostics = read_version_diagnostics(directory, outcome)
    text = (directory / "report.md").read_text(encoding="utf-8")
    return tab_html(3, diagnostics, detail_tables(text))


def _summary_part(tab: str) -> str:
    """要点の表と一番良い・悪い区分の枠（細かい表の前まで）。"""
    return tab.split('<h3 class="diag-h3">細かい表</h3>', 1)[0]


def _detail_part(tab: str) -> str:
    return tab.split('<h3 class="diag-h3">細かい表</h3>', 1)[1]


# --- 候補の組を実行していない版（D68 §3.3）--------------------------------------------------------


def test_a_candidate_variant_that_was_not_run_is_said_so_everywhere(tmp_path: Path) -> None:
    """件数の行・要点の表・細かい表のどれも「実行していない」と出し、無い表や古い版へ案内しない。
    標準の組は今までどおり。"""
    directory, outcome = _version(tmp_path, build_report(_losing_book()))
    outcome["search"] = {"variants": {"standard": {}, "candidate": None}}
    report = (directory / "report.md").read_text(encoding="utf-8")
    report += "### 候補の組（candidate）\n\n標準の組が満たさなかったので、走らせていない。\n"
    tab = tab_html(3, read_version_diagnostics(directory, outcome), detail_tables(report))
    assert "標準の組 62 件・候補の組 ―（実行していない）" in tab
    assert tab.count("標準の組が満たさなかったので、候補の組は実行していません。") == 1
    detail = _detail_part(tab)
    assert "候補の組は実行していないので、細かい表はありません。" in detail
    assert 'id="diag-fold-standard"' in detail and 'id="diag-fold-candidate"' not in detail
    assert "候補の組の細かい表は「結果」" not in tab and "作り直しません" not in tab


# --- 赤い文字の範囲（前提の決定 7）----------------------------------------------------------------


def test_only_negative_values_in_the_summary_and_the_box_are_red(tmp_path: Path) -> None:
    """負の値（ファイルの値が 0 未満）の数の文字だけが `--bad` の赤。符号「−」は残す。正の値・0・
    割合・件数には色が無く、緑は使わない。細かい表は「結果」と同じ見た目（色なし）。"""
    tab = _tab(
        tmp_path,
        build_report(_losing_book()),
        build_report(_losing_book(), variant=CANDIDATE),
    )
    summary = _summary_part(tab)
    red = re.findall(r'<span class="diag-neg">([^<]*)</span>', summary)
    assert red, summary
    assert all(text.startswith("−") for text in red)  # 符号を残す（U+2212）
    # 費用の後の合計 −6,100 円は赤。費用の前の合計 +100 円は色なし。
    assert '<span class="diag-neg">−6,100 円</span>' in summary
    assert "+100 円" in summary and '<span class="diag-neg">+100 円</span>' not in summary
    # 割合（%）と件数には色を付けない。
    assert not any(text.endswith(("%", "件")) for text in red)
    # 細かい表には赤い文字が無い（「結果」と同じ HTML）。
    assert "diag-neg" not in _detail_part(tab)
    # 赤は今の画面の `--bad` の文字色だけ。緑（`--good`）は使わない。
    assert ".diag-neg { color: var(--bad); }" in DIAGNOSTICS_CSS
    assert "--good" not in DIAGNOSTICS_CSS and "green" not in DIAGNOSTICS_CSS


def test_a_negative_value_rounding_to_zero_keeps_its_sign_and_color() -> None:
    """丸めで 0.00 になる負の値も、ファイルの値の符号で「−」を残して赤にする（D48 §4.3）。"""
    assert diagnostics_tab._mean_r(Decimal("-0.001")) == '<span class="diag-neg">−0.00 R</span>'
    assert diagnostics_tab._mean_r(Decimal("0.001")) == "+0.00 R"
    assert diagnostics_tab._mean_r(Decimal(0)) == "0.00 R"
    assert diagnostics_tab._median_r(Decimal("1.625")) == "1.62 R"  # 偶数への丸め
    assert diagnostics_tab._money(Decimal("-184000.4"), "JPY") == (
        '<span class="diag-neg">−184,000 円</span>'
    )


def test_the_numbers_do_not_depend_on_the_callers_decimal_context() -> None:
    """表示は呼び出し元の Decimal context（精度など）に依らない（Codex 1 巡目）。"""
    expected = (
        diagnostics_tab._money(Decimal("184000.4"), "JPY"),
        diagnostics_tab._mean_r(Decimal("-0.123456")),
        diagnostics_tab._percent(Decimal("0.2312345")),
    )
    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_DOWN
        assert (
            diagnostics_tab._money(Decimal("184000.4"), "JPY"),
            diagnostics_tab._mean_r(Decimal("-0.123456")),
            diagnostics_tab._percent(Decimal("0.2312345")),
        ) == expected
    assert expected == ("+184,000 円", '<span class="diag-neg">−0.12 R</span>', "23.1%")


def test_percentages_use_the_same_rounding_as_the_report() -> None:
    """割合は百分率の小数第 1 位で、レポートの書き手と同じ丸め（偶数への丸め）。"""
    for raw in ("0.23125", "0.23175", "0.5", "0.0005", "1"):
        value = Decimal(raw)
        assert diagnostics_tab._percent(value) == search_report._percent(value)


# --- 同じ値の並びと、選べる区分が足りないとき（前提の決定 21・22）---------------------------------


def _picks(*means: str) -> SegmentPicks:
    items = [
        PickedSegment(SegmentKind.SESSION, session.value, Decimal(mean), 40, 41)
        for session, mean in zip(TradingSession, means, strict=False)
    ]
    top = max(item.mean_r for item in items)
    bottom = min(item.mean_r for item in items)
    return SegmentPicks(
        total=len(items) + 1,
        eligible=len(items),
        best=tuple(item for item in items if item.mean_r == top),
        worst=tuple(item for item in items if item.mean_r == bottom),
    )


def _with_picks(tmp_path: Path, picks: SegmentPicks) -> str:
    directory, outcome = _version(tmp_path, build_report(_losing_book()))
    found = read_version_diagnostics(directory, outcome).of(STANDARD)
    assert found.summary is not None
    summary = type(found.summary)(
        schema_version=found.summary.schema_version,
        diagnostics_version=found.summary.diagnostics_version,
        folds=found.summary.folds,
        costs=found.summary.costs,
        excursions=found.summary.excursions,
        segments=picks,
    )
    diagnostics = VersionDiagnostics(
        (
            VariantDiagnostics(STANDARD, DiagnosticsState.AVAILABLE, summary=summary),
            VariantDiagnostics(CANDIDATE, DiagnosticsState.UNREADABLE, reason=REASON_MISMATCH),
        )
    )
    return tab_html(1, diagnostics, {})


def test_segments_with_the_same_value_are_all_listed(tmp_path: Path) -> None:
    """一番の値が同じ区分は、すべて並べる（決まった順で 1 つに絞らない）。"""
    tab = _with_picks(tmp_path, _picks("0.2", "0.2", "-0.1", "-0.1", "0.05"))
    box = tab.split('<div class="diag-ext">', 1)[1]
    best = box.split("いちばん大きい区分</td>", 1)[1].split("</tr>", 1)[0]
    worst = box.split("いちばん小さい区分</td>", 1)[1].split("</tr>", 1)[0]
    assert "東京（時間帯）" in best and "ロンドン（時間帯）" in best
    assert "ロンドン・ニューヨークの重なり（時間帯）" in worst and "ニューヨーク（時間帯）" in worst
    assert best.count("<div>") == 2 and worst.count("<div>") == 2
    assert '<span class="diag-neg">−0.10 R</span>（41 件。R が決まる 40 件）' in worst
    assert "+0.20 R（41 件。R が決まる 40 件）" in best
    # 判定の言葉を付けない。
    assert not any(word in box for word in ("得意", "弱点", "良い戦略", "悪い戦略"))


def test_too_few_segments_to_pick_says_so(tmp_path: Path) -> None:
    """選べる区分が 2 つ未満なら選ばずに「選べる区分が足りない（件数 30 以上の区分が n 個）」。"""
    picks = SegmentPicks(total=12, eligible=1, best=(), worst=())
    tab = _with_picks(tmp_path, picks)
    text = f"選べる区分が足りない（件数 {MIN_SEGMENT_TRADES} 以上の区分が 1 個）"
    box = tab.split('<div class="diag-ext">', 1)[1]
    assert box.count(text) == 2  # 一番大きい区分の行と一番小さい区分の行
    # 選べない組の添える文は出さない。次に確かめることは常に出す。
    assert "の区分（全" not in box
    assert "次に確かめること: その区分に頼っていないか" in box


def test_the_caveat_counts_m_and_n_per_group(tmp_path: Path) -> None:
    """添える文の M と N は組ごとに数える。2 つの組で同じなら 1 文、違えば組ごとに 1 文。"""
    same = _tab(
        tmp_path / "same",
        build_report(_losing_book()),
        build_report(_losing_book(), variant=CANDIDATE),
    )
    assert same.count("1 件あたり平均（R）がいちばん大きい区分と小さい区分を選んだ値です") == 1
    other = _tab(
        tmp_path / "other",
        build_report(_losing_book()),
        build_report(_losing_book() + _losing_book(), variant=CANDIDATE),
    )
    found = re.findall(r"<p class=\"diag-cav\">(標準の組|候補の組): 件数 \d+ 以上の", other)
    if len(found) == 2:
        assert found == ["標準の組", "候補の組"]
    else:  # 2 つの組の M と N が同じなら 1 文
        assert other.count("いちばん大きい区分と小さい区分を選んだ値です") == 1


# --- 読めないときの文と、組ごとの状態（D48 §7.1、前提の決定 10）-----------------------------------


def test_an_unreadable_group_shows_its_reason_in_its_column_without_paths(tmp_path: Path) -> None:
    """片方の組だけ読めない版は、その組の列だけに理由の文。保存先のパスは出さない。"""
    directory, outcome = _version(
        tmp_path, build_report(_losing_book()), build_report(_losing_book(), variant=CANDIDATE)
    )
    # 候補の組のファイルを、別の取引の本の（正しい形の）値に書き換える: 記録と合わない。
    other = build_report(_losing_book()[:40], variant=CANDIDATE)
    write_report(directory / "elsewhere", other)
    candidate = directory / "search" / "trade_diagnostics_candidate.json"
    candidate.write_bytes(
        (directory / "elsewhere" / "search" / "trade_diagnostics_candidate.json").read_bytes()
    )
    diagnostics = read_version_diagnostics(directory, outcome)
    tab = tab_html(1, diagnostics, {})
    # 組の列の中の文は見本の形「この組の…」（人間の決定 2026-12-18、PR 2 の問い 4）。
    message = "この組の診断のファイルを読めません（" + REASON_MISMATCH + "）。判定は変わりません。"
    first_row = tab.split("<tbody>", 1)[1].split("</tr>", 1)[0]
    cells = re.findall(r'<td class="diag-v">(.*?)</td>', first_row)
    assert len(cells) == 2
    assert message in cells[1] and message not in cells[0]
    assert str(tmp_path) not in tab and "trade_diagnostics_" not in tab
    assert "候補の組 ―（読めない）" in tab


def test_both_groups_absent_in_the_same_way_give_one_sentence(tmp_path: Path) -> None:
    """両方の組が同じ「無い」状態（途中で止まった・実装の前）のときだけ、タブの中を 1 文にする。"""
    stopped = tab_html(2, read_version_diagnostics(tmp_path, None), {})
    assert "この版は途中で止まったので、取引の診断はありません。" in stopped
    assert "diag-summary" not in stopped
    before = tab_html(2, read_version_diagnostics(tmp_path, {"search": {}}), {})
    assert "取引の診断を作るようになる前に実行した版です" in before
    assert "diag-summary" not in before
    # 片方だけ出せなかった版は 1 文にせず、その組の列に理由の文。
    directory, outcome = _version(
        tmp_path / "unav",
        build_report(_losing_book()),
        unavailable_report("人工の理由", variant=CANDIDATE),
    )
    mixed = tab_html(2, read_version_diagnostics(directory, outcome), {})
    # 組の列の中の文は「この組の…」（PR 2 の問い 4）。括弧の中の理由は材料のまま。
    assert "この組の取引の診断は出せませんでした（理由: 人工の理由）。判定は変わりません。" in mixed
    assert "この版の取引の診断は出せませんでした" not in mixed
    assert "diag-summary" in mixed


def test_both_unreadable_groups_show_the_column_sentence_in_each_column(tmp_path: Path) -> None:
    """両方の組が読めない版は 1 文にまとめず（PR 2 の問い 2）、各列に「この組の…」（問い 4）。"""
    directory, outcome = _version(
        tmp_path, build_report(_losing_book()), build_report(_losing_book(), variant=CANDIDATE)
    )
    outcome["trade_diagnostics"] = "壊れた欄"
    tab = tab_html(6, read_version_diagnostics(directory, outcome), {})
    first_row = tab.split("<tbody>", 1)[1].split("</tr>", 1)[0]
    cells = re.findall(r'<td class="diag-v">(.*?)</td>', first_row)
    assert len(cells) == 2
    assert all("この組の診断のファイルを読めません（" in cell for cell in cells)
    assert "どちらの組も" not in tab and "diag-summary" in tab


def test_a_missing_table_says_so_only_in_its_rows(tmp_path: Path) -> None:
    """一部だけある版（表ごとに「出せない」か、古い形の版で表が無い）は、該当の行だけに理由。"""
    tab = _tab(
        tmp_path,
        build_report(_losing_book(), excursions_reason="人工の理由"),
        build_report(_losing_book(), variant=CANDIDATE, schema=1),
    )
    summary = _summary_part(tab)
    assert "この値は出せませんでした（人工の理由）" in summary
    assert "この版には無い表です（実装の前の形）" in summary
    # 費用の行（表 1）は両方の組とも値を出す。
    first_row = summary.split("<tbody>", 1)[1].split("</tr>", 1)[0]
    assert "この値は" not in first_row and "無い表" not in first_row


# --- 件数の守り（前提の決定 8、照合表 G5）---------------------------------------------------------


def test_the_count_guard_switches_at_the_evaluation_threshold(tmp_path: Path) -> None:
    """R が決まる取引が下限より 1 件少ないと平均（R）を出さず、下限なら出す（評価の側の印）。"""
    few = [Trade(500) for _ in range(MIN_SEGMENT_TRADES - 1)] + [Trade(500, risk=None)]
    enough = [Trade(500) for _ in range(MIN_SEGMENT_TRADES)]
    tab_few = _summary_part(_tab(tmp_path / "few", build_report(few)))
    tab_enough = _summary_part(_tab(tmp_path / "enough", build_report(enough)))
    gross_few = tab_few.split("費用を引く前の 1 件あたり平均</td>", 1)[1].split("</td>", 1)[0]
    gross_enough = tab_enough.split("費用を引く前の 1 件あたり平均</td>", 1)[1].split("</td>", 1)[0]
    assert f'<span class="diag-few">{FEW_TEXT}</span>（合計 +18,000 円）' in gross_few
    assert gross_enough.startswith('<td class="diag-v">+0.60 R（合計 +18,000 円）')
    assert FEW_TEXT == f"件数が少ない（{MIN_SEGMENT_TRADES} 件未満）"


# --- 細かい表（決定 D48-4、前提の決定 13）---------------------------------------------------------


def _golden_reports() -> list[Path]:
    return sorted(
        path
        for path in GOLDEN.glob("expected*/*_report.md")
        if diagnostics_tab.DETAIL_HEADING in path.read_text(encoding="utf-8")
    )


def test_the_detail_tables_are_cut_from_the_report_by_the_heading() -> None:
    """固定の期待値のレポート（形の版 1〜4 の診断を含む）から、組ごとの小見出しを切り出せて、
    「結果」の 9 節目と同じ HTML（見出しの移る先の印だけが違う）になる（D48 §11.2 の 4）。候補の組の
    小見出しは、候補の組を実行していない版にだけ無い（D68 §3.3）。"""
    reports = _golden_reports()
    assert len(reports) >= 5
    seen = set()
    for path in reports:
        text = path.read_text(encoding="utf-8")
        tables = detail_tables(text)
        not_run = "\n標準の組が満たさなかったので、実行していない。\n" in text
        seen.add(not_run)
        assert set(tables) == ({STANDARD} if not_run else {STANDARD, CANDIDATE}), path
        section = next(s for s in convert(text).sections if s.title.startswith("9. 診断"))
        for variant, detail in tables.items():
            plain = re.sub(r' id="diag-[a-z]+-t\d+"', "", detail)
            assert plain in section.html, (path, variant)
            # 表の見出しには、要点の「表を開く」で移る先の印が付く（表の最初の番号）。
            for number, prefix in (("1", "1. "), ("2", "2・3. "), ("4", "4. "), ("5", "5. ")):
                if f"<h6>{prefix}" in section.html:
                    assert f'<h6 id="diag-{variant.value}-t{number}">{prefix}' in detail
            assert "<h6>" not in detail.replace('<h6 id="', "")  # 印の無い表の見出しは無い
            # 局面の小見出しなど、取引の診断の後ろの小見出しは入らない。
            assert "局面（判定に使わない）" not in detail
    assert seen == {True, False}


def test_a_report_without_the_heading_points_to_the_results_tab(tmp_path: Path) -> None:
    """小見出しが見つからない版は、折りたたみの代わりに「細かい表は『結果』の 9. 診断に
    あります」の 1 文。"""
    assert detail_tables(REPORT) == {}
    directory, outcome = _version(tmp_path, build_report(_losing_book()))
    tab = tab_html(1, read_version_diagnostics(directory, outcome), {})
    assert "標準の組の細かい表は「結果」の 9. 診断にあります。" in tab
    assert "<details" not in tab


def test_the_detail_folds_are_closed_and_titled_by_their_tables(tmp_path: Path) -> None:
    tab = _tab(
        tmp_path,
        build_report(_losing_book(), schema=4),
        build_report(_losing_book(), variant=CANDIDATE, schema=3),
    )
    detail = _detail_part(tab)
    assert '<details class="sec diag-fold" id="diag-fold-standard"><summary>' in detail
    # 題の表の番号の範囲は、切り出した見出しの番号から数える（今の書き手は古い形の版にも
    # 「10.」の小見出しを出す）。
    assert "<summary>標準の組の細かい表（1〜10）</summary>" in detail
    assert "<summary>候補の組の細かい表（1〜10）</summary>" in detail
    assert '<details class="sec diag-fold" id="diag-fold-standard" open' not in detail


# --- 要点の値がファイルの値（照合表 G3・G4）-------------------------------------------------------


def test_the_summary_shows_the_values_of_the_file(tmp_path: Path) -> None:
    tab = _summary_part(_tab(tmp_path, build_report(_losing_book())))
    assert "標準の組 62 件・候補の組 ―（取引の診断の無い版）" in tab
    assert "R が決まらない取引は R の値から外します（標準の組 0 件）。" in tab
    assert '<td>費用の前は勝ちで、後は負けになった取引</td><td class="diag-v">2 件 / 62 件' in tab
    # 最大含み益が 1 R 以上に届いたのに負けた取引: 30 件（R が決まる負けの 32 件のうち）。
    assert "30 件（R が決まる負けの 93.8%）" in tab
    assert "勝ち 2.00 R / 負け 1.20 R" in tab
    # 判定の言葉・印は付けない。
    assert not any(word in tab for word in ("当たる", "当たらない", "合格", "不合格"))


# --- 画面への組み込み（照合表 G1・G2・G9・G10）----------------------------------------------------


def _page_data(page: str) -> dict[str, Any]:
    raw = page.split('<script id="data" type="application/json">', 1)[1].split("</script>")[0]
    data: dict[str, Any] = json.loads(raw)
    return data


def _diagnosed_run(root: Path) -> Path:
    directory = write_run(root, 1, [20, 50])
    demo_diagnostics.add_diagnostics(directory, "normal")
    return directory


def test_the_strategy_page_has_four_tabs_and_the_diagnostics_payload(tmp_path: Path) -> None:
    _diagnosed_run(tmp_path)
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    assert (
        'const TABS = [["strategy", "戦略"], ["results", "結果"], ["diagnostics", "診断"],\n'
        '    ["compare", "版の比較"]];'
    ) in page
    (version,) = _page_data(page)["versions"]
    tab = version["diagnostics"]
    assert tab.startswith('<div class="diag"><h2 class="diag-h2">診断 — 版 1 の負け方の要点')
    assert '<span class="diag-chip">判定に使わない表示</span>' in tab
    assert "負けた原因の手がかりを、結果を見る前に決めた 4 つの問いで並べます。" in tab
    assert DIAGNOSTICS_CSS in page
    # 「結果」の節は今のまま（G10）。
    assert [section["title"] for section in version["sections"]][:2] == [
        "1. 判定",
        "3. fold ごとの成績",
    ]


_PREMISE_TITLES = {
    "spread_table": "費用は時刻で変わる幅（仮定付き）",
    "spread_mixed": "費用の前提が混ざっています",
    "spread_unknown": "費用の前提を確かめられません",
}
_FIXED_SENTENCE = "費用はペアごとの固定値で、時間帯で変わる費用は入っていない"
_TABLE_SENTENCE = (
    "スプレッドは時刻と曜日で変わる幅の表の値（仮定付き）。スリッページはペアごとの固定値、"
    "手数料は全ペア共通の固定値"
)


@pytest.mark.parametrize("state", list(_PREMISE_TITLES))
def test_the_premise_note_is_right_under_the_heading_of_the_diagnostics_tab(
    tmp_path: Path, state: str
) -> None:
    """レポートの書き手の本物の行から作った人工の版で、注記・細かい表の文・範囲（診断のタブだけ）を
    見る（D48 第9.6節の 1・a・c・d・e）。キャッシュを使う 2 回目の作り直しでも同じ。"""
    demo_diagnostics.add_diagnostics(write_run(tmp_path, 1, [20, 50]), state)
    for _ in range(2):
        run_viewer(tmp_path)
        page = strategy_page_text(tmp_path, "synthetic_cross")
        (version,) = _page_data(page)["versions"]
        tab = version["diagnostics"]
        head, rest = tab.split("</h2>", 1)
        assert "diag-cost" not in head
        assert rest.startswith(f'<div class="diag-cost"><b>{_PREMISE_TITLES[state]}</b><p>')
        assert tab.count('<div class="diag-cost">') == 1
        assert rest.split("</p></div>", 1)[1].startswith('<p class="diag-lead">')
        # 細かい表の文は表の版の文（両方の組）。混ざる版だけ、混ざっている旨が続く。
        assert tab.count(_TABLE_SENTENCE) == 2 and _FIXED_SENTENCE not in tab
        mixed = _TABLE_SENTENCE + "。固定の幅の実行も混ざっている"
        assert tab.count(mixed) == (2 if state == "spread_mixed" else 0)
        others = json.dumps({**version, "diagnostics": ""}, ensure_ascii=False)
        assert "diag-cost" not in others


#: 組の単位の run の評価の記録（人工）: 表を使った run・固定の幅の run・形が違って読めない記録。
_GROUP_RUNS: dict[str, tuple[object, ...]] = {
    "table": demo_diagnostics._UNIT_RUNS["table"],
    "fixed": ({},),
    "unreadable": ([],),
}


@pytest.mark.parametrize(
    "spreads",
    [
        # 仮決定 9: 片方の組の実行が全部「表」、もう片方が全部「固定の幅」。
        ("table", "fixed"),
        ("fixed", "table"),
        # 仮決定 10: 実行はあるが、どちらの組も評価の記録を 1 つも読めない。
        ("unreadable", "unreadable"),
    ],
)
def test_the_note_stays_time_varying_when_a_group_has_the_fixed_width_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spreads: tuple[str, str]
) -> None:
    """注記は結末記録と実験設定で決まるので、固定の幅の文が出る組があっても「時刻で変わる幅」のまま。
    レポートの文は組ごとの評価の記録で決まる（D48 第9.6節の仮決定 9・10）。"""
    monkeypatch.setattr(demo_diagnostics, "_UNIT_RUNS", _GROUP_RUNS)
    directory = write_run(tmp_path, 1, [20, 50])
    premise, section = ["", "## 7. 比較の前提"], ["", "## 9. 診断（判定に使わない）", ""]
    digests = {}
    for variant, spread in zip((STANDARD, CANDIDATE), spreads, strict=True):
        report = build_report(_losing_book(), variant=variant)
        digests[variant] = write_report(directory, report)
        lines, basis = demo_diagnostics._report_lines(report, spread)
        label = f"### {'標準' if variant is STANDARD else '候補'}の組（{variant.value}）"
        premise.extend(["", label, *basis])
        section.extend([label, "", "#### 取引の診断（判定に使わない）", "", *lines, ""])
    demo_diagnostics._use_spread_table(directory)
    path = directory / "experiment_outcome.json"
    outcome = json.loads(path.read_text(encoding="utf-8"))
    outcome["trade_diagnostics"] = outcome_with(digests)["trade_diagnostics"]
    mark = demo_diagnostics._DEMO_TABLE["version_id"]
    outcome["spread_table"] = {"version_id": mark, "fill_count": 1}
    path.write_text(json.dumps(outcome), encoding="utf-8")
    (directory / "report.md").write_text(
        REPORT + "\n".join([*premise, *section]) + "\n", encoding="utf-8"
    )
    run_viewer(tmp_path)
    (version,) = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"]
    tab = version["diagnostics"]
    assert tab.count('<div class="diag-cost">') == 1
    assert f'<div class="diag-cost"><b>{_PREMISE_TITLES["spread_table"]}</b>' in tab
    groups = tab.split('id="diag-fold-candidate"')
    assert len(groups) == 2
    for group, spread in zip(groups, spreads, strict=True):
        assert (_TABLE_SENTENCE in group) is (spread == "table")
        assert (_FIXED_SENTENCE in group) is (spread != "table")


def test_a_fixed_width_version_has_no_premise_note(tmp_path: Path) -> None:
    _diagnosed_run(tmp_path)
    run_viewer(tmp_path)
    (version,) = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"]
    assert "diag-cost" not in version["diagnostics"]
    assert version["diagnostics"].count(_FIXED_SENTENCE) == 2


@pytest.mark.parametrize("premise", list(CostPremise))
def test_a_tab_with_only_a_reason_has_no_premise_note(tmp_path: Path, premise: CostPremise) -> None:
    """要点を出さないタブには出さない。片方の組だけ読めない版には出す（D48 第9.6節の g）。"""
    absent: tuple[dict[str, Any] | None, ...] = (None, {"search": {}})
    for record in absent:
        diagnostics = read_version_diagnostics(tmp_path, record)
        assert tab_html(1, diagnostics, {}, premise) == tab_html(1, diagnostics, {})
    directory, outcome = _version(tmp_path, build_report(_losing_book()))
    one_group = tab_html(1, read_version_diagnostics(directory, outcome), {}, premise)
    assert ("diag-cost" in one_group) is (premise is not CostPremise.FIXED)


def test_the_viewer_rebuilds_from_the_cache_without_reading_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5 分の決まり（前提の決定 12・16、第9.4節の P7）: 画面のコマンドはキャッシュを画面のフォルダに
    書き、次の作り直しは鍵が同じ版の診断のファイルを読み直さない（普段の作り直しは 1 秒未満）。"""
    _diagnosed_run(tmp_path)
    run_viewer(tmp_path)
    cache = cache_path(tmp_path / "runs" / "viewer")
    entries = json.loads(cache.read_text(encoding="utf-8"))["entries"]
    assert len(entries) == 2  # 標準の組・候補の組
    first = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"][0]

    def forbidden(*_: object) -> None:
        raise AssertionError("控えのある版を読み直した")

    monkeypatch.setattr(diagnostics_data, "read_trade_diagnostics", forbidden)
    run_viewer(tmp_path)
    again = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"][0]
    assert again["diagnostics"] == first["diagnostics"]


@pytest.mark.parametrize("broken", ["{", "not json", '{"cache_format": 99, "entries": {}}'])
def test_the_page_appears_without_a_usable_cache(tmp_path: Path, broken: str) -> None:
    """キャッシュが無い・壊れている・形の版が違うときは読み直すだけで、画面を止めない（D48 §7.2 の
    E7）。"""
    _diagnosed_run(tmp_path)
    viewer = tmp_path / "runs" / "viewer"
    viewer.mkdir(parents=True)
    cache_path(viewer).write_text(broken, encoding="utf-8")
    run_viewer(tmp_path)
    (version,) = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"]
    assert "diag-summary" in version["diagnostics"]
    assert json.loads(cache_path(viewer).read_text(encoding="utf-8"))["cache_format"] == 1


def test_the_page_appears_when_the_cache_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """キャッシュを書けないとき（書く権限が無いなど）も、書かずに画面を作る（第9.4節の P4）。"""
    _diagnosed_run(tmp_path)

    def refuse(*_: object, **__: object) -> tuple[int, str]:
        raise PermissionError("人工: 書けない")

    monkeypatch.setattr("tools.viewer.diagnostics_data.tempfile.mkstemp", refuse)
    run_viewer(tmp_path)
    (version,) = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"]
    assert "diag-summary" in version["diagnostics"]
    assert not cache_path(tmp_path / "runs" / "viewer").exists()


def test_a_version_without_a_report_has_no_diagnostics(tmp_path: Path) -> None:
    """「診断」を押せるのは「結果」を押せる版と同じ（前提の決定 4）。事前登録だけの版は空。"""
    from tests.unit.test_research_viewer import make_fixture

    make_fixture(tmp_path)
    run_viewer(tmp_path)
    versions = _page_data(strategy_page_text(tmp_path, "synthetic_cross"))["versions"]
    assert [bool(v["diagnostics"]) for v in versions] == [True, False]
    assert [bool(v["sections"]) for v in versions] == [True, False]


def test_a_version_rejected_before_the_run_has_no_diagnostics(tmp_path: Path) -> None:
    """実行する前に棄却された版は、レポートがあっても「診断」を押せない（D48 §7.1）。「結果」は
    押せる。「診断を作るようになる前に実行した版」という違う理由は、どこにも出さない。"""
    directory = write_run(tmp_path, 1, [20, 50])
    path = directory / "experiment_outcome.json"
    record = {"status": ExperimentStatus.REJECTED_BY_POLICY.value, "search": None}
    path.write_text(json.dumps(record), encoding="utf-8")
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    (version,) = _page_data(page)["versions"]
    assert version["sections"] and version["diagnostics"] == ""
    assert "作るようになる前に実行した版" not in page


# --- ページの中のスクリプト（照合表 G1・G7・G9。node があるときだけ）------------------------------

_HARNESS = r"""
const fs = require("fs");
const [scriptPath, dataPath, start, clickTarget] = process.argv.slice(2);
class El {
  constructor(id) { this.id = id; this.innerHTML = ""; this.open = false; this.scrolled = false;
    this.handlers = {}; this.dataset = {}; }
  addEventListener(type, fn) { (this.handlers[type] = this.handlers[type] || []).push(fn); }
  querySelectorAll() { return []; }
  querySelector() { return new El("q"); }
  scrollIntoView() { this.scrolled = true; }
}
const els = {};
const document = {getElementById(id) {
  if (id === "data") return {textContent: fs.readFileSync(dataPath, "utf8")};
  if (id.startsWith("diag-") && !els.pane.innerHTML.includes(`id="${id}"`)) return null;
  return els[id] = els[id] || new El(id);
}};
let hash = start;
const listeners = {};
const location = {get hash() { return hash; }, set hash(value) { hash = value; }};
const window = {scrollTo() {}, addEventListener(type, fn) {
  (listeners[type] = listeners[type] || []).push(fn);
}};
new Function("document", "location", "window", "setTimeout", fs.readFileSync(scriptPath, "utf8"))(
  document, location, window, () => {});
const main = els.main.innerHTML;
const active = /class="active"\s+aria-selected="true"\s*>([^<]*)</.exec(main);
const disabled = [...main.matchAll(/aria-selected="false"\s+disabled>([^<]*)</g)].map((m) => m[1]);
const out = {active: active && active[1], disabled, pane: els.pane.innerHTML};
if (clickTarget) {
  const button = {dataset: {diagOpen: clickTarget}};
  const event = {target: {closest: () => button}};
  for (const fn of els.pane.handlers.click || []) fn(event);
  out.opened = Object.values(els).filter((el) => el.open).map((el) => el.id);
  out.scrolled = Object.values(els).filter((el) => el.scrolled).map((el) => el.id);
}
console.log(JSON.stringify(out));
"""


def _run_page(tmp_path: Path, page: str, start: str, click: str = "") -> dict[str, Any]:
    assert NODE is not None
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    (tmp_path / "s.js").write_text(script, encoding="utf-8")
    (tmp_path / "d.json").write_text(json.dumps(_page_data(page)), encoding="utf-8")
    (tmp_path / "h.js").write_text(_HARNESS, encoding="utf-8")
    done = subprocess.run(
        [NODE, str(tmp_path / "h.js"), str(tmp_path / "s.js"), str(tmp_path / "d.json"), start]
        + ([click] if click else []),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@needs_node
def test_the_diagnostics_tab_opens_from_the_url_and_the_open_link_moves(tmp_path: Path) -> None:
    from tests.unit.test_research_viewer import write_registered

    _diagnosed_run(tmp_path)
    write_registered(tmp_path, 2, [50, 75])
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    data = _page_data(page)
    # 最初に開くのは「戦略」（D43 の決定 4）。
    first = _run_page(tmp_path, page, "#v1")
    assert first["active"] == "戦略"
    # `#v1/diagnostics` で「診断」を開き、中身は画面のツールが作った HTML。
    opened = _run_page(tmp_path, page, "#v1/diagnostics", click="t4")
    assert opened["active"] == "診断"
    assert opened["pane"] == data["versions"][0]["diagnostics"]
    # 「表 4 を開く」: 標準の組の折りたたみを開いて、表 4 の見出しへ移る（決定 D48-4）。
    assert opened["opened"] == ["diag-fold-standard"]
    assert opened["scrolled"] == ["diag-standard-t4"]
    # レポートの無い版（事前登録だけ）では「診断」を押せず、「戦略」に替える（前提の決定 4）。
    pending = _run_page(tmp_path, page, "#v2/diagnostics")
    assert pending["active"] == "戦略"
    assert pending["disabled"] == ["結果", "診断", "版の比較"]


@needs_node
def test_the_comparison_opens_only_on_a_version_with_results(tmp_path: Path) -> None:
    """結果の無い版では「版の比較」を押せず、URL で開いても「戦略」に替わる（D43 §5.4.1 の 5）。
    結果のある版では、比べる相手の版（結果が無くてもよい）があれば押せる。"""
    from tests.unit.test_research_viewer import make_fixture

    make_fixture(tmp_path)  # 版 1 は実行済み、版 2 は事前登録だけ
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    without = _run_page(tmp_path, page, "#v2/compare")
    assert without["active"] == "戦略" and "版の比較" in without["disabled"]
    assert "版の比較" not in _run_page(tmp_path, page, "#v1")["disabled"]


@needs_node
def test_the_open_link_skips_a_group_without_the_table(tmp_path: Path) -> None:
    """標準の組が「出せない」（折りたたみに理由だけ）で候補の組に表があるとき、「表を開く」は
    候補の組の折りたたみを開いてその表へ移る（Codex 3 巡目）。"""
    directory = write_run(tmp_path, 1, [20, 50])
    reports = (
        unavailable_report("人工の理由", variant=STANDARD),
        build_report(_losing_book(), variant=CANDIDATE),
    )
    outcome = json.loads((directory / "experiment_outcome.json").read_text(encoding="utf-8"))
    outcome.update(
        outcome_with({report.variant: write_report(directory, report) for report in reports})
    )
    outcome["search"] = {"combined": {"verdict": "BELOW_STANDARD"}}
    (directory / "experiment_outcome.json").write_text(json.dumps(outcome), encoding="utf-8")
    report_path = directory / "report.md"
    report_path.write_text(
        report_path.read_text(encoding="utf-8") + _section(*reports), encoding="utf-8"
    )
    run_viewer(tmp_path)
    page = strategy_page_text(tmp_path, "synthetic_cross")
    tab = _page_data(page)["versions"][0]["diagnostics"]
    assert 'id="diag-fold-standard"' in tab and 'id="diag-standard-t4"' not in tab
    opened = _run_page(tmp_path, page, "#v1/diagnostics", click="t4")
    assert opened["opened"] == ["diag-fold-candidate"]
    assert opened["scrolled"] == ["diag-candidate-t4"]
    # どちらの組にも無い表は、最初にある組の折りたたみへ移る。
    nowhere = _run_page(tmp_path, page, "#v1/diagnostics", click="t99")
    assert nowhere["opened"] == ["diag-fold-standard"]
    assert nowhere["scrolled"] == ["diag-fold-standard"]


# --- 層の決まり（D48 §8.2）------------------------------------------------------------------------

#: 「診断」のタブの部品が評価の側から import してよい名前（型と定数だけ）。
_ALLOWED = {
    "OrderSide",
    "MIN_SEGMENT_TRADES",
    "POST_ENTRY_HORIZON_MINUTES",
    "SegmentKind",
    "TradingSession",
    "TradingWeekday",
    "VARIANTS",
    "Variant",
}


@pytest.mark.parametrize("module", [diagnostics_tab, rv])
def test_the_screen_uses_only_types_and_constants_of_the_evaluation(module: Any) -> None:
    source = Path(module.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            assert not any(alias.name.startswith("odyssey_fx") for alias in node.names)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("odyssey_fx"):
            imported.update(alias.name for alias in node.names)
    assert imported <= _ALLOWED, imported - _ALLOWED
