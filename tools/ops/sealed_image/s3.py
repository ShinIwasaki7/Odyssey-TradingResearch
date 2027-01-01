"""S3 の `sealed/` の一覧と、手元の封印の物の照合（D71 第3.12節の 6）。**AWS を呼ばない。**

人間が保存した一覧（`aws s3api list-objects-v2` の出力）と、2026-12 の移行の一覧
（`migration/<日時>/inventory.json`）の SHA-256 を、手元のファイルから計算した値と比べる。イメージが
開いていれば、イメージの中も手元として見る。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from shlex import quote
from typing import Any, Final

from tools.ops.sealed_image.copying import file_sha256, inside
from tools.ops.sealed_image.places import SealedImageError, checked_name, local_path

__all__ = ["Comparison", "compare", "download_commands", "listing_command", "read_listing"]

#: 封印の場所の物の名前の頭（ADR-0050 第2項の 1）。
SEALED_PREFIX: Final = "sealed/"


@dataclass(frozen=True, slots=True)
class Comparison:
    """照合の結果（名前だけ）。"""

    same: tuple[str, ...]
    #: S3 にしか無い物。
    only_on_s3: tuple[str, ...]
    #: 大きさか SHA-256 が違う物。
    different: tuple[str, ...]
    #: 移行の一覧に SHA-256 が無く、大きさが同じことしか確かめられない物。
    unconfirmed: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """全部が手元にあり、SHA-256 まで同じか（確かめられない物は、合格と数えない）。"""
        return not (self.only_on_s3 or self.different or self.unconfirmed)


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SealedImageError(f"一覧を読めない（{type(error).__name__}）: {path}") from error


def read_listing(path: Path) -> dict[str, int]:
    """S3 の一覧（物の名前 → 大きさ）。`sealed/` の外の物・続きのある一覧は誤りとして止める。"""
    payload = _load(path)
    if not isinstance(payload, dict) or payload.get("NextToken") or payload.get("IsTruncated"):
        raise SealedImageError(f"S3 の一覧の全部でない: {path}")
    found: dict[str, int] = {}
    for item in payload.get("Contents") or []:
        try:
            key, size = str(item["Key"]), int(item["Size"])
        except (KeyError, TypeError, ValueError) as error:
            raise SealedImageError(f"S3 の一覧の形が想定と違う: {path}") from error
        if not key.startswith(SEALED_PREFIX):
            raise SealedImageError(f"{SEALED_PREFIX} の外の物が一覧にある: {key}")
        if key.endswith("/") and size == 0:
            continue  # コンソールが作る、フォルダの印
        checked_name(key.removeprefix(SEALED_PREFIX))
        found[key] = size
    if not found:
        raise SealedImageError(f"S3 の一覧が空（保存し直して確かめる）: {path}")
    return found


def _recorded_hashes(paths: Sequence[Path]) -> dict[str, set[str]]:
    """移行の一覧に書いてある、物の名前 → SHA-256（複数の一覧にあれば全部）。"""
    found: dict[str, set[str]] = {}
    for path in paths:
        payload = _load(path)
        try:
            for item in payload["entries"]:
                found.setdefault(str(item["key"]), set()).add(str(item["sha256"]))
        except (KeyError, TypeError) as error:
            raise SealedImageError(f"移行の一覧の形が想定と違う: {path}") from error
    return found


def compare(
    listing: dict[str, int],
    inventories: Sequence[Path],
    *,
    repo: Path,
    home: Path,
    mount: Path | None,
) -> Comparison:
    """S3 の一覧の 1 つずつを、手元（イメージの中と元の場所）と比べる。"""
    recorded = _recorded_hashes(inventories)
    same: list[str] = []
    only: list[str] = []
    different: list[str] = []
    unconfirmed: list[str] = []
    for key, size in sorted(listing.items()):
        name = key.removeprefix(SEALED_PREFIX)
        places = [local_path(name, repo=repo, home=home)]
        if mount is not None:
            places.insert(0, inside(mount, name))
        place = next((item for item in places if item.is_file()), None)
        if place is None:
            only.append(key)
            continue
        found_size, digest = file_sha256(place)
        hashes = recorded.get(key)
        if found_size != size or (hashes is not None and hashes != {digest}):
            different.append(key)
        elif hashes is None:
            unconfirmed.append(key)
        else:
            same.append(key)
    return Comparison(tuple(same), tuple(only), tuple(different), tuple(unconfirmed))


def listing_command(bucket: str, out: Path) -> str:
    """S3 の一覧を保存する命令（人間が実行する）。"""
    return (
        f"aws s3api list-objects-v2 --bucket {quote(bucket)} --prefix {SEALED_PREFIX}"
        f" --output json --profile <読むだけの権限のプロファイル> > {quote(str(out))}"
    )


def download_commands(keys: Sequence[str], *, bucket: str, mount: Path) -> list[str]:
    """S3 にしか無い物を、イメージの中へ直接下ろす命令（人間が、イメージを開いて実行する）。"""
    return [
        f"aws s3 cp {quote(f's3://{bucket}/{key}')}"
        f" {quote(str(inside(mount, key.removeprefix(SEALED_PREFIX))))}"
        " --profile <読むだけの権限のプロファイル>"
        for key in keys
    ]
