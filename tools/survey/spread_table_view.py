"""研究期間の幅の表を、人間が手元のブラウザで見る HTML 1 枚にするだけのツール（D50 第5.5節）。

表の値を見るのは人間だけ（決定 P9）。人間が表を承認する前に、折れ線と一覧で値を確かめるために使う
（表の承認の前の確認ページの答え: 1 回目の 1 = A・2 回目の 2 = A・3 回目の 2 = B。原文は D50 付録
AG〜AI）。
**本物の表に対して実行するのは、人間の別の go の後だけ**。

- **読む物**: 命令で名指しした識別子の表の版 1 つ（``manifest.json``・``table.csv``・
  ``correction.json``）。承認の前でも後でも読める。表を読むコードと補正の値を読むコードは、前から
  ある物をそのまま呼ぶ（run が読む口と、封印の取り込みの口）。
- **描く前の照らし**: 名指しの識別子と記録、記録の識別の材料から計算し直した識別子、2 つの値の
  ファイルの SHA-256 と記録、3 つのファイルの SHA-256 と命令で渡した実行のログのハッシュ。どれかが
  違えば、値を解釈せずに止まる。承認の欄を埋めると記録のハッシュが変わるので、承認の後の版では
  承認済みの記録のハッシュを渡す。封印の部分（2024 年以降）を足した後継の版は、値のファイルを
  開く前に止める。
- **HTML の中身**: 通貨ごとに、時刻の順の折れ線・値の一覧（材料になった日数の 3 列つき）・補正の値。
  今の固定の幅は出さない。外の物は何も読み込まない（スクリプトも無い）。
- **値は HTML の外に出さない**: 標準出力に出すのは、ツールのコミット・識別子・ハッシュ・件数・HTML
  の場所・合否だけ。例外の文は値を含みうるので出さず、型の名前だけを出す。
- **書く場所**: ``--out-dir`` の下の新しいファイル 1 つ。git の worktree の中と、表の保存先の中には
  書かない。同じ名前があれば止まる。表と記録は変えない。
- **終了コード**: HTML を書けたら 0、止まったら 1、引数の誤りは 2。

実行（worktree のルートディレクトリで。人間の go の後だけ）::

    uv run --frozen python -m tools.survey.spread_table_view \
        --tables-root <表の保存先> --version <表の版の識別子> --out-dir <worktree の外のフォルダ> \
        --manifest-sha256 <ログにあるハッシュ> --table-sha256 <ログにあるハッシュ> \
        --correction-sha256 <ログにあるハッシュ>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from fractions import Fraction
from html import escape
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.app import spread_sealed
from odyssey_fx.marketdata.adapters import spread_table_store as store
from odyssey_fx.marketdata.domain import spread_table as sp
from tools.survey import spread_table as st

__all__ = ["ViewRefused", "VerifiedTable", "load_verified", "main", "render"]

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MANIFEST: Final = "manifest.json"
#: 実行のログのハッシュと照らす 3 つのファイル。
_FILES: Final = (_MANIFEST, sp.TABLE_FILE, st.CORRECTION_FILE)

#: 図の寸法（SVG の座標）。1 マスは横 ``_STEP``。
_STEP: Final = 2.6
_LEFT: Final = 78.0
_RIGHT: Final = 14.0
_TOP: Final = 26.0
_PLOT_HEIGHT: Final = 190.0
_BOTTOM: Final = 24.0


class ViewRefused(Exception):
    """HTML を作らずに止める理由。文に値を書かない（決定 P9）。"""


@dataclass(frozen=True, slots=True)
class VerifiedTable:
    """名指しの識別子と、2 つの値のファイルのハッシュを照らし終えた表の版。"""

    table: sp.SpreadTable
    #: 通貨ごとの補正の倍率（スプレッドの列に掛けた値）と、自分の通貨の tick で測ったか。
    ratios: Mapping[str, Fraction]
    own: frozenset[str]
    #: ファイルの名前 → SHA-256。
    hashes: Mapping[str, str]
    approved: bool

    def __post_init__(self) -> None:
        # 渡された写像の写しを、読み取り専用にして持つ（照らした後に中身を書き換えられない）。
        object.__setattr__(self, "ratios", MappingProxyType(dict(self.ratios)))
        object.__setattr__(self, "hashes", MappingProxyType(dict(self.hashes)))

    @property
    def rows(self) -> int:
        return len(self.table.cells)


# --- 照らして読む -----------------------------------------------------------------------------


def load_verified(tables_root: Path, version: str, expected: Mapping[str, str]) -> VerifiedTable:
    """名指しの表の版を、記録と実行のログに照らしてから読む。合わなければ ``ViewRefused``。

    ``expected`` は、実行のログにあるハッシュ（ファイルの名前 → SHA-256。``_FILES`` の 3 つ）。
    """
    if not _HEX64.fullmatch(version):
        raise ViewRefused("表の版の識別子は、小文字の 16 進 64 文字で渡す")
    for name in _FILES:
        if not _HEX64.fullmatch(expected[name]):
            raise ViewRefused(
                f"{name} のハッシュ（実行のログの値）は、小文字の 16 進 64 文字で渡す"
            )
    directory = tables_root / version
    try:
        manifest_bytes = (directory / _MANIFEST).read_bytes()
    except OSError as error:
        raise ViewRefused(f"表の版の記録が読めない（{type(error).__name__}）") from None
    hashes = {_MANIFEST: hashlib.sha256(manifest_bytes).hexdigest()}
    _require_expected(_MANIFEST, hashes, expected)
    try:
        manifest = json.loads(manifest_bytes)
        identity = manifest["identity"]
        same = manifest["id"] == version and sp.version_id(identity) == version
        sealed = identity["sealed_part"]
        ref = sp.SpreadTableRef(
            version_id=version, research_part_digest=manifest["research_part_digest"]
        )
    except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
        raise ViewRefused(f"表の版の記録が読めない（{type(error).__name__}）") from None
    if not same:
        raise ViewRefused("表の版の記録が、名指しの識別子と合わない")
    # 封印の部分つきの後継の版は、ここで見る物ではない。値のファイルを開く前に止める。
    if sealed != {"status": sp.SEALED_NOT_INGESTED} or (directory / "sealed").exists():
        raise ViewRefused("研究期間だけの表の版ではない（封印の部分がある）ので、開く前に止めた")
    # 値を解釈する前に、2 つのファイルをバイト列のまま照らす。
    recorded: dict[str, bytes] = {}
    for key, name in (("table", sp.TABLE_FILE), ("correction", st.CORRECTION_FILE)):
        record = manifest.get(key)
        if not isinstance(record, dict) or record.get("file") != name:
            raise ViewRefused(f"表の版の記録に {name} の欄が無い")
        try:
            recorded[name] = store.read_recorded_file(directory, record)
        except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
            raise ViewRefused(
                f"{name} が読めないか、ハッシュが記録と違う（{type(error).__name__}）"
            ) from None
        hashes[name] = hashlib.sha256(recorded[name]).hexdigest()
        _require_expected(name, hashes, expected)
    try:
        # run が読む口と同じ検査。承認の欄が空の版だけは、欄を求めない（人間が見るのは承認の前）。
        # 欄に何か入っていれば、run と同じ形の検査を通す（崩れた欄を「承認済み」と出さない）。
        approved = manifest.get("approval") is not None
        table = store._load(directory, ref, require_approval=approved)
    except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
        raise ViewRefused(
            f"表を読むコードが、記録か {sp.TABLE_FILE} を断った（{type(error).__name__}）"
        ) from None
    if set(table.symbols) != set(st.PAIRS):
        raise ViewRefused("表の版が、決めた 8 通貨をちょうど持っていない")
    try:
        ratios = spread_sealed._ratios(table, identity, recorded[st.CORRECTION_FILE])
        own = frozenset(identity["inputs"]["tick_files"]) & set(table.symbols)
    except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
        raise ViewRefused(
            f"補正の値を読むコードが {st.CORRECTION_FILE} を断った（{type(error).__name__}）"
        ) from None
    return VerifiedTable(table, ratios, own, hashes, approved)


def _require_expected(name: str, hashes: Mapping[str, str], expected: Mapping[str, str]) -> None:
    if hashes[name] != expected[name]:
        raise ViewRefused(f"{name} のハッシュが、渡した実行のログのハッシュと違う")


# --- 描く -------------------------------------------------------------------------------------

_STYLE: Final = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--sub:#666;--grid:#e7e7e7;
--axis:#c2c2c2;--series:#257de0}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;
--ink:#efefef;--sub:#9c9c9c;--grid:#303030;--axis:#474747;--series:#338ced}}
body{margin:0;background:var(--page);color:var(--ink);
font:15px/1.7 system-ui,"Hiragino Sans",sans-serif}
main{max-width:1400px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:24px}h2{font-size:20px;margin:0 0 4px}h3{font-size:15px;margin:16px 0 4px}
section{background:var(--surface);border:1px solid var(--grid);border-radius:8px;
padding:16px;margin:20px 0}
.sub{color:var(--sub);font-size:13px;margin:2px 0}code{word-break:break-all}
.scroll{overflow-x:auto}svg{display:block;width:100%;min-width:900px;height:auto}
svg text{fill:var(--sub);font-size:11px}svg .kind{fill:var(--ink);font-size:12px}
.grid{stroke:var(--grid);stroke-width:1}.day{stroke:var(--axis);stroke-width:1}
.line{fill:none;stroke:var(--series);stroke-width:1.6;stroke-linejoin:round}
.dot{fill:var(--series)}.hit{fill:transparent}.hit:hover{fill:var(--series);fill-opacity:.35}
table{border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:2px 14px;border-bottom:1px solid var(--grid);text-align:right;font-size:13px}
th{color:var(--sub);font-weight:600}summary{cursor:pointer;padding:4px 0}
"""


def _axis(top: Decimal) -> tuple[Decimal, list[Decimal]]:
    """0 から始まる縦軸の上の端と目盛り（1・2・5 × 10 のべき。目盛りは 0 を入れて 7 個まで）。"""
    if top <= 0:
        return Decimal(1), [Decimal(0), Decimal(1)]
    unit = Decimal(1).scaleb(top.adjusted() - 1)
    step = next(unit * n for n in (2, 5, 10, 20) if unit * n * 6 >= top)
    count = int((top / step).to_integral_value(rounding=ROUND_CEILING))
    return step * count, [step * i for i in range(count + 1)]


def _clock(slot: int) -> str:
    return f"{st._slot_clock(slot)}〜{st._slot_clock((slot + 1) % sp.SLOTS_PER_DAY)}"


def _days(cell: sp.SpreadCell) -> str:
    return f"tick だけ {cell.tick_days} 日・列だけ {cell.column_days} 日・両方 {cell.both_days} 日"


def _chart(table: sp.SpreadTable, symbol: str, period: str, top: Decimal) -> str:
    """1 通貨・1 期間の折れ線。横は取引日の種類の順（種類の中はニューヨーク 17 時から）。"""
    kinds = sp.KIND_SETS[table.partitions[symbol].kind_set]
    limit, ticks = _axis(top)
    base = _TOP + _PLOT_HEIGHT
    right = _LEFT + _STEP * sp.SLOTS_PER_DAY * len(kinds)

    def y_of(value: Decimal) -> float:
        return base - _PLOT_HEIGHT * float(value / limit)

    out = [
        f'<div class="scroll"><svg viewBox="0 0 {right + _RIGHT:.1f} {base + _BOTTOM:.1f}" '
        f'role="img" aria-label="{escape(symbol)} の時刻の順の幅の折れ線">'
    ]
    for tick in ticks:
        y = y_of(tick)
        out.append(f'<line class="grid" x1="{_LEFT}" x2="{right:.1f}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(
            f'<text x="{_LEFT - 6}" y="{y + 4:.1f}" text-anchor="end">'
            f"{escape(sp.value_text(tick))}</text>"
        )
    runs: list[list[str]] = [[]]
    hits: list[str] = []
    for index, kind in enumerate(kinds):
        start = _LEFT + _STEP * sp.SLOTS_PER_DAY * index
        out.append(
            f'<line class="day" x1="{start:.1f}" x2="{start:.1f}" y1="{_TOP}" y2="{base}"/>'
            f'<text class="kind" x="{start + 4:.1f}" y="{_TOP - 10}">'
            f"{escape(st.KIND_NAMES[kind])}</text>"
        )
        for slot in range(0, sp.SLOTS_PER_DAY, 24):
            out.append(
                f'<text x="{start + _STEP * slot + 2:.1f}" y="{base + 15}">'
                f"{st._slot_clock(slot)}</text>"
            )
        for slot in range(sp.SLOTS_PER_DAY):
            cell = table.cell(symbol, period, kind, slot)
            if cell is None:  # 値の無いマスは、線を切って空ける（埋めない）。
                runs.append([])
                continue
            x = start + _STEP * slot
            runs[-1].append(f"{x + _STEP / 2:.1f},{y_of(cell.value):.1f}")
            hits.append(
                f'<rect class="hit" x="{x:.1f}" y="{_TOP}" width="{_STEP}" '
                f'height="{_PLOT_HEIGHT}"><title>{escape(st.KIND_NAMES[kind])} {_clock(slot)}\n'
                f"幅 {escape(sp.value_text(cell.value))}\n{_days(cell)}</title></rect>"
            )
    for run in runs:
        if len(run) == 1:
            x_text, y_text = run[0].split(",")
            out.append(f'<circle class="dot" cx="{x_text}" cy="{y_text}" r="2"/>')
        elif run:
            out.append(f'<polyline class="line" points="{" ".join(run)}"/>')
    return "".join([*out, *hits, "</svg></div>"])


def _listing(table: sp.SpreadTable, symbol: str, period: str) -> str:
    out: list[str] = []
    for kind in sp.KIND_SETS[table.partitions[symbol].kind_set]:
        lines: list[str] = []
        for slot in range(sp.SLOTS_PER_DAY):
            cell = table.cell(symbol, period, kind, slot)
            items = (
                ("値なし", "", "", "")
                if cell is None
                else (sp.value_text(cell.value), cell.tick_days, cell.column_days, cell.both_days)
            )
            body = "".join(f"<td>{escape(str(item))}</td>" for item in items)
            lines.append(f'<tr><th scope="row">{_clock(slot)}</th>{body}</tr>')
        out.append(
            f"<details><summary>値の一覧: {escape(st.KIND_NAMES[kind])}</summary><table><thead><tr>"
            "<th>時刻（ニューヨーク）</th><th>幅</th><th>tick だけの日</th>"
            "<th>1 分足の列だけの日</th><th>両方の日</th></tr></thead>"
            f"<tbody>{''.join(lines)}</tbody></table></details>"
        )
    return "".join(out)


def _section(view: VerifiedTable, symbol: str) -> str:
    table = view.table
    cells = {key: cell for key, cell in table.cells.items() if key[0] == symbol}
    top = max(cell.value for cell in cells.values())
    periods = sorted({key[1] for key in cells})
    quote, pip = symbol[3:], "0.01" if symbol.endswith("JPY") else "0.0001"
    ratio = st._frac_to_decimal(view.ratios[symbol], Decimal("0.000001"))
    source = (
        "この通貨の tick で測った値"
        if symbol in view.own
        else "tick のある通貨をまとめて測った値（この通貨の tick は無い）"
    )
    parts = [
        f'<section id="{escape(symbol)}"><h2>{escape(symbol)}</h2>',
        f'<p class="sub">幅の単位は {escape(quote)} の価格（この通貨の 1 pip は {pip}）。'
        "縦の目盛りは 0 から始まり、通貨ごとに違う。</p>",
        f"<p>補正の値（1 分足のスプレッドの列に掛けた倍率）: <strong>{ratio}</strong>"
        f'<span class="sub">（小数 6 桁に丸めた値。{source}）</span></p>',
    ]
    for period in periods:
        name = "2017〜2023 年の全期間" if period == "all" else f"{period} 年"
        parts.append(f"<h3>{escape(name)}</h3>")
        parts.append(_chart(table, symbol, period, top))
        parts.append(_listing(table, symbol, period))
    return "".join([*parts, "</section>"])


def render(view: VerifiedTable) -> str:
    """照らし終えた表の版から、外の物を読み込まない HTML 1 枚を作る。"""
    version = view.table.ref.version_id
    hashes = "".join(
        f'<p class="sub">{escape(name)} の SHA-256: <code>{digest}</code></p>'
        for name, digest in sorted(view.hashes.items())
    )
    return (
        '<!DOCTYPE html>\n<html lang="ja"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>研究期間のスプレッドの幅の表 {version[:12]}</title><style>{_STYLE}</style></head>"
        "<body><main><h1>研究期間のスプレッドの幅の表</h1>"
        "<p>値を見るのは人間だけです。このファイルを公開したり、Claude に渡したりしないでください。"
        "</p>"
        f"<p>表の版の識別子: <code>{version}</code>（{'承認済み' if view.approved else '承認の前'}"
        f"・{len(view.table.symbols)} 通貨・{view.rows} 行）</p>"
        "<p>描く前に、識別子と 2 つの値のファイルのハッシュが記録と同じこと、"
        "3 つのファイルのハッシュが、命令で渡した実行のログと同じことを確かめました。</p>"
        f"{hashes}"
        '<p class="sub">図の横は、ニューヨーク時刻 17 時に始まる取引日を、週の初めから順に並べた'
        "もの。縦の線が日替わり。線の上に重ねると、その 15 分の値と材料の日数が出る。日数は、幅を"
        "平均した取引日の数で、材料が tick だけ・1 分足のスプレッドの列だけ・両方の 3 つに分けて"
        "ある。</p>"
        f"{''.join(_section(view, symbol) for symbol in view.table.symbols)}"
        "</main></body></html>\n"
    )


# --- 書く -------------------------------------------------------------------------------------


def _check_out_dir(out_dir: Path, tables_root: Path) -> Path:
    """git の worktree の中と、表の保存先の中を断る（まだ無いフォルダは、ある所まで上って見る）。"""
    resolved = out_dir.resolve()
    for folder in (resolved, *resolved.parents):
        if (folder / ".git").exists():
            raise ViewRefused(
                "HTML の出力先が git の worktree の中にある。worktree の外のフォルダにする"
            )
        if folder.exists() and tables_root.exists() and folder.samefile(tables_root):
            raise ViewRefused("HTML の出力先が表の保存先の中にある。別のフォルダにする")
    return resolved


def _write_new(path: Path, text: str) -> None:
    """本人だけが読める新しいファイルに書く。上書きせず、書きかけを残さない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ViewRefused(
            "同じ名前の HTML が既にある。上書きしない（別のフォルダに出す）"
        ) from None
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _run(args: argparse.Namespace, log: Callable[[str], None]) -> None:
    clue: Mapping[str, Any] = st.built_from(REPO_ROOT)
    log(f"ツールのコミット: {clue['git_commit']}")
    log(f"未コミットの直し: {'あり' if clue['uncommitted_changes'] else 'なし'}")
    out_dir = _check_out_dir(args.out_dir, args.tables_root)
    expected = {
        _MANIFEST: args.manifest_sha256,
        sp.TABLE_FILE: args.table_sha256,
        st.CORRECTION_FILE: args.correction_sha256,
    }
    view = load_verified(args.tables_root, args.version, expected)
    log(f"表の版の識別子: {args.version}（{'承認済み' if view.approved else '承認の前'}）")
    for name, digest in sorted(view.hashes.items()):
        log(f"{name} の SHA-256: {digest}")
    log(f"通貨の数: {len(view.table.symbols)}、行の数: {view.rows}")
    path = out_dir / f"spread_table_{args.version}.html"
    _write_new(path, render(view))
    log(f"HTML: {path}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("--tables-root", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    for name in ("--manifest-sha256", "--table-sha256", "--correction-sha256"):
        parser.add_argument(name, required=True, help="実行のログにあるハッシュ")
    args = parser.parse_args(argv)
    try:
        _run(args, lambda text: print(text, flush=True))
    except ViewRefused as refused:
        print(f"結果: 不合格（HTML を作らずに止まった: {refused}）", flush=True)
        return 1
    except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
        # 例外の文には値が入りうるので、型の名前だけを出す。
        print(f"結果: 不合格（HTML を作れなかった: {type(error).__name__}）", flush=True)
        return 1
    print("結果: 合格（ハッシュが記録とも実行のログとも同じ表から HTML を作った）", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
