"""退避の写しの物を `data/` と `runs/` に置く（D71 §3.3 の 5）。

- **上書きしない**: 一時名に写して SHA-256 を確かめてから、無いときだけ作る操作（ハードリンク）で
  正式の名前にする。同じ名前の物が既にあれば、比べて同じなら飛ばし、違えば止まる。
- **途中からやり直せる**: 置いた物は、次の実行で SHA-256 を比べて飛ばす。一時名の書きかけは、次の
  実行が書き直す。
- 退避の写しの物は変えない・消さない。
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

from tools.ops.bring_home.plan import Action
from tools.ops.bring_home.stash import BUCKET_DIR, Digests
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.disk import file_digest

__all__ = ["TEMPORARY_SUFFIX", "place_all"]

TEMPORARY_SUFFIX: Final = ".bring-home-tmp"


def place_all(
    repo: Path,
    stash: Path,
    actions: Sequence[Action],
    digests: Digests,
    *,
    progress: Callable[[int], None] = lambda done: None,
) -> int:
    """`actions` の順に置く。置いた数を返す。置けなければ `ToolFailure`（置いた物は残す）。"""
    for done, action in enumerate(actions, start=1):
        _place(stash / BUCKET_DIR / action.key, repo / action.key, digests)
        progress(done)
    return len(actions)


def _place(source: Path, target: Path, digests: Digests) -> None:
    expected = digests.of(source)
    tmp = target.with_name(f".{target.name}{TEMPORARY_SUFFIX}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        shutil.copyfile(source, tmp, follow_symlinks=False)
        with tmp.open("rb") as handle:
            os.fsync(handle.fileno())
        if file_digest(tmp)[1] != expected:
            raise ToolFailure(f"写した物の SHA-256 が合わない: {target}")
        try:
            os.link(tmp, target)
        except FileExistsError:
            if target.is_symlink() or file_digest(target)[1] != expected:
                raise ToolFailure(f"手元の同じ名前の物と中身が違う（置かない）: {target}") from None
    except OSError as exc:
        raise ToolFailure(f"{target} に置けない: {type(exc).__name__}: {exc.strerror}") from exc
    finally:
        tmp.unlink(missing_ok=True)
