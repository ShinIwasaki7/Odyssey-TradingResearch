"""関門の機械の項目（D25 §5.5 の 1〜5）。

D22 の関門 X1〜X3・X5 の形のうち、見た成績の範囲の項目を除いたもの。読むものは成績の数値を
含まない部分だけ:

1. 全版の事前登録の merge のコミットが、その版の記録票の `git_commit` の祖先で、`git_dirty` が偽。
   読むのは Voyager Research Engine の状態の merge のコミットと、記録票 `experiment_manifest.json`
   の 2 つの項目だけ。git 自体が失敗したときは不合格にせず `ToolFailure`（決定 D46-U25・D46-U28。
   事前登録のコミットの側が手元の履歴に無いときも同じ。決定 D46-U33）。
2. 台帳に全版の開始と結末の行があり、改善の版の系譜が前の版を指し、変更の種類が 1 つで、理由の
   文のダイジェストがある。読むのは試行台帳の行の種類と系譜の識別子だけ
   （`ledger_rows.lineage_of_execution`）。
3. 全版のレポートが保存済みの成果物から作り直せる（`experiment report` が終了コード 0）。
   終了コードだけを見て、出力は捨てる。
4. 元の実験の再現が一致する（決定 107）。Voyager Research Engine の状態の再現の結果。
5. 改善の版のレポートに「独立した確認ではない」の注記が出ている（決まった注記の文の有無だけ）。

項目 1・5 の記録票とレポートは、版のディレクトリの保存先の口（`store.VersionDir`）で読む（D37
§5.3.4。Mac のカードは手元のディレクトリで、いまと同じ。項目 3 は AWS のカードでは外の計算機の
仕事になる。実装 PR 6）。

出力は合否（`GateResult`）だけ。読めない・無いものはその項目の不合格にする（安全側）。項目 3 の
コマンドは、起動の前に許可の一覧（`commands.unlisted_command`）に当て、無ければ起動せずに
`CommandNotAllowed`（`COST_RISK`）。
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tools.ops.hypothesis_cards.repo import RepoView
from tools.ops.research_runner.bundle import TRIAL_LEDGER as TRIAL_LEDGER
from tools.ops.research_runner.commands import unlisted_command
from tools.ops.research_runner.ledger_rows import lineage_of_execution
from tools.ops.research_runner.ports import (
    CommandNotAllowed,
    CommitMissing,
    GateInputs,
    GateResult,
)
from tools.ops.research_runner.store import (
    LocalStore,
    StoreUnavailable,
    VersionDir,
    VersionStores,
    version_prefix,
)

__all__ = ["NOT_INDEPENDENT_NOTE", "REPORT_TIMEOUT_SECONDS", "LocalGate", "run_quietly"]

#: 改善の版のレポートの判定の欄の定型の注記（D13 §7.3 の文言。`search_report` の文と同じ）。
NOT_INDEPENDENT_NOTE: Final = (
    "この判定の検証区間は、系譜の先行の実行が既に見た区間を含む（独立した確認ではない）"
)
# 試行の台帳のパス `TRIAL_LEDGER` は `bundle` の定義を import する（D35 の PR 3-1。`as` の同名は
# このモジュールの名前として参照できることの印）。
ODYSSEY: Final = ("uv", "run", "--frozen", "odyssey-fx")
#: レポートの作り直しの待ちの上限（本 PR の仮置き G8。「1 歩」のロックの 30 分より短く）。
REPORT_TIMEOUT_SECONDS: Final = 20 * 60


def run_quietly(command: Sequence[str], cwd: Path) -> int:
    """コマンドを実行して終了コードだけを返す（出力は判定の値を含みうるので読まずに捨てる）。"""
    try:
        completed = subprocess.run(  # noqa: S603 - このプログラムが組み立てた固定のコマンド
            list(command),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=REPORT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 127
    return completed.returncode


def _read(version_dir: VersionDir, name: str) -> bytes | None:
    """普通のファイルの中身（無い・リンク・読めないは `None`。項目の不合格の側）。

    S3 などの保存先に届かないときは不合格にせず `StoreUnavailable` を上げる（届かないのは項目の
    中身の不合格ではない。Voyager Research Engine はツールの失敗として次の 1 歩でやり直す。
    D37 §5.3.5）。
    """
    try:
        return version_dir.read(name)
    except StoreUnavailable:
        if version_dir.local_path() is not None:
            return None
        raise


@dataclass
class LocalGate:
    """`repo` は人間のメインの worktree（`runs/` のルートディレクトリ）、`exec_worktree` は台帳と
    登録簿を読むルートディレクトリ。"""

    repo: Path
    exec_worktree: Path
    view: Callable[[], RepoView]
    #: `Git.is_ancestor_checked`（git 自体の失敗は `ToolFailure`）。
    is_ancestor: Callable[[str, str], bool]
    #: レポートの作り直しを実行するコマンドの頭。
    odyssey: tuple[str, ...] = ODYSSEY
    run: Callable[[Sequence[str], Path], int] = run_quietly
    #: 許可の一覧の `odyssey-fx` の頭（Voyager Research Engine の `Ports.odyssey` と同じ。
    #: 検査はこちらに当てる）。
    listed_odyssey: tuple[str, ...] = ODYSSEY
    #: 版のディレクトリの保存先の選び方（`None` は `repo` の手元のディレクトリだけ。D37 §5.3）。
    stores: VersionStores | None = None

    def _version_dir(self, experiment: str, version: int) -> Path:
        return self.repo / "runs" / "experiments" / experiment / f"v{version}"

    def _stored(self, card_id: str, experiment: str, version: int) -> VersionDir:
        if self.stores is not None:
            return self.stores.version_dir(card_id, experiment, version)
        return VersionDir(LocalStore(self.repo), version_prefix(experiment, version))

    def check(self, inputs: GateInputs) -> GateResult:
        versions = tuple(inputs.versions)
        commands = [self._report_command(inputs.experiment, version) for version in versions]
        for command in commands:
            unlisted = unlisted_command(command, self.listed_odyssey)
            if unlisted is not None:
                raise CommandNotAllowed(unlisted)
        ledger = self.view().read(TRIAL_LEDGER)
        codes = inputs.report_codes
        if codes is not None:
            # AWS のカード: 外の計算機の仕事の終了コードで決める（D37 の仮置き 25。手元では実行し
            # ない）。無い版は不合格（安全側）。
            item3 = bool(versions) and all(codes.get(str(v)) == 0 for v in versions)
        else:
            item3 = bool(versions) and all(self.run(c, self.exec_worktree) == 0 for c in commands)
        items = (
            (1, bool(versions) and all(self._item1(inputs, v) for v in versions)),
            (2, bool(versions) and self._item2(inputs, ledger)),
            (3, item3),
            (4, inputs.repro == "MATCH"),
            (5, all(self._item5(inputs, v) for v in versions if v >= 2)),
        )
        return GateResult(items)

    def _report_command(self, experiment: str, version: int) -> list[str]:
        return [
            *self.odyssey,
            "experiment",
            "report",
            "--experiment-dir",
            str(self._version_dir(experiment, version)),
            "--repo-root",
            str(self.exec_worktree),
        ]

    def _item1(self, inputs: GateInputs, version: int) -> bool:
        prereg = inputs.prereg_commits.get(str(version))
        if not prereg:
            return False
        manifest = _read(
            self._stored(inputs.card_id, inputs.experiment, version), "experiment_manifest.json"
        )
        if manifest is None:
            return False
        try:
            data = json.loads(manifest.decode("utf-8"))
        except ValueError:
            return False
        if not isinstance(data, dict):
            return False
        commit, dirty = data.get("git_commit"), data.get("git_dirty")
        if not isinstance(commit, str) or not commit or dirty is not False:
            return False
        try:
            return self.is_ancestor(prereg, commit)
        except CommitMissing:
            # git は動いていて、記録票のコミットだけが手元の履歴に無い: 今までどおり、読めない・
            # 無い物として不合格（決定 D46-U29）。
            return False

    def _item2(self, inputs: GateInputs, ledger: bytes | None) -> bool:
        previous: tuple[str, int] | None = None
        for version in inputs.versions:
            info = inputs.executions.get(str(version)) or {}
            record = info.get("experiment_id")
            execution = info.get("execution")
            if not isinstance(record, str) or not isinstance(execution, int):
                return False
            found = lineage_of_execution(ledger, record, execution)
            if not found.started or not found.finished:
                return False
            if version >= 2 and (
                previous is None
                or found.derived_from != previous
                or len(found.change_kinds) != 1
                or not found.has_note_digest
            ):
                return False
            previous = (record, execution)
        return True

    def _item5(self, inputs: GateInputs, version: int) -> bool:
        report = _read(self._stored(inputs.card_id, inputs.experiment, version), "report.md")
        if report is None:
            return False
        try:
            return NOT_INDEPENDENT_NOTE in report.decode("utf-8")
        except UnicodeDecodeError:
            return False
