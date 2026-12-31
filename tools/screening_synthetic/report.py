"""組ごとの要約（2 つの誤りの割合）と、人間が読む表（D46 §7.1・§7.2 の 3）。

数えるもの（組 × 合図の数の段ごと。すべて人工のカード）:

- カードの数、試行の数、判定できない（件数が少ない）試行の数、比べた合図の数の平均。
- 候補の線ごとに: 落とした（全試行が線に当たった）カード・通したカード・判定できないカードの数、
  落とした割合とその 95% の幅（ウィルソンの幅）、線に当たった試行の数と割合。
- 参考: 時点ごとの R の順位の平均（判定できた試行）、合図の 24 時間の値動きの平均（R）、
  出口の参考の列（トレーリングストップの平均 R。出口に優位性のある組とでたらめな組だけ）。

2 つの誤り（D46 §7.1）: **通す誤り** = でたらめな合図のカードを落とさなかった割合（判定できない
カードは通す側に数える。決定 D46-P9）。**落とす誤り** = 入場に優位性のある合図のカードを落とした
割合。
時間帯のくせの組と出口に優位性のある組は、落とした割合をそのまま並べる（前者はでたらめな組と同じ
くらいなら「くせをランダムと同じと見ている」、後者は事前スクリーニングの限り）。

この表は線を決めない（D46 §5.2）。どの線が良いかの文を出さない。
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any, Final

from odyssey_fx.common.money import decimal_from_int, kernel_context
from odyssey_fx.evaluation.domain.screening import (
    SCREENING_HORIZON_MINUTES,
    ScreeningTrialStatus,
    ScreeningVerdict,
)
from odyssey_fx.evaluation.domain.trade_segments import TradingSession
from tools.screening_synthetic.config import GroupKind, SignalGroup, SyntheticConfig
from tools.screening_synthetic.experiment import CardRow, ReplicateResult, TrialRow
from tools.screening_synthetic.signals import signal_count

__all__ = [
    "EXIT_REFERENCE_NOTE",
    "SUMMARY_SCHEMA",
    "build_summary",
    "render_markdown",
    "trial_document",
]

#: 要約の形の版。
SUMMARY_SCHEMA: Final = 1

_PLACES: Final = Decimal("0.001")
#: 95% の両側の正規分布の点（ウィルソンの幅）。
_Z95: Final = Decimal("1.959963984540054")

_HORIZON_LABELS: Final = {15: "15 分", 60: "1 時間", 240: "4 時間", 1440: "24 時間"}

#: 出口の参考の列の注記（2 つの列は値動きの作りが違うので、差には流れそのものが含まれる）。
EXIT_REFERENCE_NOTE: Final = (
    "注: 参考の 2 列は、流れのある人工の値動き（この組）と流れの無い人工の値動き（でたらめな組）を"
    "並べている。平均 R の差には、出口の働きだけでなく、値動きの流れそのものの違いも含まれる。"
)

#: 時間帯の区分の、人が読む名前。
_SESSION_LABELS: Final = {
    TradingSession.TOKYO: "東京",
    TradingSession.LONDON: "ロンドン（ニューヨークと重ならない部分）",
    TradingSession.LONDON_NEW_YORK: "ロンドンとニューヨークの重なり",
    TradingSession.NEW_YORK: "ニューヨーク（ロンドンと重ならない部分）",
    TradingSession.OTHER: "どれにも入らない時間",
}

#: 合図の組の種類の、人が読む名前。
_GROUP_LABELS: Final = {
    GroupKind.RANDOM.value: "でたらめな合図",
    GroupKind.ENTRY_EDGE.value: "入場に優位性",
    GroupKind.SESSION_BIAS.value: "時間帯のくせに乗っただけ",
    GroupKind.EXIT_EDGE.value: "出口に優位性",
}


def _group_label(row: dict[str, Any]) -> str:
    label = _GROUP_LABELS[row["kind"]]
    return label if row["edge_r"] is None else f"{label}（{row['edge_r']} R）"


def _fmt(value: Decimal | None) -> str | None:
    """小数 3 桁の文字列（核の十進数の文脈の中で丸める。呼び出し元の文脈によらない）。"""
    if value is None:
        return None
    with localcontext(kernel_context()):
        return str(value.quantize(_PLACES, rounding=ROUND_HALF_EVEN))


def _share(hits: int, total: int) -> Decimal | None:
    if total == 0:
        return None
    with localcontext(kernel_context()):
        return decimal_from_int(hits) / decimal_from_int(total)


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    with localcontext(kernel_context()):
        total = decimal_from_int(0)
        for value in values:
            total += value
        return total / decimal_from_int(len(values))


def _wilson(hits: int, total: int) -> list[str] | None:
    """割合の 95% の幅（ウィルソンの幅。表示だけ。核の十進数の文脈で計算する）。"""
    if total == 0:
        return None
    with localcontext(kernel_context()):
        count = decimal_from_int(total)
        share = decimal_from_int(hits) / count
        z2 = _Z95 * _Z95
        scale = 1 + z2 / count
        centre = (share + z2 / (2 * count)) / scale
        half = _Z95 * (share * (1 - share) / count + z2 / (4 * count * count)).sqrt() / scale
        low = max(decimal_from_int(0), centre - half)
        high = min(decimal_from_int(1), centre + half)
    return [_fmt(low) or "", _fmt(high) or ""]


def trial_document(row: TrialRow) -> dict[str, Any]:
    """試行 1 つの行（`trials.jsonl`。すべて人工の値）。"""
    screening = row.screening
    return {
        "group": row.group,
        "level": row.level,
        "replicate": row.replicate,
        "trial": row.trial,
        "seed": screening.seed,
        "status": screening.status.value,
        "signal_count": screening.signal_count,
        "merged_count": screening.merged_count,
        "atr_undecided_count": screening.atr_undecided_count,
        "thin_stratum_count": screening.thin_stratum_count,
        "compared_count": screening.compared_count,
        "horizons": [
            {
                "minutes": item.horizon_minutes,
                "measured_count": item.measured_count,
                "r_count": item.r_count,
                "signal_mean_r": None if item.signal_mean_r is None else str(item.signal_mean_r),
                "random_median_r": None
                if item.random_median_r is None
                else str(item.random_median_r),
                "rank_r": None if item.rank_r is None else str(item.rank_r),
                "rank_atr": None if item.rank_atr is None else str(item.rank_atr),
            }
            for item in screening.horizons
        ],
        "edge_ratio_signal": None
        if screening.edge_ratio_signal is None
        else str(screening.edge_ratio_signal),
        "edge_ratio_random": None
        if screening.edge_ratio_random is None
        else str(screening.edge_ratio_random),
        "trailing_mean_r": None if row.trailing_mean_r is None else str(row.trailing_mean_r),
        "trailing_count": row.trailing_count,
    }


def _group_summary(
    config: SyntheticConfig,
    group: SignalGroup,
    level_name: str,
    trials: Sequence[TrialRow],
    cards: Sequence[CardRow],
) -> dict[str, Any]:
    level = next(item for item in config.count_levels if item.name == level_name)
    few = sum(1 for row in trials if row.screening.status is ScreeningTrialStatus.FEW_SIGNALS)
    lines: list[dict[str, Any]] = []
    for position, value in enumerate(config.lines):
        dropped = sum(1 for card in cards if card.verdicts[position] is ScreeningVerdict.DROP)
        passed = sum(1 for card in cards if card.verdicts[position] is ScreeningVerdict.PASS)
        undecidable = sum(
            1 for card in cards if card.verdicts[position] is ScreeningVerdict.UNDECIDABLE
        )
        trial_hits = sum(1 for card in cards for hit in card.line_hits[position] if hit is True)
        trial_total = sum(len(card.line_hits[position]) for card in cards)
        lines.append(
            {
                "line": str(value),
                "cards_dropped": dropped,
                "cards_passed": passed,
                "cards_undecidable": undecidable,
                "drop_share": _fmt(_share(dropped, len(cards))),
                "drop_share_wilson95": _wilson(dropped, len(cards)),
                "trial_hits": trial_hits,
                "trials_total": trial_total,
                "trial_hit_share": _fmt(_share(trial_hits, trial_total)),
                "trial_hit_share_wilson95": _wilson(trial_hits, trial_total),
            }
        )
    ranks: dict[str, str | None] = {}
    rank_counts: dict[str, int] = {}
    for position, minutes in enumerate(SCREENING_HORIZON_MINUTES):
        present = [
            rank for row in trials if (rank := row.screening.horizons[position].rank_r) is not None
        ]
        ranks[str(minutes)] = _fmt(_mean(present))
        rank_counts[str(minutes)] = len(present)
    day = SCREENING_HORIZON_MINUTES.index(1440)
    day_means = [
        mean for row in trials if (mean := row.screening.horizons[day].signal_mean_r) is not None
    ]
    trailing = [row.trailing_mean_r for row in trials if row.trailing_mean_r is not None]
    compared = _mean([decimal_from_int(row.screening.compared_count) for row in trials])
    return {
        "group": group.name,
        "kind": group.kind.value,
        "edge_r": None if group.edge_r is None else str(group.edge_r),
        "level": level.name,
        "level_label": level.label,
        "signals_per_trial": signal_count(level, config.period),
        "cards": len(cards),
        "trials": len(trials),
        "few_signal_trials": few,
        "mean_compared_signals": _fmt(compared),
        "lines": lines,
        "mean_rank_r": ranks,
        "rank_trials": rank_counts,
        "signal_mean_r_24h": _fmt(_mean(day_means)),
        "trailing_mean_r": _fmt(_mean(trailing)),
    }


def build_summary(config: SyntheticConfig, results: Sequence[ReplicateResult]) -> dict[str, Any]:
    """組と段ごとの要約（`summary.json`。すべて人工の値）。"""
    rows: list[dict[str, Any]] = []
    for group in config.groups:
        for level in config.count_levels:
            trials = [
                row
                for result in results
                for row in result.trials
                if row.group == group.name and row.level == level.name
            ]
            cards = [
                card
                for result in results
                for card in result.cards
                if card.group == group.name and card.level == level.name
            ]
            rows.append(_group_summary(config, group, level.name, trials, cards))
    return {
        "schema": SUMMARY_SCHEMA,
        "synthetic_only": True,
        "note": (
            "すべて人工の値（人工の値動きと人工の合図）。本物の成績ではない。候補の線は実行する人が"
            "渡した人工の候補で、この要約は線を決めない（D46 §5.2）。"
        ),
        "lines": [str(line) for line in config.lines],
        "replicates": config.replicates,
        "trials_per_card": config.trials_per_card,
        "permutation_count": config.permutation_count,
        "rows": rows,
    }


# --- 人間が読む表 -----------------------------------------------------------------------------


def _cell_share(line: dict[str, Any], *, complement: bool = False) -> str:
    share = line["drop_share"]
    if share is None:
        return "—"
    wilson = line["drop_share_wilson95"]
    if complement:
        with localcontext(kernel_context()):
            one = decimal_from_int(1)
            value = one - Decimal(share)
            low = one - Decimal(wilson[1])
            high = one - Decimal(wilson[0])
        return f"{_fmt(value)}（{_fmt(low)}〜{_fmt(high)}）"
    return f"{share}（{wilson[0]}〜{wilson[1]}）"


def _line_headers(lines: Sequence[str], label: str) -> str:
    return " | ".join(f"線 {line}: {label}" for line in lines)


#: 1 試行の単位の列の見出し（カードの単位の列と並べる。人間の決定 2026-12-18 の仮置き 4・5）。
TRIAL_UNIT_LABEL: Final = "1 試行が線に当たった割合（試行の単位）"


def _trial_cell(line: dict[str, Any]) -> str:
    """1 試行の単位の割合と、その 95% の幅。"""
    share = line["trial_hit_share"]
    if share is None:
        return "—"
    wilson = line["trial_hit_share_wilson95"]
    return f"{share}（{wilson[0]}〜{wilson[1]}）"


def _paired_headers(lines: Sequence[str], card_label: str) -> str:
    """候補の線ごとに、カードの単位の列と 1 試行の単位の列の見出しを並べる。"""
    return " | ".join(
        f"線 {line}: {card_label}（カードの単位） | 線 {line}: {TRIAL_UNIT_LABEL}" for line in lines
    )


def _paired_cells(row: dict[str, Any], *, complement: bool = False) -> str:
    """候補の線ごとに、カードの単位の割合と 1 試行の単位の割合を並べる。"""
    return " | ".join(
        f"{_cell_share(line, complement=complement)} | {_trial_cell(line)}" for line in row["lines"]
    )


def _rows_of(summary: dict[str, Any], kind: GroupKind) -> list[dict[str, Any]]:
    return [row for row in summary["rows"] if row["kind"] == kind.value]


def _few(row: dict[str, Any]) -> str:
    return f"{row['few_signal_trials']} / {row['trials']}"


def render_markdown(config: SyntheticConfig, summary: dict[str, Any], *, config_digest: str) -> str:
    """人間が読む表（`summary.md`）。数はすべて人工。線を勧める文を出さない。"""
    lines: list[str] = summary["lines"]
    out: list[str] = [
        "# 事前スクリーニングの良し悪しの人工データでの検証（すべて人工の値）",
        "",
        "- **本物の成績ではない**。人工の値動きと人工の合図だけで作った表である（D46 §7.2）。",
        "- **この表は線を決めない**。候補の線は実行する人が渡した人工の候補で、線は人間が決める"
        "（D46 §5.2）。",
        "- 「落とした」= カードの全試行が線に当たった（R の順位が、出た全時点で線以下）。"
        "判定できない（件数が少ない）試行は線に当たらない側に数える（決定 D46-P9・D46-I8）。",
        "- 括弧の中は 95% の幅（ウィルソンの幅）。カードの数が少ないと幅は広い。",
        "- 各線に 2 列ある。「カードの単位」は全試行が線に当たってカードを落とした割合、"
        "「試行の単位」は 1 試行が線に当たった割合。人工のカードの試行は互いに独立に作って"
        "いるので、カードの単位は試行の単位より小さく（落ちにくい側に）出る。2 列を並べて読む。",
        f"- 設定のハッシュ: `{config_digest[:16]}`。期間（ラベル）: {config.period.start}〜"
        f"{config.period.end}。組と段ごとのカード: {config.replicates} 枚。1 枚の試行:"
        f" {config.trials_per_card} 個。ランダムな並びの回数: {config.permutation_count} 回。",
        "",
        "## 1. でたらめな合図を通す割合（通す誤り）",
        "",
        "合図の後の値動きに何も足していない。落とさなかった割合が「通す誤り」（通しても、今のまま"
        "全期間の検証を受けるので、困るのは計算の節約が減ることだけ。D46 §7.1）。",
        "",
        f"| 合図の数 | カード | 判定できない試行 | {_paired_headers(lines, '通す誤り')} |",
        "|---|---|---|" + "---|" * (2 * len(lines)),
    ]
    for row in _rows_of(summary, GroupKind.RANDOM):
        cells = _paired_cells(row, complement=True)
        out.append(f"| {row['level_label']} | {row['cards']} | {_few(row)} | {cells} |")
    out += [
        "",
        "## 2. 入場に優位性のある合図を落とす割合（落とす誤り）",
        "",
        "合図の後 "
        f"{config.signal.edge_window_minutes} 分かけて、決まった大きさ（R の倍数）の向きを値動きに"
        "足した。落とした割合が「落とす誤り」（良い案を全期間の検証に送れない。D46 §7.1）。",
        "",
        "| 優位性の大きさ | 合図の数 | カード | 判定できない試行 |"
        f" {_paired_headers(lines, '落とす誤り')} |",
        "|---|---|---|---|" + "---|" * (2 * len(lines)),
    ]
    for row in _rows_of(summary, GroupKind.ENTRY_EDGE):
        cells = _paired_cells(row)
        out.append(
            f"| {row['edge_r']} R | {row['level_label']} | {row['cards']} | {_few(row)} | {cells} |"
        )
    random_rows = {row["level"]: row for row in _rows_of(summary, GroupKind.RANDOM)}
    out += [
        "",
        "## 3. 時間帯のくせに乗っただけの合図",
        "",
        "人工の値動きの "
        f"{_SESSION_LABELS[config.market.bias_session]} の時間帯だけに決まった向きのくせを入れ、"
        "その時間帯にだけその向きで合図を置いた（合図そのものには何も足していない）。でたらめな合図と同じくらい"
        "落ちれば、時間帯をそろえる比べがくせを「ランダムと同じ」と見ている。",
        "",
        f"| 合図の数 | カード | 判定できない試行 | {_paired_headers(lines, '落とした割合')} |"
        f" {_line_headers(lines, 'でたらめな合図の落とした割合（カードの単位）')} |",
        "|---|---|---|" + "---|" * (3 * len(lines)),
    ]
    for row in _rows_of(summary, GroupKind.SESSION_BIAS):
        cells = _paired_cells(row)
        base = random_rows.get(row["level"])
        base_cells = (
            " | ".join(_cell_share(line) for line in base["lines"])
            if base is not None
            else " | ".join("—" for _ in lines)
        )
        out.append(
            f"| {row['level_label']} | {row['cards']} | {_few(row)} | {cells} | {base_cells} |"
        )
    out += [
        "",
        "## 4. 出口に優位性のある合図（事前スクリーニングの限り）",
        "",
        "合図はでたらめで、人工の値動きに続く流れを入れた。事前スクリーニングが落とすのが"
        "「正しい挙動」の組ではない（全期間ではトレーリングストップで勝ちうる）。落とした割合が、"
        "事前スクリーニングが出口の優位性を見落として落とす割合（D46 §5.2 の限り）。参考の列は、"
        "合図の時刻に入りトレーリングストップで閉じたときの平均（R。最初のストップロス 1 R、"
        f"{config.signal.trail_r} R の幅で寄せる、最長 {config.signal.max_hold_minutes} 分）で、"
        "事前スクリーニングの計算には入らない。",
        "",
        EXIT_REFERENCE_NOTE,
        "",
        f"| 合図の数 | カード | 判定できない試行 | {_paired_headers(lines, '落とした割合')} |"
        " 参考: トレーリングストップの平均 R（この組） | 参考: 同（でたらめな組） |",
        "|---|---|---|" + "---|" * (2 * len(lines)) + "---|---|",
    ]
    for row in _rows_of(summary, GroupKind.EXIT_EDGE):
        cells = _paired_cells(row)
        base = random_rows.get(row["level"])
        base_trailing = (
            "—" if base is None or base["trailing_mean_r"] is None else base["trailing_mean_r"]
        )
        own = "—" if row["trailing_mean_r"] is None else row["trailing_mean_r"]
        out.append(
            f"| {row['level_label']} | {row['cards']} | {_few(row)} | {cells} | {own} |"
            f" {base_trailing} |"
        )
    out += [
        "",
        "## 5. 参考: 時点ごとの R の順位の平均（判定できた試行だけ）",
        "",
        "順位は、合図の平均がランダムな並びの中で下から何割の位置か（0.5 ならランダムと同じ）。",
        "",
        "| 組 | 合図の数 | "
        + " | ".join(_HORIZON_LABELS[minutes] for minutes in SCREENING_HORIZON_MINUTES)
        + " | 判定できた試行 |",
        "|---|---|" + "---|" * len(SCREENING_HORIZON_MINUTES) + "---|",
    ]
    for row in summary["rows"]:
        cells = " | ".join(
            row["mean_rank_r"][str(minutes)] or "—" for minutes in SCREENING_HORIZON_MINUTES
        )
        decided = row["trials"] - row["few_signal_trials"]
        out.append(f"| {_group_label(row)} | {row['level_label']} | {cells} | {decided} |")
    out.append("")
    return "\n".join(out)
