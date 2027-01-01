"""ディスクイメージが開いているかの検査と、人間が実行する命令の文（D71 第3.12節の 1、仮決定 26）。

ツールはイメージを作らない・開かない・閉じない。パスフレーズを受け取らない。
"""

from __future__ import annotations

import plistlib
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from shlex import quote
from typing import Final

from tools.ops.sealed_image.places import SealedImageError

__all__ = [
    "MAX_SIZE",
    "AttachedImage",
    "ImageReader",
    "attached_image",
    "commands_text",
    "default_image_file",
    "require_open",
]

#: イメージの大きさの上限。使った分だけ大きくなるので、初めからこの大きさを使うのではない。
MAX_SIZE: Final = "50g"


@dataclass(frozen=True, slots=True)
class AttachedImage:
    """開く場所に今付いているディスクイメージ。"""

    file: str
    encrypted: bool


#: 開く場所を受け取り、そこに付いているイメージを返す（付いていなければ `None`）。
ImageReader = Callable[[Path], AttachedImage | None]


def attached_image(mount: Path) -> AttachedImage | None:
    """`hdiutil info` から、`mount` に付いているイメージを探す（中は見ない）。"""
    try:
        done = subprocess.run(
            ["/usr/bin/hdiutil", "info", "-plist"], check=True, capture_output=True
        )
        images = plistlib.loads(done.stdout).get("images", [])
    except (OSError, subprocess.CalledProcessError, plistlib.InvalidFileException) as error:
        raise SealedImageError(
            f"ディスクイメージの一覧を読めない（{type(error).__name__}）"
        ) from error
    for image in images:
        for entity in image.get("system-entities", []):
            if entity.get("mount-point") == str(mount):
                return AttachedImage(
                    file=str(image.get("image-path", "")),
                    encrypted=image.get("image-encrypted") is True,
                )
    return None


def require_open(mount: Path | None, reader: ImageReader) -> Path:
    """開いている、暗号化したイメージの場所（違えば止める）。

    同じ名前の、ただのフォルダ・暗号化していないボリュームに写すのを防ぐ。
    """
    if mount is None:
        raise SealedImageError(
            "イメージの開く場所が決まっていない（configs/sealed/disk_image.yaml の mount_point）"
        )
    if mount.is_symlink() or not mount.is_dir():
        raise SealedImageError(f"イメージが開いていない: {mount}")
    found = reader(mount)
    if found is None:
        raise SealedImageError(f"ディスクイメージの開いた場所でない: {mount}")
    if not found.encrypted:
        raise SealedImageError(f"暗号化していないディスクイメージ: {found.file}")
    return mount


def default_image_file(mount: Path, home: Path) -> Path:
    """イメージのファイルの既定の場所（ホームの直下）。"""
    return home / f"{mount.name}.sparseimage"


def commands_text(mount: Path, image: Path) -> str:
    """人間が実行する命令（作る・開く・閉じる）。"""
    file = quote(str(image))
    return "\n".join(
        [
            "# 人間が、ターミナルで実行する。パスフレーズはターミナルで聞かれる（画面に出ない）。",
            "# パスフレーズは、キーチェーンにも、ほかのファイルにも保存しない。失うと、中の物は",
            "# 読めない（バックアップは無い。D71 第3.12節の 8）。",
            "",
            "# 1. 作る（1 回だけ。APFS・AES-256・使った分だけ大きくなる形式）",
            f"hdiutil create -size {MAX_SIZE} -type SPARSE -fs APFS -encryption AES-256 -stdinpass"
            f" -volname {quote(mount.name)} {file}",
            "",
            "# 2. 暗号化されているかを見る（encrypted: YES と出る）",
            f"hdiutil isencrypted {file}",
            "",
            f"# 3. 開く（{mount} に現れる）。作った直後に 1 回、閉じて開き直し、",
            "#    パスフレーズで開けることを確かめてから、封印の物を写す",
            f"hdiutil attach -stdinpass -nobrowse {file}",
            "",
            "# 4. 閉じる（使い終わったら必ず）",
            f"hdiutil detach {quote(str(mount))}",
        ]
    )
