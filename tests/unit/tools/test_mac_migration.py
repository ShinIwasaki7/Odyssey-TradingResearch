"""引っ越しのツール（D71 第3.6節、D70 第5節）。人工のフォルダと、一時の git のリポジトリで試す。"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app.config.sealed_image import SEALED_IMAGE_PATH, load_sealed_mount
from tools.ops.claude_api import design_audit, evaluator
from tools.ops.mac_migration import checks, listing
from tools.ops.mac_migration.cli import main
from tools.ops.mac_migration.data_rules import Kind, Records, classify_data
from tools.ops.mac_migration.host import LAUNCHD_LABELS, LocalHost, Reply
from tools.ops.mac_migration.listing import HOME, REPO, Roots
from tools.ops.mac_migration.plan import memory_dir
from tools.ops.mac_migration.run_rules import _NOT_CANDIDATE
from tools.ops.research_runner import cli as runner_cli
from tools.ops.research_runner import finished
from tools.ops.research_runner.state import CardState, GlobalState, OpenReason, StateStore
from tools.viewer import progress_page

SNAP = "a" * 64
SWAP = "b" * 64
SPREAD = "c" * 64
RUN_DROPPED = "1" * 64
RUN_SHARED = "2" * 64
RUN_KEPT = "3" * 64
RUN_UNKNOWN = "4" * 64
LEDGER = b'{"row": 1}\n'


#: `world` の封印の物の全部（封印のイメージの一覧の形。値は、リンクにするか）。
SEALED_NAMES = {
    f"data/snapshots/{SNAP}/XXXYYY_1h_bid/FORWARD_HOLDOUT": True,
    f"data/swap_tables/{SWAP}/sealed": True,
    "data/raw/oanda_mt5_sealed": True,
    "data/raw/market/XXXYYY_1h_merged.csv": False,
    "data/raw/oanda_mt5_probe": False,  # 確かめられないので入れた物
    "home/odyssey_d50_spread": True,
}


def _spread_record(version: str, status: str = "NOT_INGESTED") -> dict[str, Any]:
    return {
        "id": version,
        "identity": {"research_part_digest": "9" * 64, "sealed_part": {"status": status}},
        "table": {"file": "table.csv"},
        "correction": {"file": "correction.json"},
    }


def _sealed_list(path: Path, names: dict[str, bool], stops: int = 0) -> Path:
    payload = {
        "units": [{"name": name, "folder": True, "linked": flag} for name, flag in names.items()],
        "links": [],
        "stops": [{"name": "data/x", "reason": "x"}] * stops,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@dataclass
class FakeHost:
    """git だけは本物を呼び、ほかのコマンドは決めた返事を返す。"""

    home: Path
    uid: int = 501
    machine: str = "arm64"
    python_version: str = "3.12.13"
    free: int = 10**12
    missing: tuple[str, ...] = ()
    replies: dict[tuple[str, ...], Reply] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def which(self, program: str) -> str | None:
        return None if program in self.missing else f"/opt/homebrew/bin/{program}"

    def free_bytes(self, path: Path) -> int:
        return self.free

    def run(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Reply:
        key = tuple(args)
        self.calls.append(key)
        for prefix, reply in self.replies.items():
            if key[: len(prefix)] == prefix:
                return reply
        if key[0] == "git" and key[1] in ("-C", "config"):
            return LocalHost().run(args, cwd=cwd, env=env)
        if key[0] == "launchctl":
            return Reply(113, err=b'Could not find service "x" in domain')
        if key[:2] == ("hdiutil", "isencrypted"):
            return Reply(0, err=b"encrypted: YES\n")
        if key[0] == "defaults":
            return Reply(0, b"0\n")
        if key[:2] == ("aws", "configure"):
            return Reply(0, b"odyssey-mt5-probe\n")
        return Reply(0)


def _git(folder: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", "-C", str(folder), "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
    )


def _write(path: Path, data: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _card(name: str, **changes: Any) -> CardState:
    values: dict[str, Any] = {"phase": "C14", "experiment": name, "version": 1, **changes}
    return CardState(card_id=name, mouth="human", **values)


@dataclass
class World:
    """今の Mac の形の、人工のリポジトリとホームフォルダ。"""

    home: Path
    repo: Path
    image: Path
    host: FakeHost
    ids: dict[str, tuple[str, ...]]

    def run_ids(self, folder: Path) -> tuple[str, ...]:
        found = self.ids[folder.parent.name]
        if found == ("unreadable",):
            raise OSError("読めない")
        return found

    def main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        command, *rest = argv
        code = main(
            [command, "--repo", str(self.repo), *rest],
            host=self.host,
            run_ids=self.run_ids,
            out=out,
        )
        return code, out.getvalue()

    def plan(self, name: str = "out", *extra: str) -> tuple[int, str, Path]:
        folder = self.home / name
        if "--sealed-list" not in extra:
            path = self.home / "sealed_list.json"
            extra = (*extra, "--sealed-list", str(_sealed_list(path, SEALED_NAMES)))
        code, text = self.main("plan", "--out", str(folder), "--image", str(self.image), *extra)
        return code, text, folder

    def save_cards(self, *cards: CardState, reasons: tuple[str, ...] = ("HUMAN_PAUSE",)) -> None:
        store = StateStore(self.repo / "runs" / "runner" / "state")
        for card in cards:
            store.save_card(card)
        store.save_global(
            GlobalState(
                reasons=[OpenReason(item, None, "", "2027-01-01T00:00:00Z") for item in reasons],
                cards=[card.card_id for card in cards],
            )
        )


def _tree(path: Path) -> dict[str, bytes]:
    return {
        item.relative_to(path).as_posix(): item.read_bytes()
        for item in path.rglob("*")
        if item.is_file() and ".git" not in item.parts
    }


@pytest.fixture
def world(tmp_path: Path) -> World:
    home = (tmp_path / "home").resolve()
    repo = home / "Desktop" / "project"
    origin = tmp_path / "origin.git"
    repo.mkdir(parents=True)
    subprocess.run(  # noqa: S603
        ["git", "init", "-q", "--bare", str(origin)], check=True, capture_output=True
    )
    _git(repo, "init", "-q")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.name", "tester")
    _git(repo, "config", "user.email", "tester@example.invalid")
    _git(repo, "remote", "add", "origin", str(origin))
    deny = [f"Read(/{repo}/data/spread_tables/**/table.csv)", f"Read(/{home}/odyssey_d50_spread/x)"]
    swap = {"table": {"file": "table.csv", "last_date": "2023-12-29"}}
    tracked = {
        ".gitignore": b"/data/raw/\n/data/*/*/*\n!/data/*/*/manifest.json\n.DS_Store\nruns/\n"
        b".claude/worktrees/\n",
        ".python-version": b"3.12.13\n",
        ".claude/settings.json": json.dumps({"permissions": {"deny": deny}}).encode(),
        "research/trial_ledger.jsonl": LEDGER,
        "research/adoption_reviews.jsonl": b"",
        f"data/snapshots/{SNAP}/manifest.json": b"{}",
        f"data/swap_tables/{SWAP}/manifest.json": json.dumps(swap).encode(),
        f"data/spread_tables/{SPREAD}/manifest.json": json.dumps(_spread_record(SPREAD)).encode(),
        "research/hypotheses/done/dropped.yaml": b"x",
        "research/hypotheses/done/dropped.outcome.yaml": b"x",
    }
    for name, data in tracked.items():
        _write(repo / name, data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "worktree", "add", "-q", "-B", "runner/exec", ".claude/worktrees/runner-exec")
    for name in (
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/RESEARCH_HISTORY/2020.parquet",
        f"data/snapshots/{SNAP}/XXXYYY_1h_bid/FORWARD_HOLDOUT/part.parquet",
        f"data/swap_tables/{SWAP}/table.csv",
        f"data/swap_tables/{SWAP}/check_report.html",
        f"data/swap_tables/{SWAP}/sealed/part.csv",
        f"data/spread_tables/{SPREAD}/table.csv",
        "data/raw/oanda_mt5_sealed/one.csv.gz",
        "data/raw/market/XXXYYY_1h_merged.csv",
        "data/raw/oanda_mt5_probe/unknown.bin",
        "data/.DS_Store",
        "runs/experiments/dropped/v1/outcome.json",
        "runs/experiments/kept/v1/outcome.json",
        "runs/reproductions/kept/v1/reproduction.json",
        "runs/viewer/index.html",
        "runs/step3/old.txt",
        *(f"runs/{run}/result.json" for run in (RUN_DROPPED, RUN_SHARED, RUN_KEPT, RUN_UNKNOWN)),
    ):
        _write(repo / name, name.encode())
    for name in (
        "odyssey_d50_seen/pending_judgments.md",
        "odyssey_d50_seen/seen_conversations.md",
        "odyssey_decision_pages/a b/ask_1.md",
        "odyssey_decision_pages/.env.local",
        "odyssey_loop_program_2026-12/note.md",
        "odyssey_s3_return/bucket/runs/x.json",
        f"odyssey_s3_return/bucket/data/swap_tables/{SWAP}/table.csv",
        f"odyssey_s3_return/bucket/data/swap_tables/{'e' * 64}/table.csv",
        "odyssey_s3_return/bucket/data/raw/oanda_mt5_probe/unknown.bin",
        "odyssey_s3_return/bucket/data/swap_discrepancy/inputs/x/table.csv",
        "odyssey_s3_return/bucket/Data/raw/oanda_mt5_probe/upper.bin",
        "odyssey_d50_spread/sealed/table.csv",
        "odyssey_other/big.bin",
        f"{memory_dir(repo)}/MEMORY.md",
    ):
        _write(home / name, name.encode())
    image = home / "sealed_image" / "sealed.sparseimage"
    _write(image, b"encrypted bytes")
    found = World(
        home,
        repo,
        image,
        FakeHost(home),
        {"dropped": (RUN_DROPPED, RUN_SHARED), "kept": (RUN_SHARED, RUN_KEPT)},
    )
    found.save_cards(_card("dropped", review="NOT_ADVANCE"), _card("kept", review="ADVANCE"))
    return found


# --- data/ の見分け ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        (f"snapshots/{SNAP}/X_1h_bid/RESEARCH_HISTORY/a.parquet", Kind.COPY),
        (f"snapshots/{SNAP}/access_log.jsonl", Kind.COPY),
        (f"snapshots/{SNAP}/X_1h_bid/HOLDOUT_SINCE_2024/a.parquet", Kind.SEALED),
        (f"snapshots/{SNAP}/X_1h_bid/FORWARD_HOLDOUT/a.parquet", Kind.SEALED),
        (f"snapshots/{SNAP}/X_1h_bid/LEGACY_HOLDOUT/a.parquet", Kind.SEALED),
        (f"snapshots/{SNAP}/X_1h_bid/QUARANTINED_UNASSIGNED/a.parquet", Kind.SEALED),
        (f"snapshots/{SNAP}/X_1h_bid/NEW_CLASS/a.parquet", Kind.UNDECIDED),
        ("snapshots/_pending/x/RESEARCH_HISTORY/a.parquet", Kind.UNDECIDED),
        (f"spread_tables/{SPREAD}/table.csv", Kind.COPY),
        (f"spread_tables/{SPREAD}/Sealed/a.csv", Kind.SEALED),
        (f"spread_tables/{SPREAD}/other.csv", Kind.UNDECIDED),
        (f"swap_tables/{SWAP}/sealed/a.csv", Kind.SEALED),
        ("raw/oanda_swap/2026-12-01/a.csv", Kind.SEALED),
        ("raw/oanda/EURUSD/a.csv", Kind.SEALED),
        ("raw/histdata/EURUSD/a.csv", Kind.SEALED),
        ("raw/market/EURUSD_1h_merged.csv", Kind.SEALED),
        ("raw/market/refill/x/USDJPY_1h_refill.csv", Kind.UNDECIDED),
        ("raw/oanda_mt5/2026-10-16/EURUSD/EURUSD_2023-12_m1.csv.gz", Kind.COPY),
        ("raw/oanda_mt5/2026-10-16/EURUSD/EURUSD_2024-01_m1.csv.gz", Kind.UNDECIDED),
        ("raw/oanda_mt5/2026-10-16/EURUSD/USDJPY_2023-12_m1.csv.gz", Kind.UNDECIDED),
        ("raw/oanda_mt5/2027-01-01/EURUSD/EURUSD_2023-12_m1.csv.gz", Kind.UNDECIDED),
        ("raw/oanda_mt5_probe/a.csv", Kind.UNDECIDED),
        ("raw/tfx_click365/2026-12-02/2023.csv", Kind.UNDECIDED),
        (f"spread_tables/{'d' * 64}/table.csv", Kind.UNDECIDED),
        (f"snapshots/_pending/{SNAP}/X_1h_bid/RESEARCH_HISTORY/a.parquet", Kind.COPY),
        (f"snapshots/_pending/{SNAP}/X_1h_bid/NEW_CLASS/a.parquet", Kind.UNDECIDED),
        ("swap_discrepancy/inputs/bis/x/table.csv", Kind.UNDECIDED),
        ("raw/.DS_Store", Kind.JUNK),
    ],
)
def test_data_is_copied_only_when_its_name_proves_the_research_period(
    name: str, kind: Kind
) -> None:
    records = Records(
        frozenset({f"data/spread_tables/{SPREAD}/manifest.json"}),
        lambda _: json.dumps(_spread_record(SPREAD)).encode(),
    )
    assert classify_data(f"data/{name}", records=records) is kind


def test_spread_table_is_copied_only_when_the_record_proves_the_research_period() -> None:
    base, child = SPREAD, "d" * 64

    def kind(**changes: Any) -> Kind:
        record = {
            **_spread_record(child, status="INGESTED"),
            "base": {"id": base},
            **changes,
        }
        files = {base: _spread_record(base), child: record}
        records = Records(
            frozenset(f"data/spread_tables/{version}/manifest.json" for version in files),
            lambda name: json.dumps(files[name.split("/")[2]]).encode(),
        )
        kinds = {
            classify_data(f"data/spread_tables/{child}/{name}", records=records)
            for name in ("table.csv", "correction.json")
        }
        assert len(kinds) == 1
        return kinds.pop()

    assert kind() is Kind.COPY
    assert kind(base=None) is Kind.UNDECIDED
    assert kind(base={"id": child}) is Kind.UNDECIDED  # 元の版も封印の部分を持つ
    assert kind(base={"id": "e" * 64}) is Kind.UNDECIDED
    assert kind(id=base) is Kind.UNDECIDED
    changed = {"research_part_digest": "0" * 64, "sealed_part": {"status": "INGESTED"}}
    assert kind(identity=changed) is Kind.UNDECIDED
    assert kind(identity=None) is Kind.UNDECIDED


def test_swap_table_is_copied_only_when_the_record_ends_in_the_research_period() -> None:
    folder = f"data/swap_tables/{SWAP}"

    def kinds(record: object, *, tracked: bool = True) -> tuple[Kind, Kind]:
        records = Records(
            frozenset({f"{folder}/manifest.json"} if tracked else ()),
            lambda _: json.dumps(record).encode(),
        )
        table, html = (
            classify_data(f"{folder}/{name}", records=records)
            for name in ("table.csv", "check_report.html")
        )
        return table, html

    good = {"table": {"file": "table.csv", "last_date": "2023-12-29"}}
    late = {"table": {"file": "table.csv", "last_date": "2024-01-01"}}
    assert kinds(good) == (Kind.COPY, Kind.COPY)
    assert kinds(good, tracked=False) == (Kind.UNDECIDED, Kind.UNDECIDED)
    for broken in (late, {"table": {"file": "table.csv"}}, {"table": None}, "broken"):
        assert kinds(broken)[0] is Kind.UNDECIDED


# --- 写す前の一覧 --------------------------------------------------------------------


def _entries(folder: Path) -> set[str]:
    entries, _ = listing.load(folder / "before.json", listing.BEFORE)
    return {f"{root}:{name}" for root, name in entries}


def test_plan_lists_what_to_copy_and_what_to_leave(world: World) -> None:
    before = _tree(world.home)
    code, text, folder = world.plan()
    assert code == 0, text
    entries = _entries(folder)
    assert entries == {
        f"repo:data/snapshots/{SNAP}/XXXYYY_1h_bid/RESEARCH_HISTORY/2020.parquet",
        f"repo:data/swap_tables/{SWAP}/table.csv",
        f"repo:data/spread_tables/{SPREAD}/table.csv",
        "repo:runs/experiments/dropped/v1/outcome.json",
        "repo:runs/experiments/kept/v1/outcome.json",
        "repo:runs/reproductions/kept/v1/reproduction.json",
        "repo:runs/runner/state/global.json",
        "repo:runs/runner/state/cards/dropped.json",
        "repo:runs/runner/state/cards/kept.json",
        f"repo:runs/{RUN_SHARED}/result.json",
        f"repo:runs/{RUN_KEPT}/result.json",
        f"repo:runs/{RUN_UNKNOWN}/result.json",
        "home:odyssey_d50_seen/pending_judgments.md",
        "home:odyssey_d50_seen/seen_conversations.md",
        "home:odyssey_decision_pages/a b/ask_1.md",
        "home:odyssey_loop_program_2026-12/note.md",
        f"repo:data/swap_tables/{SWAP}/check_report.html",
        "home:odyssey_s3_return/bucket/runs/x.json",
        f"home:odyssey_s3_return/bucket/data/swap_tables/{SWAP}/table.csv",
        f"home:{memory_dir(world.repo)}/MEMORY.md",
        "home:sealed_image/sealed.sparseimage",
    }
    left = (folder / "not_copied.tsv").read_text(encoding="utf-8")
    for name in (
        "FORWARD_HOLDOUT/part.parquet",
        "oanda_mt5_sealed/one.csv.gz",
        "XXXYYY_1h_merged.csv",
        "oanda_mt5_probe/unknown.bin",
        f"runs/{RUN_DROPPED}/result.json",
        "runs/viewer/index.html",
        "runs/step3/old.txt",
        "odyssey_d50_spread/sealed/table.csv",
        "odyssey_other/",
        ".env.local",
        ".claude/worktrees/runner-exec/",
    ):
        assert name in left
    # 読むだけ: 書き先のほかは何も変わらない。
    after = {
        name: data
        for name, data in _tree(world.home).items()
        if not name.startswith(("out/", "sealed_list"))
    }
    assert after == before


def test_plan_writes_rsync_lists_and_commands(world: World) -> None:
    _, text, folder = world.plan("out", "--target", "sanchez@studio.local")
    names = (folder / "files_home.nul").read_bytes().split(b"\0")
    assert b"odyssey_decision_pages/a b/ask_1.md" in names
    assert b"sealed_image/sealed.sparseimage" not in names  # イメージは、丸ごと写す別の命令
    commands = (folder / "rsync_commands.txt").read_text(encoding="utf-8")
    assert commands in text
    assert commands.count("rsync -a") == 4
    assert "--delete" not in commands and "--remove-source" not in commands
    assert f"{world.repo}/ sanchez@studio.local:{world.repo}/" in commands


def test_plan_copies_every_run_when_a_kept_version_is_unreadable(world: World) -> None:
    world.ids["kept"] = ("unreadable",)
    code, text, folder = world.plan()
    assert code == 0
    assert f"repo:runs/{RUN_DROPPED}/result.json" in _entries(folder)
    assert "全部写す" in text


@pytest.mark.parametrize(
    "changes",
    [
        {"review": "ADVANCE"},
        {"review": "SOMETHING_NEW"},
        {"review": "NOT_ADVANCE", "pr": {"number": 1}},
        {"review": "NOT_ADVANCE", "reasons": [OpenReason("X", None, "", "")]},
        {"review": "NOT_ADVANCE", "card_id": "not_in_done"},
        # 状態に審査の結果が無く、審査台帳に読めない行がある。
        {"review": None, "ledger": b"broken\n"},
    ],
)
def test_runs_of_cards_that_may_be_needed_are_copied(world: World, changes: dict[str, Any]) -> None:
    ledger = changes.pop("ledger", None)
    card_id = changes.pop("card_id", "dropped")
    if ledger is not None:
        _write(world.repo / "research/adoption_reviews.jsonl", ledger)
        _git(world.repo, "commit", "-q", "-am", "ledger")
        _git(world.repo, "push", "-q", "origin", "main")
        _git(world.repo / ".claude/worktrees/runner-exec", "merge", "-q", "--ff-only", "main")
    card = _card("dropped", **changes)
    card.card_id = card_id
    world.save_cards(card, _card("kept", review="ADVANCE"))
    code, text, folder = world.plan()
    assert code == 0, text
    assert f"repo:runs/{RUN_DROPPED}/result.json" in _entries(folder)


def test_plan_stops_while_the_engine_may_still_move(world: World) -> None:
    world.save_cards(_card("kept", phase="C4"), reasons=())
    _write(world.repo / "runs/runner/step.lock")
    world.host.replies[("launchctl", "print", f"gui/501/{LAUNCHD_LABELS[0]}")] = Reply(0)
    _write(world.home / "Library/LaunchAgents" / f"{LAUNCHD_LABELS[1]}.plist")
    code, text, folder = world.plan()
    assert code == 1
    for part in ("HUMAN_PAUSE", "kept", "step.lock", "登録されている", "定義のファイル"):
        assert part in text
    assert not (folder / "before.json").exists()
    assert not (folder / "rsync_commands.txt").exists()


def test_plan_stops_when_a_ledger_row_is_not_on_main(world: World) -> None:
    ledger = world.repo / ".claude/worktrees/runner-exec/research/trial_ledger.jsonl"
    ledger.write_bytes(LEDGER + b'{"row": "secret-value"}\n')
    code, text, _ = world.plan()
    assert code == 1
    assert "main に入っていない行がある" in text
    assert "secret-value" not in text


def test_plan_stops_at_final_validation_outputs(world: World) -> None:
    for folder in (world.repo, world.home / "odyssey_s3_return/bucket"):
        path = folder / "runs/experiments/kept/v1/final/1/permit.json"
        _write(path)
        code, text, _ = world.plan(f"out_{folder.name}")
        assert code == 1
        assert "最終検証の出力が 1 か所" in text
        path.unlink()


def test_plan_stops_when_a_data_record_is_not_on_main(world: World) -> None:
    path = world.repo / f"data/snapshots/{SNAP}/manifest.json"
    original = path.read_bytes()
    path.write_bytes(b'{"x": "secret-value"}')
    code, text, _ = world.plan("changed")
    assert code == 1
    assert f"{SNAP}/manifest.json" in text
    assert "secret-value" not in text
    path.write_bytes(original)
    _write(world.repo / f"data/snapshots/{'f' * 64}/manifest.json")  # まだ git に入れていない
    code, text, _ = world.plan("new")
    assert code == 1
    assert "main に無い" in text


def test_plan_needs_the_sealed_list(world: World) -> None:
    folder = world.home / "out"
    code, text = world.main("plan", "--out", str(folder), "--image", str(world.image))
    assert code == 1
    assert "--sealed-list" in text


def test_local_claude_settings_are_listed_but_not_copied(world: World) -> None:
    _write(world.repo / ".claude/settings.local.json", b"secret-value")
    code, text, folder = world.plan()
    assert code == 0, text
    assert "secret-value" not in text
    assert ".claude/settings.local.json" in (folder / "not_copied.tsv").read_text(encoding="utf-8")
    assert not [name for name in _entries(folder) if "settings.local" in name]


def test_plan_stops_unless_the_image_is_proven_encrypted_and_closed(world: World) -> None:
    for index, (command, reply) in enumerate(
        (
            ("isencrypted", Reply(0, err=b"encrypted: NO\n")),
            ("isencrypted", Reply(1)),
            ("info", Reply(1)),
        )
    ):
        world.host.replies = {("hdiutil", command): reply}
        assert world.plan(f"out{index}")[0] == 1
    world.host.replies = {}
    world.image.unlink()
    assert world.plan("gone")[0] == 1


def test_plan_stops_while_the_image_is_open(world: World) -> None:
    world.host.replies[("hdiutil", "info")] = Reply(0, f"image-path : {world.image}\n".encode())
    code, text, _ = world.plan()
    assert code == 1
    assert "閉じてから写す" in text


def test_sealed_list_must_cover_every_sealed_file(world: World) -> None:
    names = {name: flag for name, flag in SEALED_NAMES.items() if not name.startswith("home/")}
    rows = _sealed_list(world.home / "short.json", names)
    code, text, _ = world.plan("short", "--sealed-list", str(rows))
    assert code == 1
    assert "一覧に無い物が 1 個" in text
    names = dict(SEALED_NAMES)
    rows = _sealed_list(world.home / "full.json", names)
    code, text, folder = world.plan("full", "--sealed-list", str(rows))
    assert code == 0, text
    _, payload = listing.load(folder / "before.json", listing.BEFORE)
    linked = {item["path"]: item["linked"] for item in payload["sealed"]}
    assert linked["data/raw/oanda_mt5_probe/unknown.bin"] is False
    assert linked["odyssey_d50_spread/sealed/table.csv"] is True
    rows = _sealed_list(world.home / "stops.json", names, stops=1)
    assert world.plan("stops", "--sealed-list", str(rows))[0] == 1


def test_undecided_data_outside_the_image_stops_the_plan(world: World) -> None:
    names = {name: flag for name, flag in SEALED_NAMES.items() if "probe" not in name}
    rows = _sealed_list(world.home / "list.json", names)
    code, text, folder = world.plan("out", "--sealed-list", str(rows))
    assert code == 1
    assert "data/raw/oanda_mt5_probe 1 個" in text
    assert not (folder / "before.json").exists()


def test_research_data_in_the_image_stops_the_plan(world: World) -> None:
    names = {**SEALED_NAMES, f"data/snapshots/{SNAP}": True}
    rows = _sealed_list(world.home / "list.json", names)
    code, text, _ = world.plan("out", "--sealed-list", str(rows))
    assert code == 1
    assert "イメージを閉じると欠ける" in text


def test_broken_sealed_list_is_refused(world: World) -> None:
    rows = world.home / "list.json"
    for text in ("[]", "{", json.dumps({"units": [], "links": [], "stops": []})):
        rows.write_text(text, encoding="utf-8")
        assert (
            world.main("plan", "--out", str(world.home / "x"), "--sealed-list", str(rows))[0] == 2
        )
    _sealed_list(rows, {"data/../x": True})
    assert world.main("plan", "--out", str(world.home / "x"), "--sealed-list", str(rows))[0] == 2


def test_also_adds_chosen_items_but_never_sealed_ones(world: World) -> None:
    _write(world.home / "odyssey_other/sealed/a.csv")
    _write(world.home / "odyssey_other/odyssey_D50_spread/b.csv")
    code, text, folder = world.plan("out", "--also", "odyssey_other", "--also", "runs/step3")
    assert code == 0, text
    entries = _entries(folder)
    assert {"home:odyssey_other/big.bin", "repo:runs/step3/old.txt"} <= entries
    assert not [name for name in entries if name.endswith(("sealed/a.csv", "spread/b.csv"))]
    refused = (
        *("odyssey_d50_spread", "odyssey_D50_spread", "odyssey_OTHER", "runs/STEP3"),
        *("../x", ".ssh", "odyssey_absent", "data/raw/oanda_mt5_probe"),
    )
    for index, name in enumerate(refused):
        assert world.plan(f"bad{index}", "--also", name)[0] == 1


def test_symlinks_are_never_copied(world: World) -> None:
    target = world.home / "elsewhere"
    _write(target / "a.parquet")
    (world.repo / "runs/experiments/kept/v1/link").symlink_to(target)
    sealed = world.repo / f"data/snapshots/{SNAP}/XXXYYY_1h_bid/FORWARD_HOLDOUT"
    shutil.rmtree(sealed)
    sealed.symlink_to(target)
    code, text, folder = world.plan()
    assert code == 0, text
    assert not [name for name in _entries(folder) if "/link" in name or "HOLDOUT" in name]
    _, payload = listing.load(folder / "before.json", listing.BEFORE)
    names = {item["path"]: item["size"] for item in payload["sealed"]}
    assert names[sealed.relative_to(world.repo).as_posix()] is None


def test_names_only_reads_no_state_and_gives_no_commands(world: World) -> None:
    (world.repo / "runs/runner/state/global.json").write_text("broken", encoding="utf-8")
    folder = world.home / "names"
    code, text = world.main("plan", "--out", str(folder), "--names-only")
    assert code == 0
    assert "rsync -a" not in text
    assert "イメージのファイルの大きさは入っていない" in text
    assert sorted(item.name for item in folder.iterdir()) == ["not_copied.tsv", "report.md"]
    assert not [call for call in world.host.calls if call[0] != "git"]


def test_plan_reports_work_that_git_does_not_have(world: World) -> None:
    _git(world.repo, "branch", "only-here")
    _git(world.repo, "checkout", "-q", "only-here")
    _git(world.repo, "commit", "-q", "--allow-empty", "-m", "local")
    _write(world.repo / "new.txt")
    _git(world.repo, "stash", "push", "-q", "-u", "-m", "kept-stash")
    _write(world.repo / "dirty.txt")
    _, text, _ = world.plan()
    assert "only-here: 1 個のコミット" in text
    assert "kept-stash" in text
    assert f"{world.repo}: 1 個" in text


def test_out_folder_must_be_outside_the_copied_places(world: World) -> None:
    for folder in (world.repo / "out", world.home / "odyssey_decision_pages" / "out"):
        code, _ = world.main("plan", "--out", str(folder), "--image", str(world.image))
        assert code == 2
        assert not folder.exists()


# --- 写した後 ------------------------------------------------------------------------


@dataclass
class Moved:
    """Mac Studio の形の、写した後の人工のフォルダ。"""

    world: World
    before: Path
    volumes: Path

    @property
    def roots(self) -> Roots:
        return Roots(self.world.repo, self.world.home)

    def hashed(self, name: str = "after.json") -> Path:
        path = self.before.parent / name
        code, text = self.world.main("hash", "--before", str(self.before), "--out", str(path))
        assert code == 0, text
        return path

    def post(self, read_mount: checks.MountReader | None = None) -> dict[str, checks.Check]:
        after = self.hashed(f"after{len(list(self.before.parent.iterdir()))}.json")
        before, payload = listing.load(self.before, listing.BEFORE)
        results = checks.postcheck(
            self.roots,
            self.world.host,
            before=before,
            payload=payload,
            after=listing.load(after, listing.AFTER)[0],
            read_mount=read_mount or (lambda _: self.volumes / "sealed"),
        )
        return {item.name: item for item in results}


@pytest.fixture
def moved(world: World, tmp_path: Path) -> Moved:
    """今の Mac で一覧を作り、別のホームフォルダに clone して、一覧の物だけを写し、リンクを張る。"""
    code, text, folder = world.plan()
    assert code == 0, text
    home = (tmp_path / "studio").resolve()
    repo = home / "Desktop" / "project"
    repo.parent.mkdir(parents=True)
    _git(repo.parent, "clone", "-q", "-b", "main", str(tmp_path / "origin.git"), str(repo))
    _git(repo, "config", "user.name", "tester")
    _git(repo, "config", "user.email", "tester@example.invalid")
    _git(repo, "worktree", "add", "-q", "-B", "runner/exec", ".claude/worktrees/runner-exec")
    entries, payload = listing.load(folder / "before.json", listing.BEFORE)
    old, new = Roots(world.repo, world.home), Roots(repo, home)
    for root, name in entries:
        target = new.path(root, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old.path(root, name), target)
    volumes = tmp_path / "Volumes"
    inside = volumes / "sealed"
    for item in payload["sealed"]:
        _write(inside / item["path"], old.path(item["root"], item["path"]).read_bytes())
    for root, link in (
        (REPO, f"data/snapshots/{SNAP}/XXXYYY_1h_bid/FORWARD_HOLDOUT"),
        (REPO, f"data/swap_tables/{SWAP}/sealed"),
        (REPO, "data/raw/oanda_mt5_sealed"),
        (HOME, "odyssey_d50_spread"),
    ):
        path = new.path(root, link)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(inside / link)
    before = home / "migration" / "before.json"
    before.parent.mkdir()
    shutil.copy2(folder / "before.json", before)
    studio = World(home, repo, world.image, FakeHost(home), world.ids)
    return Moved(studio, before, volumes)


def test_everything_passes_after_a_complete_copy(moved: Moved) -> None:
    after = moved.hashed()
    code, text = moved.world.main("compare", "--before", str(moved.before), "--after", str(after))
    assert code == 0, text
    results = moved.post()
    assert [name for name, item in results.items() if not item.ok] == []
    assert len(results) == 9


def test_compare_finds_missing_and_changed_files(moved: Moved) -> None:
    repo = moved.world.repo
    (repo / f"runs/{RUN_KEPT}/result.json").unlink()
    changed = repo / "runs/experiments/kept/v1/outcome.json"
    changed.write_bytes(b"?" * changed.stat().st_size)  # 大きさは同じ
    after = moved.hashed()
    recopy = moved.before.parent / "recopy"
    code, text = moved.world.main(
        "compare", "--before", str(moved.before), "--after", str(after), "--recopy", str(recopy)
    )
    assert code == 1
    assert "無い 1 個、違う 1 個" in text
    assert "--checksum" in text
    assert (recopy / "recopy_repo.nul").read_bytes().split(b"\0")[:-1] == [
        b"runs/3333333333333333333333333333333333333333333333333333333333333333/result.json",
        b"runs/experiments/kept/v1/outcome.json",
    ]
    assert not moved.post()["写す前と後の一覧が合う"].ok


def test_a_file_reached_through_a_link_does_not_count_as_copied(moved: Moved) -> None:
    folder = moved.world.repo / "runs/experiments/kept"
    folder.rename(moved.world.home / "moved_away")
    folder.symlink_to(moved.world.home / "moved_away")
    assert "無い 1 個" in str(moved.post()["写す前と後の一覧が合う"].problems)


def test_an_after_list_of_another_plan_is_refused(moved: Moved) -> None:
    after = moved.hashed()
    payload = json.loads(moved.before.read_text(encoding="utf-8"))
    moved.before.write_text(json.dumps({**payload, "created_at": "later"}), encoding="utf-8")
    for command in ("compare", "postcheck"):
        code, _ = moved.world.main(command, "--before", str(moved.before), "--after", str(after))
        assert code == 2


def _failed(moved: Moved) -> set[str]:
    return {name for name, item in moved.post().items() if not item.ok}


def test_postcheck_fails_while_the_image_is_closed(moved: Moved) -> None:
    (moved.volumes / "sealed").rename(moved.volumes.parent / "closed")
    assert _failed(moved) == {"封印のリンクの先がイメージの中にある（イメージを開いて実行する）"}


def test_postcheck_fails_when_research_data_needs_the_image(moved: Moved) -> None:
    for name in (f"data/snapshots/{SNAP}/manifest.json", f"data/swap_tables/{SWAP}/table.csv"):
        path = moved.world.repo / name
        inside = moved.volumes / "sealed" / name
        inside.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(path, inside)
        path.symlink_to(inside)
    found = moved.post()["イメージを閉じても、ふだんの研究が読む物が欠けない"]
    assert "2 個" in found.problems[0]


def test_postcheck_needs_the_configured_mount_point(moved: Moved) -> None:
    name = "封印のリンクの先がイメージの中にある（イメージを開いて実行する）"
    assert not moved.post(lambda _: moved.volumes / "another")[name].ok
    # main の設定の読み方（`load_sealed_mount`）で、無い・空・形の違う設定はどれも不合格。
    config = moved.world.repo / SEALED_IMAGE_PATH
    for text in (
        "schema_version: 1\nmount_point: null\n",
        "schema_version: 1\nmount_point: /tmp/x\n",
        "schema_version: 1\nmount_point: /Volumes/not-this-image\n",
        "schema_version: 1\n",
        "[",
        "- x",
    ):
        _write(config, text.encode())
        assert not moved.post(load_sealed_mount)[name].ok
    config.unlink()
    assert "決まっていない" in moved.post(load_sealed_mount)[name].problems[0]


def test_postcheck_looks_at_remote_login(moved: Moved) -> None:
    key = ("launchctl", "print", "system/com.openssh.sshd")
    moved.world.host.replies[key] = Reply(0)
    assert _failed(moved) == {"リモートログインが切れている"}
    opened = moved.post()["リモートログインが切れている"]
    assert "イメージが開いている間" in opened.problems[1]
    inside = moved.volumes / "sealed"
    inside.rename(moved.volumes / "closed")
    assert len(moved.post()["リモートログインが切れている"].problems) == 1
    (moved.volumes / "closed").rename(inside)
    moved.world.host.replies[key] = Reply(1)
    found = moved.post()["リモートログインが切れている"]
    assert found.human and not found.problems and not found.ok


def test_preflight_reads_update_and_icloud_settings(world: World) -> None:
    for keys in (checks.UPDATE_KEYS, checks.ICLOUD_KEYS[1]):
        key = next(iter(keys))
        domain = (
            checks.ICLOUD_KEYS[0]
            if keys is checks.ICLOUD_KEYS[1]
            else "/Library/Preferences/com.apple.SoftwareUpdate"
        )
        for reply, code, word in (
            (Reply(0, b"1\n"), 1, "オンになっている"),
            (Reply(1), 3, "人間が目で確かめる"),
            (Reply(0, b"maybe\n"), 3, "人間が目で確かめる"),
        ):
            world.host.replies = {("defaults", "read", domain, key): reply}
            found, text = world.main("preflight", "--copy-bytes", "1")
            assert found == code
            assert word in text


def test_postcheck_fails_for_links_outside_the_image(moved: Moved) -> None:
    link = moved.world.repo / "data/raw/oanda_mt5_sealed"
    outside = moved.world.home / "outside"
    shutil.copytree(link.resolve(), outside)
    link.unlink()
    link.symlink_to(outside)
    name = "封印のリンクの先がイメージの中にある（イメージを開いて実行する）"
    assert "イメージの外: 1 個" in moved.post()[name].problems[0]


def test_postcheck_fails_for_unencrypted_sealed_files(moved: Moved) -> None:
    _write(moved.world.repo / "data/raw/market/XXXYYY_1h_merged.csv")
    assert _failed(moved) == {"暗号化していない封印の物が無い"}


def test_postcheck_fails_for_seen_files_ledger_and_launchd(moved: Moved) -> None:
    (moved.world.home / "odyssey_d50_seen/seen_conversations.md").unlink()
    tree = moved.world.repo / ".claude/worktrees/runner-exec"
    (tree / "research/trial_ledger.jsonl").write_bytes(b"")
    payload = json.loads(moved.before.read_text(encoding="utf-8"))
    payload["source_launchd"] = ["登録されている"]
    moved.before.write_text(json.dumps(payload), encoding="utf-8")
    moved.world.host.replies[("launchctl",)] = Reply(1)
    assert _failed(moved) == {
        "~/odyssey_d50_seen/ のファイル",
        "写す前と後の一覧が合う",
        "実行用の worktree と試行台帳",
        "今の Mac の launchd の登録が外れている（一覧を作った時点）",
        "この Mac の launchd にまだ登録していない",
        "リモートログインが切れている",
    }


# --- 写す前の検査 --------------------------------------------------------------------


def test_preflight_fails_only_for_the_place_on_a_moved_clone(moved: Moved) -> None:
    code, text = moved.world.main("preflight", "--copy-bytes", "1")
    # clone した側の設定は、今の Mac のホームフォルダを指している（場所が違えば不合格になる）。
    assert code == 1
    assert "10 項目のうち、不合格 1 項目" in text
    assert "ホームフォルダ" in text


def test_preflight_on_the_same_paths(world: World) -> None:
    _git(world.repo, "fetch", "-q", "origin")
    code, text = world.main("preflight", "--copy-bytes", "1")
    assert code == 0, text
    assert not [call for call in world.host.calls if "-w" in call or "-g" in call]


def test_preflight_reports_each_problem(world: World) -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        ({"machine": "x86_64"}, "x86_64"),
        ({"python_version": "3.12.1"}, "3.12.1"),
        ({"missing": ("uv",)}, "uv が絶対パスで見つからない"),
        ({"free": 10**9}, "バイトが要る"),
        ({"replies": {("gh",): Reply(1)}}, "GitHub"),
        ({"replies": {("git", "push"): Reply(128)}}, "git の push の認証"),
        ({"replies": {("security",): Reply(44)}}, "odyssey-claude-audit"),
        ({"replies": {("aws",): Reply(0, b"default\n")}}, "odyssey-mt5-probe"),
        (
            {"replies": {("aws",): Reply(0, b"odyssey-mt5-probe\nodyssey-runner\n")}},
            "入れない決まり",
        ),
        ({"replies": {("launchctl",): Reply(0)}}, "登録されている"),
    ]
    for change, expected in cases:
        world.host = FakeHost(world.home, **change)
        code, text = world.main("preflight", "--copy-bytes", "1")
        assert code == 1
        assert expected in text


def test_preflight_wants_room_for_the_copy(world: World) -> None:
    world.host.free = 200 * 1000**3
    assert world.main("preflight", "--copy-bytes", "1")[0] == 0
    assert world.main("preflight", "--copy-bytes", str(150 * 1000**3))[0] == 1
    for wrong in ((), ("--copy-bytes", "0")):
        with pytest.raises(SystemExit):
            world.main("preflight", *wrong)


def test_command_output_is_never_shown(world: World) -> None:
    world.host.replies[("gh",)] = Reply(1, b"token-value", b"token-value")
    assert "token-value" not in world.main("preflight", "--copy-bytes", "1")[1]


# --- ほかの場所に正本がある値 --------------------------------------------------------


def test_copied_constants_match_their_sources() -> None:
    assert LAUNCHD_LABELS == (runner_cli.LABEL, progress_page.LABEL)
    assert checks.KEYCHAIN_SERVICES == (
        evaluator.KEYCHAIN_SERVICE,
        design_audit.KEYCHAIN_SERVICE,
    )
    assert _NOT_CANDIDATE == finished._NOT_CANDIDATE
    script = Path(__file__).parents[3] / "tools/survey/aws_mt5_probe/lib.sh"
    assert f'PROBE_PROFILE="{checks.WANTED_PROFILE}"' in script.read_text(encoding="utf-8")


def test_repository_settings_fit_the_planned_place() -> None:
    settings = json.loads(
        (Path(__file__).parents[3] / ".claude/settings.json").read_text(encoding="utf-8")
    )
    home = Path("/Users/sanchez")
    good = Roots(home / "Desktop/Odyssey-TradingResearch", home)
    assert checks.deny_path_problems(settings, good) == []
    other = Path("/Users/other")
    assert checks.deny_path_problems(settings, Roots(other / "Desktop/x", other))
    assert checks.deny_path_problems(settings, Roots(home / "work/x", home))
    assert checks.deny_path_problems({}, good)


def test_listing_refuses_names_outside_the_roots(tmp_path: Path) -> None:
    roots = Roots(tmp_path, tmp_path)
    for name in ("../x", "/etc/x", "a//b", ""):
        with pytest.raises(listing.ListingError):
            roots.path(REPO, name)


def test_unreadable_folder_is_an_error_not_an_absence(tmp_path: Path) -> None:
    folder = tmp_path / "data" / "closed"
    folder.mkdir(parents=True)
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("読めないフォルダを作れない利用者")
        with pytest.raises(OSError):
            list(listing.walk(tmp_path, "data"))
    finally:
        folder.chmod(0o755)
