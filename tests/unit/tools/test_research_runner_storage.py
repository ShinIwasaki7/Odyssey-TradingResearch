"""研究が使うディスクの量の目安の知らせ（D70 §3.2 の 6・§3.3、仮決定 6）のテスト。

人工の世界と一時ディレクトリだけを使う。目安は小さい人工の値に差し替える（大きさの測り方は実物）。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.research_runner import START, FakeIssue, Rig, make_rig
from tools.ops.hypothesis_cards.repo import OverlayView, ToolFailure
from tools.ops.research_runner import runner as runner_module
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.ops.research_runner.storage import (
    STORAGE_PATH,
    StorageLimits,
    StorageUsage,
    allocated_bytes,
    load_usage,
    measure,
    save_usage,
    storage_limits,
)
from tools.ops.research_runner.texts import (
    NOTICE_LABEL,
    STORAGE_CONFIG_NOTICE_TITLE,
    STORAGE_NOTICE_TITLE,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

GB = 1000**3
REPO = Path(__file__).resolve().parents[3]
CONFIG = (
    b"schema_version: 1\ntotal_gb: 150\nrun_details_gb: 50\n"
    b"version_dirs: 4000\nmeasure_seconds: 120\n"
)


def _hex(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def _put(path: Path, size: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


# --- 設定 ---------------------------------------------------------------------------------------


def test_the_shipped_settings_are_the_approved_values() -> None:
    assert storage_limits((REPO / STORAGE_PATH).read_bytes()) == StorageLimits(
        150 * GB, 50 * GB, 4000, 120
    )


def _config(**changes: str | None) -> str:
    """設定の人工の文（`None` の項目は書かない）。"""
    names = ("total_gb", "run_details_gb", "version_dirs", "measure_seconds")
    values = {"schema_version": "1", **dict.fromkeys(names, "1"), **changes}
    return "".join(f"{key}: {value}\n" for key, value in values.items() if value is not None)


@pytest.mark.parametrize(
    "text",
    [
        "schema_version: 1\n",
        _config(schema_version="2"),
        _config(extra="1"),
        _config(measure_seconds=None),
        _config(total_gb="0"),
        _config(measure_seconds="0"),
        _config(total_gb="true"),
        _config(total_gb="1.5"),
        _config(schema_version="true"),
        _config(total_gb="9" * 400),
        _config(total_gb="9" * 5000),
        _config(total_gb="null"),
        _config(total_gb="[1]"),
        _config(total_gb="2026-02-31"),
        "[" * 5000,
        "? [1]\n: 1\n",
        "\x00",
        "",
        "- 1\n",
    ],
)
def test_broken_settings_fail_loudly(text: str) -> None:
    """どの形の違いも `ToolFailure` になる（YAML の読み取りが別の型の例外を出す物を含む）。"""
    with pytest.raises(ToolFailure):
        storage_limits(text.encode("utf-8"))


def test_settings_that_are_not_utf8_fail_loudly() -> None:
    with pytest.raises(ToolFailure):
        storage_limits(b"\xff\xfe")


# --- 測り方 -------------------------------------------------------------------------------------


def test_allocated_bytes_counts_disk_blocks_once_and_never_follows_links(tmp_path: Path) -> None:
    outside = _put(tmp_path / "outside" / "big.bin", 1_000_000)
    root = tmp_path / "root"
    first = _put(root / "a" / "one.bin", 100_000)
    alone = allocated_bytes(root)
    assert first.stat().st_blocks * 512 <= alone < 1_000_000
    os.link(first, root / "a" / "same.bin")  # ハードリンクは 1 回だけ数える
    (root / "link").symlink_to(outside)
    assert allocated_bytes(root) - alone < 100_000


def test_measure_separates_kept_runs_from_ongoing_ones(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _put(runs / _hex("kept") / "t.bin", 300_000)
    _put(runs / _hex("active") / "t.bin", 600_000)
    _put(runs / "viewer" / "index.html", 600_000)
    for name in ("v1", "v2", "notes"):
        _put(runs / "experiments" / "c_one" / name / "record.json")
    usage = measure(tmp_path, day="2026-11-24", active={_hex("active")}, limit_seconds=60)
    assert usage.total is not None and usage.total >= 1_500_000
    assert usage.run_details is not None and 300_000 <= usage.run_details < 600_000
    assert usage.version_dirs == 2


def test_what_cannot_be_measured_is_none_not_small(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`runs/` がリンク・読めないフォルダがある・進行中の run が分からない、は「測れない」。"""
    _put(tmp_path / "elsewhere" / "experiments" / "c" / "v1" / "r.json")
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "runs").symlink_to(tmp_path / "elsewhere")
    usage = measure(tmp_path / "repo", day="d", active=set(), limit_seconds=60)
    assert usage == StorageUsage("d", None, None, None)
    plain = tmp_path / "plain"
    _put(plain / "runs" / _hex("a") / "t.bin")
    assert measure(plain, day="d", active=None, limit_seconds=60).run_details is None
    original = os.listdir

    def refused(path: Path) -> list[str]:
        if Path(path).name == _hex("a"):
            raise PermissionError("試験: 読めない")
        return original(path)

    monkeypatch.setattr(os, "listdir", refused)
    usage = measure(plain, day="d", active=set(), limit_seconds=60)
    assert usage.total is None and usage.run_details is None and usage.version_dirs == 0


def test_a_very_deep_folder_is_measured(tmp_path: Path) -> None:
    """深い入れ子でも、再帰の上限に当たらない。"""
    here = tmp_path / "deep"
    here.mkdir()
    before = os.getcwd()
    try:
        os.chdir(here)
        for _ in range(300):
            os.mkdir("d")
            os.chdir("d")
    finally:
        os.chdir(before)
    assert allocated_bytes(here) >= 0


def test_measuring_stops_at_the_time_limit(tmp_path: Path) -> None:
    """全部の項目を合わせて上限を超えたら、やめる。終わった項目の値は残り、終わらなかった項目は
    小さい値ではなく「測れない（時間切れ）」になる。"""
    _put(tmp_path / "runs" / "experiments" / "c" / "v1" / "r.json")
    for number in range(50):
        _put(tmp_path / "runs" / _hex("a") / f"{number}.bin")
    ticks = {"now": 0.0}

    def clock() -> float:
        ticks["now"] += 1.0
        return ticks["now"]

    usage = measure(tmp_path, day="d", active=set(), limit_seconds=20, clock=clock)
    assert usage == StorageUsage("d", None, None, 1, ("run_details", "total"))
    assert ticks["now"] < 30  # 超えた後は、たどり続けない


def test_a_broken_usage_file_is_measured_again(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    assert load_usage(path) is None
    whole = '{"day": "d", "total": "1", "run_details": 1, "version_dirs": 1, "timed_out": []}'
    for text in ("{", "[]", '{"day": "d"}', whole):
        path.write_text(text, encoding="utf-8")
        assert load_usage(path) is None
    usage = StorageUsage("d", None, None, 3, ("run_details", "total"))
    save_usage(path, usage)
    assert load_usage(path) == usage


# --- 知らせ（1 歩を通す） -----------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    rig = make_rig(tmp_path)
    rig.world.put_on_main({STORAGE_PATH: CONFIG})
    return rig


def _measured(
    monkeypatch: pytest.MonkeyPatch, *values: tuple[int | None, int | None, int | None]
) -> list[str]:
    """測った値を、呼ばれた順に `values` に差し替える（最後の値をくり返す）。測った日を返す。"""
    days: list[str] = []

    def fake(
        repo: Path, *, day: str, active: object, limit_seconds: float, **_: object
    ) -> StorageUsage:
        assert limit_seconds == 120
        days.append(day)
        return StorageUsage(day, *values[min(len(days), len(values)) - 1])

    monkeypatch.setattr(runner_module, "measure", fake)
    return days


def _issues(rig: Rig, title: str = STORAGE_NOTICE_TITLE) -> list[FakeIssue]:
    return [issue for issue in rig.world.issues.values() if issue.title == title]


def _lines(issue: FakeIssue) -> list[str]:
    bodies = [issue.body, *(comment.body for comment in issue.comments)]
    return [line for body in bodies for line in body.splitlines() if line.startswith("- ")]


def test_at_the_limit_there_is_no_notice(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    days = _measured(monkeypatch, (150 * GB, 50 * GB, 4000))
    rig.step()
    assert len(days) == 1 and _issues(rig) == []


def test_over_the_limit_writes_one_line_per_item_and_stops_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """超えた項目ごとに 1 行。止まりを立てず、何も消さない。同じ日は測り直さず、次の日も超えた
    ままなら書き足さない。"""
    detail = _put(rig.world.repo / "runs" / _hex("kept") / "t.bin")
    days = _measured(monkeypatch, (150 * GB + GB, 51 * GB, 4001))
    rig.step()
    (issue,) = _issues(rig)
    lines = _lines(issue)
    assert issue.label == NOTICE_LABEL and len(lines) == 3
    assert "研究全体の大きさが目安を超えた: 151.0 GB（目安 150.0 GB）" in lines[0]
    assert "残している run の詳細の大きさが目安を超えた: 51.0 GB（目安 50.0 GB）" in lines[1]
    assert "版のディレクトリの数が目安を超えた: 4,001 個（目安 4,000 個）" in lines[2]
    assert rig.state()["reasons"] == [] and detail.exists()
    assert not list(rig.paths.deleted_dir.glob("*.jsonl"))
    rig.step()
    assert len(days) == 1
    rig.step(minutes=24 * 60)
    assert len(days) == 2 and len(_lines(issue)) == 3 and len(_issues(rig)) == 1


def test_going_back_under_and_over_again_writes_a_new_line(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _measured(monkeypatch, (151 * GB, 1, 1), (1, 1, 1), (152 * GB, 1, 1))
    for _ in range(3):
        rig.step(minutes=24 * 60)
    (issue,) = _issues(rig)
    assert [line.split("（")[0] for line in _lines(issue)] == [
        "- 研究全体の大きさが目安を超えた: 151.0 GB",
        "- 研究全体の大きさが目安を超えた: 152.0 GB",
    ]


def test_what_could_not_be_measured_is_told_and_not_read_as_under(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """測れなかった項目は「測れなかった」と 1 行書く。超えたままの項目が一度測れなくても、戻ったとは
    読まない（次に測れて超えていても書き足さない）。"""
    _measured(monkeypatch, (151 * GB, 1, 1), (None, 1, 1), (151 * GB, 1, 1))
    for _ in range(3):
        rig.step(minutes=24 * 60)
    (issue,) = _issues(rig)
    lines = _lines(issue)
    assert len(lines) == 2
    assert lines[1].startswith("- 研究全体の大きさを測れなかった（目安 150.0 GB）")


def test_a_notice_that_could_not_be_written_is_retried_without_measuring(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    days = _measured(monkeypatch, (151 * GB, 1, 1))
    create = rig.github.create_issue
    down = {"on": True}

    def flaky(*, title: str, body: str, label: str) -> int:
        if down["on"]:
            raise ToolFailure("試験: GitHub に届かない")
        return create(title=title, body=body, label=label)

    monkeypatch.setattr(rig.github, "create_issue", flaky)
    notes = rig.step()
    assert any("GitHub に届かない" in note for note in notes) and _issues(rig) == []
    down["on"] = False
    rig.step()
    assert len(days) == 1 and len(_issues(rig)) == 1


def test_a_time_out_is_one_line_and_is_told_once_while_it_lasts(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = ("run_details", "total")
    values = iter([late, late, (), late])

    def fake(repo: Path, *, day: str, **_: object) -> StorageUsage:
        names = next(values)
        value = None if names else 1
        return StorageUsage(day, value, value, 1, names)

    monkeypatch.setattr(runner_module, "measure", fake)
    for expected in (1, 1, 1, 2):
        rig.step(minutes=24 * 60)
        (issue,) = _issues(rig)
        assert len(_lines(issue)) == expected
    assert _lines(issue)[0].startswith(
        "- 研究全体の大きさ・残している run の詳細の大きさを測れなかった（時間切れ。上限 120 秒）・"
    )
    assert rig.state()["reasons"] == []


def test_broken_settings_are_told_once_and_stop_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """設定の形が違うと、測らずに、答えの要らない知らせの issue に 1 行書く。同じ中身が続く間は 1 回
    だけ。直れば次の 1 歩から測り、また違えば新しく 1 行書く。"""
    days = _measured(monkeypatch, (1, 1, 1))
    broken = CONFIG.replace(b"150", b"many")
    rig.world.put_on_main({STORAGE_PATH: broken})
    for _ in range(2):
        rig.step()
    (issue,) = _issues(rig, STORAGE_CONFIG_NOTICE_TITLE)
    assert issue.label == NOTICE_LABEL and len(_lines(issue)) == 1
    assert "total_gb が 1〜1,000,000,000 の整数でない" in _lines(issue)[0]
    assert days == [] and rig.state()["reasons"] == []
    rig.world.put_on_main({STORAGE_PATH: CONFIG})
    rig.step()
    assert len(days) == 1
    rig.world.put_on_main({STORAGE_PATH: broken})
    rig.step()
    assert len(_lines(issue)) == 2


@pytest.mark.parametrize("target", ["usage", "notices"])
def test_a_full_disk_waits_without_ending_the_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    """測った値か知らせの記録を書けない（空きが無いなど）1 歩は、知らせずに 1 歩を終え、書けるように
    なった後の 1 歩でやり直す。"""
    if target == "usage":
        _measured(monkeypatch, (152 * GB, 1, 1))
    else:
        _measured(monkeypatch, (151 * GB, 1, 1), (1, 1, 1), (152 * GB, 1, 1))
        rig.step()  # 1 行目を書いた後、目安の下に戻った記録を書けない
    full = {"on": True}

    def refuse(original: Any) -> Any:
        def write(path: Path, *args: Any) -> None:
            if full["on"]:
                raise OSError(28, "試験: 空きが無い")
            original(path, *args)

        return write

    name = "save_usage" if target == "usage" else "write_json"
    monkeypatch.setattr(runner_module, name, refuse(getattr(runner_module, name)))
    notes = rig.step(minutes=24 * 60)
    assert any("次の 1 歩でやり直す" in note for note in notes)
    full["on"] = False
    rig.step()
    rig.step(minutes=24 * 60)
    (issue,) = _issues(rig)
    assert "152.0 GB" in _lines(issue)[-1]


def test_without_settings_nothing_is_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(tmp_path)
    days = _measured(monkeypatch, (151 * GB, 1, 1))
    original = OverlayView.read

    def absent(self: OverlayView, path: str) -> bytes | None:
        return None if path == STORAGE_PATH else original(self, path)

    monkeypatch.setattr(OverlayView, "read", absent)
    rig.step()
    assert days == [] and _issues(rig) == [] and not rig.paths.storage_usage_path.exists()


def test_a_real_measurement_counts_only_kept_runs(rig: Rig) -> None:
    """差し替えなしで 1 歩を通す: 進行中のカードの版だけが使う run は数えず、ほかの版も使う run と、
    どの版の記録にも無い run（失敗した版など）は数える。"""
    card = CardState(
        card_id="h-20261125-ongoing",
        mouth="human",
        phase="C7",
        taken_at=format_time(START),
        experiment="c_ongoing",
        version=1,
    )
    store = StateStore(rig.paths.state_dir)
    store.save_card(card)
    store.save_global(
        GlobalState(boot_id="boot-1", cards=[card.card_id], weekly_last_week="2026-11-23")
    )
    mine, shared, failed = _hex("mine"), _hex("shared"), _hex("failed")
    ids = {
        str(rig.paths.version_dir("c_ongoing", 1)): (mine, shared),
        str(rig.paths.version_dir("c_hand_run", 1)): (shared,),
    }

    def run_ids(version_dir: Path) -> tuple[str, ...]:
        return ids.get(str(version_dir), ())

    rig.evaluation.run_ids = run_ids  # type: ignore[method-assign]
    for name in ids:
        _put(Path(name) / "record.json")
    for run_id in (mine, shared, failed):
        _put(rig.world.repo / "runs" / run_id / "t.bin", 200_000)
    rig.workers.hold.update({"analyst_change"})
    rig.step()
    usage = load_usage(rig.paths.storage_usage_path)
    assert usage is not None and usage.total is not None and usage.total >= 600_000
    assert usage.run_details is not None and 400_000 <= usage.run_details < 600_000
    assert usage.version_dirs == 2
    assert _issues(rig) == []
