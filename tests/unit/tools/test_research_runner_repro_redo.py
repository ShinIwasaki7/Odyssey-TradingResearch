"""環境違いで止まった再現の答え 3「元のプログラムで再現をやり直す」（D56 の 2 本目の実装）を、
人工の世界で確かめる。本物の run・GitHub・AWS は使わない。値はすべて人工の物。

- 答え 3 を書き足す止まりと、足さない止まり（D56 §5.5・§6.4）。書き足しより前の「3」は読まない。
- 答え 3 の後の値（§5.3）と、2 回続けてのやり直し（§5.6・§6.2）。
- 当てる前の検査（§6.1）: 欠けた物があれば当てずに理由を書く。
- 書く順番ごとの穴: 書けない・途中で落ちる・同じ答えを 2 回当てる・「終える」と重なる、の表。
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import (
    CARD_ID,
    EXPERIMENT,
    FakeGitHub,
    Rig,
    _Crash,
    _kill,
    make_rig,
    origin_outcome,
)
from tests.unit.tools.test_research_runner_cloud_flow import (
    EXPERIMENT_CONFIG,
    AwsWorld,
    _aws_card,
    _done,
    _launched_jobs,
)
from tests.unit.tools.test_research_runner_intake_placement import _place_local_data
from tests.unit.tools.test_research_runner_repro_origin import (
    BASE,
    ENV,
    RESULT,
    _aws,
    _end,
    _option,
    _origin,
    _reasons,
    _report,
    _set_card,
    _spawns,
    _stop,
    _wanted,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.ports import Comment
from tools.ops.research_runner.reasons import REPRO_ENV, REPRO_REDO, Action
from tools.ops.research_runner.repro import MANIFEST_FILE, OUTCOME_FILE
from tools.ops.research_runner.runner import REPRO_SKIP_KEY, Runner
from tools.ops.research_runner.state import StateStore

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

SNAPSHOTS = ("1" * 64, "2" * 64)  # `EXPERIMENT_CONFIG` の人工の識別子
SWAP = "3" * 64
RUN = "a" * 64
V1 = f"runs/experiments/{EXPERIMENT}/v1"
LABEL = "3. 元のプログラムで再現をやり直す"
PLACES = ("mac", "aws")
#: 環境違いの止まりの 3 つの形: 今の形（初めから答え 3 つ）、1 本目の実装の間の形、その前の形
#: （止まった 5 枚。理由は `REPRO_MISMATCH`）。
SHAPES = ("now", "pr1", "old")


@dataclass
class Place:
    """Mac か AWS の、版 1 の再現を待つカード 1 枚の世界（両方のテストで同じ書き方をするため）。"""

    rig: Rig
    aws: AwsWorld | None

    def outs(self) -> list[str]:
        """これまでに起動した再現の出力のフォルダ（`BASE` からの相対。起動の順）。"""
        if self.aws is None:
            commands = [item["command"] for item in _spawns(self.rig)]
            root = str(self.rig.world.repo / BASE)
        else:
            commands = [
                [str(part) for part in self.aws.job(job)["argv"]]  # type: ignore[attr-defined]
                for job in _launched_jobs(self.aws)
            ]
            root = f"{{out}}/{BASE}"
        return [_option(command, "--out").removeprefix(root) for command in commands]

    def end(self, code: int, verdict: str | None) -> None:
        """今実行中の再現を終える（報告はその起動の出力のフォルダに置く）。"""
        if self.aws is None:
            _end(self.rig, code, verdict)
            return
        if verdict is not None:
            self.aws.put(f"{BASE}{self.outs()[-1]}/reproduction.json", _report(verdict))
        _done(self.aws, _launched_jobs(self.aws)[-1], code, timed_out=code == 124)

    def put(self, name: str, data: bytes = b"{}") -> None:
        """版 1 のフォルダに物を置く。"""
        if self.aws is not None:
            self.aws.put(f"{V1}/{name}", data)
            return
        path = self.rig.paths.version_dir(EXPERIMENT, 1) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def inputs(self) -> None:
        """やり直す前の検査（D56 §6.1）が見る物を、名前だけ置く。"""
        self.put(MANIFEST_FILE)
        self.put("search/part.json")
        if self.aws is None:
            _place_local_data(
                self.rig.paths.snapshots, set(SNAPSHOTS), {SWAP}, series=("GBPUSD_1h_bid",)
            )
            return
        for name in SNAPSHOTS:
            self.aws.put(f"data/snapshots/{name}/manifest.json", b"{}")
            self.aws.put(f"data/snapshots/{name}/GBPUSD_1h_bid/RESEARCH_HISTORY/a", b"x")
        for name in ("manifest.json", "table.csv"):
            self.aws.put(f"data/swap_tables/{SWAP}/{name}", b"x")
        self.aws.put(f"runs/{RUN}/manifest.json", b"{}")

    def drop(self, key: str) -> None:
        """研究の保存先の物か、手元の物を消す（`key` は両方で同じ相対の名前）。"""
        if self.aws is not None:
            for name in [name for name in self.aws.client.objects if name.startswith(key)]:
                del self.aws.client.objects[name]
            return
        if key.startswith(V1):
            path = self.rig.paths.version_dir(EXPERIMENT, 1) / key.removeprefix(f"{V1}/")
        else:
            path = self.rig.paths.snapshots.parent / key.removeprefix("data/")
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()

    @property
    def card(self) -> dict[str, Any]:
        return self.rig.card(CARD_ID)

    @property
    def issue(self) -> Any:
        """再現の止まりの問いの issue（まだ開いている 1 つ）。"""
        (found,) = (one for one in self.rig.world.open_issues() if " REPRO_" in one.title)
        return found

    def answer(self, body: str) -> None:
        self.rig.world.answer(self.issue.number, body)

    def written(self) -> list[str]:
        """Voyager Research Engine が問いの issue に書いた文（人間の答えの番号を除く）。"""
        return [one.body for one in self.issue.comments if not one.body.strip().isdigit()]


def _place(tmp_path: Path, where: str, monkeypatch: pytest.MonkeyPatch) -> Place:
    """再現が実行されている世界。"""
    if where == "aws":
        world = _aws(tmp_path)
        monkeypatch.setattr(world.rig.evaluation, "run_ids", lambda _: (RUN,))
        place = Place(world.rig, world)
    else:
        rig = make_rig(tmp_path)
        _wanted(rig)
        rig.world.put_on_main({experiment_path(EXPERIMENT, 1): EXPERIMENT_CONFIG})
        rig.step()
        place = Place(rig, None)
    assert place.outs() == [""]
    place.inputs()
    return place


def _reshape(place: Place, shape: str, *, code: int = 6) -> None:
    """今の形の止まりを、前の Voyager Research Engine が立てた形に直す。"""
    if shape == "now":
        return
    issue = place.issue
    issue.body = issue.body.split("\n3. ")[0]
    reasons = StateStore(place.rig.paths.state_dir).load_card(CARD_ID).reasons
    (item,) = (one for one in reasons if one.reason.startswith("REPRO_"))
    if shape == "pr1":
        item.variant = REPRO_ENV
        _set_card(place.rig, reasons=reasons)
        return
    issue.title = issue.title.replace(item.reason, "REPRO_MISMATCH")
    item.reason, item.variant, item.detail = "REPRO_MISMATCH", None, f"終了コード {code}"
    _set_card(place.rig, reasons=reasons, repro="MISMATCH")


def _stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, shape: str = "now"
) -> Place:
    """再現が環境違いで止まった世界。"""
    place = _place(tmp_path, where, monkeypatch)
    place.end(6, ENV)
    place.rig.step()
    assert _reasons(place.rig) == ["REPRO_ENV_MISMATCH"]
    _reshape(place, shape)
    return place


def _variant(place: Place) -> str | None:
    (item,) = (one for one in place.card["reasons"] if one["reason"].startswith("REPRO_"))
    value: str | None = item["variant"]
    return value


# --- 答え 3 でやり直す（§5.3・§5.6・§6.2。テスト 10・14） -----


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("where", PLACES)
def test_the_reproduction_is_redone_twice_in_new_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, shape: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where, shape)
    rig = place.rig
    rig.step()  # 前の形には、この 1 歩で答え 3 が書き足される
    # 前の回の数え・待ち・記録が残っている形（答え 3 が消す。待ちが残れば起動しない）。
    checks = place.card["checks"]
    checks["repro_retry_after"] = "2099-01-01T00:00:00Z"
    checks.setdefault(REPRO_SKIP_KEY, {"issue": 1, "comments": []})
    _set_card(rig, checks=checks, retries={**place.card["retries"], "reproduce_lost": 1})
    origin = place.issue
    place.answer("3")
    rig.step()
    card = place.card
    assert origin.closed and card["reasons"] == [] and card["phase"] == "C7"
    assert card["repro"] is None and card["checks"]["repro_wanted"] is True
    assert "reproduce_lost" not in card["retries"]
    assert "repro_retry_after" not in card["checks"] and REPRO_SKIP_KEY not in card["checks"]
    assert place.outs() == ["", "/redo-1"] and "reproduce" in card["procs"]
    place.end(6, ENV)  # また環境違い: 初めから答えが 3 つ
    rig.step()
    assert _reasons(rig) == ["REPRO_ENV_MISMATCH"] and _variant(place) == REPRO_REDO
    assert LABEL in place.issue.body and place.issue.number != origin.number
    place.answer("3")
    rig.step()
    assert place.outs() == ["", "/redo-1", "/redo-2"]
    place.end(0, "REPRODUCED")
    rig.step()
    assert place.card["repro"] == "MATCH" and _reasons(rig) == []
    for _ in range(3):
        rig.step()
    assert len(place.outs()) == 3


@pytest.mark.parametrize("where", PLACES)
def test_a_redone_reproduction_runs_the_origin_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where, "old")
    origin = place.rig.world.main
    place.put(OUTCOME_FILE, origin_outcome(origin))
    place.rig.world.put_on_main({"src/odyssey_fx/new.py": b"x"})
    place.rig.step()
    place.answer("3")
    place.rig.step()
    assert len(place.outs()) == 2 and place.rig.world.main != origin
    if place.aws is None:
        assert set(place.rig.world.repro_trees.values()) == {origin}
    else:
        assert place.aws.job(_launched_jobs(place.aws)[-1])["commit"] == origin


@pytest.mark.parametrize("where", PLACES)
def test_a_real_mismatch_after_the_redo_offers_no_more_redo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """決定 4: 計算をして結果が違えば、そこで終わる（一致するまで実行し直す道にならない）。"""
    place = _stopped(tmp_path, monkeypatch, where)
    place.answer("3")
    place.rig.step()
    place.end(6, RESULT)
    place.rig.step()
    assert _reasons(place.rig) == ["REPRO_MISMATCH"] and place.card["repro"] == "MISMATCH"
    assert _variant(place) is None and "\n3. " not in place.issue.body
    place.answer("3")
    for _ in range(3):
        place.rig.step()
    assert place.written() == [] and len(place.outs()) == 2


@pytest.mark.parametrize("where", PLACES)
def test_the_redo_gets_its_own_single_automatic_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where)
    _set_card(place.rig, retries={**place.card["retries"], "reproduce_lost": 1})
    place.answer("3")
    place.rig.step()
    place.end(1, None)
    for _ in range(2):
        place.rig.step()
    assert len(place.outs()) == 3 and _reasons(place.rig) == []
    place.end(1, None)
    for _ in range(3):
        place.rig.step()
    assert _reasons(place.rig) == ["TOOL_FAILURE"] and len(place.outs()) == 3


def test_a_redo_while_the_next_version_runs_keeps_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """次の版の計算中（C4）に答えても、計算を止めずに再現だけをやり直す。"""
    monkeypatch.setattr(Runner, "_c4_running", lambda *_: None)
    place = _stopped(tmp_path, monkeypatch, "mac")
    run = {"version": 2, "slots": 1, "limit_seconds": 10**9}
    _set_card(place.rig, phase="C4", run=run, return_phase=None)
    place.answer("3")
    place.rig.step()
    assert place.card["phase"] == "C4" and place.card["reasons"] == []
    assert place.outs() == ["", "/redo-1"]


# --- 答え 3 の書き足し（§6.4。テスト 6・13） -----


@pytest.mark.parametrize("shape", ["pr1", "old"])
@pytest.mark.parametrize("where", PLACES)
def test_an_older_environment_stop_is_told_the_third_answer_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, shape: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where, shape)
    before = place.card
    place.answer("3")  # 書き足しより前の「3」は読まない
    for _ in range(3):
        place.rig.step()
    card = place.card
    (text,) = place.written()
    assert LABEL in text and "1. 止めたまま（推奨）" in text and "\n2. " in text
    assert _variant(place) == REPRO_REDO
    assert _reasons(place.rig) == [item["reason"] for item in before["reasons"]]  # 付け替えない
    assert card["repro"] == before["repro"] and card["phase"] == "C13"
    assert len(place.outs()) == 1 and len(card["checks"][REPRO_SKIP_KEY]["comments"]) == 1
    place.answer("3")
    place.rig.step()
    assert place.outs() == ["", "/redo-1"]


@pytest.mark.parametrize("where", PLACES)
def test_ending_the_card_written_before_the_addition_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where, "old")
    place.answer("2")
    for _ in range(4):
        place.rig.step()
    card = place.card
    assert (card["ending"] or card["outcome"]) and len(place.outs()) == 1


@pytest.mark.parametrize("where", PLACES)
@pytest.mark.parametrize(
    ("code", "verdict", "detail"),
    [
        (6, RESULT, "終了コード 6"),
        (6, "MANIFEST_TAMPERED", "終了コード 6"),
        (6, "RUN_ID_MISMATCH", "終了コード 6"),
        (6, None, "終了コード 6"),
        (6, "broken", "終了コード 6"),
        (6, "REPRODUCED", "終了コード 6"),
        (6, RESULT, None),  # 今の形の細部の文
    ],
)
def test_a_stop_that_is_not_an_environment_mismatch_is_not_told(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    code: int,
    verdict: str | None,
    detail: str | None,
) -> None:
    place = _place(tmp_path, where, monkeypatch)
    place.end(code, verdict)
    place.rig.step()
    assert _reasons(place.rig) == ["REPRO_MISMATCH"]
    if detail is not None:
        _reshape(place, "old", code=code)
    place.answer("3")
    for _ in range(3):
        place.rig.step()
    assert place.written() == [] and _variant(place) is None and len(place.outs()) == 1


@pytest.mark.parametrize("where", PLACES)
def test_a_mismatch_already_read_the_new_way_is_not_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """判定を読んで不一致とした今の形の止まりは、後から報告が変わっても見直さない（仮置き 15）。"""
    place = _place(tmp_path, where, monkeypatch)
    place.end(6, RESULT)
    place.rig.step()
    if place.aws is not None:
        place.aws.client.objects.pop(f"{BASE}/reproduction.json")
        place.aws.put(f"{BASE}/reproduction.json", _report(ENV))
    else:
        (place.rig.world.repo / BASE / "reproduction.json").write_bytes(_report(ENV))
    for _ in range(2):
        place.rig.step()
    assert place.written() == [] and _variant(place) is None


@pytest.mark.parametrize("shape", ["now", "old"])
def test_a_timed_out_reproduction_is_not_told_even_with_an_environment_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """決定 10: 時間の上限で消した仕事は、報告が残っていても不一致のまま。"""
    place = _place(tmp_path, "aws", monkeypatch)
    place.end(124, ENV)
    place.rig.step()
    assert _reasons(place.rig) == ["REPRO_MISMATCH"]
    _reshape(place, shape, code=124)
    for _ in range(3):
        place.rig.step()
    assert place.written() == [] and _variant(place) is None


@pytest.mark.parametrize("where", PLACES)
def test_a_failed_check_before_the_launch_is_never_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """起動の前の検査に落ちた止まりには足さない（やり直しても直らない。決定 8）。"""
    checks = {"repro_wanted": True}
    if where == "aws":
        world = _aws_card(tmp_path, "C7", checks=checks, repro=None)
        world.put(f"{V1}/{OUTCOME_FILE}", origin_outcome(world.rig.world.main, git_dirty=True))
        place = Place(world.rig, world)
    else:
        rig = make_rig(tmp_path)
        _wanted(rig)
        _origin(rig, origin_outcome(rig.world.main, git_dirty=True))
        place = Place(rig, None)
    place.rig.step()
    assert _reasons(place.rig) == ["REPRO_ENV_MISMATCH"]
    place.answer("3")
    for _ in range(3):
        place.rig.step()
    assert place.written() == [] and _variant(place) is None and place.outs() == []
    assert "\n3. " not in place.issue.body


@pytest.mark.parametrize("where", PLACES)
def test_the_report_of_an_earlier_attempt_does_not_add_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """前の回（`v1/`）の報告が環境違いでも、今の回（`redo-1/`）に判定が無ければ足さない。"""
    place = _stopped(tmp_path, monkeypatch, where)
    place.answer("3")
    place.rig.step()
    place.end(6, None)
    place.rig.step()
    assert _reasons(place.rig) == ["REPRO_MISMATCH"]
    _reshape(place, "old")
    for _ in range(2):
        place.rig.step()
    assert place.written() == [] and _variant(place) is None


# --- 当てる前の検査（§6.1。テスト 6） -----

#: 欠けた物（消す名前）と、理由の文に出る言葉。`runs/` は AWS だけが要る。
MISSING = {
    "manifest": (f"{V1}/{MANIFEST_FILE}", MANIFEST_FILE),
    "outcome": (f"{V1}/{OUTCOME_FILE}", OUTCOME_FILE),
    "search": (f"{V1}/search", "探索の記録"),
    "snapshot": (f"data/snapshots/{SNAPSHOTS[1]}/manifest.json", SNAPSHOTS[1]),
    "history": (f"data/snapshots/{SNAPSHOTS[0]}/GBPUSD_1h_bid", SNAPSHOTS[0]),
    "swap": (f"data/swap_tables/{SWAP}/table.csv", SWAP),
    "run": (f"runs/{RUN}", RUN),
}


@pytest.mark.parametrize("missing", MISSING)
@pytest.mark.parametrize("where", PLACES)
def test_the_redo_is_not_applied_when_something_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, missing: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where)
    key, said = MISSING[missing]
    if missing == "run" and where == "mac":
        place.answer("3")  # 手元の再現は計算の詳細を読まないので、無くても当てる
        place.rig.step()
        assert not (place.rig.world.repo / "runs" / RUN).exists() and len(place.outs()) == 2
        return
    place.drop(key)
    before = place.card
    place.answer("3")
    for _ in range(3):
        place.rig.step()
    after = place.card
    (text,) = place.written()  # 答え 1 つにつき 1 回だけ
    assert said in text and "当てなかった" in text
    assert _reasons(place.rig) == ["REPRO_ENV_MISMATCH"] and _variant(place) == REPRO_REDO
    for name in ("phase", "repro", "reservations", "retries"):
        assert after[name] == before[name]
    assert len(place.outs()) == 1
    place.inputs()
    place.put(OUTCOME_FILE, origin_outcome(place.rig.world.main))
    place.answer("3")  # 直した後にもう一度書けば当たる
    place.rig.step()
    assert place.outs() == ["", "/redo-1"]


@pytest.mark.parametrize("where", PLACES)
def test_the_redo_applies_the_launch_checks_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where)
    place.put(OUTCOME_FILE, origin_outcome(place.rig.world.main, git_dirty=True))
    place.answer("3")
    place.rig.step()
    assert "未コミットの変更" in place.written()[0] and len(place.outs()) == 1
    place.put(OUTCOME_FILE, b"{")
    place.answer("3")
    place.rig.step()
    assert "確かめられない" in place.written()[1] and len(place.outs()) == 1


def test_the_redo_is_not_applied_while_the_store_is_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.ops.research_runner.store import S3Store, StoreUnavailable

    place = _stopped(tmp_path, monkeypatch, "aws")
    original = S3Store.list

    def listed(self: S3Store, prefix: str) -> Any:
        if prefix.startswith("data/snapshots"):
            raise StoreUnavailable("偽物: 届かない")
        return original(self, prefix)

    place.answer("3")
    with monkeypatch.context() as patch:
        patch.setattr(S3Store, "list", listed)
        place.rig.step()
    assert "確かめられない" in place.written()[0] and len(place.outs()) == 1
    assert _reasons(place.rig) == ["REPRO_ENV_MISMATCH"]


# --- 書く順番ごとの穴（書けない・途中で落ちる・2 回当てる・「終える」と重なる） -----


def _refuse(*_: Any, **__: Any) -> Any:
    raise ToolFailure("偽物: GitHub に届かない")


@pytest.mark.parametrize("method", ["comment", "comments"])
@pytest.mark.parametrize("shape", ["pr1", "old"])
def test_the_addition_waits_until_it_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str, method: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, "mac", shape)
    before = _variant(place)
    place.answer("3")
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, method, _refuse)
        for _ in range(2):
            try:
                place.rig.step()
            except ToolFailure:
                assert method == "comments"  # 答えの一覧を読めない 1 歩は、今までどおり落ちる
    assert _variant(place) == before and place.written() == []
    for _ in range(2):
        place.rig.step()
    assert _variant(place) == REPRO_REDO and len(place.written()) == 1
    assert len(place.outs()) == 1  # 書き足しより前の「3」は、遅れて書いた後も読まない


@pytest.mark.parametrize("how", ["killed", "reply-lost"])
@pytest.mark.parametrize("shape", ["pr1", "old"])
def test_an_addition_whose_mark_was_not_saved_is_not_written_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str, how: str
) -> None:
    """issue には書けたのに、印を保存できなかった（Voyager Research Engine が止まった・返事が
    届かなかった）。"""
    place = _stopped(tmp_path, monkeypatch, "mac", shape)
    place.answer("3")
    original = FakeGitHub.comment
    if how == "killed":
        with _kill(monkeypatch) as kill:

            def crash(self: FakeGitHub, number: int, body: str) -> None:
                original(self, number, body)
                kill()

            monkeypatch.setattr(FakeGitHub, "comment", crash)
            with pytest.raises(_Crash):
                place.rig.step()
    else:

        def lost(self: FakeGitHub, number: int, body: str) -> None:
            original(self, number, body)
            raise ToolFailure("偽物: 返事が無い")

        with monkeypatch.context() as patch:
            patch.setattr(FakeGitHub, "comment", lost)
            place.rig.step()
    assert _variant(place) != REPRO_REDO and len(place.written()) == 1
    place.answer("3")  # 書き足しを見て書かれた答え
    place.rig.step()
    assert place.outs() == ["", "/redo-1"]  # 二重に書かず、書き足しの後の「3」だけを読む
    texts = [
        one.body
        for issue in place.rig.world.issues.values()
        for one in issue.comments
        if LABEL in one.body
    ]
    assert len(texts) == 1


#: 書き足しが issue に届いた直後に人間が「3」と書いたとき、印が付くまでに起きること。
#: `reply` = 返事だけ届かない。`list` = その次の 1 歩で、書き足しの前の一覧を読めない。`report` =
#: その次の 1 歩で、再現の報告を読めない。`killed` = 書いた直後に止まる。`late` = 答えを読んだ後、
#: 保存の前に落ちる。
HOLES = ("reply", "list", "report", "killed", "late")


def _add_then_answer(
    place: Place, monkeypatch: pytest.MonkeyPatch, how: str, bodies: tuple[str, ...]
) -> None:
    """書き足しが届き、同じ 1 歩の答えの読み取りより前に人間が `bodies` を書く。"""
    original = FakeGitHub.comment

    def deliver(self: FakeGitHub, number: int, body: str) -> None:
        original(self, number, body)
        for text in bodies:
            place.rig.world.answer(number, text)

    def lost(self: FakeGitHub, number: int, body: str) -> None:
        deliver(self, number, body)
        raise ToolFailure("偽物: 返事が無い")

    if how in {"killed", "late"}:
        with _kill(monkeypatch) as kill:

            def crash(self: FakeGitHub, number: int, body: str) -> None:
                deliver(self, number, body)
                if how == "killed":
                    kill()
                raise ToolFailure("偽物: 返事が無い")

            monkeypatch.setattr(FakeGitHub, "comment", crash)
            if how == "late":
                monkeypatch.setattr(Runner, "_auto_checks", lambda *_: kill())
            with pytest.raises(_Crash):
                place.rig.step()
        return
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comment", lost)
        place.rig.step()
    if how == "list":
        listed, calls = FakeGitHub.comments, iter([True])

        def once(self: FakeGitHub, number: int) -> Any:
            if next(calls, False):
                raise ToolFailure("偽物: 一覧を読めない")
            return listed(self, number)

        with monkeypatch.context() as patch:
            patch.setattr(FakeGitHub, "comments", once)
            place.rig.step()
    elif how == "report":
        with monkeypatch.context() as patch:
            patch.setattr(Runner, "_repro_end", _refuse)
            place.rig.step()


@pytest.mark.parametrize("bodies", [("3",), ("1", "3"), ("3", "1"), ("9", "3", "3")])
@pytest.mark.parametrize("how", HOLES)
@pytest.mark.parametrize("shape", ["pr1", "old"])
def test_an_answer_right_after_an_unconfirmed_addition_is_not_lost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    how: str,
    bodies: tuple[str, ...],
) -> None:
    """書き足しが届いたかを Voyager Research Engine が知らない間に書かれた「3」も、印が付いた 1 歩で
    当たる。"""
    place = _stopped(tmp_path, monkeypatch, "mac", shape)
    issue = place.issue
    place.answer("3")  # 書き足しより前の「3」
    _add_then_answer(place, monkeypatch, how, bodies)
    if (shape, how) != ("pr1", "report"):  # この組は報告を読まないので、その 1 歩で印が付く
        assert len(place.outs()) == 1  # 印が付くまでは当てない
    for _ in range(4):
        place.rig.step()
    assert place.outs() == ["", "/redo-1"] and issue.closed
    assert sum(LABEL in one.body for one in issue.comments) == 1
    assert sum(not one.body.isdigit() for one in issue.comments) == 1  # ほかの返事も書かない


@pytest.mark.parametrize("how", HOLES)
@pytest.mark.parametrize("bodies", [(), ("1",), ("9",)])
def test_only_the_earlier_answer_never_starts_after_an_unconfirmed_addition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, bodies: tuple[str, ...]
) -> None:
    """書き足しより前の「3」しか無ければ、何度やり直しても起動しない。"""
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    place.answer("3")
    _add_then_answer(place, monkeypatch, how, bodies)
    for _ in range(4):
        place.rig.step()
    assert _variant(place) == REPRO_REDO and len(place.outs()) == 1
    assert len(place.written()) == 1


@pytest.mark.parametrize("how", HOLES)
@pytest.mark.parametrize("bodies", [("2",), ("1", "2"), ("2", "3")])
def test_ending_the_card_right_after_an_unconfirmed_addition_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, bodies: tuple[str, ...]
) -> None:
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    _add_then_answer(place, monkeypatch, how, bodies)
    for _ in range(4):
        place.rig.step()
    card = place.card
    assert (card["ending"] or card["outcome"]) and len(place.outs()) == 1


def test_a_consumed_answer_is_not_applied_again_when_the_mark_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """印が付いた 1 歩で読み戻すのは「3」がある時だけ。もう当てた「1」は当て直さない。"""
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    applied: list[object] = []
    original = Runner._apply_card

    def apply(self: Runner, ctx: Any, card: Any, item: Any, action: Any) -> bool:
        applied.append(action)
        return original(self, ctx, card, item, action)

    monkeypatch.setattr(Runner, "_apply_card", apply)
    _add_then_answer(place, monkeypatch, "reply", ("1",))
    for _ in range(3):
        place.rig.step()
    assert len(applied) == 1


def test_a_refusal_whose_reply_is_lost_is_not_written_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """当てなかった理由は書けたのに返事が届かない: 重ねて書かず、次の「3」にはまた 1 回書く。"""
    place = _stopped(tmp_path, monkeypatch, "mac")
    place.drop(f"{V1}/search")
    original = FakeGitHub.comment

    def lost(self: FakeGitHub, number: int, body: str) -> None:
        original(self, number, body)
        raise ToolFailure("偽物: 返事が無い")

    for count in (1, 2):
        place.answer("3")
        with monkeypatch.context() as patch:
            patch.setattr(FakeGitHub, "comment", lost)
            for _ in range(2):
                place.rig.step()
        place.rig.step()
        assert len(place.written()) == count and len(place.outs()) == 1


def test_a_refusal_that_cannot_be_written_is_checked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """当てない理由を書けなければ、答えを読んでいないことに戻す（答えが黙って消えない）。"""
    place = _stopped(tmp_path, monkeypatch, "mac")
    place.drop(f"{V1}/search")
    place.answer("3")
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comment", _refuse)
        for _ in range(2):
            place.rig.step()
    assert place.written() == [] and _reasons(place.rig) == ["REPRO_ENV_MISMATCH"]
    for _ in range(3):
        place.rig.step()
    assert len(place.written()) == 1 and len(place.outs()) == 1


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("where", PLACES)
def test_an_issue_that_cannot_be_closed_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, shape: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where, shape)
    place.rig.step()
    before = place.card
    place.answer("3")
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "close_issue", _refuse)
        for _ in range(3):
            notes = place.rig.step()  # 1 歩全体は落ちない（ほかのカードは進む）
            assert any("答えを当て直す" in note for note in notes)
            after = place.card
            for name in ("phase", "repro", "reservations", "retries", "checks", "return_phase"):
                assert after[name] == before[name]
            assert _variant(place) == REPRO_REDO and len(place.outs()) == 1
    place.rig.step()
    assert place.outs() == ["", "/redo-1"] and _reasons(place.rig) == []


@pytest.mark.parametrize("where", PLACES)
def test_a_crash_between_closing_and_saving_redoes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    place = _stopped(tmp_path, monkeypatch, where)
    place.answer("3")
    original = FakeGitHub.close_issue
    with _kill(monkeypatch) as kill:

        def crash(self: FakeGitHub, number: int) -> None:
            original(self, number)
            kill()

        monkeypatch.setattr(FakeGitHub, "close_issue", crash)
        with pytest.raises(_Crash):
            place.rig.step()
    assert _reasons(place.rig) == ["REPRO_ENV_MISMATCH"] and len(place.outs()) == 1
    for _ in range(3):
        place.rig.step()
    assert _reasons(place.rig) == [] and place.outs() == ["", "/redo-1"]


@pytest.mark.parametrize("where", PLACES)
def test_a_step_that_fails_after_the_answer_keeps_the_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """答えを当てた後で同じ 1 歩が落ちても、閉じた issue の止まりが残らず、1 回だけ起動する。"""
    place = _stopped(tmp_path, monkeypatch, where)
    place.answer("3")
    with _kill(monkeypatch) as kill:
        monkeypatch.setattr(Runner, "_auto_checks", lambda *_: kill())
        with pytest.raises(_Crash):
            place.rig.step()
    card = place.card
    assert card["reasons"] == [] and card["reservations"] == ["reproduce"]
    assert card["phase"] == "C7" and len(place.outs()) == 1
    for _ in range(3):
        place.rig.step()
    assert place.outs() == ["", "/redo-1"]


@pytest.mark.parametrize("bodies", [("3", "3"), ("1", "3"), ("3", "1"), ("3", "3", "3")])
@pytest.mark.parametrize("where", PLACES)
def test_repeated_answers_start_one_reproduction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, bodies: tuple[str, ...]
) -> None:
    place = _stopped(tmp_path, monkeypatch, where)
    for body in bodies:
        place.answer(body)
    for _ in range(4):
        place.rig.step()
    assert place.outs() == ["", "/redo-1"]


@pytest.mark.parametrize("first", ["redo", "end"])
@pytest.mark.parametrize("phase", ["C13", "C4"])
def test_ending_the_card_in_the_same_step_wins_over_the_redo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, first: str
) -> None:
    """別の止まりへの「このカードを終える」と重なったら、どちらの順でも再現を起動しない。"""
    monkeypatch.setattr(Runner, "_c4_running", lambda *_: None)
    place = _stopped(tmp_path, monkeypatch, "mac")
    _stop(place.rig, "WORKER_FAILED")
    reasons = StateStore(place.rig.paths.state_dir).load_card(CARD_ID).reasons
    order = sorted(reasons, key=lambda one: one.reason.startswith("REPRO_") is (first == "end"))
    _set_card(place.rig, reasons=order)
    if phase == "C4":
        run = {"version": 2, "slots": 1, "limit_seconds": 10**9}
        _set_card(place.rig, phase="C4", run=run, return_phase=None)
    place.answer("3")
    place.rig.world.answer(place.rig.world.issue_for("WORKER_FAILED").number, "2")
    for _ in range(4):
        place.rig.step()
    card = place.card
    assert (card["ending"] or card["outcome"]) and len(place.outs()) == 1
    assert "reproduce" not in card["reservations"]


def test_another_open_stop_holds_the_redo_until_it_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = _stopped(tmp_path, monkeypatch, "mac")
    _stop(place.rig, "WORKER_FAILED")
    place.answer("3")
    for _ in range(2):
        place.rig.step()
    card = place.card
    assert _reasons(place.rig) == ["WORKER_FAILED"] and card["phase"] == "C13"
    assert card["reservations"] == ["reproduce"] and len(place.outs()) == 1


def test_the_third_answer_is_kept_when_the_issue_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = _stopped(tmp_path, monkeypatch, "mac", "old")
    place.answer("3")
    place.rig.step()
    place.rig.world.delete_issue(place.issue.number)
    place.rig.step()
    assert LABEL in place.issue.body and _variant(place) == REPRO_REDO
    place.answer("3")
    place.rig.step()
    assert place.outs() == ["", "/redo-1"]


def test_the_first_result_addition_is_not_written_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D37 の「1 回目の再現の結果を採って続ける」の書き足しも、同じ形で二重に書かない。"""
    from tests.unit.tools.test_research_runner_repro_conflict import (
        _conflict_stop,
        _runner_comments,
        _strip_mark,
    )

    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    original: Callable[..., None] = FakeGitHub.comment

    def lost(self: FakeGitHub, number: int, body: str) -> None:
        original(self, number, body)
        raise ToolFailure("偽物: 返事が無い")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comment", lost)
        world.rig.step()
    world.rig.step()
    assert len(_runner_comments(world)) == 1
    reason = world.rig.card(CARD_ID)["reasons"][0]
    assert reason["variant"] is not None


def test_the_first_result_answer_right_after_an_unconfirmed_addition_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D37 の「1 回目の再現の結果を採って続ける」の書き足しも、直後の「3」を失わない。"""
    from tests.unit.tools.test_research_runner_repro_conflict import (
        _answer,
        _conflict_stop,
        _strip_mark,
    )

    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    original: Callable[..., None] = FakeGitHub.comment

    def lost(self: FakeGitHub, number: int, body: str) -> None:
        original(self, number, body)
        _answer(world, "3")
        raise ToolFailure("偽物: 返事が無い")

    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comment", lost)
        world.rig.step()
    world.rig.step()
    assert world.rig.card(CARD_ID)["repro"] == "MATCH" and world.reasons() == []


# --- 書き足しと答えの順序（どの「3」を読むか。どの答えも 1 回だけ当てる） -----

#: 人間が書く時: 0 = 一覧を読む前、1 = 一覧と書き足しの間（数秒のすき間）、2 = 書き足しと答えの
#: 読み取りの間、3 = 次の 1 歩の前。
MOMENTS = (0, 1, 2, 3)
#: 書き足しの届き方と、答えとして読む「3」の始まりの時。すき間の「3」は読む（人間の決定
#: 2026-12-14・2026-12-24。D37 §5.3.8 (9) の仮置き 13、D56 §0.10）。書き足しを後から見つけた回
#: （`reply` ほか）は、前からあった「3」と区別できないので、すき間の「3」も読まない。
READ_FROM = {"ok": 1, "reply": 2}
#: 1 つだけ書く組の全部と、「3」がもう 1 つの答えと並ぶ組の代表（書き足しをまたぐ組と、後に並ぶ
#: 組）。2 つ書く組の全部（160 組 × 届き方 2 × 当たるか断られるか。D37 の書き足しも）は手元で合格を
#: 見た。時間が長いので、分かれ目が同じ組は残していない。
SINGLES: list[tuple[tuple[int, str], ...]] = [
    ((moment, body),) for moment in MOMENTS for body in ("1", "2", "3", "9")
]
PAIRS: list[tuple[tuple[int, str], ...]] = [
    ((first, one), (second, other))
    for first, second in ((1, 2), (2, 2), (2, 3))
    for one, other in (("3", "1"), ("1", "3"), ("3", "2"), ("2", "3"), ("3", "3"))
]
#: 書かれた物・届き方・「3」が断られるか。断られる組は、続きの答えがある「3」だけを見る。
ORDERS = [(writings, delivery, False) for writings in SINGLES + PAIRS for delivery in READ_FROM] + [
    (writings, delivery, True)
    for writings in PAIRS
    if writings[0][1] == "3"
    for delivery in READ_FROM
]


def _applied(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Action]]:
    """当てた答えの並び（書き込みの識別子と動き）。"""
    found: list[tuple[str, Action]] = []
    original = Runner._apply_card

    def apply(self: Runner, ctx: Any, card: Any, item: Any, action: Action) -> bool:
        found.append((item.seen_comment, action))
        return original(self, ctx, card, item, action)

    monkeypatch.setattr(Runner, "_apply_card", apply)
    return found


def _write_around(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    writings: tuple[tuple[int, str], ...],
    delivery: str,
) -> None:
    """書き足しの 1 歩を進め、決まった間に人間が書く。"""
    state = {"moment": 0}

    def until(moment: int) -> None:
        """`moment` までの分を書く。"""
        while state["moment"] <= moment:
            for at, body in writings:
                if at == state["moment"]:
                    rig.world.answer(number, body)
            state["moment"] += 1

    listed, comment = FakeGitHub.comments, FakeGitHub.comment

    def comments(self: FakeGitHub, issue: int) -> tuple[Comment, ...]:
        found = listed(self, issue)
        if issue == number and state["moment"] == 1:
            until(1)
        return found

    def write(self: FakeGitHub, issue: int, body: str) -> None:
        comment(self, issue, body)
        if issue == number and state["moment"] == 2:
            until(2)
            if delivery == "reply":
                raise ToolFailure("偽物: 返事が無い")

    until(0)
    with monkeypatch.context() as patch:
        patch.setattr(FakeGitHub, "comments", comments)
        patch.setattr(FakeGitHub, "comment", write)
        rig.step()
    assert state["moment"] == 3
    until(3)


def _check_order(
    issue: Any,
    applied: list[tuple[str, Action]],
    third: Action,
    writings: tuple[tuple[int, str], ...],
    delivery: str,
    *,
    third_moves: bool,
) -> list[str]:
    """当てた答えの並びが、書かれた順序と合うかを確かめ、当てた番号の並びを返す。"""
    actions = {"1": Action.KEEP, "2": Action.END_CARD, "3": third}
    human = [one for one in issue.comments if one.body.isdigit()]
    placed = sorted(writings, key=lambda one: one[0])
    assert [one.body for one in human] == [body for _, body in placed]
    valid = [
        (moment, body, one.identifier)
        for (moment, body), one in zip(placed, human, strict=True)
        if body in {"1", "2"} or (body == "3" and moment >= READ_FROM[delivery])
    ]
    if delivery == "reply":  # 印の付かない 1 歩では「1」「2」だけを当て、「3」は次の 1 歩で当てる
        valid.sort(key=lambda one: one[0] > 2 or one[1] == "3")
    expected = []
    for _, body, identifier in valid:
        expected.append((identifier, actions[body]))
        if body == "2" or (body == "3" and third_moves):
            break  # 止まりが外れる
    assert applied == expected
    numbers = {action: body for body, action in actions.items()}
    return [numbers[action] for _, action in applied]


def test_a_three_written_while_the_addition_is_being_posted_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一覧を読む → 人間が「3」と書く → 書き足しが届く、の順の「3」は、答えとして読む。

    人間が 2 回決めた動き: 2026-12-14「PR #404 の仮置き 13 は 1」（D37 §5.3.8 (9) の仮置き 13）と、
    2026-12-24「A（前の決定のまま（数秒の間の「3」は読む））」（D56 §0.10・付録 H）。
    不具合ではない。
    """
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    issue = place.issue
    _write_around(place.rig, monkeypatch, issue.number, ((1, "3"),), "ok")
    bodies = [one.body for one in issue.comments]
    assert bodies[0] == "3" and LABEL in bodies[1]  # 「3」が書き足しより前に並ぶ
    assert place.outs() == ["", "/redo-1"] and issue.closed


@pytest.mark.parametrize(("writings", "delivery", "refused"), ORDERS)
def test_each_answer_around_the_addition_is_applied_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    writings: tuple[tuple[int, str], ...],
    delivery: str,
    refused: bool,
) -> None:
    """当てない理由が出る組（`refused`）では、「3」の後も止まりが残り、続きの答えも読む。"""
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    if refused:
        place.drop(f"{V1}/search")
    issue, applied = place.issue, _applied(monkeypatch)
    _write_around(place.rig, monkeypatch, issue.number, writings, delivery)
    for _ in range(3):
        place.rig.step()
    numbers = _check_order(
        issue, applied, Action.REDO_REPRO, writings, delivery, third_moves=not refused
    )
    assert len(place.outs()) == (2 if "3" in numbers and not refused else 1)
    texts = [one.body for one in issue.comments if not one.body.isdigit()]
    assert sum(LABEL in text for text in texts) == 1
    refusals = len(texts) - 1
    assert (refusals > 0) is ("3" in numbers and refused) and refusals <= numbers.count("3")


@pytest.mark.parametrize("delivery", READ_FROM)
@pytest.mark.parametrize("writings", SINGLES + PAIRS)
def test_the_first_result_addition_follows_the_same_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    writings: tuple[tuple[int, str], ...],
    delivery: str,
) -> None:
    """D37 の「1 回目の再現の結果を採って続ける」の書き足しも、同じ順序で読む。"""
    from tests.unit.tools.test_research_runner_repro_conflict import _conflict_stop, _strip_mark

    world = _conflict_stop(tmp_path)
    _strip_mark(world)
    issue, applied = world.rig.world.issue_for("VERSION_DIR_CONFLICT"), _applied(monkeypatch)
    _write_around(world.rig, monkeypatch, issue.number, writings, delivery)
    for _ in range(3):
        world.rig.step()
    numbers = _check_order(
        issue, applied, Action.TAKE_FIRST_REPRO, writings, delivery, third_moves=True
    )
    assert (world.rig.card(CARD_ID)["repro"] == "MATCH") is ("3" in numbers)
    assert sum(not one.body.isdigit() for one in issue.comments) == 1


def test_the_addition_is_recognised_after_a_line_ending_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub が改行を書き換えて返しても、既にある書き足しと読む。"""
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    place.rig.step()
    issue = place.issue
    issue.comments = [
        replace(one, body=one.body.replace("\n", "\r\n") + "\r\n") for one in issue.comments
    ]
    reasons = StateStore(place.rig.paths.state_dir).load_card(CARD_ID).reasons
    reasons[0].variant = REPRO_ENV
    _set_card(place.rig, reasons=reasons)
    place.rig.step()
    assert _variant(place) == REPRO_REDO and len(place.written()) == 1


@pytest.mark.parametrize("mark", ["COLLABORATOR", "NONE", None])
def test_the_same_text_by_someone_else_is_not_the_addition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mark: str | None
) -> None:
    """持ち主でない書き手（`None` は印の無い行）の同じ文があっても、
    Voyager Research Engine は自分で
    書き足す。"""
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    place.rig.step()
    issue = place.issue
    issue.comments = [replace(one, association=mark) for one in issue.comments]
    reasons = StateStore(place.rig.paths.state_dir).load_card(CARD_ID).reasons
    reasons[0].variant = REPRO_ENV
    _set_card(place.rig, reasons=reasons)
    place.rig.step()
    assert _variant(place) == REPRO_REDO
    assert [one.association for one in issue.comments] == [mark, "OWNER"]


def test_the_third_answer_is_read_after_the_marked_comment_was_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """書き足しの後の「3」は、読んだ印のコメントが消えていても、答えとして読む。"""
    place = _stopped(tmp_path, monkeypatch, "mac", "pr1")
    place.rig.step()
    issue = place.issue
    place.answer("3")
    memo = place.rig.world.answer(issue.number, "見ました")
    # 書き足しは届いたが、答えの組の印を保存できず、答え 2 つのまま最後まで読んだ形。
    reasons = StateStore(place.rig.paths.state_dir).load_card(CARD_ID).reasons
    reasons[0].variant, reasons[0].seen_comment = REPRO_ENV, memo.identifier
    _set_card(place.rig, reasons=reasons)
    issue.comments.remove(memo)
    place.rig.step()
    assert place.outs() == ["", "/redo-1"] and issue.closed
