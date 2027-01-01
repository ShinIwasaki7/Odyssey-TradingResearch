"""Voyager Research Engine の口の実物（git・`gh`・プロセス・計算機・評価の基盤のコマンド）。

- git: 定型 PR のコミットは worktree に触れずに一時の索引で作る（`commit_files`。本 PR の仮置き）。
  ブランチを書くのは `runner/`・`candidate-fix/` だけ。管理者の権限で検査を飛ばす merge はしない。
- `gh`: PR の作成・様子・merge の頼み（merge のコミットの方式。読んだ head と同じときだけ。
  自動 merge は指定しない。D33 の決定 1・2）・main の規則の評価の記録の読み・issue の問いと
  コメント。読むコメントと issue は持ち主の物、使う PR はこのリポジトリのブランチの物、実行し直す
  検査の実行は持ち主が始めたこのリポジトリのブランチの物だけ（`github_rows`）。
- プロセス: 切り離した処理は新しいセッション（プロセスグループの先頭）で起動する。
- 再現だけの worktree（D56 §4.2）: 元のコミットを鍵つきで取り出し、終わったら `--force` なしで消す。
- エージェントの起動と出力の検査は `workers`、関門の機械の項目は `gate`（PR 8b の 2 本目）。

どの実物も成績の数値を読まない（`console.log`・評価の結果・指標・取引表を開かない）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from io import BytesIO
from pathlib import Path
from typing import Any, Final

from tools.ops.hypothesis_cards.generate import PreregChecks
from tools.ops.hypothesis_cards.queue import first_seen_any_place, first_seen_times
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.hypothesis_cards.screening import Verification
from tools.ops.research_runner.detached import command_line
from tools.ops.research_runner.github_rows import (
    own_pulls,
    owner_comments,
    owner_issues,
    recent_own_runs,
)
from tools.ops.research_runner.ports import (
    Binding,
    Checks,
    Comment,
    CommitMissing,
    FailedPeriod,
    IssueGone,
    MainCheckout,
    MainRun,
    PrepareFailed,
    PrState,
    PullStatus,
    RequiredCheck,
    RunIdsUnreadable,
    SourceDigests,
)
from tools.ops.research_runner.repro import WORKTREE_PREFIX
from tools.ops.research_runner.resources import free_memory_from_vm_stat
from tools.ops.research_runner.stage_runs import STAGE_WORKTREE_PREFIX
from tools.ops.research_runner.state import parse_time
from tools.ops.runner_ci.model import GitSnapshot

__all__ = [
    "GhGitHub",
    "LocalEvaluation",
    "LocalGit",
    "LocalProcesses",
    "LocalSystem",
    "BODY_WORKFLOW",
    "REQUIRED_CHECKS",
    "SystemClock",
    "checks_from_rollup",
    "required_checks_from_rollup",
]

#: 必須の検査の名前（D33 の仮置き 2。正本は Voyager Research Engine のコード。`ci.yml` と
#: `ledger.yml` のジョブの名前と一致することは単体テストで確かめ、ルールセットの必須の検査との照合は
#: 実機で行う）。
REQUIRED_CHECKS: Final = ("lint / types / imports / tests", "ledger / routine PR checks")
#: 本体の CI のワークフローの名前（`ci.yml` の `name`。一致は単体テストで確かめる）と、その合否を
#: 1 つにまとめる検査（まとめ役）の名前（D33 第15.2節）。ジョブが 1 つの形では、その 1 つが
#: まとめ役の名前を持つ。
BODY_WORKFLOW: Final = "CI"
_BODY_SUMMARY: Final = REQUIRED_CHECKS[0]
#: 検査の行の `detailsUrl` に入っている実行の識別子（`databaseId`）。
_RUN_IN_URL: Final = re.compile(r"/actions/runs/(\d+)(?:[/?#]|$)")
#: `gh` が、未設定の時刻を書き出すときの形（Go の時刻の 0 の値。cli/cli の `api/export_pr.go`）。
_UNSET_TIME: Final = "0001-01-01T00:00:00Z"
#: GitHub の merge の拒否の文を状態に残す長さ（D33 の仮置き 5）。
_REFUSAL_CHARS: Final = 200

_OWNED_BRANCHES: Final = ("runner/", "candidate-fix/")
#: Voyager Research Engine のコードのルートディレクトリ（`tools/ops/research_runner/adapters.py`
#: の 3 つ上。包みの import 元）。
_CODE_ROOT: Final = Path(__file__).resolve().parents[3]
_PR_URL: Final = re.compile(r"/pull/([0-9]+)\s*$")
_ISSUE_URL: Final = re.compile(r"/issues/([0-9]+)\s*$")
#: JSON の逆スラッシュと、その次の 1 文字（必ず組で読む）。
_ESCAPE: Final = re.compile(r"\\(.)", re.DOTALL)


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC).replace(microsecond=0)


def _run(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """コマンドを実行する。コマンドが無い・起動できない（macOS の外の `vm_stat` など）ときも
    例外にせず、終了コード 127 の失敗として返す（呼び手がツールの失敗か安全側の値に直す）。"""
    try:
        return subprocess.run(  # noqa: S603 - 固定の部分命令と Voyager Research Engine が決めた引数
            list(args),
            cwd=cwd,
            env=None if env is None else dict(env),
            input=stdin,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(list(args), 127, b"", str(exc).encode())


def _ok(completed: subprocess.CompletedProcess[bytes], what: str) -> str:
    if completed.returncode != 0:
        raise ToolFailure(f"{what} が失敗した: {completed.stderr.decode(errors='replace').strip()}")
    return completed.stdout.decode("utf-8").strip()


def _read[T](what: str, call: Callable[[], str], choose: Callable[[Any], T]) -> T:
    """`gh` の応答（`call` が返す JSON）から、要る物を `choose` で選ぶ。読めない応答と、欄の欠けた
    応答は `ToolFailure`。"""
    try:
        # `gh` が制御文字を置き換えた応答には、JSON に無い書き方 `\^` が混ざることがある。読む前に
        # 直す。
        text = _ESCAPE.sub(lambda pair: r"\\^" if pair[1] == "^" else pair[0], call())
        return choose(json.loads(text))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ToolFailure(f"{what}の形が違う: {type(exc).__name__}: {exc}") from exc


@dataclass(frozen=True, slots=True)
class LocalGit:
    """`repo` は人間のメインの worktree、`exec_worktree` は実行用の worktree（ブランチ
    `runner/exec`）。"""

    repo: Path
    exec_worktree: Path
    remote: str = "origin"
    branch: str = "main"

    def _git(self, *args: str, cwd: Path | None = None, **kw: Any) -> str:
        return _ok(_run(["git", "-C", str(cwd or self.repo), *args], **kw), f"git {args[0]}")

    def fetch(self) -> None:
        self._git("fetch", "-q", "--prune", self.remote)

    def origin_main(self) -> str:
        return self._git("rev-parse", f"{self.remote}/{self.branch}^{{commit}}")

    def snapshot(self, rev: str) -> RepoView:
        return GitSnapshot(self.repo, rev)

    def commit_files(self, *, base: str, files: Mapping[str, bytes | None], message: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
            self._git("read-tree", base, env=env)
            for path, data in sorted(files.items()):
                if data is None:
                    self._git("update-index", "--force-remove", "--", path, env=env)
                    continue
                blob = self._git("hash-object", "-w", "--stdin", stdin=data)
                self._git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            tree = self._git("write-tree", env=env)
            return self._git("commit-tree", tree, "-p", base, "-m", message)

    def push_branch(self, commit: str, branch: str) -> None:
        if not branch.startswith(_OWNED_BRANCHES):
            raise ToolFailure(f"Voyager Research Engine が書かないブランチ: {branch}")
        self._git("push", "-q", "--force", self.remote, f"{commit}:refs/heads/{branch}")

    def first_seen_times(self, ref: str, card_ids: Sequence[str]) -> dict[str, int]:
        return first_seen_times(self.repo, ref, card_ids)

    def card_first_seen(self, ref: str, card_ids: Sequence[str]) -> dict[str, int]:
        return first_seen_any_place(self.repo, ref, card_ids)

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return self._merge_base(ancestor, descendant).returncode == 0

    def is_ancestor_checked(self, ancestor: str, descendant: str) -> bool:
        completed = self._merge_base(ancestor, descendant)
        # git の約束: 0 = 祖先、1 = 祖先でない、ほか = 失敗。
        if completed.returncode in (0, 1):
            return completed.returncode == 0
        if self._is_commit(ancestor) is True and self._is_commit(descendant) is False:
            raise CommitMissing(f"コミットが手元の履歴に無い: {descendant}")
        detail = completed.stderr.decode(errors="replace").strip()
        raise ToolFailure(f"git merge-base が失敗した: {detail}")

    def _merge_base(self, ancestor: str, descendant: str) -> subprocess.CompletedProcess[bytes]:
        return _run(
            ["git", "-C", str(self.repo), "merge-base", "--is-ancestor", ancestor, descendant]
        )

    def _is_commit(self, name: str) -> bool | None:
        """手元の履歴にあるコミットか。git が答えられなければ `None`（無いとは読まない）。"""
        completed = _run(
            ["git", "-C", str(self.repo), "cat-file", "--batch-check=%(objecttype)"],
            stdin=f"{name}\n".encode(),
        )
        if completed.returncode != 0:
            return None
        return completed.stdout.decode("utf-8", "replace").strip() == "commit"

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        out = self._git("diff", "--name-only", "--no-renames", base, head)
        return tuple(line for line in out.splitlines() if line)

    def ensure_exec_worktree(self) -> None:
        if (self.exec_worktree / ".git").exists():
            return
        self.exec_worktree.parent.mkdir(parents=True, exist_ok=True)
        self._git(
            "worktree",
            "add",
            "-q",
            "-B",
            "runner/exec",
            str(self.exec_worktree),
            f"{self.remote}/{self.branch}",
        )

    def exec_head(self) -> str:
        return self._git("rev-parse", "HEAD", cwd=self.exec_worktree)

    def exec_fast_forward(self, target: str) -> None:
        self._git("merge", "-q", "--ff-only", target, cwd=self.exec_worktree)

    def exec_dirty_paths(self) -> tuple[str, ...]:
        completed = _run(
            [
                "git",
                "-C",
                str(self.exec_worktree),
                "status",
                "--porcelain",
                "-z",
                "--untracked-files=no",
            ]
        )
        _ok(completed, "git status")
        # `-z` の各項目は「XY パス」（先頭の空白を落とさないよう、出力を切り詰めずに読む）。
        entries = completed.stdout.decode("utf-8").split("\0")
        return tuple(sorted(item[3:] for item in entries if len(item) > 3))

    def exec_commit(self, paths: Sequence[str], message: str) -> str:
        self._git("add", "--", *paths, cwd=self.exec_worktree)
        self._git("commit", "-q", "-m", message, "--", *paths, cwd=self.exec_worktree)
        return self.exec_head()

    def exec_undo_commit(self) -> None:
        self._git("reset", "-q", "--soft", "HEAD~1", cwd=self.exec_worktree)
        self._git("reset", "-q", cwd=self.exec_worktree)

    def exec_push(self) -> None:
        self._git(
            "push",
            "-q",
            "--force",
            self.remote,
            "HEAD:refs/heads/runner/exec",
            cwd=self.exec_worktree,
        )

    def exec_untracked(self, prefix: str) -> tuple[str, ...]:
        out = self._git(
            "ls-files", "--others", "--exclude-standard", "--", prefix, cwd=self.exec_worktree
        )
        return tuple(sorted(line for line in out.splitlines() if line))

    def source_digests(self, commit: str) -> SourceDigests:
        from odyssey_fx.common.canonical import code_digest_hex, lock_digest_hex
        from odyssey_fx.common.errors import KernelValueError

        completed = _run(
            ["git", "-C", str(self.repo), "archive", "--format=tar", commit, "--"]
            + ["src/odyssey_fx", "uv.lock"]
        )
        if completed.returncode != 0:
            _ok(completed, "git archive")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            try:
                with tarfile.open(fileobj=BytesIO(completed.stdout)) as archive:
                    archive.extractall(root, filter="data")
                return SourceDigests(
                    code_digest_hex(root / "src" / "odyssey_fx"), lock_digest_hex(root / "uv.lock")
                )
            except (OSError, tarfile.TarError, KernelValueError) as exc:
                raise ToolFailure(f"{commit} の要約値を計算できない: {exc}") from exc

    def repro_checkout(self, path: Path, commit: str) -> None:
        self._check_repro_path(path)
        registered = self._registered(path)
        if registered and path.is_dir():
            head = self._git("rev-parse", "HEAD", cwd=path)
            if head == commit and not self._git("status", "--porcelain", cwd=path):
                self._lock(path)
                return
        if registered or os.path.lexists(path):
            self.repro_discard(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._git("worktree", "add", "-q", "--detach", "--lock", str(path), commit)

    def repro_discard(self, path: Path) -> None:
        self._check_repro_path(path)
        if not self._registered(path):
            raise ToolFailure(f"{path.name} は git の worktree でない（消さずに残す）")
        # 鍵の無い worktree を外すと git は失敗を返すが、次の「消す」が結果を決めるので見ない。
        _run(["git", "-C", str(self.repo), "worktree", "unlock", str(path)])
        completed = _run(["git", "-C", str(self.repo), "worktree", "remove", str(path)])
        if completed.returncode != 0:
            self._lock(path)
            _ok(completed, "git worktree remove")

    def _check_repro_path(self, path: Path) -> None:
        """再現と段の worktree の保存先と名前だけを受け付ける（ほかの worktree に触れない）。"""
        if (
            path.parent != self.exec_worktree.parent
            or not path.name.startswith((WORKTREE_PREFIX, STAGE_WORKTREE_PREFIX))
            or path.is_symlink()
        ):
            raise ToolFailure(f"再現か段の worktree の場所でない: {path}")

    def _registered(self, path: Path) -> bool:
        """`path` がこのリポジトリの worktree として登録されているか（ただのフォルダなら `False`。
        その中で git を呼ぶと、外側のメインの worktree を読んでしまうため先に確かめる）。"""
        wanted = f"worktree {path.resolve()}"
        return wanted in self._git("worktree", "list", "--porcelain").splitlines()

    def _lock(self, path: Path) -> None:
        """鍵を掛ける（既に掛かっていれば git が失敗を返すだけなので見ない）。"""
        _run(["git", "-C", str(self.repo), "worktree", "lock", str(path)])

    def main_checkout(self) -> MainCheckout:
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD")
        status = self._git("status", "--porcelain", "--untracked-files=no")
        return MainCheckout(
            branch=None if branch == "HEAD" else branch,
            head=self._git("rev-parse", "HEAD"),
            clean=not status,
        )

    def main_fast_forward(self, target: str) -> None:
        self._git("merge", "-q", "--ff-only", target)

    def main_file_matches(self, path: str, rev: str) -> bool:
        local = self.repo / path
        completed = _run(["git", "-C", str(self.repo), "cat-file", "blob", f"{rev}:{path}"])
        return (
            local.is_file() and completed.returncode == 0 and local.read_bytes() == completed.stdout
        )

    def main_restore(self, path: str) -> None:
        self._git("checkout", "-q", "--", path)


# 検査の実行 1 本の結論の分け方（`CI_FAILED` の読みと merge の読みで同じ定数を使う）。合格は
# この 3 種だけ。まだ終わっていない（待ち・実行中・外部の状態の待ち）は下の「まだ」。それ以外の
# 結論は、名前を挙げていないもの（`STARTUP_FAILURE`・`STALE` など）も含めてすべて落ちと読む
# （人間の決定「(b)(c) 検査の読み方 = 両方直す（推奨）」の (c)。2026-12-02）。
_PASSED_CONCLUSIONS: Final = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
_PENDING_CONCLUSIONS: Final = frozenset({"", "PENDING", "EXPECTED"})
# 実行し直さない結論（合格 3 種と、後の実行に置き換えられた取り消し）。実行の一覧の結論は
# 小文字なので大文字にそろえて比べる。
_NOT_RERUN_CONCLUSIONS: Final = _PASSED_CONCLUSIONS | {"CANCELLED"}
# GitHub がその実行の再実行をはっきり拒んだときの `gh run rerun` の標準エラーの形。`gh` は
# 再実行の API が HTTP 403 を返したときだけ `run <番号> cannot be rerun; <GitHub の文>` を返し、
# ほかの失敗（接続の失敗・時間切れ・5xx・ほかの 4xx）は `failed to rerun: ...`、実行の読みの失敗は
# `failed to get run: ...` になる（cli/cli v2.92.0 の `pkg/cmd/run/rerun/rerun.go` の `rerunRun`）。
# GitHub の REST の文書は 201 しか挙げておらず、どの結論・状態で 403 を返すかは未確認。
_RERUN_REFUSED: Final = "run {number} cannot be rerun; "
# 403 でも利用の上限（rate limit）は一時の失敗なので、拒否と読まない（ツールの失敗にする）。
_RERUN_TRANSIENT_403: Final = ("rate limit",)


def rerun_refused(number: int, completed: subprocess.CompletedProcess[bytes]) -> bool:
    """`gh run rerun <number>` の失敗が、GitHub のはっきりした拒否か（拒否なら無視してよい）。

    終了コードが 0 でなく、標準エラーのどれかの行が「`run <number> cannot be rerun; `」で始まり、
    利用の上限の文を含まないときだけ拒否。判定できない失敗はすべて拒否でない（ツールの失敗の側）。
    """
    if completed.returncode == 0:
        return False
    prefix = _RERUN_REFUSED.format(number=number)
    for line in completed.stderr.decode("utf-8", "replace").splitlines():
        text = line.strip()
        if text.startswith(prefix):
            return not any(word in text.lower() for word in _RERUN_TRANSIENT_403)
    return False


def _conclusion_and_status(item: Mapping[str, Any]) -> tuple[str, str]:
    """検査の実行 1 本の結論（外部の状態は `state`）と進み具合（外部の状態は無いので終わり）。"""
    conclusion = str(item.get("conclusion") or item.get("state") or "").upper()
    status = str(item.get("status") or "COMPLETED").upper()
    return conclusion, status


def _is_unsettled(conclusion: str, status: str) -> bool:
    """まだ終わっていない実行（待ち・実行中。結論がまだ無い・外部の状態が待ち）。"""
    return status != "COMPLETED" or conclusion in _PENDING_CONCLUSIONS


def _check_key(item: Mapping[str, Any]) -> tuple[str, str, str]:
    """検査の名前（Actions の検査は定義の名前とジョブの名前、外部の状態は文脈の名前）。"""
    if item.get("context") is not None:
        return ("status", "", str(item.get("context")))
    return ("check", str(item.get("workflowName") or ""), str(item.get("name") or ""))


def _run_verdict(item: Mapping[str, Any]) -> Checks:
    """検査の実行 1 本の合否（まだ実行中・合格・落ち）。

    合格は `SUCCESS`・`NEUTRAL`・`SKIPPED` だけ。取り消し（`CANCELLED`）も 1 本としては落ち
    （置き換えられた古い取り消しを落ちに数えないのは、いちばん新しい 1 本だけを見る
    `checks_from_rollup` の規則。#214）。
    """
    conclusion, status = _conclusion_and_status(item)
    if _is_unsettled(conclusion, status):
        return Checks.PENDING
    if conclusion in _PASSED_CONCLUSIONS:
        return Checks.PASS
    return Checks.FAIL


class _BodyCi(Enum):
    """いまの head の本体の CI（`ci.yml`）の様子（D33 第15.2節）。"""

    NOT_STARTED = "起動していない"
    RUNNING = "実行中"
    FINISHED = "終わった"


def _is_body(item: Mapping[str, Any]) -> bool:
    """本体の CI の行か（ワークフローの名前で見分ける。外部の状態はどのワークフローでもない）。"""
    return item.get("context") is None and item.get("workflowName") == BODY_WORKFLOW


def _time_or_empty(value: object) -> str:
    """時刻の欄の値。無い・未設定（`_UNSET_TIME`）なら空。"""
    text = str(value or "")
    return "" if text == _UNSET_TIME else text


def _run_of(item: Mapping[str, Any]) -> int:
    """本体の CI の行がどの実行の物か（実行の識別子 `databaseId`）。読めなければツールの失敗
    （D52 の仮置き 53）。"""
    matched = _RUN_IN_URL.search(str(item.get("detailsUrl") or ""))
    if matched is None:
        raise ToolFailure(f"検査の行から実行の識別子を読めない: {_required_name(item)}")
    return int(matched.group(1))


def _body_ci(rollup: Sequence[Mapping[str, Any]]) -> _BodyCi:
    """本体の CI の様子を、検査の一覧だけから読む（D33 第15.2節。D52 の決定 38・44）。

    - 行が 1 つも無ければ「起動していない」（決定 43）。
    - いちばん新しい実行（始まりの時刻がいちばん新しい行を持つ実行。同じ時刻なら一覧で後の行の
      実行。D52 の仮置き 53・54）に、終わっていない行があるか、まとめ役がまだ無ければ「実行中」。
      どちらでもなければ「終わった」。
    - 終わっていない行に始まりの時刻が無ければ、どの実行の物でも「実行中」（仮置き 54）。
      終わった行に始まりの時刻が無ければ、終わりの時刻で代える（D52 の仮置き 57）。
      未設定の形（`_UNSET_TIME`）を「無い」と読むのはここだけで、下の合否の読みは変えない
      （仮置き 55）。
    """
    rows = [(_run_of(item), item) for item in rollup if _is_body(item)]
    if not rows:
        return _BodyCi.NOT_STARTED
    moments: list[tuple[str, int, int]] = []
    unsettled: set[int] = set()
    for index, (run, item) in enumerate(rows):
        started = _time_or_empty(item.get("startedAt"))
        if _is_unsettled(*_conclusion_and_status(item)):
            if not started:
                return _BodyCi.RUNNING
            unsettled.add(run)
        moments.append((started or _time_or_empty(item.get("completedAt")), index, run))
    _, _, latest = max(moments)
    summarized = any(run == latest and _required_name(item) == _BODY_SUMMARY for run, item in rows)
    return _BodyCi.FINISHED if summarized and latest not in unsettled else _BodyCi.RUNNING


def checks_from_rollup(rollup: Sequence[Mapping[str, Any]]) -> Checks:
    """PR の検査の一覧（`gh pr view --json statusCheckRollup`）から検査の合否を読む。

    本体の CI が実行中の間（`_body_ci`）は、本体の CI の行をまだ読まない: 1 台の落ち・ほかの
    ジョブの落ち・同じ head の古い実行の落ちがあっても「まだ」（D52 の決定 38）。ほかの検査（台帳
    など）の落ちは、終わりを待たずに落ち（決定 42）。起動していない・終わったときは、一覧の
    すべてを `_latest_checks` の規則で読む（D33 第15.3節の表）。
    """
    if _body_ci(rollup) is not _BodyCi.RUNNING:
        return _latest_checks(rollup)
    others = _latest_checks([item for item in rollup if not _is_body(item)])
    return Checks.FAIL if others is Checks.FAIL else Checks.PENDING


def _latest_checks(rollup: Sequence[Mapping[str, Any]]) -> Checks:
    """検査ごとにいちばん新しい実行を見て、一覧の全体の合否を読む。

    台帳の検査（`ledger.yml`）は「PR を開いた」と「自動 merge を有効にした」の両方で実行され、前の
    実行を取り消す。取り消された古い実行は、新しい実行が置き換えた検査であり、CI の落ちではない
    （GitHub の必須の検査も新しい実行の結果で数える）。そこで、同じ名前の検査が複数あるときは
    次のように読む:

    - その検査の実行のどれかがまだ終わっていない（待ち・実行中。開始の時刻がまだ無くてもよい）
      なら、その検査は「まだ」。新旧を時刻で決めない（置き換えの実行が待ちの間に、取り消された
      古い実行を落ちと数えない。古い合格を合格とも数えない）。
    - すべて終わっているなら、いちばん新しい実行（`startedAt`。無ければ `completedAt`。同じ時刻・
      時刻なしは一覧で後のもの）だけを見る。それが合格（`SUCCESS`・`NEUTRAL`・`SKIPPED`）で
      なければ落ち（取り消し・失敗に加え、起動の失敗・古くなった実行など名前を挙げていない
      結論も落ち。2026-12-02 の人間の決定の (c)。結論の分け方は merge の読みと同じ定数）。

    全体は、どれかの検査が落ちなら落ち、そうでなくどれかが「まだ」なら「まだ」、ほかは合格。
    """
    runs: dict[tuple[str, str, str], list[tuple[str, int, Mapping[str, Any]]]] = {}
    for index, item in enumerate(rollup):
        moment = str(item.get("startedAt") or item.get("completedAt") or "")
        runs.setdefault(_check_key(item), []).append((moment, index, item))
    checks = Checks.PASS if runs else Checks.PENDING
    for listed in runs.values():
        verdicts = [_run_verdict(item) for _, _, item in listed]
        if Checks.PENDING in verdicts:
            verdict = Checks.PENDING
        else:
            _, _, newest = max(listed, key=lambda entry: (entry[0], entry[1]))
            verdict = _run_verdict(newest)
        if verdict is Checks.FAIL:
            return Checks.FAIL
        if verdict is Checks.PENDING:
            checks = Checks.PENDING
    return checks


def _required_name(item: Mapping[str, Any]) -> str:
    """必須の検査として GitHub が照らす名前（Actions の検査はジョブの名前、外部の状態は文脈の名前。
    定義（workflow）の名前は問わない）。"""
    if item.get("context") is not None:
        return str(item.get("context"))
    return str(item.get("name") or "")


def _required_verdict(listed: Sequence[tuple[str, int, Mapping[str, Any]]]) -> RequiredCheck:
    """必須の検査 1 つの読み（D33 の仮置き 3。厳しい側に読む）。"""
    if not listed:
        return RequiredCheck.MISSING
    finished: list[tuple[str, int, str]] = []
    for moment, index, item in listed:
        conclusion, status = _conclusion_and_status(item)
        if _is_unsettled(conclusion, status):
            return RequiredCheck.PENDING
        finished.append((moment, index, conclusion))
    _, _, newest = max(finished)
    if newest not in _PASSED_CONCLUSIONS:
        return RequiredCheck.FAILED
    # 取り消し（後の実行に置き換えられた実行）は落ちに数えない。ほかの合格でない結論はすべて落ち
    # （`STARTUP_FAILURE`・`STALE` など、名前を挙げていない結論も厳しい側に読む）。
    if any(
        conclusion not in _PASSED_CONCLUSIONS and conclusion != "CANCELLED"
        for _, _, conclusion in finished
    ):
        return RequiredCheck.STALE_FAILURE
    return RequiredCheck.READY


def required_checks_from_rollup(
    rollup: Sequence[Mapping[str, Any]],
) -> tuple[tuple[str, RequiredCheck], ...]:
    """PR の検査の一覧から、必須の検査の名前ごとの読み（D33 の決定 13・仮置き 3）。

    名前ごとに、(i) どの実行も待ち・実行中でない、(ii) 取り消し以外の落ちが 1 本も無い、
    (iii) いちばん新しい実行（開始の時刻。無ければ終わりの時刻。同じなら一覧で後のもの）が合格
    （`SUCCESS`・`NEUTRAL`・`SKIPPED`）のとき「merge できると読める」。名前が一覧に無ければ
    「まだ」（`MISSING`）。

    本体の CI が実行中の間は、まとめ役の名前が一覧に無くても、古い実行のまとめ役の結果が
    残っていても、「待ち・実行中」（`PENDING`）と読む（D33 第15.3節。待ちの時計が進む）。
    本体の CI の行が 1 つも無ければ、今までどおり「一覧に無い」（終わりの時計。D52 の決定 43）。

    `checks_from_rollup`（`CI_FAILED` に使う。いちばん新しい 1 本だけを見る）は変えない。再実行
    （同じ実行の次の試み）の前の試みは、GitHub の検査の一覧に出ない（PR #244 で確かめた。D33
    §3.10 の 2）ので、Voyager Research Engine の再実行が合格すれば「merge できる」と読める。
    """
    runs: dict[str, list[tuple[str, int, Mapping[str, Any]]]] = {
        name: [] for name in REQUIRED_CHECKS
    }
    for index, item in enumerate(rollup):
        name = _required_name(item)
        if name in runs:
            moment = str(item.get("startedAt") or item.get("completedAt") or "")
            runs[name].append((moment, index, item))
    verdicts = {name: _required_verdict(listed) for name, listed in runs.items()}
    if _body_ci(rollup) is _BodyCi.RUNNING:
        verdicts[_BODY_SUMMARY] = RequiredCheck.PENDING
    return tuple((name, verdicts[name]) for name in REQUIRED_CHECKS)


#: `gh api` が HTTP の失敗を返すときの標準エラーの行の終わり（`gh: <GitHub の文> (HTTP <番号>)`。
#: 2026-12-02 に gh 2.92.0 で無い issue を読んで `gh: Not Found (HTTP 404)` を確かめた）。404 は
#: 無い・見えない所へ移された issue、410 は消された issue（GitHub の REST「Get an issue」の文書）。
_ISSUE_GONE_STATUSES: Final = ("(HTTP 404)", "(HTTP 410)")


def issue_gone(completed: subprocess.CompletedProcess[bytes], repository_url: str) -> bool:
    """issue の読み（`gh api repos/{owner}/{repo}/issues/<番号>`）の結果から、その issue がこの
    リポジトリに無いと GitHub が答えたか（人間の決定「issue が無ければ閉じたとみなす（推奨）」。
    2026-12-02）。

    - 読みが失敗し、標準エラーのどれかの行が `(HTTP 404)`・`(HTTP 410)` で終わる: 無い。
    - 読みが成功し、issue の `repository_url` がこのリポジトリ（`repository_url`。`gh api
      repos/{owner}/{repo}` の `url`）と違う: 無い（見える所への移管。GitHub は移った先を 301 で
      示し、`gh` はそれを読む【未確認: 移した issue で確かめていない】）。
    - ほか（接続の失敗・時間切れ・5xx・ほかの 4xx・読めない応答・このリポジトリの issue）:
      無いと言えない（`False`。呼び手は今までどおりツールの失敗にする）。
    """
    if completed.returncode != 0:
        lines = completed.stderr.decode("utf-8", "replace").splitlines()
        return any(line.strip().endswith(_ISSUE_GONE_STATUSES) for line in lines)
    if not repository_url:
        return False
    try:
        found = json.loads(completed.stdout.decode("utf-8", "replace"))
    except ValueError:
        return False
    if not isinstance(found, dict) or not found.get("repository_url"):
        return False
    return str(found["repository_url"]).rstrip("/").lower() != repository_url.rstrip("/").lower()


def _pull_status(number: int, data: Mapping[str, Any]) -> PullStatus:
    """PR の様子（`gh pr view --json` の応答）。このリポジトリのブランチの PR でなければ
    `ToolFailure`。"""
    if data["isCrossRepository"] is not False:
        raise ToolFailure(f"PR #{number} は、このリポジトリのブランチの PR ではない")
    rollup = data["statusCheckRollup"] or []
    merge = data["mergeCommit"] or {}
    closed = data["closedAt"]
    return PullStatus(
        state=PrState(str(data["state"])),
        checks=checks_from_rollup(rollup),
        merge_commit=merge.get("oid") if isinstance(merge, dict) else None,
        closed_at=str(closed).replace(".000", "") if closed else None,
        head=str(data["headRefOid"]) if data["headRefOid"] else None,
        branch=str(data["headRefName"]) if data["headRefName"] else None,
        required=required_checks_from_rollup(rollup),
        auto_merge=bool(data["autoMergeRequest"]),
        merge_state=str(data["mergeStateStatus"]) if data["mergeStateStatus"] else None,
    )


def _main_run(item: Mapping[str, Any]) -> MainRun:
    """実行の一覧の 1 行。欄が欠けている・空なら `KeyError`・`ValueError`（読めない一覧として扱う。
    終わったのに結論が空の行も、合格とも落ちとも読まない）。"""
    values = {key: str(item[key] or "") for key in ("headSha", "status", "updatedAt", "url")}
    conclusion = str(item.get("conclusion") or "").lower()
    status = values["status"].lower()
    missing = [key for key, value in values.items() if not value]
    if status == "completed" and not conclusion:
        missing.append("conclusion")
    if missing:
        raise ValueError(f"空の欄: {', '.join(missing)}")
    parse_time(values["updatedAt"])  # 時刻として読めなければ `ValueError`
    return MainRun(
        number=int(item["number"]),
        identifier=int(item["databaseId"]),
        status=status,
        conclusion=conclusion,
        head=values["headSha"],
        updated_at=values["updatedAt"],
        url=values["url"],
    )


@dataclass(frozen=True, slots=True)
class GhGitHub:
    """`gh` の呼び出し（リポジトリは `repo` の origin）。"""

    repo: Path

    def _gh(self, *args: str, stdin: bytes | None = None) -> str:
        return _ok(_run(["gh", *args], cwd=self.repo, stdin=stdin), f"gh {' '.join(args[:2])}")

    def create_pr(self, *, branch: str, title: str, body: str) -> int:
        path = f"repos/{{owner}}/{{repo}}/pulls?head={{owner}}:{branch}&base=main&state=open"
        existing = _read(
            f"ブランチ {branch} の PR の一覧",
            lambda: self._gh("api", path),
            lambda rows: own_pulls(rows, branch),
        )
        if existing:
            # 前の 1 歩が PR を作った後に止まった: 同じブランチの開いた PR を使う（本文は
            # 作り直さない）。
            return existing[0]
        out = self._gh(
            "pr",
            "create",
            "--base",
            "main",
            "--head",
            branch,
            "--title",
            title,
            "--body-file",
            "-",
            stdin=body.encode("utf-8"),
        )
        matched = _PR_URL.search(out)
        if matched is None:
            raise ToolFailure("gh pr create の出力から PR の番号を読めない")
        return int(matched.group(1))

    def pr_status(self, number: int) -> PullStatus:
        # 1 回の読みで、状態・head・ブランチ・検査の一覧・自動 merge の指定・merge の可否の表示を
        # 読む（同じ応答から読むので食い違わない。D33 §3.1）。
        return _read(
            f"PR #{number} の様子",
            lambda: self._gh(
                "pr",
                "view",
                str(number),
                "--json",
                "state,mergeCommit,closedAt,statusCheckRollup,headRefOid,headRefName,"
                "autoMergeRequest,mergeStateStatus,isCrossRepository",
            ),
            lambda data: _pull_status(number, data),
        )

    def request_merge(self, number: int, head: str) -> str | None:
        # 自動 merge の旗と管理者の迂回の旗は付けない（D33 の決定 1、D25 §6.4）。読んだ head と
        # 違えば GitHub が拒む（`--match-head-commit`。決定 2）。拒否はツールの失敗にしない
        # （仮置き 5）。
        completed = _run(
            ["gh", "pr", "merge", str(number), "--merge", "--match-head-commit", head],
            cwd=self.repo,
        )
        if completed.returncode == 0:
            return None
        text = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace")
        first = next((line.strip() for line in text.splitlines() if line.strip()), "")
        return (first or f"終了コード {completed.returncode}")[:_REFUSAL_CHARS]

    def was_closed(self, number: int) -> bool:
        out = self._gh(
            "api",
            "--paginate",
            f"repos/{{owner}}/{{repo}}/issues/{number}/events",
            "--jq",
            '.[] | select(.event == "closed") | .id',
        )
        return any(line.strip() for line in out.splitlines())

    def merge_rule_results(self) -> Mapping[str, str]:
        out = self._gh(
            "api",
            "--paginate",
            "repos/{owner}/{repo}/rulesets/rule-suites?ref=refs/heads/main&time_period=day"
            "&per_page=100",
            "--jq",
            ".[] | [.after_sha, .result] | @tsv",
        )
        found: dict[str, str] = {}
        for line in out.splitlines():
            sha, _, result = line.strip().partition("\t")
            if sha and result:
                found[sha] = result
        return found

    def main_runs(self) -> tuple[MainRun, ...]:
        return _read(
            "main の実行の一覧",
            lambda: self._gh(
                "run",
                "list",
                "--workflow",
                "ci.yml",
                "--branch",
                "main",
                "--event",
                "push",
                "--json",
                "databaseId,number,headSha,status,conclusion,createdAt,updatedAt,url",
                "-L",
                "50",
            ),
            lambda rows: tuple(_main_run(item) for item in rows),
        )

    def rerun_checks(self, number: int) -> None:
        """PR のブランチの直近の実行（持ち主のアカウントが始めた、このリポジトリのブランチの物だけ）
        のうち、合格でも取り消しでもない終わった実行を実行し直す。

        対象は、結論が合格（`success`・`neutral`・`skipped`）でも取り消し（`cancelled`。後の実行に
        置き換えられた実行）でもなく、空（まだ終わっていない）でもない実行すべて（`failure` に
        加え、`timed_out`・`startup_failure`・`action_required`・`stale` など名前を挙げていない
        結論も。2026-12-02 の人間の決定の (b)）。GitHub の再実行がどの結論を受け付けるかは公式の
        文書に書かれていない（未確認）ので、対象から外す結論は決めない。GitHub がはっきり拒んだ
        再実行（`rerun_refused`）だけはツールの失敗にせず、次の実行へ進む（次の歩の読みで
        決まる。2 回目の落ちは今までどおり `CI_FAILED`）。接続の失敗・時間切れ・サーバー側の
        失敗・`gh` が無いなど、拒否と判定できない失敗は、直す前と同じくツールの失敗
        （人間の決定「副作用を直してから merge（推奨）」。2026-12-02）。直近の実行の一覧が読め
        ないときと、1 本も無いときもツールの失敗。
        """
        branch = _read(
            f"PR #{number} のブランチの名前",
            lambda: self._gh("pr", "view", str(number), "--json", "headRefName"),
            lambda data: str(data["headRefName"]),
        )
        path = f"repos/{{owner}}/{{repo}}/actions/runs?branch={branch}&actor={{owner}}&per_page=100"
        failed = _read(
            f"ブランチ {branch} の実行の一覧",
            lambda: self._gh("api", path),
            lambda data: [
                int(run["id"])
                for run in recent_own_runs(data["workflow_runs"])
                if str(run["conclusion"] or "").upper()
                not in _PENDING_CONCLUSIONS | _NOT_RERUN_CONCLUSIONS
            ],
        )
        for run in failed:
            completed = _run(["gh", "run", "rerun", str(run), "--failed"], cwd=self.repo)
            if not rerun_refused(run, completed):
                _ok(completed, "gh run rerun")

    def close_pr(self, number: int) -> None:
        self._gh("pr", "close", str(number))

    def create_issue(self, *, title: str, body: str, label: str) -> int:
        completed = _run(
            ["gh", "issue", "create", "--title", title, "--body-file", "-", "--label", label],
            cwd=self.repo,
            stdin=body.encode("utf-8"),
        )
        if completed.returncode != 0:
            # ラベルがまだ無い（人間が作る。PR 本文の「人間が行うこと」）ときはラベルなしで作る。
            completed = _run(
                ["gh", "issue", "create", "--title", title, "--body-file", "-"],
                cwd=self.repo,
                stdin=body.encode("utf-8"),
            )
        out = _ok(completed, "gh issue create")
        matched = _ISSUE_URL.search(out)
        if matched is None:
            raise ToolFailure("gh issue create の出力から issue の番号を読めない")
        number = int(matched.group(1))
        self._lock_issue(number)
        return number

    def _lock_issue(self, number: int) -> None:
        """作った issue に鍵をかける。かけられなくても issue は使うので、失敗は標準エラーのログに
        書くだけにする。"""
        completed = _run(["gh", "issue", "lock", str(number)], cwd=self.repo)
        if completed.returncode != 0:
            reason = completed.stderr.decode("utf-8", "replace").strip()
            print(f"issue #{number} に鍵をかけられない: {reason}", file=sys.stderr)

    def open_issues(self, title: str) -> tuple[int, ...]:
        path = "repos/{owner}/{repo}/issues?creator={owner}&state=open&per_page=100"
        return _read(
            "issue の一覧",
            lambda: self._gh("api", "--paginate", "--slurp", path),
            lambda pages: owner_issues((row for page in pages for row in page), title),
        )

    def comment(self, number: int, body: str) -> None:
        self._gh("issue", "comment", str(number), "--body-file", "-", stdin=body.encode("utf-8"))

    def comments(self, number: int) -> tuple[Comment, ...]:
        """持ち主が issue に書いたコメント。GitHub がその issue は無い（消された・移された）と
        答えたときは `IssueGone`（Voyager Research Engine は止まりの問いを新しい issue で出し直す。
        人間の決定「新しい issue で問い直す（推奨）」）。ほかの読めない失敗は今までどおり
        `ToolFailure`。"""
        completed = _run(
            ["gh", "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{number}/comments"],
            cwd=self.repo,
        )
        if completed.returncode != 0 and self._issue_gone(number):
            raise IssueGone(f"issue #{number} は無い（消された・移された）")
        return _read(
            f"issue #{number} のコメント", lambda: _ok(completed, "gh api"), owner_comments
        )

    def close_issue(self, number: int) -> None:
        """issue を閉じる。閉じられず、GitHub がその issue は無い（消された・移された）と答えたとき
        だけ、閉じたのと同じに扱う（人間の決定「issue が無ければ閉じたとみなす（推奨）」。
        2026-12-02）。接続の失敗・判定できない失敗は今までどおりツールの失敗（呼び手は理由を残し、
        次の 1 歩でやり直す）。"""
        completed = _run(["gh", "issue", "close", str(number)], cwd=self.repo)
        if completed.returncode != 0 and self._issue_gone(number):
            return
        _ok(completed, "gh issue close")

    def _issue_gone(self, number: int) -> bool:
        """その issue がこのリポジトリに無いと GitHub が答えたか（`issue_gone`）。リポジトリ
        そのものを読めないとき（権限・接続）は、issue の 404 を「無い」と読まない（`False`）。"""
        repository = _run(["gh", "api", "repos/{owner}/{repo}", "--jq", ".url"], cwd=self.repo)
        if repository.returncode != 0:
            return False
        issue = _run(["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{number}"], cwd=self.repo)
        return issue_gone(issue, repository.stdout.decode("utf-8", "replace").strip())


class LocalProcesses:
    def alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:
            finished, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return True
        return finished == 0

    def is_group_leader(self, pid: int) -> bool:
        try:
            return os.getpgid(pid) == pid
        except ProcessLookupError:
            return False

    def group_alive(self, group: int) -> bool:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def signal_group(self, group: int, signal: int) -> None:
        try:
            os.killpg(group, signal)
        except ProcessLookupError:
            return

    def spawn(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        state_dir: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: int | None = None,
    ) -> int:
        """包みは Voyager Research Engine のコードのルートディレクトリ（`tools` を import できる
        場所）から起動し、`command` だけを `cwd` で実行する（エージェント入力用ディレクトリには
        `tools/` が無い。Codex 2 巡目の指摘）。`env` と `timeout_seconds` は包みに渡し、
        包みが `command` にだけ当てる。"""
        state_dir.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(  # noqa: S603 - このプログラムが組み立てた固定のコマンド
            command_line(state_dir, cwd, command, env=env, timeout_seconds=timeout_seconds),
            cwd=_CODE_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return process.pid


class LocalSystem:
    def boot_id(self) -> str:
        completed = _run(["sysctl", "-n", "kern.boottime"])
        return completed.stdout.decode().strip() if completed.returncode == 0 else ""

    def free_disk_bytes(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def free_memory_bytes(self) -> int:
        completed = _run(["vm_stat"])
        return (
            free_memory_from_vm_stat(completed.stdout.decode()) if completed.returncode == 0 else 0
        )


#: データの誤りで失敗した run の状態（`RunStatus.FAILED_DATA_ERROR` と同じ値。テストが確かめる）。
_FAILED_DATA_ERROR: Final = "FAILED_DATA_ERROR"


@dataclass(frozen=True, slots=True)
class LocalEvaluation:
    """評価の基盤のコマンドと成果物の識別子の読み取り（中身は変えない。D25 §2.2）。"""

    snapshots: Path
    odyssey: tuple[str, ...] = ("uv", "run", "--frozen", "odyssey-fx")

    def ledger_check(self, worktree: Path, out: Path) -> int:
        # 出力は版ごとの一覧（判定の値を含みうる）なので読まずに捨て、終了コードだけを見る。
        completed = subprocess.run(  # noqa: S603 - 固定のコマンド
            [
                *self.odyssey,
                "experiment",
                "ledger",
                "--repo-root",
                str(worktree),
                "--out",
                str(out),
            ],
            cwd=worktree,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return completed.returncode

    def prepare(self, worktree: Path, verification: Verification) -> PreregChecks:
        from odyssey_fx.app.composition import prepare_search
        from odyssey_fx.app.config.loader import ConfigError
        from odyssey_fx.common.errors import KernelValueError
        from odyssey_fx.marketdata.domain.errors import PartitionFileDamaged

        loaded = verification.loaded
        if loaded is None:
            raise ToolFailure("読込の結果が無い（準備の検査を当てられない）")
        started = time.monotonic()
        try:
            prepare_search(loaded=loaded, snapshots_root=self.snapshots, repo_root=worktree)
        except (PartitionFileDamaged, OSError) as exc:
            # 足のファイルが無い・壊れているのはデータの保存先の故障で、カードの中身の理由ではない。
            raise ToolFailure(f"準備の検査で snapshot を開けない: {type(exc).__name__}") from exc
        except (ConfigError, KernelValueError) as exc:
            raise PrepareFailed(type(exc).__name__) from exc
        seconds = int(time.monotonic() - started)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS はバイト、Linux はキロバイト。
        max_rss = rss if sys.platform == "darwin" else rss * 1024
        return PreregChecks(
            trial_count=verification.trial_count,
            rejected_count=verification.rejected_count,
            seconds=seconds,
            max_rss_bytes=max_rss,
        )

    def binding(self, version_dir: Path) -> Binding | None:
        from odyssey_fx.common.errors import KernelValueError
        from odyssey_fx.evaluation.adapters.fs_store import read_ledger_binding

        try:
            found = read_ledger_binding(version_dir)
        except (OSError, ValueError, KernelValueError):
            return None
        if found is None:
            return None
        return Binding(experiment_id=found.experiment_id.hex, execution=found.execution)

    def run_ids(self, version_dir: Path) -> tuple[str, ...]:
        import polars as pl

        found: set[str] = set()
        try:
            tables = sorted((version_dir / "search").rglob("trial_units.parquet"))
        except OSError as exc:
            raise RunIdsUnreadable(f"search: {type(exc).__name__}") from exc
        for table in tables:
            try:
                column = pl.read_parquet(table, columns=["run_id"])["run_id"]
            except (OSError, pl.exceptions.PolarsError) as exc:
                # 読めない表を飛ばすと「無い」と区別できず、共有の run の詳細を消しうる
                # （D32 の仮置き 20・21）。読めないことを呼び手に渡す。
                raise RunIdsUnreadable(f"{table.name}: {type(exc).__name__}") from exc
            found |= {str(value) for value in column.to_list() if value}
        return tuple(sorted(item for item in found if re.fullmatch(r"[0-9a-f]{64}", item)))

    def failed_periods(self, version_dir: Path) -> tuple[FailedPeriod, ...]:
        import polars as pl

        tables = sorted((version_dir / "search").rglob("trial_units.parquet"))
        if not tables:
            raise RunIdsUnreadable("trial_units.parquet が無い")
        columns = ["fold_index", "phase", "run_id", "run_status"]
        found: set[FailedPeriod] = set()
        for table in tables:
            group = table.parent.name
            try:
                rows = pl.read_parquet(table, columns=columns).iter_rows()
                for fold, phase, run_id, status in rows:
                    if status == _FAILED_DATA_ERROR:
                        found.add(FailedPeriod(f"{group}/fold{fold}/{phase}", str(run_id)))
            except (OSError, pl.exceptions.PolarsError) as exc:
                raise RunIdsUnreadable(f"{table.name}: {type(exc).__name__}") from exc
            # 経路の区間の終わりの記録（残高などの項目は使わない）。
            for path in sorted((table.parent / "path").glob("s*.json")):
                if path.name.endswith(".start.json"):
                    continue
                try:
                    item = json.loads(path.read_text(encoding="utf-8"))
                    if item["run_status"] == _FAILED_DATA_ERROR:
                        found.add(FailedPeriod(f"{group}/path/{path.stem}", str(item["run_id"])))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise RunIdsUnreadable(f"経路の記録: {type(exc).__name__}") from exc
        return tuple(sorted(found, key=lambda item: (item.period, item.run_id)))

    def fix_available(self) -> bool:
        return importlib.util.find_spec("odyssey_fx.app.candidate_fixation") is not None

    def declaration_required(self) -> bool:
        """最終検証のコマンドがまだ引数 `--declaration` を持つか（申告の撤去の PR 4b の前）。"""
        spec = importlib.util.find_spec("odyssey_fx.app.cli.main")
        if spec is None or spec.origin is None:
            return True
        return '"--declaration"' in Path(spec.origin).read_text(encoding="utf-8")
