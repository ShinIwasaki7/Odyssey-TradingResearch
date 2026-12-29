"""変えたファイルに「届く」テストファイルを、リポジトリを読むだけで求める（D52 第4.10.3節）。

各テストファイルから、import の文と、文字の中のツールの名前・パスをたどる。どれも実行せずに求める
ので、実行中に組み立てた名前や、読み込んだツールの保存先から組み立てたパスはたどれない（同節の
「限界」）。

たどる単位は、リポジトリの直下からの相対パスである。`/` で終わるものはディレクトリで、その下の
全部のファイルに届く。
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from functools import cached_property
from pathlib import Path, PurePosixPath

#: 読む場所。テストは `pyproject.toml` の `testpaths` と同じ 2 か所から集める。
_TEST_AREAS = ("tests/", ".claude/skills/")
_AREAS = ("tools", "tests", "src", ".claude/skills")

#: import の名前を解く場所（リポジトリの直下と、製品コードの保存先）。
_IMPORT_ROOTS = ("", "src/")

#: Voyager Research Engine の本体と、定型 PR の検査（第4.10.1節）。
_RUNNER = ("tools/ops/research_runner/", "tools/ops/runner_ci/")

#: 絞る仕組み。ここの文字は判定の規則と、テストを台に配る時間の表なので、たどらない（たどると
#: 全部のツールと全部のテストに届く）。
_NARROWING = "tools/ci/"
_ROOT_CONFTEST = "conftest.py"

#: 文字の中の、ツールとテストの名前（`tools.a.b`）とパス（`tools/a/b.py`）。
_REFERENCE = re.compile(r"(?<![\w.])(tools|tests)(?:\.([\w.]*)|/([\w./-]*))", re.ASCII)

#: つないだパスの中の、文字ではない部分の代わり（どの名前にも当たらない）。
_UNKNOWN = "\0"
_PATH_CALLS = frozenset({"Path", "PurePath", "PosixPath", "PurePosixPath", "join", "joinpath"})


class ReachError(Exception):
    """届くテストを求める前提が崩れている（全部の実行にする）。"""


class ReachGraph:
    """リポジトリのファイルの間の「届く」の関係。

    `changed` のパスは、消したものも「ある」とみなして名前を解く（消した部品をまだ使っている
    テストを選ぶため）。読めないファイル・構文の誤りは例外のまま呼んだ側へ返す。
    """

    def __init__(self, root: Path, changed: Iterable[str]) -> None:
        self._root = root
        self._existing = frozenset(_files(root))
        in_areas = {path for path in changed if path.startswith(tuple(f"{a}/" for a in _AREAS))}
        self._files = self._existing | in_areas
        self._dirs = frozenset(
            parent.as_posix() for path in self._files for parent in PurePosixPath(path).parents
        )
        self.tests = frozenset(path for path in self._existing if is_test_file(path))
        self._imports: dict[str, frozenset[str]] = {}
        self._mentions: dict[str, frozenset[str]] = {}
        for path in self._existing:
            if path.endswith(".py"):
                self._read_python(path)
            elif path.startswith("tools/") and not path.startswith(_NARROWING):
                text = (root / path).read_text(encoding="utf-8", errors="replace")
                self._mentions[path] = frozenset(self._mentioned(text))
        self._check_root_conftest()

    def runner_tools(self) -> frozenset[str]:
        """Voyager Research Engine の本体が import する、`tools/ops/` の外のツールとその先の
        部品（決定 24・30）。"""
        starts = [path for path in self._existing if path.startswith(_RUNNER)]
        for area in _RUNNER:
            if not any(path.startswith(area) for path in starts):
                raise ReachError(f"Voyager Research Engine の本体が見つからない: {area}")
        return frozenset(
            path
            for path in self._closure(starts, (self._imports,))
            if path.startswith("tools/") and not path.startswith("tools/ops/")
        )

    def tests_reaching(self, path: str) -> frozenset[str]:
        """`path` に届くテストファイル。変えたテストファイル自身を含む。"""
        return frozenset(self._closure([path], (self._reversed,))) & self.tests

    # --- たどる -------------------------------------------------------------------------------

    def _closure(
        self, starts: Iterable[str], edges: Iterable[Mapping[str, frozenset[str]]]
    ) -> set[str]:
        seen = set(starts)
        waiting = list(seen)
        while waiting:
            node = waiting.pop()
            found = {target for edge in edges for target in edge.get(node, ())}
            if node.endswith("/"):
                found |= self._under(node)
            waiting.extend(found - seen)
            seen |= found
        return seen

    def _under(self, directory: str) -> set[str]:
        return {path for path in self._files if path.startswith(directory)}

    @cached_property
    def _reversed(self) -> Mapping[str, frozenset[str]]:
        """向きを逆にした関係（1 回だけ作る）。"""
        backward: dict[str, set[str]] = {}
        for edge in (self._imports, self._mentions):
            for source, targets in edge.items():
                for target in targets:
                    members = self._under(target) if target.endswith("/") else {target}
                    for member in members:
                        backward.setdefault(member, set()).add(source)
        return {target: frozenset(sources) for target, sources in backward.items()}

    def _check_root_conftest(self) -> None:
        """直下の `conftest.py` は全部のテストに効くので、絞る仕組みの外のツールを使わせない。

        `tools/__init__.py` は、絞る仕組みを import すれば必ず読まれる入れ物なので除く。これを変える
        PR は、Voyager Research Engine の本体が import する物（`runner_tools`）として全部の
        実行になる。
        """
        if not (self._root / _ROOT_CONFTEST).is_file():
            return
        self._read_python(_ROOT_CONFTEST)
        for path in sorted(self._closure([_ROOT_CONFTEST], (self._imports,))):
            if (
                path.startswith("tools/")
                and not path.startswith(_NARROWING)
                and path != "tools/__init__.py"
            ):
                raise ReachError(f"直下の conftest.py が、絞る仕組みの外のツールに届く: {path}")

    # --- 1 つの Python のファイルを読む ---------------------------------------------------------

    def _read_python(self, path: str) -> None:
        tree = ast.parse((self._root / path).read_bytes(), filename=path)
        imports = set(self._loaded_with(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.update(self._import(path, alias.name.split(".")))
            elif isinstance(node, ast.ImportFrom):
                imports.update(self._import_from(path, node))
        self._imports[path] = frozenset(imports - {path})
        if not path.startswith(("src/", _NARROWING)) and path != _ROOT_CONFTEST:
            found = {node for text in _texts(tree) for node in self._mentioned(text)}
            self._mentions[path] = frozenset(found - {path})

    def _loaded_with(self, path: str) -> Iterator[str]:
        """一緒に必ず読まれるもの: 上の場所の `__init__.py` と、テストの `conftest.py`。"""
        names = ["__init__.py", *(["conftest.py"] if is_test_file(path) else [])]
        for parent in PurePosixPath(path).parents:
            for name in names:
                candidate = (parent / name).as_posix()
                if candidate in self._files and candidate != _ROOT_CONFTEST:
                    yield candidate

    def _import(self, source: str, parts: list[str]) -> set[str]:
        """`import a.b.c` の届く先。`a` がリポジトリの中に無ければ空（外のツール）。"""
        found: set[str] = set()
        for base in _IMPORT_ROOTS:
            place, rest = self._walk(base, parts)
            if place == base.rstrip("/"):
                continue
            found |= self._module(place) if not rest else {self._as_node(place)}
        # 同じ場所のファイル（pytest と台本の直の起動は、その場所を読み込みの場所に足す）。
        place, rest = self._walk(_parent(source), parts)
        if not rest:
            found |= self._module(place)
        return found

    def _import_from(self, source: str, node: ast.ImportFrom) -> set[str]:
        parts = node.module.split(".") if node.module else []
        if node.level:
            package = PurePosixPath(source).parent
            for _ in range(node.level - 1):
                package = package.parent
            base = "" if package.as_posix() == "." else f"{package.as_posix()}/"
            place, rest = self._walk(base, parts)
            found = {self._as_node(place)} if rest else self._module(place)
            packages = [] if rest else [place]
        else:
            found = self._import(source, parts)
            walked = [self._walk(base, parts) for base in (*_IMPORT_ROOTS, _parent(source))]
            packages = [place for place, rest in walked if not rest]
        for package_dir in packages:
            if package_dir not in self._dirs:
                continue
            for alias in node.names:
                place, rest = self._walk(f"{package_dir}/", [alias.name])
                if not rest:
                    found |= self._module(place)
                elif alias.name == "*" or f"{package_dir}/__init__.py" not in self._files:
                    found.add(f"{package_dir}/")
        return found

    # --- 名前とパスを解く -----------------------------------------------------------------------

    def _walk(self, base: str, parts: list[str]) -> tuple[str, list[str]]:
        """`base` から、実在する所まで進む。着いた所（ファイルかディレクトリ）と、残りを返す。

        残りは、着いた所が Python のファイルなら空にする（その中の関数などの名前なので）。
        """
        place = base.rstrip("/")
        for index, part in enumerate(parts):
            step = f"{place}/{part}" if place else part
            if step in self._dirs:
                place = step
            elif step in self._files:
                return step, []
            elif f"{step}.py" in self._files:
                return f"{step}.py", []
            else:
                return place, parts[index:]
        return place, []

    def _module(self, place: str) -> set[str]:
        """import が読み込むファイル。同じ名前のファイルとディレクトリがあれば両方。"""
        candidates = (place, f"{place}.py", f"{place}/__init__.py")
        return {path for path in candidates if path in self._files and path.endswith(".py")}

    def _as_node(self, place: str) -> str:
        return f"{place}/" if place in self._dirs else place

    def _mentioned(self, text: str) -> Iterator[str]:
        """文字の中のツールの名前とパスの届く先。`tests/` は Python のファイル 1 つの名指しだけ。

        `tools.txt` のように、`tools.` のすぐ後ろが `tools/` の中のどれの名前でもないものは、
        ツールの名前ではないとみなす。`tools.` で終わる文字は、続きを実行中に足すので、全部の
        ツールに届く。
        """
        for match in _REFERENCE.finditer(text):
            area, name, path = match.groups()
            if name is not None:
                parts = [part for part in name.split(".") if part]
            else:
                # 文の終わりの点（`tools/a.py.`）は名前に含めない。
                parts = [part for part in path.rstrip(".").split("/") if part not in ("", ".")]
            place, rest = self._walk(f"{area}/", parts)
            if name is not None and parts and rest == parts:
                continue
            if area == "tools":
                yield self._as_node(place)
                if f"{place}.py" in self._files:
                    yield f"{place}.py"
            elif place in self._files and place.endswith(".py"):
                yield place


def is_test_file(path: str) -> bool:
    """pytest が集めるテストファイルか（名前の決まりは pytest の既定）。"""
    name = path.rsplit("/", 1)[-1]
    return path.startswith(_TEST_AREAS) and (
        (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")
    )


def _parent(path: str) -> str:
    return path[: path.rfind("/") + 1]


def _files(root: Path) -> Iterator[str]:
    def stop(error: OSError) -> None:
        raise error

    for area in _AREAS:
        if not (root / area).is_dir():
            continue
        for directory, names, files in os.walk(root / area, onerror=stop):
            names[:] = [name for name in names if name != "__pycache__"]
            place = Path(directory).relative_to(root).as_posix()
            yield from (f"{place}/{name}" for name in files if not name.endswith(".pyc"))


def _texts(tree: ast.Module) -> Iterator[str]:
    """値として使われる文字と、つないだパス。説明の文（値を捨てる文字だけの文）は除く。"""
    waiting: list[ast.AST] = [tree]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                yield node.value
            continue
        pieces = _path_pieces(node)
        if pieces is None:
            waiting.extend(ast.iter_child_nodes(node))
            continue
        # 最後に `/` を足して、`ROOT / "tools"` もディレクトリのパスとして読む。
        yield (
            "/".join(
                piece.value
                if isinstance(piece, ast.Constant) and isinstance(piece.value, str)
                else _UNKNOWN
                for piece in pieces
            )
            + "/"
        )
        waiting.extend(piece for piece in pieces if not isinstance(piece, ast.Constant))


def _path_pieces(node: ast.AST) -> list[ast.expr] | None:
    """パスをつなぐ式（`a / "b"`・`Path(a, "b")`・`a.joinpath("b")`）の部分。違えば None。"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts = [node.left, node.right]
    elif isinstance(node, ast.Call) and not node.keywords:
        function = node.func
        if isinstance(function, ast.Attribute):
            # `", ".join(...)` は文字をつなぐ式で、パスではない。
            name = None if isinstance(function.value, ast.Constant) else function.attr
        else:
            name = function.id if isinstance(function, ast.Name) else None
        if name not in _PATH_CALLS:
            return None
        parts = list(node.args)
        if name == "joinpath" and isinstance(function, ast.Attribute):
            parts.insert(0, function.value)
    else:
        return None
    return [piece for part in parts for piece in (_path_pieces(part) or [part])]
