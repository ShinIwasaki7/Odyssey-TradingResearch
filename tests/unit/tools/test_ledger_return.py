"""試行台帳の正本を手元に戻す前の確認（`tools.ops.ledger_return`。D71 第3.2節）。

台帳はすべて人工の値。git は一時のリポジトリと bare の origin、AWS の命令は偽物の `aws` で確かめる
（本物の台帳・本物の AWS に触れない）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.fixtures.git_origin import git, isolate_git, publish_repo
from tests.fixtures.runner_ci import trial_ledger
from tools.ops import ledger_return as tool
from tools.ops.ledger_return import Relation, Verdict, compare, main, relation
from tools.ops.research_runner.cli import EXEC_WORKTREE
from tools.ops.research_runner.state import GlobalState, OpenReason, StateStore

DECLARATION = """schema_version: 1
store: s3
s3:
  bucket: artificial-ledger-bucket
  profile: artificial-runner
"""
#: 人工の台帳の行に必ず入る文字列。画面に出たら、行の中身が漏れている。
ROW_TEXT = ('"entry"', '"digest"', '"prev"', "execution_nonce")


def _engine(repo: Path, *reasons: str) -> None:
    """Voyager Research Engine の全体の状態（未解除の理由だけを持つ人工の値）。"""
    opened = [OpenReason(reason, 1, "", "2027-01-01T00:00:00Z") for reason in reasons]
    StateStore(repo / "runs/runner/state").save_global(GlobalState(reasons=opened))


@dataclass(frozen=True)
class World:
    """main と実行用の worktree が 2 行の台帳を持つ、一時のリポジトリ。"""

    repo: Path
    executing: Path
    outside: Path

    def s3(self, data: bytes, name: str = "trial_ledger_1.jsonl") -> Path:
        self.outside.mkdir(exist_ok=True)
        path = self.outside / name
        path.write_bytes(data)
        return path

    def run(self, *args: str | Path) -> int:
        return main(["--repo", str(self.repo), *map(str, args)])

    def push_main(self, data: bytes) -> None:
        """別の人が main に入れた形: origin だけが進み、手元の参照は古いまま。"""
        before = git(self.repo, "rev-parse", "origin/main")
        (self.repo / tool.LEDGER).write_bytes(data)
        git(self.repo, "commit", "-q", "-am", "ledger")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", before)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    isolate_git(monkeypatch, tmp_path / "home")
    repo = tmp_path / "repo"
    for path, data in (
        (tool.LEDGER, trial_ledger(2)),
        ("configs/ledger/trial_ledger_store.yaml", DECLARATION.encode()),
    ):
        (repo / path).parent.mkdir(parents=True)
        (repo / path).write_bytes(data)
    publish_repo(repo, tmp_path / "origin.git")
    executing = repo / EXEC_WORKTREE
    git(repo, "worktree", "add", "-q", "-b", "runner/exec", str(executing), "main")
    _engine(repo, "HUMAN_PAUSE")
    return World(repo=repo, executing=executing, outside=tmp_path / "outside")


def _no_rows(text: str) -> None:
    assert not [word for word in ROW_TEXT if word in text]


# --- 比べる（バイト列） ----------------------------------------------------------------


def test_the_relation_is_read_only_at_line_ends() -> None:
    two, four = trial_ledger(2), trial_ledger(4)
    assert relation(two, two) is Relation.SAME
    assert relation(four, two) is Relation.S3_LONGER
    assert relation(two, four) is Relation.S3_SHORTER
    assert relation(two, b"") is Relation.S3_LONGER
    assert relation(four, trial_ledger(2, name="z")) is Relation.DIVERGED
    # 先頭は同じでも、行の途中で切れていれば「足りない行」とは読まない。
    assert relation(four, four[: len(two) + 5]) is Relation.DIVERGED


TWO, FOUR, OTHER = trial_ledger(2), trial_ledger(4), trial_ledger(4, name="z")


@pytest.mark.parametrize(
    ("s3", "on_main", "executing", "expected"),
    [
        pytest.param(FOUR, FOUR, FOUR, Verdict.SAME, id="same"),
        pytest.param(FOUR, TWO, TWO, Verdict.S3_LONGER, id="s3-longer"),
        pytest.param(FOUR, TWO, FOUR, Verdict.S3_LONGER, id="s3-longer-already-committed"),
        pytest.param(FOUR, FOUR, TWO, Verdict.EXEC_BEHIND, id="worktree-behind"),
        pytest.param(TWO, FOUR, TWO, Verdict.STOP, id="main-longer"),
        pytest.param(TWO, TWO, FOUR, Verdict.STOP, id="worktree-longer"),
        pytest.param(FOUR, OTHER, FOUR, Verdict.STOP, id="main-diverged"),
        pytest.param(FOUR, FOUR, OTHER, Verdict.STOP, id="worktree-diverged"),
        pytest.param(FOUR, TWO, OTHER, Verdict.STOP, id="s3-longer-worktree-diverged"),
        pytest.param(b"", TWO, TWO, Verdict.STOP, id="s3-empty"),
    ],
)
def test_the_three_ledgers_are_compared(
    s3: bytes, on_main: bytes, executing: bytes, expected: Verdict
) -> None:
    assert compare(s3, on_main, executing, executing).verdict is expected


@pytest.mark.parametrize(
    ("s3", "on_main", "executing", "exec_head", "expected"),
    [
        pytest.param(FOUR, FOUR, FOUR, TWO, Verdict.UNCOMMITTED, id="all-same"),
        pytest.param(FOUR, TWO, FOUR, TWO, Verdict.UNCOMMITTED, id="s3-longer-already-mirrored"),
        pytest.param(FOUR, FOUR, TWO, FOUR, Verdict.UNCOMMITTED, id="worktree-cut-short"),
        pytest.param(TWO, TWO, FOUR, TWO, Verdict.STOP, id="worktree-longer"),
    ],
)
def test_an_uncommitted_ledger_is_never_the_same(
    s3: bytes, on_main: bytes, executing: bytes, exec_head: bytes, expected: Verdict
) -> None:
    assert compare(s3, on_main, executing, exec_head).verdict is expected


def test_a_ledger_that_fails_the_read_checks_stops_even_when_all_three_are_equal() -> None:
    broken = TWO.replace(b'"prev":null', b'"prev":"x"', 1)
    assert broken != TWO
    for data in (broken, TWO[:-1], TWO + FOUR[len(TWO) :][:20]):
        compared = compare(data, data, data, data)
        assert compared.verdict is Verdict.STOP
        assert "読込の検査に通らない" in compared.messages[0]
        _no_rows(compared.messages[0])


# --- compare ---------------------------------------------------------------------------


def test_the_same_three_ledgers_exit_zero_without_showing_rows(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run("compare", "--s3-file", world.s3(TWO)) == 0
    shown = capsys.readouterr().out
    assert "結果: 同じ" in shown
    assert f"2 行、{len(TWO)} バイト" in shown
    _no_rows(shown)


def test_main_is_fetched_before_it_is_compared(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.push_main(FOUR)
    assert world.run("compare", "--s3-file", world.s3(TWO)) == 1
    shown = capsys.readouterr().out
    assert "origin/main: S3 より 2 行多い" in shown
    assert "結果: 止める" in shown


def test_an_uncommitted_row_in_the_worktree_is_told(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.push_main(FOUR)
    (world.executing / tool.LEDGER).write_bytes(FOUR)
    s3, out = world.s3(FOUR), world.outside / "missing.patch"
    assert world.run("compare", "--s3-file", s3) == 1
    shown = capsys.readouterr().out
    assert "origin/main: S3 と同じ" in shown
    assert "実行用の worktree: S3 と同じ" in shown
    assert "実行用の worktree の HEAD の版: 2 行" in shown
    assert "今のファイルは S3 と origin/main と同じ: 4 行" in shown
    assert "結果: 実行用の worktree にコミットしていない変更がある" in shown
    assert world.run("patch", "--s3-file", s3, "--out", out) == 1
    assert not out.exists()


def test_rows_mirrored_but_not_committed_do_not_block_the_patch(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    (world.executing / tool.LEDGER).write_bytes(FOUR)
    s3, out = world.s3(FOUR), world.outside / "missing.patch"
    assert world.run("compare", "--s3-file", s3) == 1
    shown = capsys.readouterr().out
    assert f"今のファイルは S3 と同じ: 4 行、{len(FOUR)} バイト" in shown
    assert "HEAD の版に戻し" in shown
    assert world.run("patch", "--s3-file", s3, "--out", out) == 0
    assert "コミットしていない変更がある" in capsys.readouterr().out
    git(world.repo, "apply", str(out))
    assert (world.repo / tool.LEDGER).read_bytes() == FOUR


def test_an_uncommitted_ledger_unlike_both_is_told(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    # HEAD と main は 2 行、S3 は 4 行。実行用の worktree は、途中が違うか、3 行だけ写した形。
    s3 = world.s3(FOUR)
    for data, lines, result, code in (
        (OTHER, 4, "止める", 1),
        (trial_ledger(3), 3, "実行用の worktree にコミットしていない変更がある", 0),
    ):
        (world.executing / tool.LEDGER).write_bytes(data)
        assert world.run("compare", "--s3-file", s3) == 1
        shown = capsys.readouterr().out
        assert f"今のファイルは S3 とも origin/main とも違う: {lines} 行" in shown
        assert f"結果: {result}" in shown
        _no_rows(shown)
        out = world.outside / f"missing_{lines}.patch"
        # 「止める」の結果のときは、S3 が main より長くても差分を書かない。
        assert world.run("patch", "--s3-file", s3, "--out", out) == code
        assert out.exists() is (code == 0)
        assert ("git apply" in capsys.readouterr().out) is (code == 0)


def test_no_patch_is_written_when_the_worktree_is_longer_than_s3(world: World) -> None:
    (world.executing / tool.LEDGER).write_bytes(trial_ledger(6))
    git(world.executing, "commit", "-q", "-am", "longer")
    out = world.outside / "missing.patch"
    assert world.run("patch", "--s3-file", world.s3(FOUR), "--out", out) == 1
    assert not out.exists()


def test_nothing_is_compared_unless_the_engine_is_paused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    s3, lock = world.s3(TWO), world.repo / "runs/runner/step.lock"
    state = StateStore(world.repo / "runs/runner/state").global_path

    def refused(message: str) -> None:
        assert world.run("compare", "--s3-file", s3) == 2
        shown = capsys.readouterr()
        assert message in shown.err
        assert shown.out == ""

    lock.write_text("{}", encoding="utf-8")
    refused("1 歩が実行中")
    lock.unlink()
    _engine(world.repo)
    refused("人間の停止で止まっていない")
    # ほかの理由だけの停止は、自動で解けて再開しうるので通さない。
    _engine(world.repo, "DISK_LOW")
    refused("人間の停止で止まっていない")
    state.write_text("{", encoding="utf-8")
    refused("状態を読めない")
    state.unlink()
    refused("状態を読めない")
    _engine(world.repo, "DISK_LOW", "HUMAN_PAUSE")
    assert world.run("compare", "--s3-file", s3) == 0


def test_an_unexpected_exception_shows_only_its_type(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(data: bytes) -> None:
        raise RuntimeError(data.decode())

    monkeypatch.setattr(tool, "parse_trial_ledger_bytes", explode)
    assert world.run("compare", "--s3-file", world.s3(TWO)) == 2
    shown = capsys.readouterr()
    assert shown.err == "エラー: 想定外の例外で止めた（RuntimeError）\n"
    _no_rows(shown.out)


def test_missing_inputs_are_errors(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    good = world.s3(TWO)
    inside = world.executing / "copy.jsonl"
    inside.write_bytes(TWO)
    assert world.run("compare", "--s3-file", world.outside / "none.jsonl") == 2
    assert world.run("compare", "--s3-file", inside) == 2
    assert "リポジトリの外" in capsys.readouterr().err
    git(world.repo, "remote", "set-url", "origin", str(world.outside / "gone.git"))
    assert world.run("compare", "--s3-file", good) == 2
    assert "git fetch に失敗した" in capsys.readouterr().err
    git(world.repo, "worktree", "remove", "--force", str(world.executing))
    assert world.run("compare", "--s3-file", good) == 2
    assert "実行用の worktree が無い" in capsys.readouterr().err


# --- patch -----------------------------------------------------------------------------


@pytest.mark.parametrize("before", [0, 2, 6])
def test_the_patch_turns_main_into_the_s3_ledger(
    world: World, capsys: pytest.CaptureFixture[str], before: int
) -> None:
    start, goal = trial_ledger(before), trial_ledger(before + 2)
    world.push_main(start) if start != TWO else None
    git(world.executing, "fetch", "-q", "origin")
    git(world.executing, "reset", "-q", "--keep", "origin/main")
    out = world.outside / "missing.patch"
    args = ("patch", "--s3-file", world.s3(goal), "--out", out)
    assert world.run(*args) == 0
    _no_rows(capsys.readouterr().out)
    git(world.repo, "checkout", "-q", "--detach", "origin/main")
    git(world.repo, "apply", str(out))
    assert (world.repo / tool.LEDGER).read_bytes() == goal
    assert git(world.repo, "status", "--porcelain") == f"M {tool.LEDGER}"
    removed = [line for line in out.read_bytes().splitlines() if line.startswith(b"-")]
    assert removed == [f"--- a/{tool.LEDGER}".encode()]
    # もうあるファイルには書かない。
    git(world.repo, "checkout", "-q", "--", tool.LEDGER)
    assert world.run(*args) == 2


def test_no_patch_is_written_unless_s3_is_longer(world: World) -> None:
    out = world.outside / "missing.patch"
    assert world.run("patch", "--s3-file", world.s3(TWO), "--out", out) == 1
    assert world.run("patch", "--s3-file", world.s3(OTHER), "--out", out) == 1
    assert world.run("patch", "--s3-file", world.s3(FOUR), "--out", world.repo / "x") == 2
    assert not out.exists()
    assert not (world.repo / "x").exists()


# --- recheck ---------------------------------------------------------------------------


def test_the_recheck_passes_only_when_nothing_changed(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    first = world.s3(TWO)
    again = world.s3(TWO, "trial_ledger_2.jsonl")
    assert world.run("recheck", "--first", first, "--s3-file", again) == 0
    assert "merge できます" in capsys.readouterr().out
    # 書き込みを止めるまでの間に、S3 に行が増えていた。
    world.s3(FOUR, "trial_ledger_2.jsonl")
    assert world.run("recheck", "--first", first, "--s3-file", again) == 1
    shown = capsys.readouterr().out
    assert "変わっている" in shown
    assert "結果: 止める" in shown
    _no_rows(shown)


def test_the_recheck_also_sees_main_moving(world: World) -> None:
    first, again = world.s3(TWO), world.s3(TWO, "trial_ledger_2.jsonl")
    world.push_main(FOUR)
    assert world.run("recheck", "--first", first, "--s3-file", again) == 1


def test_the_recheck_refuses_the_same_file(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    first = world.s3(TWO)
    assert world.run("recheck", "--first", first, "--s3-file", first) == 2
    assert "同じファイル" in capsys.readouterr().err


# --- commands --------------------------------------------------------------------------

#: 偽物の `aws`: 台帳の物とバケットの決まりを、フォルダ `$FAKE_AWS` の 2 つのファイルで持つ。
FAKE_AWS = """#!/bin/sh
echo "$*" >> "$FAKE_AWS/calls"
case "$*" in
  *get-object*) for last; do :; done; cp "$FAKE_AWS/object" "$last"
    if [ -e "$FAKE_AWS/size" ]; then cat "$FAKE_AWS/size"; else wc -c < "$last" | tr -d ' '; fi ;;
  *get-caller-identity*) echo arn:aws:iam::000000000000:root ;;
  *get-bucket-policy*) cat "$FAKE_AWS/policy" ;;
  *put-bucket-policy*) for last; do :; done; cp "${last#file://}" "$FAKE_AWS/policy" ;;
  *) exit 9 ;;
esac
"""


@pytest.fixture
def fake_aws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "fake-aws"
    folder.mkdir()
    (folder / "aws").write_text(FAKE_AWS, encoding="utf-8")
    (folder / "aws").chmod(0o755)
    monkeypatch.setenv("FAKE_AWS", str(folder))
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder


def _blocks(text: str) -> list[str]:
    """`( set -eu` から、対応する行末の ` )` までの命令。"""
    return [f"( set -eu{rest.split(' )\n', 1)[0]} )" for rest in text.split("( set -eu")[1:]]


def _sh(block: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", block], cwd=cwd, capture_output=True, text=True)


def test_the_commands_use_the_declared_bucket_and_run_nothing(
    world: World, capsys: pytest.CaptureFixture[str], fake_aws: Path
) -> None:
    folder = world.outside / "my folder"
    assert world.run("commands", "--folder", folder) == 0
    shown = capsys.readouterr().out
    assert not (fake_aws / "calls").exists()
    assert not folder.exists()
    assert "--bucket artificial-ledger-bucket --key trial_ledger.jsonl" in shown
    assert "--profile artificial-runner" in shown
    assert len(_blocks(shown)) == 4
    # zsh に貼ると落ちるので、命令の中に `#` のコメントを書かない。
    assert not [line for line in shown.splitlines() if line.lstrip().startswith("#")]
    # 書き込みが止まったかどうかは、物があれば必ず断られる条件つきだけで確かめる。
    puts = [part for part in shown.split("aws s3api ") if part.startswith("put-object")]
    assert len(puts) == 1
    assert "--if-none-match '*'" in puts[0]


def test_the_download_commands_check_the_size_and_do_not_overwrite(
    world: World, capsys: pytest.CaptureFixture[str], fake_aws: Path, tmp_path: Path
) -> None:
    folder = world.outside / "my folder"
    world.run("commands", "--folder", folder)
    first, _, second, _ = _blocks(capsys.readouterr().out)
    (fake_aws / "object").write_bytes(TWO)
    assert _sh(first, tmp_path).returncode == 0
    assert (folder / "trial_ledger_1.jsonl").read_bytes() == TWO
    assert _sh(first, tmp_path).returncode == 1
    (fake_aws / "size").write_text(f"{len(TWO) + 1}\n", encoding="utf-8")
    assert _sh(second, tmp_path).returncode == 1


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq が無い（CI と CloudShell にはある）")
def test_the_write_block_is_added_once_and_removed_cleanly(
    world: World, capsys: pytest.CaptureFixture[str], fake_aws: Path, tmp_path: Path
) -> None:
    world.run("commands", "--folder", world.outside)
    _, block, _, unblock = _blocks(capsys.readouterr().out)
    kept = {"Sid": "DenyInsecureTransport", "Effect": "Deny"}
    original = {"Version": "2012-10-17", "Statement": [kept]}
    policy = fake_aws / "policy"
    policy.write_text(json.dumps(original), encoding="utf-8")
    added = tool.block_statement("artificial-ledger-bucket")
    for _ in range(2):
        done = _sh(block, tmp_path)
        assert done.returncode == 0, done.stderr
        assert json.loads(policy.read_text())["Statement"] == [kept, added]
    assert _sh(unblock, tmp_path).returncode == 0
    assert json.loads(policy.read_text()) == original


def test_no_commands_are_shown_after_the_switch(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    declared = world.repo / "configs/ledger/trial_ledger_store.yaml"
    declared.write_text("schema_version: 1\nstore: local\ns3: null\n", encoding="utf-8")
    assert world.run("commands") == 2
    assert "もう手元のファイル" in capsys.readouterr().err
