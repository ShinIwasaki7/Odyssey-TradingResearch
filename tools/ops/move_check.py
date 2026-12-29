"""移動の検査（D35 §5.2 の層 2。PR 1-4 で足すツール）。

「移すだけ」「寄せるだけ」のリファクタリングの PR（D35 の段階 2・3）で、関数・クラスなどの本体が
前と後の 2 つの git の版の間で変わっていないことを、抽象構文木（`ast`）で確かめる。

使い方::

    uv run python -m tools.ops.move_check --before origin/main --after HEAD
    uv run python -m tools.ops.move_check --before origin/main --after HEAD --paths src tools tests

- 読み方: `git ls-tree -r --name-only <rev> -- <paths>` と `git show <rev>:<path>` だけで読む
  （作業ツリーは読まない・変えない）。対象は `.py` のファイルだけ。`--paths` の既定は `src tools`。
  `--paths` はリポジトリの直下からのパス（`./src`・`src/` は `src` と同じ。`.` は全体）。
  `--repo <dir>` で git のリポジトリを指す（既定は今のディレクトリ）。
- モジュール名: パスの先頭の `src/` を除いてドットでつなぐ（`src/odyssey_fx/app/x.py` →
  `odyssey_fx.app.x`、`tools/ops/a.py` → `tools.ops.a`）。`__init__.py` はパッケージの名前。
- 単位（名前は `<モジュール名>:<修飾名>`）:
  - モジュールの直下の関数（`def`・`async def`）→ `mod:func`
  - モジュールの直下のクラス → `mod:Cls`（クラスの直下の関数の定義を除いたもの。入れ子のクラスと
    他の文は含む）。そのクラスの直下の関数（メソッド）→ `mod:Cls.method`
  - モジュールの直下の代入（`Assign`・`AnnAssign`・`type X = ...`）→ `mod:NAME`（左辺が複数・
    組のときは、左辺の名前を `,` でつなぐ）
  - それ以外のモジュールの直下の文（`if __name__ == "__main__":` など）は、モジュールごとに 1 つの
    単位 `mod:<module-level statements>` にまとめる。モジュールの直下の `import` とモジュールの
    docstring は単位に入れない（呼び出し側の import だけが変わるのが寄せる PR の普通の形）。
  - 同じモジュールに同じ名前が 2 回以上ある（`@overload`、`@property` と `setter` など）ときは、
    出てくる順に 1 つの単位にまとめる。
- 比べ方: 位置の情報を含めない `ast.dump`。各単位の docstring（本体の最初の文の文字列）は比べる
  対象から外し、違えば別に「説明文だけ違う」と出す（`inspect.cleandoc` で字下げを揃えて比べる）。
  単位の中の入れ子の関数・クラスの docstring も同じく外し、説明文の比較に入れる。
  コメントは抽象構文木に無いので比べない。移動・名前の変更・統合の対応は「本体」（単位の自分の
  名前と docstring を除いた dump。代入は左辺を除いた値と型の注記）が同じことで決める。
- 分類:
  - 変化なし: 前と後の両方に同じ名前があり、同じ。
  - 本体が変わった: 前と後の両方に同じ名前があり、違う。
  - 移動: 前にだけある単位の本体が、後にだけある 1 つの単位と同じで、修飾名も同じ
    （モジュールが違う）。
  - 名前の変更（候補）: 前にだけある単位の本体が、後にだけある 1 つの単位と同じで、修飾名が違う
    （移動と改名を同時にしたものも含む）。
  - 同じ本体の統合: 前にだけある 2 つ以上の単位の本体が、後の 1 つの単位と同じ。または、前にだけ
    ある単位の本体が、前と後の両方にあって変化なしの単位と同じ（複製を既存の 1 つに寄せた）。
  - 消えた: 前にだけあり、対応が無い。足された: 後にだけあり、対応に使われていない。
  - あいまい: 前にだけある単位の本体が、後にだけある複数の単位（後にだけある単位が無ければ、
    変化なしの複数の単位）と同じときは、組にせず「消えた」とし、注の行を出す。
- 出力（標準出力。成績の値は扱わない。並びは決まった順）:
  - 変化なし以外の単位ごとに 1 行: `<種類>\\t<前の名前> → <後の名前>`。片方が無いときは `-`。
    同じ本体の統合で修飾名が違うときは、行の末尾に `\\t（名前も違う）` を足す。
    `--all` を付けると変化なしの行も出す。
  - 説明文だけ違う単位ごとに 1 行: `説明文だけ違う\\t<前の名前> → <後の名前>`
    （変化なしのほか、移動・名前の変更・統合の組でも出す）。
  - あいまいの注の行: `あいまい: <前の名前> → <候補1>, <候補2>`
  - 空の行と見出し `種類ごとの件数` の後に、種類ごとの件数を `<種類>\\t<件数>` で、変化なし・移動・
    同じ本体の統合・名前の変更（候補）・消えた・足された・本体が変わった・説明文だけ違うの順に出す。
- 終了コード: 0 = 「本体が変わった」が 0 件、1 = 1 件以上、2 = 入力の誤り（版が無い・git の
  失敗・構文解析できないファイル・`--paths` に `.py` が 1 つも無い・引数の誤り）。誤りは標準エラーに
  1 行。
- 限界（D35 §5.2）: 寄せた先の関数が、呼び出し側から同じ名前で解決されることまでは見ない（それは
  層 1 のテストが見る）。`if TYPE_CHECKING:` の中の import は「モジュールの直下の文」の単位に入る
  ので、そこが変わると「本体が変わった」と出る。
"""

from __future__ import annotations

import argparse
import ast
import copy
import inspect
import posixpath
import subprocess
import sys
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "ADDED",
    "CATEGORY_ORDER",
    "CHANGED",
    "DOCSTRING_ONLY",
    "EXIT_CHANGED",
    "EXIT_INPUT_ERROR",
    "EXIT_OK",
    "MERGED",
    "MODULE_STATEMENTS",
    "MOVED",
    "REMOVED",
    "RENAMED",
    "UNCHANGED",
    "Ambiguity",
    "Finding",
    "MoveCheckError",
    "Report",
    "Unit",
    "classify",
    "main",
    "module_name",
    "render",
    "units_at",
    "units_of",
]

EXIT_OK: Final = 0
EXIT_CHANGED: Final = 1
EXIT_INPUT_ERROR: Final = 2

UNCHANGED: Final = "変化なし"
MOVED: Final = "移動"
MERGED: Final = "同じ本体の統合"
RENAMED: Final = "名前の変更（候補）"
REMOVED: Final = "消えた"
ADDED: Final = "足された"
CHANGED: Final = "本体が変わった"
DOCSTRING_ONLY: Final = "説明文だけ違う"

#: 行の並びと件数の並び（説明文だけ違うは件数の最後）。
CATEGORY_ORDER: Final = (UNCHANGED, MOVED, MERGED, RENAMED, REMOVED, ADDED, CHANGED)

#: モジュールの直下の、関数・クラス・代入・import 以外の文をまとめた単位の修飾名。
MODULE_STATEMENTS: Final = "<module-level statements>"

_NAME_DIFFERS: Final = "（名前も違う）"
_DEFAULT_PATHS: Final = ("src", "tools")
#: `git show` を同時に実行する数（読む順と結果は並行の数に依らない）。
_READERS: Final = 8

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Assignment = ast.Assign | ast.AnnAssign | ast.TypeAlias


class MoveCheckError(RuntimeError):
    """入力の誤り（終了コード 2）。"""


@dataclass(frozen=True, slots=True)
class Unit:
    """比べる単位 1 つ。

    `full` は docstring を除いた dump（自分の名前を含む。同じ名前どうしの比較に使う）、
    `body` は自分の名前と docstring を除いた dump（移動・名前の変更・統合の対応に使う）、
    `docstrings` は字下げを揃えた docstring（無ければ `None`。同じ名前が複数あれば出てくる順）。
    """

    key: str
    qualname: str
    full: str
    body: str
    docstrings: tuple[str | None, ...]


@dataclass(frozen=True, slots=True)
class Finding:
    """出力の 1 行（`before`・`after` は単位の名前。無い側は `None`）。"""

    category: str
    before: str | None
    after: str | None
    note: str = ""


@dataclass(frozen=True, slots=True)
class Ambiguity:
    """前にだけある単位の本体が、後の複数の単位と同じだった（組にしない）。"""

    before: str
    candidates: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Report:
    """比べた結果。`findings` は変化なしを含むすべての単位の行（決まった順）。"""

    findings: tuple[Finding, ...]
    docstring_only: tuple[Finding, ...]
    ambiguities: tuple[Ambiguity, ...]

    def count(self, category: str) -> int:
        """種類ごとの件数（`DOCSTRING_ONLY` も数えられる）。"""
        if category == DOCSTRING_ONLY:
            return len(self.docstring_only)
        return sum(1 for finding in self.findings if finding.category == category)


@dataclass(frozen=True, slots=True)
class _Part:
    full: str
    body: str
    docstring: str | None


def module_name(path: str) -> str:
    """パスからモジュール名を作る（先頭の `src/` を除く。`__init__` はパッケージの名前）。"""
    parts = path.removesuffix(".py").split("/")
    if parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _dump(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


def _split_docstring(body: list[ast.stmt]) -> tuple[str | None, list[ast.stmt]]:
    """本体の最初の文が文字列なら、字下げを揃えた docstring と残りの文に分ける。"""
    if body:
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            return inspect.cleandoc(first.value.value), body[1:]
    return None, body


#: 単位の説明文と、入れ子の定義の説明文をつなぐ区切り（説明文の比較だけに使う）。
_NESTED_SEPARATOR: Final = "\n--- 入れ子の説明文 ---\n"


def _without_nested_docstrings(
    statements: list[ast.stmt],
) -> tuple[list[ast.stmt], list[str]]:
    """文の写しから、入れ子の関数・クラスの docstring を除く（除いた説明文を出てくる順に返す）。

    単位の中の入れ子の定義（関数の中の関数、クラスの中のクラスなど）の説明文も比べる対象から外し、
    違えば「説明文だけ違う」と出すため（D35 §5.2 の「docstring は比べる対象から外し」）。
    """
    copied = [copy.deepcopy(statement) for statement in statements]
    found: list[str] = []
    for statement in copied:
        for node in ast.walk(statement):
            if isinstance(node, _Function | ast.ClassDef):
                docstring, rest = _split_docstring(node.body)
                if docstring is not None:
                    found.append(docstring)
                    node.body = rest
    return copied, found


def _docstring_of(own: str | None, nested: list[str]) -> str | None:
    """単位の説明文と入れ子の説明文を 1 つの比べる文字列にする（どれも無ければ `None`）。"""
    if own is None and not nested:
        return None
    return _NESTED_SEPARATOR.join(["" if own is None else own, *nested])


def _function_part(node: _Function) -> _Part:
    docstring, statements = _split_docstring(node.body)
    statements, nested = _without_nested_docstrings(statements)
    full = copy.copy(node)
    full.body = statements
    nameless = copy.copy(full)
    nameless.name = ""
    return _Part(_dump(full), _dump(nameless), _docstring_of(docstring, nested))


def _class_part(node: ast.ClassDef) -> _Part:
    docstring, statements = _split_docstring(node.body)
    statements, nested = _without_nested_docstrings(
        [statement for statement in statements if not isinstance(statement, _Function)]
    )
    full = copy.copy(node)
    full.body = statements
    nameless = copy.copy(full)
    nameless.name = ""
    # 対応に使う本体には、メソッドの名前の並びを足す（メソッドだけのクラスの単位はどれも
    # 同じ dump になり、別のクラスと取り違えるため）。
    methods = [statement.name for statement in node.body if isinstance(statement, _Function)]
    return _Part(
        _dump(full), f"{_dump(nameless)}\nmethods={methods!r}", _docstring_of(docstring, nested)
    )


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Tuple | ast.List):
        return [name for element in target.elts for name in _target_names(element)]
    return [ast.unparse(target)]


def _assignment_name(node: _Assignment) -> str:
    if isinstance(node, ast.Assign):
        return ",".join(name for target in node.targets for name in _target_names(target))
    if isinstance(node, ast.AnnAssign):
        return ",".join(_target_names(node.target))
    return node.name.id


def _assignment_part(node: _Assignment) -> _Part:
    """代入の本体は、左辺を除いた値（と型の注記）。"""
    nameless = copy.copy(node)
    if isinstance(nameless, ast.Assign):
        nameless.targets = []
    elif isinstance(nameless, ast.AnnAssign):
        nameless.target = ast.Name(id="", ctx=ast.Store())
    else:
        nameless.name = ast.Name(id="", ctx=ast.Store())
    return _Part(_dump(node), _dump(nameless), None)


def units_of(module: str, source: str) -> dict[str, Unit]:
    """1 つのモジュールの文から単位を作る（構文の誤りは `SyntaxError` のまま上げる）。"""
    tree = ast.parse(source)
    _, statements = _split_docstring(tree.body)
    parts: dict[str, list[_Part]] = {}
    others: list[ast.stmt] = []
    for node in statements:
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if isinstance(node, _Function):
            parts.setdefault(node.name, []).append(_function_part(node))
        elif isinstance(node, ast.ClassDef):
            parts.setdefault(node.name, []).append(_class_part(node))
            for child in node.body:
                if isinstance(child, _Function):
                    qualname = f"{node.name}.{child.name}"
                    parts.setdefault(qualname, []).append(_function_part(child))
        elif isinstance(node, _Assignment):
            parts.setdefault(_assignment_name(node), []).append(_assignment_part(node))
        else:
            others.append(node)
    if others:
        cleaned, nested = _without_nested_docstrings(others)
        dumped = _dump(ast.Module(body=cleaned, type_ignores=[]))
        parts[MODULE_STATEMENTS] = [_Part(dumped, dumped, _docstring_of(None, nested))]
    units: dict[str, Unit] = {}
    for qualname, found in parts.items():
        key = f"{module}:{qualname}"
        units[key] = Unit(
            key=key,
            qualname=qualname,
            full="\n".join(part.full for part in found),
            body="\n".join(part.body for part in found),
            docstrings=tuple(part.docstring for part in found),
        )
    return units


def _order(finding: Finding) -> tuple[int, str, str]:
    return (CATEGORY_ORDER.index(finding.category), finding.before or "", finding.after or "")


def classify(before: Mapping[str, Unit], after: Mapping[str, Unit]) -> Report:
    """前と後の単位を分類する（並びは種類の順、その中は前の名前・後の名前の順）。"""
    findings: list[Finding] = []
    docstring_only: list[Finding] = []
    ambiguities: list[Ambiguity] = []
    unchanged_by_body: dict[str, list[str]] = {}
    for key in sorted(before.keys() & after.keys()):
        if before[key].full == after[key].full:
            findings.append(Finding(UNCHANGED, key, key))
            unchanged_by_body.setdefault(after[key].body, []).append(key)
            if before[key].docstrings != after[key].docstrings:
                docstring_only.append(Finding(DOCSTRING_ONLY, key, key))
        else:
            findings.append(Finding(CHANGED, key, key))
    added = sorted(after.keys() - before.keys())
    added_by_body: dict[str, list[str]] = {}
    for key in added:
        added_by_body.setdefault(after[key].body, []).append(key)
    sources_by_target: dict[str, list[str]] = {}
    for key in sorted(before.keys() - after.keys()):
        body = before[key].body
        candidates = added_by_body.get(body) or unchanged_by_body.get(body, [])
        if len(candidates) == 1:
            sources_by_target.setdefault(candidates[0], []).append(key)
            continue
        if candidates:
            ambiguities.append(Ambiguity(key, tuple(candidates)))
        findings.append(Finding(REMOVED, key, None))
    for target, sources in sources_by_target.items():
        merged = len(sources) > 1 or target in before
        for source in sources:
            same_name = before[source].qualname == after[target].qualname
            if merged:
                findings.append(Finding(MERGED, source, target, "" if same_name else _NAME_DIFFERS))
            else:
                findings.append(Finding(MOVED if same_name else RENAMED, source, target))
            if before[source].docstrings != after[target].docstrings:
                docstring_only.append(Finding(DOCSTRING_ONLY, source, target))
    findings.extend(Finding(ADDED, None, key) for key in added if key not in sources_by_target)
    return Report(
        findings=tuple(sorted(findings, key=_order)),
        docstring_only=tuple(
            sorted(docstring_only, key=lambda finding: (finding.before or "", finding.after or ""))
        ),
        ambiguities=tuple(ambiguities),
    )


def _line(finding: Finding) -> str:
    line = f"{finding.category}\t{finding.before or '-'} → {finding.after or '-'}"
    return f"{line}\t{finding.note}" if finding.note else line


def render(report: Report, *, show_unchanged: bool = False) -> list[str]:
    """標準出力の行（単位の行・説明文だけ違う行・あいまいの注・種類ごとの件数）。"""
    lines = [
        _line(finding)
        for finding in report.findings
        if show_unchanged or finding.category != UNCHANGED
    ]
    lines.extend(_line(finding) for finding in report.docstring_only)
    lines.extend(
        f"あいまい: {ambiguity.before} → {', '.join(ambiguity.candidates)}"
        for ambiguity in report.ambiguities
    )
    lines.extend(["", "種類ごとの件数"])
    lines.extend(
        f"{category}\t{report.count(category)}" for category in (*CATEGORY_ORDER, DOCSTRING_ONLY)
    )
    return lines


def _git(repo: Path, *args: str) -> bytes:
    try:
        completed = subprocess.run(  # noqa: S603 - 引数は固定の git の部分命令と、検査の入力の版とパス
            ["git", "-C", str(repo), *args],  # noqa: S607
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise MoveCheckError(f"git を起動できない: {exc}") from exc
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = message[-1] if message else f"終了コード {completed.returncode}"
        raise MoveCheckError(f"git {args[0]} が失敗した: {detail}")
    return completed.stdout


def _resolve(repo: Path, rev: str) -> str:
    """版をコミットの識別子にする（無い版は入力の誤り）。"""
    try:
        return (
            _git(repo, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}")
            .decode("ascii")
            .strip()
        )
    except MoveCheckError as exc:
        raise MoveCheckError(f"版 {rev} が見つからない: {exc}") from exc


def _python_files(repo: Path, commit: str, paths: Sequence[str]) -> list[str]:
    listed = _git(repo, "ls-tree", "-r", "--name-only", "-z", commit, "--", *paths)
    names = listed.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted(name for name in names if name.endswith(".py"))


def units_at(repo: Path, rev: str, files: Sequence[str]) -> dict[str, Unit]:
    """版 `rev` の `files` を `git show` で読み、単位を作る。

    ファイルごとの `git show` は待ち時間が主なので、読むところだけ並行にする（解析は順に行う）。
    """
    with ThreadPoolExecutor(max_workers=_READERS) as pool:
        sources = list(pool.map(lambda path: _git(repo, "show", f"{rev}:{path}"), files))
    units: dict[str, Unit] = {}
    for path, raw in zip(files, sources, strict=True):
        try:
            source = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MoveCheckError(f"{rev}:{path} を UTF-8 として読めない: {exc.reason}") from exc
        try:
            units.update(units_of(module_name(path), source))
        except SyntaxError as exc:
            raise MoveCheckError(
                f"{rev}:{path} を構文解析できない: {exc.msg}（{exc.lineno} 行）"
            ) from exc
        except ValueError as exc:
            raise MoveCheckError(f"{rev}:{path} を構文解析できない: {exc}") from exc
    return units


def _normalized(path: str) -> str:
    """`--paths` の書き方の揺れを揃える（`./src`・`src/`・`src/../src` → `src`、`./` → `.`）。

    空の文字列は全体（`.`）に広げず、入力の誤りにする（空の変数の渡し間違いを素通りさせない）。
    """
    if not path.strip():
        raise MoveCheckError("--paths に空のパスがある")
    return posixpath.normpath(path)


def _covers(path: str, files: Sequence[str]) -> bool:
    """`path`（`_normalized` を通したもの）の下に `files` の 1 つがあるか（`.` は全体）。"""
    if path == ".":
        return bool(files)
    return any(name == path or name.startswith(f"{path}/") for name in files)


def main(argv: Sequence[str] | None = None) -> int:
    """`--before`・`--after` の 2 つの版の単位を比べ、分類と種類ごとの件数を出す。"""
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.move_check",
        description="移動の検査（D35 §5.2 の層 2）。関数・クラスの本体が前と後で同じかを比べる。",
    )
    parser.add_argument("--before", required=True, help="前の版（例: origin/main）")
    parser.add_argument("--after", required=True, help="後の版（例: HEAD）")
    parser.add_argument(
        "--paths",
        nargs="+",
        default=list(_DEFAULT_PATHS),
        help="対象のディレクトリ（既定 src tools）",
    )
    parser.add_argument(
        "--repo", type=Path, default=Path.cwd(), help="git のリポジトリ（既定は今の場所）"
    )
    parser.add_argument("--all", action="store_true", help="変化なしの行も出す")
    args = parser.parse_args(argv)
    try:
        paths = [_normalized(path) for path in args.paths]
        before_commit = _resolve(args.repo, args.before)
        after_commit = _resolve(args.repo, args.after)
        before_files = _python_files(args.repo, before_commit, paths)
        after_files = _python_files(args.repo, after_commit, paths)
        for path in paths:
            if not _covers(path, before_files) and not _covers(path, after_files):
                raise MoveCheckError(f"--paths の {path} に .py のファイルが前にも後にも無い")
        report = classify(
            units_at(args.repo, before_commit, before_files),
            units_at(args.repo, after_commit, after_files),
        )
    except MoveCheckError as exc:
        print(f"失敗: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    for line in render(report, show_unchanged=args.all):
        print(line)
    return EXIT_CHANGED if report.count(CHANGED) else EXIT_OK


if __name__ == "__main__":  # pragma: no cover - コマンドの入口
    raise SystemExit(main())
