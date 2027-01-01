"""封印のデータを入れる、暗号化したディスクイメージの開く場所の設定（D71 第3.12節、D71-8 = A）。

設定は `configs/sealed/disk_image.yaml` の 1 つだけ（版管理。人間の PR の merge で変える）。

- `mount_point: /Volumes/<名前>`: イメージを開くと現れる場所。最終検証は、幅の表の封印の部分の
  フォルダがリンクのとき、リンクを解いた先がこの場所の下のときだけ読む。
- `mount_point: null`（空の文字列も同じ）・ファイルが無い: 決まっていない。リンクは全部断る。

形の違う値は `ConfigError`（決まっていないとは読み替えない）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate

__all__ = ["SEALED_IMAGE_PATH", "load_sealed_mount"]

#: 設定の保存先（リポジトリのルートディレクトリからの相対パス）。
SEALED_IMAGE_PATH: Final = Path("configs") / "sealed" / "disk_image.yaml"

#: この実装が読む設定の形式版。
SEALED_IMAGE_SCHEMA_VERSION: Final = 1

#: 開く場所の形。`/Volumes/` の直下の 1 つの名前だけ（空白・`/`・`..` を含まない）。
_MOUNT_POINT: Final = re.compile(r"/Volumes/[A-Za-z0-9][A-Za-z0-9._-]{0,62}")


class _ImageModel(StrictModel):
    schema_version: int
    mount_point: str | None


def load_sealed_mount(repo_root: Path) -> Path | None:
    """イメージの開く場所（決まっていなければ `None`。形の誤りは `ConfigError`）。"""
    path = Path(repo_root) / SEALED_IMAGE_PATH
    if not (path.exists() or path.is_symlink()):
        return None
    model = validate(_ImageModel, load_yaml_mapping(path), path)
    require_schema_version(model.schema_version, SEALED_IMAGE_SCHEMA_VERSION, path)
    if not model.mount_point:
        return None
    if not _MOUNT_POINT.fullmatch(model.mount_point):
        raise ConfigError(
            f"{path}: `mount_point` は /Volumes/<名前>（英数字・`.`・`_`・`-`）か null"
        )
    return Path(model.mount_point)
