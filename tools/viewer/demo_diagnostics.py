"""見本の画面（`tools.viewer.demo_screens`）の「診断」のタブの人工の材料（D48 §9.2。実装 PR 2）。

**すべて架空の取引**から、診断のファイル（`search/trade_diagnostics_<組>.json`）と、結末記録の
診断のダイジェストの欄と、`report.md` の「9. 診断」の節（組ごとの小見出し「取引の診断（判定に
使わない）」）を、見本の版のディレクトリに書く。値は本物の結果ではない。本物の `runs/` は開かない。

画面のツール（`tools.viewer.diagnostics_data`・`diagnostics_tab`）は評価の側の読み口と型だけを
使う（D48 §8.2）。この見本の作り手だけは、人工の診断の値を作るために評価の側の表を組む公開の
関数（`available_excursions` など）を呼び、`report.md` の小見出しの本文はレポートの書き手の関数
（`search_report._trade_diagnostics_lines`）で作る（画面と同じ表が「結果」にも出るように。見本の
ためだけの使い方で、画面のツールは呼ばない）。

見本の版と、その版の診断の状態（D48 §7.1。照合表 G1〜G9 で見比べる）は `DEMO_STATES` の表のとおり。
"""

from __future__ import annotations

import functools
import json
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast

from odyssey_fx.backtest.domain.orders import CloseCause, OrderSide
from odyssey_fx.common.canonical import encode
from odyssey_fx.common.ids import PositionId, RunId
from odyssey_fx.common.money import CurrencyCode, Money
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.adapters import search_report
from odyssey_fx.evaluation.adapters.fs_store import evaluation_directory
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.domain.metrics import trade_outcome
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    DIAGNOSTICS_VERSION,
    TRADE_DIAGNOSTICS_SCHEMA_VERSION,
    TradeDiagnosticRow,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
    cost_comparison,
    segmented_trade,
    trade_diagnostics_digest,
    unavailable_trade_diagnostics,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    POST_ENTRY_HORIZON_MINUTES,
    PostEntryMove,
    PostEntryStatus,
    TradeExcursionRow,
    available_excursions,
    unavailable_excursions,
)
from odyssey_fx.evaluation.domain.trade_funnel import unavailable_funnel
from odyssey_fx.evaluation.domain.trade_segments import (
    TradeSegmentRow,
    TradingSession,
    TradingWeekday,
    available_segments,
    unavailable_segments,
)
from odyssey_fx.evaluation.domain.trade_widths import (
    WIDTH_CONDITIONS,
    TradeWidthResult,
    TradeWidthRow,
    WidthOutcome,
    available_widths,
    unavailable_widths,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant

__all__ = ["DEMO_STATES", "DemoTrade", "add_diagnostics", "demo_book"]

_JPY: Final = CurrencyCode("JPY")
_RUN: Final = RunId(ContentDigest.sha256("de" * 32))
_START: Final = UtcTime.parse("2019-03-04T01:00:00Z")
#: 1 R（円）と価格の R（架空の値）。
_RISK: Final = 1000
_PRICE_R: Final = Decimal("0.5")
_SESSIONS: Final = (
    TradingSession.TOKYO,
    TradingSession.LONDON,
    TradingSession.LONDON_NEW_YORK,
    TradingSession.NEW_YORK,
)
_WEEKDAYS: Final = (
    TradingWeekday.MONDAY,
    TradingWeekday.TUESDAY,
    TradingWeekday.WEDNESDAY,
    TradingWeekday.THURSDAY,
    TradingWeekday.FRIDAY,
)


@dataclass(frozen=True, slots=True)
class DemoTrade:
    """架空の完了取引 1 件（損益は円、値動きは R の倍数）。"""

    profit: int
    commission: int
    side: OrderSide
    cause: CloseCause
    session: TradingSession
    weekday: TradingWeekday
    mfe_r: Decimal
    mae_r: Decimal
    moves_r: tuple[Decimal, ...]
    risk: int | None = _RISK


def demo_book(count: int, shift: int = 0) -> list[DemoTrade]:
    """架空の取引の並び（決まった式で作る。乱数を使わない）。

    時間帯ごと・曜日ごとに勝つ割合を少しずつ変え、一番良い・悪い区分が見えるようにする。
    「どれにも入らない」時間帯は 20 件に 1 件（件数 30 未満の区分になりやすい）。
    """
    trades: list[DemoTrade] = []
    win_edge = {
        TradingSession.TOKYO: 34,
        TradingSession.LONDON: 48,
        TradingSession.LONDON_NEW_YORK: 58,
        TradingSession.NEW_YORK: 46,
        TradingSession.OTHER: 40,
    }
    for index in range(count):
        step = index + shift
        session = TradingSession.OTHER if step % 20 == 19 else _SESSIONS[(step * 7 // 3) % 4]
        weekday = _WEEKDAYS[step % 5]
        edge = win_edge[session] + (-6 if weekday is TradingWeekday.FRIDAY else 0)
        won = (step * 53) % 100 < edge
        missed = not won and step % 4 == 0  # 一度は 1 R 以上の含み益があった負け
        trades.append(
            DemoTrade(
                profit=1500 - 140 if won else -1000 - 140,
                commission=140,
                side=OrderSide.BUY if step % 2 == 0 else OrderSide.SELL,
                cause=CloseCause.TAKE_PROFIT if won else CloseCause.STOP_LOSS,
                session=session,
                weekday=weekday,
                mfe_r=Decimal("1.62") if won else (Decimal("1.2") if missed else Decimal("0.38")),
                mae_r=(Decimal("0.82") if step % 9 == 0 else Decimal("0.31"))
                if won
                else Decimal("1.00"),
                moves_r=tuple(
                    Decimal(value)
                    for value in (
                        ("0.04", "0.02", "0.08", "0.12")
                        if won
                        else ("-0.06", "-0.08", "-0.03", "-0.02")
                    )
                ),
            )
        )
    return trades


def _yen(amount: int) -> Money:
    return Money(Decimal(amount), _JPY)


def _rows(trades: Sequence[DemoTrade]) -> tuple[TradeDiagnosticRow, ...]:
    rows: list[TradeDiagnosticRow] = []
    for index, trade in enumerate(trades):
        seq = index + 1
        entry = _START + timedelta(hours=seq)
        decided = trade.risk is not None
        rows.append(
            TradeDiagnosticRow(
                fold_index=0,
                run_id=_RUN,
                trade_seq=seq,
                position_id=PositionId(seq=seq),
                side=trade.side,
                close_cause=trade.cause,
                entry_at=entry,
                exit_at=entry + timedelta(minutes=90),
                trade_profit=_yen(trade.profit),
                gross_profit=_yen(trade.profit + trade.commission),
                commission=_yen(trade.commission),
                spread=_yen(0),
                slippage=_yen(0),
                swap=None,
                cost_missing=False,
                one_r=_yen(trade.risk) if trade.risk is not None else None,
                price_r=_PRICE_R if decided else None,
                r_unavailable=None,
            )
        )
    return tuple(rows)


def _excursion_rows(
    trades: Sequence[DemoTrade], rows: Sequence[TradeDiagnosticRow]
) -> list[TradeExcursionRow]:
    found: list[TradeExcursionRow] = []
    for trade, row in zip(trades, rows, strict=True):
        moves = tuple(
            PostEntryMove(
                horizon_minutes=minutes,
                status=PostEntryStatus.MEASURED,
                move=value * _PRICE_R,
                move_pips=value * 50,
                move_r=value,
            )
            for minutes, value in zip(POST_ENTRY_HORIZON_MINUTES, trade.moves_r, strict=True)
        )
        found.append(
            TradeExcursionRow(
                fold_index=row.fold_index,
                trade_seq=row.trade_seq,
                outcome=trade_outcome(row.trade_profit),
                exit_undetermined=False,
                unrecorded_minutes=0,
                mfe=trade.mfe_r * _PRICE_R,
                mae=trade.mae_r * _PRICE_R,
                mfe_pips=trade.mfe_r * 50,
                mae_pips=trade.mae_r * 50,
                mfe_r=trade.mfe_r,
                mae_r=trade.mae_r,
                post_entry=moves,
            )
        )
    return found


def _width_rows(rows: Sequence[TradeDiagnosticRow]) -> list[TradeWidthRow]:
    """幅の近似（項目 10）の架空の値: どの条件でも新しい水準に触れず、実際の決済のまま。"""
    found: list[TradeWidthRow] = []
    for row in rows:
        actual = row.in_r(row.trade_profit)
        results = (
            ()
            if actual is None
            else tuple(
                TradeWidthResult(condition=condition, outcome=WidthOutcome.ACTUAL, value_r=actual)
                for condition in WIDTH_CONDITIONS
            )
        )
        found.append(
            TradeWidthRow(
                fold_index=row.fold_index, trade_seq=row.trade_seq, actual_r=actual, results=results
            )
        )
    return found


def demo_report(
    trades: Sequence[DemoTrade], variant: Variant, *, missing_reason: str | None = None
) -> TradeDiagnosticsReport:
    """架空の取引から、今の形の版の診断の値を作る。`missing_reason` を渡すと、最大含み益などの表と
    区分の表を「出せない（理由）」にする（一部だけある版。D48 §7.1）。"""
    rows = _rows(trades)
    by_key = {(row.fold_index, row.trade_seq): row for row in rows}
    segments = [
        TradeSegmentRow(
            fold_index=row.fold_index,
            trade_seq=row.trade_seq,
            session=trade.session,
            weekday=trade.weekday,
        )
        for trade, row in zip(trades, rows, strict=True)
    ]
    if missing_reason is None:
        excursions = available_excursions(_excursion_rows(trades, rows))
        segment_table = available_segments(
            segments, lambda item: segmented_trade(by_key[item.key], item)
        )
        widths = available_widths(_width_rows(rows))
    else:
        excursions = unavailable_excursions(missing_reason)
        segment_table = unavailable_segments(missing_reason)
        widths = unavailable_widths(missing_reason)
    return TradeDiagnosticsReport(
        schema_version=TRADE_DIAGNOSTICS_SCHEMA_VERSION,
        diagnostics_version=DIAGNOSTICS_VERSION,
        variant=variant,
        status=TradeDiagnosticsStatus.AVAILABLE,
        reason=None,
        folds=(0,),
        trades=rows,
        costs=cost_comparison(rows),
        excursions=excursions,
        segments=segment_table,
        funnel=unavailable_funnel("見本では通過件数を作らない（架空の値）"),
        widths=widths,
    )


def _saved_text(report: TradeDiagnosticsReport) -> str:
    """評価の側の書き手と同じ見た目（正規化エンコードの値を字下げ 2 の JSON・末尾の改行）。"""
    saved = {name: getattr(report, name) for name in TradeDiagnosticsReport.__dataclass_fields__}
    payload = json.loads(encode(saved))
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


#: 架空の幅の表の版（本物の表の識別子ではない）。
_DEMO_TABLE: Final = {"version_id": "ab" * 32, "research_part_digest": "cd" * 32}
#: 架空の単位の run の評価の記録（費用の前提の種類ごと。幅の値は入らない）。
_TABLE_RUN: Final[Mapping[str, object]] = {
    "spread_table_ref": _DEMO_TABLE,
    "spread_table_fill_count": 320,
    "spread_table_materials": {"tick": 0, "column": 1200, "both": 0},
}
_UNIT_RUNS: Final[Mapping[str, tuple[Mapping[str, object], ...]]] = {
    "fixed": (),
    "table": (_TABLE_RUN,),
    "mixed": (_TABLE_RUN, {}),
}


def _report_lines(
    report: TradeDiagnosticsReport | str | None, spread: str, *, candidate_ran: bool = True
) -> tuple[list[str], list[str]]:
    """レポートの書き手の、「取引の診断」の小見出しの本文と「7. 比較の前提」の幅の表の段（どちらも
    書き手の `_variant_block` と同じく 1 段下げる）。`spread` は `_UNIT_RUNS` の鍵。"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        runs: dict[str, object] = {}
        for index, payload in enumerate(_UNIT_RUNS[spread], start=1):
            run_id = RunId(ContentDigest.sha256(f"{index:x}" * 64))
            evaluation = ContentDigest.sha256("e" * 64)
            directory = evaluation_directory(root, run_id, RunEvaluationId(evaluation))
            directory.mkdir(parents=True)
            (directory / "evaluation.json").write_text(json.dumps(payload), encoding="utf-8")
            runs[str(index)] = SimpleNamespace(run_id=run_id, run_evaluation_id=evaluation)
        inputs = cast(
            Any,
            SimpleNamespace(
                stopped=False, trade_diagnostics=report, runs=runs, artifacts_root=root
            ),
        )
        parts = (
            search_report._trade_diagnostics_lines(inputs, candidate_ran=candidate_ran),
            search_report._spread_table_basis_lines(inputs),
        )
    lines, basis = (
        ["#" + line if line.startswith("### ") else line for line in part] for part in parts
    )
    return lines, basis


def _section_lines(report: TradeDiagnosticsReport | str | None, spread: str = "fixed") -> list[str]:
    """レポートの書き手の「取引の診断」の小見出しの本文。"""
    return _report_lines(report, spread)[0]


def _tied(variant: Variant) -> TradeDiagnosticsReport:
    """どの取引も同じ損益: 選べる区分の平均（R）がすべて同じ（同じ値の区分をすべて並べる）。"""
    book = [replace(trade, profit=360, cause=CloseCause.TAKE_PROFIT) for trade in demo_book(160)]
    return demo_report(book, variant)


#: 組の材料の作り方（作り方の名前 → 組から診断の値を作る関数）。件数は見本を速く作れる大きさに
#: しつつ、時間帯・向き・曜日の区分の多くが件数 30 以上になるようにした（架空の値）。
_RECIPES: Final[Mapping[str, Callable[[Variant], TradeDiagnosticsReport]]] = {
    "main": lambda variant: demo_report(demo_book(160, len(variant.value)), variant),
    "second": lambda variant: demo_report(demo_book(156, 11), variant),
    "earlier": lambda variant: demo_report(demo_book(150, 2), variant),
    "few": lambda variant: demo_report(demo_book(24, 5), variant),
    "partial": lambda variant: demo_report(
        demo_book(140, 3), variant, missing_reason="1 分足の記録が読めない（架空の理由）"
    ),
    "unavailable": lambda variant: unavailable_trade_diagnostics(
        variant=variant, reason="取引日が決まらない（架空の理由）"
    ),
    "tied": _tied,
}


@functools.cache
def _rendered(
    recipe: str, variant: Variant, spread: str, candidate_ran: bool
) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    """作り方 `recipe` の組 `variant` の、診断のファイルの文・ダイジェスト（16 進）・レポートの
    小見出しの本文の行・「7. 比較の前提」の幅の表の段（同じ材料を何度も作らない。見本を作る時間を
    抑える）。"""
    report = _RECIPES[recipe](variant)
    lines, basis = _report_lines(report, spread, candidate_ran=candidate_ran)
    return _saved_text(report), trade_diagnostics_digest(report).hex, tuple(lines), tuple(basis)


@dataclass(frozen=True, slots=True)
class _Plan:
    """見本の 1 つの版の、組ごとの材料の作り方と、ファイルを書いた後の細工。"""

    #: 候補の組が無ければ、候補の組を実行していない版（D68 §3.3）。
    recipes: Mapping[Variant, str]
    #: ダイジェストを書き換える組（ファイルが記録と合わない = 読めない）。
    tampered: tuple[Variant, ...] = ()
    #: 結末記録の欄を壊す（両方の組が読めない）。
    bad_record: bool = False
    #: 単位の run の費用の前提（`_UNIT_RUNS` の鍵。D48 第9.6節）。
    spread: str = "fixed"
    #: 結末記録に幅の表の印を書かない（設定と食い違う = 確かめられない）。
    lost_mark: bool = False


_STANDARD, _CANDIDATE = Variant.STANDARD, Variant.CANDIDATE
_PLANS: Final[Mapping[str, _Plan]] = {
    "normal": _Plan({_STANDARD: "main", _CANDIDATE: "second"}),
    "few": _Plan({_STANDARD: "earlier", _CANDIDATE: "few"}),
    "partial": _Plan({_STANDARD: "partial", _CANDIDATE: "earlier"}),
    "mixed": _Plan({_STANDARD: "main", _CANDIDATE: "main"}, tampered=(_CANDIDATE,)),
    "unavailable": _Plan({_STANDARD: "main", _CANDIDATE: "unavailable"}),
    "unreadable": _Plan({_STANDARD: "main", _CANDIDATE: "main"}, bad_record=True),
    "tied": _Plan({_STANDARD: "tied", _CANDIDATE: "tied"}),
    "standard_only": _Plan({_STANDARD: "main"}),
    "spread_table": _Plan({_STANDARD: "main", _CANDIDATE: "second"}, spread="table"),
    "spread_mixed": _Plan({_STANDARD: "main", _CANDIDATE: "second"}, spread="mixed"),
    "spread_unknown": _Plan(
        {_STANDARD: "main", _CANDIDATE: "second"}, spread="table", lost_mark=True
    ),
}

#: 見本の状態（`add_diagnostics` の `state`）と、その版の診断の表示（D48 §7.1）。
DEMO_STATES: Final[Mapping[str, str]] = {
    "normal": "診断あり（両方の組に要点）",
    "few": "候補の組の件数が少ない（件数の守り・選べる区分が足りない）",
    "partial": "標準の組の一部の表だけ出せない",
    "mixed": "候補の組だけ読めない（記録のダイジェストと一致しない）",
    "unavailable": "候補の組だけ出せなかった",
    "unreadable": "両方の組が読めない（記録の欄を読めない）",
    "tied": "区分の平均がすべて同じ（同じ値の区分をすべて並べる）",
    "standard_only": "候補の組を実行していない（標準の組が満たさなかった）",
    "spread_table": "費用は時刻で変わる幅の表（見出しの下に注記。D48 第9.6節）",
    "spread_mixed": "表を使った実行と固定の幅の実行が混ざっている",
    "spread_unknown": "費用の前提を確かめられない（設定と記録が食い違う）",
}


def _use_spread_table(directory: Path) -> None:
    """架空の記録票の中の実験設定の最上位に、幅の表の版を足す。"""
    path = directory / "experiment_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for item in manifest["resolved_files"]:
        if item["role"] == "experiment":
            item["text"] = item["text"].rstrip("\n") + (
                f"\nspread_table: {json.dumps(_DEMO_TABLE)}\n"
            )
    path.write_text(json.dumps(manifest), encoding="utf-8")


def add_diagnostics(directory: Path, state: str) -> None:
    """架空の版のディレクトリ `directory`（結末記録と `report.md` が既にある）に、状態 `state` の
    診断のファイル・結末記録のダイジェストの欄・`report.md` の「9. 診断」の節を足す。"""
    plan = _PLANS[state]
    outcome_path = directory / "experiment_outcome.json"
    outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
    digests: list[dict[str, str]] = []
    premise: list[str] = []
    section = ["", "## 9. 診断（判定に使わない）", ""]
    for variant in VARIANTS:
        label = "標準の組（standard）" if variant is _STANDARD else "候補の組（candidate）"
        section.extend([f"### {label}", ""])
        if variant not in plan.recipes:
            outcome["search"]["variants"] = {_STANDARD.value: {}, variant.value: None}
            section.extend(["標準の組が満たさなかったので、走らせていない。", ""])
            continue
        text, digest, lines, basis = _rendered(
            plan.recipes[variant], variant, plan.spread, _CANDIDATE in plan.recipes
        )
        path = directory / "search" / f"trade_diagnostics_{variant.value}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if variant in plan.tampered:
            digest = "0" * 64
        digests.append({"variant": variant.value, "digest": digest})
        section.extend(["#### 取引の診断（判定に使わない）", ""])
        section.extend(lines)
        section.append("")
        if basis:
            premise.extend(["", f"### {label}", *basis])
    outcome["trade_diagnostics"] = "broken" if plan.bad_record else digests
    if premise:
        section = ["", "## 7. 比較の前提", *premise, *section]
        _use_spread_table(directory)
        if not plan.lost_mark:
            outcome["spread_table"] = {"version_id": _DEMO_TABLE["version_id"], "fill_count": 640}
    outcome_path.write_text(json.dumps(outcome), encoding="utf-8")
    report_path = directory / "report.md"
    report_path.write_text(
        report_path.read_text(encoding="utf-8").rstrip("\n") + "\n" + "\n".join(section) + "\n",
        encoding="utf-8",
    )
