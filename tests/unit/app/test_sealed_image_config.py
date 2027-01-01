"""封印のデータを入れるディスクイメージの開く場所の設定（D71 第3.12節の 1・4、D71-8 = A）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.sealed_image import SEALED_IMAGE_PATH, load_sealed_mount


def _write(root: Path, text: str) -> Path:
    path = root / SEALED_IMAGE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return root


def test_a_missing_or_empty_setting_means_undecided(tmp_path: Path) -> None:
    assert load_sealed_mount(tmp_path) is None
    for value in ("null", '""'):
        assert load_sealed_mount(
            _write(tmp_path, f"schema_version: 1\nmount_point: {value}\n")
        ) is (None)


def test_the_mount_point_is_one_name_under_volumes(tmp_path: Path) -> None:
    _write(tmp_path, "schema_version: 1\nmount_point: /Volumes/artificial-name\n")
    assert load_sealed_mount(tmp_path) == Path("/Volumes/artificial-name")


@pytest.mark.parametrize(
    "text",
    [
        "schema_version: 1\n",
        "schema_version: 2\nmount_point: /Volumes/a\n",
        "schema_version: 1\nmount_point: /Volumes/a\nextra: 1\n",
        "schema_version: 1\nmount_point: /Volumes\n",
        "schema_version: 1\nmount_point: /Volumes/\n",
        "schema_version: 1\nmount_point: /Volumes/..\n",
        "schema_version: 1\nmount_point: /Volumes/a/b\n",
        "schema_version: 1\nmount_point: /Volumes/a b\n",
        'schema_version: 1\nmount_point: "/Volumes/a\\n"\n',
        "schema_version: 1\nmount_point: /Users/a\n",
        "schema_version: 1\nmount_point: Volumes/a\n",
        "[]\n",
    ],
)
def test_any_other_shape_is_an_error_not_undecided(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        load_sealed_mount(_write(tmp_path, text))


def test_the_setting_of_the_repository_can_be_read() -> None:
    root = Path(__file__).resolve().parents[3]
    assert (root / SEALED_IMAGE_PATH).is_file()
    mount = load_sealed_mount(root)
    assert mount is None or mount.parent == Path("/Volumes")
