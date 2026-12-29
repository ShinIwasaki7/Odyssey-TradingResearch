"""テストファイルを、台（同時に実行する機械）に配るツール（D52 第3.5節）。

`ci.yml` が呼ぶ::

    python -m tools.ci.shards scope --full=<理由>                    # 範囲を決める係（必ず全部）
    python -m tools.ci.shards scope --narrow-to-changes=<基点>:<ブランチ> # 範囲を決める係（規則で）
    python -m tools.ci.shards files --shard 2 --count 3              # 台 2 のファイルの一覧

時間の表の作り直し（D52 第3.5.4節）。main の合格した全部の実行 1 回分のログを読ませる::

    gh run view <実行の番号> --log > run.log
    uv run python -m tools.ci.shards update-times run.log

標準のライブラリだけを使う（範囲を決める係は、依存を入れずに実行する）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

from tools.ci.narrowing import Decision, changed_paths, describe, plan

#: 全部の実行で使う台の数（D52 の決定 36）。1 にすれば 1 台に戻る。切り替えはこの 1 か所
#: （仮置き 47）。
FULL_SHARDS = 3

#: 絞った実行で使う台の数（D52 の決定 39）。
NARROW_SHARDS = 1

#: 時間の表。1 行に、テストファイルのパスと秒（タブ区切り）。
TIMES = "tools/ci/test_times.tsv"

#: pytest が既定で集めるファイルの名前。`pyproject.toml` で変えないことを単体テストで確かめる。
_PATTERNS = ("test_*.py", "*_test.py")

_SHARD_LINE = re.compile(r"この台: (\d+)/(\d+)、")
_FILE_LINE = re.compile(r"\bFILETIME\t(\S+)\t(\d+\.\d+)\s*$")
_END_LINE = re.compile(r"\bFILETIME_END\t(\d+)\s*$", re.MULTILINE)
_NARROWED = "テストの範囲: 絞った実行"


class ShardError(Exception):
    """配れない・表を作れない（その場で落とす）。"""


def suite_files(root: Path) -> list[str]:
    """`pyproject.toml` の `testpaths` の下の、テストファイルの全部（名前の順）。"""
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    areas: list[str] = config["tool"]["pytest"]["ini_options"]["testpaths"]
    return sorted(
        {
            path.relative_to(root).as_posix()
            for area in areas
            for pattern in _PATTERNS
            for path in (root / area).rglob(pattern)
        }
    )


def read_times(root: Path) -> dict[str, float]:
    rows = (line.split("\t") for line in (root / TIMES).read_text(encoding="utf-8").splitlines())
    return {name: float(seconds) for name, seconds in rows}


def unlisted(files: Sequence[str], times: Mapping[str, float]) -> list[str]:
    """時間の表に無いテストファイル。"""
    return [name for name in files if name not in times]


def distribute(files: Sequence[str], times: Mapping[str, float], count: int) -> list[list[str]]:
    """重い順に、そのとき合計がいちばん軽い台へ 1 つずつ置く（D52 第3.5.3節）。

    同じ重さは名前の順、合計が同じなら番号の小さい台。表に無いファイルは、表の平均の重さとみなす。
    """
    if not times:
        raise ShardError("時間の表が空")
    average = sum(times.values()) / len(times)
    shards: list[list[str]] = [[] for _ in range(count)]
    loads = [0.0] * count
    for name in sorted(files, key=lambda name: (-times.get(name, average), name)):
        lightest = loads.index(min(loads))
        shards[lightest].append(name)
        loads[lightest] += times.get(name, average)
    check(files, shards)
    return shards


def check(files: Sequence[str], shards: Sequence[Sequence[str]]) -> None:
    """どの台にも入らない・2 度入るファイルと、空の台が無いこと。"""
    if sorted(name for shard in shards for name in shard) != sorted(files):
        raise ShardError("どの台にも入らないか、2 度入るテストファイルがある")
    if not shards or not all(shards):
        raise ShardError("テストファイルが 1 つも無い台がある")


def times_from_log(log: str) -> dict[str, float]:
    """全部の実行 1 回分のログから、ファイルごとの秒を読む。

    台が欠けたログと、合格で終わっていない台（落ち・時間切れ・取り消し）のあるログは受けない。
    """
    if _NARROWED in log:
        raise ShardError("絞った実行のログなので、時間の表を作れない")
    shards = [(int(shard), int(count)) for shard, count in _SHARD_LINE.findall(log)]
    count = shards[0][1] if shards else 0
    if not shards or sorted(shards) != [(shard, count) for shard in range(1, count + 1)]:
        raise ShardError(f"全部の台のログが 1 回分ずつそろっていない: {shards}")
    endings = _END_LINE.findall(log)
    if endings != ["0"] * count:
        raise ShardError(f"合格で終わっていない台がある（{count} 台の終了コード: {endings}）")
    times: dict[str, float] = {}
    for line in log.splitlines():
        found = _FILE_LINE.search(line)
        if found is None:
            continue
        name, seconds = found.groups()
        if name in times:
            raise ShardError(f"同じテストファイルの秒が 2 度ある: {name}")
        times[name] = float(seconds)
    if not times:
        raise ShardError("ファイルごとの秒の行が無い")
    return times


def _scope(root: Path, full: str | None, option: str | None) -> None:
    """範囲と台の番号を 1 回だけ決め、ほかのジョブに渡す（D52 第3.5.2節）。"""
    changed: tuple[str, ...] | None = None
    if option is None:
        decision = Decision(False, full or "")
    else:
        # conftest.py と同じ読み方。git の参照の名前に `:` は使えないので、最初の `:` で分けられる。
        base, _, branch = option.partition(":")
        changed = changed_paths(root, base)
        decision = plan(root, changed, branch)
    count = NARROW_SHARDS if decision.narrow else FULL_SHARDS
    files, times = suite_files(root), read_times(root)
    distribute(files, times, count)
    outputs = {
        "narrow": "true" if decision.narrow else "false",
        "shards": json.dumps(list(range(1, count + 1))),
        # 理由にはパスが入る。改行が混じると別の出力の行として読まれるので、1 行にする。
        "line": " ".join(describe(decision, len(changed or ())).split()),
        "unlisted": str(len(unlisted(files, times))),
    }
    for name, value in outputs.items():
        print(f"{name}={value}")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with Path(target).open("a", encoding="utf-8") as file:
            file.writelines(f"{name}={value}\n" for name, value in outputs.items())


def _files(root: Path, shard: int, count: int) -> None:
    """この台のファイルを標準出力に、配り方のログを標準エラー出力に書く。"""
    files, times = suite_files(root), read_times(root)
    if not 1 <= shard <= count:
        raise ShardError(f"台の番号が範囲の外: {shard}/{count}")
    shards = distribute(files, times, count)
    new = unlisted(files, times)
    sizes = [len(names) for names in shards]
    print(f"この台: {shard}/{count}、ファイル {sizes[shard - 1]} 件", file=sys.stderr)
    print(f"全部のテストファイル: {len(files)} 件（台ごと {sizes}）", file=sys.stderr)
    print(f"時間の表に無いテストファイル: {len(new)} 件 {new}", file=sys.stderr)
    print("\n".join(shards[shard - 1]))


def _update_times(root: Path, log: Path) -> None:
    times = times_from_log(log.read_text(encoding="utf-8"))
    current = set(suite_files(root))
    rows = [f"{name}\t{times[name]:.3f}\n" for name in sorted(times) if name in current]
    (root / TIMES).write_text("".join(rows), encoding="utf-8")
    print(f"{TIMES} を書き直した: {len(rows)} 件（表に無いまま {len(current - set(times))} 件）")


def main(argv: Sequence[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ci.shards")
    commands = parser.add_subparsers(dest="command", required=True)
    scope = commands.add_parser("scope").add_mutually_exclusive_group(required=True)
    scope.add_argument("--full", metavar="REASON")
    scope.add_argument("--narrow-to-changes", metavar="BASE:BRANCH")
    files = commands.add_parser("files")
    files.add_argument("--shard", type=int, required=True)
    files.add_argument("--count", type=int, required=True)
    commands.add_parser("update-times").add_argument("log", type=Path)
    args = parser.parse_args(argv)
    root = root or Path.cwd()
    try:
        if args.command == "scope":
            _scope(root, args.full, args.narrow_to_changes)
        elif args.command == "files":
            _files(root, args.shard, args.count)
        else:
            _update_times(root, args.log)
    except ShardError as error:
        print(f"テストを台に配れない: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
