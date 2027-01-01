"""写す物と写さない物の一覧（D70 第5節、D71 第3.6節の 3〜5）。

`build` は、名前と大きさだけを調べる（中身を読むのは、`names_only` でないときの Voyager Research
Engine の状態・台帳の比べ・探索の記録の run の識別子の列だけ）。SHA-256 の計算は `cli.py` が行う。
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from tools.ops.mac_migration.data_rules import (
    Kind,
    Records,
    classify_data,
    has_sealed_name,
    is_moved_without_link,
)
from tools.ops.mac_migration.host import Git, Host, launchd_problems
from tools.ops.mac_migration.listing import HOME, REPO, Found, Roots, walk
from tools.ops.mac_migration.run_rules import (
    COPIED_RUNS,
    REBUILT_RUNS,
    RunIdsReader,
    engine_problems,
    is_run_dir,
    skippable_runs,
)

__all__ = [
    "EXEC_WORKTREE",
    "LEDGERS",
    "REQUIRED_HOME",
    "SEALED_HOME",
    "Left",
    "Options",
    "Plan",
    "Sealed",
    "SealedList",
    "build",
    "memory_dir",
    "read_sealed_list",
]

EXEC_WORKTREE: Final = ".claude/worktrees/runner-exec"
LEDGERS: Final = (
    "research/trial_ledger.jsonl",
    "research/adoption_reviews.jsonl",
    "research/final_validations.jsonl",
    "research/quality_access_log.jsonl",
)
#: リポジトリの外の写す物（D71 第3.6節の 4）。Claude の記憶は `memory_dir` が足す。
REQUIRED_HOME: Final = (
    "odyssey_d50_seen",
    "odyssey_decision_pages",
    "odyssey_loop_program_2026-12",
    "odyssey_s3_return",
)
#: 封印のイメージに入れて運ぶ、リポジトリの外のフォルダ（D71 第3.12節の 2）。
SEALED_HOME: Final = "odyssey_d50_spread"
#: 今の Mac にだけ残る物として、大きさを出すフォルダ（写さない。D71 第3.6節の 3・4）。
_LEFT_HOME: Final = (".cache/odyssey-research-store",)
_LEFT_REPO: Final = (
    (".venv", "作り直す（.venv は x86_64 用）"),
    # git で管理していないので clone では来ない（仮決定 86）。中身は読まない。
    (".claude/settings.local.json", "手元だけの設定。要る物を人間が入れ直す"),
)
#: 認証の値が入りうる名前（写さない。`.gitignore` の「鍵・秘密の設定」と同じ形）。
_SECRET: Final = re.compile(
    r"\.env.*|.*\.(pem|key|p12|pfx|ppk)|id_(rsa|ed25519|ecdsa|dsa).*|credentials.*\.json",
    re.IGNORECASE,
)

REASON_SEALED: Final = Kind.SEALED.value
REASON_UNDECIDED: Final = Kind.UNDECIDED.value
REASON_LINK: Final = "シンボリックリンクか、ふつうのファイルでない物"
REASON_SECRET: Final = "認証の値が入りうる名前"
REASON_SKIPPED_RUN: Final = "終わったカードの run の詳細（D70 第5節の 2）"
REASON_REBUILT: Final = "作り直せる"
REASON_UNKNOWN_RUNS: Final = "D70 第5節の写す物に無い"


@dataclass(frozen=True, slots=True)
class SealedList:
    """封印のイメージに入れた物の元の場所（基点を頭に付けた名前 → リンクにするか）と、入れられずに
    止めた物の数。"""

    places: Mapping[str, bool]
    stops: int = 0

    def linked(self, root: str, name: str) -> bool | None:
        """一覧に入っていればリンクにするか。入っていなければ `None`。"""
        parts = name.split("/")
        for length in range(len(parts), 0, -1):
            found = self.places.get(f"{root}:{'/'.join(parts[:length])}")
            if found is not None:
                return found
        return None


@dataclass(frozen=True, slots=True)
class Options:
    """人間の指定。"""

    #: 封印のイメージのファイル（ホームフォルダの下）。
    image: Path | None = None
    #: 封印のイメージに入れた物の元のパス（D71 第6節の順 8 の PR のツールが出す一覧）。
    sealed_list: SealedList | None = None
    #: 人間が選んで足す物（`odyssey_*`、`runs/<名前>`）。`data/` は足せない（仮決定 27）。
    also: tuple[str, ...] = ()
    names_only: bool = False


@dataclass(frozen=True, slots=True)
class Left:
    """写さない物（フォルダの全部をまとめた行もある）。"""

    root: str
    name: str
    size: int
    disk: int
    reason: str


@dataclass(frozen=True, slots=True)
class Sealed:
    """封印のイメージに入れて運ぶ物の元のパス。リンクなら `size` は `None`。"""

    root: str
    name: str
    size: int | None
    #: 元の場所を、イメージの中を指すリンクにするか。
    linked: bool = True


@dataclass(slots=True)
class Plan:
    copies: dict[str, list[Found]] = field(default_factory=lambda: {REPO: [], HOME: []})
    image: list[Found] = field(default_factory=list)
    image_name: str | None = None
    sealed: list[Sealed] = field(default_factory=list)
    left: list[Left] = field(default_factory=list)
    #: 写し始めてはいけない理由。1 つでもあれば、一覧と命令を出さない。
    blockers: list[str] = field(default_factory=list)
    #: 人間が見て決める物（写すことは止めない）。
    confirms: list[str] = field(default_factory=list)
    #: git に無い物と、ほかの `~/odyssey_*`。見出し → 行。
    tables: dict[str, list[str]] = field(default_factory=dict)
    launchd: list[str] = field(default_factory=list)


def memory_dir(repo: Path) -> str:
    """Claude の記憶のフォルダ（ホームフォルダからの相対。名前はリポジトリの絶対パスで決まる）。"""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(repo))
    return f".claude/projects/{slug}/memory"


def read_sealed_list(path: Path) -> SealedList:
    """封印のイメージに入れた物の一覧を読む（D71 第6節の順 8 の PR のツールが出す JSON）。

    使う項目: `units`（入れた物）と `links`（もう張ってあるリンク）の `name`（`data/…` か、ホームの
    下の `home/…`。フォルダなら、その下の全部）、`units` の `linked`（元の場所をリンクにするか）、
    `stops`（入れられずに止めた物）。形が違えば `ValueError`。
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        places: dict[str, bool] = {}
        for item in [*payload["units"], *({**link, "linked": True} for link in payload["links"])]:
            head, _, rest = str(item["name"]).partition("/")
            parts = rest.split("/")
            if head not in ("data", "home") or any(part in ("", ".", "..") for part in parts):
                raise ValueError(f"data/ か home/ で始まる名前でない: {item['name']!r}")
            if not isinstance(item["linked"], bool):
                raise ValueError("linked が真偽の値でない")
            places[f"{REPO}:data/{rest}" if head == "data" else f"{HOME}:{rest}"] = item["linked"]
        stops = len(payload["stops"])
    except (KeyError, TypeError) as exc:
        raise ValueError(f"封印のイメージの一覧の形が違う: {path}") from exc
    if not places:
        raise ValueError(f"封印のイメージの一覧が空: {path}")
    return SealedList(places, stops)


def build(roots: Roots, host: Host, git: Git, options: Options, *, run_ids: RunIdsReader) -> Plan:
    """一覧を作る。読めないフォルダがあれば `OSError`、git が答えなければ `GitFailure`。"""
    plan = Plan()
    if not options.names_only:
        plan.launchd = launchd_problems(host)
        plan.blockers += [f"launchd: {item}" for item in plan.launchd]
        plan.blockers += engine_problems(roots.repo)
        plan.blockers += _ledger_problems(roots.repo, git)
        _image(plan, roots, host, options)
    also = _check_also(plan, roots, options)
    records = Records(git.tracked_on_main("data", "runs"), git.main_file)
    _data(plan, roots, options, records)
    _runs(plan, roots, git, options, also, run_ids)
    _home(plan, roots, options, also, records)
    _check_sealed_list(plan, options)
    _survey(plan, roots, git, also)
    return plan


def _under(name: str, tops: Sequence[str]) -> bool:
    return any(name == top or name.startswith(f"{top}/") for top in tops)


def _ledger_problems(repo: Path, git: Git) -> list[str]:
    """main に入っていない台帳の行が無いか（D71 第3.6節の 5）。中身は出さない。"""
    problems: list[str] = []
    for place, folder in (("実行用の worktree", repo / EXEC_WORKTREE), ("リポジトリ", repo)):
        if not folder.exists():
            problems.append(f"{place}が無い: {folder}")
            continue
        for name in LEDGERS:
            path = folder / name
            if path.exists() and not git.main_file(name).startswith(path.read_bytes()):
                problems.append(f"{place}の {name} に、main に入っていない行がある")
    return problems


def _image(plan: Plan, roots: Roots, host: Host, options: Options) -> None:
    """暗号のままのイメージのファイル（D71 第3.12節の 5）。"""
    image = options.image
    if image is None:
        plan.blockers.append("封印のイメージのファイルが指定されていない（--image）")
        return
    if (
        not image.is_relative_to(roots.home)
        or image.is_relative_to(roots.repo)
        or not image.exists()
        or image.is_symlink()
    ):
        plan.blockers.append(
            f"封印のイメージは、ホームフォルダの下・リポジトリの外の実物を指定する: {image}"
        )
        return
    reply = host.run(["hdiutil", "isencrypted", str(image)])
    if reply.code != 0 or b"encrypted: YES" not in reply.out + reply.err:
        plan.blockers.append("封印のイメージが暗号化されていると確かめられない")
    reply = host.run(["hdiutil", "info"])
    if reply.code != 0 or str(image).encode() in reply.out:
        plan.blockers.append("封印のイメージが閉じていると確かめられない（閉じてから写す）")
    plan.image_name = image.relative_to(roots.home).as_posix()
    plan.image = list(walk(roots.home, plan.image_name))


def _check_also(plan: Plan, roots: Roots, options: Options) -> tuple[str, ...]:
    """人間が足した名前のうち、使える物。封印の形の物は、あとの見分けが写さない側に倒す。"""
    good: list[str] = []
    for name in options.also:
        parts = name.split("/")
        in_repo = parts[0] == "runs" and len(parts) >= 2
        in_home = len(parts) == 1 and name.startswith("odyssey_") and name.casefold() != SEALED_HOME
        base = roots.repo if in_repo else roots.home
        if not (in_repo or in_home) or any(part in ("", ".", "..") for part in parts):
            plan.blockers.append(f"--also に使えない名前: {name}")
        elif not os.path.lexists(base / name):
            plan.blockers.append(f"--also の物が無い: {name}")
        elif not _exact(base, parts):
            # 大文字小文字を区別しないファイルシステムで、除く名前の見分けをすり抜けさせない。
            plan.blockers.append(f"--also の名前が、実際の名前と一字ずつ同じでない: {name}")
        else:
            good.append(name)
    return tuple(good)


def _exact(base: Path, parts: Sequence[str]) -> bool:
    for part in parts:
        if part not in os.listdir(base):
            return False
        base = base / part
    return True


def _leave(plan: Plan, root: str, item: Found, reason: str) -> None:
    plan.left.append(Left(root, item.name, item.size, item.disk, reason))


def _seal(plan: Plan, options: Options, root: str, item: Found) -> None:
    linked = None if options.sealed_list is None else options.sealed_list.linked(root, item.name)
    if linked is None:
        linked = not (root == REPO and is_moved_without_link(item.name))
    size = item.size if item.kind == "file" else None
    plan.sealed.append(Sealed(root, item.name, size, linked))
    _leave(plan, root, item, REASON_SEALED)


def _in_list(options: Options, root: str, name: str) -> bool:
    return options.sealed_list is not None and options.sealed_list.linked(root, name) is not None


def _data(
    plan: Plan,
    roots: Roots,
    options: Options,
    records: Records,
) -> None:
    undecided: dict[str, int] = defaultdict(int)
    needed: list[str] = []  # 研究期間の物なのに、イメージの一覧に入っている
    for item in walk(roots.repo, "data"):
        if item.name in records.names and item.kind == "file":
            continue  # clone すればそろう（違いは `_survey` が出す）
        # リンクのフォルダは、中のファイルの名前の形で見分ける。
        kind = classify_data(item.name, records=records)
        if item.kind == "link" and kind is not Kind.SEALED:
            kind = classify_data(f"{item.name}/x", records=records)
        if kind is Kind.JUNK:
            continue
        if kind is Kind.SEALED or _in_list(options, REPO, item.name):
            _seal(plan, options, REPO, item)
            if kind is Kind.COPY:
                needed.append(item.name)
        elif item.kind != "file":
            _leave(plan, REPO, item, REASON_LINK)
        elif kind is Kind.COPY:
            plan.copies[REPO].append(item)
        else:
            _leave(plan, REPO, item, REASON_UNDECIDED)
            undecided["/".join(item.name.split("/")[:3])] += 1
    if undecided:
        places = "、".join(f"{place} {count} 個" for place, count in sorted(undecided.items()))
        plan.blockers.append(
            f"2024 年以降を含まないと確かめられず、封印のイメージの一覧にも無い物: {places}。"
            "イメージに入れて、一覧を作り直す（D71 第3.12節の 2）"
        )
    if needed:
        plan.blockers.append(
            f"ふだんの研究が読む研究期間の物が、封印のイメージの一覧に {len(needed)} 個入っている"
            f"（例: {needed[0]}）。イメージを閉じると欠けるので、一覧から外す"
        )


def _runs(
    plan: Plan,
    roots: Roots,
    git: Git,
    options: Options,
    also: Sequence[str],
    run_ids: RunIdsReader,
) -> None:
    runs = roots.repo / "runs"
    if not runs.is_dir():
        plan.blockers.append("runs/ が無い")
        return
    skip: frozenset[str] = frozenset()
    if options.names_only:
        plan.confirms.append("名前と大きさだけの一覧なので、run の詳細は全部「写す」に数えた")
    else:
        review = roots.repo / EXEC_WORKTREE / "research" / "adoption_reviews.jsonl"
        decision = skippable_runs(
            roots.repo,
            done_files=git.tracked_on_main("research/hypotheses/done"),
            review_ledger=review.read_bytes() if review.is_file() else None,
            run_ids=run_ids,
        )
        skip = decision.skip
        if decision.undecided is not None:
            plan.confirms.append(
                f"写さなくてよい run の詳細を決められないので、全部写す: {decision.undecided}"
            )
    finals: set[str] = set()
    for child in sorted(os.listdir(runs)):
        for item in walk(roots.repo, f"runs/{child}"):
            parts = item.name.split("/")
            if parts[-1] == ".DS_Store":
                continue
            if (final := _final_folder(item.name)) is not None:
                finals.add(final)
            if has_sealed_name(parts) or _in_list(options, REPO, item.name):
                _seal(plan, options, REPO, item)
            elif item.kind != "file":
                _leave(plan, REPO, item, REASON_LINK)
            elif child in skip:
                _leave(plan, REPO, item, REASON_SKIPPED_RUN)
            elif child in COPIED_RUNS or is_run_dir(child) or _under(item.name, also):
                plan.copies[REPO].append(item)
            elif child in REBUILT_RUNS:
                _leave(plan, REPO, item, REASON_REBUILT)
            else:
                _leave(plan, REPO, item, REASON_UNKNOWN_RUNS)
    _stop_at_finals(plan, finals)


def _final_folder(name: str) -> str | None:
    """最終検証の出力（`…/experiments/<実験>/v<版>/final/…`）の中なら、その `final` までの名前。"""
    parts = name.split("/")
    folded = [part.casefold() for part in parts[:-1]]
    if "experiments" in folded:
        start = folded.index("experiments") + 1
        if "final" in folded[start:]:
            return "/".join(parts[: folded.index("final", start) + 1])
    return None


def _stop_at_finals(plan: Plan, finals: set[str]) -> None:
    if finals:
        # 最終検証の出力は 2024 年以降の値から作った物を含む。暗号化せずに別の Mac へ渡してよいか
        # は決まっていない（D71 第9節の 12。設計の時点では 0 件）。
        plan.blockers.append(
            f"最終検証の出力が {len(finals)} か所にある。運び方が決まっていないので、人間に問う: "
            + "、".join(sorted(finals))
        )


def _home_kind(name: str, records: Records) -> Kind:
    """リポジトリの外のフォルダの中のファイル。`data/` の下には、リポジトリの `data/` と同じ見分けを
    当てる。名前は、大文字小文字を区別せずに比べる。"""
    parts = name.split("/")
    if parts[-1] == ".DS_Store":
        return Kind.JUNK
    folded = [part.casefold() for part in parts]
    if has_sealed_name(parts) or SEALED_HOME in folded:
        return Kind.SEALED
    if "data" not in folded[:-1]:
        return Kind.COPY
    inner = parts[folded.index("data") + 1 :]
    return classify_data("/".join(["data", *inner]), records=records)


def _home(
    plan: Plan, roots: Roots, options: Options, also: Sequence[str], records: Records
) -> None:
    memory = memory_dir(roots.repo)
    chosen = [*REQUIRED_HOME, memory, *(name for name in also if name.startswith("odyssey_"))]
    stopped = 0
    finals: set[str] = set()
    for name in dict.fromkeys(chosen):
        if not (roots.home / name).is_dir():
            plan.blockers.append(f"写す物が無い: ~/{name}")
            continue
        for item in walk(roots.home, name):
            parts = item.name.split("/")
            kind = _home_kind(item.name, records)
            if kind is Kind.JUNK:
                continue
            if (final := _final_folder(item.name)) is not None:
                finals.add(f"~/{final}")
            if kind is Kind.SEALED or _in_list(options, HOME, item.name):
                _leave(plan, HOME, item, REASON_SEALED)
                stopped += 1
            elif item.kind != "file":
                _leave(plan, HOME, item, REASON_LINK)
            elif _SECRET.fullmatch(parts[-1]):
                _leave(plan, HOME, item, REASON_SECRET)
            elif kind is Kind.UNDECIDED:
                _leave(plan, HOME, item, REASON_UNDECIDED)
                stopped += 1
            else:
                plan.copies[HOME].append(item)
    _stop_at_finals(plan, finals)
    if stopped:
        plan.confirms.append(
            f"ホームフォルダの写す物の中に、封印の形か、2024 年以降を含まないと確かめられない物が"
            f" {stopped} 個ある。写さない（名前は not_copied.tsv）。運ぶなら封印のイメージに入れる"
        )
    for item in walk(roots.home, SEALED_HOME):
        if not item.name.endswith("/.DS_Store"):
            _seal(plan, options, HOME, item)
    others = [
        name
        for name in sorted(os.listdir(roots.home))
        if name.startswith("odyssey_") and name not in chosen and name != SEALED_HOME
    ]
    rows = plan.tables.setdefault("ほかの ~/odyssey_*（写すなら --also で足す）", [])
    for name in others:
        rows.append(_total(plan, roots, HOME, name, "人間が選んでいない"))
    for name in _LEFT_HOME:
        _total(plan, roots, HOME, name, "キャッシュ")


def _total(plan: Plan, roots: Roots, root: str, name: str, reason: str) -> str:
    """フォルダ 1 つを、合計の 1 行で写さない物に足す。"""
    base = roots.repo if root == REPO else roots.home
    size = disk = count = 0
    for item in walk(base, name):
        size, disk, count = size + item.size, disk + item.disk, count + 1
    if count:
        label = f"{name}/" if (base / name).is_dir() else name
        plan.left.append(Left(root, label, size, disk, reason))
    return f"{name}: {count} 個、{size:,} バイト"


def _check_sealed_list(plan: Plan, options: Options) -> None:
    if options.sealed_list is None:
        # 名前だけの下見では、D71 第3.12節の表の形で除いた結果を見せる。
        (plan.confirms if options.names_only else plan.blockers).append(
            "封印のイメージに入れた物の一覧（--sealed-list）が無い"
        )
        return
    lost = [
        item for item in plan.sealed if options.sealed_list.linked(item.root, item.name) is None
    ]
    if options.sealed_list.stops:
        plan.blockers.append(
            f"封印のイメージの一覧に、入れられずに止めた物が {options.sealed_list.stops} 件ある"
        )
    if lost:
        plan.blockers.append(
            f"封印の形なのに、封印のイメージに入れた物の一覧に無い物が {len(lost)} 個ある"
            f"（例: {lost[0].name}）。D71 第4節の順 5b をやり直す"
        )


def _survey(plan: Plan, roots: Roots, git: Git, also: Sequence[str]) -> None:
    """git に無い物（D71 第3.6節の 3。push するか捨てるかを人間が決める）。"""
    branches = plan.tables.setdefault("origin に無いコミットを持つブランチ", [])
    for line in git.read("for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines():
        name = os.fsdecode(line)
        count = _ahead(git, f"refs/heads/{name}")
        if count:
            branches.append(f"{name}: {count} 個のコミット")
    stashes = plan.tables.setdefault("stash", [])
    stashes += [
        os.fsdecode(line) for line in git.read("stash", "list", "--format=%gd %gs").splitlines()
    ]
    dirty = plan.tables.setdefault("未コミットの変更のある worktree", [])
    for path, detached in _worktrees(git):
        if not path.is_dir():
            dirty.append(f"{path}: フォルダが無い")
            continue
        tree = Git(git.host, path)
        # `-z` の一覧では、名前を変えた行に元の名前が 1 つ続く。
        changed = len(tree.names("status", "--porcelain", "--no-renames", "-z"))
        if changed:
            dirty.append(f"{path}: {changed} 個")
        if detached:
            count = _ahead(tree, "HEAD")
            if count:
                branches.append(f"{path}（ブランチなし）: {count} 個のコミット")
        if path != roots.repo and path.is_relative_to(roots.repo):
            _total(plan, roots, REPO, path.relative_to(roots.repo).as_posix(), "worktree")
    _check_records(plan, git)
    for name, reason in _LEFT_REPO:
        _total(plan, roots, REPO, name, reason)
    ignored = plan.tables.setdefault("git で管理していない、リポジトリのほかの物", [])
    for name in git.names(
        "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"
    ):
        top = name.split("/")[0]
        if top in ("data", "runs", ".venv") or name.startswith(".claude/worktrees"):
            continue
        if not name.endswith(("__pycache__/", ".DS_Store", "_cache/")):
            ignored.append(name)
    for title, rows in plan.tables.items():
        if rows and not title.startswith("ほかの"):
            plan.confirms.append(f"{title}: {len(rows)} 件（下の表）")


def _check_records(plan: Plan, git: Git) -> None:
    """git で管理する `data/` の記録（snapshot の閲覧の記録・目録など）に、main に入っていない中身が
    無いか。閲覧の記録は封印の消費の記録の正本なので、4 つの台帳と同じに止める。名前だけを出す。"""
    differs = {
        name
        for name in git.names("diff", "--name-only", "--no-renames", "-z", "origin/main", "--")
        if name.startswith(("data/", "runs/"))
    }
    # `.gitignore` が除いていない、まだ git に入れていない記録。
    differs |= set(git.names("ls-files", "--others", "--exclude-standard", "-z", "--", "data"))
    if differs:
        names = sorted(differs)
        plan.blockers.append(
            f"git で管理する data/ の記録のうち {len(names)} 個が origin/main と違うか、main に無い"
            f"（例: {names[0]}）。git pull するか、PR で main に入れてからやり直す"
        )


def _ahead(git: Git, ref: str) -> int:
    return int(git.read("rev-list", "--count", ref, "--not", "--remotes=origin"))


def _worktrees(git: Git) -> list[tuple[Path, bool]]:
    """worktree のフォルダと、ブランチが無い（detached）か。"""
    found: list[tuple[Path, bool]] = []
    for block in git.read("worktree", "list", "--porcelain").split(b"\n\n"):
        fields = [os.fsdecode(line) for line in block.split(b"\n") if line]
        for line in fields:
            if line.startswith("worktree "):
                found.append((Path(line.removeprefix("worktree ")), "detached" in fields))
    return found
