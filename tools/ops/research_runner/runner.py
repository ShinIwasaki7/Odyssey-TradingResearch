"""Voyager Research Engine の本体: 「1 歩進める」（D25 §2.4、決定 186）と状態の機械（表 2-1・
表 2-2）。

1 回の `step` で、全体の状態とカードごとの状態を読み、進められる段を順に進め、状態を書いて終わる。
長く待つ処理（探索の run・再現・審査・固定の前の検査・最終検証・エージェント）はすべて別のプロセスに
切り離し、次の呼び出しでその終わりを見る（起動し直したときの照合。D25 §2.4）。

1 歩の並び:

1. `runs/runner/step.lock` を排他的に作る（作れなければ何もせずに終わる）。
2. 状態を読み、起動の時刻が変わっていれば（G2）記録する（照合は各段が毎回行う）。
3. 前提を確かめる（実行の包みが D26 の PR-B の後か・研究ポリシーの現行が第 5 版か）。
   そろっていなければ全体の停止（`TOOL_FAILURE`）にし、新しい起動をしない。
4. 関所 2 の答え（issue の番号のコメント）と自動で解ける理由の検査を当てる。
5. カードごとに今の段を進める（表 2-1）。実行記録の定型 PR（ブランチ `runner/exec`）を進める。
   待ちの枠の定型 PR は、必須の検査がいまの head で merge できると読めた歩で
   Voyager Research Engine が merge を頼み（自動 merge は使わない）、入った後に main の規則の評価の
   記録で迂回でなかったことを確かめる（D33 の決定 1・2・6・11〜13。`_request_merge`・
   `_merge_checks`）。開いたまま merge されない PR は、2 つの時計（終わり 30 分・待ち 90 分）で
   止まりに入れ、issue で問う（D33 の決定 3〜5・9・10。`_watch_merge`・`_merge_stalled`）。
   本体の CI が実行中の間は、その落ちをまだ読まない（D33 第15節。`adapters.checks_from_rollup`）。
   main の全部のテストが落ちている（止まり `MAIN_CI_FAILED`）・結果が古い・無い・読めない間は、
   merge を頼まない（D33 第14節。1 歩の初めに `_watch_main_ci` が読む）。
6. 空き（スロット）を、起動待ち（C3）→ 段の比較（CT。D45 §22）→ 審査の予約 → 最終検証の予約 →
   再現の予約 の順に渡す
   （起動の前の検査。D25 §4.4・§4.5）。再現だけは、元の計算と同じコミットの別の worktree
   （AWS では仕事のコミット）で実行する（D56）。使い終わった worktree は 1 歩ごとに片づける。
7. 取り出し（D25 §3.6）、発想役（§3.7）、週の要約（§7）。取り出しと発想役の起動は、口ごとの
   上限（`configs/runner/intake.yaml`。人間の決定 256、D27 §4.6。`intake`）に従う。
8. 図の書き手（D41 §4.5・§4.8、仮置き 25〜27）: 作成中の図の書き手の終わりは、カードの段より
   先に見る（`_poll_figures`。ほかのエージェントを余計に待たせない）。起動は発想役の後（`_figures`）
   で、エージェントが誰も動いていないときだけ、台本の要るカードを 1 枚選ぶ。図の作成の失敗は
   止まる理由にしない（エージェント入力用ディレクトリの境目の破れだけは今の決まりどおり全体を
   止める）。

全体の停止（G1）の間は、実行中の処理の見張り・PR の状態・答えの読込と自動の検査だけを行い、
新しい起動（run・審査・最終検証・再現・エージェント・取り出し）をしない（表 2-2）。

Voyager Research Engine は台帳に書かない（書くのはコマンドだけ）。成績の数値を issue・PR 本文・
版管理の記録に写さない。規則に無い判断は止まって問う。
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import stat
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, NamedTuple
from zoneinfo import ZoneInfo

import yaml

from tools.cloud.compute_agent.job import (
    DONE_FILE,
    JOB_FILE,
    REFLECT_PLAN_FILE,
    STARTED_FILE,
    BaselineSpec,
    JobSpec,
    VersionDirSpec,
    job_key,
    job_payload,
    listing_digest,
    shared_baseline_prefix,
    validate_spec,
)
from tools.cloud.compute_agent.upload import RUN_MANIFEST
from tools.cloud.spread_transfer import MANIFEST_FILE as SPREAD_MANIFEST_FILE
from tools.cloud.spread_transfer import (
    SPREAD_TABLES_PREFIX,
    SpreadTransferRefused,
    experiment_spread_tables,
    local_table_problem,
    transferable_table_sha256,
)
from tools.ops.baselines import delivery as baseline_delivery
from tools.ops.baselines import prereg as baseline_prereg
from tools.ops.baselines import share as baseline_share
from tools.ops.hypothesis_cards.card import Card, CardFormatError, parse_card
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.generate import (
    PreregChecks,
    Preregistration,
    change_path,
    experiment_path,
    prereg_note,
    prereg_note_path,
    run_record_path,
    select_policy,
)
from tools.ops.hypothesis_cards.queue import (
    ai_capacity,
    available_card_id,
    card_path,
    order_cards,
    outcome_bytes,
    outcome_path,
    queue_from,
    queued_cards,
)
from tools.ops.hypothesis_cards.repo import HYPOTHESES_DIR, LOOPS_DIR, RepoView, ToolFailure
from tools.ops.hypothesis_cards.screening import (
    CARD_PREREG_REJECTED,
    GRID_TRIALS,
    check_change,
    screen_card,
    verify_preregistration,
)
from tools.ops.research_runner import final_copy
from tools.ops.research_runner.baseline_state import (
    BASELINE_DONE,
    BASELINE_MOUTH,
    BASELINE_PREREG_REJECTED,
    FAILURES_BEFORE_ASKING,
    BaselinePhase,
    BaselineRecord,
    BaselineStore,
)
from tools.ops.research_runner.boot import is_new_boot
from tools.ops.research_runner.bundle import FIGURE_ROLE
from tools.ops.research_runner.bundle import REVIEW_LEDGER as REVIEW_LEDGER
from tools.ops.research_runner.bundle import TRIAL_LEDGER as TRIAL_LEDGER
from tools.ops.research_runner.cloud import (
    DONE_STATUS_OK,
    DONE_STATUS_UNKNOWN,
    LAUNCH_RETRY_LIMIT,
    LOST_GRACE,
    UNREACHABLE_LIMIT,
    CloudUnavailable,
    DoneMarks,
    Effect,
    JobEvent,
    JobRecord,
    JobState,
    JobStore,
    LaunchRefused,
    LaunchRequest,
    LedgerSource,
    Machines,
    UnreachableClock,
    find_strays,
    job_id_for,
    marks_of,
    month_of,
    month_spend,
    parse_done,
    plan_launch,
    transition,
    window_cost,
    window_seconds,
)
from tools.ops.research_runner.cloud_tidy import (
    INDEX_DIR,
    StrayLog,
    deletion_order,
    index_dirs,
    is_repro_copy,
    is_trial_units_record,
    listing_line,
    repro_prefix,
    run_prefix,
)
from tools.ops.research_runner.commands import (
    run_stage_command,
    stage_table_command,
    unlisted_command,
)
from tools.ops.research_runner.compute import (
    PLACE_AUTO,
    PLACE_AWS,
    PLACE_MAC,
    AwsSettings,
    PlaceStore,
    compute_from_view,
)
from tools.ops.research_runner.disk import (
    BYTES_PER_TRIAL,
    KEPT_LINK,
    KEPT_NO_RECORD,
    KEPT_REPRO,
    KEPT_UNREADABLE,
    PLACE_REPRO,
    PLACE_RUN,
    REPRO_KEEP,
    ScanStatus,
    file_digest,
    gb,
    has_search_record,
    is_run_id,
    kept_place,
    mark_deleted,
    mark_kept,
    parse_place,
    place_done,
    place_name,
    places_of,
    redo_number,
    remaining_bytes,
    repro_copies,
    scan_place,
    tree_size,
)
from tools.ops.research_runner.events import EventLog
from tools.ops.research_runner.figure_store import (
    DONE,
    GAVE_UP,
    MAX_ATTEMPTS,
    NEEDED,
    RESULT_BOUNDARY,
    RESULT_CHECK_FAILED,
    RESULT_DONE,
    RESULT_LAUNCH_FAILED,
    RESULT_LOST,
    RESULT_QUESTION,
    RESULT_WORKER_FAILED,
    RUNNING,
    FigureRecord,
    FigureStore,
    order_candidates,
    valid_card_id,
)
from tools.ops.research_runner.final_copy import (
    Downloader,
    NotEnoughSpace,
    SealedFailure,
    StoreDownloader,
    WorkcopyOnOtherDisk,
    close_copy,
    diagnosis_of,
    discard_copy,
    open_copy,
    remove_sealed,
    sealed_places,
    session_name,
)
from tools.ops.research_runner.finished import recorded_in, settled, tidy_target
from tools.ops.research_runner.github_rows import comments_after
from tools.ops.research_runner.ideas import (
    DISCARD_CHECK_FAILED,
    UNWRITABLE_DIR,
    SiblingPlan,
    UnwritableRecord,
    ai_kind_cards,
    idea_id_of,
    ideas_of,
    kind_counts,
    kinds_for_launch,
    parse_unwritable,
    plan_siblings,
    read_unwritable_records,
    with_idea_id,
    write_unwritable_record,
)
from tools.ops.research_runner.intake import full_mouths, mouth_limits, mouth_of_card
from tools.ops.research_runner.ledger_rows import (
    finished_verdict,
    has_candidate_row,
    has_consumption_row,
    review_result,
    review_row_count,
    screening_experiments,
    stage_experiments,
    start_row_count,
)
from tools.ops.research_runner.main_ci import (
    LONG_WAIT,
    MainCi,
    Reading,
    is_stale,
    read_runs,
    record_of,
)
from tools.ops.research_runner.pending import pending_problems
from tools.ops.research_runner.placement import (
    REASON_AWS_LANE_BUSY,
    REASON_FIXED,
    REASON_MAC_FULL,
    REASON_MAC_LANE_BUSY,
    REASON_UNREACHABLE,
    PlacementInputs,
    decide_place,
)
from tools.ops.research_runner.ports import (
    BundleOutOfScope,
    ChangeOutput,
    Checks,
    Clock,
    CommandNotAllowed,
    CommitMissing,
    Evaluation,
    FigureOutput,
    GateCheck,
    GateInputs,
    Git,
    GitHub,
    IdeatorOutput,
    IssueGone,
    PrepareFailed,
    Processes,
    PrState,
    PullStatus,
    ReportOutput,
    RequiredCheck,
    RunIdsUnreadable,
    System,
    VerdictOutput,
    WorkerPoll,
    WorkerRequest,
    Workers,
    WorkerStatus,
    WorkerUnavailable,
    Wrapper,
)
from tools.ops.research_runner.reasons import (
    BOUNDARY_QUESTION,
    HELD_OUTPUT,
    HELD_OUTPUT_QUESTION,
    REPRO_CONFLICT,
    REPRO_ENV,
    REPRO_REDO,
    REPRO_STOPS,
    STALL_CLOSE_CARDS,
    STALL_END_CARD,
    STALL_REDO_DONE,
    STALL_TWO,
    Action,
    Scope,
    options_for,
    reason,
    stall_variant,
)
from tools.ops.research_runner.reflect import (
    NEVER_REFLECTED,
    PlanProgress,
    VersionDirConflict,
    agent_plan,
    plan_progress,
    reflect_files,
)
from tools.ops.research_runner.repro import (
    MANIFEST_FILE,
    OLD_MISMATCH_DETAIL,
    OUTCOME_FILE,
    REPRO_JOB_FLOOR,
    SEARCH_DIR,
    WORKTREE_PREFIX,
    EndKind,
    Origin,
    ReproEnd,
    classify_end,
    job_out,
    latest_out,
    next_out,
    parse_verdict,
    read_origin,
    snapshot_missing,
    spread_table_missing,
    swap_table_missing,
)
from tools.ops.research_runner.resources import (
    DISK_FLOOR_BYTES,
    MAX_SLOTS,
    PARALLEL,
    SERIAL,
    estimate_seconds,
    plan_slots,
    screening_estimate_seconds,
    stage_estimate_seconds,
)
from tools.ops.research_runner.runs import MODE_ARGUMENT, move_attempt, read_file, read_run
from tools.ops.research_runner.screening import (
    ARTIFACT_JSON,
    ARTIFACT_MD,
    ATTEMPTS_DIR,
    LAUNCH_RECORD,
    SCREENING_CONFIG_PATH,
    SCREENING_DIR,
    ScreeningOutcome,
    complete_launch_record,
    config_record,
    create_launch_record,
    launch_record_id,
    prereg_copy,
    read_launch_pid,
    read_measure,
    read_outcome,
    settings_at,
)
from tools.ops.research_runner.stage_runs import (
    LEDGER_SWITCHES,
    LOCKED,
    NOT_BUILDABLE,
    RESULT,
    STAGE_SETTINGS_PATH,
    STAGE_WORKTREE_PREFIX,
    TABLE_DROPPED,
    TABLE_REPORT,
    TABLE_WAITING,
    TABLE_WRITTEN,
    UNAVAILABLE,
    CardStages,
    LaunchStreak,
    ListedStage,
    StageEntry,
    StageStore,
    clean_work_folders,
    declared_reason,
    executed_variants,
    has_finished_stage,
    launch_enabled,
    ledger_version,
    listed_stages,
    read_output,
    result_file,
    stage_rows,
    takes_ledger_root,
)
from tools.ops.research_runner.state import (
    BASELINE_STATE_PREFIX,
    FAIL_CI,
    FAIL_LEDGER,
    FAIL_PREREG,
    FAIL_RUN,
    MAIN_CI_HALT,
    MAIN_CI_PASS,
    MAIN_CI_WAIT,
    CardPhase,
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
    parse_time,
    write_json,
)
from tools.ops.research_runner.storage import (
    STORAGE_PATH,
    load_usage,
    measure,
    save_usage,
    storage_limits,
)
from tools.ops.research_runner.store import (
    LocalStore,
    ObjectInfo,
    ObjectStore,
    StoreUnavailable,
    VersionDir,
    VersionStores,
    version_prefix,
)
from tools.ops.research_runner.texts import (
    CLOCK_END,
    CLOCK_WAIT,
    EXEC_SEND_NOTICE_INTRO,
    EXEC_SEND_NOTICE_TITLE,
    LAUNCH_GIT_NOTICE_INTRO,
    LAUNCH_GIT_NOTICE_TITLE,
    MAIN_CI_FAILED_TITLE,
    MAIN_CI_WAIT_TITLE,
    MIRROR_TITLE,
    NOTICE_LABEL,
    NOTICE_TITLE,
    PLACE_NOTICE_INTRO,
    PLACE_NOTICE_TITLE,
    PR_KIND_NAMES,
    REPRO_NOTICE_COMMAND,
    REPRO_NOTICE_ENVIRONMENT,
    REPRO_NOTICE_INTRO,
    REPRO_NOTICE_MISMATCH,
    REPRO_NOTICE_NOT_LAUNCHED,
    REPRO_NOTICE_TITLE,
    REPRO_NOTICE_VANISHED,
    SCREENING_CONFIG_NOTICE_INTRO,
    SCREENING_CONFIG_NOTICE_TITLE,
    SCREENING_NOTICE_INTRO,
    SCREENING_NOTICE_TITLE,
    SCREENING_STUCK_NOTICE_INTRO,
    SCREENING_STUCK_NOTICE_TITLE,
    STAGE_NOTICE_INTRO,
    STAGE_NOTICE_TITLE,
    STOP_LABEL,
    STORAGE_CONFIG_NOTICE_INTRO,
    STORAGE_CONFIG_NOTICE_TITLE,
    STORAGE_NOTICE_INTRO,
    STORAGE_NOTICE_TITLE,
    STRAY_TITLE,
    WEEKLY_LABEL,
    WEEKLY_TITLE,
    PullText,
    WeeklyCounts,
    baseline_failure_text,
    baseline_prereg_pull,
    baseline_question_body,
    baseline_question_title,
    card_reason_lines,
    cards_pull,
    conversion_question,
    exec_pull,
    final_pull,
    fix_pull,
    main_ci_failed_again,
    main_ci_failed_body,
    main_ci_passed_but_stale,
    main_ci_resumed,
    main_ci_wait_body,
    main_ci_wait_failed,
    mirror_body,
    mirror_line,
    missing_component_lines,
    notice_body,
    notice_line,
    parse_answer,
    place_label,
    place_notice_line,
    prereg_pull,
    question_body,
    question_title,
    report_pull,
    repro_notice_line,
    repro_redo_added,
    repro_redo_refused,
    repro_take_added,
    repro_take_refused,
    screening_notice_line,
    since_line,
    stage_notice_line,
    stall_lines,
    stall_question,
    storage_notice_line,
    storage_timeout_line,
    stray_body,
    stray_line,
    weekly_body,
)
from tools.ops.research_runner.workcopy import (
    EXPERIMENTS_PREFIX,
    BindingConflict,
    MirrorCard,
    MirrorReport,
    binding_tree,
    compare_results,
    deletable_dirs,
    fetch_version_dir,
    forget_results,
    is_binding_record,
    mirror_mac_results,
    own_copies,
    result_manifest,
    sync_tree,
)

# バイト列のハッシュの補助は `tools/ops/runner_ci/model.py` の `sha256_hex` に寄せた
# （D35 の PR 3-4）。元の名前を別名で残す。
from tools.ops.runner_ci.model import GitError
from tools.ops.runner_ci.model import sha256_hex as _sha

__all__ = ["CloudPorts", "Paths", "Ports", "Runner", "StepOutcome"]

# 試行の台帳と審査の台帳のパス `TRIAL_LEDGER`・`REVIEW_LEDGER` は `bundle` の定義を import する
# （D35 の PR 3-1。`as` の同名は、このモジュールの名前として参照できることの印）。
FINAL_LEDGER: Final = "research/final_validations.jsonl"
LEDGER_LOCKS: Final = (
    "research/trial_ledger.lock",
    "research/adoption_reviews.lock",
)
CANDIDATE_FIXES: Final = "research/candidate_fixes/"
#: 2 本目の起動の前の差分に許す保存先（D25 §4.4 の 4）。
PREREG_PLACES: Final = ("configs/strategies/", "configs/experiments/", "research/")
#: 研究ポリシーの現行がこの版より前なら取り出しを始めない（仮置き 10）。
POLICY_FLOOR: Final = 5
#: 起動した直後の包み・小さな包みが PID を書くまでの猶予（本 PR の仮置き）。
LAUNCH_GRACE: Final = timedelta(minutes=10)
#: 再現の起動の印に付ける欄: 実行中に「このカードを終える」が止めた（終わりとして拾わない）。
_STOPPED_BY_ANSWER: Final = "stopped_by_answer"
#: ロックの拒否の後に待つ時間（単位 1 つ分。仮置き 36）。
LOCKED_WAIT: Final = timedelta(minutes=15)
#: メインの worktree の食い違いを待つ長さ（仮置き 32）。
MAIN_WAIT: Final = timedelta(days=1)
#: 固定の延期の後にやり直す間隔（本 PR の仮置き。D15-15 (a) の「次の定期取得の承認の後」の代わり）。
FIX_DEFER: Final = timedelta(days=1)
FOUR_WEEKS: Final = timedelta(days=28)
#: merge の後、規則の評価の記録を探し続ける長さ（D33 の仮置き 6・決定 11）。
MERGE_CHECK_WAIT: Final = timedelta(hours=1)
#: 終わりの時計の上限: 必須の検査が終わって落ちでないと初めて読んでから（D33 の決定 3「30 分
#: （推奨）」、仮置き 4）。
STALL_END_AFTER: Final = timedelta(minutes=30)
#: 待ちの時計の上限: 必須の検査に待ち・実行中があると初めて読んでから（D33 の決定 10「90 分で
#: 同じ止まりに入れる（推奨）」、仮置き 14）。
STALL_WAIT_AFTER: Final = timedelta(minutes=90)
#: 続いている失敗・待ちを、答えの要らない知らせにするまでの長さ（起動の前の git の失敗・終わらない
#: 事前スクリーニング・台帳の PR を送れない待ち。D46 第0.13節の決定 D46-U3〜D46-U5）。
WAIT_NOTICE_AFTER: Final = timedelta(hours=2)
#: `GlobalState.waiting_since` の鍵（知らせの記録の名前も同じ）。
_LAUNCH_GIT: Final = "launch_git"
_EXEC_SEND: Final = "exec_send"
#: 研究が使うディスクの量の知らせの記録の名前（D70 §3.3）。
_STORAGE_NOTICE: Final = "storage"
#: 目安の設定の形が違う知らせの記録の名前（D70 の仮決定 26）。
_STORAGE_CONFIG_NOTICE: Final = "storage_config"
#: カードの段の外の PR（実行記録・発想役のカード）で、検査の再実行がツールの失敗で続いたとき、
#: 「1 回やった」とみなすまでの歩の数（後片付けの PR の仮置き。カードの段の T4 と同じ「1 回やり
#: 直して、2 回目で諦める」）。
RERUN_TOOL_TRIES: Final = 2
#: Voyager Research Engine が merge を頼む PR のブランチの頭（定型 PR。ADR-0043・方針文書 §2。
#: D33 §3.2 の 2）。
RUNNER_BRANCH: Final = "runner/"
#: Voyager Research Engine が merge を頼むカードの待ちの枠の種類（`card.pr` の `kind`。
#: D33 §3.2 の 1）。
_MERGE_KINDS: Final = frozenset({"prereg", "report", "done", "final"})
#: 分析役の止まりで受け取った足りない部品の文の記録（カードの `checks` の鍵。問い直しで同じ行を
#: 出すため。D49 実装 PR 2 の選択 3）。古い状態に無くても読める（無ければ文の行を出さない）。
_MISSING_COMPONENT_CHECK: Final = "missing_component"
#: 退けた変更の提案と止まった理由の識別子の記録（カードの `checks` の鍵。`change` は base64。T40 の
#: 分析役に渡す。D25 §4.7）。古い状態に無くても読める（無ければ渡さない）。
_REJECTED_CHANGE_CHECK: Final = "rejected_change"
JST: Final = ZoneInfo("Asia/Tokyo")
RUNNER_BY: Final = "research_runner"
#: 最終検証の終了コード（D09 §9.10.6）: 状態 A（消費の行が無い）、B（ロックが残る）、C（消費の後）。
FINAL_STATE_A: Final = frozenset({2, 7, 8})
_MAX_RSS: Final = re.compile(r"([0-9]+)\s+maximum resident set size")
_TERMINAL: Final = frozenset({CardPhase.C14.name})
#: 理由が足されても段を変えない（プロセスの実行が続く）状態: run の実行中・一時停止。
#: 事前スクリーニング中（CS2）は、事前スクリーニングのプロセスが実行中の間だけ
#: （`Runner._keeps_phase`。D46 §8.3: C13 に入ったカードの事前スクリーニングのプロセスは
#: 実行中でない）。
_RUNNING_PHASES: Final = frozenset({CardPhase.C4, CardPhase.C5, CardPhase.C13})
#: 段の比較の処理の名前（カードの `procs` の鍵。D45 §22）: 段 1 つ・表・レポートの作り直し。
_STAGE: Final = "stage"
_STAGE_TABLE: Final = "stage_table"
_STAGE_REPORT: Final = "stage_report"
_STAGE_PROCS: Final = (_STAGE, _STAGE_TABLE, _STAGE_REPORT)
#: 「止めて <カード>」を受け付けない理由の文に出す、段の比較の処理の言葉。
_STAGE_WORDS: Final = {
    _STAGE: "段",
    _STAGE_TABLE: "表の作成",
    _STAGE_REPORT: "レポートの作り直し",
}
#: 段 1 つの見込みのディスクの量（試行いくつ分か）。D45 §8.2 の見込み（約 5〜11 GB）の大きい側。
_STAGE_DISK_TRIALS: Final = 3
#: 表とレポートの作り直しの時間の上限（秒）。
_STAGE_TABLE_LIMIT_SECONDS: Final = 2 * 3600
#: 取り出しの数え・振り分けの入口に数える段（起動の前。事前スクリーニングの 2 つを含む。D46 §8.2）。
_ENTRANCE_PHASES: Final = frozenset(
    {CardPhase.C1, CardPhase.C2, CardPhase.CS1, CardPhase.CS2, CardPhase.C3}
)
#: カードのエージェントの役と、その終わりを見る段（`_worker` を呼ぶ段。D25 §5.1 の表）。
_WORKER_PHASES: Final = {
    "analyst_change": CardPhase.C7,
    "analyst_report": CardPhase.C8,
    "verifier": CardPhase.C9,
}
#: 自動の削除の保存先に使う実験名（D07 §19.1 の実験の名前の字種。D25 の仮置き 4）。
_EXPERIMENT_NAME: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
#: 報告の書き直し（`REWRITE_REPORT`）でも消さない記録（片づけ済みの保存先。D32 の仮置き 20）。
_DISK_RECORDS: Final = ("deleted_places", "kept_places", "deleted_versions")
#: 消すと作り直せなくなるもの（D32 §3.1 の表の列の名前。候補の一覧の短い区分）。
_REBUILD_RUN: Final = "レポートの作り直し・審査のやり直し・トレードの図示（再実行が要る）"
_REBUILD_REPRO: Final = "実行し直した run の詳細（照合の報告は残る。元の run の詳細の写し）"
#: 比較の基準の試み（D45 実装 A-2）で、カードと同じ止まり（問いの issue と人間の答え）を残す理由:
#: 台帳と結果の保存先の食い違い（ほかのカードの実行記録と起動にも関わるので、黙って捨てない）。
#: ほかの理由は、試みの失敗・中断として数える（表 2-B の F3。仮置き A2-Q4）。
_BASELINE_CARD_STOPS: Final = frozenset(
    {"LEDGER_CHECK_FAILED", "VERSION_DIR_CONFLICT", "RUN_ARTIFACT_CONFLICT"}
)
#: Mac のカードに AWS で実行した基準の実験の写しを渡す試みの回数（最初の 1 回を含む。D45 第18節の
#: 仮置き A3a-20 の残り = B・仮置き A3a-21）。写しの大きさを数えられない・取ってこられないときは、
#: その 1 歩では起動せず次の 1 歩で取り直し、この回数目も失敗したら理由のファイルだけの写しの
#: ルートディレクトリを渡して起動する。人間は確認のページで「例 3 歩」を見て選んだ。
#: Voyager Research Engine の 1 歩の間隔の既定は 300 秒（`cli.py` の `plist_text`）なので、
#: およそ 10〜15 分で短い接続の切れを越えられる。
BASELINE_COPY_TRIES: Final = 3
#: 写しの試みの回数を数えるカードの `checks` の項目（`{"version": 版, "count": 失敗の回数}`）。
_BASELINE_COPY_TRIES_CHECK: Final = "baseline_copy_tries"


#: 換算が原因で失敗した期間を調べる版（カードの `checks` の鍵。実行記録が main に入った時に書き、
#: 調べ終えたら消す。D25 §4.6 の `CONVERSION_STALE`）。
_CONVERSION_CHECK: Final = "conversion_check"
#: 口座の通貨（実験設定のひな形の `currency`）。
_ACCOUNT_CURRENCY: Final = "JPY"
#: 換算のほかの原因の、理由の種類（`odyssey_fx.evaluation.adapters.fs_store.OTHER_REASON_KIND` と
#: 同じ値。テストが同じ値を確かめる）。
_OTHER_REASON_KIND: Final = "OTHER"
#: 理由の種類の書かれていない記録票（種類を書く前のプログラムで実行した run）。
_NO_REASON_KIND: Final = "記録なし"
#: カードの run の出来事の種類（基準の試みは `baseline_` を付けた種類。D45 §15.2 の A2-Q9）。
_RUN_EVENTS: Final = frozenset({"run_done", "run_failed", "run_paused"})


def _is_baseline(card: CardState) -> bool:
    """比較の基準の試みの状態か（口が `baseline`。D45 実装 A-2）。"""
    return card.mouth == BASELINE_MOUTH


@dataclass(frozen=True, slots=True)
class Paths:
    """Voyager Research Engine の保存先。`repo` は人間のメインの worktree（`--out` の基点と
    `runs/`）。"""

    repo: Path
    exec_worktree: Path
    snapshots: Path
    #: 封印の閲覧の判定待ちの記録（最終検証の起動の直前に確かめる。`pending`）。渡し忘れ（`None`）は
    #: 「確かめられない」として止める。
    pending_file: Path | None = None

    @property
    def runner_dir(self) -> Path:
        return self.repo / "runs" / "runner"

    @property
    def state_dir(self) -> Path:
        return self.runner_dir / "state"

    @property
    def lock_path(self) -> Path:
        return self.runner_dir / "step.lock"

    @property
    def events_path(self) -> Path:
        return self.runner_dir / "log" / "events.jsonl"

    @property
    def asking_path(self) -> Path:
        """issue を作る直前に題を書き残す記録（作った後、状態を保存する前に止まった issue を
        次の 1 歩が見つけて閉じる）。"""
        return self.state_dir / "asking.json"

    @property
    def notices_dir(self) -> Path:
        """答えを求めない知らせの issue の記録（知らせの種類ごとに 1 つ。`_notice_once`）。"""
        return self.state_dir / "notices"

    @property
    def step_failing_path(self) -> Path:
        """想定した失敗で 1 歩が終わり続けた始まりの時刻の記録（`step_failure`）。"""
        return self.state_dir / "step_failing.json"

    @property
    def deleted_dir(self) -> Path:
        return self.runner_dir / "deleted"

    @property
    def storage_usage_path(self) -> Path:
        """研究が使うディスクの量の、最後に測った値（1 日 1 回。D70 §3.3。`storage`）。"""
        return self.state_dir / "storage_usage.json"

    @property
    def figures_dir(self) -> Path:
        """図の台本と図の作成の記録（D41 仮置き 10・27）。"""
        return self.runner_dir / "figures"

    def proc_dir(self, card: str, name: str, attempt: int) -> Path:
        return self.state_dir / "procs" / card / name / str(attempt)

    def screening_dir(self, card: str) -> Path:
        """Voyager Research Engine の保存先の事前スクリーニングの保存先（D46 実装 PR 4 の保存先）。

        版のディレクトリが手元に無いカード（AWS のカード。版のディレクトリの正本は研究の保存先
        （S3））の試みごとの保存先 `attempts/<試みの番号>/` だけが、ここを使う（事前スクリーニングの
        プロセスは Mac で実行される。正常に終わった試みの成果物は研究の保存先の版の保存先へ。決定
        D46-M1 = A）。手元に同じ名前の版のディレクトリを作ると、束縛の記録の読み方
        （`workcopy.binding_tree`）が手元の側を見て S3 の束縛の記録を落とすため。Mac のカードは
        版の保存先（`version_screening_dir`）。"""
        return self.runner_dir / "screening" / card

    def version_screening_dir(self, experiment: str) -> Path:
        """版の保存先の事前スクリーニングの保存先 `runs/experiments/<実験>/v1/screening/`
        （決定 D46-P17・D46-L2。事前スクリーニングは版 1 だけ。決定 D46-P10）。"""
        return self.version_dir(experiment, 1) / SCREENING_DIR

    def version_dir(self, experiment: str, version: int) -> Path:
        return self.repo / "runs" / "experiments" / experiment / f"v{version}"

    @property
    def cloud_dir(self) -> Path:
        """外の保存先の記録（反映の計画・束縛の記録の写しの記録）。カードの状態のファイルとは
        別の保存先（D37 仮置き 62）。"""
        return self.state_dir / "cloud"

    def repro_out(self, experiment: str, version: int) -> Path:
        """再現の出力の基点（自動の削除の対象。`runs/runner/` の外。本 PR の仮置き）。"""
        return self.repo / "runs" / "reproductions" / experiment / f"v{version}"

    def repro_worktree(self, card_id: str) -> Path:
        """再現だけの worktree（元の計算と同じコミット。実行用の worktree と並ぶ場所。
        D56 §4.2）。"""
        return self.exec_worktree.parent / f"{WORKTREE_PREFIX}{card_id}"

    def stage_worktree(self, card_id: str) -> Path:
        """段だけの worktree（最初の版と同じコミット。D45 §22 の 12）。"""
        return self.exec_worktree.parent / f"{STAGE_WORKTREE_PREFIX}{card_id}"


@dataclass(frozen=True, slots=True)
class CloudPorts:
    """AWS のカードの口（D37 §5.1・§5.8。実装 PR 6）。研究の保存先は `Ports.stores.remote`。"""

    settings: AwsSettings
    machines: Machines
    #: 最終検証の作業用の写し（D37 §5.3.4、実装 PR 8）。研究の保存先から候補の run の詳細を取って
    #: くる口（`None` なら保存先の口 `Ports.stores.remote` で読む）と、最終検証の読み手の役割の
    #: 一時の名乗りで封印のデータを取ってくる口を作る関数（名乗りの名前 → 口。`None` なら AWS の
    #: カードの最終検証はツールの失敗）。
    research_reader: Downloader | None = None
    final_reader: Callable[[str], Downloader] | None = None


@dataclass(frozen=True, slots=True)
class Ports:
    clock: Clock
    git: Git
    github: GitHub
    procs: Processes
    system: System
    wrapper: Wrapper
    evaluation: Evaluation
    workers: Workers
    gate: GateCheck
    #: `odyssey-fx` を実行するコマンドの頭（既定 `uv run --frozen odyssey-fx`）。
    odyssey: tuple[str, ...] = ("uv", "run", "--frozen", "odyssey-fx")
    #: 版のディレクトリの保存先の選び方（保存先の口。D37 §5.3、実装 PR 5）。`None` は手元の
    #: ディレクトリだけ（リポジトリのルートディレクトリ。いまと同じ）。
    stores: VersionStores | None = None
    #: AWS の計算機の口（`configs/runner/compute.yaml` に研究の保存先があるときだけ。D37 §5.1）。
    #: `None` なら AWS のカードは実行できない（いまの動き: すべて Mac）。
    cloud: CloudPorts | None = None
    #: 試行台帳の保存先（S3）の正本を読む口（台帳の宣言が S3 のときだけ。D37 §5.4.3）。
    ledger: LedgerSource | None = None


@dataclass(frozen=True, slots=True)
class StepOutcome:
    ran: bool
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _BaselineCopy:
    """Mac のカードに渡す AWS の基準の実験の使い捨ての写しの計画（取ってくる前に研究の保存先の
    一覧から数えた大きさ（バイト）と経路の区間の run の識別子。D45 第18節の仮置き A3a-10）。"""

    experiment: str
    runs: tuple[str, ...]
    size: int


@dataclass(frozen=True, slots=True)
class _BaselineCopyFailed:
    """渡すはずの基準の実験は分かっているが、写しの大きさを研究の保存先の一覧で数えられなかった
    （D45 第18節の仮置き A3a-20 = B とその残り = B。起動の段で取り直すか、理由のファイルだけの
    写しのルートディレクトリを渡す）。"""

    experiment: str
    detail: str


class _LaunchGitFailed(ToolFailure):
    """起動の前の git の操作が失敗した（決定 D46-U3。ほかのツールの失敗と分けて、続いた時間を
    数える）。"""


class _AnswerUnsettled(Exception):
    """人間の答えを当て終えられなかった（GitHub に書けない）。状態は変えていないので、次の 1 歩で
    同じ答えを当て直す（`_answers`）。"""


def _phase(card: CardState) -> CardPhase:
    return CardPhase[card.phase]


def _release_phase(card: CardState) -> CardPhase:
    """止まり（C13）の理由がすべて外れたときに入る段。"""
    return CardPhase[card.resume_to or card.return_phase or CardPhase.C14.name]


def _finished(card: CardState) -> bool:
    """再現の終わりを「終わったカード」の列で読むカードか（D56 §5.7）: 終わり（C14）と、止まりが
    外れたら終わりに戻る停止中（C13）。"""
    phase = _phase(card)
    return (_release_phase(card) if phase is CardPhase.C13 else phase) is CardPhase.C14


#: 終わり方の記録（`done/<カード>.outcome.yaml`）に書いた終わりの時刻の鍵（カードの `checks`）。
#: 終わりの PR を閉じて作り直すとき、同じ時刻を書くために覚える。
_ENDED_AT: Final = "ended_at"


@dataclass
class _Context:
    state: GlobalState
    cards: dict[str, CardState]
    now: datetime
    origin: str
    notes: list[str] = field(default_factory=list)
    view_cache: dict[str, RepoView] = field(default_factory=dict)
    #: 版のディレクトリ → run の識別子（読めなければ `None`）。1 歩の中で 1 回だけ読む
    #: （D32 §3.11）。
    run_index: dict[tuple[str, int], tuple[str, ...] | None] | None = None
    version_dirs: dict[tuple[str, int], Path] = field(default_factory=dict)
    #: main の `done/` のファイルの一覧（コミット → パス。読めなければ `None`）。1 歩の中で、同じ
    #: コミットは 1 回だけ読む（一巡の記録が main に入ったかの確かめ。D70 §3.1）。
    done_files: dict[str, frozenset[str] | None] = field(default_factory=dict)
    #: この 1 歩で merge を頼んだ PR（PR ごとに 1 歩に 1 回。D33 の仮置き 5）。
    merge_asked: set[int] = field(default_factory=set)
    #: この 1 歩で出来事の歴史（閉じられたことがあるか）を読めなかった PR（頼めない。止まりの
    #: 時計は進める。後片付けの PR。D33 §3.9 の v1.0 の注記）。
    history_unread: set[int] = field(default_factory=set)
    #: この 1 歩で S3・EC2 に届かなかった AWS のカード（6 時間の時計を消さない。D37 §5.3.5）。
    cloud_failed: set[str] = field(default_factory=set)
    #: この 1 歩で S3・EC2 に届いた（読み書き・起こす・状態を読むのどれかが成功した）。
    cloud_ok: bool = False
    #: この 1 歩で研究の保存先の手入れ（`_store_upkeep`）が届いた。`place: auto` の取り出しの
    #: 「届くか」の印（D40 §3.1.2 の g・H5 (a)）。`cloud_ok` はほかの段でも立つので使わない。
    store_ok: bool = False
    #: 研究の保存先（S3）の版のディレクトリ → run の識別子（読めなければ `None`）。1 歩の中で 1 回
    #: だけ作る。作れなかった（S3 に届かない）なら `s3_index_failed`（D37 の実装 PR 7）。
    s3_run_index: dict[tuple[str, int], tuple[str, ...] | None] | None = None
    s3_index_failed: bool = False
    #: この 1 歩で「封印の写しを消せない」を数えたカード（1 歩で 2 回数えない。D37 第0.1節
    #: 31 の E）。
    sealed_left: set[str] = field(default_factory=set)
    #: この 1 歩で場所の記録を読めなかったカード（知らせの行は 1 歩に 1 回。D40 §8.7 の D2 a）。
    place_unread: set[str] = field(default_factory=set)
    #: 比較の基準の記録（基準の実験の識別子 → 記録。D45 §5.2 の表 2-B、実装 A-2）。B1 の記録の
    #: 試みの状態（口 `baseline` の `CardState`）は `cards` に入れ、カードと同じ段の道を通す。
    baselines: dict[str, BaselineRecord] = field(default_factory=dict)


class Runner:
    """「1 歩進める」の本体。"""

    def __init__(self, paths: Paths, ports: Ports) -> None:
        self.paths = paths
        self.ports = ports
        self.store = StateStore(paths.state_dir)
        self.events = EventLog(paths.events_path)
        #: 版のディレクトリの保存先（D37 §5.3.1）。研究の保存先（S3）が無ければすべて手元。
        self.stores = ports.stores or VersionStores(local=LocalStore(paths.repo))
        #: カードの実行の場所の固定（D37 §5.7、仮置き 34・62）と外の仕事の記録（§5.8）。
        self.places = PlaceStore(paths.cloud_dir)
        self.jobs = JobStore(paths.cloud_dir)
        self.unreachable = UnreachableClock(paths.cloud_dir)
        #: 図の作成の記録と台本の保存先（D41 仮置き 10・27）。
        self.figures = FigureStore(paths.figures_dir)
        #: 比較の基準の記録（D45 §5.2 の表 2-B、実装 A-2）。
        self.baselines = BaselineStore(paths.state_dir / "baselines")
        #: 段の比較の、段ごとの状態と失敗の数え（D45 §22）。
        self.stage_store = StageStore(paths.state_dir / "stages")
        #: 研究ポリシーの現行の版の下限（仮置き 10。テストだけが変える）。
        self.policy_floor = POLICY_FLOOR

    # --- 1 歩 -----------------------------------------------------------------------

    def step(self) -> StepOutcome:
        from tools.ops.research_runner.lock import StepLock

        lock = StepLock(self.paths.lock_path, self.ports.clock.now, self.ports.procs.alive)
        if not lock.acquire():
            return StepOutcome(False, ("別の「1 歩」が実行中",))
        try:
            return self._step()
        finally:
            lock.release()

    def _step(self) -> StepOutcome:
        ports = self.ports
        now = ports.clock.now()
        state = self.store.load_global() or GlobalState()
        boot = ports.system.boot_id()
        # 起動の時刻の秒だけを比べ、差が 120 秒以内なら同じ起動（D25 §2.4 の【2026-12-02 注記】）。
        # 同じ起動でも今回の値で上書きし、小さなずれを積み重ねない。今回の値が空（コマンドの
        # 失敗）なら前回の値を残す。
        restarted = is_new_boot(state.boot_id, boot)
        if boot:
            state.boot_id = boot
        early = self._remove_sealed_offline(state, now)
        ports.git.fetch()
        ports.git.ensure_exec_worktree()
        ctx = _Context(
            state=state,
            cards={card_id: self.store.load_card(card_id) for card_id in state.cards},
            now=now,
            origin=ports.git.origin_main(),
        )
        ctx.notes.extend(early)
        self._load_baselines(ctx)
        if restarted:
            ctx.notes.append("起動し直した（G2 → 各カードに e17 を当てる）")
        self._close_orphan_issues(ctx)
        self._watch_main_ci(ctx)
        self._preconditions(ctx)
        self._pause_request(ctx)
        self._mark_repro_conflicts(ctx)
        self._mark_repro_redo(ctx)
        self._answers(ctx)
        self._auto_checks(ctx)
        self._sweep_workers(ctx)
        try:
            self._poll_figures(ctx)
        except ToolFailure as exc:
            ctx.notes.append(f"図の書き手の様子を読めない（次の 1 歩でやり直す）: {exc}")
        self._sweep_final_copies(ctx)
        for card in self._active(ctx):
            self._advance(ctx, card)
        self._poll_finished_repro(ctx)
        for stage in (
            self._watch_ledger_lock,
            self._store_upkeep,
            self._ledger_mirror,
            self._exec_flow,
            self._cards_pr,
            self._merge_checks,
            self._sweep_repro_worktrees,
            self._tidy,
            self._stage_upkeep,
            self._schedule,
            self._cloud_strays,
            self._baseline_upkeep,
            self._baseline_share,
            self._intake,
            self._ideator,
            self._figures,
            self._weekly,
            self._storage_notices,
        ):
            try:
                stage(ctx)
            except ToolFailure as exc:
                ctx.notes.append(f"ツールの失敗（次の 1 歩でやり直す）: {exc}")
            finally:
                for card in ctx.cards.values():
                    self.store.save_card(card)
                self._save_baselines(ctx)
                self.store.save_global(ctx.state)
        self._place_notices(ctx)
        self._settle_unreachable(ctx)
        state.last_step_at = format_time(now)
        self._prune_closed_seen(ctx)
        for card in ctx.cards.values():
            self.store.save_card(card)
        self._save_baselines(ctx)
        self.store.save_global(state)
        # 作った issue の番号はすべて状態に入った: 記録を消す。
        self.paths.asking_path.unlink(missing_ok=True)
        return StepOutcome(True, tuple(ctx.notes))

    def _tracked_issues(self, ctx: _Context) -> set[int]:
        found = {item.issue for item in ctx.state.reasons if item.issue is not None}
        for card in ctx.cards.values():
            found |= {item.issue for item in card.reasons if item.issue is not None}
        found |= {record.issue for record in ctx.baselines.values() if record.issue is not None}
        if ctx.state.weekly_issue is not None:
            found.add(ctx.state.weekly_issue)
        if ctx.state.notice_issue is not None:
            found.add(ctx.state.notice_issue)
        waiting = ctx.state.main_ci.get("wait_issue")
        if waiting is not None:
            found.add(int(waiting))
        stray = StrayLog(self.paths.cloud_dir).issue
        if stray is not None:
            found.add(stray)
        mirror = self._mirror_notices()[0]
        if mirror is not None:
            found.add(mirror)
        for path in sorted(self.paths.notices_dir.glob("*.json")):
            issue = self._notice_record(path)[0]
            if issue is not None:
                found.add(issue)
        return found

    def _close_orphan_issues(self, ctx: _Context) -> None:
        """前の 1 歩が issue を作った後、番号を状態に保存する前に止まった: 状態に無いその issue
        を閉じる（同じ止まりは、その段がもう一度当たって新しい issue で問う。問いを二重に
        残さない）。"""
        path = self.paths.asking_path
        if not path.is_file():
            return
        try:
            titles = [str(title) for title in json.loads(path.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError):
            titles = []
        tracked = self._tracked_issues(ctx)
        for title in dict.fromkeys(titles):
            for number in self.ports.github.open_issues(title):
                if number not in tracked:
                    self.ports.github.close_issue(number)
                    ctx.notes.append(f"状態に無い issue #{number} を閉じた（作った後に止まった）")
        path.unlink(missing_ok=True)

    def _create_issue(self, *, title: str, body: str, label: str) -> int:
        """issue を作る。作る前に題を記録に書き足す（`_close_orphan_issues`）。"""
        path = self.paths.asking_path
        try:
            titles = list(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else []
        except (OSError, ValueError, TypeError):
            titles = []
        titles.append(title)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(titles, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return self.ports.github.create_issue(title=title, body=body, label=label)

    @staticmethod
    def _notice_record(path: Path) -> tuple[int | None, set[str]]:
        """知らせの記録（issue の番号・書き終えた出来事の鍵）。読めなければ空として扱う。"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        issue = data.get("issue")
        written = data.get("written")
        return (
            issue if isinstance(issue, int) and not isinstance(issue, bool) else None,
            {str(item) for item in written} if isinstance(written, list) else set(),
        )

    def _notice_once(self, *, name: str, title: str, intro: str, key: str, line: str) -> None:
        """答えを求めない知らせの issue（ラベル `NOTICE_LABEL`）に 1 行書く共通の口（D40 §8.7 の
        E1N5。Mac の結果の写しの知らせ `_after_mirror` と同じ形）。

        - `name`: 記録のファイルの名前（`runs/runner/state/notices/<name>.json`）。知らせの種類
          ごとに 1 つ。記録には issue の番号と、書き終えた出来事の鍵（`key`）だけを持つ。
        - `title`・`intro`: issue の題と本文の書き出し（新しく作るとき、本文は書き出しの後に
          空行と `line`）。
        - `key`: 同じ出来事を二度書かないための鍵。記録にあれば何もしない。
        - `line`: 書く 1 行（成績の値を入れない）。

        題の issue が開いていれば追記し、無ければ（人間が閉じた後を含む）新しく作る。GitHub に
        書けなければ `ToolFailure` をそのまま上げ、記録を変えない（呼び出し側が次の 1 歩で
        やり直す）。
        """
        path = self.paths.notices_dir / f"{name}.json"
        issue, written = self._notice_record(path)
        if key in written:
            return
        if issue is not None and issue in self.ports.github.open_issues(title):
            self.ports.github.comment(issue, line)
        else:
            issue = self._create_issue(title=title, body=f"{intro}\n\n{line}\n", label=NOTICE_LABEL)
        write_json(path, {"issue": issue, "written": sorted(written | {key})})

    def _notice_long_wait(
        self,
        ctx: _Context,
        *,
        since: str,
        name: str,
        title: str,
        intro: str,
        key: str,
        card: str | None = None,
    ) -> None:
        """`since` から `WAIT_NOTICE_AFTER` 以上続いていれば、答えを求めない知らせを 1 回書く（同じ
        続きは `key` で二度書かない）。GitHub に書けなければ次の 1 歩でやり直す。"""
        if ctx.now - parse_time(since) < WAIT_NOTICE_AFTER:
            return
        try:
            self._notice_once(
                name=name,
                title=title,
                intro=intro,
                key=key,
                line=since_line(since=since, at=format_time(ctx.now), card=card),
            )
        except ToolFailure as exc:
            ctx.notes.append(f"続いている失敗を知らせの issue に書けない（次の 1 歩で）: {exc}")

    def _active(self, ctx: _Context) -> list[CardState]:
        return [
            card
            for card in ctx.cards.values()
            if card.phase not in _TERMINAL
            or card.pr is not None
            or card.ending is not None
            or card.sending is not None
        ]

    def _view(self, ctx: _Context) -> RepoView:
        if ctx.origin not in ctx.view_cache:
            ctx.view_cache[ctx.origin] = self.ports.git.snapshot(ctx.origin)
        return ctx.view_cache[ctx.origin]

    def _pr_status(self, ctx: _Context, number: int) -> PullStatus:
        """PR の様子。merge を見たら origin を読み直す（同じ 1 歩の中で続けて進めるため）。"""
        status = self.ports.github.pr_status(number)
        if status.state is PrState.MERGED and status.merge_commit not in ctx.view_cache:
            self.ports.git.fetch()
            ctx.origin = self.ports.git.origin_main()
            self._main_moved(ctx)
        self._note_pr_end(ctx, number, status)
        return status

    # --- main の実行の見張り（D33 第14節。決定 14〜24） ----------------------------------------

    def _watch_main_ci(self, ctx: _Context) -> None:
        """main の全部のテストの実行の一覧を 1 回読み、状態を移す（D33 第14.6節の表）。

        1 歩の初め、merge を頼みうるどの段よりも前に呼ぶ（merge を待つ PR が無くても読む。仮置き
        17）。状態の欄が無い（入れた直後）ときは「待つ」から始め、同じ歩で読んで決める。
        状態が移った・知らせを書いた歩は、すぐに全体の状態を保存する（この後で
        Voyager Research Engine が止まっても、作った issue の番号を失わず、同じ出来事を
        二度記録しない）。
        """
        main = ctx.state.main_ci
        before = self._main_ci_marks(ctx)
        first = "state" not in main
        if first:
            main.update(state=MAIN_CI_WAIT, since=format_time(ctx.now))
            self._drop_end_clocks(ctx)
        try:
            reading = read_runs(self.ports.github.main_runs(), now=ctx.now, main=ctx.origin)
        except ToolFailure as exc:
            reading = Reading(MainCi.UNREADABLE)
            ctx.notes.append(f"main の実行の一覧を読めない（merge を頼まずに待つ）: {exc}")
        if reading.run is not None:
            main["read"] = record_of(reading.run, ctx.now)
        if main["state"] == MAIN_CI_HALT:
            self._main_ci_while_halted(ctx, reading)
        elif reading.kind is MainCi.FAIL:
            self._halt_on_main_ci(ctx)
        elif reading.kind is MainCi.PASS:
            if main["state"] == MAIN_CI_WAIT and self._drop_wait_notice(
                ctx, main_ci_resumed(main["read"])
            ):
                main.update(state=MAIN_CI_PASS, since=format_time(ctx.now))
        elif main["state"] == MAIN_CI_PASS:
            self._wait_for_main_ci(ctx)
        elif first:
            self.events.add(ctx.now, "main_ci_waited")
        self._main_ci_notices(ctx, reading)
        if self._main_ci_marks(ctx) != before:
            self.store.save_global(ctx.state)

    @staticmethod
    def _main_ci_marks(ctx: _Context) -> tuple[Any, ...]:
        """見張りの状態のうち、失うと issue や出来事が重なる欄。"""
        main, item = ctx.state.main_ci, ctx.state.find_reason("MAIN_CI_FAILED")
        kept = tuple(main.get(key) for key in ("state", "since", "cause", "noted", "wait_issue"))
        return (*kept, None if item is None else item.issue)

    def _main_moved(self, ctx: _Context) -> None:
        """1 歩の途中で main が進んだ: 一覧は読み直さず、読んだ結果が古くなったかだけを当てる
        （k8。静かだった後の 1 本目が入った同じ歩で、2 本目を頼まない）。"""
        main = ctx.state.main_ci
        if main.get("state") == MAIN_CI_PASS and is_stale(
            finished_at=str(main["read"]["finished_at"]),
            head=str(main["read"]["head"]),
            now=ctx.now,
            main=ctx.origin,
        ):
            self._wait_for_main_ci(ctx)

    def _merge_held(self, ctx: _Context) -> bool:
        """merge を頼むのを控えているか（待つ・止まり。まだ読んでいないときも頼まない）。"""
        return ctx.state.main_ci.get("state") != MAIN_CI_PASS

    def _hold_reason(self, ctx: _Context) -> str:
        if ctx.state.main_ci.get("state") == MAIN_CI_HALT:
            return "main の全部のテストが落ちている"
        return "main の全部のテストの新しい結果を待っている"

    def _drop_end_clocks(self, ctx: _Context) -> None:
        """控え始めた: 待ちの枠の終わりの時計を消す（決定 16。待ちの時計と `merge_requests` は
        そのまま。`fail_noted` は残す。消すと同じ行を二度書く）。"""
        for pull in self._slots(ctx):
            watch = pull.get("merge_watch")
            if watch and watch.get("clock") == CLOCK_END:
                pull["merge_watch"] = {
                    key: value for key, value in watch.items() if key in {"head", "fail_noted"}
                }

    def _wait_for_main_ci(self, ctx: _Context) -> None:
        """「待つ」（K1）に入る。"""
        ctx.state.main_ci.update(state=MAIN_CI_WAIT, since=format_time(ctx.now))
        self._drop_end_clocks(ctx)
        self.events.add(ctx.now, "main_ci_waited")
        ctx.notes.append("main の全部のテストの新しい結果を待つ（merge を頼まない）")

    def _halt_on_main_ci(self, ctx: _Context) -> None:
        """「止まり」（K2）に入る。知らせの issue を作れなくても、この歩から効く（仮置き 23）。
        失敗の連続の数えには足さない。"""
        main = ctx.state.main_ci
        cause = dict(main["read"])
        main.update(state=MAIN_CI_HALT, since=format_time(ctx.now), cause=cause)
        self._drop_end_clocks(ctx)
        ctx.state.reasons.append(
            OpenReason(
                "MAIN_CI_FAILED", None, f"main の実行 {cause['number']}", format_time(ctx.now)
            )
        )
        self.events.add(ctx.now, "stop_new", reason="MAIN_CI_FAILED")
        self._drop_wait_notice(ctx, main_ci_wait_failed(cause))
        ctx.notes.append(f"main の実行 {cause['number']} が落ちた: 定型 PR の merge を止める")

    def _main_ci_while_halted(self, ctx: _Context, reading: Reading) -> None:
        """止まりの間の読み: 原因より新しい落ちなら原因を置き換え、原因と同じか、より新しい実行の
        合格なら外す（仮置き 20。原因の再実行の間に前の合格が読めても外さない）。知らせを
        閉じられなければ、理由と番号を持って止まりのまま次の 1 歩でやり直す（k13）。"""
        state, main = ctx.state, ctx.state.main_ci
        run, cause = reading.run, int(main["cause"]["number"])
        if run is None or reading.kind is MainCi.FAIL or run.number < cause:
            if reading.kind is MainCi.FAIL and run is not None and run.number > cause:
                main["cause"] = dict(main["read"])
            # 待ちから移ったときに閉じられなかった待ちの知らせがあれば、閉じ直す。
            self._drop_wait_notice(ctx, main_ci_wait_failed(main["cause"]))
            return
        stale = reading.kind is MainCi.STALE
        text = (main_ci_passed_but_stale if stale else main_ci_resumed)(main["read"])
        # 残った待ちの知らせを先に閉じる（落ちの知らせだけ閉じて番号を失い、作り直すのを防ぐ）。
        # 追記は、2 つとも外れた理由（合格した）を書く。
        if not self._drop_wait_notice(ctx, text):
            return
        item = state.find_reason("MAIN_CI_FAILED")
        if item is not None:
            if item.issue is not None and not self._close_notice(ctx, item.issue, text):
                return
            state.reasons.remove(item)
        main.pop("cause", None)
        main.pop("noted", None)
        self.events.add(ctx.now, "main_ci_released")
        ctx.notes.append(f"main の実行 {run.number} が合格した: 止まりを外す")
        if stale:
            self._wait_for_main_ci(ctx)
        else:
            main.update(state=MAIN_CI_PASS, since=format_time(ctx.now))

    def _close_notice(self, ctx: _Context, issue: int, text: str) -> bool:
        """知らせの issue を閉じ、閉じられたら理由を 1 行追記する（閉じられたら `True`。追記の失敗
        では移りを止めない。D33 第14.6節「知らせの後始末」）。"""
        try:
            self.ports.github.close_issue(issue)
        except ToolFailure as exc:
            ctx.notes.append(
                f"知らせの issue #{issue} を閉じられない（次の 1 歩でやり直す）: {exc}"
            )
            return False
        try:
            self.ports.github.comment(issue, text)
        except ToolFailure as exc:
            ctx.notes.append(f"閉じた知らせの issue #{issue} に書けない: {exc}")
        return True

    def _drop_wait_notice(self, ctx: _Context, text: str) -> bool:
        """長い待ちの知らせがあれば後始末をする（残っていなければ `True`）。"""
        issue = ctx.state.main_ci.get("wait_issue")
        if issue is None:
            return True
        if not self._close_notice(ctx, int(issue), text):
            return False
        ctx.state.main_ci.pop("wait_issue")
        return True

    def _main_ci_notices(self, ctx: _Context, reading: Reading) -> None:
        """落ちの知らせ（止まり 1 回につき 1 つ。新しい実行も落ちたら 1 行足す）と、長い待ちの
        知らせ（待ち 1 回につき 1 つ）を書く。書けなければ次の 1 歩でやり直す。人間が先に閉じても
        作り直さない（仮置き 22）。"""
        main = ctx.state.main_ci
        waits_record = ctx.state.exec_pr is not None
        try:
            if main["state"] == MAIN_CI_HALT:
                cause = main["cause"]
                item = ctx.state.find_reason("MAIN_CI_FAILED")
                if item is None:
                    return
                if item.issue is None:
                    item.issue = self._create_issue(
                        title=MAIN_CI_FAILED_TITLE,
                        body=main_ci_failed_body(cause, launch_waits_record=waits_record),
                        label=NOTICE_LABEL,
                    )
                elif main.get("noted") != cause["number"]:
                    self.ports.github.comment(item.issue, main_ci_failed_again(cause))
                main["noted"] = cause["number"]
            elif main["state"] == MAIN_CI_WAIT and main.get("wait_issue") is None:
                waited = ctx.now - parse_time(str(main["since"]))
                if waited >= LONG_WAIT:
                    main["wait_issue"] = self._create_issue(
                        title=MAIN_CI_WAIT_TITLE,
                        body=main_ci_wait_body(
                            minutes=int(waited.total_seconds() // 60),
                            why=reading.kind.value,
                            last=main.get("read"),
                            launch_waits_record=waits_record,
                        ),
                        label=NOTICE_LABEL,
                    )
        except ToolFailure as exc:
            ctx.notes.append(f"main のテストの知らせを書けない（次の 1 歩でやり直す）: {exc}")

    # --- merge の頼み（D33 の決定 1・2・12・13） ------------------------------------------

    def _note_pr_end(self, ctx: _Context, number: int, status: PullStatus) -> None:
        """PR が閉じられた・merge されたのを見た: 閉じた番号を覚え（決定 12）、
        Voyager Research Engine の頼みで入った merge を後の検証に回す（仮置き 7。人間の手の merge は
        回さない）。"""
        state = ctx.state
        if status.state is PrState.CLOSED:
            if number not in state.closed_seen_prs:
                state.closed_seen_prs.append(number)
            state.merge_requests.pop(str(number), None)
            # 閉じられた PR は「合格なのに merge されない」の並びから外す（D33 §3.9 の (B)）。
            self._unstall(ctx, number, merged=False)
        elif status.state is PrState.MERGED:
            # merge された PR も並びから外し、空になれば止まりを外す（仮置き 9）。
            self._unstall(ctx, number, merged=True)
            asked = state.merge_requests.pop(str(number), None)
            # 受けられた頼みか、頼んでいる途中に Voyager Research Engine が止まった頼み（結果を
            # 記録できなかった）の merge だけを確かめる。拒まれた後の人間の手の merge は確かめない
            # （仮置き 7）。
            ours = asked is not None and bool(asked.get("accepted") or asked.get("inflight"))
            if not ours or not status.merge_commit:
                return
            if any(item.get("commit") == status.merge_commit for item in state.merge_checks):
                return
            state.merge_checks.append(
                {
                    "pr": number,
                    "commit": status.merge_commit,
                    "merged_at": status.closed_at or format_time(ctx.now),
                }
            )

    def _request_merge(self, ctx: _Context, number: int, status: PullStatus) -> PullStatus:
        """待ちの枠の PR が merge できると読めたら、読んだ head で merge を 1 回頼む（D33 の
        決定 1・2）。呼ぶのは待ちの枠（カードの `card.pr` の事前登録・一巡の報告・終わり・最終
        検証の台帳、全体の実行記録・発想役のカード）の PR だけ（第3.2節の 1）。

        頼まないとき: ブランチが `runner/` で始まらない（固定の記録の PR など。関所 1）、
        閉じられたのを見た・出来事の歴史に「閉じた」がある（開き直された PR。決定 12）、
        必須の検査が merge できると読めない（古い落ちが残る・無い・待ち。決定 13）、迂回の止まり
        （`MERGE_BYPASSED`）の間（決定 6。次の PR が入る前に人間が見る）、この 1 歩で既に頼んだ、
        main の全部のテストが落ちている・結果を待っている（D33 第14節）。

        GitHub が受けたら PR を読み直して返す（同じ 1 歩で merge の後の段へ進む）。拒否は待ち
        （拒否の文の最初の 1 行を状態に残す。ツールの失敗にしない。仮置き 5）。

        前の merge の後の検証が済むまでは次の merge を頼まない（決定 6「次の PR が入る前に
        見られます」）。頼む前に検証待ちの merge の記録を読み、迂回なら止まり、まだ確かめられ
        ない merge が残れば頼まずに待つ（merge から 1 時間で知らせの issue に回れば待ちは解ける）。
        頼む直前に、頼む head を「頼んでいる途中」として状態のファイルに保存する（頼みの後、記録
        の前に Voyager Research Engine が止まっても、次の 1 歩でその merge を後の検証に回す。
        D33 §4.2）。
        """
        state = ctx.state
        if (
            status.state is not PrState.OPEN
            or status.checks is Checks.FAIL
            or not status.mergeable
            or status.head is None
            or not (status.branch or "").startswith(RUNNER_BRANCH)
            or number in state.closed_seen_prs
            or number in ctx.merge_asked
            or state.find_reason("MERGE_BYPASSED") is not None
        ):
            return status
        if self._merge_held(ctx):
            ctx.notes.append(f"PR #{number}: {self._hold_reason(ctx)}ので merge を頼まない")
            return status
        if state.merge_checks:
            try:
                self._merge_checks(ctx)
            except ToolFailure as exc:
                ctx.notes.append(f"前の merge の検証を終えられない（頼まずに待つ）: {exc}")
                return status
            if state.merge_checks or state.find_reason("MERGE_BYPASSED") is not None:
                ctx.notes.append(f"PR #{number}: 前の merge の検証が済むまで頼まない（決定 6）")
                return status
        ctx.merge_asked.add(number)
        try:
            reopened = self.ports.github.was_closed(number)
        except ToolFailure as exc:
            # 歴史を読めない: この 1 歩は頼まない（安全側。次の 1 歩で読み直す）。止まりの時計は
            # 進め、「頼めない」として扱う（`_watch_merge`。黙って待たない。後片付けの PR）。
            ctx.history_unread.add(number)
            ctx.notes.append(f"PR #{number} の歴史を読めない（merge を頼まずに待つ）: {exc}")
            return status
        if reopened:
            state.closed_seen_prs.append(number)
            ctx.notes.append(f"PR #{number} は閉じられたことがある: merge を頼まない（決定 12）")
            return status
        record = state.merge_requests.setdefault(str(number), {"count": 0})
        record["inflight"] = status.head
        self.store.save_global(state)
        refusal = self.ports.github.request_merge(number, status.head)
        record.pop("inflight", None)
        record.update(
            head=status.head,
            at=format_time(ctx.now),
            count=int(record.get("count", 0)) + 1,
            refusal=refusal,
        )
        self.events.add(ctx.now, "merge_requested", pr=number, accepted=refusal is None)
        if refusal is not None:
            ctx.notes.append(f"PR #{number} の merge を GitHub が拒んだ（待つ）: {refusal}")
            return status
        record["accepted"] = status.head
        return self._pr_status(ctx, number)

    # --- 合格なのに merge されない止まり（D33 の決定 3・4・5・9・10） ----------------------------

    def _slots(self, ctx: _Context) -> list[dict[str, Any]]:
        """Voyager Research Engine が merge を待つ枠（カードの `card.pr`、全体の `exec_pr`・
        `cards_pr`）。"""
        slots = [card.pr for card in ctx.cards.values() if card.pr is not None]
        slots += [pull for pull in (ctx.state.exec_pr, ctx.state.cards_pr) if pull is not None]
        return slots

    def _prune_closed_seen(self, ctx: _Context) -> None:
        """閉じられたのを見た番号は、待ちの枠にある PR の分だけ残す（増え続けない。PR #266 の設計
        適合レビューの軽い指摘 3）。枠に無い PR には merge を頼まないので覚えておく必要が無く、
        枠に戻った（同じブランチの開いた PR を使い直した）ときは、頼む直前の出来事の歴史の読み
        （`was_closed`）が閉じたことを見つける（決定 12）。"""
        live = {int(pull["number"]) for pull in self._slots(ctx)}
        ctx.state.closed_seen_prs = [n for n in ctx.state.closed_seen_prs if n in live]

    def _close_pr(self, ctx: _Context, number: int) -> None:
        """Voyager Research Engine が PR を閉じる（閉じた番号を覚え、止まりの並びから外す。
        D33 §3.9 の (B)）。"""
        self.ports.github.close_pr(number)
        state = ctx.state
        state.merge_requests.pop(str(number), None)
        if number not in state.closed_seen_prs:
            state.closed_seen_prs.append(number)
        self._unstall(ctx, number, merged=False)

    def _close_if_open(self, ctx: _Context, number: int) -> None:
        """まだ開いている PR だけを閉じる（merge 済み・閉じられた PR は変えない）。"""
        if self._pr_status(ctx, number).state is PrState.OPEN:
            self._close_pr(ctx, number)

    def _global_variant(self, ctx: _Context, numbers: Sequence[int]) -> str:
        """全体の止まりの答えの組: 並びに発想役のカードの PR があれば答え 3 は「閉じる」、実行記録
        の PR だけなら答えは 2 つ（D33 の決定 9、第3.7節）。"""
        pull = ctx.state.cards_pr
        if pull is not None and int(pull["number"]) in numbers:
            return self._with_hand(ctx, STALL_CLOSE_CARDS, numbers)
        return self._with_hand(ctx, STALL_TWO, numbers)

    def _with_hand(self, ctx: _Context, base: str, numbers: Sequence[int]) -> str:
        """答えの組に、答え 2 の文の印を付ける: 並びの PR のうち、閉じられたことがある PR
        （Voyager Research Engine は merge を頼まない。決定 12）の数で決める（人間の決定「答えの文を
        直す（推奨）」。人間の答えの記録 4ck の問い 2）。歴史を読めないだけの PR は、
        読めれば頼むので印に数えない（毎歩変わりうる読みで問い直しをくり返さない。後片付けの PR の
        仮置き）。"""
        closed = set(ctx.state.closed_seen_prs)
        listed = list(dict.fromkeys(int(n) for n in numbers))
        hand = sum(1 for n in listed if n in closed)
        return stall_variant(base, not_asked=hand, total=len(listed))

    def _card_variant(self, ctx: _Context, kind: str, numbers: Sequence[int]) -> str:
        """カードの止まりの答えの組（決定 9: 終わり・棄却は作り直し、最終検証の台帳は 2 つ、ほかは
        「このカードを終える」）と答え 2 の文の印。"""
        base = {"done": STALL_REDO_DONE, "final": STALL_TWO}.get(kind, STALL_END_CARD)
        return self._with_hand(ctx, base, numbers)

    def _renumber_lines(self, variant: str) -> list[str]:
        """同じ issue で答えの組を改めるときに書く行（番号はこの組で読む）。"""
        return ["答えの番号を次のとおりに改める:"] + [
            f"{index}. {option.label} — {option.impact}"
            for index, option in enumerate(options_for("MERGE_STALLED", variant=variant), 1)
        ]

    def _comment_stall(self, ctx: _Context, item: OpenReason | None, text: str) -> bool:
        """止まりの issue に書く（書けたら `True`）。書けなくても止まり・並びは変えない（書けない
        ことで Voyager Research Engine の状態の動きを止めない。次の 1 歩の検査は `_settle_stalls` が
        行う）。"""
        if item is None or item.issue is None:
            return False
        try:
            self.ports.github.comment(item.issue, text)
        except ToolFailure as exc:
            ctx.notes.append(f"止まりの issue #{item.issue} に書けない: {exc}")
            return False
        return True

    def _unstall(self, ctx: _Context, number: int, *, merged: bool) -> None:
        """PR が merge された・閉じられたのを見た: その番号をすべての `MERGE_STALLED` の並びから
        外し、並びが空になればその止まりを外して issue に書いて閉じる（D33 の仮置き 9・12、
        第3.9節の (B)）。全体の並びが残り、答え 3 の出し方が変わる（発想役のカードの PR が外れた）
        ときは、新しい issue で問い直す（テスト 15）。"""
        event = f"原因の PR #{number} が{'merge された' if merged else '閉じられた'}"
        state = ctx.state
        if number in state.merge_stalled_prs:
            state.merge_stalled_prs.remove(number)
            item = state.find_reason("MERGE_STALLED")
            left = state.merge_stalled_prs
            if left and item is not None and item.variant == self._global_variant(ctx, left):
                listed = "、".join(f"#{n}" for n in left)
                self._comment_stall(ctx, item, f"{event}。残る原因の PR: {listed}（止まりは残る）")
        for card in ctx.cards.values():
            causes = [int(n) for n in card.checks.get("merge_stalled_prs", [])]
            if number not in causes:
                continue
            causes.remove(number)
            if causes:
                card.checks["merge_stalled_prs"] = causes
                item = card.find_reason("MERGE_STALLED")
                self._comment_stall(ctx, item, f"{event}。止まりは残る")
            else:
                card.checks.pop("merge_stalled_prs", None)
        self._settle_stalls(ctx, event)

    def _settle_stalls(self, ctx: _Context, why: str = "原因の PR の並びが変わった") -> None:
        """`MERGE_STALLED` の理由と並びを合わせる: 並びが空なら理由を外して issue に書いて閉じ、
        全体の答えの組が並びと合わなければ新しい issue で問い直す（`_unstall` の後と、毎歩の自動の
        検査。途中で issue の操作に失敗しても次の 1 歩で合わせ直す）。"""
        state = ctx.state
        try:
            item = state.find_reason("MERGE_STALLED")
            if item is not None and not state.merge_stalled_prs:
                self._comment_stall(ctx, item, f"{why}。原因の PR が残っていないので外した。")
                self._release_global(ctx, "MERGE_STALLED")
            elif item is not None:
                variant = self._global_variant(ctx, state.merge_stalled_prs)
                if variant != item.variant:
                    self._reask_global_stall(ctx, item, variant, why)
            for card in ctx.cards.values():
                item = card.find_reason("MERGE_STALLED")
                causes = [int(n) for n in card.checks.get("merge_stalled_prs", [])]
                if item is not None and not causes:
                    card.checks.pop("merge_stalled_prs", None)
                    self._comment_stall(ctx, item, f"{why}。原因の PR が残っていないので外した。")
                    self._release_card(ctx, card, "MERGE_STALLED")
                elif item is not None and item.variant is not None:
                    # 答え 2 の文の印が並びと合わない（頼まない PR だと後で分かった）: 同じ issue に
                    # 番号を示して改める（書けなければ次の 1 歩でやり直す）。
                    base = item.variant.partition(":")[0]
                    variant = self._with_hand(ctx, base, causes)
                    if variant != item.variant and self._comment_stall(
                        ctx,
                        item,
                        "\n".join(
                            [
                                "Voyager Research Engine が merge を頼む PR・頼まない PR の組が"
                                "変わった。"
                            ]
                            + self._renumber_lines(variant)
                        ),
                    ):
                        item.variant = variant
        except ToolFailure as exc:
            # issue を閉じる・作るのに失敗: 理由は残っている（閉じてから外す）ので、次の 1 歩の
            # 自動の検査でやり直す（ツールの失敗に数えない。PR #273 の Codex 1 巡目の指摘）。
            ctx.notes.append(f"止まりの issue を合わせられない（次の 1 歩でやり直す）: {exc}")

    def _reask_global_stall(self, ctx: _Context, item: OpenReason, variant: str, why: str) -> None:
        """全体の止まりを、残る原因の PR について新しい issue で問い直す（答えの組が変わった。
        新しい issue を作ってから古い issue を閉じる。作れなければ古い問いのまま次の 1 歩で
        やり直す）。"""
        left = "、".join(f"#{n}" for n in ctx.state.merge_stalled_prs)
        question = (
            f"合格なのに merge されない止まりが続いている（残る原因の PR: {left}）。"
            "止めたまま原因を調べるか"
        )
        appendix = [f"問い直しの理由: {why}。前の問い: issue #{item.issue}"]
        issue = self._ask(
            ctx,
            "MERGE_STALLED",
            None,
            question,
            question=question,
            appendix=appendix,
            variant=variant,
        )
        old = item.issue
        item.issue, item.variant, item.seen_comment, item.answer = issue, variant, None, None
        if old is not None:
            self._comment_stall(
                ctx,
                OpenReason("MERGE_STALLED", old),
                f"{why}。残る原因の PR を #{issue} で問い直す。",
            )
            try:
                self.ports.github.close_issue(old)
            except ToolFailure as exc:
                ctx.notes.append(f"前の止まりの issue #{old} を閉じられない: {exc}")

    def _watch_merge(
        self,
        ctx: _Context,
        slot: dict[str, Any],
        number: int,
        status: PullStatus,
        *,
        kind: str,
        card: CardState | None,
    ) -> None:
        """「合格なのに merge されない」の 2 つの時計を進め、上限に達したら止まりに入れる（D33 の
        決定 3・10、仮置き 4・11・14）。呼ぶのは merge を頼む枠の PR だけ（第3.2節の列挙。merge
        を頼むのと同じ PR に当てる）。

        - 時計は必須の検査 2 つの読みだけで決める: どれかが待ち・実行中なら**待ちの時計**（90 分）、
          どれかのいちばん新しい実行が落ちなら時計を持たない（既存の `CI_FAILED` の経路）、ほか
          （合格・一覧に無い・古い落ちが残る）は**終わりの時計**（30 分。merge できると読めなく
          ても進む）。同時に 1 つだけ進み、読みが移ると移った先を 0 から始める。head が変わると
          消す（仮置き 14）。
        - 本体の CI の様子（D33 第15節）は必須の検査の読みに入っている: 実行中の間はまとめ役の
          名前が一覧に無くても待ち・実行中（待ちの時計）、行が 1 つも無ければ一覧に無い（終わりの
          時計）。2 つが入れ替わったときも、移った先を 0 から始める（D52 の決定 46）。
        - 終わりの時計で止まるのは、その歩で merge できると読めるなら、Voyager Research Engine
          がこの時計の間に merge を頼んでから 1 歩以上経ったときだけ（仮置き 11）。
        - 閉じられたことがある PR（開き直された PR。決定 12 で merge は頼まない）と、出来事の歴史を
          読めない PR（頼めない）も、待ちの枠に残る間は時計を進め、上限で止まりに入れる（頼まずに
          止まりで人間に渡す。決定 13 の形。黙って待たない。後片付けの PR、D33 §3.9 の v1.0 の
          注記）。頼めないので、上の「頼んでから 1 歩」は当てない（merge できると読めない場合と
          同じ）。
        - main の実行の見張りが merge を控えている間（D33 の決定 16）は、終わりの時計を持たず、再開
          したら 0 から始める。待ちの時計は進める。
        - 止まりの間に落ちに変わったら、issue に 1 回だけ書く（止まりはそのまま。仮置き 9）。
        """
        state = ctx.state
        if status.state is not PrState.OPEN or not (status.branch or "").startswith(RUNNER_BRANCH):
            slot.pop("merge_watch", None)
            return
        verdicts = [verdict for _, verdict in status.required]
        clock: str | None = CLOCK_END
        if RequiredCheck.PENDING in verdicts:
            clock = CLOCK_WAIT
        elif RequiredCheck.FAILED in verdicts:
            clock = None
        failed = clock is None
        if clock == CLOCK_END and self._merge_held(ctx):
            clock = None
        watch = dict(slot.get("merge_watch") or {})
        same_head = watch.get("head") == status.head
        noted = same_head and bool(watch.get("fail_noted"))
        if not same_head or watch.get("clock") != clock:
            watch = {"head": status.head, "clock": clock}
            if clock is not None:
                watch["since"] = format_time(ctx.now)
        if (failed or status.checks is Checks.FAIL) and not noted:
            noted = self._note_stalled_failure(ctx, number, card)
        if noted:
            watch["fail_noted"] = True
        slot["merge_watch"] = watch
        if clock is None:
            return
        record = state.merge_requests.get(str(number)) or {}
        if record.get("at") == format_time(ctx.now) and record.get("head") == status.head:
            watch.setdefault("asked", format_time(ctx.now))
        if watch.get("stalled"):
            return
        since = parse_time(str(watch["since"]))
        limit = STALL_WAIT_AFTER if clock == CLOCK_WAIT else STALL_END_AFTER
        if ctx.now - since < limit:
            return
        if clock == CLOCK_END and status.mergeable and self._not_asked(ctx, number) is None:
            asked = watch.get("asked")
            if asked is None or parse_time(str(asked)) >= ctx.now:
                return  # 頼んでから 1 歩は待つ（眠りの後の最初の歩で、頼む前に止まらない）
        minutes = int((ctx.now - since).total_seconds() // 60)
        self._read_stall_history(ctx, number, status)
        self._merge_stalled(ctx, number, status, clock=clock, minutes=minutes, kind=kind, card=card)
        watch["stalled"] = True

    def _read_stall_history(self, ctx: _Context, number: int, status: PullStatus) -> None:
        """merge できると読めない PR（必須の検査が待ち・実行中・一覧に無い・古い落ちが残る）を
        止まりに入れる直前に、PR の出来事の歴史を読む（D33 第3.9節の v1.0 の注記の 1、第15.4節の
        1。D52 の決定 45）。merge できると読めない PR には merge を頼まないので、頼む直前の読み
        （`_request_merge`）が無く、閉じられたことがあると分からない。閉じられたことがあれば番号を
        覚え（答え 2 は「時計だけ戻す」の文になる）、読めなければ「読めない」とだけ issue に書く
        （答え 2 の文は変えない）。読むのは止まりに入れる（同じ止まりに追記する）1 歩だけ。"""
        if status.mergeable or number in ctx.state.closed_seen_prs:
            return
        try:
            closed = self.ports.github.was_closed(number)
        except ToolFailure as exc:
            ctx.history_unread.add(number)
            ctx.notes.append(f"PR #{number} の歴史を読めない（止まりの issue に書く）: {exc}")
            return
        if closed:
            ctx.state.closed_seen_prs.append(number)

    def _not_asked(self, ctx: _Context, number: int) -> str | None:
        """merge できると読めても Voyager Research Engine が頼まない理由（閉じられたことがある・
        出来事の歴史を読めない）。頼めるなら `None`。止まりの issue の背景にも書く（後片付けの
        PR）。"""
        if number in ctx.state.closed_seen_prs:
            return (
                "閉じられたことがある PR（開き直された PR には頼まない。D33 の決定 12。"
                "人間が D25 第6.4節の手順で手で merge する）"
            )
        if number in ctx.history_unread:
            return "PR の出来事の歴史を読めない（閉じられたことがあるか確かめられないので頼まない）"
        return None

    def _note_stalled_failure(self, ctx: _Context, number: int, card: CardState | None) -> bool:
        """止まりの原因の PR が落ちに変わった: その止まりの issue に書く（書いたら `True`）。"""
        if card is not None:
            listed = number in [int(n) for n in card.checks.get("merge_stalled_prs", [])]
            item = card.find_reason("MERGE_STALLED")
        else:
            listed = number in ctx.state.merge_stalled_prs
            item = ctx.state.find_reason("MERGE_STALLED")
        if not listed:
            return False
        return self._comment_stall(
            ctx, item, f"追記: PR #{number} の検査が落ちに変わった（止まりはそのまま）。"
        )

    def _merge_stalled(
        self,
        ctx: _Context,
        number: int,
        status: PullStatus,
        *,
        clock: str,
        minutes: int,
        kind: str,
        card: CardState | None,
    ) -> None:
        """`MERGE_STALLED` に入れる。範囲は PR の種類で決める（決定 4: カードの PR はそのカード、
        実行記録・発想役のカードの PR は全体）。原因の PR は範囲ごとの並びに足す（仮置き 12）。
        同じ範囲の止まりが既にあれば、新しい issue を作らず同じ issue に追記する。失敗の連続の
        数えには足さない（仮置き 8）。"""
        record = ctx.state.merge_requests.get(str(number)) or {}
        question = stall_question(clock=clock, number=number, minutes=minutes)
        lines = stall_lines(
            clock=clock,
            number=number,
            kind=kind,
            head=status.head,
            required=status.required,
            mergeable=status.mergeable,
            auto_merge=status.auto_merge,
            merge_state=status.merge_state,
            asked=int(record.get("count", 0)),
            refusal=record.get("refusal"),
            not_asked=self._not_asked(ctx, number),
        )
        detail = f"PR #{number}（{PR_KIND_NAMES.get(kind, kind)}）"
        if card is not None:
            causes = [int(n) for n in card.checks.get("merge_stalled_prs", [])]
            existing = card.find_reason("MERGE_STALLED")
            variant = self._card_variant(
                ctx, kind, causes if number in causes else [*causes, number]
            )
            if existing is not None:
                text = [f"追記: {question}", *lines]
                renumber = existing.variant != variant
                if renumber:
                    text += self._renumber_lines(variant)
                if self._comment_stall(ctx, existing, "\n".join(text)) and renumber:
                    existing.variant = variant
            else:
                self._stop_card(
                    ctx,
                    card,
                    "MERGE_STALLED",
                    detail,
                    question=question,
                    appendix=lines,
                    variant=variant,
                )
            if number not in causes:
                card.checks["merge_stalled_prs"] = [*causes, number]
            return
        state = ctx.state
        causes = list(state.merge_stalled_prs)
        after = causes if number in causes else [*causes, number]
        variant = self._global_variant(ctx, after)
        existing = state.find_reason("MERGE_STALLED")
        if existing is not None:
            text = [f"追記: {question}", *lines]
            renumber = existing.variant != variant
            if renumber:
                # 並びに発想役のカードの PR が加わった・Voyager Research Engine が頼まない PR が
                # 加わった: 答えの組を改めて番号を示す（同じ issue）。
                text += self._renumber_lines(variant)
            # 書けたときだけ答えの組を改める（書けなければ、次の 1 歩の `_settle_stalls` が組の
            # 食い違いを見つけて新しい issue で問い直す）。
            if self._comment_stall(ctx, existing, "\n".join(text)) and renumber:
                existing.variant = variant
        else:
            self._stop_global(
                ctx, "MERGE_STALLED", detail, question=question, appendix=lines, variant=variant
            )
        state.merge_stalled_prs = after

    def _retry_merge(self, ctx: _Context, item: OpenReason, numbers: Sequence[int]) -> None:
        """答え 2「確かめ直して merge を頼み直す」: 並びの PR の 2 つの時計を消す（次の 1 歩で読み
        直し、merge できると読めたら頼み直す。止まりは残し、また入らなければ同じ issue に追記
        する。D33 §3.7 の 2、仮置き 14）。main のテストで merge を控えている間なら、頼まない理由を
        答えのあった issue に 1 回書く（D33 第14.7節）。"""
        targets = {int(n) for n in numbers}
        for pull in self._slots(ctx):
            if int(pull["number"]) in targets:
                pull.pop("merge_watch", None)
        if self._merge_held(ctx):
            self._comment_stall(
                ctx,
                item,
                f"追記: {self._hold_reason(ctx)}ので、いまは merge を頼まない。"
                "main の全部のテストの新しい合格の結果を読めたら、自動で頼み直す。",
            )
        ctx.notes.append(f"merge を頼み直す: {'、'.join(f'#{n}' for n in sorted(targets))}")

    def _close_stalled_cards_pr(self, ctx: _Context) -> bool:
        """全体の止まりの答え 3「発想役のカードの PR を閉じる」: 閉じて手放す（カードは
        仮説カードキューに入らない。失敗の連続の数え `ci` にも、落ちた PR の並びにも足さない。
        D33 の仮置き 8）。閉じた番号は並びから外れ、空なら止まりも外れる。実行記録の PR が残れば問い
        直す（第3.7節）。"""
        state = ctx.state
        pull = state.cards_pr
        if pull is None or int(pull["number"]) not in state.merge_stalled_prs:
            return False
        number = int(pull["number"])
        self._close_pr(ctx, number)
        state.cards_pr = None
        ctx.notes.append(f"発想役のカードの PR #{number} を閉じた（止まりの答え 3）")
        return True

    def _stopped(self, ctx: _Context) -> bool:
        """全体の停止か（並びから範囲「AWS の起動」「定型 PR の merge」の理由を除いた残りが 1 つ
        でもある。D40 §3.3.1 の作り方 3、D33 の決定 18）。"""
        return bool(ctx.state.stop_reasons())

    def _aws_launch_stopped(self, ctx: _Context) -> bool:
        """AWS の計算機を新しく起こしてはいけないか（全体の停止か、範囲「AWS の起動」の理由が
        ある。D40 §3.3.1 の作り方 4）。"""
        return self._stopped(ctx) or bool(ctx.state.aws_launch_reasons())

    # --- 前提 ------------------------------------------------------------------------

    def _preconditions(self, ctx: _Context) -> None:
        """包みが PR-B の後か・研究ポリシーの現行が第 5 版か（D25 §8、仮置き 10）。"""
        problems = list(self.ports.wrapper.contract().problems)
        try:
            version = select_policy(self._view(ctx)).version
        except ToolFailure as exc:
            problems.append(f"研究ポリシーを読めない: {exc}")
        else:
            if version < self.policy_floor:
                problems.append(f"研究ポリシーの現行が第 {self.policy_floor} 版より前")
        if problems:
            self._stop_global(ctx, "TOOL_FAILURE_GLOBAL", "；".join(problems))

    # --- 止まる・問う --------------------------------------------------------------------

    def _ask(
        self,
        ctx: _Context,
        identifier: str,
        card: CardState | None,
        detail: str,
        *,
        question: str | None = None,
        appendix: Sequence[str] = (),
        variant: str | None = None,
        new_stop: bool = True,
    ) -> int:
        row = reason(identifier)
        stage = CardPhase[card.phase].value if card is not None else "全体"
        body = question_body(
            question=question or row.question,
            reason=identifier,
            card=card.card_id if card is not None else None,
            stage=stage,
            version=card.version if card is not None else None,
            at=format_time(ctx.now),
            options=options_for(
                identifier, version=card.version if card is not None else None, variant=variant
            ),
            appendix=appendix,
            place=self._place_label(card.card_id) if card is not None else None,
        )
        issue = self._create_issue(
            title=question_title(identifier, card.card_id if card is not None else None),
            body=body,
            label=STOP_LABEL,
        )
        if new_stop:
            # 書けた問いだけを数える（書けずにやり直すたびに、まとめの停止の数が増えないように）。
            self.events.add(ctx.now, "stop_new", reason=identifier)
        return issue

    def _place_label(self, card_id: str) -> str:
        """カードの場所の表示（D40 §3.5、仮置き 6）。読めない記録で問いを止めない。手元に持ち帰った
        カードも、進行状況の画面と `status` と同じに、実行した場所を出す（D71 の仮決定 7）。"""
        try:
            return place_label(self.places.place_of(card_id))
        except ToolFailure:
            return place_label(None)

    def _stop_global(
        self,
        ctx: _Context,
        identifier: str,
        detail: str = "",
        *,
        card: str | None = None,
        appendix: Sequence[str] = (),
        question: str | None = None,
        variant: str | None = None,
    ) -> None:
        existing = ctx.state.find_reason(identifier)
        if existing is not None:
            return
        issue = self._ask(
            ctx, identifier, None, detail, question=question, appendix=appendix, variant=variant
        )
        ctx.state.reasons.append(
            OpenReason(identifier, issue, detail, format_time(ctx.now), card=card, variant=variant)
        )
        ctx.notes.append(f"全体の停止: {identifier}")

    def _stop_boundary(self, ctx: _Context, card: CardState | None, role: str, detail: str) -> None:
        """エージェントの境目の破れ（読むだけのエージェント入力用ディレクトリの写しが変わった・
        増えた・減った）: やり直さずに全体の停止（人間の決定 245）。

        理由の識別子は、D25 §4.7 の表に合うものが無いので、全体のツールの失敗
        `TOOL_FAILURE_GLOBAL`（PR #193 の仮置き 45）を使う（新しい識別子を作らない。後追いの PR
        の仮置き H1）。前提の検査の自動の解除で外れないよう `hold` を付け、人間の答え
        「続ける」（前提がそろっているときだけ外れる）でだけ外す。前提の不足で同じ理由が開いて
        いれば、その問いを閉じて、破れの問いを開き直す（人間に破れを知らせる）。
        """
        existing = ctx.state.find_reason("TOOL_FAILURE_GLOBAL")
        if existing is not None and existing.hold:
            return
        if existing is not None:
            self._release_global(ctx, "TOOL_FAILURE_GLOBAL")
        text = f"{role}: {detail}"
        issue = self._ask(ctx, "TOOL_FAILURE_GLOBAL", None, text, question=BOUNDARY_QUESTION)
        ctx.state.reasons.append(
            OpenReason(
                "TOOL_FAILURE_GLOBAL",
                issue,
                text,
                format_time(ctx.now),
                card=card.card_id if card is not None else None,
                hold=True,
            )
        )
        ctx.notes.append("全体の停止: TOOL_FAILURE_GLOBAL（エージェントの境目の破れ）")

    def _stop_card(
        self,
        ctx: _Context,
        card: CardState,
        identifier: str,
        detail: str = "",
        *,
        question: str | None = None,
        appendix: Sequence[str] = (),
        variant: str | None = None,
    ) -> None:
        """カードの停止（C13。C4・C5 では状態を変えずに理由の集合に足す。T16）。

        比較の基準の試み（D45 実装 A-2）は、台帳と結果の保存先の食い違い（`_BASELINE_CARD_STOPS`）
        のほかは止めて問わず、試みの失敗・中断として終わらせる（表 2-B の F3。`_baseline_failed`）。
        """
        if _is_baseline(card) and identifier not in _BASELINE_CARD_STOPS:
            self._baseline_failed(ctx, card, identifier, detail)
            return
        if card.find_reason(identifier) is None:
            issue = self._ask(
                ctx, identifier, card, detail, question=question, appendix=appendix, variant=variant
            )
            card.reasons.append(
                OpenReason(identifier, issue, detail, format_time(ctx.now), variant=variant)
            )
        if not self._keeps_phase(ctx, card):
            card.return_phase = card.phase
            card.phase = CardPhase.C13.name
        if reason(identifier).scope is Scope.BOTH and ctx.state.find_reason(identifier) is None:
            # 全体の集合にも足す（問いはカードの issue 1 つ。全体の側は自動の検査で外す）。
            ctx.state.reasons.append(
                OpenReason(identifier, None, detail, format_time(ctx.now), card=card.card_id)
            )
        ctx.notes.append(f"カードの停止: {card.card_id} {identifier}")

    def _settle(self, ctx: _Context, card: CardState) -> None:
        """C4 の run（と CS2 の事前スクリーニング）の後に、遅れて足された理由があれば C13 へ（T16 の
        「run の終わりの後」。事前スクリーニングのプロセスが実行中の間は C13 に入れない。
        D46 §8.3 の C13 の注）。"""
        if card.reasons and not self._keeps_phase(ctx, card):
            card.return_phase = card.phase
            card.phase = CardPhase.C13.name

    def _keeps_phase(self, ctx: _Context, card: CardState) -> bool:
        """理由が足されても段を変えないか: run の実行中・一時停止・停止中と、事前スクリーニングの
        プロセスがまだ実行中の事前スクリーニング中（終わった後の扱いでツールの失敗になったなら
        C13 へ入れる）。段の比較中（CT）も、段か表のプロセスが実行中の間は変えない。"""
        phase = _phase(card)
        if phase is CardPhase.CS2:
            proc = card.procs.get("screening")
            return (
                isinstance(proc, dict)
                and self._proc_exit(ctx, proc) is None
                and self._proc_alive(ctx, proc)
            )
        if phase is CardPhase.CT:
            return any(
                self._stage_group_left(ctx, proc)
                for name, proc in card.procs.items()
                if name in _STAGE_PROCS
            )
        return phase in _RUNNING_PHASES

    def _release_global(self, ctx: _Context, identifier: str) -> None:
        item = ctx.state.find_reason(identifier)
        if item is None:
            return
        # issue を先に閉じる（閉じられなければ理由を残し、次の 1 歩でやり直す。理由だけ消えて
        # 状態の移りが途中で止まらないように。PR #273 の Codex 1 巡目の指摘）。
        if item.issue is not None:
            self.ports.github.close_issue(item.issue)
        ctx.state.reasons.remove(item)

    def _release_card(
        self, ctx: _Context, card: CardState, identifier: str, *, to: str | None = None
    ) -> None:
        """カードの理由を 1 つ外す。集合が空になったら `to`（既定は止まる前の状態）へ（T39）。"""
        item = card.find_reason(identifier)
        if item is None:
            return
        # issue を先に閉じる（閉じられなければ理由を残す。理由が消えたのに C13 のまま残らない）。
        if item.issue is not None:
            self.ports.github.close_issue(item.issue)
        card.reasons.remove(item)
        if identifier == "AMBIGUOUS_RULE":
            card.checks.pop(_MISSING_COMPONENT_CHECK, None)
        if to is not None:
            card.resume_to = to
        if not card.reasons and _phase(card) is CardPhase.C13:
            card.phase = _release_phase(card).name
            card.return_phase = None
            card.resume_to = None

    def _retry_or_stop(
        self,
        ctx: _Context,
        card: CardState,
        identifier: str,
        key: str | None = None,
        *,
        detail: str = "",
        appendix: Sequence[str] = (),
    ) -> bool:
        """再試行 1 回の型（D25 §4.6.1、仮置き 32）。再試行するなら `True`。`appendix` は止めて
        問うときに問いの背景の後に足す行。"""
        slot = key or identifier
        if card.retries.get(slot, 0) == 0:
            card.retries[slot] = 1
            return True
        self._stop_card(ctx, card, identifier, detail, appendix=appendix)
        return False

    def _count_failure(self, ctx: _Context, kind: str) -> None:
        streaks = ctx.state.failure_streaks
        streaks[kind] = streaks.get(kind, 0) + 1
        if streaks[kind] >= 2:
            self._stop_global(ctx, "SAME_FAILURE_TWICE", kind)

    def _clear_failure(self, ctx: _Context, kind: str) -> None:
        """その種類の処理が成功した: 0 に戻す（`ci` なら落ちた PR の並びも空にする。D32 の
        仮置き 12 の (ii)）。"""
        ctx.state.clear_failures((kind,))

    # --- 関所 2 の答え ----------------------------------------------------------------------

    def _new_answers(
        self, ctx: _Context, item: OpenReason, choices: int, card: CardState | None = None
    ) -> list[tuple[str, int, str]]:
        """問いの後に書かれた、まだ読んでいない番号の答え（書かれた順）。問いの issue が無い
        （消された・移された）と分かったら、同じ止まりを新しい issue で問い直す
        （`_reask_gone`）。"""
        if item.issue is None:
            return []
        try:
            listed = self.ports.github.comments(item.issue)
        except IssueGone:
            self._reask_gone(ctx, item, card)
            return []
        found: list[tuple[str, int, str]] = []
        for comment in comments_after(listed, item.seen_comment):
            number = parse_answer(comment.body, choices=choices)
            if number is not None:
                found.append((comment.identifier, number, comment.created_at))
            item.seen_comment = comment.identifier
        return found

    def _reask_gone(self, ctx: _Context, item: OpenReason, card: CardState | None) -> None:
        """止まりの問いの issue が無い（消された・移された）: 同じ止まりの同じ問い（同じ理由・同じ
        答えの組）を新しい issue で出し直し、理由の issue の番号を置き換える（人間の決定「新しい
        issue で問い直す（推奨）」。人間の答えの記録 4ck の問い 4）。止まりは外さない。
        すべての止まりの理由で同じ扱い（merge で自動で外れる止まりも、外れるまでの間に人間が
        答えられるように）。作れなければ番号を残し、次の 1 歩でやり直す（ツールの失敗に
        数えない）。"""
        old = item.issue
        appendix = [
            f"問い直しの理由: 前の問いの issue #{old} が無い（消された・移された）。"
            "答えはこの issue に番号だけで書く"
        ]
        if item.reason in REPRO_STOPS and item.detail:
            appendix.append(item.detail)  # 判定の名前か、落ちた検査（最初の問いと同じ行）
        if item.reason == "MERGE_STALLED":
            causes = (
                card.checks.get("merge_stalled_prs", [])
                if card is not None
                else ctx.state.merge_stalled_prs
            )
            if causes:
                appendix.append(f"原因の PR: {'、'.join(f'#{int(n)}' for n in causes)}")
        if item.reason == "AMBIGUOUS_RULE" and card is not None:
            # 分析役の理由の識別子と足りない部品の文も、最初の問いと同じ行で出し直す（D49 実装
            # PR 2 の選択 3）。記録の無い古い状態では、理由の識別子の行だけになる。
            missing = card.checks.get(_MISSING_COMPONENT_CHECK)
            appendix += missing_component_lines(
                item.detail, missing if isinstance(missing, str) else None
            )
        question = BOUNDARY_QUESTION if item.hold else None
        if item.reason == "CONVERSION_STALE" and item.detail:
            question = item.detail  # 原因の種類ごとの文（最初の問いと同じ文）
        try:
            issue = self._ask(
                ctx,
                item.reason,
                card,
                item.detail,
                question=question,
                appendix=appendix,
                variant=item.variant,
                new_stop=False,
            )
        except ToolFailure as exc:
            ctx.notes.append(f"消えた止まりの issue #{old} を問い直せない（次の 1 歩で）: {exc}")
            return
        item.issue, item.seen_comment, item.answer = issue, None, None
        self.events.add(
            ctx.now,
            "stop_reasked",
            reason=item.reason,
            card=card.card_id if card is not None else None,
            old_issue=old,
            issue=issue,
        )
        ctx.notes.append(f"止まりの issue #{old} が無い: {item.reason} を #{issue} で問い直した")

    def _answers(self, ctx: _Context) -> None:
        for item in list(ctx.state.reasons):
            options = options_for(item.reason, variant=item.variant)
            if not options:
                continue  # 答えを求めない理由（`MAIN_CI_FAILED`）: 知らせのコメントを読まない
            for _, number, at in self._new_answers(ctx, item, len(options)):
                ctx.state.last_human_answer_at = at
                item.answer = number
                if self._apply_global(ctx, item, options[number - 1].action):
                    break
        for card in ctx.cards.values():
            for item in list(card.reasons):
                options = options_for(item.reason, version=card.version, variant=item.variant)
                done = item.seen_comment  # 当て終えた最後の書き込み
                answers = self._new_answers(ctx, item, len(options), card)
                read = item.seen_comment  # 読んだ最後の書き込み
                for comment, number, at in answers:
                    if _before_repro_mark(card, item, comment, number):
                        done = comment
                        continue  # 書き足しより前の「3」（仮置き 12）・もう当てた「1」「2」
                    ctx.state.last_human_answer_at = at
                    item.answer = number
                    item.seen_comment = comment  # 当てている間は、その答えを指す（`_told_after`）
                    try:
                        moved = self._apply_card(ctx, card, item, options[number - 1].action)
                    except _AnswerUnsettled as exc:
                        # この答えから先を読んでいないことに戻し、次の 1 歩で当て直す。
                        ctx.notes.append(f"{card.card_id}: 答えを当て直す（次の 1 歩）: {exc}")
                        item.seen_comment = done
                        break
                    if item.seen_comment == comment:  # 当てる間に問い直していれば触らない
                        item.seen_comment = read
                    if moved:
                        break
                    done = comment

    def _apply_global(self, ctx: _Context, item: OpenReason, action: Action) -> bool:
        """全体の理由への答え（D25 §4.7 の表）。状態が動いたら `True`。"""
        if action is Action.KEEP:
            return False
        if action is Action.RETRY_MERGE:
            # 止まりは残し、並びの PR の時計を消す（D33 §3.7 の 2）。
            self._retry_merge(ctx, item, ctx.state.merge_stalled_prs)
            return True
        if action is Action.CLOSE_CARDS_PR:
            return self._close_stalled_cards_pr(ctx)
        if action is Action.RESET_FAILURES:
            # 失敗の連続の数を全部 0 に戻し、落ちた発想役のカードの PR の並びも空にする（D25 §4.7、
            # D32 の仮置き 12）。
            ctx.state.clear_failures()
        elif action is Action.RESET_REJECTS:
            ctx.state.reject_streak = 0
        elif action is Action.RESET_STAGE_FAILURES:
            self.stage_store.save_streak(LaunchStreak())
        elif action is Action.RECHECK_DISK:
            # 起動の前の検査と同じ式で確かめる（D32 の仮置き 19）。
            if not self._disk_enough_for_head(ctx):
                return False
        elif action is Action.IDEATE_ONCE:
            ctx.state.ideator["extra"] = 1
        elif action is Action.END_CARD_AND_RESUME and item.card in ctx.cards:
            self._begin_end(ctx, ctx.cards[item.card], item.reason)
        elif (
            action is Action.RESUME
            and item.reason == "TOOL_FAILURE_GLOBAL"
            and not self._preconditions_ok(ctx)
        ):
            # 前提（包みが PR-B の後・研究ポリシーの現行が第 5 版）がそろうまでは外さない
            # （答えで安全側の検査を飛ばさない。そろえば自動の検査でも外れる）。
            return False
        self._release_global(ctx, item.reason)
        return True

    def _apply_card(self, ctx: _Context, card: CardState, item: OpenReason, action: Action) -> bool:
        """カードの理由への答え（D25 §4.7 の表の右端の列）。状態が動いたら `True`。"""
        identifier = item.reason
        if action is Action.KEEP:
            return False
        if action is Action.RETRY_MERGE:
            self._retry_merge(ctx, item, card.checks.get("merge_stalled_prs", []))
            return True
        if action in {Action.END_CARD, Action.END_RUN}:
            return self._begin_end(ctx, card, identifier)
        if action is Action.RESUME_RUN:
            run = card.run or {}
            pid = run.get("run_pid")
            if isinstance(pid, int):
                self.ports.procs.signal_group(pid, signal.SIGCONT)
            paused_since = run.get("paused_since")
            if paused_since:
                active = self._active_seconds(card, ctx.now)
                run["paused_seconds"] = int(run.get("paused_seconds", 0)) + int(
                    (ctx.now - parse_time(paused_since)).total_seconds()
                )
                run["paused_since"] = None
                run["limit_seconds"] = active + int(run["estimate_seconds"])
            card.run = run
            if item.issue is not None:
                self.ports.github.close_issue(item.issue)
            card.reasons.remove(item)
            # 他の理由（遅れて届いた再現の不一致など）は集合に残り、run の終わりの後に
            # 止まる（T16）。
            card.phase = CardPhase.C4.name
            return True
        if action is Action.OTHER_CHANGE:
            if identifier == "CONVERSION_STALE" and card.version >= 3:
                return False
            if identifier == "AMBIGUOUS_RULE" and card.return_phase != CardPhase.C7.name:
                return False  # 分析・改善の段で止まったときだけ選べる
            rejected = card.checks.get(_REJECTED_CHANGE_CHECK)
            if isinstance(rejected, dict) and rejected.get("reason") == identifier:
                card.redo_note = f"{identifier}: 前の変更の提案は規則で決められなかった"
            else:
                # この止まりで退けた提案が無い（前の止まりの提案を渡さない）。
                card.checks.pop(_REJECTED_CHANGE_CHECK, None)
                card.redo_note = identifier
            self._discard_worker(card)
            card.checks.pop("pending_change", None)
            self._release_card(ctx, card, identifier, to=CardPhase.C7.name)
            return True
        if action is Action.RERUN_SAME_VERSION:
            return self._rerun_same_version(ctx, card, identifier)
        if action is Action.REFLECT_HELD:
            # 残したエージェントの出力で反映し直す（D37 §5.3.6 の A）。段に戻ると `_restore_held` が
            # 計画を作り直し、エージェントを起動せずに出力を反映する。
            if not isinstance(card.checks.get("held_worker"), dict):
                return False
            self._release_card(ctx, card, identifier)
            return True
        if action is Action.TAKE_FIRST_REPRO:
            return self._take_first_repro(ctx, card, item)
        if action is Action.REDO_REPRO:
            return self._redo_repro(ctx, card, item)
        if action is Action.REDO_STAGE:
            card.retries.pop(identifier, None)
            card.retries.pop("reproduce_lost", None)
            self._discard_worker(card)
            card.checks.pop("pending_change", None)
            self._release_card(ctx, card, identifier)
            return True
        if action is Action.LEDGER_REDO:
            # 落ちた要求の種類（実行記録・審査の行・途中で止まった run の行）と版を保ち、
            # 止まる前の段へ戻す（審査の行なら C10 に戻り、入った後に審査の結果に従う）。
            failed = card.checks.pop("failed_exec", None) or {}
            purpose = str(failed.get("purpose") or "run")
            version = int(failed.get("version") or card.version)
            self._release_card(ctx, card, identifier)
            self._request_exec(ctx, card, purpose, version=version)
            return True
        if action is Action.REWRITE_REPORT:
            card.verifier_failures = 0
            # 片づけ済みの保存先の記録はディスクの事実なので残す（D32 の仮置き 20）。
            card.checks = {key: card.checks[key] for key in _DISK_RECORDS if key in card.checks}
            self._discard_worker(card)
            self._release_card(ctx, card, identifier, to=CardPhase.C8.name)
            return True
        if action is Action.REDO_REVIEW:
            card.procs.pop("review", None)
            card.retries.pop("REVIEW_FAILED", None)
            if "review" not in card.reservations:
                card.reservations.append("review")
            self._release_card(ctx, card, identifier, to=CardPhase.C10.name)
            return True
        if action is Action.RECHECK:
            card.procs.pop("fix", None)
            card.main_wait_since = None
            if (
                identifier in {"MAIN_CHECKOUT_NOT_READY", "PENDING_JUDGMENT_NOT_CLEAR"}
                and not card.checks.get("final_merged")
                and card.procs.get("final") is None
                and "final" not in card.reservations
                and not self._final_consumed_on_origin(ctx, card)
            ):
                # 最終検証の起動の前に止まった（予約は外してある）: 予約を戻して確かめ直す。
                card.reservations.append("final")
            self._release_card(ctx, card, identifier)
            return True
        if action is Action.FINAL_RECOVERED:
            info = card.executions.get(str(card.version), {})
            data = self._main_final_ledger()
            if not has_candidate_row(
                data, str(info.get("experiment_id")), int(info.get("execution", 0))
            ):
                return False
            card.checks["final_recovered"] = True
            self._release_card(ctx, card, identifier, to=CardPhase.C12.name)
            return True
        if action is Action.FINAL_RESTART:
            if self._final_consumed_on_origin(ctx, card):
                return False
            card.procs.pop("final", None)
            if "final" not in card.reservations:
                card.reservations.append("final")
            self._release_card(ctx, card, identifier, to=CardPhase.C12.name)
            return True
        if action is Action.RESUME_WAITING:
            # 人間が止めた起動待ちのカードの「続ける」（D38 の仮置き 4）: この理由だけを外し、集合が
            # 空なら止まる前の段（C3）へ戻す（T39）。「止まった段を最初からやり直す」と違い、再現の
            # 再試行の印などは消さない。
            self._release_card(ctx, card, identifier)
            return True
        return False

    # --- 自動で解ける理由（D25 §4.7 の「自動」） ------------------------------------------

    def _auto_checks(self, ctx: _Context) -> None:
        state = ctx.state
        tool = state.find_reason("TOOL_FAILURE_GLOBAL")
        # エージェントの境目の破れの停止（`hold`）は、前提がそろっていても自動では外さない
        # （決定 245）。
        if tool is not None and not tool.hold and self._preconditions_ok(ctx):
            self._release_global(ctx, "TOOL_FAILURE_GLOBAL")
        if state.find_reason("DISK_LOW") is not None and self._disk_enough_for_head(ctx):
            # 解除も起動の前の検査と同じ式（先頭の待ちに当てる。D32 の仮置き 19）。
            self._release_global(ctx, "DISK_LOW")
        if state.find_reason("QUEUE_EMPTY") is not None and queued_cards(self._view(ctx)):
            self._release_global(ctx, "QUEUE_EMPTY")
        budget = state.find_reason("CLOUD_BUDGET")
        if budget is not None and month_of(parse_time(budget.opened_at)) != month_of(ctx.now):
            # 月の費用の数えは月ごと: 翌月の 1 日（UTC）に自動で外す（D37 §5.6）。
            self._release_global(ctx, "CLOUD_BUDGET")
        if state.find_reason("LEDGER_CHECK_FAILED") is not None:
            pending = any(
                card.find_reason("LEDGER_CHECK_FAILED") is not None for card in ctx.cards.values()
            )
            dirty = [p for p in self.ports.git.exec_dirty_paths() if p in _LEDGER_FILES]
            if (
                not pending
                and not dirty
                and state.exec_pr is None
                and state.exec_sending is None
                and self._ledger_quiet()
                and not self._ledger_mirror_broken()
            ):
                self._release_global(ctx, "LEDGER_CHECK_FAILED")
        self._read_stalled_orphans(ctx)
        for card in ctx.cards.values():
            self._merge_stopped_card_pr(ctx, card)
            ids = card.reason_ids()
            causes = [int(item) for item in card.checks.get("ci_failed_prs", [])]
            if "CI_FAILED" in ids and causes:
                # 止まる原因になった PR（定型 PR・実行記録の PR・固定の記録の PR のどれでも）が、
                # すべて（直されて・開き直されて）merge された: 外して止まる前の段へ戻す（T39）。
                if all(self._pr_status(ctx, number).state is PrState.MERGED for number in causes):
                    card.checks.pop("ci_failed_prs", None)
                    self._release_card(ctx, card, "CI_FAILED")
            if "FIXATION_TOOL_MISSING" in ids and self.ports.evaluation.fix_available():
                self._release_card(ctx, card, "FIXATION_TOOL_MISSING", to=CardPhase.C11.name)
            if (
                "REVIEW_NEEDS_DECLARATION" in ids
                and not self.ports.evaluation.declaration_required()
            ):
                card.procs.pop("review", None)
                if "review" not in card.reservations and card.return_phase == CardPhase.C10.name:
                    card.reservations.append("review")
                self._release_card(ctx, card, "REVIEW_NEEDS_DECLARATION")
            if "LEDGER_CHECK_FAILED" in ids and card.checks.get("ledger_committed"):
                self._release_card(ctx, card, "LEDGER_CHECK_FAILED")

    def _merge_stopped_card_pr(self, ctx: _Context, card: CardState) -> None:
        """止まっている（C13）カードの待ちの枠の PR にも merge を頼む（D33 §3.2 の 1、仮置き 10・
        決定 12）。自動 merge をやめたので、頼む者がいないと `CI_FAILED` の自動の外し（原因の PR
        の merge）が働かない。止まりの段は PR を読まないので、ここで読む。「このカードを終える」
        の途中（`ending`）のカードには頼まない（その PR は閉じる）。"""
        pull = card.pr
        if (
            _phase(card) is not CardPhase.C13
            or pull is None
            or card.ending is not None
            or pull.get("kind") not in _MERGE_KINDS
        ):
            return
        number = int(pull["number"])
        try:
            status = self._pr_status(ctx, number)
            status = self._request_merge(ctx, number, status)
            # 止まっているカードの枠の PR にも時計を当てる（CI_FAILED の後に直って合格したが入らない
            # #210 の型は、合格なのに merge されない止まりも足す。D33 の仮置き 10）。
            if card.pr is pull:
                self._watch_merge(ctx, pull, number, status, kind=str(pull["kind"]), card=card)
        except ToolFailure as exc:
            ctx.notes.append(f"{card.card_id}: 止まりの間の PR #{number} を読めない: {exc}")

    def _read_stalled_orphans(self, ctx: _Context) -> None:
        """止まりの並びにあるが待ちの枠に無い PR（枠を外した後に Voyager Research Engine が
        止まったなど）も 1 歩ごとに読み、merge・閉じたのを見れば並びから外す（D33 の仮置き 9。
        枠の PR は各段が読む）。"""
        live = {int(pull["number"]) for pull in self._slots(ctx)}
        listed = list(ctx.state.merge_stalled_prs)
        for card in ctx.cards.values():
            listed += [int(n) for n in card.checks.get("merge_stalled_prs", [])]
        for number in dict.fromkeys(listed):
            if number in live:
                continue
            try:
                self._pr_status(ctx, number)
            except ToolFailure as exc:
                ctx.notes.append(f"止まりの原因の PR #{number} を読めない: {exc}")
        self._settle_stalls(ctx)

    def _preconditions_ok(self, ctx: _Context) -> bool:
        if not self.ports.wrapper.contract().ready:
            return False
        try:
            return select_policy(self._view(ctx)).version >= self.policy_floor
        except ToolFailure:
            return False

    # --- 人間の割り込み（g4） ---------------------------------------------------------------

    def _pause_request(self, ctx: _Context) -> None:
        """週の要約の issue に「止めて」だけのコメントがあれば `HUMAN_PAUSE`（本 PR の仮置き）。
        「止めて <カードの識別子>」だけのコメントは、そのカード 1 枚の止まり（`_card_stop_request`。
        D38）。どちらも書かれた順に当てる。"""
        state = ctx.state
        if state.weekly_issue is None:
            return
        try:
            listed = self.ports.github.comments(state.weekly_issue)
        except IssueGone:
            # 週の要約の issue は止まりの問いではないので出し直さない（「止めて」は無いと読む。
            # 次の週の要約は今の作りのまま。後片付けの PR の仮置き）。
            return
        for comment in comments_after(listed, state.weekly_seen_comment):
            state.weekly_seen_comment = comment.identifier
            if comment.body.strip() == "止めて":
                state.last_human_answer_at = comment.created_at
                self._stop_global(ctx, "HUMAN_PAUSE")
            else:
                self._card_stop_request(ctx, comment.body, comment.created_at)

    def _card_stop_request(self, ctx: _Context, body: str, at: str) -> None:
        """本文が「止めて」・空白・カードの識別子 1 つだけのコメント（D38 の決定 1・仮置き 2）。
        起動待ち（C3）で、そのカードの再現が実行中でなく run の起動の途中の印も無ければ、その
        カードだけを止めて問う（T42 → C13。理由 `HUMAN_CARD_STOP`。D38 の決定 2）。
        事前スクリーニング待ち（CS1）も、事前スクリーニングの起動の途中の印が無ければ同じに
        止めて問う（TS8。決定 D46-P16）。分析中（C7）も、再現と分析役が実行中でなければ同じに
        止めて問う（T43。D38 第13節）。段の比較中（CT）も、段・表・レポートの作り直しが実行中で
        なければ同じ（T44。D45 §22 の 51）。全体の停止の間も受け付ける（D38 の仮置き 7）。
        対象はカードだけ。同じ並びに持つ比較の基準の試み（D45 実装 A-2）の識別子には、この命令では
        止められないと返し、試みは続ける（止めると、問いを立てずに失敗 1 回と数えてしまう）。
        受け付けないときは状態を変えず、週の要約の issue に理由を 1 行返す（D38 の仮置き 3。
        読んだ印は呼び出し側が進めたので、同じコメントには 1 回だけ）。
        ほかの形のコメントは読まない。"""
        words = body.split()
        if len(words) != 2 or words[0] != "止めて":
            return
        card_id = words[1]
        ctx.state.last_human_answer_at = at
        card = ctx.cards.get(card_id)
        if card is not None and _is_baseline(card):
            reply = f"{card_id} は比較の基準の試みなので、この命令では止められない"
        elif card is None:
            reply = (
                f"{card_id} は Voyager Research Engine の状態に無い"
                "（取り出し前のカードは普通の PR で仮説カードキューから外す）"
            )
        elif card.ending is not None:
            reply = f"{card_id} は既に終える途中"
        elif _phase(card) is CardPhase.C3:
            run = card.run or {}
            if card.procs.get("reproduce") is not None:
                reply = f"{card_id} は再現の途中。終わってからもう一度書く"
            elif run.get("launching_at") and run.get("version") == card.version:
                reply = f"{card_id} は run の起動の途中。終わってからもう一度書く"
            else:
                self._stop_card(ctx, card, "HUMAN_CARD_STOP", "週の要約の issue の「止めて」")
                return
        elif _phase(card) is CardPhase.CS1:
            # 事前スクリーニング待ち（決定 D46-P16、D46 §8.3 の CS1 の e22）: 起動の途中の印が
            # 無ければ止めて問う（TS8。止まる前の段は CS1）。
            if card.procs.get("screening") is not None:
                reply = f"{card_id} は事前スクリーニングの起動の途中。終わってからもう一度書く"
            else:
                self._stop_card(ctx, card, "HUMAN_CARD_STOP", "週の要約の issue の「止めて」")
                return
        elif _phase(card) is CardPhase.C7:
            # 分析中（D38 第13節）: 実行中の物は途中で止めない。無ければ止めて問う
            # （T43。止まる前の段は C7）。
            if card.procs.get("reproduce") is not None:
                reply = f"{card_id} は再現の途中。終わってからもう一度書く"
            elif card.procs.get("worker") is not None:
                reply = f"{card_id} は分析役が実行中。終わってからもう一度書く"
            else:
                self._stop_card(ctx, card, "HUMAN_CARD_STOP", "週の要約の issue の「止めて」")
                return
        elif _phase(card) is CardPhase.CT:
            # 段の比較中（D45 §22 の 51）: 分析中と同じ。実行中の段・表・レポートの作り直しは途中で
            # 止めない。無ければ止めて問う（T44。止まる前の段は CT）。
            running = next(
                (_STAGE_WORDS[name] for name in _STAGE_PROCS if name in card.procs), None
            )
            if card.procs.get("reproduce") is not None:
                reply = f"{card_id} は再現の途中。終わってからもう一度書く"
            elif running is not None:
                reply = (
                    f"{card_id} は段の比較の{running}が実行中。終わってからもう一度書く"
                    "（次の段を始めさせないなら、先に全体の停止）"
                )
            else:
                self._stop_card(ctx, card, "HUMAN_CARD_STOP", "週の要約の issue の「止めて」")
                return
        elif _phase(card) is CardPhase.CS2:
            reply = (
                f"{card_id} は事前スクリーニングが実行中。"
                "終わって起動待ちに入ってから、もう一度書く"
            )
        elif _phase(card) in {CardPhase.C4, CardPhase.C5}:
            reply = (
                f"{card_id} は run が実行中。止めるなら全体の停止か、"
                "見積りの 2 倍の一時停止の問いで"
            )
        elif _phase(card) is CardPhase.C13:
            own = card.find_reason("HUMAN_CARD_STOP")
            if own is not None:
                reply = f"{card_id} は既に受け付けた。問い #{own.issue} に答える"
            else:
                asked = "、".join(f"#{item.issue}" for item in card.reasons if item.issue)
                reply = f"{card_id} は既に止まっている" + (
                    f"。その止まりの問い {asked} に「このカードを終える」の番号で答える"
                    if asked
                    else ""
                )
        elif _phase(card) is CardPhase.C14:
            reply = f"{card_id} は既に終わっている"
        else:
            reply = f"{card_id} は今の段（{CardPhase[card.phase].value}）では受け付けない"
        ctx.notes.append(f"「止めて {card_id}」を受け付けない: {reply}")
        if ctx.state.weekly_issue is None:
            return
        try:
            self.ports.github.comment(ctx.state.weekly_issue, reply)
        except ToolFailure as exc:
            ctx.notes.append(f"週の要約の issue に返せない: {exc}")

    # --- カードの段 -----------------------------------------------------------------------

    def _advance(self, ctx: _Context, card: CardState) -> None:
        handlers: dict[CardPhase, Callable[[_Context, CardState], None]] = {
            CardPhase.C1: self._c1_screen,
            CardPhase.C2: self._c2_prereg_pr,
            CardPhase.CS1: self._cs1_screening_wait,
            CardPhase.CS2: self._cs2_screening,
            CardPhase.C3: self._c3_waiting,
            CardPhase.C4: self._c4_running,
            CardPhase.C5: self._c5_paused,
            CardPhase.CT: self._ct_stages,
            CardPhase.C7: self._c7_analysis,
            CardPhase.C8: self._c8_report,
            CardPhase.C9: self._c9_verify,
            CardPhase.C10: self._c10_review,
            CardPhase.C11: self._c11_fix,
            CardPhase.C12: self._c12_final,
            CardPhase.C14: self._c14_done,
        }
        if _is_baseline(card):
            # 比較の基準の試み（D45 実装 A-2）: 段 1 は基準の定義からの事前登録の生成。記録の PR の
            # 後は終わり（分析・報告・審査・最終検証に進めない。通知 A2-N3）。
            handlers = {
                CardPhase.C1: self._baseline_prereg,
                CardPhase.C2: self._c2_prereg_pr,
                CardPhase.C3: self._c3_waiting,
                CardPhase.C4: self._c4_running,
                CardPhase.C5: self._c5_paused,
                CardPhase.C14: self._c14_done,
            }
        try:
            # AWS のカードの外の仕事（審査・再現・関門のレポート）の印を読み、終わった仕事の終了
            # コードを処理の状態のディレクトリに書く（D37 §5.8。以後はいまの読み方のまま）。
            self._cloud_poll_procs(ctx, card)
            told = True
            if not _finished(card):
                # 終わったカードは、終わりの PR が開いているか、別の理由で止まっていてこの段を
                # 通っても、進行中の読み方をしない（D56 §5.7。Mac は `_poll_finished_repro`、AWS は
                # 終わりを拾わない）。
                told = self._poll_repro(ctx, card)
            # 前の 1 歩がコミットの後に送れなかった PR を先に送る（送れるまで段を進めない）。
            self._flush(ctx, card)
            if card.ending is not None:
                self._finish_end(ctx, card, told=told)
                self._flush(ctx, card)
                return
            self._reconcile(ctx, card)
            for _ in range(6):
                before = card.phase
                handler = handlers.get(_phase(card))
                if handler is not None:
                    handler(ctx, card)
                self._flush(ctx, card)
                self._settle(ctx, card)
                if card.phase == before:
                    break
        except VersionDirConflict as exc:
            # 版のディレクトリの正本が記録のままでも計画を済ませた姿でもない（書き手が 1 者の規則が
            # 崩れた疑い）: 正本を変えずに止め、停止に残す（D37 §5.3.3・§5.6）。
            self._stop_card(ctx, card, "VERSION_DIR_CONFLICT", str(exc))
        except (StoreUnavailable, CloudUnavailable) as exc:
            # S3・EC2 に届かない: AWS のカードは 6 時間まで「変化なし」で待ち、超えたらツールの失敗
            # （D37 §5.3.5・§5.8 の e11、仮置き 19）。Mac のカードはいまのツールの失敗のまま。
            # 場所の記録を読めないカードは、いまの Mac のカードと同じツールの失敗にする（この
            # 受け手の中で失敗して 1 歩を落とさない。D40 §8.7 の D2 a）。
            if self._place(ctx, card) == PLACE_AWS:
                self._cloud_unreachable(ctx, card, str(exc))
            else:
                self._tool_failure(ctx, card, str(exc))
        except ToolFailure as exc:
            # git・gh・コマンドの一時の失敗: このカードのツールの失敗として数える（T4・
            # D25 §4.6.1）。
            self._tool_failure(ctx, card, str(exc))
        finally:
            # 外に作った PR・プロセスを状態に残す（次の 1 歩で同じものを作り直さない）。
            self.store.save_card(card)

    def _reconcile(self, ctx: _Context, card: CardState) -> None:
        """空きを待つ予約を、カードの状態から照らし合わせて戻す（D25 §2.4 の照合）。

        予約は起動の直前・止まる前に外すので、止まった後に外れた（答え・自動の検査で戻った）
        段では、予約も処理も無いまま待ち続けうる（Codex 3 巡目の指摘 3 と同じ型）。予約が要る
        状態は次のとおりで、処理も予約も途中の記録も無ければ予約を戻す:

        - 審査（C10）: 審査の結果がまだ無い。
        - 最終検証（C12）: 消費の前（記録の PR・送信待ち・merge の印・メインの worktree と origin の
          台帳の行のどれも無い）。消費の後に起動し直すと二重の消費になるので、どれか 1 つでも
          あれば戻さない。
        - 元の実験の再現: 版 1 の実行記録が入り（`repro_wanted`）、結果がまだ無い。未解除の止まりが
          1 つでもある間は戻さない（次の版の計算中は止まりがあっても段が変わらないので、人間が
          答える前に再現がまた始まってしまう。D56 §5.3、仮置き 14）。
        """
        phase = _phase(card)
        if phase in {CardPhase.C13, CardPhase.C14}:
            return
        reserved = card.reservations
        if (
            phase is CardPhase.C10
            and card.review is None
            and "review" not in card.procs
            and "review" not in reserved
        ):
            reserved.append("review")
        if (
            phase is CardPhase.C12
            and "final" not in card.procs
            and "final" not in reserved
            and not self._final_in_flight(ctx, card)
            and not self._final_consumed_on_origin(ctx, card)
        ):
            reserved.append("final")
        if (
            card.checks.get("repro_wanted")
            and card.repro is None
            and not card.reasons
            and "reproduce" not in card.procs
            and "reproduce" not in reserved
        ):
            reserved.append("reproduce")

    # C1 検査中（T1〜T4）

    def _c1_screen(self, ctx: _Context, card: CardState) -> None:
        view = self._view(ctx)
        queue_path = card_path("queue", card.card_id)
        raw = view.read(queue_path)
        if raw is None:
            self._tool_failure(ctx, card, f"{queue_path} が origin/main に無い")
            return
        card.card_sha256 = _sha(raw)
        try:
            screening = screen_card(view, raw, path=queue_path)
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        if screening.card is not None:
            card.symbol = screening.card.symbol
            card.experiment = screening.card.experiment_id
        if not screening.passed or screening.prereg is None or screening.verification is None:
            self._reject(ctx, card, screening.reason or CARD_PREREG_REJECTED, source="queue")
            return
        try:
            checks = self.ports.evaluation.prepare(self.paths.exec_worktree, screening.verification)
        except PrepareFailed:
            self._reject(ctx, card, CARD_PREREG_REJECTED, source="queue")
            return
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        prereg = screening.prereg
        files: dict[str, bytes | None] = dict(prereg.files)
        files[prereg_note_path(card.card_id, 1)] = prereg_note(
            prereg, checks, screening=self._screening_copy(card)
        )
        files[card_path("taken", card.card_id)] = raw
        files[queue_path] = None
        self._queue_pr(
            ctx,
            card,
            files,
            prereg_pull(
                card=card.card_id,
                version=1,
                experiment=prereg.experiment_id,
                at=format_time(ctx.now),
                trials=prereg.trial_count,
                files={path: body for path, body in files.items() if body is not None},
            ),
            record={"kind": "prereg", "version": 1},
        )
        card.version = 1
        card.trial_counts["1"] = prereg.trial_count
        card.retries.pop("TOOL_FAILURE", None)
        card.phase = CardPhase.C2.name

    def _tool_failure(self, ctx: _Context, card: CardState, detail: str) -> None:
        """`TOOL_FAILURE`: 1 回目は同じ状態のまま次の 1 歩でやり直す（T4）。"""
        if self._retry_or_stop(ctx, card, "TOOL_FAILURE"):
            ctx.notes.append(f"{card.card_id}: ツールの失敗（やり直す）: {detail}")

    def _reject(self, ctx: _Context, card: CardState, identifier: str, *, source: str) -> None:
        """棄却の型（T3・T23・T25）: カードを done/ に移す定型 PR を作り、次のカードへ。

        PR のコミットを作ってから数える（コミットが作れずにやり直すとき、同じ棄却を 2 回数えない）。
        """
        self._open_done_pr(ctx, card, identifier, source=source)
        if identifier == CARD_PREREG_REJECTED:
            self._count_failure(ctx, FAIL_PREREG)
        card.outcome = identifier
        card.phase = CardPhase.C14.name
        self.events.add(ctx.now, "card_rejected", card=card.card_id, reason=identifier)
        ctx.state.reject_streak += 1
        self._after_done(ctx)
        if ctx.state.reject_streak >= 3:
            self._stop_global(ctx, "REJECT_THREE_IN_A_ROW")

    def _after_done(self, ctx: _Context) -> None:
        """カードが done/ に移った: 発想役を最大 1 回起動する予約（D25 §3.7 の (1)）。"""
        ctx.state.ideator["after_done"] = 1

    # C2 登録 PR 待ち（T5・T6）

    def _c2_prereg_pr(self, ctx: _Context, card: CardState) -> None:
        status = self._poll_pr(ctx, card)
        if status is None or status.state is not PrState.MERGED:
            return
        version = int(card.pr["version"]) if card.pr is not None else card.version
        # 版 1 で事前スクリーニングの対象なら、T5 の代わりに TS1（→ CS1）。取り出しの時点の設定を、
        # 保存したコミットから読み直してダイジェストで照合する（D46 §8.2。合わなければツールの
        # 失敗で、状態を変える前に止める）。
        target = (
            CardPhase.CS1
            if not _is_baseline(card) and version == 1 and self._screening_wanted(card)
            else CardPhase.C3
        )
        card.prereg_commits[str(version)] = status.merge_commit or ctx.origin
        card.pr = None
        if _is_baseline(card):
            # 基準の事前登録はカードの棄却・事前登録の失敗の数えに触れない（仮置き A2-Q4）。
            record = ctx.baselines.get(card.card_id)
            if record is not None:
                record.prereg_commit = card.prereg_commits[str(version)]
        else:
            ctx.state.reject_streak = 0
            self._clear_failure(ctx, FAIL_PREREG)
        card.phase = target.name

    def _poll_pr(self, ctx: _Context, card: CardState) -> PullStatus | None:
        """待っている PR の様子。CI が落ちたら 1 回だけ実行し直し、2 回目で停止（T6）。"""
        if card.pr is None:
            return None
        pull = card.pr
        number = int(pull["number"])
        status = self._pr_status(ctx, number)
        if pull.get("kind") in _MERGE_KINDS:
            status = self._request_merge(ctx, number, status)
            self._watch_merge(ctx, pull, number, status, kind=str(pull["kind"]), card=card)
        if status.state is PrState.OPEN and status.checks is Checks.FAIL:
            self._ci_failed(ctx, card, number)
        elif status.state is PrState.CLOSED:
            # 定型 PR が merge されずに閉じられた（人間か外の操作）。原因の特定は判断。
            self._ci_failed(ctx, card, number, closed=True, detail="定型 PR が閉じられた")
        return status

    def _ci_failed(
        self,
        ctx: _Context,
        card: CardState,
        number: int,
        *,
        closed: bool = False,
        detail: str = "",
        give_up: bool = False,
    ) -> None:
        """PR の CI の落ち（1 回だけ実行し直し、2 回目で停止。T6）か、merge されずに閉じられた
        （すぐに停止。仮置き 13）。止まる原因の PR を覚え、それが merge されたら自動で外す。
        `give_up` はカードの段の外の PR（実行記録）の再実行のツールの失敗の扱い
        （`_rerun_once`）。"""
        key = f"CI_FAILED:{number}"
        if not closed and self._rerun_once(ctx, card.retries, key, number, give_up=give_up):
            return
        causes = [int(item) for item in card.checks.get("ci_failed_prs", [])]
        if number not in causes:
            card.checks["ci_failed_prs"] = [*causes, number]
        self._stop_card(ctx, card, "CI_FAILED", detail)

    def _rerun_once(
        self,
        ctx: _Context,
        marks: dict[str, Any],
        key: str,
        number: int,
        *,
        give_up: bool = False,
    ) -> bool:
        """検査の落ちの 1 回目なら検査を実行し直して `True`（次の 1 歩で読み直す）。「1 回やった」の
        印（`marks[key]`）があれば `False`（2 回目の落ち。呼び手が止まる・閉じる）。
        Voyager Research Engine のすべての待ちの PR（カードの PR・実行記録・発想役のカード）がこれを
        通る（T6、D25 §5.3 の 5 の注記）。

        印は、再実行が受け付けられたときだけ書く（人間の決定「成功したときだけ数える
        （推奨）」。2026-12-02）。GitHub がはっきり拒んだ再実行は `rerun_checks` が失敗にしない
        ので、やったと数える（試み直しても同じ答えなので繰り返さない）。ツールの失敗（接続の
        失敗など）では印を書かずに失敗を呼び手へ返し、次の 1 歩でもう一度試みる。

        ツールの失敗が続くとき: カードの段（`give_up=False`）はカードのツールの失敗（T4。
        1 回やり直し、2 回目でカードの止まり）で人間に渡る。カードの段の外（`give_up=True`。
        段のツールの失敗は数えずに次の 1 歩でやり直すので、試みが尽きない）は、`RERUN_TOOL_TRIES`
        歩続いたら「1 回やった」とみなす（直す前と同じ動きに戻る。次の 1 歩も落ちなら止まる・
        閉じる。後片付けの PR の仮置き）。
        """
        if marks.get(key):
            return False
        tries = f"{key}:tool"
        try:
            self.ports.github.rerun_checks(number)
        except ToolFailure as exc:
            failed = int(marks.get(tries, 0)) + 1
            if not give_up or failed < RERUN_TOOL_TRIES:
                if give_up:
                    marks[tries] = failed
                raise
            ctx.notes.append(
                f"PR #{number} の検査の再実行が {failed} 歩続けてツールの失敗: "
                f"1 回やったとみなす（次の 1 歩も落ちなら止まる）: {exc}"
            )
        marks.pop(tries, None)
        marks[key] = 1
        return True

    # C3 起動待ち → C4（T7）は `_schedule` が行う。

    def _c3_waiting(self, ctx: _Context, card: CardState) -> None:
        """包みを呼んだ直後（状態を保存する前）に Voyager Research Engine が止まった run を引き取る
        （D25 §2.4 の照合）。包みは `launch.json` を書いた後に戻るので、印があれば起動し
        直さない。"""
        run = card.run or {}
        if not run.get("launching_at") or run.get("version") != card.version:
            return
        if self._aws(card):
            # 外の仕事: 起こした計算機の記録があれば引き取る（D37 §5.8 の e3。J0 のままなら
            # 起動の順で照合して起こし直す）。
            record = self._run_job(card)
            if record is not None and record.state != JobState.J0.name:
                self._adopt_run(card)
            return
        if read_run(self._run_dir(card)).launched:
            self._adopt_run(card)

    # --- 事前スクリーニング（D46 §8.2・§8.3。実装 PR 4。CS1・CS2 と遷移 TS1〜TS9） ---------------

    def _screening_copy(self, card: CardState) -> dict[str, Any] | None:
        """版 1 の事前登録の注記に入れる事前スクリーニングの設定の写し（D46 §8.2）。取り出しの時点の
        設定の記録が無いカードは `None`。保存したコミットから読み直して照合する（合わなければ
        `ToolFailure`）。"""
        record = (card.screening or {}).get("config")
        if not isinstance(record, dict) or _is_baseline(card):
            return None
        settings = settings_at(self.ports.git.snapshot(str(record["commit"])), record)
        return prereg_copy(record, settings)

    def _screening_wanted(self, card: CardState) -> bool:
        """TS1 の条件のうち設定の部分: 取り出しの時点の設定があり、事前スクリーニングが有効か。
        事前スクリーニングの版を状態に写す（起動のときにコマンドへ渡す）。
        照合が合わなければ `ToolFailure`。"""
        info = card.screening
        record = (info or {}).get("config")
        if info is None or not isinstance(record, dict):
            return False
        settings = settings_at(self.ports.git.snapshot(str(record["commit"])), record)
        info["version"] = settings.screening_version
        return settings.enabled

    def _screening_base(self, card: CardState) -> Path:
        """事前スクリーニングの保存先（試みごとの保存先 `attempts/<試みの番号>/` の親）。

        版 1 の版のディレクトリが手元にあるカード（Mac のカード）は、版の保存先
        `runs/experiments/<実験>/v1/screening/`（決定 D46-P17・D46-L2）で、正常に終わった試みの
        成果物の写しもここに置く。手元に無いカード（AWS のカード。正本は研究の保存先）は、
        事前スクリーニングのプロセスが Mac で実行されるので、試みごとの保存先を
        Voyager Research Engine の保存先 `runs/runner/screening/<カード>/` に残す（成果物の写しは
        研究の保存先の版の保存先。決定 D46-M1 = A）。カードの場所の記録が
        読めなければ `ToolFailure`（呼び手の段はいまどおり、場所の読めないカードを起動しない）。"""
        local = self.stores.version_dir(card.card_id, card.experiment, 1).local_path()
        if local is None:
            return self.paths.screening_dir(card.card_id)
        return local / SCREENING_DIR

    def _screening_reflect_plan(self, card: CardState) -> Path:
        """AWS のカードの事前スクリーニングの成果物を研究の保存先に反映する計画の保存先
        （D37 §5.3.3。Mac の Voyager Research Engine の反映の計画は `runs/runner/state/cloud/` の
        中）。"""
        return self.paths.cloud_dir / "reflect" / f"{card.card_id}--screening.json"

    def _place_screening_result(self, card: CardState, attempt_dir: Path) -> None:
        """es1 の試みの成果物 `screening.json`・`screening.md` を、版の保存先の `screening/` に置く
        （D46 §8.2 の「試みごとの置き場」の最後）。今の試みの保存先の物だけを写す（前の試みの
        成果物が採用される道は無い）。

        - 版 1 の版のディレクトリが手元にあるカード（Mac のカード）: その試みの事前スクリーニングの
          保存先（試みごとの保存先の親の親。起動の時に `_screening_base` で決めた所）に写す。
        - 手元に無いカード（AWS のカード。決定 D46-M1 = A）: 研究の保存先（S3）の版の保存先に、
          分析役の分析メモと同じ反映の規則（記録 → 計画 → 反映。D37 §5.3.3）で書く。書く前に、
          同じ名前の物が別の中身で既にあれば、何も書かずに `VersionDirConflict`（カードを
          `VERSION_DIR_CONFLICT` で止める。決定 D46-M2 = A）。届かなければ `StoreUnavailable`
          （6 時間まで事前スクリーニング中のまま 1 歩ごとに書き直し、超えたらツールの失敗でカードを
          止める。D37 §5.3.5。決定 D46-M2 = A）。どちらも状態を変える前に起きるので、
          事前スクリーニングは実行し直さない（止まりの答えの後は事前スクリーニング中に戻り、
          同じ試みの成果物を書き直す）。

        手元のファイル（Mac のカードの写し・AWS のカードの計画）を書けなければ `OSError`。呼び手
        （`_screening_done`）がツールの失敗にする（決定 D46-U1）。
        """
        target = self.stores.version_dir(card.card_id, card.experiment, 1)
        if target.local_path() is not None:
            base = attempt_dir.parent.parent
            for name in (ARTIFACT_JSON, ARTIFACT_MD):
                source = attempt_dir / name
                if source.is_file():
                    _copy_whole(source, base / name)
            return
        files: dict[str, bytes] = {}
        for name in (ARTIFACT_JSON, ARTIFACT_MD):
            source = attempt_dir / name
            if source.is_file():
                files[f"{SCREENING_DIR}/{name}"] = source.read_bytes()
        differ: list[str] = []
        for name, data in files.items():
            found = target.info(name)
            if found is None:
                continue
            digest = found.sha256
            if digest is None:
                stored = target.read(name)
                digest = None if stored is None else _sha(stored)
            if digest is not None and digest != _sha(data):
                differ.append(name)
        if differ:
            raise VersionDirConflict(
                differ,
                "（事前スクリーニングの結果の保存先に、別の中身の物が既にある。何も書いていない）",
            )
        reflect_files(target, files, self._screening_reflect_plan(card))

    def _launch_screening(self, ctx: _Context, card: CardState) -> None:
        """事前スクリーニングを起動する（TS2: CS1 → CS2）。

        起動の途中の印（`procs["screening"]`。PID はまだ無い）を状態に保存してから、今の試みの
        保存先に起動の記録を排他に作り、作れたときだけ包みを呼ぶ（同じ試みで 2 つ起こさない）。
        包みを呼んだ後・保存の前に Voyager Research Engine が止まっても、次の 1 歩が起動の記録と
        包みの `pid.txt` から引き取る（`_cs1_screening_wait`）。
        """
        info = card.screening
        if info is None:
            # 事前スクリーニングの記録が無いのに事前スクリーニング待ちにいる（状態のファイルの
            # 食い違い）: 研究を止めず、事前スクリーニングなしで起動待ちへ進める（決定 D46-P14
            # 「前さばきの不具合で研究を止めない」）。
            card.screening = {"config": None, "attempts": 0, "failures": []}
            self._skip_screening(ctx, card, "事前スクリーニングの記録が状態に無い", key="no-record")
            return
        failures = info.get("failures") or []
        if len(failures) >= 2:
            # 起動できなかった 2 回目の後、事前スクリーニングなしで進む知らせを書けていない: 起動し
            # 直さずに知らせから続ける（決定 D46-L10・D46-U1）。
            last = failures[-1]
            self._skip_screening(
                ctx, card, _failed_twice(len(failures), last["detail"]), key=str(last["attempt"])
            )
            return
        if not self._exec_ready(ctx):
            return
        prereg = card.prereg_commits.get("1")
        with self._launch_git():
            head = self.ports.git.exec_head()
            if prereg and not self.ports.git.is_ancestor_checked(prereg, head):
                return
        attempt = int(info.get("attempts", 0)) + 1
        attempts = self._screening_base(card) / ATTEMPTS_DIR
        directory = attempts / str(attempt)
        try:
            while (directory / LAUNCH_RECORD).exists():
                # 状態に数えていない試みの保存先が残っている（状態の巻き戻しなど）: 読まずに次の
                # 番号へ（同じ保存先で起こさない。止めない）。
                attempt += 1
                directory = attempts / str(attempt)
        except OSError as exc:
            info.update(attempts=attempt, attempt=attempt)
            self._screening_not_launched(ctx, card, exc)
            return
        now = format_time(ctx.now)
        launch_id = launch_record_id(card.card_id, attempt, now)
        command = [
            *self.ports.odyssey,
            "experiment",
            "screen",
            "--experiment",
            str(self.paths.exec_worktree / experiment_path(card.experiment, 1)),
            "--snapshots",
            str(self.paths.snapshots),
            "--out",
            str(directory),
            "--card",
            card.card_id,
            "--screening-version",
            str(int(info.get("version", 1))),
            "--attempt",
            str(attempt),
            "--launch-id",
            launch_id,
            "--repo-root",
            str(self.paths.exec_worktree),
        ]
        unlisted = unlisted_command(command, self.ports.odyssey)
        if unlisted is not None:
            self._stop_global(ctx, "COST_RISK", f"screening: {unlisted}", card=card.card_id)
            return
        estimate = screening_estimate_seconds(int(card.trial_counts.get("1", 1) or 1))
        info.update(
            attempts=attempt,
            attempt=attempt,
            launch_id=launch_id,
            launched_at=None,
            estimate_seconds=estimate,
            limit_seconds=2 * estimate,
            launch_commit=head,
            stopping=False,
        )
        info.pop("stopping_since", None)
        card.procs["screening"] = {
            "attempt": attempt,
            "started_at": now,
            "slots": 1,
            "state_dir": str(directory),
            "pid": None,
            "launch_id": launch_id,
            **self._disk_marks(card, "screening"),
        }
        self.store.save_card(card)
        record = {"launch_id": launch_id, "attempt": attempt, "card": card.card_id, "at": now}
        pid = None
        try:
            if create_launch_record(directory, record):
                pid = self.ports.procs.spawn(
                    command, cwd=self.paths.exec_worktree, state_dir=directory
                )
        except OSError as exc:
            self._screening_not_launched(ctx, card, exc)
            return
        if pid is not None:
            card.procs["screening"]["pid"] = pid
            try:
                complete_launch_record(directory, pid)
            except OSError as exc:
                # 事前スクリーニングはもう実行中: 失敗に数えず、状態に残した PID で見張りを続ける
                # （記録の PID は、状態を保存する前に Voyager Research Engine が止まったときの記録。
                # 包みの `pid.txt` もある。決定 D46-U10）。
                ctx.notes.append(
                    f"{card.card_id}: 事前スクリーニングの起動の記録に PID を書き足せない（見張りは"
                    f"続ける）: {exc}"
                )
        self._adopt_screening(ctx, card)

    def _screening_not_launched(self, ctx: _Context, card: CardState, exc: OSError) -> None:
        """起動の記録を作れない・包みを起こせない（決定 D46-U1）: プロセスは実行中でないので、起動の
        途中の印を消し、事前スクリーニングの失敗に数える（1 回やり直し、2 回目で事前スクリーニング
        なしで進む）。"""
        card.procs.pop("screening", None)
        self._screening_failed(ctx, card, f"起動できない（{type(exc).__name__}）")

    def _adopt_screening(self, ctx: _Context, card: CardState) -> None:
        """起動した事前スクリーニングを状態に入れる（CS1 → CS2。TS2 の後半）。"""
        info = card.screening if card.screening is not None else {}
        proc = card.procs.get("screening") or {}
        info["launched_at"] = proc.get("started_at") or format_time(ctx.now)
        card.screening = info
        card.retries.pop("TOOL_FAILURE", None)
        card.phase = CardPhase.CS2.name
        self.events.add(
            ctx.now, "screening_started", card=card.card_id, attempt=int(proc.get("attempt", 0))
        )

    # CS1 事前スクリーニング待ち（TS2・TS8。起動は `_schedule`）

    def _cs1_screening_wait(self, ctx: _Context, card: CardState) -> None:
        """包みを呼ぶ前後に Voyager Research Engine が止まった事前スクリーニングを照合する
        （D46 §8.3 の CS1 の e17）。

        起動の途中の印があり、今の試みの保存先に起動の記録があれば引き取る（CS2 へ。PID は記録の
        プロセスグループの先頭の識別子か、包みの `pid.txt` から補う）。記録が無ければ包みは起動して
        いない（記録を作れたときだけ起動する）ので、印を消して CS1 のまま（次の空きで新しい試みの
        番号で起動する）。"""
        proc = card.procs.get("screening")
        if not isinstance(proc, dict):
            return
        directory = Path(str(proc["state_dir"]))
        if (directory / LAUNCH_RECORD).exists():
            recorded = read_launch_pid(directory)
            if recorded is not None:
                proc["pid"] = recorded
            else:
                self._proc_pid(proc)
            self._adopt_screening(ctx, card)
        else:
            card.procs.pop("screening", None)

    # CS2 事前スクリーニング中（TS3・TS6・TS7、es1〜es3）

    def _cs2_screening(self, ctx: _Context, card: CardState) -> None:
        info = card.screening
        proc = card.procs.get("screening")
        if info is None or not isinstance(proc, dict):
            self._screening_failed(ctx, card, "事前スクリーニングの起動の記録が状態に無い")
            return
        directory = Path(str(proc["state_dir"]))
        code = self._proc_exit(ctx, proc)
        if code is None:
            if self._proc_alive(ctx, proc):
                self._screening_limit(ctx, card, proc)
                return
            detail = (
                "時間の上限（見積りの 2 倍）を超えたので止めた"
                if info.get("stopping")
                else "プロセスが消えた（exit_code.txt が無い）"
            )
            self._screening_failed(ctx, card, detail)
            return
        if info.get("stopping"):
            self._screening_failed(
                ctx, card, f"時間の上限（見積りの 2 倍）を超えたので止めた（終了コード {code}）"
            )
            return
        if code != 0:
            self._screening_failed(ctx, card, f"終了コード {code}")
            return
        outcome, why = read_outcome(directory, attempt=int(proc["attempt"]))
        if outcome is None:
            self._screening_failed(ctx, card, why)
            return
        self._screening_done(ctx, card, directory, outcome)

    def _screening_limit(self, ctx: _Context, card: CardState, proc: dict[str, Any]) -> None:
        """es3: 時間の上限（見積りの 2 倍。決定 D46-P13）を超えたら、プロセスの組を止める（今の run
        の一時停止の後の終わらせ方と同じ合図）。止まったことを確かめるまでは CS2 のまま（次の 1 歩で
        確かめ直し、居なくなったら es2 と同じに扱う）。"""
        info = card.screening if card.screening is not None else {}
        if info.get("stopping"):
            # 強制終了はせずに待ち続け、2 時間たったら知らせを 1 回書く（決定 D46-U4）。
            since = str(info.setdefault("stopping_since", format_time(ctx.now)))
            self._notice_long_wait(
                ctx,
                since=since,
                name="screening_stuck",
                title=SCREENING_STUCK_NOTICE_TITLE,
                intro=SCREENING_STUCK_NOTICE_INTRO,
                key=f"{card.card_id}:{proc.get('attempt')}",
                card=card.card_id,
            )
            return
        elapsed = (ctx.now - parse_time(str(proc["started_at"]))).total_seconds()
        if elapsed <= int(info.get("limit_seconds") or 0):
            return
        pid = self._proc_pid(proc)
        if pid is None or not self.ports.procs.is_group_leader(pid):
            # 記録の PID が事前スクリーニングの包みの組の先頭でない（包みは新しい組で起こすので、
            # PID の取り違えの疑い）: ほかのプロセスに合図を送らず、カードも止めずに失敗として数える
            # （決定 D46-P14。実装 PR 4 の仮置き）。
            self._screening_failed(
                ctx,
                card,
                "時間の上限を超えたが、記録の PID が事前スクリーニングの包みの組の先頭でないので"
                "合図を送らなかった",
            )
            return
        self.ports.procs.signal_group(pid, signal.SIGTERM)
        self.ports.procs.signal_group(pid, signal.SIGCONT)
        info["stopping"] = True
        info["stopping_since"] = format_time(ctx.now)
        ctx.notes.append(f"{card.card_id}: 事前スクリーニングが時間の上限を超えたので止めた")

    def _screening_done(
        self, ctx: _Context, card: CardState, directory: Path, outcome: ScreeningOutcome
    ) -> None:
        """es1（TS3: CS2 → C3）。取り出しの時点の設定を照合し（扱いは表示だけ）、今の試みの成果物を
        事前スクリーニングの保存先の `screening.json`・`screening.md` に写し、要約（分類・試行の数・
        時間・最大メモリ）を状態に記録する。線で落とす（TS4）・人間に問う（TS5）は、線を入れる PR が
        足す（いまの設定は表示だけしか受けない）。"""
        info = card.screening if card.screening is not None else {}
        record = info.get("config")
        if isinstance(record, dict):
            settings_at(self.ports.git.snapshot(str(record["commit"])), record)
        proc = card.procs.get("screening") or {}
        try:
            self._place_screening_result(card, directory)
        except OSError as exc:
            # 結果を手元に書けない（決定 D46-U1）: 1 回やり直し、2 回目でこのカードだけを止めて
            # 問う。段は事前スクリーニング中のままなので、答えの後は同じ試みの成果物を書き直す。
            kind = type(exc).__name__
            if self._retry_or_stop(
                ctx,
                card,
                "TOOL_FAILURE",
                detail=f"事前スクリーニングの結果を手元に書けない（{kind}）",
                appendix=(
                    "事前スクリーニングは終わったが、その結果を手元のディスクに書けなかった"
                    f"（失敗の種類 {kind}）。空きと権限を直してから答えると、計算はやり直さずに"
                    "同じ結果を書き直す。",
                ),
            ):
                ctx.notes.append(
                    f"{card.card_id}: 事前スクリーニングの結果を書けない（やり直す）: {exc}"
                )
            return
        seconds, peak = read_measure(directory)
        if seconds is None:
            # コマンドの 1 行が無ければ、包みの起動から終わりまでの時刻の差（壁時計）で残す。
            try:
                finished = parse_time(
                    (directory / "finished_at_utc.txt").read_text(encoding="utf-8").strip()
                )
                seconds = (finished - parse_time(str(proc["started_at"]))).total_seconds()
            except (OSError, ValueError, KeyError):
                seconds = None
        info["result"] = {
            **outcome.as_mapping(),
            "attempt": int(proc.get("attempt", 0)),
            "seconds": None if seconds is None else round(seconds, 1),
            "max_rss_bytes": peak,
            "finished_at": format_time(ctx.now),
        }
        info["stopping"] = False
        card.screening = info
        card.procs.pop("screening", None)
        card.phase = CardPhase.C3.name
        self.events.add(
            ctx.now,
            "screening_done",
            card=card.card_id,
            attempt=int(proc.get("attempt", 0)),
            status=outcome.status,
            verdict=outcome.verdict,
            trials=outcome.trials,
            seconds=info["result"]["seconds"],
            max_rss_bytes=peak,
        )

    def _screening_failed(self, ctx: _Context, card: CardState, detail: str) -> None:
        """es2・es3 の後（決定 D46-P14）。1 回目は CS1 へ戻してやり直す（TS6。次の試みは新しい
        保存先）。2 回目は事前スクリーニングなしで起動待ちへ進め、答えを求めない知らせの issue に
        1 行書く（TS7）。全体の失敗の連続の数え・棄却の連続の数えには入れない。
        知らせを書けなければ状態を変えずに次の 1 歩でやり直す（同じ試みの失敗を 2 回数えない）。"""
        info = card.screening if card.screening is not None else {}
        proc = card.procs.get("screening") or {}
        attempt = int(proc.get("attempt") or info.get("attempt") or 0)
        failures: list[dict[str, Any]] = info.setdefault("failures", [])
        if all(item.get("attempt") != attempt for item in failures):
            failures.append({"attempt": attempt, "detail": detail, "at": format_time(ctx.now)})
        card.screening = info
        if len(failures) < 2:
            card.procs.pop("screening", None)
            info["stopping"] = False
            card.phase = CardPhase.CS1.name
            self.events.add(
                ctx.now, "screening_failed", card=card.card_id, attempt=attempt, detail=detail
            )
            ctx.notes.append(f"{card.card_id}: 事前スクリーニングが失敗した（やり直す）: {detail}")
            return
        self._skip_screening(ctx, card, _failed_twice(len(failures), detail), key=str(attempt))

    def _skip_screening(self, ctx: _Context, card: CardState, detail: str, *, key: str) -> None:
        """事前スクリーニングなしで起動待ちへ進める（TS7 と、事前スクリーニングを起動できないとき。
        決定 D46-P14）。答えを求めない知らせの issue に 1 行書いてから状態を変える（書けなければ
        状態を変えずに次の 1 歩でやり直す）。全体の失敗の連続の数え・棄却の連続の数えには
        入れない。"""
        info = card.screening if card.screening is not None else {}
        try:
            self._notice_once(
                name="screening",
                title=SCREENING_NOTICE_TITLE,
                intro=SCREENING_NOTICE_INTRO,
                key=f"{card.card_id}:{key}",
                line=screening_notice_line(
                    card=card.card_id, detail=detail, at=format_time(ctx.now)
                ),
            )
        except ToolFailure as exc:
            ctx.notes.append(
                f"{card.card_id}: 事前スクリーニングなしで進める知らせを書けない"
                f"（次の 1 歩でやり直す）: {exc}"
            )
            return
        card.procs.pop("screening", None)
        info["stopping"] = False
        info["skipped"] = {
            "detail": detail,
            "attempts": len(info.get("failures") or []),
            "at": format_time(ctx.now),
        }
        card.screening = info
        card.phase = CardPhase.C3.name
        self.events.add(ctx.now, "screening_skipped", card=card.card_id, detail=detail)
        ctx.notes.append(f"{card.card_id}: 事前スクリーニングなしで起動待ちへ（{detail}）")

    # C4 実行中（T8・T9・T10）

    def _active_seconds(self, card: CardState, now: datetime) -> int:
        run = card.run or {}
        launched = parse_time(run["launched_at"])
        paused = int(run.get("paused_seconds", 0))
        if run.get("paused_since"):
            paused += int((now - parse_time(run["paused_since"])).total_seconds())
        return int((now - launched).total_seconds()) - paused

    def _run_alive(self, ctx: _Context, card: CardState) -> tuple[Any, bool]:
        run = card.run or {}
        files = read_run(self._run_dir(card))
        if files.run_pid is not None:
            run["run_pid"] = files.run_pid
        pids = [pid for pid in (files.run_pid, files.launcher_pid) if pid is not None]
        alive = any(self.ports.procs.alive(pid) for pid in pids)
        if not pids:
            alive = ctx.now - parse_time(run["launched_at"]) < LAUNCH_GRACE
        return files, alive

    def _c4_running(self, ctx: _Context, card: CardState) -> None:
        run = card.run
        if run is None:
            self._tool_failure(ctx, card, "実行中の run の記録が無い")
            return
        if self._aws(card):
            self._cloud_run_poll(ctx, card)
            return
        if self._attempt_plan(card).exists():
            # ロックの拒否の再実行の退避（保存先の反映の計画）が途中で止まった: 包みのファイルを
            # 読む前に同じ計画の続きを行う。元の場所の印がすべて消えた後に止まると「起動の印も終了
            # コードも無い」と読まれ、プロセスが消えた run の失敗と取り違えるため（D37 §5.3.6）。
            self._wait_locked(ctx, card)
            return
        files, alive = self._run_alive(ctx, card)
        if files.exit_code is not None:
            self._run_finished(ctx, card, files.exit_code)
            return
        if not alive:
            self._run_failed(ctx, card, "プロセスが消えた（exit_code.txt が無い）")
            return
        if self._active_seconds(card, ctx.now) > int(run["limit_seconds"]):
            pid = run.get("run_pid")
            if not isinstance(pid, int) or not self.ports.procs.is_group_leader(pid):
                self._stop_card(ctx, card, "TOOL_FAILURE", "run_pid がプロセスグループの先頭でない")
                return
            self.ports.procs.signal_group(pid, signal.SIGSTOP)
            run["paused_since"] = format_time(ctx.now)
            card.phase = CardPhase.C5.name
            self._run_event(ctx, card, "run_paused")
            self._stop_card(ctx, card, "RUN_OVER_ESTIMATE")

    def _run_event(self, ctx: _Context, card: CardState, kind: str, **fields: Any) -> None:
        """run の出来事を書く。基準の試みの run は別の種類（`baseline_` を付けた名前）にして、週の
        要約の件数と時間に数えない（D45 §15.2 の A2-Q9。終わりの出来事と同じ分け方）。"""
        kind = f"baseline_{kind}" if _is_baseline(card) else kind
        self.events.add(ctx.now, kind, card=card.card_id, version=card.version, **fields)

    def _run_finished(self, ctx: _Context, card: CardState, code: int) -> None:
        run = card.run or {}
        # Mac の run が終わった: 基準の実験の使い捨ての写しを消す（D45 第18節の仮置き A3a-10）。
        self._drop_baseline_copy(card)
        locked = self.ports.wrapper.contract().locked_exit_code
        if locked is not None and code == locked:
            # 同じ版の実行中の印のロックが取れない拒否: run の失敗に数えず、待って
            # 実行し直す（仮置き 36）。
            self._wait_locked(ctx, card)
            return
        if code != 0:
            self._run_failed(ctx, card, f"終了コード {code}")
            return
        binding = self.ports.evaluation.binding(self._working_dir(self._run_dir(card)))
        hours = max(0, self._active_seconds(card, ctx.now)) / 3600
        run["finished"] = True
        self._run_event(ctx, card, "run_done", hours=hours)
        if not _is_baseline(card):
            # 基準の試みは全体の失敗の連続の数えに触れない（数えるのは基準の記録。仮置き A2-Q4）。
            self._clear_failure(ctx, FAIL_RUN)
        card.phase = CardPhase.C6.name
        if binding is None:
            self._stop_card(ctx, card, "LEDGER_CHECK_FAILED", "束縛の記録が読めない")
            return
        card.executions[str(card.version)] = {
            "experiment_id": binding.experiment_id,
            "execution": binding.execution,
        }
        self._request_exec(ctx, card, "run")

    def _run_failed(
        self, ctx: _Context, card: CardState, detail: str, appendix: Sequence[str] = ()
    ) -> None:
        run = card.run or {}
        run["finished"] = True
        self._drop_baseline_copy(card)  # 基準の実験の使い捨ての写し（D45 第18節の仮置き A3a-10）
        self._run_event(ctx, card, "run_failed")
        if _phase(card) is CardPhase.C5:
            item = card.find_reason("RUN_OVER_ESTIMATE")
            if item is not None:
                if item.issue is not None:
                    self.ports.github.close_issue(item.issue)
                card.reasons.remove(item)
        card.return_phase = CardPhase.C3.name
        card.phase = CardPhase.C13.name
        self._stop_card(ctx, card, "RUN_FAILED", detail, appendix=appendix)
        if not _is_baseline(card):
            # 基準の run の失敗は基準の記録で数える（全体の `SAME_FAILURE_TWICE` に入れない。基準が
            # 作れないことでカードの一巡を止めない。仮置き 15 の決定、仮置き A2-Q4）。
            self._count_failure(ctx, FAIL_RUN)
        # 途中で止まった実行の台帳の行（開始の行など）も実行記録の PR でコミットする
        # （D25 §6.1 の 2。残すと起動の前の検査の 2 で他のカードも起動できない）。
        self._request_exec(ctx, card, "ledger")

    # --- 保存先の口（D37 §5.3、実装 PR 5） ----------------------------------------------

    def _run_dir(self, card: CardState) -> VersionDir:
        """実行中（実行済み）の run の版のディレクトリ（状態に残したパスから、カードの
        保存先で）。"""
        run = card.run or {}
        return self.stores.at_path(card.card_id, Path(str(run["version_dir"])))

    def _version_store_dir(self, card: CardState, version: int) -> VersionDir:
        """版の版のディレクトリ（状態に run のパスがあればそれ。いまの読み方と同じ）。"""
        run = card.run or {}
        path = Path(str(run.get("version_dir") or self.paths.version_dir(card.experiment, version)))
        return self.stores.at_path(card.card_id, path)

    def _working_dir(self, version_dir: VersionDir) -> Path:
        """評価のコマンドに渡す版のディレクトリのパス（D37 §5.3.4）。

        手元のディレクトリ（Mac のカード）は正本のパスをそのまま返す（いまと同じ）。S3 などの
        保存先は、作業用の写し（研究の保存先の写しのルートディレクトリの下。ETag が変わった物だけ
        取ってくる）を新しくして、その中のパスを返す。
        """
        local = version_dir.local_path()
        if local is not None:
            return local
        root = self._workcopy_root()
        sync_tree(version_dir.store, version_dir.prefix, root, now=self.ports.clock.now)
        return root / version_dir.prefix

    def _private_copy(self, card: CardState, purpose: str, version_dir: VersionDir) -> Path:
        """切り離して実行するコマンドに渡す版のディレクトリのパス（D37 §5.3.4）。

        手元のディレクトリは正本のパスのまま（いまと同じ）。S3 などの保存先は、その起動だけの
        作業用の写しを新しく取ってくる（1 歩ごとに新しくする共有の写しは、実行中に変わり
        うるので渡さない）。写しは使い捨てで、次の同じ起動のときに作り直す。
        """
        local = version_dir.local_path()
        if local is not None:
            return local
        base = self._workcopy_root() / "private" / f"{card.card_id}--{purpose}"
        if base.exists():
            shutil.rmtree(base)
        dest = base / version_dir.prefix
        fetch_version_dir(version_dir, dest)
        return dest

    def _workcopy_root(self) -> Path:
        root = self.stores.workcopy_root
        if root is None:
            raise ToolFailure("研究の置き場の作業用の写しの根が決まっていない")
        return root

    def _ledger_out(self) -> Path:
        """段 4 の台帳の検査（`experiment ledger`）の `--out`。研究の保存先が無ければメインの
        worktree（いまと同じ）。あれば全部の版の束縛の記録だけの木（D37 §5.3.4、仮置き 43）。"""
        remote = self.stores.remote
        if remote is None:
            return self.paths.repo
        root = self._workcopy_root()
        return binding_tree(
            self.stores.local,
            remote,
            root / "bindings-cache",
            root / "bindings",
        )

    def _store_upkeep(self, ctx: _Context) -> None:
        """研究の保存先があるときの 1 歩ごとの手入れ（無ければ何もしない。いまと同じ）。

        1. Mac の結果の写しの 1 つの仕組み（D40 §4.2.1、H15 (b)。`mirror_mac_results`）:
           - 層 1: Mac のカードの束縛の記録の写しを S3 に置き続ける（仮置き 43。写しの項目・印に
             依らない）。S3 に自分が写していない別の中身の物があれば何も書かずに全体の停止
             `BINDING_MIRROR_CONFLICT`（D37 §5.3.6 の B）。
           - 層 2: 写しの項目 `aws.mirror_mac_results` が真で、写しの対象の印のあるカードの版の
             ディレクトリのほかの物を写す（D40 §4）。食い違いはそのカードの写しだけを止めて知らせる
             （H9 (a)）。終わったカードは正本を S3 に切り替える（§4.2）。層 1 が全体を止めていても
             続ける（D40 の仮置き 16）。
        2. 研究の画面・読み戻しの作業用の写しを新しくする（ETag が変わった物だけ。仮置き 53）。
           届かなければ写しは最後に取ってきたまま（画面は取ってきた時刻を出す）。
        """
        remote = self.stores.remote
        if remote is None:
            return
        try:
            report = mirror_mac_results(
                self.stores.local,
                remote,
                self.paths.cloud_dir,
                lambda: self._mirror_cards(ctx),
            )
            if report.binding_conflict is not None:
                # S3 に自分が写していない別の中身の物がある: 何も書かずに全体を止める。食い違いが
                # 無くなれば次の写しで自動で外れる（人間の決定 2026-12-07。D37 §5.3.6 の B）。
                self._stop_global(ctx, "BINDING_MIRROR_CONFLICT", str(report.binding_conflict))
            else:
                if ctx.state.find_reason("BINDING_MIRROR_CONFLICT") is not None:
                    self._release_global(ctx, "BINDING_MIRROR_CONFLICT")
                written, removed = report.binding_written, report.binding_removed
                if written or removed:
                    ctx.notes.append(
                        f"束縛の記録の写しを S3 に置いた（書いた {written}・消した {removed}）"
                    )
            self._after_mirror(ctx, report, remote)
            if report.unreachable is not None:
                # 層 1 の結果（全体の停止の立て・外し・知らせの行）を当てた後で、届かない扱い。
                raise report.unreachable
            sync_tree(remote, EXPERIMENTS_PREFIX, self._workcopy_root(), now=self.ports.clock.now)
            ctx.cloud_ok = True
            ctx.store_ok = True
        except StoreUnavailable as exc:
            # 届かない: 写しは最後に取ってきたまま（画面は取ってきた時刻を出す）。次の 1 歩で
            # やり直す。6 時間を超えたときの止め方は外の仕事と一緒に実装 PR 6（D37 §5.3.5）。
            ctx.notes.append(f"研究の保存先に届かない（次の 1 歩でやり直す）: {exc}")

    # --- Mac の結果の写しの層 2 と正本の切り替え（D40 §4、実装 PR 4） --------------------------
    #
    # 層 2 の状態（D40 §4.5）の持ち方: M0 = 写しの対象の印が無い（または項目が偽）、M1 = 印があり
    # 層 2 の記録（`mirrored_results/<カード>.json`）に食い違いが無い、MX = 記録に食い違いがある、
    # M2 = 場所の記録に「結果の置き場: S3」。項目を偽にした間は層 2 が動かず（状態はそのまま）、
    # 真に戻した次の 1 歩から記録の続きで写す（MX は MX のまま。本 PR の仮置き）。

    @property
    def _mirror_notices_path(self) -> Path:
        return self.paths.cloud_dir / "result_mirror_notices.json"

    def _mirror_notices(self) -> tuple[int | None, set[str]]:
        issue, noticed, _ = self._mirror_notices_full()
        return issue, noticed

    def _mirror_notices_full(self) -> tuple[int | None, set[str], set[str]]:
        """知らせの記録（issue の番号・知らせ済みの MX のカード・再現を待つと知らせたカード）。"""
        try:
            data = json.loads(self._mirror_notices_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        issue = data.get("issue")
        noticed = data.get("noticed")
        waits = data.get("reproduce_waits")
        return (
            issue if isinstance(issue, int) and not isinstance(issue, bool) else None,
            {str(item) for item in noticed} if isinstance(noticed, list) else set(),
            {str(item) for item in waits} if isinstance(waits, list) else set(),
        )

    def _mirror_cards(self, ctx: _Context) -> list[MirrorCard] | None:
        """層 2 の入口: 写しの項目を `origin/main` の設定から読み、写すカードを返す（偽は `None`）。

        設定を読めない 1 歩は、層 2 だけをその 1 歩「項目が偽」と同じに扱う（知らせの行。層 1 は
        先に終わっている。D40 §4.2.1）。写すのは、写しの対象の印があり、まだ正本を切り替えて
        いない（M2 でない）カードの全版（D40 §4.5）。写す候補のカードが 1 枚も無い 1 歩は、設定を
        読まない（層 2 にすることが無い。設定が壊れた 1 歩の知らせの行も出さない）。
        """
        cards: list[MirrorCard] = []
        broken: list[str] = []
        for card in self._ordered(ctx):
            if not _EXPERIMENT_NAME.fullmatch(card.experiment or "") or card.version < 1:
                continue
            try:
                if not self.places.mirror_target(card.card_id):
                    continue
                if self.places.results_on_s3(card.card_id):
                    continue
            except ToolFailure as exc:
                broken.append(f"{card.card_id}: 場所の記録を読めないので写さない: {exc}")
                continue
            prefixes = tuple(
                version_prefix(card.experiment, version) for version in range(1, card.version + 1)
            )
            cards.append(MirrorCard(card.card_id, prefixes))
        if not cards and not broken:
            return None
        try:
            enabled = compute_from_view(self._view(ctx)).mirror_mac_results
        except ToolFailure as exc:
            ctx.notes.append(
                "計算の場所の設定を読めないので、この 1 歩は Mac の結果の写し（束縛の記録の"
                f"ほか）をしない（束縛の記録は写した）: {exc}"
            )
            return None
        if not enabled:
            return None
        ctx.notes.extend(broken)
        return cards

    def _switch_ready(self, ctx: _Context, card: CardState) -> bool:
        """正本を S3 に切り替えてよい段か（D40 §4.2、仮置き 9）。

        終わりの段（C14）に入っていること。片づけの対象のカード（候補でないカードの全部。D70 §3.1。
        カードが C14 に入った後は変わらない条件だけで見る）は、全版の 2 種類の保存先の片づけ済みの
        記録がそろうまで待つ（切り替えの後は、人間が手元の版のディレクトリを消してよくなり、消す
        run を見つけられなくなるため）。対象外のカード（候補のカードと、一巡の記録が main に
        無いまま、待つ PR も止まりも無いカード）は片づけが起きないので待たない。
        """
        if card.phase != CardPhase.C14.name:
            return False
        if self._reproduce_pending(card):
            return False
        if all(place_done(card.checks, place) for place in places_of(card.version)):
            return True
        target = self._tidy_target(card)
        if target is False:
            return True
        if target is None or not self._settled(card):
            return False  # 審査台帳が読めた後・報告の PR の merge や止まりの解除の後に片づける
        return self._recorded_on_main(ctx, card) is False

    @staticmethod
    def _reproduce_pending(card: CardState) -> bool:
        """再現の起動の予約があるか、再現が実行中（終わりを拾っていない）か（人間の決定
        D4 a: そのカードは正本を S3 に切り替えずに待つ。再現は手元のパスの版のディレクトリを読む
        ため）。"""
        return "reproduce" in card.reservations or "reproduce" in card.procs

    def _switch_results(
        self, ctx: _Context, card: CardState, remote: ObjectStore
    ) -> tuple[str, ...]:
        """写しが手元とすべて一致すれば正本を S3 に切り替える（D40 §4.2）。食い違いの物を返す。

        一致は、写す物すべて（束縛の記録を含む）の名前と SHA-256 で見る。自分が写したはずの物が
        S3 に無ければ記録から外して次の 1 歩で書き直す。S3 の中身が自分が書いた中身（記録の
        `objects` か書く途中の `pending`）のままで、手元が写した後に変わっただけなら、写しを止めず
        次の 1 歩で書き直す・消す（D40 §8.2 の「実装の注意」(1)）。それ以外で中身が違う・S3 に
        だけある物（束縛の記録のほか）は MX にする（H9 (a)、人間の決定 Q3 a）。束縛の記録が手元と
        合わないとき（S3 にだけある・中身が違う・S3 に無い）も、切り替えず、そのカードの写し
        （層 2）を止めて知らせる（人間の決定 D1 a）。束縛の記録そのものは層 1 が写し続け、層 1 の
        全体の停止 `BINDING_MIRROR_CONFLICT` の条件は変えない。合うようになれば層 2 は続く。
        """
        prefixes = tuple(
            version_prefix(card.experiment, version) for version in range(1, card.version + 1)
        )
        mismatch = compare_results(self.stores.local, remote, prefixes)
        if mismatch.matched:
            # 一覧を切り替えの記録より先に書く（書いた後に止まっても、次の 1 歩の切り替えで
            # 書き直す。切り替えた後に一覧が無いままにならない）。
            try:
                self._write_deletable(ctx, card, prefixes)
            except OSError as exc:
                ctx.notes.append(
                    f"{card.card_id}: 消してよいものの一覧を書けないので、まだ正本を切り替えない"
                    f"（次の 1 歩でやり直す）: {type(exc).__name__}"
                )
                return ()
            self.places.switch_results(card.card_id, format_time(ctx.now))
            self.events.add(ctx.now, "results_switched", card=card.card_id)
            ctx.notes.append(
                f"{card.card_id}: 版のディレクトリの正本を研究の保存先（S3）に切り替えた"
                "（手元の写しは消さない）"
            )
            return ()
        manifest = result_manifest(self.paths.cloud_dir, card.card_id)
        own = own_copies(manifest)
        changed = [key for key in (*mismatch.differ, *mismatch.extra) if not is_binding_record(key)]
        # 自分が書いた中身のまま: 手元の読み直しとの差だけ（自分の写しを食い違いと見ない）。
        reread = [key for key in changed if mismatch.remote.get(key) in own.get(key, set())]
        others = [key for key in changed if key not in reread]
        absent = [key for key in mismatch.missing if not is_binding_record(key)]
        if others:
            forget_results(manifest, (*others, *absent), conflict=others)
            return tuple(sorted(others))
        if absent:
            forget_results(manifest, absent)
        bindings = sorted(
            key
            for key in (*mismatch.missing, *mismatch.differ, *mismatch.extra)
            if is_binding_record(key)
        )
        if bindings:
            # 人間の決定 D1 a: 束縛の記録だけが合わないときも、すぐそのカードの写しを止める。
            forget_results(manifest, (), conflict=bindings)
            return tuple(bindings)
        ctx.notes.append(
            f"{card.card_id}: 手元と研究の保存先が一致しないので、まだ正本を切り替えない（S3 に"
            f"無い物 {len(absent)}・写した後に手元が変わった物 {len(reread)}。次の 1 歩で続ける）"
        )
        return ()

    def _deletable_path(self, card_id: str) -> Path:
        """切り替えたカードの「消してよいものの一覧」（`runs/runner/switched/<カード>.json`）。"""
        return self.paths.runner_dir / "switched" / f"{card_id}.json"

    def _write_deletable(self, ctx: _Context, card: CardState, prefixes: Sequence[str]) -> None:
        """正本を S3 に切り替えるときの「消してよいものの一覧」を書く（D40 §4.4・仮置き 10。人間の
        決定 2026-12-13 の Q1 (a)）。版のディレクトリごとの名前・大きさ・SHA-256（S3 と一致を
        確かめた物）だけで、成績の値は書かない。消すのは人間（Voyager Research Engine は消さない）。
        切り替えのときに書く（書いた後・切り替えの記録の前に止まったときは、次の 1 歩の
        切り替えでもう 1 回書く）。切り替えた後は書き直さない（その後に手元が変わっても）。
        保存先と形は人間の確認待ち。"""
        rows = deletable_dirs(self.stores.local, prefixes)
        keep = [row for row in rows if int(row["final_attempts"])]
        write_json(
            self._deletable_path(card.card_id),
            {
                "card_id": card.card_id,
                "switched_at": format_time(ctx.now),
                "note": (
                    "正本を研究の保存先（S3）に切り替えた Mac のカードの、手元の版のディレクトリの"
                    "一覧（D40 §4.4）。matched_on_s3 の物は、切り替えの時点で S3 と名前と"
                    "SHA-256 が一致した。消すのは人間で、Voyager Research Engine は消さない。"
                    "消すときは版のディレクトリごと（name の単位で）消す。束縛の記録（"
                    "search/ledger_execution.json・search.<n>/ledger_execution.json）だけを"
                    "消してはいけない（S3 の写しも消え、ただ 1 つの写しが失われる。D40 §4.3・"
                    "§9.1）。一部のファイルだけを消さない。"
                    "not_on_s3 の物（console.log など）は S3 に写さない決まりの物で、版の"
                    "ディレクトリごと消すと失われる。keep_version_dirs の版は消さない: 最終検証の"
                    "前の試みの記録（final/<実行>/attempts/）があり、これは S3 に写さない決まり"
                    "（D40 §4.1「Mac に残す」）なので、消すと最終検証を何回試したかの記録が"
                    "失われる（人間の決定 D3 a）。この一覧は切り替えの時点のもので、その後に手元が"
                    "変わっても書き直さない"
                ),
                "version_dirs": [row for row in rows if row not in keep],
                "keep_version_dirs": keep,
            },
        )

    def _after_mirror(self, ctx: _Context, report: MirrorReport, remote: ObjectStore) -> None:
        """層 2 の結果の後始末: 知らせの行、終わったカードの正本の切り替え、MX の知らせの issue。"""
        if report.cards is None:
            return
        stopped: dict[str, tuple[str, ...]] = {}
        reproduce_waits: set[str] = set()
        for result in report.cards:
            if result.conflict:
                stopped[result.card_id] = result.conflict
                continue
            if result.written or result.removed:
                ctx.notes.append(
                    f"{result.card_id}: Mac の結果の写しを S3 に置いた（書いた {result.written}・"
                    f"消した {result.removed}）"
                )
            card = ctx.cards.get(result.card_id)
            if card is None:
                continue
            waiting = card.phase == CardPhase.C14.name and self._reproduce_pending(card)
            if waiting:
                reproduce_waits.add(card.card_id)
            elif self._switch_ready(ctx, card):
                conflict = self._switch_results(ctx, card, remote)
                if conflict:
                    stopped[result.card_id] = conflict
        issue, noticed, waits = self._mirror_notices_full()
        for card_id in sorted(reproduce_waits - waits):
            ctx.notes.append(
                f"{card_id}: 再現の計算の予約か実行中の再現があるので、終わるまで版の"
                "ディレクトリの正本を S3 に切り替えない（写しは続ける。人間の決定 D4 a）"
            )
        seen = {result.card_id for result in report.cards}
        new = {card_id: keys for card_id, keys in stopped.items() if card_id not in noticed}
        for card_id in sorted(stopped):
            ctx.notes.append(
                f"{card_id}: S3 の物が手元と合わない（自分が写していない別の中身の物か、束縛の"
                "記録の違い）ので、このカードの写しを止めている（束縛の記録の写しは続ける。"
                "カードは進む）"
            )
        remaining = (noticed - seen) | set(stopped)
        if new:
            lines = [
                mirror_line(card=card_id, count=len(keys), at=format_time(ctx.now))
                for card_id, keys in sorted(new.items())
            ]
            if issue is not None and issue in self.ports.github.open_issues(MIRROR_TITLE):
                self.ports.github.comment(issue, "\n".join(lines))
            else:
                issue = self._create_issue(
                    title=MIRROR_TITLE, body=mirror_body(lines), label=NOTICE_LABEL
                )
            for card_id, keys in sorted(new.items()):
                self.events.add(ctx.now, "results_mirror_stopped", card=card_id, objects=len(keys))
        still = (waits - seen) | reproduce_waits
        if new or remaining != noticed or still != waits:
            write_json(
                self._mirror_notices_path,
                {"issue": issue, "noticed": sorted(remaining), "reproduce_waits": sorted(still)},
            )

    def _wait_locked(self, ctx: _Context, card: CardState) -> None:
        """ロックの拒否の run を退避し、待ってから実行し直す（仮置き 36）。"""
        self._move_attempt(card)
        run = card.run or {}
        run["retry_after"] = format_time(ctx.now + LOCKED_WAIT)
        card.phase = CardPhase.C3.name

    def _attempt_plan(self, card: CardState) -> Path:
        """再実行の退避の反映の計画（保存先の退避だけが書く。反映し終えたら消える）。"""
        attempt = int((card.run or {}).get("attempt", 1))
        return self.paths.cloud_dir / "reflect" / f"{card.card_id}--attempt-{attempt}.json"

    def _move_attempt(self, card: CardState) -> None:
        run = card.run or {}
        attempt = int(run.get("attempt", 1))
        move_attempt(self._run_dir(card), attempt, self._attempt_plan(card))
        run.update(
            {
                "attempt": attempt + 1,
                "launched_at": None,
                "run_pid": None,
                "paused_since": None,
                "paused_seconds": 0,
                "finished": False,
            }
        )
        card.run = run

    def _rerun_same_version(self, ctx: _Context, card: CardState, identifier: str) -> bool:
        """同じ版の再実行（D25 §4.7。`RUN_FAILED` の 1）。"""
        run = card.run or {}
        place = self._place(ctx, card)
        if place is None:
            # 場所の記録を読めない: 前の試みを動かす保存先を決められないので、再実行を当てない
            # （答えは読んだものとし、issue は開いたまま。D40 §8.7 の D2 a）。
            ctx.notes.append(
                f"{card.card_id}: 場所の記録を読めないので、答え（同じ版の再実行）を当てない"
                "（場所の記録を直してから、もう一度答える）"
            )
            return False
        if run.get("version_dir") and place == PLACE_AWS:
            if self._cloud_busy(card):
                return False  # 計算機が残っている（消えるのを待つ）
            if run.get("launched_at") or run.get("launching_at"):
                self._move_attempt(card)
        elif run.get("version_dir"):
            files = read_run(self._run_dir(card))
            pids = [pid for pid in (files.run_pid, files.launcher_pid) if pid is not None]
            if any(self.ports.procs.alive(pid) for pid in pids):
                return False
            self._move_attempt(card)
        self._release_card(ctx, card, identifier, to=CardPhase.C3.name)
        return True

    # C5 一時停止（T9・T11・T12。答えは `_apply_card`）

    def _c5_paused(self, ctx: _Context, card: CardState) -> None:
        files, alive = self._run_alive(ctx, card)
        if files.exit_code is not None or not alive:
            self._run_failed(ctx, card, "一時停止の間に外から終了された")

    # C6 記録 PR 待ち（T13〜T15）は `_exec_flow` が進める。

    # CT 段の比較中（D45 §7.2 の表 2-A・§22）
    #
    # 版 1 の実行記録が main に入った後・分析の前に、段を番号の順に 1 つずつ実行し、全部決まったら
    # 表を作って最初の版のレポートを作り直す。段の失敗ではカードも全体も止めない。段ごとの状態は
    # `stage_runs.StageStore`（カードの状態のファイルとは別）、動いているプロセスはカードの `procs`
    # （枠・終わらせ方・再起動の照合は、ほかの処理と同じ）。

    def _phase_after_record(self, ctx: _Context, card: CardState) -> CardPhase:
        """版の実行記録が main に入った後の段（段の一覧のあるカードの版 1 だけが CT へ進む）。"""
        if card.version >= 3:
            return CardPhase.C8
        if card.version != 1:
            return CardPhase.C7
        try:
            return CardPhase.CT if self._listed_stages(ctx, card) else CardPhase.C7
        except ToolFailure:
            return CardPhase.CT  # 一覧を読めない: 段の比較の段で読み直す（黙って飛ばさない）

    def _listed_stages(self, ctx: _Context, card: CardState) -> tuple[ListedStage, ...]:
        return listed_stages(self._view(ctx), card.card_id)

    def _stage_record(self, ctx: _Context, card: CardState) -> CardStages | None:
        """段ごとの状態（無ければ、事前登録の記録の一覧から作る。段が無ければ `None`）。"""
        record = self.stage_store.load(card.card_id)
        if record is not None:
            return record
        listed = self._listed_stages(ctx, card)
        if not listed:
            return None
        record = CardStages(
            card=card.card_id,
            stages={
                str(item.number): StageEntry(
                    item.strategy_id, settled=None if item.buildable else NOT_BUILDABLE
                )
                for item in listed
            },
        )
        self.stage_store.save(record)
        return record

    def _ct_stages(self, ctx: _Context, card: CardState) -> None:
        """段と表の終わりを拾い、起動しない段を決め、全部決まったら分析へ進む。起動は `_schedule` が
        空きを渡したとき（`_launch_stage`）。読めない・書けないときは、カードを止めずに次の 1 歩で
        やり直し、続けば知らせる。"""
        try:
            record = self._stage_record(ctx, card)
            if record is None:
                card.phase = CardPhase.C7.name
                return
            if self._poll_stage(ctx, card, record):
                if not self._stopped(ctx):
                    # 実行中の段は続け、残りの段だけを決める（D45 §22.6 の T3 の行）。
                    self._settle_off(ctx, card, record)
                return
            if self._poll_stage_table(ctx, card, record):
                return
            if not self._stopped(ctx):
                self._settle_stages(ctx, card, record)
        except (ToolFailure, OSError) as exc:
            ctx.notes.append(
                f"{card.card_id}: 段の比較を進められない（次の 1 歩でやり直す）: {exc}"
            )
            self._stage_stuck(ctx, card)
            return
        if record.done:
            card.checks.pop("stage_waiting_since", None)
            card.phase = CardPhase.C7.name

    def _notice_stage(self, ctx: _Context, card: CardState, *, key: str, what: str) -> None:
        """答えの要らない知らせの issue に 1 行書く（書けなければ次の 1 歩でやり直す）。"""
        try:
            self._notice_once(
                name="stages",
                title=STAGE_NOTICE_TITLE,
                intro=STAGE_NOTICE_INTRO,
                key=f"{card.card_id}:{key}",
                line=stage_notice_line(card=card.card_id, what=what, at=format_time(ctx.now)),
            )
        except ToolFailure as exc:
            ctx.notes.append(
                f"{card.card_id}: 段の比較の知らせを書けない（次の 1 歩でやり直す）: {exc}"
            )

    def _stage_stuck(self, ctx: _Context, card: CardState) -> None:
        """段を進められない歩が `WAIT_NOTICE_AFTER` 以上続いたら、1 回だけ知らせる。続き始めた時刻は
        カードの `checks` に置く（段ごとの状態のファイルを読めないときも数えられるように）。"""
        since = str(card.checks.setdefault("stage_waiting_since", format_time(ctx.now)))
        if ctx.now - parse_time(since) >= WAIT_NOTICE_AFTER:
            self._notice_stage(
                ctx, card, key=f"waiting:{since}", what=f"{since} から、段の比較を進められない"
            )

    def _stage_wait(self, ctx: _Context, card: CardState, why: str) -> None:
        ctx.notes.append(f"{card.card_id}: 段の比較の起動を待つ（{why}）")
        self._stage_stuck(ctx, card)

    # 段の終わり（表 2-A の E4・E5・E6）

    def _stage_over_limit(
        self, ctx: _Context, card: CardState, proc: dict[str, Any], limit: int
    ) -> None:
        """時間の上限を超えたら、プロセスの組を止める（事前スクリーニングと同じ合図）。止まったことを
        確かめるまでは、実行中のまま。"""
        if proc.get("stopping_since"):
            if ctx.now - parse_time(str(proc["stopping_since"])) >= WAIT_NOTICE_AFTER:
                self._notice_stage(
                    ctx,
                    card,
                    key=f"stopping:{proc['started_at']}",
                    what="時間の上限を超えて止めた処理が、2 時間たっても終わらない",
                )
            return
        if (ctx.now - parse_time(str(proc["started_at"]))).total_seconds() <= limit:
            return
        pid = self._proc_pid(proc)
        if pid is not None and self.ports.procs.group_alive(pid):
            self.ports.procs.signal_group(pid, signal.SIGTERM)
            self.ports.procs.signal_group(pid, signal.SIGCONT)
        proc["stopping_since"] = format_time(ctx.now)
        ctx.notes.append(f"{card.card_id}: 段の比較の処理が時間の上限を超えたので止めた")

    def _stage_group_left(self, ctx: _Context, proc: dict[str, Any]) -> bool:
        """段の比較の処理か、その組の子が残っているか。親が終了コードを書いた後も、子が残る間は真。"""
        pid = self._proc_pid(proc)
        alive = self._proc_alive(ctx, proc)  # 自分の子なら、終わったプロセスを回収する
        if pid is None:
            return alive and self._proc_exit(ctx, proc) is None
        return self.ports.procs.group_alive(pid)

    def _stage_proc_running(self, ctx: _Context, card: CardState, proc: dict[str, Any]) -> bool:
        """`_stage_group_left` と同じ。残っていれば、親の終了コードの有無によらず時間の上限を見る
        （子だけが残って、枠を持ち続けないように）。"""
        running = self._stage_group_left(ctx, proc)
        if running:
            self._stage_over_limit(ctx, card, proc, int(proc["limit_seconds"]))
        return running

    def _poll_stage(self, ctx: _Context, card: CardState, record: CardStages) -> bool:
        """実行中の段の終わりを拾う（まだ実行中なら `True`）。"""
        proc = card.procs.get(_STAGE)
        if proc is None:
            for entry in record.stages.values():
                if entry.launched and entry.settled is None:
                    # 起動の印の後、プロセスの記録の前に止まった: 何も起動していないので待ちに戻す。
                    entry.launched = False
            return False
        entry = record.stages[str(proc[_STAGE])]
        if entry.settled is not None:
            card.procs.pop(_STAGE)  # 決着を書いた後、印を消す前に止まった
            return False
        if self._stage_proc_running(ctx, card, proc):
            return True
        code = self._proc_exit(ctx, proc)
        if code == LOCKED:
            # 最初の版のロックをほかの処理が持っている: 何も書いていない。失敗に数えず待つ
            # （作業用のフォルダは、ロックを持つ処理の物かもしれないので触らない）。
            entry.launched = False
            record.retry_after = format_time(ctx.now + LOCKED_WAIT)
            self.stage_store.save(record)
            card.procs.pop(_STAGE)
            return False
        self._finish_stage(ctx, card, record, entry, proc, code)
        card.procs.pop(_STAGE)
        return False

    def _finish_stage(
        self,
        ctx: _Context,
        card: CardState,
        record: CardStages,
        entry: StageEntry,
        proc: Mapping[str, Any],
        code: int | None,
    ) -> None:
        """終わった段を決める。やり直さない（仮決定 4）。計算の前に断られた段は失敗に数えない。"""
        number = int(proc[_STAGE])
        output = read_output(Path(str(proc["state_dir"])))
        found = result_file(self.paths.version_dir(card.experiment, 1), number)
        entry.exit_code, entry.ended_at = code, format_time(ctx.now)
        entry.seconds = output.seconds
        entry.result_bytes = None if found is None else found.stat().st_size
        failure: str | None = None
        if code == 0 and found is not None:
            entry.settled = RESULT
        elif code == 1 and output.not_buildable:
            entry.settled = NOT_BUILDABLE
        elif found is not None:
            entry.settled = RESULT
            failure = "計算が失敗した" if code == 1 else "結果のファイルの後に止まった"
        else:
            entry.settled = UNAVAILABLE
            if code == 1 and output.reason is not None:
                entry.reason = output.reason
            else:
                entry.reason = "TOOL_FAILED"
                if proc.get("stopping_since"):
                    failure = "時間の上限を超えた"
                elif code is None:
                    failure = "途中で消えた"
                else:
                    failure = f"結果のファイルが無い（終了コード {code}）"
        self._count_stage_end(card, failure, succeeded=entry.settled == RESULT and failure is None)
        record.unclean = True
        self.stage_store.save(record)
        self._clean_stage_work(ctx, card, record)
        self.events.add(
            ctx.now,
            "stage_ended",
            card=card.card_id,
            stage=number,
            settled=entry.settled,
            reason=entry.reason,
            failure=failure,
            exit_code=code,
            seconds=entry.seconds,
            result_bytes=entry.result_bytes,
        )
        ctx.notes.append(
            f"{card.card_id}: 段 {number} が終わった（{failure or entry.reason or entry.settled}）"
        )

    def _count_stage_end(self, card: CardState, failure: str | None, *, succeeded: bool) -> None:
        """段の失敗の数え（仮決定 11）: 同じ理由の失敗のカードを並べ、成功したら空に戻す。決着を
        保存する前に書く（書いた後に止まっても、同じカードは 1 回しか数えない）。"""
        streak = self.stage_store.streak()
        if failure is not None:
            streak.fail(card.card_id, failure)
        elif succeeded:
            streak = LaunchStreak()
        else:
            return
        self.stage_store.save_streak(streak)

    def _clean_stage_work(self, ctx: _Context, card: CardState, record: CardStages) -> None:
        """止まった段の作業用のフォルダを消す（プロセスの組が消えた後だけに呼ぶ。仮決定 26）。
        消せなければ残して知らせ、次の 1 歩でまた試す（`_stage_upkeep`）。"""
        version_dir = self.paths.version_dir(card.experiment, 1)
        try:
            clean_work_folders(self.paths.repo, version_dir)
        except OSError as exc:
            ctx.notes.append(
                f"{card.card_id}: 段の作業用のフォルダを消せない（残した。次の 1 歩）: {exc}"
            )
            self._notice_stage(
                ctx, card, key="unclean", what="止まった段の作業用のフォルダを消せない（残した）"
            )
            return
        record.unclean = False
        self.stage_store.save(record)

    def _stage_card_ended(self, ctx: _Context, card: CardState) -> None:
        """段の途中で「このカードを終える」になった（表 2-A の E7。プロセスは終わっている）: 段の
        作業用のフォルダを片づける印を付ける。表は書かない。"""
        if _STAGE not in card.procs:
            return
        try:
            record = self.stage_store.load(card.card_id)
            if record is not None:
                record.unclean = True
                self.stage_store.save(record)
        except (ToolFailure, OSError) as exc:
            # カードの終わりは止めない（作業用のフォルダは残る）。
            ctx.notes.append(f"{card.card_id}: 段の片づけの印を残せない: {exc}")

    def _stage_upkeep(self, ctx: _Context) -> None:
        """段の失敗が 2 枚のカードで続いたら段の起動を止めて問い、消せなかった作業用のフォルダを
        また試す（1 歩に 1 回。起動の前）。"""
        for card in self._ordered(ctx):
            if _STAGE in card.procs:
                continue
            try:
                record = self.stage_store.load(card.card_id)
                if record is not None and record.unclean:
                    self._clean_stage_work(ctx, card, record)
            except (ToolFailure, OSError) as exc:
                ctx.notes.append(f"{card.card_id}: 段の片づけを続けられない: {exc}")
        streak = self.stage_store.streak()
        if streak.over and ctx.state.find_reason("STAGE_FAILED_TWICE") is None:
            lines = [f"失敗の理由: {streak.reason}", f"カード: {'、'.join(streak.cards)}"]
            self._stop_global(ctx, "STAGE_FAILED_TWICE", "・".join(lines), appendix=lines)

    def _stage_tree_wanted(self, card: CardState) -> bool:
        """段の worktree を残すか（段が実行中か、まだ決まっていない段がある間だけ残す）。"""
        if _STAGE in card.procs:
            return True
        stage = _release_phase(card) if _phase(card) is CardPhase.C13 else _phase(card)
        if stage is not CardPhase.CT:
            return False
        try:
            record = self.stage_store.load(card.card_id)
        except ToolFailure:
            return True  # 状態を読めない: 消さない
        return record is not None and not record.all_settled

    def _stage_halted(self, ctx: _Context) -> bool:
        return bool(ctx.state.stage_launch_reasons()) or self.stage_store.streak().over

    # 起動しない段を決める

    def _settle_stages(self, ctx: _Context, card: CardState, record: CardStages) -> None:
        """まだ起動していない段のうち、起動しないと分かる物を決める（台帳にも費用にも触れない）。"""
        if record.done:
            return
        place = self._place(ctx, card)
        if place is None:
            self._stage_wait(ctx, card, "場所の記録を読めない")
            return
        if self.places.place_of(card.card_id) == PLACE_AWS:
            # 環境のハッシュ値に OS と CPU が入るので、Mac で実行しても最初の版と比べられない。版の
            # 記録は研究の保存先にあり、Mac では表も作れない（AWS で起動する PR が入るまで）。手元に
            # 持ち帰ったカードも、最初の版を AWS で実行したことは変わらないので、実行した場所で見る
            # （D71 §3.3 の 6、仮決定 46）。
            record.table = TABLE_DROPPED
            self._drop_stages(ctx, card, record, "PROGRAM_DIFFERS")
            return
        if record.all_settled:
            return
        if self._settle_off(ctx, card, record) is None:
            self._stage_wait(ctx, card, "段の起動の設定を読めない")
        if record.all_settled:
            return
        origin = read_origin(self._cloud_version_dir(card, 1).read(OUTCOME_FILE))
        if (problem := self._stage_commit_problem(ctx, origin, record.commit)) is not None:
            ctx.notes.append(f"{card.card_id}: 段を実行できない: {problem}")
            self._drop_stages(ctx, card, record, "PROGRAM_UNAVAILABLE")
            return
        if record.commit != origin.commit:
            record.commit = origin.commit
            self.stage_store.save(record)

    @staticmethod
    def _stages_left(card: CardState, record: CardStages) -> dict[str, StageEntry]:
        """まだ決まっていない段のうち、実行中でない物。"""
        running = str((card.procs.get(_STAGE) or {}).get(_STAGE))
        return {
            key: entry
            for key, entry in record.stages.items()
            if entry.settled is None and key != running
        }

    def _settle_off(self, ctx: _Context, card: CardState, record: CardStages) -> bool | None:
        """段の起動を止めている間か、設定で切ってある間なら、実行中でない残りの段を「出せない」に
        決める。起動してよいか残りが無ければ `True`、よくなければ `False`、設定を読めなければ
        `None`。結果のファイルがもうある段（手で実行した段など）は、先に「結果がある」に決める
        （上書きも、やり直しもしない。仮決定 4）。"""
        version_dir = self.paths.version_dir(card.experiment, 1)
        for key, entry in self._stages_left(card, record).items():
            if result_file(version_dir, int(key)) is not None:
                entry.settled = RESULT
                self.stage_store.save(record)
        if not self._stages_left(card, record):
            return True
        if self._stage_halted(ctx):
            self._drop_stages(ctx, card, record, "LAUNCH_HALTED")
            return False
        enabled = self._stages_enabled(ctx, card)
        if enabled is False:
            self._drop_stages(ctx, card, record, "TURNED_OFF")
        return enabled

    def _stages_enabled(self, ctx: _Context, card: CardState) -> bool | None:
        """段の自動の起動の設定（読めなければ `None` = 起動せずに待ち、知らせる）。"""
        view = self._view(ctx)
        try:
            return launch_enabled(view)
        except ToolFailure as exc:
            raw = view.read(STAGE_SETTINGS_PATH) or b""
            self._notice_stage(
                ctx, card, key=f"settings:{_sha(raw)}", what=f"段の起動の設定を読めない（{exc}）"
            )
            ctx.notes.append(f"{card.card_id}: 段の起動の設定を読めない: {exc}")
            return None

    def _drop_stages(
        self, ctx: _Context, card: CardState, record: CardStages, identifier: str
    ) -> None:
        """まだ起動していない段を全部「出せない」に決める（失敗に数えない。実行中の段は触らない）。"""
        left = self._stages_left(card, record)
        for entry in left.values():
            entry.settled, entry.reason = UNAVAILABLE, identifier
            entry.ended_at = format_time(ctx.now)
        self.stage_store.save(record)
        if not left:
            return
        dropped = list(left)
        self.events.add(
            ctx.now, "stages_not_launched", card=card.card_id, stages=dropped, reason=identifier
        )
        ctx.notes.append(f"{card.card_id}: 段 {'・'.join(dropped)} は出せない（{identifier}）")

    def _reads_ledger(self, ctx: _Context, commit: str) -> bool:
        """`commit` のプログラムが、main の試行台帳の行を全部読めるか: 台帳の版を切り替えた
        コミットの並びの全部を含むか。main の版が並びに無ければ `ToolFailure`（起動せずに待つ。
        並びに 1 行足すまで）。"""
        version = ledger_version(self._view(ctx))
        if version != LEDGER_SWITCHES[-1].version:
            raise ToolFailure(
                f"main の試行台帳の行の形の版 {version} の切り替えのコミットが、並び"
                "（stage_runs.py の LEDGER_SWITCHES）に無い"
            )
        return all(
            self.ports.git.is_ancestor_checked(switch.commit, commit) for switch in LEDGER_SWITCHES
        )

    def _stage_commit_problem(
        self, ctx: _Context, origin: Origin, checked: str | None
    ) -> str | None:
        """最初の版のコミットで段を実行できない理由（できるなら `None`。仮決定 12）。`checked` は、
        もう要約値まで確かめたコミット（台帳の版と保存先は、途中で切り替わりうるので毎回確かめる）。"""
        git = self.ports.git
        if origin.dirty:
            return "最初の版の記録に、未コミットの変更があった印がある"
        if origin.commit is None or not origin.commit_ok:
            return "最初の版の記録のコミットが 40 桁の識別子でない"
        try:
            if not self._reads_ledger(ctx, origin.commit):
                return "最初の版のコミットが、今の試行台帳を読める段のコマンドを含まない"
            if self.ports.ledger is None and not takes_ledger_root(git.snapshot(origin.commit)):
                return "最初の版のコミットの段のコマンドが、台帳の場所を渡す引数を知らない"
        except CommitMissing:
            return "最初の版のコミットが手元の履歴に無い"
        if origin.commit == checked:
            return None
        if not git.is_ancestor_checked(origin.commit, ctx.origin):
            return "最初の版のコミットが main の履歴に無い"
        digests = git.source_digests(origin.commit)
        if (digests.code, digests.lock) != (origin.code_digest, origin.lock_digest):
            return "最初の版のコミットのプログラムか依存の要約値が、記録と違う"
        return None

    # 台帳の版の検査（人間の決定 2 = A）

    def _stage_ledger_problem(self, ctx: _Context, card: CardState) -> str | None:
        """段の行を台帳に書いてよいか（よければ `None`）。1 つでも違うか、調べられなければ理由を返す
        （起動せずに待つ）。

        1. 送っていない台帳の行が無い。台帳の保存先が S3 なら、S3 の正本・実行用の worktree・main が
           同じ（段のコマンドが書いた行は 1 歩ごとに写す）。手元なら、正本は実行用の worktree の
           台帳なので、それと main が同じで、実行用の worktree の宣言も main と同じ手元（段の
           コマンドは、実行用の worktree の宣言と台帳を読み書きする。D71 §7.6）。
        2. main の台帳に、段の終わりの行がもうある（最初の本物の段は手で実行する。D45 §20.6.3。
           カードの行の実行し直しの行と、始めの行だけの段は数えない）。
        3. 実行用の worktree と main が、台帳の版を切り替えたコミットの全部（`_reads_ledger`）を
           含む。段の worktree は `_stage_commit_problem` が確かめた。
        4. 実行中の計算（Mac と AWS の全部）のコミットが、どれも同じ物を含む。
        """
        try:
            if self.ports.ledger is None and not self._local_ledger_declared(ctx):
                return "実行用の worktree の試行台帳の宣言が、main と同じ手元でない"
            unsent = self._unsent_ledger(ctx, card)
            if unsent is not None:
                return unsent
            if not has_finished_stage(self._view(ctx).read(TRIAL_LEDGER)):
                return "main の試行台帳に、段の終わりの行がまだ無い（最初の段は手で実行する）"
            commits = [
                ("実行用の worktree", self.ports.git.exec_head()),
                ("main", ctx.origin),
                *self._running_commits(ctx),
            ]
            for name, commit in commits:
                if not commit:
                    return f"{name} のコミットが分からない"
                if not self._reads_ledger(ctx, commit):
                    return f"{name} のプログラムが、試行台帳の今の版の行を読めない"
        except ToolFailure as exc:
            return f"台帳の版を確かめられない: {exc}"
        return None

    def _local_ledger_declared(self, ctx: _Context) -> bool:
        """実行用の worktree の試行台帳の宣言が、main と同じバイトで、手元を指すか（段の起動は
        実行用の worktree の早送りを通らないので、古い宣言が残りうる）。"""
        from odyssey_fx.app.config import ConfigError
        from odyssey_fx.app.config.trial_ledger_store import (
            TRIAL_LEDGER_STORE_PATH,
            TrialLedgerStoreKind,
            load_trial_ledger_store,
        )

        declared = self._exec_file(TRIAL_LEDGER_STORE_PATH.as_posix())
        if declared is None or declared != self._view(ctx).read(TRIAL_LEDGER_STORE_PATH.as_posix()):
            return False
        try:
            found = load_trial_ledger_store(self.paths.exec_worktree)
        except ConfigError as exc:
            raise ToolFailure(str(exc)) from exc
        return found.kind is TrialLedgerStoreKind.LOCAL

    def _unsent_ledger(self, ctx: _Context, card: CardState) -> str | None:
        """main に入っていない台帳の行があるか（無ければ `None`）。送る PR が無ければ頼む。"""
        state, source = ctx.state, self.ports.ledger
        if not self._ledger_quiet():
            return "試行台帳に書いている処理がある"
        if state.exec_pr is not None or state.exec_sending is not None or state.exec_queue:
            return "台帳の行を main へ送っている途中"
        if TRIAL_LEDGER in self.ports.git.exec_dirty_paths():
            self._request_exec(ctx, card, "ledger")
            return "送っていない台帳の行がある"
        if source is not None:
            try:
                mark = json.loads(self._mirror_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                mark = {}
            if mark.get("broken") or not mark.get("etag") or source.etag() != mark["etag"]:
                return "S3 の台帳に、まだ手元に写していない行がある"
        if self._exec_file(TRIAL_LEDGER) != self._view(ctx).read(TRIAL_LEDGER):
            return "手元の台帳が main の台帳と違う"
        return None

    def _running_commits(self, ctx: _Context) -> list[tuple[str, str | None]]:
        """実行中の計算の名前とコミット（分からないコミットは `None`）。エージェントは台帳を自分で
        読まないので数えない。"""
        found: list[tuple[str, str | None]] = [
            (f"外の仕事 {job.job_id}", job.commit) for job in self.jobs.all() if job.active
        ]
        for card in ctx.cards.values():
            run = card.run or {}
            if not run.get("job_id") and (
                _phase(card) in {CardPhase.C4, CardPhase.C5}
                or run.get("launching_at")
                or (run.get("launched_at") and not run.get("finished") and card.ending is not None)
            ):
                found.append((f"{card.card_id} の探索", run.get("launch_commit")))
            for name, proc in card.procs.items():
                if name == "worker" or proc.get("job_id") or "state_dir" not in proc:
                    continue
                commit = proc.get("commit")
                if name == "screening":
                    commit = commit or (card.screening or {}).get("launch_commit")
                found.append((f"{card.card_id} の {name}", commit))
        return found

    # 起動（表 2-A の E3）

    def _stage_waiting(self, ctx: _Context, card: CardState) -> bool:
        """段・表・レポートの作り直しのどれかが、空きを待っているか。"""
        if _phase(card) is not CardPhase.CT or any(name in card.procs for name in _STAGE_PROCS):
            return False
        try:
            record = self.stage_store.load(card.card_id)
        except ToolFailure:
            return False  # カードの段が知らせる
        return (
            record is not None
            and not record.done
            and not (record.retry_after and ctx.now < parse_time(record.retry_after))
        )

    def _stage_ready(self, ctx: _Context, card: CardState) -> bool:
        """枠とディスクのほかに、次の段か表を起動してよいか（起動の直前に調べる。だめなら待つ）。"""
        try:
            record = self.stage_store.load(card.card_id)
            if record is None:
                return False
            if record.next_stage() is not None:
                if record.commit is None or self._stage_halted(ctx):
                    return False  # 次の 1 歩の `_settle_stages` が決める
                if not self._stages_enabled(ctx, card):
                    return False
                problem = self._stage_ledger_problem(ctx, card)
            else:
                problem = self._unsent_ledger(ctx, card) if record.table == TABLE_WAITING else None
                if problem is None and not self._exec_ready(ctx):
                    problem = "実行用の worktree を main の先頭に進められない"
        except _LaunchGitFailed:
            raise
        except (ToolFailure, OSError) as exc:
            problem = str(exc)
        if problem is not None:
            self._stage_wait(ctx, card, problem)
        return problem is None

    def _launch_stage(self, ctx: _Context, card: CardState) -> None:
        """次の段か、全部の段が決まった後の表・レポートを起動する（`_stage_ready` の後）。"""
        try:
            record = self.stage_store.load(card.card_id)
            if record is None:
                return
            number = record.next_stage()
            if number is None:
                self._launch_stage_table(ctx, card, record)
            elif record.commit is not None:
                self._start_stage(ctx, card, record, number, record.commit)
        except (ToolFailure, OSError) as exc:
            self._stage_wait(ctx, card, str(exc))

    def _start_stage(
        self, ctx: _Context, card: CardState, record: CardStages, number: int, commit: str
    ) -> None:
        entry = record.stages[str(number)]
        worktree = self.paths.stage_worktree(card.card_id)
        try:
            self.ports.git.repro_checkout(worktree, commit)
        except ToolFailure as exc:
            entry.failed_preparations += 1
            if entry.failed_preparations >= 2:
                entry.settled, entry.reason = UNAVAILABLE, "TOOL_FAILED"
                self._count_stage_end(card, "段の worktree を用意できない", succeeded=False)
            self.stage_store.save(record)
            ctx.notes.append(f"{card.card_id}: 段 {number} の worktree を用意できない: {exc}")
            return
        # 台帳の保存先が手元なら、段の worktree でなく、正本（実行用の worktree）の台帳に書かせる。
        ledger_root = str(self.paths.exec_worktree) if self.ports.ledger is None else None
        command = run_stage_command(
            card.card_id,
            number,
            snapshots=str(self.paths.snapshots),
            out=str(self.paths.repo),
            ledger_root=ledger_root,
        )
        estimate = stage_estimate_seconds(
            executed_variants(self.paths.version_dir(card.experiment, 1))
        )
        entry.launched, entry.started_at = True, format_time(ctx.now)
        entry.prior_rows = len(stage_rows(self._exec_file(TRIAL_LEDGER), entry.strategy_id))
        record.retry_after = None
        card.checks.pop("stage_waiting_since", None)
        self.stage_store.save(record)
        self._spawn(
            ctx,
            card,
            _STAGE,
            command,
            slots=1,
            cwd=worktree,
            marks={
                _STAGE: number,
                "commit": commit,
                "estimate_seconds": estimate,
                "limit_seconds": 2 * estimate,
                **self._disk_marks(card, _STAGE),
            },
            ledger_checked=True,
            ledger_root=ledger_root,
        )
        if _STAGE in card.procs:
            self.events.add(ctx.now, "stage_started", card=card.card_id, stage=number)

    def _launch_stage_table(self, ctx: _Context, card: CardState, record: CardStages) -> None:
        """表を作る（全部の段が決まった後）か、最初の版のレポートを作り直す（表を書いた後）。どちらも
        実行用の worktree（main の先頭）で、main に入った台帳を読む。"""
        version_dir = self.paths.version_dir(card.experiment, 1)
        if record.table == TABLE_WAITING:
            ledger = self._exec_file(TRIAL_LEDGER)
            declared = [
                f"{key}={reason}"
                for key, entry in sorted(record.stages.items())
                if (reason := declared_reason(entry, result_file(version_dir, int(key)), ledger))
            ]
            name = _STAGE_TABLE
            command = stage_table_command(
                card.card_id, out=str(self.paths.repo), unavailable=declared
            )
        else:
            name = _STAGE_REPORT
            command = [
                *self.ports.odyssey,
                "experiment",
                "report",
                "--experiment-dir",
                str(version_dir),
                "--repo-root",
                str(self.paths.exec_worktree),
            ]
        card.checks.pop("stage_waiting_since", None)
        self._spawn(
            ctx,
            card,
            name,
            command,
            slots=1,
            cwd=self.paths.exec_worktree,
            marks={
                "limit_seconds": _STAGE_TABLE_LIMIT_SECONDS,
                **self._disk_marks(card, name),
            },
        )

    def _poll_stage_table(self, ctx: _Context, card: CardState, record: CardStages) -> bool:
        """表とレポートの作り直しの終わりを拾う（まだ実行中なら `True`）。作れなければ、知らせを
        1 行書いて、表なしで分析へ進む（失敗の数えには入れない）。"""
        name = next((item for item in (_STAGE_TABLE, _STAGE_REPORT) if item in card.procs), None)
        if name is None:
            return False
        proc = card.procs[name]
        if self._stage_proc_running(ctx, card, proc):
            return True
        code = self._proc_exit(ctx, proc)
        if code == LOCKED and name == _STAGE_TABLE:
            record.retry_after = format_time(ctx.now + LOCKED_WAIT)
        elif code == 0:
            record.table = TABLE_REPORT if name == _STAGE_TABLE else TABLE_WRITTEN
        else:
            what = "段の比較の表" if name == _STAGE_TABLE else "最初の版のレポートの作り直し"
            how = "途中で消えた" if code is None else f"終了コード {code}"
            self._notice_stage(ctx, card, key=name, what=f"{what}に失敗した（{how}）")
            record.table = TABLE_DROPPED
        self.stage_store.save(record)
        card.procs.pop(name)
        self.events.add(ctx.now, f"{name}_ended", card=card.card_id, exit_code=code)
        return False

    # C7 分析中（T17〜T20）

    def _worker(
        self,
        ctx: _Context,
        card: CardState | None,
        role: str,
        extra: Mapping[str, str] | None = None,
    ) -> WorkerPoll | None:
        """エージェントを起動するか、終わりを見る。終わっていなければ `None`。"""
        holder = card.procs if card is not None else ctx.state.ideator
        key = "worker"
        proc = holder.get(key) if card is not None else ctx.state.ideator.get("running")
        if (
            card is not None
            and isinstance(proc, dict)
            and (proc.get("stale") or proc.get("role") != role)
        ):
            # 前の段のエージェント・答えで捨てたエージェントの印が残っている: 終わるまで待つ
            # （終われば `_sweep_workers` が外す）。同じカードで 2 つ目を起動しない（D25 §4.4・
            # 仮置き 15）。
            return None
        if card is not None and not isinstance(proc, dict):
            proc = self._restore_held(ctx, card, role)
        if not isinstance(proc, dict) or proc.get("role") != role:
            if self._stopped(ctx) or self._worker_busy(ctx, card):
                # エージェントのセッションは同時に 1 つまで（D25 §4.4・仮置き 15）。待つ側は何も
                # 使わずに戻り、次の 1 歩で同じ段がもう一度当たって起動する。
                return None
            attempt = int(card.retries.get(f"worker:{role}", 0)) + 1 if card is not None else 1
            request = WorkerRequest(
                role=role,
                attempt=attempt,
                card_id=card.card_id if card is not None else None,
                version=card.version if card is not None else None,
                extra=dict(extra or {}),
            )
            proc = {
                "role": role,
                "attempt": attempt,
                "started_at": format_time(ctx.now),
                "extra": dict(extra or {}),
            }
            # 起動の前に「起動した」の印を保存する（起動の後に止まっても、次の 1 歩は
            # 同じエージェントの終わりを見る。起動し直さない。D25 §2.4 の照合の (0)）。
            if card is not None:
                card.procs[key] = proc
                self.store.save_card(card)
            else:
                ctx.state.ideator["running"] = proc
                self.store.save_global(ctx.state)
            try:
                self.ports.workers.launch(request)
            except BundleOutOfScope as exc:
                # エージェント入力用ディレクトリに許可の一覧の外のファイルが要る（D25 §4.6 の
                # `SEALED_NEEDED`。エージェント入力用ディレクトリは写していない）: 起動せず、
                # 当たったカードを添えて全体の停止。
                if card is not None:
                    card.procs.pop(key, None)
                else:
                    ctx.state.ideator.pop("running", None)
                    self._ideator_keep_trigger(ctx.state.ideator)
                self._stop_global(
                    ctx,
                    "SEALED_NEEDED",
                    f"{role}: {exc}",
                    card=card.card_id if card is not None else None,
                )
                return None
            except CommandNotAllowed as exc:
                # 起動のコマンドが許可の一覧に無い（D25 §4.6 の `COST_RISK`。`_spawn` と同じ
                # 検査をエージェントの口が起動の前に当てた）: 起動せず、当たったカードを添えて
                # 全体の停止。
                if card is not None:
                    card.procs.pop(key, None)
                else:
                    ctx.state.ideator.pop("running", None)
                    self._ideator_keep_trigger(ctx.state.ideator)
                self._stop_global(
                    ctx,
                    "COST_RISK",
                    f"{role}: {exc}",
                    card=card.card_id if card is not None else None,
                )
                return None
            except WorkerUnavailable as exc:
                if card is not None:
                    card.procs.pop(key, None)
                    self._tool_failure(ctx, card, f"エージェントを起動できない: {exc}")
                else:
                    ctx.state.ideator.pop("running", None)
                    self._ideator_keep_trigger(ctx.state.ideator)
                    ctx.notes.append(f"発想役を起動できない: {exc}")
                return None
            return None
        request = WorkerRequest(
            role=role,
            attempt=int(proc["attempt"]),
            card_id=card.card_id if card is not None else None,
            version=card.version if card is not None else None,
            extra=dict(proc.get("extra") or {}),
        )
        try:
            poll = self.ports.workers.poll(request)
        except VersionDirConflict as exc:
            if card is None:
                raise
            # エージェントは終わっていて、出力の反映の前に版のディレクトリの正本が変わっていた
            # : 起動の印を外し（同じ反映を繰り返さない。ほかのエージェントを待たせない）、
            # 出力を残して、正本を変えずに止める（D37 §5.3.6 の A）。
            self._worker_conflict(ctx, card, key, exc, hold=True)
            return None
        if poll.status is WorkerStatus.RUNNING:
            return None
        if card is not None:
            card.procs.pop(key, None)
        else:
            ctx.state.ideator.pop("running", None)
        if poll.status is WorkerStatus.USAGE_LIMIT:
            # カードのエージェントは、段がもう一度当たれば起動し直す。発想役は起動のきっかけを使い
            # 切っているので戻す（止まりの issue を作る前に。Codex 7 巡目の指摘 2）。
            if card is None:
                self._ideator_keep_trigger(ctx.state.ideator)
            self._stop_global(ctx, "USAGE_LIMIT")
            return None
        if poll.status is WorkerStatus.BOUNDARY_BROKEN:
            # 読むだけのエージェント入力用ディレクトリが変わっていた: やり直さず（再試行の数も
            # 使わず）、出力を使わずに全体の停止（決定 245）。人間が「続ける」と答えれば、
            # 段がもう一度当たって起動する。
            if card is None:
                self._ideator_keep_trigger(ctx.state.ideator)
            self._stop_boundary(ctx, card, role, poll.reason or "")
            return None
        return poll

    def _worker_conflict(
        self,
        ctx: _Context,
        card: CardState,
        key: str,
        exc: VersionDirConflict,
        *,
        hold: bool = False,
    ) -> None:
        """終わったエージェントの出力を正本に反映できない（`VERSION_DIR_CONFLICT`。
        D37 §5.3.3・§5.6）。

        起動の印を外す（印を残すと、終わりを見るたびに同じ反映を繰り返して止まり、ほかのカードの
        エージェントと発想役が待ち続け、「このカードを終える」も印が外れるのを待つ）。
        正本は変えない。

        `hold`（役の段が自分で終わりを見たとき）: 出力を捨てずに残す（人間の決定 2026-12-07。D37
        §5.3.6 の A）。起動の印をカードの `checks["held_worker"]` に移し（エージェント入力用
        ディレクトリと状態の保存先はそのまま残る）、答えに「残した出力で反映し直す」を足して問う。
        止めが外れて段がもう一度当たったときは、エージェントを起動し直さず、計画を作り直して残した
        出力を反映する（`_restore_held`）。段の外で終わりを見たエージェント（結果を使わないもの）
        は、いまどおり捨てる。
        """
        proc = card.procs.pop(key, None)
        if hold and isinstance(proc, dict):
            card.checks["held_worker"] = proc
            ctx.notes.append(f"{card.card_id}: エージェントの出力を反映できない（出力は残した）")
            self._stop_card(
                ctx,
                card,
                "VERSION_DIR_CONFLICT",
                str(exc),
                question=HELD_OUTPUT_QUESTION,
                variant=HELD_OUTPUT,
            )
            return
        ctx.notes.append(f"{card.card_id}: エージェントの出力を反映できない（結果を捨てた）")
        self._stop_card(ctx, card, "VERSION_DIR_CONFLICT", str(exc))

    def _restore_held(self, ctx: _Context, card: CardState, role: str) -> dict[str, Any] | None:
        """残したエージェントの出力（`_worker_conflict` の `hold`）を、起動の印に戻す
        （D37 §5.3.6 の A）。

        同じ役なら、前の試みの反映の計画を捨て（いまの正本を記録し直して計画を作り直すため。残すと
        古い記録で同じ食い違いになる）、印を戻して返す（呼び手はエージェントを起動せず、終わりを見て
        反映する。使用量を二重に使わない）。別の役の段に移っていれば、残した出力は使わずに外す。
        """
        held = card.checks.get("held_worker")
        if not isinstance(held, dict):
            return None
        if held.get("role") != role:
            card.checks.pop("held_worker", None)
            ctx.notes.append(
                f"{card.card_id}: 残したエージェント {held.get('role')} の出力は使わない（段が"
                "移った）"
            )
            return None
        # 計画を捨てられなければ（ツールの失敗）印を残したまま次の 1 歩でやり直す。
        self.ports.workers.discard_reflect_plan(self._worker_request(card, held))
        card.checks.pop("held_worker", None)
        card.procs["worker"] = held
        self.store.save_card(card)
        ctx.notes.append(
            f"{card.card_id}: 残したエージェント {role} の出力を、計画を作り直して反映する"
        )
        return held

    def _worker_request(self, card: CardState, proc: Mapping[str, Any]) -> WorkerRequest:
        return WorkerRequest(
            role=str(proc.get("role")),
            attempt=int(proc.get("attempt", 1)),
            card_id=card.card_id,
            version=card.version,
            extra=dict(proc.get("extra") or {}),
        )

    def _discard_worker(self, card: CardState) -> None:
        """答え・「終える」で今のエージェントの結果を使わないことにする。印はすぐには外さず、
        捨てる印を付ける（実行中に外すと、次のエージェントが同時に起動しうる。
        D25 §4.4・仮置き 15）。"""
        proc = card.procs.get("worker")
        if isinstance(proc, dict):
            proc["stale"] = True

    def _sweep_workers(self, ctx: _Context) -> None:
        """終わりを見る段の外に残ったカードのエージェントの起動の印を片づける。

        エージェントの実行中にカードが停止（C13）に移る・別の段に移る・「終える」になる・答えで
        結果を捨てると、その役の段（`_worker`）はもう終わりを見ないので、印が残り、
        ほかのエージェントが人間の解除まで待つ。ここで終わりを見て、終わっていれば印を外す（結果は
        使わない。段がもう一度当たれば同じ要求で起動し直す。PR #193 の仮置き 44）。実行中の間は印を
        残す（エージェントは同時に 1 つまで。D25 §4.4・仮置き 15）。
        """
        for card in ctx.cards.values():
            proc = card.procs.get("worker")
            if not isinstance(proc, dict):
                continue
            owner = _WORKER_PHASES.get(str(proc.get("role")))
            if not proc.get("stale") and card.ending is None and owner is _phase(card):
                continue  # 役の段が自分で終わりを見る
            try:
                poll = self.ports.workers.poll(self._worker_request(card, proc))
            except VersionDirConflict as exc:
                self._worker_conflict(ctx, card, "worker", exc)
                self.store.save_card(card)
                continue
            except ToolFailure as exc:
                ctx.notes.append(
                    f"{card.card_id}: エージェントの様子を読めない（次の 1 歩）: {exc}"
                )
                continue  # 読めなければ印を残す（実行中とみなす）
            if poll.status is WorkerStatus.RUNNING:
                continue
            card.procs.pop("worker", None)
            ctx.notes.append(
                f"{card.card_id}: 段の外に残ったエージェント {proc.get('role')} の印を外した"
            )
            if poll.status is WorkerStatus.USAGE_LIMIT:
                # 結果は捨てても、利用上限の応答は捨てない（最初の上限の応答で全体の停止。
                # D25 §4.6。同じ 1 歩の中で次のエージェントを起動しない。Codex 1 巡目の指摘）。
                self._stop_global(ctx, "USAGE_LIMIT")
            elif poll.status is WorkerStatus.BOUNDARY_BROKEN:
                # 結果を捨てるエージェントでも、境目の破れは捨てない（決定 245）。
                self._stop_boundary(ctx, card, str(proc.get("role")), poll.reason or "")

    def _worker_busy(self, ctx: _Context, card: CardState | None) -> bool:
        """ほかに起動の印のあるエージェント（発想役・ほかのカードのエージェント・図の書き手）
        があるか。"""
        if self._figure_running():
            return True  # 図の書き手も同時に 1 つまでに数える（D41 仮置き 25、D25 §4.4）
        if card is not None and isinstance(ctx.state.ideator.get("running"), dict):
            return True
        return any(
            isinstance(other.procs.get("worker"), dict)
            for other in ctx.cards.values()
            if card is None or other.card_id != card.card_id
        )

    def _worker_failed(self, ctx: _Context, card: CardState, role: str) -> None:
        """出力なし・異常終了: 同じ段を 1 回だけやり直し、2 回目で停止（T20、D25 §5.6）。"""
        if self._retry_or_stop(ctx, card, "WORKER_FAILED", key=f"worker:{role}"):
            ctx.notes.append(f"{card.card_id}: エージェント {role} をやり直す")

    # --- 図の書き手（D41 §4.5・§4.8 の表 2-4、仮置き 25〜27） -------------------------------

    def _figure_running(self) -> bool:
        """作成中の図の書き手があるか（読めない記録は数えない。`_poll_figures` が知らせる）。"""
        return bool(self.figures.running())

    def _any_worker(self, ctx: _Context) -> bool:
        """エージェント（発想役・カードのエージェント・図の書き手）の起動の印が 1 つでもあるか。"""
        if self._figure_running() or isinstance(ctx.state.ideator.get("running"), dict):
            return True
        return any(isinstance(card.procs.get("worker"), dict) for card in ctx.cards.values())

    @staticmethod
    def _figure_request(record: FigureRecord) -> WorkerRequest:
        """記録から起動の要求を作り直す（利用上限の後も同じ要求で起動し直す。`Workers` の約束）。"""
        extra = {"previous": record.previous} if record.previous else {}
        return WorkerRequest(
            role=FIGURE_ROLE, attempt=record.attempts, card_id=record.card, extra=extra
        )

    def _poll_figures(self, ctx: _Context) -> None:
        """作成中の図の書き手の終わりを見る（表 2-4 の「作成中」の行）。全体の停止中も見る。"""
        for card_id in self.figures.unreadable():
            ctx.notes.append(f"{card_id}: 図の作成の記録を読めない（figures-reset で消せる）")
        for record in self.figures.running():
            poll = self.ports.workers.poll(self._figure_request(record))
            if poll.status is WorkerStatus.RUNNING:
                continue
            if poll.status is WorkerStatus.USAGE_LIMIT:
                # 利用上限は図の作成の失敗に数えない（試みを戻す）。最初の上限の応答で全体を止める
                # 今の決まり（D25 §4.6）のまま。回復の後、同じ試みの番号で起動し直す。
                record.state = NEEDED
                record.attempts = max(record.attempts - 1, 0)
                record.started_at = None
                record.updated_at = format_time(ctx.now)
                self.figures.save(record)
                self._stop_global(ctx, "USAGE_LIMIT")
                continue
            if poll.status is WorkerStatus.BOUNDARY_BROKEN:
                # エージェント入力用ディレクトリの境目の破れ: 出力を使わず、今の決まり（人間の
                # 決定 245）どおり全体を止める。この試みも失敗として数える（表 2-4）。
                # カードの一巡には効かないので、止まりにカードを添えない（答え「このカードを終える」
                # で研究のカードを終えないように）。
                self._figure_failed(ctx, record, RESULT_BOUNDARY, poll.reason)
                self._stop_boundary(
                    ctx, None, FIGURE_ROLE, f"カード {record.card}: {poll.reason or ''}"
                )
                continue
            output = poll.output
            if poll.status is WorkerStatus.DONE and isinstance(output, FigureOutput):
                if output.script is not None:
                    self._figure_done(ctx, record, output)
                    continue
            if poll.status is WorkerStatus.LOST:
                self._figure_failed(ctx, record, RESULT_LOST)
            elif isinstance(output, FigureOutput) and output.question:
                self._figure_failed(ctx, record, RESULT_QUESTION)
            elif isinstance(output, FigureOutput) and output.failures:
                self._figure_failed(ctx, record, RESULT_CHECK_FAILED, failures=output.failures)
            else:
                self._figure_failed(ctx, record, RESULT_WORKER_FAILED, poll.reason)

    def _figure_done(self, ctx: _Context, record: FigureRecord, output: FigureOutput) -> None:
        """出力が検査に通った: 台本を置き、記録を「できた」にする（表 2-4）。"""
        assert output.script is not None  # noqa: S101 - 呼び手が確かめた
        self.figures.place_script(record.card, output.script)
        record.state = DONE
        record.result = RESULT_DONE
        record.card_sha256 = output.card_sha256
        record.failed_items = []
        record.failures = []
        record.detail = None
        record.previous = None
        record.started_at = None
        record.updated_at = format_time(ctx.now)
        self.figures.save(record)
        self.events.add(ctx.now, "figure_done", card=record.card, attempt=record.attempts)
        ctx.notes.append(f"{record.card}: 規則の図の台本を置いた（試み {record.attempts}）")

    def _figure_failed(
        self,
        ctx: _Context,
        record: FigureRecord,
        result: str,
        detail: str | None = None,
        *,
        failures: Sequence[tuple[str, str]] = (),
    ) -> None:
        """図の書き手の失敗（表 2-4）: 試み 1 なら「要る」、試み 2 なら「諦めた」。止まる理由は
        立てず、issue も作らない（仮置き 26）。"""
        record.state = GAVE_UP if record.attempts >= MAX_ATTEMPTS else NEEDED
        record.result = result
        record.failed_items = list(dict.fromkeys(item for item, _ in failures))
        record.failures = [line for _, line in failures]
        record.detail = detail or None
        record.previous = None
        record.started_at = None
        record.updated_at = format_time(ctx.now)
        self.figures.save(record)
        self.events.add(
            ctx.now, "figure_failed", card=record.card, attempt=record.attempts, result=result
        )
        word = "諦めた" if record.state == GAVE_UP else "次の空きでやり直す"
        ctx.notes.append(f"{record.card}: 図の作成に失敗した（{result}。{word}）")

    def _figures(self, ctx: _Context) -> None:
        """図の書き手を起動する（表 2-4 の「実行器の 1 歩」の列。仮置き 25）。

        全体の停止中（G1）と、エージェント（発想役・カードのエージェント・図の書き手）が 1 つでも
        動いているときは起動しない（段を進めるエージェントを先にする。エージェントは同時に
        1 つまで）。
        """
        if self._stopped(ctx) or self._any_worker(ctx):
            return
        found = self._figure_candidate(ctx)
        if found is None:
            return
        card_id, record = found
        self._launch_figure(ctx, card_id, record)

    def _figure_card(self, view: RepoView, card_id: str) -> bytes | None:
        """`origin/main` のカードのバイト列（taken → done → queue。読み戻しとエージェント入力用
        ディレクトリと同じ）。"""
        for place in ("taken", "done", "queue"):
            raw = view.read(f"{HYPOTHESES_DIR}/{place}/{card_id}.yaml")
            if raw is not None:
                return raw
        return None

    def _figure_candidate(self, ctx: _Context) -> tuple[str, FigureRecord | None] | None:
        """台本の要るカードを選ぶ順の先頭（仮置き 25）と、その記録（無ければ `None`）。

        台本が要る = 記録が無い、前の試みが失敗した（「要る」）、または「できた」のに台本が無いか
        台本を作ったカードの SHA-256 が今のカードと違う（表 2-4 の最後の行）。作成中・諦めた・
        読めない記録のカードは選ばない。
        """
        view = self._view(ctx)
        done_prefix = f"{HYPOTHESES_DIR}/done/"
        done = [
            path[len(done_prefix) : -len(".yaml")]
            for path in view.list(done_prefix)
            if path.endswith(".yaml") and not path.endswith(".outcome.yaml")
        ]
        for card_id in order_candidates(list(ctx.state.cards), done):
            if not valid_card_id(card_id):
                continue
            try:
                record = self.figures.load(card_id)
            except ToolFailure:
                continue  # `_poll_figures` が名前を知らせる
            if record is not None and record.state in {RUNNING, GAVE_UP}:
                continue
            raw = self._figure_card(view, card_id)
            if raw is None:
                continue
            if (
                record is not None
                and record.state == DONE
                and record.card_sha256 == _sha(raw)
                and self.figures.has_script(card_id)
            ):
                continue
            return card_id, record
        return None

    def _launch_figure(self, ctx: _Context, card_id: str, before: FigureRecord | None) -> None:
        """図の書き手を起動する。起動の前に「作成中」の印を保存する（D25 §2.4 の照合の (0)）。"""
        previous = None
        if before is not None and before.state == NEEDED and before.attempts >= 1:
            # 利用上限で戻した試みは、前に渡した 1 回目の失敗の中身（`previous`）をそのまま使う
            # （戻した記録の結果は空なので、作り直さない）。
            previous = before.previous or before.previous_text()
        attempt = before.attempts + 1 if before is not None and before.state == NEEDED else 1
        record = FigureRecord(
            card=card_id,
            state=RUNNING,
            attempts=attempt,
            result=None,
            card_sha256=before.card_sha256 if before is not None else None,
            previous=previous,
            started_at=format_time(ctx.now),
            updated_at=format_time(ctx.now),
        )
        self.figures.save(record)
        try:
            self.ports.workers.launch(self._figure_request(record))
        except ToolFailure:
            # ツールの失敗（エージェント入力用ディレクトリの保存先が git の worktree の
            # 中にあるなど。人間の決定 2026-12-14）: 起動せず、図の作成の失敗にも数えない（記録を
            # 起動の前に戻す）。段の外のツールの失敗として Voyager Research Engine の出力の行に
            # 残り、次の 1 歩でやり直す。
            if before is None:
                self.figures.remove_status(card_id)
            else:
                self.figures.save(before)
            raise
        except (BundleOutOfScope, CommandNotAllowed) as exc:
            # エージェント入力用ディレクトリに許可の一覧の外が要る・起動のコマンドが一覧に無い: 今の
            # エージェントと同じく起動せずに全体を止める（安全の守り。図の作成の失敗には数えない。
            # カードは添えない）。
            if before is None:
                self.figures.remove_status(card_id)
            else:
                self.figures.save(before)
            identifier = "SEALED_NEEDED" if isinstance(exc, BundleOutOfScope) else "COST_RISK"
            self._stop_global(ctx, identifier, f"{FIGURE_ROLE}（カード {card_id}）: {exc}")
            return
        except WorkerUnavailable as exc:
            # 誤りの詳細（パス・誤りの番号など）は Voyager Research Engine の出力の行にだけ出し、
            # 記録と 2 回目のエージェント入力用ディレクトリに入る説明は決まった短い文にする。
            ctx.notes.append(f"{card_id}: 図の書き手を起動できない: {exc}")
            self._figure_failed(ctx, record, RESULT_LAUNCH_FAILED)
            return
        self.events.add(ctx.now, "figure_run", card=card_id, attempt=attempt)
        ctx.notes.append(f"{card_id}: 図の書き手を起動した（試み {attempt}）")

    def _conversion_stopped(self, ctx: _Context, card: CardState) -> bool:
        """この版に、換算が原因で失敗した期間が 1 つでもあれば、分析・報告の前に
        `CONVERSION_STALE` で止めて問う（D25 §4.6・§4.7）。止めた・調べ直すなら `True`。

        読むのは、期間ごとの run の識別子と状態、失敗した run の記録票の理由の種類だけ（成績は
        読まない）。問いに書くのは、理由の種類と期間の数だけ。調べるのは版ごとに 1 回だけで、
        答え「別の変更を選ぶ」の後は止めない。理由の種類の無い記録（前のプログラムで実行した run）
        は、換算が原因かもしれない期間として数える（円以外のペアだけ）。記録が無い・読めないときは
        ツールの失敗（1 回やり直し、だめなら止めて問う）。研究の保存先に届かなければ 6 時間まで
        待つ。
        """
        if card.checks.get(_CONVERSION_CHECK) != card.version:
            return False
        if card.symbol.endswith(_ACCOUNT_CURRENCY):  # 決済通貨が口座の通貨なら換算は要らない
            card.checks.pop(_CONVERSION_CHECK)
            return False
        version_dir = self.stores.version_dir(card.card_id, card.experiment, card.version)
        try:
            failed = self.ports.evaluation.failed_periods(self._working_dir(version_dir))
        except RunIdsUnreadable as exc:
            self._tool_failure(ctx, card, f"期間ごとの状態の記録を読めない: {exc}")
            return True
        periods: dict[str, set[str]] = {}
        for item in failed:
            kind = self._failure_kind(card, item.run_id)
            if kind is None:
                self._tool_failure(ctx, card, "失敗したバックテストの記録票を読めない")
                return True
            if kind != _OTHER_REASON_KIND:
                periods.setdefault(kind, set()).add(item.period)
        if periods:
            # 止まりの細部にも問いの文を持つ（issue が消されて問い直すとき、同じ文を出す）。
            question = conversion_question(periods)
            self._stop_card(ctx, card, "CONVERSION_STALE", question, question=question)
        card.checks.pop(_CONVERSION_CHECK)
        return bool(periods)

    def _failure_kind(self, card: CardState, run_id: str) -> str | None:
        """失敗した run の記録票の理由の種類（`CONVERSION_…`・`OTHER`・記録なし）。記録票が無い・
        読めなければ `None`。"""
        if not is_run_id(run_id):
            return None
        raw = self.stores.for_card(card.card_id).read(f"{run_prefix(run_id)}/manifest.json")
        try:
            item = json.loads(raw or b"")
            kind = item.get("reason_kind", _NO_REASON_KIND)
        except (ValueError, AttributeError):
            return None
        known = isinstance(kind, str) and re.fullmatch(r"[A-Z_]{1,40}", kind) is not None
        return kind if known or kind == _NO_REASON_KIND else None

    def _c7_analysis(self, ctx: _Context, card: CardState) -> None:
        if self._conversion_stopped(ctx, card):
            return
        pending = card.checks.get("pending_change")
        if isinstance(pending, str):
            # 前の 1 歩が受け取った変更の提案（事前登録の PR のコミットを作る前にツールが失敗した）:
            # 分析役を起動し直さずに同じ提案から続ける。
            self._improve(ctx, card, base64.b64decode(pending))
            return
        extra: dict[str, str] = {"note": card.redo_note} if card.redo_note else {}
        rejected = card.checks.get(_REJECTED_CHANGE_CHECK)
        if card.redo_note and isinstance(rejected, dict):
            # 退けた変更の提案と止まった理由の識別子（T40。D25 §4.7）。
            extra["rejected_change"] = str(rejected["change"])
            extra["rejected_reason"] = str(rejected["reason"])
        poll = self._worker(ctx, card, "analyst_change", extra)
        if poll is None:
            return
        if poll.status in {WorkerStatus.FAILED, WorkerStatus.LOST}:
            self._worker_failed(ctx, card, "analyst_change")
            return
        if poll.status is WorkerStatus.REJECTED:
            self._reject_change(
                ctx, card, poll.rejected_change, poll.reason or "CHANGE_OUT_OF_RULES"
            )
            return
        output = poll.output
        if not isinstance(output, ChangeOutput):
            self._worker_failed(ctx, card, "analyst_change")
            return
        card.retries.pop("worker:analyst_change", None)
        card.redo_note = None
        card.checks.pop(_REJECTED_CHANGE_CHECK, None)
        card.report.setdefault("memos", {})[str(card.version)] = {
            "path": output.memo_path,
            "sha256": output.memo_sha256,
        }
        if output.decision == "AMBIGUOUS":
            # 足りない部品の文は、issue が消されて問い直すときも同じ行を出せるよう、カードの状態に
            # 記録する（無ければ前の止まりの記録を消す。D49 §5.5 の 3、実装 PR 2 の選択 3）。
            if output.missing_component:
                card.checks[_MISSING_COMPONENT_CHECK] = output.missing_component
            else:
                card.checks.pop(_MISSING_COMPONENT_CHECK, None)
            self._reject_change(
                ctx,
                card,
                output.raw,
                "AMBIGUOUS_RULE",
                output.reason or "",
                appendix=missing_component_lines(output.reason or "", output.missing_component),
            )
            return
        if output.decision == "FINISH":
            if card.version < 2:
                self._reject_change(
                    ctx, card, output.raw, "CHANGE_OUT_OF_RULES", "「終える」は版 2 の後から"
                )
                return
            card.phase = CardPhase.C8.name
            return
        if card.version >= 3:
            self._reject_change(
                ctx, card, output.raw, "CHANGE_OUT_OF_RULES", "版 3 の後は改善しない（決定 103）"
            )
            return
        card.checks["pending_change"] = base64.b64encode(output.raw).decode("ascii")
        self._improve(ctx, card, output.raw)

    def _reject_change(
        self,
        ctx: _Context,
        card: CardState,
        raw_change: bytes | None,
        identifier: str,
        detail: str = "",
        *,
        appendix: Sequence[str] = (),
    ) -> None:
        """変更の提案を退けて止める。提案と理由の識別子をカードの状態に残し、答え「別の変更を
        選ぶ」（T40）で起動し直す分析役の入力用ディレクトリに入れる（D25 §4.7）。"""
        if raw_change:
            card.checks[_REJECTED_CHANGE_CHECK] = {
                "change": base64.b64encode(raw_change).decode("ascii"),
                "reason": identifier,
            }
        else:
            card.checks.pop(_REJECTED_CHANGE_CHECK, None)
        self._stop_card(ctx, card, identifier, detail, appendix=appendix)

    def _improve(self, ctx: _Context, card: CardState, raw_change: bytes) -> None:
        """段 6: 変更の提案を検査し、改善後の事前登録の定型 PR を作る（T17・T18）。

        ツールの失敗で戻るときは、受け取った提案（`checks["pending_change"]`）を残す。それ以外
        （止まる・PR のコミットを作った）は提案を使い終えたものとして消す。
        """
        view = self._view(ctx)
        raw_card = view.read(card_path("taken", card.card_id))
        if raw_card is None:
            self._tool_failure(ctx, card, "taken/ のカードが origin/main に無い")
            return
        try:
            screened = check_change(
                view, card=raw_card, change=raw_change, from_version=card.version
            )
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        if not screened.passed or screened.prereg is None or screened.verification is None:
            card.checks.pop("pending_change", None)
            identifier = screened.reason or "CHANGE_OUT_OF_RULES"
            if identifier == "CHANGE_PREREG_REJECTED":
                self._count_failure(ctx, FAIL_PREREG)
            self._reject_change(ctx, card, raw_change, identifier)
            return
        try:
            checks = self.ports.evaluation.prepare(self.paths.exec_worktree, screened.verification)
        except PrepareFailed:
            card.checks.pop("pending_change", None)
            self._count_failure(ctx, FAIL_PREREG)
            self._reject_change(
                ctx, card, raw_change, "CHANGE_PREREG_REJECTED", "準備の検査に通らない"
            )
            return
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        prereg: Preregistration = screened.prereg
        version = prereg.version
        files: dict[str, bytes | None] = dict(prereg.files)
        files[change_path(card.card_id, version)] = raw_change
        files[prereg_note_path(card.card_id, version)] = prereg_note(prereg, checks)
        self._queue_pr(
            ctx,
            card,
            files,
            prereg_pull(
                card=card.card_id,
                version=version,
                experiment=prereg.experiment_id,
                at=format_time(ctx.now),
                trials=prereg.trial_count,
                files={path: body for path, body in files.items() if body is not None},
            ),
            record={"kind": "prereg", "version": version},
        )
        card.checks.pop("pending_change", None)
        card.version = version
        card.trial_counts[str(version)] = prereg.trial_count
        card.run = None
        card.phase = CardPhase.C2.name

    # C8 報告中（T21）

    def _c8_report(self, ctx: _Context, card: CardState) -> None:
        if self._conversion_stopped(ctx, card):
            return
        poll = self._worker(ctx, card, "analyst_report")
        if poll is None:
            return
        output = poll.output
        if poll.status is WorkerStatus.REJECTED:
            self._stop_card(ctx, card, poll.reason or "CHANGE_OUT_OF_RULES")
            return
        if poll.status is not WorkerStatus.DONE or not isinstance(output, ReportOutput):
            self._worker_failed(ctx, card, "analyst_report")
            return
        card.retries.pop("worker:analyst_report", None)
        card.report["text"] = {
            "prediction": output.prediction,
            "change_reasons": list(output.change_reasons),
            "change_contents": list(output.change_contents),
        }
        card.report["comparison"] = {
            "path": output.comparison_path,
            "sha256": output.comparison_sha256,
        }
        card.checks.pop("verifier", None)
        card.phase = CardPhase.C9.name

    # C9 報告の検査中（T22〜T25）

    def _note_empty_prereg(self, ctx: _Context, card: CardState) -> None:
        """関門の不合格の原因が、事前登録のコミットの記録の空なら、ログと出来事の記録に 1 行ずつ
        残す（決定 D46-U37。棄却は変えない。知らせの issue は出さない）。"""
        empty = [v for v in range(1, card.version + 1) if not card.prereg_commits.get(str(v))]
        if not empty:
            return
        self.events.add(ctx.now, "gate_prereg_missing", card=card.card_id, versions=empty)
        shown = "・".join(str(version) for version in empty)
        ctx.notes.append(
            f"{card.card_id}: 関門の不合格の原因: 事前登録のコミットの記録が空（版 {shown}）"
        )

    def _c9_verify(self, ctx: _Context, card: CardState) -> None:
        if "gate" not in card.checks:
            if card.repro is None:
                return  # 元の実験の再現を待つ（関門の機械の項目の 4）
            report_codes: dict[str, int] | None = None
            if self._aws(card):
                # 項目 3（レポートの作り直し）は外の計算機の軽い仕事（D37 の仮置き 25）。全版の
                # 仕事が終わるまで待つ。
                report_codes = self._cloud_reports(ctx, card)
                if report_codes is None:
                    return
            inputs = GateInputs(
                card_id=card.card_id,
                experiment=card.experiment,
                versions=tuple(range(1, card.version + 1)),
                prereg_commits=dict(card.prereg_commits),
                executions={key: dict(value) for key, value in card.executions.items()},
                repro=card.repro,
                report_codes=report_codes,
            )
            try:
                result = self.ports.gate.check(inputs)
            except CommandNotAllowed as exc:
                self._stop_global(ctx, "COST_RISK", f"gate: {exc}", card=card.card_id)
                return
            except ToolFailure as exc:
                self._tool_failure(ctx, card, str(exc))
                return
            card.checks["gate"] = [[item, ok] for item, ok in result.items]
            for name in [name for name in card.procs if name.startswith(_REPORT_PROC)]:
                card.procs.pop(name, None)
        # 結果は状態に残してから当てる（棄却の PR のコミットが作れずにやり直すとき、関門の不合格を
        # 忘れて確かめ役へ進まない）。
        if not all(ok for _, ok in card.checks["gate"]):
            self._reject(ctx, card, "GATE_FAILED", source="taken")
            self.events.add(ctx.now, "gate_fail", card=card.card_id)
            self._note_empty_prereg(ctx, card)
            return
        if "verifier" not in card.checks:
            poll = self._worker(ctx, card, "verifier")
            if poll is None:
                return
            output = poll.output
            if poll.status is not WorkerStatus.DONE or not isinstance(output, VerdictOutput):
                self._worker_failed(ctx, card, "verifier")
                return
            card.retries.pop("worker:verifier", None)
            if not output.passed:
                card.verifier_failures += 1
                if card.verifier_failures == 1:
                    card.checks.pop("gate", None)
                    card.phase = CardPhase.C8.name
                    return
            card.checks["verifier"] = {
                "result": "PASS" if output.passed else "FAIL",
                "reasons": list(output.reasons),
            }
        if card.checks["verifier"].get("result") != "PASS":
            self._reject(ctx, card, "VERIFIER_FAILED", source="taken")
            self.events.add(ctx.now, "gate_fail", card=card.card_id)
            return
        self._open_report_pr(ctx, card)
        self.events.add(ctx.now, "gate_pass", card=card.card_id)
        card.checks["gate_passed"] = True
        if "review" not in card.reservations:
            card.reservations.append("review")
        card.phase = CardPhase.C10.name

    def _report_document(self, card: CardState) -> bytes:
        text = card.report.get("text", {})
        verifier = card.checks.get("verifier", {})
        return dump_document(
            {
                "schema_version": 1,
                "card": card.card_id,
                "final_version": card.version,
                "text": {
                    "prediction": text.get("prediction", ""),
                    "change_reasons": list(text.get("change_reasons", [])),
                    "change_contents": list(text.get("change_contents", [])),
                },
                "comparison": dict(card.report.get("comparison", {})),
                "gate": {
                    "items": [
                        {"item": int(item), "result": "PASS" if ok else "FAIL"}
                        for item, ok in card.checks.get("gate", [])
                    ],
                    "verifier": {
                        "result": verifier.get("result", "FAIL"),
                        "reasons": list(verifier.get("reasons", [])),
                    },
                },
            }
        )

    def _open_report_pr(self, ctx: _Context, card: CardState) -> None:
        view = self._view(ctx)
        raw = view.read(card_path("taken", card.card_id))
        files: dict[str, bytes | None] = {
            f"{LOOPS_DIR}/{card.card_id}/report.yaml": self._report_document(card),
            outcome_path(card.card_id): outcome_bytes(
                card.card_id, reason="REPORTED", at=format_time(ctx.now), last_version=card.version
            ),
        }
        if raw is not None:
            files[card_path("done", card.card_id)] = raw
            files[card_path("taken", card.card_id)] = None
        self._queue_pr(
            ctx,
            card,
            files,
            report_pull(
                card=card.card_id,
                version=card.version,
                experiment=card.experiment or "unknown",
                at=format_time(ctx.now),
                files={path: body for path, body in files.items() if body is not None},
            ),
            record={"kind": "report", "version": card.version},
        )
        card.outcome = "REPORTED"
        self._after_done(ctx)

    # C10 入口・審査中（T26〜T30）

    def _c10_review(self, ctx: _Context, card: CardState) -> None:
        self._poll_done_pr(ctx, card)
        proc = card.procs.get("review")
        if proc is None:
            if "review" in card.reservations and self.ports.evaluation.declaration_required():
                card.reservations.remove("review")
                self._stop_card(ctx, card, "REVIEW_NEEDS_DECLARATION")
            return
        if proc.get("result") is not None:
            pending = {"version": card.version, "purpose": "review"} in card.exec_requests
            if not pending:
                # 審査の行の実行記録の PR は停止中（C13）に入った: 外れて戻った今、結果に従う。
                self._review_recorded(ctx, card)
            return  # 審査台帳の行の実行記録の PR を待つ（`_exec_flow`）
        code = self._proc_exit(ctx, proc)
        info = card.executions.get(str(card.version), {})
        eid, execution = str(info.get("experiment_id")), int(info.get("execution", 0))
        ledger = self._exec_file(REVIEW_LEDGER)
        if code is None:
            if self._proc_alive(ctx, proc):
                return
            # この起動の前からあった行（「保留」の後のやり直しなら古い「保留」）は読まず、起動の
            # 後に書かれた最新の行だけを見る（Codex 7 巡目の指摘 1）。
            prior = int(proc.get("prior_rows", 0) or 0)
            recorded = review_result(ledger, eid, execution, after=prior)
            if recorded is None:
                card.procs.pop("review", None)
                if self._retry_or_stop(ctx, card, "REVIEW_FAILED"):
                    card.reservations.append("review")
                return
            code = {"PROCEED": 0, "DO_NOT_PROCEED": 7, "DEFERRED": 8}[recorded]
        if code not in {0, 7, 8}:
            card.procs.pop("review", None)
            if self._retry_or_stop(ctx, card, "REVIEW_FAILED"):
                card.reservations.append("review")
            return
        entered = has_candidate_row(ledger, eid, execution)
        self.events.add(ctx.now, "entrance_pass" if entered else "entrance_fail", card=card.card_id)
        result = {0: "ADVANCE", 7: "NOT_ADVANCE", 8: "DEFERRED"}[code]
        if entered:
            kind = {0: "review_advance", 7: "review_not", 8: "review_deferred"}[code]
            self.events.add(ctx.now, kind, card=card.card_id)
        proc["result"] = result
        card.review = result
        self._request_exec(ctx, card, "review")

    def _review_recorded(self, ctx: _Context, card: CardState) -> None:
        """審査の行の実行記録の PR が入った（または行が無い）: 結果に従う（T28〜T30）。"""
        card.procs.pop("review", None)
        if card.review == "ADVANCE":
            card.phase = CardPhase.C11.name
        elif card.review == "DEFERRED":
            self._stop_card(ctx, card, "REVIEW_DEFERRED")
        else:
            self._finish(ctx, card, "NOT_CANDIDATE")

    def _poll_done_pr(self, ctx: _Context, card: CardState) -> None:
        """一巡の報告の PR（C10〜C14 で遅れて入りうる）。merge されたら外す。"""
        if card.pr is None or card.pr.get("kind") not in {"report", "done"}:
            return
        status = self._poll_pr(ctx, card)
        if status is not None and status.state is PrState.MERGED:
            card.pr = None

    # C11 関所 1 待ち（T31〜T34）

    def _c11_fix(self, ctx: _Context, card: CardState) -> None:
        self._poll_done_pr(ctx, card)
        fix_pr = card.checks.get("fix_pr")
        if isinstance(fix_pr, int):
            # 関所 1 の PR は定型 PR（`card.pr`）とは別に持つ（遅れた一巡の報告の PR と並びうる）。
            status = self._pr_status(ctx, fix_pr)
            if status.state is PrState.MERGED:
                ctx.state.last_human_answer_at = status.closed_at or format_time(ctx.now)
                card.checks.pop("fix_pr")
                card.reservations.append("final")
                card.phase = CardPhase.C12.name
            elif status.state is PrState.CLOSED:
                ctx.state.last_human_answer_at = status.closed_at or format_time(ctx.now)
                card.checks.pop("fix_pr")
                self._finish(ctx, card, "HUMAN_DECLINED")
            elif status.checks is Checks.FAIL:
                self._ci_failed(ctx, card, fix_pr)
            return
        if not self.ports.evaluation.fix_available():
            self._stop_card(ctx, card, "FIXATION_TOOL_MISSING")
            return
        if card.fix_retry_after and ctx.now < parse_time(card.fix_retry_after):
            return
        info = card.executions.get(str(card.version), {})
        execution = int(info.get("execution", 0))
        proc = card.procs.get("fix")
        if proc is None:
            if self._stopped(ctx):
                return
            # 固定は版のディレクトリに書かない: AWS のカードは、この起動だけの作業用の写し（審査の
            # 数値の記録 `review/<nonce>/` を含む）を渡す。Mac のカードは正本のパスのまま（D37
            # §5.3.4）。
            version_dir = self._private_copy(
                card,
                "fix",
                self.stores.version_dir(card.card_id, card.experiment, card.version),
            )
            command = [
                *self.ports.odyssey,
                "experiment",
                "fix",
                "--experiment-dir",
                str(version_dir),
                "--execution",
                str(execution),
                "--repo-root",
                str(self.paths.exec_worktree),
                "--snapshots",
                str(self.paths.snapshots),
                "--by",
                RUNNER_BY,
            ]
            self._spawn(ctx, card, "fix", command, slots=0, cwd=self.paths.exec_worktree)
            return
        code = self._proc_exit(ctx, proc)
        if code is None:
            if not self._proc_alive(ctx, proc):
                card.procs.pop("fix", None)
                self._tool_failure(ctx, card, "固定の前の検査が途中で止まった")
            return
        # 終了コード: 0 = 固定の記録を書いた、8 = 延期（窓の長さだけ・先の候補の最終検証が
        # 終わっていないだけ。決定 210）、7 = 固定の前の検査の不合格。ほか（7・8 以外の 0 でない
        # 値）はすべてツールの失敗（PR #193 の仮置き 6）。
        if code != 0:
            card.procs.pop("fix", None)
        if code == 8:
            card.fix_retry_after = format_time(ctx.now + FIX_DEFER)
            return
        if code == 7:
            self._stop_card(ctx, card, "FIXATION_CHECK_FAILED")
            return
        if code != 0:
            self._tool_failure(ctx, card, f"固定のコマンドの終了コード {code}")
            return
        # この実行の保存先だけを見る（`<experiment_id>/<execution>/`。別のカードの固定の記録が同じ
        # worktree に並んでも取り違えない。Codex 6 巡目の指摘 2）。
        eid = str(info.get("experiment_id"))
        records = self.ports.git.exec_untracked(f"{CANDIDATE_FIXES}{eid}/{execution}/")
        if len(records) != 1:
            card.procs.pop("fix", None)
            self._stop_card(ctx, card, "FIXATION_CHECK_FAILED", "固定の記録が 1 つに決まらない")
            return
        record = self.paths.exec_worktree / records[0]
        body = record.read_bytes()
        output = Path(proc["state_dir"]) / "output.log"
        lines = output.read_text(encoding="utf-8").splitlines() if output.is_file() else []
        text = fix_pull(
            card=card.card_id,
            experiment=card.experiment,
            execution=execution,
            at=format_time(ctx.now),
            check_lines=lines,
            reason_lines=card_reason_lines(self._card_on_main(ctx, card)),
        )
        # 固定の記録をコミットにして送信待ちを状態に残してから、処理を外し、worktree から消す
        # （送信が失敗しても、固定の前の検査を実行し直さずに同じコミットを送り直す）。
        self._queue_pr(
            ctx,
            card,
            {records[0]: body},
            text,
            record={"target": "fix"},
        )
        card.procs.pop("fix", None)
        self.store.save_card(card)
        record.unlink()

    def _card_on_main(self, ctx: _Context, card: CardState) -> Card | None:
        """main の `taken/` か `done/` のカード（関所 1 の PR の本文に理由の欄を写すため。D47
        §3.5）。一巡の報告の PR が merge されるとカードは `done/` に移るので、`taken/` に無ければ
        `done/` を読む（中身は同じ）。

        どちらにも無い・読めないなら `None`（本文に「読めなかった」と書き、PR は止めずに作る）。
        """
        view = self._view(ctx)
        raw = view.read(card_path("taken", card.card_id))
        if raw is None:
            raw = view.read(card_path("done", card.card_id))
        if raw is None:
            return None
        try:
            return parse_card(raw)
        except CardFormatError:
            return None

    # C12 最終検証中（T35〜T38）

    def _main_final_ledger(self) -> bytes | None:
        path = self.paths.repo / FINAL_LEDGER
        return path.read_bytes() if path.is_file() else None

    def _final_recorded_on_origin(self, ctx: _Context, card: CardState) -> bool:
        """最終検証の台帳のこの実行の行が origin にあるか（結果の記録が main に入った）。"""
        info = card.executions.get(str(card.version), {})
        data = self._view(ctx).read(FINAL_LEDGER)
        return has_candidate_row(
            data, str(info.get("experiment_id")), int(info.get("execution", 0))
        )

    def _snapshots_on_origin(self) -> str:
        try:
            return self.paths.snapshots.relative_to(self.paths.repo).as_posix()
        except ValueError:
            return "data/snapshots"

    def _final_consumed_on_origin(self, ctx: _Context, card: CardState) -> bool:
        """この実行の最終検証の消費が origin にあるか（D25 §4.7・T38）。正本は origin の既定の
        ブランチの消費の記録（`<snapshots>/<snapshot>/access_log.jsonl` の消費の行。D09 §9.10.4）
        で、消費の行を push した後、結果を書く前に止まった（状態 C）ときも消費済みと見る。結果の
        台帳の行は消費の後にしか書かれないので、あれば消費済み。Codex 5 巡目の指摘 1。"""
        if self._final_recorded_on_origin(ctx, card):
            return True
        info = card.executions.get(str(card.version), {})
        eid, execution = str(info.get("experiment_id")), int(info.get("execution", 0))
        view = self._view(ctx)
        prefix = self._snapshots_on_origin()
        return any(
            has_consumption_row(view.read(path), eid, execution)
            for path in view.list(prefix)
            if path.endswith("/access_log.jsonl")
        )

    def _c12_final(self, ctx: _Context, card: CardState) -> None:
        if card.pr is not None and card.pr.get("kind") == "final":
            status = self._poll_pr(ctx, card)
            if status is None or status.state is not PrState.MERGED:
                return
            card.pr = None
            # merge を覚えておく（メインの worktree の戻しで止まっても、確かめ直しの答えの後に
            # 戻しからやり直す）。
            card.checks["final_merged"] = True
        if card.checks.get("final_merged"):
            git = self.ports.git
            matches = git.main_file_matches(FINAL_LEDGER, ctx.origin)
            if matches:
                git.main_restore(FINAL_LEDGER)
            checkout = git.main_checkout()
            # 戻しの後に（早送りの前に）Voyager Research Engine が止まったときは、メインの
            # worktree に変更が無い（戻しは済んでいる）ので、そのまま早送りへ進む。
            if matches or checkout.clean:
                if checkout.clean and git.is_ancestor(checkout.head, ctx.origin):
                    git.main_fast_forward(ctx.origin)
                card.checks.pop("final_merged", None)
                self._finish(ctx, card, "FINAL_VALIDATED")
            else:
                self._stop_card(ctx, card, "MAIN_CHECKOUT_NOT_READY", "最終検証の台帳の戻し")
            return
        self._poll_done_pr(ctx, card)
        info = card.executions.get(str(card.version), {})
        eid, execution = str(info.get("experiment_id")), int(info.get("execution", 0))
        if card.checks.get("final_recovered"):
            self._open_final_pr(ctx, card, execution)
            return
        proc = card.procs.get("final")
        if proc is None:
            return  # 空きとメインの worktree の検査を待つ（`_schedule`）
        code = self._proc_exit(ctx, proc)
        if code is None and self._proc_alive(ctx, proc):
            return
        if not self._final_copy_closed(ctx, card):
            # AWS のカード: 封印の写しは消した。`final/` の正本への反映を待つ（届かない・
            # 食い違い）。
            return
        if code is None:
            if has_candidate_row(self._main_final_ledger(), eid, execution):
                code = 0
            else:
                card.procs.pop("final", None)
                self._stop_card(ctx, card, "FINAL_VALIDATION_FAILED", "プロセスが消えた")
                return
        if code == 0:
            # 記録の PR のコミットと送信待ちを状態に残してから処理を外す（コミットか送信が
            # 失敗しても、次の 1 歩が同じ終わりから作り直すか送り直す。Codex 3 巡目の指摘 1）。
            self._open_final_pr(ctx, card, execution)
            card.procs.pop("final", None)
            return
        card.procs.pop("final", None)
        if code in FINAL_STATE_A and not self._final_consumed_on_origin(ctx, card):
            if self._retry_or_stop(ctx, card, "FINAL_VALIDATION_FAILED", key="FINAL_STATE_A"):
                card.reservations.append("final")
            return
        self._stop_card(ctx, card, "FINAL_VALIDATION_FAILED", f"終了コード {code}")

    def _open_final_pr(self, ctx: _Context, card: CardState, execution: int) -> None:
        if card.pr is not None:
            # 遅れた一巡の報告の PR がまだ入っていない: 先に入るのを待つ（次の 1 歩で作る）。
            card.checks["final_recovered"] = True
            return
        data = self._main_final_ledger() or b""
        files: dict[str, bytes | None] = {FINAL_LEDGER: data}
        before = self._view(ctx).read(FINAL_LEDGER) or b""
        text = final_pull(
            card=card.card_id,
            version=card.version,
            experiment=card.experiment,
            execution=execution,
            at=format_time(ctx.now),
            lines=len(data.splitlines()) - len(before.splitlines()),
            files={FINAL_LEDGER: data},
        )
        self._queue_pr(ctx, card, files, text, record={"kind": "final", "version": card.version})
        card.checks.pop("final_recovered", None)

    # AWS のカードの最終検証の作業用の写し（D37 §5.3.4・§12 の順 8、決定 14、実装 PR 8）

    def _final_copy_record(self, card_id: str) -> Path:
        """取ってきた写しの記録（カードの状態のファイルとは別の保存先。D37 の仮置き 62）。"""
        return self.paths.cloud_dir / "final_copy" / f"{card_id}.json"

    def _final_work_parent(self) -> Path:
        """作業用の写しの保存先（リポジトリの外。起動ごとの写しと同じ `private/` の下）。"""
        return self._workcopy_root() / "private"

    def _final_copy_in_use(self, ctx: _Context, card: CardState) -> bool:
        """最終検証を起動すると封印の写しを共有しうるか（同時に 1 本。決定済み（D37 第0.1節 31））。

        ほかのカードの写しの記録がある、または（このカードが AWS のカードなら）ほかのカードの
        最終検証が実行中。
        """
        folder = self.paths.cloud_dir / "final_copy"
        if folder.is_dir() and any(path.stem != card.card_id for path in folder.glob("*.json")):
            return True
        if not self._aws(card):
            return False
        return any(
            other.card_id != card.card_id and other.procs.get("final") is not None
            for other in ctx.cards.values()
        )

    def _final_plan_path(self, card_id: str) -> Path:
        return self.paths.cloud_dir / "reflect" / f"{card_id}--final.json"

    def _open_final_copy(self, ctx: _Context, card: CardState) -> Path | None:
        """候補の版のディレクトリ・run の詳細・封印のデータを取ってきて、最終検証のコマンドに渡す
        版のディレクトリのパスを返す。取ってこられなければ、写しを残さずに `None`。

        - 届かない: 6 時間まで変化なしで待つ（D37 の仮置き 19）。
        - 空きが足りない: 実行中の重い処理があれば待つ。無ければカードのツールの失敗で止めて問う
          （決定済み（D37 第0.1節 31））。
        - 権限・設定の誤り・候補の run の詳細が無い: ツールの失敗（1 回やり直し → 止めて問う）。

        失敗の文（カードの理由・止まりの問いに渡す）は封印の物の件数だけ。名前・大きさは診断として
        Mac の中の 1 歩のログにだけ書く（D37 第0.1節 31 の B）。

        いちばん先に、作業用の写しの保存先がメインの worktree と同じディスクかを確かめる。違えば何も
        動かさずに、設定の誤りとしてカードを止めて問う（やり直しても直らないので、1 回やり直しは
        しない。問いの文に直し方を載せる。D37 第0.1節 31 の D）。
        """
        try:
            final_copy.check_same_disk(self._final_work_parent(), self.paths.repo)
        except WorkcopyOnOtherDisk as exc:
            self._note_diagnosis(ctx, card, exc)
            self._stop_card(ctx, card, "TOOL_FAILURE", str(exc), appendix=(str(exc),))
            return None
        except ToolFailure as exc:
            self._tool_failure(ctx, card, f"最終検証の作業用の写し: {exc}")
            return None
        except OSError as exc:
            self._tool_failure(ctx, card, f"作業用の写しの保存先のディスクを確かめられない: {exc}")
            return None
        record = self._final_copy_record(card.card_id)
        if record.exists() and not self._final_copy_closed(ctx, card):
            return None  # 前の写しの後始末が済むまで起動しない
        try:
            cloud = self._cloud()
            remote = self._remote()
        except ToolFailure as exc:
            self._tool_failure(ctx, card, f"最終検証の作業用の写し: {exc}")
            return None
        reader = cloud.final_reader
        if reader is None:
            self._tool_failure(ctx, card, "最終検証の読み手の口が無い（AWS の口の組み立て）")
            return None
        name = session_name(card.card_id)

        def space_ok(total: int) -> bool:
            free = self._free_disk()
            return free >= self._disk_need(ctx, card, "final", free) + total

        def run_ids(path: Path) -> tuple[str, ...]:
            try:
                return self.ports.evaluation.run_ids(path)
            except RunIdsUnreadable as exc:
                raise ToolFailure(f"候補の版の run の識別子を読めない: {exc}") from exc

        try:
            opened = open_copy(
                record,
                card_id=card.card_id,
                version_dir=VersionDir(remote, version_prefix(card.experiment, card.version)),
                work_root=self._final_work_parent() / f"{card.card_id}--final",
                run_ids_of=run_ids,
                runs=cloud.research_reader or StoreDownloader(remote),
                sealed=lambda: reader(name),
                places=sealed_places(self.paths.snapshots, self.paths.repo),
                space_ok=space_ok,
            )
        except ToolFailure as exc:
            self._note_diagnosis(ctx, card, exc)
            self._final_copy_failed(ctx, card, exc)
            return None
        ctx.cloud_ok = True
        ctx.notes.append(f"{card.card_id}: 最終検証の作業用の写しを取ってきた")
        return opened

    def _note_diagnosis(self, ctx: _Context, card: CardState, exc: BaseException) -> None:
        """封印の物の名前・大きさを含む診断を、Mac の中の 1 歩のログにだけ書く（カードの理由・
        止まりの問いには写さない。D37 第0.1節 31 の B）。"""
        found = diagnosis_of(exc)
        if found:
            ctx.notes.append(
                f"{card.card_id}: 最終検証の作業用の写しの診断（Mac の中だけ）: {found}"
            )

    def _final_copy_failed(self, ctx: _Context, card: CardState, exc: ToolFailure) -> None:
        """作業用の写しを取ってこられなかったときの扱い（文は `str(exc)`。件数だけ）。"""
        if isinstance(exc, NotEnoughSpace):
            if self._used(ctx)[1]:
                ctx.notes.append(f"{card.card_id}: {exc}（実行中の処理を待つ）")
            else:
                self._stop_card(ctx, card, "TOOL_FAILURE", str(exc))
        elif isinstance(exc, StoreUnavailable | CloudUnavailable):
            self._cloud_unreachable(ctx, card, f"最終検証の作業用の写し: {exc}")
        else:
            self._tool_failure(ctx, card, f"最終検証の作業用の写し: {exc}")

    def _final_copy_closed(self, ctx: _Context, card: CardState) -> bool:
        """最終検証が終わった後の後始末（記録が無ければ `True`。Mac のカードは記録を作らない）。

        封印の写しを消す（手元だけ。必ず先）→ 前の試みの run の詳細をメインの worktree へ移して残す
        （手元だけ。D37 第0.1節 31 の A）→ `final/` を正本に反映する（前の試みの run の詳細は除く）→
        作業用の写しを消す。届かなければ 6 時間まで待ち、食い違いは `VERSION_DIR_CONFLICT`（正本は
        変えず、作業用の写しは残す。D37 §5.6）。どちらも `False`（最終検証の処理の印を残し、
        次の 1 歩でやり直す）。
        """
        record = self._final_copy_record(card.card_id)
        if not record.exists():
            return True
        if card.card_id in ctx.sealed_left:
            return False  # この 1 歩の片づけで封印の写しを消せなかった（数え済み。E）
        try:
            result = close_copy(
                record,
                store=self._remote(),
                plan_path=self._final_plan_path(card.card_id),
                work_parent=self._final_work_parent(),
                # 前の試みの run の詳細はメインの worktree に残す（D37 第0.1節 31 の A）
                keep_root=self.paths.repo,
            )
        except (StoreUnavailable, CloudUnavailable) as exc:
            self._cloud_unreachable(ctx, card, f"最終検証の記録の反映: {exc}")
            return False
        except VersionDirConflict as exc:
            self._stop_card(ctx, card, "VERSION_DIR_CONFLICT", f"最終検証の記録の反映: {exc}")
            return False
        except SealedFailure as exc:
            self._note_diagnosis(ctx, card, exc)
            self._sealed_left(ctx, card, exc)
            return False
        except ToolFailure as exc:
            self._note_diagnosis(ctx, card, exc)
            self._tool_failure(ctx, card, f"最終検証の作業用の写しの後始末: {exc}")
            return False
        ctx.cloud_ok = True
        written = 0 if result is None else result.written
        ctx.notes.append(
            f"{card.card_id}: 最終検証の作業用の写しを消した（final/ の反映 {written} 件）"
        )
        return True

    def _sweep_final_copies(self, ctx: _Context) -> None:
        """最終検証の処理が実行中でない写しを片づける（Voyager Research Engine が途中で止まった・
        処理の印が答えで外れた・起動の前に止まった）。

        封印の写しは、処理が終わっていれば（印が残っていても）すぐ消す（手元だけ）。処理の印が無い
        写しは、`final/` の反映と作業用の写しの削除まで行う。実行中の処理の写しには触れない。

        封印の写しを消せなければ、写しの持ち主のカードを「1 回やり直し → 止めて問う」（D37 第0.1節
        31 の E）。処理の印があって C12 の段にいるカードは、C12 の段の後始末が同じ扱いをする（同じ
        1 歩で 2 回数えない）。持ち主のカードが無い写しは、1 歩のログに書き、人間が片づけるまで
        待つ（その間はどの最終検証も起動しない。第5.3.7節の 14）。
        """
        idle, failed = self._remove_finished_sealed(ctx)
        for path, exc in failed:
            card = ctx.cards.get(path.stem)
            if card is None:
                ctx.notes.append(
                    f"{path.stem}: カードの無い最終検証の封印の写しを消せない（人間が片づけるまで"
                    "待つ）"
                )
            elif card.procs.get("final") is None or _phase(card) is not CardPhase.C12:
                self._sealed_left(ctx, card, exc)
        for path in idle:
            card = ctx.cards.get(path.stem)
            if card is None:
                ctx.notes.append(f"{path.stem}: カードの無い最終検証の写しの記録が残っている")
                continue
            if card.procs.get("final") is None:
                self._final_copy_closed(ctx, card)
            # 処理の印が残っていれば、反映は C12 の段が行う

    def _sealed_left(self, ctx: _Context, card: CardState, exc: ToolFailure) -> None:
        """封印の写しを消せない: 1 回目は次の 1 歩でやり直し、2 回目でカードをツールの失敗で止めて
        問う（D37 第0.1節 31 の E）。問いには、封印の写しが Mac に残っていることと、件数と失敗の
        種類だけを出す（名前・パス・大きさは Mac の中の 1 歩のログだけ。B）。止まっている間も、
        答えの後も、1 歩ごとに消すのを試し、消せるまで最終検証の先へ進まない。"""
        if card.card_id in ctx.sealed_left:
            return  # この 1 歩では数え済み（片づけと起動の前の後始末の両方で失敗した）
        ctx.sealed_left.add(card.card_id)
        if isinstance(exc, SealedFailure):
            text = str(exc)  # 件数と失敗の種類だけ（`final_copy` が作る文）
        else:
            # 記録が読めない・書けないなど: 文にパスが入りうるので、問いには固定の文だけを出す。
            text = (
                f"封印の写しの記録を扱えない（{type(exc).__name__}。詳細は Mac の 1 歩のログに"
                "だけ書いた）"
            )
            ctx.notes.append(f"{card.card_id}: 封印の写しの診断（Mac の中だけ）: {exc}")
        if card.retries.get("TOOL_FAILURE", 0) == 0:
            card.retries["TOOL_FAILURE"] = 1
            ctx.notes.append(f"{card.card_id}: 封印の写しを消せない（次の 1 歩でやり直す）: {text}")
            return
        self._stop_card(
            ctx,
            card,
            "TOOL_FAILURE",
            f"封印の写しを消せない: {text}",
            appendix=(f"最終検証のために取ってきた封印のデータの写しが Mac に残っている: {text}",),
        )

    def _remove_finished_sealed(
        self, ctx: _Context
    ) -> tuple[list[Path], list[tuple[Path, ToolFailure]]]:
        """実行中でない最終検証の封印の写しを消す（手元の操作だけ。通信の前にも呼ぶ。Codex
        1 巡目）。消せた（または無かった）写しの記録のパスと、消せなかった写しの記録のパスと
        失敗を返す。"""
        folder = self.paths.cloud_dir / "final_copy"
        if not folder.is_dir():
            return [], []
        idle: list[Path] = []
        failed: list[tuple[Path, ToolFailure]] = []
        for path in sorted(folder.glob("*.json")):
            card = ctx.cards.get(path.stem)
            proc = None if card is None else card.procs.get("final")
            if (
                proc is not None
                and self._proc_exit(ctx, proc) is None
                and self._proc_alive(ctx, proc)
            ):
                continue
            try:
                removed = remove_sealed(path)
            except ToolFailure as exc:
                ctx.notes.append(f"{path.stem}: 封印の写しを消せない（次の 1 歩）: {exc}")
                if diagnosis_of(exc):
                    ctx.notes.append(f"{path.stem}: 診断（Mac の中だけ）: {diagnosis_of(exc)}")
                failed.append((path, exc))
                continue
            if removed:
                ctx.notes.append(f"{path.stem}: 最終検証の封印の写しを消した（{removed} 件）")
            idle.append(path)
        return idle, failed

    def _remove_sealed_offline(self, state: GlobalState, now: datetime) -> tuple[str, ...]:
        """1 歩の最初（取得などの通信の前）に、終わった最終検証の封印の写しを消す。通信が
        失敗して 1 歩が途中で終わっても、封印の写しは手元に残らない（Codex 1 巡目）。"""
        if not (self.paths.cloud_dir / "final_copy").is_dir():
            return ()
        try:
            cards = {card_id: self.store.load_card(card_id) for card_id in state.cards}
            ctx = _Context(state=state, cards=cards, now=now, origin="")
            self._remove_finished_sealed(ctx)
        except Exception as exc:  # noqa: BLE001 - 1 歩の残りで同じ片づけをもう一度行う
            return (f"封印の写しの先の片づけに失敗（1 歩の中でやり直す）: {exc}",)
        return tuple(ctx.notes)

    # C14 終わり

    def _c14_done(self, ctx: _Context, card: CardState) -> None:
        self._poll_done_pr(ctx, card)

    def _finish(self, ctx: _Context, card: CardState, outcome: str) -> None:
        card.phase = CardPhase.C14.name
        card.reservations = []
        if card.outcome is None:
            card.outcome = outcome
        # 基準の試みはカードの終わりに数えない（週の要約の件数を変えない。D45 実装 A-2）。
        kind = "baseline_attempt_finished" if _is_baseline(card) else "card_finished"
        self.events.add(ctx.now, kind, card=card.card_id, outcome=outcome)

    # 「このカードを終える」（T41・T12）

    def _final_in_flight(self, ctx: _Context, card: CardState) -> bool:
        """最終検証が実行中か、消費した後で、その台帳の行が main に入ってメインの worktree を
        戻し終えるまでの間か（この間にカードを終えると、消費の記録が main に入らない）。"""
        if card.procs.get("final") is not None:
            return True
        if card.checks.get("final_merged") or card.checks.get("final_recovered"):
            return True
        if card.pr is not None and card.pr.get("kind") == "final":
            return True
        sending = card.sending or {}
        if (sending.get("record") or {}).get("kind") == "final":
            return True
        info = card.executions.get(str(card.version))
        if info is None:
            return False
        eid, execution = str(info.get("experiment_id")), int(info.get("execution", 0))
        if self._final_consumed_on_origin(ctx, card) and not self._final_recorded_on_origin(
            ctx, card
        ):
            return True  # 消費の後（状態 C）: 結果の記録が main に入るまで
        return has_candidate_row(
            self._main_final_ledger(), eid, execution
        ) and not self._final_recorded_on_origin(ctx, card)

    def _begin_end(self, ctx: _Context, card: CardState, identifier: str) -> bool:
        if self._final_in_flight(ctx, card):
            # 最終検証が実行中の間と、消費の後に記録が main に入るまでは選べない（消費の記録を
            # 失わない。答えは読んだものとし、issue は開いたまま）。
            return False
        if self._place(ctx, card) is None:
            # 場所の記録を読めない: 止めるプロセス・計算機の場所を決められないので、終わりを
            # 当てない（上と同じく、答えは読んだものとし、issue は開いたまま。D40 §8.7 の D2 a）。
            ctx.notes.append(
                f"{card.card_id}: 場所の記録を読めないので、答え（終える）を当てない（場所の記録を"
                "直してから、もう一度答える）"
            )
            return False
        for item in list(card.reasons):
            if item.issue is not None:
                self.ports.github.close_issue(item.issue)
            card.reasons.remove(item)
        card.ending = identifier
        card.reservations = []
        self._discard_worker(card)
        proc = card.procs.get("reproduce")
        if proc is not None and self._proc_exit(ctx, proc) is None and self._proc_alive(ctx, proc):
            # 答えの時に実行中だった再現は、この答えが止める。答えの前に自分で終わった・消えた物と
            # 分ける（`_pick_finished_repro`）。
            proc[_STOPPED_BY_ANSWER] = True
        self._terminate(card)
        # 終わりの検査と done/ への PR は、同じ 1 歩のカードの段（`_advance`）が行う（送信待ちの
        # PR を先に送り、ツールの失敗もカードの段で数える）。
        return True

    def _groups(self, card: CardState) -> list[int]:
        groups: list[int] = []
        run = card.run or {}
        if run.get("version_dir") and not self._aws(card):
            files = read_run(self._run_dir(card))
            if files.run_pid is not None:
                groups.append(files.run_pid)
        for proc in card.procs.values():
            pid = self._proc_pid(proc)
            if pid is not None:
                groups.append(pid)
        return groups

    def _stage_groups_left(self, card: CardState) -> set[int]:
        """段の比較の処理の組のうち、先頭か子が残っている物（D45 §22）。"""
        pids = [self._proc_pid(card.procs[name]) for name in _STAGE_PROCS if name in card.procs]
        return {pid for pid in pids if pid is not None and self.ports.procs.group_alive(pid)}

    def _terminate(self, card: CardState) -> None:
        """プロセスの組に `SIGTERM` の後に `SIGCONT` を送る（止まっている組も終わる。
        仮置き 35）。"""
        left = self._stage_groups_left(card)
        for group in self._groups(card):
            if self.ports.procs.alive(group) or group in left:
                self.ports.procs.signal_group(group, signal.SIGTERM)
                self.ports.procs.signal_group(group, signal.SIGCONT)
        if self._aws(card):
            # AWS のカード: 実行中の計算機を直接消す（D37 の仮置き 48、§5.8 の e10）。届かなければ
            # 終わりの処理（`_finish_end`）が次の 1 歩でやり直す。
            try:
                self._cloud_end(card)
            except ToolFailure:
                pass

    def _finish_end(self, ctx: _Context, card: CardState, *, told: bool) -> None:
        """「このカードを終える」の終わりの処理。`told` は `_poll_repro` の戻り値（進行中のカードの
        再現の終わりに、書けずに残った物が無い）。"""
        if any(self.ports.procs.alive(group) for group in self._groups(card)):
            return  # 終わったことを確かめられるまで C13 のまま
        if self._stage_groups_left(card):
            return  # 段の比較の処理の子が残っている間も待つ（枠を返さない）
        if self._aws(card) and not self._cloud_end(card):
            return  # 計算機を消し終えるまで（e10。届かなければ次の 1 歩でやり直す）
        if isinstance(card.procs.get("worker"), dict):
            # エージェントが終わるまで待つ（印を消すと次のエージェントが同時に起動しうる。
            # `_sweep_workers`）
            return
        if not told or (_finished(card) and not self._pick_finished_repro(ctx, card)):
            # 再現の終わりは、下で印を消す前に書き残す。書けなければ（終わったカードの知らせか、
            # 進行中のカードの止まりの問い）、カードを変えずに次の 1 歩でやり直す（D56 §5.7、§0.9 の
            # 仮置き 9・10）。
            return
        ending = card.ending or "HUMAN_ENDED"
        ended_before = card.outcome is not None and _finished(card)
        causes = [int(item) for item in card.checks.get("ci_failed_prs", [])]
        self._resend_failed_exec(ctx, card)
        self._drop_baseline_copy(card)  # 基準の実験の使い捨ての写し（D45 第18節の仮置き A3a-10）
        self._stage_card_ended(ctx, card)
        card.procs = {}
        if card.run is not None:
            interrupted = bool(card.run.get("launched_at")) and not card.run.get("finished")
            card.run["finished"] = True
            if interrupted:
                # 終えた run（一時停止の後の「終える」など）の台帳の行（開始の行など）も
                # 実行記録の PR でコミットする（仮置き 11。残すと他のカードも起動できない）。
                self._request_exec(ctx, card, "ledger")
        view = self._view(ctx)
        source = next(
            (place for place in ("taken", "queue") if view.read(card_path(place, card.card_id))),
            None,
        )
        # もう終わっているカードは、どの理由の止まりで終え直しても、元の終わり方の理由・時刻・版を
        # 保つ（D33 §3.9 の行 3「同じ中身の終わりの PR を作り直す」）。止まりの理由で書き換えると、
        # 棄却などの本当の理由が記録から消え、出来事の記録とも食い違う。一巡の報告まで進んだ
        # カード（`REPORTED`）は、報告の PR がまだ main に入っていなければ、報告の代わりに終わりの
        # PR を作るので、答えた止まりの理由を書く（行 2）。
        keep = (
            ended_before
            and not _is_baseline(card)
            and (card.outcome != "REPORTED" or source is None)
        )
        outcome = str(card.outcome) if keep else ending
        if card.pr is not None and card.pr.get("kind") in {"prereg", "report", "done"}:
            self._close_if_open(ctx, int(card.pr["number"]))
            card.pr = None
        fix_pr = card.checks.get("fix_pr")
        if isinstance(fix_pr, int) and ending == "CI_FAILED" and fix_pr in causes:
            # CI の落ちで止まった原因が候補の固定の記録の PR（関所 1）なら、それを閉じる
            # （D25 §4.7 の `CI_FAILED` の行「その PR を閉じる」）。ほかの理由で終えるときは
            # 閉じない（人間が閉じる。D33 §3.9 の行 7）。人間が merge した PR は変えない。
            self._close_if_open(ctx, fix_pr)
            card.checks.pop("fix_pr")
        if source is not None:
            self._open_done_pr(ctx, card, outcome, source=source, again=keep)
        # PR のコミットを作った後に「終える」の途中の印を外す（作れなければ次の 1 歩でやり直す）。
        card.ending = None
        card.outcome = outcome
        if ended_before and not _is_baseline(card):
            # 終わり（棄却を含む）は初めの 1 回だけを数える（週の要約の件数と、画面の「最近
            # 終わったカード」が二重にならない）。
            card.phase = CardPhase.C14.name
            card.reservations = []
        else:
            self._finish(ctx, card, outcome)
        if not _is_baseline(card):
            # 基準の試みはカードの保存先を持たないので done/ に移らない（発想役のきっかけに
            # しない）。
            self._after_done(ctx)

    def _open_done_pr(
        self,
        ctx: _Context,
        card: CardState,
        identifier: str,
        *,
        source: str,
        again: bool = False,
    ) -> None:
        """カードを done/ に移す定型 PR を作る。`again` は終わりの PR の作り直しで、終わり方の記録に
        元の終わりの時刻を書く（覚えていない古い状態では今の時刻）。"""
        view = self._view(ctx)
        raw = view.read(card_path(source, card.card_id))
        at = str((card.checks.get(_ENDED_AT) if again else None) or format_time(ctx.now))
        files: dict[str, bytes | None] = {
            outcome_path(card.card_id): outcome_bytes(
                card.card_id, reason=identifier, at=at, last_version=card.version
            )
        }
        if raw is not None:
            files[card_path("done", card.card_id)] = raw
            files[card_path(source, card.card_id)] = None
        experiment = card.experiment
        if not experiment and raw is not None:
            try:
                experiment = parse_card(raw).experiment_id
            except CardFormatError:
                experiment = ""
        self._queue_pr(
            ctx,
            card,
            files,
            report_pull(
                card=card.card_id,
                version=card.version,
                experiment=experiment or "unknown",
                at=format_time(ctx.now),
                files={path: body for path, body in files.items() if body is not None},
            ),
            record={"kind": "done", "version": card.version},
        )
        card.checks[_ENDED_AT] = at

    # --- 元の実験の再現（決定 107。T16） -------------------------------------------------

    def _poll_repro(self, ctx: _Context, card: CardState) -> bool:
        """進行中のカードの再現の終わりを拾う（読み方の正本は D56 §5.7 の表）。報告を読み終える
        まで「実行中」の印を消さない（研究の保存先に届かなければ、いまの決まりで待つ）。止まりの
        問いの issue を書けないときも印を残し、次の 1 歩で同じ終わりを読み直して止める（先に印を
        消すと、答えの前に再現を起動し直してしまう。PR #608 の Codex 5 巡目の指摘）。

        戻り値が `False` なら、書けなかった終わりがあり、「このカードを終える」も次の 1 歩まで待つ。
        「終える」が止めた再現は、結果が残っていなければ待たない（止めたのは人間の答えで、失う物が
        無い）。"""
        proc = card.procs.get("reproduce")
        if proc is None:
            return True
        code = self._proc_exit(ctx, proc)
        if code is None:
            if self._proc_alive(ctx, proc):
                return True
            how = self._repro_gone_text(proc)
        else:
            if self._repro_locked(ctx, card, code):
                card.procs.pop("reproduce", None)
                return True
            how = f"終了コード {code}"
        end = self._repro_end(card, proc, code, how)
        again = False
        try:
            if end.kind is not EndKind.NO_RESULT:
                self._record_repro(ctx, card, end)
            else:
                again = self._retry_or_stop(
                    ctx, card, "TOOL_FAILURE", key="reproduce_lost", detail=f"再現: {end.detail}"
                )
        except ToolFailure as exc:
            _note_unasked(ctx, card, exc)
            return end.kind is EndKind.NO_RESULT and bool(proc.get(_STOPPED_BY_ANSWER))
        card.procs.pop("reproduce", None)
        if again and "reproduce" not in card.reservations:
            # 採れる結果が無い（再起動・コマンドの失敗など）: 不一致とは数えず、1 回だけ予約に戻して
            # 新しいフォルダに実行し直す。2 回目はツールの失敗で問う（「やり直す」の後は
            # `_reconcile` が予約を戻す）。
            card.reservations.append("reproduce")
        return True

    def _repro_gone_text(self, proc: Mapping[str, Any]) -> str:
        """終了コードを書かずに終わった再現の終わり方の文（計算機の係の失敗なら、その文）。"""
        job_id = proc.get("job_id")
        record = self.jobs.load(str(job_id)) if job_id else None
        if record is not None and record.failed and _conflict_of(record) is None:
            return _cloud_failed_text(record)
        return "終了コードを書かずに消えた"

    def _repro_end(
        self, card: CardState, proc: Mapping[str, Any], code: int | None, how: str
    ) -> ReproEnd:
        """再現の終わり方（D56 §5.7）。読む報告は、その起動で使ったフォルダの物だけ（§6.2 の
        5）。"""
        job_id = proc.get("job_id")
        if job_id:
            if code == EXIT_TIMED_OUT:
                # 時間の上限で消した仕事は、報告を読まずに不一致（決定 10。D37 §5.8.1）。
                return ReproEnd(
                    EndKind.MISMATCH, f"時間の上限で消した（{how}）。報告は読んでいない"
                )
            record = self.jobs.load(str(job_id))
            if code is None and record is not None and _conflict_of(record) is not None:
                # 置き先の食い違いの止まりは今のまま。報告は読まない（行 14）。
                return ReproEnd(EndKind.NO_RESULT, how)
            return self._cloud_repro_end(record, code, how)
        base = self.paths.repro_out(card.experiment, 1)
        report, raw = base / REPRO_KEEP, None
        try:
            report = base / latest_out(self._local_out_names(base)) / REPRO_KEEP
            raw = None if code == 0 else report.read_bytes()
        except OSError:
            pass  # 報告が無い・読めない
        shown = report.relative_to(self.paths.repo).as_posix()
        return classify_end(code, parse_verdict(raw), how=how, report=shown)

    def _cloud_repro_end(self, record: JobRecord | None, code: int | None, how: str) -> ReproEnd:
        """AWS の再現の仕事の終わり方（研究の保存先の報告の判定だけを読む。届かなければ
        `StoreUnavailable`）。"""
        out = None if record is None else job_out(record.argv)
        key = None if out is None else f"{out}/{REPRO_KEEP}"
        raw = None if key is None or code == 0 else self._remote().read(key)
        shown = "不明（仕事の記録が無い）" if key is None else f"研究の保存先の {key}"
        return classify_end(code, parse_verdict(raw), how=how, report=shown)

    def _record_repro(self, ctx: _Context, card: CardState, end: ReproEnd) -> None:
        """結果のある終わり方を記録する。環境違いは計算をしていないので未記録のまま（仮置き 14）で、
        やり直しの答え 3 を出す（決定 8）。本当の不一致には出さない（決定 4・8）。問いの issue を
        書けなければ、値を変えずに `ToolFailure` を出す（不一致とだけ記録されて問いが立たない形を
        作らない）。"""
        if end.kind is EndKind.MATCH:
            card.repro = "MATCH"
        elif end.kind is EndKind.ENVIRONMENT:
            self._stop_card(
                ctx,
                card,
                "REPRO_ENV_MISMATCH",
                end.detail,
                appendix=[end.detail],
                variant=REPRO_REDO,
            )
        else:
            self._stop_card(ctx, card, "REPRO_MISMATCH", end.detail, appendix=[end.detail])
            card.repro = "MISMATCH"

    # --- 再現の起動の前（D56 §4.1・§4.2・§6.2） -------------------------------------------

    def _repro_commit(self, ctx: _Context, card: CardState) -> str | None:
        """元の計算のコミット（版 1 の結末の記録から読み、起動の前の検査に通ったもの）。
        実行できなければ止まり・知らせ・やり直しを済ませて `None`（D56 §4.1、§5.7 の行 12・13）。
        止まりの問いの issue を書けなければ予約を残し、次の 1 歩で確かめ直す。"""
        aws = self._aws(card)
        try:
            origin = read_origin(self._cloud_version_dir(card, 1).read(OUTCOME_FILE))
            problems = self._repro_problems(ctx, origin, aws=aws)
        except (StoreUnavailable, CloudUnavailable) as exc:
            if aws:
                raise  # 研究の保存先に届かない: いまの決まりで 6 時間まで待つ
            self._repro_not_ready(ctx, card, str(exc))
            return None
        except ToolFailure as exc:
            self._repro_not_ready(ctx, card, str(exc))
            return None
        if not problems:
            return origin.commit
        detail = f"起動の前の検査に落ちたので、再現を実行していない: {'；'.join(problems)}"
        if _finished(card):
            self._notice_unlaunched(ctx, card, detail)
            return None
        try:
            self._stop_card(ctx, card, "REPRO_ENV_MISMATCH", detail, appendix=[detail])
        except ToolFailure as exc:
            _note_unasked(ctx, card, exc)
            return None
        card.reservations.remove("reproduce")
        return None

    def _repro_problems(self, ctx: _Context, origin: Origin, *, aws: bool) -> list[str]:
        """起動の前の検査に落ちた点（空なら実行してよい）。"""
        git = self.ports.git
        problems: list[str] = []
        if origin.dirty:
            problems.append("元の計算の記録に、未コミットの変更があった印がある")
        if origin.commit is None or not origin.commit_ok:
            return [*problems, "元の計算の記録のコミットが 40 桁の識別子でない"]
        if not git.is_ancestor(origin.commit, ctx.origin):
            return [*problems, f"元のコミット {origin.commit} が main の履歴に無い"]
        if aws and not git.is_ancestor(REPRO_JOB_FLOOR, origin.commit):
            problems.append(
                f"元のコミット {origin.commit} が、AWS の再現の仕事が版のフォルダを書き戻さなく"
                "なった変更（PR #405）より前"
            )
        digests = git.source_digests(origin.commit)
        if digests.code != origin.code_digest:
            problems.append("元のコミットのプログラムの要約値が、記録と違う")
        if digests.lock != origin.lock_digest:
            problems.append("元のコミットの依存の一覧（uv.lock）の要約値が、記録と違う")
        return problems

    def _repro_not_ready(self, ctx: _Context, card: CardState, detail: str) -> None:
        """worktree を作れない・取り寄せの失敗・結末の記録を読めない（D56 §5.7 の行 13）: 予約を
        残して 1 回だけ次の 1 歩でやり直し、2 回目はツールの失敗で問う（問いの issue を書けなければ
        予約を残し、次の 1 歩で用意からやり直す）。終わったカードはやり直さず、予約を外して
        知らせる。"""
        if _finished(card):
            self._notice_unlaunched(ctx, card, detail)
            return
        text = f"再現の起動の用意ができない: {detail}"
        try:
            again = self._retry_or_stop(
                ctx, card, "TOOL_FAILURE", key="reproduce_lost", detail=text
            )
        except ToolFailure as exc:
            _note_unasked(ctx, card, exc)
            return
        if again:
            ctx.notes.append(f"{card.card_id}: ツールの失敗（やり直す）: {text}")
        else:
            card.reservations.remove("reproduce")

    def _notice_unlaunched(self, ctx: _Context, card: CardState, detail: str) -> None:
        """終わったカードの再現を起動しなかった: 知らせの issue に 1 行書き、予約を外す（結果は
        未記録のまま。書けなければ予約を残して次の 1 歩でやり直す）。"""
        attempt = int(card.retries.get("spawn:reproduce", 0)) + 1
        if not self._notice_repro(
            ctx, card, key=f"{card.card_id}:before-{attempt}", what=REPRO_NOTICE_NOT_LAUNCHED
        ):
            return
        card.reservations.remove("reproduce")
        ctx.notes.append(f"{card.card_id}: 終わったカードの再現を実行しなかった（{detail}）")

    def _notice_repro(self, ctx: _Context, card: CardState, *, key: str, what: str) -> bool:
        """終わったカードの再現の知らせの issue に 1 行書く（書けたら `True`）。"""
        try:
            self._notice_once(
                name="finished_repro",
                title=REPRO_NOTICE_TITLE,
                intro=REPRO_NOTICE_INTRO,
                key=key,
                line=repro_notice_line(card=card.card_id, what=what, at=format_time(ctx.now)),
            )
        except ToolFailure as exc:
            ctx.notes.append(
                f"{card.card_id}: 終わったカードの再現の失敗を知らせの issue に書けない"
                f"（次の 1 歩でやり直す）: {exc}"
            )
            return False
        return True

    def _local_out_names(self, base: Path) -> list[str]:
        """手元の再現の出力の基点の下の名前（やり直しのフォルダは中の 1 段も）。"""
        names: list[str] = []
        try:
            for child in base.iterdir():
                names.append(child.name)
                if redo_number(child.name) is not None:
                    names += [f"{child.name}/{item.name}" for item in child.iterdir()]
        except FileNotFoundError:
            pass
        return names

    def _repro_worktree_in_use(self, card: CardState) -> bool:
        """新しい形の再現（元のコミットの worktree で実行する物）が実行中か。古い形（D56 の 1 本目の
        PR の前に起動した物）は worktree が無い（D56 §7.2）。"""
        proc = card.procs.get("reproduce")
        return (
            proc is not None
            and not proc.get("job_id")
            and self.paths.repro_worktree(card.card_id).is_dir()
        )

    def _sweep_repro_worktrees(self, ctx: _Context) -> None:
        """再現が実行中でも予約済みでもない worktree と、まだ決まっていない段の無いカードの、段の
        worktree を消す（D56 §4.2 の「片づけ」、D45 §22 の 12）。消せなければ残して 1 歩の知らせの
        行を出し、次の 1 歩でまた試す。"""
        cards = ctx.cards.values()
        repro = {
            self.paths.repro_worktree(card.card_id).name
            for card in cards
            if "reproduce" in card.reservations or "reproduce" in card.procs
        }
        stages = {
            self.paths.stage_worktree(card.card_id).name
            for card in cards
            if self._stage_tree_wanted(card)
        }
        parent = self.paths.exec_worktree.parent
        for what, prefix, wanted in (
            ("再現", WORKTREE_PREFIX, repro),
            ("段", STAGE_WORKTREE_PREFIX, stages),
        ):
            try:
                found = sorted(parent.glob(f"{prefix}*"))
            except OSError as exc:
                ctx.notes.append(f"{what}の worktree の一覧を読めない（次の 1 歩）: {exc}")
                continue
            for path in found:
                if path.name in wanted:
                    continue
                try:
                    self.ports.git.repro_discard(path)
                except ToolFailure as exc:
                    ctx.notes.append(
                        f"{what}の worktree {path.name} を消せない（残した。次の 1 歩）: {exc}"
                    )

    def _repro_locked(self, ctx: _Context, card: CardState, code: int) -> bool:
        """元の版の実行中の印のロックが取れない拒否か。そうなら不一致に数えず、待って起動し直す
        （探索の run の仮置き 36 と同じ扱い）。"""
        locked = self.ports.wrapper.contract().locked_exit_code
        if locked is None or code != locked:
            return False
        card.checks["repro_retry_after"] = format_time(ctx.now + LOCKED_WAIT)
        if "reproduce" not in card.reservations:
            card.reservations.append("reproduce")
        return True

    def _mark_repro_conflicts(self, ctx: _Context) -> None:
        """印の無いまま立っている再現の仕事の食い違いの止まり（この直しの前に立った止まり。
        issue #386 の形）に印を付け、問いの issue に答え 3 を足したと書く（D37 §5.3.8 の確認 4）。

        見分けは止まりの細部の文「外の仕事 <カード>-reproduce-v1-a<n>（reproduce）」だけ。issue に
        書けたときだけ印を付ける（書けなければ印を付けず、次の 1 歩でやり直す）。印の付いた止まりは
        対象にならないので、2 歩目に重ねて書かない。

        書き足しより前に issue にあった「3」だけの書き込みは、答えとして読まない（D37 §5.3.8 (9) の
        仮置き 12 の人間の決定。書き足しの後の「3」は読む）。書き足す直前の書き込みの一覧から
        「3」だけの書き込みの識別子を記録し（`card.checks` の `REPRO_SKIP_KEY`）、`_answers` が読み
        飛ばす。「1」「2」の書き込みは記録しないので、今までどおり読む。一覧を読めなければ、
        この 1 歩では書き足さない。
        """
        for card in ctx.cards.values():
            for item in card.reasons:
                if item.reason != "VERSION_DIR_CONFLICT" or item.variant is not None:
                    continue
                job = _repro_conflict_job(card.card_id, item.detail)
                if job is None:
                    continue
                options = options_for(item.reason, version=card.version, variant=REPRO_CONFLICT)
                text = repro_take_added(job=job, options=options)
                if self._add_third_answer(ctx, card, item, variant=REPRO_CONFLICT, text=text):
                    ctx.notes.append(
                        f"{card.card_id}: 再現の仕事の食い違いの止まり（issue #{item.issue}）に"
                        "答え 3「1 回目の再現の結果を採って続ける」を足した"
                    )

    def _add_third_answer(
        self, ctx: _Context, card: CardState, item: OpenReason, *, variant: str, text: str
    ) -> bool:
        """開いている止まりの issue に答え 3 の追記 `text` を 1 回だけ書き、答えの組の印を `variant`
        に変える（できたら `True`）。追記より前の「3」だけの書き込みを記録する（`REPRO_SKIP_KEY`）。

        同じ追記が既に issue にあれば書かずに、印と記録だけを付ける（書いた後、印を保存する前に
        Voyager Research Engine が止まった・書けたのに返事が届かなかった、の後）。記録に入るのはその
        追記より前の「3」だけなので、追記を見て書かれた「3」は次の `_answers` が答えとして読む。
        追記が届いたかを知らない間の `_answers` は「3」を答えの組に無い番号として読み過ごすので、
        読み過ごした「3」が追記より後にあれば、その直前まで読み取り位置を戻す（「1」「2」は、
        届いたかを知らない間も読んで当てるので、位置を止めずに後から戻す形にした。
        戻した先でもう読んだ「1」「2」は `applied` に記録し、二重に当てない）。

        一覧を読んでから追記が届くまでの数秒に書かれた「3」は、記録に入らず、答えとして読む
        （人間の決定 2026-12-14・2026-12-24。D37 §5.3.8 (9) の仮置き 13、D56 §0.10）。既にある追記を
        後から見つけた回だけは、前からあった「3」と区別できないので読まない（D56 の仮置き 14）。"""
        if item.issue is None:
            return False
        try:
            listed = self.ports.github.comments(item.issue)
            unread = {one.identifier for one in comments_after(listed, item.seen_comment)}
        except ToolFailure as exc:
            ctx.notes.append(f"止まりの issue #{item.issue} を読めない（次の 1 歩）: {exc}")
            return False
        words = text.split()  # 改行の書き方の違いを見ない
        told = next((at for at, one in enumerate(listed) if one.body.split() == words), None)
        if told is None and not self._comment_stall(ctx, item, text):
            return False
        names = [one.identifier for one in listed]
        numbers = [parse_answer(one.body, choices=3) for one in listed]
        end = len(listed) if told is None else told
        skip: dict[str, Any] = {
            "issue": item.issue,
            "comments": [names[at] for at in range(end) if numbers[at] == 3],
        }
        read = max((at for at, name in enumerate(names) if name not in unread), default=-1)
        after = next((at for at in range(end, len(names)) if numbers[at] == 3), None)
        if after is not None and after <= read:
            item.seen_comment = names[after - 1]
            skip["applied"] = [names[at] for at in range(after, read + 1) if numbers[at] in {1, 2}]
        item.variant = variant
        card.checks[REPRO_SKIP_KEY] = skip
        return True

    def _mark_repro_redo(self, ctx: _Context) -> None:
        """環境違いで止まった再現の、答えが 2 つの古い止まりに、答え 3「元のプログラムで再現を
        やり直す」を書き足す（D56 §6.4）。当たるのは 2 種類だけ:

        1. `REPRO_ENV_MISMATCH` で、印が `REPRO_ENV`（D56 の 1 本目の実装の間に立った物）。
        2. `REPRO_MISMATCH` で、印が無く、その回の報告の判定が環境違い（環境違いを不一致と分ける
           前に立った物。理由は付け替えない）。

        書き足し方は `_mark_repro_conflicts` と同じ（`_add_third_answer`）。印の変わった止まりは
        対象にならないので、2 歩目に重ねて書かない。
        """
        for card in ctx.cards.values():
            for item in card.reasons:
                if item.issue is None or not self._redo_unoffered(ctx, card, item):
                    continue
                options = options_for(item.reason, version=card.version, variant=REPRO_REDO)
                text = repro_redo_added(options=options)
                if self._add_third_answer(ctx, card, item, variant=REPRO_REDO, text=text):
                    ctx.notes.append(
                        f"{card.card_id}: 環境違いの再現の止まり（issue #{item.issue}）に"
                        "答え 3「元のプログラムで再現をやり直す」を足した"
                    )

    def _redo_unoffered(self, ctx: _Context, card: CardState, item: OpenReason) -> bool:
        """答え 3 をまだ書き足していない、環境違いの再現の止まりか（`_mark_repro_redo` の 1・2）。
        報告が無い・読めない・届かないときは、書き足さない側に倒す（次の 1 歩でまた見る）。"""
        if item.reason == "REPRO_ENV_MISMATCH":
            return item.variant == REPRO_ENV
        if (
            item.reason != "REPRO_MISMATCH"
            or item.variant is not None
            or OLD_MISMATCH_DETAIL.fullmatch(item.detail) is None
        ):
            return False
        try:
            if not self._aws(card):
                return self._repro_end(card, {}, None, item.detail).kind is EndKind.ENVIRONMENT
            # 実行した再現の仕事のうち一番新しい物（起こさずに終えた仕事は結果を持たない）。時間の
            # 上限で消した仕事は、報告が残っていても不一致のまま（決定 10）。
            ran = [
                record
                for record in self.jobs.of_card(card.card_id)
                if record.kind == "reproduce" and record.launched_at is not None
            ]
            record = max(ran, key=lambda one: one.attempt, default=None)
            if record is None or record.timed_out:
                return False
            end = self._cloud_repro_end(record, record.exit_code, item.detail)
        except ToolFailure as exc:
            ctx.notes.append(f"{card.card_id}: 再現の報告の判定を読めない（次の 1 歩）: {exc}")
            return False
        return end.kind is EndKind.ENVIRONMENT

    def _redo_repro(self, ctx: _Context, card: CardState, item: OpenReason) -> bool:
        """答え 3「元のプログラムで再現をやり直す」（D56 §5.3 の「答え 3 で戻す値」、§6.1）。

        元の計算の記録と入力を名前で確かめ、足りなければ当てずに、理由を止まりの issue に書く
        （答え 1 つにつき 1 回）。足りていれば、止まりを外して再現の予約を戻す。理由を書けないか、
        issue を閉じられなければ、何も変えずに次の 1 歩で同じ答えを当て直す（`_AnswerUnsettled`）。
        戻した値はすぐに保存する（同じ 1 歩の残りが落ちて、閉じた issue の止まりが残らないように）。
        """
        if not any(one is item for one in card.reasons):
            return False  # 同じ 1 歩で、別の止まりへの「このカードを終える」が先に当たった
        problems = self._redo_problems(ctx, card)
        if problems:
            text = repro_redo_refused(problems)
            ctx.notes.append(f"{card.card_id}: {text}")
            if not self._told_after(item, text) and not self._comment_stall(ctx, item, text):
                raise _AnswerUnsettled("再現をやり直さない理由を issue に書けない")
            return False
        try:
            self._release_card(ctx, card, item.reason)
        except ToolFailure as exc:
            raise _AnswerUnsettled(f"再現をやり直す止まりの issue を閉じられない: {exc}") from exc
        card.repro = None  # 環境違いを不一致と分ける前の止まりは「不一致」になっている
        card.checks["repro_wanted"] = True
        if "reproduce" not in card.reservations and "reproduce" not in card.procs:
            card.reservations.append("reproduce")
        card.retries.pop("reproduce_lost", None)
        card.checks.pop("repro_retry_after", None)
        card.checks.pop(REPRO_SKIP_KEY, None)
        self.store.save_card(card)
        ctx.notes.append(f"{card.card_id}: 答え 3 で、再現のやり直しを予約した")
        return True

    def _told_after(self, item: OpenReason, text: str) -> bool:
        """いま当てている答え（`item.seen_comment`）より後に、同じ文 `text` が既に issue にあるか
        （書けたのに返事が届かず、同じ答えを当て直すとき、重ねて書かないため）。"""
        if item.issue is None:
            return False
        try:
            later = comments_after(self.ports.github.comments(item.issue), item.seen_comment)
        except ToolFailure as exc:
            raise _AnswerUnsettled(f"止まりの issue #{item.issue} を読めない: {exc}") from exc
        return any(one.body.split() == text.split() for one in later)

    def _redo_problems(self, ctx: _Context, card: CardState) -> list[str]:
        """再現をやり直す前の検査（D56 §6.1）で足りなかった点（空ならやり直してよい）。元の計算の
        記録（記録票・結末の記録・探索の記録）と入力は名前だけを見て、元のコミットは起動の前と同じ
        検査を当てる（`_repro_problems`）。確かめられないときも、足りない点に数える。"""
        problems: list[str] = []
        try:
            aws = self._aws(card)
            version_dir = self._cloud_version_dir(card, 1)
            names = {info.key for info in version_dir.list()}
            searched = any(name.startswith(f"{SEARCH_DIR}/") for name in names)
            problems += [
                f"元の計算の記録（{name}）が無い"
                for name in (MANIFEST_FILE, OUTCOME_FILE)
                if name not in names
            ]
            if not searched:
                problems.append(f"元の計算の探索の記録（{SEARCH_DIR}/）が無い")
            if OUTCOME_FILE in names:
                origin = read_origin(version_dir.read(OUTCOME_FILE))
                problems += self._repro_problems(ctx, origin, aws=aws)
            inputs = self._experiment_inputs(ctx, card, 1)
            if aws:
                runs = self._cloud_runs(card, 1) if searched else ()
                problems += self._store_inputs_missing(inputs, runs)
            else:
                missing = _local_data_missing(self.paths.snapshots, inputs)
                problems += [f"{name} が無い" for name in missing]
        except (ToolFailure, OSError) as exc:
            problems.append(f"確かめられない: {exc}")
        return problems

    def _store_inputs_missing(self, inputs: _Inputs, runs: Sequence[str]) -> list[str]:
        """研究の保存先に無い、再現の仕事の入力（計算機の係が取ってくる物。D56 §6.1）。"""
        remote = self._remote()

        def names(prefix: str) -> list[str]:
            return [info.key.removeprefix(f"{prefix}/") for info in remote.list(prefix)]

        problems = [
            f"研究の置き場に snapshot {name}（研究期間の区分を含む）が無い"
            for name in inputs.snapshots
            if snapshot_missing(names(f"data/snapshots/{name}"))
        ]
        problems += [
            f"研究の置き場にスワップの値の版 {name} が無い"
            for name in inputs.swaps
            if swap_table_missing(names(f"data/swap_tables/{name}"))
        ]
        problems += self._store_spread_missing(inputs)
        gone = [run for run in runs if remote.info(f"runs/{run}/{RUN_MANIFEST}") is None]
        if gone:
            shown = f"{len(gone)} 件。{gone[0]} など"
            problems.append(f"研究の置き場に元の計算の詳細が無い（{shown}）")
        return problems

    def _store_spread_missing(self, inputs: _Inputs) -> list[str]:
        """研究の保存先に無い幅の表の版（名前だけを見る。D37 §6.5.3）。"""
        remote = self._remote()
        return [
            f"研究の置き場に幅の表の版 {name} が無い"
            for name in inputs.spreads
            if spread_table_missing(
                info.key.removeprefix(f"{SPREAD_TABLES_PREFIX}{name}/")
                for info in remote.list(f"{SPREAD_TABLES_PREFIX}{name}")
            )
        ]

    def _require_cloud_spread_tables(self, ctx: _Context, card: CardState, version: int) -> None:
        """AWS の仕事を作る前の、幅の表の検査（D37 §6.5.1・§6.5.3）。

        origin/main の版の記録が渡してよい版（研究期間だけ・承認済み）の物で、研究の保存先に
        2 つのファイルがあること。外れたら `ToolFailure`（仕事の記録も書式も作らず、計算機を
        起こさない。そのカードのツールの失敗で、run の失敗の連続に数えない）。
        """
        inputs = self._experiment_inputs(ctx, card, version)
        for name in inputs.spreads:
            path = f"{SPREAD_TABLES_PREFIX}{name}/{SPREAD_MANIFEST_FILE}"
            manifest = self._view(ctx).read(path)
            if manifest is None:
                raise ToolFailure(f"幅の表の版 {name} の記録が origin/main に無い")
            try:
                transferable_table_sha256(name, manifest)
            except SpreadTransferRefused as exc:
                raise ToolFailure(str(exc)) from exc
        missing = self._store_spread_missing(inputs)
        if missing:
            raise ToolFailure(f"計算機を起こさない（{'、'.join(missing)}）")

    def _take_first_repro(self, ctx: _Context, card: CardState, item: OpenReason) -> bool:
        """答え 3「1 回目の再現の結果を採って続ける」（D37 §5.3.8 の決定 2・4、確認 5・6）。

        止まりの細部の文の仕事の識別子で 1 回目の再現の仕事の記録を読み、検査に合うときだけ
        結果を採る。合わなければ当てず（止まりは残す）、理由を 1 歩の知らせと止まりの issue に書く
        （この答え 1 つにつき 1 回）。食い違った物の名前は読まない（決定 4。人間が確かめる）。

        採るとき: 止まりを外し、待っている 2 回目の再現の仕事を計算機を起こさずに終え（e10）、
        再現の印・予約・`repro_wanted` を消す。結果はふつうの再現と同じ読み方（D56 §5.7。決定 12）:
        0 は一致、環境違いは `REPRO_ENV_MISMATCH`、ほかの判定と判定を読めない 6 は
        `REPRO_MISMATCH`。
        ほかの終了の値で報告に判定が無ければ、採れる結果が無いので当てない。`reproduce_lost` は
        戻さない。
        """
        job = _repro_conflict_job(card.card_id, item.detail)
        record = self.jobs.load(job) if job is not None else None
        problems = _first_repro_problems(
            record, card.card_id, self.ports.wrapper.contract().locked_exit_code
        )
        others = [
            other
            for other in self.jobs.of_card(card.card_id)
            if other.kind == "reproduce" and other.job_id != job and other.state != JobState.J5.name
        ]
        if any(
            other.state in {JobState.J1.name, JobState.J2.name}
            or (other.state == JobState.J0.name and other.note == _LAUNCHING)
            for other in others
        ):
            # 止まりのある間は計算機を起こさない（`_cloud_fire`）ので起きない見込みの組。計算機を
            # 消すことになるので当てない（D37 §5.3.8 (9) の仮置き 7 の人間の決定）。
            problems.append("2 回目の再現の仕事の計算機が起こされている（起こさずに終えられない）")
        end: ReproEnd | None = None
        if record is not None and not problems:
            try:
                end = self._cloud_repro_end(
                    record, record.exit_code, f"終了コード {record.exit_code}"
                )
            except ToolFailure as exc:
                problems.append(f"研究の保存先の報告を読めない: {exc}")
            else:
                if end.kind is EndKind.NO_RESULT:
                    problems.append(f"コマンドの失敗で、採れる結果が無い（{end.detail}）")
        if record is None or end is None or problems:
            text = repro_take_refused(job=job or item.detail, problems=problems)
            ctx.notes.append(f"{card.card_id}: {text}")
            self._comment_stall(ctx, item, text)
            return False
        # 止まりの issue を先に閉じる（閉じられなければ何も変えない。`_release_card`）。
        self._release_card(ctx, card, item.reason)
        for other in others:
            other.note = "1 回目の再現の結果を採ったので起こさずに終えた"
            self._apply_job(ctx, other, JobEvent.E10)
        card.procs.pop("reproduce", None)
        card.reservations[:] = [name for name in card.reservations if name != "reproduce"]
        card.checks.pop("repro_wanted", None)
        card.checks.pop("repro_retry_after", None)
        card.checks.pop(REPRO_SKIP_KEY, None)
        ctx.notes.append(
            f"{card.card_id}: 1 回目の再現の仕事 {record.job_id} の結果を採った"
            f"（終了コード {record.exit_code}。2 回目の仕事 {len(others)} 件は起こさずに終えた）"
        )
        self._record_repro(ctx, card, end)
        return True

    def _poll_finished_repro(self, ctx: _Context) -> None:
        """終わったカード（`_finished`）の再現の終わりを拾う（D40 §8.7 の PR4-27、人間の決定
        E1 a）。

        終わったカードの再現は、終わりの PR が開いているか別の理由で止まっていて、1 歩のカードの段
        （`_advance`）を通るときも、`_poll_repro` ではなくここで読む（D56 §5.7 の「終わった・Mac」の
        列。止まっているカードの理由・問い・段・戻り先は変えない）。見るのは
        Mac で実行した再現（外の仕事の識別子の無い処理）だけ。AWS のカードの外の仕事の終わりは
        拾わない（§5.7 の表の下の文。`_cloud_poll_procs` も拾わずに残す）。

        - 終了コード 0（一致）: 印を消し、結果を「一致」と記録する（進行中のカードと同じ）。
        - 元の版のロックの拒否: 印を消して予約に戻し、待って起動し直す（進行中のカードと同じ）。
        - 失敗（D40 §0.5.12 の人間の決定「問い 2 は 1」「仮置き 1 は a」「仮置き 2 は a」と、
          D56 §5.7 の表・決定 11）: 結果が一致しなければ「不一致」と記録し、環境違い・コマンドの
          失敗・終了コードを書かずに消えたときは記録しない（未記録のまま）。どれも、答えを
          求めない知らせの issue に理由を 1 行書き（`_notice_once`）、1 歩の知らせの行も出し、
          印を消す。止めて問わず、やり直さない。issue に書けなければ、カードを変えずに次の 1 歩で
          やり直す（印は残る）。

        「このカードを終える」と重なったときも同じ読み方で、印を消す前に拾う（`_finish_end`）。
        実行中に「終える」が止めた再現は、終わりとして拾わない（D56 §5.3）。

        カードの段・判定（`outcome`）・台帳・問いは変えない。印が消えると、正本を S3 に切り替える
        待ちが外れる。
        """
        for card in self._ordered(ctx):
            # 「このカードを終える」の途中のカードは、カードの段の `_finish_end` が拾う（同じ 1 歩で
            # 二重に読まない）。
            if _finished(card) and card.ending is None:
                self._pick_finished_repro(ctx, card)

    def _pick_finished_repro(self, ctx: _Context, card: CardState) -> bool:
        """終わったカード 1 枚の、Mac の再現の終わりを拾う（読み方は `_poll_finished_repro`）。
        終わりがあるのに読めない・知らせを書けないときだけ `False`（カードを変えていないので、次の
        1 歩でやり直す）。拾う物が無い（まだ実行中・AWS・「終える」が止めた）ときは、印を
        変えずに `True`。"""
        proc = card.procs.get("reproduce")
        if proc is None or proc.get("job_id"):
            return True
        code = self._proc_exit(ctx, proc)
        if code is None:
            if self._proc_alive(ctx, proc) or proc.get(_STOPPED_BY_ANSWER):
                return True
            failure = "終了コードを書かずに消えた"
            kind, what = None, REPRO_NOTICE_VANISHED  # 報告は読まない（D56 §5.7 の行 9・10）
        else:
            try:
                if self._repro_locked(ctx, card, code):
                    card.procs.pop("reproduce", None)
                    return True
            except ToolFailure as exc:
                ctx.notes.append(f"{card.card_id}: 終わったカードの再現の終わりを読めない: {exc}")
                return False
            failure = f"終了コード {code}"
            kind = self._repro_end(card, proc, code, failure).kind
            if kind is EndKind.MATCH:
                card.procs.pop("reproduce", None)
                card.repro = "MATCH"
                ctx.notes.append(f"{card.card_id}: 終わったカードの再現の終わりを拾った（一致）")
                return True
            what = _FINISHED_REPRO_WORDS[kind]
        if not self._notice_repro(
            ctx, card, key=f"{card.card_id}:{proc.get('attempt')}", what=what
        ):
            return False
        card.procs.pop("reproduce", None)
        if kind is EndKind.MISMATCH:
            card.repro = "MISMATCH"
            recorded = "「不一致」と記録した"
        else:
            recorded = "記録しなかった（未記録のまま）"
        ctx.notes.append(
            f"{card.card_id}: 終わったカードの再現が失敗で終わった（{failure}・{what}）。"
            f"{recorded}（カードの段は動かさず、問わない。知らせの issue に 1 行書いた）"
        )
        return True

    # --- 切り離した処理 -------------------------------------------------------------------

    def _spawn(
        self,
        ctx: _Context,
        card: CardState,
        name: str,
        command: Sequence[str],
        *,
        slots: int,
        cwd: Path,
        marks: Mapping[str, Any] | None = None,
        ledger_checked: bool = False,
        ledger_root: str | None = None,
    ) -> None:
        """`marks` は起動の印に一緒に書く照合の材料（起動の前に保存する）。`ledger_checked` は、
        台帳の版の機械の検査に通ったこと、`ledger_root` は、コマンドに付いていなければならない台帳の
        場所（どちらも段の起動だけ。D45 §22、D71 §7.6）。起動した worktree のコミットも
        印に残す（段の起動の前に、実行中の計算のプログラムが台帳の段の行を読めるかを確かめるため）。

        起動の前に、コマンドが許可の一覧（`commands`）にあるかを確かめる。無ければ起動せず、
        当たったカードを添えて全体の停止（`COST_RISK`。D25 §4.6）。予約は呼び出し側が外して
        いても、止まりが外れた後の照らし合わせ（`_reconcile`）で戻る。
        """
        unlisted = unlisted_command(
            command, self.ports.odyssey, ledger_checked=ledger_checked, ledger_root=ledger_root
        )
        if unlisted is not None:
            self._stop_global(ctx, "COST_RISK", f"{name}: {unlisted}", card=card.card_id)
            return
        attempt = int(card.retries.get(f"spawn:{name}", 0)) + 1
        card.retries[f"spawn:{name}"] = attempt
        state_dir = self.paths.proc_dir(card.card_id, name, attempt)
        if state_dir.exists():
            shutil.rmtree(state_dir)
        state_dir.mkdir(parents=True)
        # 起動の前に「起動した」の印を書く（D25 §2.4 の照合の (0)）。
        proc: dict[str, Any] = {
            "attempt": attempt,
            "started_at": format_time(ctx.now),
            "slots": slots,
            "state_dir": str(state_dir),
            "pid": None,
            "commit": self._commit_at(cwd),
            **dict(marks or {}),
        }
        card.procs[name] = proc
        self.store.save_card(card)
        proc["pid"] = self.ports.procs.spawn(command, cwd=cwd, state_dir=state_dir)

    def _commit_at(self, cwd: Path) -> str | None:
        """処理を実行する worktree のコミット（実行用とメインのほか・読めないときは `None`。呼び出し
        側が `marks` で渡す）。"""
        try:
            if cwd == self.paths.exec_worktree:
                return self.ports.git.exec_head()
            if cwd == self.paths.repo:
                return self.ports.git.main_checkout().head
        except ToolFailure:
            pass
        return None

    def _proc_exit(self, ctx: _Context, proc: Mapping[str, Any]) -> int | None:
        path = Path(proc["state_dir"]) / "exit_code.txt"
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def _proc_pid(self, proc: dict[str, Any]) -> int | None:
        """処理の PID。状態に無ければ（起動の後、保存の前に Voyager Research Engine が止まった）、
        包みが最初に書く `pid.txt` から補う（D25 §2.4 の起動し直したときの照合）。"""
        pid = proc.get("pid")
        if isinstance(pid, int):
            return pid
        state_dir = proc.get("state_dir")
        if not state_dir:
            return None
        try:
            found = int((Path(str(state_dir)) / "pid.txt").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        proc["pid"] = found
        return found

    def _proc_alive(self, ctx: _Context, proc: dict[str, Any]) -> bool:
        if proc.get("job_id"):
            # 外の仕事（D37 §5.8）: 計算機を起こす前〜実行中の間は生きている。
            record = self.jobs.load(str(proc["job_id"]))
            return record is not None and record.active
        pid = self._proc_pid(proc)
        if pid is not None:
            return self.ports.procs.alive(pid)
        # 包みがまだ PID を書いていない（起動の直後）: 猶予の間だけ生きているとみなす（仮置き 5）。
        return ctx.now - parse_time(str(proc["started_at"])) < LAUNCH_GRACE

    # --- 定型 PR -------------------------------------------------------------------------

    def _prepare_pr(
        self,
        ctx: _Context,
        files: Mapping[str, bytes | None],
        text: PullText,
        *,
        record: Mapping[str, Any],
    ) -> dict[str, Any]:
        """PR のコミットを作り（worktree に触れない）、送るための記録を返す。
        送るのは `_deliver`。"""
        commit = self.ports.git.commit_files(base=ctx.origin, files=files, message=text.title)
        return {
            "commit": commit,
            "branch": text.branch,
            "title": text.title,
            "body": text.body,
            "record": dict(record),
        }

    def _deliver(self, sending: Mapping[str, Any]) -> int:
        """記録したコミットを push して PR を作る（同じブランチの開いた PR があればそれを使う）。
        何度呼んでも同じ結果になる（push は同じコミット）。

        自動 merge は指定しない（D33 の決定 1）。定型 PR（ブランチ `runner/`）は、必須の検査がいまの
        head で merge できると読めた歩で Voyager Research Engine が頼む（`_request_merge`）。
        前の版の状態に残る `auto` の印は読まない。"""
        self.ports.git.push_branch(str(sending["commit"]), str(sending["branch"]))
        return self.ports.github.create_pr(
            branch=str(sending["branch"]), title=str(sending["title"]), body=str(sending["body"])
        )

    def _queue_pr(
        self,
        ctx: _Context,
        card: CardState,
        files: Mapping[str, bytes | None],
        text: PullText,
        *,
        record: Mapping[str, Any],
    ) -> None:
        """カードの PR のコミットを作り、送信待ちとして状態に置く（送るのは同じ段の後の `_flush`）。

        段の状態の変化（次の段への移り）は呼び手が続けて行い、送信が失敗しても状態に残る
        （次の 1 歩が同じコミットを送り直す。作り直さない）。
        """
        if card.sending is not None:
            raise ToolFailure(f"{card.card_id}: 前の PR の送信が終わっていない")
        card.sending = self._prepare_pr(ctx, files, text, record=record)

    def _flush(self, ctx: _Context, card: CardState) -> None:
        """送信待ちの PR を送る。送る前に状態を保存する（push の後に止まっても同じコミットを
        送る）。"""
        sending = card.sending
        if sending is None:
            return
        self.store.save_card(card)
        number = self._deliver(sending)
        record = dict(sending.get("record") or {})
        target = record.pop("target", "pr")
        if target == "fix":
            card.checks["fix_pr"] = number
        else:
            card.pr = {**record, "number": number}
        card.sending = None
        card.retries.pop("TOOL_FAILURE", None)

    # --- 実行記録の定型 PR（ブランチ runner/exec。D25 §6.1） -------------------------------------

    def _request_exec(
        self, ctx: _Context, card: CardState, purpose: str, *, version: int | None = None
    ) -> None:
        """実行記録の要求を足す。正本はカードの `exec_requests`（段の移りと同じカードの保存で
        残る。全体の状態の保存の前に止まっても失われない。Codex 4 巡目の指摘 2）。"""
        wanted = {"version": card.version if version is None else version, "purpose": purpose}
        if wanted not in card.exec_requests:
            card.exec_requests.append(wanted)
        entry = {"card": card.card_id, **wanted}
        if entry not in ctx.state.exec_queue:
            ctx.state.exec_queue.append(entry)
        card.checks.pop("ledger_committed", None)

    def _drop_request(self, card: CardState, request: Mapping[str, Any]) -> None:
        wanted = {"version": int(request["version"]), "purpose": str(request["purpose"])}
        if wanted in card.exec_requests:
            card.exec_requests.remove(wanted)

    @staticmethod
    def _request_of(holder: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if holder is None:
            return None
        return {
            "card": str(holder["card"]),
            "version": int(holder["version"]),
            "purpose": str(holder["purpose"]),
        }

    def _sync_exec_queue(self, ctx: _Context) -> None:
        """全体の待ちをカードの要求に合わせる（D25 §2.4 の起動し直したときの照合）: カードに無い
        要求は外し、待ちに無いカードの要求は取り出した順に足す。送信中・PR 待ちの要求は除く。"""
        state = ctx.state
        inflight = [
            item
            for item in (self._request_of(state.exec_pr), self._request_of(state.exec_sending))
            if item is not None
        ]
        wanted: list[dict[str, Any]] = []
        for card_id in [*state.cards, *self._baseline_ids(ctx)]:
            card = ctx.cards.get(card_id)
            if card is None:
                continue
            for item in card.exec_requests:
                entry = {
                    "card": card_id,
                    "version": int(item["version"]),
                    "purpose": str(item["purpose"]),
                }
                if entry not in inflight and entry not in wanted:
                    wanted.append(entry)
        queue = [entry for entry in state.exec_queue if entry in wanted]
        queue += [entry for entry in wanted if entry not in queue]
        state.exec_queue = queue

    def _resend_failed_exec(self, ctx: _Context, card: CardState) -> None:
        """カードを終えるとき、そのカードの実行記録の PR が止まる原因（CI に 2 回落ちた・merge
        されずに閉じられた）なら、開いていれば閉じ、台帳の行は同じコミットのまま新しい PR で
        送り直す（台帳の行は消さない。消すと実行用の worktree の先頭が main に入らず、後の起動も
        実行記録もすべて止まる。Codex 4 巡目の指摘 1）。"""
        state = ctx.state
        pull = state.exec_pr
        if pull is None or str(pull.get("card")) != card.card_id:
            return
        number = int(pull["number"])
        if number not in [int(item) for item in card.checks.get("ci_failed_prs", [])]:
            return
        status = self._pr_status(ctx, number)
        if status.state is PrState.MERGED:
            return
        if status.state is PrState.OPEN:
            self._close_pr(ctx, number)
        request = self._request_of(pull) or {}
        state.exec_sending = {
            **request,
            "paths": list(pull.get("paths") or []),
            "parent": None,
            "commit": str(pull.get("commit") or self.ports.git.exec_head()),
        }
        state.exec_pr = None
        card.checks.pop("ci_failed_prs", None)
        # 送り直しの印を先に残す（カードの保存の後に止まっても、閉じた PR を待ち続けない）。
        self.store.save_global(state)

    def _cause_merged(self, ctx: _Context, card: CardState, number: int) -> None:
        """止まる原因の PR（`ci_failed_prs`）の中身が別の道で main に入った: その番号を merge と
        同じに扱って並びから外し、並びが空なら `CI_FAILED` を外す（`_auto_checks` の自動の外しと
        同じ。その PR 自体は merge されないので、外さないと止まり続ける。Codex 3 巡目）。"""
        causes = [int(item) for item in card.checks.get("ci_failed_prs", [])]
        if number not in causes:
            return
        causes.remove(number)
        if causes:
            card.checks["ci_failed_prs"] = causes
            return
        card.checks.pop("ci_failed_prs", None)
        self._release_card(ctx, card, "CI_FAILED")

    def _exec_file(self, path: str) -> bytes | None:
        target = self.paths.exec_worktree / path
        return target.read_bytes() if target.is_file() else None

    def _ledger_quiet(self) -> bool:
        """台帳のロックが無く、台帳が改行で終わっている（追記の途中でない）。"""
        root = self.paths.exec_worktree
        if any((root / lock).exists() for lock in LEDGER_LOCKS):
            return False
        for path in (TRIAL_LEDGER, REVIEW_LEDGER):
            data = self._exec_file(path)
            if data and not data.endswith(b"\n"):
                return False
        return True

    def _writer_alive(self, ctx: _Context) -> bool:
        """台帳に書きうる処理（探索の run・切り離した処理）が 1 つでも生きているか。"""
        for card in ctx.cards.values():
            run = card.run or {}
            if run.get("version_dir") and run.get("launched_at") and not run.get("finished"):
                if self._place(ctx, card) is None:
                    # 場所の記録を読めない: どの保存先の run の印を読むか決められないので、書きうる
                    # 処理が生きていると数える（使っている側。D40 §8.7 の D2 a）。
                    return True
                files = read_run(self._run_dir(card))
                pids = [pid for pid in (files.run_pid, files.launcher_pid) if pid is not None]
                if any(self.ports.procs.alive(pid) for pid in pids):
                    return True
            procs = [proc for proc in card.procs.values() if "state_dir" in proc]
            if any(self._proc_alive(ctx, proc) for proc in procs):
                return True
        return False

    def _watch_ledger_lock(self, ctx: _Context) -> None:
        """台帳のロックが、書いているはずの処理が居ないのに単位 1 つ分（15 分）より長く残る:
        全体の停止 `LEDGER_CHECK_FAILED` で問う（台帳のロックは自動で外さない。D09 §10.12.1。
        待つだけでは実行記録も起動も黙って止まり続ける）。ロックが消えれば自動の検査で外れる。"""
        state = ctx.state
        locked = [lock for lock in LEDGER_LOCKS if (self.paths.exec_worktree / lock).exists()]
        if not locked or self._writer_alive(ctx):
            state.ledger_lock_since = None
            return
        since = state.ledger_lock_since or format_time(ctx.now)
        state.ledger_lock_since = since
        if ctx.now - parse_time(since) >= LOCKED_WAIT:
            self._stop_global(
                ctx, "LEDGER_CHECK_FAILED", f"台帳のロックが残っている（{'、'.join(locked)}）"
            )

    def _exec_flow(self, ctx: _Context) -> None:
        state = ctx.state
        self._sync_exec_queue(ctx)
        if state.exec_pr is not None:
            number = int(state.exec_pr["number"])
            status = self._pr_status(ctx, number)
            card = ctx.cards.get(str(state.exec_pr["card"]))
            commit = state.exec_pr.get("commit")
            if (
                status.state is not PrState.MERGED
                and commit
                and self.ports.git.is_ancestor(str(commit), ctx.origin)
            ):
                # 中身（同じコミット）が別の道で main に入った（送り直しの後に、閉じた古い PR が
                # 開き直されて merge されたなど）: この PR が開いていても閉じていても merge と同じ
                # に扱い、待ち続けない。閉じるのは開いているときだけ。古い PR にもこの PR にも
                # merge を頼まない（台帳の行は 1 回だけ入る。D33 §3.10 の 1。Codex 3 巡目）。
                if status.state is PrState.OPEN:
                    self._close_pr(ctx, number)
                ctx.notes.append(f"実行記録の PR #{number} の中身は main に入っていた")
                if card is not None:
                    self._cause_merged(ctx, card, number)
                status = PullStatus(PrState.MERGED, status.checks, ctx.origin)
            else:
                status = self._request_merge(ctx, number, status)
                # 実行記録の PR が入らないと全体が進まない: 止まりは全体（D33 の決定 4）。
                self._watch_merge(ctx, state.exec_pr, number, status, kind="exec", card=None)
            if status.state is PrState.MERGED:
                done = state.exec_pr
                state.exec_pr = None
                self._clear_failure(ctx, FAIL_LEDGER)
                if card is not None:
                    self._exec_merged(ctx, card, done)
                    self._advance(ctx, card)
            elif card is None:
                raise ToolFailure(f"実行記録の PR #{number} のカードの状態が無い")
            elif status.state is PrState.CLOSED:
                # merge されずに閉じられた（人間か外の操作）: 止まって問う。開き直されて merge
                # されれば自動で外れ、「このカードを終える」なら同じコミットを新しい PR で送り
                # 直す（`_resend_failed_exec`。Codex 4 巡目の指摘 1）。
                self._ci_failed(ctx, card, number, closed=True, detail="実行記録の PR が閉じられた")
            elif status.checks is Checks.FAIL:
                # 段の外なので、再実行のツールの失敗は 2 歩で諦める（`_rerun_once`）。
                self._ci_failed(ctx, card, number, give_up=True)
            return
        try:
            self._send_waiting_exec(ctx)
        except ToolFailure:
            if state.exec_sending is not None or state.exec_queue:
                # 送る物があるのに送れない: 待ち続けたまま、2 時間続いたら知らせる（決定 D46-U4）。
                since = state.waiting_since.setdefault(_EXEC_SEND, format_time(ctx.now))
                self._notice_long_wait(
                    ctx,
                    since=since,
                    name=_EXEC_SEND,
                    title=EXEC_SEND_NOTICE_TITLE,
                    intro=EXEC_SEND_NOTICE_INTRO,
                    key=since,
                )
            raise
        state.waiting_since.pop(_EXEC_SEND, None)

    def _send_waiting_exec(self, ctx: _Context) -> None:
        """待っている実行記録をコミットして送る（途中で止まった物は続きから）。"""
        state = ctx.state
        if state.exec_sending is not None and state.exec_sending.get("commit") is None:
            # コミットの直前に印を書いた後に止まった: コミットが出来ていれば（先頭が印の前の先頭の
            # 子で、origin に無い）それを送る。出来ていなければ印を外し、要求から作り直す。
            sending = state.exec_sending
            git = self.ports.git
            head = git.exec_head()
            parent = str(sending.get("parent") or "")
            if (
                parent
                and head != parent
                and git.is_ancestor(parent, head)
                and not git.is_ancestor(head, ctx.origin)
            ):
                sending["commit"] = head
            else:
                state.exec_sending = None
        if state.exec_sending is not None:
            # 前の 1 歩がコミットした後に push か PR の作成で止まった: コミットし直さずに続ける。
            sending = state.exec_sending
            card = ctx.cards.get(str(sending["card"]))
            if card is None:
                raise ToolFailure(f"未送信の実行記録のカード {sending['card']} の状態が無い")
            request = {key: sending[key] for key in ("card", "version", "purpose")}
            self._send_exec(ctx, card)
            if request in state.exec_queue:
                state.exec_queue.remove(request)
            return
        if self._ledger_rewritten(ctx):
            return
        self._request_separate_rows(ctx)
        while state.exec_queue:
            request = state.exec_queue[0]
            card = ctx.cards.get(str(request["card"]))
            if card is None:
                state.exec_queue.pop(0)
                continue
            if not self._ledger_quiet():
                return
            opened = self._commit_exec(ctx, card, request)
            if opened is None:
                return
            state.exec_queue.pop(0)
            if opened:
                return
            # 足す行もファイルも無かった（入口の拒否で審査台帳の行が無いなど）:
            # 直ちに入ったものとする。
            self._exec_merged(ctx, card, request)
            self._advance(ctx, card)
        self._retry_left_ledger(ctx)

    def _ledger_rewritten(self, ctx: _Context) -> bool:
        """手元の試行台帳が、git にある台帳の続きでない（もう git にある部分が書き換わった）なら、
        見つけた歩で全体を `LEDGER_CHECK_FAILED` で止めて問う（決定 D46-U6。S3 の台帳との食い違いと
        同じ理由。D37 の仮置き 21）。

        コミットの前のすべての道（事前スクリーニングの行・run の記録・止めている間の送り直し
        `_retry_left_ledger`）の手前で確かめるので、書き換わった台帳はどの道でも送られない。正しい
        中身に戻すのは人間で、戻れば送り直しと自動の検査（`_auto_checks`）で止まりが外れる。残った
        行を送るカードとして、いちばん新しいカードの名前を理由に残す。"""
        git = self.ports.git
        if any((self.paths.exec_worktree / lock).exists() for lock in LEDGER_LOCKS):
            return False  # 書き手が書いている（残ったロックは `_watch_ledger_lock` が見る）
        # 末尾が改行かは条件にしない: git にある部分が行の途中で切れた台帳も、続きでない。
        if TRIAL_LEDGER not in git.exec_dirty_paths():
            return False
        local = self._exec_file(TRIAL_LEDGER) or b""
        committed = git.snapshot(git.exec_head()).read(TRIAL_LEDGER) or b""
        if local.startswith(committed):
            return False
        cards = self._ordered(ctx)
        self._stop_global(
            ctx,
            "LEDGER_CHECK_FAILED",
            "手元の試行台帳の、もう git にある部分が書き換わっている",
            card=cards[-1].card_id if cards else None,
            appendix=(
                "手元の試行台帳（実行用の worktree .claude/worktrees/runner-exec の "
                f"{TRIAL_LEDGER}）の、もう git にある部分が書き換わっている。台帳は送っていない。"
                "正しい中身に戻すと、自動で外れる。",
            ),
        )
        return True

    def _request_separate_rows(self, ctx: _Context) -> None:
        """事前スクリーニングの行か段の行がまだ git に無く、実行中の重い処理が無いとき、すぐ「台帳の
        行だけ」の実行記録を頼む（決定 D46-R4。D46 第6.3節。段の行は D45 §21）。

        実行中の処理があるときは、いまの道（起動の前の検査 `_exec_ready` と S3 の台帳の写し
        `_ledger_mirror`）が頼む。何も実行中でないと誰も頼まず、未送信の行のために次の起動が待ち
        続けるので、ここで頼む。どちらの行も無いときは何もしない（ほかの行の送り方は変えない）。

        頼む相手のカードは、行の実験のカード（取り出した順でいちばん新しいもの）。状態に無ければ
        （後から当てた分で、Voyager Research Engine がそのカードを知らないとき）いちばん新しい
        カード。
        """
        state, git = ctx.state, self.ports.git
        if (
            state.exec_queue
            or state.find_reason("LEDGER_CHECK_FAILED") is not None
            or self._heavy_cards(ctx)
            or not self._ledger_quiet()
            or TRIAL_LEDGER not in git.exec_dirty_paths()
        ):
            return
        local = self._exec_file(TRIAL_LEDGER) or b""
        committed = git.snapshot(git.exec_head()).read(TRIAL_LEDGER) or b""
        added = local[len(committed) :]
        names = (*screening_experiments(added), *stage_experiments(added))
        if not names:
            return
        cards = self._ordered(ctx)
        card = next((item for item in reversed(cards) if item.experiment in names), None)
        if card is None and cards:
            card = cards[-1]
        if card is None:
            ctx.notes.append(
                "事前スクリーニングか段の台帳の行を送れない（Voyager Research Engine の知っている"
                "カードが無い）"
            )
            return
        self._request_exec(ctx, card, "ledger")

    def _heavy_cards(self, ctx: _Context) -> list[CardState]:
        """重い処理が実行中のカード（run の実行中・一時停止と、枠を使う処理を持つカード）。"""
        return [
            card
            for card in ctx.cards.values()
            if _phase(card) in {CardPhase.C4, CardPhase.C5}
            or any(int(proc.get("slots", 0) or 0) for proc in card.procs.values())
        ]

    def _retry_left_ledger(self, ctx: _Context) -> None:
        """全体の `LEDGER_CHECK_FAILED` だけが残った（カードを終えた。D25 §4.7 の表の 3）: 毎回
        の 1 歩で台帳の検査をやり直し、通れば残った台帳の行を実行記録の PR で送る（行は
        消さない）。"""
        state = ctx.state
        item = state.find_reason("LEDGER_CHECK_FAILED")
        if (
            item is None
            or state.exec_queue
            or state.exec_pr is not None
            or state.exec_sending is not None
            or any(card.find_reason("LEDGER_CHECK_FAILED") for card in ctx.cards.values())
            or not self._ledger_quiet()
        ):
            return
        card = ctx.cards.get(str(item.card)) if item.card is not None else None
        dirty = [path for path in self.ports.git.exec_dirty_paths() if path in _LEDGER_FILES]
        if card is None or not dirty:
            return
        try:
            out = self._ledger_out()
        except BindingConflict:
            return  # 束縛の記録が手元と S3 で違う: 全体の停止のまま、次の 1 歩で確かめ直す
        if self.ports.evaluation.ledger_check(self.paths.exec_worktree, out) != 0:
            return  # まだ通らない: 全体の停止のまま、次の 1 歩で確かめ直す
        self._request_exec(ctx, card, "ledger")
        request = ctx.state.exec_queue[0]
        if self._commit_exec(ctx, card, request):
            state.exec_queue.remove(request)

    def _commit_exec(
        self, ctx: _Context, card: CardState, request: Mapping[str, Any]
    ) -> bool | None:
        """台帳の検査 → コミット → 実行記録の定型 PR。PR を作れば `True`、何も無ければ `False`、
        待つなら `None`（D25 §6.1 の 2・3）。"""
        git = self.ports.git
        root = self.paths.exec_worktree
        try:
            out = self._ledger_out()
        except BindingConflict as exc:
            # 台帳の検査に渡す束縛の記録の木で、同じ名前の物の中身が手元と S3 で違う: どちらも
            # 使わずに止めて問う（人間の決定 2026-12-07。D37 §5.3.6 の 8）。答え「検査から
            # やり直す」で同じ要求を出し直す。
            self._exec_failed(ctx, card, request, str(exc))
            return None
        code = self.ports.evaluation.ledger_check(root, out)
        if code != 0:
            self._count_failure(ctx, FAIL_LEDGER)
            self._exec_failed(ctx, card, request, f"台帳の検査の終了コード {code}")
            return None
        version = int(request["version"])
        paths = [path for path in git.exec_dirty_paths() if path in _LEDGER_FILES]
        if request["purpose"] == "run":
            self._fill_execution(card, version)
            record = self._run_record(card, version)
            if record is None:
                # 要求を待ちに残すと、後ろの要求（他のカードの実行記録）がすべて止まる: 外して
                # 問う（答え「検査からやり直す」が同じ要求を出し直す）。
                self._exec_failed(ctx, card, request, "実行記録を作れない")
                return None
            # 基準の試みの実行記録は基準の記録の保存先に置く（通知 A2-N2）。
            record_path = (
                baseline_prereg.run_record_path(card.card_id)
                if _is_baseline(card)
                else run_record_path(card.card_id, version)
            )
            target = root / record_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(record)
            paths.append(record_path)
        if not paths:
            card.checks["ledger_committed"] = True
            return False
        # コミットの直前に印を書き残す（コミットの後、印にコミットを書く前に止まっても、次の
        # 1 歩がそのコミットを見つけて送る。merge 済みと取り違えない）。
        ctx.state.exec_sending = {
            **dict(request),
            "paths": list(paths),
            "parent": git.exec_head(),
            "commit": None,
        }
        self.store.save_global(ctx.state)
        commit = git.exec_commit(paths, f"[runner] {card.card_id} v{version} の実行記録")
        committed = git.snapshot(commit)
        for path in paths:
            data = committed.read(path)
            if path in _LEDGER_FILES and data and not data.endswith(b"\n"):
                git.exec_undo_commit()
                ctx.state.exec_sending = None
                return None
        # コミットを送信待ちに書き残す（push・PR の作成が止まっても、次の 1 歩が
        # コミットし直さずに push から続ける）。
        ctx.state.exec_sending["commit"] = commit
        self.store.save_global(ctx.state)
        return self._send_exec(ctx, card)

    def _fill_execution(self, card: CardState, version: int) -> None:
        """束縛の記録（記録票の識別子と実行番号）がまだ状態に無ければ読み直す（run の終わりに
        読めずに止まり、人間が直して「検査からやり直す」と答えたとき。Codex 5 巡目の指摘 2）。"""
        if str(version) in card.executions:
            return
        binding = self.ports.evaluation.binding(
            self._working_dir(self._version_store_dir(card, version))
        )
        if binding is not None:
            card.executions[str(version)] = {
                "experiment_id": binding.experiment_id,
                "execution": binding.execution,
            }

    def _exec_failed(
        self, ctx: _Context, card: CardState, request: Mapping[str, Any], detail: str
    ) -> None:
        """要求を待ちとカードから外し、答え「検査からやり直す」が同じ要求（種類と版）を
        出し直せるように残して止まる（T13）。"""
        state_queue = ctx.state.exec_queue
        if request in state_queue:
            state_queue.remove(dict(request))
        self._drop_request(card, request)
        card.checks["failed_exec"] = {
            "purpose": request["purpose"],
            "version": int(request["version"]),
        }
        self._stop_card(ctx, card, "LEDGER_CHECK_FAILED", detail)

    def _send_exec(self, ctx: _Context, card: CardState) -> bool:
        """コミット済みの実行記録を push し、実行記録の定型 PR を作る（同じブランチの開いた PR が
        あればそれを使う）。本文の SHA-256 と行数は、worktree ではなくコミットの中身から作る
        （コミットの後に台帳へ行が足されても、push した中身と本文が食い違わない。Codex 3 巡目の
        指摘 2）。"""
        git = self.ports.git
        sending = ctx.state.exec_sending or {}
        paths = [str(path) for path in sending.get("paths", [])]
        version = int(sending["version"])
        committed = git.snapshot(str(sending["commit"]))
        if git.exec_head() != str(sending["commit"]):
            raise ToolFailure("実行用の worktree の先頭が送信待ちの実行記録のコミットと違う")
        git.exec_push()
        files = {path: committed.read(path) or b"" for path in paths}
        view = self._view(ctx)
        lines = sum(
            len((files[path]).splitlines()) - len((view.read(path) or b"").splitlines())
            for path in paths
            if path in _LEDGER_FILES
        )
        text = exec_pull(
            card=card.card_id,
            version=version,
            experiment=card.experiment,
            at=format_time(ctx.now),
            lines=lines,
            files=files,
        )
        # 自動 merge は指定しない（D33 の決定 1。merge は `_exec_flow` が読めた歩で頼む）。
        number = self.ports.github.create_pr(branch=text.branch, title=text.title, body=text.body)
        request = {key: sending[key] for key in ("card", "version", "purpose")}
        ctx.state.exec_pr = {
            **request,
            "number": number,
            "commit": str(sending["commit"]),
            "paths": paths,
        }
        ctx.state.exec_sending = None
        card.checks["ledger_committed"] = True
        return True

    def _run_record(self, card: CardState, version: int) -> bytes | None:
        """数値なしの実行記録 `run_v<版>.yaml`（D25 §2.3。PR 6 の検査 5 の形）。"""
        version_dir = self._version_store_dir(card, version)
        info = card.executions.get(str(version))
        if info is None:
            return None

        def read(name: str) -> str | None:
            data = read_file(version_dir, name)
            return None if data is None else data.decode("utf-8").strip()

        started, finished, code = (
            read("started_at_utc.txt"),
            read("finished_at_utc.txt"),
            read("exit_code.txt"),
        )
        if started is None or finished is None or code is None:
            return None
        rss = None
        time_log = read("time.log")
        if time_log is not None and (matched := _MAX_RSS.search(time_log)) is not None:
            rss = int(matched.group(1))
        artifacts = []
        for name in ("experiment_manifest.json", "search/ledger_execution.json"):
            data = read_file(version_dir, name)
            if data is not None:
                artifacts.append({"path": version_dir.key(name), "sha256": _sha(data)})
        if _is_baseline(card):
            return baseline_prereg.run_record(
                experiment_id=card.experiment,
                execution=int(info["execution"]),
                started_at=started,
                finished_at=finished,
                exit_code=int(code),
                max_rss_bytes=rss,
                record_id=str(info["experiment_id"]),
                place=self._working_place(card.card_id) or PLACE_MAC,
                artifacts=artifacts,
            )
        return dump_document(
            {
                "schema_version": 1,
                "card": card.card_id,
                "version": version,
                "experiment_id": card.experiment,
                "execution": int(info["execution"]),
                "started_at": started,
                "finished_at": finished,
                "exit_code": int(code),
                "max_rss_bytes": rss,
                "record_id": str(info["experiment_id"]),
                "artifacts": artifacts,
                "memo": None,
            }
        )

    def _exec_merged(self, ctx: _Context, card: CardState, request: Mapping[str, Any]) -> None:
        """実行記録の PR が入った（または足すものが無かった）: カードの要求を外して次の段へ。
        停止中（C13）に入った審査の行は、外れて C10 に戻った後に `_c10_review` が結果に従う
        （要求が無いことで入ったと分かる）。"""
        self._drop_request(card, request)
        purpose = request.get("purpose")
        if _is_baseline(card):
            # 基準の試み: run の記録の PR が入ったら終わり（表 2-B の F2 → B2。再現・分析・審査を
            # しない。通知 A2-N3）。記録は `_baseline_upkeep` が書く。
            if purpose == "run":
                card.outcome = BASELINE_DONE
                if _phase(card) is CardPhase.C6:
                    self._finish(ctx, card, BASELINE_DONE)
                elif _phase(card) is CardPhase.C13:
                    card.resume_to = CardPhase.C14.name
            return
        if purpose == "run":
            # この版の結果を分析・報告に渡す前に、換算が原因で失敗した期間を 1 回だけ調べる印
            # （この印の無い、前から進んでいるカードは調べない。`_conversion_stopped`）。
            card.checks[_CONVERSION_CHECK] = card.version
        if purpose == "run" and card.version == 1 and card.repro is None:
            # 元の実験の再現を待つ印（予約が外れても `_reconcile` が戻す）。
            card.checks["repro_wanted"] = True
        if purpose == "run" and _phase(card) is CardPhase.C6:
            if card.version == 1 and "reproduce" not in card.reservations and card.repro is None:
                card.reservations.append("reproduce")
            card.phase = self._phase_after_record(ctx, card).name
        elif purpose == "review" and _phase(card) is CardPhase.C10:
            self._review_recorded(ctx, card)
        elif purpose == "run" and _phase(card) is CardPhase.C13:
            card.resume_to = self._phase_after_record(ctx, card).name
            if card.version == 1 and "reproduce" not in card.reservations and card.repro is None:
                card.reservations.append("reproduce")

    # --- 空き（スロット）と起動（D25 §4.4・§4.5） ---------------------------------------------

    def _used(self, ctx: _Context) -> tuple[int, int]:
        """使っている枠の数と、実行中の重い処理の数。

        場所の記録を読めないカードは Mac の枠を使っていると数える（D40 §8.7 の D2 a）: run が
        実行中なら Mac のカードと同じに数え、実行中でなくても終わり（C14）でなければ枠 1 つ。
        """
        used = heavy = 0
        for card in ctx.cards.values():
            run = card.run or {}
            place = self._place(ctx, card)
            if place != PLACE_AWS and (
                _phase(card) in {CardPhase.C4, CardPhase.C5}
                or (run.get("launched_at") and not run.get("finished") and card.ending is not None)
            ):
                used += int(run.get("slots", 1))
                heavy += 1
            elif place is None and _phase(card) is not CardPhase.C14:
                used += 1
            # AWS のカードの外の仕事は計算機の台数で数える（D37 §4.6。Mac の枠とは別。枠の数 0）。
            # Mac で実行する最終検証（決定 14）だけが Mac の枠を使う。
            for proc in card.procs.values():
                slots = int(proc.get("slots", 0) or 0)
                if slots:
                    used += slots
                    heavy += 1
        return used, heavy

    def _ordered(self, ctx: _Context) -> list[CardState]:
        return [ctx.cards[card_id] for card_id in ctx.state.cards if card_id in ctx.cards]

    def _screening_queue(self, ctx: _Context) -> list[tuple[CardState, str]]:
        """事前スクリーニング（D46）の起動待ち: 事前スクリーニング待ち（CS1）のカードのうち、
        起動の途中の印が無いもの（取り出した順。D46 §8.3 の CS1 の e1）。

        枠を渡す順は、事前スクリーニングを最初にする: 起動待ちのカード（C3）より先（D46 の
        決定 D46-P12）、比較の基準のバックテストより先（人間の決定 2026-12-17「Mac の枠は前さばきを
        基準より先に渡す」。D45 第15節の決定 A2-P1）。"""
        return [
            (card, "screening")
            for card in self._ordered(ctx)
            if _phase(card) is CardPhase.CS1 and card.procs.get("screening") is None
        ]

    def _launch_queue(self, ctx: _Context) -> list[tuple[CardState, str]]:
        """起動の順（D25 §4.4: 起動待ちの C3 の古い順、次に審査・最終検証・再現の予約）。

        D45 実装 A-2 で 2 つ足した: 先頭に事前スクリーニング（D46。いまは空。`_screening_queue`）、
        起動待ちのカードの後に比較の基準の起動待ち（古い順。仮置き A2-Q6）。その後に段の比較（段・
        表・レポートの作り直し。同じカードの中は 1 つずつ。D45 §22 の 10）。"""
        order = self._ordered(ctx)
        queue: list[tuple[CardState, str]] = list(self._screening_queue(ctx))
        queue += [(card, "run") for card in order if _phase(card) is CardPhase.C3]
        queue += [
            (card, "run") for card in self._baseline_cards(ctx) if _phase(card) is CardPhase.C3
        ]
        queue += [(card, _STAGE) for card in order if self._stage_waiting(ctx, card)]
        for kind in ("review", "final", "reproduce"):
            queue += [
                (card, kind)
                for card in order
                if kind in card.reservations
                and _phase(card) is not CardPhase.C13
                # 段と再現は最初の版の同じロックを使う: 再現は段が全部決まった後（D45 §22 の 10）。
                and not (kind == "reproduce" and _phase(card) is CardPhase.CT)
            ]
        return queue

    def _schedule(self, ctx: _Context) -> None:
        """空きを起動待ちに渡す。

        起動の前の git の操作の失敗は、カードを止めずに次の 1 歩でやり直し、2 時間続いたら
        知らせを 1 回書く（決定 D46-U3。その歩の後ろの起動をしないことは変えない）。
        時計は、git の操作が失敗しなかった歩（通った・試さなかった・全体の停止中）で消し、次の失敗
        から数え直す（決定 D46-U19）。
        """
        clocks = ctx.state.waiting_since
        since = clocks.pop(_LAUNCH_GIT, None)
        if self._stopped(ctx):
            return
        try:
            self._launch_waiting(ctx)
        except _LaunchGitFailed:
            since = clocks[_LAUNCH_GIT] = since or format_time(ctx.now)
            self._notice_long_wait(
                ctx,
                since=since,
                name=_LAUNCH_GIT,
                title=LAUNCH_GIT_NOTICE_TITLE,
                intro=LAUNCH_GIT_NOTICE_INTRO,
                key=since,
            )
            raise

    @staticmethod
    @contextmanager
    def _launch_git() -> Iterator[None]:
        """起動の前の git の操作（失敗を `_LaunchGitFailed` にして、続いた時間を数える）。"""
        try:
            yield
        except ToolFailure as exc:
            raise _LaunchGitFailed(str(exc)) from exc

    def _launch_waiting(self, ctx: _Context) -> None:
        """起動の順に起動する。"""
        mac_blocked = False
        for card, kind in self._launch_queue(ctx):
            if self._stopped(ctx):
                return
            place = self._place(ctx, card)
            if place is None:
                # 場所の記録を読めない: Mac にも AWS にも倒さず起動しない（知らせの行は `_place`）。
                # ほかのカードの起動は続ける（D40 §8.7 の D2 a）。
                continue
            if place == PLACE_AWS and kind == _STAGE:
                continue  # AWS のカードの段は、ここでは起動しない（`_settle_stages` が決める）
            if place == PLACE_AWS and kind not in {"final", "screening"}:
                # AWS のカード: 計算機の台数・審査の本数・月の費用で起こす（D37 §4.6・§5.1）。Mac の
                # 枠・メモリ・ディスクの検査は当てない。失敗はそのカードのツールの失敗（届かない
                # ときは 6 時間まで待つ）にし、ほかのカードの起動を止めない。最終検証は Mac で
                # 実行する（決定 14）ので、Mac の枠・ディスクの検査を当てる（下の Mac の道）。
                # 事前スクリーニングも、AWS のカードを含めて Mac で実行する（決定 D46-P12）。
                if self._aws_launch_stopped(ctx):
                    # 予算の止まり（範囲「AWS の起動」）の間は、AWS のカードはいまの段のまま待つ
                    # （起動の準備にも進まない。Mac のカードの起動は続ける。D40 §3.3.1・§3.3.2）。
                    continue
                try:
                    self._launch_cloud(ctx, card, kind)
                except (StoreUnavailable, CloudUnavailable) as exc:
                    self._cloud_unreachable(ctx, card, str(exc))
                except ToolFailure as exc:
                    self._tool_failure(ctx, card, str(exc))
                continue
            if mac_blocked:
                continue
            if kind == _STAGE and not self._stage_ready(ctx, card):
                continue  # 台帳の版の検査などを待つ（ほかのカードの起動は止めない）
            used, heavy = self._used(ctx)
            # 事前スクリーニングは枠 1 つ（決定 D46-P12）。空きメモリの検査は今の run の起動と
            # 同じ考え方（実行中の重い処理があれば 8 GiB 以上。D46 §8.2 の TS2、§11.1 の S-13）。
            plan = plan_slots(
                used=used,
                heavy_running=heavy,
                free_memory=self.ports.system.free_memory_bytes() if heavy else 0,
                run=kind in {"run", "reproduce"},
            )
            if not plan.allowed:
                mac_blocked = True
                continue
            copy: _BaselineCopy | _BaselineCopyFailed | None = None
            if kind == "screening":
                if not self._screening_disk_ready(ctx, card):
                    mac_blocked = True
                    continue
            elif kind == "run":
                ready, copy = self._run_disk_ready(ctx, card)
                if not ready:
                    mac_blocked = True
                    continue
            elif not self._disk_ok(ctx, card, kind):
                mac_blocked = True
                continue
            if kind == "run":
                self._launch_run(ctx, card, plan.slots, plan.mode or SERIAL, copy)
            elif kind == "screening":
                self._launch_screening(ctx, card)
            elif kind == "review":
                self._launch_review(ctx, card)
            elif kind == "final":
                self._launch_final(ctx, card)
            elif kind == _STAGE:
                self._launch_stage(ctx, card)
            else:
                self._launch_reproduce(ctx, card, plan.slots, plan.mode or SERIAL)

    def _exec_ready(self, ctx: _Context) -> bool:
        """起動の前の検査の 2・3（未コミットの台帳の行・ロック・早送り）。git の操作の失敗は
        `_LaunchGitFailed`。"""
        if not self._ledger_quiet():
            return False
        if ctx.state.exec_sending is not None:
            # 実行記録のコミットか送信の途中: 先頭を早送りしない（送信待ちのコミットを見失わない）。
            return False
        with self._launch_git():
            return self._exec_worktree_ready(ctx)

    def _exec_worktree_ready(self, ctx: _Context) -> bool:
        """`_exec_ready` のうち、実行用の worktree の git を使う部分。"""
        git = self.ports.git
        dirty = [path for path in git.exec_dirty_paths() if path in _LEDGER_FILES]
        running = self._heavy_cards(ctx)
        if dirty:
            # 1 本目の開始の行をコミットし、開始の行だけの実行記録の PR を出す
            # （D25 §4.4 の (ii)〜(iv)）。
            if (
                running
                and ctx.state.exec_pr is None
                and ctx.state.exec_sending is None
                and not ctx.state.exec_queue
            ):
                self._request_exec(ctx, running[0], "ledger")
            return False
        head = git.exec_head()
        if head == ctx.origin:
            return True
        if not git.is_ancestor_checked(head, ctx.origin):
            return False
        # 実行中の run があるときの差分の検査（D25 §4.4 の 4）は Mac のカードにだけ当てる
        # （AWS の計算機はそれぞれ自分の写しで実行する。D37 の仮置き 46）。場所の記録を
        # 読めないカードは Mac の側に数える（検査を当てる側。D40 §8.7 の D2 a）。
        # 事前スクリーニング（決定 D46-P12）は AWS のカードでも Mac の実行用の worktree で
        # 実行するので、Mac の側に数え、事前スクリーニングの起動の時の先頭からの差分を確かめる。
        # 元のコミットの worktree で実行する再現だけのカードは数えない（実行用の worktree を
        # 使わない。D56 §4.2、仮置き 5）。古い形の再現（実行用の worktree で実行する）は、終わるまで
        # 数える（D56 §7.2）。
        mac_running = [
            card
            for card in running
            if (self._place(ctx, card) != PLACE_AWS or card.procs.get("screening") is not None)
            and self._uses_exec_worktree(card)
        ]
        if mac_running:
            launch_commits = [
                str(
                    (card.run or {}).get("launch_commit")
                    or (card.screening or {}).get("launch_commit")
                    or head
                )
                for card in mac_running
            ]
            for commit in launch_commits:
                changed = git.changed_paths(commit, ctx.origin)
                if any(not path.startswith(PREREG_PLACES) for path in changed):
                    return False
        git.exec_fast_forward(ctx.origin)
        return True

    def _uses_exec_worktree(self, card: CardState) -> bool:
        """枠を使う処理のうち、実行用の worktree で実行する物があるか（`_exec_ready` の差分の
        検査）。"""
        return _phase(card) in {CardPhase.C4, CardPhase.C5} or any(
            int(proc.get("slots", 0) or 0)
            and not (name == "reproduce" and self._repro_worktree_in_use(card))
            and name != _STAGE  # 段は最初の版のコミットの worktree で実行する（D45 §22 の 12）
            for name, proc in card.procs.items()
        )

    def _free_disk(self) -> int:
        return self.ports.system.free_disk_bytes(self.paths.repo)

    def _launch_estimate(self, card: CardState, kind: str, version: int | None = None) -> int:
        """起動するものの見込みの大きさ（D32 の決定 12: 1 試行 4 GB × 試行の数）。探索の run はその
        版の試行の数、再現は版 1 の試行の数。審査は固定した試行 1 つ、最終検証は 4 GB（本 PR の
        仮置き P1）。"""
        if kind == "run":
            trials = card.trial_counts.get(str(version or card.version), 1)
        elif kind == "screening":
            # 事前スクリーニングは試行ごとの run の判断履歴を一時の保存先に書き、読んだらすぐに消す
            # （決定 D46-J2）ので、同時に置かれるのは試行 1 つ分（実装 PR 4 の仮置き）。
            trials = 1
        elif kind == "reproduce":
            trials = card.trial_counts.get("1", 1)
        elif kind == _STAGE:
            # 段の計算の詳細は、段が終わると消える（D45 §20.6.2）。
            trials = _STAGE_DISK_TRIALS
        else:
            trials = 1
        return BYTES_PER_TRIAL * max(1, int(trials or 1))

    def _disk_marks(self, card: CardState, kind: str) -> dict[str, int]:
        """起動の印に残す見込みと起動の時の空き（D32 の仮置き 7）。"""
        return {
            "disk_estimate": self._launch_estimate(card, kind),
            "disk_free_at_launch": self._free_disk(),
        }

    def _running_remaining(self, ctx: _Context, free_now: int) -> int:
        """実行中の重い処理の残りの見込みの合計（D32 の仮置き 7）。印に見込みが無い（この PR の
        前に起動した）処理は見込みの全量で数える（安全側）。場所の記録を読めないカードは Mac の
        カードと同じに数える（多めに数える側。D40 §8.7 の D2 a）。"""

        def number(value: Any) -> int | None:
            return value if isinstance(value, int) and not isinstance(value, bool) else None

        total = 0
        for card in ctx.cards.values():
            if self._place(ctx, card) == PLACE_AWS:
                # Mac の空きの検査は Mac のカードにだけ（D37 §4.3）。ただし事前スクリーニングは
                # AWS のカードでも Mac で実行する（決定 D46-P12）ので数える。
                proc = card.procs.get("screening")
                if isinstance(proc, dict) and int(proc.get("slots", 0) or 0):
                    estimate = number(proc.get("disk_estimate"))
                    if estimate is None:
                        estimate = self._launch_estimate(card, "screening")
                    total += remaining_bytes(
                        estimate, number(proc.get("disk_free_at_launch")), free_now
                    )
                continue
            run = card.run or {}
            if _phase(card) in {CardPhase.C4, CardPhase.C5} or (
                run.get("launched_at") and not run.get("finished") and card.ending is not None
            ):
                estimate = number(run.get("disk_estimate"))
                if estimate is None:
                    estimate = self._launch_estimate(card, "run", int(run.get("version") or 0))
                total += remaining_bytes(estimate, number(run.get("disk_free_at_launch")), free_now)
            for name, proc in card.procs.items():
                if not int(proc.get("slots", 0) or 0):
                    continue
                estimate = number(proc.get("disk_estimate"))
                if estimate is None:
                    estimate = self._launch_estimate(card, name)
                total += remaining_bytes(
                    estimate, number(proc.get("disk_free_at_launch")), free_now
                )
        return total

    def _disk_need(
        self, ctx: _Context, card: CardState, kind: str, free_now: int, extra: int = 0
    ) -> int:
        """起動に要る空き = 25 GB ＋ 起動するものの見込み ＋ 実行中の重い処理の残りの見込み
        （D32 の決定 4）。`extra` は起動するものの見込みに足す分（Mac のカードに渡す AWS の基準の
        実験の使い捨ての写しの大きさ。D45 第18節の決定 A3a-10 = B）。"""
        return (
            DISK_FLOOR_BYTES
            + self._launch_estimate(card, kind)
            + extra
            + self._running_remaining(ctx, free_now)
        )

    def _disk_enough_for_head(self, ctx: _Context) -> bool:
        """ディスク不足の止まりの解除の検査（D32 の仮置き 19）: 起動の順で先頭の待ちに、起動の前の
        検査と同じ式を当てる。待ちが無ければ 25 GB 以上。"""
        free = self._free_disk()
        queue = self._launch_queue(ctx)
        if not queue:
            return free >= DISK_FLOOR_BYTES
        card, kind = queue[0]
        extra = 0
        if kind == "run" and self._place(ctx, card) != PLACE_AWS:
            # 写しを取るのは Mac のカードだけ（D45 §18.5 の A3a-19。場所の記録を読めないカードは
            # Mac の側に数える）。
            # 解除の検査は大きさを見るだけで起動しないので、「基準の実験を渡さずに起動する」の
            # 知らせの行は出さない（起動の段の同じ検査が出す。PR #517 の残りの小さい指摘）。
            copy = self._baseline_copy_plan(ctx, card, quiet=True)
            extra = copy.size if isinstance(copy, _BaselineCopy) else 0
        return free >= self._disk_need(ctx, card, kind, free, extra)

    def _disk_ok(self, ctx: _Context, card: CardState, kind: str, extra: int = 0) -> bool:
        """起動の前の検査（D32 の決定 4・仮置き 8）。足りなければ、実行中の重い処理があれば
        待ち（止めない）、無ければ下限の手前の削除を当て、それでも足りなければ `DISK_LOW`。
        `extra` は `_disk_need` のとおり（基準の実験の写しの大きさ）。"""
        free = self._free_disk()
        need = self._disk_need(ctx, card, kind, free, extra)
        if free >= need:
            return True
        if self._used(ctx)[1]:
            ctx.notes.append(
                f"ディスクの空きが起動に足りないので、実行中の処理を待つ（空き {gb(free)}・"
                f"要る量 {gb(need)}）"
            )
            return False
        self._auto_delete(ctx, need)
        free = self._free_disk()
        if free >= need:
            return True
        if ctx.state.find_reason("DISK_LOW") is None:
            self._stop_global(
                ctx,
                "DISK_LOW",
                f"空き {gb(free)}・要る量 {gb(need)}",
                appendix=self._disk_candidates(ctx, free=free, need=need),
            )
        return False

    def _screening_disk_ready(self, ctx: _Context, card: CardState) -> bool:
        """事前スクリーニングの起動の前の空きディスクの検査（実装 PR 4 の仮置き）。式は今の起動と
        同じ（25 GB ＋ 試行 1 つ分 ＋ 実行中の重い処理の残り。D32 の決定 4）だが、足りなくても自動の
        削除と全体の停止（`DISK_LOW`）には入らない（事前スクリーニングを、ファイルを消す・研究を
        止める新しいきっかけにしない）。実行中の重い処理があれば待ち、無ければ事前スクリーニング
        なしで起動待ちへ進める（起動待ちのバックテストの起動が、今の決まりのまま確かめる）。"""
        free = self._free_disk()
        need = self._disk_need(ctx, card, "screening", free)
        if free >= need:
            return True
        if self._used(ctx)[1]:
            ctx.notes.append(
                f"{card.card_id}: 空きディスクが事前スクリーニングの起動に足りないので、実行中の"
                f"処理を待つ（空き {gb(free)}・要る量 {gb(need)}）"
            )
            return False
        self._skip_screening(
            ctx,
            card,
            f"空きディスクが事前スクリーニングの起動に足りない（空き {gb(free)}・"
            f"要る量 {gb(need)}）",
            key="disk",
        )
        return False

    def _run_disk_ready(
        self, ctx: _Context, card: CardState
    ) -> tuple[bool, _BaselineCopy | _BaselineCopyFailed | None]:
        """Mac の探索の run の起動の前の空きの検査（D32 の決定 4）と、AWS で実行した基準の実験の
        使い捨ての写しを渡すか（D45 第18節の決定 A3a-10 = B と、足りないときは待つという人間の
        答え 2026-12-20）。

        写しを渡すなら、取ってくる前に研究の保存先の一覧から写しの大きさを数え、今の空きの守りの
        式「空き 25 GB ＋ 見込み」の見込みに足すだけにする（写しだけの特別な扱いは足さない）。
        足りないときの待ち・下限の手前の削除・`DISK_LOW` は今の `_disk_ok` のまま。写しが要らない・
        数えられないとき（数えられないときは写しを取ってこないので、取り直すか理由のファイルだけを
        渡すかを起動の段 `_launch_run` が決める。D45 第18節の仮置き A3a-20 の残り = B）は写しの分を
        足さない今の検査だけ。返すのは（起動してよいか, 写しの計画）。
        """
        copy = self._baseline_copy_plan(ctx, card)
        extra = copy.size if isinstance(copy, _BaselineCopy) else 0
        if not self._disk_ok(ctx, card, "run", extra):
            return False, None
        return True, copy

    def _launch_run(
        self,
        ctx: _Context,
        card: CardState,
        slots: int,
        mode: str,
        copy: _BaselineCopy | _BaselineCopyFailed | None = None,
    ) -> None:
        run = card.run or {}
        retry_after = run.get("retry_after")
        if retry_after and ctx.now < parse_time(str(retry_after)):
            return
        if not self._exec_ready(ctx):
            return
        prereg = card.prereg_commits.get(str(card.version))
        with self._launch_git():
            head = self.ports.git.exec_head()
            if prereg and not self.ports.git.is_ancestor_checked(prereg, head):
                return
        if not self._mac_data_ready(ctx, card, card.version):
            return
        version_dir = self.paths.version_dir(card.experiment, card.version)
        trials = int(card.trial_counts.get(str(card.version), 1))
        # 見積りは起動の時に要求する方式で決める（並列は順番の半分。D25 の仮置き 17 の
        # 【2026-12-02 注記】）。再開の後の上限（`_apply_card`）は状態のこの値を使う。
        estimate = estimate_seconds(trials, mode=mode)
        # 起動の時の空きは、基準の実験の写しを取ってくる前に測る（写しの大きさを見込みに足すので、
        # 取ってきた後に測ると写しの分を二重に数える）。
        marks = self._disk_marks(card, "run")
        # AWS で実行した基準の実験の使い捨ての写しは、「起動する」の印を書く前に取ってくる（D45
        # 第18節の仮置き A3a-20 の残り = B）。取り直すときは、この 1 歩ではカードを今のまま（C3・
        # 起動の印なし）にして返す（失敗の続きに数えず、カードを止めない）。
        ready, baseline_root, copy_size = self._mac_baseline_root(ctx, card, copy)
        if not ready:
            return
        # 基準の実験の使い捨ての写しの大きさも、この run の見込みに足す（実行中の重い処理の
        # 残りの見込みに数える。D45 第18節の仮置き A3a-10。理由のファイルだけのルートディレクトリ
        # は 0）。
        marks["disk_estimate"] += copy_size
        # 包みを呼ぶ前に「起動する」の印を書き残す（包みが run を起動した後、状態を保存する前に
        # Voyager Research Engine が止まっても、次の 1 歩が `launch.json` から引き取る。
        # `_c3_waiting`）。
        card.run = {
            "version": card.version,
            "attempt": int(run.get("attempt", 1)) if run.get("version") == card.version else 1,
            "version_dir": str(version_dir),
            "launched_at": None,
            "launching_at": format_time(ctx.now),
            "launch_commit": head,
            "paused_since": None,
            "paused_seconds": 0,
            "estimate_seconds": estimate,
            "limit_seconds": 2 * estimate,
            "slots": slots,
            "mode": mode,
            "run_pid": None,
            "finished": False,
            **marks,
        }
        # 起動するので、写しの試みの回数を数え直す（D45 第18節の仮置き A3a-20 の残り = B）。
        card.checks.pop(_BASELINE_COPY_TRIES_CHECK, None)
        self.store.save_card(card)
        code = self.ports.wrapper.launch(
            experiment=experiment_path(card.experiment, card.version),
            worktree=self.paths.exec_worktree,
            repo=self.paths.repo,
            snapshots=self.paths.snapshots,
            mode=mode,
            # AWS で実行した基準の実験の使い捨ての写し、または理由のファイルだけのルートディレクトリ
            # （D45 第18節の仮置き A3a-10・A3a-20 = B。渡さないときは `None`）。
            baseline_root=baseline_root,
        )
        if code != 0:
            card.run.pop("launching_at", None)
            # 起動を拒否されたときも基準の実験の使い捨ての写しを消す（次の 1 歩の空きの検査で
            # 残った写しと新しい写しを二重に数えない。PR #517 の Codex 2 巡目の指摘）。
            self._drop_baseline_copy(card)
            self._tool_failure(ctx, card, f"実行の包みが起動を拒否した（終了コード {code}）")
            return
        self._adopt_run(card)

    def _adopt_run(self, card: CardState) -> None:
        """起動した run を状態に入れる（C3 → C4。T7）。"""
        run = card.run or {}
        run["launched_at"] = run.pop("launching_at")
        card.run = run
        card.retries.pop("TOOL_FAILURE", None)
        card.phase = CardPhase.C4.name

    def _execution(self, card: CardState) -> tuple[str, int]:
        info = card.executions.get(str(card.version), {})
        return str(info.get("experiment_id")), int(info.get("execution", 0))

    def _launch_review(self, ctx: _Context, card: CardState) -> None:
        if self.ports.evaluation.declaration_required():
            card.reservations.remove("review")
            self._stop_card(ctx, card, "REVIEW_NEEDS_DECLARATION")
            return
        if not self._exec_ready(ctx):
            return
        if not self._mac_data_ready(ctx, card, card.version):
            return
        eid, execution = self._execution(card)
        command = [
            *self.ports.odyssey,
            "experiment",
            "review",
            "--experiment-id",
            eid,
            "--execution",
            str(execution),
            "--repo-root",
            str(self.paths.exec_worktree),
            "--experiment-dir",
            str(self.paths.version_dir(card.experiment, card.version)),
            "--snapshots",
            str(self.paths.snapshots),
            "--out",
            str(self.paths.repo),
        ]
        card.reservations.remove("review")
        # 起動の前に、この実行の審査台帳の結果の行の数を起動の印に残す（照合は、これより後に
        # 書かれた行だけを見る。`_c10_review`）。
        prior = review_row_count(self._exec_file(REVIEW_LEDGER), eid, execution)
        self._spawn(
            ctx,
            card,
            "review",
            command,
            slots=1,
            cwd=self.paths.exec_worktree,
            marks={"prior_rows": prior, **self._disk_marks(card, "review")},
        )

    def _launch_final(self, ctx: _Context, card: CardState) -> None:
        if self._final_copy_in_use(ctx, card):
            # 封印の写しは保存先が 1 つ（メインの worktree の snapshot のルートディレクトリ）
            # なので、AWS のカードの写しがある間は、ほかのカードの最終検証を起動しない（後から
            # 起動したカードが先のカードの写しを「元からあるファイル」と読み、先のカードの後始末で
            # 消されるため。Codex 1 巡目）。
            ctx.notes.append(f"{card.card_id}: ほかのカードの最終検証の写しが片づくのを待つ")
            return
        git = self.ports.git
        with self._launch_git():
            checkout = git.main_checkout()
            ready = checkout.clean and checkout.branch == "main"
            if ready and checkout.head != ctx.origin:
                ready = git.is_ancestor(checkout.head, ctx.origin)
                if ready:
                    git.main_fast_forward(ctx.origin)
        if not ready:
            since = card.main_wait_since or format_time(ctx.now)
            card.main_wait_since = since
            if ctx.now - parse_time(since) > MAIN_WAIT:
                card.reservations.remove("final")
                self._stop_card(ctx, card, "MAIN_CHECKOUT_NOT_READY")
            return
        card.main_wait_since = None
        if self.ports.evaluation.declaration_required():
            card.reservations.remove("final")
            self._stop_card(ctx, card, "REVIEW_NEEDS_DECLARATION", "最終検証も申告を求める")
            return
        # 封印のデータの写しを取ってくる前に確かめる（Mac のカードは、この後すぐ起動する）。
        if not self._pending_judgments_clear(ctx, card):
            return
        _, execution = self._execution(card)
        experiment_dir = self.paths.version_dir(card.experiment, card.version)
        if self._aws(card):
            # AWS のカード: 候補の版のディレクトリ・run の詳細・封印のデータの作業用の写しを
            # そのときだけ取ってくる（D37 §5.3.4、実装 PR 8）。取ってこられなければ起動しない。
            opened = self._open_final_copy(ctx, card)
            if opened is None:
                return
            experiment_dir = opened
            # 写しを取ってくるのに時間がかかるので、起動の直前にもう一度確かめる。
            if not self._pending_judgments_clear(ctx, card, copied=True):
                return
        command = [
            *self.ports.odyssey,
            "experiment",
            "final-validate",
            "--experiment-dir",
            str(experiment_dir),
            "--execution",
            str(execution),
            "--repo-root",
            str(self.paths.repo),
            "--snapshots",
            str(self.paths.snapshots),
            "--out",
            str(self.paths.repo),
            "--by",
            RUNNER_BY,
        ]
        # 起動の前に、記録の検査に通ったことを残す（後で違反と分かったときの跡）。封印の写しを
        # 取ってくるのに時間がかかるので、時刻は歩の始まり（`ctx.now`）でなく、確かめた時。
        self.events.add(
            self.ports.clock.now(),
            "pending_judgment_clear",
            card=card.card_id,
            version=card.version,
        )
        card.reservations.remove("final")
        self._spawn(
            ctx,
            card,
            "final",
            command,
            slots=1,
            cwd=self.paths.repo,
            marks=self._disk_marks(card, "final"),
        )
        if self._aws(card) and "final" not in card.procs:
            # 起動しなかった（許可の一覧の外。`COST_RISK`）
            self._discard_unlaunched_copy(ctx, card)

    def _pending_judgments_clear(
        self, ctx: _Context, card: CardState, *, copied: bool = False
    ) -> bool:
        """封印の閲覧の判定待ちの記録に、最終検証を止める物が無いか（D25 §6.5 の 2026-12-28 の注記、
        D50 §5.5）。止まる状態がある・記録が無い・読めないなら、予約を外してカードを止めて問う。

        やり直しや待ちはしない（自動では外れない）。人間の答え「検査をやり直す」の後も、起動の
        たびにここを通る。`copied` は封印の写しを取ってきた後の検査で、問いを書けなくても写しが
        残らないよう、問う前に消す。"""
        problems = pending_problems(self.paths.pending_file)
        if not problems:
            return True
        if copied:
            self._discard_unlaunched_copy(ctx, card)
        card.reservations.remove("final")
        self._stop_card(
            ctx, card, "PENDING_JUDGMENT_NOT_CLEAR", "／".join(problems), appendix=problems
        )
        return False

    def _discard_unlaunched_copy(self, ctx: _Context, card: CardState) -> None:
        """起動しなかった最終検証の、取ってきた写しをすぐ消す。消せなければ記録を残し、次の 1 歩の
        片づけ（`_sweep_final_copies`）がやり直す。"""
        try:
            discard_copy(self._final_copy_record(card.card_id), self._final_work_parent())
        except ToolFailure as exc:
            self._note_diagnosis(ctx, card, exc)
            ctx.notes.append(
                f"{card.card_id}: 起動しなかった最終検証の写しを消せない（次の 1 歩）: {exc}"
            )

    def _launch_reproduce(self, ctx: _Context, card: CardState, slots: int, mode: str) -> None:
        """元の実験の再現。探索の run と同じく、空きが 2 つなら並列、1 つなら順番を要求する
        （D25 §4.4、D26-3 (a)。引数は `experiment reproduce --variant-mode`。コマンドの既定は順番
        なので毎回渡す。main 4c947a8 で確認済み）。

        実行するのは、元の計算と同じコミットの再現だけの worktree（D56 §4.2）。台帳を書かないので、
        実行用の worktree の検査（`_exec_ready`）は当てない。"""
        retry_after = card.checks.get("repro_retry_after")
        if retry_after and ctx.now < parse_time(str(retry_after)):
            return
        if not self._mac_data_ready(ctx, card, 1):
            return
        commit = self._repro_commit(ctx, card)
        if commit is None:
            return
        worktree = self.paths.repro_worktree(card.card_id)
        base = self.paths.repro_out(card.experiment, 1)
        try:
            self.ports.git.repro_checkout(worktree, commit)
            out = base / next_out(self._local_out_names(base))
            out.mkdir(parents=True, exist_ok=True)
        except (ToolFailure, OSError) as exc:
            self._repro_not_ready(ctx, card, str(exc))
            return
        command = [
            *self.ports.odyssey,
            "experiment",
            "reproduce",
            "--experiment-dir",
            str(self.paths.version_dir(card.experiment, 1)),
            "--snapshots",
            str(self.paths.snapshots),
            "--out",
            str(out),
            "--repo-root",
            str(worktree),
            MODE_ARGUMENT,
            mode,
        ]
        card.reservations.remove("reproduce")
        card.checks.pop("repro_retry_after", None)
        self._spawn(
            ctx,
            card,
            "reproduce",
            command,
            slots=slots,
            cwd=worktree,
            marks={"commit": commit, **self._disk_marks(card, "reproduce")},
        )

    # --- AWS のカードの外の仕事（D37 §5.1・§5.5・§5.7・§5.8、実装 PR 6） ----------------------
    #
    # AWS のカード（取り出したときの `configs/runner/compute.yaml` が `place: aws`）の重い処理
    # （探索の run・再現・審査）と関門の項目 3（レポートの作り直し）は、使うときだけ起こす計算機の
    # 仕事にする。仕事の記録は `runs/runner/state/cloud/jobs/`（カードの状態のファイルには項目を
    # 足さない。仮置き 62）。カードの状態の入れ子の値（`run`・`procs`）には、いまの形のまま仕事の
    # 識別子だけを書く。

    def _aws(self, card: CardState) -> bool:
        """カードの実行の場所が AWS か（取り出したときに固定した値。D37 §5.7）。読めない記録は
        `ToolFailure`（そのカード自身の段では、いまどおりそのカードのツールの失敗）。研究の保存先の
        設定が無く、手元に持ち帰ったカードは Mac のカードと同じ（`_working_place`）。"""
        return self._working_place(card.card_id) == PLACE_AWS

    def _working_place(self, card_id: str) -> str:
        """いま、そのカードの物を読み書きし、処理を実行する場所（D71 §3.3 の 7）。研究の保存先の
        設定がある間は、固定した場所のまま。"""
        return self.places.working_place(card_id, store=self.stores.remote is not None)

    def _place(self, ctx: _Context | None, card: CardState) -> str | None:
        """カードの実行の場所（`mac`・`aws`）。場所の記録を読めなければ `None`（失敗しない）。

        ほかのカードも数える読み（Mac の枠・AWS の台数・片づけ・起動の順）はこれを使い、1 枚の
        読めない記録で 1 歩の段をツールの失敗にしない（D40 §8.7 の D2 a。人間の決定 2026-12-13
        「問い 1 は a 両方」）。読めないカードは「場所を使っている」と多めに数える（Mac の枠にも
        AWS の台数にも 1 つ）。片づけでは消さず、起動もしない。`ctx` があれば、カードごとに 1 歩に
        1 回だけ知らせの行を出す（D40 §8.7 の PR4-10 の知らせの行と同じ形）。
        """
        try:
            return self._working_place(card.card_id)
        except ToolFailure as exc:
            if ctx is not None and card.card_id not in ctx.place_unread:
                ctx.place_unread.add(card.card_id)
                ctx.notes.append(
                    f"{card.card_id}: 場所の記録を読めないので、Mac の枠と AWS の台数の両方で使って"
                    "いると数え、このカードを起動せず、片づけでも消さない（次の 1 歩で読み直す）: "
                    f"{exc}"
                )
            return None

    def _place_notices(self, ctx: _Context) -> None:
        """場所の記録を読めないカードを、答えを求めない知らせの issue に 1 行ずつ書く（D40 §8.7 の
        DA4。人間の決定 2026-12-13「確認 4 は 1」= 知らせの issue にも 1 行出す）。

        1 歩の終わりに状態のカードの場所の記録を読み直し、読めないカードごとに `_notice_once`
        で 1 行（カードの名前・読めないこと・時刻だけ）。同じカードは二度書かない。読める記録に
        直ったカードは記録から外し、また読めなくなったら新しく 1 行書く（写しの知らせの「直った
        カードがまた止まれば、新しく 1 行」と同じ。D40 §8.7 の PR4-25）。GitHub に書けない 1 歩は
        失敗させず、知らせの行を出して次の 1 歩でやり直す。1 歩の知らせの行（`_place`）と読めない
        カードの扱いは変えない。
        """
        unread: list[str] = []
        readable: set[str] = set()
        for card in self._ordered(ctx):
            try:
                self._working_place(card.card_id)
            except ToolFailure:
                unread.append(card.card_id)
            else:
                readable.add(card.card_id)
        path = self.paths.notices_dir / f"{_PLACE_NOTICE}.json"
        issue, written = self._notice_record(path)
        fixed = written & readable
        if fixed:
            try:
                write_json(path, {"issue": issue, "written": sorted(written - fixed)})
            except OSError as exc:
                ctx.notes.append(
                    f"場所の記録の知らせの記録を書けない（次の 1 歩でやり直す）: {exc}"
                )
                return
        for card_id in unread:
            try:
                self._notice_once(
                    name=_PLACE_NOTICE,
                    title=PLACE_NOTICE_TITLE,
                    intro=PLACE_NOTICE_INTRO,
                    key=card_id,
                    line=place_notice_line(card=card_id, at=format_time(ctx.now)),
                )
            except ToolFailure as exc:
                # GitHub に書けない: 記録は進んでいない。次の 1 歩でやり直す。記録（手元の
                # ファイル）を書けない `OSError` は握らない（PR #379 の知らせと同じ。握ると、
                # 新しく作った issue が記録に入らないまま 1 歩が終わって作った題の記録が消え、
                # 次の 1 歩でまた新しく作る。握らなければ 1 歩が落ち、次の 1 歩の初めに、記録に
                # 入らなかった issue を閉じてからやり直す）。
                ctx.notes.append(
                    f"{card_id}: 場所の記録を読めないことを知らせの issue に書けない"
                    f"（次の 1 歩でやり直す）: {exc}"
                )
                return

    def _cloud(self) -> CloudPorts:
        if self.ports.cloud is None or self.stores.remote is None:
            raise ToolFailure(
                "AWS のカードだが、実行器に AWS の口か研究の置き場が無い"
                "（configs/runner/compute.yaml の aws.research_bucket）"
            )
        return self.ports.cloud

    def _remote(self) -> ObjectStore:
        self._cloud()
        remote = self.stores.remote
        if remote is None:  # `_cloud` が検査済み（型のため）
            raise ToolFailure("研究の置き場が無い")
        return remote

    def _run_job(self, card: CardState) -> JobRecord | None:
        run = card.run or {}
        job_id = run.get("job_id")
        return self.jobs.load(str(job_id)) if job_id else None

    def _cloud_busy(self, card: CardState) -> bool:
        """そのカードの計算機が起こった後でまだ消えていない仕事があるか。"""
        return any(
            record.state in {JobState.J1.name, JobState.J2.name}
            for record in self.jobs.of_card(card.card_id)
        )

    def _settle_unreachable(self, ctx: _Context) -> None:
        """6 時間の時計を消す: この 1 歩で S3・EC2 に届いたことを確かめ、そのカードがこの 1 歩で
        届かなかったのでないときだけ（段が通信を試さなかっただけの 1 歩では消さない）。"""
        if not ctx.cloud_ok:
            return
        for card_id in ctx.cards:
            if card_id not in ctx.cloud_failed:
                self.unreachable.clear(card_id)

    def _cloud_unreachable(self, ctx: _Context, card: CardState, detail: str) -> None:
        """S3・EC2 に届かない（e11）: 6 時間まで変化なし、超えたらツールの失敗（仮置き 19）。"""
        ctx.cloud_failed.add(card.card_id)
        waited = self.unreachable.note(card.card_id, ctx.now)
        if waited > UNREACHABLE_LIMIT:
            self.unreachable.clear(card.card_id)
            self._stop_card(
                ctx, card, "TOOL_FAILURE", f"S3・EC2 に 6 時間を超えて届かない: {detail}"
            )
            return
        minutes = int(waited.total_seconds() // 60)
        ctx.notes.append(
            f"{card.card_id}: S3・EC2 に届かない（{minutes} 分。6 時間まで変化なしで待つ）: "
            f"{detail}"
        )

    def _apply_job(self, ctx: _Context, record: JobRecord, event: JobEvent) -> Effect:
        """状態×出来事表の 1 マスを当てる（「—」の組は記録だけして状態を変えない）。"""
        step = transition(record.state_enum, event)
        if step.effect is Effect.INVALID:
            ctx.notes.append(
                f"外の仕事 {record.job_id}: 起きない組（{record.state} × {event.name}）"
            )
            self.events.add(ctx.now, "cloud_invalid", job=record.job_id, event=event.name)
            return step.effect
        if step.to is not None:
            record.state = step.to.name
        self.jobs.save(record)
        return step.effect

    def _experiment_inputs(self, ctx: _Context, card: CardState, version: int) -> _Inputs:
        """その版の実験設定の snapshot の識別子・スワップの値の版・幅の表の版（計算機が取ってくる
        もの）。"""
        path = experiment_path(card.experiment, version)
        raw = self._view(ctx).read(path)
        try:
            data = yaml.safe_load(raw or b"")
        except yaml.YAMLError as exc:
            raise ToolFailure(f"{path} を読めない: {exc}") from exc
        if not isinstance(data, dict):
            raise ToolFailure(f"{path} が origin/main に無いか対応表でない")
        # 評価のコマンドが開く snapshot の項目すべて（両組の `snapshots`・換算の
        # `conversion_snapshots`、単一の実行の `snapshot`・`conversion_snapshot`。Codex 4 巡目）。
        found = sorted(
            {value for key in _SNAPSHOT_KEYS for value in _snapshot_values(data.get(key))}
        )
        if not _snapshot_values(data.get("snapshots")) and not _snapshot_values(
            data.get("snapshot")
        ):
            found = []
        swap = data.get("swap_table")
        swaps: tuple[str, ...] = ()
        if isinstance(swap, dict) and isinstance(swap.get("version_id"), str):
            swaps = (str(swap["version_id"]),)
        if not found:
            raise ToolFailure(f"{path} に snapshots が無い")
        try:
            spreads = experiment_spread_tables(data)
        except SpreadTransferRefused as exc:
            raise ToolFailure(f"{path}: {exc}") from exc
        return _Inputs(tuple(found), swaps, spreads)

    def _mac_data_ready(self, ctx: _Context, card: CardState, version: int) -> bool:
        """Mac のカードの起動の前のデータの検査（D40 §3.6、仮置き 5）。

        当てるのは `place: auto` の振り分けで Mac に固定したカード（場所の記録に決まりの名前が
        あるカード）だけ。`place: mac` で固定したカードと場所の記録の無い古いカードには当てない
        （いまの動き）。その版の実験設定の snapshot とスワップの値の版（AWS のカードと同じ読み方
        `_experiment_inputs`）が、評価のコマンドが読む手元の保存先（`--snapshots` と、その親の下の
        `swap_tables`）にあるかを、名前だけで見る（`_local_data_missing`。中身・値は開かない）。
        幅の表の版は、有無と SHA-256 を見る（D37 §6.5.4）。
        無ければそのカードのツールの失敗（「Mac にデータが無い」。1 回目は次の 1 歩でやり直し、
        続けば止めて問う）で、起動しない。
        """
        if self._aws(card) or self.places.rule_of(card.card_id) is None:
            return True
        try:
            inputs = self._experiment_inputs(ctx, card, version)
        except ToolFailure as exc:
            detail = f"Mac にデータがあるかを確かめられない: {exc}"
        else:
            missing = _local_data_missing(self.paths.snapshots, inputs)
            if not missing:
                return True
            detail = f"Mac にデータが無い（版 {version}: {'、'.join(missing)}）"
        # 止めて問うときは、原因の分かる文（識別子だけ。成績は無い）を問いの背景の後に足す。
        if self._retry_or_stop(ctx, card, "TOOL_FAILURE", detail=detail, appendix=[detail]):
            ctx.notes.append(f"{card.card_id}: ツールの失敗（やり直す）: {detail}")
        return False

    @staticmethod
    def _listing_digest(version_dir: VersionDir) -> str:
        """版のディレクトリの一覧のダイジェスト（物の名前と中身の SHA-256。計算機の係が取ってきた
        中身で確かめる値と同じ。D37 §5.1 の 4・§5.2 の手順 4）。"""
        entries: dict[str, str] = {}
        for info in version_dir.list():
            data = version_dir.read(info.key)
            if data is not None:
                entries[info.key] = _sha(data)
        return listing_digest(entries)

    def _s3_ledger(self) -> bytes:
        """試行台帳の保存先（S3）の正本の中身（宣言が S3 でなければ・無ければ `ToolFailure`）。"""
        source = self.ports.ledger
        if source is None:
            raise ToolFailure(
                "試行台帳の保存先の宣言が S3 でない（AWS のカードは S3 の台帳に書く。D37 §5.7 の"
                "切り替えの手順 (1)）"
            )
        found = source.read()
        if found is None:
            raise ToolFailure("試行台帳の保存先の物が無い（D37 §5.4.4 の L0）")
        return found[0]

    def _cloud_plan(
        self, ctx: _Context, card: CardState, *, job_id: str, kind: str, disk: int, limit: int
    ) -> bool:
        """起こしてよいか（台数・審査の本数・月の費用。D37 §4.6）。費用の上限なら AWS の起動だけの
        止まり（`CLOUD_BUDGET`。D40 §3.3）。全体の停止の間も、その止まりの間も起こさない。"""
        if self._aws_launch_stopped(ctx):
            return False
        cloud = self._cloud()
        others = [record for record in self.jobs.all() if record.job_id != job_id]
        plan = plan_launch(
            others,
            kind=kind,
            disk_gib=disk,
            time_limit_seconds=limit,
            now=ctx.now,
            settings=cloud.settings,
        )
        if plan.blocked_by == "budget":
            self._stop_global(
                ctx,
                "CLOUD_BUDGET",
                f"今月の数え（使った分 ＋ 残りの予約 ＋ 起こす仕事の見込み ＋ 保存先の見込み）"
                f"{plan.month_total:.2f} ドル > 上限 {cloud.settings.monthly_budget_usd:g} ドル",
                card=card.card_id,
                appendix=self._budget_waiting(ctx, card),
            )
        return plan.allowed

    def _budget_waiting(self, ctx: _Context, trigger: CardState) -> list[str]:
        """予算の止まりの問いに足す、起こせずに待っている AWS のカードの一覧（識別子と段だけ。
        D40 の仮置き 7）。この問いを作った時点で、止まりを起こしたカード・起動の順（起動待ち・
        審査・再現の予約）にいる AWS のカード・起こす前の仕事の記録（J0）を持つ AWS のカード。"""
        # 場所の記録を読めないカードは AWS の側に数え、行に「場所の記録を読めない」と添える
        # （この一覧を作るために止まりの問いを失敗させない。D40 §8.7 の D2 a）。
        waiting = {trigger.card_id}
        waiting |= {
            card.card_id
            for card, kind in self._launch_queue(ctx)
            if kind != "final" and self._place(ctx, card) != PLACE_MAC
        }
        waiting |= {
            record.card_id for record in self.jobs.all() if record.state == JobState.J0.name
        }
        lines = ["起こせずに待っている AWS のカード（この問いを作った時点。識別子と段だけ）:"]
        for card in self._ordered(ctx):
            if card.card_id not in waiting or _phase(card) is CardPhase.C14:
                continue
            place = self._place(ctx, card)
            stage = CardPhase[card.phase].value
            if place == PLACE_AWS:
                lines.append(f"- {card.card_id}（{stage}）")
            elif place is None:
                lines.append(f"- {card.card_id}（{stage}・場所の記録を読めない）")
        return lines

    def _cloud_prepare(
        self,
        ctx: _Context,
        card: CardState,
        *,
        job_id: str,
        kind: str,
        version: int,
        attempt: int,
        limit: int,
        estimate: int,
        disk: int,
        argv: Sequence[str],
        version_dir: VersionDir,
        runs: Sequence[str],
        launch_mark: bool,
        commit: str | None = None,
    ) -> JobRecord:
        """起動の印（J0 の記録）・`launch.json`・仕事の書式を置く（何度呼んでも同じ。D37 §5.1 の
        2〜4）。費用はまだ発生しない。`commit` は計算機が取り出すコミット（渡さなければいまの
        `origin/main`。再現だけは元の計算のコミット。D56 §4.3）。"""
        remote = self._remote()
        record = self.jobs.load(job_id)
        # 基準の実験はこの呼び出しで仕事の記録を作るときだけ決める（D45 第18節の仮置き 7）。記録が
        # あって仕事の書式だけが無い仕事（作り直し）には渡さない（この PR より前のコミットの仕事に
        # 版 2 の書式を渡さない）。
        created = record is None
        if record is None:
            rows = (
                start_row_count(self._s3_ledger(), card.experiment, version)
                if kind == "run"
                else None
            )
            record = JobRecord(
                job_id=job_id,
                card_id=card.card_id,
                kind=kind,
                version=version,
                attempt=attempt,
                created_at=format_time(ctx.now),
                commit=commit or ctx.origin,
                time_limit_seconds=limit,
                estimate_seconds=estimate,
                disk_gib=disk,
                argv=list(argv),
                runs=list(runs),
                start_rows_before=rows,
            )
            self.jobs.save(record)  # 起動の印を先に（e3 の照合の材料）
        if record.state != JobState.J0.name:
            return record
        if launch_mark:
            mark = (
                json.dumps({"job_id": job_id, "variant_mode": PARALLEL}, sort_keys=True) + "\n"
            ).encode("utf-8")
            if not version_dir.create("launch.json", mark):
                existing = version_dir.read("launch.json")
                try:
                    owner = json.loads(existing or b"{}").get("job_id")
                except ValueError:
                    owner = None
                if owner != job_id:
                    raise ToolFailure(f"{version_dir.prefix}/launch.json が既にある（ほかの起動）")
        key = job_key(job_id, JOB_FILE)
        if remote.read(key) is not None:
            ctx.cloud_ok = True
            return record  # 仕事の書式は置き済み（作り直さない。一覧のダイジェストを変えない）
        inputs = self._experiment_inputs(ctx, card, version)
        baseline = self._job_baseline(ctx, card, version) if created and kind == "run" else None
        spec = validate_spec(
            JobSpec(
                job_id=job_id,
                kind=kind,
                commit=record.commit,
                argv=tuple(argv),
                output_prefix="",
                version_dir=VersionDirSpec(
                    experiment=card.experiment,
                    version=version,
                    listing_digest=self._listing_digest(version_dir),
                ),
                snapshots=inputs.snapshots,
                swap_tables=inputs.swaps,
                spread_tables=inputs.spreads,
                runs=tuple(runs),
                experiment_bindings=kind == "run",
                time_limit_seconds=limit,
                # 図の段は止めた（D41 §5 の 3、仮置き 20）。項目は計算機の側の読み手との
                # 互換のために残し、偽だけを書く。
                charts=False,
                disk_gib=disk,
                baseline=baseline,
            )
        )
        payload = (json.dumps(job_payload(spec), ensure_ascii=False, indent=2) + "\n").encode()
        if not remote.create(key, payload) and remote.read(key) != payload:
            raise ToolFailure(f"{key} が既にあり、中身が違う")
        ctx.cloud_ok = True
        return record

    def _cloud_fire(self, ctx: _Context, card: CardState, record: JobRecord) -> bool:
        """J0 の仕事の計算機を起こす（e1・e2・e3）。起こした（J1 以降）なら `True`。"""
        if record.state != JobState.J0.name:
            return True
        if card.reasons:
            # カードに未解除の止まりがある間は計算機を起こさない（人間の答えの前に費用を
            # 発生させない。Codex 2 巡目の指摘）。実行中の仕事の印は拾い続ける。
            return False
        cloud = self._cloud()
        if not self._cloud_plan(
            ctx,
            card,
            job_id=record.job_id,
            kind=record.kind,
            disk=record.disk_gib,
            limit=record.time_limit_seconds,
        ):
            return False
        if self._remote().read(job_key(record.job_id, JOB_FILE)) is None:
            raise ToolFailure(f"仕事の書式 jobs/{record.job_id}/{JOB_FILE} が無い")
        if record.note == _LAUNCHING:
            # e3: 前の 1 歩が起こす呼び出しの途中で止まったかもしれない（照合）。目印の計算機が
            # あれば引き取る。無ければ同じ重複よけの値で起こし直す。
            self._apply_job(ctx, record, JobEvent.E3)
            found = cloud.machines.find(record.job_id)
            if found:
                # 起動時刻は最後に起こす呼び出しをした時刻（記録を作った時刻ではない。準備の
                # 70 分の守り e13 と費用の数えの始まり。Codex 6 巡目の指摘）。
                requested = record.launch_requested_at or record.created_at
                self._cloud_adopt(ctx, record, found[0].instance_id, parse_time(requested))
                return True
        settings = cloud.settings
        if settings.research_bucket is None:
            raise ToolFailure("研究の保存先の名前が無い（configs/runner/compute.yaml）")
        record.note = _LAUNCHING
        record.launch_requested_at = format_time(ctx.now)
        self.jobs.save(record)
        request = LaunchRequest(
            job_id=record.job_id,
            commit=record.commit,
            research_bucket=settings.research_bucket,
            disk_gib=record.disk_gib,
            launch_template=settings.launch_template,
        )
        try:
            instance = cloud.machines.launch(request)
        except LaunchRefused as exc:
            record.note = ""
            if exc.denied:
                # AWS の予算の動作で起こす権限が外された（D37 §5.6 の 2 行目）。
                self.jobs.save(record)
                # 範囲は「AWS の起動」（D40 §3.3.1 の末尾）。
                self._stop_global(
                    ctx,
                    "CLOUD_BUDGET",
                    f"計算機を起こす権限が外された: {exc}",
                    card=card.card_id,
                    appendix=self._budget_waiting(ctx, card),
                )
                return False
            self._cloud_launch_failed(ctx, card, record, str(exc))
            return False
        except CloudUnavailable as exc:
            self._cloud_launch_failed(ctx, card, record, str(exc))
            return False
        self._cloud_adopt(ctx, record, instance, ctx.now)
        ctx.cloud_ok = True
        self.events.add(ctx.now, "cloud_launched", card=card.card_id, job=record.job_id)
        return True

    def _cloud_adopt(
        self, ctx: _Context, record: JobRecord, instance: str, launched: datetime
    ) -> None:
        self._apply_job(ctx, record, JobEvent.E1)
        record.instance_id = instance
        record.launched_at = format_time(launched)
        record.deadline_at = format_time(
            launched + timedelta(seconds=window_seconds(record.time_limit_seconds))
        )
        record.launch_failing_since = None
        record.note = ""
        self.jobs.save(record)

    def _cloud_launch_failed(
        self, ctx: _Context, card: CardState, record: JobRecord, detail: str
    ) -> None:
        """e2: 次の 1 歩で起こし直す。1 時間続けばツールの失敗で止めて問う（D37 §5.6）。"""
        self._apply_job(ctx, record, JobEvent.E2)
        since = record.launch_failing_since or format_time(ctx.now)
        record.launch_failing_since = since
        self.jobs.save(record)
        if ctx.now - parse_time(since) > LAUNCH_RETRY_LIMIT:
            record.launch_failing_since = None
            self.jobs.save(record)
            self._stop_card(ctx, card, "TOOL_FAILURE", f"計算機を 1 時間起こせない: {detail}")
            return
        ctx.notes.append(f"{card.card_id}: 計算機を起こせない（次の 1 歩でやり直す）: {detail}")

    def _cloud_observe(self, ctx: _Context, card: CardState, record: JobRecord) -> JobRecord:
        """J1・J2 の仕事の印と計算機の状態を読み、出来事を e4 → e5・e6 → e7 → e13 の順に当てる
        （D37 §5.8 の「1 歩で複数の印を見つけたとき」）。"""
        if record.state not in {JobState.J1.name, JobState.J2.name}:
            return record
        remote = self._remote()
        started = remote.info(job_key(record.job_id, STARTED_FILE)) is not None
        done = remote.read(job_key(record.job_id, DONE_FILE))
        ctx.cloud_ok = True
        if started and record.state == JobState.J1.name:
            self._apply_job(ctx, record, JobEvent.E4)
        if done is not None:
            # 読む項目は `status`・`failures[].kind`・`exit_code`・`timed_out`・`conflicts[].kind`
            # だけ（D37 §5.2.1 の表）。`status` が `failed` なら終了コードが 0 でも失敗。
            self._cloud_marks(ctx, record, parse_done(done, record.job_id))
            return record
        machines = self._cloud().machines.find(record.job_id)
        launched = parse_time(record.launched_at or record.created_at)
        alive = any(machine.alive for machine in machines) or (
            not machines and ctx.now - launched < LAUNCH_GRACE
        )
        if not alive and self._cloud_lost_with_plan(ctx, card, record):
            return record
        if not alive:
            record.ended_at = format_time(ctx.now)
            record.note = "計算機が消えた（done.json が無い）"
            self._apply_job(ctx, record, JobEvent.E7)
            return record
        if record.state == JobState.J1.name and ctx.now - launched > LOST_GRACE:
            # e13: 準備 1 時間 ＋ 10 分を過ぎても準備ができた印が無い（Mac が起きているときの
            # 守り）。
            self._cloud().machines.terminate(m.instance_id for m in machines if m.live)
            record.ended_at = format_time(ctx.now)
            record.note = (
                "準備 1 時間 ＋ 10 分を過ぎても started.json が無い"
                "（Voyager Research Engine が消した）"
            )
            self._apply_job(ctx, record, JobEvent.E13)
        return record

    def _cloud_marks(self, ctx: _Context, record: JobRecord, marks: DoneMarks) -> None:
        """反映し終わった仕事の結果を記録に写す（e5・e6）。"""
        record.status = marks.status
        record.failures = list(marks.failures)
        record.exit_code = marks.exit_code
        record.timed_out = marks.timed_out
        record.conflicts = list(marks.conflicts)
        record.ended_at = format_time(ctx.now)
        self._apply_job(ctx, record, JobEvent.E6 if record.timed_out else JobEvent.E5)

    def _cloud_lost_with_plan(self, ctx: _Context, card: CardState, record: JobRecord) -> bool:
        """`done.json` が無いまま消えた仕事の反映の計画を、正本の一覧と照らす（D37 §5.3.3 の
        2027-01-01 の注記。人間の決定）。計画が無ければ何もせずに `False`（e7・e9 のまま）。

        - すべて済み: 反映し終わりとして、計画に書いてある結果（`done.json` と同じ項目）を採る。
          結果が計画に無い（前の計算機の係）・審査台帳の写しがまだ上がっていないときは、結果を
          決められないので、採らずに `unknown` として止めて問う（run は `RUN_FAILED`、審査は
          `REVIEW_FAILED`）。
        - ほか（途中・手つかず・食い違い・計画を読めない）: 正本を変えずに `VERSION_DIR_CONFLICT`。

        読むのは計画 1 つ・版のディレクトリの一覧と、記録から変わった物の付記だけ（計算機の係が
        反映のときに読む物と同じ範囲）。再現とレポートの仕事は版のディレクトリに反映しないので
        見ない。届かなければ `StoreUnavailable`（記録を変えずに次の 1 歩でやり直す）。

        ここで作る文は公開の issue に出るので、物の名前が入りうる例外の文を書かない。
        """
        if record.kind not in {"run", "review"}:
            return False
        raw = self._remote().read(job_key(record.job_id, REFLECT_PLAN_FILE))
        if raw is None:
            return False
        lost = "計算機が done.json を書く前に消えた"
        target = self._cloud_version_dir(card, record.version)
        try:
            plan, result = agent_plan(raw)
            if plan.prefix != target.prefix:
                raise ValueError("計画の版のディレクトリが違う")
        except ValueError:
            shown = "反映の計画を読めない"
        else:
            try:
                progress = plan_progress(target, plan)
            except StoreUnavailable:
                raise StoreUnavailable(
                    "反映の計画と正本の照らしの途中で、研究の保存先に届かない"
                ) from None
            if progress is PlanProgress.COMPLETE:
                record.note = f"{lost}が、反映の計画はすべて済んでいた"
                self._cloud_marks(ctx, record, self._planned_marks(record, result))
                return True
            shown = f"反映の計画と正本の一覧の照らし: {progress.value}"
        record.note = f"{lost}。{shown}。正本は変えていない"
        marks = DoneMarks(DONE_STATUS_UNKNOWN, (), None, False, ("VERSION_DIR_CONFLICT",))
        self._cloud_marks(ctx, record, marks)
        return True

    def _planned_marks(self, record: JobRecord, result: Mapping[str, Any] | None) -> DoneMarks:
        """反映がすべて済んでいた仕事の結果（決められなければ `unknown`。理由は記録の `note`）。"""
        why = "計画に仕事の結果が書かれていない"
        if result is not None:
            try:
                marks = marks_of(result, f"jobs/{record.job_id}/{REFLECT_PLAN_FILE} の result")
            except ToolFailure as exc:
                why = str(exc)
            else:
                copied = (
                    record.kind != "review"
                    or self._remote().info(job_key(record.job_id, REVIEW_COPY)) is not None
                )
                if marks.exit_code is not None and copied:
                    return marks
                why = "終了コードが無い" if copied else "審査台帳の写しが上がっていない"
        record.note += f"。結果を決められないので採らない（{why}）"
        return DoneMarks(DONE_STATUS_UNKNOWN, (), None, False, ())

    def _cloud_launch_run(self, ctx: _Context, card: CardState) -> None:
        """探索の run を外の仕事にする（D37 §5.1。起動の前の検査は仮置き 46）。"""
        run = card.run or {}
        retry_after = run.get("retry_after")
        if retry_after and ctx.now < parse_time(str(retry_after)):
            return
        prereg = card.prereg_commits.get(str(card.version))
        if prereg and not self.ports.git.is_ancestor_checked(prereg, ctx.origin):
            return  # 使うコミット（origin/main）が事前登録の merge を含むまで待つ
        if self.ports.ledger is None:
            self._tool_failure(ctx, card, "試行台帳の保存先の宣言が S3 でない（D37 §5.7 の (1)）")
            return
        trials = int(card.trial_counts.get(str(card.version), 1))
        attempt = int(run.get("attempt", 1)) if run.get("version") == card.version else 1
        job_id = job_id_for(card.card_id, "run", card.version, attempt)
        record = self.jobs.load(job_id)
        if record is None:
            # 1 台の計算機の中で 2 つの子に分けて並列に実行する（m7i.xlarge は 16 GiB で、要る
            # 空きメモリ 4.9 GiB（D67 §3.5）に足りる。本 PR の仮置き）。上限は見積りの 2 倍、上限で
            # 消えた版の再実行は「前の上限 ＋ 見積り 1 倍」（D37 の仮置き 36・37）。
            estimate = estimate_seconds(trials, mode=PARALLEL)
            limit = _first_run_limit(trials)
            previous = (
                self.jobs.load(job_id_for(card.card_id, "run", card.version, attempt - 1))
                if attempt > 1
                else None
            )
            if previous is not None and previous.timed_out:
                limit = previous.time_limit_seconds + estimate
            disk = _cloud_disk(trials)
            if not self._cloud_plan(ctx, card, job_id=job_id, kind="run", disk=disk, limit=limit):
                return
            self._require_cloud_spread_tables(ctx, card, card.version)
        else:
            estimate = record.estimate_seconds
            limit = record.time_limit_seconds
            disk = record.disk_gib
        version_dir = self.paths.version_dir(card.experiment, card.version)
        if not (run.get("launching_at") and run.get("job_id") == job_id):
            card.run = {
                "version": card.version,
                "attempt": attempt,
                "version_dir": str(version_dir),
                "launched_at": None,
                "launching_at": format_time(ctx.now),
                "launch_commit": ctx.origin,
                "paused_since": None,
                "paused_seconds": 0,
                "estimate_seconds": estimate,
                "limit_seconds": limit,
                "slots": 0,
                "mode": PARALLEL,
                "run_pid": None,
                "finished": False,
                "job_id": job_id,
            }
            self.store.save_card(card)
        record = self._cloud_prepare(
            ctx,
            card,
            job_id=job_id,
            kind="run",
            version=card.version,
            attempt=attempt,
            limit=limit,
            estimate=estimate,
            disk=disk,
            argv=(
                "experiment",
                "run",
                "--experiment",
                experiment_path(card.experiment, card.version),
                "--snapshots",
                "{snapshots}",
                "--out",
                "{out}",
                "--repo-root",
                "{repo}",
                MODE_ARGUMENT,
                PARALLEL,
            ),
            version_dir=self._run_dir(card),
            runs=(),
            launch_mark=True,
        )
        if self._cloud_fire(ctx, card, record):
            self._adopt_run(card)

    def _cloud_run_poll(self, ctx: _Context, card: CardState) -> None:
        """C4 の AWS の run（D37 §5.8 の J1〜J4 と e8・e9）。"""
        record = self._run_job(card)
        if record is None:
            self._tool_failure(ctx, card, "外の仕事の記録が無い")
            return
        record = self._cloud_observe(ctx, card, record)
        state = record.state_enum
        if state is JobState.J3:
            self._cloud_run_result(ctx, card, record)
        elif state is JobState.J4:
            self._cloud_run_lost(ctx, card, record)
        elif state is JobState.J5:
            self._tool_failure(ctx, card, f"外の仕事 {record.job_id} は拾い終わっている")

    def _cloud_stop_finished(
        self, ctx: _Context, card: CardState, identifier: str, record: JobRecord
    ) -> None:
        """終わった run を停止に残す（`RUN_ARTIFACT_CONFLICT`・`VERSION_DIR_CONFLICT`）。"""
        (card.run or {})["finished"] = True
        card.return_phase = CardPhase.C3.name
        card.phase = CardPhase.C13.name
        detail = f"外の仕事 {record.job_id}"
        self._stop_card(ctx, card, identifier, detail, appendix=_lost_lines(record))
        if record.status == DONE_STATUS_UNKNOWN:
            # 反映の途中で消えた run の台帳の行（開始の行など）も、e9 と同じく git に入れる。
            self._request_exec(ctx, card, "ledger")

    def _cloud_run_result(self, ctx: _Context, card: CardState, record: JobRecord) -> None:
        """e8: `done.json` と版のディレクトリの終了の印を読み、いまの終わりの拾い方へ。"""
        conflict = _conflict_of(record)
        if conflict is not None:
            self._cloud_stop_finished(ctx, card, conflict, record)
        elif record.timed_out:
            # 問いの背景に「時間の上限で消した」と上限の値を書く（D37 §5.5。再実行の上限は
            # 前の上限 ＋ 見積り 1 倍。仮置き 37）。
            text = (
                f"時間の上限で消した（上限 {record.time_limit_seconds} 秒。外の仕事 "
                f"{record.job_id}）。同じ版の再実行の上限は "
                f"{record.time_limit_seconds + record.estimate_seconds} 秒"
            )
            self._run_failed(ctx, card, text, appendix=(text,))
        elif record.failed:
            # 計算機の係が結果を上げきれずに失敗として終わった（`done.json` の `status` が
            # `failed`）: 終了コードが 0 でも run の失敗（D37 §5.2.1 の 16）。
            text = _cloud_failed_text(record)
            self._run_failed(ctx, card, text, appendix=(text,))
        else:
            self._run_finished(ctx, card, 1 if record.exit_code is None else record.exit_code)
        self._apply_job(ctx, record, JobEvent.E8)

    def _cloud_run_lost(self, ctx: _Context, card: CardState, record: JobRecord) -> None:
        """e9: S3 の台帳にこの実行の開始の行があれば `RUN_FAILED`、無ければ `TOOL_FAILURE`
        （1 回やり直し）。"""
        rows = start_row_count(self._s3_ledger(), card.experiment, record.version)
        if rows > int(record.start_rows_before or 0):
            self._run_failed(ctx, card, f"{record.note}（外の仕事 {record.job_id}）")
        else:
            (card.run or {})["finished"] = True
            self._move_attempt(card)
            card.phase = CardPhase.C3.name
            self._retry_or_stop(ctx, card, "TOOL_FAILURE", key="cloud_lost:run")
        self._apply_job(ctx, record, JobEvent.E9)

    def _cloud_spawn(
        self,
        ctx: _Context,
        card: CardState,
        name: str,
        *,
        kind: str,
        version: int,
        trials: int,
        limit: int,
        estimate: int,
        argv: Sequence[str],
        runs: Sequence[str],
        marks: Mapping[str, Any] | None = None,
        reservation: str | None = None,
        commit: str | None = None,
    ) -> bool:
        """審査・再現・関門のレポートを外の仕事にする（`_spawn` の代わり）。起動の印を書いたら
        `True`（予約 `reservation` はその印と同じ保存で外す）。台数・費用で起こせなければ何も
        書かずに `False`。"""
        attempt = int(card.retries.get(f"spawn:{name}", 0)) + 1
        job_id = job_id_for(card.card_id, kind, version, attempt)
        disk = _cloud_disk(trials)
        if not self._cloud_plan(ctx, card, job_id=job_id, kind=kind, disk=disk, limit=limit):
            return False
        self._require_cloud_spread_tables(ctx, card, version)
        card.retries[f"spawn:{name}"] = attempt
        state_dir = self.paths.proc_dir(card.card_id, name, attempt)
        if state_dir.exists():
            shutil.rmtree(state_dir)
        state_dir.mkdir(parents=True)
        card.procs[name] = {
            "attempt": attempt,
            "started_at": format_time(ctx.now),
            "slots": 0,
            "state_dir": str(state_dir),
            "pid": None,
            "job_id": job_id,
            **dict(marks or {}),
        }
        if reservation is not None and reservation in card.reservations:
            card.reservations.remove(reservation)
        self.store.save_card(card)
        record = self._cloud_prepare(
            ctx,
            card,
            job_id=job_id,
            kind=kind,
            version=version,
            attempt=attempt,
            limit=limit,
            estimate=estimate,
            disk=disk,
            argv=argv,
            version_dir=self._cloud_version_dir(card, version),
            runs=runs,
            launch_mark=False,
            commit=commit,
        )
        self._cloud_fire(ctx, card, record)
        return True

    def _cloud_version_dir(self, card: CardState, version: int) -> VersionDir:
        """その仕事の版の版のディレクトリ（いまの run のパスではなく、指定した版から組み立てる。
        関門のレポートは全版を、再現は版 1 を取ってくる。Codex 2 巡目の指摘）。"""
        return self.stores.version_dir(card.card_id, card.experiment, version)

    def _cloud_runs(self, card: CardState, version: int) -> tuple[str, ...]:
        """元の版の run の識別子（審査・再現・レポートの計算機が取ってくる。D37 §5.2 の手順 4）。"""
        try:
            return self.ports.evaluation.run_ids(
                self._working_dir(self._cloud_version_dir(card, version))
            )
        except RunIdsUnreadable as exc:
            raise ToolFailure(f"版 {version} の run の識別子を読めない: {exc}") from exc

    def _launch_cloud(self, ctx: _Context, card: CardState, kind: str) -> None:
        if kind == "run":
            self._cloud_launch_run(ctx, card)
        elif kind == "review":
            self._cloud_launch_review(ctx, card)
        elif kind == "reproduce":
            self._cloud_launch_reproduce(ctx, card)
        else:
            # 最終検証は外の仕事にしない（Mac で実行する。決定 14。`_schedule` が Mac の道で
            # `_launch_final` を呼ぶ）。
            raise ValueError(f"外の仕事にしない処理: {kind}")

    def _cloud_launch_review(self, ctx: _Context, card: CardState) -> None:
        if self.ports.evaluation.declaration_required():
            card.reservations.remove("review")
            self._stop_card(ctx, card, "REVIEW_NEEDS_DECLARATION")
            return
        # その版の台帳の行が origin/main に入っていて（D37 の仮置き 46）、実行用の worktree の
        # 審査台帳が origin/main と同じ（計算機の写しの末尾に足した行だけを戻すため。
        # 仮置き 45）ときに起こす。実行用の worktree は、いまの起動の前の検査と同じ安全な早送り
        # （未コミットの台帳の行・送信の途中・Mac の実行中の run の差分を守る）で origin/main に
        # 合わせる（Voyager Research Engine の外で審査台帳の行が main に入っても待ち続けない。
        # Codex 5 巡目の指摘）。
        if card.exec_requests or not self._exec_ready(ctx):
            return
        if self._view(ctx).read(REVIEW_LEDGER) != self._exec_file(REVIEW_LEDGER):
            return
        eid, execution = self._execution(card)
        trials = int(card.trial_counts.get(str(card.version), 1))
        # 審査の時間の上限は順番の 1 試行の見積りの 2 倍（審査は選んだ 1 つの試行を検証の区間
        # ごとに実行し直す。本 PR の仮置き）。
        estimate = estimate_seconds(1, mode=SERIAL)
        self._cloud_spawn(
            ctx,
            card,
            "review",
            kind="review",
            version=card.version,
            trials=trials,
            limit=2 * estimate,
            estimate=estimate,
            argv=(
                "experiment",
                "review",
                "--experiment-id",
                eid,
                "--execution",
                str(execution),
                "--repo-root",
                "{repo}",
                "--experiment-dir",
                f"{{out}}/{version_prefix(card.experiment, card.version)}",
                "--snapshots",
                "{snapshots}",
                "--out",
                "{out}",
            ),
            runs=self._cloud_runs(card, card.version),
            marks={"prior_rows": review_row_count(self._exec_file(REVIEW_LEDGER), eid, execution)},
            reservation="review",
        )

    def _cloud_launch_reproduce(self, ctx: _Context, card: CardState) -> None:
        retry_after = card.checks.get("repro_retry_after")
        if retry_after and ctx.now < parse_time(str(retry_after)):
            return
        trials = int(card.trial_counts.get("1", 1))
        estimate = estimate_seconds(trials, mode=PARALLEL)
        attempt = int(card.retries.get("spawn:reproduce", 0)) + 1
        if not self._cloud_plan(
            ctx,
            card,
            job_id=job_id_for(card.card_id, "reproduce", 1, attempt),
            kind="reproduce",
            disk=_cloud_disk(trials),
            limit=2 * estimate,
        ):
            return  # 台数・費用の空きを待つ間は、起動の前の検査をしない
        commit = self._repro_commit(ctx, card)
        if commit is None:
            return
        base = repro_prefix(card.experiment, 1)
        names = [info.key.removeprefix(f"{base}/") for info in self._remote().list(base)]
        out = "/".join(part for part in (base, next_out(names)) if part)
        if self._cloud_spawn(
            ctx,
            card,
            "reproduce",
            kind="reproduce",
            version=1,
            trials=trials,
            limit=2 * estimate,
            estimate=estimate,
            argv=(
                "experiment",
                "reproduce",
                "--experiment-dir",
                f"{{out}}/{version_prefix(card.experiment, 1)}",
                "--snapshots",
                "{snapshots}",
                "--out",
                f"{{out}}/{out}",
                "--repo-root",
                "{repo}",
                MODE_ARGUMENT,
                PARALLEL,
            ),
            runs=self._cloud_runs(card, 1),
            reservation="reproduce",
            commit=commit,
        ):
            card.checks.pop("repro_retry_after", None)

    def _cloud_reports(self, ctx: _Context, card: CardState) -> dict[str, int] | None:
        """関門の項目 3: 全版のレポートの作り直しの外の仕事の終了コード（そろうまで `None`）。"""
        codes: dict[str, int] = {}
        waiting = False
        for version in range(1, card.version + 1):
            name = f"{_REPORT_PROC}{version}"
            proc = card.procs.get(name)
            if proc is None:
                waiting = True
                if not card.exec_requests:
                    self._cloud_spawn(
                        ctx,
                        card,
                        name,
                        kind="report",
                        version=version,
                        trials=int(card.trial_counts.get(str(version), 1)),
                        limit=REPORT_LIMIT_SECONDS,
                        estimate=REPORT_LIMIT_SECONDS // 2,
                        argv=(
                            "experiment",
                            "report",
                            "--experiment-dir",
                            f"{{out}}/{version_prefix(card.experiment, version)}",
                            "--repo-root",
                            "{repo}",
                        ),
                        runs=self._cloud_runs(card, version),
                    )
                continue
            code = self._proc_exit(ctx, proc)
            if code is None:
                if self._proc_alive(ctx, proc):
                    waiting = True
                    continue
                card.procs.pop(name, None)
                if self._retry_or_stop(ctx, card, "TOOL_FAILURE", key=f"cloud_lost:{name}"):
                    waiting = True
                    continue
                return None
            codes[str(version)] = code
        return None if waiting else codes

    def _cloud_poll_procs(self, ctx: _Context, card: CardState) -> None:
        """AWS のカードの外の仕事（審査・再現・レポート）の印を読む（D37 §5.8）。終わった仕事は
        終了コード（時間の上限なら 124）を処理の状態のディレクトリに書く。失われた仕事は書かない
        （いまの「プロセスが消えた」の扱いになる）。失敗で終わった審査は止めて問い、計算機の係が
        失敗として終わった再現・レポートはツールの失敗にする（どちらも終了コードを書かない。
        D37 §5.8.1）。"""
        for name, proc in list(card.procs.items()):
            job_id = proc.get("job_id")
            if not job_id or self._proc_exit(ctx, proc) is not None:
                continue
            record = self.jobs.load(str(job_id))
            if record is None:
                continue
            if record.state == JobState.J0.name:
                if self._remote().read(job_key(record.job_id, JOB_FILE)) is None:
                    if not record.argv:
                        record.note = "仕事の書式を置く前に止まった（書式の材料が無い）"
                        self._apply_job(ctx, record, JobEvent.E10)  # 起こさずに終わる
                        continue
                    # 書式を置く前に届かなくなった: 記録の材料で置き直す（届かなければ 6 時間の
                    # 待ち。失われた仕事のやり直しの回数は使わない。Codex 3 巡目の指摘）。
                    record = self._cloud_prepare(
                        ctx,
                        card,
                        job_id=record.job_id,
                        kind=record.kind,
                        version=record.version,
                        attempt=record.attempt,
                        limit=record.time_limit_seconds,
                        estimate=record.estimate_seconds,
                        disk=record.disk_gib,
                        argv=record.argv,
                        version_dir=self._cloud_version_dir(card, record.version),
                        runs=record.runs,
                        launch_mark=False,
                    )
                self._cloud_fire(ctx, card, record)
                continue
            record = self._cloud_observe(ctx, card, record)
            if name == "reproduce" and _finished(card):
                # 終わったカードの再現は、終わりを拾わず、値も段も変えない（D56 §5.7 の表の下の
                # 文）。仕事の記録（計算機の見張り）だけを進める。
                continue
            if record.state == JobState.J3.name:
                conflict = _conflict_of(record)
                if conflict is not None:
                    # 再現の仕事の版のフォルダの食い違いだけに印を付け、答え 3「1 回目の再現の結果を
                    # 採って続ける」を出す（D37 §5.3.8 の確認 3）。
                    repro = record.kind == "reproduce" and conflict == "VERSION_DIR_CONFLICT"
                    self._stop_card(
                        ctx,
                        card,
                        conflict,
                        f"外の仕事 {record.job_id}（{name}）",
                        appendix=_lost_lines(record),
                        variant=REPRO_CONFLICT if repro else None,
                    )
                    self._apply_job(ctx, record, JobEvent.E8)
                    continue
                if record.kind == "review":
                    added = self._cloud_review_ledger(ctx, card, record)
                    if added is None or self._cloud_review_failed(ctx, card, name, record, added):
                        self._apply_job(ctx, record, JobEvent.E8)
                        continue
                elif record.failed and not record.timed_out:
                    # 再現・関門のレポートの計算機の係が失敗として終わった: ツールの失敗（1 回やり
                    # 直し、だめなら止めて問う）。再現の不一致・関門の不合格とは分ける（人間の
                    # 決定 2026-12-07。D37 §5.8.1 の 26）。再現は、終了コードを書かずに終わった
                    # 仕事として、この後の `_poll_repro` が読む（D56 §5.7 の行 11）。
                    if name == "reproduce":
                        ctx.notes.append(f"{card.card_id}: {_cloud_failed_text(record)}（{name}）")
                    else:
                        self._cloud_job_failed(ctx, card, name, record)
                    self._apply_job(ctx, record, JobEvent.E8)
                    continue
                code = 1 if record.exit_code is None else record.exit_code
                if record.timed_out:
                    code = EXIT_TIMED_OUT
                (Path(str(proc["state_dir"])) / "exit_code.txt").write_text(
                    f"{code}\n", encoding="utf-8"
                )
                self._apply_job(ctx, record, JobEvent.E8)
            elif record.state == JobState.J4.name:
                self._apply_job(ctx, record, JobEvent.E9)

    def _cloud_review_ledger(self, ctx: _Context, card: CardState, record: JobRecord) -> int | None:
        """審査台帳の写しを、末尾に足しただけと確かめて実行用の worktree に戻す（D37 の仮置き 45）。
        戻した行の数を返す（写しが無い・足した行が無ければ 0）。末尾に足しただけでなければ
        `LEDGER_CHECK_FAILED` で止めて `None`。"""
        copied = self._remote().read(job_key(record.job_id, REVIEW_COPY))
        if copied is None:
            return 0  # 行を書かなかった（`_c10_review` が台帳で結果の有無を見る）
        local = self._exec_file(REVIEW_LEDGER) or b""
        if not copied.startswith(local) or (copied and not copied.endswith(b"\n")):
            self._stop_card(
                ctx,
                card,
                "LEDGER_CHECK_FAILED",
                f"審査台帳の写しが末尾に足しただけでない（外の仕事 {record.job_id}）",
            )
            return None
        if len(copied) > len(local):
            _write_bytes(self.paths.exec_worktree / REVIEW_LEDGER, copied)
        return len(copied.splitlines()) - len(local.splitlines())

    def _cloud_review_failed(
        self, ctx: _Context, card: CardState, name: str, record: JobRecord, added: int
    ) -> bool:
        """審査の仕事が失敗で終わったか（時間の上限・計算機の係の `status` が `failed`・結果の
        0・7・8 以外の終了コード）。失敗なら、戻した審査台帳の行を実行記録の PR でコミットさせ
        （行は消さない）、自動のやり直しをせずに `REVIEW_FAILED` で止めて問い、`True` を返す
        （人間の決定 2026-12-07。D37 §5.8.1 の「審査の仕事が失敗で終わったとき」）。"""
        code = 1 if record.exit_code is None else record.exit_code
        if record.timed_out:
            text = (
                f"時間の上限で消した（上限 {record.time_limit_seconds} 秒。"
                f"外の仕事 {record.job_id}）"
            )
        elif record.failed:
            text = _cloud_failed_text(record)
        elif code not in _REVIEW_CODES:
            text = f"審査のコマンドの終了コード {code}（外の仕事 {record.job_id}）"
        else:
            return False
        lines = [text]
        if added:
            # 計算機が書き足した審査台帳の行は、いまの実行記録の流れ（台帳の検査 → コミット →
            # 定型 PR）で main に入れる（新しい待ち方は作らない）。
            self._request_exec(ctx, card, "ledger")
            lines.append(
                f"計算機が審査台帳に書き足した {added} 行は手元に戻し、実行記録の PR でコミットする"
                "（行は消さない。審査をやり直すのは、その PR が入った後）"
            )
        card.procs.pop(name, None)
        self._stop_card(ctx, card, "REVIEW_FAILED", f"{name}: {text}", appendix=tuple(lines))
        return True

    def _cloud_job_failed(
        self, ctx: _Context, card: CardState, name: str, record: JobRecord
    ) -> None:
        """関門のレポートの計算機の係が失敗として終わった（`status` が `failed`）: ツールの失敗の型
        （1 回目は同じ仕事を新しい試みで起こし直し、2 回目は `TOOL_FAILURE` で止めて問う）。やり直し
        の回数は、失われた仕事と同じ数え（`cloud_lost:<処理>`）。問いの issue を書けなければ、起動の
        印を消さずに次の 1 歩でやり直す。"""
        text = _cloud_failed_text(record)
        ctx.notes.append(f"{card.card_id}: {text}（{name}）")
        self._retry_or_stop(
            ctx, card, "TOOL_FAILURE", key=f"cloud_lost:{name}", detail=f"{name}: {text}"
        )
        card.procs.pop(name, None)

    def _cloud_end(self, card: CardState) -> bool:
        """e10: そのカードの外の仕事を終える（起こす前は起こさない、実行中なら計算機を消す）。
        すべて終えたら `True`。届かなければ `CloudUnavailable`。"""
        records = [
            record for record in self.jobs.of_card(card.card_id) if record.state != JobState.J5.name
        ]
        if not records:
            return True
        cloud = self._cloud()
        now = self.ports.clock.now()
        for record in records:
            launching = record.state == JobState.J0.name and record.note == _LAUNCHING
            if record.state in {JobState.J1.name, JobState.J2.name} or launching:
                # 起こす呼び出しの途中で止まった J0 も、目印の計算機があれば消す（e3 と同じ照合）。
                record.ending = True
                self.jobs.save(record)
                live = [m.instance_id for m in cloud.machines.find(record.job_id) if m.live]
                cloud.machines.terminate(live)
                record.ended_at = record.ended_at or format_time(now)
            record.ending = False
            step = transition(record.state_enum, JobEvent.E10)
            if step.to is not None:
                record.state = step.to.name
            self.jobs.save(record)
        return True

    # --- 取り残しの計算機の検査（D37 §5.6・§7、仮置き 28。D37 の実装 PR 7） -------------------

    def _cloud_strays(self, ctx: _Context) -> None:
        """1 歩ごとに、目印の計算機の一覧と外の仕事の記録を突き合わせる（AWS の口があるときだけ）。

        記録にあり、仕事が終わったか捨てた（J3〜J5）のにまだ終わっていない計算機は消す。記録に
        無い目印の計算機は消さず、答えを求めない知らせの issue に 1 回だけ書く（止まらない）。
        記録にあって起こす前〜実行中（J0〜J2）の計算機は、いまの拾い方に任せる。届かなければ
        知らせだけ残して次の 1 歩でやり直す（カードの段ではないので 6 時間の時計を進めない）。
        """
        cloud = self.ports.cloud
        if cloud is None:
            return
        try:
            machines = cloud.machines.tagged()
        except CloudUnavailable as exc:
            ctx.notes.append(f"取り残しの計算機を確かめられない（次の 1 歩でやり直す）: {exc}")
            return
        strays = find_strays(machines, self.jobs.all())
        if strays.finished:
            ids = [machine.instance_id for machine in strays.finished]
            try:
                cloud.machines.terminate(ids)
            except CloudUnavailable as exc:
                ctx.notes.append(f"取り残しの計算機を消せない（次の 1 歩でやり直す）: {exc}")
            else:
                self.events.add(ctx.now, "cloud_stray_terminated", machines=ids)
                ctx.notes.append(f"終わった仕事の計算機が残っていたので消した: {', '.join(ids)}")
        log = StrayLog(self.paths.cloud_dir)
        known = log.notified
        live = {machine.instance_id for machine in machines if machine.live}
        new = [machine for machine in strays.unknown if machine.instance_id not in known]
        if not new:
            if known - live:
                log.save(issue=log.issue, notified=known & live)  # 消えた計算機は記録から外す
            return
        lines = [
            stray_line(
                instance=machine.instance_id,
                state=machine.state,
                job=machine.job_id,
                at=format_time(ctx.now),
            )
            for machine in new
        ]
        issue = log.issue
        if issue is not None and issue in self.ports.github.open_issues(STRAY_TITLE):
            self.ports.github.comment(issue, "\n".join(lines))
        else:
            issue = self._create_issue(
                title=STRAY_TITLE, body=stray_body(lines), label=NOTICE_LABEL
            )
        log.save(
            issue=issue,
            notified=(known & live) | {machine.instance_id for machine in new},
        )
        self.events.add(
            ctx.now, "cloud_stray_noticed", machines=[machine.instance_id for machine in new]
        )
        ctx.notes.append(
            f"Voyager Research Engine の記録に無い AWS の計算機を知らせた（消さない）: {len(new)} "
            f"台（issue #{issue}）"
        )

    # --- 試行台帳の S3 の正本を git に写す（D37 §5.4.3、仮置き 20・21・50） ----------------------

    @property
    def _mirror_path(self) -> Path:
        return self.paths.cloud_dir / "ledger_mirror.json"

    def _ledger_mirror_broken(self) -> bool:
        try:
            data = json.loads(self._mirror_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and data.get("broken") is True

    def _ledger_mirror(self, ctx: _Context) -> None:
        """S3 の台帳の物の ETag が変わっていれば取ってきて、実行用の worktree の台帳がその先頭の
        部分とバイトで同じことを確かめてから置き換える（増えるのは末尾の行だけ）。
        コミットと定型 PR はいまの段 4 の流れ（`_exec_flow`）が行う。台帳の宣言が手元のファイルなら
        何もしない。"""
        source = self.ports.ledger
        if source is None or ctx.state.exec_sending is not None or not self._ledger_quiet():
            return
        try:
            mark = json.loads(self._mirror_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            mark = {}
        try:
            etag = source.etag()
            if etag is not None and etag == mark.get("etag") and not mark.get("broken"):
                return
            found = source.read()
        except CloudUnavailable as exc:
            ctx.notes.append(f"試行台帳の保存先に届かない（次の 1 歩でやり直す）: {exc}")
            return
        local = self._exec_file(TRIAL_LEDGER) or b""
        if found is None:
            problem = "試行台帳の保存先の物が無い（D37 §5.4.4 の L0）"
        elif not found[0].startswith(local):
            problem = "S3 の台帳の先頭の部分が実行用の worktree の台帳と違う（D37 の仮置き 21）"
        elif found[0] and not found[0].endswith(b"\n"):
            problem = "S3 の台帳の末尾が行の終わりでない"
        else:
            problem = ""
        if found is None or problem:
            write_json(self._mirror_path, {"etag": None, "broken": True})
            self._stop_global(ctx, "LEDGER_CHECK_FAILED", problem)
            return
        data, etag = found
        if len(data) > len(local):
            _write_bytes(self.paths.exec_worktree / TRIAL_LEDGER, data)
            ctx.notes.append("S3 の台帳の新しい行を実行用の worktree に写した")
            # 開始の行も早く git に入れる（D37 の仮置き 20）: 実行中の run があり、実行記録の
            # 流れが空いていれば、いまの起動の前の検査と同じく「台帳の行だけ」の実行記録を頼む
            # （D25 §4.4 の (ii)〜(iv)）。
            running = [card for card in self._ordered(ctx) if _phase(card) is CardPhase.C4]
            state = ctx.state
            if running and state.exec_pr is None and not state.exec_queue:
                self._request_exec(ctx, running[0], "ledger")
        write_json(self._mirror_path, {"etag": etag, "broken": False})

    # --- ディスクの片づけ（決定 147、D32 の決定 1〜6・10〜19、仮置き 2〜4・17〜23） -------------
    #
    # 経路は 3 つ（D32 §5.1）。どれも保存先ごとの記録（`checks.deleted_places`・`kept_places`）と
    # 消し方の守り（`disk.scan_place`）と消した一覧（`runs/runner/deleted/`）を共にする。
    # (1) 終わったカードのうち、候補でないもの全部の全版（1 歩ごと・空きに関係なく・1 歩に 1 つの
    #     保存先。D70-1 = A で、関門を通らずに終わったカードなどにも広げた）。
    # (2) 下限の手前の削除（起動の前に空きが足りないとき。審査が「進めない」と分かったカードだけ）。
    # (3) 再現の一致の直後の、再現の出力の `runs/`（照合の報告は残す）。

    def _finished_not_candidate(self, ctx: _Context, card: CardState) -> bool:
        """経路 (1) の条件の (1)〜(3)（D32 §3.2、D70 §3.1）: 候補でない終わり（`_tidy_target`）・
        未解除の理由が 0 件で一巡の報告の PR が残っていない（`_settled`）・一巡の記録が main に
        入った（`_recorded_on_main`。PR がそもそも作られなかったカードは消さない）。"""
        if not (
            self._settled(card)
            and card.phase == CardPhase.C14.name
            and self._recorded_on_main(ctx, card) is True
        ):
            return False
        target = self._tidy_target(card)
        if target is None:
            note = (
                f"{card.card_id}: 審査台帳が無いか読めない行があり、候補でないことを確かめられない"
                "ので、出力を消さずに待つ"
            )
            if note not in ctx.notes:
                ctx.notes.append(note)
        return target is True

    def _tidy_target(self, card: CardState) -> bool | None:
        """候補でない終わりか（D70-1 = A）: 終わりの段に着いたカードのうち、採用審査が「進める」
        でないもの全部。比較の基準の試みは入らない。カードが C14 に入った後は変わらない。

        審査が台帳に「進める」の行を書いた後、結果を状態に写す前に人間がカードを終えると、状態には
        結果が残らない。そのカードも候補として残す（審査台帳の行を見る）。状態の結果が「進めない」で
        ないのに審査台帳を読めなければ `None`（候補でないと確かめられない。消さずに待つ。
        D70 §4.2、仮決定 22）。"""
        return tidy_target(card, lambda: self._exec_file(REVIEW_LEDGER))

    @staticmethod
    def _settled(card: CardState) -> bool:
        """未解除の理由が 0 件で、待っている PR・送信待ち・終える途中の印が無いか。"""
        return settled(card)

    def _recorded_on_main(self, ctx: _Context, card: CardState) -> bool | None:
        """一巡の記録が main に入ったか（D70 §3.1）: カードを `done/` に移す PR（一巡の報告の PR を
        含む）が書く 2 つのファイル、`done/<カード>.yaml` と終わり方の記録
        `done/<カード>.outcome.yaml` が、どちらも `origin/main` にあるか。ファイルの名前だけを見る。
        一覧を読めなければ `None`（確かめられない。消さない）。"""
        if ctx.origin not in ctx.done_files:
            try:
                found = frozenset(self._view(ctx).list(f"{HYPOTHESES_DIR}/done/"))
            except (ToolFailure, GitError, OSError, UnicodeDecodeError) as exc:
                # 実物の `GitSnapshot.list` は、git の失敗を `GitError` で返す。
                ctx.notes.append(f"main の done/ の一覧を読めないので、片づけを待つ: {exc}")
                ctx.done_files[ctx.origin] = None
            else:
                ctx.done_files[ctx.origin] = found
        files = ctx.done_files[ctx.origin]
        if files is None:
            return None
        return recorded_in(files, card.card_id)

    def _cleanable(self, ctx: _Context, card: CardState, *, low_disk: bool) -> list[int]:
        """そのカードで片づけてよい版。経路 (1) の条件がそろえば全版（決定 1・2、D70-1）。下限の手前
        （`low_disk`。経路 (2)）は、関門を通り審査が「進めない」と分かったカードだけで、終わって
        いなければ最後でない版と、判定が「満たす」でない最後の版（D25 §4.5 の 2、決定 17・18。
        D70 は変えない）。候補のカード・審査の結果がまだ出ていないカードは空（決定 17・18）。場所の
        記録を読めないカードも空（消さない側。D40 §8.7 の D2 a）。"""
        if not _EXPERIMENT_NAME.fullmatch(card.experiment or "") or card.version < 1:
            return []
        place = self._place(ctx, card)
        if place is None:
            return []
        if place == PLACE_AWS:
            # AWS のカードの run の詳細は研究の保存先（S3）にある。経路 (1) だけを同じ条件で S3 に
            # 当てる（D37 の仮置き 33。実装 PR 7）。経路 (2) は Mac の空きのための削除なので当てない
            # （S3 を消しても Mac の空きは増えない。D37 §4.3「Mac の空きの確かめは Mac で走らせる
            # 仕事にだけ」）。
            if not low_disk and self._finished_not_candidate(ctx, card):
                return list(range(1, card.version + 1))
            return []
        past_review = bool(card.checks.get("gate_passed")) and card.review == "NOT_ADVANCE"
        if (not low_disk or past_review) and self._finished_not_candidate(ctx, card):
            return list(range(1, card.version + 1))
        if low_disk and past_review:
            versions = list(range(1, card.version))
            if self._cannot_enter_review(card):
                versions.append(card.version)
            return versions
        return []

    def _run_index(self, ctx: _Context) -> dict[tuple[str, int], tuple[str, ...] | None] | None:
        """すべての版のディレクトリ（`runs/experiments/*/v<版>/` と、Voyager Research Engine の
        カードの版）の run の識別子。読めない版は `None`。`runs/experiments/` の一覧を読めなければ
        全体が `None`。"""
        if ctx.run_index is not None:
            return ctx.run_index
        dirs: dict[tuple[str, int], Path] = {}
        root = self.paths.repo / "runs" / "experiments"
        try:
            experiments = sorted(root.iterdir()) if root.exists() else []
            for experiment in experiments:
                if not experiment.is_dir():
                    continue
                for child in sorted(experiment.iterdir()):
                    found = re.fullmatch(r"v([1-9][0-9]*)", child.name)
                    if found is not None and child.is_dir():
                        dirs[(experiment.name, int(found.group(1)))] = child
        except OSError:
            return None
        for card in ctx.cards.values():
            if _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
                for version in range(1, card.version + 1):
                    key = (card.experiment, version)
                    dirs.setdefault(key, self.paths.version_dir(card.experiment, version))
        index: dict[tuple[str, int], tuple[str, ...] | None] = {}
        for key, path in dirs.items():
            try:
                index[key] = tuple(
                    item for item in self.ports.evaluation.run_ids(path) if is_run_id(item)
                )
            except RunIdsUnreadable:
                index[key] = None
        ctx.version_dirs = dirs
        ctx.run_index = index
        return index

    def _released(self, ctx: _Context, *, low_disk: bool) -> set[tuple[str, int]]:
        """run の詳細を守らない版（片づけ済みか、いまの経路で片づけてよい版）。
        Voyager Research Engine のカードでない版（手で実行した研究など）は入らない（守る）。
        同じ実験の版を 2 枚のカードが持てば、両方が手放したときだけ入る。"""
        owners: dict[tuple[str, int], bool] = {}
        for card in ctx.cards.values():
            if not _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
                continue
            done = {
                version
                for version in range(1, card.version + 1)
                if place_done(card.checks, place_name(PLACE_RUN, version))
            }
            # 全版が片づいたカードでは、片づけてよいかを確かめ直さない（終わったカードが増えても、
            # 1 歩の手間を増やさない）。
            cleanable = (
                set()
                if len(done) == card.version
                else set(self._cleanable(ctx, card, low_disk=low_disk))
            )
            for version in range(1, card.version + 1):
                free = version in done or version in cleanable
                key = (card.experiment, version)
                owners[key] = owners.get(key, True) and free
        return {key for key, free in owners.items() if free}

    def _protected_ids(self, ctx: _Context, released: set[tuple[str, int]]) -> set[str] | None:
        """残す版（`released` でない版）が使う run の識別子（D32 の仮置き 21・§3.14 の実装で
        閉じる 1）。残す版の探索の記録が 1 つでも読めなければ `None`（共有を確かめられないので
        消さない）。"""
        index = self._run_index(ctx)
        if index is None:
            return None
        protected: set[str] = set()
        for key, ids in index.items():
            if key in released:
                continue
            if ids is None:
                return None
            protected |= set(ids)
        # 正本を S3 に切り替えた Mac のカードの版は、研究の保存先の探索の記録からも読む（人間が
        # 手元の写しを消しても守りが外れない。D40 §4.4、仮置き 17）。読めなければ消さない。
        switched, unknown = self._switched_keys(ctx)
        if unknown - released:
            return None  # 場所の記録を読めない版がある: 切り替えたかを確かめられないので消さない
        switched -= released
        if switched:
            shared = self._switched_ids(ctx, switched)
            if shared is None:
                return None
            for key in sorted(switched):
                ids = shared.get(key, ())
                if ids is None:
                    return None
                protected |= set(ids)
        return protected

    def _switched_keys(self, ctx: _Context) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
        """正本を S3 に切り替えた Mac のカード（D40 §4.2 の M2）の全版（実験・版）と、場所の記録を
        読めないカードの全版（切り替えたかを確かめられない）。読めない記録で失敗しない（片づけと
        ディスク不足の止まりの一覧を、この読みのために失敗させない）。研究の保存先の設定が無く、
        手元に持ち帰ったカードは入れない（手元の探索の記録だけで確かめられる。D71 §3.3 の 7）。"""
        found: set[tuple[str, int]] = set()
        unknown: set[tuple[str, int]] = set()
        for card in ctx.cards.values():
            if not _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
                continue
            versions = {(card.experiment, version) for version in range(1, card.version + 1)}
            try:
                if self.places.results_away(card.card_id, store=self.stores.remote is not None):
                    found |= versions
            except ToolFailure:
                unknown |= versions
        return found, unknown

    def _switched_ids(
        self, ctx: _Context, keys: Iterable[tuple[str, int]]
    ) -> dict[tuple[str, int], tuple[str, ...] | None] | None:
        """切り替えたカードの版の、研究の保存先の探索の記録にある run の識別子（読めない版は
        `None`）。S3 に届かない・研究の保存先の口が無ければ `None`（共有を確かめられない）。
        S3 の読み方は AWS のカードの片づけと同じ `_s3_run_index`（1 歩の中で 1 回だけ作る）。"""
        try:
            index = self._s3_run_index(ctx)
        except ToolFailure as exc:
            ctx.notes.append(
                f"正本を S3 に切り替えたカードの探索の記録を研究の保存先から読めない: {exc}"
            )
            return None
        if index is None:
            return None
        return {key: index.get(key, ()) for key in keys}

    def _clear_place(
        self,
        ctx: _Context,
        card: CardState,
        place: str,
        listing: Path,
        *,
        released: set[tuple[str, int]],
        allowed: bool,
    ) -> str:
        """1 つの保存先を片づける（D32 §3.11 の手順 1〜3）。

        返す値: `"work"`（ファイルを消した。経路 (1) の 1 歩の枠を使う）、`"free"`（消すものが
        無く、枠を使わずに片づけ済みにした。守りで残したときも）、`"wait"`（`allowed` が偽で消す
        ものがある・共有を確かめられない。記録を変えない。次の 1 歩でやり直す）。
        """
        parsed = parse_place(place)
        if parsed is None or not _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
            return "wait"
        kind, version = parsed
        runs = self.paths.repo / "runs"
        if kind == PLACE_REPRO:
            # 照合の報告 `reproduction.json` と基点のほかのものは消さない（仮置き 22、§3.14 の 3）。
            # やり直しの出力 `redo-<n>/runs/` も同じ保存先に数える（D56 §6.2）。
            targets = repro_copies(self.paths.repro_out(card.experiment, version))
            held = self._hold_repro(
                card,
                place,
                [
                    target.relative_to(self.paths.repo).as_posix()
                    for target in targets
                    if os.path.lexists(target)
                ],
            )
            if held is not None:
                return held
        else:
            index = self._run_index(ctx)
            if index is None:
                ctx.notes.append("版のディレクトリの一覧を読めないので、run の詳細を消さない")
                return "wait"
            ids = index.get((card.experiment, version), ())
            if ids is None:
                # run の識別子を読めない: 「無い」と分けて、守りで残す（仮置き 20）。
                where = ctx.version_dirs.get((card.experiment, version))
                paths = [] if where is None else [where.relative_to(self.paths.repo).as_posix()]
                mark_kept(card.checks, place, KEPT_UNREADABLE, paths)
                self.store.save_card(card)
                return "free"
            where = ctx.version_dirs.get((card.experiment, version))
            try:
                unfound = (
                    not ids
                    and where is not None
                    and not has_search_record(where)
                    and (where.is_dir() or self.places.results_on_s3(card.card_id))
                )
            except (OSError, ToolFailure) as exc:
                ctx.notes.append(
                    f"{card.card_id}: {place} の探索の記録があるかを確かめられないので、記録を"
                    f"変えずに待つ: {type(exc).__name__}"
                )
                return "wait"
            if unfound and where is not None:
                # 探索の記録が無い版（失敗した版）か、正本を S3 に切り替えた後に手元の版の
                # ディレクトリが消された版: 使った run を見つけられない。「消した」と記録せず、
                # 残したと記録する（D70 §3.1、仮決定 17・20）。
                mark_kept(
                    card.checks,
                    place,
                    KEPT_NO_RECORD,
                    [where.relative_to(self.paths.repo).as_posix()],
                )
                self.store.save_card(card)
                return "free"
            present = [item for item in ids if os.path.lexists(runs / item)]
            targets = []
            if present and self._used(ctx)[1]:
                # 実行中の探索・審査は、既にある run の詳細を（別の実験のものでも）使いうるが、
                # 探索の記録（`trial_units.parquet`）は探索の終わりに書かれるので、実行中の間は
                # 共有を確かめられない。終わるまで run の詳細を消さない（本 PR の仮置き P15）。
                ctx.notes.append(
                    f"{card.card_id}: 重い処理が実行中の間は {place} の run の詳細を消さない"
                    "（共有を確かめられない。終わった後の 1 歩で続ける）"
                )
                return "wait"
            if present:
                protected = self._protected_ids(ctx, released)
                if protected is None:
                    ctx.notes.append(
                        f"{card.card_id}: 残す版の探索の記録を読めないので、{place} の run の詳細の"
                        "共有を確かめられない（消さずに待つ）"
                    )
                    return "wait"
                targets = [runs / item for item in present if item not in protected]
        scans = [(target, scan_place(runs, target)) for target in targets]
        ready = [(target, scan) for target, scan in scans if scan.status is ScanStatus.READY]
        kept = [target for target, scan in scans if scan.status is ScanStatus.PROTECTED]
        heavy = any(scan.files for _, scan in ready)
        if heavy and not allowed:
            return "wait"
        removed: list[dict[str, Any]] = []
        for target, scan in ready:
            try:
                items = []
                for path in scan.files:
                    size, digest = file_digest(path)
                    items.append(
                        {
                            "path": path.relative_to(self.paths.repo).as_posix(),
                            "size": size,
                            "sha256": digest,
                        }
                    )
                # 手順 1: 消す前に一覧を書き足して fsync（消した後に止まっても一覧を失わない）。
                listing.parent.mkdir(parents=True, exist_ok=True)
                with listing.open("a", encoding="utf-8") as handle:
                    for item in items:
                        handle.write(_json_line(item))
                    handle.flush()
                    os.fsync(handle.fileno())
                # 手順 2: 保存先を消す。
                shutil.rmtree(target)
            except OSError as exc:
                raise ToolFailure(
                    f"{card.card_id} {place} を消せない: {type(exc).__name__}"
                ) from exc
            removed += items
        # 手順 3: 保存先をカードの記録に足し、その場で保存する。
        if kept:
            paths = [target.relative_to(self.paths.repo).as_posix() for target in kept]
            mark_kept(card.checks, place, KEPT_LINK, paths)
        else:
            mark_deleted(card.checks, place)
        self.store.save_card(card)
        if removed:
            self.events.add(
                ctx.now,
                "deleted",
                files=len(removed),
                bytes=sum(int(item["size"]) for item in removed),
                card=card.card_id,
                place=place,
            )
        return "work" if heavy else "free"

    def _hold_repro(self, card: CardState, place: str, paths: Sequence[str]) -> str | None:
        """一致と記録されていない再現の出力（`paths`）を残す（D70 §3.1。不一致は原因の調べに
        要る）。返す値は `_clear_place` と同じ。`None` なら、いつもの片づけを続ける（一致と記録
        された・残す物が無い）。再現の予約か実行中の再現があれば、結果が決まるまで待つ。"""
        if card.repro == "MATCH":
            return None
        if self._reproduce_pending(card):
            return "wait"
        if not paths:
            return None
        mark_kept(card.checks, place, KEPT_REPRO, paths)
        self.store.save_card(card)
        return "free"

    def _listing(self, ctx: _Context) -> Path:
        return self.paths.deleted_dir / f"{ctx.now.strftime('%Y%m%dT%H%M%SZ')}.jsonl"

    def _tidy(self, ctx: _Context) -> None:
        """1 歩ごとの片づけ（全体の停止の間も。D32 §3.5）: 経路 (3) と経路 (1)。"""
        listing = self._listing(ctx)
        for card in self._ordered(ctx):
            # 経路 (3): 再現が一致と記録された（決定 3・19）。終わったカード（C14）は経路 (1) が
            # 扱うので当てない。
            place = place_name(PLACE_REPRO, 1)
            if (
                card.repro == "MATCH"
                and card.phase != CardPhase.C14.name
                and _EXPERIMENT_NAME.fullmatch(card.experiment or "")
                and not place_done(card.checks, place)
            ):
                where = self._place(ctx, card)
                if where is None:
                    continue  # 場所の記録を読めない: 消さない（D40 §8.7 の D2 a）
                if where == PLACE_AWS:
                    # AWS のカードの再現の出力は研究の保存先（S3）にある（D37 の仮置き 33）。
                    self._clear_s3_guarded(ctx, card, place, listing, released=set(), allowed=True)
                else:
                    self._clear_place(ctx, card, place, listing, released=set(), allowed=True)
        allowance = 1  # 経路 (1) は 1 歩に 1 つの保存先まで（仮置き 18。手元と S3 で共にする）
        released: set[tuple[str, int]] | None = None
        for card in self._ordered(ctx):
            if card.phase != CardPhase.C14.name or all(
                place_done(card.checks, place) for place in places_of(card.version)
            ):
                continue  # 終わっていない・もう片づいた
            if not self._finished_not_candidate(ctx, card):
                continue
            if not _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
                ctx.notes.append(
                    f"{card.card_id}: 実験名が保存先の名前でないので自動の削除をしない"
                )
                continue
            where = self._place(ctx, card)
            if where is None:
                continue  # 場所の記録を読めない: 消さない（D40 §8.7 の D2 a）
            for place in places_of(card.version):
                if place_done(card.checks, place):
                    continue
                if released is None:
                    released = self._released(ctx, low_disk=False)
                if where == PLACE_AWS:
                    result = self._clear_s3_guarded(
                        ctx, card, place, listing, released=released, allowed=allowance > 0
                    )
                    if result is None:
                        break  # 研究の保存先に届かない: このカードは次の 1 歩で続ける
                else:
                    result = self._clear_place(
                        ctx, card, place, listing, released=released, allowed=allowance > 0
                    )
                if result == "work":
                    allowance -= 1

    def _auto_delete(self, ctx: _Context, need: int) -> None:
        """経路 (2): 下限の手前の削除。片づけてよい保存先を古いカード・古い版から順に、空きが
        `need` に足りるまで消す（1 歩の枠は無い。足りないまま起動を待たせないため）。"""
        listing = self._listing(ctx)
        released = self._released(ctx, low_disk=True)
        for card in self._ordered(ctx):
            if card.checks.get("gate_passed") and not _EXPERIMENT_NAME.fullmatch(
                card.experiment or ""
            ):
                # 保存先の名前に使えない実験名（空・`..`・区切り文字など）: 消さない（残す側）。
                ctx.notes.append(
                    f"{card.card_id}: 実験名が保存先の名前でないので自動の削除をしない"
                )
                continue
            for version in self._cleanable(ctx, card, low_disk=True):
                for kind in (PLACE_RUN, PLACE_REPRO):
                    place = place_name(kind, version)
                    if place_done(card.checks, place):
                        continue
                    self._clear_place(ctx, card, place, listing, released=released, allowed=True)
                    if self._free_disk() >= need:
                        return

    def _active_runs(self, ctx: _Context) -> set[str] | None:
        """進行中のカードの版だけが使う run の識別子（残している run の詳細に数えない。D70 §3.3）。
        ほかの版も使う run は数える。読めない版は「進行中でない」側に倒す（多めに数える）。版の
        ディレクトリの一覧を読めなければ `None`。"""
        index = self._run_index(ctx)
        if index is None:
            return None
        ongoing = {
            (card.experiment, version)
            for card in ctx.cards.values()
            if card.phase != CardPhase.C14.name and not _is_baseline(card)
            for version in range(1, card.version + 1)
        }
        active: set[str] = set()
        others: set[str] = set()
        for key, ids in index.items():
            (active if key in ongoing else others).update(ids or ())
        return active - others

    def _forget_notices(self, ctx: _Context, name: str, keys: Collection[str] | None) -> bool:
        """知らせの記録から、収まった出来事の鍵を外す（`None` なら全部。次に起きたら新しく 1 行
        書く）。記録を書けなければ、1 歩のログに書いて偽（次の 1 歩でやり直す。`_place_notices` と
        同じ）。"""
        path = self.paths.notices_dir / f"{name}.json"
        issue, written = self._notice_record(path)
        left = set() if keys is None else written - set(keys)
        if left != written:
            try:
                write_json(path, {"issue": issue, "written": sorted(left)})
            except OSError as exc:
                ctx.notes.append(
                    f"ディスクの量の知らせの記録を書けない（次の 1 歩でやり直す）: {exc}"
                )
                return False
        return True

    def _storage_config_broken(self, ctx: _Context, raw: bytes, detail: str) -> None:
        """目安の設定の形が違う: 測れないことを、答えを求めない知らせの issue に 1 行書く（同じ
        中身の間は 1 回だけ。黙って知らせが止まらないように。D70 の仮決定 26。事前スクリーニングの
        設定の前例 `_screening_config_broken` と同じ形）。研究は止めない。書けなければ次の 1 歩で
        やり直す。"""
        detail = " ".join(detail.split())  # YAML の誤りの文は複数行になりうる
        ctx.notes.append(f"研究が使うディスクの量を測れない: {detail}")
        try:
            self._notice_once(
                name=_STORAGE_CONFIG_NOTICE,
                title=STORAGE_CONFIG_NOTICE_TITLE,
                intro=STORAGE_CONFIG_NOTICE_INTRO,
                key=_sha(raw),
                line=f"- {detail}・{format_time(ctx.now)}",
            )
        except ToolFailure as exc:
            ctx.notes.append(f"目安の設定の形の知らせを書けない（次の 1 歩でやり直す）: {exc}")

    def _storage_notices(self, ctx: _Context) -> None:
        """研究が使うディスクの量と版のディレクトリの数が目安を超えたら、答えを求めない知らせの
        issue に、項目ごとに 1 行書く（D70 §3.2 の 6・§3.3、仮決定 6）。止めない・消さない。
        設定の形が違えば、測らずに、そのことを別の知らせの issue に書く（仮決定 26）。

        測るのは 1 日 1 回（日本時間の日付が変わった後の最初の 1 歩）。測った値を残すので、GitHub に
        書けなかった 1 歩の次は、測り直さずに書くだけをやり直す。測れなかった項目も 1 行書く
        （知らせが無いことを「超えていない」と読み違えないため）。目安の下に戻った項目は、次に
        超えたときにまた 1 行書く。"""
        try:
            raw = self._view(ctx).read(STORAGE_PATH)
        except OSError as exc:
            ctx.notes.append(f"目安の設定を読めない（次の 1 歩でやり直す）: {type(exc).__name__}")
            return
        if raw is None:
            return
        try:
            limits = storage_limits(raw)
        except ToolFailure as exc:
            self._storage_config_broken(ctx, raw, str(exc))
            return
        # 形が直った: また違ったら、新しく 1 行書く。
        self._forget_notices(ctx, _STORAGE_CONFIG_NOTICE, None)
        day = ctx.now.astimezone(JST).strftime("%Y-%m-%d")
        usage = load_usage(self.paths.storage_usage_path)
        if usage is None or usage.day != day:
            usage = measure(
                self.paths.repo,
                day=day,
                active=self._active_runs(ctx),
                limit_seconds=limits.measure_seconds,
            )
            try:
                save_usage(self.paths.storage_usage_path, usage)
            except OSError as exc:
                ctx.notes.append(
                    "測ったディスクの量を残せないので、知らせない（次の 1 歩でやり直す）: "
                    f"{type(exc).__name__}"
                )
                return
        items: tuple[tuple[str, str, int | None, int, Callable[[int], str]], ...] = (
            ("total", "研究全体の大きさ", usage.total, limits.total, gb),
            (
                "run_details",
                "残している run の詳細の大きさ",
                usage.run_details,
                limits.run_details,
                gb,
            ),
            (
                "version_dirs",
                "版のディレクトリの数",
                usage.version_dirs,
                limits.version_dirs,
                lambda count: f"{count:,} 個",
            ),
        )
        settled: set[str] = set()
        lines: list[tuple[str, str]] = []
        late = [what for name, what, *_ in items if name in usage.timed_out]
        if late:
            # 時間切れは、測れなかった項目をまとめて 1 行（D70 の仮決定 27）。
            line = storage_timeout_line(
                what="・".join(late), seconds=limits.measure_seconds, at=format_time(ctx.now)
            )
            lines.append(("timeout", line))
        else:
            settled.add("timeout")
        for name, what, used, limit, show in items:
            if name in usage.timed_out:
                continue
            unread = f"{name}:unread"
            if used is not None:
                settled.add(unread)
                if used <= limit:
                    settled.add(name)
                    continue
            line = storage_notice_line(
                what=what,
                used=None if used is None else show(used),
                limit=show(limit),
                at=format_time(ctx.now),
            )
            lines.append((unread if used is None else name, line))
        if not self._forget_notices(ctx, _STORAGE_NOTICE, settled):
            return
        for key, line in lines:
            self._notice_once(
                name=_STORAGE_NOTICE,
                title=STORAGE_NOTICE_TITLE,
                intro=STORAGE_NOTICE_INTRO,
                key=key,
                line=line,
            )

    # --- 研究の保存先（S3）の片づけ（D37 §4.3・§5.3.4、仮置き 33。D37 の実装 PR 7） -------------
    #
    # AWS のカードの run の詳細と再現の出力は研究の保存先（S3）にある。D32 の経路 (1)（候補でない
    # 終わりのカードの全版）と経路 (3)（再現の一致の直後の `runs/`）を、手元と同じ条件・同じ記録
    # （`checks.deleted_places`・`kept_places`）・同じ 1 歩の枠で S3 に当てる（規則を 2 つに
    # しない）。
    # 経路 (2) は Mac の空きのための削除なので当てない（`_cleanable`）。版のディレクトリ・封印の場所
    # `sealed/`・台帳の保存先・`data/`・`jobs/` には触れない（消す接頭辞は `runs/<run_id>/` と
    # `runs/reproductions/<実験>/v<版>/runs/`・その下の `redo-<n>/runs/` だけ）。

    def _clear_s3_guarded(
        self,
        ctx: _Context,
        card: CardState,
        place: str,
        listing: Path,
        *,
        released: set[tuple[str, int]],
        allowed: bool,
    ) -> str | None:
        """`_clear_s3_place` を呼び、研究の保存先に届かない・ツールの失敗なら知らせだけ残して `None`
        （片づけはカードの段ではないので止めない。次の 1 歩でやり直す）。"""
        try:
            return self._clear_s3_place(
                ctx, card, place, listing, released=released, allowed=allowed
            )
        except ToolFailure as exc:
            ctx.notes.append(
                f"{card.card_id}: 研究の保存先の {place} を片づけられない（次の 1 歩でやり直す）: "
                f"{exc}"
            )
            return None

    def _cloud_running(self) -> bool:
        """計算機が起きているかもしれない外の仕事があるか（J1・J2 と、起こす呼び出しの途中の J0）。

        実行中の探索の計算機は、上げ込みのときに研究の保存先の既にある run の詳細を見て「同じ
        中身があれば写さない」（D37 §5.2 の手順 7 の (b)）ので、その間に消すと版の run の詳細を
        失いうる（D32 の決定 20 と同じ理由。実装 PR 7 の仮置き）。"""
        return any(
            record.state in {JobState.J1.name, JobState.J2.name}
            or (record.state == JobState.J0.name and record.note == _LAUNCHING)
            for record in self.jobs.all()
        )

    def _s3_run_index(self, ctx: _Context) -> dict[tuple[str, int], tuple[str, ...] | None] | None:
        """研究の保存先の全部の版のディレクトリ（と AWS のカードの版）の run の識別子（読めない版は
        `None`）。探索の記録の表だけを作業用の写しに取ってきて、手元と同じ口で読む。S3 に届かな
        ければ `None`（1 歩の中で 1 回だけ作る）。"""
        if ctx.s3_run_index is not None or ctx.s3_index_failed:
            return ctx.s3_run_index
        cache = self._workcopy_root() / INDEX_DIR
        try:
            sync_tree(
                self._remote(),
                EXPERIMENTS_PREFIX,
                cache,
                select=is_trial_units_record,
                now=self.ports.clock.now,
            )
        except StoreUnavailable as exc:
            ctx.s3_index_failed = True
            ctx.notes.append(f"研究の保存先の探索の記録を読めない（次の 1 歩でやり直す）: {exc}")
            return None
        dirs = index_dirs(cache)
        for card in ctx.cards.values():
            # AWS のカードと、正本を S3 に切り替えた Mac のカード（D40 §4.4）の版は、S3 に探索の
            # 記録が無くても「使う run が無い」と読む（いまの AWS のカードと同じ）。
            # 場所の記録を読めないカードは足さない（足すのは「探索の記録が無ければ使う run が無い」
            # の空の行だけで、S3 にある探索の記録は上の `index_dirs` が読むので守りは減らない）。
            try:
                on_s3 = self._aws(card) or self.places.results_on_s3(card.card_id)
            except ToolFailure:
                continue
            if on_s3 and _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
                for version in range(1, card.version + 1):
                    dirs.setdefault(
                        (card.experiment, version),
                        cache / version_prefix(card.experiment, version),
                    )
        index: dict[tuple[str, int], tuple[str, ...] | None] = {}
        for key, path in dirs.items():
            try:
                index[key] = tuple(
                    item for item in self.ports.evaluation.run_ids(path) if is_run_id(item)
                )
            except RunIdsUnreadable:
                index[key] = None
        ctx.s3_run_index = index
        return index

    def _s3_protected_ids(self, ctx: _Context, released: set[tuple[str, int]]) -> set[str] | None:
        """残す版（`released` でない版。研究の保存先と手元の両方）が使う run の識別子（D32 の
        仮置き 21・§3.14 の 1）。どれか 1 つでも読めなければ `None`（共有を確かめられないので
        消さない）。"""
        local = self._protected_ids(ctx, released)
        index = self._s3_run_index(ctx)
        if local is None or index is None:
            return None
        protected = set(local)
        for key, ids in index.items():
            if key in released:
                continue
            if ids is None:
                return None
            protected |= set(ids)
        return protected

    def _clear_s3_place(
        self,
        ctx: _Context,
        card: CardState,
        place: str,
        listing: Path,
        *,
        released: set[tuple[str, int]],
        allowed: bool,
    ) -> str:
        """研究の保存先（S3）の 1 つの保存先を片づける（D32 §3.11 の手順 1〜3 を S3 に当てたもの。
        D37 の仮置き 33）。返す値は `_clear_place` と同じ（`"work"`・`"free"`・`"wait"`）。

        手順 1: 消す物の一覧（物の名前・大きさ・ETag）を `runs/runner/deleted/<時刻>.jsonl` に書き
        足して fsync。手順 2: 完成の印（`manifest.json`・`evaluation.json`）から消す。手順 3:
        保存先をカードの記録に足し、その場で保存する。途中で止まったら、次の 1 歩が残りの物を
        一覧からやり直す（消えた物は一覧に出ない）。
        """
        parsed = parse_place(place)
        if parsed is None or not _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
            return "wait"
        kind, version = parsed
        remote = self._remote()
        objects: list[ObjectInfo] = []
        if kind == PLACE_REPRO:
            # 照合の報告 `reproduction.json` と基点のほかのものは消さない（D32 の仮置き 22）。
            # やり直しの出力 `redo-<n>/runs/` も同じ保存先に数える（D56 §6.2）。
            base = repro_prefix(card.experiment, version)
            objects = [
                info
                for info in remote.list(base)
                if is_repro_copy(info.key.removeprefix(f"{base}/"))
            ]
            held = self._hold_repro(card, place, [f"s3:{base}"] if objects else [])
            if held is not None:
                return held
        else:
            index = self._s3_run_index(ctx)
            if index is None:
                return "wait"
            ids = index.get((card.experiment, version), ())
            if ids is None:
                # run の識別子を読めない: 「無い」と分けて、守りで残す（D32 の仮置き 20）。
                mark_kept(
                    card.checks,
                    place,
                    KEPT_UNREADABLE,
                    [f"s3:{version_prefix(card.experiment, version)}"],
                )
                self.store.save_card(card)
                return "free"
            copied = self._workcopy_root() / INDEX_DIR / version_prefix(card.experiment, version)
            try:
                unfound = not ids and not has_search_record(copied)
            except OSError as exc:
                raise ToolFailure(f"探索の記録の写しを読めない: {type(exc).__name__}") from exc
            if unfound:
                # 探索の記録が無い版（失敗した版など）: 手元と同じく「残した」と記録する
                # （D70 §3.1）。
                mark_kept(
                    card.checks,
                    place,
                    KEPT_NO_RECORD,
                    [f"s3:{version_prefix(card.experiment, version)}"],
                )
                self.store.save_card(card)
                return "free"
            found = {item: remote.list(run_prefix(item)) for item in ids}
            present = [item for item in ids if found[item]]
            if present and self._cloud_running():
                ctx.notes.append(
                    f"{card.card_id}: AWS の計算機が実行中の間は研究の保存先の {place} の run の"
                    "詳細を消さない（終わった後の 1 歩で続ける）"
                )
                return "wait"
            if present:
                protected = self._s3_protected_ids(ctx, released)
                if protected is None:
                    ctx.notes.append(
                        f"{card.card_id}: 残す版の探索の記録を読めないので、研究の保存先の"
                        f" {place} の run の詳細の共有を確かめられない（消さずに待つ）"
                    )
                    return "wait"
                objects = [
                    info for item in present if item not in protected for info in found[item]
                ]
        if objects and not allowed:
            return "wait"
        ordered = deletion_order(objects)
        if ordered:
            # 手順 1: 消す前に一覧を書き足して fsync（消した後に止まっても一覧を失わない）。
            try:
                listing.parent.mkdir(parents=True, exist_ok=True)
                with listing.open("a", encoding="utf-8") as handle:
                    for info in ordered:
                        handle.write(_json_line(listing_line(info)))
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError as exc:
                raise ToolFailure(
                    f"{card.card_id} {place} の消す一覧を書けない: {type(exc).__name__}"
                ) from exc
            # 手順 2: 完成の印から消す（届かなければ `StoreUnavailable`。次の 1 歩で残りを続ける）。
            # 途中で届かなくなっても、それまでに消せた物の数と大きさは出来事に残す（やり直しの
            # 歩では消えた物は一覧に出ないので、ここで残さないと週の要約の数えから漏れる）。
            removed: list[ObjectInfo] = []
            try:
                for info in ordered:
                    remote.delete(info.key)
                    removed.append(info)
            finally:
                if removed:
                    self.events.add(
                        ctx.now,
                        "s3_deleted",
                        files=len(removed),
                        bytes=sum(info.size for info in removed),
                        card=card.card_id,
                        place=place,
                        complete=len(removed) == len(ordered),
                    )
        # 手順 3: 保存先をカードの記録に足し、その場で保存する。
        mark_deleted(card.checks, place)
        self.store.save_card(card)
        return "work" if ordered else "free"

    def _cannot_enter_review(self, card: CardState) -> bool:
        """最後の版が審査の入口を通りえないか（D25 §4.5 の 2「台帳の結末の行の判定が『満たす』で
        ない」）。結末の行が無い・判定が読めないときは通りうるとみなして消さない（残す側）。機構の
        確認の「満たす」（`MET_IN_MECHANISM_CHECK`）も「満たす」として残す（本 PR の仮置き 16）。
        下限の手前の削除（経路 (2)）だけが使う（経路 (1) は判定の値を見ない。D32 の決定 2）。"""
        info = card.executions.get(str(card.version), {})
        if not info.get("experiment_id"):
            return False
        verdict = finished_verdict(
            self._exec_file(TRIAL_LEDGER),
            str(info["experiment_id"]),
            int(info.get("execution", 0)),
        )
        return verdict is not None and verdict not in _MEETS

    # --- ディスク不足の問いの候補の一覧（D32 の決定 5・13、仮置き 9・10、§3.14 の 2・3） ----------

    def _place_state(self, ctx: _Context, card: CardState, place: str) -> str:
        """候補の一覧の「状態」の欄（段・記録だけから決める。判定の値を使わない）。"""
        checks = card.checks
        kept = kept_place(checks, place)
        if kept is not None and kept.get("reason") == KEPT_REPRO:
            result = (
                "不一致（原因の調べに要る。" if card.repro == "MISMATCH" else "結果の記録なし（"
            )
            return f"再現の{result}Voyager Research Engine は消さない）"
        if kept is not None:
            return f"守りで残した（Voyager Research Engine は消さない。{kept.get('reason')}）"
        if place_done(checks, place):
            return "共有で残した（ほかの版が使っている。使う版が片づくと消える）"
        parsed = parse_place(place)
        if parsed is not None and parsed[0] == PLACE_REPRO:
            if card.repro == "MISMATCH":
                return "再現の不一致（原因の調べに要る。Voyager Research Engine は消さない）"
            if card.repro == "MATCH" and card.phase != CardPhase.C14.name:
                return "再現の一致の写し（次の 1 歩で Voyager Research Engine が消す）"
        if _is_baseline(card):
            return "比較の基準（Voyager Research Engine は消さない）"
        if self._finished_not_candidate(ctx, card):
            return "候補でない終わり（Voyager Research Engine が 1 歩に 1 つずつ消している途中）"
        if card.review == "ADVANCE":
            return "候補のカード（Voyager Research Engine は消さない）"
        if card.phase == CardPhase.C14.name:
            target = self._tidy_target(card)
            if target is None:
                return "審査台帳を読めない（読めるまで Voyager Research Engine は消さない）"
            if not target:
                return (
                    "審査台帳では候補か、審査の結果の値が読めない終わり"
                    "（Voyager Research Engine は消さない）"
                )
            if self._settled(card):
                return (
                    "一巡の記録が main にあると確かめられない終わり"
                    "（Voyager Research Engine は消さない）"
                )
            return "候補でない終わり（報告の PR が入った後に Voyager Research Engine が消す）"
        if card.checks.get("gate_passed") and card.review == "NOT_ADVANCE":
            return "審査が「進めない」（カードの終わりの後に Voyager Research Engine が消す）"
        if card.checks.get("gate_passed"):
            return "審査の結果待ち（Voyager Research Engine は消さない）"
        return "一巡の途中（Voyager Research Engine は消さない）"

    def _disk_candidates(self, ctx: _Context, *, free: int, need: int) -> list[str]:
        """消してよい候補の一覧を `runs/runner/disk/<時刻>.json` に書き、issue に載せる行を返す。

        載せるのは `runs/` の中の名前・大きさ・件数・カードの識別子・段・版・状態だけ（成績・判定の
        値・中身は読まない・載せない。ADR-0041 第2項）。区分は (i) Voyager Research Engine の
        カードの出力、(ii) Voyager Research Engine の外の run の詳細（`runs/` 直下の 64 桁の名前）、
        (iii) その他の `runs/` 直下（消してはいけない区分。名前と大きさだけ）。
        消すのは人間（決定 5）。
        """
        runs = self.paths.repo / "runs"
        index = dict(self._run_index(ctx) or {})
        # 正本を S3 に切り替えた Mac のカードの版は、研究の保存先の探索の記録も合わせて読む（D40
        # §4.4、仮置き 17）。S3 を読めない 1 歩も一覧は出し、その版は「共有を確かめられない（S3 に
        # 届かない）」として `unreadable_records` と issue の 1 行に出す（D40 §4.4 の v0.10 の
        # 決まり）。
        # 場所の記録を読めないカードの版も、切り替えたかを確かめられないので同じ形で出す（この
        # 一覧はディスク不足の止まり（`DISK_LOW`）を立てる呼び出しの中なので、失敗させない）。
        s3_unknown: list[str] = []
        switched, unknown = self._switched_keys(ctx)
        record_unknown = sorted(version_prefix(*key) for key in unknown)
        if switched:
            shared = self._switched_ids(ctx, switched)
            for key in sorted(switched):
                local_ids = index.get(key, ())
                if shared is None:
                    s3_unknown.append(version_prefix(*key))
                    continue
                remote_ids = shared.get(key, ())
                if local_ids is None:
                    continue  # 手元の探索の記録が読めない: いまどおり「読めない版」（§8.6 の 3）
                index[key] = (
                    None if remote_ids is None else tuple(dict.fromkeys((*local_ids, *remote_ids)))
                )
        entries: list[dict[str, Any]] = []
        assigned: set[str] = set()
        inside: dict[str, int] = {}

        def relative(path: Path) -> str:
            return path.relative_to(self.paths.repo).as_posix()

        def real_dir(path: Path) -> bool:
            try:
                return stat.S_ISDIR(path.lstat().st_mode)
            except OSError:
                return False

        for card in self._ordered(ctx):
            if not _EXPERIMENT_NAME.fullmatch(card.experiment or ""):
                continue
            stage = CardPhase[card.phase].value
            for version in range(1, card.version + 1):
                place = place_name(PLACE_RUN, version)
                ids = index.get((card.experiment, version), ())
                base: dict[str, Any] = {
                    "category": "i",
                    "card": card.card_id,
                    "stage": stage,
                    "version": version,
                }
                if ids is None:
                    where = ctx.version_dirs.get((card.experiment, version))
                    entries.append(
                        {
                            **base,
                            "place": place,
                            "name": f"カード {card.card_id} の版 {version} の run の詳細"
                            "（run の識別子を読めない）",
                            "count": 0,
                            "bytes": 0,
                            "state": self._place_state(ctx, card, place),
                            "rebuild": _REBUILD_RUN,
                            "paths": [] if where is None else [relative(where)],
                        }
                    )
                else:
                    present = [
                        item for item in ids if item not in assigned and real_dir(runs / item)
                    ]
                    if present:
                        assigned |= set(present)
                        entries.append(
                            {
                                **base,
                                "place": place,
                                "name": f"カード {card.card_id} の版 {version} の run の詳細"
                                f"（runs/ 直下の 64 桁の名前 {len(present)} 個）",
                                "count": len(present),
                                "bytes": sum(tree_size(runs / item) for item in present),
                                "state": self._place_state(ctx, card, place),
                                "rebuild": _REBUILD_RUN,
                                "paths": [f"runs/{item}" for item in present],
                            }
                        )
                origin = self.paths.repro_out(card.experiment, version)
                if not real_dir(origin):
                    continue
                place = place_name(PLACE_REPRO, version)
                copies = repro_copies(origin)
                present_copies = [path for path in copies if os.path.lexists(path)]
                if present_copies:
                    size = sum(tree_size(path) for path in present_copies)
                    inside["reproductions"] = inside.get("reproductions", 0) + size
                    entries.append(
                        {
                            **base,
                            "place": place,
                            "name": f"カード {card.card_id} の版 {version} の再現の出力の runs/",
                            "count": len(present_copies),
                            "bytes": size,
                            "state": self._place_state(ctx, card, place),
                            "rebuild": _REBUILD_REPRO,
                            "paths": [relative(path) for path in present_copies],
                        }
                    )
                try:
                    # やり直しの出力のフォルダ（`redo-<n>/`）は、中の報告と写しのほかを数える。
                    folders = {path.parent for path in copies}
                    others = sorted(
                        child
                        for folder in folders
                        if real_dir(folder)
                        for child in folder.iterdir()
                        if child != folder / REPRO_KEEP
                        and child not in copies
                        and not (child in folders and real_dir(child))
                    )
                except OSError:
                    others = []
                if others:
                    size = sum(tree_size(child) for child in others)
                    inside["reproductions"] = inside.get("reproductions", 0) + size
                    entries.append(
                        {
                            **base,
                            "place": None,
                            "name": f"カード {card.card_id} の版 {version} の再現の保存先の基点の"
                            f"ほかのもの（{len(others)} 個）",
                            "count": len(others),
                            "bytes": size,
                            "state": "再現の保存先の基点の照合の報告と runs/ のほかのもの"
                            "（Voyager Research Engine は消さない）",
                            "rebuild": "不明（Voyager Research Engine は中身を読まない）",
                            "paths": [relative(child) for child in others],
                        }
                    )
        referenced = {item for ids in index.values() if ids for item in ids}
        unreadable = sorted(
            {
                relative(path)
                for key, path in ctx.version_dirs.items()
                if index.get(key, ()) is None and path.is_relative_to(self.paths.repo)
            }
            | set(s3_unknown)
            | set(record_unknown)
        )
        unreferenced = (
            "共有を確かめられない（S3 に届かない）"
            if s3_unknown
            else "共有を確かめられない（場所の記録を読めない）"
            if record_unknown
            else "どの実験の版の探索の記録にも無い"
        )
        try:
            children = sorted(runs.iterdir()) if runs.is_dir() else []
        except OSError:
            children = []
        for child in children:
            if is_run_id(child.name):
                if child.name in assigned:
                    continue
                entries.append(
                    {
                        "category": "ii",
                        "name": f"runs/{child.name}",
                        "count": 1,
                        "bytes": tree_size(child),
                        "state": "Voyager Research Engine のカードでない実験の版の探索の記録にある"
                        if child.name in referenced
                        else unreferenced,
                        "paths": [f"runs/{child.name}"],
                    }
                )
            else:
                entries.append(
                    {
                        "category": "iii",
                        "name": f"runs/{child.name}",
                        "count": 1,
                        "bytes": max(0, tree_size(child) - inside.get(child.name, 0)),
                        "state": "消してはいけない区分（名前と大きさだけ）",
                        "paths": [f"runs/{child.name}"],
                    }
                )
        entries.sort(key=lambda item: (-int(item["bytes"]), str(item["name"])))
        labels = {
            "i": "(i) Voyager Research Engine のカードの出力",
            "ii": "(ii) Voyager Research Engine の外の run の詳細",
            "iii": "(iii) その他の runs/ 直下（消してはいけない区分）",
        }
        summary = {
            key: {
                "count": sum(1 for item in entries if item["category"] == key),
                "bytes": sum(int(item["bytes"]) for item in entries if item["category"] == key),
            }
            for key in labels
        }
        stamp = ctx.now.strftime("%Y%m%dT%H%M%SZ")
        path = self.paths.runner_dir / "disk" / f"{stamp}.json"
        write_json(
            path,
            {
                "created_at": format_time(ctx.now),
                "free_bytes": free,
                "need_bytes": need,
                "summary": summary,
                "unreadable_records": unreadable,
                "entries": entries,
            },
        )
        lines = [
            "【消してよい候補の一覧】runs/ の中だけ（名前・大きさ・件数・カード・段・版・状態だけ。"
            "成績・判定の値は載せない）。消すのは人間（Voyager Research Engine は消す範囲を"
            "広げない）。",
            f"空き {gb(free)}・起動に要る量 {gb(need)}（25 GB ＋ 起動するものの見込み ＋ 実行中の"
            f"処理の残りの見込み）。全件: {relative(path)}",
        ]
        lines += [
            f"- {label}: {summary[key]['count']} 件・{gb(summary[key]['bytes'])}"
            for key, label in labels.items()
        ]
        if unreadable:
            lines.append(
                f"- 探索の記録を読めない版のディレクトリが {len(unreadable)} 個ある"
                "（(ii) の見分けは確かでない。全件のファイルの `unreadable_records`）"
            )
        if s3_unknown:
            lines.append(
                f"- 正本を S3 に切り替えたカードの版 {len(s3_unknown)} 個の探索の記録を研究の保存先"
                "から読めない（S3 に届かない）。(ii) の run の詳細は共有を確かめられない"
                "（全件のファイルの `unreadable_records`）"
            )
        if record_unknown:
            lines.append(
                f"- 場所の記録（runs/runner/state/cloud/places/）を読めないカードの版 "
                f"{len(record_unknown)} 個は、正本を S3 に切り替えたかを確かめられない。(ii) の "
                "run の詳細は共有を確かめられない（全件のファイルの `unreadable_records`）"
            )
        lines.append("大きい順の上位 10 件:")
        lines += [
            f"{number}. {item['name']} — {gb(int(item['bytes']))} — "
            f"{labels[item['category']].split(' ')[0]} {item['state']}"
            for number, item in enumerate(entries[:10], 1)
        ]
        return lines

    # --- 取り出し（D25 §3.6。決定 151） ---------------------------------------------------------

    def _intake(self, ctx: _Context) -> None:
        if self._stopped(ctx):
            return
        waiting = [card for card in ctx.cards.values() if _phase(card) in _ENTRANCE_PHASES]
        if waiting and not self._auto_intake(ctx):
            # 起動待ちまでの段にカードがあれば取り出さない（場所を問わず 1 枚ずつ。いまのまま）。
            # `place: auto` だけは場所ごとに数える（下の振り分けの入力 d・e。H13 (a)）。
            return
        view = self._view(ctx)
        # 取り出すカードの実行の場所（D37 §5.7、仮置き 34）。Mac のカードは Mac の枠の空きを待つ。
        # AWS のカードは AWS の口が無ければ取り出さない（形が違う設定も取り出さない）。
        settings = compute_from_view(view)
        place = settings.place
        if place == PLACE_AUTO:
            # 自動の振り分け（D40 §3.1。判定の順の (1) 設定の形は読めた時点で満たす）。AWS を選び
            # うるので、AWS の口と研究の保存先が無ければ取り出さない（Mac に倒さない。D37 §5.8.1
            # の 1 への D40 の注記）。
            if self.ports.cloud is None or self.stores.remote is None:
                raise ToolFailure(
                    "configs/runner/compute.yaml が place: auto だが、Voyager Research Engine に "
                    "AWS の口か研究の保存先が無い（実行用の worktree の設定を読み直すまで"
                    "取り出さない。Mac に倒さない）"
                )
            if not ctx.store_ok:
                # (2) この 1 歩で研究の保存先に届かなかった: 取り出さない（次の 1 歩でまた判定
                # する。H5 (a)・H16 (a)。D40 §3.1.3 の行 8）。取り出せるカードがあるときだけ、
                # 理由が変わった 1 歩に知らせる（無ければ前の理由を消す。D40 §8.7 の PR3-8）。
                # 候補を見るのは `origin/main` の仮説カードキューと口ごとの上限だけ（AWS・研究の
                # 保存先を呼ばない）。読めなければ、この 1 歩は記録に触らずにやめる（新しい失敗の
                # 道を作らない）。
                try:
                    held = bool(self._intake_candidates(ctx, view))
                except ToolFailure:
                    return
                self._intake_held(ctx, REASON_UNREACHABLE if held else None)
                return
        elif place == PLACE_AWS:
            if self.ports.cloud is None or self.stores.remote is None:
                raise ToolFailure(
                    "configs/runner/compute.yaml が place: aws だが、Voyager Research Engine に "
                    "AWS の口か研究の保存先が無い（実行用の worktree の設定を読み直すまで"
                    "取り出さない）"
                )
            if ctx.state.aws_launch_reasons():
                # 予算の止まり（範囲「AWS の起動」）の間は取り出さない（取り出したカードは AWS で
                # 待つだけ。D40 §3.1.3 の行 11）。
                return
        elif MAX_SLOTS - self._used(ctx)[0] < 1:
            return
        candidates = self._intake_candidates(ctx, view)
        if not candidates:
            if place == PLACE_AUTO:
                self._intake_held(ctx, None)
            return
        times = self.ports.git.first_seen_times(ctx.origin, candidates)
        ordered = order_cards(queue_from(times))
        if not ordered:
            if place == PLACE_AUTO:
                self._intake_held(ctx, None)
            return
        chosen = ordered[0]
        if not self._baseline_gate(ctx, view, settings.place, settings.rule, chosen.card_id):
            # その通貨の比較の基準を先に起動する（D45 §5.2 の表 2-B の F1。カードの取り出しは
            # 基準の起動の後。仮置き 9 の決定）。
            return
        # 事前スクリーニングの設定を取り出しの時点で固定する（D46 §8.2 の「設定を固定する時点」）。
        # 形が違えばツールの失敗で、この 1 歩では取り出さない（場所の固定より前に確かめる）。
        try:
            screening_config = config_record(view, ctx.origin)
        except ToolFailure as exc:
            self._screening_config_broken(ctx, view, str(exc))
            raise
        details: dict[str, Any] = {}
        if place == PLACE_AUTO:
            # (4) 場所の判定（D40 §3.1.3。入力は Voyager Research Engine の状態と設定だけ。
            #     成績を読まない）。
            inputs = self._placement_inputs(ctx)
            decided = decide_place(place, settings.rule, inputs)
            if decided.place is None:
                self._intake_held(ctx, decided.reason)
                return
            place = decided.place
            # 監査の記録（D40 §3.1.4、仮置き 4）: 決まりの名前・理由・入力の値。
            details = {"rule": decided.rule, "reason": decided.reason, "inputs": asdict(inputs)}
        # 場所の固定をカードの状態より先に書く（書いた後に止まっても、記録の無いカードは Mac の
        # 扱いにならず、取り出し直したときに同じ記録が残る）。写しの項目が真の間に Mac に固定する
        # カード（`place: mac` でも `place: auto` の振り分けでも）には、同じ書き込みで「写しの対象」
        # の印を書く（D40 §4.5。`place` の設定の値に依らない。D40 の実装 PR 4）。
        self.places.fix(
            chosen.card_id,
            place,
            format_time(ctx.now),
            details,
            mirror=place == PLACE_MAC and settings.mirror_mac_results,
        )
        card = CardState(
            card_id=chosen.card_id,
            mouth=chosen.mouth,
            phase=CardPhase.C1.name,
            taken_at=format_time(ctx.now),
            screening=(
                None
                if screening_config is None
                else {"config": screening_config, "attempts": 0, "failures": []}
            ),
        )
        ctx.cards[card.card_id] = card
        ctx.state.cards.append(card.card_id)
        ctx.state.ideator.pop("queue_empty_used", None)
        # 出来事に場所と理由を書く（D40 §3.1.4・§3.5）。既に記録があったとき（取り出し直し）は、
        # 固定済みの記録の値（固定した後は変えない）。
        if settings.place == PLACE_AUTO:
            self._intake_held(ctx, None)
        record = self.places.record(card.card_id) or {}
        self.events.add(
            ctx.now,
            "card_taken",
            card=card.card_id,
            mouth=card.mouth,
            place=str(record.get("place", place)),
            reason=str(record.get("reason", REASON_FIXED)),
        )
        if str(record.get("place", place)) == PLACE_AWS:
            # 場所が AWS に決まった: そのカードの通貨の Mac の基準（B2）を共有の写しへ上げ始める
            # （D45 第18節の仮置き A3a-2 = D。人間の決定 2026-12-20）。
            self._share_at_pickup(ctx, view, card.card_id)
        self._advance(ctx, card)

    def _screening_config_broken(self, ctx: _Context, view: RepoView, detail: str) -> None:
        """事前スクリーニングの設定の形が違う: カードを取り出さない（`intake.yaml` の壊れた設定と
        同じ扱い）ことを、答えを求めない知らせの issue に 1 行書く（同じファイルの
        中身には 1 回だけ。黙って取り出しが止まらないように。実装 PR 4 の仮置き）。
        書けなければ次の 1 歩でやり直す。"""
        raw = view.read(SCREENING_CONFIG_PATH) or b""
        try:
            self._notice_once(
                name="screening_config",
                title=SCREENING_CONFIG_NOTICE_TITLE,
                intro=SCREENING_CONFIG_NOTICE_INTRO,
                key=_sha(raw),
                line=f"- {SCREENING_CONFIG_PATH}・{detail}・{format_time(ctx.now)}",
            )
        except ToolFailure as exc:
            ctx.notes.append(
                f"事前スクリーニングの設定の形の知らせを書けない（次の 1 歩でやり直す）: {exc}"
            )

    def _intake_held(self, ctx: _Context, reason: str | None) -> None:
        """`place: auto` で取り出さなかった 1 歩の理由を、前の 1 歩と変わったときだけ知らせの行に
        書く（D40 §3.1.3 の行 5〜8。人間の決定 2026-12-13「理由が変わった 1 歩だけ」）。同じ理由が
        続く間は書かない。`reason` が `None`（取り出せた・待つカードが無い）なら前の理由を消す。

        前の理由は `runs/runner/state/cloud/intake_hold.json` に覚える（Voyager Research Engine の
        状態のファイルには項目を足さない。無い・読めない記録は「前の理由なし」と読む）。
        呼ぶのは `place: auto` のときだけ（`mac`・`aws` ではファイルに触らない）。

        記録は知らせの覚え書きにすぎないので、読み・書き・消しの失敗で取り出しの 1 歩を落とさない
        （Mac に倒さない・全体を止めない）。失敗したら知らせの行を出して続ける。
        """
        path = self.paths.cloud_dir / _INTAKE_HOLD_FILE
        try:
            if reason is None:
                if path.is_file() or path.is_symlink():
                    path.unlink()
                return
            try:
                previous = json.loads(path.read_text(encoding="utf-8")).get("reason")
            except (OSError, ValueError, AttributeError):
                previous = None
            if previous == reason:
                return
            text = _INTAKE_HOLD_TEXTS.get(reason, "取り出せない")
            ctx.notes.append(f"取り出しを待つ（自動の振り分け。理由 {reason}）: {text}")
            write_json(path, {"reason": reason, "since": format_time(ctx.now)})
        except OSError as exc:
            ctx.notes.append(
                f"記録（{path.name}。取り出しを待つ理由の覚え書き）を読み書きできない（取り出しは"
                f"続ける。同じ理由の知らせがまた出ることがある）: {exc}"
            )

    def _auto_intake(self, ctx: _Context) -> bool:
        """`origin/main` の設定が `place: auto` か（起動待ちのカードがあるときだけ読む）。

        読めない・形の違う設定は偽（いまどおり、起動待ちのカードがある間は黙って取り出さない。
        取り出さない側に倒す。形の違いのツールの失敗は、起動待ちが無くなった 1 歩で出る）。
        """
        try:
            return compute_from_view(self._view(ctx)).place == PLACE_AUTO
        except ToolFailure:
            return False

    def _placement_inputs(self, ctx: _Context) -> PlacementInputs:
        """振り分けの判定の入力（D40 §3.1.2 の a〜g）を、Voyager Research Engine の状態と
        設定から既存の式で作る（D40 §8.7 の PR1-5）。カードの戦略の中身・成績・通貨の組は読まない。

        - a: 予算の止まり（範囲「AWS の起動」の理由。いまは `CLOUD_BUDGET` だけ）が開いているか。
        - b: 今月の数え（起こす前の検査と同じ `month_spend` の合計）と、探索 1 本（試行の数は
          カードの機械の検査の格子の上限。決定 99）の枠の見込み（起こすときと同じ上限・ディスク・
          `window_cost`）。上限・単価は起こす前の検査（`_cloud_plan`）と同じ AWS の口の設定。
        - c・d・e: 状態のカードを場所の記録で分けて数える（AWS で進行中 = C14 でない。入口 =
          C1〜C3 と事前スクリーニングの CS1・CS2。D46 §8.2）。
        - f: Mac の使っている枠（いまの Mac への取り出しと同じ `_used`）。
        - g: この 1 歩で研究の保存先の手入れが届いたか。
        """
        settings = self._cloud().settings
        trials = max(GRID_TRIALS)
        estimate = window_cost(_first_run_limit(trials), _cloud_disk(trials), settings.prices)
        spend = month_spend(
            self.jobs.all(), month=month_of(ctx.now), now=ctx.now, prices=settings.prices
        )
        aws_cards = 0
        aws_lane = mac_lane = False
        for card in ctx.cards.values():
            phase = _phase(card)
            entrance = phase in _ENTRANCE_PHASES
            place = self._place(ctx, card)
            if place is None:
                # 場所の記録を読めない: AWS の進行中にも 1 枚と数える（Mac の枠は `_used` が 1 つ
                # 数える）。入口はどちらにも数えない（D40 §8.7 の D2 a）。
                if phase is not CardPhase.C14:
                    aws_cards += 1
                continue
            if place == PLACE_AWS:
                if phase is not CardPhase.C14:
                    aws_cards += 1
                aws_lane = aws_lane or entrance
            else:
                mac_lane = mac_lane or entrance
        return PlacementInputs(
            budget_stop=bool(ctx.state.aws_launch_reasons()),
            month_spend_usd=spend.total,
            estimate_usd=estimate,
            monthly_budget_usd=settings.monthly_budget_usd,
            aws_cards=aws_cards,
            max_machines=settings.max_machines,
            aws_lane_busy=aws_lane,
            mac_lane_busy=mac_lane,
            mac_used_slots=self._used(ctx)[0],
            mac_max_slots=MAX_SLOTS,
            reachable=ctx.store_ok,
        )

    def _intake_candidates(self, ctx: _Context, view: RepoView) -> list[str]:
        """取り出せる候補のカード（`origin/main` の仮説カードキューのうち、状態に無く、口ごとの
        上限に達していない口のもの。決定 256、D27 §4.6）。読むのは `origin/main` の版管理のファイル
        だけで、AWS・研究の保存先を呼ばない。上限の設定が壊れていれば `ToolFailure`（この 1 歩
        では取り出さない。上限なしに倒さない）。"""
        full = self._full_mouths(ctx, view)
        known = set(ctx.state.cards)
        return [
            card_id
            for card_id in queued_cards(view)
            if card_id not in known and mouth_of_card(card_id) not in full
        ]

    def _full_mouths(self, ctx: _Context, view: RepoView) -> frozenset[str]:
        """上限に達した口（D27 の仮置き 21: 状態に取り出されたカードすべてを口ごとに数える）。"""
        return full_mouths(mouth_limits(view), (card.mouth for card in ctx.cards.values()))

    # --- 比較の基準（D45 §5.2 の表 2-B・§8.3、実装 A-2） -------------------------------------
    #
    # 基準の鍵ごとの記録（`BaselineRecord`）が表 2-B の行（B0〜B4）を持ち、試み 1 つの段（事前登録の
    # 生成・登録 PR 待ち・起動待ち・実行中・記録 PR 待ち）は、口 `baseline` の `CardState` で持つ。
    # 試みの状態は `ctx.cards` に入れ、カードと同じ段の道（定型 PR・空きの渡し方・Mac と AWS の
    # 起動・実行記録の定型 PR・ディスクと台数と月の予算の数え・片づけの守り）をそのまま通す。
    # 全体の状態のカードの並び（`state.cards`）には入れない（研究の画面・取り出しの数え・
    # 週の要約・発想役・図の書き手はカードの並びだけを見る）。

    def _load_baselines(self, ctx: _Context) -> None:
        """記録を読み、B1 の記録の試みの状態を `ctx.cards` に入れる。"""
        for record in self.baselines.all():
            ctx.baselines[record.experiment_id] = record
            if record.phase_enum is BaselinePhase.B1:
                card = self._load_baseline_card(record.experiment_id)
                if card is not None:
                    ctx.cards[record.experiment_id] = card

    def _load_baseline_card(self, experiment_id: str) -> CardState | None:
        path = self.store.card_path(experiment_id)
        return self.store.load_card(experiment_id) if path.is_file() else None

    def _save_baselines(self, ctx: _Context) -> None:
        for record in ctx.baselines.values():
            self.baselines.save(record)

    def _baseline_cards(self, ctx: _Context) -> list[CardState]:
        """実行中の基準の試み（始めた順）。"""
        return sorted(
            (card for card in ctx.cards.values() if _is_baseline(card)),
            key=lambda card: (card.taken_at, card.card_id),
        )

    def _baseline_ids(self, ctx: _Context) -> list[str]:
        return [card.card_id for card in self._baseline_cards(ctx)]

    def _baseline_gate(
        self, ctx: _Context, view: RepoView, place: str, rule: str | None, card_id: str
    ) -> bool:
        """取り出す番のカード（F1）の通貨の基準が、取り出してよい状態か（表 2-B の F1 の列）。

        - B0 無い: 基準の実験を事前登録して実行する（→ B1）。カードは取り出さない。
        - B1 実行中: 起動の前（生成・登録 PR 待ち・起動待ち）ならカードは待つ。起動の後なら
          取り出す（基準の終わりを待たない）。
        - B2 ある・B4 止まった: 取り出す（B4 でもカードの取り出しは止めない）。
        - B3 作れない: 1 回だけやり直しを起こす（→ B1）。カードは取り出さない。

        基準の定義が無い・定義にその通貨が無い・カードが読めない（取り出しの後の検査で落ちる）
        ときは、今の動きのまま取り出す。鍵を作れない（研究ポリシー・型板が読めない）ときは
        `ToolFailure`（この 1 歩では取り出さない。カードの事前登録も同じ材料を読む）。
        """
        raw = view.read(card_path("queue", card_id))
        if raw is None:
            return True
        try:
            symbol = parse_card(raw).symbol
        except CardFormatError:
            return True
        key = baseline_prereg.key_for(view, symbol)
        if key is None:
            return True
        record = ctx.baselines.get(key.experiment_id)
        if record is None:
            self._baseline_start(ctx, key, place, rule)
            return False
        phase = record.phase_enum
        if phase is BaselinePhase.B1:
            card = ctx.cards.get(record.experiment_id)
            return card is not None and _phase(card) not in {
                CardPhase.C1,
                CardPhase.C2,
                CardPhase.C3,
            }
        if phase is BaselinePhase.B3:
            self._baseline_retry(ctx, record)
            return False
        return True

    def _baseline_start(
        self, ctx: _Context, key: baseline_prereg.BaselineKey, place: str, rule: str | None
    ) -> None:
        """B0 → B1: 基準の実験の試みを始める（場所はカードと同じ決め方。人間の決定 2026-12-17
        「カードと同じ自動」。D45 第15節の決定 A2-P2）。"""
        details: dict[str, Any] = {}
        if place == PLACE_AUTO:
            inputs = self._placement_inputs(ctx)
            decided = decide_place(place, rule, inputs)
            if decided.place is None:
                self._intake_held(ctx, decided.reason)
                return
            place = decided.place
            details = {"rule": decided.rule, "reason": decided.reason, "inputs": asdict(inputs)}
            self._intake_held(ctx, None)
        experiment = key.experiment_id
        at = format_time(ctx.now)
        # 場所の固定を先に書く（カードと同じ順。結果の写しの印は付けない。仮置き A2-Q7）。
        self.places.fix(experiment, place, at, details, mirror=False)
        record = BaselineRecord(
            experiment_id=experiment,
            key=key.as_mapping(),
            phase=BaselinePhase.B1.name,
            attempts=1,
            started_at=at,
            place=self._working_place(experiment),
        )
        card = CardState(
            card_id=experiment,
            mouth=BASELINE_MOUTH,
            phase=CardPhase.C1.name,
            taken_at=at,
            symbol=key.symbol,
            experiment=experiment,
        )
        ctx.baselines[experiment] = record
        ctx.cards[experiment] = card
        self.baselines.save(record)
        self.store.save_card(card)
        self.events.add(
            ctx.now,
            "baseline_started",
            baseline=experiment,
            symbol=key.symbol,
            place=record.place,
            attempt=1,
        )
        ctx.notes.append(
            f"比較の基準を作り始める: {experiment}（場所 {place_label(record.place)}）"
        )
        self._advance(ctx, card)

    def _baseline_retry(self, ctx: _Context, record: BaselineRecord) -> None:
        """B3 → B1: 前の試みを退避して、同じ鍵の基準を 1 回だけ作り直す（表 2-B の B3 × F1）。

        前の試みの事前登録が main に入っていれば、同じ実験を新しい実行番号で実行し直す（カードの
        「同じ版の再実行」と同じ退避。`_rerun_same_version`）。入っていなければ事前登録から。
        前の試みのプロセス・計算機が残っていれば、消えるまで待つ（この 1 歩では何もしない）。
        """
        experiment = record.experiment_id
        card = self._load_baseline_card(experiment)
        if card is None:
            card = CardState(
                card_id=experiment,
                mouth=BASELINE_MOUTH,
                taken_at=format_time(ctx.now),
                symbol=record.symbol,
                experiment=experiment,
            )
        else:
            run = card.run or {}
            place = self._place(ctx, card)
            if place is None:
                return
            if run.get("version_dir") and place == PLACE_AWS:
                if self._cloud_busy(card):
                    return
                if run.get("launched_at") or run.get("launching_at"):
                    self._move_attempt(card)
            elif run.get("version_dir"):
                files = read_run(self._run_dir(card))
                pids = [pid for pid in (files.run_pid, files.launcher_pid) if pid is not None]
                if any(self.ports.procs.alive(pid) for pid in pids):
                    return
                self._move_attempt(card)
        # 手元に持ち帰った AWS の基準は、研究の保存先の設定が無ければ Mac で作り直す（D71 §3.3 の
        # 7）。この試みの場所を書く（場所の記録の「実行した場所」は書き換えない）。
        record.place = self._working_place(experiment)
        card.phase = CardPhase.C1.name
        card.ending = card.outcome = card.return_phase = card.resume_to = None
        card.pr = card.sending = None
        card.reasons, card.retries, card.checks = [], {}, {}
        card.procs, card.reservations, card.exec_requests = {}, [], []
        record.phase = BaselinePhase.B1.name
        record.attempts += 1
        ctx.cards[experiment] = card
        self.baselines.save(record)
        self.store.save_card(card)
        self.events.add(ctx.now, "baseline_started", baseline=experiment, attempt=record.attempts)
        ctx.notes.append(f"比較の基準を作り直す（{record.attempts} 回目）: {experiment}")
        self._advance(ctx, card)

    def _baseline_prereg(self, ctx: _Context, card: CardState) -> None:
        """試みの段 1: 基準の定義から事前登録を生成し、確かめ、事前登録の定型 PR を作る（C1 → C2）。

        前の試みの事前登録が main にあれば、それを使って起動待ちへ（C1 → C3）。生成物が読込・
        コンパイル・準備の検査に通らなければ試みの失敗（`BASELINE_PREREG_REJECTED`）。ツールの
        失敗は 1 回やり直し、2 回目で試みの失敗（カードの T4 と同じ回数）。
        """
        record = ctx.baselines.get(card.card_id)
        if record is None:
            self._tool_failure(ctx, card, "比較の基準の記録が無い")
            return
        view = self._view(ctx)
        try:
            key = baseline_prereg.key_from_note({"key": record.key})
            prereg = baseline_prereg.generate_baseline(view, key)
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        card.version = 1
        card.trial_counts["1"] = prereg.trial_count
        if view.read(prereg.experiment_path) is not None:
            # 前の試みの事前登録が main に入っている（やり直し）: 同じ実験を実行し直す。
            card.prereg_commits["1"] = record.prereg_commit or ctx.origin
            card.retries.pop("TOOL_FAILURE", None)
            card.phase = CardPhase.C3.name
            return
        registration = Preregistration(
            card_id=prereg.experiment_id,
            version=1,
            experiment_id=prereg.experiment_id,
            strategy_version=1,
            strategy_path=prereg.strategy_path,
            experiment_path=prereg.experiment_path,
            files=prereg.files,
            card_sha256=prereg.definition_sha256,
            change_sha256=None,
            generator_digest=prereg.generator_digest,
            policy_version=key.policy_version,
            trial_count=prereg.trial_count,
        )
        try:
            verification = verify_preregistration(view, registration)
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        if not verification.passed:
            self._stop_card(ctx, card, BASELINE_PREREG_REJECTED, "；".join(verification.problems))
            return
        try:
            checks: PreregChecks = self.ports.evaluation.prepare(
                self.paths.exec_worktree, verification
            )
        except PrepareFailed as exc:
            self._stop_card(ctx, card, BASELINE_PREREG_REJECTED, f"準備の検査に通らない: {exc}")
            return
        except ToolFailure as exc:
            self._tool_failure(ctx, card, str(exc))
            return
        files: dict[str, bytes | None] = dict(prereg.files)
        files[baseline_prereg.note_path(prereg.experiment_id)] = baseline_prereg.prereg_note(
            prereg,
            code_commit=ctx.origin,
            trial_count=checks.trial_count,
            rejected_count=checks.rejected_count,
            seconds=checks.seconds,
            max_rss_bytes=checks.max_rss_bytes,
        )
        self._queue_pr(
            ctx,
            card,
            files,
            baseline_prereg_pull(
                baseline=prereg.experiment_id,
                at=format_time(ctx.now),
                trials=prereg.trial_count,
                files={path: body for path, body in files.items() if body is not None},
            ),
            record={"kind": "prereg", "version": 1},
        )
        record.code_commit = ctx.origin
        card.retries.pop("TOOL_FAILURE", None)
        card.phase = CardPhase.C2.name

    def _baseline_failed(
        self, ctx: _Context, card: CardState, identifier: str, detail: str
    ) -> None:
        """試みの失敗・中断（表 2-B の F3）: 実行中のプロセス・計算機を止め、開いた事前登録の
        PR を閉じ、途中の台帳の行を実行記録の PR で送ってから終わる（カードの「終える」と同じ
        `_finish_end`。カードの保存先が無いので done/ への PR は作らない）。数えるのは記録
        （`_baseline_upkeep`）。止めて問わない（基準が作れないことでカードを止めない）。"""
        if card.ending is not None:
            return
        card.checks["baseline_failure"] = {"reason": identifier, "detail": detail[:500]}
        card.ending = identifier
        card.reservations = []
        if self._place(ctx, card) is not None:
            self._terminate(card)
        self.events.add(
            ctx.now, "baseline_attempt_failed", baseline=card.card_id, reason=identifier
        )
        ctx.notes.append(
            f"{card.card_id}: 比較の基準の試みを終える（{baseline_failure_text(identifier)}）"
            + (f": {detail}" if detail else "")
        )

    @staticmethod
    def _baseline_settled(card: CardState) -> bool:
        """試みが終わり、送る PR・実行記録の要求が残っていない。"""
        return (
            _phase(card) is CardPhase.C14
            and card.ending is None
            and card.pr is None
            and card.sending is None
            and not card.exec_requests
        )

    def _baseline_upkeep(self, ctx: _Context) -> None:
        """終わった試みを記録に書き（表 2-B の F2・F3）、B4 の問いの答えを読む。取り出しの前に
        当てる（同じ 1 歩の取り出しが新しい記録を読む）。"""
        for record in list(ctx.baselines.values()):
            phase = record.phase_enum
            if phase is BaselinePhase.B1:
                card = ctx.cards.get(record.experiment_id)
                if card is None:
                    self._baseline_count_failure(
                        ctx, record, "TOOL_FAILURE", "試みの状態のファイルが無い"
                    )
                elif self._baseline_settled(card):
                    self._baseline_close(ctx, record, card)
            elif phase is BaselinePhase.B4 and record.issue is not None:
                self._baseline_answers(ctx, record)
            elif phase is BaselinePhase.B4 and not record.declined:
                # 問いを作れなかった（GitHub の一時の失敗）: 作れるまで毎回の 1 歩でやり直す。
                self._baseline_ask_safely(ctx, record)

    def _baseline_close(self, ctx: _Context, record: BaselineRecord, card: CardState) -> None:
        if card.outcome == BASELINE_DONE:
            record.phase = BaselinePhase.B2.name
            record.finished_at = format_time(ctx.now)
            record.execution = dict(card.executions.get("1") or {}) or None
            record.streak = 0
            self.events.add(ctx.now, "baseline_done", baseline=record.experiment_id)
            ctx.notes.append(f"比較の基準ができた: {record.experiment_id}")
        else:
            failure = card.checks.get("baseline_failure") or {}
            self._baseline_count_failure(
                ctx,
                record,
                str(failure.get("reason") or card.outcome or "TOOL_FAILURE"),
                str(failure.get("detail") or ""),
            )
        self.store.save_card(card)
        ctx.cards.pop(record.experiment_id, None)

    def _baseline_count_failure(
        self, ctx: _Context, record: BaselineRecord, reason: str, detail: str
    ) -> None:
        """失敗を数える（仮置き A2-Q4）: 1 回目は B3（次の取り出しの番で 1 回だけやり直す）、続けて
        2 回目は B4（問いの issue を出す。カードの取り出しは止めない）。"""
        record.failures.append(
            {
                "attempt": record.attempts,
                "reason": reason,
                "detail": detail,
                "at": format_time(ctx.now),
            }
        )
        record.streak += 1
        if record.streak >= FAILURES_BEFORE_ASKING:
            record.phase = BaselinePhase.B4.name
            self._baseline_ask_safely(ctx, record)
        else:
            record.phase = BaselinePhase.B3.name
        self.events.add(ctx.now, "baseline_failed", baseline=record.experiment_id, reason=reason)

    def _baseline_ask_safely(self, ctx: _Context, record: BaselineRecord) -> None:
        """B4 の問いを作る。作れなければ番号の無い B4 のまま残し、次の 1 歩でやり直す
        （`_baseline_upkeep`）。作った後に番号を残す前に止まった issue は、次の 1 歩の初めに
        `_close_orphan_issues` が閉じる。"""
        try:
            self._baseline_ask(ctx, record)
        except ToolFailure as exc:
            record.issue = None
            ctx.notes.append(
                f"{record.experiment_id}: 比較の基準の問いを作れない（次の 1 歩でやり直す）: {exc}"
            )

    def _baseline_ask(self, ctx: _Context, record: BaselineRecord) -> None:
        recent = record.failures[-FAILURES_BEFORE_ASKING:]
        record.issue = self._create_issue(
            title=baseline_question_title(record.experiment_id),
            body=baseline_question_body(
                baseline=record.experiment_id,
                symbol=record.symbol,
                place=record.place,
                at=format_time(ctx.now),
                failures=[
                    {key: str(item.get(key, "")) for key in ("at", "reason")} for item in recent
                ],
            ),
            label=STOP_LABEL,
        )
        record.seen_comment = None
        record.answer = None
        ctx.notes.append(f"比較の基準を 2 回続けて作れない: {record.experiment_id}（問いの issue）")

    def _baseline_answers(self, ctx: _Context, record: BaselineRecord) -> None:
        """B4 の問いの答え（1 = もう一度作る → B3、2 = 作らずに置く → B4 のまま問いを閉じる）。"""
        issue = record.issue
        if issue is None:
            return
        try:
            listed = self.ports.github.comments(issue)
        except IssueGone:
            # 問いの issue が無い（消された・移された）: 同じ問いを新しい issue で出し直す。
            self._baseline_ask_safely(ctx, record)
            return
        for comment in comments_after(listed, record.seen_comment):
            number = parse_answer(comment.body, choices=2)
            if number is None:
                record.seen_comment = comment.identifier
                continue
            # 答えは、問いを閉じてから状態に当て、その後に既読にする（閉じるのに失敗したら、
            # 次の 1 歩で同じ答えを読み直す）。
            self.ports.github.close_issue(issue)
            record.seen_comment = comment.identifier
            ctx.state.last_human_answer_at = comment.created_at
            record.answer = number
            record.issue = None
            if number == 1:
                record.phase = BaselinePhase.B3.name
                record.streak = FAILURES_BEFORE_ASKING - 1
                record.declined = False
            else:
                record.declined = True
            self.events.add(
                ctx.now, "baseline_answered", baseline=record.experiment_id, answer=number
            )
            return

    # --- 基準の実験の受け渡し（D45 第18節、人間の決定 2026-12-19・2026-12-20。実装 A-3a） ------
    #
    # カードの探索の run が終わりに比べる基準の実験を、実行する場所の組ごとに渡す。
    # - Mac の基準 × Mac のカード: 今のまま（`experiment run` が手元の `runs/` で探す）。
    # - AWS の基準 × Mac のカード（問い 2 = A）: 起動の前に、研究の保存先の一覧で写しの大きさを
    #   数えて空きの検査に足し（仮置き A3a-10 = B。`_run_disk_ready`）、使い捨ての写しを取って
    #   きて `--baseline-root` で渡す（`_mac_baseline_root`）。数えられない・取ってこられないときは
    #   起動せずに次の 1 歩で取り直し、`BASELINE_COPY_TRIES` 回目も失敗したら理由のファイルだけの
    #   写しのルートディレクトリを渡して起動する（仮置き A3a-20 = B とその残り = B。
    #   人間の答え 2026-12-20）。
    # - AWS のカード（問い 3 = A）: 仕事を作る時点で渡す基準を決め、一覧のダイジェストで止めて
    #   仕事の書式（版 2）に書く（`_job_baseline`）。Mac の基準は研究の保存先の共有の写し
    #   （問い 1 = D。保存先は仮置き A3a-1 = C の `runs/shared-baselines/`）を使い、まだ無ければ
    #   上げる順番に入れて（仮置き A3a-2 = D: カードの取り出しで場所が AWS に決まった時と、仕事を
    #   作る時）、その仕事は基準なしで作る。上げるのは 1 歩ごとの手入れの段（`_baseline_share`。
    #   仮置き A3a-3 = B: 別のプロセスを起動せず、時間の枠の中で 1 つずつ）。
    # 渡せないときはカードを止めず・問わず、基準なしで進めて知らせの行だけを出す（D45 §5.2、決定
    # A2-Q4）。研究の保存先が無ければ何もしない（仮置き A3a-12）。

    def _baseline_bucket(self) -> tuple[ObjectStore, str] | None:
        """研究の保存先の口と名前（無ければ `None`。受け渡しは何もしない。仮置き A3a-12）。"""
        cloud = self.ports.cloud
        remote = self.stores.remote
        if cloud is None or remote is None or cloud.settings.research_bucket is None:
            return None
        return remote, cloud.settings.research_bucket

    def _card_baseline(self, ctx: _Context, card: CardState, version: int) -> BaselineRecord | None:
        """カードの版が比べる基準の記録（B2 のときだけ。仮置き A3a-5・A3a-9）。

        鍵はその版の実験設定（origin の時点）から作る（`card_baseline_key`）。基準の試みそのもの・
        実験設定に `baseline_definition` が無い・その鍵の記録が無いか B2 でないときは `None`。
        実験設定の形が違えば `ValueError`。
        """
        if _is_baseline(card):
            return None
        raw = self._view(ctx).read(experiment_path(card.experiment, version))
        if raw is None:
            return None
        key = baseline_delivery.card_baseline_key(raw)
        if key is None:
            return None
        record = ctx.baselines.get(key.experiment_id)
        if record is None or record.phase_enum is not BaselinePhase.B2:
            return None
        return record

    def _job_baseline(self, ctx: _Context, card: CardState, version: int) -> BaselineSpec | None:
        """AWS のカードの探索の仕事に渡す基準の実験（D45 第18節の問い 3 = A）。

        基準が AWS で実行されたなら研究の保存先の正本（仮置き A3a-6）、Mac で実行されたなら共有の
        写し（無ければ上げる順番に入れて `None`。仮置き A3a-2）。どこかで失敗したら `None` と
        知らせの行（カードを止めない）。
        """
        found = self._baseline_bucket()
        if found is None:
            return None
        remote, _ = found
        try:
            record = self._card_baseline(ctx, card, version)
            if record is None:
                return None
            experiment = record.experiment_id
            spec: BaselineSpec | None
            if record.place == PLACE_AWS:
                spec = self._canonical_baseline(remote, experiment)
            elif record.place == PLACE_MAC:
                spec = self._shared_baseline(ctx, remote, experiment)
            else:
                return None
        except (ToolFailure, OSError, ValueError) as exc:
            ctx.notes.append(f"{card.card_id}: 比較の基準の実験を仕事に渡さない（{exc}）")
            return None
        if spec is not None:
            where = "研究の保存先の正本" if not spec.source_prefix else "共有の写し"
            ctx.notes.append(
                f"{card.card_id}: 比較の基準の実験 {experiment} を仕事に渡す（{where}・"
                f"run {len(spec.runs)}）"
            )
        return spec

    def _aws_baseline_runs(self, version_dir: VersionDir, experiment: str) -> tuple[str, ...]:
        """AWS で実行した基準の経路の区間の run の識別子（1 歩ごとの共有の作業用の写しから読む。
        仮置き A3a-6）。結末が完了でないか候補の組の結果が無ければ `ToolFailure`（渡さない）。
        完了していれば、経路の区間の run が 1 本も無くても渡す（空の並び。比べの材料は run を
        読まずに作れる）。"""
        from odyssey_fx.app.baseline_source import baseline_is_complete, baseline_path_run_ids

        working = self._working_dir(version_dir)
        if not baseline_is_complete(working):
            raise ToolFailure(f"基準の実験 {experiment} の結末が完了でないか、候補の組の結果が無い")
        return baseline_path_run_ids(working)

    def _canonical_baseline(self, remote: ObjectStore, experiment: str) -> BaselineSpec:
        """AWS で実行した基準の実験（研究の保存先の正本。仮置き A3a-6）。

        一覧のダイジェストは保存先の物の SHA-256 から（`_listing_digest`）、経路の区間の run の
        識別子は 1 歩ごとの共有の作業用の写しから読む（`_aws_baseline_runs`）。
        """
        version_dir = VersionDir(
            remote, version_prefix(experiment, baseline_delivery.BASELINE_VERSION)
        )
        if not version_dir.list():
            raise ToolFailure(f"研究の保存先に {version_dir.prefix}/ が無い")
        digest = self._listing_digest(version_dir)
        runs = self._aws_baseline_runs(version_dir, experiment)
        return BaselineSpec(
            experiment=experiment, source_prefix="", listing_digest=digest, runs=runs
        )

    def _shared_baseline(
        self, ctx: _Context, remote: ObjectStore, experiment: str
    ) -> BaselineSpec | None:
        """Mac で実行した基準の実験の共有の写し（仮置き A3a-1・A3a-2）。

        手元の版のディレクトリの一覧のダイジェストの完了の印があれば、その run の識別子で渡す。
        無い（読めない）なら上げる順番に入れて（入っていればそのまま）、この仕事には渡さない。
        """
        listing = baseline_delivery.local_listing(self.stores.local, experiment)
        if not listing:
            raise ToolFailure(f"手元に基準の実験 {experiment} の版のディレクトリが無い")
        digest = listing_digest(listing)
        raw = remote.read(baseline_delivery.complete_key(experiment, digest))
        runs = (
            None
            if raw is None
            else baseline_delivery.parse_complete(raw, experiment=experiment, digest=digest)
        )
        if runs is not None:
            return BaselineSpec(
                experiment=experiment,
                source_prefix=shared_baseline_prefix(experiment, digest),
                listing_digest=digest,
                runs=runs,
            )
        self._request_share(ctx, experiment, digest, why="この仕事は基準なしで作る")
        return None

    # --- Mac の基準の共有の写しを上げる（仮置き A3a-2 = D・A3a-3 = B。人間の決定 2026-12-20） ----

    def _share_root(self) -> Path:
        """上げる順番の記録の保存先（`<Voyager Research Engine の状態>/baselines/share/`）。"""
        return self.baselines.root / "share"

    def _request_share(
        self, ctx: _Context, experiment: str, digest: str | None, *, why: str
    ) -> None:
        """Mac の基準の実験を上げる順番に入れる（記録があればそのまま。仮置き A3a-2）。

        `digest` が無ければ手元の版のディレクトリから作る（取り出しの時）。上げるのは 1 歩ごとの
        手入れの段（`_baseline_share`）。研究の保存先への問い合わせはしない（完了の印があれば、
        上げる段の最初で見て記録を消す）。
        """
        path = baseline_share.pending_path(self._share_root(), experiment)
        if baseline_share.load_pending(path) is not None:
            ctx.notes.append(f"比較の基準の実験 {experiment} の共有の写しを上げている途中（{why}）")
            return
        if digest is None:
            listing = baseline_delivery.local_listing(self.stores.local, experiment)
            if not listing:
                raise ToolFailure(f"手元に基準の実験 {experiment} の版のディレクトリが無い")
            digest = listing_digest(listing)
        baseline_share.save_pending(
            path,
            baseline_share.PendingShare(
                experiment=experiment, digest=digest, requested_at=format_time(ctx.now)
            ),
        )
        ctx.notes.append(
            f"比較の基準の実験 {experiment} を研究の保存先の共有の写しへ上げる順番に入れた（{why}）"
        )

    def _share_at_pickup(self, ctx: _Context, view: RepoView, card_id: str) -> None:
        """取り出したカードの場所が AWS に決まった: そのカードの通貨の基準が Mac で実行されて完了
        （B2）していれば、上げる順番に入れる（仮置き A3a-2 = D。人間の決定 2026-12-20）。

        鍵は今の基準の定義から作る（`key_for`。取り出しの時点ではカードの版 1 の実験設定がまだ
        無いので、`_baseline_gate` と同じ鍵）。後でカードの事前登録が落ちても上げる（受け入れた
        こと）。どこかで失敗したら知らせの行だけ（取り出しを止めない）。
        """
        if self._baseline_bucket() is None:
            return
        try:
            raw = view.read(card_path("queue", card_id))
            if raw is None:
                return
            key = baseline_prereg.key_for(view, parse_card(raw).symbol)
            if key is None:
                return
            record = ctx.baselines.get(key.experiment_id)
            if (
                record is None
                or record.phase_enum is not BaselinePhase.B2
                or record.place != PLACE_MAC
            ):
                return
            self._request_share(
                ctx, record.experiment_id, None, why=f"{card_id} の場所が AWS に決まった"
            )
        except (ToolFailure, OSError, ValueError, CardFormatError) as exc:
            ctx.notes.append(
                f"{card_id}: 比較の基準の実験を共有の写しへ上げる順番に入れられない（{exc}）"
            )

    def _baseline_share(self, ctx: _Context) -> None:
        """上げる順番の記録を古い順に、時間の枠（`SHARE_STEP_SECONDS`）を使い切るまで 1 つずつ
        上げる（仮置き A3a-3 = B。手順は `tools.ops.baselines.share`）。

        上げ始めた物は枠を過ぎても上げ終える。使い切ったら次の 1 歩で続ける。保存先に届かない
        ときは記録を保存して知らせの行を出し、次の 1 歩でやり直す（カードを止めず・問わない）。
        研究の保存先が無ければ何もしない（仮置き A3a-12）。
        """
        found = self._baseline_bucket()
        root = self._share_root()
        if found is None or not root.is_dir():
            return
        remote, _ = found
        pendings: list[tuple[Path, baseline_share.PendingShare]] = []
        for path in sorted(root.glob("*.json")):
            pending = baseline_share.load_pending(path)
            if pending is None:
                path.unlink(missing_ok=True)
                ctx.notes.append(f"上げる順番の記録 {path.name} の形が違うので消した")
                continue
            pendings.append((path, pending))
        pendings.sort(key=lambda item: (item[1].requested_at, item[1].experiment))
        clock = self.ports.clock
        started = clock.now()

        def out_of_time() -> bool:
            return (clock.now() - started).total_seconds() >= baseline_share.SHARE_STEP_SECONDS

        for path, pending in pendings:
            if out_of_time():
                return
            experiment = pending.experiment
            try:
                result = baseline_share.share_step(
                    self.stores.local,
                    pending,
                    remote,
                    out_of_time=out_of_time,
                    now=lambda: format_time(clock.now()),
                )
            except (ToolFailure, OSError) as exc:
                baseline_share.save_pending(path, pending)
                ctx.notes.append(
                    f"比較の基準の実験 {experiment} の共有の写しを上げられない（次の 1 歩で"
                    f"続ける）: {exc}"
                )
                return
            if result.status == baseline_share.STATUS_COMPLETE:
                path.unlink(missing_ok=True)
                ctx.notes.append(
                    f"比較の基準の実験 {experiment} の共有の写しを置いた（物 {result.objects}・"
                    f"この 1 歩で上げた {result.uploaded}）"
                )
            elif result.status == baseline_share.STATUS_REFUSED:
                path.unlink(missing_ok=True)
                ctx.notes.append(
                    f"比較の基準の実験 {experiment} の共有の写しを上げない: {result.detail}"
                )
            elif result.status == baseline_share.STATUS_RESTARTED:
                baseline_share.save_pending(path, pending)
                ctx.notes.append(
                    f"比較の基準の実験 {experiment} の手元が上げている間に変わったので、新しい"
                    "一覧のダイジェストで上げ直す"
                )
            else:
                baseline_share.save_pending(path, pending)
                ctx.notes.append(
                    f"比較の基準の実験 {experiment} の共有の写しを上げている途中（済み "
                    f"{result.finished}/{result.objects}・この 1 歩で上げた {result.uploaded}。"
                    "次の 1 歩で続ける）"
                )
                return

    # --- AWS の基準を Mac のカードに渡す（問い 2 = A、仮置き A3a-10） -------------------------

    def _baseline_copy_dir(self, card: CardState) -> Path | None:
        """Mac のカードに渡す基準の実験の使い捨ての写しの保存先（研究の保存先の写しの
        ルートディレクトリの下の `private/<カード>--baseline/`。`_private_copy` と同じ形。
        仮置き A3a-10）。"""
        root = self.stores.workcopy_root
        return None if root is None else root / "private" / f"{card.card_id}--baseline"

    def _drop_baseline_copy(self, card: CardState) -> None:
        """使い捨ての写しを消す（Mac の run の終わり・取ってくる前。仮置き A3a-10）。"""
        base = self._baseline_copy_dir(card)
        if base is not None and base.exists():
            shutil.rmtree(base, ignore_errors=True)

    def _baseline_copy_plan(
        self, ctx: _Context, card: CardState, *, quiet: bool = False
    ) -> _BaselineCopy | _BaselineCopyFailed | None:
        """Mac のカードの run に渡す AWS の基準の実験の写しの計画（取ってくる前。仮置き A3a-10）。

        基準が AWS で実行されて B2 なら、研究の保存先の一覧で版のディレクトリと経路の区間の run の
        物の大きさを足す（経路の run の識別子は 1 歩ごとの共有の作業用の写しから読む。仮置き
        A3a-6 と同じ）。Mac の基準・記録が無い・B2 でないときは `None`。

        渡す基準の実験が分からない（カードの実験設定を読めない・形が違う）ときは、今までどおり
        `None` と知らせの行（基準なしで起動する）。分かっていて大きさを数えられない（研究の保存先に
        届かない・一覧が無い）ときは `_BaselineCopyFailed`（起動の段で取り直すか、理由のファイル
        だけのルートディレクトリを渡す。D45 第18節の仮置き A3a-20 = B とその残り = B。知らせの行は
        起動の段が出す）。

        `quiet` は、起動しない検査（`DISK_LOW` の解除の検査 `_disk_enough_for_head`）から呼ぶ
        とき。そのときは「渡さずに起動する」の知らせの行を出さない（起動しないので。PR #517 の
        残りの小さい指摘）。返す値は変えない。
        """
        found = self._baseline_bucket()
        if found is None or self._baseline_copy_dir(card) is None:
            return None
        remote, _ = found
        try:
            record = self._card_baseline(ctx, card, card.version)
        except (ToolFailure, OSError, ValueError) as exc:
            if not quiet:
                ctx.notes.append(f"{card.card_id}: 比較の基準の実験を渡さずに起動する（{exc}）")
            return None
        if record is None or record.place != PLACE_AWS:
            return None
        experiment = record.experiment_id
        try:
            version_dir = VersionDir(
                remote, version_prefix(experiment, baseline_delivery.BASELINE_VERSION)
            )
            objects = [
                info for info in version_dir.list() if Path(info.key).name not in NEVER_REFLECTED
            ]
            if not objects:
                raise ToolFailure(f"研究の保存先に {version_dir.prefix}/ が無い")
            runs = self._aws_baseline_runs(version_dir, experiment)
            size = sum(info.size for info in objects)
            for run_id in runs:
                listed = remote.list(f"runs/{run_id}")
                if not listed:
                    raise ToolFailure(f"研究の保存先に runs/{run_id}/ が無い")
                size += sum(info.size for info in listed)
        except (ToolFailure, OSError, ValueError) as exc:
            return _BaselineCopyFailed(experiment=experiment, detail=f"大きさを数えられない: {exc}")
        return _BaselineCopy(experiment=experiment, runs=runs, size=size)

    def _mac_baseline_root(
        self,
        ctx: _Context,
        card: CardState,
        copy: _BaselineCopy | _BaselineCopyFailed | None,
    ) -> tuple[bool, Path | None, int]:
        """Mac のカードの run に渡す基準の実験を探すルートディレクトリ（D45 第18節の問い 2 = A、
        仮置き A3a-10・A3a-20 = B とその残り = B）。「起動する」の印を書く前に呼ぶ。

        返すのは（この 1 歩で起動するか, `--baseline-root` に渡すルートディレクトリ, 起動の見込みに
        足す写しの大きさ）。

        - 計画が無い（写しが要らない・研究の保存先や写しのルートディレクトリが無い・渡す基準の実験が
          分からない）:（起動する, `None`, 0）。今までどおり引数を付けない。
        - 計画があり、版のディレクトリと経路の区間の run を使い捨ての写しに取ってこられた:
          （起動する, 写しのルートディレクトリ, 写しの大きさ）。
        - 大きさを数えられなかった（`_BaselineCopyFailed`）か、取ってこられなかった: 試みの回数を
          カードの版ごとに 1 つ数える（`BASELINE_COPY_TRIES`）。まだ残っていれば写しを消して
          （起動しない, `None`, 0）と知らせの行（次の 1 歩で取り直す。失敗の続きに数えず、カードを
          止めない）。この回数目なら、写しのルートディレクトリに理由のファイルだけを置いて（起動する
          , 写しのルートディレクトリ, 0）（比べは「出せない（基準の実験を渡せなかった
          （理由））」）。理由のファイルを置けなければ（起動する, `None`, 0）（比べは「基準がまだ
          無い」）。
        """
        found = self._baseline_bucket()
        base = self._baseline_copy_dir(card)
        if found is None or base is None:
            return True, None, 0
        remote, _ = found
        self._drop_baseline_copy(card)
        if copy is None:
            return True, None, 0
        if isinstance(copy, _BaselineCopy):
            try:
                self._fetch_baseline_copy(remote, copy, base)
            except (ToolFailure, OSError, ValueError) as exc:
                self._drop_baseline_copy(card)
                detail = f"取ってこられない: {exc}"
            else:
                ctx.notes.append(
                    f"{card.card_id}: 比較の基準の実験 {copy.experiment} の写しを渡して起動する"
                    f"（run {len(copy.runs)}・{gb(copy.size)}）"
                )
                return True, base, copy.size
        else:
            detail = copy.detail
        count = self._count_baseline_copy_try(card)
        if count < BASELINE_COPY_TRIES:
            ctx.notes.append(
                f"{card.card_id}: 比較の基準の実験 {copy.experiment} の写しを用意できないので、"
                f"この 1 歩では起動せず次の 1 歩で取り直す（{count}/{BASELINE_COPY_TRIES} 回目・"
                f"{detail}）"
            )
            return False, None, 0
        reason = f"Mac のカードに基準の写しを取ってこられなかった: {detail}"
        try:
            self._write_baseline_not_delivered(base, copy.experiment, reason)
        except OSError as exc:
            self._drop_baseline_copy(card)
            ctx.notes.append(
                f"{card.card_id}: 比較の基準の実験を渡さずに起動する（{BASELINE_COPY_TRIES} 回"
                f"試しても写しを用意できず、理由のファイルも置けない: {exc}）"
            )
            return True, None, 0
        ctx.notes.append(
            f"{card.card_id}: 比較の基準の実験 {copy.experiment} の写しを {BASELINE_COPY_TRIES} 回"
            f"試しても用意できないので、理由のファイルだけを渡して起動する（{detail}）"
        )
        return True, base, 0

    def _count_baseline_copy_try(self, card: CardState) -> int:
        """写しの試みの失敗を 1 つ数え、この版で何回目かを返す（版が変われば 1 から数え直す。
        D45 第18節の仮置き A3a-20 の残り = B）。"""
        record = card.checks.get(_BASELINE_COPY_TRIES_CHECK)
        count = 0
        if isinstance(record, dict) and record.get("version") == card.version:
            value = record.get("count")
            if isinstance(value, int) and not isinstance(value, bool):
                count = max(0, value)
        count += 1
        card.checks[_BASELINE_COPY_TRIES_CHECK] = {"version": card.version, "count": count}
        return count

    @staticmethod
    def _write_baseline_not_delivered(base: Path, experiment: str, reason: str) -> None:
        """写しのルートディレクトリに、基準の実験の版のディレクトリと理由のファイルだけを置く
        （D45 第18節の仮置き A3a-20 = B）。形は計算機の係が置くものと同じ
        （`{"schema_version": 1, "experiment": <基準>, "reason": <理由>}`。キーの順・字下げ 2・
        末尾の改行）。書けなければ書きかけを消して `OSError` を上げる。"""
        from odyssey_fx.app.baseline_source import NOT_DELIVERED_FILE

        prefix = version_prefix(experiment, baseline_delivery.BASELINE_VERSION)
        payload = {"schema_version": 1, "experiment": experiment, "reason": reason}
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        target = base / prefix / NOT_DELIVERED_FILE
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError:
            shutil.rmtree(base, ignore_errors=True)
            raise

    def _fetch_baseline_copy(self, remote: ObjectStore, copy: _BaselineCopy, base: Path) -> None:
        """`base` の下に `runs/experiments/<基準>/v1/` と `runs/<run_id>/` を取ってくる。

        取ってきた版のディレクトリの経路の区間の run が計画と違えば（数えた後に保存先が変わった）
        `ToolFailure`（大きさを確かめていない run を取ってこない）。
        """
        from odyssey_fx.app.baseline_source import baseline_path_run_ids

        prefix = version_prefix(copy.experiment, baseline_delivery.BASELINE_VERSION)
        if not fetch_version_dir(VersionDir(remote, prefix), base / prefix).objects:
            raise ToolFailure(f"研究の保存先に {prefix}/ が無い")
        if baseline_path_run_ids(base / prefix) != copy.runs:
            raise ToolFailure(
                f"基準の実験 {copy.experiment} の経路の区間の run が数えた後に変わった"
            )
        for run_id in copy.runs:
            source = VersionDir(remote, f"runs/{run_id}")
            if not fetch_version_dir(source, base / "runs" / run_id).objects:
                raise ToolFailure(f"研究の保存先に runs/{run_id}/ が無い")

    # --- 発想役（D25 §3.7・§5.3。決定 153） ----------------------------------------------------

    def _ideator(self, ctx: _Context) -> None:
        ideator = ctx.state.ideator
        running = ideator.get("running")
        if running is None:
            if (
                self._stopped(ctx)
                or ctx.state.cards_pr is not None
                or ctx.state.cards_sending is not None
                or self._worker_busy(ctx, None)  # きっかけを使う前に確かめる（使い切らない）
            ):
                return
            view = self._view(ctx)
            # AI の口が上限に達している間は起動しない（決定 256、D27 の仮置き 22）。きっかけは
            # 使わずに残す。設定が壊れていれば `ToolFailure`（起動しない）。
            if "ai" in self._full_mouths(ctx, view):
                return
            capacity = ai_capacity(view)
            if capacity <= 0:
                return
            empty = not queued_cards(view) or all(
                card_id in ctx.state.cards for card_id in queued_cards(view)
            )
            trigger = None
            if ideator.get("extra"):
                trigger = "extra"
            elif ideator.get("after_done"):
                trigger = "after_done"
            elif empty and not ideator.get("queue_empty_used"):
                trigger = "queue_empty"
            if trigger is None:
                return
            # 種類ごとの数と直近の並び（D47 §5.3、決定 D47-5・D47-P5）: 毎回 main のカードから作り、
            # 次の起動に持ち越さない（実行中の間だけ起動の文として状態に残る）。並びを作れなくても
            # 起動する（表示だけなので、起動を止めない。数は出す）。
            kinds, unordered = kinds_for_launch(
                view, lambda cards: self.ports.git.card_first_seen(ctx.origin, cards)
            )
            if unordered is not None:
                ctx.notes.append(f"発想の種類の並びを作れない（数だけを渡す）: {unordered}")
            ideator.pop(trigger, None)
            if trigger == "queue_empty":
                ideator["queue_empty_used"] = True
            ideator["trigger"] = trigger
            self.events.add(ctx.now, "ideator_run")
            self._worker(ctx, None, "ideator", {"capacity": str(capacity), "kinds": kinds})
            return
        # 実行中に AI の口が上限に達したなら、書けなくても `QUEUE_EMPTY` で止めない（D27 の
        # 仮置き 22。止まる条件を増やさない）。設定が壊れていても終わりは読む（エージェントは同時に
        # 1 つまでなので、読まないとカードのエージェントを待たせる）。そのときも止まりを足さない。
        try:
            ai_full = "ai" in self._full_mouths(ctx, self._view(ctx))
        except ToolFailure as exc:
            ctx.notes.append(f"ツールの失敗（次の 1 歩でやり直す）: {exc}")
            ai_full = True
        poll = self._worker(ctx, None, "ideator", running.get("extra"))
        if poll is None:
            return
        trigger = ideator.pop("trigger", None)
        accepted: dict[str, bytes] = {}
        # 受け取った兄弟の組 → 枚数（D47 §11.5 の PR4-18。週の要約の発想役の行）。
        siblings: dict[str, int] = {}
        # 捨てた理由ごとの件数（D47 §9 の週の要約の行）。種類の札では捨てない（決定 D47-5）。
        reasons: dict[str, int] = {}
        output = poll.output
        if poll.status is WorkerStatus.DONE and isinstance(output, IdeatorOutput):
            view = self._view(ctx)
            read_paths = output.read_paths
            # 空き → 第3.5節の 1〜6 → 兄弟の決まりの順（D47 §6.2・§6.3、D47 実装 PR 4）。
            plan = plan_siblings(
                output.cards,
                ai_capacity(view),
                lambda raw, taken: self._accept_ai_card(view, raw, read_paths, taken),
            )
            reasons.update(plan.reasons)
            accepted, lost, siblings = _with_idea_ids(plan, running.get("started_at"))
            if lost:
                reasons[DISCARD_CHECK_FAILED] = reasons.get(DISCARD_CHECK_FAILED, 0) + lost
            if output.unwritable is not None:
                self._keep_unwritable(ctx, running, output.unwritable)
        self.events.add(
            ctx.now,
            "cards_written",
            count=len(accepted),
            sibling_groups=len(siblings),
            sibling_cards=sum(siblings.values()),
        )
        discarded = sum(reasons.values())
        self.events.add(
            ctx.now, "cards_discarded", count=discarded, reasons=dict(sorted(reasons.items()))
        )
        if accepted:
            stamp = ctx.now.strftime("%Y%m%dT%H%M%SZ")
            files: dict[str, bytes | None] = {
                card_path("queue", card_id): raw for card_id, raw in accepted.items()
            }
            text = cards_pull(
                stamp=stamp,
                cards=sorted(accepted),
                at=format_time(ctx.now),
                files={path: body for path, body in files.items() if body is not None},
            )
            # コミットと送信待ちを全体の状態に残してから送る（送信が失敗しても、受け取ったカードを
            # 失わずに次の 1 歩が送り直す。`_cards_pr`）。
            ctx.state.cards_sending = self._prepare_pr(
                ctx, files, text, record={"cards": sorted(accepted)}
            )
            self._flush_cards(ctx)
        elif trigger in {"queue_empty", "extra"} and not self._has_takeable(ctx):
            if ai_full:
                # 止まりを足さない代わりに、使ったきっかけを戻す（上限を上げた・設定を直した後の
                # 1 歩で発想役を起動し直し、書けなければそのとき `QUEUE_EMPTY` で止まる。Codex
                # 1 巡目の指摘 1）。上限の間は起動の側が起動しない。
                ideator["trigger"] = trigger
                self._ideator_keep_trigger(ideator)
            else:
                self._stop_global(ctx, "QUEUE_EMPTY")

    @staticmethod
    def _ideator_keep_trigger(ideator: dict[str, Any]) -> None:
        """発想役が書く前に終わった（利用上限・起動できない）: 使った起動のきっかけを戻す。

        きっかけ（`done/` に移った後の 1 回・仮説カードキューが空のときの 1 回・人間の答えの 1 回）
        は起動のときに使い切るので、戻さないと、利用上限の停止に「回復を待って続ける」と答えた後も
        発想役が起動し直さず、仮説カードキューが空の停止も出ない（D25 §4.7 の `USAGE_LIMIT` の 1
        「次の作業役の起動がまた上限の応答で終われば、新しい止まり」。Codex 7 巡目の指摘 2）。
        """
        trigger = ideator.pop("trigger", None)
        if trigger == "queue_empty":
            ideator.pop("queue_empty_used", None)
        elif trigger in {"after_done", "extra"}:
            ideator[trigger] = 1

    def _keep_unwritable(self, ctx: _Context, running: Mapping[str, Any], raw: bytes) -> None:
        """書けない種類のファイルの形を検査し、起動ごとの記録を版管理の外に残す（D47 §5.4、決定
        D47-P10）。形が合わなければ中身を使わず、合わなかったことだけを残す（カードの受け取りと
        止まりは変えない）。起動の名前は発想役を起動した時刻から作る（同じ起動は同じ名前）。"""
        started = str(running.get("started_at") or format_time(ctx.now))
        try:
            stamp = parse_time(started).strftime("%Y%m%dT%H%M%SZ")
        except ValueError:
            stamp = ctx.now.strftime("%Y%m%dT%H%M%SZ")
        kinds, problem = parse_unwritable(raw)
        record = UnwritableRecord(
            launch=f"ideator-{stamp}", at=format_time(ctx.now), kinds=kinds, problem=problem
        )
        try:
            write_unwritable_record(self.paths.runner_dir / UNWRITABLE_DIR, record)
        except (OSError, ToolFailure) as exc:
            # 受け取ったカードを失わないよう、記録の失敗では受け取りを止めない（表示だけの記録）。
            ctx.notes.append(f"書けない種類の記録を残せない: {exc}")
            return
        if problem is not None:
            ctx.notes.append(f"発想役の書けない種類のファイルの形が合わない（使わない）: {problem}")

    def _has_takeable(self, ctx: _Context) -> bool:
        return any(card_id not in ctx.state.cards for card_id in queued_cards(self._view(ctx)))

    def _accept_ai_card(
        self,
        view: RepoView,
        raw: bytes,
        read_paths: Sequence[str],
        accepted: Mapping[str, bytes],
    ) -> tuple[str, bytes] | None:
        """発想役のカードに第3.5節の 1〜6 を当てる（7 は取り出しの後。D25 §5.3 の 5）。

        新しく足すカードなので書式の版 3 を求める（D47 §3.2、決定 D47-P3）。発想の識別子
        `idea_id` は Voyager Research Engine が付ける項目なので、発想役が書いたカードは捨てる
        （D47 §6.2。付け方は `_with_idea_ids`）。兄弟の組の名前は、呼ぶ前に外してある
        （`ideas.plan_siblings`）。
        """
        try:
            data = yaml.safe_load(raw.decode("utf-8"))
        except (UnicodeDecodeError, yaml.YAMLError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("id"), str):
            return None
        if data.get("mouth") != "ai" or "idea_id" in data:
            return None
        try:
            card_id = available_card_id(view, data["id"])
        except (ToolFailure, ValueError):
            return None
        if card_id in accepted:
            return None
        if card_id != data["id"]:
            renamed = _rename_card(raw, card_id)
            if renamed is None:
                return None
            raw = renamed
        try:
            screening = screen_card(
                view,
                raw,
                path=card_path("queue", card_id),
                allowed_read_paths=read_paths,
                new_card=True,
            )
        except ToolFailure:
            return None
        if not screening.passed and screening.reason != CARD_PREREG_REJECTED:
            return None
        return card_id, raw

    def _flush_cards(self, ctx: _Context) -> None:
        sending = ctx.state.cards_sending
        if sending is None:
            return
        self.store.save_global(ctx.state)
        number = self._deliver(sending)
        cards = list((sending.get("record") or {}).get("cards", []))
        ctx.state.cards_pr = {"number": number, "cards": cards}
        ctx.state.cards_sending = None

    def _cards_pr(self, ctx: _Context) -> None:
        """発想役のカードの定型 PR の段（D25 §5.3 の 5、D32 の決定 7・仮置き 12・24）。

        1 歩の中の順（D32 §4.5）: (1) 落ちたと数えた PR の並びの各 PR を読み、
        どれかが（Voyager Research Engine の外で）merge されていれば `ci` を 0 に戻して並びを
        空にする。(2) その後に、いま追っている PR の結果を当てる。(1) を先にするのは、古い PR の
        merge（以前の成功）で、同じ 1 歩に起きた新しい失敗を消さないため。並びの PR を読めなければ
        （ツールの失敗）、(2) も当てずに次の 1 歩でやり直す（順を崩さない）。全体の停止の間も当てる
        （止まりは外さない。外すのは人間の答え）。
        """
        self._flush_cards(ctx)
        self._failed_cards_prs(ctx)
        pull = ctx.state.cards_pr
        if pull is None:
            return
        number = int(pull["number"])
        status = self._request_merge(ctx, number, self._pr_status(ctx, number))
        if status.state is PrState.MERGED:
            ctx.state.cards_pr = None
            self._clear_failure(ctx, FAIL_CI)
            return
        # 開いている間は時計を当てる（止まりは全体。D33 の決定 4。落ちなら時計を持たず、止まりの
        # 並びにあれば issue に 1 回書く。仮置き 9。ほかの PR の `_poll_pr` と同じ順）。
        self._watch_merge(ctx, pull, number, status, kind="cards", card=None)
        failed = status.state is PrState.OPEN and status.checks is Checks.FAIL
        # 1 回目の落ちは閉じずに検査を 1 回実行し直し、次の 1 歩で読み直す（ほかの PR と同じ。
        # 人間の決定「(a) 誤った閉じ = ほかの PR と同じにする（推奨）」。2026-12-02。段の外なので、
        # 再実行のツールの失敗は 2 歩で諦める）。閉じられたのを見たときは実行し直さない。
        if failed and self._rerun_once(ctx, pull, f"CI_FAILED:{number}", number, give_up=True):
            ctx.notes.append(f"発想役のカードの PR #{number} の検査が落ちた: 1 回実行し直す")
            return
        if status.state is PrState.CLOSED or failed:
            # 2 回目の落ち・閉じられた: カードは仮説カードキューに入らない。
            # 失敗の種類 CI_FAILED として数える（D25 §5.3 の 5）。番号は並びに残し、次の PR を
            # 作っても捨てない（D32 の決定 7。後で開き直されて merge されうる）。手放す・数える・
            # 並びに足すは同じ保存に入る（2 度は数えない）。
            if status.state is PrState.OPEN:
                self._close_pr(ctx, number)
            ctx.state.cards_pr = None
            if number not in ctx.state.ci_failed_cards_prs:
                ctx.state.ci_failed_cards_prs.append(number)
            self._count_failure(ctx, FAIL_CI)

    def _failed_cards_prs(self, ctx: _Context) -> None:
        """落ちたと数えた発想役のカードの PR のどれかが後で merge されていれば、`ci` を 0 に戻し、
        並びを空にする（D32 の決定 7、仮置き 12 の (i)）。閉じられたまま・開いたままなら残す。"""
        for number in list(ctx.state.ci_failed_cards_prs):
            if self._pr_status(ctx, number).state is PrState.MERGED:
                self._clear_failure(ctx, FAIL_CI)
                ctx.notes.append(
                    f"落ちたと数えた発想役のカードの PR #{number} が merge された: "
                    "CI の落ちの連続の数を 0 に戻した"
                )
                return

    # --- merge の後の検証（D33 の決定 6・11、仮置き 6・7・15） -------------------------------

    def _merge_checks(self, ctx: _Context) -> None:
        """Voyager Research Engine の頼みで入った merge ごとに、main の規則の評価の記録の結果を
        読む。

        `bypass` なら全体の止まり `MERGE_BYPASSED`（決定 6。入ったものは戻さない）。`pass` なら
        何もしない。見つからない・読めないときは次の 1 歩で読み直し、merge から 1 時間たっても
        確かめられなければ、止めずに知らせの issue に書く（決定 11、仮置き 6・15）。記録は 1 歩に
        1 回だけ読む（直近 1 日の一覧）。
        """
        state = ctx.state
        if not state.merge_checks:
            return
        try:
            results: Mapping[str, str] | None = self.ports.github.merge_rule_results()
        except ToolFailure as exc:
            results = None
            ctx.notes.append(f"規則の評価の記録を読めない（次の 1 歩で読み直す）: {exc}")
        for item in list(state.merge_checks):
            number, commit = int(item["pr"]), str(item["commit"])
            result = None if results is None else results.get(commit)
            # 止まり・知らせ（issue の作成・追記）が済んでから検証待ちから外す（途中で失敗したら
            # 残り、次の 1 歩で同じ結果からやり直す。止まり・知らせを失わない）。
            if result == "pass":
                state.merge_checks.remove(item)
                self.events.add(ctx.now, "merge_verified", pr=number)
            elif result == "bypass":
                self._merge_bypassed(ctx, number, commit)
                state.merge_checks.remove(item)
                self.events.add(ctx.now, "merge_bypassed", pr=number)
            elif ctx.now - parse_time(str(item["merged_at"])) >= MERGE_CHECK_WAIT:
                if results is None:
                    why = "規則の評価の記録を読めない"
                elif result is None:
                    why = "規則の評価の記録に見つからない"
                else:
                    why = f"規則の評価の記録の結果が {result}"
                self._notice_unverified(ctx, number, commit, why)
                state.merge_checks.remove(item)
                self.events.add(ctx.now, "merge_unverified", pr=number)

    def _merge_bypassed(self, ctx: _Context, number: int, commit: str) -> None:
        """Voyager Research Engine が頼んだ merge が迂回だった: 全体の止まり（決定 6）。
        既に同じ止まりがあれば、その issue に 1 行足す（新しい issue を作らない。D25 §4.3）。"""
        line = f"PR #{number} の merge（{commit[:7]}）が、規則の評価の記録で迂回（bypass）だった"
        existing = ctx.state.find_reason("MERGE_BYPASSED")
        if existing is not None:
            if existing.issue is not None:
                self.ports.github.comment(existing.issue, f"追記: {line}。")
            return
        self._stop_global(
            ctx,
            "MERGE_BYPASSED",
            line,
            question=(
                f"Voyager Research Engine が頼んだ PR #{number} の merge（{commit[:7]}）が、"
                "規則の評価の記録で迂回（bypass）だった。止めたまま原因を調べるか"
            ),
        )

    def _notice_unverified(self, ctx: _Context, number: int, commit: str, why: str) -> None:
        """「迂回か確かめられなかった」を、答えを求めない知らせの issue に書く（決定 11、仮置き
        15）。開いている知らせの issue があれば 1 行追記し、無ければ（人間が閉じた後を含む）新しく
        作る。Voyager Research Engine は止まらず、この issue のコメントを読まない。"""
        state = ctx.state
        line = notice_line(pr=number, commit=commit, at=format_time(ctx.now), why=why)
        if state.notice_issue is not None and state.notice_issue in self.ports.github.open_issues(
            NOTICE_TITLE
        ):
            self.ports.github.comment(state.notice_issue, line)
            return
        state.notice_issue = self._create_issue(
            title=NOTICE_TITLE, body=notice_body(line), label=NOTICE_LABEL
        )

    # --- 週の要約・4 週の報告（D25 §7・§4.8） -----------------------------------------------------

    def _weekly(self, ctx: _Context) -> None:
        now_jst = ctx.now.astimezone(JST)
        monday = (now_jst - timedelta(days=now_jst.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        if now_jst < monday + timedelta(hours=9):
            return
        previous = monday - timedelta(days=7)
        key = previous.strftime("%Y-%m-%d")
        state = ctx.state
        if state.weekly_last_week == key:
            return
        if state.weekly_issue is None:
            state.weekly_issue = self._create_issue(
                title=WEEKLY_TITLE,
                body="Voyager Research Engine の週の要約（D25 §7）。"
                "毎週月曜 09:00 JST の後に 1 つのコメントを書く。"
                "成績の数値・判定の値は書かない。止めたいときは「止めて」だけのコメントを書く。\n",
                label=WEEKLY_LABEL,
            )
        counts = self._weekly_counts(ctx, previous.astimezone(UTC), monday.astimezone(UTC))
        body = weekly_body(
            start=previous.strftime("%Y-%m-%d"),
            end=(monday - timedelta(days=1)).strftime("%Y-%m-%d"),
            counts=counts,
        )
        header = body.splitlines()[0]
        # 前の 1 歩が書いた後、週を保存する前に止まった: 同じ週を二度書かない。
        if not any(
            comment.body.splitlines()[:1] == [header]
            for comment in self.ports.github.comments(state.weekly_issue)
        ):
            self.ports.github.comment(state.weekly_issue, body)
        state.weekly_last_week = key

    def _four_weeks(self, ctx: _Context) -> bool:
        last = ctx.state.last_human_answer_at
        return last is not None and ctx.now - parse_time(last) >= FOUR_WEEKS

    def _weekly_counts(self, ctx: _Context, start: datetime, end: datetime) -> WeeklyCounts:
        tally: dict[str, int] = {}
        stops: dict[str, int] = {}
        hours = 0.0
        deleted_files = deleted_bytes = 0
        s3_files = s3_bytes = 0
        written = discarded = 0
        sibling_groups = sibling_cards = 0
        discard_reasons: dict[str, int] = {}
        taken = {"human": 0, "ai": 0}
        taken_places: dict[str, int] = {}
        for item in self.events.between(start, end):
            kind = str(item["kind"])
            if kind in _RUN_EVENTS and str(item.get("card")).startswith(BASELINE_STATE_PREFIX):
                # 種類を分ける前に書いた行: 基準の試みの run は識別子の頭で見分けて数えない。
                continue
            tally[kind] = tally.get(kind, 0) + 1
            if kind == "stop_new":
                stops[str(item.get("reason"))] = stops.get(str(item.get("reason")), 0) + 1
            elif kind == "run_done":
                hours += float(item.get("hours", 0.0))
            elif kind == "deleted":
                deleted_files += int(item.get("files", 0))
                deleted_bytes += int(item.get("bytes", 0))
            elif kind == "s3_deleted":
                s3_files += int(item.get("files", 0))
                s3_bytes += int(item.get("bytes", 0))
            elif kind == "cards_written":
                written += int(item.get("count", 0))
                # その週に受け取った兄弟の組と枚数（D47 §11.5 の PR4-18）。古い出来事は 0。
                sibling_groups += int(item.get("sibling_groups", 0))
                sibling_cards += int(item.get("sibling_cards", 0))
            elif kind == "cards_discarded":
                discarded += int(item.get("count", 0))
                # 理由ごとの件数（D47 §9）。理由を書いていない古い出来事は「記録なし」に出る。
                given = item.get("reasons")
                if isinstance(given, dict):
                    for reason, value in given.items():
                        discard_reasons[str(reason)] = discard_reasons.get(str(reason), 0) + int(
                            value
                        )
            elif kind == "card_taken":
                mouth = str(item.get("mouth"))
                taken[mouth] = taken.get(mouth, 0) + 1
                if item.get("place") is not None:
                    place = str(item["place"])
                    taken_places[place] = taken_places.get(place, 0) + 1
        view = self._view(ctx)
        queue = [card_id for card_id in queued_cards(view) if card_id not in ctx.state.cards]
        # 種類ごとの数（D47 §5.3 の 3 の (b)。main のカードから毎回作る。並びは出さない）と、
        # その週に受け取った書けない種類の記録（§5.4）。
        idea_kinds = kind_counts(ideas_of(ai_kind_cards(view)))
        records = list(read_unwritable_records(self.paths.runner_dir / UNWRITABLE_DIR, start, end))
        unwritable = tuple(
            (record.launch, item.idea_kind, item.missing)
            for record in records
            if record.problem is None
            for item in record.kinds
        )
        # 答えを求めない理由（`MAIN_CI_FAILED`）は答え待ちに数えない（D33 の仮置き 25）。
        waiting = sum(1 for item in ctx.state.reasons if options_for(item.reason)) + sum(
            len(card.reasons) for card in ctx.cards.values()
        )
        # 答え待ちのうち、AWS の起動だけを止めている理由（全体の停止ではない。D40 §3.3.1）。
        aws_launch = len(ctx.state.aws_launch_reasons())
        needs = sum(
            1 for card in ctx.cards.values() if card.find_reason("REVIEW_NEEDS_DECLARATION")
        )
        cloud: dict[str, Any] = {}
        if self.ports.cloud is not None:
            # 月の費用の 1 行（D37 §12 の順 7）: 要約する週の終わりの月（UTC。起こした月に数える）
            # を、月の上限の判定と同じ数え（`month_spend`）で書く。
            settings = self.ports.cloud.settings
            spend = month_spend(
                self.jobs.all(),
                month=month_of(end - timedelta(seconds=1)),
                now=ctx.now,
                prices=settings.prices,
            )
            cloud = {
                "cloud_month": spend.month,
                "cloud_used_usd": spend.used,
                "cloud_reserved_usd": spend.reserved,
                "cloud_storage_usd": spend.storage,
                "cloud_budget_usd": settings.monthly_budget_usd,
            }
        return WeeklyCounts(
            taken_human=taken.get("human", 0),
            taken_ai=taken.get("ai", 0),
            taken_places=taken_places,
            finished=tally.get("card_finished", 0),
            rejected=tally.get("card_rejected", 0),
            queue_human=sum(1 for card_id in queue if card_id.startswith("h-")),
            queue_ai=sum(1 for card_id in queue if card_id.startswith("a-")),
            runs_done=tally.get("run_done", 0),
            runs_failed=tally.get("run_failed", 0),
            runs_paused=tally.get("run_paused", 0),
            run_hours=hours,
            gate_pass=tally.get("gate_pass", 0),
            gate_fail=tally.get("gate_fail", 0),
            entrance_pass=tally.get("entrance_pass", 0),
            entrance_fail=tally.get("entrance_fail", 0),
            review_advance=tally.get("review_advance", 0),
            review_not=tally.get("review_not", 0),
            review_deferred=tally.get("review_deferred", 0),
            stops_new=stops,
            stops_waiting=waiting,
            stops_waiting_aws_launch=aws_launch,
            ideator_runs=tally.get("ideator_run", 0),
            cards_written=written,
            cards_discarded=discarded,
            sibling_groups=sibling_groups,
            sibling_cards=sibling_cards,
            discard_reasons=discard_reasons,
            idea_kinds=idea_kinds,
            unwritable=unwritable,
            unwritable_rejected=sum(1 for record in records if record.problem is not None),
            disk_free_gb=self.ports.system.free_disk_bytes(self.paths.repo) / 1000**3,
            deleted_files=deleted_files,
            deleted_gb=deleted_bytes / 1000**3,
            four_weeks=self._four_weeks(ctx),
            needs_declaration=needs,
            merges_bypassed=tally.get("merge_bypassed", 0),
            merges_unverified=tally.get("merge_unverified", 0),
            main_ci_failed=stops.get("MAIN_CI_FAILED", 0),
            main_ci_waited=tally.get("main_ci_waited", 0),
            merge_hold=ctx.state.merge_hold(),
            launch_waits_record=ctx.state.exec_pr is not None,
            s3_deleted_files=s3_files,
            s3_deleted_gb=s3_bytes / 1000**3,
            **cloud,
        )


_LEDGER_FILES: Final = frozenset({TRIAL_LEDGER, REVIEW_LEDGER})
#: 関門の項目 3 の外の仕事の処理の名前の頭（`report-v<版>`。D37 の仮置き 25）。
_REPORT_PROC: Final = "report-v"
#: 関門のレポートの作り直しの外の仕事の時間の上限（秒。本 PR の仮置き。D37 §9.1 の未実測の
#: 10〜20 分の見込みに余裕を持たせた）。
REPORT_LIMIT_SECONDS: Final = 2 * 3600
#: 計算機が上げる審査台帳の写しの名前（`jobs/<id>/adoption_reviews.jsonl`。実装 PR 3）。
REVIEW_COPY: Final = "adoption_reviews.jsonl"
#: 外の仕事の時間の上限で消した終了コード（`detached.py` の `EXIT_TIMED_OUT` と同じ。D37 §5.5）。
EXIT_TIMED_OUT: Final = 124
#: 審査のコマンドの結果の終了コード（0 = 進める・7 = 進めない・8 = 延期。`_c10_review`）。
_REVIEW_CODES: Final = frozenset({0, 7, 8})
#: 起こす呼び出しの途中の印（外の仕事の記録の `note`。次の 1 歩の照合 e3 の材料）。
_LAUNCHING: Final = "launching"
_CONFLICT_KINDS: Final = ("RUN_ARTIFACT_CONFLICT", "VERSION_DIR_CONFLICT")


def _cloud_failed_text(record: JobRecord) -> str:
    """計算機の係が失敗として終わった仕事の問いの文（上げきれなかった物の種類だけ。場所・説明・
    成績は書かない。D37 §5.2.1 の 16）。"""
    if record.status == DONE_STATUS_UNKNOWN:
        return f"{record.note}（外の仕事 {record.job_id}）"
    kinds = "・".join(record.failures) or "種類なし"
    return (
        f"計算機の係が結果を上げきれずに失敗として終わった（done.json の status が failed。"
        f"上げきれなかった物の種類: {kinds}。上げきれた物は反映済み。外の仕事 {record.job_id}）"
    )


def _lost_lines(record: JobRecord) -> tuple[str, ...]:
    """食い違いの止まりの問いに足す行（`done.json` の前に計算機が消えたときだけ。反映の計画と
    正本の照らし。物の名前は書かない）。"""
    return (record.note,) if record.status == DONE_STATUS_UNKNOWN else ()


def _note_unasked(ctx: _Context, card: CardState, exc: ToolFailure) -> None:
    """再現の止まりの問いの issue を書けなかった: 印・予約を残して次の 1 歩でやり直す（ツールの
    失敗に数えない。数えると、書けたときに別の問いが重なる）。"""
    ctx.notes.append(f"{card.card_id}: 再現の止まりの問いを書けない（次の 1 歩でやり直す）: {exc}")


def _conflict_of(record: JobRecord) -> str | None:
    """外の仕事の `done.json` の食い違いの種類（run の詳細・版のディレクトリ。D37 §5.6）。"""
    return next((kind for kind in _CONFLICT_KINDS if kind in record.conflicts), None)


#: 開いている止まりに答え 3 を書き足したとき、それより前に issue にあった「3」だけの書き込みの記録
#: （`{"issue": 番号, "comments": [識別子…]}`。D37 §5.3.8 (9) の仮置き 12・13、D56 §6.4）。読み取り
#: 位置を戻したときだけ、もう当てた「1」「2」を `applied` に記録する（`_add_third_answer`）。
REPRO_SKIP_KEY: Final = "repro_skip_answers"
#: 終わったカードの再現の知らせの行の言葉（D56 §5.9 の決定 11）。
_FINISHED_REPRO_WORDS: Final = {
    EndKind.ENVIRONMENT: REPRO_NOTICE_ENVIRONMENT,
    EndKind.MISMATCH: REPRO_NOTICE_MISMATCH,
    EndKind.NO_RESULT: REPRO_NOTICE_COMMAND,
}


def _before_repro_mark(card: CardState, item: OpenReason, comment: str, number: int) -> bool:
    """答えとして読まない書き込みか: 答え 3 の書き足しより前の「3」（D37 §5.3.8 (9) の仮置き 12、
    D56 §6.4）か、読み取り位置を戻す前にもう当てた「1」「2」（`_add_third_answer`）。"""
    if item.variant not in {REPRO_CONFLICT, REPRO_REDO}:
        return False
    skip = card.checks.get(REPRO_SKIP_KEY)
    if not isinstance(skip, dict) or skip.get("issue") != item.issue:
        return False
    return comment in (skip.get("comments" if number == 3 else "applied") or [])


def _repro_conflict_job(card_id: str, detail: str) -> str | None:
    """再現の仕事の食い違いの止まりの細部の文「外の仕事 <カード>-reproduce-v1-a<n>（reproduce）」
    （`_cloud_poll_procs` が書く形）から、その仕事の識別子を取る。違う形なら `None`
    （D37 §5.3.8 の確認 4）。"""
    found = re.fullmatch(rf"外の仕事 ({re.escape(card_id)}-reproduce-v1-a\d+)（reproduce）", detail)
    return found.group(1) if found is not None else None


def _first_repro_problems(record: JobRecord | None, card_id: str, locked: int | None) -> list[str]:
    """1 回目の再現の結果を採る前の機械の検査（D37 §5.3.8 の確認 5）。合わない点の文の並び
    （空なら採ってよい）。食い違った物の名前は読まない（決定 4）。"""
    if record is None:
        return ["仕事の記録が無い"]
    if record.card_id != card_id or record.kind != "reproduce":
        return ["このカードの再現の仕事の記録でない"]
    problems: list[str] = []
    if record.status != DONE_STATUS_OK:
        problems.append(f"正常に終わっていない（status が {record.status or '無い'}）")
    if record.timed_out:
        problems.append("時間の上限で消した")
    if set(record.conflicts) != {"VERSION_DIR_CONFLICT"}:
        kinds = "・".join(sorted(set(record.conflicts))) or "無い"
        problems.append(f"食い違いの種類が版のフォルダの食い違いだけでない（{kinds}）")
    if record.exit_code is None:
        # 値が無いのは不一致の証拠でなく「確かめられない」ので当てない（仮置き 6 の人間の決定
        # 2026-12-14。ふつうの再現の終わりの読み方 `_cloud_poll_procs` は変えない）。
        problems.append("終了の値が無い（一致か不一致かを確かめられない）")
    elif locked is not None and record.exit_code == locked:
        problems.append(f"終了の値が元の版のロックの拒否（{record.exit_code}）")
    return problems


#: 実験設定の中で、評価のコマンドが snapshot の識別子として開く項目（`app/config/experiment*.py`）。
_SNAPSHOT_KEYS: Final = ("snapshots", "conversion_snapshots", "snapshot", "conversion_snapshot")


def _snapshot_values(value: object) -> list[str]:
    """項目の値の snapshot の識別子（組ごとの対応表か、単一の文字列）。"""
    if isinstance(value, dict):
        return [str(item) for item in value.values() if isinstance(item, str)]
    if isinstance(value, str):
        return [value]
    return []


def _cloud_disk(trials: int) -> int:
    """計算機のディスク（GiB。30 GB ＋ 4 GB × 試行の数、上限 200 GB。D37 の仮置き 6）。"""
    return min(200, 30 + 4 * max(1, int(trials)))


#: `place: auto` で取り出さなかった 1 歩の理由の記録（`runs/runner/state/cloud/` の下）。
_INTAKE_HOLD_FILE: Final = "intake_hold.json"
#: 場所の記録を読めないカードの知らせの記録の名前（`runs/runner/state/notices/<名前>.json`。
#: D40 §8.7 の DA4）。
_PLACE_NOTICE: Final = "place_unreadable"
#: 取り出さなかった理由の平易な文（D40 §3.1.3 の行 5〜8）。
_INTAKE_HOLD_TEXTS: Final = {
    REASON_AWS_LANE_BUSY: (
        "AWS に空きはあるが、AWS のカードが起動待ちまでの段にいる。その段を出るまで次のカードを"
        "取り出さない（Mac には回さない）"
    ),
    REASON_MAC_FULL: "AWS に空きが無く、Mac の重い処理の枠も空いていない",
    REASON_MAC_LANE_BUSY: "AWS に空きが無く、Mac のカードが起動待ちまでの段にいる",
    REASON_UNREACHABLE: "この 1 歩で研究の保存先（S3）に届かなかった。次の 1 歩でまた判定する",
}

#: スワップの値の版の研究期間の表（研究の run が読む口が開くファイル。`swap_table_store.py`）。
_SWAP_TABLE_FILE: Final = "table.csv"


class _Inputs(NamedTuple):
    """実験設定が読む入力の識別子（snapshot・スワップの値の版・幅の表の版）。"""

    snapshots: tuple[str, ...]
    swaps: tuple[str, ...]
    spreads: tuple[str, ...]


def _local_data_missing(snapshots_root: Path, inputs: _Inputs) -> list[str]:
    """手元に無い研究期間のデータ（D40 §5.1 の 1・2、§3.6、仮置き 5）。保存先は評価のコマンドの
    既定と同じ（snapshot のルートディレクトリの親の下）。名前だけで見る（中身・値は開かない。
    幅の表は SHA-256 も数える）。

    - snapshot: `<snapshot>/manifest.json` があり、`<snapshot>` の下の系列のディレクトリが 1 つ
      以上あり、どの系列のディレクトリにも研究期間の区分のディレクトリ `RESEARCH_HISTORY/` が
      あること（D40 §5.1 の 1。1 つでも欠ければ無いと数える。止めて問う側）。
    - スワップの値の版: `<値の版>/` に `manifest.json` と研究期間の表 `table.csv` があること
      （D40 §5.1 の 2）。
    - 幅の表の版: `<表の版>/` に `manifest.json` と `table.csv` があり、`table.csv` の SHA-256 が
      記録と同じこと（D37 §6.5.4）。
    """
    from odyssey_fx.app.composition import default_spread_tables_root, default_swap_tables_root
    from odyssey_fx.marketdata.domain.access import AccessClass

    swap_tables_root = default_swap_tables_root(snapshots_root)
    spread_tables_root = default_spread_tables_root(snapshots_root)
    research = AccessClass.RESEARCH_HISTORY.value
    missing: list[str] = []
    for name in inputs.snapshots:
        folder = snapshots_root / name
        series = [item for item in folder.iterdir() if item.is_dir()] if folder.is_dir() else []
        if (
            not (folder / "manifest.json").is_file()
            or not series
            or not all((item / research).is_dir() for item in series)
        ):
            missing.append(f"snapshot {name}（研究期間の区分 {research} を含む）")
    for name in inputs.swaps:
        folder = swap_tables_root / name
        if not (folder / "manifest.json").is_file() or not (folder / _SWAP_TABLE_FILE).is_file():
            missing.append(f"スワップの値の版 {name}")
    for name in inputs.spreads:
        problem = local_table_problem(spread_tables_root / name)
        if problem is not None:
            missing.append(f"幅の表の版 {name}（{problem}）")
    return missing


def _first_run_limit(trials: int) -> int:
    """AWS の探索の run の最初の試みの時間の上限（秒。1 台の中の並列の見積りの 2 倍。D37 の
    仮置き 36）。起こすとき（`_launch_cloud`）と取り出しの予算の空きの見込み（D40 §3.1.2 の b）が
    同じ値を使う。"""
    return 2 * estimate_seconds(trials, mode=PARALLEL)


def _copy_whole(source: Path, target: Path) -> None:
    """一時名に写してから置き換える（途中で書けなくなっても、書きかけの結果を残さない）。"""
    tmp = target.with_name(f".{target.name}.tmp")
    try:
        shutil.copyfile(source, tmp)
        os.replace(tmp, target)
    except OSError:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _failed_twice(count: int, detail: object) -> str:
    """事前スクリーニングなしで進める知らせの理由の文（決定 D46-P14）。"""
    return f"事前スクリーニングが {count} 回失敗（最後: {detail}）"


def _write_bytes(path: Path, data: bytes) -> None:
    """一時名に書いてから置き換える（書きかけの台帳を残さない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


#: 試行台帳の結末の行の判定のうち「満たす」（自動の削除で最後の版を残す。D25 §4.5 の 2）。
_MEETS: Final = frozenset({"MEETS_STANDARD", "MET_IN_MECHANISM_CHECK"})


def _json_line(item: Mapping[str, Any]) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n"


_ID_LINE: Final = re.compile(r'^id: "?(?P<value>[^"\n]+)"?$', re.MULTILINE)
_TITLE_LINE: Final = re.compile(r'^title: "?(?P<value>[^"\n]+)"?$', re.MULTILINE)


def _with_idea_ids(
    plan: SiblingPlan, started_at: object
) -> tuple[dict[str, bytes], int, dict[str, int]]:
    """受け取った兄弟に発想の識別子を 1 行足す（D47 §6.2、§11.5 の PR4-2 = A）。

    兄弟でないカードはそのまま。起動の時刻が読めない組は、その組のカードを全部検査に落ちたものと
    して捨てる（今の時刻で代えない。D47 §11.5 の PR4-19）。行を足せないカードは、そのカードだけを
    検査に落ちたものとして捨て、組の残りは受け取る（検査で減った組と同じ扱い。PR4-11。1 枚に
    減れば「作り方 1 つ」）。戻り値は受け取ったカードと、ここで捨てた枚数と、受け取った兄弟の組 →
    枚数（発想の識別子を付けた分）。
    """
    accepted: dict[str, bytes] = {}
    siblings: dict[str, int] = {}
    lost = 0
    groups = plan.groups()
    ideas = {group: idea_id_of(started_at, group) for group in groups}
    for card in plan.accepted:
        if card.group is None:
            accepted[card.card_id] = card.raw
            continue
        idea_id = ideas[card.group]
        raw = None if idea_id is None else with_idea_id(card.raw, idea_id)
        if raw is None:
            lost += 1
            continue
        accepted[card.card_id] = raw
        siblings[card.group] = siblings.get(card.group, 0) + 1
    return accepted, lost, siblings


def _rename_card(raw: bytes, new: str) -> bytes | None:
    """AI の口のカードの識別子に番号を足す（`id` と `title` の 2 行だけを書き換える。第3.2節）。"""
    text = raw.decode("utf-8")
    new_title = new.split("-", 2)[2]
    replaced = _ID_LINE.sub(f'id: "{new}"', text, count=1)
    replaced = _TITLE_LINE.sub(f'title: "{new_title}"', replaced, count=1)
    data = yaml.safe_load(replaced)
    if not isinstance(data, dict) or data.get("id") != new or data.get("title") != new_title:
        return None
    return replaced.encode("utf-8")
