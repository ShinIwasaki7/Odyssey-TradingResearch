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
    """本物のリポジトリの `docs/`・`research/` を開く・一覧する出来事を控える監査フック。

    控えるだけで、その場では例外を出さない（読んだ側の `except` に飲まれると落ちないため）。
    落とすのは、控えを `drain` で受け取る側（リポジトリの直下の `conftest.py`）である。

    拾えないもの: 子プロセスの中の読み、存在の確認だけ（`exists`・`is_file`）、別の場所に
    作ったシンボリックリンク越しの読み、`os.open` に相対パスを渡した読み。
    """

    def __init__(self, root: str) -> None:
        # 作業コピーがシンボリックリンクの下にあっても、書かれたままと実体の両方で見分ける。
        self._prefixes = tuple({os.path.abspath(root) + os.sep, os.path.realpath(root) + os.sep})
        self._seen: set[str] = set()

    def install(self) -> None:
        """監査フックとして登録する（登録は取り消せない。プロセスの終わりまで働く）。"""
        sys.addaudithook(self._hook)

    def drain(self) -> tuple[str, ...]:
        """前に呼んでから控えたパスを返し、控えを空にする。一覧の読みは `/` で終わる。"""
        seen, self._seen = self._seen, set()
        return tuple(sorted(seen))

    def _hook(self, event: str, args: tuple[object, ...]) -> None:
        if event not in _EVENTS or not args:
            return
        if event == "open" and _is_low_level_open_of_relative_path(args):
            return
        path = self._relative(args[0])
        if path is None or path.split("/", 1)[0] not in AREAS:
            return
        if event == "os.scandir" and _is_test_discovery(sys._getframe(1)):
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


def _is_low_level_open_of_relative_path(args: tuple[object, ...]) -> bool:
    """`os.open` に相対パスを渡した出来事か（どこを開いたか決められないので控えない）。

    `os.open` は親のディレクトリの記述子（`dir_fd`）からの相対の名前を取れるが、監査の出来事
    には記述子が載らない。`shutil.rmtree` はこの形で消すので、テストが一時の場所の `docs/`・
    `research/` を消しただけで、作業ディレクトリ（= リポジトリの直下）の同じ名前を開いた
    ように見える。`open()`・`Path.open` の出来事には開き方（mode）が文字列で載り、`os.open`
    では None になるので、それで見分ける。
    """
    if len(args) < 2 or args[1] is not None:
        return False
    target = args[0]
    return isinstance(target, str | bytes | os.PathLike) and not os.path.isabs(os.fsdecode(target))


def _is_test_discovery(caller: FrameType) -> bool:
    """pytest がテストファイルを探す一覧か（`pytest .` のとき `docs/` も通る）。"""
    return caller.f_globals.get("__name__") == "_pytest.pathlib"
