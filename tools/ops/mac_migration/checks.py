"""Mac Studio の準備の検査（D71 第3.6節の 7）。写す前（`preflight`）と写した後（`postcheck`）。

読むだけ。認証は、あるかどうかをコマンドの終了コードだけで見る（値もアカウントの名前も出さない）。
確かめられなかった項目は不合格にする。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from tools.ops.mac_migration.data_rules import (
    Kind,
    Records,
    classify_data,
)
from tools.ops.mac_migration.host import Git, GitFailure, Host, launchd_problems
from tools.ops.mac_migration.listing import HOME, REPO, Digest, Roots, compare, linked, walk
from tools.ops.mac_migration.plan import EXEC_WORKTREE

__all__ = [
    "FREE_MINIMUM",
    "Check",
    "deny_path_problems",
    "postcheck",
    "preflight",
]

#: 入れるソフトウェア（D71 第3.6節の 2。`xcode-select` は git を入れる開発ツール）。
PROGRAMS: Final = ("git", "brew", "uv", "gh", "node", "claude", "aws", "rsync")
KEYCHAIN_ACCOUNT: Final = "odyssey"
#: API キーの項目の名前（D69。正本は `tools/ops/claude_api/` の `KEYCHAIN_SERVICE`）。
KEYCHAIN_SERVICES: Final = ("odyssey-claude-evaluator", "odyssey-claude-audit")
#: 封印の定期取得に使う AWS のプロファイル（`tools/survey/aws_mt5_probe/lib.sh`）。
WANTED_PROFILE: Final = "odyssey-mt5-probe"
#: Mac Studio に入れない AWS のプロファイル（D71 第2.5節）。
REFUSED_PROFILES: Final = ("odyssey-runner", "odyssey-migrator")
#: 研究が使う量の目安（D70 の仮決定 6）。空きはこれより多く要る。
FREE_MINIMUM: Final = 150 * 1000**3
#: 写した後に残したい空き（D70 第3.3節「空きに 100 GB 以上」）。
FREE_AFTER_COPY: Final = 100 * 1000**3
#: 自動で macOS を変える設定（D71-7 = A）。見つけるだけ・下ろすだけの設定は見ない。
UPDATE_KEYS: Final = {
    "AutomaticallyInstallMacOSUpdates": "macOS アップデートの自動インストール",
    "CriticalUpdateInstall": "セキュリティ対応の自動インストール",
}
#: iCloud の「デスクトップと書類」の同期。公開の仕様ではない（2027-01-01 に、macOS 14 の今の Mac で
#: 値があることを見た）。無ければ人間が見る。
ICLOUD_KEYS: Final = (
    "com.apple.finder",
    {"FXICloudDriveDesktop": "デスクトップの同期", "FXICloudDriveDocuments": "書類の同期"},
)
#: イメージの開く場所の設定（封印のイメージの PR（D71 第6節の順 8）が足す。形は
#: `src/odyssey_fx/app/config/sealed_image.py`。その PR の merge の後に、その読み方に替える）。
MOUNT_CONFIG: Final = "configs/sealed/disk_image.yaml"
_MOUNT_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
SEEN_FILES: Final = ("pending_judgments.md", "seen_conversations.md")
_DENY: Final = re.compile(r"Read\(/(/[^)]*)\)")
VOLUMES: Final = Path("/Volumes")


@dataclass(frozen=True, slots=True)
class Check:
    """検査 1 項目。`problems`（不合格）と `human`（ツールでは確かめられず、人間が目で確かめる物）が
    どちらも空なら合格。"""

    name: str
    problems: tuple[str, ...] = ()
    detail: str = ""
    human: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems and not self.human


def _check(name: str, problems: list[str], detail: str = "") -> Check:
    return Check(name, tuple(problems), detail)


def deny_path_problems(settings: Any, roots: Roots) -> list[str]:
    """Claude に読ませない設定の絶対パスが、このマシンのユーザー名とリポジトリの場所に合うか。"""
    try:
        rules = [str(rule) for rule in settings["permissions"]["deny"]]
    except (KeyError, TypeError):
        return [".claude/settings.json の permissions.deny を読めない"]
    paths = [match[1] for rule in rules if (match := _DENY.fullmatch(rule)) is not None]
    inside = [path for path in paths if not path.startswith("/Volumes/")]
    problems = [
        f"ホームフォルダ {roots.home} の下を指していない: {path}"
        for path in inside
        if not path.startswith(f"{roots.home}/")
    ]
    if not any(path.startswith(f"{roots.repo}/") for path in inside):
        problems.append(f"リポジトリ {roots.repo} の下を断る行が無い")
    return problems


def preflight(roots: Roots, host: Host, settings: Any, *, copy_bytes: int) -> list[Check]:
    """写す前の検査。不合格があれば写さない。"""
    found = {name: host.which(name) for name in PROGRAMS}
    missing = [
        f"{name} が絶対パスで見つからない"
        for name, path in found.items()
        if path is None or not os.path.isabs(path)
    ]
    if host.run(["xcode-select", "-p"]).code != 0:
        missing.append("Xcode のコマンドラインツールが無い")
    need = max(FREE_MINIMUM, copy_bytes + FREE_AFTER_COPY)
    free = host.free_bytes(roots.repo)
    wanted = (roots.repo / ".python-version").read_text(encoding="utf-8").strip()
    return [
        _check("ソフトウェア", missing, "、".join(f"{k}={v}" for k, v in found.items())),
        _check(
            "マシンの種類が arm64",
            [] if host.machine == "arm64" else [f"platform.machine() が {host.machine}"],
            host.machine,
        ),
        _check(
            "Python の版",
            [] if host.python_version == wanted else [f"{host.python_version}（{wanted} が要る）"],
            host.python_version,
        ),
        _check(
            "ユーザー名とリポジトリの場所が、Claude に読ませない設定と合う",
            deny_path_problems(settings, roots),
        ),
        _check("リポジトリが origin/main の clone", _clone_problems(roots, host)),
        _check("認証", _auth_problems(roots, host)),
        _check(
            "ディスクの空き",
            [] if free >= need else [f"空き {free:,} バイト。{need:,} バイトが要る"],
            f"{free:,} バイト",
        ),
        _check("launchd に登録していない", launchd_problems(host)),
        _switches(
            "macOS の自動の更新が切れている",
            host,
            "/Library/Preferences/com.apple.SoftwareUpdate",
            UPDATE_KEYS,
        ),
        _switches("iCloud の「デスクトップと書類」の同期が切れている", host, *ICLOUD_KEYS),
    ]


def _switches(name: str, host: Host, domain: str, keys: Mapping[str, str]) -> Check:
    """macOS の設定の値を読む（`defaults read`。書かない）。1 なら不合格、0 なら合格、読めないか
    ほかの値なら、合格にせず人間に任せる。"""
    on: list[str] = []
    unknown: list[str] = []
    for key, text in keys.items():
        reply = host.run(["defaults", "read", domain, key])
        value = reply.out.strip()
        if reply.code == 0 and value == b"1":
            on.append(f"{text} がオンになっている")
        elif reply.code != 0 or value != b"0":
            unknown.append(f"{text}（設定 {key} を読めない）")
    return Check(name, tuple(on), human=tuple(unknown))


def _clone_problems(roots: Roots, host: Host) -> list[str]:
    if not (roots.repo / ".git").is_dir():
        return ["clone したリポジトリのルートディレクトリでない"]
    git = Git(host, roots.repo)
    problems: list[str] = []
    try:
        if git.read("rev-parse", "HEAD") != git.read("rev-parse", "origin/main"):
            problems.append("HEAD が origin/main と違う")
        if git.read("status", "--porcelain"):
            problems.append("未コミットの変更がある")
    except GitFailure as exc:
        problems.append(str(exc))
    return problems


def _auth_problems(roots: Roots, host: Host) -> list[str]:
    """認証があるか。コマンドの出力は、プロファイルの名前の一覧のほかは使わない。"""
    probes = (
        ("GitHub（gh auth login）", ["gh", "auth", "status"]),
        ("Claude Code のログイン", ["claude", "auth", "status"]),
        ("git の利用者の名前", ["git", "config", "--get", "user.name"]),
        ("git の利用者のメールアドレス", ["git", "config", "--get", "user.email"]),
        # 公開のリポジトリは認証なしで読めるので、push の下見（何も送らない）で確かめる。
        (
            "git の push の認証",
            [
                "git",
                "push",
                "--dry-run",
                "--quiet",
                "origin",
                "refs/remotes/origin/main:refs/heads/mac-migration-auth-check",
            ],
        ),
        *(
            (
                f"キーチェーンの {service}",
                ["security", "find-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", service],
            )
            for service in KEYCHAIN_SERVICES
        ),
    )
    problems = [
        f"{name} を確かめられない"
        for name, args in probes
        if host.run(args, cwd=roots.repo, env={"GIT_TERMINAL_PROMPT": "0"}).code != 0
    ]
    reply = host.run(["aws", "configure", "list-profiles"])
    profiles = set(reply.out.decode("utf-8", "replace").split())
    if reply.code != 0 or WANTED_PROFILE not in profiles:
        problems.append(f"AWS のプロファイル {WANTED_PROFILE}（封印の定期取得用）が無い")
    problems += [
        f"入れない決まりの AWS のプロファイルがある: {name}"
        for name in REFUSED_PROFILES
        if name in profiles
    ]
    return problems


def postcheck(
    roots: Roots,
    host: Host,
    *,
    before: Mapping[tuple[str, str], Digest],
    payload: Mapping[str, Any],
    after: Mapping[tuple[str, str], Digest],
    volumes: Path = VOLUMES,
) -> list[Check]:
    """写した後の検査。不合格があれば launchd に登録しない。`payload` は、写す前の一覧のファイルの
    残りの項目（今の Mac の launchd の状態と、封印の物の元のパス）。"""
    seen = roots.home / "odyssey_d50_seen"
    result = compare(before, after)
    differs = []
    if not result.ok:
        differs.append(f"無い {len(result.missing)} 個、違う {len(result.different)} 個")
    source = payload.get("source_launchd")
    return [
        # イメージを使う検査より先に見る（仮決定 88: イメージを開く前に切る）。
        _remote_login(roots, host, volumes),
        _check(
            "~/odyssey_d50_seen/ のファイル",
            [f"無い: {name}" for name in SEEN_FILES if not (seen / name).is_file()],
        ),
        _check("写す前と後の一覧が合う", differs, f"{result.same} 個が同じ"),
        _check("実行用の worktree と試行台帳", _exec_problems(roots, host)),
        _check(
            "封印のリンクの先がイメージの中にある（イメージを開いて実行する）",
            _sealed_problems(roots, payload.get("sealed"), volumes),
        ),
        _check(
            "イメージを閉じても、ふだんの研究が読む物が欠けない",
            _closed_image_problems(roots, host, before),
        ),
        _check("暗号化していない封印の物が無い", _plain_sealed(roots)),
        _check(
            "今の Mac の launchd の登録が外れている（一覧を作った時点）",
            [] if source == [] else ["写す前の一覧に、外れていたことの記録が無い"],
        ),
        _check("この Mac の launchd にまだ登録していない", launchd_problems(host)),
    ]


def _exec_problems(roots: Roots, host: Host) -> list[str]:
    tree = roots.repo / EXEC_WORKTREE
    if not (tree / ".git").is_file():
        return [f"worktree が無い: {EXEC_WORKTREE}"]
    git = Git(host, tree)
    problems: list[str] = []
    try:
        if git.read("rev-parse", "--abbrev-ref", "HEAD").strip() != b"runner/exec":
            problems.append("ブランチが runner/exec でない")
        common = os.fsdecode(git.read("rev-parse", "--git-common-dir").strip())
        if (tree / common).resolve() != (roots.repo / ".git").resolve():
            problems.append("このリポジトリの worktree でない")
        ledger = (tree / "research" / "trial_ledger.jsonl").read_bytes()
        if ledger != git.main_file("research/trial_ledger.jsonl"):
            problems.append("試行台帳が origin/main と違う")
    except (GitFailure, OSError) as exc:
        problems.append(f"確かめられない（{exc}）")
    return problems


def _remote_login(roots: Roots, host: Host, volumes: Path) -> Check:
    """リモートログイン（sshd）が切れているか。封印のイメージが開いている間に入っていれば、その
    組み合わせも理由に出す（仮決定 88）。"""
    name = "リモートログインが切れている"
    reply = host.run(["launchctl", "print", "system/com.openssh.sshd"])
    if reply.code == 0:
        problems = ["オンになっている。封印のイメージを開く前に切る"]
        try:
            opened = _mount_point(roots, volumes).exists()
        except ValueError:
            opened = False  # 場所が決まっていないことは、封印のリンクの検査が不合格にする
        if opened:
            problems.append("封印のイメージが開いている間に入っている。すぐにイメージを閉じる")
        return Check(name, tuple(problems))
    if b"Could not find service" in reply.out + reply.err:
        return Check(name)
    return Check(name, human=("システム設定 → 一般 → 共有 → リモートログイン",))


def _mount_point(roots: Roots, volumes: Path) -> Path:
    """git で管理する設定の、イメージの開く場所。決まっていない・形が違えば `ValueError`。"""
    try:
        config = yaml.safe_load((roots.repo / MOUNT_CONFIG).read_text(encoding="utf-8"))
        mount = Path(config["mount_point"])
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise ValueError(f"イメージの開く場所が決まっていない（{MOUNT_CONFIG}）") from exc
    if mount.parent != volumes or not _MOUNT_NAME.fullmatch(mount.name):
        raise ValueError(f"イメージの開く場所の形が違う（{MOUNT_CONFIG}）")
    return mount


def _sealed_problems(roots: Roots, sealed: Any, volumes: Path) -> list[str]:
    """今の Mac にあった封印の物が、リンクを通して、イメージの中に同じ大きさであるか。名前と大きさ
    だけを見る。"""
    if not isinstance(sealed, list) or not sealed:
        return ["写す前の一覧に、封印の物の記録が無い"]
    try:
        mount = _mount_point(roots, volumes)
    except ValueError as exc:
        return [str(exc)]
    counts = {"リンクを通らない": 0, "リンクの先が無い": 0, "イメージの外": 0, "大きさが違う": 0}
    example: dict[str, str] = {}

    def add(kind: str, name: str) -> None:
        counts[kind] += 1
        example.setdefault(kind, name)

    for item in sealed:
        root, name, size = item["root"], item["path"], item["size"]
        if not item["linked"]:
            continue  # リンクを張らずにイメージへ移す（仮決定 27）
        base = roots.repo if root == REPO else roots.home
        if linked(base, name) is None:
            add("リンクを通らない", name)
            continue
        target = (base / name).resolve()
        if not target.is_relative_to(mount.resolve()):
            add("イメージの外", name)
        elif not target.exists():
            add("リンクの先が無い", name)
        elif size is not None and target.stat().st_size != size:
            add("大きさが違う", name)
    return [f"{kind}: {count} 個（例: {example[kind]}）" for kind, count in counts.items() if count]


def _closed_image_problems(
    roots: Roots, host: Host, before: Mapping[tuple[str, str], Digest]
) -> list[str]:
    """写した `data/` の物と、git で管理する `data/` の物（snapshot と値の版の目録など）が、リンクを
    通らない実物としてあるか。リンクを通る物は、イメージを閉じると読めなくなる。

    「ふだんの研究が読む物」が写す一覧に全部入っていることは、一覧を作るときに確かめている（研究
    期間の物がイメージの側に入っていれば、`plan` が止まる）。"""
    try:
        names = Git(host, roots.repo).tracked_on_main("data")
    except GitFailure as exc:
        return [f"確かめられない（{exc}）"]
    names |= {name for root, name in before if root == REPO and name.startswith("data/")}
    if not names:
        return ["調べる物が 1 つも無い"]
    lost = sorted(
        name
        for name in names
        if linked(roots.repo, name) is not None or not (roots.repo / name).is_file()
    )
    return [f"{len(lost)} 個（例: {lost[0]}）"] if lost else []


def _plain_sealed(roots: Roots) -> list[str]:
    """封印の形の物が、リンクでない実物として置かれていないか。"""
    found = [
        item.name
        for item in walk(roots.repo, "data")
        if item.kind == "file" and classify_data(item.name, records=Records()) is Kind.SEALED
    ]
    spread = roots.home / "odyssey_d50_spread"
    if spread.is_dir() and not spread.is_symlink():
        found.append(f"{HOME}:odyssey_d50_spread")
    return [f"{len(found)} 個（例: {found[0]}）"] if found else []
