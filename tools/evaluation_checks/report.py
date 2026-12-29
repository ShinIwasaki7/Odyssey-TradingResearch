"""見分ける力の検査の結果の HTML（D31 §4.2。1 枚・外部の読み込みなし。D31 の仮置き 16）。

節（D31 §4.2 の (1)〜(6)）:

1. 検査の組の表と合格の割合（95% の幅つき）
2. 優位性の大きさ × 頻度ごとの合格の割合の棒（参照値の印つき。埋め込みの SVG）
3. 落ちた条件の内訳の表
4. 衰えの組の 4 値の内訳
5. 参考の目安（D31-7 = (c)）: D31 §4.3 の目安の表を文言のまま写し、各行が見る数を横に並べる。
   **当てはまる／当てはまらないの印（合否の印）は付けない**（D31 の仮置き 21、受入テスト DC-13）。
6. 脚注: D31 §3.5 の仮定・研究ポリシーのダイジェスト・ツールのコミット・seed

画面の数はすべて人工の値から出たもので、本物の戦略の成績ではない（D31 §6.2）。
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from typing import Any, Final

__all__ = [
    "ASSUMPTIONS",
    "GUIDE_NOTICE",
    "GUIDE_ROWS",
    "GUIDE_SOURCE",
    "condition_label",
    "render_html",
    "shortfall_label",
]

#: 目安の文言の出典（本書の版と節。D31 の仮置き 21）。文言を変えるときは D31 の新しい版で変え、
#: ここを直す（テストが D31 の本文の表と照合する）。
GUIDE_SOURCE: Final = "D31 v0.3 §4.3"

#: 目安の節の見出しの直下に出す文（D31 §4.2 の (5) の文言のまま）。
GUIDE_NOTICE: Final = (
    "この目安は参考で、固定した基準ではありません。結果を見て読み替える余地があります。"
    "研究ポリシーの閾値ではありません"
)

#: D31 §4.3 の目安の表（見えたこと, 疑うこと・次の材料）。文言は本書のまま（D31 の仮置き 21）。
GUIDE_ROWS: Final = (
    (
        "優位性なし（費用なし・費用込み）の合格の割合の 95% の幅の下端が 5% を超える",
        "割り引きか、選定と検証の分け方に穴がある。まず道具と生成器の誤りを疑い、次に判定の実装を疑う",
    ),
    (
        "優位性ありの合格の割合が §3.6 の参照値を明らかに超える",
        "道具か生成器の誤り（参照値は選定なしの検定の目安で、上の側の線）",
    ),
    (
        "優位性ありの合格の割合が参照値の半分に届かない",
        "損失の側の条件か割り引きが厳しい側。落ちた条件の内訳で、どの条件が効いたかを特定する",
    ),
    (
        "衰えの組（最後の検証の区間で消える）の合格の割合が衰えなしとほぼ同じ",
        "判定は終盤の衰えをほとんど見ない。採用後の監視と撤退の規則（範囲の外）の材料",
    ),
    (
        "年 3 回の組の大半が証拠不足",
        "D13 §5.1 の計算どおりで想定内（件数 8 件の要件）",
    ),
)

#: D31 §3.5 の仮定の表（仮定, 本物との違い, 結果への向き）。文言は本書のまま。
ASSUMPTIONS: Final = (
    (
        "取引どうしが独立（共有の取引を除く）で、頻度と優位性が時期で変わらない（衰えの組を除く）",
        "本物の取引は相場の局面に固まる",
        "0 件の fold が出る割合と、日次の系列の自己相関を小さめに見る",
    ),
    (
        "保有中の含み損益が無く、区間をまたがない（仮置き 7）",
        "本物は保有中に資産が上下し、区間末の評価がある",
        "ドローダウンの床・fold の純損失の床で落ちにくい側",
    ),
    (
        "勝ち負けが 2 値（`+b` か `−1`）",
        "本物は損益が連続に分かれる",
        "`PROFIT_FACTOR` のばらつきの形が違う",
    ),
    (
        "標準と候補が同じ値（仮置き 9）",
        "本物は取得元の違いで割れうる",
        "組の割れによる証拠不足を測らない",
    ),
    (
        "費用は 1 取引あたり一定（R 単位）",
        "本物は損切りの幅で費用の重さが変わる",
        "費用の効き方を一様に見る",
    ),
)

_ARTIFICIAL: Final = (
    "この画面の数はすべて人工の値から出たものです。本物の戦略の成績ではありません。"
)

_VERDICT_LABELS: Final = {
    "MEETS_STANDARD": "満たす",
    "BELOW_STANDARD": "満たさない",
    "INSUFFICIENT_EVIDENCE": "証拠不足",
    "INCOMPLETE": "判定できない",
}

_GROUP_LABELS: Final = {
    "MAIN": "主の格子",
    "DECLINE": "衰え",
    "HIGH_REWARD": "高リスクリワード",
    "SPIKE": "尖った形",
}

_LEVEL_LABELS: Final = {
    "none": "優位性なし",
    "cost": "費用込みの優位性なし",
    "s0.1": "s = 0.1",
    "s0.2": "s = 0.2",
    "s0.3": "s = 0.3",
}

_SHAPE_LABELS: Final = {"SMOOTH": "滑らか", "SPIKE": "尖った"}

_SCOPE_LABELS: Final = {
    "FOLD_FLOOR": "fold ごとの床",
    "AGGREGATE": "全体",
    "PATH_FLOOR": "経路の床",
    "PATH_AGGREGATE": "経路の全体",
    "NEIGHBOR_FLOOR": "近傍の床",
    "LOSS_CONCENTRATION": "損失の集中",
    "DEFLATED_DOWNSIDE_RATIO": "割り引いた確率",
}

_METRIC_LABELS: Final = {
    "MAX_DRAWDOWN_MTM_RATE_PEAK": "最大の下落の率",
    "NET_RETURN_RATE_CLOSED_OUT": "純収益率（区間末を含む）",
    "NET_RETURN_RATE": "純収益率",
    "PROFIT_FACTOR": "勝ちの合計 ÷ 負けの合計",
    "ANNUALIZED_SHARPE_RATIO": "年率化シャープ比",
    "ANNUALIZED_DOWNSIDE_RATIO": "下側偏差の比率",
    "TRADE_COUNT": "取引件数",
}

_SHORTFALL_LABELS: Final = {
    "FOLD_TRADES_BELOW": "fold の取引件数が要件未満",
    "FLOOR_NOT_MET_TRADES_BELOW": "取引が少ない fold で床を割った",
    "TOTAL_TRADES_BELOW": "検証の合計の取引件数が要件未満",
    "METRIC_UNCOMPUTABLE": "指標が計算できない",
    "NO_CANDIDATE_METRIC_UNAVAILABLE": "選べる試行が無い（指標が値なし）",
    "FLOOR_BREACHED_TOTAL_TRADES_BELOW": "件数が要件未満のまま床を割った",
}

_TABLE_NOTE: Final = (
    "組ごとの合格の割合と、その 95% の幅です。「満たさない」「証拠不足」「判定できない」は、"
    "それぞれの判定になった割合です。費用込みの優位性なしは、1 取引あたり 0.05 R の費用を"
    "引いた組です。"
)
_CHART_NOTE: Final = (
    "棒が合格の割合、細い縦線が 95% の幅、横の短い太線が参照値（選定なしの単純な検定で合格する"
    "割合の計算上の値）です。棒に重ねると数が出ます。数の一覧は 1 の表にあります。"
)
_BREAKDOWN_NOTE: Final = (
    "条件ごとに、その条件を満たさなかった繰り返しの回数です（判定の値によらず数えます。"
    "1 回の繰り返しで複数の条件を満たさないことがあるので、横に足すと繰り返しの回数を超えます）。"
    "空欄は 0 回です。"
)
_DECLINE_NOTE: Final = (
    "途中で優位性が消える組の判定の内訳です。括弧の中は、衰えの無い同じ組（比べる元の列の組）の"
    "回数です。fold の番号は 0 から数えます"
    "（fold 2 は経路の前から約 4 割の点、fold 4 は最後の検証の区間の始まり）。"
)
_REFERENCE_NOTE: Final = (
    "この実行の組のうち前の実行にもある組について、判定の列のハッシュを前の実行の値と比べました。"
    "一致すれば、同じ seed で同じ判定の列が出たことを示します。実行の設定（基の seed・繰り返しの"
    "回数・研究ポリシー）か組の設定が違う組は、比べられないと書きます。"
)
_REFERENCE_LABELS: Final = {
    "match": "一致",
    "mismatch": "不一致",
    "not_comparable": "比べられない",
}
_GUIDE_NOTE: Final = (
    "右の列は、各行が見る数をこの結果から並べたものです。目安に当てはまるかどうかの印は"
    "付けていません。「疑うこと」は次に調べる場所の候補で、目安に当てはまったことだけでツールや"
    "判定の誤り、閾値の良し悪しを決めません。"
)
_REPRODUCE_NOTE: Final = (
    "同じツールのコミット・研究ポリシー・設定・基の seed で実行し直すと、"
    "判定の列のハッシュが一致します。"
)

#: 棒の色（優位性の段ごと。優位性なしの 2 段は灰色、優位性ありは 1 色の濃淡）。
_LEVEL_CLASSES: Final = {
    "none": "lv-none",
    "cost": "lv-cost",
    "s0.1": "lv-1",
    "s0.2": "lv-2",
    "s0.3": "lv-3",
}


# --- 小さな部品 ---------------------------------------------------------------------------


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _inline(text: str) -> str:
    """`…` を <code> にして、他は escape する。"""
    parts = text.split("`")
    return "".join(
        f"<code>{_esc(part)}</code>" if index % 2 else _esc(part)
        for index, part in enumerate(parts)
    )


def _percent(value: object, digits: int = 1) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "―"
    return f"{value * 100:.{digits}f}%"


def _points(value: float) -> str:
    sign = "+" if value > 0 else ("−" if value < 0 else "±")
    return f"{sign}{abs(value) * 100:.1f} ポイント"


def _get(entry: Mapping[str, Any], *keys: str) -> Any:
    found: Any = entry
    for key in keys:
        if not isinstance(found, Mapping):
            return None
        found = found.get(key)
    return found


def condition_label(code: str) -> str:
    """「当て先:指標」を日本語の名前にする（知らない値は元の記号のまま）。"""
    scope, _, metric = code.partition(":")
    scope_text = _SCOPE_LABELS.get(scope, scope)
    if not metric:
        return scope_text
    return f"{scope_text}（{_METRIC_LABELS.get(metric, metric)}）"


def shortfall_label(code: str) -> str:
    """「種類[:指標]」を日本語の名前にする（知らない値は元の記号のまま）。"""
    kind, _, metric = code.partition(":")
    text = _SHORTFALL_LABELS.get(kind, kind)
    return text if not metric else f"{text}（{_METRIC_LABELS.get(metric, metric)}）"


def _scenarios(summary: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    found = summary.get("scenarios")
    if not isinstance(found, list):
        raise ValueError("summary.scenarios must be a list")
    return [item for item in found if isinstance(item, Mapping)]


def _pass_cell(entry: Mapping[str, Any]) -> str:
    rate = _get(entry, "pass", "rate")
    low = _get(entry, "pass", "low")
    high = _get(entry, "pass", "high")
    return (
        f'<span class="num">{_percent(rate)}</span>'
        f'<span class="range">（{_percent(low)}〜{_percent(high)}）</span>'
    )


# --- 節 -----------------------------------------------------------------------------------


#: 「この画面の言葉」の節（言葉, 説明）。統計の言葉は初出でここに平易に書く。
_TERMS: Final = (
    ("合格", "標準と候補の 2 組を合わせた判定（組の判定）が「満たす」になったこと。"),
    (
        "4 値",
        "判定の値。満たす・満たさない・証拠不足（取引が少なく決められない）・判定できない。",
    ),
    (
        "95% の幅",
        "合格の割合の推定のぶれの幅（ウィルソンの区間。割合の推定の幅の標準的な求め方）。"
        "回数が少ないほど広い。",
    ),
    (
        "参照値",
        "選定をせず、1 つの戦略を片側 5% の検定（偶然の勝ちと見分ける標準的な線）にかけたときに"
        "合格する割合の計算上の値（D31 §3.6）。判定はこれより厳しい条件を足すので、合格の割合は"
        "おおむねこれ以下になる見込み。衰えの組には無い。",
    ),
    ("保留の印", "証拠不足だが、収益性とリスクの条件は満たす側だったこと。合格には数えない。"),
    (
        "s（1 取引あたりのシャープ比）",
        "1 取引の損益の平均 ÷ 1 取引の損益のばらつき。優位性の大きさの目盛り。"
        "滑らかな形の組は中央の試行が s で、1 段離れるごとに 0.7 倍。",
    ),
    ("R", "1 取引で負けたときの損失の大きさを 1 とした単位。"),
    (
        "試行",
        "1 つの実験の中で試すパラメータの値の組み合わせの 1 点。"
        "選定の区間の成績が最も良い試行を選ぶ。",
    ),
    (
        "fold・経路",
        "fold は「選定 2 年 → 検証 1 年」の組（5 組）。"
        "経路は選んだ試行の検証の区間を残高を引き継いでつないだ 1 本の口座。",
    ),
)

_INTRO_NOTE: Final = (
    "答えが分かっている人工の戦略（優位性なし・優位性あり・途中で優位性が消える）を、"
    "いまの研究ポリシーの判定の関数に通し、どれだけ正しく選り分けたかを数えました（設計文書 D31）。"
)


def _intro(summary: Mapping[str, Any], provenance: Mapping[str, Any]) -> str:
    mode = "下見" if summary.get("mode") == "pilot" else "本番"
    if provenance.get("scenario_selection"):
        mode += "・格子の一部だけの実行"
    count = len(_scenarios(summary))
    replicates = _esc(summary.get("replicates_per_scenario"))
    made = _esc(provenance.get("finished_at", "―"))
    terms = "".join(f"<dt>{_esc(term)}</dt><dd>{_esc(text)}</dd>" for term, text in _TERMS)
    return f"""
<header class="top">
  <h1>評価の仕組みの見分ける力の検査</h1>
  <p class="sub">{_esc(mode)}・{count} 組 × 各 {replicates} 回・作成 {made}</p>
  <p class="note"><strong>{_esc(_ARTIFICIAL)}</strong>{_esc(_INTRO_NOTE)}</p>
</header>
<section>
  <h2>この画面の言葉</h2>
  <dl class="terms">{terms}</dl>
</section>"""


def _scenario_table(summary: Mapping[str, Any]) -> str:
    rows: list[str] = []
    for entry in _scenarios(summary):
        verdicts = entry.get("verdicts") or {}
        total = entry.get("replicates") or 0
        decline = entry.get("decline_from_fold")
        cells = [
            _esc(entry.get("index")),
            _esc(_GROUP_LABELS.get(str(entry.get("group")), entry.get("group"))),
            f"<code>{_esc(entry.get('name'))}</code>",
            _esc(_LEVEL_LABELS.get(str(entry.get("level")), entry.get("level"))),
            _esc(entry.get("reward_risk")),
            _esc(entry.get("trades_per_year")),
            _esc(entry.get("trial_count")),
            _esc(_SHAPE_LABELS.get(str(entry.get("shape")), entry.get("shape"))),
            "―" if decline is None else f"fold {_esc(decline)}",
            _esc(total),
            _pass_cell(entry),
            _percent(_get(entry, "hold", "rate")),
            *(
                _percent((verdicts.get(key, 0) / total) if total else None)
                for key in ("BELOW_STANDARD", "INSUFFICIENT_EVIDENCE", "INCOMPLETE")
            ),
            _percent(entry.get("reference")),
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    head = (
        "番号", "群", "組の名前", "優位性（中央の試行）", "リスクリワード b", "年の回数",
        "試行数", "形", "変化点", "繰り返し", "合格の割合（95% の幅）", "保留の印",
        "満たさない", "証拠不足", "判定できない", "参照値",
    )  # fmt: skip
    return f"""
<section id="s1">
  <h2>1. 検査の組と合格の割合</h2>
  <p>{_esc(_TABLE_NOTE)}</p>
  <div class="scroll"><table class="data">
    <thead><tr>{"".join(f"<th>{_esc(text)}</th>" for text in head)}</tr></thead>
    <tbody>{"".join(rows)}</tbody>
  </table></div>
</section>"""


def _chart_panel(entries: Sequence[Mapping[str, Any]], trial_count: int) -> str:
    """主の格子の 1 つの試行数の棒（頻度ごとに 5 段の優位性。95% の幅のひげと参照値の印）。"""
    width, height = 640, 260
    left, right, top, bottom = 48, 12, 12, 36
    plot_w = width - left - right
    plot_h = height - top - bottom
    frequencies: list[str] = []
    for item in entries:
        value = str(item.get("trades_per_year"))
        if value not in frequencies:
            frequencies.append(value)
    levels = list(_LEVEL_CLASSES)
    group_w = plot_w / max(1, len(frequencies))
    bar_w = min(22.0, (group_w - 24) / len(levels) - 2)

    def y_of(rate: float) -> float:
        return top + plot_h * (1.0 - max(0.0, min(1.0, rate)))

    parts: list[str] = []
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = y_of(tick)
        parts.append(
            f'<line class="grid" x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}"/>'
            f'<text class="axis" x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">'
            f"{int(tick * 100)}%</text>"
        )
    for group_index, frequency in enumerate(frequencies):
        group_left = left + group_w * group_index
        span = len(levels) * (bar_w + 2) - 2
        start = group_left + (group_w - span) / 2
        parts.append(
            f'<text class="axis" x="{group_left + group_w / 2:.1f}" y="{height - 12}" '
            f'text-anchor="middle">年 {_esc(frequency)} 回</text>'
        )
        for level_index, level in enumerate(levels):
            entry = next(
                (
                    item
                    for item in entries
                    if str(item.get("trades_per_year")) == frequency and item.get("level") == level
                ),
                None,
            )
            if entry is None:
                continue
            rate = _get(entry, "pass", "rate")
            low = _get(entry, "pass", "low")
            high = _get(entry, "pass", "high")
            reference = entry.get("reference")
            if not isinstance(rate, (int, float)):
                continue
            x = start + level_index * (bar_w + 2)
            y = y_of(float(rate))
            base = y_of(0.0)
            tip = (
                f"{_LEVEL_LABELS.get(level, level)}・年 {frequency} 回・試行 {trial_count}: "
                f"合格 {_percent(rate)}（95% の幅 {_percent(low)}〜{_percent(high)}）"
                f"・参照値 {_percent(reference)}"
            )
            parts.append(
                f'<g class="mark"><title>{_esc(tip)}</title>'
                f'<rect class="bar {_LEVEL_CLASSES[level]}" x="{x:.1f}" y="{y:.1f}" '
                f'width="{bar_w:.1f}" height="{max(0.0, base - y):.1f}" rx="2"/>'
            )
            if isinstance(low, (int, float)) and isinstance(high, (int, float)):
                mid = x + bar_w / 2
                parts.append(
                    f'<line class="whisker" x1="{mid:.1f}" x2="{mid:.1f}" '
                    f'y1="{y_of(float(low)):.1f}" y2="{y_of(float(high)):.1f}"/>'
                )
            if isinstance(reference, (int, float)):
                ry = y_of(float(reference))
                parts.append(
                    f'<line class="reference" x1="{x - 2:.1f}" x2="{x + bar_w + 2:.1f}" '
                    f'y1="{ry:.1f}" y2="{ry:.1f}"/>'
                )
            parts.append("</g>")
    return (
        f"<figure><figcaption>試行数 {trial_count}</figcaption>"
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="試行数 {trial_count} の合格の割合の棒">{"".join(parts)}</svg></figure>'
    )


def _chart(summary: Mapping[str, Any]) -> str:
    main = [item for item in _scenarios(summary) if item.get("group") == "MAIN"]
    counts: list[int] = []
    for item in main:
        count = item.get("trial_count")
        if isinstance(count, int) and count not in counts:
            counts.append(count)
    panels = "".join(
        _chart_panel([item for item in main if item.get("trial_count") == count], count)
        for count in counts
    )
    legend = "".join(
        f'<span class="key"><span class="swatch {css}"></span>{_esc(_LEVEL_LABELS[level])}</span>'
        for level, css in _LEVEL_CLASSES.items()
    )
    return f"""
<section id="s2">
  <h2>2. 優位性の大きさ × 頻度ごとの合格の割合（主の格子）</h2>
  <p>{_esc(_CHART_NOTE)}</p>
  <div class="legend">{legend}<span class="key"><span class="swatch ref"></span>参照値</span></div>
  <div class="charts">{panels or "<p>主の格子の組がありません。</p>"}</div>
</section>"""


def _breakdown_table(summary: Mapping[str, Any]) -> str:
    entries = _scenarios(summary)
    conditions: list[str] = []
    shortfalls: list[str] = []
    for entry in entries:
        for key in entry.get("failed_conditions") or {}:
            if key not in conditions:
                conditions.append(str(key))
        for key in entry.get("shortfalls") or {}:
            if key not in shortfalls:
                shortfalls.append(str(key))
    conditions.sort()
    shortfalls.sort()
    head = ["組の名前", "繰り返し"]
    head += [f"満たさない: {condition_label(key)}" for key in conditions]
    head += [f"証拠不足の理由: {shortfall_label(key)}" for key in shortfalls]
    rows: list[str] = []
    for entry in entries:
        total = entry.get("replicates") or 0
        failed = entry.get("failed_conditions") or {}
        short = entry.get("shortfalls") or {}
        cells = [f"<code>{_esc(entry.get('name'))}</code>", _esc(total)]
        for source, keys in ((failed, conditions), (short, shortfalls)):
            for key in keys:
                count = source.get(key, 0)
                share = _percent(count / total) if total else "―"
                cells.append(
                    f"{_esc(count)}<span class='range'>（{share}）</span>" if count else ""
                )
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    codes = "".join(
        f"<li>{_esc(condition_label(key))}: <code>{_esc(key)}</code></li>" for key in conditions
    ) + "".join(
        f"<li>{_esc(shortfall_label(key))}: <code>{_esc(key)}</code></li>" for key in shortfalls
    )
    return f"""
<section id="s3">
  <h2>3. 落ちた条件の内訳</h2>
  <p>{_esc(_BREAKDOWN_NOTE)}</p>
  <div class="scroll"><table class="data">
    <thead><tr>{"".join(f"<th>{_esc(text)}</th>" for text in head)}</tr></thead>
    <tbody>{"".join(rows)}</tbody>
  </table></div>
  <details><summary>条件の記号（判定の記録の名前）</summary><ul>{codes}</ul></details>
</section>"""


def _hash_head(value: object) -> str:
    return f"<code>{_esc(value)[:12]}</code>" if isinstance(value, str) else "―"


def _reference_check(provenance: Mapping[str, Any]) -> str:
    check = provenance.get("reference_check")
    if not isinstance(check, Mapping):
        return ""
    rows: list[str] = []
    for row in check.get("scenarios") or []:
        status = str(row.get("status"))
        cells = [
            f"<code>{_esc(row.get('name'))}</code>",
            _esc(_REFERENCE_LABELS.get(status, status)),
            _hash_head(row.get("expected")),
            _hash_head(row.get("actual")),
            _esc(row.get("reason") or ""),
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    head = ("組の名前", "照合", "前の実行のハッシュ（先頭 12 文字）", "この実行のハッシュ", "理由")
    return f"""
  <h3>前の実行との照合</h3>
  <p>{_esc(_REFERENCE_NOTE)}</p>
  <p>前の実行: <code>{_esc(check.get("reference"))}</code>（設定のハッシュ
  {_hash_head(check.get("reference_config_hash"))}）</p>
  <div class="scroll"><table class="data">
    <thead><tr>{"".join(f"<th>{_esc(text)}</th>" for text in head)}</tr></thead>
    <tbody>{"".join(rows) or "<tr><td colspan='5'>照合できる組がありません。</td></tr>"}</tbody>
  </table></div>"""


def _declines(summary: Mapping[str, Any], provenance: Mapping[str, Any]) -> str:
    items = summary.get("declines")
    rows: list[str] = []
    for entry in items if isinstance(items, list) else []:
        verdicts = entry.get("verdicts") or {}
        baseline = entry.get("baseline_verdicts") or {}
        cells = [
            f"<code>{_esc(entry.get('name'))}</code>",
            f"<code>{_esc(entry.get('baseline'))}</code>",
            f"fold {_esc(entry.get('decline_from_fold'))} の検証の区間の始まり",
            *(
                f"{_esc(verdicts.get(key, 0))} <span class='range'>（衰えなし "
                f"{_esc(baseline.get(key, 0))}）</span>"
                for key in _VERDICT_LABELS
            ),
            _percent(entry.get("pass_rate")),
            _percent(entry.get("baseline_pass_rate")),
            _points(float(entry.get("difference") or 0.0)),
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    head = [
        "組の名前",
        "比べる元（衰えなし）",
        "変化点（ここから優位性が 0）",
        *(f"{label}（回）" for label in _VERDICT_LABELS.values()),
        "合格の割合",
        "衰えなしの合格の割合",
        "差",
    ]
    return f"""
<section id="s4">
  <h2>4. 衰えの組の 4 値の内訳</h2>
  <p>{_esc(_DECLINE_NOTE)}</p>
  <div class="scroll"><table class="data">
    <thead><tr>{"".join(f"<th>{_esc(text)}</th>" for text in head)}</tr></thead>
    <tbody>{"".join(rows) or "<tr><td colspan='10'>衰えの組がありません。</td></tr>"}</tbody>
  </table></div>{_reference_check(provenance)}
</section>"""


def _list(items: Sequence[str]) -> str:
    if not items:
        return "<span class='muted'>該当する組がありません</span>"
    return "<ul class='compact'>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def _guide_inputs(summary: Mapping[str, Any]) -> list[str]:
    """目安の各行が見る数（合否の印は付けない。D31 の仮置き 21）。"""
    entries = _scenarios(summary)
    no_edge = [
        item
        for item in entries
        if item.get("group") != "DECLINE" and item.get("level") in ("none", "cost")
    ]
    with_edge = [
        item
        for item in entries
        if item.get("group") != "DECLINE" and item.get("level") not in ("none", "cost")
    ]
    sparse = [item for item in entries if str(item.get("trades_per_year")) == "3"]
    first = _list(
        [
            f"<code>{_esc(item.get('name'))}</code>: 幅の下端 {_percent(_get(item, 'pass', 'low'))}"
            f"（合格 {_percent(_get(item, 'pass', 'rate'))}）"
            for item in no_edge
        ]
    )
    second = _list(
        [
            f"<code>{_esc(item.get('name'))}</code>: 合格 {_percent(_get(item, 'pass', 'rate'))}"
            f" ／ 参照値 {_percent(item.get('reference'))}"
            for item in with_edge
        ]
    )
    declines = summary.get("declines")
    fourth = _list(
        [
            f"<code>{_esc(item.get('name'))}</code>: 合格 {_percent(item.get('pass_rate'))}"
            f" ／ 衰えなし {_percent(item.get('baseline_pass_rate'))}"
            f"（差 {_points(float(item.get('difference') or 0.0))}）"
            for item in (declines if isinstance(declines, list) else [])
        ]
    )
    fifth = _list(
        [
            f"<code>{_esc(item.get('name'))}</code>: 証拠不足 "
            f"{_percent(_get(item, 'verdict_rates', 'INSUFFICIENT_EVIDENCE'))}"
            for item in sparse
        ]
    )
    return [first, second, "上の行と同じ数（合格の割合と参照値）", fourth, fifth]


def _guide(summary: Mapping[str, Any]) -> str:
    inputs = _guide_inputs(summary)
    rows = "".join(
        f"<tr><td>{_inline(seen)}</td><td>{_inline(suspect)}</td><td>{numbers}</td></tr>"
        for (seen, suspect), numbers in zip(GUIDE_ROWS, inputs, strict=True)
    )
    return f"""
<section id="s5" class="guide">
  <h2>5. 参考の目安</h2>
  <p class="notice"><strong>{_esc(GUIDE_NOTICE)}</strong></p>
  <p>目安の文言の出典: {_esc(GUIDE_SOURCE)}（文言のまま写しています）。{_esc(_GUIDE_NOTE)}</p>
  <div class="scroll"><table>
    <thead><tr><th>見えたこと</th><th>疑うこと・次の材料</th><th>この結果で見る数</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
</section>"""


def _footnotes(summary: Mapping[str, Any], provenance: Mapping[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{_inline(a)}</td><td>{_inline(b)}</td><td>{_inline(c)}</td></tr>"
        for a, b, c in ASSUMPTIONS
    )
    policy = summary.get("policy") or {}
    commit = provenance.get("tool_commit") or "―"
    dirty = provenance.get("tool_dirty")
    dirty_text = "（ツールのファイルに未コミットの変更あり）" if dirty else ""
    facts = [
        ("研究ポリシー", f"{policy.get('id', '―')} 第 {policy.get('version', '―')} 版"),
        ("研究ポリシーのダイジェスト", str(policy.get("digest", "―"))),
        ("ツールのコミット", f"{commit}{dirty_text}"),
        ("基の seed", str(summary.get("base_seed"))),
        (
            "seed の決め方",
            "SHA-256(「基の seed:組の番号:繰り返しの番号」) の先頭 8 バイトの整数"
            "（D31 の仮置き 13）",
        ),
        ("各組の繰り返し", str(summary.get("replicates_per_scenario"))),
        ("判定の列のハッシュ", str(summary.get("verdict_hash"))),
        ("設定のハッシュ", str(summary.get("config_hash"))),
        ("検証の合計の日数（参照値の計算に使用）", f"{summary.get('validation_days')}"),
        (
            "始めた時刻・終えた時刻",
            f"{provenance.get('started_at')} 〜 {provenance.get('finished_at')}",
        ),
        ("かかった時間", f"{provenance.get('elapsed_seconds')} 秒"),
    ]
    fact_rows = "".join(
        f"<tr><th>{_esc(key)}</th><td><code>{_esc(value)}</code></td></tr>" for key, value in facts
    )
    return f"""
<section id="s6" class="foot">
  <h2>6. 脚注</h2>
  <h3>人工の値の仮定（D31 §3.5。本物との違いと、結果への向き）</h3>
  <div class="scroll"><table>
    <thead><tr><th>仮定</th><th>本物との違い</th><th>結果への向き</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
  <h3>作り直しに要るもの</h3>
  <p>{_esc(_REPRODUCE_NOTE)}</p>
  <table class="facts"><tbody>{fact_rows}</tbody></table>
</section>"""


_STYLE: Final = """
:root {
  --bg: #f6f7f9; --panel: #ffffff; --text: #1d2330; --muted: #677085; --line: #dfe3ea;
  --code: #f0f2f5; --accent: #2f6fdb; --notice: #fdf1dc; --notice-text: #6b4000;
  --lv-none: #b5b4b0; --lv-cost: #7d7c78; --lv-1: #86b6ef; --lv-2: #2a78d6; --lv-3: #184f95;
  --ref: #1d2330; --whisker: #3d4250;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #14171d; --panel: #1c2028; --text: #e4e7ee; --muted: #9aa3b5; --line: #2e3442;
    --code: #262b35; --accent: #7aa7ff; --notice: #3a2d14; --notice-text: #f0d29a;
    --lv-none: #5c5b57; --lv-cost: #8f8e89; --lv-1: #184f95; --lv-2: #3987e5; --lv-3: #9ec5f4;
    --ref: #f2f3f6; --whisker: #c9ceda;
  }
}
:root[data-theme="dark"] {
  --bg: #14171d; --panel: #1c2028; --text: #e4e7ee; --muted: #9aa3b5; --line: #2e3442;
  --code: #262b35; --accent: #7aa7ff; --notice: #3a2d14; --notice-text: #f0d29a;
  --lv-none: #5c5b57; --lv-cost: #8f8e89; --lv-1: #184f95; --lv-2: #3987e5; --lv-3: #9ec5f4;
  --ref: #f2f3f6; --whisker: #c9ceda;
}
* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--text); }
body { font: 14px/1.65 -apple-system, BlinkMacSystemFont, "Hiragino Sans",
  "Hiragino Kaku Gothic ProN", "Noto Sans JP", sans-serif; }
main { max-width: 1200px; margin: 0 auto; padding: 24px 16px 64px; }
h1 { font-size: 22px; margin: 0 0 4px; }
h2 { font-size: 17px; margin: 0 0 8px; }
h3 { font-size: 14px; margin: 16px 0 6px; }
section { background: var(--panel); border: 1px solid var(--line); border-radius: 8px;
  padding: 16px 20px; margin: 16px 0; }
.sub, .muted, .range { color: var(--muted); }
.range { font-size: 12px; margin-left: 2px; }
.note { margin: 8px 0 0; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px;
  background: var(--code); padding: 1px 4px; border-radius: 4px; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { border-bottom: 1px solid var(--line); padding: 6px 8px; text-align: left;
  vertical-align: top; }
th { font-weight: 600; white-space: nowrap; }
td .num { font-variant-numeric: tabular-nums; font-weight: 600; }
dl.terms { display: grid; grid-template-columns: max-content 1fr; gap: 4px 16px; margin: 0; }
dl.terms dt { font-weight: 600; }
dl.terms dd { margin: 0; }
.notice { background: var(--notice); color: var(--notice-text); padding: 8px 12px;
  border-radius: 6px; }
.legend { display: flex; flex-wrap: wrap; gap: 6px 16px; margin: 8px 0; font-size: 13px; }
.key { display: inline-flex; align-items: center; gap: 6px; }
.swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
.swatch.ref { height: 3px; background: var(--ref); border-radius: 0; }
.charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
figure { margin: 0; max-width: 640px; }
table.data td, table.data th { white-space: nowrap; }
figcaption { font-weight: 600; margin-bottom: 4px; }
svg { width: 100%; height: auto; display: block; }
svg .grid { stroke: var(--line); stroke-width: 1; }
svg .axis { fill: var(--muted); font-size: 11px; }
svg .whisker { stroke: var(--whisker); stroke-width: 1.5; }
svg .reference { stroke: var(--ref); stroke-width: 3; }
svg .mark:hover .bar { opacity: 0.8; }
.lv-none { fill: var(--lv-none); background: var(--lv-none); }
.lv-cost { fill: var(--lv-cost); background: var(--lv-cost); }
.lv-1 { fill: var(--lv-1); background: var(--lv-1); }
.lv-2 { fill: var(--lv-2); background: var(--lv-2); }
.lv-3 { fill: var(--lv-3); background: var(--lv-3); }
ul.compact { margin: 0; padding-left: 18px; }
table.facts th { width: 16em; white-space: normal; }
table.facts code { word-break: break-all; }
"""


def render_html(summary: Mapping[str, Any], provenance: Mapping[str, Any]) -> str:
    """要約と来歴から 1 枚の HTML を作る（外部の読み込みなし。D31 §4.2、受入テスト DC-12）。"""
    body = "".join(
        (
            _intro(summary, provenance),
            _scenario_table(summary),
            _chart(summary),
            _breakdown_table(summary),
            _declines(summary, provenance),
            _guide(summary),
            _footnotes(summary, provenance),
        )
    )
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>見分ける力の検査</title>
<style>{_STYLE}</style>
</head>
<body>
<main>{body}</main>
</body>
</html>
"""
