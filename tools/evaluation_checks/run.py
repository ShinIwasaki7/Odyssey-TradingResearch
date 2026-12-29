"""見分ける力の検査の格子を実行し、要約と HTML を書く（D31 §4・§5・§6.1。人工の値だけ）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.evaluation_checks.run --mode pilot        # 下見（各組 200 回）
    uv run python -m tools.evaluation_checks.run --mode production   # 本番（各組 1000 回）

格子の一部だけを実行する（D31-8 = (a) の足した衰えの 2 組と比べる元。D31 §5 の「部分の実行」）::

    uv run python -m tools.evaluation_checks.run --mode production \
        --scenarios main-s0.3-f50-t6 decline-s0.3-f50-t6-fold2 decline-s0.3-f50-t6-fold4 \
        --reference-run checks/evaluation_discrimination/20261201T074043Z_befe1bb8

- `--scenarios`: 実行する組の名前（格子の並びのまま実行する。組の番号と seed は全体の実行と同じ）。
  衰えの組を選ぶときは、その比べる元も選ぶ（無ければ実行する前に止まる）。
- `--reference-run`: 前の実行の保存先。この実行の組のうち前の実行にもある組の判定の列のハッシュを
  照合し、`provenance.json` と画面に残す。一致しない・比べられない組があれば終了コード 1。

出力（既定の保存先は `checks/evaluation_discrimination/<UTC の日時>_<設定のハッシュ 8 文字>/`。
D31 §6.1）:

- `config.yaml`: 格子と母数・実行方法・研究ポリシーの版とダイジェスト
- `replicates.jsonl`: 繰り返しごとの行（組の順・繰り返しの番号の順。組が終わるたびに書き足す）
- `summary.json`: 組ごとの要約（D31 §4.1）
- `provenance.json`: ツールのコミット・研究ポリシーのダイジェスト・seed・時刻・組ごとのかかった時間
- `index.html`: 人間が見る 1 枚の画面（D31 §4.2）

途中から再開しない（D31 §1.4 の表 2: 止まったら最初から実行し直す）。重い処理なので、下見は
「重い処理が 0」の時点、本番は順 11 の終了の後に実行する（D31-6 = (a)）。このツールは時機を
確かめない。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

import yaml

from tools.evaluation_checks.grid import (
    GridScenario,
    Mode,
    check_baselines,
    decision_grid,
    select_scenarios,
)
from tools.evaluation_checks.judge import (
    POLICY_ID,
    LoadedPolicy,
    ReplicateRecord,
    load_policy,
    run_replicates,
)
from tools.evaluation_checks.output_guard import check_output_dir, default_output_dir
from tools.evaluation_checks.reference import compare_with_reference, load_reference
from tools.evaluation_checks.report import render_html
from tools.evaluation_checks.summary import build_summary

__all__ = [
    "CONFIG_SCHEMA",
    "OutputExistsError",
    "RunResult",
    "config_document",
    "config_hash",
    "execute",
    "main",
]

#: `config.yaml` の形の版。
CONFIG_SCHEMA: Final = 1

#: ツールのファイルの保存先（コミットと未コミットの変更を記録する範囲）。
_TOOL_PATH: Final = "tools/evaluation_checks"


class OutputExistsError(FileExistsError):
    """出力先に既にファイルがある（上書きしない）。"""


def config_document(
    grid: Sequence[GridScenario],
    mode: Mode,
    replicates: int,
    base_seed: int,
    policy: LoadedPolicy,
) -> dict[str, Any]:
    """`config.yaml` と設定のハッシュの入力（格子・実行方法・研究ポリシーの版とダイジェスト）。"""
    return {
        "schema": CONFIG_SCHEMA,
        "design": "D31",
        "mode": mode.name.lower(),
        "replicates_per_scenario": replicates,
        "base_seed": base_seed,
        "policy": {"id": POLICY_ID, "version": policy.version, "digest": policy.digest},
        "scenarios": [item.as_config() for item in grid],
    }


def config_hash(document: dict[str, Any]) -> str:
    """設定のハッシュ（キーを並べた JSON の SHA-256）。"""
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _git(repo_root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()


def _tool_commit(repo_root: Path) -> tuple[str | None, bool | None]:
    """ツールのコミットと、ツールのファイルに未コミットの変更があるか（git が無ければ `None`）。"""
    commit = _git(repo_root, "rev-parse", "HEAD")
    status = _git(repo_root, "status", "--porcelain", "--", _TOOL_PATH)
    return commit, None if status is None else bool(status)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8"
    )


def _prepare_out(out: Path) -> None:
    if out.exists():
        if not out.is_dir() or any(out.iterdir()):
            raise OutputExistsError(f"出力先 {out} に既にファイルがある。上書きしない")
    out.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True, slots=True)
class RunResult:
    """1 回の実行の結果（保存先と要約）。"""

    out: Path
    summary: dict[str, Any]
    reference_check: dict[str, Any] | None = None


def execute(
    *,
    repo_root: Path,
    mode: Mode,
    policy_version: int,
    base_seed: int,
    out: Path | None = None,
    grid: Sequence[GridScenario] | None = None,
    replicates: int | None = None,
    reference: Path | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    progress: TextIO | None = None,
) -> RunResult:
    """格子を実行し、5 つのファイルを書く。

    `grid` は実行する組（既定は決定の格子の全組。一部だけを実行するときは `select_scenarios` で
    選ぶ）。`replicates` はテストと小さな検証のための差し替え口（既定は `mode` の回数）。
    差し替えたときも、設定のハッシュと `config.yaml` は実際に実行した格子と回数を記録する。
    `reference` を渡すと、前の実行にもある組の判定の列のハッシュを照合し、`provenance.json` の
    `reference_check` に残す（前の実行は実行する前に読む）。
    """
    if isinstance(base_seed, bool) or not isinstance(base_seed, int) or base_seed < 0:
        raise ValueError("base_seed must be an int >= 0")
    chosen = tuple(decision_grid() if grid is None else grid)
    if not chosen:
        raise ValueError("the grid is empty")
    check_baselines(chosen)
    full = [item.name for item in decision_grid()]
    names = [item.name for item in chosen]
    selection = None if names == full else names
    previous = None if reference is None else load_reference(reference, repo_root)
    count = mode.value if replicates is None else replicates
    policy = load_policy(repo_root, policy_version)
    document = config_document(chosen, mode, count, base_seed, policy)
    digest = config_hash(document)
    started = now()
    target = (
        default_output_dir(repo_root, config_hash=digest, now=started)
        if out is None
        else check_output_dir(out, repo_root)
    )
    _prepare_out(target)
    (target / "config.yaml").write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    records: dict[str, tuple[ReplicateRecord, ...]] = {}
    elapsed: dict[str, float] = {}
    clock = time.perf_counter()
    with (target / "replicates.jsonl").open("w", encoding="utf-8") as stream:
        for position, item in enumerate(chosen, start=1):
            begin = time.perf_counter()
            found = run_replicates(
                policy.standard,
                item.scenario,
                scenario_index=item.index,
                replicates=count,
                base_seed=base_seed,
            )
            for record in found:
                stream.write(json.dumps(record.as_row(), ensure_ascii=False) + "\n")
            stream.flush()
            records[item.name] = found
            elapsed[item.name] = round(time.perf_counter() - begin, 3)
            if progress is not None:
                total = time.perf_counter() - clock
                print(
                    f"[{position}/{len(chosen)}] {item.name}: {count} 回 "
                    f"{elapsed[item.name]:.1f} 秒（累計 {total / 60:.1f} 分）",
                    file=progress,
                    flush=True,
                )
    finished = now()

    policy_entry = {"id": POLICY_ID, "version": policy.version, "digest": policy.digest}
    summary = build_summary(
        chosen,
        records,
        standard=policy.standard,
        mode=mode,
        replicates=count,
        base_seed=base_seed,
        policy=policy_entry,
        config_hash=digest,
    )
    reference_check = (
        None
        if previous is None
        else compare_with_reference(previous, document=document, summary=summary)
    )
    commit, dirty = _tool_commit(repo_root)
    provenance = {
        "design": "D31",
        "tool_commit": commit,
        "tool_dirty": dirty,
        "policy": policy_entry,
        "config_hash": digest,
        "mode": mode.name.lower(),
        "replicates_per_scenario": count,
        "base_seed": base_seed,
        "started_at": _stamp(started),
        "finished_at": _stamp(finished),
        "elapsed_seconds": round(time.perf_counter() - clock, 3),
        "scenario_seconds": elapsed,
        "python": platform.python_version(),
        "verdict_hash": summary["verdict_hash"],
        "scenario_selection": selection,
        "reference_check": reference_check,
    }
    _write_json(target / "summary.json", summary)
    _write_json(target / "provenance.json", provenance)
    (target / "index.html").write_text(render_html(summary, provenance), encoding="utf-8")
    return RunResult(target, summary, reference_check)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="評価の仕組みの見分ける力の検査（D31。人工の値だけ）の格子を実行する"
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=("pilot", "production"),
        help="pilot = 下見（各組 200 回）、production = 本番（各組 1000 回）",
    )
    parser.add_argument("--policy-version", type=int, default=5, help="研究ポリシーの版（既定 5）")
    parser.add_argument("--base-seed", type=int, default=0, help="基の seed（既定 0）")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリのルートディレクトリ（既定は今の場所）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="出力先（既定: checks/evaluation_discrimination/<日時>_<ハッシュ>/）",
    )
    parser.add_argument(
        "--scenarios",
        nargs="+",
        metavar="NAME",
        help="実行する組の名前（既定は格子の全組。衰えの組を選ぶときは比べる元も選ぶ）",
    )
    parser.add_argument(
        "--reference-run",
        type=Path,
        metavar="DIR",
        help="照合する前の実行の保存先（同じ組の判定の列のハッシュを比べる）",
    )
    args = parser.parse_args(argv)
    mode = Mode.PILOT if args.mode == "pilot" else Mode.PRODUCTION
    try:
        grid = None if args.scenarios is None else select_scenarios(args.scenarios)
    except ValueError as error:
        parser.error(str(error))
    result = execute(
        repo_root=args.repo_root,
        mode=mode,
        policy_version=args.policy_version,
        base_seed=args.base_seed,
        out=args.out,
        grid=grid,
        reference=args.reference_run,
        progress=sys.stderr,
    )
    # 人工の値から出た結果の保存先だけを出す（割合は画面で見る）。
    print(f"見分ける力の検査の結果を書いた: {result.out / 'index.html'}")
    check = result.reference_check
    if check is None:
        return 0
    statuses = ", ".join(f"{row['name']}={row['status']}" for row in check["scenarios"])
    print(f"前の実行との照合（判定の列のハッシュ）: {statuses or '照合できる組が無い'}")
    return 0 if check["all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
