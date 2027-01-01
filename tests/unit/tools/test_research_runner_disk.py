"""D32 実装 PR 1（ディスク不足の止まりの直し。決定 1〜6・10〜19）の受入テスト（D32 §9 の 1〜5）。

人工の世界（`tests.fixtures.research_runner`）と、作業用の一時ディレクトリに作った人工の `runs/`・
人工の状態だけを使う。本物の `runs/`・台帳・snapshot には触れない。成績の数値は扱わない（台帳の行は
作らず、判定の値を読む関数は経路 (1) で呼ばれないことを確かめる）。

「Voyager Research Engine が止まった」は、それ以後の状態の保存がすべて行われない
形で真似る（`_kill`）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import START, FakeSystem, Rig, _Crash, _kill, make_rig
from tools.ops.hypothesis_cards.repo import OverlayView, ToolFailure
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.disk import file_digest, tree_size
from tools.ops.research_runner.ledger_rows import review_proceeded, review_result, review_row_count
from tools.ops.research_runner.ports import RunIdsUnreadable
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.runner_ci.model import GitError, GitSnapshot

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

GB = 1000**3
HUMAN = "h-20261125-pullback"
AI = "h-20261125-ai-breakout"
EXP_H = "c_h20261125_pullback_usdjpy"
EXP_A = "c_h20261125_ai_breakout_eurusd"


@dataclass
class _GrowingDisk(FakeSystem):
    """消すと空きが増えるディスク（人工のファイルの 1 バイトを `scale` バイトと数える）。"""

    runs: Path = Path()
    base: int = 0
    start: int = 0
    scale: int = GB

    def free_disk_bytes(self, path: Path) -> int:
        return self.base + (self.start - _run_details(self.runs)) * self.scale


def _run_details(runs: Path) -> int:
    """`runs/` 直下の 64 桁の名前の保存先のフォルダの大きさの合計
    （状態のファイルの書き込みを数えない）。"""
    if not runs.is_dir():
        return 0
    return sum(tree_size(child) for child in runs.iterdir() if len(child.name) == 64)


def _hex(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def _put(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_rig(tmp_path)


def _card(
    card_id: str,
    experiment: str,
    version: int,
    *,
    phase: str = "C14",
    review: str | None = "NOT_ADVANCE",
    gate: bool = True,
    repro: str | None = "MATCH",
    **fields: Any,
) -> CardState:
    card = CardState(
        card_id=card_id,
        mouth="human",
        phase=phase,
        taken_at=format_time(START),
        symbol="USDJPY",
        experiment=experiment,
        version=version,
        repro=repro,
        review=review,
        checks={"gate_passed": True} if gate else {},
        trial_counts={str(number): 1 for number in range(1, version + 1)},
    )
    for key, value in fields.items():
        setattr(card, key, value)
    return card


def _save(rig: Rig, *cards: CardState, recorded: bool = True) -> None:
    """状態を置く。終わったカードは、一巡の記録が main に入った形にする（`recorded` が偽なら
    入れない。報告の PR も `done/` への移動の PR も作られなかった形）。"""
    store = StateStore(rig.paths.state_dir)
    if recorded:
        rig.world.record_finished(
            *(card.card_id for card in cards if card.phase == "C14" and card.pr is None)
        )
    for card in cards:
        store.save_card(card)
    store.save_global(
        GlobalState(
            boot_id="boot-1",
            cards=[card.card_id for card in cards],
            weekly_last_week="2026-11-23",
        )
    )


def _load(rig: Rig, card_id: str) -> CardState:
    return StateStore(rig.paths.state_dir).load_card(card_id)


def _update(rig: Rig, card_id: str, **fields: Any) -> None:
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(card_id)
    for key, value in fields.items():
        setattr(card, key, value)
    store.save_card(card)
    if fields.get("phase") == "C14":
        rig.world.record_finished(card_id)


def _runs_of(
    rig: Rig,
    mapping: Mapping[tuple[str, int], tuple[str, ...]],
    unreadable: set[Path] | None = None,
) -> None:
    """版のディレクトリ → run の識別子の人工の対応（探索の記録の代わり）。版のディレクトリと run の
    詳細のファイルも作る。"""
    by_dir = {
        str(rig.paths.version_dir(exp, version)): ids for (exp, version), ids in mapping.items()
    }
    blocked = {str(path) for path in unreadable or set()}

    def run_ids(version_dir: Path) -> tuple[str, ...]:
        if str(version_dir) in blocked:
            raise RunIdsUnreadable("試験: 読めない")
        return by_dir.get(str(version_dir), ())

    rig.evaluation.run_ids = run_ids  # type: ignore[method-assign]
    for (exp, version), ids in mapping.items():
        _put(rig.paths.version_dir(exp, version) / "record.json", "{}")
        for run_id in ids:
            _put(rig.world.repo / "runs" / run_id / "trades.parquet", "tt")


def _repro(rig: Rig, experiment: str, version: int = 1) -> tuple[Path, Path]:
    """再現の保存先（照合の報告と、実行し直した run の詳細の `runs/`）。"""
    base = rig.paths.repro_out(experiment, version)
    report = _put(base / "reproduction.json", "{}")
    copy = _put(base / "runs" / _hex(f"copy-{experiment}") / "trades.parquet", "cc")
    return report, copy


def _listed(rig: Rig) -> list[str]:
    rows: list[str] = []
    for listing in sorted(rig.paths.deleted_dir.glob("*.jsonl")):
        rows += [json.loads(line)["path"] for line in listing.read_text().splitlines()]
    return rows


def _no_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """経路 (1)・(3) は判定の値を見ない（D32 の決定 2）: 読めば落ちる。"""

    def forbidden(self: Any, card: CardState) -> bool:
        raise AssertionError("判定の値を読んだ")

    monkeypatch.setattr(runner_module.Runner, "_cannot_enter_review", forbidden)


def _through_world(rig: Rig) -> dict[str, Path]:
    """通しの 2 枚と同じ形: 人間の口の版 2、AI の口の版 3、再現は版 1 だけ。ほかに、関門の前の
    カードの出力・64 桁でない名前・`runs/runner/` を置く。"""
    human = _card(HUMAN, EXP_H, 2)
    ai = _card(AI, EXP_A, 3)
    other = _card("h-20261125-other", "c_other", 1, phase="C7", review=None, gate=False, repro=None)
    _save(rig, human, ai, other)
    ids = {
        (EXP_H, 1): (_hex("h1a"), _hex("h1b")),
        (EXP_H, 2): (_hex("h2a"),),
        (EXP_A, 1): (_hex("a1a"),),
        (EXP_A, 2): (_hex("a2a"),),
        (EXP_A, 3): (_hex("a3a"), _hex("a3b")),
        ("c_other", 1): (_hex("o1"),),
    }
    _runs_of(rig, ids)
    report_h, copy_h = _repro(rig, EXP_H)
    report_a, copy_a = _repro(rig, EXP_A)
    return {
        "report_h": report_h,
        "copy_h": copy_h,
        "report_a": report_a,
        "copy_a": copy_a,
        "other": rig.world.repo / "runs" / _hex("o1") / "trades.parquet",
        "not_hex": _put(rig.world.repo / "runs" / "not-a-run-id" / "x.parquet"),
        "runner": _put(rig.paths.runner_dir / "state" / "keep.txt"),
        "version_dir": rig.paths.version_dir(EXP_H, 1) / "record.json",
        **{
            f"run_{exp}_{version}_{index}": rig.world.repo / "runs" / run_id / "trades.parquet"
            for (exp, version), values in ids.items()
            if exp != "c_other"
            for index, run_id in enumerate(values)
        },
    }


# --- 1・1b・1g: 候補でない終わりのカードは 1 歩に 1 つの保存先ずつ、全版を消す -------------


def test_finished_cards_are_cleared_one_place_per_step_in_seven_steps(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実装より前に終わった通しの 2 枚と同じ形（報告の PR は merge 済み）で、1 歩に 1 つの保存先ずつ
    消え、7 歩で終わる。版の記録は 2 種類がそろった歩で足される。照合の報告・版のディレクトリ・
    ほかのカード・64 桁でない名前・`runs/runner/` は残る。8 歩目は何も消さない（決定 1・2・6、
    仮置き 18・20・22）。判定の値は読まない。"""
    _no_verdict(monkeypatch)
    paths = _through_world(rig)
    expected = [
        (HUMAN, "run:v1", []),
        (HUMAN, "repro:v1", [1]),
        (HUMAN, "run:v2", [1, 2]),
        (AI, "run:v1", []),
        (AI, "repro:v1", [1]),
        (AI, "run:v2", [1, 2]),
        (AI, "run:v3", [1, 2, 3]),
    ]
    heavy = {(card_id, place) for card_id, place, _ in expected}
    done: list[tuple[str, str]] = []
    for card_id, place, versions in expected:
        before = len(_listed(rig))
        rig.step()
        done.append((card_id, place))
        cleared = {
            (owner, item)
            for owner in (HUMAN, AI)
            for item in _load(rig, owner).checks.get("deleted_places", [])
        }
        assert cleared & heavy == set(done)
        assert _load(rig, card_id).checks.get("deleted_versions", []) == versions
        assert len(_listed(rig)) > before
    # 存在しない保存先（版 2 以降の再現）は枠を使わずに片づけ済みになる。
    assert set(_load(rig, HUMAN).checks["deleted_places"]) == {
        "run:v1",
        "repro:v1",
        "run:v2",
        "repro:v2",
    }
    rows = len(_listed(rig))
    rig.step()
    assert len(_listed(rig)) == rows
    keep = {"report_h", "report_a", "other", "not_hex", "runner", "version_dir"}
    for name, path in paths.items():
        assert path.exists() is (name in keep), name
    assert len(rows_unique := set(_listed(rig))) == rows and rows_unique


# --- 1c・2: 候補でない終わりでないカードは経路 (1) で消えない ---------------------------


def _open_pr(rig: Rig) -> dict[str, Any]:
    rig.world.branches["runner/report-x"] = rig.world.main
    number = rig.world.open_pr("runner/report-x", "報告", "本文")
    # merge されないまま（GitHub が Voyager Research Engine の頼みを拒む。
    # D33 の決定 1 の後は Voyager Research Engine が頼む）。
    rig.world.prs[number].merge_refusal = "Pull request is not mergeable"
    return {"kind": "report", "number": number}


def _review_ledger(rig: Rig) -> Path:
    return rig.world.exec_dir / "research/adoption_reviews.jsonl"


def _review_row(result: str, seed: str = "e") -> str:
    """審査台帳の 1 行（人工。`{digest, entry, prev}` の形）。"""
    entry = {"experiment_id": seed * 64, "execution": 1, "result": result}
    return json.dumps({"digest": "0", "entry": entry, "prev": None}) + "\n"


@pytest.mark.parametrize("review", [None, "DEFERRED"])
@pytest.mark.parametrize("ledger", ["missing", "unreadable", "broken", "cut", "unknown_result"])
def test_without_a_readable_review_ledger_the_card_waits(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, ledger: str, review: str | None
) -> None:
    """審査台帳のファイルが無い・読めない・壊れた行がある 1 歩では、候補でないことを確かめられない。
    状態の結果が「進めない」でないカードは消さずに待ち、理由を 1 歩のログに書く。読めるようになった
    後の 1 歩で消える。状態が「進めない」のカードは待たない（D70 §4.2、仮決定 22）。"""
    executions = {"1": {"experiment_id": "e" * 64, "execution": 1}}
    waiting = _card(HUMAN, EXP_H, 1, review=review, gate=False, repro=None, executions=executions)
    decided = _card(AI, EXP_A, 1, repro=None)
    _save(rig, waiting, decided)
    _runs_of(rig, {(EXP_H, 1): (_hex("h"),), (EXP_A, 1): (_hex("a"),)})
    path = _review_ledger(rig)
    good = _review_row("DEFERRED")
    original = Path.read_bytes

    def refused(self: Path) -> bytes:
        if self == path:
            raise PermissionError("試験: 読めない")
        return original(self)

    if ledger == "missing":
        path.unlink()
    elif ledger == "broken":
        _put(path, good + "{broken\n")
    elif ledger == "cut":
        _put(path, good + _review_row("PROCEED")[:-9])
    elif ledger == "unknown_result":
        _put(path, good + _review_row("SOMETHING_ELSE"))
    runs = rig.world.repo / "runs"
    runner, origin = rig.runner(), rig.world.main
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    cards = {HUMAN: waiting, AI: decided}
    with monkeypatch.context() as patch:
        if ledger == "unreadable":
            patch.setattr(Path, "read_bytes", refused)
        for _ in range(2):  # 片づけの段だけを通す
            ctx = runner_module._Context(state, cards, rig.clock.now(), origin)
            runner._tidy(ctx)
    assert (runs / _hex("h")).exists() and not (runs / _hex("a")).exists()
    assert sum(f"{HUMAN}: 審査台帳が無いか" in note for note in ctx.notes) == 1
    assert not waiting.checks.get("deleted_places") and not waiting.checks.get("kept_places")
    _put(path, good)
    runner._tidy(runner_module._Context(state, cards, rig.clock.now(), origin))
    assert not (runs / _hex("h")).exists()


def test_the_latest_readable_review_row_decides() -> None:
    """最新の行が「進める」なら候補。古い「保留」の後の「進める」も、ほかのカードの壊れた行も、
    見落とさない。別のカードの「進める」は数えない。"""
    mine = [("e" * 64, 1)]

    def read(*rows: str) -> bool | None:
        return review_proceeded("".join(rows).encode(), mine)

    assert read() is False
    assert read(_review_row("DEFERRED"), _review_row("PROCEED")) is True
    assert read(_review_row("PROCEED"), "{broken\n") is True
    assert read(_review_row("DEFERRED"), _review_row("PROCEED", "f")) is False
    assert read(_review_row("PROCEED", "f"), '{"entry": {"result": "PROCEED"}}\n') is None
    assert read("[]\n") is None and review_proceeded(None, mine) is None


@pytest.mark.parametrize("value", [[], {}, {"a": 1}, None, 1, True, "", "proceed", ["PROCEED"]])
def test_a_review_row_with_a_strange_result_is_unreadable_not_a_crash(value: Any) -> None:
    """`result` が文字列でない・語彙に無い行は「読めない行」。行を探す実行が無くても、例外を出さずに
    「決められない」になり、ほかの読み方は今までどおりその行を飛ばす。"""
    entry = {"experiment_id": "e" * 64, "execution": 1, "result": value}
    data = (_review_row("DEFERRED") + json.dumps({"entry": entry}) + "\n").encode()
    assert review_proceeded(data, []) is None
    assert review_proceeded(data, [("e" * 64, 1)]) is None
    assert review_result(data, "e" * 64, 1) == "DEFERRED"
    assert review_row_count(data, "e" * 64, 1) == 1


@pytest.mark.parametrize(
    "line",
    [
        "[" * 100_000,
        "\x00",
        "null",
        "1",
        "{}",
        '{"entry": []}',
        '{"entry": {"experiment_id": [], "execution": 1, "result": "PROCEED"}}',
        '{"entry": {"experiment_id": "x", "execution": "1", "result": "PROCEED"}}',
        '{"entry": {"experiment_id": "x", "execution": true, "result": "PROCEED"}}',
        '{"entry": {"experiment_id": "x", "result": "PROCEED"}}',
    ],
)
def test_review_rows_of_any_other_shape_are_unreadable(line: str) -> None:
    data = (_review_row("DEFERRED") + line + "\n").encode()
    assert review_proceeded(data, [("e" * 64, 1)]) is None
    assert review_result(data, "e" * 64, 1) == "DEFERRED"
    assert review_proceeded(b"\xff\xfe\n", []) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"executions": {"1": None}},
        {"executions": {"1": {}}},
        {"executions": {"1": {"experiment_id": "e" * 64, "execution": "x"}}},
        {"executions": {"1": {"experiment_id": "e" * 64, "execution": None}}},
        {"executions": []},
        {"review": []},
        {"review": {"a": 1}},
    ],
    ids=str,
)
def test_a_card_state_of_a_strange_shape_waits_and_the_step_goes_on(
    rig: Rig, fields: dict[str, Any]
) -> None:
    """カードの状態の審査の結果・実行の記録の形が違っても、そのカードを消さずに 1 歩が最後まで進み、
    ほかのカードの片づけは続く。"""
    strange = _card(HUMAN, EXP_H, 1, review=None, gate=False, repro=None)
    for key, value in fields.items():
        setattr(strange, key, value)
    _save(rig, strange, _card(AI, EXP_A, 1, repro=None))
    _runs_of(rig, {(EXP_H, 1): (_hex("h"),), (EXP_A, 1): (_hex("a"),)})
    rig.step()
    runs = rig.world.repo / "runs"
    assert (runs / _hex("h")).exists() and not (runs / _hex("a")).exists()
    assert rig.state()["last_step_at"] == format_time(rig.clock.now())


@pytest.mark.parametrize(
    "error",
    [
        GitError("git ls-tree failed"),
        ToolFailure("試験"),
        FileNotFoundError("git"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "試験"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_an_unreadable_list_of_main_waits_and_the_step_goes_on(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """main の `done/` の一覧を読めない 1 歩（実物の git の失敗は `GitError`）は、消さずに待ち、
    1 歩は最後まで進む。読めた後の 1 歩で消える（D70 の仮決定 19）。"""
    _save(rig, _card(HUMAN, EXP_H, 1, review=None, gate=False, repro=None))
    _runs_of(rig, {(EXP_H, 1): (_hex("h"),)})
    runner = rig.runner()
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    card = store.load_card(HUMAN)

    def refused(self: OverlayView, prefix: str) -> tuple[str, ...]:
        raise error

    detail = rig.world.repo / "runs" / _hex("h")
    with monkeypatch.context() as patch:
        patch.setattr(OverlayView, "list", refused)
        ctx = runner_module._Context(state, {HUMAN: card}, rig.clock.now(), rig.world.main)
        runner._tidy(ctx)
        assert not runner._switch_ready(ctx, card)
    assert detail.exists() and not card.checks.get("deleted_places")
    assert sum("main の done/ の一覧を読めない" in note for note in ctx.notes) == 1
    rig.step()
    assert not detail.exists()


def test_the_real_git_view_raises_git_error_for_an_unknown_commit(tmp_path: Path) -> None:
    """上のテストの前提: 実物の `GitSnapshot.list` の失敗の型。"""
    with pytest.raises(GitError):
        GitSnapshot(tmp_path, "0" * 40).list("research/hypotheses/done/")


def test_an_unreadable_search_folder_waits_without_a_record(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """探索の記録があるかを確かめられない（フォルダを読めない）ときは、「残した」とも「消した」とも
    記録せずに待つ。"""
    _save(rig, _card(HUMAN, EXP_H, 1, review=None, gate=False, repro=None))
    _runs_of(rig, {(EXP_H, 1): ()})

    def refused(version_dir: Path) -> bool:
        raise OSError(5, "試験: 読めない")

    with monkeypatch.context() as patch:
        patch.setattr(runner_module, "has_search_record", refused)
        notes = rig.step()
    assert any("探索の記録があるかを確かめられない" in note for note in notes)
    assert "run:v1" not in str(_load(rig, HUMAN).checks)
    rig.step()
    assert _load(rig, HUMAN).checks["kept_places"][0]["reason"] == "NO_SEARCH_RECORD"


def test_the_adapter_reports_an_unreadable_search_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.ops.research_runner.adapters import LocalEvaluation

    def refused(self: Path, pattern: str) -> Any:
        raise OSError(5, "試験: 読めない")

    monkeypatch.setattr(Path, "rglob", refused)
    with pytest.raises(RunIdsUnreadable):
        LocalEvaluation(snapshots=tmp_path).run_ids(tmp_path / "v1")


@pytest.mark.parametrize("where", ["reserved", "running"])
def test_the_reproduction_output_waits_while_a_reproduction_is_pending(
    rig: Rig, where: str
) -> None:
    """終わったカードに再現の予約か実行中の再現がある間は、再現の出力を消さず、「残した」とも記録せず
    に待つ。結果が決まった後に、一致なら消え、不一致なら「残した」と記録される（仮決定 21）。"""
    runner = rig.runner()
    for result in ("MATCH", "MISMATCH"):
        card = _card(HUMAN, EXP_H, 1, review=None, gate=False, repro=None)
        card.checks["deleted_places"] = ["run:v1"]
        if where == "reserved":
            card.reservations = ["reproduce"]
        else:
            card.procs = {"reproduce": {"slots": 1}}
        _save(rig, card)
        report, copy = _repro(rig, EXP_H)
        _runs_of(rig, {(EXP_H, 1): ()})
        state = StateStore(rig.paths.state_dir).load_global()
        assert state is not None

        def tidy(state: GlobalState = state, card: CardState = card) -> None:
            ctx = runner_module._Context(state, {HUMAN: card}, rig.clock.now(), rig.world.main)
            runner._tidy(ctx)

        tidy()
        assert copy.exists() and report.exists()
        assert card.checks == {"deleted_places": ["run:v1"]}
        card.reservations, card.procs, card.repro = [], {}, result
        tidy()
        assert report.exists() and copy.exists() is (result == "MISMATCH")
        kept = [item["reason"] for item in card.checks.get("kept_places", [])]
        assert kept == ([] if result == "MATCH" else ["REPRO_NOT_MATCHED"])


#: 候補でない終わり方（D70 §2.2 の 2 の (1)(2)(3)。関門の合格・審査の結果・終わり方の識別子）。
_ENDINGS: dict[str, tuple[bool, str | None, str]] = {
    "gate_failed": (False, None, "GATE_FAILED"),
    "verifier_failed": (False, None, "VERIFIER_FAILED"),
    "human_ended": (False, None, "HUMAN_CARD_STOP"),
    "run_failed": (False, None, "RUN_FAILED"),
    "deferred": (True, "DEFERRED", "REVIEW_DEFERRED"),
    "no_review": (True, None, "HUMAN_ENDED"),
}


@pytest.mark.parametrize("ending", list(_ENDINGS))
def test_every_ending_that_is_not_a_candidate_is_cleared(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """D70-1 = A: 関門の不合格・確かめ役の不合格・人間が終えた・バックテストの失敗の後に終えた・
    保留のまま終えた・審査の結果なしのどれで終わっても、全版の run の詳細と、一致と記録された再現の
    出力が消える。版のディレクトリと照合の報告は残り、消す前の一覧（パス・大きさ・SHA-256）が
    残る。判定の値は読まない。"""
    _no_verdict(monkeypatch)
    gate, review, outcome = _ENDINGS[ending]
    _save(rig, _card(HUMAN, EXP_H, 2, review=review, gate=gate, outcome=outcome))
    first, second = _hex("h1"), _hex("h2")
    _runs_of(rig, {(EXP_H, 1): (first,), (EXP_H, 2): (second,)})
    report, copy = _repro(rig, EXP_H)
    for _ in range(3):
        rig.step()
    runs = rig.world.repo / "runs"
    assert not (runs / first).exists() and not (runs / second).exists() and not copy.exists()
    assert report.exists()
    for version in (1, 2):
        assert (rig.paths.version_dir(EXP_H, version) / "record.json").exists()
    rows = [
        json.loads(line)
        for listing in sorted(rig.paths.deleted_dir.glob("*.jsonl"))
        for line in listing.read_text().splitlines()
    ]
    digest = hashlib.sha256(b"tt").hexdigest()
    assert {"path": f"runs/{first}/trades.parquet", "size": 2, "sha256": digest} in rows
    assert len(rows) == 3
    assert _load(rig, HUMAN).checks["deleted_versions"] == [1, 2]


@pytest.mark.parametrize(
    "variant",
    ["ADVANCE", "proceed_row", "unknown_review", "reason", "pr_open", "unrecorded", "baseline"],
)
def test_cards_that_are_not_finished_non_candidates_are_left_alone(rig: Rig, variant: str) -> None:
    """次のカードは、経路 (1) では何も消えない: 候補のカード（審査が「進める」）、審査台帳に
    「進める」の行があるのに状態に結果が無いカード、審査の結果の値が読めないカード、未解除の理由が
    あるカード、報告の PR がまだ merge されていないカード、一巡の記録が main に無いカード（報告の PR
    も `done/` への移動の PR も作られなかった）、比較の基準の試み（決定 11・17、D70 §3.1）。"""
    fields: dict[str, Any] = {}
    review: str | None = None
    if variant == "ADVANCE":
        review = variant
    elif variant == "proceed_row":
        fields["executions"] = {"2": {"experiment_id": "e" * 64, "execution": 1}}
        _put(_review_ledger(rig), _review_row("PROCEED"))
    elif variant == "unknown_review":
        review = "SOMETHING_ELSE"
    elif variant == "reason":
        fields["reasons"] = [OpenReason("LEDGER_CHECK_FAILED", None, "", "2026-11-24T00:00:00Z")]
    elif variant == "pr_open":
        fields["pr"] = _open_pr(rig)
    elif variant == "baseline":
        fields["mouth"] = "baseline"
    card = _card(HUMAN, EXP_H, 2, review=review, gate=False, **fields)
    _save(rig, card, recorded=variant != "unrecorded")
    _runs_of(rig, {(EXP_H, 1): (_hex("h1"),), (EXP_H, 2): (_hex("h2"),)})
    report, copy = _repro(rig, EXP_H)
    for _ in range(3):
        rig.step()
    assert _listed(rig) == []
    assert copy.exists() and report.exists()
    assert not _load(rig, HUMAN).checks.get("deleted_places")


@pytest.mark.parametrize("moved", ["card", "outcome"])
def test_half_a_record_on_main_is_not_a_record(rig: Rig, moved: str) -> None:
    """一巡の記録は 2 つのファイル（カードと終わり方の記録）がそろって初めて「main に入った」と
    読む。そろった後の 1 歩から消える。"""
    _save(rig, _card(HUMAN, EXP_H, 1, review=None, gate=False), recorded=False)
    _runs_of(rig, {(EXP_H, 1): (_hex("h1"),)})
    name = f"{HUMAN}.yaml" if moved == "card" else f"{HUMAN}.outcome.yaml"
    rig.world.put_on_main({f"research/hypotheses/done/{name}": b"schema_version: 1\n"})
    rig.step()
    assert (rig.world.repo / "runs" / _hex("h1")).exists()
    rig.world.record_finished(HUMAN)
    rig.step()
    assert not (rig.world.repo / "runs" / _hex("h1")).exists()


@pytest.mark.parametrize("phase", ["C7", "C10", "C13"])
def test_ongoing_cards_keep_their_runs_even_with_a_record_on_main(rig: Rig, phase: str) -> None:
    """進行中のカード（審査中・保留で止まっているカードを含む）は消えない（D32 の決定 18）。"""
    reasons = [OpenReason("REVIEW_DEFERRED", None, "", "2026-11-24T00:00:00Z")]
    card = _card(
        HUMAN,
        EXP_H,
        1,
        phase=phase,
        review="DEFERRED" if phase == "C13" else None,
        reasons=reasons if phase == "C13" else [],
    )
    rig.workers.hold.update({"verifier", "analyst_change"})
    _save(rig, card)
    rig.world.record_finished(HUMAN)
    _runs_of(rig, {(EXP_H, 1): (_hex("h1"),)})
    for _ in range(2):
        rig.step()
    assert (rig.world.repo / "runs" / _hex("h1")).exists()
    assert "run:v1" not in _load(rig, HUMAN).checks.get("deleted_places", [])


@pytest.mark.parametrize("repro", ["MISMATCH", None])
def test_a_reproduction_that_did_not_match_is_kept(rig: Rig, repro: str | None) -> None:
    """再現の出力は、一致と記録された物だけを消す。不一致・記録なしの出力（やり直しの出力を含む）と
    照合の報告は残り、残した理由が記録される。同じカードの run の詳細は消える（D70 §3.1）。"""
    _save(rig, _card(HUMAN, EXP_H, 1, review=None, gate=False, repro=repro))
    _runs_of(rig, {(EXP_H, 1): (_hex("h1"),)})
    report, copy = _repro(rig, EXP_H)
    redo = _put(rig.paths.repro_out(EXP_H, 1) / "redo-1" / "runs" / "a" / "x.parquet")
    for _ in range(3):
        rig.step()
    assert not (rig.world.repo / "runs" / _hex("h1")).exists()
    assert copy.exists() and redo.exists() and report.exists()
    checks = _load(rig, HUMAN).checks
    (kept,) = checks["kept_places"]
    prefix = f"runs/reproductions/{EXP_H}/v1"
    assert (kept["place"], kept["reason"]) == ("repro:v1", "REPRO_NOT_MATCHED")
    assert kept["paths"] == sorted([f"{prefix}/runs", f"{prefix}/redo-1/runs"])
    assert checks["deleted_places"] == ["run:v1"]
    _, listing = _disk_low_with_candidates(rig)
    (entry,) = [item for item in listing["entries"] if item.get("place") == "repro:v1"]
    assert ("不一致" if repro else "記録なし") in entry["state"]


def test_a_failed_version_keeps_its_runs_and_is_recorded_as_kept(rig: Rig) -> None:
    """探索の記録が無い版（失敗した版）の run の詳細は、使った run を見つけられないので自動では
    消さず、「消した」ではなく「残した」と記録する。終わりまで実行できた版は消える
    （D70 §3.1、仮決定 17）。"""
    _save(rig, _card(HUMAN, EXP_H, 2, review=None, gate=False, repro=None))
    _runs_of(rig, {(EXP_H, 1): (_hex("h1"),), (EXP_H, 2): ()})
    failed = _put(rig.world.repo / "runs" / _hex("failed") / "trades.parquet")
    for _ in range(3):
        rig.step()
    assert not (rig.world.repo / "runs" / _hex("h1")).exists() and failed.exists()
    checks = _load(rig, HUMAN).checks
    (kept,) = checks["kept_places"]
    assert (kept["place"], kept["reason"]) == ("run:v2", "NO_SEARCH_RECORD")
    assert "run:v2" not in checks["deleted_places"]


def test_the_floor_deletion_is_not_widened(rig: Rig) -> None:
    """下限の手前の削除（経路 (2)）の対象は変えない: 関門を通らずに終わったカードを、空きのために
    まとめて消さない（1 歩に 1 つの保存先ずつの経路 (1) だけが消す。D70 §2.2 の 1）。"""
    card = _card(HUMAN, EXP_H, 3, review=None, gate=False)
    _save(rig, card)
    _runs_of(rig, {(EXP_H, number): (_hex(f"h{number}"),) for number in (1, 2, 3)})
    _disk_low_with_candidates(rig)
    runs = rig.world.repo / "runs"
    assert [(runs / _hex(f"h{number}")).exists() for number in (1, 2, 3)] == [False, True, True]


# --- 1d: 少しずつ読んだ SHA-256 ----------------------------------------------------------------


def test_the_chunked_digest_equals_the_whole_file_digest(tmp_path: Path) -> None:
    data = bytes(range(256)) * 41 + b"tail"
    path = tmp_path / "f.bin"
    path.write_bytes(data)
    for chunk in (1, 7, 1024, 1 << 20):
        assert file_digest(path, chunk) == (len(data), hashlib.sha256(data).hexdigest())


# --- 1h: 途中で切れた後の続き -------------------------------------------------------------------


@pytest.mark.parametrize("stage", ["after_listing", "partial", "after_removal"])
def test_an_interrupted_place_resumes_and_then_does_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """一覧を書いた後・消す前、保存先の一部を消した後、消した後・記録の前、のどこで止めても、次の
    1 歩で残りだけが消え、記録がそろう。その次の 1 歩は何も消さない（D32 §3.11 の (b)、
    仮置き 23）。"""
    import shutil

    card = _card(HUMAN, EXP_H, 1, repro=None)
    _save(rig, card)
    first, second = _hex("a"), _hex("b")
    _runs_of(rig, {(EXP_H, 1): (first, second)})
    original = shutil.rmtree
    with _kill(monkeypatch) as kill:
        calls = {"n": 0}

        def interrupted(target: Any, *args: Any, **kwargs: Any) -> None:
            calls["n"] += 1
            if stage == "after_listing":
                kill()
            original(target, *args, **kwargs)
            if stage == "partial":
                kill()

        if stage == "after_removal":

            def record(*args: Any, **kwargs: Any) -> None:
                kill()

            monkeypatch.setattr(runner_module, "mark_deleted", record)
        else:
            monkeypatch.setattr(shutil, "rmtree", interrupted)
        with pytest.raises(_Crash):
            rig.step()
    assert not _load(rig, HUMAN).checks.get("deleted_places")
    rig.step()
    runs = rig.world.repo / "runs"
    assert not (runs / first).exists() and not (runs / second).exists()
    assert _load(rig, HUMAN).checks["deleted_places"] == ["run:v1", "repro:v1"]
    assert _load(rig, HUMAN).checks["deleted_versions"] == [1]
    rows = _listed(rig)
    assert {row.split("/")[1] for row in rows} == {first, second}
    rig.step()
    assert _listed(rig) == rows


# --- 1i: 版どうしの共有・照合の報告・いまの実装の記録 ---------------------------------------------


def _low_disk(rig: Rig, base: int = 10 * GB) -> None:
    rig.system.disk = base


def test_path2_keeps_runs_shared_with_a_kept_version_and_the_report(rig: Rig) -> None:
    """下限の手前の削除（経路 (2)）は、版 1 と残す版 2 が共有する run の詳細を残す。照合の報告は
    残り、再現の出力の `runs/` だけが消える（仮置き 21・22）。"""
    shared, own = _hex("shared"), _hex("own1")
    card = _card(HUMAN, EXP_H, 2, phase="C10", reservations=["review"])
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (shared, own), (EXP_H, 2): (shared, _hex("own2"))})
    report, copy = _repro(rig, EXP_H)
    _low_disk(rig)
    rig.step()
    runs = rig.world.repo / "runs"
    assert not (runs / own).exists() and not copy.exists()
    assert (runs / shared).exists() and (runs / _hex("own2")).exists() and report.exists()
    assert rig.world.issue_for("DISK_LOW")
    assert _load(rig, HUMAN).checks["deleted_versions"] == [1]


def test_versions_recorded_by_the_previous_implementation_are_skipped(rig: Rig) -> None:
    """いまの実装が書いた `deleted_versions` の版は、2 種類とも片づけ済みとして飛ばす
    （仮置き 20）。"""
    card = _card(HUMAN, EXP_H, 2, checks={"gate_passed": True, "deleted_versions": [1]})
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("left1"),), (EXP_H, 2): (_hex("v2"),)})
    report, copy = _repro(rig, EXP_H)
    for _ in range(3):
        rig.step()
    runs = rig.world.repo / "runs"
    assert (runs / _hex("left1")).exists() and copy.exists() and report.exists()
    assert not (runs / _hex("v2")).exists()
    assert _load(rig, HUMAN).checks["deleted_places"] == ["run:v2", "repro:v2"]


# --- 3・1j・1l: 再現の一致の直後（経路 (3)）と、経路どうしの重なり -------------------------------


def _repro_proc(rig: Rig, code: int) -> dict[str, Any]:
    state_dir = rig.paths.proc_dir(HUMAN, "reproduce", 1)
    _put(state_dir / "exit_code.txt", f"{code}\n")
    return {
        "attempt": 1,
        "started_at": "2026-11-24T00:00:00Z",
        "slots": 1,
        "pid": 4242,
        "state_dir": str(state_dir),
    }


@pytest.mark.parametrize("code", [0, 1])
def test_a_matching_reproduction_loses_only_its_runs_folder(rig: Rig, code: int) -> None:
    """再現の結果が一致と記録された 1 歩で、再現の出力の `runs/` だけが消え、照合の報告は残る。
    不一致なら何も消えない（決定 3、仮置き 5・22）。"""
    card = _card(
        HUMAN,
        EXP_H,
        1,
        phase="C13",
        review=None,
        gate=False,
        repro=None,
        procs={"reproduce": _repro_proc(rig, code)},
        reasons=[OpenReason("RUN_FAILED", None, "", "2026-11-24T00:00:00Z")],
    )
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),)})
    report, copy = _repro(rig, EXP_H)
    rig.step()
    assert report.exists() and (rig.world.repo / "runs" / _hex("v1")).exists()
    assert copy.exists() is (code != 0)
    places = _load(rig, HUMAN).checks.get("deleted_places", [])
    assert places == (["repro:v1"] if code == 0 else [])


def test_each_path_skips_places_another_path_already_cleared(rig: Rig) -> None:
    """経路 (3) が消した `repro:v1` には経路 (2)・(1) が触れない。経路 (2) が途中まで消したカードが
    候補でない終わりになると、経路 (1) が残りだけを消す（D32 §3.11 の (c)）。"""
    card = _card(HUMAN, EXP_H, 2, phase="C9", review=None, gate=False, repro="MATCH")
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),), (EXP_H, 2): (_hex("v2"),)})
    report, copy = _repro(rig, EXP_H)
    rig.workers.hold.add("verifier")
    rig.step()
    assert not copy.exists() and report.exists()
    assert _load(rig, HUMAN).checks["deleted_places"] == ["repro:v1"]
    copies = [row for row in _listed(rig) if "reproductions" in row]
    _update(
        rig,
        HUMAN,
        phase="C10",
        review="NOT_ADVANCE",
        reservations=["review"],
        checks={"gate_passed": True, "deleted_places": ["repro:v1"]},
    )
    _low_disk(rig)
    rig.step()
    runs = rig.world.repo / "runs"
    assert not (runs / _hex("v1")).exists() and (runs / _hex("v2")).exists()
    assert _load(rig, HUMAN).checks["deleted_places"] == ["repro:v1", "run:v1"]
    store = StateStore(rig.paths.state_dir)
    whole = store.load_global()
    assert whole is not None
    whole.reasons = []
    store.save_global(whole)
    _update(rig, HUMAN, phase="C14", reservations=[])
    rig.system.disk = 100 * GB
    rig.step()
    assert not (runs / _hex("v2")).exists() and report.exists()
    assert [row for row in _listed(rig) if "reproductions" in row] == copies
    assert _load(rig, HUMAN).checks["deleted_versions"] == [1, 2]


@pytest.mark.parametrize(
    ("review", "gate", "phase"),
    [
        ("ADVANCE", True, "C10"),
        (None, True, "C10"),
        ("DEFERRED", True, "C10"),
        (None, False, "C10"),
    ],
)
def test_candidates_and_cards_without_a_result_survive_the_floor(
    rig: Rig, review: str | None, gate: bool, phase: str
) -> None:
    """審査が「進める」のカード、関門を通ったが審査の結果がまだ無いカード・保留のカード、関門を通って
    いないカードは、下限の手前の削除（経路 (2)）でも何も消えない。経路 (3) が先に消した再現の写しの
    ほかは、照合の報告と版 1 の run の詳細も残る（決定 17・18・19、仮置き 2・3）。結果が
    「進めない」になった後は経路 (2) が当たる（決定 18）。"""
    checks: dict[str, Any] = {"gate_passed": True} if gate else {}
    checks["deleted_places"] = ["repro:v1"]
    card = _card(
        HUMAN,
        EXP_H,
        2,
        phase=phase,
        review=review,
        gate=gate,
        reservations=["review"],
        checks=checks,
    )
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),), (EXP_H, 2): (_hex("v2"),)})
    report = _put(rig.paths.repro_out(EXP_H, 1) / "reproduction.json", "{}")
    _low_disk(rig)
    rig.step()
    runs = rig.world.repo / "runs"
    assert (runs / _hex("v1")).exists() and (runs / _hex("v2")).exists() and report.exists()
    assert _listed(rig) == []
    assert rig.world.issue_for("DISK_LOW")
    if gate and review is None:
        # 審査の結果が「進めない」になった後（止まりを外した 1 歩）は経路 (2) が当たる。
        _update(rig, HUMAN, review="NOT_ADVANCE")
        store = StateStore(rig.paths.state_dir)
        whole = store.load_global()
        assert whole is not None
        whole.reasons = []
        store.save_global(whole)
        rig.step()
        assert not (runs / _hex("v1")).exists() and (runs / _hex("v2")).exists()


# --- 1m: 実験をまたぐ共有の回収（D32 §3.14 の実装で閉じる 1） -----------------------------------


def _shared_world(rig: Rig, other: CardState, *, recorded: bool = True) -> tuple[Path, Path, Path]:
    first = _card(HUMAN, EXP_H, 1, repro=None)
    _save(rig, first, other, recorded=recorded)
    rig.world.record_finished(HUMAN)
    shared = _hex("shared")
    _runs_of(
        rig,
        {(EXP_H, 1): (shared, _hex("own-h")), (other.experiment, 1): (shared, _hex("own-a"))},
    )
    runs = rig.world.repo / "runs"
    return runs / shared, runs / _hex("own-h"), runs / _hex("own-a")


def test_runs_shared_across_experiments_are_collected_with_the_last_card(rig: Rig) -> None:
    """2 つの実験が同じ run の識別子を使う: 片方のカードだけが片づいても残り、もう片方も候補でない
    終わりになると、その片づけの歩で回収され、消す前の一覧に載る（D32 §3.14 の (b)(1)(4)）。"""
    # 相手は審査が保留で止まったカード（審査の結果がまだ出ていない。重い処理は実行されていない）。
    waiting = [OpenReason("REVIEW_DEFERRED", None, "", "2026-11-24T00:00:00Z")]
    other = _card(AI, EXP_A, 1, phase="C13", review="DEFERRED", repro=None, reasons=waiting)
    shared, own_h, own_a = _shared_world(rig, other)
    for _ in range(2):
        rig.step()
    assert not own_h.exists() and shared.exists() and own_a.exists()
    assert _load(rig, HUMAN).checks["deleted_places"] == ["run:v1", "repro:v1"]
    _update(rig, AI, phase="C14", review="NOT_ADVANCE", reasons=[])
    rig.step()
    assert not shared.exists() and not own_a.exists()
    assert any(row.startswith(f"runs/{shared.name}/") for row in _listed(rig))
    rows = _listed(rig)
    rig.step()
    assert _listed(rig) == rows


@pytest.mark.parametrize("variant", ["ADVANCE", "pending", "unrecorded", "hand_run"])
def test_runs_shared_with_a_kept_version_are_never_collected(rig: Rig, variant: str) -> None:
    """共有の相手が残す版（審査が「進める」・審査の結果がまだ出ていない・一巡の記録が main に無い・
    Voyager Research Engine のカードでない手で実行した実験）なら、もう片方が片づけ終えても
    回収されない（D32 §3.14 の (b)(2)、決定 10・17・18）。"""
    if variant == "ADVANCE":
        other = _card(AI, EXP_A, 1, phase="C11", review="ADVANCE")
    elif variant == "pending":
        other = _card(AI, EXP_A, 1, phase="C13", review="DEFERRED")
    elif variant == "unrecorded":
        other = _card(AI, EXP_A, 1, review=None, gate=False)
    else:
        other = _card(AI, EXP_A, 1, phase="C7", review=None, gate=False)
    if variant == "hand_run":
        other.experiment = "c_hand_run_before_the_runner"
    shared, own_h, _ = _shared_world(rig, other, recorded=variant != "unrecorded")
    if variant == "hand_run":
        store = StateStore(rig.paths.state_dir)
        whole = store.load_global()
        assert whole is not None
        whole.cards = [HUMAN]
        store.save_global(whole)
    rig.workers.hold.update({"verifier", "analyst_change"})
    for _ in range(4):
        rig.step()
    assert not own_h.exists() and shared.exists()


def test_an_interrupted_collection_resumes_and_then_does_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """共有の回収の途中で止まっても、次の 1 歩で残りだけが回収され、その次は何もしない
    （D32 §3.14 の (b)(3)、§9 の 1m の (iv)）。"""
    import shutil

    other = _card(
        AI,
        EXP_A,
        1,
        repro=None,
        checks={"gate_passed": True, "deleted_places": ["run:v1", "repro:v1"]},
    )
    shared, own_h, _ = _shared_world(rig, other)
    original = shutil.rmtree
    with _kill(monkeypatch) as kill:

        def partial(target: Any, *args: Any, **kwargs: Any) -> None:
            original(target, *args, **kwargs)
            kill()

        monkeypatch.setattr(shutil, "rmtree", partial)
        with pytest.raises(_Crash):
            rig.step()
    assert shared.exists() != own_h.exists()
    rig.step()
    assert not shared.exists() and not own_h.exists()
    rows = _listed(rig)
    rig.step()
    assert _listed(rig) == rows


# --- 1n・1o・5: 守りで残した保存先・再現の基点のほかのもの・候補の一覧 ---------------------------


def _disk_low_with_candidates(rig: Rig, *cards: CardState) -> tuple[str, dict[str, Any]]:
    """関門の前のカード（C10 の審査の予約）を先頭の待ちに置き、空きを下限より下げて `DISK_LOW` の
    問いを作る。issue の本文と、候補の一覧のファイルを返す。"""
    waiting = _card(
        "h-20261125-waiting",
        "c_waiting",
        1,
        phase="C10",
        review=None,
        gate=False,
        repro=None,
        reservations=["review"],
    )
    store = StateStore(rig.paths.state_dir)
    store.save_card(waiting)
    whole = store.load_global()
    assert whole is not None
    whole.cards = [*whole.cards, waiting.card_id]
    store.save_global(whole)
    _low_disk(rig)
    rig.step()
    issue = rig.world.issue_for("DISK_LOW")
    (found,) = sorted((rig.paths.runner_dir / "disk").glob("*.json"))
    return issue.body, json.loads(found.read_text(encoding="utf-8"))


def test_kept_places_are_listed_with_their_reason_and_never_retried(rig: Rig) -> None:
    """守りで残した保存先（リンクがある）と run の識別子が読めない保存先は、`kept_places` に理由と
    場所つきで残り、やり直さず、ディスク不足の問いの候補の一覧に「守りで残した」と載る
    （仮置き 20、D32 §3.14 の実装で閉じる 2。再判定は入れない）。"""
    card = _card(HUMAN, EXP_H, 2, repro=None)
    _save(rig, card)
    linked, unread = _hex("linked"), _hex("unread")
    _runs_of(
        rig,
        {(EXP_H, 1): (linked,), (EXP_H, 2): (unread,)},
        unreadable={rig.paths.version_dir(EXP_H, 2)},
    )
    runs = rig.world.repo / "runs"
    (runs / linked / "link.csv").symlink_to(runs / linked / "trades.parquet")
    for _ in range(3):
        rig.step()
    kept = {item["place"]: item for item in _load(rig, HUMAN).checks["kept_places"]}
    assert kept["run:v1"]["reason"] == "LINK_OR_SPECIAL_FILE"
    assert kept["run:v1"]["paths"] == [f"runs/{linked}"]
    assert kept["run:v2"]["reason"] == "RUN_IDS_UNREADABLE"
    assert kept["run:v2"]["paths"] == [f"runs/experiments/{EXP_H}/v2"]
    assert (runs / linked / "link.csv").is_symlink() and (runs / unread).exists()
    assert _listed(rig) == []
    assert _load(rig, HUMAN).checks["deleted_versions"] == [1, 2]
    _runs_of(rig, {(EXP_H, 1): (linked,), (EXP_H, 2): (unread,)})
    rig.step()
    assert (runs / unread).exists()
    body, listing = _disk_low_with_candidates(rig)
    assert "守りで残した" in body
    states = {
        entry.get("place"): entry for entry in listing["entries"] if entry.get("card") == HUMAN
    }
    assert "LINK_OR_SPECIAL_FILE" in states["run:v1"]["state"]
    assert states["run:v1"]["paths"] == [f"runs/{linked}"]
    assert "RUN_IDS_UNREADABLE" in states["run:v2"]["state"]


def test_other_things_in_a_reproduction_base_are_kept_and_listed(rig: Rig) -> None:
    """再現の保存先の基点に照合の報告と `runs/` のほかのものがあれば、消さずに残し、候補の一覧に
    載せる（D32 §3.14 の実装で閉じる 3）。"""
    card = _card(HUMAN, EXP_H, 1)
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),)})
    report, copy = _repro(rig, EXP_H)
    base = rig.paths.repro_out(EXP_H, 1)
    note = _put(base / "notes.txt", "n")
    extra = _put(base / "extra" / "more.bin", "m")
    for _ in range(3):
        rig.step()
    assert not copy.exists() and report.exists() and note.exists() and extra.exists()
    body, listing = _disk_low_with_candidates(rig)
    (entry,) = [item for item in listing["entries"] if "基点のほかのもの" in item["name"]]
    assert entry["category"] == "i"
    assert entry["paths"] == [
        f"runs/reproductions/{EXP_H}/v1/extra",
        f"runs/reproductions/{EXP_H}/v1/notes.txt",
    ]
    assert "基点のほかのもの" in body or entry["bytes"] == 0


def test_the_copies_of_retried_reproductions_are_listed_as_one_place(rig: Rig) -> None:
    """不一致で残した写しは、やり直しの出力 `redo-<n>/runs/` も再現の写しとして数える。中の照合の
    報告は「ほかのもの」に数えず、それ以外の物は数える（D56 §6.2）。"""
    card = _card(HUMAN, EXP_H, 1, phase="C10", review=None, repro="MISMATCH")
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),)})
    _repro(rig, EXP_H)
    base = rig.paths.repro_out(EXP_H, 1)
    _put(base / "redo-1" / "runs" / "a" / "x.bin", "x" * 10)
    _put(base / "redo-1" / "reproduction.json", "{}")
    _put(base / "redo-2" / "notes.txt", "n")
    _, listing = _disk_low_with_candidates(rig)
    prefix = f"runs/reproductions/{EXP_H}/v1"
    (entry,) = [item for item in listing["entries"] if item.get("place") == "repro:v1"]
    assert entry["paths"] == [
        f"{prefix}/runs",
        f"{prefix}/redo-1/runs",
    ]
    assert entry["count"] == 2 and entry["bytes"] >= 10
    (others,) = [item for item in listing["entries"] if "基点のほかのもの" in item["name"]]
    assert others["paths"] == [f"{prefix}/redo-2/notes.txt"]


_FORBIDDEN = (
    "MEETS",
    "BELOW",
    "INSUFFICIENT",
    "verdict",
    "sharpe",
    "profit",
    "pnl",
    "損益",
    "勝率",
    "drawdown",
)


def test_the_disk_low_question_lists_candidates_without_scores(rig: Rig) -> None:
    """`DISK_LOW` の問いに、区分ごとの件数・合計と、大きい順の上位 10 件の名前と大きさが載り、成績の
    語と判定の値は載らない。全件は `runs/runner/disk/<時刻>.json`（決定 5・13、仮置き 9・10）。"""
    card = _card(HUMAN, EXP_H, 1, phase="C10", review=None, reservations=["review"])
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),), ("c_hand_run", 1): (_hex("hand"),)})
    for index in range(12):
        _put(rig.world.repo / "runs" / _hex(f"orphan-{index}") / "t.parquet", "o" * (index + 1))
    _put(rig.world.repo / "runs" / "viewer" / "index.html", "v")
    body, listing = _disk_low_with_candidates(rig)
    lines = body.splitlines()
    assert any(line.startswith("- (i) Voyager Research Engine のカードの出力: ") for line in lines)
    assert any(
        line.startswith("- (ii) Voyager Research Engine の外の run の詳細: 13 件") for line in lines
    )
    assert any(line.startswith("- (iii) その他の runs/ 直下") for line in lines)
    top = lines.index("大きい順の上位 10 件:")
    assert [line.split(".")[0] for line in lines[top + 1 : top + 11]] == [
        str(number) for number in range(1, 11)
    ]
    assert lines[top + 11].startswith("1. 止めたまま")  # 11 件目からは載せない（選択肢が続く）
    assert len(listing["entries"]) > 10
    for word in _FORBIDDEN:
        assert word not in body
        assert word not in json.dumps(listing, ensure_ascii=False)
    categories = {entry["name"]: entry["category"] for entry in listing["entries"]}
    assert categories[f"runs/{_hex('hand')}"] == "ii"
    assert categories["runs/viewer"] == "iii"
    assert listing["summary"]["ii"]["count"] == 13


# --- 4・4b: 起動の前の検査と、止まりの解除の式 ------------------------------------------------


def _review_waiting(card_id: str, experiment: str) -> CardState:
    return _card(
        card_id,
        experiment,
        1,
        phase="C10",
        review=None,
        gate=True,
        repro=None,
        reservations=["review"],
    )


def test_two_launches_in_one_step_count_the_first_estimate(rig: Rig) -> None:
    """同じ 1 歩で 2 つ起動するとき、2 つ目は 1 つ目の見込みを足して確かめ、足りなければ止めずに
    待つ（決定 4、仮置き 7・8）。"""
    first, second = _review_waiting(HUMAN, EXP_H), _review_waiting(AI, EXP_A)
    _save(rig, first, second)
    rig.system.disk = 25 * GB + 4 * GB + 4 * GB - 1
    rig.step()
    assert len([key for key in rig.procs.spawned if key.startswith("review:")]) == 1
    assert rig.state()["reasons"] == []
    proc = _load(rig, HUMAN).procs["review"]
    assert proc["disk_estimate"] == 4 * GB and proc["disk_free_at_launch"] == rig.system.disk


def test_a_running_process_without_estimates_counts_in_full_and_makes_launches_wait(
    rig: Rig,
) -> None:
    """この PR の前に起動した（印に見込みが無い）重い処理は見込みの全量で数える。足りなければ、
    実行中の処理があるので待ち、削除も止まりの issue も作らない（仮置き 7・8、後方互換）。"""
    pid = 7001
    rig.procs.alive_pids.add(pid)
    state_dir = rig.paths.proc_dir(AI, "reproduce", 1)
    state_dir.mkdir(parents=True)
    running = _card(
        AI,
        EXP_A,
        1,
        phase="C13",
        review=None,
        gate=False,
        repro=None,
        trial_counts={"1": 2},
        procs={
            "reproduce": {
                "attempt": 1,
                "started_at": "2026-11-24T00:00:00Z",
                "slots": 1,
                "state_dir": str(state_dir),
                "pid": pid,
            }
        },
        reasons=[OpenReason("RUN_FAILED", None, "", "2026-11-24T00:00:00Z")],
    )
    waiting = _review_waiting(HUMAN, EXP_H)
    _save(rig, running, waiting)
    rig.system.disk = 25 * GB + 4 * GB + 8 * GB - 1
    rig.step()
    assert not [key for key in rig.procs.spawned if key.startswith("review:")]
    assert rig.state()["reasons"] == [] and _listed(rig) == []
    rig.system.disk += 1
    rig.step()
    assert [key for key in rig.procs.spawned if key.startswith("review:")]


def test_the_disk_low_stop_is_released_only_by_the_launch_formula(rig: Rig) -> None:
    """空きが 25 GB 以上でも「25 GB ＋ 先頭の待ちの見込み」に足りなければ、何歩進めても外れず、
    新しい issue も増えない。答え「2. 続ける」も同じ式で確かめる。式を満たした 1 歩で外れ、同じ
    1 歩で起動する（仮置き 19）。"""
    _save(rig, _review_waiting(HUMAN, EXP_H))
    rig.system.disk = 10 * GB
    rig.step()
    issue = rig.world.issue_for("DISK_LOW")
    rig.system.disk = 25 * GB + 4 * GB - 1
    for _ in range(3):
        rig.step()
    rig.world.answer(issue.number, "2")
    rig.step()
    assert [item["reason"] for item in rig.state()["reasons"]] == ["DISK_LOW"]
    stops = [item for item in rig.world.issues.values() if " DISK_LOW " in item.title]
    assert len(stops) == 1 and not issue.closed
    assert not [key for key in rig.procs.spawned if key.startswith("review:")]
    rig.system.disk += 1
    rig.step()
    assert rig.state()["reasons"] == [] and issue.closed
    assert [key for key in rig.procs.spawned if key.startswith("review:")]


def test_path2_stops_as_soon_as_the_launch_formula_is_met(rig: Rig) -> None:
    """下限の手前の削除は「25 GB ＋ 起動するものの見込み」に足りたところで止まる（決定 4）。"""
    card = _card(HUMAN, EXP_H, 3, phase="C10", reservations=["review"])
    _save(rig, card)
    _runs_of(
        rig,
        {(EXP_H, 1): (_hex("v1"),), (EXP_H, 2): (_hex("v2"),), (EXP_H, 3): (_hex("v3"),)},
    )
    runs = rig.world.repo / "runs"
    start = _run_details(runs)
    # 人工のファイル 2 バイト（run の詳細 1 つ）= 2 GB。最後の版は結末の行が無いので残る。
    rig.system = _GrowingDisk(runs=runs, base=25 * GB + 4 * GB - 2 * GB, start=start)
    rig.step()
    assert not (runs / _hex("v1")).exists() and (runs / _hex("v2")).exists()
    assert rig.state()["reasons"] == []
    assert [key for key in rig.procs.spawned if key.startswith("review:")]


# --- 後方互換と、報告の書き直し -------------------------------------------------------------------


def test_an_old_card_file_without_the_new_records_still_loads(rig: Rig) -> None:
    """D32 の前の形のカードの状態のファイル（`deleted_places`・`kept_places` が無い）を読める。"""
    card = _card(HUMAN, EXP_H, 1)
    _save(rig, card)
    path = rig.paths.state_dir / "cards" / f"{HUMAN}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "deleted_places" not in data["checks"] and "kept_places" not in data["checks"]
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),)})
    rig.step()
    assert "run:v1" in _load(rig, HUMAN).checks["deleted_places"]
    assert not (rig.world.repo / "runs" / _hex("v1")).exists()


def test_rewriting_the_report_keeps_the_deletion_records(rig: Rig) -> None:
    """関門の不合格の答え「報告をもう一度書き直させる」は段 8 の結果を空にするが、片づけ済みの保存先
    の記録は残す（ディスクの事実。仮置き 20）。"""
    records = {"deleted_places": ["repro:v1"], "kept_places": [], "deleted_versions": []}
    card = _card(
        HUMAN,
        EXP_H,
        1,
        phase="C13",
        review=None,
        gate=False,
        checks={"gate": [[1, False]], **records},
        reasons=[OpenReason("GATE_FAILED", None, "", "2026-11-24T00:00:00Z")],
        return_phase="C9",
    )
    _save(rig, card)
    issue = rig.github.create_issue(title="t", body="b", label="l")
    _update(rig, HUMAN, reasons=[OpenReason("GATE_FAILED", issue, "", "2026-11-24T00:00:00Z")])
    rig.world.answer(issue, "2")
    rig.workers.hold.add("analyst_report")
    rig.step()
    assert _load(rig, HUMAN).checks == records


def test_the_adapter_tells_unreadable_records_from_missing_ones(tmp_path: Path) -> None:
    """探索の記録が無ければ空、あるのに読めなければ `RunIdsUnreadable`（旧: 読めない表を飛ばして
    空を返し、「無い」と区別できなかった。仮置き 20）。"""
    from tools.ops.research_runner.adapters import LocalEvaluation

    evaluation = LocalEvaluation(snapshots=tmp_path)
    assert evaluation.run_ids(tmp_path / "v1") == ()
    _put(tmp_path / "v1" / "search" / "s1" / "trial_units.parquet", "not a parquet file")
    with pytest.raises(RunIdsUnreadable):
        evaluation.run_ids(tmp_path / "v1")


def test_run_details_wait_while_a_heavy_process_is_running(rig: Rig) -> None:
    """実行中の審査・探索は既にある run の詳細を（別の実験のものでも）使いうるが、探索の記録は
    探索の終わりに書かれるので、実行中の間は共有を確かめられない。経路 (1) は run の詳細を消さずに
    待ち（再現の写しは消す）、処理が終わった後の 1 歩で続ける（Codex 1 巡目の指摘。仮置き P15）。"""
    pid = 7101
    rig.procs.alive_pids.add(pid)
    state_dir = rig.paths.proc_dir(AI, "review", 1)
    state_dir.mkdir(parents=True)
    review = {
        "attempt": 1,
        "started_at": "2026-11-24T00:00:00Z",
        "slots": 1,
        "state_dir": str(state_dir),
        "pid": pid,
    }
    running = _card(AI, EXP_A, 1, phase="C10", review=None, repro=None, procs={"review": review})
    finished = _card(HUMAN, EXP_H, 1)
    _save(rig, finished, running)
    shared = _hex("maybe-reused")
    _runs_of(rig, {(EXP_H, 1): (shared,)})
    report, copy = _repro(rig, EXP_H)
    for _ in range(3):
        rig.step()
    assert (rig.world.repo / "runs" / shared).exists()
    assert not copy.exists() and report.exists()
    assert "run:v1" not in _load(rig, HUMAN).checks["deleted_places"]
    rig.procs.alive_pids.discard(pid)
    _update(rig, AI, procs={}, reservations=[])
    rig.step()
    assert not (rig.world.repo / "runs" / shared).exists()
    assert "run:v1" in _load(rig, HUMAN).checks["deleted_places"]


# --- 設計適合レビューの後の追加: 1l の通し、読めない記録、状態の一覧から外れたカード ------------


def test_a_card_that_becomes_a_candidate_after_the_match_keeps_everything_else(rig: Rig) -> None:
    """1l の通し: 再現が一致 → 写しの `runs/` だけが消える → その後に審査が「進める」になる。候補に
    なった後は、下限の手前（経路 (2)）でも何歩進めても、版のディレクトリ・全版の run の詳細・
    照合の報告は残り、ほかには何も消えない（決定 3・17・19、仮置き 3）。"""
    card = _card(HUMAN, EXP_H, 2, phase="C9", review=None, gate=False, repro="MATCH")
    _save(rig, card)
    _runs_of(rig, {(EXP_H, 1): (_hex("v1"),), (EXP_H, 2): (_hex("v2"),)})
    report, copy = _repro(rig, EXP_H)
    rig.workers.hold.add("verifier")
    rig.step()
    assert not copy.exists() and report.exists()
    copies = _listed(rig)
    assert copies and all("/reproductions/" in row for row in copies)
    _update(
        rig,
        HUMAN,
        phase="C14",
        review="ADVANCE",
        checks={"gate_passed": True, "deleted_places": ["repro:v1"]},
        outcome="FINAL_VALIDATED",
    )
    _disk_low_with_candidates(rig)
    for _ in range(3):
        rig.step()
    runs = rig.world.repo / "runs"
    assert (runs / _hex("v1")).exists() and (runs / _hex("v2")).exists() and report.exists()
    for version in (1, 2):
        assert (rig.paths.version_dir(EXP_H, version) / "record.json").exists()
    assert _listed(rig) == copies
    assert _load(rig, HUMAN).checks["deleted_places"] == ["repro:v1"]


def test_a_search_record_cut_in_the_middle_is_unreadable_not_empty(tmp_path: Path) -> None:
    """探索が書いている途中で切れた（中身の半分だけの）`trial_units.parquet` は「無い」でなく
    `RunIdsUnreadable` になる（読む側は消さずに待つ側に倒れる）。"""
    import polars as pl

    from tools.ops.research_runner.adapters import LocalEvaluation

    table = tmp_path / "v1" / "search" / "s1" / "trial_units.parquet"
    table.parent.mkdir(parents=True)
    pl.DataFrame({"run_id": [_hex(str(index)) for index in range(50)]}).write_parquet(table)
    data = table.read_bytes()
    table.write_bytes(data[: len(data) // 2])
    with pytest.raises(RunIdsUnreadable):
        LocalEvaluation(snapshots=tmp_path).run_ids(tmp_path / "v1")


def test_an_unreadable_record_of_a_kept_version_makes_run_details_wait(rig: Rig) -> None:
    """残す版（ここでは審査が保留で止まったカード）の探索の記録が読めない間は、共有を確かめられない
    ので、終わったカードの run の詳細を消さずに待つ（記録しない）。再現の写しは消す。読めるように
    なった後の 1 歩で続ける（仮置き P5）。"""
    waiting = [OpenReason("REVIEW_DEFERRED", None, "", "2026-11-24T00:00:00Z")]
    kept = _card(AI, EXP_A, 1, phase="C13", review="DEFERRED", repro=None, reasons=waiting)
    finished = _card(HUMAN, EXP_H, 1)
    _save(rig, finished, kept)
    ids = {(EXP_H, 1): (_hex("h"),), (EXP_A, 1): (_hex("a"),)}
    _runs_of(rig, ids, unreadable={rig.paths.version_dir(EXP_A, 1)})
    report, copy = _repro(rig, EXP_H)
    for _ in range(3):
        rig.step()
    runs = rig.world.repo / "runs"
    assert (runs / _hex("h")).exists() and not copy.exists() and report.exists()
    assert _load(rig, HUMAN).checks["deleted_places"] == ["repro:v1"]
    assert not _load(rig, HUMAN).checks.get("kept_places")
    _runs_of(rig, ids)
    rig.step()
    assert not (runs / _hex("h")).exists() and (runs / _hex("a")).exists()


def test_a_card_missing_from_the_state_list_keeps_its_runs_and_shared_ones(rig: Rig) -> None:
    """状態の一覧（`state.cards`）に無いカード（Voyager Research Engine は一覧から外さないが
    、手で直された場合）は、
    終わっていても Voyager Research Engine のカードとして扱わない:
    その版は残す版として共有の run の詳細を守り、
    その版自身の run の詳細も消さない（残す側）。"""
    other = _card(AI, EXP_A, 1, repro=None)
    shared, own_h, own_a = _shared_world(rig, other)
    store = StateStore(rig.paths.state_dir)
    whole = store.load_global()
    assert whole is not None
    whole.cards = [HUMAN]
    store.save_global(whole)
    for _ in range(4):
        rig.step()
    assert not own_h.exists() and shared.exists() and own_a.exists()
    assert not _load(rig, AI).checks.get("deleted_places")
