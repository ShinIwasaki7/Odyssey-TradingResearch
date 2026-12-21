"""受入れ結果の要約の組み立て（D03 §10 の `accept` の表示、§3.9）。

CLI が画面へ出す文言を作る。要約に載せるのは**構造情報だけ**（系列・件数・区間・種別）
であり、価格の統計は載せない。封印期間・未分類の隔離期間の partition について価格の統計
を出さないという D03 §3.9 の条件を、表示の側でも守るためである。

集計そのものはここで行い、表示の体裁だけを呼び出し側が決める。人間が「何がどれだけ
見つかったか」を1画面で把握できるよう、系列ごとに種別の件数を並べる。
"""

from __future__ import annotations

from collections.abc import Sequence

from odyssey_fx.evaluation.domain.metrics import (
    AmountValue,
    CategoryCount,
    CountValue,
    DurationValue,
    MetricRecord,
    MetricValue,
    PriceOffsetValue,
    RatioValue,
    TradeRecord,
)
from odyssey_fx.evaluation.domain.status import CheckOutcome, ConsistencyCheckResult
from odyssey_fx.marketdata.application.refill_fetch import FetchReport
from odyssey_fx.marketdata.application.refill_finalize import FinalizeReport
from odyssey_fx.marketdata.domain.classification import CLASSIFIABLE_KINDS
from odyssey_fx.marketdata.domain.integrity import IntegrityReport, Severity
from odyssey_fx.marketdata.domain.refill import RefillPlan
from odyssey_fx.marketdata.domain.refill_manifest import RefillManifest
from odyssey_fx.marketdata.domain.snapshot import SnapshotManifest
from odyssey_fx.marketdata.domain.unobservable import (
    UNOBSERVABLE_ITEMS,
    UNOBSERVABLE_TITLE,
    unobservable_identity,
)

__all__ = [
    "category_lines",
    "classifiable_intervals",
    "consistency_lines",
    "swap_modeled_text",
    "spread_table_text",
    "findings_lines",
    "merged_warning_spans",
    "metric_lines",
    "partition_lines",
    "accepted_refill_lines",
    "refill_fetch_lines",
    "refill_finalize_lines",
    "refill_plan_lines",
    "resolved_lines",
    "sealed_partition_lines",
    "series_lines",
    "severity_totals",
    "trade_lines",
    "unobservable_lines",
    "warning_summary_lines",
]


def unobservable_lines() -> list[str]:
    """観測できない項目の固定の一覧（D03 §15.6 の 5 v1.25。D12-132 (a)）。

    MT5 経路の受入れ・分類の画面出力の末尾に毎回出す。検査報告のファイルには入れない
    （D12 §12.8-6 の 2 の決定「画面出力にだけ毎回出す」。原文は D12 §0.1.32）。
    """
    lines = ["", f"{UNOBSERVABLE_TITLE}（{unobservable_identity()}）:"]
    lines.extend(f"  {item.condition}: {item.item}" for item in UNOBSERVABLE_ITEMS)
    return lines


def series_lines(manifest: SnapshotManifest) -> list[str]:
    """系列ごとの足数と区間（D03 §3.7 の `series`）。

    原データの時刻ラベルを補正した受入れ（D03 §4 の v1.19）では、当てた規則と系列ごとの動かした足の
    本数を先に示す。
    """
    lines: list[str] = []
    correction = manifest.conversion.time_label_correction
    if correction is not None:
        rule = correction.rule
        total = sum(count for _, count in correction.shifted_bar_counts)
        lines.append(
            f"時刻ラベルの補正: {rule.rule_id} 版 {rule.rule_version}（+{rule.shift}、対象の週"
            f" {len(rule.weeks)}・対象の系列 {len(rule.series)}）。動かした足 {total} 本"
            f"（再検査: 重複 {correction.recheck_duplicates}・休場帯"
            f" {correction.recheck_out_of_calendar}）"
        )
        lines.extend(f"  {name}: {count} 本" for name, count in correction.shifted_bar_counts)
    lines.append("系列ごとの足数:")
    for record in manifest.series:
        lines.append(
            f"  {record.series_id}: {record.bar_count} 本"
            f"  [{record.covered_interval.start}, {record.covered_interval.end})"
        )
    return lines


def sealed_partition_lines(manifest: SnapshotManifest) -> list[str]:
    """封印の区分の partition の件数と初期状態の内訳（D03 §16.3.1 の 11。件数・週だけ）。

    取引週の partition は系列ごとに多い（一括取得で約 150）ので、区分 × 系列ごとに件数・最初と最後の
    週・初期状態の内訳（`SEALED` / `CONSUMED` と理由）だけを出す。価格は出さない。
    """
    groups: dict[tuple[str, str], list[str]] = {}
    for record in manifest.partitions:
        if record.partition_id.period_start is None:
            continue
        key = (record.access_class.value, str(record.series_id))
        groups.setdefault(key, []).append(str(record.partition_id.period_start))
    if not groups:
        return []
    states: dict[tuple[str, str], dict[str, int]] = {}
    for item in manifest.sealed_initial_states:
        key = (item.partition_id.access_class.value, str(item.partition_id.series))
        label = item.state.value + ("" if not item.reasons else f"（{'・'.join(item.reasons)}）")
        states.setdefault(key, {})
        states[key][label] = states[key].get(label, 0) + 1
    lines = ["封印の区分の partition（取引週。区分 × 系列）:"]
    for key in sorted(groups):
        weeks = sorted(groups[key])
        breakdown = "、".join(
            f"{label} {count}" for label, count in sorted(states.get(key, {}).items())
        )
        lines.append(
            f"  {key[0]} {key[1]}: {len(weeks)} 週（{weeks[0]} 〜 {weeks[-1]}）、"
            f"初期状態 {breakdown}"
        )
    return lines


def partition_lines(manifest: SnapshotManifest) -> list[str]:
    """アクセス分類ごとの partition の件数（D03 §3.8）。"""
    lines = ["partition（アクセス分類ごと）:"]
    for record in manifest.partitions:
        lines.append(
            f"  {record.partition_id}: {record.bar_count} 本"
            f"  [{record.interval.start}, {record.interval.end})"
        )
    return lines


def severity_totals(report: IntegrityReport) -> dict[str, int]:
    """重大度ごとの合計件数（画面と記録で同じ数を使うため）。

    重大な違反（`ERROR`）が1件でもあれば受入れは失敗しているので、ここに出る `ERROR` は
    常に 0 である。0 であることを明示するために数えて出す（D03 §4 の 4）。
    """
    totals = {severity.value: 0 for severity in Severity}
    for result in report.results:
        totals[result.severity.value] += 1
    return totals


def findings_lines(report: IntegrityReport) -> list[str]:
    """検査結果の種別ごとの件数を系列ごとに並べる（D03 §3.9）。

    価格の統計は含めない。載せるのは系列・種別・重大度・件数だけである。
    """
    counts: dict[tuple[str, str, str], int] = {}
    for result in report.results:
        key = (str(result.series), result.severity.value, result.kind.value)
        counts[key] = counts.get(key, 0) + 1

    if not counts:
        return ["完全性検査: 報告なし"]

    lines = ["完全性検査（系列 × 種別の件数）:"]
    for (series, severity, kind), count in sorted(counts.items()):
        lines.append(f"  {series}  {severity:<5} {kind}: {count} 件")

    totals = severity_totals(report)
    breakdown = "、".join(f"{name} {totals[name]} 件" for name in ("ERROR", "WARN", "INFO"))
    lines.append(f"  合計: {len(report.results)} 件（{breakdown}）")
    return lines


def merged_warning_spans(report: IntegrityReport, kind_value: str) -> int:
    """同じ系列で隣り合う・重なる警告の区間をつないだときの区間数を数える。

    「存在すべき足の欠落が何件あり、連続する区間にまとめると何区間か」を人間へ伝える
    ための数え上げである。分類（休場か欠損か）の判断そのものは人間が行うので、ここでは
    事実だけを数える（D03 §4 の 9）。

    数える前に**同じ系列・同じ区間を1件にまとめる**。報告は同じ区間でも詳細（`detail`）が
    違えば別の記録になる（D03 §3.7.1 の整列鍵に詳細が入る）ので、上位足の欠落は
    カレンダー照合と上位足の生成が同じ区間に対して2件報告する。重複を残したまま数えると、
    同じ1区間が2区間として数えられてしまう。

    隣り合う区間（前の終わりと次の始まりが一致）だけでなく、**重なる区間**も1つにまとめる。
    分類は区間ごとに記入するので、人間が見積もりたいのは「いくつの連続した塊があるか」で
    ある。
    """
    by_series: dict[str, set[tuple[str, str]]] = {}
    for result in report.results:
        if result.kind.value != kind_value:
            continue
        # 集合に入れることで、同じ系列・同じ区間の重複を落とす。
        by_series.setdefault(str(result.series), set()).add(
            (str(result.interval.start), str(result.interval.end))
        )

    spans = 0
    for intervals in by_series.values():
        # 時刻は ISO 8601 の固定長表記なので、文字列の順序が時刻の順序に一致する。
        previous_end: str | None = None
        for interval_start, interval_end in sorted(intervals):
            if previous_end is None or interval_start > previous_end:
                # 直前の塊と隣接も重複もしない = 新しい塊。
                spans += 1
            previous_end = interval_end if previous_end is None else max(previous_end, interval_end)
    return spans


def classifiable_intervals(report: IntegrityReport, kind_value: str) -> int:
    """分類の記入が必要な「系列 × 区間」の数を返す。

    報告の件数そのものではない。同じ系列・同じ区間に対する警告は、詳細が違えば別の記録に
    なる（上位足の欠落はカレンダー照合と上位足の生成が1件ずつ報告する）が、分類との
    突き合わせは区間全体で取るので、**記入するのは区間ごとに1件**である。人間が作業量を
    見積もれるよう、記入が必要な数を出す。
    """
    return len(
        {
            (str(result.series), str(result.interval))
            for result in report.results
            if result.kind.value == kind_value
        }
    )


def warning_summary_lines(report: IntegrityReport) -> list[str]:
    """分類が必要な警告の件数規模を種別ごとに示す行。

    対象は**分類対象の検査種別**（`CLASSIFIABLE_KINDS`: 存在すべき足の欠落と休場帯の足、
    D03 §3.9 v1.7）の警告だけである。確定（`acceptance.finalize`）が分類を求めるのもこの
    2種別だけなので、表示と確定の対象が揃う。他の警告（銘柄間の足境界のずれ、夏時間切替週の
    異常）は検査報告に保存するだけで分類を要しない（`findings_lines` の件数には現れる）。

    各行は「報告の件数」「分類の記入が必要な区間」「連続する塊」の3つを出す（同じ区間に
    対する重複した報告があるため、3つは一致しない）。
    """
    classifiable = [result for result in report.warnings if result.kind in CLASSIFIABLE_KINDS]
    lines: list[str] = []
    for kind_value in sorted({result.kind.value for result in classifiable}):
        reported = sum(1 for result in classifiable if result.kind.value == kind_value)
        lines.append(
            f"  {kind_value}: 報告 {reported} 件"
            f" / 分類の記入が必要な区間 {classifiable_intervals(report, kind_value)} 件"
            f" / 連続する区間にまとめると {merged_warning_spans(report, kind_value)} 区間"
        )
    return lines


def resolved_lines(manifest: SnapshotManifest) -> list[str]:
    """確定した分類の内訳（検査種別 × 分類結果ごとの警告の件数と、除外した足の本数）。

    `resolved_classifications`（警告1件ごとに解決した分類、D03 §3.7 v1.7）から数える。
    """
    counts: dict[tuple[str, str], int] = {}
    excluded: dict[tuple[str, str], int] = {}
    for resolved in manifest.resolved_classifications:
        key = (resolved.kind.value, resolved.outcome.value)
        counts[key] = counts.get(key, 0) + 1
        excluded[key] = excluded.get(key, 0) + resolved.excluded_bar_count
    lines: list[str] = []
    for kind_value, outcome_value in sorted(counts):
        key = (kind_value, outcome_value)
        line = f"  {kind_value} -> {outcome_value}: 警告 {counts[key]} 件"
        if excluded[key]:
            line += f"（除外した足 {excluded[key]} 本）"
        lines.append(line)
    return lines


# --- 評価結果の表示（D07 §5・§6・§10）----------------------------------------


def metric_lines(metrics: Sequence[MetricRecord]) -> list[str]:
    """指標15件（D07 §5.2）。値なしは理由をそのまま出す。

    **値なしを 0 や空欄に見せない**（D07 §5.1）。「計算できなかった」と「0 だった」を
    画面でも区別できるようにする。注記（swap 未計上・参考値など）も1行に添える。
    """
    lines = ["指標:"]
    for record in metrics:
        caveats = (
            ""
            if not record.caveats
            else "  [" + ", ".join(item.value for item in record.caveats) + "]"
        )
        lines.append(
            f"  {record.metric_id.value}: {_metric_text(record.value)}"
            f"  （観測 {record.observation_count} 件）{caveats}"
        )
    return lines


def _metric_text(value: MetricValue) -> str:
    """指標の値1件の表示。"""
    if isinstance(value, AmountValue):
        return str(value.amount)
    if isinstance(value, RatioValue):
        return str(value.ratio)
    if isinstance(value, CountValue):
        return str(value.count)
    if isinstance(value, DurationValue):
        return str(value.duration)
    if isinstance(value, PriceOffsetValue):
        return str(value.offset)
    return f"値なし（{value.reason.value}）"


def consistency_lines(checks: Sequence[ConsistencyCheckResult]) -> list[str]:
    """整合検査の結果（D07 §10.2・§10.4）。3区分のどれでも全件出す。

    不合格だけを出すと、検査が実施されたのかどうかが画面から分からない。読めなかった検査
    （`UNREADABLE`）は不合格と分けて出す（検査して食い違いを見つけたのではない）。
    """
    lines = ["整合検査:"]
    for check in checks:
        if check.outcome is CheckOutcome.PASSED:
            mark = "合格"
        elif check.outcome is CheckOutcome.UNREADABLE:
            mark = f"読めなかった（{check.level.value}）"
        else:
            mark = f"不合格（{check.level.value}）"
        lines.append(f"  {check.check}: {mark}")
        if not check.passed:
            lines.append(f"    期待: {check.expected}")
            lines.append(f"    観測: {check.observed}")
    return lines


def trade_lines(trades: Sequence[TradeRecord]) -> list[str]:
    """完了取引の一覧（D07 §5.2 の `TradeRecord`）。

    swap / rollover を計上した run の取引だけ、行の末尾にスワップの合計・付与の回数・仮定付きの
    付与の回数を添える（D29 §5.4。表示だけ）。計上しない run の行は今と同じ。
    """
    lines = ["完了取引:"]
    for trade in trades:
        cause = "—" if trade.close_cause is None else trade.close_cause.value
        swap = (
            ""
            if trade.swap_total is None
            else f"  スワップ {trade.swap_total}（付与 {trade.swap_accrual_count} 回・"
            f"仮定付き {trade.swap_assumed_count} 回）"
        )
        lines.append(
            f"  #{trade.trade_seq} {trade.symbol} {trade.side.value} {trade.quantity}"
            f"  {trade.entry_price} → {trade.exit_price}"
            f"  {trade.realized}  取引損益 {trade.trade_profit}  {trade.outcome.value}"
            f"  {cause}  保有 {trade.holding}{swap}"
        )
    return lines


def swap_modeled_text(version_id: str | None, assumed_count: int | None) -> str:
    """swap / rollover を計上した run の画面の表示（D29 §5.4）。

    「あり（値の版 <識別子>、仮定付きの付与 n 件）」。識別子は 64 桁を省略せずに出す（`run` の
    画面も同じ。D34 §5.4、仮置き 14【決定】）。値の版の識別子が分からないとき（run manifest を
    読めない評価）は件数だけを出す。計上しない run の表示
    「なし（ADR-0029）」は呼び出し側が今のまま出す。
    """
    count = "不明" if assumed_count is None else f"{assumed_count} 件"
    if version_id is None:
        return f"あり（仮定付きの付与 {count}）"
    return f"あり（値の版 {version_id}、仮定付きの付与 {count}）"


def spread_table_text(version_id: str | None, fill_count: int) -> str:
    """幅の表を使う run の画面の 1 行（D50 第6.1節。実装 PR 4 の確認ページ 1 回目の軽い確認 b）。

    「スプレッドの幅: 時刻で変わる幅の表（表の版 <識別子>、表で幅を付けた約定 n 件。仮定付き）」。
    識別子は 64 桁を省略せずに出す（スワップの行と同じ）。表の版が分からないとき（run manifest を
    読めない評価）は件数だけを出す。固定の幅の run の画面には何も足さない（呼び出し側が出さない）。
    """
    version = "" if version_id is None else f"表の版 {version_id}、"
    return (
        f"スプレッドの幅: 時刻で変わる幅の表（{version}表で幅を付けた約定 {fill_count} 件。"
        "仮定付き）"
    )


def category_lines(categories: Sequence[CategoryCount]) -> list[str]:
    """集計8種（D07 §6.1・§6.3）。**0件の鍵も出す**。

    出さないと「一度も起きなかった」と「集計していない」を画面から区別できない。
    """
    lines = ["集計:"]
    current: str | None = None
    for count in categories:
        if count.category.value != current:
            current = count.category.value
            lines.append(f"  {current}:")
        lines.append(f"    {count.key}: {count.count}")
    return lines


# --- 元データの再取得（補充）（D03 §14）------------------------------------------------


def refill_plan_lines(plan: RefillPlan, plan_id: str) -> list[str]:
    """取得計画の要約（件数だけ。価格は出さない）。"""
    by_series: dict[str, int] = {}
    for target in plan.target_bars:
        by_series[str(target.series)] = by_series.get(str(target.series), 0) + 1
    reference = sum(1 for hour in plan.hours if hour.reference)
    lines = [
        f"取得計画の識別子（plan_id）: {plan_id}",
        f"入力の snapshot: {plan.snapshot_id}",
        f"カレンダー: {plan.calendar.id} v{plan.calendar.version}",
        f"提供元の設定: {plan.provider.settings.id} v{plan.provider.settings.version}",
        f"対象足: {len(plan.target_bars)} 本",
    ]
    lines.extend(f"  {series}: {count} 本" for series, count in sorted(by_series.items()))
    lines.append(
        f"時間ファイル: {len(plan.hours)} 本（対象の時間 {len(plan.hours) - reference}、"
        f"照合用の時間 {reference}）"
    )
    return lines


def refill_fetch_lines(report: FetchReport) -> list[str]:
    """取得 1 回の集計（D03 §14.9。代表例の試行の見直しの材料）。

    時間は「今回の実行時間」（この `fetch` の開始から終了まで）と「全体の暦上の経過時間」
    （取得記録の最初の行から最後の行まで。中断して止めていた時間を含む）を別の名前で出す。
    通信の値の見直しに使うのは今回の実行時間である（PR #58 の仮置きの 17 への人間の修正指示
    2026-10-01）。
    """
    lines = [
        f"取得計画: {report.plan_id}",
        f"状態: {report.state_before.value} → {report.state_after.value}",
    ]
    if report.started_at is not None and report.finished_at is not None:
        seconds = (report.finished_at - report.started_at).total_seconds()
        lines.append(f"今回の実行時間: {seconds:.0f} 秒（通信の値の見直しにはこの値を使う）")
    if report.restoring:
        lines.append(
            "書き出し済みの計画: 保管場所のファイルが消えた時間だけを取り直した"
            f"（取れずに未取得のまま残した時間ファイル: {report.not_restored}）"
        )
    lines.extend(
        [
            f"取得済みとして飛ばした時間ファイル: {report.skipped}",
            f"保管場所から読んだ時間ファイル: {report.from_archive}",
            f"要求の回数: {report.requests}、一時停止: {report.pauses} 回",
        ]
    )
    if report.hour_locked:
        lines.append(
            f"時間のロックを取れず未取得のまま残した時間ファイル: {report.hour_locked}"
            "（別のコマンドが取得中。終わってから同じ計画をもう一度 fetch する）"
        )
    if report.retry_marks:
        lines.append(f"取り直しの対象に戻した時間ファイル: {report.retry_marks}")
    if report.invalidations:
        lines.append(f"保管場所のものが無く無効にした最終結果: {report.invalidations}")
    for outcome in sorted(report.outcomes, key=lambda item: item.value):
        lines.append(f"  最終結果 {outcome.value}: {report.outcomes[outcome]}")
    for failure in sorted(report.failures, key=lambda item: item.value):
        lines.append(f"  失敗 {failure.value}: {report.failures[failure]}")
    for status in sorted(report.statuses):
        lines.append(f"  失敗した応答の HTTP の状態 {status}: {report.statuses[status]}")
    journal = report.journal
    if journal is not None:
        lines.append(
            f"取得記録全体（中断・再開をまたぐ）: 要求 {journal.requests} 回、"
            f"一時停止 {journal.pauses} 回"
        )
        if journal.first_at is not None and journal.last_at is not None:
            seconds = (journal.last_at - journal.first_at).total_seconds()
            lines.append(
                f"  全体の暦上の経過時間: {seconds:.0f} 秒（最初の行から最後の行まで。"
                "中断して止めていた時間を含むので通信の値の見直しには使わない）"
            )
        for outcome in sorted(journal.outcomes, key=lambda item: item.value):
            lines.append(f"  有効な最終結果 {outcome.value}: {journal.outcomes[outcome]}")
        for failure in sorted(journal.failures, key=lambda item: item.value):
            lines.append(f"  失敗 {failure.value}: {journal.failures[failure]}")
        for status in sorted(journal.statuses):
            lines.append(f"  失敗した応答の HTTP の状態 {status}: {journal.statuses[status]}")
    return lines


def refill_finalize_lines(report: FinalizeReport) -> list[str]:
    """書き出し 1 回の要約（D03 §14.7・§14.8）。件数だけで、価格と価格の差は出さない。

    前後の足との差の実測値と「要確認」の印は `validation.json` に残す（画面には印の付いた塊の
    数だけを出す）。
    """
    validation = report.validation
    lines = [
        f"取得計画: {report.plan_id}",
        f"状態（書き出しの前）: {report.state_before.value}",
        f"検証: {'合格' if report.passed else '不合格'}",
        f"  照合した足: {validation.reconciled_count} 本（一致 {validation.matched_count} 本。"
        f"うち価格の桁で丸めて初めて一致 {validation.rounding_matched_count} 本）",
        f"  補充した足: {len(validation.built_bars)} 本（出来高は「出来高不明」として 0 を書く）",
        f"  作らなかった対象足: {len(validation.not_built)} 本",
    ]
    reasons: dict[str, int] = {}
    for item in validation.not_built:
        reasons[item.reason.value] = reasons.get(item.reason.value, 0) + 1
    lines.extend(f"    {reason}: {count} 本" for reason, count in sorted(reasons.items()))
    lines.append(
        f"  未照合の塊（補充分に書かず、人間の判断を待つ）: {len(validation.unreconciled)}"
    )
    lines.append(
        "  配信元の値の差の塊（原データ histdata と提供元の値が違う。補充分に書かない）:"
        f" {len(validation.source_differences)}"
    )
    review = sum(1 for item in validation.neighbors if item.needs_review)
    lines.append(f"  前後の足との差で「要確認」の印が付いた比較: {review}（合否に使わない）")
    lines.append(
        f"  bid が ask より大きい tick: {validation.bid_above_ask_count} 件（合否に使わない）"
    )
    if report.passed and report.manifest is not None:
        manifest = report.manifest
        lines.append(f"補充の識別子（refill_id）: {report.refill_id}")
        for record in manifest.bar_files:
            lines.append(f"  {record.name}: {record.rows} 本")
        lines.append(
            "refill_manifest.json と validation.json は版管理で残す（ADR-0013）。"
            "補充した足のファイルは版管理に入れない"
        )
    else:
        lines.append("補充分は書き出していない。検証の結果を取得記録（journal.jsonl）に追記した:")
        lines.extend(f"  - {reason}" for reason in validation.failures)
    return lines


def accepted_refill_lines(refills: Sequence[RefillManifest]) -> list[str]:
    """受入れに合わせる補充分の要約（D03 §14.11）。件数だけで価格は出さない。"""
    lines = [f"合わせる補充分: {len(refills)} 個（検算済み）"]
    for manifest in refills:
        bars = sum(item.rows or 0 for item in manifest.bar_files)
        lines.append(
            f"  {manifest.refill_id}（計画 {manifest.plan_id[:12]}…、入力 snapshot"
            f" {manifest.snapshot_id[:12]}…、補充した足 {bars} 本）"
        )
    return lines
