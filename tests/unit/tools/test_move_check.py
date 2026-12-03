"""移動の検査（D35 §5.2 の層 2。PR 1-4）。

人工のソースの文字列と、テストの中で作る一時の git リポジトリだけで確かめる（実データ・成績は
読まない）。

- 純粋な関数（`units_of`・`classify`・`render`）: 各分類（変化なし・本体が変わった・移動・名前の
  変更・同じ本体の統合・消えた・足された・あいまい）、説明文だけ違うこと、クラスの中のメソッドと
  クラスの属性の変化、モジュールの直下の文の変化、D35 §4.5 の「D-2 の寄せ方」の形（3 つの
  モジュールの `_sha256` を新しいモジュールの `sha256_hex` 1 つに寄せる）、既存の変化なしの単位
  への統合。
- 一時の git リポジトリで `main` を通す: 終了コード 0・1 と件数の行、版が無いときと構文の誤りの
  ファイルがあるときの終了コード 2、`--paths` の書き方の揺れ（`./src`・`src/`・`.`）、入れ子の
  関数の説明文だけの違い。
"""

from __future__ import annotations

import textwrap
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests.fixtures.git_origin import git, isolate_git
from tools.ops.move_check import (
    ADDED,
    CHANGED,
    DOCSTRING_ONLY,
    EXIT_CHANGED,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    MERGED,
    MODULE_STATEMENTS,
    MOVED,
    REMOVED,
    RENAMED,
    UNCHANGED,
    Ambiguity,
    Finding,
    Report,
    Unit,
    classify,
    main,
    module_name,
    render,
    units_of,
)


def _units(modules: Mapping[str, str]) -> dict[str, Unit]:
    units: dict[str, Unit] = {}
    for module, source in modules.items():
        units.update(units_of(module, textwrap.dedent(source)))
    return units


def _report(before: Mapping[str, str], after: Mapping[str, str]) -> Report:
    return classify(_units(before), _units(after))


def _not_unchanged(report: Report) -> list[Finding]:
    return [finding for finding in report.findings if finding.category != UNCHANGED]


_HELPER = textwrap.dedent(
    """
    import hashlib


    def _sha256(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()
    """
)


def test_module_name_drops_src_and_init() -> None:
    assert module_name("src/odyssey_fx/app/x.py") == "odyssey_fx.app.x"
    assert module_name("tools/ops/a.py") == "tools.ops.a"
    assert module_name("tools/ops/__init__.py") == "tools.ops"
    assert module_name("src/odyssey_fx/__init__.py") == "odyssey_fx"


def test_units_of_names_each_kind_and_skips_imports_and_module_docstring() -> None:
    source = '''
        """モジュールの説明。"""
        from __future__ import annotations

        import os

        X: int = 1
        A, B = 2, 3
        C = D = 4
        type Alias = list[int]


        def f() -> None:
            pass


        async def g() -> None:
            pass


        class K:
            """クラスの説明。"""

            LIMIT = 3

            def m(self) -> None:
                pass

            class Inner:
                def n(self) -> None:
                    pass


        if __name__ == "__main__":
            f()
    '''
    units = _units({"pkg.mod": source})
    assert sorted(units) == [
        f"pkg.mod:{MODULE_STATEMENTS}",
        "pkg.mod:A,B",
        "pkg.mod:Alias",
        "pkg.mod:C,D",
        "pkg.mod:K",
        "pkg.mod:K.m",
        "pkg.mod:X",
        "pkg.mod:f",
        "pkg.mod:g",
    ]
    # 入れ子のクラス（とそのメソッド）はクラスの単位に入る。
    assert "Inner" in units["pkg.mod:K"].full
    assert units["pkg.mod:K"].docstrings == ("クラスの説明。",)


def test_module_without_other_statements_has_no_statement_unit() -> None:
    units = _units({"m": "import os\n\n\ndef f() -> None:\n    pass\n"})
    assert sorted(units) == ["m:f"]


def test_same_name_twice_becomes_one_unit() -> None:
    source = """
        class P:
            @property
            def x(self) -> int:
                return 1

            @x.setter
            def x(self, value: int) -> None:
                pass
    """
    units = _units({"m": source})
    assert sorted(units) == ["m:P", "m:P.x"]
    assert units["m:P.x"].docstrings == (None, None)


def test_identical_revisions_are_all_unchanged_with_exit_zero_shape() -> None:
    modules = {"a": _HELPER, "b": "X = 1\n"}
    report = _report(modules, modules)
    assert _not_unchanged(report) == []
    assert report.count(UNCHANGED) == 2
    assert report.count(CHANGED) == 0


def test_body_change_and_comment_change() -> None:
    before = {"a": "def f() -> int:\n    return 1\n\n\ndef g() -> int:\n    return 2\n"}
    after = {
        "a": "def f() -> int:\n    return 10\n\n\ndef g() -> int:\n    # 注記だけ\n    return 2\n"
    }
    report = _report(before, after)
    assert _not_unchanged(report) == [Finding(CHANGED, "a:f", "a:f")]
    assert report.count(UNCHANGED) == 1


def test_docstring_only_change_is_unchanged_and_listed() -> None:
    before = {"a": 'def f() -> int:\n    """古い説明。"""\n    return 1\n'}
    after = {"a": 'def f() -> int:\n    """新しい説明。"""\n    return 1\n'}
    report = _report(before, after)
    assert report.findings == (Finding(UNCHANGED, "a:f", "a:f"),)
    assert report.docstring_only == (Finding(DOCSTRING_ONLY, "a:f", "a:f"),)
    lines = render(report)
    assert f"{DOCSTRING_ONLY}\ta:f → a:f" in lines
    assert f"{DOCSTRING_ONLY}\t1" in lines


@pytest.mark.parametrize(
    ("before_source", "after_source", "key"),
    [
        (
            'def f() -> int:\n    def g() -> int:\n        """古い。"""\n        return 1\n'
            "    return g()\n",
            'def f() -> int:\n    def g() -> int:\n        """新しい。"""\n        return 1\n'
            "    return g()\n",
            "a:f",
        ),
        (
            'class C:\n    class D:\n        """古い。"""\n\n        x = 1\n',
            'class C:\n    class D:\n        """新しい。"""\n\n        x = 1\n',
            "a:C",
        ),
        (
            'if True:\n\n    def h() -> None:\n        """古い。"""\n',
            'if True:\n\n    def h() -> None:\n        """新しい。"""\n',
            f"a:{MODULE_STATEMENTS}",
        ),
    ],
    ids=["nested-function", "nested-class", "module-statements"],
)
def test_nested_docstring_only_change_is_unchanged_and_listed(
    before_source: str, after_source: str, key: str
) -> None:
    """入れ子の定義の説明文だけの違いも「本体が変わった」にしない（Codex の指摘 1 巡目）。"""
    report = _report({"a": before_source}, {"a": after_source})
    assert report.count(CHANGED) == 0
    assert report.docstring_only == (Finding(DOCSTRING_ONLY, key, key),)


def test_nested_body_change_is_still_a_change() -> None:
    before = {
        "a": 'def f() -> int:\n    def g() -> int:\n        """説明。"""\n        return 1\n'
        "    return g()\n"
    }
    after = {
        "a": 'def f() -> int:\n    def g() -> int:\n        """説明。"""\n        return 2\n'
        "    return g()\n"
    }
    report = _report(before, after)
    assert report.findings == (Finding(CHANGED, "a:f", "a:f"),)
    assert report.docstring_only == ()


def test_method_change_inside_class_is_reported_on_the_method_only() -> None:
    before = {"a": "class K:\n    def m(self) -> int:\n        return 1\n"}
    after = {"a": "class K:\n    def m(self) -> int:\n        return 2\n"}
    report = _report(before, after)
    assert _not_unchanged(report) == [Finding(CHANGED, "a:K.m", "a:K.m")]
    assert Finding(UNCHANGED, "a:K", "a:K") in report.findings


def test_class_attribute_change_is_reported_on_the_class() -> None:
    before = {"a": "class K:\n    LIMIT = 1\n\n    def m(self) -> None:\n        pass\n"}
    after = {"a": "class K:\n    LIMIT = 2\n\n    def m(self) -> None:\n        pass\n"}
    report = _report(before, after)
    assert _not_unchanged(report) == [Finding(CHANGED, "a:K", "a:K")]


def test_module_level_statement_change() -> None:
    before = {"a": 'def main() -> int:\n    return 0\n\n\nif __name__ == "__main__":\n    main()\n'}
    after = {
        "a": 'def main() -> int:\n    return 0\n\n\nif __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    }
    key = f"a:{MODULE_STATEMENTS}"
    report = _report(before, after)
    assert _not_unchanged(report) == [Finding(CHANGED, key, key)]


def test_import_rewrite_is_not_a_unit() -> None:
    before = {"a": "import hashlib\n\n\ndef f() -> None:\n    pass\n"}
    after = {"a": "from b import x as hashlib\n\n\ndef f() -> None:\n    pass\n"}
    assert _not_unchanged(_report(before, after)) == []


def test_move_rename_removed_added() -> None:
    before = {
        "a": "def moved() -> int:\n    return 1\n\n\ndef old() -> int:\n    return 2\n\n\n"
        "def gone() -> int:\n    return 3\n",
    }
    after = {
        "a": "def new() -> int:\n    return 2\n",
        "b": "def moved() -> int:\n    return 1\n\n\ndef extra() -> int:\n    return 4\n",
    }
    report = _report(before, after)
    assert _not_unchanged(report) == [
        Finding(MOVED, "a:moved", "b:moved"),
        Finding(RENAMED, "a:old", "a:new"),
        Finding(REMOVED, "a:gone", None),
        Finding(ADDED, None, "b:extra"),
    ]


def test_moved_method_docstring_difference_is_listed() -> None:
    before = {"a": 'class K:\n    def m(self) -> int:\n        """説明。"""\n        return 1\n'}
    after = {"b": "class K:\n    def m(self) -> int:\n        return 1\n"}
    report = _report(before, after)
    assert _not_unchanged(report) == [
        Finding(MOVED, "a:K", "b:K"),
        Finding(MOVED, "a:K.m", "b:K.m"),
    ]
    assert report.docstring_only == (Finding(DOCSTRING_ONLY, "a:K.m", "b:K.m"),)


def test_d2_style_consolidation_into_new_module() -> None:
    """D35 §4.5 の「D-2 の寄せ方」の形: 3 つの `_sha256` を新しい `sha256_hex` 1 つに寄せる。"""
    caller = "\n\ndef use(data: bytes) -> str:\n    return _sha256(data)\n"
    before = {
        "tools.ops.swap_ingest.stages": _HELPER + caller,
        "tools.ops.swap_ingest.early_r": _HELPER + caller,
        "tools.ops.swap_discrepancy.stages": _HELPER + caller,
    }
    alias = "from tools.ops.swap_discrepancy.helpers import sha256_hex as _sha256\n"
    after = {
        "tools.ops.swap_ingest.stages": alias + caller,
        "tools.ops.swap_ingest.early_r": alias + caller,
        "tools.ops.swap_discrepancy.stages": alias + caller,
        "tools.ops.swap_discrepancy.helpers": (
            "import hashlib\n\n__all__ = ['sha256_hex']\n\n\n"
            "def sha256_hex(data: bytes) -> str:\n    return hashlib.sha256(data).hexdigest()\n"
        ),
    }
    report = _report(before, after)
    target = "tools.ops.swap_discrepancy.helpers:sha256_hex"
    assert _not_unchanged(report) == [
        Finding(MERGED, "tools.ops.swap_discrepancy.stages:_sha256", target, "（名前も違う）"),
        Finding(MERGED, "tools.ops.swap_ingest.early_r:_sha256", target, "（名前も違う）"),
        Finding(MERGED, "tools.ops.swap_ingest.stages:_sha256", target, "（名前も違う）"),
        Finding(ADDED, None, "tools.ops.swap_discrepancy.helpers:__all__"),
    ]
    assert report.count(CHANGED) == 0
    assert report.count(MERGED) == 3
    lines = render(report)
    assert f"{MERGED}\ttools.ops.swap_ingest.stages:_sha256 → {target}\t（名前も違う）" in lines


def test_consolidation_into_existing_unchanged_unit() -> None:
    """B の複製を消し、B が A の既存の関数を import する形（後にだけある単位は無い）。"""
    function = "def h(x: int) -> int:\n    return x + 1\n"
    before = {"a": function, "b": function, "c": "def k(x: int) -> int:\n    return x + 1\n"}
    after = {"a": function, "b": "from a import h\n"}
    report = _report(before, after)
    assert _not_unchanged(report) == [
        Finding(MERGED, "b:h", "a:h"),
        Finding(MERGED, "c:k", "a:h", "（名前も違う）"),
    ]
    assert report.count(UNCHANGED) == 1


def test_ambiguous_match_is_not_paired() -> None:
    function = "def h(x: int) -> int:\n    return x + 1\n"
    before = {"a": function}
    after = {"b": function, "c": function}
    report = _report(before, after)
    assert _not_unchanged(report) == [
        Finding(REMOVED, "a:h", None),
        Finding(ADDED, None, "b:h"),
        Finding(ADDED, None, "c:h"),
    ]
    assert report.ambiguities == (Ambiguity("a:h", ("b:h", "c:h")),)
    assert "あいまい: a:h → b:h, c:h" in render(report)


def test_render_summary_order_and_all_flag() -> None:
    before = {"a": "def f() -> int:\n    return 1\n\n\ndef g() -> int:\n    return 1\n"}
    after = {"a": "def f() -> int:\n    return 1\n\n\ndef g() -> int:\n    return 2\n"}
    report = _report(before, after)
    lines = render(report)
    assert lines == [
        f"{CHANGED}\ta:g → a:g",
        "",
        "種類ごとの件数",
        f"{UNCHANGED}\t1",
        f"{MOVED}\t0",
        f"{MERGED}\t0",
        f"{RENAMED}\t0",
        f"{REMOVED}\t0",
        f"{ADDED}\t0",
        f"{CHANGED}\t1",
        f"{DOCSTRING_ONLY}\t0",
    ]
    assert render(report, show_unchanged=True)[:2] == [
        f"{UNCHANGED}\ta:f → a:f",
        f"{CHANGED}\ta:g → a:g",
    ]


# --- 一時の git リポジトリで main を通す ------------------------------------------------------


def _commit(repo: Path, files: Mapping[str, str], message: str) -> str:
    for relative, text in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolate_git(monkeypatch, tmp_path / "home")
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "--quiet")
    git(root, "config", "user.name", "move-check-test")
    git(root, "config", "user.email", "move-check-test@example.invalid")
    return root


def test_main_reports_move_with_exit_zero(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = _commit(
        repo,
        {
            "src/pkg/__init__.py": "",
            "src/pkg/a.py": "def f() -> int:\n    return 1\n",
            "notes.py": "def outside() -> None:\n    pass\n",
        },
        "前",
    )
    (repo / "src/pkg/a.py").unlink()
    second = _commit(repo, {"src/pkg/b.py": "def f() -> int:\n    return 1\n"}, "後")
    code = main(["--repo", str(repo), "--before", first, "--after", second, "--paths", "src"])
    out = capsys.readouterr().out.splitlines()
    assert code == EXIT_OK
    assert f"{MOVED}\tpkg.a:f → pkg.b:f" in out
    assert f"{MOVED}\t1" in out
    assert f"{CHANGED}\t0" in out
    assert not any("outside" in line for line in out)


def test_main_reports_body_change_with_exit_one(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _commit(repo, {"src/pkg/a.py": "def f() -> int:\n    return 1\n"}, "前")
    second = _commit(repo, {"src/pkg/a.py": "def f() -> int:\n    return 2\n"}, "後")
    code = main(["--repo", str(repo), "--before", first, "--after", second, "--paths", "src"])
    out = capsys.readouterr().out.splitlines()
    assert code == EXIT_CHANGED
    assert f"{CHANGED}\tpkg.a:f → pkg.a:f" in out
    assert f"{CHANGED}\t1" in out


def test_main_unknown_revision_is_input_error(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _commit(repo, {"src/pkg/a.py": "X = 1\n"}, "前")
    code = main(
        ["--repo", str(repo), "--before", first, "--after", "no-such-rev", "--paths", "src"]
    )
    captured = capsys.readouterr()
    assert code == EXIT_INPUT_ERROR
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1
    assert "no-such-rev" in captured.err


def test_main_syntax_error_is_input_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = _commit(repo, {"src/pkg/a.py": "X = 1\n"}, "前")
    second = _commit(repo, {"src/pkg/a.py": "def broken(:\n"}, "後")
    code = main(["--repo", str(repo), "--before", first, "--after", second, "--paths", "src"])
    captured = capsys.readouterr()
    assert code == EXIT_INPUT_ERROR
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1
    assert "src/pkg/a.py" in captured.err


def test_main_path_without_python_files_is_input_error(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _commit(repo, {"src/pkg/a.py": "X = 1\n"}, "前")
    code = main(["--repo", str(repo), "--before", first, "--after", first, "--paths", "srcx"])
    assert code == EXIT_INPUT_ERROR
    assert "srcx" in capsys.readouterr().err


def test_main_empty_path_is_input_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """空の `--paths ""`（空の変数の渡し間違い）は全体に広げず入力の誤り（設計適合レビュー）。"""
    first = _commit(repo, {"src/pkg/a.py": "X = 1\n"}, "前")
    code = main(["--repo", str(repo), "--before", first, "--after", first, "--paths", "src", ""])
    captured = capsys.readouterr()
    assert code == EXIT_INPUT_ERROR
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1


@pytest.mark.parametrize("path", ["src", "./src", "src/", "./src/", "src/../src"])
def test_main_accepts_equivalent_spellings_of_a_directory(
    repo: Path, capsys: pytest.CaptureFixture[str], path: str
) -> None:
    """`./src` のような書き方も `src` と同じに扱う（Codex の指摘。head 564a49f）。"""
    first = _commit(
        repo,
        {"src/pkg/a.py": "def f() -> int:\n    return 1\n", "notes.py": "X = 1\n"},
        "前",
    )
    second = _commit(repo, {"src/pkg/a.py": "def f() -> int:\n    return 2\n"}, "後")
    code = main(["--repo", str(repo), "--before", first, "--after", second, "--paths", path])
    out = capsys.readouterr().out.splitlines()
    assert code == EXIT_CHANGED
    assert f"{CHANGED}\tpkg.a:f → pkg.a:f" in out
    assert f"{UNCHANGED}\t0" in out  # リポジトリの直下の notes.py は対象の外


@pytest.mark.parametrize("path", [".", "./"])
def test_main_dot_means_the_whole_repository(
    repo: Path, capsys: pytest.CaptureFixture[str], path: str
) -> None:
    """`--paths .` はリポジトリ全体（Codex の指摘。head 564a49f）。"""
    first = _commit(
        repo,
        {"src/pkg/a.py": "def f() -> int:\n    return 1\n", "notes.py": "X = 1\n"},
        "前",
    )
    second = _commit(repo, {"src/pkg/a.py": "def f() -> int:\n    return 2\n"}, "後")
    code = main(
        ["--repo", str(repo), "--before", first, "--after", second, "--all", "--paths", path]
    )
    out = capsys.readouterr().out.splitlines()
    assert code == EXIT_CHANGED
    assert f"{CHANGED}\tpkg.a:f → pkg.a:f" in out
    assert f"{UNCHANGED}\tnotes:X → notes:X" in out


def test_main_nested_docstring_only_change_through_git(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """関数の中の関数の複数行の説明文だけの違いは終了コード 0（Codex の指摘。head 564a49f）。"""
    template = textwrap.dedent(
        '''
        def outer(*, items: list[int]) -> list[int]:
            seen: set[int] = set()
            kept: list[int] = []

            def add(values: list[int]) -> None:
                """{doc}"""
                for value in values:
                    if value not in seen:
                        seen.add(value)
                        kept.append(value)

            add(items)
            return kept
        '''
    )
    first = _commit(
        repo, {"src/pkg/a.py": template.format(doc="1 本 1 回だけ数える。\n    続きの行。")}, "前"
    )
    second = _commit(
        repo, {"src/pkg/a.py": template.format(doc="1本1回だけ数える。\n    続きの行。")}, "後"
    )
    code = main(["--repo", str(repo), "--before", first, "--after", second, "--paths", "src"])
    out = capsys.readouterr().out.splitlines()
    assert code == EXIT_OK
    assert f"{CHANGED}\t0" in out
    assert f"{DOCSTRING_ONLY}\tpkg.a:outer → pkg.a:outer" in out
