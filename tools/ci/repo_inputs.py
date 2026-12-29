"""テストの入力の申告（マーカー `repo_inputs`）の読み方と、当たり外れの規則（D52 第4.2〜4.4節）。

申告は、テストファイルの先頭（モジュールの `pytestmark`）に書く、そのファイルのテストが読む
本物のリポジトリの `docs/`・`research/` の下のパスの並びである。単位はテストファイル。

- `/` で終わるパスはディレクトリで、その下のすべてに当たる。
- `/` で終わらないパスはファイルで、同じパスだけに当たる。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Sequence
from types import FrameType

#: 申告のマーカーの名前（D52 の仮置き 6）。
MARKER = "repo_inputs"

#: 申告の対象になる、リポジトリの直下のディレクトリ。
AREAS = ("docs", "research")

#: 守りのフックが見る監査の出来事（開く・一覧する）。`Path.iterdir`・`glob`・`os.walk` は
#: どれも中で `os.scandir` か `os.listdir` を呼ぶので、この 3 つで足りる。
_LISTING_EVENTS = frozenset({"os.scandir", "os.listdir"})
_EVENTS = _LISTING_EVENTS | {"open"}


def declaration_problem(path: object) -> str | None:
    """申告のパスの書き方の誤り。正しければ None。"""
    if not isinstance(path, str):
        return "文字列ではない"
    parts = path.removesuffix("/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "リポジトリの直下からの相対パスで、`.`・`..`・空の区切りを含めずに書く"
    if parts[0] not in AREAS:
        return "`docs/` か `research/` の下のパスだけを書く"
    if len(parts) == 1 and not path.endswith("/"):
        return "ディレクトリは `/` で終える"
    return None


def covers(declared: str, path: str) -> bool:
    """申告のパス 1 つが、リポジトリの直下からの相対パス `path` に当たるか。"""
    if declared.endswith("/"):
        return path.startswith(declared) or f"{path}/" == declared
    return path == declared


def undeclared(paths: Iterable[str], declared: Sequence[str]) -> tuple[str, ...]:
    """どの申告にも当たらないパス（重複なし、並びは辞書順）。"""
    return tuple(
        sorted({path for path in paths if not any(covers(entry, path) for entry in declared)})
    )


class ReadRecorder:
    """本物のリポジトリの `docs/`・`research/` を開く・一覧する出来事を記録する監査フック。

    記録するだけで、その場では例外を出さない（読んだ側の `except` に飲まれると落ちないため）。
    落とすのは、記録を `drain` で受け取る側（リポジトリの直下の `conftest.py`）である。

    拾えないもの: 子プロセスの中の読み、存在の確認だけ（`exists`・`is_file`）、別の場所に
    作ったシンボリックリンク越しの読み。
    """

    def __init__(self, root: str) -> None:
        # 作業コピーがシンボリックリンクの下にあっても、書かれたままと実体の両方で見分ける。
        self._prefixes = tuple({os.path.abspath(root) + os.sep, os.path.realpath(root) + os.sep})
        self._seen: set[str] = set()

    def install(self) -> None:
        """監査フックとして登録する（登録は取り消せない。プロセスの終わりまで働く）。"""
        sys.addaudithook(self._hook)

    def drain(self) -> tuple[str, ...]:
        """前に呼んでから記録したパスを返し、記録を空にする。一覧の読みは `/` で終わる。"""
        seen, self._seen = self._seen, set()
        return tuple(sorted(seen))

    def _hook(self, event: str, args: tuple[object, ...]) -> None:
        if event not in _EVENTS or not args:
            return
        path = self._relative(args[0])
        if path is None or path.split("/", 1)[0] not in AREAS:
            return
        caller = sys._getframe(1)
        if event == "open" and _is_removal_by_relative_name(args[0], caller):
            return
        if event == "os.scandir" and _is_test_discovery(caller):
            return
        self._seen.add(f"{path}/" if event in _LISTING_EVENTS else path)

    def _relative(self, target: object) -> str | None:
        """リポジトリの直下からの相対パス（`/` 区切り）。外のパスとファイル記述子は None。"""
        if not isinstance(target, str | bytes | os.PathLike):
            return None
        try:
            # 相対パスは、いまの作業ディレクトリから解く（消えていれば OSError）。
            absolute = os.path.abspath(os.fsdecode(target))
        except (OSError, ValueError):
            return None
        for prefix in self._prefixes:
            if absolute.startswith(prefix):
                return absolute[len(prefix) :].replace(os.sep, "/")
        return None


def _is_removal_by_relative_name(target: object, caller: FrameType) -> bool:
    """`shutil.rmtree` が、消す木の中のディレクトリを相対の名前で開いたか。

    `rmtree` は親の記述子（`dir_fd`）からの相対の名前で開くが、監査の出来事には記述子が載らない。
    そのため、一時の場所の `docs/`・`research/` を消しただけで、作業ディレクトリ（= リポジトリの
    直下）の同じ名前を開いたように見える。絶対パスで開いたものは場所が決まるので、除かない。
    """
    return (
        caller.f_globals.get("__name__") == "shutil"
        and caller.f_code.co_name.startswith("_rmtree_safe_fd")
        and isinstance(target, str | bytes)
        and not os.path.isabs(target)
    )


def _is_test_discovery(caller: FrameType) -> bool:
    """pytest の収集が、テストファイルを探すためにディレクトリを一覧したか。

    `pytest .` のように `docs/`・`research/` を含む範囲を渡すと、収集（`_pytest.main` と
    `_pytest.python` の `collect`）が `_pytest.pathlib.scandir` でその中を一覧する。テストの
    読みではないので除く。同じ関数をテストが呼んだとき（収集からではない）は除かない。
    """
    collector = caller.f_back
    return (
        caller.f_globals.get("__name__") == "_pytest.pathlib"
        and caller.f_code.co_name == "scandir"
        and collector is not None
        and collector.f_globals.get("__name__") in ("_pytest.main", "_pytest.python")
        and collector.f_code.co_name == "collect"
    )
