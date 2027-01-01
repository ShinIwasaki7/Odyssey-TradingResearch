"""Voyager Research Engine（`tools.ops.research_runner`）のテストの人工の世界。

本物の run・GitHub・origin・エージェントには触れない。git の履歴と GitHub の PR・issue を辞書で持つ
偽物（`World`）と、偽のプロセス・包み・評価の基盤・エージェントを組み、`Runner` に渡す。

- 履歴の各コミットは、作業場（`tests.fixtures.hypothesis_cards.workspace` にテスト用の第 5 版を
  置いたもの）の上に重ねるファイルの辞書を持つ。台帳は空のファイルから始める（人工の行だけを足す）。
- 偽の GitHub は、Voyager Research Engine が作った PR に CI の段
  （`tools.ops.runner_ci.cli.run_checks`）を本物のまま当て、全部の検査が通れば必須の検査 2 つが
  合格したとする（作った 1 歩の中では CI の途中）。Voyager Research Engine が merge を頼む
  （`request_merge`）と、読んだ head が PR の head と同じで検査が合格なら merge の
  コミットの方式で main に入る（D33 の決定 1・2）。規則の評価の記録は、merge ごとに
  `World.rule_result`（既定 `pass`）を残す。
- コメントと issue の行は、GitHub が付ける書き手の印（`author_association`。既定は持ち主）を持つ。
  Voyager Research Engine が読む物は、本物の口と同じ関数（`github_rows`）で選ぶ。
- 台帳の行・カード・記録はすべて人工の値（成績・判定の値・価格を読まない・書かない）。
"""

from __future__ import annotations

import itertools
import json
import shutil
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.app.config.research_policy import load_research_policy
from tests.fixtures.hypothesis_cards import card_bytes, card_data, install_policy_v5, workspace
from tests.fixtures.runner_ci import trial_ledger
from tests.fixtures.spread_table import write_spread_version
from tools.ops.baselines.prereg import EXPERIMENT_PREFIX
from tools.ops.hypothesis_cards.generate import PreregChecks
from tools.ops.hypothesis_cards.queue import card_path, outcome_path
from tools.ops.hypothesis_cards.repo import (
    EXPERIMENTS_DIR,
    DirView,
    OverlayView,
    RepoView,
    ToolFailure,
)
from tools.ops.hypothesis_cards.screening import Verification
from tools.ops.research_runner.adapters import (
    REQUIRED_CHECKS,
    checks_from_rollup,
    required_checks_from_rollup,
)
from tools.ops.research_runner.cloud import LedgerSource
from tools.ops.research_runner.compute import COMPUTE_PATH
from tools.ops.research_runner.github_rows import (
    own_pulls,
    owner_comments,
    owner_issues,
    recent_own_runs,
)
from tools.ops.research_runner.intake import INTAKE_PATH
from tools.ops.research_runner.ports import (
    Binding,
    Checks,
    Comment,
    FailedPeriod,
    GateInputs,
    GateResult,
    IssueGone,
    MainCheckout,
    MainRun,
    PrState,
    PullStatus,
    RequiredCheck,
    RunIdsUnreadable,
    SourceDigests,
    WorkerOutput,
    WorkerPoll,
    WorkerRequest,
    WorkerStatus,
    WorkerUnavailable,
    WrapperContract,
)
from tools.ops.research_runner.repro import MANIFEST_FILE, OUTCOME_FILE, REPRO_JOB_FLOOR
from tools.ops.research_runner.runner import CloudPorts, Paths, Ports, Runner
from tools.ops.research_runner.screening import SCREENING_CONFIG_PATH
from tools.ops.research_runner.stage_runs import LEDGER_SWITCHES
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.store import VersionStores
from tools.ops.runner_ci.cli import run_checks
from tools.ops.runner_ci.model import Change, ChangeStatus, CheckInput, PullRequest, Status
from tools.ops.runner_ci.regen import REGENERATOR

TRIAL = "research/trial_ledger.jsonl"
REVIEW = "research/adoption_reviews.jsonl"
FINAL = "research/final_validations.jsonl"
LEDGERS = (TRIAL, REVIEW, FINAL)
START = datetime(2026, 11, 24, 1, 0, tzinfo=UTC)  # 月曜 10:00 JST

#: 回復と merge のテストが共有する人間の口のカード（`_inject` が使う。D35 の PR 2-3 で寄せた）。
CARD_ID = "h-20261120-dual-ema"
EXPERIMENT = "c_h20261120_dual_ema_gbpusd"
QUEUE = f"research/hypotheses/queue/{CARD_ID}.yaml"
RAW = card_bytes(card_data())
#: 偽の git が、どのコミットについても答えるプログラムと依存の一覧の要約値（人工の値）。
SOURCE = SourceDigests(code="c" * 64, lock="d" * 64)
#: 名前があることだけを見る記録の中身（読めば、元のコミットが無いので失敗する）。
NAME_ONLY = b"{}"


def origin_outcome(commit: str | None, **changes: Any) -> bytes:
    """元の計算の結末の記録の人工の写し（Voyager Research Engine が再現の起動の前に読む項目だけ。
    D56 §4.1 の 2026-12-28 の注記）。"""
    data = {
        "git_commit": commit,
        "git_dirty": False,
        "code_digest": SOURCE.code,
        "lock_digest": SOURCE.lock,
    }
    return json.dumps({**data, **changes}).encode("utf-8")


@dataclass
class Commit:
    identifier: str
    parents: tuple[str, ...]
    files: dict[str, bytes]


@dataclass
class FakePr:
    number: int
    branch: str
    title: str
    body: str
    commit: str
    base: str
    state: PrState = PrState.OPEN
    auto: bool = False
    ci_ok: bool = True
    ci_messages: tuple[str, ...] = ()
    forced_fail: int = 0
    reruns: int = 0
    merge_commit: str | None = None
    #: 作った時刻（同じ 1 歩の中では CI がまだ実行中とする）。
    created_at: datetime | None = None
    #: 必須の検査の読みをテストが決める（`None` なら CI の結果から作る）。
    required: tuple[tuple[str, RequiredCheck], ...] | None = None
    #: 検査の一覧（`statusCheckRollup` の形）をテストが決める（本物の読み方に当てる）。
    rollup: list[dict[str, Any]] | None = None
    #: merge の頼みを GitHub が拒む文（`None` なら受ける）。
    merge_refusal: str | None = None
    #: フォーク（ほかのリポジトリ）のブランチか・向き先のブランチ。
    fork: bool = False
    target: str = "main"
    #: ブランチの名前で引いた検査の実行の、ブランチのあるリポジトリの番号（1 がこのリポジトリ。
    #: 新しい順）。
    run_repositories: tuple[int, ...] = (1,)

    def row(self) -> dict[str, Any]:
        """GitHub の PR の一覧の 1 行（Voyager Research Engine が読む欄だけ）。"""
        return {
            "number": self.number,
            "head": {"ref": self.branch, "repo": {"id": 2 if self.fork else 1}},
            "base": {"ref": self.target, "repo": {"id": 1}},
        }


@dataclass(frozen=True, slots=True)
class FakeComment:
    """issue のコメント 1 つ。"""

    identifier: str
    body: str
    created_at: str
    #: 書き手の印（`None` は印の無い行）。
    association: str | None = "OWNER"
    #: Voyager Research Engine が書いたか（テストが人間の書き込みと分けるための印。GitHub の応答には
    #: 無い）。
    by_runner: bool = False

    def row(self) -> dict[str, Any]:
        """GitHub のコメントの一覧の 1 行（Voyager Research Engine が読む欄だけ）。"""
        fields = {"id": int(self.identifier), "body": self.body, "created_at": self.created_at}
        return _marked(fields, self.association)


@dataclass
class FakeIssue:
    number: int
    title: str
    body: str
    label: str
    comments: list[FakeComment] = field(default_factory=list)
    closed: bool = False
    #: 書き手の印（`None` は印の無い行）。
    association: str | None = "OWNER"

    def row(self) -> dict[str, Any]:
        """GitHub の issue の一覧の 1 行（Voyager Research Engine が読む欄だけ）。"""
        return _marked({"number": self.number, "title": self.title}, self.association)


def _marked(fields: dict[str, Any], association: str | None) -> dict[str, Any]:
    return fields if association is None else {**fields, "author_association": association}


@dataclass
class FakeClock:
    moment: datetime = START

    def now(self) -> datetime:
        return self.moment

    def advance(self, **delta: float) -> None:
        self.moment += timedelta(**delta)


def _changes(base: Mapping[str, bytes], head: Mapping[str, bytes]) -> tuple[Change, ...]:
    found = []
    for path in sorted(set(base) | set(head)):
        if path not in head:
            found.append(Change(path, ChangeStatus.DELETED))
        elif path not in base:
            found.append(Change(path, ChangeStatus.ADDED))
        elif base[path] != head[path]:
            found.append(Change(path, ChangeStatus.MODIFIED))
    return tuple(found)


def _put_mac_compute(root: Path) -> None:
    """`root` の計算の場所の設定を `place: mac`・研究の保存先なしにし、D40 で足した 2 つの項目
    （振り分けの決まり `auto`・写しの項目 `aws.mirror_mac_results`。実装 PR 5 で出荷ファイルに
    入った）をキーごと消す（ほかの値はそのまま）。テストが書かれたときの形（写しは偽）から
    始める。"""
    path = root / COMPUTE_PATH
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["place"] = "mac"
    data["aws"]["research_bucket"] = ""
    data.pop("auto", None)
    data["aws"].pop("mirror_mac_results", None)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def _put_fake_spread_table(workspace_root: Path, tables: Path) -> str:
    """架空の幅の表を `tables` に作り、作業場の現行の研究ポリシーに固定させて、識別子を返す。

    本物の表の版は使わない（版の記録は値から作った識別子を持つので、架空の中身では本物の識別子に
    合わせられない）。origin/main に見えるのは版の記録（`manifest.json`）だけ。値のファイルは
    本物と同じく版管理の外なので、AWS か Mac にある世界は、テストの側が `tables` から置く。
    """
    ref = write_spread_version(tables, default="0.03")  # ほかのテストの表と別の版にする
    record = workspace_root / "data" / "spread_tables" / ref.version_id / "manifest.json"
    record.parent.mkdir(parents=True)
    shutil.copyfile(tables / ref.version_id / "manifest.json", record)
    policies = workspace_root / "configs" / "policies" / "research"
    registry = policies / "registry.yaml"
    text = registry.read_text(encoding="utf-8")
    entry = yaml.safe_load(text)["entries"][-1]
    path = policies / f"research_policy_v{entry['version']}.yaml"
    body = path.read_text(encoding="utf-8")
    symbols = yaml.safe_load(body)["evaluation_standard"]["comparison_basis"]["symbols"]
    (pinned,) = {tuple(costs["spread_table"].values()) for costs in symbols.values()}
    for real, fake in zip(pinned, (ref.version_id, ref.research_part_digest), strict=True):
        body = body.replace(real, fake)
    path.write_text(body, encoding="utf-8")
    policy = load_research_policy(path, policy_id=entry["id"], version=entry["version"])
    registry.write_text(text.replace(entry["digest"], policy.digest.hex), encoding="utf-8")
    return ref.version_id


class World:
    """偽の origin・GitHub・メインの worktree・実行用の worktree。"""

    def __init__(self, root: Path, clock: FakeClock) -> None:
        self.clock = clock
        self.workspace = workspace(root / "workspace")
        install_policy_v5(self.workspace)
        # 現行の研究ポリシーが固定する幅の表は、架空の表に置き換える（本物の表は使わない）。
        self.spread_tables = root / "fake_spread_tables"
        self.spread_table = _put_fake_spread_table(self.workspace, self.spread_tables)
        # 口ごとの上限の設定（決定 256）は、リポジトリの通しの値を写さず「設定なし」（上限なし。
        # いまの動き）から始める。上限を確かめるテストは `put_on_main` で main に置く。
        (self.workspace / INTAKE_PATH).unlink(missing_ok=True)
        # 計算の場所の設定（D37 §5.7）は、リポジトリの値（place: aws）を写さず、切り替えの前の
        # Mac の形（写しの place を mac・研究の保存先なしに置き換えたもの）から始める。AWS の
        # カードを確かめるテストは `put_on_main` で main に AWS の設定を置く。
        _put_mac_compute(self.workspace)
        # 比較の基準の定義（D45。実装 A-2 で Voyager Research Engine が読む）は、
        # リポジトリの値を写さず「定義なし」（基準を作らない。A-2 の前の動き）から始める。基準を
        # 確かめるテストは `put_on_main` で main に定義を置く。
        shutil.rmtree(self.workspace / "configs" / "baselines", ignore_errors=True)
        # 本物の基準の事前登録（Voyager Research Engine の定型 PR が足す `baseline_` で始まる
        # 実験設定）も写さない。写すと、本物の基準が 1 本でも入った後は「基準がまだ無い」から始める
        # テストが成り立たない。
        for baseline in (self.workspace / EXPERIMENTS_DIR).glob(f"{EXPERIMENT_PREFIX}*.yaml"):
            baseline.unlink()
        # 事前スクリーニングの設定（D46。実装 PR 4 で Voyager Research Engine が読む）も、リポジトリ
        # の値を写さず「設定なし」（事前スクリーニングをしない。実装 PR 4 の前の動き）から始める。
        # 事前スクリーニングを確かめるテストは `put_on_main` で main に設定を置く。
        (self.workspace / SCREENING_CONFIG_PATH).unlink(missing_ok=True)
        self.base = DirView(self.workspace)
        self.repo = root / "repo"
        self.exec_dir = root / "repo" / ".claude" / "worktrees" / "runner-exec"
        self.repo.mkdir(parents=True)
        self.exec_dir.mkdir(parents=True)
        self.counter = itertools.count(1)
        self.numbers = itertools.count(100)
        self.commits: dict[str, Commit] = {}
        self.main = self._commit((), {path: b"" for path in LEDGERS})
        self.branches: dict[str, str] = {}
        self.prs: dict[int, FakePr] = {}
        self.issues: dict[int, FakeIssue] = {}
        #: 消された・移された issue の番号（`comments` は `IssueGone`、`close_issue` は閉じた
        #: とみなす）。
        self.gone_issues: set[int] = set()
        self.first_seen: dict[str, int] = {}
        self.exec_head = self.main
        self.main_head = self.main
        self.main_clean = True
        #: Voyager Research Engine の merge の頼み（PR の番号・head）。
        self.merge_calls: list[tuple[int, str]] = []
        #: 閉じた出来事のあった PR の番号（人間・Voyager Research Engine の
        #: どちらが閉じても）。
        self.closed_events: set[int] = set()
        #: 規則の評価の記録（merge のコミット → 結果）と、次の merge に付ける結果。
        self.rule_results: dict[str, str] = {}
        self.rule_result: str | None = "pass"
        #: main の全部のテストの実行の一覧（`None` なら、いまの main が今合格したと読める）。
        self.main_runs: tuple[MainRun, ...] | None = None
        #: main の実行の一覧を読めない（`ToolFailure`）。
        self.main_runs_broken = False
        #: 規則の評価の記録を読めない（`ToolFailure`）。
        self.rule_results_broken = False
        #: AWS の再現の仕事が版のフォルダを書き戻していたころ（PR #405 の前）とみなすコミット。
        self.before_repro_floor: set[str] = set()
        #: 試行台帳の今の版の行を読めないプログラム（切り替えの前）とみなすコミット。
        #: 値は、その中でも含まれる切り替えのコミット。
        self.before_ledger_switch: dict[str, set[str]] = {}
        #: コミット → 偽の git が答える要約値（無ければ `SOURCE`）。
        self.sources: dict[str, SourceDigests] = {}
        #: 再現の worktree の名前 → コミット。作れない・消せないときの理由の文（`None` はできる）。
        self.repro_trees: dict[str, str] = {}
        self.repro_checkout_error: str | None = None
        self.repro_discard_error: str | None = None
        for path in LEDGERS:
            for where in (self.exec_dir, self.repo):
                (where / path).parent.mkdir(parents=True, exist_ok=True)
                (where / path).write_bytes(b"")

    # --- 履歴 ---

    def _commit(self, parents: tuple[str, ...], files: Mapping[str, bytes]) -> str:
        identifier = f"{next(self.counter):040x}"
        self.commits[identifier] = Commit(identifier, parents, dict(files))
        return identifier

    def files(self, rev: str) -> dict[str, bytes]:
        return self.commits[rev].files

    def view(self, rev: str) -> RepoView:
        return OverlayView(self.base, self.files(rev))

    def ancestors(self, rev: str) -> set[str]:
        seen: set[str] = set()
        stack = [rev]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self.commits[current].parents)
        return seen

    def put_on_main(self, files: Mapping[str, bytes | None]) -> str:
        """人間の PR を main に入れる（カードを置くなど）。"""
        merged = dict(self.files(self.main))
        for path, data in files.items():
            if data is None:
                merged.pop(path, None)
            else:
                if path not in merged:
                    self.first_seen.setdefault(path, int(self.clock.now().timestamp()))
                merged[path] = data
        self.main = self._commit((self.main,), merged)
        return self.main

    def record_finished(self, *card_ids: str) -> None:
        """一巡の記録が main に入った形にする（カードを `done/` に移す PR が書く 2 つのファイル。
        中身は人工）。"""
        self.put_on_main(
            {
                path: b"schema_version: 1\n"
                for card_id in card_ids
                for path in (card_path("done", card_id), outcome_path(card_id))
            }
        )

    def derive(self, base: str, files: Mapping[str, bytes | None]) -> str:
        merged = dict(self.files(base))
        for path, data in files.items():
            if data is None:
                merged.pop(path, None)
            else:
                merged[path] = data
        return self._commit((base,), merged)

    # --- PR ---

    def open_pr(self, branch: str, title: str, body: str) -> int:
        number = next(self.numbers)
        commit = self.branches[branch]
        base = self.main
        pr = FakePr(number, branch, title, body, commit, base, created_at=self.clock.now())
        self.prs[number] = pr
        return number

    def push(self, branch: str, commit: str) -> None:
        """ブランチを `commit` に置く。そのブランチの開いた PR は head が変わり、検査が始めから実行
        される。"""
        self.branches[branch] = commit
        for pr in self.prs.values():
            if (pr.branch, pr.fork, pr.state) == (branch, False, PrState.OPEN):
                if pr.commit != commit:
                    pr.commit, pr.created_at = commit, self.clock.now()
                    self.ci(pr)

    def merge_base(self, first: str, second: str) -> str:
        common = self.ancestors(first) & self.ancestors(second)
        return max(common)  # 識別子は作った順の番号

    def _applied(self, pr: FakePr) -> dict[str, bytes]:
        """PR の変更（合流の基点からの差分）を main の先頭に当てた中身（GitHub の試しの merge）。"""
        base_files = self.files(self.merge_base(self.main, pr.commit))
        head_files = self.files(pr.commit)
        merged = dict(self.files(self.main))
        for change in _changes(base_files, head_files):
            if change.status is ChangeStatus.DELETED:
                merged.pop(change.path, None)
            else:
                merged[change.path] = head_files[change.path]
        return merged

    def applied_changes(self, pr: FakePr) -> tuple[Change, ...]:
        """PR を main の先頭に当てたときに変わるファイル（GitHub の試しの merge の差分）。"""
        return _changes(self.files(self.main), self._applied(pr))

    def ci(self, pr: FakePr) -> None:
        """CI の段の検査 1〜8 を本物のまま当てる（基点は main、先頭は試しの merge）。"""
        base_files, head_files = self.files(self.main), self._applied(pr)
        given = CheckInput(
            base=OverlayView(self.base, base_files),
            head=OverlayView(self.base, head_files),
            changes=_changes(base_files, head_files),
            pull_request=PullRequest(pr.branch, pr.title, pr.body, pr.auto),
        )
        results = run_checks(given, REGENERATOR)
        failed = [check for check in results if check.status is Status.FAIL]
        pr.ci_ok = not failed
        pr.ci_messages = tuple(
            f"検査 {check.number}: {message}" for check in failed for message in check.messages
        )

    def merge(self, number: int) -> None:
        pr = self.prs[number]
        merged = self._applied(pr)
        for path in merged:
            if path not in self.files(self.main):
                self.first_seen.setdefault(path, int(self.clock.now().timestamp()))
        self.main = self._commit((self.main, pr.commit), merged)
        pr.state = PrState.MERGED
        pr.merge_commit = self.main
        if self.rule_result is not None:
            self.rule_results[self.main] = self.rule_result

    def close(self, number: int) -> None:
        """PR を閉じる（人間か Voyager Research Engine）。"""
        self.prs[number].state = PrState.CLOSED
        self.closed_events.add(number)

    def reopen(self, number: int) -> None:
        """閉じた PR を人間が開き直す（#210・#212 の型）。"""
        self.prs[number].state = PrState.OPEN

    def routine(self) -> list[FakePr]:
        return [pr for pr in self.prs.values() if pr.branch.startswith("runner/")]

    def open_issues(self) -> list[FakeIssue]:
        return [
            issue
            for issue in self.issues.values()
            if not issue.closed and issue.number not in self.gone_issues
        ]

    def delete_issue(self, number: int) -> None:
        """人間が issue を消した・別のリポジトリへ移した（GitHub は「無い」と答える）。"""
        self.gone_issues.add(number)

    def answer(self, issue: int, body: str, *, association: str | None = "OWNER") -> FakeComment:
        """人が issue に書く（既定は持ち主）。識別子は GitHub と同じく増えていく整数。"""
        written = FakeComment(
            str(next(self.counter)), body, format_time(self.clock.now()), association
        )
        self.issues[issue].comments.append(written)
        return written

    def issue_for(self, reason: str) -> FakeIssue:
        found = [issue for issue in self.open_issues() if f" {reason} " in issue.title]
        assert len(found) == 1, [issue.title for issue in self.open_issues()]
        return found[0]


@dataclass
class FakeGit:
    world: World

    def fetch(self) -> None:
        return None

    def origin_main(self) -> str:
        return self.world.main

    def snapshot(self, rev: str) -> RepoView:
        return self.world.view(rev)

    def commit_files(self, *, base: str, files: Mapping[str, bytes | None], message: str) -> str:
        return self.world.derive(base, files)

    def push_branch(self, commit: str, branch: str) -> None:
        assert branch.startswith(("runner/", "candidate-fix/")), branch
        self.world.push(branch, commit)

    def first_seen_times(self, ref: str, card_ids: Sequence[str]) -> dict[str, int]:
        return {
            card_id: self.world.first_seen[f"research/hypotheses/queue/{card_id}.yaml"]
            for card_id in card_ids
        }

    def card_first_seen(self, ref: str, card_ids: Sequence[str]) -> dict[str, int]:
        """保存先を問わない初めて現れた時刻（3 つのパスのうち最も早いもの。D47 §5.3）。"""
        found: dict[str, int] = {}
        for card_id in card_ids:
            times = [
                self.world.first_seen[path]
                for place in ("queue", "taken", "done")
                if (path := f"research/hypotheses/{place}/{card_id}.yaml") in self.world.first_seen
            ]
            if not times:
                raise ToolFailure(f"カード {card_id} が履歴に無い")
            found[card_id] = min(times)
        return found

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        if ancestor == REPRO_JOB_FLOOR:
            return descendant not in self.world.before_repro_floor
        if ancestor in {switch.commit for switch in LEDGER_SWITCHES}:
            old = self.world.before_ledger_switch.get(descendant)
            return old is None or ancestor in old
        if descendant not in self.world.commits:
            return False
        return ancestor in self.world.ancestors(descendant)

    def is_ancestor_checked(self, ancestor: str, descendant: str) -> bool:
        return self.is_ancestor(ancestor, descendant)

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        return tuple(
            change.path for change in _changes(self.world.files(base), self.world.files(head))
        )

    def ensure_exec_worktree(self) -> None:
        return None

    def exec_head(self) -> str:
        return self.world.exec_head

    def exec_fast_forward(self, target: str) -> None:
        assert self.is_ancestor(self.world.exec_head, target)
        self.world.exec_head = target
        for path in LEDGERS:
            (self.world.exec_dir / path).write_bytes(self.world.files(target).get(path, b""))

    def exec_dirty_paths(self) -> tuple[str, ...]:
        committed = self.world.files(self.world.exec_head)
        return tuple(
            path
            for path in LEDGERS
            if (self.world.exec_dir / path).read_bytes() != committed.get(path, b"")
        )

    def exec_commit(self, paths: Sequence[str], message: str) -> str:
        files = {path: (self.world.exec_dir / path).read_bytes() for path in paths}
        self.world.exec_head = self.world.derive(self.world.exec_head, files)
        return self.world.exec_head

    def exec_undo_commit(self) -> None:
        self.world.exec_head = self.world.commits[self.world.exec_head].parents[0]

    def exec_push(self) -> None:
        self.world.push("runner/exec", self.world.exec_head)

    def exec_untracked(self, prefix: str) -> tuple[str, ...]:
        root = self.world.exec_dir
        return (
            tuple(
                sorted(
                    path.relative_to(root).as_posix()
                    for path in (root / prefix).rglob("*")
                    if path.is_file()
                )
            )
            if (root / prefix).is_dir()
            else ()
        )

    def source_digests(self, commit: str) -> SourceDigests:
        return self.world.sources.get(commit, SOURCE)

    def repro_checkout(self, path: Path, commit: str) -> None:
        if self.world.repro_checkout_error is not None:
            raise ToolFailure(self.world.repro_checkout_error)
        assert path.parent == self.world.exec_dir.parent, path
        path.mkdir(exist_ok=True)
        self.world.repro_trees[path.name] = commit

    def repro_discard(self, path: Path) -> None:
        if self.world.repro_discard_error is not None:
            raise ToolFailure(self.world.repro_discard_error)
        shutil.rmtree(path)
        self.world.repro_trees.pop(path.name, None)

    def main_checkout(self) -> MainCheckout:
        return MainCheckout("main", self.world.main_head, self.world.main_clean)

    def main_fast_forward(self, target: str) -> None:
        self.world.main_head = target
        (self.world.repo / FINAL).write_bytes(self.world.files(target).get(FINAL, b""))

    def main_file_matches(self, path: str, rev: str) -> bool:
        return (self.world.repo / path).read_bytes() == self.world.files(rev).get(path)

    def main_restore(self, path: str) -> None:
        (self.world.repo / path).write_bytes(self.world.files(self.world.main_head).get(path, b""))


@dataclass
class FakeGitHub:
    world: World

    def create_pr(self, *, branch: str, title: str, body: str) -> int:
        world = self.world
        opened = [
            pr
            for pr in world.prs.values()
            if (pr.branch, pr.target, pr.state) == (branch, "main", PrState.OPEN)
        ]
        existing = own_pulls((pr.row() for pr in opened), branch)
        if existing:
            return existing[0]
        # GitHub は、同じブランチから同じ向き先の 2 本目と、main に無いコミットを持たないブランチを
        # 断る。
        if any(not pr.fork for pr in opened):
            raise ToolFailure(f"gh pr create: a pull request for branch {branch} already exists")
        if world.branches[branch] in world.ancestors(world.main):
            raise ToolFailure(f"gh pr create: No commits between main and {branch}")
        number = world.open_pr(branch, title, body)
        world.ci(world.prs[number])
        return number

    def pr_status(self, number: int) -> PullStatus:
        pr = self.world.prs[number]
        if pr.fork:
            raise ToolFailure(f"PR #{number} は、このリポジトリのブランチの PR ではない")
        running = pr.created_at == self.world.clock.now() and pr.state is PrState.OPEN
        passing = pr.ci_ok and pr.forced_fail == 0
        if running:
            checks = Checks.PENDING
        else:
            checks = Checks.PASS if passing else Checks.FAIL
        if pr.rollup is not None:
            checks = checks_from_rollup(pr.rollup)
            required = required_checks_from_rollup(pr.rollup)
        elif pr.required is not None:
            required = pr.required
        else:
            verdict = (
                RequiredCheck.PENDING
                if running
                else RequiredCheck.READY
                if passing
                else RequiredCheck.FAILED
            )
            required = tuple((name, verdict) for name in REQUIRED_CHECKS)
        return PullStatus(
            pr.state,
            checks,
            pr.merge_commit,
            self.world.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")
            if pr.state is not PrState.OPEN
            else None,
            head=pr.commit,
            branch=pr.branch,
            required=required,
            auto_merge=pr.auto,
        )

    def request_merge(self, number: int, head: str) -> str | None:
        world = self.world
        world.merge_calls.append((number, head))
        pr = world.prs[number]
        if pr.state is not PrState.OPEN:
            return "Pull request is not open"
        if head != pr.commit:
            return "Head branch was modified. Review and try the merge again."
        if pr.merge_refusal is not None:
            return pr.merge_refusal
        if not (pr.ci_ok and pr.forced_fail == 0) or pr.created_at == world.clock.now():
            return "Pull request is not mergeable: the base branch policy prohibits the merge."
        world.merge(number)
        return None

    def was_closed(self, number: int) -> bool:
        return number in self.world.closed_events

    def merge_rule_results(self) -> Mapping[str, str]:
        if self.world.rule_results_broken:
            raise ToolFailure("gh api rulesets/rule-suites: 403")
        return dict(self.world.rule_results)

    def main_runs(self) -> tuple[MainRun, ...]:
        if self.world.main_runs_broken:
            raise ToolFailure("gh run list: 502")
        if self.world.main_runs is not None:
            return self.world.main_runs
        now = format_time(self.world.clock.now())
        url = "https://github.com/o/r/actions/runs/1"
        return (MainRun(1, 1, "completed", "success", self.world.main, now, url),)

    def rerun_checks(self, number: int) -> None:
        pr = self.world.prs[number]
        here = {"id": 1}
        rows = [{"head_repository": {"id": one}, "repository": here} for one in pr.run_repositories]
        recent_own_runs(rows)  # 1 本も無ければツールの失敗
        pr.reruns += 1
        if pr.forced_fail:
            pr.forced_fail -= 1

    def close_pr(self, number: int) -> None:
        self.world.close(number)

    def create_issue(self, *, title: str, body: str, label: str) -> int:
        number = next(self.world.numbers)
        self.world.issues[number] = FakeIssue(number, title, body, label)
        return number

    def open_issues(self, title: str) -> tuple[int, ...]:
        rows = [issue.row() for issue in self.world.issues.values() if not issue.closed]
        return owner_issues(rows, title)

    def comment(self, number: int, body: str) -> None:
        self.world.issues[number].comments.append(
            FakeComment(str(next(self.world.counter)), body, "2026-11-24T00:00:00Z", by_runner=True)
        )

    def comments(self, number: int) -> tuple[Comment, ...]:
        if number in self.world.gone_issues:
            raise IssueGone(f"issue #{number} は無い")
        return owner_comments(one.row() for one in self.world.issues[number].comments)

    def close_issue(self, number: int) -> None:
        # 無い issue は閉じたのと同じ（人間の決定「issue が無ければ閉じたとみなす（推奨）」）。
        if number in self.world.gone_issues:
            return
        self.world.issues[number].closed = True


@dataclass
class FakeProcs:
    world: World
    alive_pids: set[int] = field(default_factory=set)
    leaders: set[int] = field(default_factory=set)
    #: 先頭のプロセスが消えた後も、子が残っている組。
    orphans: set[int] = field(default_factory=set)
    signals: list[tuple[int, int]] = field(default_factory=list)
    spawned: dict[str, dict[str, Any]] = field(default_factory=dict)
    pids: itertools.count[int] = field(default_factory=lambda: itertools.count(5000))

    def alive(self, pid: int) -> bool:
        return pid in self.alive_pids

    def is_group_leader(self, pid: int) -> bool:
        return pid in self.leaders

    def group_alive(self, group: int) -> bool:
        return group in self.alive_pids or group in self.orphans

    def signal_group(self, group: int, signal: int) -> None:
        import signal as signals

        self.signals.append((group, signal))
        if signal == signals.SIGTERM:
            self.alive_pids.discard(group)

    def spawn(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        state_dir: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: int | None = None,
    ) -> int:
        pid = next(self.pids)
        self.alive_pids.add(pid)
        self.leaders.add(pid)
        # 切り離した処理の小さな包み（`detached.py`）と同じく、最初に自身の PID を書く。
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "pid.txt").write_text(f"{pid}\n", encoding="utf-8")
        parts = list(command)
        subcommand = parts[5] if len(parts) > 5 and parts[3] == "odyssey-fx" else parts[0]
        if "tools.ops.hypothesis_cards" in parts:  # 段と表（D45 §22）
            subcommand = parts[parts.index("tools.ops.hypothesis_cards") + 1]
        self.spawned[f"{subcommand}:{pid}"] = {
            "pid": pid,
            "command": parts,
            "state_dir": state_dir,
            "cwd": cwd,
        }
        return pid

    def by_kind(self, kind: str) -> dict[str, Any]:
        found = [item for key, item in self.spawned.items() if key.startswith(f"{kind}:")]
        assert found, (kind, list(self.spawned))
        return found[-1]

    def finish(self, kind: str, code: int, output: str = "") -> None:
        item = self.by_kind(kind)
        state_dir: Path = item["state_dir"]
        (state_dir / "output.log").write_text(output, encoding="utf-8")
        (state_dir / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
        self.alive_pids.discard(int(item["pid"]))


@dataclass
class FakeSystem:
    boot: str = "boot-1"
    disk: int = 100 * 1000**3
    memory: int = 12 * 1024**3

    def boot_id(self) -> str:
        return self.boot

    def free_disk_bytes(self, path: Path) -> int:
        return self.disk

    def free_memory_bytes(self) -> int:
        return self.memory


@dataclass
class FakeWrapper:
    """包み（PR-B の後の形のつもり）。`launch` は版のディレクトリに起動の事実を書く。"""

    world: World
    procs: FakeProcs
    ready: bool = True
    locked_code: int = 10
    launched: list[dict[str, Any]] = field(default_factory=list)
    refuse: bool = False

    def contract(self) -> WrapperContract:
        if not self.ready:
            return WrapperContract(False, ("包みが D26 の PR-B の前（試験）",))
        return WrapperContract(True, (), self.locked_code)

    def launch(
        self,
        *,
        experiment: str,
        worktree: Path,
        repo: Path,
        mode: str,
        snapshots: Path | None = None,
        baseline_root: Path | None = None,
    ) -> int:
        if self.refuse:
            return 2
        name = Path(experiment).stem
        version = 1
        if "_v" in name and name.rsplit("_v", 1)[1].isdigit():
            name, number = name.rsplit("_v", 1)
            version = int(number)
        version_dir = repo / "runs" / "experiments" / name / f"v{version}"
        version_dir.mkdir(parents=True, exist_ok=True)
        if (version_dir / "launch.json").exists():
            return 2
        run_pid = next(self.procs.pids)
        launcher = next(self.procs.pids)
        self.procs.alive_pids |= {run_pid, launcher}
        self.procs.leaders.add(run_pid)
        (version_dir / "launch.json").write_text(
            json.dumps({"run_pid": run_pid, "launcher_pid": launcher}), encoding="utf-8"
        )
        (version_dir / "started_at_utc.txt").write_text(
            self.world.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ") + "\n", encoding="utf-8"
        )
        self.launched.append(
            {
                "experiment": experiment,
                "mode": mode,
                "snapshots": snapshots,
                "baseline_root": baseline_root,
                "dir": version_dir,
                "commit": self.world.exec_head,
                "pids": (run_pid, launcher),
            }
        )
        return 0

    def append_lines(self, count: int) -> None:
        """実行用の worktree の試行台帳に人工の行を `count` 行足す（`experiment run` の代わり）。"""
        path = self.world.exec_dir / TRIAL
        current = len(path.read_bytes().splitlines())
        path.write_bytes(trial_ledger(current + count))

    def finish(self, index: int, code: int = 0, *, lines: int = 1) -> None:
        item = self.launched[index]
        version_dir: Path = item["dir"]
        self.append_lines(lines)
        (version_dir / "time.log").write_text("  123456  maximum resident set size\n")
        (version_dir / "finished_at_utc.txt").write_text(
            self.world.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ") + "\n", encoding="utf-8"
        )
        if code == 0:
            (version_dir / MANIFEST_FILE).write_bytes(NAME_ONLY)
            (version_dir / OUTCOME_FILE).write_bytes(origin_outcome(item["commit"]))
        (version_dir / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
        for pid in item["pids"]:
            self.procs.alive_pids.discard(pid)


@dataclass
class FakeEvaluation:
    ledger_code: int = 0
    fix: bool = True
    declaration: bool = False
    bindings: dict[str, Binding] = field(default_factory=dict)
    prepare_calls: int = 0
    #: 台帳の検査に渡した `--out`（保存先の口のテストが見る。D37 §5.3.4）。
    ledger_outs: list[Path] = field(default_factory=list)
    #: データの誤りで失敗した期間（`None` は読めない）と、読んだ回数。
    periods: tuple[FailedPeriod, ...] | None = ()
    period_reads: int = 0

    def ledger_check(self, worktree: Path, out: Path) -> int:
        self.ledger_outs.append(out)
        return self.ledger_code

    def prepare(self, worktree: Path, verification: Verification) -> PreregChecks:
        self.prepare_calls += 1
        return PreregChecks(verification.trial_count, verification.rejected_count, 1, 1024)

    def binding(self, version_dir: Path) -> Binding | None:
        key = f"{version_dir.parent.name}/{version_dir.name}"
        return self.bindings.get(key, Binding("a" * 64, 1))

    def run_ids(self, version_dir: Path) -> tuple[str, ...]:
        return ()

    def failed_periods(self, version_dir: Path) -> tuple[FailedPeriod, ...]:
        self.period_reads += 1
        if self.periods is None:
            raise RunIdsUnreadable("人工の文")
        return self.periods

    def fix_available(self) -> bool:
        return self.fix

    def declaration_required(self) -> bool:
        return self.declaration


@dataclass
class FakeWorkers:
    """エージェントの偽物: 役ごとに台本の出力を順に返す（起動の後、最初の様子の読みで終わる）。"""

    script: dict[str, list[WorkerPoll]] = field(default_factory=dict)
    launched: list[WorkerRequest] = field(default_factory=list)
    hold: set[str] = field(default_factory=set)
    #: 反映の計画を捨てた要求（残した出力で反映し直す。D37 §5.3.6 の A）。
    discarded: list[WorkerRequest] = field(default_factory=list)

    def add(self, role: str, output: WorkerOutput | None = None, **kw: Any) -> None:
        status = kw.pop("status", WorkerStatus.DONE)
        self.script.setdefault(role, []).append(WorkerPoll(status, output, **kw))

    def launch(self, request: WorkerRequest) -> None:
        if (
            request.role == "ideator"
            and not self.script.get("ideator")
            and "ideator" not in self.hold
        ):
            # 台本の無い発想役は「定義が無い」（起動の印を残さない）。エージェントは同時に
            # 1 つまで（D25 §4.4）なので、実行が終わらない発想役がカードのエージェントを待たせない
            # ようにする。
            raise WorkerUnavailable("試験: 発想役の台本が無い")
        if (
            request.role == "figure_writer"
            and not self.script.get("figure_writer")
            and "figure_writer" not in self.hold
        ):
            # 台本の無い図の書き手も「定義が無い」（D41 §4.8。起動の印を残さず、図の作成の
            # 失敗として数えられる）。実行が終わらない図の書き手がほかのエージェントを
            # 待たせないようにする。
            raise WorkerUnavailable("試験: 図の書き手の台本が無い")
        self.launched.append(request)

    def poll(self, request: WorkerRequest) -> WorkerPoll:
        if request.role in self.hold:
            return WorkerPoll(WorkerStatus.RUNNING)
        queue = self.script.get(request.role) or []
        if not queue:
            return WorkerPoll(WorkerStatus.RUNNING)
        return queue.pop(0)

    def discard_reflect_plan(self, request: WorkerRequest) -> None:
        self.discarded.append(request)


@dataclass
class FakeGate:
    passed: bool = True
    calls: int = 0
    seen: list[GateInputs] = field(default_factory=list)

    def check(self, inputs: GateInputs) -> GateResult:
        self.calls += 1
        self.seen.append(inputs)
        return GateResult(tuple((item, self.passed or item != 3) for item in range(1, 6)))


@dataclass
class Rig:
    """テストの 1 つの世界（偽物の組と、毎回作り直す Voyager Research Engine）。"""

    world: World
    clock: FakeClock
    procs: FakeProcs
    system: FakeSystem
    wrapper: FakeWrapper
    evaluation: FakeEvaluation
    workers: FakeWorkers
    gate: FakeGate
    github: FakeGitHub
    #: 版のディレクトリの保存先の選び方（`None` は手元だけ。D37 §5.3、実装 PR 5）。
    stores: VersionStores | None = None
    #: AWS の計算機の口と試行台帳の保存先の口（`None` はいまの動き。D37 §5.1・§5.4.3、実装 PR 6）。
    cloud: CloudPorts | None = None
    ledger: LedgerSource | None = None

    @property
    def paths(self) -> Paths:
        return Paths(
            repo=self.world.repo,
            exec_worktree=self.world.exec_dir,
            snapshots=self.world.repo / "data" / "snapshots",
            pending_file=self.pending_file,
        )

    @property
    def pending_file(self) -> Path:
        """人工の判定待ちの記録（本物の `~/odyssey_d50_seen/` は読まない）。"""
        return self.world.repo.parent / "seen" / "pending_judgments.md"

    def runner(self) -> Runner:
        ports = Ports(
            clock=self.clock,
            git=FakeGit(self.world),
            github=self.github,
            procs=self.procs,
            system=self.system,
            wrapper=self.wrapper,
            evaluation=self.evaluation,
            workers=self.workers,
            gate=self.gate,
            stores=self.stores,
            cloud=self.cloud,
            ledger=self.ledger,
        )
        return Runner(self.paths, ports)

    def step(self, minutes: float = 5) -> tuple[str, ...]:
        """5 分進めて「1 歩」（Voyager Research Engine は毎回作り直す。状態はファイルから読む）。"""
        self.clock.advance(minutes=minutes)
        return self.runner().step().notes

    def card(self, card_id: str) -> dict[str, Any]:
        path = self.paths.state_dir / "cards" / f"{card_id}.json"
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def state(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(
            (self.paths.state_dir / "global.json").read_text(encoding="utf-8")
        )
        return data


def make_rig(root: Path) -> Rig:
    clock = FakeClock()
    world = World(root, clock)
    procs = FakeProcs(world)
    rig = Rig(
        world=world,
        clock=clock,
        procs=procs,
        system=FakeSystem(),
        wrapper=FakeWrapper(world, procs),
        evaluation=FakeEvaluation(),
        workers=FakeWorkers(),
        gate=FakeGate(),
        github=FakeGitHub(world),
    )
    # 行の無い記録を先に置く（D50 §5.5。無いことは異常で、最終検証が始まらない）。
    rig.pending_file.parent.mkdir(parents=True, exist_ok=True)
    rig.pending_file.touch()
    return rig


# --- 回復・ディスク・merge のテストが共有する補助（D35 の PR 2-3） -------------------------------


class _Crash(BaseException):
    """Voyager Research Engine のプロセスが途中で止まった（`ToolFailure` ではない）。"""


@contextmanager
def _kill(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], None]]:
    """呼ぶと「Voyager Research Engine が止まった」になる関数を渡す。止まった後の状態の保存は
    すべて捨てる。"""
    killed = {"on": False}
    save_card, save_global = StateStore.save_card, StateStore.save_global

    def card(self: StateStore, value: CardState) -> None:
        if not killed["on"]:
            save_card(self, value)

    def whole(self: StateStore, value: GlobalState) -> None:
        if not killed["on"]:
            save_global(self, value)

    def kill() -> None:
        killed["on"] = True
        raise _Crash

    monkeypatch.setattr(StateStore, "save_card", card)
    monkeypatch.setattr(StateStore, "save_global", whole)
    yield kill
    monkeypatch.undo()


def open_global_reasons(rig: Rig, *identifiers: str) -> None:
    """全体の理由の並びに、問いの issue の無い理由を足す（範囲のテスト。D40 §3.3、実装 PR 2）。

    issue が無いので答えは読まれない。`CLOUD_BUDGET` は開いた月の間、`HUMAN_PAUSE` は答えが
    来るまで、自動では外れない。
    """
    from tools.ops.research_runner.state import OpenReason

    store = StateStore(rig.paths.state_dir)
    state = store.load_global() or GlobalState(boot_id="boot-1", weekly_last_week="2026-11-16")
    for identifier in identifiers:
        state.reasons.append(OpenReason(identifier, None, "試験", format_time(rig.clock.now())))
    store.save_global(state)


def _inject(rig: Rig, phase: str, **fields: Any) -> None:
    """カードを done/ に置いた main と、`phase` の状態のファイルを作る（版 2・再現は一致）。
    再現がまだの形なら、版 1 の元の計算の記録も置く（記録票は名前だけ、元のコミットは結末の
    記録）。"""
    rig.world.put_on_main({f"research/hypotheses/done/{CARD_ID}.yaml": RAW, QUEUE: None})
    store = StateStore(rig.paths.state_dir)
    card = CardState(
        card_id=CARD_ID,
        mouth="human",
        phase=phase,
        taken_at=format_time(rig.clock.now()),
        symbol="GBPUSD",
        experiment=EXPERIMENT,
        version=2,
        executions={"2": {"experiment_id": "a" * 64, "execution": 1}},
        repro="MATCH",
    )
    for key, value in fields.items():
        setattr(card, key, value)
    store.save_card(card)
    if card.repro is None:
        version_dir = rig.paths.version_dir(EXPERIMENT, 1)
        version_dir.mkdir(parents=True, exist_ok=True)
        (version_dir / MANIFEST_FILE).write_bytes(NAME_ONLY)
        (version_dir / OUTCOME_FILE).write_bytes(origin_outcome(rig.world.main))
    store.save_global(GlobalState(boot_id="boot-1", cards=[CARD_ID], weekly_last_week="2026-11-16"))
