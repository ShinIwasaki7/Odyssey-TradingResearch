"""退避の写し（研究の保存先のバケットの中身を、そのままの形で手元に下ろしたフォルダ）の照合
（D71 §3.3 の 2・3）。

退避の写しの場所は、リポジトリの外の 1 か所 `~/odyssey_s3_return/` に固定する（仮決定 6）。中は次の
2 つ（仮決定 48）。

- `listing.json`: 下ろす前に保存した、バケットの全部の一覧（物の名前 `Key` と大きさ `Size`）。
- `bucket/`: バケットの中身（`sealed/` のほか）。名前は S3 の物の名前と同じ。

ほかに、戻し始めたフォルダの記録 `restoring.json` を `restore --go` が書く（途中で止まった後の
実行が、手元にできた途中までの版のディレクトリを「手元が正本」と読まないため）。

照合は、一覧の名前と大きさに加えて、手元に SHA-256 の記録がある物は SHA-256 も比べる。記録は次の
2 つ。同じ名前の記録が 2 つ以上あれば、一番新しい物を使う（前の移行の後に書き直した物を、食い違いと
読まない。仮決定 49）。

- 正本を S3 に切り替えたときの一覧（`runs/runner/switched/<カード>.json` の `matched_on_s3`）。
- 2026-12 の移行の一覧（`~/odyssey_migration/<日付>/`。照合の報告 `verify.json` で「一致」になった
  物だけ）。このうち `data/` の物は、上げた後に手元から消した入力データを含む（S3 だけが持つ）ので、
  一覧にも手元にも無ければ止める。

中身は SHA-256 を数えるだけで、開いて解釈しない（成績を読まない）。
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from tools.cloud.migration.classify import RESEARCH, SEALED_PREFIX
from tools.cloud.migration.inventory import InventoryError, load_inventory
from tools.cloud.one_job import PROJECT_TAG
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.disk import file_digest
from tools.ops.research_runner.state import write_json
from tools.ops.research_runner.store import RESEARCH_STORE_REGION, check_key

__all__ = [
    "BUCKET_DIR",
    "LISTING_FILE",
    "MIGRATION_ROOT",
    "STASH_ROOT",
    "RESTORING_FILE",
    "Digests",
    "Listing",
    "Record",
    "aws_commands",
    "load_listing",
    "load_restoring",
    "migration_records",
    "newest",
    "save_restoring",
    "switched_records",
    "verify",
]

#: 退避の写しの場所（D71 仮決定 6 で固定。Claude に読ませない設定 `.claude/settings.json` が、この
#: 場所の時間で変わるスプレッドの表の値のファイルを断っている）。
STASH_ROOT: Final = Path.home() / "odyssey_s3_return"
#: 2026-12 の移行の一覧と照合の報告の場所（D71 §2.3）。
MIGRATION_ROOT: Final = Path.home() / "odyssey_migration"
LISTING_FILE: Final = "listing.json"
BUCKET_DIR: Final = "bucket"
RESTORING_FILE: Final = "restoring.json"
#: Finder が作る印のファイル（比べない）。
_IGNORED_NAMES: Final = frozenset({".DS_Store"})


@dataclass(frozen=True, slots=True)
class Listing:
    """保存した一覧（`objects` は `sealed/` のほかの物の名前 → 大きさ）。"""

    objects: dict[str, int]
    #: 封印の区分の物の数（名前は出さない・下ろさない）。
    sealed: int


@dataclass(frozen=True, slots=True)
class Record:
    """手元に残っている SHA-256 の記録 1 つ。"""

    sha256: str
    #: 記録した時刻（UTC の `YYYY-MM-DDTHH:MM:SSZ`。文字列の順 = 時刻の順）。
    at: str
    #: 出どころ（食い違いの文に出す）。
    source: str
    #: S3 が正本の物か（一覧に無ければ失われている）。
    canonical: bool


def aws_commands(bucket: str, profile: str, stash: Path) -> list[tuple[str, str]]:
    """人間が実行する命令（説明と命令の組。この順に実行する）。"""
    listing = shlex.quote(str(stash / LISTING_FILE))
    partial = shlex.quote(str(stash / f"{LISTING_FILE}.partial"))
    target = shlex.quote(str(stash / BUCKET_DIR))
    common = f"--profile {shlex.quote(profile)} --region {RESEARCH_STORE_REGION}"
    return [
        (
            "AWS の計算機が 0 台かを確かめる（`[]` と出れば 0 台。0 台でなければ、先へ進まない）",
            f"aws ec2 describe-instances {common} --filters "
            f"'Name=tag:{PROJECT_TAG[0]},Values={PROJECT_TAG[1]}' "
            "'Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down' "
            "--query 'Reservations[].Instances[].InstanceId' --output json",
        ),
        ("退避の写しのフォルダを作る", f"mkdir -p {target}"),
        (
            "バケットの全部の一覧（名前と大きさ）を保存する",
            f"aws s3api list-objects-v2 {common} --bucket {bucket} "
            f"--query 'Contents[].{{Key: Key, Size: Size}}' --output json > {partial} "
            f"&& mv {partial} {listing}",
        ),
        (
            "下ろす物の大きさと、ディスクの空きを確かめる",
            "uv run python -m tools.ops.bring_home listing",
        ),
        (
            f"封印の区分（{SEALED_PREFIX}）のほかの全部を下ろす（途中で止まったら、同じ命令を"
            "もう一度実行する）",
            f"aws s3 sync s3://{bucket} {target} {common} --exclude '{SEALED_PREFIX}*' "
            "--exact-timestamps --only-show-errors",
        ),
    ]


def load_listing(stash: Path) -> Listing:
    """保存した一覧を読む（形が違えば `ToolFailure`）。"""
    path = stash / LISTING_FILE
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ToolFailure(f"バケットの一覧 {path} を読めない: {type(exc).__name__}") from exc
    if not isinstance(rows, list) or not rows:
        raise ToolFailure(f"バケットの一覧 {path} が空か、並びでない")
    objects: dict[str, int] = {}
    sealed = 0
    for row in rows:
        key = row.get("Key") if isinstance(row, dict) else None
        size = row.get("Size") if isinstance(row, dict) else None
        if not isinstance(key, str) or type(size) is not int or size < 0:
            raise ToolFailure(f"バケットの一覧 {path} の行の形が違う")
        if key.startswith(SEALED_PREFIX):
            sealed += 1
            continue
        if key.endswith("/") and size == 0:
            continue  # ディレクトリの印（0 バイトの物）
        try:
            check_key(key)
        except ValueError as exc:
            raise ToolFailure(f"バケットの一覧に、手元に置けない名前がある: {key!r}") from exc
        if key in objects:
            raise ToolFailure(f"バケットの一覧に同じ名前が 2 回ある: {key}")
        objects[key] = size
    return Listing(objects, sealed)


def load_restoring(stash: Path) -> frozenset[str]:
    """前の実行が戻し始めたフォルダ（無ければ空。読めなければ `ToolFailure`）。"""
    path = stash / RESTORING_FILE
    if not path.exists():
        return frozenset()
    try:
        names = json.loads(path.read_text(encoding="utf-8"))["folders"]
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise TypeError("folders")
    except (OSError, ValueError, LookupError, TypeError) as exc:
        raise ToolFailure(f"戻し始めたフォルダの記録 {path} を読めない") from exc
    return frozenset(names)


def save_restoring(stash: Path, folders: Iterable[str]) -> None:
    """戻し始めるフォルダを書く（1 つ目の物を置く前に呼ぶ）。"""
    write_json(stash / RESTORING_FILE, {"folders": sorted(folders)})


class Digests:
    """ファイルの SHA-256 を 1 回だけ数える（照合と、置く前の比べで同じ値を使う）。"""

    def __init__(self) -> None:
        self._known: dict[Path, str] = {}

    def of(self, path: Path) -> str:
        found = self._known.get(path)
        if found is None:
            try:
                found = file_digest(path)[1]
            except OSError as exc:
                raise ToolFailure(f"{path} を読めない: {type(exc).__name__}") from exc
            self._known[path] = found
        return found


# --- 手元の SHA-256 の記録 -----------------------------------------------------------------


def _mapping(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ToolFailure(f"SHA-256 の記録 {path} を読めない: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise ToolFailure(f"SHA-256 の記録 {path} が対応表でない")
    return data


def switched_records(switched_dir: Path, card_ids: Iterable[str]) -> dict[str, Record]:
    """正本を S3 に切り替えたカードの、切り替えの時点で S3 と一致した物（D40 §4.4）。切り替えた
    カードの記録が無ければ `ToolFailure`（確かめられない物を合格と読まない）。"""
    found: dict[str, Record] = {}
    for card_id in card_ids:
        path = switched_dir / f"{card_id}.json"
        data = _mapping(path)
        try:
            rows = [*data["version_dirs"], *data["keep_version_dirs"]]
            for row in rows:
                for item in row["matched_on_s3"]:
                    found[str(item["path"])] = Record(
                        sha256=str(item["sha256"]),
                        at=str(data["switched_at"]),
                        source=f"runs/runner/switched/{path.name}",
                        canonical=True,
                    )
        except (KeyError, TypeError) as exc:
            raise ToolFailure(f"切り替えの記録 {path} の形が違う: {type(exc).__name__}") from exc
    return found


def migration_records(root: Path) -> list[dict[str, Record]]:
    """2026-12 の移行の一覧のうち、上げた後の照合で一致した物（研究の場所の物だけ）。

    照合の報告が無い移行と、照合で一致しなかった物は使わない（S3 の中身の記録ではないため）。
    """
    found: list[dict[str, Record]] = []
    if not root.is_dir():
        return found
    for folder in sorted(root.iterdir()):
        listing, report = folder / "inventory.json", folder / "verify.json"
        if not listing.is_file() or not report.is_file():
            continue
        try:
            inventory = load_inventory(listing, facts=None)
        except InventoryError as exc:
            raise ToolFailure(f"移行の一覧 {listing} を読めない: {exc}") from exc
        data = _mapping(report)
        try:
            matched = {str(row["key"]) for row in data["statuses"] if row["status"] == "ok"}
            at = str(data["checked_at_utc"])
        except (KeyError, TypeError) as exc:
            raise ToolFailure(f"移行の照合の報告 {report} の形が違う") from exc
        found.append(
            {
                entry.key: Record(entry.sha256, at, str(listing), canonical=False)
                for entry in inventory.entries
                if entry.area == RESEARCH and entry.key in matched
            }
        )
    return found


def newest(tables: Iterable[Mapping[str, Record]]) -> dict[str, Record]:
    """同じ名前の記録は、一番新しい物だけを残す（仮決定 49）。"""
    found: dict[str, Record] = {}
    for table in tables:
        for key, record in table.items():
            held = found.get(key)
            if held is None or record.at > held.at:
                found[key] = record
    return found


# --- 照合 ---------------------------------------------------------------------------------


def _files(root: Path) -> tuple[dict[str, int], list[str]]:
    """`root` の下の普通のファイル（名前 → 大きさ）と、比べられない物（リンクなど）の名前。"""
    files: dict[str, int] = {}
    odd: list[str] = []

    def failed(error: OSError) -> None:
        raise ToolFailure(f"退避の写しのフォルダを読めない: {error.filename}") from error

    for current, dirs, names in os.walk(root, onerror=failed, followlinks=False):
        base = Path(current)
        for name in [*dirs, *names]:
            if name in _IGNORED_NAMES:
                continue
            path = base / name
            info = path.lstat()
            key = path.relative_to(root).as_posix()
            if stat.S_ISREG(info.st_mode):
                files[key] = info.st_size
            elif not stat.S_ISDIR(info.st_mode):
                odd.append(key)
    return files, odd


def verify(
    stash: Path, listing: Listing, records: Mapping[str, Record], digests: Digests, repo: Path
) -> list[str]:
    """退避の写しを一覧と SHA-256 の記録で照合し、合わない点を返す（空なら一致）。`repo` は、移行で
    上げた入力データが手元にあるかを見るためだけに使う。"""
    root = stash / BUCKET_DIR
    if root.is_symlink() or not root.is_dir():
        return [f"退避の写しのフォルダ {root} が無い"]
    sealed = SEALED_PREFIX.rstrip("/")
    if os.path.lexists(root / sealed):
        return [f"退避の写しに封印の区分（{SEALED_PREFIX}）がある（下ろさない決まり。D71 §3.3）"]
    files, odd = _files(root)
    problems = [f"退避の写しにリンクか特別なファイルがある: {key}" for key in odd]
    wanted = listing.objects
    problems += _listed(wanted.keys() - files.keys(), "一覧にあるが、下ろしていない")
    problems += _listed(files.keys() - wanted.keys(), "下ろした物が、一覧に無い")
    problems += _listed(
        [key for key in wanted.keys() & files.keys() if wanted[key] != files[key]],
        "大きさが一覧と違う",
    )
    for key in sorted(records.keys() - wanted.keys()):
        if records[key].canonical:
            problems.append(f"S3 が正本の物が、一覧に無い: {key}（記録: {records[key].source}）")
        elif key.startswith("data/") and not (repo / key).is_file():
            problems.append(
                "移行で S3 に上げた入力データが、一覧にも手元にも無い: "
                f"{key}（記録: {records[key].source}）"
            )
    for key in sorted(records.keys() & wanted.keys() & files.keys()):
        if wanted[key] == files[key] and digests.of(root / key) != records[key].sha256:
            problems.append(f"SHA-256 が記録と違う: {key}（記録: {records[key].source}）")
    return problems


def _listed(keys: Collection[str], what: str) -> list[str]:
    return [f"{what}: {key}" for key in sorted(keys)]
