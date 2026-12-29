"""コマンドの入口の表面の固定値（D35 §4.3 の PR 1-3 の 1・2・2b。付録 A の TEST-03・APP-5・
SWAP-1）。

リファクタリング（段階 2・3）の前後で、
利用者・Voyager Research Engine・運用手順が読むコマンドの表面が変わらない
ことを、固定の期待値との突合で確かめる。**今の振る舞いをそのまま固定する**（おかしく見える値も直さ
ない。例: 同じ名前 `EXIT_REFUSED` が CLI では 5、最終検証と候補の固定では 7）。

固定するもの:

1. `build_parser()` を辿った全コマンド（入口・中間のまとまり・葉）の引数の定義（名前・既定値・必須・
   選択肢・help 文・型・個数・動作・排他の組・`set_defaults` の値）。期待値は
   `expected/surface.json`。
2. 全コマンドの `--help` の出力。期待値は `expected/help.txt`（コマンドごとに見出しの行で区切る）。
3. 終了コードの表（`cli/main.py` の `_EXIT_*`、`final_validation.py` と `candidate_fixation.py` の
   `EXIT_*` の名前と値）。期待値はテストの中の定数。
4. `swap accept-sealed` の標準出力の文と終了コード（人工の入力で 1 件。D35 §4.3 の 2b）。期待値は
   テストの中の定数。

決定的にするための扱い（テストが置き換える・固定する値の一覧）:

- help の折り返しの幅: 環境変数 `COLUMNS` を 80 に固定する（argparse は端末の幅を
  `shutil.get_terminal_size` で読む）。Python の版は `pyproject.toml` の `requires-python`
  （3.12 だけ）と CI の 3.12.13 で決まる。
- 既定値の `Path` は `Path('<POSIX の表記>')` の文字列で書く（OS ごとのクラス名に依らない）。
- `swap accept-sealed` の出力: 現在時刻と乱数の識別子は既存の補助（`fixed_now`・`fixed_ids`）で
  固定する。一時ディレクトリの絶対パスは `<repo-root>` に、値の版の識別子 2 つと研究の期間の部分の
  ダイジェストは作業場から別に読んだ値で `<successor>`・`<base>`・`<research-digest>` に置き換える
  （人工の作業場の設定ファイルの中身に依らない比較にするため。値が正しいことは置き換えの前に確かめる）。
"""

from __future__ import annotations

import argparse
import functools
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app import candidate_fixation, final_validation, swap_sealed
from odyssey_fx.app.cli import main as cli
from tests.fixtures.swap_sealed import FETCH_DATE, fixed_ids, fixed_now, sealed_repo

GOLDEN_DIR = Path(__file__).parent / "expected"

#: help の折り返しの幅（環境変数 `COLUMNS`）。
HELP_COLUMNS = "80"

#: 葉のコマンドの数（着手時の main c93dbb6 で `build_parser()` を辿って数えた。D35 §4.3 の 1）。
#: D46 の実装 PR 2 で `experiment screen`（事前スクリーニング）を足して 22、D50 の実装 PR 7 で
#: `spread accept-sealed` と `spread approve-sealed`（幅の表の封印の部分の取り込みと承認）を
#: 足して 24、D50 で `gate judge-no-violation`（「違反でない」の行）を足して 25。
LEAF_COMMANDS = 25

#: スワップの値の版の保存先の引数を持つ葉のコマンド（D35 §4.3 の 1。SWAP-1）。
SWAP_TABLES_COMMANDS = (
    ("run",),
    ("experiment", "run"),
    ("experiment", "screen"),
    ("experiment", "review"),
    ("experiment", "reproduce"),
)

#: 終了コードの表（名前 → 値）。同じ名前で値が違うもの（`EXIT_REFUSED` の 5 と 7）もそのまま。
CLI_EXIT_CODES = {
    "_EXIT_OK": 0,
    "_EXIT_FAILED": 1,
    "_EXIT_READ_ERROR": 2,
    "_EXIT_REJECTED_BY_POLICY": 3,
    "_EXIT_FAILED_POST_RUN_CHECK": 4,
    "_EXIT_REFUSED": 5,
    "_EXIT_NOT_REPRODUCED": 6,
    "_EXIT_REVIEW_DO_NOT_PROCEED": 7,
    "_EXIT_REVIEW_DEFERRED": 8,
    "_EXIT_EXECUTION_LOCKED": 10,
}
FINAL_VALIDATION_EXIT_CODES = {
    "EXIT_OK": 0,
    "EXIT_FAILED": 1,
    "EXIT_READ_ERROR": 2,
    "EXIT_REFUSED": 7,
    "EXIT_GATE_REFUSED": 8,
    "EXIT_FAILED_AFTER_CONSUMPTION": 9,
}
CANDIDATE_FIXATION_EXIT_CODES = {
    "EXIT_OK": 0,
    "EXIT_FAILED": 1,
    "EXIT_READ_ERROR": 2,
    "EXIT_REFUSED": 7,
    "EXIT_DEFERRED": 8,
}

#: `swap accept-sealed` が後継の版を書いたときの標準出力（置き換えの印は冒頭の説明文のとおり）。
SWAP_ACCEPT_SEALED_STDOUT = (
    "後継の版を作った（確定・未承認）: <successor>\n"
    "  元の版: <base>\n"
    "  研究の期間の部分のダイジェスト（元の版と同じ）: <research-digest>\n"
    "  品質確認の閲覧の識別子: 00000000000000000000000000000001（終了の行は「完了」）\n"
    "  封印の部分: 原ファイルの行 152、partition 32\n"
    "  検査: 1=PASS 2=PASS 3=PASS 7=NO_WARNING 9=WARNING 10=PASS（7・9 は警告の有無だけ）\n"
    "  検査の報告: <repo-root>/data/swap_tables/<successor>/check_report.html"
    "（人間がブラウザで見る）\n"
    "  承認: uv run python -m tools.ops.swap_ingest approve --id <successor> --by <名前>\n"
)


# --- 引数の定義を辿る ---------------------------------------------------------------------------


def walk_commands(
    parser: argparse.ArgumentParser,
    path: tuple[str, ...] = (),
    help_text: str | None = None,
) -> Iterator[tuple[tuple[str, ...], argparse.ArgumentParser, str | None]]:
    """入口から順に、全コマンド（パス・解析器・親が付けた help 文）を定義の順に返す。"""
    yield path, parser, help_text
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {choice.dest: choice.help for choice in action._choices_actions}
            for name, child in action.choices.items():
                yield from walk_commands(child, (*path, name), helps.get(name))


def _value(value: Any) -> Any:
    """既定値・選択肢を JSON に書ける形にする（`Path` は POSIX の表記の文字列）。"""
    if isinstance(value, Path):
        return f"Path({value.as_posix()!r})"
    if isinstance(value, (list, tuple)):
        return [_value(item) for item in value]
    if value is None or isinstance(value, (bool, int, str)):
        return value
    raise TypeError(f"固定値に書けない既定値の型: {type(value).__name__}")


def _argument(action: argparse.Action) -> dict[str, Any]:
    return {
        "option_strings": list(action.option_strings),
        "dest": action.dest,
        "action": type(action).__name__,
        "required": action.required,
        "default": _value(action.default),
        "const": _value(action.const),
        "type": None if action.type is None else getattr(action.type, "__name__", None),
        "nargs": action.nargs,
        "choices": None if action.choices is None else _value(list(action.choices)),
        "metavar": _value(action.metavar),
        "help": action.help,
    }


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, Any] | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return {
                "dest": action.dest,
                "required": action.required,
                "names": list(action.choices),
            }
    return None


def surface() -> dict[str, Any]:
    """全コマンドの表面（固定値の JSON の中身）。"""
    commands = []
    for path, parser, help_text in walk_commands(cli.build_parser()):
        arguments = [
            action
            for action in parser._actions
            if not isinstance(action, (argparse._HelpAction, argparse._SubParsersAction))
        ]
        commands.append(
            {
                "path": list(path),
                "prog": parser.prog,
                "help": help_text,
                "description": parser.description,
                "defaults": {key: _value(value) for key, value in parser._defaults.items()},
                "subcommands": _subcommands(parser),
                "arguments": [_argument(action) for action in arguments],
                "mutually_exclusive": [
                    {
                        "required": group.required,
                        "dests": [action.dest for action in group._group_actions],
                    }
                    for group in parser._mutually_exclusive_groups
                ],
            }
        )
    return {"commands": commands}


def surface_text() -> str:
    return json.dumps(surface(), ensure_ascii=False, indent=2) + "\n"


def help_of(path: tuple[str, ...], capsys: pytest.CaptureFixture[str]) -> str:
    """`odyssey-fx <path> --help` の標準出力（入口の `main` を通す）。"""
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        cli.main([*path, "--help"])
    assert stopped.value.code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    return captured.out


def help_section(path: tuple[str, ...], text: str) -> str:
    title = " ".join(("odyssey-fx", *path))
    return f"===== {title} --help =====\n{text}"


def _golden(name: str) -> str:
    path = GOLDEN_DIR / name
    assert path.is_file(), f"固定値のファイル {path} が無い。意図して作り直し、差分を読むこと"
    return path.read_text(encoding="utf-8")


# --- 1. 引数の定義 ------------------------------------------------------------------------------


def test_the_argument_definitions_of_every_command_match_the_golden_file() -> None:
    assert surface_text() == _golden("surface.json"), (
        "コマンドの引数の定義が固定値と違う。引数名・既定値・help 文は外部仕様（D35 §1.4 の制約 1）"
    )


def test_the_leaf_commands_are_the_ones_counted_at_the_start() -> None:
    commands = surface()["commands"]
    leaves = [tuple(item["path"]) for item in commands if item["subcommands"] is None]
    assert len(leaves) == LEAF_COMMANDS
    # テストが 0 件だった `experiment fix-check` と、スワップの PR で増えた `swap accept-sealed`。
    assert ("experiment", "fix-check") in leaves
    assert ("swap", "accept-sealed") in leaves
    with_swap_tables = [
        tuple(item["path"])
        for item in commands
        if any("--swap-tables" in arg["option_strings"] for arg in item["arguments"])
    ]
    assert with_swap_tables == list(SWAP_TABLES_COMMANDS)


# --- 2. --help の出力 ---------------------------------------------------------------------------


def test_the_help_of_every_command_matches_the_golden_file(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", HELP_COLUMNS)
    paths = [path for path, _, _ in walk_commands(cli.build_parser())]
    text = "".join(help_section(path, help_of(path, capsys)) for path in paths)
    assert text == _golden("help.txt"), (
        "コマンドの --help の出力が固定値と違う（D35 §1.4 の制約 1）"
    )


# --- 3. 終了コードの表 --------------------------------------------------------------------------


def _codes(module: object, prefix: str) -> dict[str, int]:
    return {
        name: value
        for name, value in vars(module).items()
        if name.startswith(prefix) and isinstance(value, int)
    }


def test_the_exit_code_tables_keep_their_names_and_values() -> None:
    assert _codes(cli, "_EXIT_") == CLI_EXIT_CODES
    assert _codes(final_validation, "EXIT_") == FINAL_VALIDATION_EXIT_CODES
    assert _codes(candidate_fixation, "EXIT_") == CANDIDATE_FIXATION_EXIT_CODES


# --- 4. swap accept-sealed の標準出力 -----------------------------------------------------------


def test_swap_accept_sealed_prints_the_fixed_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sealed_repo(tmp_path)
    # 入口は時刻と識別子の差し替え口を渡さないので、同じ関数に固定の補助を渡したものに差し替える。
    monkeypatch.setattr(
        swap_sealed,
        "accept_sealed_swap",
        functools.partial(swap_sealed.accept_sealed_swap, now=fixed_now, new_id=fixed_ids()),
    )
    capsys.readouterr()
    code = cli.main(
        ["swap", "accept-sealed", "--base", repo.base, "--fetch-date", FETCH_DATE]
        + ["--repo-root", str(repo.root)]
    )
    captured = capsys.readouterr()
    assert code == CLI_EXIT_CODES["_EXIT_OK"], captured.out + captured.err
    assert captured.err == ""
    (successor,) = [
        p.name for p in repo.tables.iterdir() if not p.name.startswith("_") and p.name != repo.base
    ]
    research_digest = repo.manifest(repo.base)["research_part_digest"]
    assert repo.manifest(successor)["research_part_digest"] == research_digest
    out = captured.out
    for value, mark in (
        (str(repo.root), "<repo-root>"),
        (successor, "<successor>"),
        (repo.base, "<base>"),
        (research_digest, "<research-digest>"),
    ):
        assert value in out, mark
        out = out.replace(value, mark)
    assert out == SWAP_ACCEPT_SEALED_STDOUT
