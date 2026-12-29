"""規則の模式図を描くツール（D41 §4.3）。SVG を直接書き、依存を足さない。

台本（`tools.cards.figure_script` の形。検査に通ったもの）から、3 つの図（市場の状態・入る
合図・出口）を描く。**AI を呼ばない**。同じ台本からはいつも同じバイト列を書く。

- 架空のローソク足: 台本の要所の点（足の番号, 0〜100 の値）を直線でつなぎ、決まった揺れを
  足して作る。揺れの乱数の種は図ごとの台本の中身の SHA-256 から決める（同じ台本からは同じ絵。
  D41 §4.3）。要所の点のうち山（両隣より高い点）はその足の高値、谷はその足の安値にし、
  隣の要所の点までの足がそれを越えないように揃える（山と谷の記号が足の端に乗る）。
- 平均の線（`average`）は、この架空の値動きから計算する。実在の値は使わない。
- 色は役割で固定する（D41 §4.1。カードごとに変えない）: 山 = 赤、谷 = 緑、損切り = 赤の破線、
  利確 = 緑の破線、入る = 緑の ▲、出る = 灰の ▼、帯 = 黄の薄い塗り、番号の丸 = 紺。
- 出力（仮置き 24）: `figures_html` が 3 つの図と番号つきの説明の HTML の断片を返す（ファイルを
  書かない）。読み戻しのツール（実装 PR 4）が呼び、読み戻しのページに埋め込む。断片の見た目は
  `FIGURES_CSS`（画面の群の色の決まり `tools.viewer.style` の変数を使う）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.cards.figures check <台本> --card <カード>
    uv run python -m tools.cards.figures render <台本> --card <カード> --out <HTML>

- `check`: 機械の検査（Voyager Research Engine と同じ関数。既定はカードから SHA-256 を入れてから
  検査する（図の書き手・Voyager Research Engine の受け取りと同じ）。`--as-stored` は
  台本の値のまま比べる（読み戻しと同じ））。
  標準出力は合否と、落ちた項目の名前と理由だけ。
- `render`: 検査に通った台本から見本の HTML を書く（実装とテストで使う。架空のデータだけ）。
- 終了コード: 0 = 合格（`render` は書けた）、1 = 検査に落ちた、2 = 入力の誤り（ファイルが無い・
  読めない・`render` の出力先が既にある。既にあるファイルは上書きしない）。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from tools.cards.figure_script import (
    FIGURE_LABELS,
    VALUE_MAX,
    VALUE_MIN,
    CheckResult,
    Figure,
    Mark,
    Script,
    check,
)
from tools.viewer.names import timeframe_name
from tools.viewer.style import BASE_CSS, TOKENS_CSS

__all__ = [
    "ABSENT_LABEL",
    "FIGURES_CSS",
    "HEIGHT",
    "WIDTH",
    "figure_svg",
    "figures_html",
    "main",
    "sample_page",
    "synth_bars",
]

#: 役割の部品が無い図の枠の文字（研究の画面の戦略のページだけが出す。`figures_html` の
#: `absent_label`。D43 §5.4.1 の 6-2）。
ABSENT_LABEL: Final = "条件なし"

#: 図の大きさ（D41 §4.1「どの図も同じ高さ（見本 v2 で約 300 の目盛り）」）。
WIDTH: Final = 820
HEIGHT: Final = 300
#: 足を並べる幅（右の残りは横線などの名前を書く場所）。
_PLOT_W: Final = 700
_TOP: Final = 30
_BOTTOM: Final = 24
#: 揺れの大きさ（0〜100 の目盛りで）。
_NOISE: Final = 2.6
_WICK: Final = (0.4, 2.0)

#: 役割で固定する色（D41 §4.1。見本 v2 と同じ値）。
_C_UP: Final = "#2f6f4f"
_C_DOWN: Final = "#b0413e"
_C_PEAK: Final = "#b0413e"
_C_TROUGH: Final = "#2f6f4f"
_C_STOP: Final = "#b0413e"
_C_TARGET: Final = "#2f6f4f"
_C_ZONE: Final = "#e9c46a"
_C_LINE: Final = "#3d5a80"
_C_MARK: Final = "#1d3557"
_C_MUTED: Final = "#7a7f87"
_C_FRAME: Final = "#d6d9de"
_C_TEXT: Final = "#14181f"
_FONT: Final = "Hiragino Sans, Hiragino Kaku Gothic ProN, sans-serif"
_LEVEL_STYLES: Final = {"plain": _C_MUTED, "stop": _C_STOP, "target": _C_TARGET}
#: 描く順（下に敷く物から）。同じ種類の中は台本に書いた順。
_LAYERS: Final = (
    ("shade", "band"),
    ("candles",),
    ("average", "level", "line", "stairs", "span"),
    ("peak", "trough", "entry", "exit"),
    ("number",),
)

#: 読み戻しに埋め込む図の断片の見た目（`tools.viewer.style` の変数を使う）。
FIGURES_CSS: Final = """
.rule-figs { display: grid; gap: 28px; }
.rule-fig { margin: 0; }
.rule-fig figcaption { font-size: 17px; font-weight: 700; margin-bottom: 8px; }
.rule-fig figcaption .role { display: inline-block; font-size: 13px; font-weight: 700;
  color: var(--sub); border: 1px solid var(--rail); border-radius: 4px; padding: 1px 8px;
  margin-right: 10px; vertical-align: 2px; }
.rule-fig-body { display: grid; grid-template-columns: minmax(0, 3fr) minmax(16em, 2fr);
  gap: 18px; align-items: start; }
.rule-fig-svg svg { display: block; width: 100%; height: auto; background: #fff;
  border-radius: 4px; }
.rule-steps { list-style: none; margin: 0; padding: 0; counter-reset: step; }
.rule-steps li { counter-increment: step; position: relative; padding: 2px 0 10px 34px; }
.rule-steps li::before { content: counter(step); position: absolute; left: 0; top: 2px;
  width: 22px; height: 22px; border-radius: 50%; background: #1d3557; color: #fff;
  box-shadow: 0 0 0 1px var(--rail); font-size: 13px; font-weight: 700; text-align: center;
  line-height: 22px; }
.rule-fig.absent p { margin: 0; color: var(--sub); }
@media (max-width: 760px) { .rule-fig-body { grid-template-columns: 1fr; } }
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _f(value: float) -> str:
    """座標の数（小数 1 桁。同じ台本から同じバイト列）。"""
    text = f"{value:.1f}"
    return "0.0" if text == "-0.0" else text


# --- 架空のローソク足 ----------------------------------------------------------------------

Bar = tuple[float, float, float, float]


def _seed(figure: Figure) -> int:
    """図ごとの乱数の種（図の台本の中身の SHA-256。D41 §4.3）。"""
    body = {
        "key": figure.key,
        "timeframe": figure.timeframe,
        "path": [list(point) for point in figure.path],
        "marks": [{"kind": mark.kind, **dict(mark.fields)} for mark in figure.marks],
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode())
    return int.from_bytes(digest.digest()[:8], "big")


def _clamp(value: float) -> float:
    return min(max(value, float(VALUE_MIN)), float(VALUE_MAX))


def synth_bars(path: Sequence[tuple[int, float]], seed: int) -> list[Bar]:
    """要所の点から架空の足（始値, 高値, 安値, 終値）を作る。同じ入力から同じ足。"""
    rnd = random.Random(seed)  # noqa: S311 - 絵の揺れ。暗号の用途ではない
    closes: list[float] = []
    for (b0, v0), (b1, v1) in zip(path, path[1:], strict=False):
        for bar in range(b0, b1):
            t = (bar - b0) / (b1 - b0)
            near = min(bar - b0, b1 - bar)
            noise = 0.0 if near == 0 else rnd.uniform(-_NOISE, _NOISE) * min(1.0, near / 3)
            closes.append(v0 + (v1 - v0) * t + noise)
    closes.append(path[-1][1])
    bars: list[Bar] = []
    previous = closes[0]
    for close in closes:
        high = max(previous, close) + rnd.uniform(*_WICK)
        low = min(previous, close) - rnd.uniform(*_WICK)
        bars.append((previous, high, low, close))
        previous = close
    # 山は高値、谷は安値に揃え、隣の要所の点までの足がそれを越えないようにする。
    points = list(path)
    for index, (bar, value) in enumerate(points):
        neighbours = [points[j][1] for j in (index - 1, index + 1) if 0 <= j < len(points)]
        if all(value > other for other in neighbours):
            low_end = points[index - 1][0] if index > 0 else 0
            high_end = points[index + 1][0] if index + 1 < len(points) else len(bars) - 1
            for j in range(low_end, high_end + 1):
                o, h, lo, c = bars[j]
                cap = value if j == bar else value - 0.15
                o, c = min(o, cap), min(c, cap)
                bars[j] = (o, value if j == bar else min(h, cap), min(lo, o, c), c)
        elif all(value < other for other in neighbours):
            low_end = points[index - 1][0] if index > 0 else 0
            high_end = points[index + 1][0] if index + 1 < len(points) else len(bars) - 1
            for j in range(low_end, high_end + 1):
                o, h, lo, c = bars[j]
                floor = value if j == bar else value + 0.15
                o, c = max(o, floor), max(c, floor)
                bars[j] = (o, max(h, o, c), value if j == bar else max(lo, floor), c)
    return [(_clamp(o), _clamp(h), _clamp(lo), _clamp(c)) for o, h, lo, c in bars]


def _average(closes: Sequence[float], period: int, method: str) -> list[tuple[int, float]]:
    """架空の終値の平均の線。どちらも最初の足から描く（図の足が期間より少なくても線が出る）。

    EMA は最初の足の終値から始め、SMA は `period` 本が揃うまではある足だけの平均にする。
    """
    if method == "SMA":
        return [
            (index, sum(window) / len(window))
            for index in range(len(closes))
            for window in [closes[max(0, index + 1 - period) : index + 1]]
        ]
    k = 2 / (period + 1)
    out = [(0, closes[0])]
    for index, value in enumerate(closes[1:], start=1):
        out.append((index, out[-1][1] + k * (value - out[-1][1])))
    return out


# --- 図 1 つ ------------------------------------------------------------------------------


class _Panel:
    def __init__(self, bars: int, low: float, high: float) -> None:
        self.n = max(bars, 1)
        # 縦の目盛りは、図が使う値の範囲に余白を足して合わせる（幅 20 以上。台本の値は 0〜100）。
        middle, half = (low + high) / 2, max(high - low, 20.0) / 2 * 1.12
        self.low, self.high = middle - half, middle + half
        self.parts: list[str] = []
        #: 置いた名前の箱（左, 右, 上, 下）。重なる名前は下へずらす。
        self.boxes: list[tuple[float, float, float, float]] = []

    def x(self, bar: float) -> float:
        return 10 + (_PLOT_W - 20) * (bar + 0.5) / self.n

    def y(self, value: float) -> float:
        return _TOP + (self.high - value) / (self.high - self.low) * (HEIGHT - _TOP - _BOTTOM)

    def text(
        self, x: float, y: float, text: str, *, color: str = _C_TEXT, anchor: str = "start"
    ) -> None:
        # 文字の幅は大きめに見積もる（どの文字も全角の幅 12。W・M・× などの幅の広い文字でも
        # 図の外に出ない。半角の名前は少し余分に内側へ寄る）。
        width = 12.0 * len(text)
        left = x if anchor == "start" else x - width if anchor == "end" else x - width / 2
        # 図の左右の外に出るなら、文字の幅だけ内側へ寄せる（名前はいつも全部見える）。
        shift = max(2.0 - left, 0.0) + min(WIDTH - 2.0 - (left + width), 0.0)
        left, x = left + shift, x + shift
        y = self.label_y(left, width, y)
        self.boxes.append((left, left + width, y - 11, y + 2))
        # 白い縁取り（足や線の上でも読める）。
        self.parts.append(
            f"<text x='{_f(x)}' y='{_f(y)}' text-anchor='{anchor}' font-size='12' "
            f"fill='{color}' stroke='#fff' stroke-width='3' paint-order='stroke' "
            f"stroke-linejoin='round'>{_esc(text)}</text>"
        )

    def label_y(self, left: float, width: float, y: float) -> float:
        """名前の基準の高さ。前に置いた名前と重なれば 13 ずつ下へ、図の下に出るなら上へずらす
        （上限 8 回ずつ）。どちらでも空かなければ、元の高さを図の中に寄せる。"""
        for step in (13, -13):
            candidate = y
            for _ in range(8):
                if not 12 <= candidate <= HEIGHT - 3:
                    break
                if not self.overlaps((left, left + width, candidate - 11, candidate + 2)):
                    return candidate
                candidate += step
        return min(max(y, 12.0), HEIGHT - 3.0)

    def overlaps(self, box: tuple[float, float, float, float]) -> bool:
        return any(
            box[0] < other[1] and other[0] < box[1] and box[2] < other[3] and other[2] < box[3]
            for other in self.boxes
        )

    def frame(self, label: str) -> None:
        self.parts.append(
            f"<rect x='0.5' y='0.5' width='{_PLOT_W - 1}' height='{HEIGHT - 1}' fill='#fff' "
            f"stroke='{_C_FRAME}'/>"
        )
        self.text(8, 18, label, color=_C_MUTED)

    def candles(self, bars: Sequence[Bar]) -> None:
        width = (_PLOT_W - 20) / self.n * 0.6
        for index, (o, h, lo, c) in enumerate(bars):
            color = _C_UP if c >= o else _C_DOWN
            x = self.x(index)
            top, bottom = self.y(max(o, c)), self.y(min(o, c))
            self.parts.append(
                f"<line x1='{_f(x)}' x2='{_f(x)}' y1='{_f(self.y(h))}' y2='{_f(self.y(lo))}' "
                f"stroke='{color}' stroke-width='1'/>"
                f"<rect x='{_f(x - width / 2)}' y='{_f(top)}' width='{_f(width)}' "
                f"height='{_f(max(bottom - top, 1))}' fill='{color}'/>"
            )

    def shade(self, mark: Mark) -> None:
        allow = mark.get("tone") == "allow"
        color, opacity = (_C_UP, "0.10") if allow else (_C_MUTED, "0.16")
        x0, x1 = self.x(mark.get("start")) - 4, self.x(mark.get("end")) + 4
        self.parts.append(
            f"<rect x='{_f(x0)}' y='{_TOP - 6}' width='{_f(x1 - x0)}' "
            f"height='{HEIGHT - _TOP - _BOTTOM + 12}' fill='{color}' opacity='{opacity}'/>"
        )
        if mark.get("label"):
            self.text((x0 + x1) / 2, HEIGHT - 7, mark.get("label"), color=color, anchor="middle")

    def band(self, mark: Mark) -> None:
        x0, x1 = self.x(mark.get("start")), self.x(mark.get("end"))
        y0, y1 = self.y(mark.get("high")), self.y(mark.get("low"))
        self.parts.append(
            f"<rect x='{_f(x0)}' y='{_f(y0)}' width='{_f(x1 - x0)}' height='{_f(y1 - y0)}' "
            f"fill='{_C_ZONE}' opacity='0.28'/>"
        )
        if mark.get("label"):
            self.text(x0 + 4, y0 - 5, mark.get("label"))

    def level(self, mark: Mark) -> None:
        color = _LEVEL_STYLES[mark.get("style", "plain")]
        y = self.y(mark.get("value"))
        x0, x1 = self.x(mark.get("start")), self.x(mark.get("end"))
        self.parts.append(
            f"<line x1='{_f(x0)}' x2='{_f(x1)}' y1='{_f(y)}' y2='{_f(y)}' stroke='{color}' "
            f"stroke-width='1.5' stroke-dasharray='5 4'/>"
        )
        if mark.get("label"):
            if mark.get("label_side") == "left":
                self.text(x0 - 4, y + 4, mark.get("label"), color=color, anchor="end")
            else:
                self.text(x1 + 4, y + 4, mark.get("label"), color=color)

    def line(self, mark: Mark) -> None:
        (b0, v0), (b1, v1) = mark.get("from"), mark.get("to")
        x0, y0, x1, y1 = self.x(b0), self.y(v0), self.x(b1), self.y(v1)
        self.parts.append(
            f"<line x1='{_f(x0)}' y1='{_f(y0)}' x2='{_f(x1)}' y2='{_f(y1)}' stroke='{_C_LINE}' "
            f"stroke-width='1.5' stroke-dasharray='6 4'/>"
        )
        if mark.get("label"):
            self.text(
                (x0 + x1) / 2, (y0 + y1) / 2 - 8, mark.get("label"), color=_C_LINE, anchor="middle"
            )

    def stairs(self, mark: Mark) -> None:
        color = _LEVEL_STYLES.get(mark.get("style", "stop"), _C_STOP)
        points = [(int(b), float(v)) for b, v in mark.get("points")]
        d = [f"M{_f(self.x(points[0][0]))},{_f(self.y(points[0][1]))}"]
        d.extend(f"H{_f(self.x(b))}V{_f(self.y(v))}" for b, v in points[1:])
        self.parts.append(
            f"<path d='{''.join(d)}' fill='none' stroke='{color}' stroke-width='1.6'/>"
        )
        if mark.get("label"):
            b, v = points[-1]
            self.text(self.x(b) + 4, self.y(v) + 4, mark.get("label"), color=color)

    def average(self, mark: Mark, bars: Sequence[Bar]) -> None:
        series = _average([bar[3] for bar in bars], int(mark.get("period")), mark.get("method"))
        if not series:
            return
        points = " ".join(f"{_f(self.x(b))},{_f(self.y(v))}" for b, v in series)
        self.parts.append(
            f"<polyline points='{points}' fill='none' stroke='{_C_LINE}' stroke-width='1.8'/>"
        )
        label = mark.get("label") or f"{mark.get('method')}{mark.get('period')}"
        b, v = series[-1]
        self.text(self.x(b) + 4, self.y(v) + 4, label, color=_C_LINE)

    def span(self, mark: Mark) -> None:
        x = self.x(mark.get("at"))
        y0, y1 = self.y(mark.get("high")), self.y(mark.get("low"))
        self.parts.append(
            f"<path d='M{_f(x - 4)},{_f(y0)} H{_f(x)} V{_f(y1)} H{_f(x - 4)}' fill='none' "
            f"stroke='{_C_MARK}' stroke-width='1.3'/>"
        )
        self.text(x + 5, (y0 + y1) / 2 + 4, mark.get("label"), color=_C_MARK)

    def swing(self, mark: Mark, value: float) -> None:
        peak = mark.kind == "peak"
        color = _C_PEAK if peak else _C_TROUGH
        x, y = self.x(mark.get("at")), self.y(value)
        self.parts.append(
            f"<circle cx='{_f(x)}' cy='{_f(y)}' r='5.5' fill='#fff' stroke='{color}' "
            f"stroke-width='2.2'/>"
        )
        self.text(x, y - 12 if peak else y + 20, mark.get("label"), color=color, anchor="middle")

    def triangle(self, mark: Mark) -> None:
        short = mark.get("side") == "short"
        up = (mark.kind == "entry") != short
        color = _C_UP if mark.kind == "entry" else _C_MUTED
        x, y = self.x(mark.get("at")), self.y(mark.get("value"))
        if up:  # 点の下に ▲
            d = f"M{_f(x - 7)},{_f(y + 16)} L{_f(x + 7)},{_f(y + 16)} L{_f(x)},{_f(y + 4)} Z"
        else:  # 点の上に ▼
            d = f"M{_f(x - 7)},{_f(y - 16)} L{_f(x + 7)},{_f(y - 16)} L{_f(x)},{_f(y - 4)} Z"
        self.parts.append(f"<path d='{d}' fill='{color}'/>")

    def circle_y(self, x: float, y: float, side: int) -> float:
        """番号の丸の中心の高さ。点から `side` の向き（-1 = 上、1 = 下）に 26 離し、名前と重なれば
        12 ずつ遠ざける。図の中（上下 11 の余白）に収まらなければ反対の向きで同じことをし、
        それでも収まらなければ、最初の位置を図の中に寄せる（番号はいつも見える）。
        """
        for direction in (side, -side):
            cy = y + 26 * direction
            for _ in range(6):
                if not 11 <= cy <= HEIGHT - 11:
                    break
                if not self.overlaps((x - 10, x + 10, cy - 10, cy + 10)):
                    return cy
                cy += 12 * direction
        return min(max(y + 26 * side, 11.0), HEIGHT - 11.0)

    def number(self, mark: Mark) -> None:
        x, y = self.x(mark.get("at")), self.y(mark.get("value"))
        place = mark.get("place", "above")
        cy = y if place == "center" else self.circle_y(x, y, -1 if place == "above" else 1)
        self.boxes.append((x - 10, x + 10, cy - 10, cy + 10))
        if place != "center":
            self.parts.append(
                f"<line x1='{_f(x)}' y1='{_f(y)}' x2='{_f(x)}' y2='{_f(cy)}' stroke='{_C_MARK}' "
                f"stroke-width='1'/>"
            )
        self.parts.append(
            f"<circle cx='{_f(x)}' cy='{_f(cy)}' r='9' fill='{_C_MARK}'/>"
            f"<text x='{_f(x)}' y='{_f(cy + 4)}' text-anchor='middle' font-size='11' "
            f"font-weight='700' fill='#fff'>{_esc(mark.get('n'))}</text>"
        )


def _mark_values(mark: Mark) -> list[float]:
    """記号の値（縦の目盛りを合わせるのに使う）。"""
    values = [float(mark.fields[name]) for name in ("value", "low", "high") if name in mark.fields]
    points = [mark.fields[name] for name in ("from", "to") if name in mark.fields]
    points.extend(mark.fields.get("points", []))
    values.extend(float(value) for _, value in points)
    return values


def figure_svg(figure: Figure) -> str:
    """図 1 つの SVG（検査に通った台本の図。`absent` の図は描かない）。"""
    bars = synth_bars(figure.path, _seed(figure))
    values = [value for bar in bars for value in (bar[1], bar[2])]
    for mark in figure.marks:
        values.extend(_mark_values(mark))
    panel = _Panel(len(bars), min(values), max(values))
    panel.frame(timeframe_name(figure.timeframe))
    for layer in _LAYERS:
        if layer == ("candles",):
            panel.candles(bars)
            continue
        for mark in figure.marks:
            if mark.kind not in layer:
                continue
            if mark.kind in {"peak", "trough"}:
                value = figure.value_at(int(mark.get("at")))
                if value is not None:
                    panel.swing(mark, value)
            elif mark.kind in {"entry", "exit"}:
                panel.triangle(mark)
            elif mark.kind == "average":
                panel.average(mark, bars)
            else:
                getattr(panel, mark.kind)(mark)
    title = _esc(f"{FIGURE_LABELS[figure.key]}の図: {figure.title}")
    return (
        f"<svg viewBox='0 0 {WIDTH} {HEIGHT}' width='100%' role='img' aria-label='{title}' "
        f"font-family='{_FONT}' xmlns='http://www.w3.org/2000/svg'>{''.join(panel.parts)}</svg>"
    )


def figures_html(script: Script, *, absent_label: bool = False) -> str:
    """3 つの図と番号つきの説明の HTML の断片（読み戻しの `#figures` に埋め込む。仮置き 24）。

    `absent_label` が真なら、役割の部品が無い図の理由の 1 文の前に「条件なし」の枠の文字
    （`ABSENT_LABEL`）を HTML の文として置く（研究の画面の戦略のページだけ。D43 §5.4.1 の 6-2・
    v0.13）。詳しい説明のページは偽のまま（枠を出さない）。
    """
    parts: list[str] = ["<div class='rule-figs'>"]
    for figure in script.figures:
        role = f"<span class='role'>{_esc(FIGURE_LABELS[figure.key])}</span>"
        anchor = f"figure-{figure.key.replace('_', '-')}"
        if figure.absent is not None:
            label = f"<span class='absent-label'>{ABSENT_LABEL}</span>" if absent_label else ""
            parts.append(
                f"<figure class='rule-fig absent' id='{anchor}'><figcaption>{role}</figcaption>"
                f"<p>{label}{_esc(figure.absent)}</p></figure>"
            )
            continue
        steps = "".join(f"<li>{_esc(step.text)}</li>" for step in figure.steps)
        parts.append(
            f"<figure class='rule-fig' id='{anchor}'><figcaption>{role}{_esc(figure.title)}"
            f"</figcaption><div class='rule-fig-body'><div class='rule-fig-svg'>"
            f"{figure_svg(figure)}</div><ol class='rule-steps'>{steps}</ol></div></figure>"
        )
    parts.append("</div>")
    return "".join(parts)


def sample_page(script: Script) -> str:
    """見本の HTML（`render` の出力。架空のデータだけ。外部へ通信しない）。"""
    return (
        "<!DOCTYPE html><html lang='ja'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>規則の図（見本）: {_esc(script.card)}</title>"
        f"<style>{TOKENS_CSS}{BASE_CSS}"
        "main { max-width: 1280px; margin: 0 auto; padding: 24px; }"
        "h1 { font-size: 22px; margin: 0 0 4px; } .card { color: var(--sub); margin: 0 0 24px; }"
        f"{FIGURES_CSS}</style></head><body><main>"
        "<h1>規則の図（見本）</h1>"
        f"<p class='card'>カード {_esc(script.card)}。"
        "値動きはすべて架空（足の番号と 0〜100 の目盛り）</p>"
        f"{figures_html(script)}</main></body></html>\n"
    )


# --- コマンド ------------------------------------------------------------------------------


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _report(result: CheckResult) -> None:
    if result.ok:
        print("合格")
        return
    print(f"不合格（{len(result.failures)} 件）")
    for failure in result.failures:
        print(f"- {failure}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.cards.figures", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "render"):
        command = sub.add_parser(name)
        command.add_argument("script", type=Path, help="台本の YAML")
        command.add_argument("--card", type=Path, required=True, help="カードの YAML")
        if name == "check":
            command.add_argument(
                "--as-stored",
                action="store_true",
                help="台本の card_sha256 をそのまま比べる（読み戻しと同じ）",
            )
        else:
            command.add_argument("--out", type=Path, required=True, help="見本の HTML の保存先")
    args = parser.parse_args(argv)
    script_raw, card_raw = _read(args.script), _read(args.card)
    if script_raw is None or card_raw is None:
        missing = args.script if script_raw is None else args.card
        print(f"読めない: {missing}", file=sys.stderr)
        return 2
    fill = not (args.command == "check" and args.as_stored)
    result = check(script_raw, card_raw, fill_sha=fill)
    if args.command == "check":
        _report(result)
        return 0 if result.ok else 1
    if not result.ok or result.script is None:
        _report(result)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    try:  # 既にあるファイルは上書きしない（入力のカードや台本を指したときも消さない）
        with args.out.open("x", encoding="utf-8") as handle:
            handle.write(sample_page(result.script))
    except FileExistsError:
        print(f"既にある（上書きしない）: {args.out}", file=sys.stderr)
        return 2
    print(args.out)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
