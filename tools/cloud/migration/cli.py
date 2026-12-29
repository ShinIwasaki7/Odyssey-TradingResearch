"""移すツールの入口（`python -m tools.cloud.migration <部分命令>`）。

部分命令:

- ``plan``: 移すものの一覧を作る（手元だけ。AWS を呼ばない）。振り分けの数と大きさ、最終検証の
  計算の詳細として Mac に残した件数を出す。まとまりの一部だけの指定・移さない物を含むまとまり・
  最終検証の run の識別子が読めない場合は、一覧を作らずに止まる（D37 §6.4 の 7・B と C）。
- ``speedtest``: 送り出しの速さを測る。``--go`` が無ければ下見だけ。
- ``upload``: 一覧のとおりに上げる。下見でも、一覧の置き先を振り分けの規則で判定し直し、まとまりの
  手元が一覧と同じかを確かめる（違えば止まる。D37 §6.4 の A・7・B）。``--go`` が無ければ下見だけ。
  ``--go`` には
  ``--provider-terms-confirmed``（データの提供元の保存の条件を人間が読んで「よい」と確かめた印。
  D37 §6.1 の 1）が要る。
- ``verify``: 研究の保存先と一覧を照らし、消してよい手元のファイルの一覧を書く。``--go`` が
  無ければ下見だけ。

終了コード: 0 = すべて済んだ（下見を含む）、1 = 上げられない・合わない物がある・保存先に届かない、
2 = 引数・一覧・前提の誤り（ふつうは何も呼ばない。上げる直前の置き先の判定し直しで止まったときは、
それより前の物は上がっている。一覧を作り直して実行し直す）。

**手元のファイルを消さない。** AWS を呼ぶのは ``--go`` のときだけ。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

from tools.cloud.migration.classify import (
    FINAL_RUN_RULE,
    RESEARCH,
    SEALED,
    local_facts,
    local_file,
)
from tools.cloud.migration.inventory import (
    Inventory,
    InventoryError,
    build_inventory,
    check_local,
    load_inventory,
    save_inventory,
)
from tools.cloud.migration.store import (
    DEFAULT_PROFILE,
    MigrationStore,
    StoreError,
    aws_session,
    s3_client,
)
from tools.cloud.migration.transfer import (
    report_bytes,
    save_verify_record,
    speedtest,
    speedtest_key,
    upload,
    verify,
    verify_report,
)

__all__ = ["main"]

_MIB: Final = 1024 * 1024
_GIB: Final = 1024 * _MIB

#: `--go` のときだけ呼ぶ、S3 の client を作る関数（テストで偽物に差し替える）。
ClientFactory = Callable[[str], Any]
#: 版管理のファイルの一覧を返す関数（テストで差し替える）。
TrackedReader = Callable[[Path], frozenset[str]]


def _default_client(profile: str) -> Any:
    return s3_client(aws_session(profile=profile))


def git_tracked(root: Path) -> frozenset[str]:
    """`root` の worktree で版管理されている `data/`・`runs/` の下のファイル（手元に残す）。"""
    completed = subprocess.run(  # noqa: S603 - 決まった引数の git だけ
        ["git", "-C", str(root), "ls-files", "-z", "--", "data", "runs"],  # noqa: S607
        capture_output=True,
        check=True,
    )
    return frozenset(name for name in completed.stdout.decode("utf-8").split("\0") if name)


def _size(n: int) -> str:
    if n >= _GIB:
        return f"{n / _GIB:.2f} GiB"
    return f"{n / _MIB:.1f} MiB"


def _summary(inventory: Inventory, out: TextIO) -> None:
    by_area: Counter[str] = Counter()
    bytes_by_area: Counter[str] = Counter()
    by_rule: Counter[str] = Counter()
    for entry in inventory.entries:
        by_area[entry.area] += 1
        bytes_by_area[entry.area] += entry.size
        by_rule[entry.rule] += 1
    out.write(
        f"一覧の時刻: {inventory.created_at_utc}（記録の場所 {inventory.migration_prefix}）\n"
    )
    for area, label in ((RESEARCH, "研究の場所"), (SEALED, "封印の場所 sealed/")):
        out.write(f"{label}: {by_area[area]} 件、{_size(bytes_by_area[area])}\n")
    for rule, count in sorted(by_rule.items()):
        out.write(f"  規則 {rule}: {count} 件\n")
    keep = len({entry.path for entry in inventory.entries if entry.keep_on_mac})
    out.write(f"手元に残すファイル（消してよい一覧に入れない）: {keep} 件\n")
    reasons = Counter(item.rule for item in inventory.skipped)
    out.write(
        "最終検証の計算の詳細として Mac に残した（移さない）: "
        f"{reasons.pop(FINAL_RUN_RULE, 0)} 件\n"
    )
    for rule, count in sorted(reasons.items()):
        out.write(f"移さない（{rule}）: {count} 件\n")


def _cmd_plan(args: argparse.Namespace, out: TextIO, tracked_reader: TrackedReader) -> int:
    root = Path(args.root).resolve()
    out_path = Path(args.out).resolve()
    if out_path.is_relative_to(root):
        raise InventoryError("一覧はリポジトリの外に書く（--out）")
    try:
        tracked = tracked_reader(root)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise InventoryError(
            f"版管理のファイルの一覧を読めない（--root が worktree か）: {exc}"
        ) from exc
    inventory = build_inventory(
        root,
        args.sources,
        tracked=tracked,
        facts=local_facts(root),
        now=datetime.now(UTC),
    )
    save_inventory(inventory, out_path)
    _summary(inventory, out)
    out.write(f"一覧を書いた: {out_path}\n")
    return 0


def _store(args: argparse.Namespace, client_factory: ClientFactory) -> MigrationStore:
    return MigrationStore(bucket=args.bucket, client=client_factory(args.profile))


def _cmd_speedtest(args: argparse.Namespace, out: TextIO, client_factory: ClientFactory) -> int:
    size = int(args.megabytes) * _MIB
    if size <= 0:
        raise InventoryError("--megabytes は 1 以上")
    # 量の見積りだけに使う（上げない）ので、置き先の判定し直しはしない。
    total = (
        load_inventory(Path(args.inventory), facts=None).total_bytes() if args.inventory else None
    )
    now = datetime.now(UTC)
    key = speedtest_key(now)
    if not args.go:
        out.write(
            f"下見: 人工のバイト列 {_size(size)} を s3://{args.bucket}/{key} に上げて時間を測る\n"
        )
        out.write("移す係は消せないので、測りの物は残る（README の手順で人間が消してよい）\n")
        out.write("上げるには同じ引数に --go を足す\n")
        return 0
    result = speedtest(_store(args, client_factory), size=size, now=now, out=out)
    rate = result.bytes_per_second
    out.write(f"上げた: {result.key}（{_size(result.size)}、{result.seconds:.1f} 秒）\n")
    out.write(f"速さ: {rate / 1024:.1f} KiB/秒\n")
    out.write(f"1 GiB あたり: 約 {result.hours_for(_GIB):.1f} 時間\n")
    if total is not None:
        out.write(f"一覧の全部（{_size(total)}）: 約 {result.hours_for(total):.1f} 時間\n")
    return 0


def _check_local(inventory: Inventory, root: Path) -> list[str]:
    missing: list[str] = []
    for path in sorted({entry.path for entry in inventory.entries}):
        if not local_file(root, path).is_file():
            missing.append(path)
    return missing


def _cmd_upload(args: argparse.Namespace, out: TextIO, client_factory: ClientFactory) -> int:
    root = Path(args.root).resolve()
    facts = local_facts(root)
    inventory = load_inventory(Path(args.inventory), facts=facts)
    missing = _check_local(inventory, root)
    _summary(inventory, out)
    if missing:
        out.write(
            f"手元に無いファイルが {len(missing)} 件ある（一覧を作り直す）: {missing[0]} ほか\n"
        )
        return 2
    check_local(inventory, root)
    if not args.go:
        out.write(f"下見: s3://{args.bucket}/ に上の物を上げる（既に在る物は上書きしない）\n")
        out.write("上げるには、提供元の条件を読んだうえで --go --provider-terms-confirmed を足す\n")
        return 0
    if not args.provider_terms_confirmed:
        out.write(
            "止めた: --provider-terms-confirmed が無い（データの提供元の保存の条件を人間が読み、"
            "「よい」と確かめてから。D37 §6.1）\n"
        )
        return 2
    result = upload(inventory, root, _store(args, client_factory), facts=facts, out=out)
    counts = result.counts()
    out.write("結果: " + "、".join(f"{name} {count}" for name, count in counts.items()) + "\n")
    out.write(f"上げた量: {_size(result.uploaded_bytes)}（{result.seconds / 60:.1f} 分）\n")
    if not result.complete:
        out.write("上げられなかった物がある（上の行の conflict・changed・held を見る）\n")
        return 1
    out.write("全部が保存先にある。次は verify\n")
    return 0


def _cmd_verify(args: argparse.Namespace, out: TextIO, client_factory: ClientFactory) -> int:
    root = Path(args.root).resolve()
    inventory = load_inventory(Path(args.inventory), facts=local_facts(root))
    report_path = Path(args.report).resolve()
    deletable_path = report_path.with_name(report_path.stem + "_deletable.txt")
    for target in (report_path, deletable_path):
        if target.exists():
            raise InventoryError(f"報告のファイルが既にある（上書きしない）: {target}")
    if not args.go:
        out.write(
            f"下見: {len(inventory.entries)} 件を s3://{args.bucket}/ から読み直して照らす"
            f"（{_size(inventory.total_bytes())} を受け取る）\n"
        )
        out.write(f"報告: {report_path} と {deletable_path}\n")
        out.write("照らすには同じ引数に --go を足す\n")
        return 0
    store = _store(args, client_factory)
    result = verify(inventory, root, store, out=out)
    now = datetime.now(UTC)
    report = verify_report(inventory, result, now=now)
    data = report_bytes(report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("xb") as handle:
        handle.write(data)
    with deletable_path.open("x", encoding="utf-8") as handle:
        handle.write("".join(f"{path}\n" for path in result.deletable))
    key = save_verify_record(store, inventory, data, now=now)
    counts = result.counts()
    out.write("結果: " + "、".join(f"{name} {count}" for name, count in counts.items()) + "\n")
    out.write(f"報告: {report_path}（保存先の写し {key}）\n")
    out.write(f"消してよい手元のファイル: {len(result.deletable)} 件（{deletable_path}）\n")
    if result.local_changed:
        out.write(
            f"手元が一覧と違うため消してよい一覧に入れなかった: {len(result.local_changed)} 件"
            "（一覧を作り直して上げ直す）\n"
        )
    out.write("ツールは何も消していない。消すのは一覧を見た人間が名前で行う\n")
    return 0 if result.complete and not result.local_changed else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.cloud.migration",
        description="価格データと runs/ を研究の保存先（S3）へ移すツール（D37 §6）。"
        "手元は消さない。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="移すものの一覧を作る（AWS を呼ばない）")
    plan.add_argument(
        "--root",
        required=True,
        help="リポジトリのルートディレクトリ（ふだん `git pull` を実行しているフォルダ）",
    )
    plan.add_argument(
        "--out", required=True, help="一覧を書くファイル（リポジトリの外。上書きしない）"
    )
    plan.add_argument("sources", nargs="+", help="移すもの（data/・runs/ の下の相対の名前）")

    def aws_args(command: argparse.ArgumentParser) -> None:
        command.add_argument("--bucket", required=True, help="研究の保存先の名前")
        command.add_argument(
            "--profile",
            default=DEFAULT_PROFILE,
            help=f"名乗るプロファイル（既定 {DEFAULT_PROFILE}）",
        )
        command.add_argument("--go", action="store_true", help="AWS を呼ぶ（無ければ下見だけ）")

    speed = sub.add_parser("speedtest", help="送り出しの速さを測る")
    aws_args(speed)
    speed.add_argument("--megabytes", type=int, default=100, help="上げる大きさ（MiB。既定 100）")
    speed.add_argument("--inventory", help="全部にかかる時間を見積もる一覧（任意）")

    up = sub.add_parser("upload", help="一覧のとおりに上げる")
    aws_args(up)
    up.add_argument("--inventory", required=True, help="plan が書いた一覧")
    up.add_argument("--root", required=True, help="リポジトリのルートディレクトリ（plan と同じ）")
    up.add_argument(
        "--provider-terms-confirmed",
        action="store_true",
        help="データの提供元の保存の条件を人間が読んで「よい」と確かめた（--go に要る）",
    )

    check = sub.add_parser("verify", help="保存先と一覧を照らす（読み直して SHA-256 を数える）")
    aws_args(check)
    check.add_argument("--inventory", required=True, help="plan が書いた一覧")
    check.add_argument(
        "--root",
        required=True,
        help="リポジトリのルートディレクトリ（手元が一覧と同じかを数え直す）",
    )
    check.add_argument("--report", required=True, help="照合の報告を書くファイル（上書きしない）")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    out: TextIO | None = None,
    client_factory: ClientFactory = _default_client,
    tracked_reader: TrackedReader = git_tracked,
) -> int:
    stream = out if out is not None else sys.stdout
    args = _parser().parse_args(argv)
    try:
        if args.command == "plan":
            return _cmd_plan(args, stream, tracked_reader)
        if args.command == "speedtest":
            return _cmd_speedtest(args, stream, client_factory)
        if args.command == "upload":
            return _cmd_upload(args, stream, client_factory)
        return _cmd_verify(args, stream, client_factory)
    except InventoryError as exc:
        stream.write(f"誤り: {exc}\n")
        return 2
    except StoreError as exc:
        stream.write(f"保存先に届かない・断られた: {exc}\n")
        stream.write("同じ引数で実行し直すと、済んだ物は飛ばして続きから進む\n")
        return 1
