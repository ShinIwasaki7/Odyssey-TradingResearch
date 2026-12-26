"""外部の部品が画面に直接書く文を捨てる小さな補助（D50 第6.3.1節の B4・v0.22 の注記）。

封印の期間（2024 年以降）の足を読む間に、外部の部品（polars の Rust のコードなど）が書く文には、値が
入りうる。部品は `sys.stderr` を通さずに書くことがあるので、Python の 2 つの出口のほかに、ファイル
記述子 1 と 2 の行き先も替える。C の標準の出口にたまった文も、行き先を戻す前に捨てる。
途中でプロセスごと落ちても、文は画面に出ない。

例外は捨てない。例外の文を値の無い文に置き換えるのは、呼ぶ側の役目。
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout

__all__ = ["silenced"]


def _flush_c_streams() -> None:
    """C の標準の出口（`printf` など）がためた文を、今の行き先に書き出す。"""
    ctypes.CDLL(None).fflush(None)


@contextmanager
def silenced() -> Iterator[None]:
    """この間に標準出力・標準エラーへ書かれた物を、すべて捨てる。"""
    streams = (sys.stdout, sys.stderr)
    for stream in streams:
        stream.flush()
    _flush_c_streams()
    saved = [(fd, os.dup(fd)) for fd in (1, 2)]
    try:
        with (
            open(os.devnull, "w", encoding="utf-8") as sink,
            redirect_stdout(sink),
            redirect_stderr(sink),
        ):
            for fd, _copy in saved:
                os.dup2(sink.fileno(), fd)
            yield
    finally:
        # 前からの書き口を直接持つ物（ログなど）がためた文も、行き先を戻す前に捨てる。
        for stream in streams:
            stream.flush()
        _flush_c_streams()
        for fd, copy in saved:
            os.dup2(copy, fd)
            os.close(copy)
