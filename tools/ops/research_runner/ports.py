"""Voyager Research Engine の本体が外の世界に触れる口（差し替えられる。テストは偽物を渡す）。

実物は `adapters`（git・`gh`・プロセス・`vm_stat`・`odyssey-fx` のコマンド）、
`workers`（エージェントの起動と出力の検査。PR 8b の 2 本目）、`gate`（関門の機械の項目。同）にある。

どの口も成績の数値を返さない（識別子・時刻・終了コード・合否・件数・ハッシュだけ）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Protocol

from tools.ops.hypothesis_cards.generate import PreregChecks
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.hypothesis_cards.screening import Verification

__all__ = [
    "Binding",
    "BundleOutOfScope",
    "ChangeOutput",
    "Checks",
    "Clock",
    "CommandNotAllowed",
    "Comment",
    "FigureOutput",
    "Evaluation",
    "GateCheck",
    "GateInputs",
    "GateResult",
    "Git",
    "GitHub",
    "IdeatorOutput",
    "CommitMissing",
    "IssueGone",
    "MainCheckout",
    "MainRun",
    "PrState",
    "PrepareFailed",
    "RunIdsUnreadable",
    "Processes",
    "PullStatus",
    "ReportOutput",
    "RequiredCheck",
    "System",
    "VerdictOutput",
    "WorkerOutput",
    "WorkerPoll",
    "WorkerRequest",
    "WorkerStatus",
    "WorkerUnavailable",
    "Workers",
    "Wrapper",
    "WrapperContract",
]


class Clock(Protocol):
    def now(self) -> datetime: ...


# --- GitHub ---------------------------------------------------------------------------


class PrState(Enum):
    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"


class Checks(Enum):
    """PR の検査の一覧の**すべて**（必須かどうかを問わない）の合否（まだ実行中・合格・どれかが
    不合格）。同じ名前の検査はいちばん新しい 1 本だけを見る（`adapters.checks_from_rollup`）。
    本体の CI が実行中の間は、本体の CI の落ちをまだ読まない（D33 第15節）。

    CI の落ち（`CI_FAILED`）と PR の様子の判定に使う。merge を頼んでよいかには使わない（それは
    必須の検査 2 つだけを厳しい側に読む `PullStatus.mergeable`。D33 の決定 1・13）。
    """

    PENDING = "PENDING"
    PASS = "PASS"
    FAIL = "FAIL"


class RequiredCheck(Enum):
    """必須の検査 1 つの、いまの head での読み（D33 の仮置き 3・決定 13）。"""

    #: どの実行も待ち・実行中でなく、取り消し以外の落ちが 1 本も無く、いちばん新しい実行が合格。
    READY = "READY"
    #: 待ち・実行中の実行がある（本体の CI が実行中で、まとめ役の名前がまだ一覧に無い間も。
    #: D33 第15.3節）。
    PENDING = "PENDING"
    #: 一覧に無い（ワークフローが起動していない）。
    MISSING = "MISSING"
    #: いちばん新しい実行が合格でない。
    FAILED = "FAILED"
    #: いちばん新しい実行は合格だが、同じ名前の取り消し以外の落ちが残る（#210 の型）。
    STALE_FAILURE = "STALE_FAILURE"


@dataclass(frozen=True, slots=True)
class PullStatus:
    state: PrState
    checks: Checks
    merge_commit: str | None = None
    #: merge・閉じた時刻（UTC の `YYYY-MM-DDTHH:MM:SSZ`）。
    closed_at: str | None = None
    #: PR の head のコミット（`headRefOid`）。
    head: str | None = None
    #: PR のブランチの名前（`headRefName`）。
    branch: str | None = None
    #: 必須の検査の名前ごとの読み（`adapters.REQUIRED_CHECKS` の順）。
    required: tuple[tuple[str, RequiredCheck], ...] = ()
    #: 自動 merge が指定されているか（Voyager Research Engine は指定しない。人間が付けた場合に
    #: 分かるように読む）。
    auto_merge: bool = False
    #: GitHub の merge の可否の表示（`mergeStateStatus`。読むだけで判断には使わない）。
    merge_state: str | None = None

    @property
    def mergeable(self) -> bool:
        """必須の検査がすべていまの head で「merge できると読める」（D33 の決定 1・13）。"""
        return bool(self.required) and all(
            verdict is RequiredCheck.READY for _, verdict in self.required
        )


@dataclass(frozen=True, slots=True)
class MainRun:
    """main への push で起きた `ci.yml` の実行 1 本（D33 第14.5節）。実行し直した実行は番号が
    同じで、いちばん新しい試みの様子と結論を持つ。"""

    #: 実行の番号（ワークフローごとの通し番号。新しさはこれで比べる。仮置き 18）。
    number: int
    #: 実行の識別子（`databaseId`。URL に出る数）。
    identifier: int
    status: str
    #: 結論（終わっていなければ空）。
    conclusion: str
    #: 確かめた main のコミット（`headSha`）。
    head: str
    #: 最後に変わった時刻。終わった実行では、いちばん新しい試みが終わった時刻（D33 第14.5節）。
    updated_at: str
    url: str


@dataclass(frozen=True, slots=True)
class Comment:
    identifier: str
    body: str
    created_at: str


class GitHub(Protocol):
    """PR・issue の操作（`gh`）。管理者の権限で検査を飛ばす merge はしない（D25 §6.4）。自動 merge
    も指定しない（D33 の決定 1）。

    読むコメントと issue は、リポジトリの持ち主が書いた物だけ。使う PR は、このリポジトリの
    ブランチの物だけ。実行し直す検査の実行は、持ち主が始めた、このリポジトリのブランチの物だけ
    （D25 §4.7・§6.4 の 2026-12-27 の注記。選び方は `github_rows`）。
    """

    def create_pr(self, *, branch: str, title: str, body: str) -> int:
        """ブランチ `branch` から main 向きに開いている PR があればその番号、無ければ作った PR の
        番号。"""
        ...

    def pr_status(self, number: int) -> PullStatus:
        """PR の様子。このリポジトリのブランチの PR でなければ `ToolFailure`。"""
        ...

    def request_merge(self, number: int, head: str) -> str | None:
        """merge のコミットの方式で、読んだ head と同じときだけ merge を頼む
        （`gh pr merge <番号> --merge --match-head-commit <head>`。自動 merge の旗と管理者の
        迂回の旗は付けない。D33 の決定 1・2）。受けられたら `None`、GitHub が拒否したら拒否の文の
        最初の 1 行（最大 200 字。D33 の仮置き 5。拒否はツールの失敗にしない）。"""
        ...

    def was_closed(self, number: int) -> bool:
        """PR が一度でも閉じられたことがあるか（出来事の歴史に「閉じた」がある。1 歩の間に閉じて
        開き直された PR も見落とさない。D33 の決定 12）。読めなければ `ToolFailure`。"""
        ...

    def merge_rule_results(self) -> Mapping[str, str]:
        """main の規則の評価の記録（rule suites。直近 1 日）の、変更の後のコミット（`after_sha`）→
        結果（`pass`・`fail`・`bypass`）。読めなければ `ToolFailure`（D33 の決定 6・11、
        仮置き 6）。"""
        ...

    def main_runs(self) -> tuple[MainRun, ...]:
        """main への push で起きた `ci.yml` の実行の直近 50 本。問い合わせの失敗と、番号・版・
        時刻などの欄が欠けた一覧は `ToolFailure`（D33 第14.5節・第14.6節の k5）。"""
        ...

    def rerun_checks(self, number: int) -> None:
        """PR のブランチの直近 5 本の実行（持ち主が始めた、このリポジトリのブランチの物だけ）
        のうち、落ちた物を実行し直す。1 本も無ければ `ToolFailure`。"""
        ...

    def close_pr(self, number: int) -> None: ...

    def create_issue(self, *, title: str, body: str, label: str) -> int:
        """作った issue の番号。作った直後に鍵をかける（かけられなくても番号を返す）。"""
        ...

    def open_issues(self, title: str) -> tuple[int, ...]:
        """持ち主が作った、題が `title` と同じ開いた issue の番号（作った直後に止まった issue を
        見つける）。"""
        ...

    def comment(self, number: int, body: str) -> None: ...

    def comments(self, number: int) -> tuple[Comment, ...]:
        """持ち主が issue に書いたコメント（書かれた順）。GitHub がその issue は無い（消された・
        移された）と答えたら `IssueGone`、ほかの読めない失敗は `ToolFailure`。"""
        ...

    def close_issue(self, number: int) -> None:
        """issue を閉じる。GitHub がその issue は無いと答えたときは、閉じたのと同じに扱う
        （人間の決定「issue が無ければ閉じたとみなす（推奨）」）。"""
        ...


class CommitMissing(ToolFailure):
    """git は動いていて、調べる相手のコミットだけが手元の履歴に無い（コミットの名前でないときを
    含む。`Git.is_ancestor_checked`）。受け分けない呼び手には、ほかの git の失敗と同じ。"""


class IssueGone(ToolFailure):
    """GitHub がその issue は無い（消された・移された）と答えた（後片付けの PR。止まりの issue
    なら、Voyager Research Engine は同じ問いを新しい issue で出し直す。人間の決定「新しい issue で
    問い直す（推奨）」）。"""


# --- git ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MainCheckout:
    """人間のメインの worktree の様子（仮置き 22）。"""

    branch: str | None
    head: str
    clean: bool


@dataclass(frozen=True, slots=True)
class SourceDigests:
    """あるコミットのプログラム（`src/odyssey_fx`）と依存の一覧（`uv.lock`）の要約値（64 桁）。"""

    code: str
    lock: str


class Git(Protocol):
    """git の操作（リポジトリ・実行用の worktree・再現の worktree・メインの worktree）。"""

    def fetch(self) -> None: ...

    def origin_main(self) -> str:
        """`origin/main` のコミット。"""
        ...

    def snapshot(self, rev: str) -> RepoView: ...

    def commit_files(self, *, base: str, files: Mapping[str, bytes | None], message: str) -> str:
        """`base` の木に `files` を当てたコミットを作る（worktree に触れない。`None` は削除）。"""
        ...

    def push_branch(self, commit: str, branch: str) -> None:
        """`runner/`・`candidate-fix/` のブランチを `commit` に置く（Voyager Research Engine だけが
        書くブランチ）。"""
        ...

    def first_seen_times(self, ref: str, card_ids: Sequence[str]) -> dict[str, int]: ...

    def card_first_seen(self, ref: str, card_ids: Sequence[str]) -> dict[str, int]:
        """カードが `ref` の first-parent の履歴で初めて現れた時刻（保存先は問わない。D47 §5.3）。

        `first_seen_times` は仮説カードキューのパスだけを見る（取り出しの順）。こちらは 3 つの
        保存先を見る。
        """
        ...

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        """祖先か。**git 自体の失敗も「祖先でない」と読む。新しく使わない**（`is_ancestor_checked`
        を使う。残る 7 か所を直す PR で消す。D46 第0.13節の「残る道」）。"""
        ...

    def is_ancestor_checked(self, ancestor: str, descendant: str) -> bool:
        """祖先か。git 自体の失敗は `ToolFailure`（「祖先でない」と分ける。決定 D46-U27）。
        `descendant` だけが手元の履歴に無い・コミットの名前でないときは `CommitMissing`。"""
        ...

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]: ...

    # 実行用の worktree（D25-7 (a)）

    def ensure_exec_worktree(self) -> None: ...

    def exec_head(self) -> str: ...

    def exec_fast_forward(self, target: str) -> None: ...

    def exec_dirty_paths(self) -> tuple[str, ...]:
        """追跡しているファイルのうち、コミットされていない変更があるもの。"""
        ...

    def exec_commit(self, paths: Sequence[str], message: str) -> str: ...

    def exec_undo_commit(self) -> None:
        """直前の `exec_commit` を取り消す（ファイルの中身は worktree に残す）。"""
        ...

    def exec_push(self) -> None:
        """ブランチ `runner/exec` を origin に置く。"""
        ...

    def exec_untracked(self, prefix: str) -> tuple[str, ...]:
        """実行用の worktree の `prefix` の下の、追跡していないファイル（固定の記録を拾う）。"""
        ...

    # 再現だけ・段だけの worktree（D56 §4.1・§4.2、D45 §22）

    def source_digests(self, commit: str) -> SourceDigests:
        """`commit` の中身から計算した要約値（評価のコマンドが記録するのと同じ計算）。"""
        ...

    def repro_checkout(self, path: Path, commit: str) -> None:
        """`path` に `commit` の worktree を鍵つきで用意する。コミットが同じで汚れていなければ使い、
        違えば作り直す。できなければ `ToolFailure`。"""
        ...

    def repro_discard(self, path: Path) -> None:
        """`path` の worktree の鍵を外して消す（`--force` なし）。消せなければ鍵を掛け直して
        `ToolFailure`。"""
        ...

    # 人間のメインの worktree（最終検証。仮置き 22・33）

    def main_checkout(self) -> MainCheckout: ...

    def main_fast_forward(self, target: str) -> None: ...

    def main_file_matches(self, path: str, rev: str) -> bool:
        """メインの worktree の `path` の中身が `rev` の中身とバイト単位で同じか。"""
        ...

    def main_restore(self, path: str) -> None:
        """メインの worktree の `path` を追跡の内容に戻す（中身が origin と同じと
        確かめた後だけ）。"""
        ...


# --- プロセス・計算機 -------------------------------------------------------------------


class Processes(Protocol):
    def alive(self, pid: int) -> bool: ...

    def is_group_leader(self, pid: int) -> bool: ...

    def group_alive(self, group: int) -> bool:
        """プロセスの組に、プロセスが 1 つでも残っているか（先頭が消えた後の子も数える）。"""
        ...

    def signal_group(self, group: int, signal: int) -> None: ...

    def spawn(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        state_dir: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: int | None = None,
    ) -> int:
        """`command` を端末から切り離し、終了コードと終了時刻を `state_dir` に書く小さな包みで
        起動する（D25 §2.4）。包みの PID を返す。

        `env` は `command` にだけ足す環境変数、`timeout_seconds` は壁時計の時間の上限（包みが
        超えたら `command` のプロセスだけを自分が起動した PID で止め、時間切れの終了コードを書く。
        エージェントだけが使う）。
        """
        ...


class System(Protocol):
    def boot_id(self) -> str: ...

    def free_disk_bytes(self, path: Path) -> int: ...

    def free_memory_bytes(self) -> int: ...


# --- 実行の包み（D26 の PR-B との約束） ------------------------------------------------


@dataclass(frozen=True, slots=True)
class WrapperContract:
    """包みが Voyager Research Engine の前提を満たすか（方式の引数・`run_pid` のプロセスグループの
    分離）。"""

    ready: bool
    problems: tuple[str, ...] = ()
    #: 同じ版の実行中の印のロックが取れない拒否の専用の終了コード（仮置き 36）。
    locked_exit_code: int | None = None


class Wrapper(Protocol):
    def contract(self) -> WrapperContract: ...

    def launch(
        self,
        *,
        experiment: str,
        worktree: Path,
        repo: Path,
        snapshots: Path,
        mode: str,
        baseline_root: Path | None = None,
    ) -> int:
        """`run_experiment` で 1 本を切り離して起動する（包みの終了コードを返す。0 = 起動した）。
        `snapshots` は審査・再現・最終検証と同じ snapshot の基点（包みの `--snapshots`）。
        `baseline_root` は基準との比べで基準の実験を探すルートディレクトリ（包みの
        `--baseline-root`。`None` なら付けない。AWS で実行した基準の使い捨ての写し。D45 第18節の
        仮置き 9）。"""
        ...


# --- 評価の基盤のコマンドと成果物の識別子 ------------------------------------------------


@dataclass(frozen=True, slots=True)
class Binding:
    """探索の記録の束縛（`search/ledger_execution.json`）の識別子だけ。"""

    experiment_id: str
    execution: int


class PrepareFailed(Exception):
    """準備の検査（`prepare_search`）がカードの中身の理由で通らない。"""


class RunIdsUnreadable(Exception):
    """版の探索の記録から run の識別子（と状態）を読めない（「無い」と分ける。D32 の仮置き 20）。"""


@dataclass(frozen=True, slots=True)
class FailedPeriod:
    """データの誤りで失敗した（`FAILED_DATA_ERROR`）バックテストの期間 1 つ（成績は持たない）。"""

    #: 期間の区別（fold の番号と選定・検証の別、または経路の区間の番号）。数えるためだけに使う。
    period: str
    run_id: str


class Evaluation(Protocol):
    def ledger_check(self, worktree: Path, out: Path) -> int:
        """`experiment ledger`（L0〜L11）の終了コード。"""
        ...

    def prepare(self, worktree: Path, verification: Verification) -> PreregChecks:
        """準備の検査。カードの理由なら `PrepareFailed`、ツールなら `ToolFailure`。"""
        ...

    def binding(self, version_dir: Path) -> Binding | None: ...

    def run_ids(self, version_dir: Path) -> tuple[str, ...]:
        """版の試行ごとの run の識別子（自動の削除の対象。D25 §4.5）。探索の記録が無ければ空。
        記録があるのに読めなければ `RunIdsUnreadable`（D32 の仮置き 20）。"""
        ...

    def failed_periods(self, version_dir: Path) -> tuple[FailedPeriod, ...]:
        """データの誤りで失敗した期間（識別子と状態の列だけを読む）。記録が無い・読めなければ
        `RunIdsUnreadable`（D25 §4.6 の `CONVERSION_STALE`）。"""
        ...

    def fix_available(self) -> bool:
        """固定の記録のコマンド（PR 4c）があるか。"""
        ...

    def declaration_required(self) -> bool:
        """審査・最終検証がまだ申告を求めるか（申告の撤去の PR 4b の前か）。"""
        ...


# --- エージェント（実物は `workers`） -----------------------------------------------------------


class WorkerUnavailable(Exception):
    """エージェントを起動できない（定義が無い・役の名前が無い）。"""


class CommandNotAllowed(Exception):
    """口の実物が起動しようとしたコマンドが許可の一覧（`commands`）に無い（D25 §4.6 の
    `COST_RISK`）。口は起動せずにこの例外で知らせ、Voyager Research Engine は当たったカードを
    添えて全体の停止にする（`Runner._spawn` と同じ検査。エージェントの起動と関門の機械の項目の 3 が
    通る）。"""


class BundleOutOfScope(Exception):
    """エージェント入力用ディレクトリを作る段で、許可の一覧の外（`data/`・最終検証と前向き検証の
    出力・手元の旧データの CSV など）のファイルを求められた（D25 §4.6 の `SEALED_NEEDED` の検出の
    仕方、§5.2 の表）。

    判定はエージェント入力用ディレクトリを作るツール（PR 8b の `Workers.launch` の中身）が行い、
    写す前にこの例外で知らせる。Voyager Research Engine はエージェントを起動せず、当たったカードを
    添えて全体の停止（`SEALED_NEEDED`）にする。
    """


@dataclass(frozen=True, slots=True)
class WorkerRequest:
    """エージェント 1 回の起動（`role` は `ideator`・`analyst_change`・`analyst_report`・
    `verifier`・`figure_writer`。図の書き手は版を持たない。D41 §4.5）。"""

    role: str
    attempt: int
    card_id: str | None = None
    version: int | None = None
    #: 発想役が書けるカードの枚数（D25 §3.7）と種類ごとの数の文（D47 §5.3）、分析役への追加の
    #: 材料など。
    extra: Mapping[str, str] = field(default_factory=dict)


class WorkerStatus(Enum):
    RUNNING = "RUNNING"
    DONE = "DONE"
    #: 出力なし・異常終了（`WORKER_FAILED`）。
    FAILED = "FAILED"
    #: 出力が規則の外（`CHANGE_OUT_OF_RULES` など。理由は `reason`）。
    REJECTED = "REJECTED"
    USAGE_LIMIT = "USAGE_LIMIT"
    #: 起動の印はあるが、プロセスも結果も無い（起動し直したときの照合の (4)）。
    LOST = "LOST"
    #: 読むだけのはずのエージェント入力用ディレクトリの写しが変わった・増えた・減った（書き込みの
    #: 絞りが効いていない形跡）。Voyager Research Engine はやり直さずに全体を止め、出力は使わない
    #: （人間の決定 245）。理由の説明は `reason`。
    BOUNDARY_BROKEN = "BOUNDARY_BROKEN"


@dataclass(frozen=True, slots=True)
class IdeatorOutput:
    cards: tuple[bytes, ...]
    #: エージェント入力用ディレクトリの中で読めたファイルの一覧（カードの `read_scope` の検査に
    #: 使う）。
    read_paths: tuple[str, ...]
    #: 書けない種類のファイル `out/unwritable_kinds.yaml` のバイト列（無ければ `None`。形の検査は
    #: Voyager Research Engine が受け取りで当てる。D47 §5.4）。
    unwritable: bytes | None = None


@dataclass(frozen=True, slots=True)
class ChangeOutput:
    """分析役の段 5 の出力（`decision` は `CHANGE`・`FINISH`・`AMBIGUOUS`）。

    `missing_component` は、`AMBIGUOUS` で部品の不足（`NEEDS_COMPONENT`）のときに受け取った足りない
    部品の文（数字なし。D49 §5.5 の 3）。受け取れなければ `None`。
    """

    decision: str
    raw: bytes
    memo_path: str
    memo_sha256: str
    reason: str | None = None
    missing_component: str | None = None


@dataclass(frozen=True, slots=True)
class ReportOutput:
    """分析役の段 7 の出力（数字なしの文と、版管理の外の比較表の保存先とハッシュ）。"""

    prediction: str
    change_reasons: tuple[str, ...]
    change_contents: tuple[str, ...]
    comparison_path: str
    comparison_sha256: str


@dataclass(frozen=True, slots=True)
class VerdictOutput:
    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FigureOutput:
    """図の書き手の出力（D41 §4.5）。

    `script` は機械の検査に通った台本（Voyager Research Engine がカードから計算した `card_sha256` を
    入れたもの）。検査に落ちた・問いを返したときは `None`。`failures` は落ちた項目の鍵と、その文
    （「台本の形: …」。成績・実在の値を含まない）。`question` は台本を書かずに問いを返したか。
    """

    card_sha256: str
    script: bytes | None = None
    failures: tuple[tuple[str, str], ...] = ()
    question: bool = False


WorkerOutput = IdeatorOutput | ChangeOutput | ReportOutput | VerdictOutput | FigureOutput


@dataclass(frozen=True, slots=True)
class WorkerPoll:
    status: WorkerStatus
    output: WorkerOutput | None = None
    reason: str | None = None
    #: 規則の外で退けた変更の提案（`REJECTED` の段 5 の分析役だけ。次の分析役に渡す。D25 §4.7 の
    #: T40）。
    rejected_change: bytes | None = None


class Workers(Protocol):
    """エージェントの起動の口（実物は `workers.ClaudeWorkers`）。

    利用上限で終わったエージェントは、回復の答えの後に**同じ** `request`（役・カード・版・試みの
    番号）でもう一度 `launch` されることがある。`launch` はその前の出力・結果を捨てて新しく起動し、
    `poll` が前の起動の利用上限の結果を返さないようにする（本 PR の仮置き）。
    """

    def launch(self, request: WorkerRequest) -> None:
        """起動する。エージェント入力用ディレクトリを作れない（定義が無い）
        なら `WorkerUnavailable`、エージェント入力用ディレクトリに許可の一覧の外のファイルが
        要るなら写さずに `BundleOutOfScope`（`SEALED_NEEDED`）、起動のコマンドが許可の一覧に
        無ければ起動せずに `CommandNotAllowed`（`COST_RISK`）。図の書き手のエージェント入力用
        ディレクトリの保存先が git の worktree の中なら、何も写さずに `ToolFailure`（ツールの失敗。
        人間の決定 2026-12-14）。"""
        ...

    def poll(self, request: WorkerRequest) -> WorkerPoll: ...

    def discard_reflect_plan(self, request: WorkerRequest) -> None:
        """その起動の出力の反映の計画（残っていれば）を捨てる。次の `poll` は、いまの正本を
        記録し直して計画を作り直す（残した出力で反映し直すとき。D37 §5.3.6 の A）。
        エージェント入力用ディレクトリと出力は消さない。"""
        ...


@dataclass(frozen=True, slots=True)
class GateResult:
    """関門の機械の項目 1〜5 の合否（D25 §5.5）。"""

    items: tuple[tuple[int, bool], ...]

    @property
    def passed(self) -> bool:
        return all(ok for _, ok in self.items)


@dataclass(frozen=True, slots=True)
class GateInputs:
    """関門の機械の項目に渡す、Voyager Research Engine の状態のうちの識別子だけ（成績の数値を
    持たない）。"""

    card_id: str
    experiment: str
    versions: tuple[int, ...]
    #: 版 → 事前登録の merge のコミット。
    prereg_commits: Mapping[str, str] = field(default_factory=dict)
    #: 版 → `{"experiment_id": <記録票の識別子>, "execution": <実行番号>}`。
    executions: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    #: 元の実験の再現の結果（`MATCH`・`MISMATCH`・`None`）。
    repro: str | None = None
    #: 項目 3（レポートの作り直し）を外の計算機で済ませた終了コード（版 → 終了コード。AWS の
    #: カードだけ。D37 の仮置き 25）。`None` なら関門のツールが手元でコマンドを実行する
    #: （いまの動き）。
    report_codes: Mapping[str, int] | None = None


class GateCheck(Protocol):
    def check(self, inputs: GateInputs) -> GateResult:
        """項目 1〜5 の合否。ツールが動かなければ `ToolFailure`、項目 3 のコマンドが許可の一覧に
        無ければ `CommandNotAllowed`。"""
        ...
