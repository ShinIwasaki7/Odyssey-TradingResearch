"""移すツールの振り分け（D37 §6.3、仮置き 32）。**ファイルの中身を開かない。**

手元のファイル（リポジトリのルートディレクトリからの相対の名前。`/` 区切り）ごとに、研究の
保存先のどこへ写すか（研究の場所か、封印の場所 `sealed/` か）を、**名前・場所・版の manifest の
区分だけ**で決める。決められないものは `sealed/` へ送る（迷ったら固い側。仮置き 32）。

規則（上から順に当て、最初に合ったもの。規則の名前は一覧と報告に書く）:

- `runner-state`: `runs/runner/` の下 → 移さない（Voyager Research Engine の状態。D37 §6.3）。
- `final-run`: 最終検証の計算の詳細 → 移さない（Mac に残す。D37 §6.4 の C）。最終検証の run の
  保存先 `runs/<run_id>/`（run の識別子は `final/<実行>/permit.json` の `predicted` と
  `final_evaluation.json` の `variants` の `run_id` だけを読んで知る）と、途中で失敗した試みの退避
  `final/<実行>/attempts/` の下。最終検証の結果の記録（`final/<実行>/` のほかのファイル）は移す。
- `runs`: ほかの `runs/` の下 → 研究の場所の同じ名前。
- `snapshot-meta`: `data/snapshots/<64 桁>/` の直下の manifest・検査の報告・閲覧の記録
  → 研究の場所と、`sealed/` の同じ名前の写し。
- `snapshot-research`: `data/snapshots/<64 桁>/<系列>/RESEARCH_HISTORY/` の下 → 研究の場所。
- `swap-research`: 研究期間だけの値の版 `data/swap_tables/<64 桁>/` の直下のファイル
  → 研究の場所。
- `spread-research`: 研究ポリシーが固定する、研究期間だけの幅の表の版
  `data/spread_tables/<64 桁>/` の `manifest.json` と `table.csv` → 研究の場所（D37 §6.5.1）。
- `spread-correction`: 上の版の `correction.json`（補正の値）→ 移さない。
- 幅の表のほかの物（2024 年以降の部分を持つ後継の版・承認前の版・知らない名前）は、`sealed/` にも
  送らずに `ClassifyError`（一覧を作らずに止まる）。
- `raw-mt5-research`: 研究期間の取得 `data/raw/oanda_mt5/2026-10-16/` の月のファイル
  （名前の年が 2023 以前）と、その取得の `manifest.json` → 研究の場所。
- `default-sealed`: `data/` の下のほかすべて（snapshot のほかの区分・暫定の snapshot・
  2024 年以降を含む値の版のまるごと・旧データの CSV・封印の取得・知らない名前）→ `sealed/`。

`data/` と `runs/` の外は扱わない（`ClassifyError`）。

**振り分けの規則はこの関数 `classify` の 1 か所だけ**（D37 §6.4 の A）。一覧を作るとき・一覧を
読むとき・上げる直前に、同じ関数で判定し直す。判定に使う手元の事実（スワップの版の manifest と、
最終検証の run の識別子）は `RouteFacts` で渡す。

スワップの値の版は、版の単位で決める（D37 §6.3「2024 年以降を含む版は `sealed/`、ほかは
`data/`。判定は版の manifest（値を含まない）」）。研究期間だけの版と読むのは、次のすべてが
成り立つときだけ（どれかが確かめられなければ、版のまるごとを `sealed/` へ）:

1. 版の `manifest.json`（版管理の中にあり、値を含まない）が読め、表 `table.file` が `table.csv`、
   表の最後の日 `table.last_date` が 2023-12-31 以前。
2. 封印の部分 `sealed_part.status` が `NOT_INGESTED`（封印の部分を取り込んでいない）。
3. 版のディレクトリに封印の部分のディレクトリ `sealed/` が無い（名前を見るだけ）。

価格や値のファイルは開かない。

最終検証の run の識別子（D37 §6.4 の C）: `runs/experiments/` の下の `final/<実行>/` ごとに、許可の
記録 `permit.json` と最終検証の記録 `final_evaluation.json` を読み、**run の識別子（16 進 64 文字）
だけを取り出す**（ほかの項目は使わない・出さない・一覧に写さない）。読めない・形が想定と違う・リンク
がある場合は、黙って移さずに `ClassifyError` で止める（下見の段で止まる）。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

from tools.cloud import spread_transfer

__all__ = [
    "FINAL_RUN_RULE",
    "RESEARCH",
    "RESEARCH_MT5_FETCHES",
    "RUN_SIDE_DIRS",
    "SEALED",
    "SEALED_PREFIX",
    "SPREAD_CORRECTION_RULE",
    "ClassifyError",
    "FinalRunReader",
    "Route",
    "RouteFacts",
    "Skip",
    "SpreadTableCheck",
    "SwapTableReader",
    "classify",
    "final_run_ids",
    "final_run_reader",
    "has_symlink",
    "left_in_group",
    "local_facts",
    "local_file",
    "require_exact_name",
    "spread_table_check",
    "swap_table_reader",
    "validate_relative",
]

#: 研究の場所（研究の保存先の `data/`・`runs/`）。
RESEARCH: Final = "research"
#: 封印の場所（研究の保存先の `sealed/`。D37 §4.3・§4.4）。
SEALED: Final = "sealed"
#: 封印の場所の物の名前の頭。
SEALED_PREFIX: Final = "sealed/"

#: 研究期間の区分のディレクトリの名前（`AccessClass.RESEARCH_HISTORY` の値。D03 §3.8）。
RESEARCH_CLASS: Final = "RESEARCH_HISTORY"
#: snapshot の直下で研究の場所へ写す物（版管理されている。価格を含まない。`.gitignore`）。
SNAPSHOT_META_FILES: Final = frozenset(
    {
        "manifest.json",
        "integrity_report.json",
        "integrity_report_provisional.json",
        "access_log.jsonl",
    }
)
#: スワップの版の研究期間の表（研究の run が読むのはこれだけ。`swap_table_store.py`）。
SWAP_TABLE_FILE: Final = "table.csv"
#: 封印の部分を取り込んでいない版の印（`swap_table.py` の封印の部分の状態）。
SWAP_SEALED_NOT_INGESTED: Final = "NOT_INGESTED"
#: 版のディレクトリの中の封印の部分のディレクトリの名前（`swap_table.SEALED_DIRECTORY`）。
SWAP_SEALED_DIRECTORY: Final = "sealed"
#: 研究期間の最後の日（`swap_table.RESEARCH_PART_END` と同じ値）。
RESEARCH_LAST_DATE: Final = date(2023, 12, 31)
#: 研究期間の最後の年。
RESEARCH_LAST_YEAR: Final = 2023
#: 研究期間の取得と確かめられている OANDA MT5 の取得の日（D03 §15・D17 の事実の表: 要求は
#: API の時刻で 2017-01-01〜2024-01-01（排他）、8 通貨 × 84 か月の月のファイル）。
RESEARCH_MT5_FETCHES: Final = frozenset({"2026-10-16"})
#: `runs/` の直下で run の保存先でない名前（版のディレクトリ・再現・Voyager Research Engine の
#: 状態）。
RUN_SIDE_DIRS: Final = frozenset({"experiments", "reproductions", "runner"})
#: 最終検証の計算の詳細を移さない規則の名前（D37 §6.4 の C）。
FINAL_RUN_RULE: Final = "final-run"
#: 幅の表の版の補正の値を移さない規則の名前（D37 §6.5.1）。
SPREAD_CORRECTION_RULE: Final = "spread-correction"
#: 最終検証の記録の保存先の名前（`odyssey_fx.app.final_pending` と同じ値。テストで照らす）。
FINAL_DIRECTORY: Final = "final"
#: 最終検証の許可の記録（run の識別子は `predicted.<組>.run_id`。値を含まない）。
PERMIT_FILE: Final = "permit.json"
#: 最終検証の記録（run の識別子は `variants.<組>.run_id`。ほかの項目は読まない）。
FINAL_EVALUATION_FILE: Final = "final_evaluation.json"
#: やり直しで退けた前の試みの途中の run の保存先（`final/<実行>/attempts/<n>/runs/`）。
ATTEMPTS_DIRECTORY: Final = "attempts"

_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_EXECUTION: Final = re.compile(r"[0-9]+")
_MT5_MONTH_FILE: Final = re.compile(
    r"(?P<symbol>[A-Z]{6})_(?P<year>\d{4})-(?P<month>\d{2})_m1\.csv\.gz"
)


class ClassifyError(ValueError):
    """振り分けられない名前（`data/`・`runs/` の外、形の誤り）。"""


@dataclass(frozen=True, slots=True)
class Route:
    """1 つの置き先（場所・研究の保存先の物の名前・当てた規則）。"""

    area: str
    key: str
    rule: str


@dataclass(frozen=True, slots=True)
class Skip:
    """移さないもの（理由つき）。"""

    rule: str
    reason: str


#: スワップの値の版の識別子を受け取り、その版が研究期間だけと確かめられるか。
SwapTableReader = Callable[[str], bool]
#: run の識別子を受け取り、最終検証の run か（読めなければ `ClassifyError`）。
FinalRunReader = Callable[[str], bool]
#: 幅の表の版の識別子を受け取り、渡してよい版でなければ `ClassifyError`。
SpreadTableCheck = Callable[[str], None]


def _refuse_spread_table(version: str) -> None:
    raise ClassifyError(f"幅の表の版 {version} を渡してよいかを確かめる口が無い")


@dataclass(frozen=True, slots=True)
class RouteFacts:
    """振り分けに使う手元の事実（スワップの版の判定と、最終検証の run の判定）。

    `reread` は、最終検証の run の見分けを手元から読み直した事実を返す関数（見分けを 1 回の走査で
    覚える `local_facts` が持つ）。`None` は、問われるたびにいまの状態で答える事実（テストの注入）。
    """

    swap_table: SwapTableReader
    final_run: FinalRunReader
    reread: Callable[[], RouteFacts] | None = None
    spread_table: SpreadTableCheck = _refuse_spread_table

    def reread_final_runs(self) -> RouteFacts:
        """最終検証の run の見分けを読み直した事実（上げる直前の判定し直し。D37 §6.4 の A）。"""
        return self if self.reread is None else self.reread()


def validate_relative(name: str) -> tuple[str, ...]:
    """リポジトリのルートディレクトリからの相対の名前を部分に分ける（空・絶対・`.`・`..` は
    `ClassifyError`）。"""
    parts = tuple(name.split("/"))
    if not name or name.startswith("/") or any(part in ("", ".", "..") for part in parts):
        raise ClassifyError(f"相対の名前として扱えない: {name!r}")
    return parts


def local_file(root: Path, name: str) -> Path:
    """相対の名前を `root` の下の手元のパスにする。"""
    return Path(root).joinpath(*validate_relative(name))


def has_symlink(root: Path, name: str) -> bool:
    """`root` から `name` までの途中（祖先のディレクトリを含む）か末尾にシンボリックリンクがあるか。

    振り分けは名前と場所で決めるので、名前と実体がずれる経路（祖先のリンクで研究の区分の名前の下に
    封印のファイルが見えるなど）は通さない。
    """
    current = Path(root)
    for part in validate_relative(name):
        current = current / part
        if current.is_symlink():
            return True
    return False


def _present(path: Path) -> bool:
    """その名前で手元の物を引けるか（リンクそのものを含む）。"""
    return os.path.lexists(path)


def require_exact_name(
    root: Path, name: str, *, listing: Callable[[Path], Collection[str]] = os.listdir
) -> None:
    """指定の各部分が、手元の実際の名前（親のフォルダの一覧の名前）と一字ずつ同じか。

    違えば `ClassifyError`。振り分けは名前の一致で決めるので、大文字小文字を区別しない
    ファイルシステムでも、規則の名前の一致をすり抜けないため。手元に無い名前はここでは止めない
    （呼び手の「手元に無い」の扱いのまま）。親の一覧を読めなければ止める。
    `listing` は、同じフォルダの一覧を覚えて使い回す呼び手（`inventory.check_names`）だけが渡す。
    """
    current = Path(root)
    for part in validate_relative(name):
        try:
            listed = part in listing(current)
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError as exc:
            raise ClassifyError(f"実際の名前を確かめられない: {name}: {exc.strerror}") from exc
        current = current / part
        if not listed:
            if _present(current):
                raise ClassifyError(f"手元の実際の名前と一字ずつ同じでない（扱わない）: {name}")
            return


def swap_table_reader(root: Path) -> SwapTableReader:
    """手元の値の版の `manifest.json`（値を含まない）と `sealed/` の有無で決める判定の関数。"""

    def research_only(version: str) -> bool:
        directory = local_file(root, f"data/swap_tables/{version}")
        sealed = directory / SWAP_SEALED_DIRECTORY
        if sealed.exists() or sealed.is_symlink():
            return False
        manifest = directory / "manifest.json"
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        return _swap_manifest_research_only(payload)

    return research_only


def spread_table_check(root: Path) -> SpreadTableCheck:
    """手元の幅の表の版が渡してよい版か（D37 §6.5.1）を、問われるたびに確かめる関数。"""

    def check(version: str) -> None:
        name = f"{spread_transfer.SPREAD_TABLES_PREFIX}{version}"
        if has_symlink(root, name):
            raise ClassifyError(f"{name} の途中か末尾がシンボリックリンク")
        try:
            spread_transfer.require_local_version(local_file(root, name))
            pinned = version in spread_transfer.pinned_versions(root)
        except spread_transfer.SpreadTransferRefused as exc:
            raise ClassifyError(str(exc)) from exc
        if not pinned:
            raise ClassifyError(
                f"幅の表の版 {version} を固定する研究ポリシーが手元に無い（渡さない）"
            )

    return check


def left_in_group(path: str) -> bool:
    """まとまりの中に残してよい、移さない物か（幅の表の版の補正の値だけ。D37 §6.5.1）。"""
    parts = path.split("/")
    return (
        len(parts) == 4
        and path.startswith(spread_transfer.SPREAD_TABLES_PREFIX)
        and _HEX64.fullmatch(parts[2]) is not None
        and parts[3] == spread_transfer.CORRECTION_FILE
    )


def _swap_manifest_research_only(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    table = payload.get("table")
    if not isinstance(table, dict) or table.get("file") != SWAP_TABLE_FILE:
        return False
    sealed_part = payload.get("sealed_part")
    if not isinstance(sealed_part, dict) or sealed_part.get("status") != SWAP_SEALED_NOT_INGESTED:
        return False
    last = table.get("last_date")
    if not isinstance(last, str):
        return False
    try:
        return date.fromisoformat(last) <= RESEARCH_LAST_DATE
    except ValueError:
        return False


def _final_attempt_detail(parts: tuple[str, ...]) -> bool:
    """`runs/experiments/…/final/<実行>/attempts/` の下のファイルか（前の試みの途中の run）。"""
    if parts[1] != "experiments":
        return False
    return any(
        parts[index] == FINAL_DIRECTORY and parts[index + 2] == ATTEMPTS_DIRECTORY
        for index in range(2, len(parts) - 3)
    )


def final_run_ids(root: Path) -> frozenset[str]:
    """`runs/experiments/` の下の最終検証の run の識別子（許可の記録と最終検証の記録の `run_id`
    だけを読む）。

    `final` という名前のディレクトリの子（実行の番号）ごとに、`permit.json` の `predicted` と
    `final_evaluation.json` の `variants` の各組の `run_id` を集める。ほかの項目は使わない。
    読めない・形が想定と違う（番号でない実行・識別子が 16 進 64 文字でない・リンク・許可の記録も
    最終検証の記録も無いのに退避がある）ときは `ClassifyError`（黙って移さない。D37 §6.4 の C）。
    """
    name = "runs/experiments"
    base = local_file(root, name)
    if has_symlink(root, name):
        raise ClassifyError(f"{name} がシンボリックリンク（最終検証の run を見分けられない）")
    if not base.exists():
        return frozenset()
    if not base.is_dir():
        raise ClassifyError(f"{name} がディレクトリでない（最終検証の run を見分けられない）")

    def failed(error: OSError) -> None:
        where = error.filename if error.filename is not None else "?"
        raise ClassifyError(
            f"最終検証の run を見分けるための走査ができない: {where}: {error.strerror or error}"
        ) from error

    found: set[str] = set()
    for current, dirs, _files in os.walk(base, onerror=failed, followlinks=False):
        here = Path(current)
        for directory in dirs:
            if directory == FINAL_DIRECTORY and (here / directory).is_symlink():
                raise ClassifyError(f"{_relative(root, here / directory)} がシンボリックリンク")
        if here.name == FINAL_DIRECTORY:
            for child in sorted(dirs):
                found |= _final_execution_ids(root, here / child)
            dirs[:] = []
    return frozenset(found)


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _final_execution_ids(root: Path, execution: Path) -> set[str]:
    where = _relative(root, execution)
    if execution.is_symlink() or not _EXECUTION.fullmatch(execution.name):
        raise ClassifyError(f"最終検証の実行のディレクトリの形が想定と違う: {where}")
    ids: set[str] = set()
    found = False
    for file, field in ((PERMIT_FILE, "predicted"), (FINAL_EVALUATION_FILE, "variants")):
        path = execution / file
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ClassifyError(f"最終検証の {file} の形が想定と違う: {where}")
        if path.exists():
            found = True
            ids |= _run_ids_of(path, field, f"{where}/{file}")
    attempts = execution / ATTEMPTS_DIRECTORY
    if not found and (attempts.exists() or attempts.is_symlink()):
        raise ClassifyError(
            f"最終検証の許可の記録も最終検証の記録も無いのに試みの退避がある: {where}"
        )
    return ids


def _run_ids_of(path: Path, field: str, where: str) -> set[str]:
    """`<field>.<組>.run_id` だけを取り出す（ほかの項目は使わない・出さない）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClassifyError(f"最終検証の run の識別子を読めない: {where}") from exc
    block = payload.get(field) if isinstance(payload, dict) else None
    if not isinstance(block, dict) or not block:
        raise ClassifyError(f"最終検証の run の識別子の形が想定と違う: {where}")
    ids: set[str] = set()
    for item in block.values():
        run_id = item.get("run_id") if isinstance(item, dict) else None
        if not isinstance(run_id, str) or not _HEX64.fullmatch(run_id):
            raise ClassifyError(f"最終検証の run の識別子の形が想定と違う: {where}")
        ids.add(run_id)
    return ids


def final_run_reader(root: Path) -> FinalRunReader:
    """最終検証の run かを答える関数（最初に問われたときに 1 回だけ走査して覚える）。

    下見と一覧を読む段の速さのため。上げる直前の判定し直しは `RouteFacts.reread_final_runs` で
    新しい関数を作り、読み直す。
    """
    cache: list[frozenset[str]] = []

    def is_final(run_id: str) -> bool:
        if not cache:
            cache.append(final_run_ids(root))
        return run_id in cache[0]

    return is_final


def local_facts(root: Path) -> RouteFacts:
    """手元の worktree から振り分けの事実を読む関数の組（読むのは必要になったときだけ）。"""
    return RouteFacts(
        swap_table=swap_table_reader(root),
        final_run=final_run_reader(root),
        reread=lambda: local_facts(root),
        spread_table=spread_table_check(root),
    )


def _sealed(name: str, rule: str = "default-sealed") -> tuple[Route, ...]:
    return (Route(SEALED, SEALED_PREFIX + name, rule),)


def _both(name: str, rule: str) -> tuple[Route, ...]:
    return (Route(RESEARCH, name, rule), Route(SEALED, SEALED_PREFIX + name, rule))


def classify(name: str, *, facts: RouteFacts) -> tuple[Route, ...] | Skip:
    """1 つのファイルの置き先（1 つか 2 つ）か、移さない理由を返す。中身は開かない。

    振り分けの規則を書く唯一の場所（一覧を作る・読む・上げる直前の判定し直しが、みなこれを呼ぶ）。
    """
    parts = validate_relative(name)
    top = parts[0]
    if top == "runs":
        if len(parts) < 2:
            raise ClassifyError(f"runs/ の下のファイルでない: {name!r}")
        if parts[1] == "runner":
            return Skip("runner-state", "Voyager Research Engine の状態（移さない。D37 §6.3）")
        if _final_attempt_detail(parts) or (
            len(parts) >= 3 and parts[1] not in RUN_SIDE_DIRS and facts.final_run(parts[1])
        ):
            return Skip(FINAL_RUN_RULE, "最終検証の計算の詳細（Mac に残す。D37 §6.4 の C）")
        return (Route(RESEARCH, name, "runs"),)
    if top != "data" or len(parts) < 2:
        raise ClassifyError(f"data/ と runs/ の外は扱わない: {name!r}")
    if parts[1] == "snapshots":
        return _snapshot(name, parts)
    if parts[1] == "swap_tables":
        return _swap(name, parts, facts.swap_table)
    if parts[1].casefold() == "spread_tables":
        return _spread(name, parts, facts.spread_table)
    if parts[1] == "raw":
        return _raw(name, parts)
    return _sealed(name)


def _snapshot(name: str, parts: tuple[str, ...]) -> tuple[Route, ...]:
    # data/snapshots/<id>/<file> か data/snapshots/<id>/<系列>/<区分>/...
    if len(parts) < 4 or not _HEX64.fullmatch(parts[2]):
        return _sealed(name)
    if len(parts) == 4:
        if parts[3] in SNAPSHOT_META_FILES:
            return _both(name, "snapshot-meta")
        return _sealed(name)
    if len(parts) >= 6 and parts[4] == RESEARCH_CLASS and not parts[3].startswith("."):
        return (Route(RESEARCH, name, "snapshot-research"),)
    return _sealed(name)


def _swap(name: str, parts: tuple[str, ...], swap_table: SwapTableReader) -> tuple[Route, ...]:
    # data/swap_tables/<id>/<file>。研究期間だけの版の直下のファイルだけを研究の場所へ。
    if len(parts) == 4 and _HEX64.fullmatch(parts[2]) and swap_table(parts[2]):
        return (Route(RESEARCH, name, "swap-research"),)
    return _sealed(name)


def _spread(name: str, parts: tuple[str, ...], check: SpreadTableCheck) -> tuple[Route, ...] | Skip:
    # data/spread_tables/<id>/<file>。渡せない物は sealed/ にも送らずに止める（D37 §6.5.1）。
    # 綴りだけが違う保存先の名前も、「決められない物」ではなく誤りとして止める。
    if parts[1] != "spread_tables" or len(parts) != 4 or not _HEX64.fullmatch(parts[2]):
        raise ClassifyError("幅の表の保存先の中に、渡してよい版の形でない物がある（移さない）")
    check(parts[2])
    if left_in_group(name):
        return Skip(SPREAD_CORRECTION_RULE, "幅の表の補正の値（研究の計算は読まない。D37 §6.5.1）")
    if parts[3] not in spread_transfer.TRANSFER_FILES:
        raise ClassifyError(f"幅の表の版 {parts[2]} に渡す物でない名前がある（移さない）")
    return (Route(RESEARCH, name, "spread-research"),)


def _raw(name: str, parts: tuple[str, ...]) -> tuple[Route, ...]:
    # data/raw/oanda_mt5/<取得の日>/ の manifest.json と <通貨>/<通貨>_<YYYY-MM>_m1.csv.gz だけ。
    if len(parts) < 5 or parts[2] != "oanda_mt5" or parts[3] not in RESEARCH_MT5_FETCHES:
        return _sealed(name)
    if len(parts) == 5 and parts[4] == "manifest.json":
        return (Route(RESEARCH, name, "raw-mt5-research"),)
    if len(parts) == 6:
        match = _MT5_MONTH_FILE.fullmatch(parts[5])
        if (
            match is not None
            and match.group("symbol") == parts[4]
            and 1 <= int(match.group("month")) <= 12
            and int(match.group("year")) <= RESEARCH_LAST_YEAR
        ):
            return (Route(RESEARCH, name, "raw-mt5-research"),)
    return _sealed(name)
