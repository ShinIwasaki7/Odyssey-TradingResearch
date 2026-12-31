r"""封印の幅の取り込みの画面のログから、決まった形の行だけを出すツール（D50 第5.5節の v0.22 の
注記）。

封印の期間（2024 年以降）の幅の取り込み（``odyssey-fx spread accept-sealed``）の画面の文は、全部を
実行のフォルダのファイルに受ける。Claude はそのファイルを開かず、このツールの出力だけを見る（確認
ページ 3 回目の 1 = A）。取り込みのツールの守りに漏れがあって値の入った文が出ても、Claude の目に
入らないようにするため。

- **出す物**: 下の ``SHAPES`` と ``FIXED_REASONS`` に**行の全体**が合う行と、最後の 1 行
  「合わない行: あり／なし」だけ。合わない行の中身・数・場所は出さない。
- **迷ったら隠す**: 止まった理由は、コードに書いてある決まった文だけを通す。エラーの文・パス・
  ファイルの中身を差し込む理由は合わない行に数える。読めない文字・空の行・余分な空白も合わない。
- 封印を読む前に止まったかは、決まった形の見出しの行（「始めなかった」）と、閲覧の記録に開始の行が
  増えたかで分かる。合わない行があるときの動きは、D50 第5.5節の v0.22 の注記。
- **終了コード**: 合わない行が無ければ 0、あれば 1、ファイルが読めなければ 2。

取り込みのツールの文を直したら、ここの一覧も直す（``tests/unit/test_sealed_run_lines.py`` が
落ちる）。

実行（worktree のルートディレクトリで）::

    uv run --frozen --no-sync python -m tools.survey.sealed_run_lines \
        --log <実行のフォルダ>/screen.txt
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

__all__ = ["FIXED_REASONS", "SHAPES", "conforms", "main", "split_lines"]

_ID: Final = "[0-9a-f]{64}"
_ACCESS: Final = "[0-9a-f]{32}"
_TIME: Final = "[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
_PAIR: Final = "(?:AUDJPY|AUDUSD|EURJPY|EURUSD|GBPJPY|GBPUSD|USDCHF|USDJPY)"
#: 例外の型の名前（英字と下線だけ。数字を含む名前は隠す）。
_TYPE: Final = "[A-Za-z_]{1,64}"
_REFUSAL: Final = (
    "(?:NO_DEFINITION|DEFINITION_MISMATCH|OUTSIDE_DEFINITION|QUARANTINED|RECORD_FAILED)"
)
_REASON: Final = "  理由: "

#: 行の形（行の全体が合うこと）。値・日数・行の数が入る欄は無い。
SHAPES: Final[tuple[str, ...]] = (
    # 後継の版ができたとき。出してよい物は D50 第6.3.1節の B4・P15。
    f"後継の版を作った（確定・未承認）: {_ID}",
    f"  元の版: {_ID}",
    f"  研究の期間の部分のダイジェスト（元の版と同じ）: {_ID}",
    f"  品質確認の閲覧の識別子: {_ACCESS}（終了の行は「完了」）",
    f"  封印の部分: ファイル [0-9]{{1,6}}、期間 {_TIME} 〜 {_TIME}",
    "  取り込んだ最後の週で終わるときの日数の合否（最終検証の分だけ）:",
    f"    {_PAIR}: (?:足りる|足りない)",
    f"  終わりの週ごとの合否: {_ID}/manifest\\.json の sufficiency",
    "  承認: odyssey-fx spread approve-sealed --successor-root <仮の置き場>"
    f" --id {_ID} --by <名前>",
    # 止まったときの見出し。
    "封印の部分の取り込みの結果を出さなかった（後継の版は書いていない）",
    "封印の部分の取り込みを止めた（後継の版は書いていない）",
    "封印の部分の取り込みを始めなかった（封印を読んでいない・後継の版は書いていない）",
    "封印の部分の取り込みが、想定していない形で止まった（後継の版は使わない）",
    f"  種類: {_TYPE}",
    # 止まった理由のうち、型の名前・処理の名前・識別子だけが変わる物。
    f"{_REASON}{_REFUSAL}",
    f"{_REASON}{_TYPE} while (?:building the sealed spread series|writing the successor version);"
    " the message is withheld because it may carry values, dates or counts of the sealed period"
    r" \(D50 §6\.3\.1 B4\)",
    f"{_REASON}後継の版の置き場を作れない（{_TYPE}）。親のフォルダは先に作る",
    f"{_REASON}the spread table version {_ID} already exists",
    f"{_REASON}the file (?:table\\.csv|correction\\.json) of the table version"
    f" (?:differs from its record|cannot be read \\({_TYPE}\\))",
)

#: 止まった理由のうち、コードに書いてある決まった文（差し込む物が無い）。一字も違わない物だけ。
FIXED_REASONS: Final = frozenset(
    {
        # 封印を読む前の断り（app/spread_sealed.py の SpreadSealedRefused）。
        "--base は表の版の識別子（16 進 64 文字）で渡すこと",
        "後継の版の置き場が、版管理のフォルダの中にある。作業フォルダの外の新しいフォルダにする",
        "後継の版の置き場がもうある。走りごとに、まだ無いフォルダを渡す（何も書いていない）",
        "設定と閲覧の記録のフォルダが、走らせたコードの作業フォルダと違う。コードと設定のコミットが"
        "そろうように、同じ作業フォルダで走らせる",
        "走らせたコードのコミットが読めない。後継の版の記録に残せないので、読む前に止めた",
        "元の表の版に封印の部分がもうある。後継の版は、研究期間だけの表の版から作り直す",
        "元の表の版が 8 通貨をちょうど持っていない",
        "元の表の版を作った道具か共通のコードが、数え方を比べ済みの組と違う（記録が無いときも"
        "含む）。封印の期間の数え方が研究期間と同じと言えないので止めた（D50 第6.3.1節の B3）",
        "元の表の版に、期間を年ごとに分けた通貨がある。封印の期間の年は研究期間の表の分け方では"
        "表せないので止めた（人間に問う）",
        "元の表の版の補正の形が、決定（倍率・全体で 1 つ・tick のある通貨は自分の通貨で"
        "測る）と違う",
        "元の表の版に、tick のある通貨の記録が無い",
        "補正の値のファイルの形が違うか、使う通貨の値が無い（値は出さない）",
        "窓の設定の取得の開始時点が空。封印の区分の境界が決まらないので読まない",
        "窓の設定の通貨が 8 通貨でない",
        # 取り込みの規則と保存先の止まり（SealedSpreadStop）。
        "a partition without a trading week cannot be ingested",
        "no approved sealed 1-minute partition of the standard set exists",
        "a trading week without an approved partition lies inside the period to ingest; nothing was"
        " read or built (D50 実装 PR 7 の 2 回目の軽い d)",
        "the same trading week has different digests in two approved snapshots; nothing was read or"
        " built (D09 §9.10.3 の 5)",
        "the trading-day boundary of the calendar is not 17:00 New York",
        "the sealed part supports the undivided period only",
        "a correction ratio is not positive",
        "a sealed partition does not match the digest of its snapshot manifest",
        "a record or an open session lies between Friday 17:00 and Sunday 17:00 New York, outside"
        " every kind of trading day (D50 §4.2)",
        "a sealed partition holds a bar outside its trading week",
        "the manifest of the table version lacks a file record",
        "a file record of the table version is malformed",
        "a file lies outside the version directory",
    }
)

_PATTERN: Final = re.compile("|".join(f"(?:{shape})" for shape in SHAPES))


def conforms(line: str) -> bool:
    """行の全体が、決まった形のどれかに合うか。"""
    if _PATTERN.fullmatch(line) is not None:
        return True
    return line.startswith(_REASON) and line.removeprefix(_REASON) in FIXED_REASONS


def split_lines(data: bytes) -> tuple[list[str], bool]:
    """決まった形の行の並びと、合わない行があったか。改行は LF だけで区切る。"""
    pieces = data.split(b"\n")
    if pieces[-1] == b"":  # 最後の改行の後ろ
        pieces.pop()
    kept: list[str] = []
    for piece in pieces:
        try:
            line = piece.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if conforms(line):
            kept.append(line)
    return kept, len(kept) != len(pieces)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("--log", type=Path, required=True, help="画面の文を受けたファイル")
    args = parser.parse_args(argv)
    try:
        kept, others = split_lines(args.log.read_bytes())
    except OSError as error:
        print(f"画面のログが読めない（{type(error).__name__}）", flush=True)
        return 2
    for line in kept:
        print(line)
    print(f"合わない行: {'あり' if others else 'なし'}", flush=True)
    return 1 if others else 0


if __name__ == "__main__":
    sys.exit(main())
