"""Voyager Research Engine の状態（全体とカードごと）と、その保存先 `runs/runner/state/`
（D25 §2.3・§2.4・§4.1・§4.3）。

- **カードの状態**（表 2-1 の行）: C0 待ち 〜 C14 終わりと、事前スクリーニング（D46 §8.2）の
  CS1 事前スクリーニング待ち・CS2 事前スクリーニング中（版 1 の事前登録が main に入った後・
  起動待ち C3 の前）、段の比較（D45 §7.2 の表 2-A）の CT 段の比較中（版 1 の実行記録が main に
  入った後・分析中 C7 の前。段ごとの状態は `stage_runs` が別のファイルに持つ）。
  `return_phase` は停止（C13）の前の状態、`reasons` は未解除の理由の集合（理由の識別子と issue の
  番号の組。D25 §4.3）。
- **全体の状態**（表 2-2 の行）: G0 稼働（全体の停止に数える理由が無い）・G1 全体の停止中（ある）・
  G2 動いていない（前回の「1 歩」の後に再起動した。最初の「1 歩」で G0 か G1 へ戻し、各カードに
  e17 を当てる）。
- **保存先**（仮置き 23）: `runs/runner/state/global.json` と
  `runs/runner/state/cards/<カード>.json`。版管理の外。書くときは一時名に書いてから置き換える
  （`run_experiment.py` の `_write_json` と同じ）。

状態は成績の数値を持たない（識別子・時刻・件数・終了コード・合否だけ）。
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterator
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Final

from tools.ops.research_runner.reasons import REASONS, Scope

__all__ = [
    "FAILURE_KINDS",
    "FAIL_CI",
    "FAIL_LEDGER",
    "FAIL_PREREG",
    "FAIL_RUN",
    "CardPhase",
    "CardState",
    "GlobalPhase",
    "GlobalState",
    "MAIN_CI_HALT",
    "MAIN_CI_PASS",
    "MAIN_CI_WAIT",
    "OpenReason",
    "RETIRED_REASONS",
    "SCHEMA_VERSION",
    "StateStore",
    "format_time",
    "parse_time",
    "write_json",
]

SCHEMA_VERSION: Final = 1
#: 失敗の種類（D25 §4.6 の `SAME_FAILURE_TWICE`）。
FAIL_PREREG: Final = "prereg"
FAIL_RUN: Final = "run"
FAIL_LEDGER: Final = "ledger"
#: 発想役のカードの定型 PR の CI の落ち（D25 §5.3 の 5）。
FAIL_CI: Final = "ci"
FAILURE_KINDS: Final = (FAIL_PREREG, FAIL_RUN, FAIL_LEDGER, FAIL_CI)
#: AWS をやめて無くなった、全体の並びの止まりの理由（AWS の費用の上限。AWS の計算機の起動だけを
#: 止めていた）。古い状態に残っていても、全体の停止に数えず、次の 1 歩が外す（D71 §7.13）。
RETIRED_REASONS: Final = frozenset({"CLOUD_BUDGET"})
#: 比較の基準の試みの状態の識別子の頭（`tools.ops.baselines.prereg.EXPERIMENT_PREFIX` と同じ値。
#: 状態の保存先のツールが基準のツールに依らないよう、値を写して持つ。テストが同じ値を確かめる）。
BASELINE_STATE_PREFIX: Final = "baseline_"


class CardPhase(Enum):
    """カードの一巡の状態（D25 §4.1 の表）。"""

    C0 = "C0 待ち"
    C1 = "C1 検査中"
    C2 = "C2 登録 PR 待ち"
    #: 事前スクリーニング（D46 §8.1・§8.2、決定 D46-6 (a)）: 版 1 の事前登録が main にあり、
    #: 事前スクリーニングの空きを待つ（CS1）・事前スクリーニングのプロセスが実行中（CS2）。
    #: どちらもカードの保存先は `taken/`。
    CS1 = "CS1 事前スクリーニング待ち"
    CS2 = "CS2 事前スクリーニング中"
    C3 = "C3 起動待ち"
    C4 = "C4 実行中"
    C5 = "C5 一時停止"
    C6 = "C6 記録 PR 待ち"
    #: 段の比較（D45 §7.2・§22）: 段の一覧のあるカードの版 1 の実行記録が main に入った後、段と表が
    #: 決まるまで。カードの保存先は `taken/`。
    CT = "CT 段の比較中"
    C7 = "C7 分析中"
    C8 = "C8 報告中"
    C9 = "C9 報告の検査中"
    C10 = "C10 入口・審査中"
    C11 = "C11 関所 1 待ち"
    C12 = "C12 最終検証中"
    C13 = "C13 停止中"
    C14 = "C14 終わり"


class GlobalPhase(Enum):
    """Voyager Research Engine の全体の状態（D25 §4.3 の表 2-2）。"""

    G0 = "G0 稼働"
    G1 = "G1 全体の停止中"
    G2 = "G2 動いていない"


def format_time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@dataclass(slots=True)
class OpenReason:
    """未解除の理由 1 つ（D25 §4.3「未解除の理由の集合」の要素）。

    `issue` は問いの issue の番号、`seen_comment` は読み終えた最後のコメントの識別子（後から書かれた
    番号に従うため。D25 §4.7「答えの読み方」）、`answer` は最後に受けた番号。
    """

    reason: str
    issue: int | None = None
    detail: str = ""
    opened_at: str = ""
    seen_comment: str | None = None
    answer: int | None = None
    #: 全体の理由に当たったカード（`COST_RISK` の「そのカードを終えて続ける」の相手）。
    card: str | None = None
    #: 自動の検査で外さない（人間の答えでだけ外す）。エージェントの境目の破れで止めた
    #: `TOOL_FAILURE_GLOBAL`（人間の決定 245。後追いの PR の仮置き H1）。
    hold: bool = False
    #: 問いに出した答えの組（`MERGE_STALLED` だけ。止めた PR の種類で答え 3 の出し方が変わる。
    #: 答えの番号はこの組で読む。D33 の決定 5・9）。
    variant: str | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> OpenReason:
        return cls(**{item.name: data[item.name] for item in fields(cls) if item.name in data})


@dataclass(slots=True)
class CardState:
    """カード 1 枚の一巡の状態（表 2-1 の行と、表 3 の値のうち Voyager Research Engine の状態に
    置くもの）。

    入れ子の値は JSON のまま持つ（`run`・`procs`・`prs`・`executions` など）。
    """

    card_id: str
    mouth: str
    phase: str = CardPhase.C0.name
    taken_at: str = ""
    card_sha256: str = ""
    symbol: str = ""
    experiment: str = ""
    #: いまの版（事前登録の前は 0）。
    version: int = 0
    return_phase: str | None = None
    reasons: list[OpenReason] = field(default_factory=list)
    #: 再試行の数（理由の識別子か `CI_FAILED:<PR>` などの鍵 → 回数。D25 §4.6.1）。
    retries: dict[str, int] = field(default_factory=dict)
    #: いま待っている PR（`kind`・`number`・`branch`・`purpose`）。`merge_watch` は「合格なのに
    #: merge されない」の時計（`clock`（`end`・`wait`）・`since`・`head`・`asked`・`stalled`・
    #: `fail_noted`。D33 の仮置き 4・11・14。全体の `exec_pr`・`cards_pr` も同じ形で持つ）。
    pr: dict[str, Any] | None = None
    #: 事前スクリーニング（D46 §8.2・§9.1。実装 PR 4）。取り出しの時点（T1）に固定した設定の保存先・
    #: コミット・ダイジェスト（`config`）、始めた試みの数と失敗（`attempts`・`failures`）、
    #: 今の試み（`attempt`・`launch_id`・`launched_at`・`estimate_seconds`・`limit_seconds`・
    #: `launch_commit`・`stopping`）、正常に終わった試みの要約（`result`: 状態・分類・試行の数・
    #: 時間・最大メモリ）、事前スクリーニングなしで進めた理由（`skipped`）。成績の数値（平均・順位）
    #: は持たない。事前スクリーニングの対象でないカード（設定が無い・基準の試み・この実装の前に
    #: 取り出したカード）は `None`。
    screening: dict[str, Any] | None = None
    #: 探索の run の試み（`version`・`attempt`・`version_dir`・`launched_at`・`paused_since`・
    #: `paused_seconds`・`limit_seconds`・`estimate_seconds`・`slots`・`mode`・`retry_after`）。
    run: dict[str, Any] | None = None
    #: 切り離して起動した処理（名前 → `attempt`・`started_at`・`slots`・`state_dir`・`pid`）。
    procs: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 空きを待つ予約（`review`・`final`・`reproduce`）。
    reservations: list[str] = field(default_factory=list)
    #: 版 → `{"experiment_id": <記録票の識別子>, "execution": <実行番号>}`。
    executions: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 版 → 事前登録の merge のコミット。
    prereg_commits: dict[str, str] = field(default_factory=dict)
    #: 版 → 試行の数（見積りの材料）。
    trial_counts: dict[str, int] = field(default_factory=dict)
    #: 元の実験の再現の結果（`MATCH`・`MISMATCH`。未だなら `None`）。
    repro: str | None = None
    #: 段 8 の結果（`gate`・`verifier` の合否と理由の識別子）。
    checks: dict[str, Any] = field(default_factory=dict)
    verifier_failures: int = 0
    #: 審査の結果（`ADVANCE`・`NOT_ADVANCE`・`DEFERRED`）。
    review: str | None = None
    #: 停止の間に届いた処理の結果（名前 → 終了コード。T39 で続けて当てる）。
    late: dict[str, int] = field(default_factory=dict)
    #: 一巡の報告の材料（分析役の報告の出力の保存先とハッシュ）。
    report: dict[str, Any] = field(default_factory=dict)
    #: メインの worktree の検査を待ち始めた時刻（`MAIN_CHECKOUT_NOT_READY`。仮置き 32）。
    main_wait_since: str | None = None
    #: 固定の延期の後にやり直す時刻（項目 6。D15-15 (a)）。
    fix_retry_after: str | None = None
    #: 終わり方の理由の識別子（`done/<カード>.outcome.yaml` に書いたもの）。
    outcome: str | None = None
    #: 分析役の次の起動に足す材料（T40 の前の提案と止まった理由）。
    redo_note: str | None = None
    #: 「このカードを終える」（T41・T12）の途中: 終わり方の理由の識別子（プロセスの終わりを待つ）。
    ending: str | None = None
    #: 理由の集合が空になったときに戻る先（答えの指す状態。既定は `return_phase`）。
    resume_to: str | None = None
    #: コミットを作った後、push と PR の作成がまだ終わっていない PR（`commit`・`branch`・`title`・
    #: `body`・`record`。前の版は自動 merge の印 `auto` も持っていた。D33 の決定 1 の後は
    #: 読まない）。次の 1 歩は同じコミットを送り直す（作り直さない）。
    sending: dict[str, Any] | None = None
    #: このカードの実行記録の要求（`version`・`purpose`）。段の移りと同じ保存で残し、実行記録の
    #: PR が入る（または足すものが無い）まで消さない。全体の待ち（`exec_queue`）はこの写し
    #: （毎回の 1 歩で照らし合わせる。D25 §2.4 の照合）。
    exec_requests: list[dict[str, Any]] = field(default_factory=list)

    @property
    def phase_enum(self) -> CardPhase:
        return CardPhase[self.phase]

    def reason_ids(self) -> set[str]:
        return {item.reason for item in self.reasons}

    def find_reason(self, identifier: str) -> OpenReason | None:
        return next((item for item in self.reasons if item.reason == identifier), None)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> CardState:
        values = {item.name: data[item.name] for item in fields(cls) if item.name in data}
        values["reasons"] = [OpenReason.from_json(item) for item in data.get("reasons", [])]
        return cls(**values)


#: main の実行の見張りの状態（D33 第14.6節の K0 通す・K1 待つ・K2 止まり）。
MAIN_CI_PASS: Final = "pass"
MAIN_CI_WAIT: Final = "wait"
MAIN_CI_HALT: Final = "failed"


@dataclass(slots=True)
class GlobalState:
    """Voyager Research Engine の全体の状態（表 2-2 の行）。"""

    schema_version: int = SCHEMA_VERSION
    #: 前回の「1 歩」の時点の起動の時刻（再起動を見分ける。G2）。
    boot_id: str = ""
    reasons: list[OpenReason] = field(default_factory=list)
    #: 失敗の種類 → 連続の数（D25 §4.6 の `SAME_FAILURE_TWICE`）。
    failure_streaks: dict[str, int] = field(default_factory=dict)
    #: 棄却の連続の数（3 で `REJECT_THREE_IN_A_ROW`）。
    reject_streak: int = 0
    #: 取り出した順のカードの識別子（状態のファイルを持つカード）。
    cards: list[str] = field(default_factory=list)
    #: 実行記録の定型 PR（ブランチ `runner/exec`。同時に 1 つ。`card`・`version`・`purpose`・
    #: `number`・`commit`・`paths`。閉じられた PR を同じコミットで送り直すために `commit` と
    #: `paths` も持つ）。
    exec_pr: dict[str, Any] | None = None
    #: 実行記録の PR を待つ要求（`card`・`version`・`purpose`）。正本はカードの `exec_requests`
    #: で、これはその並び（毎回の 1 歩の初めに照らし合わせる）。
    exec_queue: list[dict[str, Any]] = field(default_factory=list)
    #: 台帳のロックを、書いているはずの処理が居ないのに見つけた時刻（残ったロックの見張り）。
    ledger_lock_since: str | None = None
    #: 実行用の worktree でコミットする直前から、push と PR の作成が終わるまでの実行記録
    #: （`card`・`version`・`purpose`・`paths`・`parent`（コミットの前の先頭）・`commit`（コミット。
    #: 書く前に止まったなら `None`））。次の 1 歩は push から続ける。
    exec_sending: dict[str, Any] | None = None
    #: 発想役（`running`・`attempt`・`after_done`（done/ に移った後の起動の予約の数）・
    #: `queue_empty_used`（空のときの 1 回を使ったか）・`extra`（人間の答えの 1 回））。
    ideator: dict[str, Any] = field(default_factory=dict)
    #: 発想役のカードの定型 PR（`runner/cards-<時刻>`）。
    cards_pr: dict[str, Any] | None = None
    #: CI が落ちた（または閉じられた）と数えた発想役のカードの定型 PR の番号の並び（D32 の
    #: 決定 7、仮置き 12・24）。次のカードの PR を作っても捨てず、1 歩ごとに各 PR を読み、どれかが
    #: 後で（Voyager Research Engine の外で）merge されたら `ci` を 0 に戻して並びを空にする。
    #: `ci` がほかの理由で 0 に戻ったときも空にする（`clear_failures`）。閉じられたままの PR は
    #: 消さない。
    ci_failed_cards_prs: list[int] = field(default_factory=list)
    #: 発想役のカードの定型 PR のうち、コミットの後に送信がまだ終わっていないもの（カードの
    #: `sending` と同じ形）。
    cards_sending: dict[str, Any] | None = None
    last_human_answer_at: str | None = None
    four_week_notice_for: str | None = None
    weekly_issue: int | None = None
    weekly_last_week: str | None = None
    #: 週の要約の issue の、読み終えた最後のコメント（「止めて」の割り込み。仮置き）。
    weekly_seen_comment: str | None = None
    #: 最後の「1 歩」の時刻。
    last_step_at: str | None = None
    #: Voyager Research Engine が merge を頼んだ PR（番号の文字列 → `head`（最後に頼んだ head）・
    #: `at`（最後に頼んだ時刻）・`count`（頼んだ回数）・`refusal`（最後の拒否の文の最初の 1 行）・
    #: `accepted`（GitHub が受けた head））。merge か閉じたのを見たら外す（D33 の決定 1・2、
    #: 仮置き 5・7）。
    merge_requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 閉じられたのを見た PR の番号（開き直されても merge を頼まない。D33 の決定 12）。
    closed_seen_prs: list[int] = field(default_factory=list)
    #: Voyager Research Engine の頼みで入った merge のうち、規則の評価の記録をまだ確かめていないもの
    #: （`pr`・`commit`・`merged_at`）。D33 の決定 6・11、仮置き 6・7。
    merge_checks: list[dict[str, Any]] = field(default_factory=list)
    #: 「迂回か確かめられなかった」の知らせの issue（答えを求めない。D33 の決定 11・仮置き 15）。
    notice_issue: int | None = None
    #: 全体の「合格なのに merge されない」止まり（`MERGE_STALLED`）の原因の PR の番号の並び（実行
    #: 記録の PR と発想役のカードの PR）。merge か閉じたのを見たら外し、空になったら理由を外す
    #: （D33 の仮置き 9・12、第3.9節の (B)）。カードの止まりの並びはカードの `checks` の
    #: `merge_stalled_prs`。
    merge_stalled_prs: list[int] = field(default_factory=list)
    #: main の実行の見張り（D33 第14.6節・第14.9節）: `state`（`MAIN_CI_PASS`・`MAIN_CI_WAIT`・
    #: `MAIN_CI_HALT`）・`since`（その状態の始まり）・`read`（最後に読めた実行）・`cause`（止まりの
    #: 原因の実行）・`noted`（落ちの知らせに書き終えた実行の番号）・`wait_issue`（長い待ちの知らせの
    #: issue。閉じられるまで持つ）。空なら、まだ 1 度も読んでいない（merge は頼まない）。
    main_ci: dict[str, Any] = field(default_factory=dict)
    #: 失敗・待ちの種類 → 続き始めた時刻（D46 第0.13節の決定 D46-U3・D46-U4）: `launch_git`
    #: （起動の前の git の操作の失敗）・`exec_send`（台帳の PR を送れない）。成功したら外す。
    #: 事前スクリーニングの「止める合図の後も終わらない」の時刻は、カードの `screening` の
    #: `stopping_since`。
    waiting_since: dict[str, str] = field(default_factory=dict)

    @property
    def phase(self) -> GlobalPhase:
        """G1 は全体の停止に数える理由が 1 つでもある状態、G0 は無い状態（D25 §4.3 と、その
        D33 第14節・D45 §22 の注記: 範囲「定型 PR の merge」「段の起動」の理由だけがある間は G0 の
        まま）。"""
        return GlobalPhase.G1 if self.stop_reasons() else GlobalPhase.G0

    def reason_ids(self) -> set[str]:
        return {item.reason for item in self.reasons}

    def stop_reasons(self) -> list[OpenReason]:
        """全体の停止に数える理由: 並びから範囲「定型 PR の merge」（D33 の決定 18）・「段の起動」
        （D45 §22）の理由と、AWS をやめて無くなった理由（`RETIRED_REASONS`）を除いた残り。
        範囲「全体」だけでなく「カードと全体」「PR に合わせる」の全体の側の理由も
        残す。ほかの、理由の表に無い識別子も残す（止める側に倒す）。"""
        return [
            item
            for item in self.reasons
            if item.reason not in RETIRED_REASONS and _scope(item.reason) not in _PARTIAL_SCOPES
        ]

    def stage_launch_reasons(self) -> list[OpenReason]:
        """範囲「段の起動」の理由（いまは `STAGE_FAILED_TWICE` だけ。D45 §22）。"""
        return [item for item in self.reasons if _scope(item.reason) is Scope.STAGE_LAUNCH]

    def merge_hold(self) -> str | None:
        """merge を控えている理由（`MAIN_CI_WAIT`・`MAIN_CI_HALT`）。控えていない・まだ 1 度も
        読んでいないなら `None`（画面・状態のコマンド・週の要約に出す。D33 の決定 23）。"""
        kind = self.main_ci.get("state")
        return None if kind is None or kind == MAIN_CI_PASS else str(kind)

    def find_reason(self, identifier: str) -> OpenReason | None:
        return next((item for item in self.reasons if item.reason == identifier), None)

    def clear_failures(self, kinds: Collection[str] | None = None) -> dict[str, int]:
        """失敗の連続の数を 0 に戻し、戻す前の値を返す（`kinds` が `None` なら全部）。

        `ci` を戻すときは、落ちた発想役のカードの PR の並びも空にする（D32 の仮置き 12 の (ii)。
        0 に戻った後の新しい失敗の数えを、古い PR の後日の merge で誤って消さないため）。成功の
        merge・関所 2 の答え「続ける」・人間のコマンド `reset-streaks` の 3 つが、すべてここを通る。
        """
        if kinds is None:
            previous = dict(self.failure_streaks)
            self.failure_streaks = {}
        else:
            previous = {kind: self.failure_streaks.get(kind, 0) for kind in kinds}
            for kind in kinds:
                self.failure_streaks[kind] = 0
        if kinds is None or FAIL_CI in kinds:
            self.ci_failed_cards_prs = []
        return previous

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> GlobalState:
        values = {item.name: data[item.name] for item in fields(cls) if item.name in data}
        values["reasons"] = [OpenReason.from_json(item) for item in data.get("reasons", [])]
        return cls(**values)


#: 全体の停止に数えない範囲。
_PARTIAL_SCOPES: Final = frozenset({Scope.ROUTINE_MERGE, Scope.STAGE_LAUNCH})


def _scope(identifier: str) -> Scope | None:
    """理由の表の範囲（範囲は表で 1 つに決まるので状態に項目を足さない）。
    表に無い識別子は `None`。"""
    row = REASONS.get(identifier)
    return None if row is None else row.scope


def write_json(path: Path, data: dict[str, Any]) -> None:
    """一時名に書いてから置き換える（停電の途中でも壊れたファイルを残さない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@dataclass(frozen=True, slots=True)
class StateStore:
    """`runs/runner/state/` の読み書き。"""

    root: Path

    @property
    def global_path(self) -> Path:
        return self.root / "global.json"

    def card_path(self, card_id: str) -> Path:
        """カードの状態のファイル。比較の基準の試みの状態（識別子が `baseline_` で始まる。D45
        実装 A-2）は `baselines/cards/` に置く（カードの保存先と研究の画面の読みに混ぜない）。"""
        if card_id.startswith(BASELINE_STATE_PREFIX):
            return self.root / "baselines" / "cards" / f"{card_id}.json"
        return self.root / "cards" / f"{card_id}.json"

    def load_global(self) -> GlobalState | None:
        if not self.global_path.is_file():
            return None
        return GlobalState.from_json(json.loads(self.global_path.read_text(encoding="utf-8")))

    def save_global(self, state: GlobalState) -> None:
        write_json(self.global_path, state.to_json())

    def load_card(self, card_id: str) -> CardState:
        return CardState.from_json(json.loads(self.card_path(card_id).read_text(encoding="utf-8")))

    def save_card(self, card: CardState) -> None:
        write_json(self.card_path(card.card_id), card.to_json())

    def cards(self, state: GlobalState) -> Iterator[CardState]:
        for card_id in state.cards:
            yield self.load_card(card_id)
