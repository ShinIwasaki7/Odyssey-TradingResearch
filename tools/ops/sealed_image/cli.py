"""封印のデータを、暗号化したディスクイメージに置くためのツールの入口（D71 第3.12節）。

使い方: `uv run python -m tools.ops.sealed_image <部分命令>`（リポジトリのルートディレクトリで、
**人間が**実行する）。

- `list`: イメージに入れる物・残す物・止める物の一覧を出す。入れる物が Claude に読ませない設定に
  あるかを、手元と main（`git fetch` で取り直す）の両方で見る。
- `commands`: イメージを作る・開く・閉じる命令を出す（ツールは実行しない）。
- `copy`: 開いたイメージへ写し、SHA-256 で照合する。元は消さない。止める物か、Claude に読ませない
  設定（手元と main の両方）に無い物が 1 つでもあれば、何も写さずに止まる。
- `verify`: イメージの中の全部のファイルを読み直し、イメージの中の一覧と比べる。
- `s3-commands`: S3 の `sealed/` の一覧を保存する命令を出す（ツールは AWS を呼ばない）。
- `compare-s3`: 保存した一覧と移行の一覧を、手元と比べ、S3 にしか無い物を出す。
- `removal-commands`: 新しく受け入れて写した物の元と写しを、その場で比べ直し、人間が自分で実行する、
  消す命令の文を出す。**ツールは元を消さない**。初回に写した物には出さない。
- `link`: 元の場所に何も無い所にだけ、イメージの中を指すリンクを張る。引っ越し先で全部張り終えると、
  初回の写しが終わったことを、イメージの中の一覧に書く。
- `status`: イメージが開いているか、リンクの先があるか、イメージの外に残っている実体が無いか。

イメージの開く場所は `configs/sealed/disk_image.yaml` の `mount_point`（人間が決める）。

終了コード: 0 = 済んだ、1 = 合わない物・残っている物がある、2 = 前提・引数の誤り
（止めた）。出すのは、ファイルの名前・大きさ・SHA-256・件数だけで、中身は出さない。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from shlex import quote
from typing import Final

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.sealed_image import SEALED_IMAGE_PATH, load_sealed_mount
from tools.ops.sealed_image.copying import (
    copy_units,
    finish_initial,
    load_record,
    unit_files,
    verify_image,
)
from tools.ops.sealed_image.deny import (
    SETTINGS_PATH,
    DenyRules,
    load_deny_rules,
    parse_deny_rules,
    settings_at_main,
)
from tools.ops.sealed_image.image import (
    ImageReader,
    attached_image,
    commands_text,
    default_image_file,
    require_open,
)
from tools.ops.sealed_image.links import (
    link_problem,
    make_links,
    originals_to_remove,
    removal_commands,
)
from tools.ops.sealed_image.places import (
    Plan,
    SealedImageError,
    Unit,
    committed_file,
    local_path,
    scan,
    tracked_files,
)
from tools.ops.sealed_image.s3 import (
    compare,
    download_commands,
    listing_command,
    read_listing,
)

__all__ = ["main"]

#: 研究の保存先（S3）のバケット（D37）。
_BUCKET: Final = "odyssey-research-bucket"


def _size(count: int) -> str:
    return f"{count / 1024**2:,.1f} MB"


def _plan(args: argparse.Namespace) -> Plan:
    return scan(repo=args.repo_root, home=args.home, tracked=tracked_files(args.repo_root))


def _unit_size(unit: Unit, args: argparse.Namespace) -> tuple[int, int]:
    root = local_path(unit.name, repo=args.repo_root, home=args.home)
    files = unit_files(root, unit)
    return len(files), sum(path.stat().st_size for path in files.values())


def _print_stops(plan: Plan) -> None:
    print(f"止める物（{len(plan.stops)} 件。イメージに入れない。人間が見て決める）:")
    for name, reason in plan.stops:
        print(f"  {name}: {reason}")


def _list(args: argparse.Namespace) -> int:
    plan = _plan(args)
    sizes = {unit: _unit_size(unit, args) for unit in plan.units}
    total = sum(size for _count, size in sizes.values())
    print(f"イメージに入れる物（{len(plan.units)} 件、{_size(total)}）:")
    for unit, (count, size) in sizes.items():
        how = "リンクにする" if unit.linked else "リンクは張らない"
        print(f"  {unit.name}: {count} ファイル、{_size(size)}、{how}。{unit.reason}")
    groups = Counter((str(Path(name).parent), reason) for name, reason in plan.kept)
    print("残す物（2024 年以降を含まないと確かめた物。git で管理するファイルは書かない）:")
    for (folder, reason), count in sorted(groups.items()):
        print(f"  {folder}/ の下の {count} 件: {reason}")
    print(f"もう張ってあるリンク: {len(plan.links)} 件")
    local = _readable_by_claude(plan, args, load_deny_rules(args.repo_root))
    at_main: list[str] | None = None
    try:
        at_main = _readable_by_claude(plan, args, _rules_at_main(args.repo_root))
    except SealedImageError as error:
        print(f"main の設定では確かめられない: {error}")
    readable = _where_readable(local, at_main)
    print(f"入れる物のうち、Claude に読ませない設定に無い物: {len(readable)} 件")
    for line in readable:
        print(f"  {line}")
    _print_stops(plan)
    if args.json is not None:
        payload = {
            "units": [
                {"name": unit.name, "folder": unit.folder, "linked": unit.linked}
                for unit in plan.units
            ],
            "links": [{"name": link.name, "target": link.target} for link in plan.links],
            "readable_by_claude": local,
            "readable_by_claude_at_main": at_main,
            "stops": [{"name": name, "reason": reason} for name, reason in plan.stops],
        }
        with args.json.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1)
    return 1 if plan.stops or readable or at_main is None else 0


def _rules_at_main(repo: Path) -> DenyRules:
    """main に入っている断りの行（取得か読み取りに失敗したら止める）。"""
    return parse_deny_rules(settings_at_main(repo), f"main の {SETTINGS_PATH}")


def _where_readable(local: Sequence[str], at_main: Sequence[str] | None) -> list[str]:
    """断られていない物の名前と、どちらの設定に無いか（`None` は、main を読めなかった）。"""

    def state(name: str, missing: Sequence[str] | None) -> str:
        if missing is None:
            return "確かめられない"
        return "無い" if name in missing else "ある"

    return [
        f"{name}（手元の設定: {state(name, local)}、main の設定: {state(name, at_main)}）"
        for name in sorted({*local, *(at_main or ())})
    ]


def _readable_by_claude(plan: Plan, args: argparse.Namespace, rules: DenyRules) -> list[str]:
    """入れる物のうち、読むのを断られていないファイルがある物の名前（D71 第7.4節の 78）。"""
    found = []
    for unit in plan.units:
        root = local_path(unit.name, repo=args.repo_root, home=args.home)
        if not all(rules.covers(path) for path in unit_files(root, unit).values()):
            found.append(unit.name)
    return found


def _mount(args: argparse.Namespace) -> Path:
    mount = load_sealed_mount(args.repo_root)
    if mount is None:
        raise SealedImageError(
            f"イメージの開く場所が決まっていない（{SEALED_IMAGE_PATH} の mount_point）"
        )
    return mount


def _commands(args: argparse.Namespace) -> int:
    mount = _mount(args)
    print(commands_text(mount, args.image or default_image_file(mount, args.home)))
    return 0


def _copy(args: argparse.Namespace, reader: ImageReader) -> int:
    mount = require_open(load_sealed_mount(args.repo_root), reader)
    plan = _plan(args)
    if plan.stops:
        _print_stops(plan)
        raise SealedImageError("止める物があるので、何も写していない")
    # 手元の行だけでは、ほかのチェックアウトから始めた Claude に効かないので、main の設定でも見る。
    readable = _where_readable(
        _readable_by_claude(plan, args, load_deny_rules(args.repo_root)),
        _readable_by_claude(plan, args, _rules_at_main(args.repo_root)),
    )
    if readable:
        raise SealedImageError(
            "Claude に読ませない設定に無い物があるので、何も写していない。.claude/settings.json の"
            "断りに行を足す PR を先に main に入れ、手元にも取り込む:\n  " + "\n  ".join(readable)
        )
    record = copy_units(plan.units, mount=mount, repo=args.repo_root, home=args.home, say=print)
    print(f"イメージの中: {len(record.files)} ファイル、{_size(sum(i.size for i in record.files))}")
    print("元のファイルは消していない。")
    return 0


def _verify(args: argparse.Namespace, reader: ImageReader) -> int:
    record = verify_image(require_open(load_sealed_mount(args.repo_root), reader))
    print(f"イメージの中の {len(record.files)} ファイルは、全部、一覧の SHA-256 と同じ")
    return 0


def _s3_commands(args: argparse.Namespace) -> int:
    print("# 人間が、読むだけの権限のプロファイルで実行する（ツールは AWS を呼ばない）")
    print(listing_command(args.bucket, args.out))
    return 0


def _compare_s3(args: argparse.Namespace, reader: ImageReader) -> int:
    mount = load_sealed_mount(args.repo_root)
    opened = None
    if mount is not None and mount.is_dir():
        opened = require_open(mount, reader)
    else:
        print("イメージは開いていない（元の場所だけを手元として見る）")
    result = compare(
        read_listing(args.listing),
        args.inventory,
        repo=args.repo_root,
        home=args.home,
        mount=opened,
    )
    print(f"手元と SHA-256 まで同じ: {len(result.same)} 件")
    for title, keys in (
        ("S3 にしか無い物", result.only_on_s3),
        ("大きさか SHA-256 が違う物", result.different),
        ("移行の一覧に SHA-256 が無く、確かめられない物", result.unconfirmed),
    ):
        print(f"{title}: {len(keys)} 件")
        for key in keys:
            print(f"  {key}")
    if result.only_on_s3 and mount is not None:
        print("# S3 にしか無い物を、開いたイメージの中へ下ろす命令（人間が実行する）。")
        print("# 下ろした後に、copy（一覧に足す）と compare-s3 をもう一度実行する。")
        for line in download_commands(result.only_on_s3, bucket=args.bucket, mount=mount):
            print(line)
    return 0 if result.complete else 1


def _link(args: argparse.Namespace, reader: ImageReader) -> int:
    mount = require_open(load_sealed_mount(args.repo_root), reader)
    record = load_record(mount)
    if record is None:
        raise SealedImageError("イメージの中に一覧が無い（copy をまだ実行していない）")
    result = make_links(
        record, mount=mount, repo=args.repo_root, home=args.home, committed=committed_file
    )
    print(
        f"張ったリンク: {len(result.made)} 件、もう張ってあったリンク: {len(result.present)} 件、"
        f"張らずに残した物: {len(result.left)} 件"
    )
    for name in result.made:
        print(f"  張った: {name}")
    for name, why in result.left:
        print(f"  残した: {name}: {why}")
    if not record.initial_done and result.left:
        print(
            "初回の終わりは、まだ書いていない。残した物を片づけて link が全部終わるまで、新しく"
            "受け入れた物を copy しない（初回の物の扱いになり、消す命令の文が出なくなる）。"
        )
    if not record.initial_done and not result.left:
        plan = _plan(args)
        if plan.units or plan.stops:
            print("初回の写しが終わったことは書いていない。イメージの外に、次の実体が残っている:")
            for name in (*(unit.name for unit in plan.units), *(name for name, _ in plan.stops)):
                print(f"  {name}")
            print("引っ越し先なら、人間が中を見て手で消してから、もう一度 link を実行する。")
            return 1
        finish_initial(record, mount)
        print("初回の写しが終わったことを、イメージの中の一覧に書いた。")
    return 1 if result.left else 0


def _removal_commands(args: argparse.Namespace, reader: ImageReader) -> int:
    mount = require_open(load_sealed_mount(args.repo_root), reader)
    record = load_record(mount)
    if record is None:
        raise SealedImageError("イメージの中に一覧が無い（copy をまだ実行していない）")
    originals = originals_to_remove(
        args.unit,
        record,
        mount=mount,
        repo=args.repo_root,
        home=args.home,
        committed=committed_file,
    )
    print(f"今、元と写しの SHA-256 が同じと確かめた物（{len(originals.files)} ファイル）:")
    for item in originals.files:
        print(f"  {item.name}\t{item.size}\t{item.sha256}")
    print("# ツールは何も消していない。一覧を見て、消すのは人間が自分で行う（1 つずつ実行する）。")
    print(
        "# 時間を空けたとき・元が変わったかもしれないときは、この命令をもう一度実行して比べ直す。"
    )
    print("# 途中まで消した後に続けるときは、消し終えた物を --unit から外して、もう一度実行する。")
    for line in removal_commands(originals):
        print(line)
    print("# 消した後に、リンクを張る")
    print(
        "uv run python -m tools.ops.sealed_image"
        f" --repo-root {quote(str(args.repo_root))} --home {quote(str(args.home))} link"
    )
    return 0


def _status(args: argparse.Namespace, reader: ImageReader) -> int:
    mount = load_sealed_mount(args.repo_root)
    plan = _plan(args)
    problems = [f"{name}: {reason}" for name, reason in plan.stops]
    opened = mount is not None and mount.is_dir()
    if mount is None:
        print(f"イメージの開く場所: 決まっていない（{SEALED_IMAGE_PATH}）")
    elif opened:
        require_open(mount, reader)
        print(f"イメージ: 開いている（{mount}。使い終わったら閉じる）")
    else:
        print(f"イメージ: 閉じている（{mount}）")
    for link in plan.links:
        place = local_path(link.name, repo=args.repo_root, home=args.home)
        problem = "開く場所が決まっていない" if mount is None else None
        if mount is not None:
            problem = link_problem(place, mount, link.name)
            if problem is None and opened and not place.is_dir():
                problem = "リンクの先がイメージの中に無い"
        if problem is not None:
            problems.append(f"{link.name}: {problem}（リンク）")
    print(f"リンク: {len(plan.links)} 件")
    print(f"イメージの外に残っている実体: {len(plan.units)} 件")
    for unit in plan.units:
        print(f"  {unit.name}")
    print(f"直す物: {len(problems)} 件")
    for line in problems:
        print(f"  {line}")
    return 1 if plan.units or problems else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.sealed_image",
        description="封印のデータを、暗号化したディスクイメージに置く（人間が実行する）",
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="リポジトリ")
    parser.add_argument("--home", type=Path, default=Path.home(), help="ホームのフォルダ")
    sub = parser.add_subparsers(dest="command", required=True)
    listed = sub.add_parser("list", help="イメージに入れる物の一覧")
    listed.add_argument("--json", type=Path, help="一覧を書くファイル（上書きしない）")
    commands = sub.add_parser("commands", help="イメージを作る・開く・閉じる命令を出す")
    commands.add_argument("--image", type=Path, help="イメージのファイル（既定はホームの直下）")
    sub.add_parser("copy", help="開いたイメージへ写して照合する（元は消さない）")
    sub.add_parser("verify", help="イメージの中の物を、一覧と比べる")
    s3 = sub.add_parser("s3-commands", help="S3 の sealed/ の一覧を保存する命令を出す")
    s3.add_argument("--bucket", default=_BUCKET, help="研究の保存先の名前")
    s3.add_argument("--out", type=Path, required=True, help="一覧を保存するファイル")
    against = sub.add_parser("compare-s3", help="S3 の sealed/ の一覧を、手元と比べる")
    against.add_argument("--listing", type=Path, required=True, help="保存した S3 の一覧")
    against.add_argument(
        "--inventory", type=Path, action="append", default=[], help="移行の一覧（何回でも書ける）"
    )
    against.add_argument("--bucket", default=_BUCKET, help="研究の保存先の名前")
    sub.add_parser("link", help="元の場所に何も無い物に、リンクを張る")
    removal = sub.add_parser(
        "removal-commands", help="元と写しを比べ直し、人間が消す命令の文を出す（何も消さない）"
    )
    removal.add_argument(
        "--unit", action="append", required=True, help="消す元の名前（何回でも書ける）"
    )
    sub.add_parser("status", help="イメージ・リンク・残っている実体を見る")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    reader: ImageReader = attached_image,
) -> int:
    args = _parser().parse_args(argv)
    args.repo_root = args.repo_root.resolve()
    args.home = args.home.resolve()
    try:
        match args.command:
            case "list":
                return _list(args)
            case "commands":
                return _commands(args)
            case "copy":
                return _copy(args, reader)
            case "verify":
                return _verify(args, reader)
            case "s3-commands":
                return _s3_commands(args)
            case "compare-s3":
                return _compare_s3(args, reader)
            case "link":
                return _link(args, reader)
            case "removal-commands":
                return _removal_commands(args, reader)
            case _:
                return _status(args, reader)
    except (SealedImageError, ConfigError, OSError) as error:
        print(f"止めた: {error}", file=sys.stderr)
        return 2
