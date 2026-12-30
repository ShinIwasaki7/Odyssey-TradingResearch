"""封印の取り込みの画面のログを照らすツールのテスト（D50 v0.22）。文はすべて人工。

取り込みのツールが本当に出す行が全部合うことは、`tests/unit/app/test_spread_sealed.py` が見る。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from odyssey_fx.app import spread_sealed
from odyssey_fx.evaluation.domain.quality_permit import QualityPermitRefusal
from odyssey_fx.marketdata.adapters import spread_table_store
from odyssey_fx.marketdata.application import spread_sealed_intake
from tests.fixtures.spread_sealed import SYMBOLS
from tools.survey import sealed_run_lines as tool

STOPS = ("SpreadSealedRefused", "SealedSpreadStop")
MARKER = "7654321"  # 目印の値（作り話）


def _raised_literals() -> set[str]:
    """取り込みのコードが上げる 2 つの例外の、差し込む物が無い文。"""
    found: set[str] = set()
    for module in (spread_sealed, spread_sealed_intake, spread_table_store):
        assert module.__file__ is not None
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        for function in functions:
            # 承認のコマンドだけが使う検査の文は、取り込みの画面に出ない。
            if function.name in ("approve_successor", "_require_series_files"):
                continue
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Call)
                    and ast.unparse(node.func) in STOPS
                    and isinstance(node.args[0], ast.Constant)
                ):
                    found.add(str(node.args[0].value))
    return found


def test_the_list_of_fixed_reasons_is_the_list_in_the_code() -> None:
    assert _raised_literals() == tool.FIXED_REASONS


@pytest.mark.parametrize("kind", QualityPermitRefusal)
def test_every_refusal_kind_of_the_gate_conforms(kind: QualityPermitRefusal) -> None:
    assert tool.conforms(f"  理由: {kind.value}")


def test_every_pair_conforms() -> None:
    assert all(tool.conforms(f"    {symbol}: 足りない") for symbol in SYMBOLS)


@pytest.mark.parametrize(
    "line",
    [
        "",
        " ",
        MARKER,
        f"    USDJPY: {MARKER}",
        f"    USDJPY: 足りる {MARKER}",
        "    XXXYYY: 足りる",
        f"  理由: {MARKER}",
        f"  理由: ValueError {MARKER}",
        f"  理由: the sealed part supports the undivided period only {MARKER}",
        f"  理由: 人工の設定のファイル {MARKER} が読めない（FileNotFoundError）",
        f"  種類: Error{MARKER}",
        f"  封印の部分: ファイル 48、期間 2024-01-07T22:00:00Z 〜 {MARKER}",
        "  封印の部分: ファイル ４８、期間 2024-01-07T22:00:00Z 〜 2024-01-14T22:00:00Z",
        f"  終わりの週ごとの合否: /人工/{MARKER}/manifest.json の sufficiency",
        "Traceback (most recent call last):",
        "封印の部分の取り込みを止めた（後継の版は書いていない）\r",
        "warning: 人工の知らせ",
    ],
)
def test_anything_else_is_hidden(line: str) -> None:
    assert not tool.conforms(line)
    kept, others = tool.split_lines((line + "\n").encode("utf-8"))
    assert (kept, others) == ([], True)


def test_the_command_prints_the_fixed_lines_and_one_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = "封印の部分の取り込みを止めた（後継の版は書いていない）"
    log = tmp_path / "screen.txt"
    log.write_text(f"{head}\n", encoding="utf-8")
    assert tool.main(["--log", str(log)]) == 0
    assert capsys.readouterr().out == f"{head}\n合わない行: なし\n"
    log.write_bytes(f"{MARKER} 2024-01-09\n{head}\n".encode() + b"\xff\xfe\n" + MARKER.encode())
    assert tool.main(["--log", str(log)]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (f"{head}\n合わない行: あり\n", "")


def test_an_unreadable_log_shows_no_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert tool.main(["--log", str(tmp_path / MARKER)]) == 2
    captured = capsys.readouterr()
    assert "FileNotFoundError" in captured.out
    assert MARKER not in captured.out + captured.err
