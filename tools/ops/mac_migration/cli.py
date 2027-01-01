"""引っ越しのツールのエントリーポイント（`python -m tools.ops.mac_migration <サブコマンド>`）。

今の Mac（リポジトリのフォルダで実行する。main を取り込んだ後）::

    uv run python -m tools.ops.mac_migration plan --out <フォルダ> --image <イメージ> \
        --sealed-list <一覧> [--target sanchez@<Mac Studio>] [--also <名前>]...
    uv run python -m tools.ops.mac_migration plan --out <フォルダ> --names-only

Mac Studio::

    uv run python -m tools.ops.mac_migration preflight --copy-bytes <写す物のバイト数>
    uv run python -m tools.ops.mac_migration hash --before <前の一覧> --out <後の一覧>
    uv run python -m tools.ops.mac_migration compare --before … --after … --recopy <フォルダ>
    uv run python -m tools.ops.mac_migration postcheck --before … --after …

終了コード: 0 = 済んだ・合格、1 = 止める理由がある・合わない物がある・不合格の項目がある、
2 = 引数か一覧の誤り・確かめられなかった（合格と読まない）、3 = 不合格は無いが、人間が目で
確かめる項目が残っている（合格と読まない）。
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Final, TextIO

from tools.ops.mac_migration import checks, listing
from tools.ops.mac_migration.data_rules import Kind, Records, classify_data
from tools.ops.mac_migration.host import Git, GitFailure, Host, LocalHost
from tools.ops.mac_migration.listing import AFTER, BEFORE, HOME, REPO, Digest, Found, Roots
from tools.ops.mac_migration.plan import Options, Plan, build, read_sealed_list
from tools.ops.mac_migration.run_rules import RunIdsReader

__all__ = ["main"]

OK: Final = 0
STOPPED: Final = 1
ERROR: Final = 2
LOOK: Final = 3
DEFAULT_TARGET: Final = "sanchez@<Mac Studio の名前>.local"


def _run_ids(folder: Path) -> tuple[str, ...]:
    """版のディレクトリの探索の記録から、run の識別子の列だけを読む（ほかの列は読まない）。"""
    from tools.ops.research_runner.adapters import LocalEvaluation

    return LocalEvaluation(Path()).run_ids(folder)


def main(
    argv: Sequence[str] | None = None,
    *,
    host: Host | None = None,
    run_ids: RunIdsReader = _run_ids,
    out: TextIO | None = None,
) -> int:
    args = _parser().parse_args(argv)
    machine = host or LocalHost()
    stream = out or sys.stdout
    roots = Roots(args.repo.resolve(), machine.home.resolve())
    try:
        if not (roots.repo / ".git").is_dir():
            raise ValueError(
                f"--repo は clone のルートディレクトリにする（worktree は不可）: {roots.repo}"
            )
        if args.command == "plan":
            return _plan(args, roots, machine, run_ids, stream)
        if args.command == "preflight":
            settings = json.loads((roots.repo / ".claude" / "settings.json").read_bytes())
            results = checks.preflight(roots, machine, settings, copy_bytes=args.copy_bytes)
            return _show(results, stream)
        if args.command == "hash":
            return _hash(args, roots, machine, stream)
        before, payload = listing.load(args.before, BEFORE)
        after, after_payload = listing.load(args.after, AFTER)
        if after_payload.get("before_sha256") != _sha256(args.before):
            raise listing.ListingError("写した後の一覧が、この写す前の一覧から作られていない")
        if args.command == "compare":
            return _compare(args, roots, before, after, stream)
        results = checks.postcheck(roots, machine, before=before, payload=payload, after=after)
        return _show(results, stream)
    except (OSError, ValueError, GitFailure) as exc:
        print(f"止めた: {exc}", file=sys.stderr)
        return ERROR


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.mac_migration",
        description="今の Mac から Mac Studio への引っ越しの一覧・照合・検査（読むだけ）",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.add_argument(
            "--repo", type=Path, default=Path("."), help="リポジトリのルートディレクトリ"
        )
        return sub

    plan = command("plan", "写す物と写さない物の一覧を作る（今の Mac）")
    plan.add_argument("--out", type=Path, required=True, help="書き先（まだ無いフォルダ）")
    plan.add_argument("--image", type=Path, help="封印のイメージのファイル（閉じておく）")
    plan.add_argument(
        "--sealed-list",
        type=Path,
        help="封印のイメージに入れた物の一覧（イメージのツールが出す JSON）",
    )
    plan.add_argument(
        "--also",
        action="append",
        default=[],
        help="足して写す物（odyssey_* か runs/<名前>。何回でも）",
    )
    plan.add_argument("--target", default=DEFAULT_TARGET, help="rsync の写し先のマシン")
    plan.add_argument(
        "--names-only", action="store_true", help="名前と大きさだけを調べる（命令は出さない）"
    )
    preflight = command("preflight", "写す前の検査（Mac Studio）")
    preflight.add_argument(
        "--copy-bytes", type=_positive, required=True, help="写す物のバイト数（plan が出す）"
    )
    for name, text in (
        ("hash", "写した後の一覧を作る（Mac Studio）"),
        ("compare", "写す前と後の一覧を比べる"),
        ("postcheck", "写した後の検査（Mac Studio）"),
    ):
        sub = command(name, text)
        sub.add_argument("--before", type=Path, required=True, help="写す前の一覧")
        if name == "hash":
            sub.add_argument("--out", type=Path, required=True, help="書き先のファイル")
        else:
            sub.add_argument("--after", type=Path, required=True, help="写した後の一覧")
        if name == "compare":
            sub.add_argument(
                "--recopy", type=Path, help="写し直す物の一覧の書き先（まだ無いフォルダ）"
            )
    return parser


def _positive(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("1 以上の数にする")
    return value


def _sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


# --- plan ------------------------------------------------------------------------


def _plan(
    args: argparse.Namespace, roots: Roots, host: Host, run_ids: RunIdsReader, stream: TextIO
) -> int:
    folder = args.out.absolute()
    if folder.is_relative_to(roots.repo):
        raise ValueError("--out はリポジトリの外のフォルダにする")
    sealed = None if args.sealed_list is None else read_sealed_list(args.sealed_list)
    options = Options(
        image=None if args.image is None else args.image.absolute(),
        sealed_list=sealed,
        also=tuple(args.also),
        names_only=args.names_only,
    )
    plan = build(roots, host, Git(host, roots.repo), options, run_ids=run_ids)
    copied = [*plan.copies[HOME], *plan.image]
    if any(folder.is_relative_to(roots.home / item.name.split("/")[0]) for item in copied):
        raise ValueError("--out は、写す物のフォルダの外にする")
    folder.mkdir(parents=True, exist_ok=False)
    text = _report(plan, names_only=args.names_only)
    (folder / "report.md").write_text(text, encoding="utf-8")
    with (folder / "not_copied.tsv").open("w", encoding="utf-8", errors="surrogateescape") as rows:
        rows.write("基点\t名前\t大きさ\tディスクの上の大きさ\t理由\n")
        for item in plan.left:
            rows.write(f"{item.root}\t{item.name}\t{item.size}\t{item.disk}\t{item.reason}\n")
    stream.write(text)
    if args.names_only:
        return OK
    if plan.blockers:
        stream.write("\n止める理由があるので、写す前の一覧と rsync の命令は出さない。\n")
        return STOPPED
    entries: dict[tuple[str, str], Digest] = {}
    for root, items in ((REPO, plan.copies[REPO]), (HOME, copied)):
        for found in items:
            entries[(root, found.name)] = listing.file_digest(roots.path(root, found.name))
    listing.save(
        folder / "before.json",
        BEFORE,
        entries,
        {
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "source_machine": host.machine,
            "source_launchd": plan.launchd,
            "sealed": [
                {"root": item.root, "path": item.name, "size": item.size, "linked": item.linked}
                for item in plan.sealed
            ],
        },
    )
    commands = ["# 今の Mac で、上から順に実行する（人間）。元のファイルは消えない。"]
    for root, items in ((REPO, plan.copies[REPO]), (HOME, plan.copies[HOME])):
        names = folder / f"files_{root}.nul"
        _write_names(names, (item.name for item in items))
        commands.append(_rsync(roots, root, names, args.target))
    if plan.image_name is not None:
        # イメージがフォルダの形（sparsebundle）でも、空のフォルダまで写るように、丸ごと写す。
        source = roots.home / plan.image_name
        commands.append(
            f"rsync -a {shlex.quote(str(source))} {shlex.quote(f'{args.target}:{source.parent}/')}"
        )
    commands.append(
        f"rsync -a {shlex.quote(str(folder))} {shlex.quote(f'{args.target}:{folder.parent}/')}"
    )
    script = "\n".join(commands) + "\n"
    (folder / "rsync_commands.txt").write_text(script, encoding="utf-8")
    stream.write(f"\n写す前の一覧: {folder / 'before.json'}（{len(entries)} 個）\n\n{script}")
    return OK


def _write_names(path: Path, names: Iterable[str]) -> None:
    with path.open("xb") as handle:
        for name in names:
            handle.write(os.fsencode(name) + b"\0")


def _rsync(roots: Roots, root: str, names: Path, target: str, *extra: str) -> str:
    base = roots.repo if root == REPO else roots.home
    options = " ".join(["-a", *extra, "--from0"])
    return (
        f"rsync {options} {shlex.quote(f'--files-from={names}')} "
        f"{shlex.quote(f'{base}/')} {shlex.quote(f'{target}:{base}/')}"
    )


def _sizes(items: Iterable[Found]) -> tuple[int, int, int]:
    count = size = disk = 0
    for item in items:
        count, size, disk = count + 1, size + item.size, disk + item.disk
    return count, size, disk


def _report(plan: Plan, *, names_only: bool) -> str:
    """人間が読むレポート。名前・数・大きさだけを書く。"""
    lines = ["# 引っ越しの一覧" + ("（名前と大きさだけ）" if names_only else ""), ""]
    lines += ["## 止める理由（無くなるまで写さない）", ""]
    lines += [f"- {item}" for item in plan.blockers] or ["なし"]
    lines += ["", "## 人間が見て決める物", ""]
    lines += [f"- {item}" for item in plan.confirms] or ["なし"]
    groups: dict[str, list[Found]] = defaultdict(list)
    for root, prefix in ((REPO, ""), (HOME, "~/")):
        for item in plan.copies[root]:
            parts = item.name.split("/")
            top = "/".join(parts[:2]) if root == REPO else parts[0]
            if parts[0] == "runs" and len(parts[1]) == 64:
                top = "runs/<run_id>（run の詳細）"
            groups[prefix + top].append(item)
    if plan.image_name is not None:
        groups[f"~/{plan.image_name}（暗号のままのイメージ）"] = plan.image
    lines += ["", "## 写す物", "", "| 場所 | 個数 | 大きさ（バイト） | ディスクの上の大きさ |"]
    lines.append("|---|---:|---:|---:|")
    total = [0, 0, 0]
    for name, items in sorted(groups.items()):
        row = _sizes(items)
        total = [a + b for a, b in zip(total, row, strict=True)]
        lines.append(f"| {name} | {row[0]:,} | {row[1]:,} | {row[2]:,} |")
    lines.append(f"| 合計 | {total[0]:,} | {total[1]:,} | {total[2]:,} |")
    lines += [
        "",
        f"写した後は、ファイルシステムの圧縮が外れて「大きさ」の列の量になりうる。写す前の検査には"
        f" `--copy-bytes {total[1]}` を渡す。"
        + (
            ""
            if plan.image_name is not None
            else "この合計に、封印のイメージのファイルの大きさは入っていないので、足して渡す。"
        ),
        "",
        "## 写さない物（今の Mac を消すと無くなる。全部の名前は `not_copied.tsv`）",
        "",
        "| 場所 | 理由 | 個数（まとめた行は 1） | 大きさ（バイト） |",
        "|---|---|---:|---:|",
    ]
    left: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for gone in plan.left:
        parts = gone.name.split("/")
        short = (
            gone.name
            if gone.name.endswith("/")
            else "/".join(parts[: 3 if parts[1:2] == ["raw"] else 2])
        )
        if parts[0] == "runs" and len(parts) > 1 and len(parts[1]) == 64:
            short = "runs/<run_id>"
        elif gone.root == HOME and not gone.name.endswith("/"):
            short = parts[0]
        row_ = left[(("~/" if gone.root == HOME else "") + short, gone.reason)]
        row_[0] += 1
        row_[1] += gone.size
    for (name, reason), (count, size) in sorted(left.items()):
        lines.append(f"| {name} | {reason} | {count:,} | {size:,} |")
    lines += [
        "",
        "このほかに、認証（gh・git・Claude Code・キーチェーン・AWS）、launchd の定義、"
        "`~/.claude/` の記憶のほかの物も写さない。",
    ]
    for title, rows in plan.tables.items():
        lines += ["", f"## {title}", ""]
        lines += [f"- {row}" for row in rows] or ["なし"]
    return "\n".join(lines) + "\n"


# --- hash・compare・検査の表示 -----------------------------------------------------------


def _hash(args: argparse.Namespace, roots: Roots, host: Host, stream: TextIO) -> int:
    """写す前の一覧にある名前を、このマシンで読み直す。無い物・リンクを通る物は書かない。"""
    if args.out.exists():
        raise ValueError(f"書き先がもうある: {args.out}")
    before, _ = listing.load(args.before, BEFORE)
    entries: dict[tuple[str, str], Digest] = {}
    for root, name in before:
        path = roots.path(root, name)
        base = roots.repo if root == REPO else roots.home
        if path.is_file() and listing.linked(base, name) is None:
            entries[(root, name)] = listing.file_digest(path)
    tracked = Git(host, roots.repo).tracked_on_main("data", "runs")
    extras = [
        item.name
        for top in ("data", "runs")
        for item in listing.walk(roots.repo, top)
        if item.kind == "file"
        and (REPO, item.name) not in before
        and item.name not in tracked
        and classify_data(item.name, records=Records()) is not Kind.JUNK
    ]
    listing.save(
        args.out,
        AFTER,
        entries,
        {
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "machine": host.machine,
            "before_sha256": _sha256(args.before),
            "not_in_before": extras,
        },
    )
    stream.write(
        f"写した後の一覧: {args.out}（{len(entries)} 個。写す前は {len(before)} 個）\n"
        f"写す前の一覧に無いファイル: {len(extras)} 個（一覧の not_in_before）\n"
    )
    return OK


def _compare(
    args: argparse.Namespace,
    roots: Roots,
    before: dict[tuple[str, str], Digest],
    after: dict[tuple[str, str], Digest],
    stream: TextIO,
) -> int:
    result = listing.compare(before, after)
    stream.write(
        f"同じ {result.same} 個、無い {len(result.missing)} 個、違う {len(result.different)} 個\n"
    )
    if result.ok:
        stream.write("合格: 写す前と後が一致した。\n")
        return OK
    again = sorted([*result.missing, *result.different])
    if args.recopy is not None:
        folder = args.recopy.absolute()
        folder.mkdir(parents=True, exist_ok=False)
        stream.write("今の Mac で写し直す命令（このフォルダを今の Mac の同じ場所に置いてから）:\n")
        for root in (REPO, HOME):
            names = [name for where, name in again if where == root]
            if names:
                path = folder / f"recopy_{root}.nul"
                _write_names(path, names)
                # 大きさと時刻が同じで中身が違う物も写し直すため、中身で比べさせる。
                stream.write(_rsync(roots, root, path, DEFAULT_TARGET, "--checksum") + "\n")
    for root, name in again[:20]:
        stream.write(f"- {root}:{name}\n")
    stream.write("不合格: 写し直して、hash からやり直す。\n")
    return STOPPED


def _show(results: Sequence[checks.Check], stream: TextIO) -> int:
    failed = waiting = 0
    for item in results:
        word = "不合格" if item.problems else "人間が目で確かめる" if item.human else "合格"
        failed += bool(item.problems)
        waiting += not item.problems and bool(item.human)
        tail = f"（{item.detail}）" if item.detail else ""
        stream.write(f"{word}: {item.name}{tail}\n")
        for problem in item.problems:
            stream.write(f"  - {problem}\n")
        for look in item.human:
            stream.write(f"  - 目で確かめる: {look}\n")
    stream.write(
        f"\n{len(results)} 項目のうち、不合格 {failed} 項目、人間が目で確かめる {waiting} 項目\n"
    )
    return STOPPED if failed else LOOK if waiting else OK
