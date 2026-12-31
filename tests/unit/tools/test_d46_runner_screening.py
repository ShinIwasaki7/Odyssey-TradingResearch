"""事前スクリーニング（D46）を Voyager Research Engine に組み込んだ段（実装 PR 4）を
人工の世界で確かめる。

確かめること（D46 §8.2 の遷移 TS1〜TS9 と §8.3 の表 2 の CS1・CS2 の行。決定 D46-P12〜P16・
D46-P19・D46-P20・D46-J1）:

- 取り出しの時点の `configs/runner/screening.yaml` を固定し（コミットと SHA-256 をカードの状態に、
  写しを版 1 の事前登録の注記に）、版 1 の事前登録の merge の後に起動待ちの代わりに
  事前スクリーニング待ちへ進む（TS1）。設定が無い・無効なら今までどおり起動待ちへ（T5）。
- 事前スクリーニングは Mac の枠 1 つで、起動待ちのカードより先に起動され（TS2）、正常に終われば
  分類・試行の数・時間・最大メモリを状態に残して起動待ちへ（TS3。表示だけなのでカードを
  落とさない）。
- 失敗は 1 回目にやり直し（TS6）、2 回目は事前スクリーニングなしで起動待ちへ進めて知らせの
  issue を出す（TS7）。全体の失敗の連続の数え・棄却の連続の数えは変わらない。
  時間の上限を超えたら止める（es3）。
- 人間の「止めて」は事前スクリーニング待ちで受け付け（TS8・TS9）、事前スクリーニング中は
  受け付けない。
- 起動の途中で Voyager Research Engine が止まっても、同じ試みで 2 つ起こさない（CS1 の e17）。

本物の run・GitHub・エージェント・`runs/` には触れない（`tests.fixtures.research_runner`）。
カード・成果物・時間はすべて人工の値で、成績の数値・判定の値は扱わない。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from odyssey_fx.common.canonical import digest
from odyssey_fx.evaluation.adapters.fs_store import ledger_line_bytes, parse_trial_ledger_bytes
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.domain.search import (
    SCREENING_EXPERIMENT_PREFIX,
    STAGE_EXPERIMENT_PREFIX,
    LedgerRowKind,
    ScreeningLedgerResult,
    StageLedgerResult,
    TrialLedgerEntry,
    finished_screening_entry,
    finished_stage_entry,
    last_digest,
    next_execution,
)
from tests.fixtures.evaluation.trial_ledger import chain, screening_started, stage_started
from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import (
    CARD_ID,
    TRIAL,
    FakeGit,
    FakeIssue,
    FakeProcs,
    Rig,
    make_rig,
    open_global_reasons,
)
from tests.fixtures.research_store import memory_store
from tests.unit.tools.test_research_runner_cloud_flow import (
    AwsWorld,
    FakeLedger,
    _aws_world,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import ledger_rows
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.commands import ALLOWED_EXPERIMENT_COMMANDS
from tools.ops.research_runner.resources import screening_estimate_seconds
from tools.ops.research_runner.runner import Runner
from tools.ops.research_runner.screening import (
    ARTIFACT_SCHEMA,
    LAUNCH_RECORD,
    SCREENING_CONFIG_PATH,
)
from tools.ops.research_runner.step_failure import StepFailures
from tools.ops.research_runner.texts import (
    EXEC_SEND_NOTICE_TITLE,
    LAUNCH_GIT_NOTICE_TITLE,
    SCREENING_STUCK_NOTICE_TITLE,
    STEP_FAILED_NOTICE_TITLE,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

FIRST = card_data(symbol="GBPUSD", title="dual-ema", created_at="2026-11-20T03:00:00Z")
SECOND = card_data(symbol="AUDUSD", title="dual-ema-two", created_at="2026-11-21T03:00:00Z")
A = str(FIRST["id"])
B = str(SECOND["id"])
CONFIG = b"schema_version: 1\nenabled: true\nmode: display_only\nline: null\nscreening_version: 1\n"
OFF = CONFIG.replace(b"enabled: true", b"enabled: false")
#: 事前スクリーニングのコマンドが標準エラーに出す 1 行の形（人工の値）。
MEASURE = "前さばきの時間: 1234.5 秒、最大メモリ: 1100 MiB\n"


def _queue(card_id: str) -> str:
    return f"research/hypotheses/queue/{card_id}.yaml"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({SCREENING_CONFIG_PATH: CONFIG, _queue(A): card_bytes(FIRST)})
    return made


def _phase(rig: Rig, card: str = A) -> str:
    return str(rig.card(card)["phase"])


def _until(rig: Rig, phase: str, *, card: str = A, limit: int = 8) -> None:
    path = rig.paths.state_dir / "cards" / f"{card}.json"
    for _ in range(limit):
        if path.is_file() and _phase(rig, card) == phase:
            return
        rig.step()
    assert _phase(rig, card) == phase


@contextmanager
def _no_launch(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """起動（`_schedule`）だけを止める（事前スクリーニング待ち・起動待ちに置いておくため）。"""
    with monkeypatch.context() as patch:
        patch.setattr(Runner, "_schedule", lambda self, ctx: None)
        yield


def _edit_card(rig: Rig, card: str, **fields: Any) -> None:
    path = rig.paths.state_dir / "cards" / f"{card}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _base(rig: Rig, card: str = A) -> Path:
    """Mac のカードの事前スクリーニングの保存先 = 版の保存先の `screening/`
    （決定 D46-P17・D46-L2）。"""
    return rig.paths.version_dir(str(rig.card(card)["experiment"]), 1) / "screening"


def _attempt_dir(rig: Rig, attempt: int, card: str = A) -> Path:
    return _base(rig, card) / "attempts" / str(attempt)


def _screen_commands(rig: Rig) -> list[dict[str, Any]]:
    return [item for key, item in rig.procs.spawned.items() if key.startswith("screen:")]


def _finish(
    rig: Rig,
    code: int = 0,
    *,
    attempt: int = 1,
    card: str = A,
    artifact: bool = True,
    artifact_attempt: int | None = None,
    directory: Path | None = None,
    **override: Any,
) -> None:
    """事前スクリーニングのプロセスを終わらせる（成果物は人工の値。合図の件数・順位は書かない）。"""
    directory = directory or _attempt_dir(rig, attempt, card)
    launch = json.loads((directory / LAUNCH_RECORD).read_text(encoding="utf-8"))
    if artifact:
        data = {
            "schema": ARTIFACT_SCHEMA,
            "attempt": attempt if artifact_attempt is None else artifact_attempt,
            "launch_id": launch["launch_id"],
            "status": "AVAILABLE",
            "verdict": "DISPLAY_ONLY",
            "trials": [{}, {}, {}, {}],
            "rejected_trials": [],
            **override,
        }
        (directory / "screening.json").write_text(json.dumps(data), encoding="utf-8")
        (directory / "screening.md").write_text("# 前さばき（人工）\n", encoding="utf-8")
    rig.procs.finish("screen", code, output=MEASURE)


def _notices(rig: Rig) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if issue.label == "runner-notice"]


def _events(rig: Rig, kind: str) -> list[dict[str, Any]]:
    path = rig.paths.events_path
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [item for item in map(json.loads, lines) if item["kind"] == kind]


# --- TS1: 取り出しの時点の設定の固定と、事前登録の後の事前スクリーニング待ち ---


def test_the_setting_is_fixed_at_take_time_and_copied_into_the_prereg_note(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken_at_main = rig.world.main
    with _no_launch(monkeypatch):
        rig.step()  # 取り出し（T1）と事前登録の定型 PR
        info = rig.card(A)["screening"]
        assert info["config"] == {
            "path": SCREENING_CONFIG_PATH,
            "commit": taken_at_main,
            "sha256": hashlib.sha256(CONFIG).hexdigest(),
        }
        prereg = [pr for pr in rig.world.routine() if pr.branch.startswith("runner/prereg-")]
        assert len(prereg) == 1 and prereg[0].ci_ok, prereg[0].ci_messages
        files = rig.world.files(prereg[0].commit)
        note = yaml.safe_load(files[f"research/loops/{A}/prereg_v1.yaml"])
        assert note["screening"] == {
            **info["config"],
            "settings": {
                "enabled": True,
                "mode": "display_only",
                "line": None,
                "screening_version": 1,
            },
        }
        # 事前登録の merge の後、起動待ち（C3）の代わりに事前スクリーニング待ち（TS1）。
        _until(rig, "CS1")
    card = rig.card(A)
    assert card["return_phase"] is None and card["screening"]["version"] == 1
    assert rig.wrapper.launched == []


def test_without_the_setting_the_card_goes_straight_to_waiting(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    rig.world.put_on_main({_queue(A): card_bytes(FIRST)})
    _until(rig, "C4")
    card = rig.card(A)
    assert card["screening"] is None and _screen_commands(rig) == []
    prereg = next(pr for pr in rig.world.prs.values() if pr.branch.startswith("runner/prereg-"))
    note = yaml.safe_load(rig.world.files(prereg.commit)[f"research/loops/{A}/prereg_v1.yaml"])
    assert "screening" not in note


def test_a_disabled_setting_goes_to_waiting_and_a_later_change_is_not_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(tmp_path)
    rig.world.put_on_main({SCREENING_CONFIG_PATH: OFF, _queue(A): card_bytes(FIRST)})
    with _no_launch(monkeypatch):
        rig.step()
        # 取り出した後に有効へ変えても、そのカードには取り出しの時点（無効）の設定を当てる。
        rig.world.put_on_main({SCREENING_CONFIG_PATH: CONFIG})
        _until(rig, "C3")
    assert rig.card(A)["screening"]["config"]["sha256"] == hashlib.sha256(OFF).hexdigest()


def test_the_shipped_setting_screens_a_card_and_never_drops_it(tmp_path: Path) -> None:
    """出荷の設定のファイルそのもの（D46 第0.12節）: 版 1 の前に事前スクリーニングを実行し、
    終わったらカードを落とさずに版 1 を起動する（表示だけ。決定 D46-1 (a)）。"""
    rig = make_rig(tmp_path)
    shipped = (Path(__file__).resolve().parents[3] / SCREENING_CONFIG_PATH).read_bytes()
    rig.world.put_on_main({SCREENING_CONFIG_PATH: shipped, _queue(A): card_bytes(FIRST)})
    _until(rig, "CS2")
    assert len(_screen_commands(rig)) == 1 and rig.wrapper.launched == []
    _finish(rig)
    rig.step()
    assert _phase(rig) == "C4" and len(rig.wrapper.launched) == 1
    assert rig.card(A)["reasons"] == [] and _notices(rig) == []


def test_turning_it_off_keeps_the_taken_card_and_skips_the_next_one(tmp_path: Path) -> None:
    """切り方（D46 §8.2・第0.12節）: 無効に戻しても、有効のときに取り出したカードには
    事前スクリーニングを実行し、その後に取り出すカードには実行しない。"""
    rig = make_rig(tmp_path)
    rig.world.put_on_main({SCREENING_CONFIG_PATH: CONFIG, _queue(A): card_bytes(FIRST)})
    rig.step()  # 有効のときに A を取り出す
    assert _screen_commands(rig) == []
    rig.world.put_on_main({SCREENING_CONFIG_PATH: OFF, _queue(B): card_bytes(SECOND)})
    _until(rig, "CS2")
    assert len(_screen_commands(rig)) == 1  # A は事前スクリーニングを受ける
    # A を終えた形にして、B を取り出せるようにする（人工の状態の書き換え）。
    _edit_card(rig, A, phase="C14", procs={})
    _until(rig, "C4", card=B)
    assert rig.card(B)["screening"]["config"]["sha256"] == hashlib.sha256(OFF).hexdigest()
    assert len(_screen_commands(rig)) == 1 and len(rig.wrapper.launched) == 1


def test_a_digest_that_does_not_match_is_a_tool_failure_before_the_state_moves(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        rig.step()
        info = rig.card(A)["screening"]
        info["config"]["sha256"] = "0" * 64
        _edit_card(rig, A, screening=info)
        for _ in range(3):
            rig.step()
    card = rig.card(A)
    assert card["phase"] == "C13" and card["return_phase"] == "C2"
    assert [item["reason"] for item in card["reasons"]] == ["TOOL_FAILURE"]


def test_a_broken_setting_stops_the_intake(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    broken = CONFIG.replace(b"display_only", b"drop")
    rig.world.put_on_main({SCREENING_CONFIG_PATH: broken, _queue(A): card_bytes(FIRST)})
    notes = rig.step()
    assert not (rig.paths.state_dir / "cards" / f"{A}.json").exists()
    assert any("screening.yaml" in note for note in notes), notes
    # 黙って止まらない: 答えの要らない知らせの issue に 1 行（同じ中身のファイルには 1 回だけ）。
    (notice,) = _notices(rig)
    assert notice.title == "[runner] 知らせ: 前さばきの設定の形が違うので取り出していない"
    rig.step()
    assert len(_notices(rig)) == 1 and notice.comments == []
    assert rig.state()["reasons"] == []


# --- TS2・TS3: 起動と正常の終わり ---


def test_screening_runs_on_one_slot_and_its_summary_goes_to_the_state(rig: Rig) -> None:
    _until(rig, "CS2")
    card = rig.card(A)
    proc = card["procs"]["screening"]
    assert proc["slots"] == 1 and proc["attempt"] == 1
    directory = _attempt_dir(rig, 1)
    assert Path(proc["state_dir"]) == directory
    launch = json.loads((directory / LAUNCH_RECORD).read_text(encoding="utf-8"))
    info = card["screening"]
    assert launch["launch_id"] == info["launch_id"] == proc["launch_id"]
    assert launch["pgid"] == proc["pid"]  # 起動の記録にプロセスグループの先頭を書き足した
    trials = int(card["trial_counts"]["1"])
    assert info["estimate_seconds"] == screening_estimate_seconds(trials)
    assert info["limit_seconds"] == 2 * info["estimate_seconds"]
    (spawned,) = _screen_commands(rig)
    command = spawned["command"]
    assert command[3:6] == ["odyssey-fx", "experiment", "screen"]
    options = dict(zip(command[6::2], command[7::2], strict=True))
    assert options["--out"] == str(directory)
    assert options["--card"] == A and options["--attempt"] == "1"
    assert options["--launch-id"] == info["launch_id"]
    assert options["--screening-version"] == "1"
    expected = rig.world.exec_dir / experiment_path(card["experiment"], 1)
    assert options["--experiment"] == str(expected)
    assert spawned["state_dir"] == directory and spawned["cwd"] == rig.world.exec_dir
    assert rig.wrapper.launched == []  # 版 1 の run はまだ起動しない（決定 D46-P19）
    before = rig.state()
    _finish(rig)
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C4" and len(rig.wrapper.launched) == 1  # TS3 → C3 → 同じ 1 歩で起動
    result = card["screening"]["result"]
    assert result == {
        "status": "AVAILABLE",
        "verdict": "DISPLAY_ONLY",
        "trials": 4,
        "rejected_trials": 0,
        "attempt": 1,
        "seconds": 1234.5,
        "max_rss_bytes": 1100 * (1 << 20),
        "finished_at": result["finished_at"],
    }
    assert "screening" not in card["procs"]
    base = _base(rig)
    assert (base / "screening.json").read_bytes() == (directory / "screening.json").read_bytes()
    assert (base / "screening.md").is_file()
    after = rig.state()
    assert after["reject_streak"] == before["reject_streak"]
    assert after["failure_streaks"] == before["failure_streaks"]
    (done,) = _events(rig, "screening_done")
    assert done["verdict"] == "DISPLAY_ONLY" and done["seconds"] == 1234.5


def test_an_unavailable_result_is_still_a_normal_end(rig: Rig) -> None:
    """成果物が「出せない（理由）」でも終了コード 0 なら正常の終わり（決定 D46-J4）。"""
    _until(rig, "CS2")
    _finish(rig, status="UNAVAILABLE", verdict=None, trials=[])
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C4"
    assert card["screening"]["result"]["status"] == "UNAVAILABLE"
    assert card["screening"]["result"]["verdict"] is None


def test_screening_takes_the_slot_before_a_waiting_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """空きが 1 つなら、起動待ち（C3）のカードより先に事前スクリーニングへ渡す（決定 D46-P12）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        # B を事前スクリーニングなしで起動待ちに置く（B を取り出す前に設定を消す）。
        _edit_card(rig, A, phase="C13")
        rig.world.put_on_main({SCREENING_CONFIG_PATH: None, _queue(B): card_bytes(SECOND)})
        _until(rig, "C3", card=B)
        _edit_card(rig, A, phase="CS1")
    rig.system.memory = 1  # 実行中の処理があると 2 つ目は起動できない
    rig.step()
    assert _phase(rig, A) == "CS2"
    assert rig.card(A)["procs"]["screening"]["slots"] == 1
    # 枠は 1 つ使われ、B は順番（枠 1 つ）でも空きメモリが足りず待つ。
    assert _phase(rig, B) == "C3" and rig.wrapper.launched == []


def test_the_intake_waits_while_a_card_is_in_screening(rig: Rig) -> None:
    _until(rig, "CS2")
    rig.world.put_on_main({_queue(B): card_bytes(SECOND)})
    rig.step()
    rig.step()
    assert B not in rig.state()["cards"]


# --- 試行台帳の事前スクリーニングの行（D46 第6.3節の決定 D46-R4・D46-R5） ---


def _with_screening_rows(before: bytes, experiment: str, *, finish: bool) -> bytes:
    """台帳のバイト列に、人工の事前スクリーニングの行を足したもの
    （`experiment screen` の代わり）。"""
    read = parse_trial_ledger_bytes(before)
    assert isinstance(read, TrialLedgerContents)
    identifier = screening_started("runner").experiment_id
    opening = replace(
        screening_started("runner", next_execution(read.lines, identifier)),
        experiment_name=f"screening_{experiment}",
    )
    entries: list[TrialLedgerEntry] = [opening]
    if finish:
        entries.append(
            finished_screening_entry(
                opening,
                result=ScreeningLedgerResult.DISPLAY_ONLY,
                artifact_digest=digest("artificial"),
            )
        )
    added = b"".join(map(ledger_line_bytes, chain(entries, last_digest(read.lines))))
    return before + added


def _append_screening_rows(rig: Rig, experiment: str, *, finish: bool) -> bytes:
    """実行用の worktree の台帳に、人工の事前スクリーニングの行を足す。"""
    path = rig.world.exec_dir / TRIAL
    rows = _with_screening_rows(path.read_bytes(), experiment, finish=finish)
    path.write_bytes(rows)
    return rows


def _exec_pulls(rig: Rig) -> list[Any]:
    return [pr for pr in rig.world.routine() if pr.branch == "runner/exec"]


def test_the_rows_go_to_main_before_the_run_although_nothing_is_running(rig: Rig) -> None:
    """終わった事前スクリーニングの行だけの PR をすぐ出し、main に入ってから本番を始める（決定
    D46-R4）。"""
    _until(rig, "CS2")
    rows = _append_screening_rows(rig, str(rig.card(A)["experiment"]), finish=True)
    _finish(rig)
    rig.step()
    assert _phase(rig) == "C3" and rig.wrapper.launched == []
    (pull,) = _exec_pulls(rig)
    assert pull.ci_ok, pull.ci_messages
    assert set(rig.world.files(pull.commit)) >= {TRIAL}
    _until(rig, "C4")
    assert len(rig.wrapper.launched) == 1
    assert rig.world.files(rig.world.main)[TRIAL] == rows
    assert rig.state()["exec_pr"] is None and rig.state()["exec_queue"] == []


def test_a_start_row_of_a_failed_attempt_does_not_block_the_retry(rig: Rig) -> None:
    """失敗した試みの開始の行も同じ道で main に入り、やり直しが待ち続けない。"""
    _until(rig, "CS2")
    rows = _append_screening_rows(rig, str(rig.card(A)["experiment"]), finish=False)
    _finish(rig, 1, artifact=True)  # 結果は書けたが終わりの行を書けなかった（決定 D46-R5）
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS1" and "result" not in card["screening"]
    assert not (_base(rig) / "screening.json").exists()  # 使わない（版の保存先に写さない）
    _until(rig, "CS2")
    assert rig.card(A)["procs"]["screening"]["attempt"] == 2
    assert rig.world.files(rig.world.main)[TRIAL] == rows


def test_rows_of_a_backfill_are_sent_with_a_known_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わったカードに後から当てた分も同じ PR で入る（Voyager Research Engine の知らない実験でも
    送る）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        rows = _append_screening_rows(rig, "c_an_older_card", finish=True)
        rig.step()
        (pull,) = _exec_pulls(rig)
        assert pull.ci_ok, pull.ci_messages
        rig.step()
        assert rig.world.files(rig.world.main)[TRIAL] == rows


def test_rows_that_are_not_screenings_are_not_sent_by_this_path(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        rig.wrapper.append_lines(1)
        rig.step()
        rig.step()
    assert _exec_pulls(rig) == []


def test_rows_in_the_s3_ledger_reach_main_through_the_worktree(rig: Rig) -> None:
    """S3 の台帳に書かれた行が、worktree への写し → 定型の PR → main と進む通し（人工の保存先）。"""
    path = rig.world.exec_dir / TRIAL
    ledger = FakeLedger(data=path.read_bytes())
    rig.ledger = ledger
    _until(rig, "CS2")
    assert ledger.data is not None
    # 事前スクリーニングのコマンドは S3 にだけ書く（手元の台帳は触らない）。
    ledger.data = _with_screening_rows(ledger.data, str(rig.card(A)["experiment"]), finish=True)
    assert path.read_bytes() != ledger.data
    _finish(rig)
    rig.step()
    assert path.read_bytes() == ledger.data
    assert _phase(rig) == "C3" and rig.wrapper.launched == []
    (pull,) = _exec_pulls(rig)
    assert pull.ci_ok, pull.ci_messages
    _until(rig, "C4")
    assert rig.world.files(rig.world.main)[TRIAL] == ledger.data
    assert rig.state()["reasons"] == []


def test_rows_wait_while_a_heavy_process_is_running(rig: Rig) -> None:
    """重い処理（ここでは実行中の事前スクリーニング自身）がある間は、この道では送らない。"""
    _until(rig, "CS2")
    _append_screening_rows(rig, str(rig.card(A)["experiment"]), finish=False)
    rig.step()
    rig.step()
    assert _phase(rig) == "CS2" and _exec_pulls(rig) == []
    assert rig.state()["exec_queue"] == []
    _finish(rig)
    rig.step()
    assert len(_exec_pulls(rig)) == 1


def test_a_ledger_that_is_not_an_append_is_not_sent(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """worktree の台帳が git の台帳の続きでなければ、事前スクリーニングの行があっても送らない。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        _append_screening_rows(rig, "c_an_older_card", finish=True)
        rig.step()
        rig.step()
        sent = len(_exec_pulls(rig))
        assert sent == 1 and rig.state()["exec_pr"] is None
        # 前の行を持たない別の鎖に置き換える（行の形も種類も正しい）。
        path = rig.world.exec_dir / TRIAL
        path.write_bytes(_with_screening_rows(b"", "c_another_card", finish=True))
        rig.step()
        rig.step()
        assert len(_exec_pulls(rig)) == sent and rig.state()["exec_queue"] == []


def _append_stage_rows(rig: Rig, experiment: str, *, finish: bool) -> bytes:
    """実行用の worktree の台帳に、人工の段の行を足す（段のコマンドの代わり。D45 §21）。"""
    path = rig.world.exec_dir / TRIAL
    before = path.read_bytes()
    read = parse_trial_ledger_bytes(before)
    assert isinstance(read, TrialLedgerContents)
    opening = replace(stage_started("runner"), experiment_name=f"stage_{experiment}")
    entries: list[TrialLedgerEntry] = [opening]
    if finish:
        entries.append(
            finished_stage_entry(
                opening, result=StageLedgerResult.AVAILABLE, result_digest=digest("artificial")
            )
        )
    added = b"".join(map(ledger_line_bytes, chain(entries, last_digest(read.lines))))
    path.write_bytes(before + added)
    return before + added


@pytest.mark.parametrize("finish", [True, False], ids=["finished", "started-only"])
def test_the_rows_of_a_stage_are_sent_although_nothing_is_running(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, finish: bool
) -> None:
    """段の行だけが残っても、送られて次の計算が始められる（D45 第21.5節）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        rows = _append_stage_rows(rig, "c_an_older_card", finish=finish)
        rig.step()
        (pull,) = _exec_pulls(rig)
        assert pull.ci_ok, pull.ci_messages
        rig.step()
        assert rig.world.files(rig.world.main)[TRIAL] == rows


def test_the_rows_of_a_stage_belong_to_its_card() -> None:
    entries: list[TrialLedgerEntry] = [stage_started("b"), screening_started("a")]
    data = b"".join(map(ledger_line_bytes, chain(entries)))
    assert ledger_rows.stage_experiments(data) == ("exp_b",)
    assert ledger_rows.screening_experiments(data) == (
        str(screening_started("a").experiment_name).removeprefix("screening_"),
    )


def test_the_row_names_of_the_runner_match_the_domain() -> None:
    assert ledger_rows.STAGE_KIND == LedgerRowKind.STAGE.value
    assert ledger_rows.STAGE_PREFIX == STAGE_EXPERIMENT_PREFIX
    assert ledger_rows.SCREENING_KIND == LedgerRowKind.SCREENING.value
    assert ledger_rows.SCREENING_PREFIX == SCREENING_EXPERIMENT_PREFIX


# --- TS6・TS7: 失敗 ---


def test_first_failure_retries_and_second_failure_goes_on_without_screening(rig: Rig) -> None:
    _until(rig, "CS2")
    before = rig.state()
    _finish(rig, 1, artifact=False)
    rig.step()  # 1 回目（TS6 → CS1）の後、同じ 1 歩で新しい試みの保存先で起動し直す
    card = rig.card(A)
    assert card["phase"] == "CS2" and card["procs"]["screening"]["attempt"] == 2
    assert [item["attempt"] for item in card["screening"]["failures"]] == [1]
    assert (_attempt_dir(rig, 2) / LAUNCH_RECORD).is_file()
    assert _notices(rig) == []
    _finish(rig, 1, attempt=2, artifact=False)
    rig.step()  # 2 回目（TS7 → C3）。事前スクリーニングなしで起動待ちへ進み、同じ 1 歩で起動
    card = rig.card(A)
    assert card["phase"] == "C4" and len(rig.wrapper.launched) == 1
    assert card["screening"]["skipped"]["attempts"] == 2
    assert "result" not in card["screening"]
    (notice,) = _notices(rig)
    assert notice.title == "[runner] 知らせ: 前さばきなしで起動待ちへ進めたカード"
    assert A in notice.body and "2 回失敗" in notice.body
    after = rig.state()
    assert after["reasons"] == [] and card["reasons"] == []
    assert after["failure_streaks"] == before["failure_streaks"]
    assert after["reject_streak"] == before["reject_streak"]
    assert len(_events(rig, "screening_failed")) == 1
    assert len(_events(rig, "screening_skipped")) == 1


def test_a_vanished_process_and_a_mismatched_artifact_are_failures(rig: Rig) -> None:
    _until(rig, "CS2")
    pid = int(rig.card(A)["procs"]["screening"]["pid"])
    rig.procs.alive_pids.discard(pid)  # 終了コードを書かずに消えた
    rig.step()
    card = rig.card(A)
    assert card["screening"]["failures"][0]["detail"].startswith("プロセスが消えた")
    assert card["procs"]["screening"]["attempt"] == 2
    _finish(rig, 0, attempt=2, launch_id="0" * 16)  # 起動の記録の識別子が違う成果物
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C4"
    assert "起動の記録の識別子" in card["screening"]["skipped"]["detail"]


def test_an_artifact_of_another_attempt_is_not_adopted(rig: Rig) -> None:
    _until(rig, "CS2")
    _finish(rig, 0, attempt=1, artifact_attempt=9)
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS2" and "result" not in card["screening"]
    assert "試みの番号" in card["screening"]["failures"][0]["detail"]


def test_over_the_limit_the_group_is_stopped_and_counted_as_a_failure(rig: Rig) -> None:
    _until(rig, "CS2")
    proc = rig.card(A)["procs"]["screening"]
    limit = int(rig.card(A)["screening"]["limit_seconds"])
    rig.clock.advance(seconds=limit)
    rig.step()
    pid = int(proc["pid"])
    assert (pid, signal.SIGTERM) in rig.procs.signals
    card = rig.card(A)
    assert card["phase"] == "CS2" and card["screening"]["stopping"] is True
    assert card["screening"]["failures"] == []  # 止まったことを確かめるまでは数えない
    rig.step()  # SIGTERM で居なくなった（偽のプロセス）: es2 と同じ（1 回目 → やり直し）
    card = rig.card(A)
    assert card["screening"]["failures"][0]["detail"].startswith("時間の上限")
    assert card["procs"]["screening"]["attempt"] == 2 and card["screening"]["stopping"] is False


def test_the_failure_notice_is_retried_when_github_fails(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _until(rig, "CS2")
    _finish(rig, 1, artifact=False)
    rig.step()
    _finish(rig, 1, attempt=2, artifact=False)

    def refuse(self: Runner, **_: Any) -> None:
        raise ToolFailure("試験: GitHub に届かない")

    with monkeypatch.context() as patch:
        patch.setattr(Runner, "_notice_once", refuse)
        rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS2" and len(card["screening"]["failures"]) == 2
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C4" and len(card["screening"]["failures"]) == 2
    assert len(_notices(rig)) == 1


def test_a_tool_failure_after_the_process_ended_stops_the_card_in_c13(rig: Rig) -> None:
    """事前スクリーニングが終わった後の照合（TS3 の設定の読み直し）がツールの失敗なら、
    実行中の処理が無いので C13 に入れる（止まる前の段は CS2。答えの後に同じ照合からやり直す）。"""
    _until(rig, "CS2")
    _finish(rig)
    info = rig.card(A)["screening"]
    info["config"]["sha256"] = "0" * 64
    _edit_card(rig, A, screening=info)
    rig.step()  # 1 回目のツールの失敗: そのまま（次の 1 歩でやり直す）
    assert _phase(rig) == "CS2"
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C13" and card["return_phase"] == "CS2"
    assert [item["reason"] for item in card["reasons"]] == ["TOOL_FAILURE"]
    assert "result" not in card["screening"] and rig.wrapper.launched == []


# --- e17: 起動の途中で Voyager Research Engine が止まった ---


def test_a_launch_mark_with_a_record_is_adopted_without_a_second_process(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    directory = _attempt_dir(rig, 1)
    directory.mkdir(parents=True)
    (directory / LAUNCH_RECORD).write_text(json.dumps({"launch_id": "f" * 16}), encoding="utf-8")
    (directory / "pid.txt").write_text("7777\n", encoding="utf-8")
    rig.procs.alive_pids.add(7777)
    info = rig.card(A)["screening"]
    info.update(attempts=1, attempt=1, launch_id="f" * 16, limit_seconds=10**6)
    mark = {
        "attempt": 1,
        "started_at": "2026-11-24T01:00:00Z",
        "slots": 1,
        "state_dir": str(directory),
        "pid": None,
    }
    _edit_card(rig, A, screening=info, procs={"screening": mark})
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS2" and card["procs"]["screening"]["pid"] == 7777
    assert _screen_commands(rig) == []


def test_a_launch_mark_without_a_record_is_cleared_and_relaunched_in_a_new_attempt(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        info = rig.card(A)["screening"]
        info.update(attempts=1, attempt=1)
        mark = {
            "attempt": 1,
            "started_at": "2026-11-24T01:00:00Z",
            "slots": 1,
            "state_dir": str(_attempt_dir(rig, 1)),
            "pid": None,
        }
        _edit_card(rig, A, screening=info, procs={"screening": mark})
        rig.step()
        card = rig.card(A)
        assert card["phase"] == "CS1" and "screening" not in card["procs"]
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS2" and card["procs"]["screening"]["attempt"] == 2
    assert len(_screen_commands(rig)) == 1


# --- TS8・TS9: 人間の「止めて」 ---


def _weekly(rig: Rig) -> FakeIssue:
    number = rig.state()["weekly_issue"]
    assert number is not None
    return rig.world.issues[int(number)]


def test_stop_in_screening_wait_asks_and_answer_three_returns_there(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        rig.world.answer(_weekly(rig).number, f"止めて {A}")
        rig.step()
        card = rig.card(A)
        assert card["phase"] == "C13" and card["return_phase"] == "CS1"
        issue = rig.world.issue_for("HUMAN_CARD_STOP")
        rig.world.answer(issue.number, "3")
        rig.step()
        assert _phase(rig) == "CS1" and issue.closed
    rig.step()
    assert _phase(rig) == "CS2"


def test_stop_in_screening_wait_answer_one_ends_the_card(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        rig.world.answer(_weekly(rig).number, f"止めて {A}")
        rig.step()
        rig.world.answer(rig.world.issue_for("HUMAN_CARD_STOP").number, "1")
        rig.step()
    card = rig.card(A)
    assert card["phase"] == "C14" and card["outcome"] == "HUMAN_CARD_STOP"
    assert _screen_commands(rig) == []


def test_stop_while_screening_runs_is_refused_with_one_line(rig: Rig) -> None:
    _until(rig, "CS2")
    weekly = _weekly(rig)
    rig.world.answer(weekly.number, f"止めて {A}")
    rig.step()
    assert _phase(rig) == "CS2" and rig.card(A)["reasons"] == []
    replies = [comment.body for comment in weekly.comments if comment.by_runner]
    assert any("事前スクリーニングが実行中" in body for body in replies), replies


# --- 全体の停止の間 ---


def test_while_stopped_screening_is_not_launched_but_a_running_one_finishes(rig: Rig) -> None:
    _until(rig, "CS2")
    open_global_reasons(rig, "HUMAN_PAUSE")
    _finish(rig)
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C3" and rig.wrapper.launched == []  # C3 で起動しない


def test_while_stopped_a_waiting_card_is_not_screened(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    open_global_reasons(rig, "HUMAN_PAUSE")
    rig.step()
    assert _phase(rig) == "CS1" and _screen_commands(rig) == []


# --- 事前スクリーニングは研究を止めない・消さない（決定 D46-P14） ---


def test_low_disk_with_nothing_running_skips_screening_without_deleting_or_stopping(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    rig.system.disk = 1  # 事前スクリーニングの起動に足りない（人工の値）
    deleted: list[int] = []
    monkeypatch.setattr(Runner, "_auto_delete", lambda self, ctx, need: deleted.append(need))
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C3" and "空きディスク" in card["screening"]["skipped"]["detail"]
    assert _screen_commands(rig) == [] and deleted == []
    assert len(_notices(rig)) == 1
    # 起動待ちのバックテストの起動は、今の決まりのまま空きを確かめる（ここで初めて削除と
    # 全体の停止の道に入る。事前スクリーニングが新しい入口を足していない）。
    rig.step()
    assert deleted and "DISK_LOW" in {item["reason"] for item in rig.state()["reasons"]}


def test_low_disk_while_something_runs_waits(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    rig.system.disk = 1
    monkeypatch.setattr(Runner, "_used", lambda self, ctx: (1, 1))
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS1" and "skipped" not in card["screening"]
    assert rig.state()["reasons"] == [] and _notices(rig) == []


def test_over_the_limit_with_a_wrong_pid_counts_a_failure_without_signals(rig: Rig) -> None:
    _until(rig, "CS2")
    pid = int(rig.card(A)["procs"]["screening"]["pid"])
    rig.procs.leaders.discard(pid)
    rig.clock.advance(seconds=int(rig.card(A)["screening"]["limit_seconds"]))
    rig.step()
    card = rig.card(A)
    assert all(group != pid for group, _ in rig.procs.signals)
    assert card["reasons"] == [] and "先頭でない" in card["screening"]["failures"][0]["detail"]
    assert card["phase"] == "CS2" and card["procs"]["screening"]["attempt"] == 2


def test_a_leftover_attempt_directory_is_skipped(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    leftover = _attempt_dir(rig, 1)
    leftover.mkdir(parents=True)
    (leftover / LAUNCH_RECORD).write_text("{}", encoding="utf-8")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS2" and card["procs"]["screening"]["attempt"] == 2
    assert card["reasons"] == []


# --- 知らせを出さずに落ち続ける・待ち続ける道（D46 第0.13節の決定 D46-U1〜D46-U6） ---


def _stop_question(rig: Rig) -> FakeIssue:
    return rig.world.issue_for("TOOL_FAILURE")


def test_a_launch_record_that_cannot_be_written_goes_on_without_screening(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """起動の記録を書けない: 1 歩を落とさず、2 回目で事前スクリーニングなしで進む
    （決定 D46-U1）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    base = _base(rig)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_bytes(b"")  # 保存先の名前にファイルがある: フォルダを作れない
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS1" and card["procs"] == {} and _notices(rig) == []
    assert card["screening"]["failures"][0]["detail"].startswith("起動できない（")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C3" and card["screening"]["skipped"]["attempts"] == 2
    assert card["reasons"] == [] and rig.state()["reasons"] == []
    assert _screen_commands(rig) == []
    (notice,) = _notices(rig)
    assert "2 回失敗" in notice.body and str(base) not in notice.body


def test_one_failed_launch_is_retried_and_a_half_written_record_is_not_adopted(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")

    def half(directory: Path, data: Any) -> bool:
        directory.mkdir(parents=True)
        (directory / LAUNCH_RECORD).write_bytes(b"")
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(runner_module, "create_launch_record", half)
        rig.step()
    assert _phase(rig) == "CS1" and _screen_commands(rig) == []
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "CS2" and card["procs"]["screening"]["attempt"] == 2
    assert len(card["screening"]["failures"]) == 1 and _notices(rig) == []


def test_after_two_failed_launches_only_the_notice_is_retried(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2 回目の知らせを GitHub に書けない間は待ち、書けた歩で進む（起動し直さない。L10）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")

    def refuse(*_: Any, **__: Any) -> None:
        raise PermissionError(13, "人工の失敗")

    def unreachable(self: Runner, **_: Any) -> None:
        raise ToolFailure("試験: GitHub に届かない")

    with monkeypatch.context() as patch:
        patch.setattr(runner_module, "create_launch_record", refuse)
        rig.step()
        patch.setattr(Runner, "_notice_once", unreachable)
        rig.step()
        assert _phase(rig) == "CS1"
    with monkeypatch.context() as patch:
        patch.setattr(Runner, "_notice_once", unreachable)
        rig.step()
    assert _phase(rig) == "CS1" and _screen_commands(rig) == []
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C3" and card["screening"]["skipped"]["attempts"] == 2
    assert _screen_commands(rig) == [] and len(_notices(rig)) == 1


def test_a_pid_that_cannot_be_recorded_keeps_the_running_screening(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """起動の後に PID を書き足せない: 実行中の事前スクリーニングを見張り続ける
    （決定 D46-U10）。"""

    def refuse(*_: Any) -> None:
        raise PermissionError(13, "人工の失敗")

    monkeypatch.setattr(runner_module, "complete_launch_record", refuse)
    _until(rig, "CS2")
    card = rig.card(A)
    assert isinstance(card["procs"]["screening"]["pid"], int)
    assert card["screening"]["failures"] == [] and len(_screen_commands(rig)) == 1
    _finish(rig)
    rig.step()
    assert _phase(rig) == "C4" and rig.card(A)["screening"]["result"]["attempt"] == 1


def test_a_result_that_cannot_be_copied_stops_only_that_card(rig: Rig) -> None:
    """Mac の結果を写せない: 2 回目でカードだけを止めて問い、「1」で同じ結果を写し直す。"""
    _until(rig, "CS2")
    blocked = _base(rig) / "screening.json"
    blocked.mkdir()  # 写し先の名前にフォルダがある: 置き換えられない
    _finish(rig)
    rig.step()
    assert _phase(rig) == "CS2" and rig.card(A)["reasons"] == []
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C13" and card["return_phase"] == "CS2"
    assert [item["reason"] for item in card["reasons"]] == ["TOOL_FAILURE"]
    assert rig.state()["reasons"] == []  # 全体は止まらない
    assert sorted(path.name for path in _base(rig).iterdir()) == [
        "attempts",
        "screening.json",
    ]  # 書きかけを残さない
    question = _stop_question(rig)
    assert "事前スクリーニングは終わったが" in question.body and str(blocked) not in question.body
    blocked.rmdir()
    rig.world.answer(question.number, "1")
    rig.step()
    card = rig.card(A)
    assert card["phase"] == "C4" and card["screening"]["result"]["attempt"] == 1
    assert len(_screen_commands(rig)) == 1 and blocked.is_file()


def test_a_plan_that_cannot_be_written_stops_only_the_aws_card(tmp_path: Path) -> None:
    """AWS の結果を送る前の計画を手元に書けない: 同じく 2 回目でカードを止めて問う。"""
    world = _aws_screening(tmp_path)
    rig = world.rig
    plans = rig.paths.cloud_dir / "reflect"
    if plans.exists():
        shutil.rmtree(plans)
    plans.parent.mkdir(parents=True, exist_ok=True)
    plans.write_bytes(b"")
    _finish(rig, card=CARD_ID, directory=_aws_attempt(world))
    rig.step()
    assert world.phase() == "CS2" and world.reasons() == []
    rig.step()
    assert world.phase() == "C13" and world.reasons() == ["TOOL_FAILURE"]
    assert memory_store(world.client).read(f"{_s3_screening(world)}/screening.json") is None
    plans.unlink()
    rig.world.answer(_stop_question(rig).number, "1")
    rig.step()
    assert world.phase() in {"C3", "C4"} and world.reasons() == []
    assert memory_store(world.client).read(f"{_s3_screening(world)}/screening.json") is not None


def _broken_git(*_: Any) -> tuple[str, ...]:
    raise ToolFailure("git status が失敗した: 試験の文")


def _titled(rig: Rig, title: str) -> list[FakeIssue]:
    return [issue for issue in _notices(rig) if issue.title == title]


def test_git_failures_before_a_launch_are_noticed_after_two_hours(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """起動の前の git の失敗: カードは止めず、2 時間で知らせを 1 件、直れば進む（決定 D46-U3）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    with monkeypatch.context() as patch:
        patch.setattr(FakeGit, "exec_dirty_paths", _broken_git)
        rig.step()
        since = rig.state()["waiting_since"]["launch_git"]
        rig.step(minutes=115)
        assert _notices(rig) == []
        rig.step()
        rig.step()
        (notice,) = _titled(rig, LAUNCH_GIT_NOTICE_TITLE)
        assert since in notice.body and "試験の文" not in notice.body and notice.comments == []
        notice.closed = True  # 人間が閉じても、同じ続きでは作り直さない
        rig.step()
        assert len(_notices(rig)) == 1
        card = rig.card(A)
        assert card["phase"] == "CS1" and card["reasons"] == [] and card["retries"] == {}
        assert rig.state()["reasons"] == [] and _screen_commands(rig) == []
    rig.step()
    assert _phase(rig) == "CS2" and rig.state()["waiting_since"] == {}


def test_a_git_success_restarts_the_clock(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    monkeypatch.setattr(rig.system, "disk", 100 * 1000**3)
    for _ in range(2):
        with monkeypatch.context() as patch:
            patch.setattr(FakeGit, "exec_dirty_paths", _broken_git)
            rig.step()
            rig.step(minutes=110)
        # 起動はしないが、起動の前の git の操作は通る歩を 1 つはさむ。
        with monkeypatch.context() as patch:
            patch.setattr(FakeGit, "is_ancestor_checked", lambda self, first, second: False)
            rig.step()
        assert rig.state()["waiting_since"] == {} and _phase(rig) == "CS1"
    assert _notices(rig) == []


def _broken_ancestor(*_: Any) -> bool:
    raise ToolFailure("git merge-base が失敗した: 試験の文")


@pytest.mark.parametrize("phase", ["CS1", "C3"])
def test_only_the_ancestor_check_failing_before_a_launch_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """「祖先か」を見る操作だけが失敗し続けても、黙って待たない（Mac の事前スクリーニングと本番の
    起動。
    決定 D46-U21）。ほかの git の操作は通る。"""
    rig = make_rig(tmp_path)
    config = CONFIG if phase == "CS1" else OFF
    rig.world.put_on_main({SCREENING_CONFIG_PATH: config, _queue(A): card_bytes(FIRST)})
    with _no_launch(monkeypatch):
        _until(rig, phase)
    with monkeypatch.context() as patch:
        patch.setattr(FakeGit, "is_ancestor_checked", _broken_ancestor)
        rig.step()
        rig.step(minutes=115)
        assert _notices(rig) == []
        rig.step()
        (notice,) = _titled(rig, LAUNCH_GIT_NOTICE_TITLE)
        assert "試験の文" not in notice.body
        card = rig.card(A)
        assert card["phase"] == phase and card["reasons"] == [] and card["retries"] == {}
        assert _screen_commands(rig) == [] and rig.wrapper.launched == []
    _until(rig, "CS2" if phase == "CS1" else "C4")
    assert rig.state()["waiting_since"] == {}


@pytest.mark.parametrize("phase", ["CS1", "C3"])
def test_the_ancestor_check_of_the_prereg_is_also_inside_the_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """worktree を最新にする検査が通った後の、事前登録の検査だけの失敗も同じに数える。"""
    rig = make_rig(tmp_path)
    config = CONFIG if phase == "CS1" else OFF
    rig.world.put_on_main({SCREENING_CONFIG_PATH: config, _queue(A): card_bytes(FIRST)})
    with _no_launch(monkeypatch):
        _until(rig, phase)
    monkeypatch.setattr(Runner, "_exec_ready", lambda self, ctx: True)
    monkeypatch.setattr(FakeGit, "is_ancestor_checked", _broken_ancestor)
    rig.step()
    assert "launch_git" in rig.state()["waiting_since"] and _phase(rig) == phase


def test_a_screening_that_ignores_the_signal_is_noticed_after_two_hours(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """合図の後も終わらない事前スクリーニング: 強制終了せず、2 時間で知らせを 1 件
    （決定 D46-U4）。"""
    _until(rig, "CS2")
    pid = int(rig.card(A)["procs"]["screening"]["pid"])
    monkeypatch.setattr(
        FakeProcs, "signal_group", lambda self, group, sign: self.signals.append((group, sign))
    )
    rig.clock.advance(seconds=int(rig.card(A)["screening"]["limit_seconds"]))
    rig.step()
    sent = list(rig.procs.signals)
    rig.step(minutes=115)
    assert _notices(rig) == []
    rig.step()
    rig.step()
    (notice,) = _titled(rig, SCREENING_STUCK_NOTICE_TITLE)
    assert A in notice.body and notice.comments == []
    assert rig.procs.signals == sent and _phase(rig) == "CS2"  # 合図は増えない・待ち続ける
    rig.procs.alive_pids.discard(pid)  # 人間が手で終わらせた
    rig.step()
    card = rig.card(A)
    assert card["procs"]["screening"]["attempt"] == 2 and "stopping_since" not in card["screening"]


def test_rows_that_cannot_be_sent_are_noticed_after_two_hours(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """台帳の PR を送れない: 送り直し続け、2 時間で知らせを 1 件、直れば進む（決定 D46-U4）。"""
    _until(rig, "CS2")
    _append_screening_rows(rig, str(rig.card(A)["experiment"]), finish=True)
    _finish(rig)

    def refuse(self: FakeGit) -> None:
        raise ToolFailure("git push が失敗した: 試験の文")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGit, "exec_push", refuse)
        rig.step()
        assert "exec_send" in rig.state()["waiting_since"]
        rig.step(minutes=115)
        assert _notices(rig) == []
        rig.step()
        rig.step()
        (notice,) = _titled(rig, EXEC_SEND_NOTICE_TITLE)
        assert notice.comments == [] and "試験の文" not in notice.body
        assert _phase(rig) == "C3" and rig.wrapper.launched == []
        assert rig.state()["reasons"] == [] and rig.card(A)["reasons"] == []
    _until(rig, "C4")
    assert rig.state()["waiting_since"] == {}


def test_a_rewritten_ledger_stops_everything_and_is_released_after_the_repair(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """手元の台帳の、git にある部分が書き換わった: 見つけた歩で全体を止めて問い、直れば残った行を
    送って自動で外れる（決定 D46-U6）。"""
    path = rig.world.exec_dir / TRIAL
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        good = _append_screening_rows(rig, "c_an_older_card", finish=True)
        rig.step()
        rig.step()
        assert rig.state()["exec_pr"] is None
        more = _with_screening_rows(good, "c_another_card", finish=True)
        path.write_bytes(b"x" + more[1:])  # 古い行の 1 文字が変わった
        rig.step()
        question = rig.world.issue_for("LEDGER_CHECK_FAILED")
        assert "書き換わっている" in question.body
        (item,) = rig.state()["reasons"]
        assert item["reason"] == "LEDGER_CHECK_FAILED" and item["card"] == A
        sent = len(_exec_pulls(rig))
        rig.step()  # 止めている間の送り直しも、続きでない台帳は送らない
        assert len(_exec_pulls(rig)) == sent and rig.state()["exec_queue"] == []
        assert not question.closed
        path.write_bytes(more)  # 人間が正しい中身に戻した
        for _ in range(4):
            rig.step()
        assert rig.world.files(rig.world.main)[TRIAL] == more
        assert question.closed and rig.state()["reasons"] == []


def test_a_rewritten_ledger_is_not_committed_while_something_runs(rig: Rig) -> None:
    """重い処理が実行されている間の道でも、コミットの前に同じ検査で止める（決定 D46-U6）。"""
    _until(rig, "CS2")
    rows = _append_screening_rows(rig, str(rig.card(A)["experiment"]), finish=True)
    _finish(rig)
    _until(rig, "C4")
    assert rig.world.files(rig.world.main)[TRIAL].startswith(rows)
    path = rig.world.exec_dir / TRIAL
    data = path.read_bytes()
    path.write_bytes(b"x" + data[1:])
    head = rig.world.exec_head
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["LEDGER_CHECK_FAILED"]
    assert rig.world.exec_head == head and _phase(rig) == "C4"  # 実行中の計算は止めない


@pytest.mark.parametrize("damage", ["cut", "emptied"])
def test_a_ledger_cut_in_the_middle_of_a_line_stops_everything(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """git にある部分が行の途中で切れた（末尾が改行でない）・空になったときも、見つけた歩で全体を
    止めて問い、正しい中身に戻ると自動で外れる（決定 D46-U6）。"""
    path = rig.world.exec_dir / TRIAL
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        good = _append_screening_rows(rig, "c_an_older_card", finish=True)
        rig.step()
        rig.step()
        path.write_bytes(good[:-20] if damage == "cut" else b"")
        rig.step()
        question = rig.world.issue_for("LEDGER_CHECK_FAILED")
        assert "書き換わっている" in question.body
        path.write_bytes(good)
        rig.step()
        assert question.closed and rig.state()["reasons"] == []


def test_an_unfinished_append_is_not_a_rewrite(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """git にある部分がそのままで、足した行だけが途中なら、書き換わりとは読まない。"""
    path = rig.world.exec_dir / TRIAL
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
        good = _append_screening_rows(rig, "c_an_older_card", finish=True)
        rig.step()
        rig.step()
        path.write_bytes(good + b'{"half":')
        rig.step()
        assert rig.state()["reasons"] == []


@pytest.mark.parametrize("why", ["lock", "slots", "stopped"])
def test_a_step_that_does_not_try_git_restarts_the_clock(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """git を試さなかった歩があれば「続いた」と数えず、次の失敗から数え直す（決定 D46-U19）。"""
    with _no_launch(monkeypatch):
        _until(rig, "CS1")
    monkeypatch.setattr(FakeGit, "exec_dirty_paths", _broken_git)
    rig.step()
    assert "launch_git" in rig.state()["waiting_since"]
    lock = rig.world.exec_dir / "research" / "trial_ledger.lock"
    with monkeypatch.context() as patch:
        if why == "lock":
            lock.write_text("", encoding="utf-8")
        elif why == "slots":
            patch.setattr(Runner, "_used", lambda self, ctx: (2, 2))
        else:
            patch.setattr(Runner, "_stopped", lambda self, ctx: True)
        rig.step()
        assert rig.state()["waiting_since"] == {}
    lock.unlink(missing_ok=True)
    rig.step(minutes=180)
    assert "launch_git" in rig.state()["waiting_since"] and _notices(rig) == []


def test_the_step_failure_notice_is_not_closed_by_the_next_step(rig: Rig) -> None:
    """手元の記録を使わずに作った知らせを、次の 1 歩が「状態に無い issue」として閉じない。"""
    failures = StepFailures(rig.paths.step_failing_path, rig.github, rig.clock.now)
    failures.unexpected(OSError(28, "人工の失敗"))
    rig.step()
    rig.step()
    (notice,) = _titled(rig, STEP_FAILED_NOTICE_TITLE)
    assert not notice.closed


# --- 小さな約束 ---


def test_the_runner_may_launch_the_screen_command() -> None:
    assert "screen" in ALLOWED_EXPERIMENT_COMMANDS


# --- 保存先（決定 D46-P17・D46-L2。保存先を直す PR） ---


def test_a_mac_card_screens_in_its_version_dir_and_not_in_the_runner_place(rig: Rig) -> None:
    """Mac のカードは、試みごとの保存先も成果物の写しも版の保存先の `screening/` に置き、
    Voyager Research Engine の保存先（PR 4 の保存先）には何も作らない。版 1 の run は同じ版の
    保存先で今までどおり起動する。"""
    _until(rig, "CS2")
    experiment = str(rig.card(A)["experiment"])
    base = rig.paths.version_dir(experiment, 1) / "screening"
    proc = rig.card(A)["procs"]["screening"]
    assert Path(proc["state_dir"]) == base / "attempts" / "1"
    _finish(rig)
    rig.step()
    assert _phase(rig) == "C4" and len(rig.wrapper.launched) == 1
    assert json.loads((base / "screening.json").read_text(encoding="utf-8"))["attempt"] == 1
    assert (base / "screening.md").is_file()
    assert not rig.paths.screening_dir(A).exists()
    assert not (rig.paths.runner_dir / "screening").exists()


def _aws_screening(tmp_path: Path) -> AwsWorld:
    """AWS で版 1 を実行するカード（研究の保存先は記憶の中の S3。人工）を事前スクリーニング中まで
    進める。"""
    world = _aws_world(tmp_path)
    world.rig.world.put_on_main({SCREENING_CONFIG_PATH: CONFIG})
    _until(world.rig, "CS2", card=CARD_ID)
    return world


def _aws_attempt(world: AwsWorld, attempt: int = 1) -> Path:
    return world.rig.paths.screening_dir(CARD_ID) / "attempts" / str(attempt)


def _s3_screening(world: AwsWorld) -> str:
    experiment = str(world.rig.card(CARD_ID)["experiment"])
    return f"runs/experiments/{experiment}/v1/screening"


def test_an_aws_card_keeps_attempts_on_the_mac_and_puts_the_result_in_s3(
    tmp_path: Path,
) -> None:
    """AWS のカード（決定 D46-M1 = A）: 試みごとの保存先は Mac の Voyager Research Engine の
    保存先、正常に終わった試みの成果物は研究の保存先の版の保存先（反映の規則）。手元に版の
    ディレクトリを作らない。"""
    world = _aws_screening(tmp_path)
    rig = world.rig
    directory = _aws_attempt(world)
    assert Path(rig.card(CARD_ID)["procs"]["screening"]["state_dir"]) == directory
    _finish(rig, card=CARD_ID, directory=directory)
    rig.step()
    assert world.phase() in {"C3", "C4"} and world.reasons() == []
    store = memory_store(world.client)
    prefix = _s3_screening(world)
    assert store.read(f"{prefix}/screening.json") == (directory / "screening.json").read_bytes()
    assert store.read(f"{prefix}/screening.md") == (directory / "screening.md").read_bytes()
    experiment = str(rig.card(CARD_ID)["experiment"])
    assert not rig.paths.version_dir(experiment, 1).exists()
    assert not (rig.paths.screening_dir(CARD_ID) / "screening.json").exists()
    assert rig.card(CARD_ID)["screening"]["result"]["attempt"] == 1
    assert not (rig.paths.cloud_dir / "reflect" / f"{CARD_ID}--screening.json").exists()


def test_an_unreachable_store_keeps_screening_and_stops_after_six_hours(
    tmp_path: Path,
) -> None:
    """S3 に届かない（決定 D46-M2 = A）: 事前スクリーニング中のまま 1 歩ごとに書き直し、
    事前スクリーニングは実行し直さない。6 時間を超えたらツールの失敗でカードを止める。
    答えの後は同じ試みの成果物を書く。"""
    world = _aws_screening(tmp_path)
    rig = world.rig
    _finish(rig, card=CARD_ID, directory=_aws_attempt(world))
    world.client.fail("put_object", times=1000)
    notes = rig.step()
    assert any("6 時間まで変化なし" in note for note in notes), notes
    card = rig.card(CARD_ID)
    assert card["phase"] == "CS2" and card["reasons"] == []
    assert "result" not in card["screening"] and card["screening"]["failures"] == []
    rig.step(minutes=60 * 5)
    assert world.phase() == "CS2" and world.reasons() == []
    rig.step(minutes=61)
    card = rig.card(CARD_ID)
    assert card["phase"] == "C13" and card["return_phase"] == "CS2"
    assert [item["reason"] for item in card["reasons"]] == ["TOOL_FAILURE"]
    assert len(_screen_commands(rig)) == 1  # 事前スクリーニングは 1 回だけ起動した
    assert memory_store(world.client).read(f"{_s3_screening(world)}/screening.json") is None


def test_a_different_object_in_s3_stops_the_card_without_writing(tmp_path: Path) -> None:
    """S3 の同じ名前に別の中身がある（決定 D46-M2 = A）: 何も書かずに `VERSION_DIR_CONFLICT`
    でカードを止める（事前スクリーニングを止まりの前の段に残し、実行し直さない）。"""
    world = _aws_screening(tmp_path)
    rig = world.rig
    prefix = _s3_screening(world)
    world.put(f"{prefix}/screening.json", b'{"other": true}')
    _finish(rig, card=CARD_ID, directory=_aws_attempt(world))
    rig.step()
    card = rig.card(CARD_ID)
    assert card["phase"] == "C13" and card["return_phase"] == "CS2"
    assert [item["reason"] for item in card["reasons"]] == ["VERSION_DIR_CONFLICT"]
    store = memory_store(world.client)
    assert store.read(f"{prefix}/screening.json") == b'{"other": true}'
    assert store.read(f"{prefix}/screening.md") is None
    assert len(_screen_commands(rig)) == 1


def test_the_same_content_already_in_s3_is_not_a_conflict(tmp_path: Path) -> None:
    """前の 1 歩で途中まで書いた（同じ中身が既にある）なら食い違いにせず、残りを書いて進む。"""
    world = _aws_screening(tmp_path)
    rig = world.rig
    directory = _aws_attempt(world)
    _finish(rig, card=CARD_ID, directory=directory)
    prefix = _s3_screening(world)
    world.put(f"{prefix}/screening.json", (directory / "screening.json").read_bytes())
    rig.step()
    assert world.reasons() == [] and world.phase() in {"C3", "C4"}
    store = memory_store(world.client)
    assert store.read(f"{prefix}/screening.md") == (directory / "screening.md").read_bytes()
