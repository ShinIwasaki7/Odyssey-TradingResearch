"""終わったカードに事前スクリーニングを後から当てるツール（D46 §7.3・§10.3、実装 PR 5）。

すべて人工: 一時の作業場に `configs/` の写しと人工のカード・人工の台帳の行・偽の事前スクリーニングの
コマンドを
置き、ツールの入口 `main` から動かす。本物のカード・価格データ・試行台帳・`runs/` は開かない。
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.screening_artifact import screening_json_bytes
from odyssey_fx.evaluation.application.screening_stage import screen_card, unavailable_screening
from odyssey_fx.evaluation.domain.search import SearchVerdict
from tests.fixtures.evaluation import screening_market as sm
from tests.fixtures.hypothesis_cards import card_bytes, card_data, install_policy_v5, workspace
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.generate import generate
from tools.ops.hypothesis_cards.repo import DirView
from tools.ops.research_runner.state import CardState, GlobalState, StateStore
from tools.ops.screening_backfill import execute
from tools.ops.screening_backfill.cli import main
from tools.ops.screening_backfill.execute import Machine
from tools.ops.screening_backfill.table import VERDICT_LABELS

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

RAW: Final = card_bytes(card_data())
CARD: Final = parse_card(RAW)
EXPERIMENT: Final = CARD.experiment_id
GIB: Final = 1024**3
#: 偽の事前スクリーニングのコマンド: 用意した結果に試みの番号と起動の識別子を入れて `--out` に書く。
FAKE: Final = """
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
value = lambda name: args[args.index(name) + 1]
here = Path(__file__).parent
calls = here / "calls.txt"
count = len(calls.read_text().splitlines()) if calls.exists() else 0
plan = (here / "plan.txt").read_text().split()
step = plan[min(count, len(plan) - 1)]
with calls.open("a") as log:
    log.write(step + "\\n")
(here / "args.json").write_text(json.dumps(args))
if step == "fail":
    sys.exit(3)
if step == "hang":
    time.sleep(600)
out = Path(value("--out"))
if step == "broken":
    (out / "screening.json").write_text("{")
    (out / "screening.md").write_text("x")
    sys.exit(0)
data = json.loads((here / "result.json").read_text())
data["attempt"] = int(value("--attempt"))
data["launch_id"] = value("--launch-id")
(out / "screening.md").write_text("# x\\n")
(out / "screening.json").write_text(json.dumps(data))
print("前さばきの時間: 120.0 秒、最大メモリ: 2048 MiB", file=sys.stderr)
"""


S3: Final = "schema_version: 1\nstore: s3\ns3:\n  bucket: ledger-test\n  profile: null\n"
LOCAL: Final = "schema_version: 1\nstore: local\ns3: null\n"


@pytest.fixture(scope="module")
def result() -> dict[str, Any]:
    """この人工のカードの版 1 の、期間だけ本物と同じ日付にした人工の結果。"""
    artifact = screen_card(
        replace(sm.meta(), experiment_name=EXPERIMENT, experiment_version=1),
        trials=(sm.trial_signals(0),),
        rejected_trials=(),
        minute_source=sm.RecordingSource(sm.minute_bars()),
        hour_source=sm.RecordingSource(sm.hour_bars()),
        permutation_count=40,
    )
    data: dict[str, Any] = json.loads(screening_json_bytes(artifact))
    data["period"] = {"start": "2017-03-25T12:00:00Z", "end": "2019-03-23T12:00:00Z"}
    return data


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = workspace(tmp_path_factory.mktemp("backfill") / "repo")
    install_policy_v5(root)
    for path, body in generate(DirView(root), card=RAW, version=1).files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    done = root / "research" / "hypotheses" / "done"
    done.mkdir(parents=True)
    (done / f"{CARD.card_id}.yaml").write_bytes(RAW)
    (done / f"{CARD.card_id}.outcome.yaml").write_text("reason: SECRET\n", encoding="utf-8")
    return root


class Bench:
    """作業場 1 つと、偽のコマンド・偽の計算機。"""

    def __init__(self, root: Path, result: dict[str, Any]) -> None:
        self.root = root
        self.fake = root.parent / "fake"
        self.fake.mkdir()
        (self.fake / "fake.py").write_text(FAKE, encoding="utf-8")
        (self.fake / "result.json").write_text(json.dumps(result), encoding="utf-8")
        self.plan("ok")
        self.said: list[str] = []
        self.naps = 0
        self.memory = 64 * GIB
        self.disk = 500 * GIB
        self.on_nap: Callable[[], None] = lambda: None
        self.declare(self.root, S3)
        self.state([])
        self.prices()
        self.ledger([])

    @staticmethod
    def declare(root: Path, text: str) -> None:
        """試行台帳の宣言（リポジトリの今の値によらない）。"""
        path = root / "configs" / "ledger" / "trial_ledger_store.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def given(self, name: str) -> Path:
        """最後に起動したコマンドに渡した引数。"""
        args = json.loads((self.fake / "args.json").read_text(encoding="utf-8"))
        return Path(args[args.index(name) + 1])

    def plan(self, *steps: str) -> None:
        (self.fake / "plan.txt").write_text(" ".join(steps), encoding="utf-8")

    @property
    def calls(self) -> list[str]:
        path = self.fake / "calls.txt"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    @property
    def place(self) -> Path:
        return self.root / "runs" / "screening_backfill" / EXPERIMENT

    def state(self, cards: list[CardState]) -> StateStore:
        store = StateStore(self.root / "runs" / "runner" / "state")
        store.save_global(GlobalState(cards=[card.card_id for card in cards]))
        for card in cards:
            store.save_card(card)
        return store

    def prices(self) -> None:
        """設定が指す価格データの版の、空の足のファイル（中身は開かれない）。"""
        text = (self.root / "configs" / "experiments" / f"{EXPERIMENT}.yaml").read_text()
        for word in text.replace('"', " ").split():
            if len(word) == 64 and set(word) <= set("0123456789abcdef"):
                directory = self.root / "data" / "snapshots" / word / "x"
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "bars.parquet").write_bytes(b"")

    def ledger(self, rows: list[object]) -> None:
        path = self.root / "research" / "trial_ledger.jsonl"
        lines = [row if isinstance(row, bytes) else json.dumps(row).encode() for row in rows]
        path.write_bytes(b"\n".join([*lines, b""]))

    def _nap(self, _seconds: float) -> None:
        self.naps += 1
        if self.naps > 5:
            raise AssertionError("待ち続けた")
        self.on_nap()

    def machine(self) -> Machine:
        return Machine(
            command=(sys.executable, str(self.fake / "fake.py")),
            free_memory=lambda: self.memory,
            free_disk=lambda: self.disk,
            now=lambda: "2026-12-22T00:00:00Z",
            say=self.said.append,
            sleep=self._nap,
        )

    def run(self, *more: str) -> int:
        return main(["run", "--repo-root", str(self.root), *more], machine=self.machine())

    def table(
        self, capsys: pytest.CaptureFixture[str], lines: str = "0.5", *more: str
    ) -> tuple[int, str]:
        before = capsys.readouterr()
        self.said.extend([before.out, before.err])
        code = main(["table", "--repo-root", str(self.root), "--lines", lines, *more])
        captured = capsys.readouterr()
        return code, captured.out + captured.err


@pytest.fixture
def bench(template: Path, tmp_path: Path, result: dict[str, Any]) -> Bench:
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    return Bench(root, result)


def _finished(verdict: object, *, version: object = 1, name: object = EXPERIMENT) -> object:
    return {
        "digest": "x",
        "prev": "y",
        "entry": {
            "event": "FINISHED",
            "experiment_name": name,
            "experiment_version": version,
            "verdict": verdict,
        },
    }


# --- 実行する --------------------------------------------------------------------------


def test_a_finished_card_is_screened_once_outside_its_version(bench: Bench) -> None:
    assert bench.run() == 0
    assert bench.calls == ["ok"]
    names = sorted(path.name for path in bench.place.iterdir())
    assert names == ["attempts", "record.json", "screening.json", "screening.md"]
    # 版の保存先には何も作らない（決定 D46-N1）。
    assert not (bench.root / "runs" / "experiments").exists()
    record = json.loads((bench.place / "record.json").read_text(encoding="utf-8"))
    assert (record["state"], record["seconds"], record["max_rss_bytes"]) == ("DONE", 120.0, 2 * GIB)
    # 2 回目は飛ばす。
    assert bench.run() == 0
    assert bench.calls == ["ok"]
    assert any("飛ばす" in text for text in bench.said)


# --- 試行台帳の正本の場所（D71 §7.6） ------------------------------------------------------


@pytest.fixture
def executing(bench: Bench) -> Path:
    """宣言が手元のときの、正本を持つ実行用の worktree。"""
    root = bench.root / ".claude" / "worktrees" / "runner-exec"
    shutil.copytree(bench.root, root, ignore=shutil.ignore_patterns(".claude", "runs"))
    for place in (bench.root, root):
        bench.declare(place, LOCAL)
        (place / "uv.lock").write_text("same", encoding="utf-8")
    return root


@pytest.mark.parametrize("other", ["s3", "local", "unreadable", "lock", "no_worktree"])
def test_an_s3_ledger_never_looks_at_the_executing_worktree(
    bench: Bench, executing: Path, other: str
) -> None:
    """宣言が S3 の間は、実行用の worktree がどんな形でも、今までと同じに動く。"""
    bench.declare(bench.root, S3)
    bench.declare(executing, {"local": LOCAL, "unreadable": "store: ["}.get(other, S3))
    if other == "lock":
        (executing / "uv.lock").write_text("other", encoding="utf-8")
    elif other == "no_worktree":
        shutil.rmtree(executing)
    assert bench.run() == 0
    assert bench.calls == ["ok"] and bench.given("--repo-root") == bench.root
    assert bench.root / "configs" in bench.given("--experiment").parents


def test_a_local_ledger_is_the_one_of_the_executing_worktree(bench: Bench, executing: Path) -> None:
    """設定と台帳は実行用の worktree、結果の保存先は今までどおり。"""
    assert bench.run() == 0
    assert bench.calls == ["ok"] and bench.given("--repo-root") == executing
    assert executing in bench.given("--experiment").parents
    assert bench.place in bench.given("--out").parents and (bench.place / "record.json").is_file()
    assert not (executing / "runs").exists()


@pytest.mark.parametrize("broken", ["no_worktree", "stale_exec", "lock", "text"])
def test_nothing_runs_when_the_lines_would_not_reach_the_original(
    bench: Bench, executing: Path, broken: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if broken == "no_worktree":
        shutil.rmtree(executing)
    elif broken == "stale_exec":
        bench.declare(executing, S3)
    elif broken == "lock":
        (executing / "uv.lock").write_text("other", encoding="utf-8")
    else:
        bench.declare(executing, "store: [")
    assert bench.run() == 1
    error = capsys.readouterr().err
    assert error.startswith("止めた: ") and error.count("\n") == 1
    assert bench.calls == [] and not (bench.place / "record.json").exists()


def test_the_place_is_checked_again_after_waiting(bench: Bench, executing: Path) -> None:
    bench.memory = 0

    def change() -> None:
        bench.memory = 64 * GIB
        (executing / "uv.lock").write_text("other", encoding="utf-8")

    bench.on_nap = change
    assert bench.run() == 1 and bench.calls == []


def test_a_failure_is_retried_once_and_then_counted(bench: Bench) -> None:
    bench.plan("fail", "ok")
    assert bench.run() == 0
    assert bench.calls == ["fail", "ok"]
    assert sorted(path.name for path in (bench.place / "attempts").iterdir()) == ["1", "2"]


@pytest.mark.parametrize("step", ["fail", "broken"])
def test_two_failures_stop_the_card_until_asked(bench: Bench, step: str) -> None:
    bench.plan(step)
    assert bench.run() == 0
    assert bench.run() == 0
    assert bench.calls == [step, step]
    assert not (bench.place / "screening.json").exists()
    bench.plan(step, step, "ok")
    assert bench.run("--retry-failed") == 0
    assert bench.calls[-1] == "ok"


def test_a_card_over_the_time_limit_fails(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(execute, "screening_estimate_seconds", lambda _trials: 1)
    bench.plan("hang")
    assert bench.run() == 0
    assert bench.calls == ["hang", "hang"]
    assert any("2 回失敗" in text for text in bench.said)


@pytest.mark.parametrize(
    "body",
    [b"", b"{", b"\xff", b"[]", pytest.param(b"[" * 200_000, id="nested"),
     b'{"schema": "screening-backfill/v1"}',
     b'{"schema": "screening-backfill/v1", "state": ["DONE"], "attempt": 1, "failures": 0}',
     b'{"schema": "screening-backfill/v1", "state": "DONE", "attempt": 1, "failures": 0}',
     b'{"schema": "screening-backfill/v1", "state": "RETRY", "attempt": "1", "failures": 0}'],
)  # fmt: skip
def test_a_broken_record_is_run_again_in_a_new_place(bench: Bench, body: bytes) -> None:
    assert bench.run() == 0
    (bench.place / "record.json").write_bytes(body)
    assert bench.run() == 0
    assert bench.calls == ["ok", "ok"]
    assert sorted(path.name for path in (bench.place / "attempts").iterdir()) == ["1", "2"]


def test_a_changed_result_is_run_again(bench: Bench) -> None:
    assert bench.run() == 0
    (bench.place / "screening.json").write_text("{}", encoding="utf-8")
    assert bench.run() == 0
    assert bench.calls == ["ok", "ok"]


def test_a_card_the_runner_already_screened_is_skipped(
    bench: Bench, result: dict[str, Any]
) -> None:
    place = bench.root / "runs" / "experiments" / EXPERIMENT / "v1" / "screening"
    place.mkdir(parents=True)
    (place / "screening.json").write_text(json.dumps(result), encoding="utf-8")
    assert bench.run() == 0
    assert bench.calls == []


# --- 相手選びと設定の検査 -----------------------------------------------------------------


def _config(bench: Bench) -> Path:
    return bench.root / "configs" / "experiments" / f"{EXPERIMENT}.yaml"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (None, "版 1 の実験設定が無い"),
        (b"", "版 1 の実験設定を読めない"),
        (b"\xff\xfe", "版 1 の実験設定を読めない"),
        (b"a: [", "版 1 の実験設定を読めない"),
        (b"- 1\n", "版 1 の実験設定を読めない"),
        (b"schema_version: 2\nid: 3\n", "版 1 の実験設定を読めない"),
    ],
)
def test_an_unreadable_setting_is_counted_not_run(
    bench: Bench, capsys: pytest.CaptureFixture[str], body: bytes | None, reason: str
) -> None:
    if body is None:
        _config(bench).unlink()
    else:
        _config(bench).write_bytes(body)
    assert bench.run() == 0
    assert bench.calls == [] and any(reason in text for text in bench.said)
    code, text = bench.table(capsys)
    assert code == 0 and f"- 当てられない: {reason} 1 枚" in text


@pytest.mark.parametrize("body", [b"", b"\xff", b"a: [", b"schema_version: 3\n", b"[]"])
def test_an_unreadable_card_is_counted_not_run(
    bench: Bench, capsys: pytest.CaptureFixture[str], body: bytes
) -> None:
    done = bench.root / "research" / "hypotheses" / "done"
    (done / f"{CARD.card_id}.yaml").write_bytes(body)
    assert bench.run() == 0
    assert bench.calls == []
    code, text = bench.table(capsys)
    assert code == 0 and "- 当てられない: カードのファイルを読めない 1 枚" in text


@pytest.mark.parametrize("left", ["nothing", "manifest", "a file"])
def test_missing_prices_are_counted_not_run(
    bench: Bench, capsys: pytest.CaptureFixture[str], left: str
) -> None:
    root = bench.root / "data" / "snapshots"
    for path in list(root.rglob("bars.parquet")):
        path.unlink()
        if left == "manifest":
            (path.parent / "manifest.json").write_bytes(b"{")
    if left != "manifest":
        shutil.rmtree(root)
    if left == "a file":
        root.write_bytes(b"\xff")
    assert bench.run() == 0
    assert bench.calls == [] and any("価格データが手元に無い" in text for text in bench.said)
    code, text = bench.table(capsys)
    assert code == 0 and "- 当てられない: 価格データが手元に無い 1 枚" in text
    assert "まだ当てていない 0 枚" in text


def test_a_result_stays_in_the_table_after_the_prices_are_gone(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench.run() == 0
    shutil.rmtree(bench.root / "data")
    code, text = bench.table(capsys)
    assert code == 0 and "表に入れた 1 枚、当てられない 0 枚" in text


def test_the_table_looks_at_the_given_prices(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    other = bench.root / "elsewhere"
    (bench.root / "data" / "snapshots").rename(other)
    code, text = bench.table(capsys, "0.5", "--snapshots", str(other))
    assert code == 0 and "まだ当てていない 1 枚" in text


def test_a_result_with_an_unreadable_setting_is_counted_apart(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench.run() == 0
    _config(bench).write_bytes(b"a: [")
    code, text = bench.table(capsys)
    assert code == 0 and "- 当てられない: 版 1 の実験設定を読めない 1 枚" in text


@pytest.mark.parametrize("step", ["ok", "fail", "no config", "bad card", "bad state"])
def test_no_output_names_a_card(
    bench: Bench, capsys: pytest.CaptureFixture[str], step: str
) -> None:
    done = bench.root / "research" / "hypotheses" / "done" / f"{CARD.card_id}.yaml"
    if step == "no config":
        _config(bench).unlink()
    elif step == "bad card":
        done.write_bytes(b"a: [")
    elif step == "bad state":
        bench.state([_card("C4")]).card_path("h-20261201-x").write_bytes(b"{")
    else:
        bench.plan(step)
    bench.run()
    bench.run()
    _, table = bench.table(capsys)
    shown = "\n".join([*bench.said, table])
    for word in (CARD.card_id, EXPERIMENT, "h-20261201-x"):
        assert word not in shown
    if step in ("ok", "fail"):
        assert "1 / 1 枚目: 実行する" in bench.said


def test_another_period_is_not_run(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.ops.screening_backfill import cards

    other = Interval(UtcTime.parse("2018-01-01T00:00:00Z"), UtcTime.parse("2019-01-01T00:00:00Z"))
    monkeypatch.setattr(cards, "screening_period", lambda _folds: other)
    assert bench.run() == 0
    assert bench.calls == [] and any(
        "事前スクリーニングの期間が違う" in text for text in bench.said
    )


def test_no_finished_cards_is_not_an_error(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(bench.root / "research" / "hypotheses")
    assert bench.run() == 0
    code, text = bench.table(capsys)
    assert code == 0 and "終わったカード: 0 枚" in text


# --- 始める前の検査 -----------------------------------------------------------------------


def _card(phase: str, **fields: Any) -> CardState:
    card = CardState(
        card_id="h-20261201-x", mouth="human", symbol="USDJPY", experiment="c_x", phase=phase
    )
    for key, value in fields.items():
        setattr(card, key, value)
    return card


@pytest.mark.parametrize(
    "card",
    [
        _card("C4", run={"launched_at": "2026-12-01T00:00:00Z", "slots": 1}),
        _card("CS2", procs={"screening": {"slots": 1}}),
        _card("C9", procs={"reproduce": {"slots": 2}}),
    ],
)
def test_it_waits_while_the_runner_computes(bench: Bench, card: CardState) -> None:
    bench.state([card])
    bench.on_nap = lambda: (bench.state([]), None)[1]
    assert bench.run() == 0
    assert bench.naps == 1 and bench.calls == ["ok"]
    assert "待つ: Voyager Research Engine が Mac で計算している" in bench.said


def test_it_waits_for_memory_and_disk(bench: Bench) -> None:
    bench.memory, bench.disk = 7 * GIB, 10 * GIB

    def grow() -> None:
        if bench.memory < 8 * GIB:
            bench.memory = 9 * GIB
        else:
            bench.disk = 500 * GIB

    bench.on_nap = grow
    assert bench.run() == 0
    assert bench.naps == 2 and bench.calls == ["ok"]


@pytest.mark.parametrize(
    "body",
    [None, b"", b"{", b"[]", b"\xff", b'{"cards": 3}', pytest.param(b"[" * 200_000, id="nested")],
)
def test_an_unreadable_runner_state_stops_with_one_line(
    bench: Bench, capsys: pytest.CaptureFixture[str], body: bytes | None
) -> None:
    path = bench.root / "runs" / "runner" / "state" / "global.json"
    path.unlink()
    if body is not None:
        path.write_bytes(body)
    assert bench.run() == 1
    assert bench.calls == []
    error = capsys.readouterr().err
    assert error.startswith("止めた: Voyager Research Engine の状態") and error.count("\n") == 1


@pytest.mark.parametrize("body", [None, b"{", b"[]", b'{"card_id": "h-20261201-x"}'])
def test_an_unreadable_card_state_stops(bench: Bench, body: bytes | None) -> None:
    store = bench.state([_card("C4")])
    path = store.card_path("h-20261201-x")
    path.unlink()
    if body is not None:
        path.write_bytes(body)
    assert bench.run() == 1
    assert bench.calls == []


def test_two_at_once_are_refused(bench: Bench, capsys: pytest.CaptureFixture[str]) -> None:
    lock = bench.root / "runs" / "screening_backfill" / ".lock"
    lock.parent.mkdir(parents=True)
    with lock.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert bench.run() == 1
    assert "もう動いている" in capsys.readouterr().err
    assert bench.calls == []


def test_a_stop_from_outside_keeps_the_records(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.memory = 0
    bench.on_nap = lambda: os.kill(os.getpid(), signal.SIGTERM)
    assert bench.run() == 130
    assert "続きから" in capsys.readouterr().err
    bench.memory = 64 * GIB
    assert bench.run() == 0


# --- 件数の表 --------------------------------------------------------------------------


def _cells(text: str, title: str, label: str) -> list[str]:
    row = next(line for line in text.splitlines() if line.startswith(f"| {title} | {label} |"))
    return [cell.strip() for cell in row.strip("|").split("|")][2:]


def _rank(data: dict[str, Any], value: str) -> dict[str, Any]:
    copied: dict[str, Any] = json.loads(json.dumps(data))
    for trial in copied["trials"]:
        for horizon in trial["horizons"]:
            if horizon["rank_r"] is not None:
                horizon["rank_r"] = value
    return copied


@pytest.mark.parametrize(
    ("rank", "label"), [("0.25", "落ちる"), ("0.250001", "通る")]
)  # 線ちょうどは落ちる側（決定 D46-I8）
def test_the_table_counts_cards_by_line_and_verdict(
    bench: Bench,
    capsys: pytest.CaptureFixture[str],
    result: dict[str, Any],
    rank: str,
    label: str,
) -> None:
    (bench.fake / "result.json").write_text(json.dumps(_rank(result, rank)), encoding="utf-8")
    assert bench.run() == 0
    # 版 2 の行・ほかの実験の行は使わず、版 1 の最新の結末を使う。
    bench.ledger(
        [
            _finished("MEETS_STANDARD"),
            _finished("BELOW_STANDARD"),
            _finished("MEETS_STANDARD", version=2),
            _finished("MEETS_STANDARD", name="c_other"),
        ]
    )
    code, text = bench.table(capsys, "0.25")
    assert code == 0
    assert _cells(text, "合計", label) == ["0", "1", "0", "0", "0", "1"]
    assert sum(int(_cells(text, "合計", name)[-1]) for name in ("落ちる", "通る")) == 1
    assert sum(line.startswith("| 版 ") for line in text.splitlines()) == 4
    assert "中央値 2.0 分" in text and "2.0 GiB" in text
    # 「満たす」のほかの列は、候補の組を実行していない版では決め方が違う（D68 §3.3 の注記）。
    assert "「満たす」のほかの判定は、版によって決め方が少し違う（" in text


def test_the_table_shows_no_names_and_no_values(
    bench: Bench, capsys: pytest.CaptureFixture[str], result: dict[str, Any]
) -> None:
    marked = _rank(result, "0.314159")
    (bench.fake / "result.json").write_text(json.dumps(marked), encoding="utf-8")
    assert bench.run() == 0
    code, text = bench.table(capsys)
    assert code == 0
    for word in ("0.314159", CARD.card_id, EXPERIMENT, "SECRET", CARD.symbol):
        assert word not in text


@pytest.mark.parametrize(
    ("rows", "broken"),
    [
        ([], 0),
        pytest.param([b"{", b"\xff", b"[]", b"3", b"[" * 200_000], 5, id="unreadable"),
        ([_finished(None)], 0),
        ([_finished(["MEETS_STANDARD"])], 0),
        ([_finished("NEW_WORD")], 0),
        ([_finished("MEETS_STANDARD", version="1")], 1),
        ([_finished("MEETS_STANDARD", version=True)], 1),
        ([_finished("MEETS_STANDARD", name=None)], 1),
        ([{"entry": 3}], 1),
    ],
)
def test_a_missing_or_malformed_ledger_row_is_no_verdict(
    bench: Bench, capsys: pytest.CaptureFixture[str], rows: list[object], broken: int
) -> None:
    assert bench.run() == 0
    bench.ledger(rows)
    code, text = bench.table(capsys)
    assert code == 0
    totals = [_cells(text, "合計", name) for name in ("落ちる", "通る")]
    assert sum(int(cells[4]) for cells in totals) == 1
    assert (f"読めない行: {broken} 行" in text) == bool(broken)


def _no_values(result: dict[str, Any]) -> dict[str, Any]:
    empty = unavailable_screening(
        replace(sm.meta(), experiment_name=EXPERIMENT), rejected_trials=(), reason="SECRET-REASON"
    )
    data: dict[str, Any] = json.loads(screening_json_bytes(empty))
    return data | {"period": result["period"]}


@pytest.mark.parametrize(
    ("verdict", "column"),
    [("MEETS_STANDARD", 0), ("BELOW_STANDARD", 1), (None, 4), (["x"], 4)],
)
def test_a_result_without_values_has_its_own_row(
    bench: Bench,
    capsys: pytest.CaptureFixture[str],
    result: dict[str, Any],
    verdict: object,
    column: int,
) -> None:
    (bench.fake / "result.json").write_text(json.dumps(_no_values(result)), encoding="utf-8")
    assert bench.run() == 0
    bench.ledger([_finished(verdict)])
    code, text = bench.table(capsys, "0.1,0.9")
    assert code == 0 and "SECRET-REASON" not in text
    assert "表に入れた 1 枚、当てられない 0 枚" in text and "- 当てられない" not in text
    expected = ["1" if index in (column, 5) else "0" for index in range(6)]
    # どの候補の線でも同じ枚数で、版ごとの行と合計の行の両方に出る。
    rows = [line for line in text.splitlines() if "| 値を出せない |" in line]
    assert len(rows) == 4
    assert all([c.strip() for c in row.strip("|").split("|")][2:] == expected for row in rows)
    # 3 つの分類の枚数には混ざらない。
    for label in ("落ちる", "通る", "判定できない（件数が少ない）"):
        assert _cells(text, "合計", label) == ["0"] * 6


def test_a_screened_card_is_not_in_the_row_without_values(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench.run() == 0
    _, text = bench.table(capsys)
    assert _cells(text, "合計", "値を出せない") == ["0"] * 6


@pytest.mark.parametrize(
    "changed",
    [
        {"status": "UNAVAILABLE", "period": None},
        {"status": "UNAVAILABLE", "experiment_name": None},
        {"status": "UNAVAILABLE", "experiment_version": 2},
        {"status": None},
        {"status": "AVAILABLE"},
    ],
)
def test_a_malformed_result_without_values_is_a_failure(
    bench: Bench,
    capsys: pytest.CaptureFixture[str],
    result: dict[str, Any],
    changed: dict[str, Any],
) -> None:
    data = _no_values(result) | changed
    (bench.fake / "result.json").write_text(json.dumps(data), encoding="utf-8")
    assert bench.run() == 0
    code, text = bench.table(capsys)
    assert code == 0 and "- 当てられない: 事前スクリーニングが 2 回失敗した 1 枚" in text
    assert _cells(text, "合計", "値を出せない") == ["0"] * 6


def test_a_broken_result_is_not_counted_as_screened(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench.run() == 0
    (bench.place / "screening.json").write_bytes(b"[" * 200_000)
    code, text = bench.table(capsys)
    assert code == 0 and "まだ当てていない 1 枚" in text


def test_a_missing_ledger_stops_with_one_line(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    (bench.root / "research" / "trial_ledger.jsonl").unlink()
    code, text = bench.table(capsys)
    assert code == 1 and text.count("\n") == 1


@pytest.mark.parametrize(
    "lines", ["", "x", "0", "1", "NaN", "-0.1", "0.2,,0.3", "0.2,0.20", "1e999"]
)
def test_a_malformed_line_is_a_usage_error(
    bench: Bench, capsys: pytest.CaptureFixture[str], lines: str
) -> None:
    code, text = bench.table(capsys, lines)
    assert code == 2 and text.count("\n") == 1


@pytest.mark.parametrize("argv", [[], ["other"], ["table"], ["run", "--nope"]])
def test_wrong_arguments_are_a_usage_error(argv: list[str]) -> None:
    assert main(argv) == 2


def test_the_real_command_starts(tmp_path: Path) -> None:
    command = [*execute.COMMAND, "experiment", "screen", "--help"]
    log = tmp_path / "output.log"
    assert execute.run_limited(command, cwd=tmp_path, log=log, limit=120) == 0
    text = log.read_text(encoding="utf-8")
    for option in ("--experiment", "--snapshots", "--out", "--card", "--attempt", "--launch-id"):
        assert option in text


def test_the_verdict_words_are_the_ledger_words() -> None:
    words = {word for word, _ in VERDICT_LABELS}
    assert words == {item.value for item in SearchVerdict} - {"MET_IN_MECHANISM_CHECK"}
