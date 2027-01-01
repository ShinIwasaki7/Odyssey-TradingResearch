"""封印のデータを暗号化したディスクイメージに置くツール（D71 第3.12節）。

ファイルはすべて人工の短い文で、一時フォルダの中だけを使う。ディスクイメージは作らず、開いているかを
読む関数を人工の物に差し替える。本物の `data/`・ホームのフォルダ・AWS には触れない。
"""

from __future__ import annotations

import json
import plistlib
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest

from tests.fixtures.git_origin import git, isolate_git, publish_repo
from tools.ops.sealed_image import cli
from tools.ops.sealed_image.copying import RECORD_FILE, file_sha256, load_record
from tools.ops.sealed_image.deny import load_deny_rules, settings_at_main
from tools.ops.sealed_image.image import AttachedImage, attached_image
from tools.ops.sealed_image.places import (
    SealedImageError,
    checked_name,
    committed_file,
    unit_for,
)

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
SNAPSHOT: Final = "a" * 64
SWAP: Final = "b" * 64
SPREAD: Final = "c" * 64
_APPROVAL: Final = {"by": "人工の承認者", "at_utc": "2030-01-01T00:00:00Z"}
SERIES: Final = f"data/snapshots/{SNAPSHOT}/USDJPY_1m_bid"
#: 研究期間と確かめられない月のファイル（固定の規則では断れない）。
FETCH_2024: Final = "2026-10-16/USDJPY/USDJPY_2024-01_m1.csv.gz"
#: 固定の規則で断れない 2 つの物を断る行の場所。
LEAKS: Final = (f"data/raw/oanda_mt5/{FETCH_2024}", "data/new_store/**")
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
    #: 今のコミットに入っているファイル（名前 → 中身）。
    committed: dict[str, bytes] = field(default_factory=dict)
    #: main に入っている、Claude に読ませない設定（`None` は、取得できない）。
    main_settings: bytes | None = None

    def record_spread(self, version: str, approval: object, *, committed: bool = True) -> None:
        """幅の表の版の記録（承認の欄つき）を置く。"""
        name = f"data/spread_tables/{version}/manifest.json"
        text = json.dumps({"id": version, "approval": approval})
        _put(self.repo, name, text)
        if committed:
            self.committed[name] = text.encode("utf-8")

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
    made.record_spread(SPREAD, _APPROVAL)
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
    monkeypatch.setattr(cli, "tracked_files", lambda repo: frozenset({*TRACKED, *made.committed}))
    monkeypatch.setattr(cli, "load_sealed_mount", lambda repo: made.mount)
    monkeypatch.setattr(cli, "committed_file", lambda repo, name: made.committed.get(name))

    def at_main(repo: Path) -> bytes:
        if made.main_settings is None:
            raise SealedImageError("人工の取得の失敗")
        return made.main_settings

    monkeypatch.setattr(cli, "settings_at_main", at_main)
    _write_settings(made, *LEAKS)
    return made


def _write_settings(world: _World, *more: str, at_main: bool = True) -> None:
    """本物の設定の断りの行を、人工の場所に読み替えて置く（`more` は、足す断りの場所）。

    `at_main` が偽なら、手元だけに置く（main の設定は変えない）。
    """
    text = (REPO_ROOT / ".claude/settings.json").read_text(encoding="utf-8")
    text = text.replace("//Users/sanchez/Desktop/Odyssey-TradingResearch", f"/{world.repo}")
    payload = json.loads(text.replace("//Users/sanchez", f"/{world.home}"))
    payload["permissions"]["deny"] += [f"Read(/{world.repo}/{name})" for name in more]
    _put(world.repo, ".claude/settings.json", json.dumps(payload))
    if at_main:
        world.main_settings = json.dumps(payload).encode("utf-8")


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
    _write_settings(world)
    before = world.tree()
    assert world.run("list") == 1  # Claude に読ませない設定に無い物がある
    payload = _listed(world, tmp_path)
    assert set(payload["readable_by_claude"]) == NOT_DENIED
    assert set(payload["readable_by_claude_at_main"]) == NOT_DENIED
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
@pytest.mark.parametrize(
    "command", [("copy",), ("link",), ("removal-commands", "--unit", SPREAD_SEALED)]
)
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
    assert world.run(*command) == 2
    assert world.tree() == before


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


def test_nothing_is_copied_while_claude_could_read_the_original(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """読ませない設定に無い物が 1 つでもあれば、何も写さずに、名前と次にすることを出す。"""
    _write_settings(world, "data/new_store/**")
    before = world.tree()
    assert world.run("copy") == 2
    printed = capsys.readouterr()
    assert f"data/raw/oanda_mt5/{FETCH_2024}" in printed.err and "data/new_store" not in printed.err
    assert "何も写していない" in printed.err and "行を足す PR を先に main に入れ" in printed.err
    assert list(world.mount.iterdir()) == [] and world.tree() == before
    # 設定を読めなければ、断られているとは見なさない。
    (world.repo / ".claude/settings.json").unlink()
    assert world.run("copy") == 2
    assert list(world.mount.iterdir()) == []
    # 行を足せば写せる。
    _write_settings(world, *LEAKS)
    assert world.run("copy") == 0


def test_a_row_that_is_only_here_or_only_on_main_is_not_enough(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """手元で行を足しただけでは写せない。main にあっても、手元に無ければ写せない（仮決定 100）。"""
    full = world.main_settings
    for here, there, told in (
        (LEAKS, LEAKS[:1], "data/new_store（手元の設定: ある、main の設定: 無い）"),
        (LEAKS[:1], LEAKS, "data/new_store（手元の設定: 無い、main の設定: ある）"),
    ):
        _write_settings(world, *there)
        _write_settings(world, *here, at_main=False)
        capsys.readouterr()
        assert world.run("copy") == 2
        assert told in capsys.readouterr().err
        assert list(world.mount.iterdir()) == []
        assert world.run("list") == 1
        assert told in capsys.readouterr().out
    # main を取得できない・main の設定が壊れているときは、確かめられたことにしない。
    _write_settings(world, *LEAKS)
    for broken in (None, b"not json", b"{}"):
        world.main_settings = broken
        assert world.run("copy") == 2
        assert list(world.mount.iterdir()) == []
        capsys.readouterr()
        assert world.run("list") == 1
        assert "main の設定では確かめられない" in capsys.readouterr().out
        assert _listed(world, tmp_path)["readable_by_claude_at_main"] is None
    world.main_settings = full
    assert world.run("list") == 0
    assert world.run("copy") == 0


def test_an_unreadable_main_is_never_shown_as_denied(
    world: _World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """手元に無い物があり、main も読めないとき、main の設定に「ある」と出さない。"""
    _write_settings(world, *LEAKS[:1])
    world.main_settings = None
    capsys.readouterr()
    assert world.run("list") == 1
    printed = capsys.readouterr().out
    assert "main の設定では確かめられない: 人工の取得の失敗" in printed
    assert "data/new_store（手元の設定: 無い、main の設定: 確かめられない）" in printed
    assert "main の設定: ある" not in printed
    payload = _listed(world, tmp_path)
    assert payload["readable_by_claude"] == ["data/new_store"]
    assert payload["readable_by_claude_at_main"] is None
    capsys.readouterr()
    assert world.run("copy") == 2
    assert "main の設定: ある" not in capsys.readouterr().err
    assert list(world.mount.iterdir()) == []


def test_the_settings_of_main_are_fetched_from_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolate_git(monkeypatch, tmp_path / "githome")
    repo = tmp_path / "repo"
    _put(repo, ".claude/settings.json", "on main")
    origin = publish_repo(repo, tmp_path / "origin.git")
    # 手元の変更と、手元だけのコミットは、main の中身に入らない。
    _put(repo, ".claude/settings.json", "only here")
    git(repo, "commit", "--quiet", "-am", "local")
    assert settings_at_main(repo) == b"on main"
    # ほかの所から main に入った変更は、取り直して読む。
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", str(origin), str(other))
    _put(other, ".claude/settings.json", "newer")
    git(other, "-c", "user.name=a", "-c", "user.email=a@example.invalid", "commit", "-qam", "n")
    git(other, "push", "--quiet", "origin", "main")
    assert settings_at_main(repo) == b"newer"
    origin.rename(tmp_path / "gone")
    with pytest.raises(SealedImageError, match="main の Claude に読ませない設定を読めない"):
        settings_at_main(repo)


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


@pytest.mark.parametrize("case", ["elsewhere", "linked_parent"])
def test_no_link_is_made_when_a_link_points_elsewhere(
    world: _World, tmp_path: Path, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("copy") == 0
    _new_machine(world)
    place = world.repo / SPREAD_SEALED
    if case == "elsewhere":
        place.symlink_to(tmp_path / "elsewhere")
    else:
        place.parent.rename(tmp_path / "moved")
        place.parent.symlink_to(tmp_path / "moved")
    before = world.tree()
    assert world.run("link") == 2
    assert "何も変えていない" in capsys.readouterr().err
    assert world.tree() == before


def test_a_first_item_left_outside_says_what_the_human_does(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """引っ越し先に初回の物の空のフォルダが残っても、行き止まりにならない。"""
    assert world.run("copy") == 0
    _new_machine(world)
    place = world.repo / SPREAD_SEALED
    place.mkdir()
    capsys.readouterr()
    assert world.run("link") == 1
    told = capsys.readouterr().out
    assert "初回の終わりは、まだ書いていない" in told
    (line,) = [item for item in told.splitlines() if "残した: " in item]
    assert SPREAD_SEALED in line and "人間が中を見て手で消して" in line
    assert "removal-commands" not in line  # 断られる命令を案内しない
    assert place.is_dir() and not place.is_symlink()  # 何も消さない
    assert (world.repo / "data/raw/oanda").is_symlink()  # ほかの物には張る
    place.rmdir()
    assert world.run("link") == 0
    record = load_record(world.mount)
    assert record is not None and record.initial_done


# --- (f) 元と写しを比べ直し、人間が消す命令の文を出す --------------------------------------------

#: 引っ越しの後に受け入れて承認した、幅の表の後継の版。
NEW: Final = "e" * 64
NEW_SEALED: Final = f"data/spread_tables/{NEW}/sealed"
NEW_RECORD: Final = f"data/spread_tables/{NEW}/manifest.json"
NEW_FILE: Final = f"{NEW_SEALED}/USDJPY/FORWARD_HOLDOUT/20300121T0000Z.csv"


@pytest.fixture
def arrived(world: _World) -> _World:
    """引っ越してリンクを張り終えた後に、新しい版を受け入れて、イメージへ写した所。"""
    assert world.run("copy") == 0
    _new_machine(world)
    assert world.run("link") == 0
    world.record_spread(NEW, _APPROVAL)
    _put(world.repo, NEW_FILE)
    _put(world.repo, f"{NEW_SEALED}/USDJPY/HOLDOUT_SINCE_2024/20300107T0000Z.csv")
    assert world.run("copy") == 0
    return world


def _removal(world: _World, *units: str) -> int:
    argv = [part for unit in units or (NEW_SEALED,) for part in ("--unit", unit)]
    return world.run("removal-commands", *argv)


def _commands(printed: str) -> list[str]:
    return [line for line in printed.splitlines() if line.startswith("rm ")]


def _refused(world: _World, capsys: pytest.CaptureFixture[str], *units: str) -> str:
    """断って、命令の文を 1 つも出さず、何も変えないこと（理由を返す）。"""
    before = world.tree()
    capsys.readouterr()
    assert _removal(world, *units) == 2
    printed = capsys.readouterr()
    assert printed.out == ""
    assert world.tree() == before
    return printed.err


def test_the_tool_prints_the_command_and_the_human_removes(
    arrived: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    before = arrived.tree()
    image = _in_image(arrived)
    capsys.readouterr()
    assert _removal(arrived) == 0
    printed = capsys.readouterr().out
    assert arrived.tree() == before and _in_image(arrived) == image  # ツールは何も消さない
    place = arrived.repo / NEW_SEALED
    assert _commands(printed) == [f"rm -r {shlex.quote(str(place))}"]  # 指した物だけ
    for one in place.rglob("*.csv"):  # 一覧に名前・大きさ・SHA-256 が出る
        assert file_sha256(one)[1] in printed
    # 消す前の link は、次にすることを案内して、何も変えない。
    assert arrived.run("link") == 1
    told = capsys.readouterr().out
    assert "初回の終わり" not in told  # 初回は、もう終わっている
    (line,) = [item for item in told.splitlines() if "残した: " in item]
    assert f"removal-commands --unit {NEW_SEALED}" in line
    assert arrived.tree() == before
    # 人間が消した後に、リンクを張る。
    shutil.rmtree(place)
    assert arrived.run("link") == 0
    assert place.is_symlink() and place.resolve() == (arrived.mount / NEW_SEALED).resolve()
    after = arrived.tree()
    assert {key: value for key, value in before.items() if NEW_SEALED not in key} == {
        key: value for key, value in after.items() if NEW_SEALED not in key
    }
    assert arrived.run("status") == 0 and arrived.run("verify") == 0


def test_an_interrupted_removal_can_be_continued(
    arrived: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """人間が途中まで消して止まっても、残りを比べ直して、同じ命令の文が出る。"""
    (arrived.repo / NEW_FILE).unlink()
    capsys.readouterr()
    assert _removal(arrived) == 0
    printed = capsys.readouterr().out
    assert NEW_FILE not in printed and len(_commands(printed)) == 1


def test_a_removed_item_is_taken_out_of_the_names_to_continue(
    arrived: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """2 つ指して 1 つだけ消した後は、消し終えた物を外せば、残りの命令の文が出る。"""
    other = f"{SERIES}/FORWARD_HOLDOUT"
    _put(arrived.repo, f"{other}/20300121T0000Z/bars.parquet")
    assert arrived.run("copy") == 0
    capsys.readouterr()
    assert _removal(arrived, NEW_SEALED, other) == 0
    printed = capsys.readouterr().out
    assert len(_commands(printed)) == 2 and "消し終えた物を --unit から外して" in printed
    shutil.rmtree(arrived.repo / NEW_SEALED)
    for _ in range(2):  # 消した直後と、リンクを張った後
        assert "--unit から外して" in _refused(arrived, capsys, NEW_SEALED, other)
        assert arrived.run("link") == 1
    capsys.readouterr()
    assert _removal(arrived, other) == 0
    assert len(_commands(capsys.readouterr().out)) == 1


def test_what_was_copied_before_the_move_can_never_be_removed(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """今の Mac の元（初回に写した物）は、何回に分けて写しても、消す命令の文が出ない。"""
    linked = sorted(name for name, is_linked in EXPECTED.items() if is_linked)
    assert world.run("copy") == 0
    world.record_spread(NEW, _APPROVAL)
    _put(world.repo, NEW_FILE)
    _put(world.repo, "data/raw/oanda/EURUSD/late.csv")
    assert world.run("copy") == 0  # 2 回目の写しで足した物も、初回の物
    assert world.run("link") == 1  # 実体が残っているので、初回は終わらない
    for name in (*linked, NEW_SEALED):
        assert "初回に写した物" in _refused(world, capsys, name)


def test_the_first_copy_is_not_finished_while_anything_is_left_outside(world: _World) -> None:
    """リンクを張る物が片づいても、ほかに実体が残っていれば、初回が終わったことにしない。"""
    assert world.run("copy") == 0
    market = (world.repo / MARKET).read_text(encoding="utf-8")
    _new_machine(world)
    _put(world.repo, MARKET, market)
    assert world.run("link") == 1
    record = load_record(world.mount)
    assert record is not None and not record.initial_done
    (world.repo / MARKET).unlink()
    assert world.run("link") == 0
    record = load_record(world.mount)
    assert record is not None and record.initial_done and not record.later


def test_a_first_item_stays_a_first_item_after_the_move(
    arrived: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """初回の物の元を後から戻しても、大きなまとまりに入れ直しても、初回の物のまま。"""
    place = arrived.repo / "data/raw/oanda"
    place.unlink()
    shutil.copytree(arrived.mount / "data/raw/oanda", place)
    assert arrived.run("copy") == 0
    assert "初回に写した物" in _refused(arrived, capsys, "data/raw/oanda")
    # ファイルごとに入れた物（初回）を含む、新しいまとまり。
    (arrived.repo / TRACKED[-1]).unlink()
    table = "data/swap_discrepancy/inputs/tfx/t1/table.csv"
    shutil.rmtree(arrived.repo / "data/swap_discrepancy")
    _put(arrived.repo, table)
    assert arrived.run("copy") == 0
    record = load_record(arrived.mount)
    assert record is not None and "data/swap_discrepancy" in {unit.name for unit in record.units}
    assert record.later == {NEW_SEALED}
    assert "初回に写した物" in _refused(arrived, capsys, "data/swap_discrepancy")


@pytest.mark.parametrize(
    "change",
    [
        {"initial_done": "true"},
        {"initial_done": None},
        {"later": ["data/raw/other"]},
        {"later": None},
    ],
)
def test_a_record_that_cannot_tell_the_first_items_stops(
    arrived: _World, change: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    path = arrived.mount / RECORD_FILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**payload, **change}), encoding="utf-8")
    _refused(arrived, capsys)


@pytest.mark.parametrize(
    "case", ["no_approval", "malformed", "not_committed", "changed", "no_record", "other_id"]
)
def test_a_spread_version_is_linked_only_after_its_approval(
    arrived: _World, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """承認のときの検査はリンクを断るので、承認の前にリンクへ置き換えると、承認できなくなる。"""
    if case == "no_approval":
        arrived.record_spread(NEW, None)
    elif case == "malformed":
        arrived.record_spread(NEW, {"by": " ", "at_utc": "2030-01-01T00:00:00Z"})
    elif case == "not_committed":
        arrived.committed.clear()
    elif case == "changed":
        arrived.record_spread(NEW, {**_APPROVAL, "by": "別の人"}, committed=False)
    elif case == "no_record":
        (arrived.repo / NEW_RECORD).unlink()
    else:
        text = json.dumps({"id": SPREAD, "approval": _APPROVAL})
        _put(arrived.repo, NEW_RECORD, text)
        arrived.committed[NEW_RECORD] = text.encode("utf-8")
    assert "承認済みと確かめられない" in _refused(arrived, capsys)
    # 実体が残っている間の link の案内も、断られる命令ではなく、承認が先だと言う。
    assert arrived.run("link") == 1
    told = capsys.readouterr().out
    assert "承認済みと確かめられない" in told and "removal-commands" not in told
    # 元が無くても、承認の前の版にはリンクを張らない（ほかの物は張る）。
    place = arrived.repo / NEW_SEALED
    shutil.rmtree(place)
    (arrived.repo / "data/raw/oanda").unlink()
    assert arrived.run("link") == 1
    assert not place.exists() and not place.is_symlink()
    assert (arrived.repo / "data/raw/oanda").is_symlink()
    assert "承認済みと確かめられない" in capsys.readouterr().out


def test_the_approval_is_read_from_the_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _put(repo, NEW_RECORD, "committed")
    publish_repo(repo, tmp_path / "origin.git", home=tmp_path / "githome")
    _put(repo, NEW_RECORD, "changed")
    assert committed_file(repo, NEW_RECORD) == b"committed"
    assert committed_file(repo, "data/other.json") is None


@pytest.mark.parametrize("case", ["extra", "changed", "image_changed", "unlisted", "unlinked"])
def test_no_command_is_printed_when_the_copy_does_not_match(
    arrived: _World, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    unit = NEW_SEALED
    if case == "extra":
        _put(arrived.repo, f"{NEW_SEALED}/extra.csv")
    elif case == "changed":
        _put(arrived.repo, NEW_FILE, "changed")
    elif case == "image_changed":
        _put(arrived.mount, NEW_FILE, "changed")
    elif case == "unlisted":
        unit = f"data/spread_tables/{'d' * 64}/sealed"
        _put(arrived.repo, f"{unit}/one.csv")
    else:
        unit = MARKET
    _refused(arrived, capsys, unit)
    _refused(arrived, capsys, NEW_SEALED, unit)  # 1 つでも合わなければ、どれも出さない


def _parent_into_image(world: _World, parent: str) -> None:
    """元の途中のフォルダを消して、イメージの中の同じ名前の場所を指すリンクにする。"""
    record = (world.repo / NEW_RECORD).read_bytes()
    shutil.rmtree(world.repo / parent)
    (world.repo / parent).symlink_to(world.mount / parent, target_is_directory=True)
    (world.repo / NEW_RECORD).write_bytes(record)


def _in_image(world: _World) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in world.mount.rglob("*.csv") if path.is_file()}


@pytest.mark.parametrize("parent", [f"data/spread_tables/{NEW}", "data/spread_tables", "data"])
def test_a_linked_parent_is_never_offered_for_removal(
    arrived: _World, parent: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """途中のフォルダがイメージの中を指すと、元と写しが同じ物になる。消すと写しが無くなる。"""
    _parent_into_image(arrived, parent)
    assert "途中のフォルダがリンク" in _refused(arrived, capsys)


def test_an_original_inside_the_image_or_the_same_file_is_never_offered(
    arrived: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    # リポジトリそのものがイメージの中にある（途中のリンクは無い）。
    _put(arrived.mount, NEW_RECORD, (arrived.repo / NEW_RECORD).read_text(encoding="utf-8"))
    inner = _World(arrived.mount, arrived.home, arrived.mount)
    assert "イメージの中にある" in _refused(inner, capsys)
    # 元が、イメージの中のファイルと同じ実体（ハードリンク）。
    (arrived.repo / NEW_FILE).unlink()
    (arrived.repo / NEW_FILE).hardlink_to(arrived.mount / NEW_FILE)
    assert "同じファイル" in _refused(arrived, capsys)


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

#: 固定の規則で書けないので、設定では断れない物（D71 第7.4節の 78 に書いてある）。
NOT_DENIED: Final = {
    f"data/raw/oanda_mt5/{FETCH_2024}",
    "data/new_store",
}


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
        "data/raw/oanda_mt5/2026-10-16/fetch_log.jsonl",
    ):
        _put(world.repo, name)
    _write_settings(world)
    assert set(_listed(world, tmp_path)["readable_by_claude"]) == NOT_DENIED
    for name in NOT_DENIED:
        path = world.repo / name
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    assert world.run("list") == 0
    (world.repo / ".claude/settings.json").unlink()
    assert world.run("list") == 2  # 設定を読めなければ、断られているとは言わない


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
                "data/raw/oanda_mt5/2026-10-16/fetch_log.jsonl",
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
    rules = load_deny_rules(REPO_ROOT)
    assert rules.covers(Path(path)), path
    for research in (
        f"{SERIES}/RESEARCH_HISTORY/x",
        "data/raw/oanda_mt5/2026-10-16/manifest.json",
        "data/raw/oanda_mt5/2026-10-16/USDJPY/USDJPY_2023-12_m1.csv.gz",
    ):
        assert not rules.covers(Path("/Users/sanchez/Desktop/Odyssey-TradingResearch", research))
