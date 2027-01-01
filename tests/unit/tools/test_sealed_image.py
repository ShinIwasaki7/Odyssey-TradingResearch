"""封印のデータを暗号化したディスクイメージに置くツール（D71 第3.12節）。

ファイルはすべて人工の短い文で、一時フォルダの中だけを使う。ディスクイメージは作らず、開いているかを
読む関数を人工の物に差し替える。本物の `data/`・ホームのフォルダ・AWS には触れない。
"""

from __future__ import annotations

import json
import plistlib
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest

from tools.ops.sealed_image import cli
from tools.ops.sealed_image.copying import RECORD_FILE, file_sha256, load_record
from tools.ops.sealed_image.image import AttachedImage, attached_image
from tools.ops.sealed_image.places import SealedImageError, checked_name, unit_for

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
SNAPSHOT: Final = "a" * 64
SWAP: Final = "b" * 64
SPREAD: Final = "c" * 64
SERIES: Final = f"data/snapshots/{SNAPSHOT}/USDJPY_1m_bid"
MARKET: Final = "data/raw/market/USDJPY_1h_merged.csv"
SPREAD_SEALED: Final = f"data/spread_tables/{SPREAD}/sealed"
TRACKED: Final = (
    f"data/snapshots/{SNAPSHOT}/manifest.json",
    f"data/swap_tables/{SWAP}/manifest.json",
    f"data/spread_tables/{SPREAD}/manifest.json",
    "data/raw/market/refill/r1/refill_manifest.json",
    "data/swap_discrepancy/inputs/tfx/t1/manifest.json",
)
#: 入れるはずの物（名前 → リンクにするか）。
EXPECTED: Final = {
    "data/raw/market/USDJPY_1h_merged.csv": False,
    "data/raw/market/refill/r1/_ticks": False,
    "data/raw/market/refill/r1/bars.csv": False,
    "data/raw/oanda": True,
    "data/raw/oanda_mt5/2026-10-16/USDJPY/USDJPY_2024-01_m1.csv.gz": False,
    "data/raw/oanda_mt5_probe": True,
    "data/raw/oanda_mt5_sealed": True,
    "data/raw/oanda_swap": True,
    f"{SERIES}/HOLDOUT_SINCE_2024": True,
    f"{SERIES}/LEGACY_HOLDOUT": True,
    SPREAD_SEALED: True,
    f"data/swap_tables/{SWAP}/sealed": True,
    "data/swap_tables/_measure": True,
    "data/swap_discrepancy/inputs/tfx/t1/table.csv": False,
    "data/new_store": True,
    "home/odyssey_d50_spread": True,
}


def _put(root: Path, name: str, text: str | None = None) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or f"artificial {name}", encoding="utf-8")
    return path


@dataclass
class _World:
    repo: Path
    home: Path
    mount: Path
    encrypted: bool = True
    attached: bool = True

    def reader(self, mount: Path) -> AttachedImage | None:
        assert mount == self.mount
        return AttachedImage("artificial.sparseimage", self.encrypted) if self.attached else None

    def run(self, *argv: str, **options: Any) -> int:
        return cli.main(
            ["--repo-root", str(self.repo), "--home", str(self.home), *argv],
            reader=self.reader,
            **options,
        )

    def tree(self) -> dict[str, str]:
        """リポジトリの `data/` とホームの全部（リンクは指す先）。"""
        return {
            str(path): str(path.readlink()) if path.is_symlink() else path.read_text()
            for root in (self.repo / "data", self.home)
            for path in sorted(root.rglob("*"))
            if path.is_symlink() or path.is_file()
        }


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    made = _World(tmp_path / "repo", tmp_path / "home", tmp_path / "image")
    made.mount.mkdir()
    for name in TRACKED:
        _put(made.repo, name)
    _put(
        made.repo,
        f"data/swap_tables/{SWAP}/manifest.json",
        json.dumps({"table": {"file": "table.csv", "last_date": "2023-12-29"}}),
    )
    for name in (
        f"{SERIES}/RESEARCH_HISTORY/bars.parquet",
        f"{SERIES}/HOLDOUT_SINCE_2024/20300107T0000Z/bars.parquet",
        f"{SERIES}/LEGACY_HOLDOUT/bars.parquet",
        f"data/swap_tables/{SWAP}/table.csv",
        f"data/swap_tables/{SWAP}/check_report.html",
        f"data/swap_tables/{SWAP}/sealed/USDJPY/one.csv",
        "data/swap_tables/_measure/m1/measure.html",
        f"data/spread_tables/{SPREAD}/table.csv",
        f"data/spread_tables/{SPREAD}/correction.json",
        f"{SPREAD_SEALED}/USDJPY/HOLDOUT_SINCE_2024/20300107T0000Z.csv",
        f"{SPREAD_SEALED}/USDJPY/FORWARD_HOLDOUT/20300114T0000Z.csv",
        "data/raw/oanda_mt5_sealed/2030-01-01/USDJPY/one.csv.gz",
        "data/raw/oanda_mt5_sealed/2030-01-01/manifest.json",
        "data/raw/oanda_mt5/2026-10-16/manifest.json",
        "data/raw/oanda_mt5/2026-10-16/USDJPY/USDJPY_2023-12_m1.csv.gz",
        "data/raw/oanda_mt5/2026-10-16/USDJPY/USDJPY_2024-01_m1.csv.gz",
        "data/raw/oanda_mt5_probe/2026-10-15/one.json",
        "data/raw/oanda_swap/2030-01-01/one.csv",
        "data/raw/oanda/USDJPY/one.csv",
        MARKET,
        "data/raw/market/refill/r1/bars.csv",
        "data/raw/market/refill/r1/_ticks/one.bi5",
        "data/swap_discrepancy/inputs/tfx/t1/table.csv",
        "data/new_store/deep/one.bin",
        "data/.DS_Store",
        "data/raw/oanda/.DS_Store",
    ):
        _put(made.repo, name)
    (made.repo / "data/new_store/empty").mkdir()
    _put(made.home, "odyssey_d50_spread/sealed/one.csv")
    monkeypatch.setattr(cli, "tracked_files", lambda repo: frozenset(TRACKED))
    monkeypatch.setattr(cli, "load_sealed_mount", lambda repo: made.mount)
    return made


# --- (a) 一覧 --------------------------------------------------------------------------------


def _listed(world: _World, tmp_path: Path) -> dict[str, Any]:
    out = tmp_path / "list.json"
    out.unlink(missing_ok=True)
    world.run("list", "--json", str(out))
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_everything_that_is_not_confirmed_goes_into_the_image(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = world.tree()
    assert world.run("list") == 0
    payload = _listed(world, tmp_path)
    assert {item["name"]: item["linked"] for item in payload["units"]} == EXPECTED
    assert payload["stops"] == []
    assert world.tree() == before
    printed = capsys.readouterr().out
    assert "artificial data/" not in printed  # 中身は出さない
    assert "研究期間の区分" in printed


@pytest.mark.parametrize(
    "name",
    [
        f"{SERIES}/UNKNOWN_CLASS/bars.parquet",
        f"{SERIES}/loose.parquet",
        f"data/snapshots/{SNAPSHOT}/notes.csv",
        f"data/spread_tables/{SPREAD}/other.csv",
        f"data/spread_tables/{SPREAD}/more/one.csv",
        f"data/spread_tables/{'d' * 64}/table.csv",
        f"data/swap_tables/{'d' * 64}/table.csv",
    ],
)
def test_an_unconfirmed_file_where_research_reads_stops_the_copy(
    world: _World, tmp_path: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _put(world.repo, name)
    assert world.run("list") == 1
    assert len(_listed(world, tmp_path)["stops"]) == 1
    assert world.run("copy") == 2
    assert "何も写していない" in capsys.readouterr().err
    assert list(world.mount.iterdir()) == []


@pytest.mark.parametrize("last", ["2024-01-01", "not a date", None])
def test_a_swap_table_is_research_only_by_its_tracked_record(
    world: _World, tmp_path: Path, last: str | None
) -> None:
    _put(
        world.repo,
        f"data/swap_tables/{SWAP}/manifest.json",
        json.dumps({"table": {"file": "table.csv", "last_date": last}}),
    )
    (stop,) = _listed(world, tmp_path)["stops"]
    assert stop["name"] == f"data/swap_tables/{SWAP}/table.csv"


def test_a_tracked_file_in_a_sealed_folder_stops(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracked = {*TRACKED, "data/raw/oanda/USDJPY/one.csv"}
    monkeypatch.setattr(cli, "tracked_files", lambda repo: frozenset(tracked))
    (stop,) = _listed(world, tmp_path)["stops"]
    assert stop["name"] == "data/raw/oanda"


def test_names_cannot_leave_the_two_places() -> None:
    for name in ("data", "runs/one", "data/../x", "/data/x", "data//x", "home/./x", ""):
        with pytest.raises(SealedImageError):
            checked_name(name)
    assert unit_for(f"{SERIES}/FORWARD_HOLDOUT/w/bars.parquet").name == f"{SERIES}/FORWARD_HOLDOUT"
    assert unit_for(MARKET).linked is False


# --- (b) 命令とイメージの検査 -----------------------------------------------------------------


def test_the_commands_make_an_encrypted_image_without_the_keychain(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("commands") == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line[:1] not in ("", "#")]
    create = lines[0].split()
    assert create[:2] == ["hdiutil", "create"]
    for option, value in (("-encryption", "AES-256"), ("-fs", "APFS"), ("-type", "SPARSE")):
        assert create[create.index(option) + 1] == value
    assert all("-stdinpass" in line for line in lines if line.split()[1] in ("create", "attach"))
    assert [line.split()[1] for line in lines] == ["create", "isencrypted", "attach", "detach"]


def test_the_attached_image_is_read_from_hdiutil(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "images": [
            {"image-path": "other.dmg", "system-entities": [{"dev-entry": "/dev/disk8"}]},
            {
                "image-path": "one.sparseimage",
                "image-encrypted": True,
                "system-entities": [{"mount-point": "/Volumes/one"}],
            },
            {"image-path": "two.dmg", "system-entities": [{"mount-point": "/Volumes/two"}]},
        ]
    }

    def run(command: list[str], **_options: Any) -> subprocess.CompletedProcess[bytes]:
        assert command[1:] == ["info", "-plist"]
        return subprocess.CompletedProcess(command, 0, stdout=plistlib.dumps(payload))

    monkeypatch.setattr(subprocess, "run", run)
    assert attached_image(Path("/Volumes/one")) == AttachedImage("one.sparseimage", True)
    assert attached_image(Path("/Volumes/two")) == AttachedImage("two.dmg", False)
    assert attached_image(Path("/Volumes/three")) is None


@pytest.mark.parametrize("case", ["undecided", "closed", "plain_folder", "not_encrypted", "link"])
@pytest.mark.parametrize("command", [("copy",), ("link",), ("replace", "--unit", SPREAD_SEALED)])
def test_nothing_is_done_unless_an_encrypted_image_is_open(
    world: _World, monkeypatch: pytest.MonkeyPatch, case: str, command: tuple[str, ...]
) -> None:
    assert world.run("copy") == 0
    if case == "undecided":
        monkeypatch.setattr(cli, "load_sealed_mount", lambda repo: None)
    elif case == "closed":
        shutil.rmtree(world.mount)
    elif case == "plain_folder":
        world.attached = False
    elif case == "not_encrypted":
        world.encrypted = False
    else:
        world.mount.rename(world.mount.with_name("real"))
        world.mount.symlink_to(world.mount.with_name("real"))
    before = world.tree()
    assert world.run(*command, ask=_never, interactive=True) == 2
    assert world.tree() == before


def _never(prompt: str) -> str:
    raise AssertionError(f"承認を聞いてはいけない: {prompt}")


# --- (c) 写しと照合 ---------------------------------------------------------------------------


def test_the_copy_keeps_the_originals_and_matches_them(world: _World) -> None:
    before = world.tree()
    assert world.run("copy") == 0
    assert world.tree() == before
    record = load_record(world.mount)
    assert record is not None and {unit.name for unit in record.units} == set(EXPECTED)
    for item in record.files:
        base = world.home if item.name.startswith("home/") else world.repo
        source = base / item.name.removeprefix("home/")
        assert (
            file_sha256(source) == (item.size, item.sha256) == file_sha256(world.mount / item.name)
        )
    assert not list(world.mount.rglob(".DS_Store"))
    assert world.run("copy") == 0  # もう一度実行しても同じ
    assert world.run("verify") == 0


@pytest.mark.parametrize("command", ["copy", "verify"])
def test_a_copy_that_differs_stops_and_is_not_overwritten(
    world: _World, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("copy") == 0
    record = (world.mount / RECORD_FILE).read_bytes()
    damaged = world.mount / MARKET
    damaged.write_text("damaged", encoding="utf-8")
    assert world.run(command) == 2
    assert "合わない" in capsys.readouterr().err
    assert damaged.read_text(encoding="utf-8") == "damaged"
    assert (world.mount / RECORD_FILE).read_bytes() == record


def test_a_file_lost_from_the_image_is_noticed(world: _World) -> None:
    assert world.run("copy") == 0
    (world.mount / MARKET).unlink()
    assert world.run("verify") == 2
    (world.repo / MARKET).unlink()  # 元も無ければ、写し直しでは戻らない
    assert world.run("copy") == 2


def test_a_link_inside_a_source_stops_the_copy(world: _World) -> None:
    (world.repo / "data/raw/oanda/USDJPY/link.csv").symlink_to(world.repo / MARKET)
    assert world.run("copy") == 2


# --- (d) S3 との照合 --------------------------------------------------------------------------


def _s3(world: _World, tmp_path: Path, names: list[str], *, hashed: list[str]) -> list[str]:
    listing = tmp_path / "listing.json"
    contents = []
    entries = []
    for name in names:
        path = world.repo / name
        size, digest = file_sha256(path) if path.exists() else (5, "0" * 64)
        contents.append({"Key": f"sealed/{name}", "Size": size})
        if name in hashed:
            entries.append({"key": f"sealed/{name}", "sha256": digest})
    listing.write_text(json.dumps({"Contents": contents}), encoding="utf-8")
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return ["compare-s3", "--listing", str(listing), "--inventory", str(inventory)]


def test_s3_is_complete_only_when_every_hash_matches(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["data/raw/oanda/USDJPY/one.csv", MARKET]
    assert world.run(*_s3(world, tmp_path, names, hashed=names)) == 0
    # SHA-256 の記録が無い物は、大きさが同じでも合格と数えない。
    assert world.run(*_s3(world, tmp_path, names, hashed=names[:1])) == 1
    # 中身が違う（大きさは同じ）。
    argv = _s3(world, tmp_path, names, hashed=names)
    text = (world.repo / MARKET).read_text(encoding="utf-8")
    (world.repo / MARKET).write_text(text.upper(), encoding="utf-8")
    capsys.readouterr()
    assert world.run(*argv) == 1
    assert "違う物: 1 件" in capsys.readouterr().out


def test_an_object_only_on_s3_is_downloaded_into_the_image_by_the_human(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("copy") == 0
    only = "data/raw/oanda_mt5_sealed/2029-01-01/USDJPY/only.csv.gz"
    argv = _s3(world, tmp_path, [MARKET, only], hashed=[MARKET, only])
    capsys.readouterr()
    assert world.run(*argv) == 1
    printed = capsys.readouterr().out
    assert "S3 にしか無い物: 1 件" in printed
    assert f"aws s3 cp s3://odyssey-research-bucket/sealed/{only} {world.mount / only}" in printed
    # 人間が下ろした後: 一覧に足され、手元として見つかる。
    body = _put(world.mount, only)
    inventory = tmp_path / "inventory.json"
    size, digest = file_sha256(body)
    inventory.write_text(
        json.dumps({"entries": [{"key": f"sealed/{only}", "sha256": digest}]}), encoding="utf-8"
    )
    listing = tmp_path / "listing.json"
    listing.write_text(
        json.dumps({"Contents": [{"Key": f"sealed/{only}", "Size": size}]}), encoding="utf-8"
    )
    assert world.run("copy") == 0
    record = load_record(world.mount)
    assert record is not None and only in {item.name for item in record.files}
    assert {unit.name for unit in record.units} == set(EXPECTED)
    assert world.run(*argv) == 0


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        "{}",
        '{"Contents": [{"Key": "data/x/y", "Size": 1}]}',
        '{"Contents": [{"Key": "sealed/data/../x", "Size": 1}]}',
        '{"Contents": [{"Key": "sealed/data/x/y", "Size": 1}], "NextToken": "more"}',
    ],
)
def test_a_listing_that_cannot_be_trusted_is_an_error(
    world: _World, tmp_path: Path, payload: str
) -> None:
    listing = tmp_path / "listing.json"
    listing.write_text(payload, encoding="utf-8")
    assert world.run("compare-s3", "--listing", str(listing)) == 2


def test_the_s3_command_is_only_printed(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("s3-commands", "--out", str(tmp_path / "out.json")) == 0
    printed = capsys.readouterr().out
    assert "aws s3api list-objects-v2" in printed and "--prefix sealed/" in printed
    assert not (tmp_path / "out.json").exists()


# --- (e) リンク ------------------------------------------------------------------------------


def _new_machine(world: _World) -> None:
    """引っ越した後のマシン: イメージに入れた物が、元の場所に無い。"""
    record = load_record(world.mount)
    assert record is not None
    for unit in record.units:
        base = world.home if unit.name.startswith("home/") else world.repo
        path = base / unit.name.removeprefix("home/")
        if unit.folder:
            shutil.rmtree(path)
        else:
            path.unlink()


def test_links_are_made_where_nothing_is(world: _World) -> None:
    assert world.run("copy") == 0
    _new_machine(world)
    shutil.rmtree(world.repo / "data/raw")  # 親のフォルダも無い
    assert world.run("link") == 0
    for name, linked in EXPECTED.items():
        base = world.home if name.startswith("home/") else world.repo
        path = base / name.removeprefix("home/")
        assert path.is_symlink() is linked
        if linked:
            assert path.resolve() == (world.mount / name).resolve() and path.is_dir()
    assert world.run("link") == 0  # もう一度実行しても同じ
    assert world.run("status") == 0


@pytest.mark.parametrize("case", ["real_folder", "elsewhere", "linked_parent"])
def test_no_link_is_made_when_one_place_is_taken(
    world: _World, tmp_path: Path, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("copy") == 0
    _new_machine(world)
    place = world.repo / SPREAD_SEALED
    if case == "real_folder":
        place.mkdir()
    elif case == "elsewhere":
        place.symlink_to(tmp_path / "elsewhere")
    else:
        place.parent.rename(tmp_path / "moved")
        place.parent.symlink_to(tmp_path / "moved")
    before = world.tree()
    assert world.run("link") == 2
    assert "何も変えていない" in capsys.readouterr().err
    assert world.tree() == before


# --- (f) 元を消してリンクに置き換える ----------------------------------------------------------


class _Human:
    """承認を打つ人間の代わり（`{code}` は、聞かれた文の中の打つ文字）。"""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.asked: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.answer.format(code=prompt.split("、")[1].split(" ")[0])


def test_the_original_is_removed_only_after_the_approval(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("copy") == 0
    before = world.tree()
    command = ("replace", "--unit", SPREAD_SEALED)
    for answer in ("", "yes", "y", "{code}x"):
        assert world.run(*command, ask=_Human(answer), interactive=True) == 1
        assert world.tree() == before
    # 端末でなければ（プログラムやエージェント）、承認を聞かずに断る。
    assert world.run(*command, ask=_never, interactive=False) == 2
    assert world.tree() == before
    capsys.readouterr()
    assert world.run(*command, ask=_Human("{code}"), interactive=True) == 0
    printed = capsys.readouterr().out
    place = world.repo / SPREAD_SEALED
    assert place.is_symlink() and place.resolve() == (world.mount / SPREAD_SEALED).resolve()
    (one, *_rest) = sorted(place.rglob("*.csv"))
    assert file_sha256(one)[1] in printed  # 一覧に名前・大きさ・SHA-256 が出る
    # ほかの物は変わらない。
    after = world.tree()
    assert {key: value for key, value in before.items() if SPREAD_SEALED not in key} == {
        key: value for key, value in after.items() if SPREAD_SEALED not in key
    }


@pytest.mark.parametrize("case", ["extra", "changed", "image_changed", "unlisted", "unlinked"])
def test_nothing_is_removed_when_the_copy_does_not_match(world: _World, case: str) -> None:
    assert world.run("copy") == 0
    unit = SPREAD_SEALED
    inner = f"{SPREAD_SEALED}/USDJPY/FORWARD_HOLDOUT/20300114T0000Z.csv"
    if case == "extra":
        _put(world.repo, f"{SPREAD_SEALED}/extra.csv")
    elif case == "changed":
        _put(world.repo, inner, "changed")
    elif case == "image_changed":
        _put(world.mount, inner, "changed")
    elif case == "unlisted":
        unit = f"data/spread_tables/{'d' * 64}/sealed"
        _put(world.repo, f"{unit}/one.csv")
    else:
        unit = MARKET
    before = world.tree()
    assert world.run("replace", "--unit", unit, ask=_never, interactive=True) == 2
    assert world.tree() == before


def _parent_into_image(world: _World, parent: str) -> None:
    """元の途中のフォルダを消して、イメージの中の同じ名前の場所を指すリンクにする。"""
    shutil.rmtree(world.repo / parent)
    (world.repo / parent).symlink_to(world.mount / parent, target_is_directory=True)


@pytest.mark.parametrize("parent", [f"data/spread_tables/{SPREAD}", "data/spread_tables", "data"])
@pytest.mark.parametrize("when", ["before_the_list", "after_the_list"])
def test_a_linked_parent_never_removes_the_only_copy(
    world: _World, parent: str, when: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """途中のフォルダがイメージの中を指すと、元と写しが同じ物になる。消すと写しが無くなる。"""
    assert world.run("copy") == 0
    image = {path: path.read_bytes() for path in world.mount.rglob("*") if path.is_file()}

    class _Late(_Human):
        def __call__(self, prompt: str) -> str:
            _parent_into_image(world, parent)
            return super().__call__(prompt)

    if when == "before_the_list":
        _parent_into_image(world, parent)
        ask: Any = _never
    else:
        ask = _Late("{code}")
    capsys.readouterr()
    assert world.run("replace", "--unit", SPREAD_SEALED, ask=ask, interactive=True) == 2
    assert "途中のフォルダがリンク" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in world.mount.rglob("*") if path.is_file()} == image


def test_an_original_inside_the_image_or_the_same_file_is_never_removed(world: _World) -> None:
    assert world.run("copy") == 0
    # リポジトリそのものがイメージの中にある（途中のリンクは無い）。
    inner = _World(world.mount, world.home, world.mount)
    before = {path: path.read_bytes() for path in world.mount.rglob("*") if path.is_file()}
    assert inner.run("replace", "--unit", SPREAD_SEALED, ask=_never, interactive=True) == 2
    # 元が、イメージの中のファイルと同じ実体（ハードリンク）。
    file = f"{SPREAD_SEALED}/USDJPY/FORWARD_HOLDOUT/20300114T0000Z.csv"
    (world.repo / file).unlink()
    (world.repo / file).hardlink_to(world.mount / file)
    assert world.run("replace", "--unit", SPREAD_SEALED, ask=_never, interactive=True) == 2
    assert (world.repo / file).is_file()
    assert {path: path.read_bytes() for path in world.mount.rglob("*") if path.is_file()} == before


def test_a_change_after_the_list_was_shown_removes_nothing(world: _World) -> None:
    assert world.run("copy") == 0

    class _Slow(_Human):
        def __call__(self, prompt: str) -> str:
            _put(world.repo, f"{SPREAD_SEALED}/late.csv")
            return super().__call__(prompt)

    before = world.tree()
    assert world.run("replace", "--unit", SPREAD_SEALED, ask=_Slow("{code}"), interactive=True) == 2
    after = world.tree()
    assert {key: after[key] for key in before} == before


def test_an_interrupted_removal_can_be_continued(world: _World) -> None:
    assert world.run("copy") == 0
    (first, *_rest) = sorted((world.repo / SPREAD_SEALED).rglob("*.csv"))
    first.unlink()  # 途中まで消して止まった
    command = ("replace", "--unit", SPREAD_SEALED)
    assert world.run(*command, ask=_Human("{code}"), interactive=True) == 0
    assert (world.repo / SPREAD_SEALED).is_symlink()
    assert world.run("verify") == 0


# --- (g) 状態 --------------------------------------------------------------------------------


def test_the_status_names_what_is_left_outside_and_broken_links(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("copy") == 0
    assert world.run("status") == 1  # 元が残っている
    assert f"  {SPREAD_SEALED}" in capsys.readouterr().out
    _new_machine(world)
    assert world.run("link") == 0
    assert world.run("status") == 0
    # 閉じている: リンクの先が無いのは、直す物ではない。
    world.mount.rename(tmp_path / "closed")
    capsys.readouterr()
    assert world.run("status") == 0
    assert "閉じている" in capsys.readouterr().out
    (tmp_path / "closed").rename(world.mount)
    # 開いているのに先が無い・ほかの場所を指すリンク。
    shutil.rmtree(world.mount / SPREAD_SEALED)
    other = world.repo / "data/raw/oanda"
    other.unlink()
    other.symlink_to(tmp_path)
    assert world.run("status") == 1
    assert "直す物: 2 件" in capsys.readouterr().out


# --- Claude に読ませない設定（基準4） -----------------------------------------------------------

#: 固定の規則で書けないので、設定では断れない物（D71 第7.3節の 78 に書いてある）。
NOT_DENIED: Final = {
    "data/raw/oanda_mt5/2026-10-16/USDJPY/USDJPY_2024-01_m1.csv.gz",
    "data/new_store",
}


def _deny_rules() -> list[str]:
    settings = json.loads((REPO_ROOT / ".claude/settings.json").read_text(encoding="utf-8"))
    return [str(rule) for rule in settings["permissions"]["deny"]]


def _denied(path: str) -> bool:
    """`Read(//…)` の断りに当たるか（`**` はフォルダをまたぎ、`*` はまたがない）。"""
    marks = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    for rule in _deny_rules():
        if rule.startswith("Read(//"):
            pattern = "".join(
                marks.get(part, re.escape(part))
                for part in re.split(r"(\*\*/|\*\*|\*)", rule.removeprefix("Read(/")[:-1])
            )
            if re.fullmatch(pattern, path):
                return True
    return False


def test_what_the_tool_puts_into_the_image_is_what_claude_cannot_read(
    world: _World, tmp_path: Path
) -> None:
    """入れる物の決め方と、設定の断りが食い違わない（漏れる物は、上の一覧だけ）。"""
    for name in (
        "data/swap_tables/_failed/f1/check_report.html",
        "data/swap_tables/.staging-x-1/table.csv",
        "data/spread_tables/.staging-x-1/other.csv",
        "data/swap_discrepancy/_staging/s1/one.csv",
        "data/swap_discrepancy/measure/m1/report.html",
        "data/raw/tfx_click365/2026-12-02/one.csv",
        "data/raw/bis_cbpol/2026-12-02/one.csv",
        "data/raw/oanda_csv_check/2026-10-16/one.csv",
        "data/raw/histdata/USDJPY/one.csv",
        "data/raw/market/notes.txt",
        f"data/snapshots/_pending/{SNAPSHOT}/USDJPY_1m_bid/FORWARD_HOLDOUT/w/bars.parquet",
    ):
        _put(world.repo, name)
    readable = set()
    for unit in _listed(world, tmp_path)["units"]:
        name = unit["name"]
        in_home = name.startswith("home/")
        root = world.home if in_home else world.repo
        top = root / name.removeprefix("home/")
        real = Path(
            "/Users/sanchez" if in_home else "/Users/sanchez/Desktop/Odyssey-TradingResearch"
        )
        for file in (
            [path for path in top.rglob("*") if path.is_file()] if unit["folder"] else [top]
        ):
            if not _denied(str(real / file.relative_to(root))):
                readable.add(name)
    assert readable == NOT_DENIED


def test_claude_cannot_run_the_command_that_removes_the_originals() -> None:
    assert "Bash(*tools.ops.sealed_image*replace*)" in _deny_rules()


@pytest.mark.parametrize(
    "path",
    [
        "/Volumes/any-name/data/raw/oanda/x.csv",
        *(
            f"/Users/sanchez/Desktop/Odyssey-TradingResearch/{name}"
            for name in (
                "data/raw/oanda_mt5_sealed/2030-01-01/USDJPY/x.csv.gz",
                "data/raw/oanda_swap/2030-01-01/x.csv",
                "data/raw/oanda/USDJPY/x.csv",
                "data/raw/histdata/USDJPY/x.csv",
                MARKET,
                "data/raw/oanda_mt5_probe/2026-10-15/x.json",
                f"{SERIES}/HOLDOUT_SINCE_2024/20300107T0000Z/bars.parquet",
                f"{SERIES}/FORWARD_HOLDOUT/20300107T0000Z/bars.parquet",
                f"{SERIES}/LEGACY_HOLDOUT/bars.parquet",
                f"{SERIES}/QUARANTINED_UNASSIGNED/bars.parquet",
                f"{SPREAD_SEALED}/USDJPY/x.csv",
                f"data/swap_tables/{SWAP}/sealed/USDJPY/x.csv",
            )
        ),
        "/Users/sanchez/odyssey_d50_spread/any/x.txt",
    ],
)
def test_claude_is_denied_the_sealed_places(path: str) -> None:
    assert _denied(path), path
    research = f"/Users/sanchez/Desktop/Odyssey-TradingResearch/{SERIES}/RESEARCH_HISTORY/x"
    assert not _denied(research)
