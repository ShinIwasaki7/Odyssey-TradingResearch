"""実行の包み（tools/ops/run_experiment.py。D14 §2.3.1）のテスト。

`experiment run` と研究の画面の道具は、偽物のコマンド（小さな Python の 1 行）に差し替える。
実データ・snapshot・成績には触れない。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.unit import test_trade_charts as tct
from tools.ops import run_experiment as re_mod

EXPERIMENT = "configs/experiments/synthetic.yaml"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    worktree = tmp_path / "worktree"
    (worktree / "configs" / "experiments").mkdir(parents=True)
    (worktree / "research").mkdir()
    (worktree / "research" / "trial_ledger.jsonl").write_text('{"a": 1}\n{"b": 2}\n')
    (worktree / "uv.lock").write_text("lock\n")
    (worktree / EXPERIMENT).write_text("schema_version: 2\nid: synthetic\nversion: 3\n")
    repo.mkdir()
    return repo, worktree


def _args(repo: Path, worktree: Path, *extra: str) -> list[str]:
    return ["--experiment", EXPERIMENT, "--repo", str(repo), "--worktree", str(worktree), *extra]


def _version_dir(repo: Path) -> Path:
    return repo / "runs" / "experiments" / "synthetic" / "v3"


def _fake(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, run_exit: int, viewer_exit: int
) -> Path:
    marker = tmp_path / "viewer_called"
    monkeypatch.setattr(
        re_mod,
        "build_run_command",
        lambda plan: _py(f"import sys; print('run output'); sys.exit({run_exit})"),
    )
    # 包みは図の段を呼ばない（D41 §5 の 2）。呼べば試験が落ちる形にする。
    monkeypatch.setattr(re_mod, "build_charts_command", _charts_must_not_run)
    # 画面の道具は、走った時点で `charts/` があったか（図の段が走ったか）を印に書く。
    monkeypatch.setattr(
        re_mod,
        "build_viewer_command",
        lambda plan: _py(
            f"import os, sys; open({str(marker)!r}, 'w').write("
            f"str(os.path.exists({str(plan.version_dir / 'charts')!r})));"
            f" print('viewer out'); print('viewer err', file=sys.stderr); sys.exit({viewer_exit})"
        ),
    )
    return marker


def _charts_must_not_run(plan: re_mod.Plan, out: Path) -> list[str]:
    raise AssertionError(f"包みが図の段を呼んだ: {plan.version_dir} {out}")


def test_foreground_writes_every_file_and_returns_run_exit_code(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, worktree = dirs
    marker = _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=0)

    assert re_mod.main(_args(repo, worktree, "--foreground")) == 0

    out = _version_dir(repo)
    assert ISO.match((out / "started_at_utc.txt").read_text().strip())
    assert ISO.match((out / "finished_at_utc.txt").read_text().strip())
    assert (out / "exit_code.txt").read_text() == "0\n"
    assert (out / "console.log").read_text() == "run output\n"
    assert (out / "viewer_exit_code.txt").read_text() == "0\n"
    assert marker.read_text() == "False"  # 図の段は走らない（D41 §5 の 2）
    assert not (out / "charts").exists()
    launch = json.loads((out / "launch.json").read_text())
    assert launch["experiment"] == EXPERIMENT
    assert launch["experiment_version"] == 3
    assert launch["mode"] == "foreground"
    assert isinstance(launch["launcher_pid"], int)
    assert isinstance(launch["run_pid"], int)
    assert launch["ledger_lines_before"] == 2
    assert launch["uv_lock_sha256"] is not None
    assert launch["worktree_commit"] is None  # git の外なので取れない


def test_viewer_runs_even_when_run_fails(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, worktree = dirs
    marker = _fake(monkeypatch, tmp_path, run_exit=1, viewer_exit=0)

    assert re_mod.main(_args(repo, worktree, "--foreground")) == 1

    assert (_version_dir(repo) / "exit_code.txt").read_text() == "1\n"
    assert marker.exists()


def test_viewer_failure_does_not_change_exit_code(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, worktree = dirs
    _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=3)

    assert re_mod.main(_args(repo, worktree, "--foreground")) == 0

    out = _version_dir(repo)
    assert (out / "viewer_exit_code.txt").read_text() == "3\n"
    assert (out / "viewer.log").read_text() == "[stdout]\nviewer out\n[stderr]\nviewer err\n"


def test_refuses_when_launch_json_exists(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, worktree = dirs
    marker = _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=0)
    out = _version_dir(repo)
    out.mkdir(parents=True)
    (out / "launch.json").write_text("{}\n")

    assert re_mod.main(_args(repo, worktree, "--foreground")) == re_mod.EXIT_REFUSED

    assert sorted(path.name for path in out.iterdir()) == ["launch.json"]
    assert (out / "launch.json").read_text() == "{}\n"
    assert not marker.exists()


def test_concurrent_launch_is_refused_while_first_is_preparing(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1 本目が事実を集めている途中（予約の後・書き込みの前）に 2 本目が来ても拒否される。
    repo, worktree = dirs
    args = re_mod._parser().parse_args(_args(repo, worktree))
    plan = re_mod.plan_from_args(args)
    real_facts = re_mod.launch_facts
    refused: list[str] = []

    def facts_with_second_launch(
        plan: re_mod.Plan, started_at: str, *, mode: str
    ) -> dict[str, object]:
        with pytest.raises(re_mod.LaunchError):
            re_mod.prepare(plan, mode="detached")
        refused.append("second")
        return real_facts(plan, started_at, mode=mode)

    monkeypatch.setattr(re_mod, "launch_facts", facts_with_second_launch)

    re_mod.prepare(plan, mode="foreground")

    assert refused == ["second"]
    assert json.loads(plan.launch_path.read_text())["mode"] == "foreground"


@pytest.mark.parametrize(
    "text",
    [
        "schema_version: 2\nversion: 3\n",
        "schema_version: 2\nid: synthetic\n",
        "id: s\nversion: 0\n",
        "id: ../escape\nversion: 1\n",
        "id: /absolute\nversion: 1\n",
    ],
)
def test_refuses_experiment_without_id_or_version(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    repo, worktree = dirs
    _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=0)
    (worktree / EXPERIMENT).write_text(text)

    assert re_mod.main(_args(repo, worktree, "--foreground")) == re_mod.EXIT_REFUSED

    assert not (repo / "runs").exists()


def test_run_that_cannot_start_is_recorded(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, worktree = dirs
    marker = _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=0)
    monkeypatch.setattr(re_mod, "build_run_command", lambda plan: [str(tmp_path / "missing")])

    assert re_mod.main(_args(repo, worktree, "--foreground")) == re_mod.EXIT_NOT_STARTED

    assert (_version_dir(repo) / "exit_code.txt").read_text() == "127\n"
    assert marker.exists()


def test_detached_mode_prepares_and_spawns_child(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, worktree = dirs
    spawned: list[re_mod.Plan] = []

    def fake_spawn(plan: re_mod.Plan) -> int:
        spawned.append(plan)
        return 4321

    monkeypatch.setattr(re_mod, "spawn_child", fake_spawn)

    assert re_mod.main(_args(repo, worktree)) == 0

    out = _version_dir(repo)
    assert [plan.version_dir for plan in spawned] == [out]
    assert json.loads((out / "launch.json").read_text())["mode"] == "detached"
    assert not (out / "exit_code.txt").exists()


def test_spawn_failure_removes_reservation_so_relaunch_works(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, worktree = dirs
    monkeypatch.setattr(re_mod, "child_command", lambda plan: [str(worktree / "missing-python")])

    assert re_mod.main(_args(repo, worktree)) == re_mod.EXIT_REFUSED

    out = _version_dir(repo)
    assert list(out.iterdir()) == []

    monkeypatch.setattr(re_mod, "spawn_child", lambda plan: 4321)
    assert re_mod.main(_args(repo, worktree)) == 0


def test_child_command_uses_absolute_paths(dirs: tuple[Path, Path]) -> None:
    repo, worktree = dirs
    args = re_mod._parser().parse_args(_args(repo, worktree))
    command = re_mod.child_command(re_mod.plan_from_args(args))

    assert command[:3] == [sys.executable, "-m", "tools.ops.run_experiment"]
    assert command[-1] == "--child"
    for flag in ("--repo", "--worktree", "--snapshots"):
        assert Path(command[command.index(flag) + 1]).is_absolute()


def test_child_without_launch_json_is_refused(dirs: tuple[Path, Path]) -> None:
    repo, worktree = dirs

    assert re_mod.main(_args(repo, worktree, "--child")) == re_mod.EXIT_REFUSED


def test_run_command_matches_the_recorded_form(dirs: tuple[Path, Path]) -> None:
    repo, worktree = dirs
    args = re_mod._parser().parse_args(_args(repo, worktree))
    plan = re_mod.plan_from_args(args)

    command = re_mod.build_run_command(plan)

    assert command[:6] == [
        "caffeinate",
        "-i",
        "/usr/bin/time",
        "-l",
        "-o",
        str(plan.version_dir / "time.log"),
    ]
    assert command[6:12] == ["uv", "run", "--frozen", "odyssey-fx", "experiment", "run"]
    assert command[command.index("--snapshots") + 1] == str(repo.resolve() / "data" / "snapshots")
    assert re_mod.build_viewer_command(plan)[-1] == "--open"


# --- 組の走らせ方とプロセスグループ（D26 §3.8 の 1・2、§7 の D14 §2.3.1 の行。PR-B）-----------


def test_variant_mode_defaults_to_parallel_and_is_recorded_in_launch_json(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """包みの既定は並列（D26 §3.8 の 1）。要求した方式を `launch.json` に書く（D26 仮置き 6）。"""
    repo, worktree = dirs
    monkeypatch.setattr(re_mod, "spawn_child", lambda plan: 4321)

    assert re_mod.main(_args(repo, worktree)) == 0

    launch = json.loads((_version_dir(repo) / "launch.json").read_text())
    assert launch["variant_mode"] == "parallel"
    assert launch["command"][-2:] == ["--variant-mode", "parallel"]


def test_serial_variant_mode_is_passed_to_the_run_and_the_child(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, worktree = dirs
    spawned: list[re_mod.Plan] = []

    def fake_spawn(plan: re_mod.Plan) -> int:
        spawned.append(plan)
        return 4321

    monkeypatch.setattr(re_mod, "spawn_child", fake_spawn)

    assert re_mod.main(_args(repo, worktree, "--variant-mode", "serial")) == 0

    launch = json.loads((_version_dir(repo) / "launch.json").read_text())
    assert launch["variant_mode"] == "serial"
    (plan,) = spawned
    assert re_mod.build_run_command(plan)[-2:] == ["--variant-mode", "serial"]
    child = re_mod.child_command(plan)
    assert child[child.index("--variant-mode") + 1] == "serial"


def test_unknown_variant_mode_is_an_argument_error(dirs: tuple[Path, Path]) -> None:
    repo, worktree = dirs
    with pytest.raises(SystemExit) as raised:
        re_mod.main(_args(repo, worktree, "--variant-mode", "fold"))
    assert raised.value.code == 2
    assert not _version_dir(repo).exists()


def test_the_run_leads_its_own_process_group_outside_the_launcher(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`run_pid` は新しいプロセスグループの先頭で、包みはそのグループに居ない（D26 §3.8 の 2）。"""
    repo, worktree = dirs
    _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=0)
    seen = tmp_path / "group.txt"
    monkeypatch.setattr(
        re_mod,
        "build_run_command",
        lambda plan: _py(
            f"import os; open({str(seen)!r}, 'w').write(f'{{os.getpid()}} {{os.getpgrp()}}')"
        ),
    )

    assert re_mod.main(_args(repo, worktree, "--foreground")) == 0

    pid, group = (int(value) for value in seen.read_text().split())
    launch = json.loads((_version_dir(repo) / "launch.json").read_text())
    assert launch["run_pid"] == pid == group
    assert group != os.getpgrp()


# --- トレードの図の段（D30 §5.5、D30-7 (a)。D30 実装 PR 7）---------------------------------
#
# D41 §5 の 2 により、Mac の包みはこの段を呼ばない（下の最初の試験）。段の関数 `refresh_charts` は
# AWS の計算機の側（`tools.cloud.compute_agent.agent`）がまだ呼ぶので、D41 の実装 PR 5 で消すまで
# 関数を直接呼んで試す。
# 材料は図の道具の試験と同じ人工の実験の版（`test_trade_charts.Workspace`。実データ・本物の成績に
# 触れない。D30 の仮置き 15）。図の道具は本物を別のプロセスで呼び、足（snapshot）だけを人工の足に
# 差し替える。

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART_EXPERIMENT = "configs/experiments/synthetic_cross.yaml"
#: 本物の図の道具の `main` を、足だけ人工にして呼ぶ小さな入口（引数は包みが作ったものをそのまま）。
CHARTS_ENTRY = """import sys
from tests.unit import test_trade_charts as t
from tools.viewer import trade_charts as tc
tc.SnapshotBars = lambda root: t.FakeBars(t.make_bars(700))
sys.exit(tc.main(sys.argv[1:]))
"""


@pytest.fixture
def chart_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[re_mod.Plan, tct.Workspace]:
    """人工の実験の版（run の記録・取引表・判断履歴）を置いた包みの計画。"""
    repo = tmp_path / "repo"
    worktree = tmp_path / "worktree"
    (worktree / "configs" / "experiments").mkdir(parents=True)
    (worktree / CHART_EXPERIMENT).write_text(
        f"schema_version: 2\nid: {tct.NAME}\nversion: {tct.VERSION}\n"
    )
    ws = tct.workspace(repo)
    ws.write_records()
    ws.write_trades(tct.DEFAULT_TRADES)
    entry = tmp_path / "charts_entry.py"
    entry.write_text(CHARTS_ENTRY)
    real = re_mod.build_charts_command
    monkeypatch.setattr(
        re_mod,
        "build_charts_command",
        lambda plan, out: [sys.executable, str(entry), *real(plan, out)[3:]],
    )
    paths = [str(REPO_ROOT), os.environ.get("PYTHONPATH", "")]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(path for path in paths if path))
    args = re_mod._parser().parse_args(
        ["--experiment", CHART_EXPERIMENT, "--repo", str(repo), "--worktree", str(worktree)]
    )
    return re_mod.plan_from_args(args), ws


def _tree(*roots: Path) -> dict[str, str]:
    """置き場の下の全ファイルの SHA-256（パス → 値）。"""
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_charts_command_names_the_version_and_absolute_places(dirs: tuple[Path, Path]) -> None:
    repo, worktree = dirs
    plan = re_mod.plan_from_args(re_mod._parser().parse_args(_args(repo, worktree)))
    out = plan.version_dir / "charts" / "index.html.tmp"

    command = re_mod.build_charts_command(plan, out)

    assert command[:3] == [sys.executable, "-m", "tools.viewer.trade_charts"]
    flag = {command[index]: command[index + 1] for index in range(3, len(command), 2)}
    assert flag == {
        "--runs-root": str(repo.resolve()),
        "--experiment": "synthetic",
        "--version": "3",
        "--snapshots": str(repo.resolve() / "data" / "snapshots"),
        "--repo-root": str(worktree.resolve()),
        "--out": str(out),
    }


def test_the_wrapper_no_longer_builds_charts_after_a_successful_run(
    chart_plan: tuple[re_mod.Plan, tct.Workspace],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """D41 §5 の 2: 図を作れる版でも、包みは run の後に図を作らず、研究の画面だけを作り直す。"""
    plan, ws = chart_plan
    marker = _fake(monkeypatch, tmp_path, run_exit=0, viewer_exit=0)

    code = re_mod.main(
        ["--experiment", CHART_EXPERIMENT, "--repo", str(plan.repo)]
        + ["--worktree", str(plan.worktree), "--foreground"]
    )

    assert code == 0
    assert not (plan.version_dir / "charts").exists() and not ws.chart.exists()
    assert marker.read_text() == "False"
    assert (plan.version_dir / "viewer_exit_code.txt").read_text() == "0\n"
    assert (plan.version_dir / "exit_code.txt").read_text() == "0\n"


def test_the_chart_step_builds_the_chart_and_the_thumbnails(
    chart_plan: tuple[re_mod.Plan, tct.Workspace],
) -> None:
    """AWS の計算機の側が呼ぶ図の段（D41 の実装 PR 5 まで）: 図と縮小の図を書きかけから置く。"""
    plan, ws = chart_plan
    plan.version_dir.mkdir(parents=True, exist_ok=True)

    assert re_mod.refresh_charts(plan, 0) == 0

    charts = plan.version_dir / "charts"
    assert ws.chart == charts / "index.html"
    page = ws.chart.read_text(encoding="utf-8")
    assert "id='win'" in page and "id='loss'" in page
    assert (charts / "charts_exit_code.txt").read_text() == "0\n"
    log = (charts / "charts.log").read_text(encoding="utf-8")
    assert "場面 2 件" in log and "index.html.tmp を index.html に置いた" in log
    assert not (charts / "index.html.tmp").exists()
    # 縮小の図（D30 実装 PR 9）も書きかけから置き換わり、ページの場面と同じ絵を持つ。
    for kind in ("win", "loss"):
        thumb = (charts / f"{kind}.svg").read_text(encoding="utf-8")
        assert tct.bare_svg(thumb) == tct.page_svg(page, kind)
        assert f"{kind}.svg.tmp を {kind}.svg に置いた" in log
        assert not (charts / f"{kind}.svg.tmp").exists()
        for secret in tct.SECRET_PROFITS:
            assert secret not in thumb
    # 成績の数値（人工の損益）は図にも記録にも出ない（D30 の仮置き 4・13）。
    for secret in tct.SECRET_PROFITS:
        assert secret not in page and secret not in log


def test_chart_step_writes_only_under_the_charts_folder(
    chart_plan: tuple[re_mod.Plan, tct.Workspace],
) -> None:
    """図の段は run の記録・結果のファイル（再現の照合が読むもの）に触れない。"""
    plan, ws = chart_plan
    before = _tree(plan.repo, plan.worktree)

    assert re_mod.refresh_charts(plan, 0) == 0

    after = _tree(plan.repo, plan.worktree)
    charts = str(plan.version_dir / "charts") + os.sep
    assert {path: digest for path, digest in after.items() if not path.startswith(charts)} == before
    assert sorted(Path(path).name for path in after if path.startswith(charts)) == [
        "charts.log",
        "charts_exit_code.txt",
        "index.html",
        "loss.svg",
        "win.svg",
    ]
    assert ws.chart.is_file()


def test_chart_step_removes_the_thumbnail_of_a_scene_the_new_chart_lacks(
    chart_plan: tuple[re_mod.Plan, tct.Workspace],
) -> None:
    """作り直した図に負けの場面が無ければ、前の負けの縮小の図を残さない（研究の画面は有無を見る）。"""
    plan, ws = chart_plan
    charts = plan.version_dir / "charts"
    assert re_mod.refresh_charts(plan, 0) == 0
    assert (charts / "win.svg").is_file() and (charts / "loss.svg").is_file()
    ws.write_trades(tct.DEFAULT_TRADES[:3])  # 勝ちだけ

    assert re_mod.refresh_charts(plan, 0) == 0

    assert (charts / "win.svg").is_file() and not (charts / "loss.svg").exists()
    log = (charts / "charts.log").read_text(encoding="utf-8")
    assert "loss.svg を消した（新しい図にその場面が無い）" in log
    assert not any(path.name.endswith(".tmp") for path in charts.iterdir())


def _plan(repo: Path, worktree: Path) -> re_mod.Plan:
    """図の段を直接呼ぶための計画（版のディレクトリは run の後と同じくある）。"""
    plan = re_mod.plan_from_args(re_mod._parser().parse_args(_args(repo, worktree)))
    plan.version_dir.mkdir(parents=True, exist_ok=True)
    return plan


def test_chart_step_is_skipped_when_the_run_failed(dirs: tuple[Path, Path]) -> None:
    plan = _plan(*dirs)

    assert re_mod.refresh_charts(plan, 1) is None

    assert not (plan.version_dir / "charts").exists()


@pytest.mark.parametrize("case", ["tool_fails", "cannot_start", "timed_out"])
def test_chart_step_failure_is_recorded(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    plan = _plan(*dirs)
    commands = {
        "tool_fails": _py("import sys; print('図の材料を読めない', file=sys.stderr); sys.exit(1)"),
        "cannot_start": [str(tmp_path / "missing-python")],
        "timed_out": _py("import time; time.sleep(30)"),
    }
    monkeypatch.setattr(re_mod, "build_charts_command", lambda plan, out: commands[case])
    monkeypatch.setattr(re_mod, "CHARTS_TIMEOUT_SECONDS", 1)
    expected = {"tool_fails": 1, "cannot_start": 127, "timed_out": 124}[case]

    assert re_mod.refresh_charts(plan, 0) == expected

    out = plan.version_dir
    assert (out / "charts" / "charts_exit_code.txt").read_text() == f"{expected}\n"
    assert (out / "charts" / "charts.log").read_text(encoding="utf-8").startswith("[stdout]\n")
    assert not (out / "charts" / "index.html").exists()


def test_unfinished_chart_never_replaces_the_existing_chart(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(*dirs)
    charts = plan.version_dir / "charts"
    charts.mkdir(parents=True)
    (charts / "index.html").write_text("old chart")
    (charts / "win.svg").write_text("old win")
    (charts / "loss.svg").write_text("old loss")
    # 縮小の図の書きかけを書いてから途中で止まる道具。
    thumb = charts / "win.svg.tmp"
    monkeypatch.setattr(
        re_mod,
        "build_charts_command",
        lambda plan, out: _py(
            f"import sys; open({str(thumb)!r}, 'w').write('half');"
            f" open({str(out)!r}, 'w').write('half'); sys.exit(1)"
        ),
    )

    assert re_mod.refresh_charts(plan, 0) == 1

    assert (charts / "index.html").read_text() == "old chart"
    assert (charts / "win.svg").read_text() == "old win"
    assert (charts / "loss.svg").read_text() == "old loss"
    assert not any(path.name.endswith(".tmp") for path in charts.iterdir())


def test_failure_while_placing_leaves_no_partial_files(
    chart_plan: tuple[re_mod.Plan, tct.Workspace], monkeypatch: pytest.MonkeyPatch
) -> None:
    """置き換えの途中で失敗しても（ディスクの不足など）、書きかけ（.tmp）を残さない。"""
    plan, _ = chart_plan
    charts = plan.version_dir / "charts"
    real_replace = Path.replace

    def failing_replace(self: Path, target: Any) -> Path:
        if self.name == "loss.svg.tmp":
            raise OSError("disk full")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)

    assert re_mod.refresh_charts(plan, 0) == re_mod.EXIT_NOT_STARTED

    assert not any(path.name.endswith(".tmp") for path in charts.iterdir())


def test_leftover_partial_thumbnails_are_not_placed(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """前に止められた段の書きかけ（`loss.svg.tmp`）を、次の図の縮小の図として置かない。"""
    plan = _plan(*dirs)
    charts = plan.version_dir / "charts"
    charts.mkdir(parents=True)
    (charts / "loss.svg").write_text("old loss")
    (charts / "loss.svg.tmp").write_text("stale half")
    monkeypatch.setattr(
        re_mod,
        "build_charts_command",
        lambda plan, out: _py(f"open({str(out)!r}, 'w').write('new chart')"),
    )

    assert re_mod.refresh_charts(plan, 0) == 0

    assert (charts / "index.html").read_text() == "new chart"
    # 新しい図に負けの場面が無い（道具が書きかけを書かなかった）ので、古い負けの図も消える。
    assert not (charts / "loss.svg").exists()
    assert not any(path.name.endswith(".tmp") for path in charts.iterdir())


def test_tool_writing_nothing_keeps_the_existing_chart(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """run のフォルダが消された版など、道具が 0 で終わって何も書かないときは前の図のまま。"""
    plan = _plan(*dirs)
    charts = plan.version_dir / "charts"
    charts.mkdir(parents=True)
    (charts / "index.html").write_text("old chart")
    (charts / "win.svg").write_text("old win")
    monkeypatch.setattr(re_mod, "build_charts_command", lambda plan, out: _py("print('none')"))

    assert re_mod.refresh_charts(plan, 0) == 0

    assert (charts / "index.html").read_text() == "old chart"
    assert (charts / "win.svg").read_text() == "old win"  # 縮小の図もそのまま
    assert (charts / "charts_exit_code.txt").read_text() == "0\n"


@pytest.mark.parametrize("run_exit", [1, 10])
def test_no_chart_step_when_the_run_did_not_succeed(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, run_exit: int
) -> None:
    repo, worktree = dirs
    marker = _fake(monkeypatch, tmp_path, run_exit=run_exit, viewer_exit=0)
    called: list[Path] = []

    def record(plan: re_mod.Plan, out: Path) -> list[str]:
        called.append(out)
        return _py("")

    monkeypatch.setattr(re_mod, "build_charts_command", record)

    assert re_mod.main(_args(repo, worktree, "--foreground")) == run_exit

    assert called == []
    assert not (_version_dir(repo) / "charts").exists()
    assert marker.read_text() == "False"
