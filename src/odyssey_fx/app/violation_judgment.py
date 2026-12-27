"""後から品質確認の条件違反と判定した閲覧を記録する管理コマンドの結線（ADR-0035 第3項）。

人間だけが使う管理コマンド `odyssey-fx gate judge-violation`（`app.cli`）の中身。人間が「この
品質確認の閲覧は条件 1・3・6 のどれかを満たしていなかった」と判定したとき、次をこの順で
fail-closed に行う（ADR-0035 第3項の「書き手と経路」。PR #110 の要決定 S3-A により S5a の前の
単独の PR で足した。D15 §2.2 の R4 の行の注記 (1)）。

1. 品質確認の閲覧の記録 `research/quality_access_log.jsonl` に**判定の行**を追記する（ロックの
   下。ADR-0035 第4項の 5・7）。同じ閲覧の識別子の判定の行が既にあれば追記を飛ばす（やり直し。
   PR #107 の要決定 S1-2）。
2. 違反の範囲（ADR-0035 第3項。partition の対象はその系列とその期間、原ファイルの対象はその
   銘柄の封印の区分の全体。PR #110 の仮置き S3-7）に重なる、既にあるすべての確定済みの snapshot の
   封印の区分の `SEALED` の partition に、消費の記録を `HoldoutAccessLog` を通して追記する。行は
   版 1（D09 §9.10.4。理由 `VIOLATION_JUDGMENT`、許可の識別子の欄は判定の行の識別子。R4 で
   版 0 から改めた。版 0 で書かれた行は版 0 のまま読む）。
3. 変更したファイルだけを commit し、origin の既定ブランチへ push する（ADR-0014 の消費遷移の
   直列化。ADR-0038 第8項の 3）。

書き込みを始める前に、記録の読込・閲覧の開始の行・partition の状態・暫定 snapshot（人間が
`_pending/_failed/` へよけておいた物を含む）・ロック・origin の状態をすべて確かめる。途中で
止まったときは、どこまで進んだかを件数と識別子だけで返し、部分的な commit を残さない。公開は
最終検証（`app.final_validation` の段 4）と同じ方式にそろえる（PR #117 の仮置き 3 への人間の
決定「最終検証側にそろえる」。2026-11-02）:

- push が断られたら、commit を取り消し、追記した判定の行と消費の記録も戻す（origin に届いて
  いない行は記録ではない。D09 §9.10.2・仮置き R2-2。`restore_on_reject`）。戻す先は、最初の
  追記の前に控えた中身（`restore_to`）で、コマンドの前からあった未 commit の行（品質確認の閲覧の
  記録、commit の前に止まった回の追記）は残す（ADR-0035 の 2026-12-27 の追補。2026-11-02 の追補の
  「commit 済みの内容へ戻す」を改めた）。やり直しは判定の行の追記から始め直す。前の回の判定の行が
  残っているときは、その行を使って続きから始める。取り消しが最後まで終わらなければ、「戻した」と
  言わずに、手元に残っていることがあると伝える（`undo_failed`）。
- push の結果が分からないとき（応答が途切れた）は、origin に尋ね直す（`confirm_unknown`）。
  届いていれば成功、届いていなければ断られたときと同じ扱い、尋ねられなければ commit を手元に
  残して止め、origin に届いたかを人間が確かめる。
- 追記や commit の途中で止まったときは、作業木に足した行を残し、やり直しで残りだけを足して
  commit する（判定の行が既にあれば追記を飛ばす。PR #107 の要決定 S1-2）。

終了コードは今までどおり（止まったら 1）。判定の行の追記のロックは追記の 1 回ごとに作って消す
ので、公開の時点では持っていない（消すロックは無い）。

**価格を読まない**: 読むのは品質確認の閲覧の記録・manifest・消費の記録だけで、partition の
足（価格）を開かない。出力は件数・識別子・時刻だけ。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

# 現在時刻と乱数の識別子の補助は `app/_clock.py` に寄せた（D35 の PR 3-2）。元の名前を別名で残す。
from odyssey_fx.app._clock import new_id as _new_id
from odyssey_fx.app._clock import now_utc as _now
from odyssey_fx.app.sealed_intake import SnapshotSealedPartition, snapshot_sealed_partitions
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.application.ports import (
    HoldoutAccessLog,
    HoldoutAccessLogStop,
    PushOutcomeUnknown,
)
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.adapters.quality_access_log_store import (
    QUALITY_ACCESS_LOCK_PATH,
    QUALITY_ACCESS_LOG_PATH,
    QualityAccessLogFile,
)
from odyssey_fx.marketdata.application.snapshot_access import PENDING_DIRECTORY
from odyssey_fx.marketdata.domain.access import HoldoutState
from odyssey_fx.marketdata.domain.consumption_log import ConsumptionReason, ConsumptionRow
from odyssey_fx.marketdata.domain.errors import HoldoutStateUnknown, MarketDataValueError
from odyssey_fx.marketdata.domain.quality_access import (
    RESEARCH_QUALITY_CLASSES,
    QualityAccessJudgment,
    QualityAccessLogFailure,
    QualityAccessStart,
    QualityLogAppendRefused,
    violation_scopes,
)
from odyssey_fx.marketdata.domain.sealed_state import ViolationScope
from odyssey_fx.marketdata.domain.snapshot import SnapshotManifest

__all__ = [
    "CONSUMPTION_PURPOSE",
    "JudgmentPlan",
    "JudgmentProgress",
    "ViolationJudgmentStopped",
    "judge_violation",
    "plan_judgment",
]

#: 消費の行の理由（版 1 の `reason`。D09 §9.10.4。版 0 の時代は `purpose` の頭に書いた）。
CONSUMPTION_PURPOSE: Final = ConsumptionReason.VIOLATION_JUDGMENT.value

#: 人間が受入れのやり直しの前に暫定 snapshot を退避する（よける）置き場の名前（`_pending/` の下。
#: ADR-0036 第7項。よけた物は分類・確定・承認の対象にならないが、違反の判定は中身の一覧も見る）。
_SET_ASIDE_DIRECTORY: Final = "_failed"


@dataclass(slots=True)
class JudgmentProgress:
    """管理コマンドがどこまで進んだか（止まったときの報告にも使う。件数と識別子だけ）。"""

    access_id: str
    judgment_row_id: str | None = None
    #: `True` はこの回に判定の行を追記した、`False` は既にあった（やり直し）、`None` はまだ。
    judgment_appended: bool | None = None
    covered: int = 0
    already_consumed: int = 0
    to_consume: int = 0
    consumed_now: int = 0
    snapshots: tuple[str, ...] = ()
    #: やり直しのとき、既にある判定の行と入力の値が違う項目の名前（既にある行を使う）。
    differing: tuple[str, ...] = ()
    written_snapshots: list[str] = field(default_factory=list)
    commit: str | None = None
    #: push が断られ、この回の追記（判定の行と消費の記録）を、追記の前の中身に戻した。
    restored: bool = False
    #: push が断られ、その取り消しも最後まで終わらなかった（この回の行や commit が残りうる）。
    undo_failed: bool = False
    #: push の結果が分からない（`commit` は手元にあり、origin に届いたかは人間が確かめる）。
    push_outcome_unknown: bool = False


class ViolationJudgmentStopped(Exception):
    """管理コマンドを止めた（`stage` は止まった段、`progress` はそこまでに進んだこと）。"""

    def __init__(self, stage: str, detail: str, progress: JudgmentProgress) -> None:
        super().__init__(f"{stage}: {detail}")
        self.stage = stage
        self.detail = detail
        self.progress = progress


@dataclass(frozen=True, slots=True)
class JudgmentPlan:
    """書き込みの前に確かめた内容（乾式実行の出力にもなる）。"""

    judgment: QualityAccessJudgment
    #: 同じ閲覧の識別子の判定の行が既にある（やり直し。追記しない）。
    existing: bool
    #: やり直しのとき、既にある判定の行と入力の値が違う項目の名前。
    differing: tuple[str, ...]
    covered: tuple[SnapshotSealedPartition, ...]
    to_consume: tuple[SnapshotSealedPartition, ...]
    snapshots: tuple[str, ...]
    #: commit する消費の記録の snapshot（この判定と、他のすべての判定の行の範囲の snapshot）。
    publish_snapshots: tuple[str, ...] = ()


def _sealed_covered(manifest: SnapshotManifest, scopes: Sequence[ViolationScope]) -> int:
    """中身の一覧（manifest）の `SEALED` で始めた partition のうち、違反の範囲に重なる数。

    数えるのは、受入れが初期状態を書いた OANDA MT5 の経路の封印の区分だけ（旧データの経路の
    取り込みは数えない）。
    """
    return sum(
        item.state is HoldoutState.SEALED
        and any(scope.covers(item.partition_id) for scope in scopes)
        for item in manifest.sealed_initial_states
    )


def _pending_sealed_covered(snapshots_root: Path, scopes: Sequence[ViolationScope]) -> int:
    """暫定 snapshot（`_pending/`）の `SEALED` で始めた partition のうち、違反の範囲に重なる数。

    人間がよけておいた物（`_pending/_failed/`）は `_set_aside_overlaps` が見る。ほかの読めない
    ディレクトリは「確かめられない」で止める。
    """
    root = Path(snapshots_root)
    pending = root / PENDING_DIRECTORY
    if not pending.is_dir():
        return 0
    store = ParquetSnapshotStore(root=root)
    count = 0
    for directory in sorted(path for path in pending.iterdir() if path.is_dir()):
        if directory.name == _SET_ASIDE_DIRECTORY:
            continue
        try:
            manifest = store.read_manifest(f"{PENDING_DIRECTORY}/{directory.name}")
        except Exception as exc:  # noqa: BLE001 - どの失敗も「確かめられない」に倒す
            raise HoldoutStateUnknown(
                f"the pending snapshot {directory.name} cannot be read ({type(exc).__name__})"
            ) from exc
        count += _sealed_covered(manifest, scopes)
    return count


def _set_aside_overlaps(snapshots_root: Path, scopes: Sequence[ViolationScope]) -> tuple[str, ...]:
    """よけておいた取り込み（`_pending/_failed/`）のうち、違反の範囲に重なる物（パスと理由）。

    「重なる `SEALED` があれば止める」は、よけた物にも当てる（ADR-0035 の 2026-12-27 の追補。
    PR #640 の仮置き 2 への人間の決定 B）。中身の一覧（`manifest.json`）を読めない物は、重なると
    みなす（受入れは一覧を最後に書くので、途中で止まった取り込みには一覧が無い）。よける置き場
    そのものを開けないときも、何があるか分からないので同じ。よけた物は
    `_failed/<暫定の識別子>.<n>/`（ADR-0036 第7項）だが、名前の形では選ばず、直下のフォルダと
    リンク（指す先がファイルでも、無くても）を全部見る。ふつうのファイル（macOS が作る
    `.DS_Store` など。1 つに固めた取り込みも）は見ない（PR #640 の仮置き 5 への人間の決定）。
    """
    folder = Path(snapshots_root) / PENDING_DIRECTORY / _SET_ASIDE_DIRECTORY
    try:
        if not folder.is_symlink() and not folder.exists():
            return ()
        entries = sorted(
            path for path in folder.iterdir() if path.is_symlink() or not path.is_file()
        )
    except OSError as exc:
        return (f"{folder}（置き場を読めない（{type(exc).__name__}）ので、重なるとみなした）",)
    store = ParquetSnapshotStore(root=Path(snapshots_root))
    found: list[str] = []
    for entry in entries:
        try:
            manifest = store.read_manifest(
                f"{PENDING_DIRECTORY}/{_SET_ASIDE_DIRECTORY}/{entry.name}"
            )
        except Exception as exc:  # noqa: BLE001 - どの失敗も「重なるとみなす」に倒す
            found.append(
                f"{entry}（中身の一覧 manifest.json を読めない（{type(exc).__name__}）ので、"
                "重なるとみなした）"
            )
            continue
        count = _sealed_covered(manifest, scopes)
        if count:
            found.append(f"{entry}（重なる SEALED の partition: {count}）")
    return tuple(found)


def plan_judgment(
    *,
    repo_root: Path,
    snapshots_root: Path,
    access_id: str,
    conditions: frozenset[int],
    judged_by: str,
    judged_at: UtcTime,
    new_id: Callable[[], str] = _new_id,
) -> JudgmentPlan:
    """記録と snapshot を読み、判定の行と消費の対象を決める（何も書かない）。"""
    progress = JudgmentProgress(access_id=access_id)
    contents = QualityAccessLogFile(Path(repo_root)).read()
    if isinstance(contents, QualityAccessLogFailure):
        raise ViolationJudgmentStopped(
            "read",
            f"the quality access log cannot be read ({contents.kind.value}): {contents.detail}",
            progress,
        )
    start = next(
        (
            row
            for row in contents.rows
            if isinstance(row, QualityAccessStart) and row.access_id == access_id
        ),
        None,
    )
    if start is None:
        raise ViolationJudgmentStopped(
            "read", f"the quality access log has no start row of the access {access_id!r}", progress
        )
    if start.classes == RESEARCH_QUALITY_CLASSES:
        # 研究期間の原ファイルの確認の読み取りの閲覧は違反の範囲に入れない（ADR-0040 第3項の 3。
        # A1-10）。2024 年以降の行に当たった閲覧を違反の判定に回すか・範囲をどうするかは人間が
        # 決める（同第3項の 4。A1-6）。本コマンドはその扱いを決めずに止める（何も書かない）。
        raise ViolationJudgmentStopped(
            "research-history",
            f"the access {access_id!r} is a verification read of research raw files; it is not"
            " in the violation scope, and how to handle one that hit a row from 2024 is decided"
            " by a human (D03 §17.6 の 4, ADR-0040 第3項の 3・4). Nothing was written",
            progress,
        )
    existing = next(
        (
            row
            for row in contents.rows
            if isinstance(row, QualityAccessJudgment) and row.access_id == access_id
        ),
        None,
    )
    differing: tuple[str, ...] = ()
    if existing is None:
        try:
            judgment = QualityAccessJudgment(
                row_id=new_id(),
                access_id=access_id,
                violated_conditions=conditions,
                judged_at=judged_at,
                judged_by=judged_by,
            )
        except MarketDataValueError as exc:
            raise ViolationJudgmentStopped("input", str(exc), progress) from exc
    else:
        judgment = existing
        differing = tuple(
            name
            for name, same in (
                ("violated_conditions", existing.violated_conditions == conditions),
                ("judged_by", existing.judged_by == judged_by),
                ("judged_at", existing.judged_at == judged_at),
            )
            if not same
        )
    progress.judgment_row_id = judgment.row_id
    scopes = violation_scopes((start, judgment))
    try:
        partitions = snapshot_sealed_partitions(Path(snapshots_root), legacy=True)
        pending = _pending_sealed_covered(Path(snapshots_root), scopes)
        set_aside = _set_aside_overlaps(Path(snapshots_root), scopes)
    except HoldoutStateUnknown as exc:
        raise ViolationJudgmentStopped("state", str(exc), progress) from exc
    covered = tuple(
        item
        for item in partitions
        if any(scope.covers(item.partition.partition_id) for scope in scopes)
    )
    unknown = sorted(
        str(item.partition.partition_id) for item in covered if item.partition.state is None
    )
    if unknown:
        raise ViolationJudgmentStopped(
            "state",
            f"the states of {len(unknown)} covered partitions cannot be derived (the consumption"
            f" log cannot be read): {unknown}",
            progress,
        )
    to_consume = tuple(item for item in covered if item.partition.state is HoldoutState.SEALED)
    snapshots = tuple(sorted({item.snapshot_id for item in covered}))
    # この先で止まっても、画面の件数が止まった理由と食い違わないよう、数えた物を先に入れておく。
    progress.covered = len(covered)
    progress.already_consumed = len(covered) - len(to_consume)
    progress.to_consume = len(to_consume)
    progress.snapshots = snapshots
    if pending:
        raise ViolationJudgmentStopped(
            "pending",
            f"{pending} SEALED partitions of pending snapshots (_pending/) overlap the violation;"
            " finalize or discard those snapshots first, then run this command again"
            " (one set aside under _pending/_failed/ is checked too)",
            progress,
        )
    if set_aside:
        lines = (
            "よけておいた取り込み（_pending/_failed/）が違反の範囲に重なるので、何も書かずに止めた"
            "（ADR-0035 第3項、ADR-0036 第7項）",
            *(f"  - {item}" for item in set_aside),
            f"次にすること: 調べ終えたら、消さずに {snapshots_root} の外（版管理に入らない場所）へ"
            "移してから、もう一度動かす",
        )
        raise ViolationJudgmentStopped("pending", "\n".join(lines), progress)
    # 他の閲覧の判定の行: その範囲に `SEALED` が残っていれば、その閲覧のやり直しを先にする
    # （判定の行だけが消費の記録なしに origin へ出ないようにする）。範囲の snapshot の消費の記録は、
    # 品質確認の閲覧の記録と一緒に commit する（前の回の未 commit の消費の記録を置き去りにしない）。
    starts = {row.access_id: row for row in contents.rows if isinstance(row, QualityAccessStart)}
    others: set[str] = set()
    publish = {item.snapshot_id for item in covered}
    for row in contents.rows:
        if not isinstance(row, QualityAccessJudgment) or row.access_id == access_id:
            continue
        other_scopes = violation_scopes((starts[row.access_id], row))
        for item in partitions:
            if any(scope.covers(item.partition.partition_id) for scope in other_scopes):
                publish.add(item.snapshot_id)
                if item.partition.state is not HoldoutState.CONSUMED:
                    others.add(row.access_id)
    if others:
        raise ViolationJudgmentStopped(
            "other-judgment",
            f"the judgments of the accesses {sorted(others)} still leave SEALED (or unknown)"
            " partitions in their range; run this command for those accesses first",
            progress,
        )
    return JudgmentPlan(
        judgment=judgment,
        existing=existing is not None,
        differing=differing,
        covered=covered,
        to_consume=to_consume,
        snapshots=snapshots,
        publish_snapshots=tuple(sorted(publish)),
    )


def _relative(repo_root: Path, path: Path, progress: JudgmentProgress) -> str:
    root = Path(repo_root).resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError as exc:
        raise ViolationJudgmentStopped(
            "base", f"{path} is outside the repository {repo_root}", progress
        ) from exc


def _contents(
    root: Path, paths: Sequence[str], progress: JudgmentProgress
) -> Mapping[str, bytes | None]:
    """`paths` の今の中身（無いファイルは `None`）。push が断られたら、ここへ戻す。"""
    contents: dict[str, bytes | None] = {}
    for rel in paths:
        path = root / rel
        try:
            contents[rel] = path.read_bytes() if path.is_file() else None
        except OSError as exc:
            raise ViolationJudgmentStopped(
                "base", f"{rel} cannot be read before anything is appended: {exc}", progress
            ) from exc
    return contents


def _message(plan: JudgmentPlan, consumed_now: int) -> str:
    judgment = plan.judgment
    conditions = ",".join(str(item) for item in sorted(judgment.violated_conditions))
    return (
        f"research: 品質確認の条件違反の判定（閲覧 {judgment.access_id}）と消費の記録"
        "（ADR-0035 第3項）\n\n"
        f"判定の行: {judgment.row_id}\n"
        f"違反した条件: {conditions}\n"
        f"判定者: {judgment.judged_by}\n"
        f"判定の日時: {judgment.judged_at}\n"
        f"違反の範囲に重なる封印の partition: {len(plan.covered)}"
        f"（snapshot {len(plan.snapshots)}）\n"
        f"この回に追記した消費の記録: {consumed_now}\n\n"
        "odyssey-fx gate judge-violation が書いた。\n"
    )


def judge_violation(
    *,
    repo_root: Path,
    snapshots_root: Path,
    access_id: str,
    conditions: frozenset[int],
    judged_by: str,
    judged_at: UtcTime,
    log: HoldoutAccessLog,
    now: Callable[[], UtcTime] = _now,
    new_id: Callable[[], str] = _new_id,
) -> JudgmentProgress:
    """判定の行の追記 → 消費の記録の追記 → commit → push を、この順で fail-closed に行う。"""
    root = Path(repo_root)
    plan = plan_judgment(
        repo_root=root,
        snapshots_root=snapshots_root,
        access_id=access_id,
        conditions=conditions,
        judged_by=judged_by,
        judged_at=judged_at,
        new_id=new_id,
    )
    progress = JudgmentProgress(
        access_id=access_id,
        judgment_row_id=plan.judgment.row_id,
        covered=len(plan.covered),
        already_consumed=len(plan.covered) - len(plan.to_consume),
        to_consume=len(plan.to_consume),
        snapshots=plan.snapshots,
        differing=plan.differing,
    )
    # push が断られたときは、この並びの順に戻す。判定の行のファイルが最後なので、途中で止まっても、
    # 残った消費の記録が指す判定の行は残っていて、やり直しはその続きになる。
    paths = [
        *(
            _relative(root, Path(snapshots_root) / snapshot / "access_log.jsonl", progress)
            for snapshot in plan.publish_snapshots
        ),
        QUALITY_ACCESS_LOG_PATH.as_posix(),
    ]
    if (root / QUALITY_ACCESS_LOCK_PATH).exists():
        raise ViolationJudgmentStopped(
            "lock",
            f"{QUALITY_ACCESS_LOCK_PATH} exists: another append is running, or a stopped writer"
            " left it (ADR-0035 第4項の 5 の 1). Nothing was written",
            progress,
        )
    try:
        log.require_published_base(paths)
    except HoldoutAccessLogStop as stop:
        raise ViolationJudgmentStopped(stop.stage, stop.detail, progress) from stop
    before = _contents(root, paths, progress)
    if plan.existing:
        progress.judgment_appended = False
    else:
        appended = QualityAccessLogFile(root).append(plan.judgment)
        if isinstance(appended, QualityLogAppendRefused):
            raise ViolationJudgmentStopped(
                "judgment",
                f"the judgment row was not appended ({appended.kind.value}): {appended.detail}",
                progress,
            )
        progress.judgment_appended = True
    recorded_at = now()
    for item in plan.to_consume:
        try:
            # 版 1 の行（D09 §9.10.4・§9.10.13 の 1。R4）: 理由 `VIOLATION_JUDGMENT`、許可の
            # 識別子の欄に判定の行の識別子、閲覧の識別子、候補と目的は空。
            log.append_row(
                item.snapshot_id,
                ConsumptionRow(
                    row_id=new_id(),
                    partition=str(item.partition.partition_id),
                    reason=ConsumptionReason.VIOLATION_JUDGMENT,
                    permit_id=plan.judgment.row_id,
                    candidate=None,
                    access_id=plan.judgment.access_id,
                    recorded_at=recorded_at,
                    actor=plan.judgment.judged_by,
                    purpose="",
                ),
            )
        except HoldoutAccessLogStop as stop:
            raise ViolationJudgmentStopped(stop.stage, stop.detail, progress) from stop
        progress.consumed_now += 1
        if item.snapshot_id not in progress.written_snapshots:
            progress.written_snapshots.append(item.snapshot_id)
    try:
        progress.commit = log.publish(
            paths,
            _message(plan, progress.consumed_now),
            restore_on_reject=True,
            restore_to=before,
            confirm_unknown=True,
        )
    except PushOutcomeUnknown as unknown:
        progress.commit = unknown.commit
        progress.push_outcome_unknown = True
        raise ViolationJudgmentStopped(unknown.stage, unknown.detail, progress) from unknown
    except HoldoutAccessLogStop as stop:
        progress.commit = stop.commit
        # 「戻した」と言うのは、戻した側（`publish`）が印を付けたときだけ（段から推し量らない）。
        progress.restored = stop.restored
        # 印が無いまま、push の後の段（push・restore）で止まった: 取り消しが最後まで終わっていない。
        progress.undo_failed = (
            stop.commit is None and stop.stage in ("push", "restore") and not stop.restored
        )
        raise ViolationJudgmentStopped(stop.stage, stop.detail, progress) from stop
    return progress
