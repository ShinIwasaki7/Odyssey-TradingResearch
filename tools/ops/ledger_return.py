"""試行台帳の正本を S3 から手元に戻す前の確認（D71 第3.2節。ADR-0051 第3項）。

試行台帳の宣言（`configs/ledger/trial_ledger_store.yaml`）を手元のファイルに変える前に、次の 3 つの
`trial_ledger.jsonl` が同じバイト列であることを確かめる。1 つでも違うまま切り替えると、台帳の鎖が
2 本に分かれる。

- 台帳の保存先（S3）の最新を、人間が下ろしたファイル
- `origin/main` の `research/trial_ledger.jsonl`
- 実行用の worktree（`.claude/worktrees/runner-exec`）の `research/trial_ledger.jsonl`。コミットして
  いない変更があれば（`HEAD` の版と違えば）、同じとは読まない

部分命令（使う順）::

    uv run python -m tools.ops.ledger_return commands
    uv run python -m tools.ops.ledger_return compare --s3-file <下ろしたファイル>
    uv run python -m tools.ops.ledger_return patch --s3-file <下ろしたファイル> --out <差分>
    uv run python -m tools.ops.ledger_return recheck --first <前のファイル> --s3-file <下ろし直し>

- ``commands``: 人間が実行する AWS の命令（下ろす、書き込みを止める、下ろし直す、元に戻す）を出す。
- ``compare``: 下ろしたファイルに読込の検査（D09 §10.12.2 の L1〜L10）を当て、3 つを比べる。
- ``patch``: S3 が `origin/main` より長いときだけ、足りない行を足す差分のファイルを書く。実行用の
  worktree が古い・コミットしていない変更があるだけなら書く。結果が「止める」なら書かない。
- ``recheck``: 書き込みを止めた後に下ろし直したファイルが、前のファイルと同じで、3 つが今も同じかを
  確かめる。

``commands`` のほかは、比べる前に、Voyager Research Engine が人間の停止で止まっていて、1 歩が
実行中でないことを確かめる。違うか、確かめられなければ、比べずに止める（終了コード 2）。

終了コード: 0 = 3 つが同じ（``commands``・``patch`` は、出せた・書けた）、1 = 同じでない（宣言を
変えてはならない）、2 = 引数か前提の誤り（ファイルが無い、人間の停止でない、git の失敗、
想定外の例外など）。

**AWS を呼ばない。** リポジトリの中のファイルを書き換えない（git の `origin/main` の参照だけは、
古い版と比べないように取り直す）。台帳の行の中身は画面に出さない（行数・バイト数・SHA-256 だけ）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.trial_ledger_store import load_trial_ledger_store
from odyssey_fx.evaluation.adapters.fs_store import parse_trial_ledger_bytes
from odyssey_fx.evaluation.application.ports import TrialLedgerReadFailure
from tools.ops.research_runner.cli import EXEC_WORKTREE
from tools.ops.research_runner.runner import Paths
from tools.ops.research_runner.state import StateStore

#: 人間が Voyager Research Engine を止めたことを表す、停止の理由の識別子。
HUMAN_PAUSE: Final = "HUMAN_PAUSE"
LEDGER: Final = "research/trial_ledger.jsonl"
#: 台帳の保存先の物の名前（D37 第5.4.1節）。
KEY: Final = "trial_ledger.jsonl"
#: 下ろしたファイルと差分のファイルの保存先の既定（リポジトリの外）。
DEFAULT_FOLDER: Final = "odyssey_ledger_return"
#: 書き込みを止めるために、バケットの決まりに足す文の名前。
BLOCK_SID: Final = "DenyLedgerWritesForReturnToMac"

EXIT_OK: Final = 0
EXIT_NOT_SAME: Final = 1
EXIT_INPUT: Final = 2


class InputError(Exception):
    """引数か前提の誤り（終了コード 2）。文に台帳の行の中身を入れない。"""


class Relation(Enum):
    """S3 の台帳から見た、もう 1 つの台帳との関係。"""

    SAME = "同じ"
    S3_LONGER = "S3 の方が長い"
    S3_SHORTER = "S3 の方が短い"
    DIVERGED = "途中が違う"


class Verdict(Enum):
    """3 つを比べた結果。`SAME` のほかは、宣言を変えてはならない。"""

    SAME = "同じ"
    S3_LONGER = "S3 が長い（origin/main に行が足りない）"
    UNCOMMITTED = "実行用の worktree にコミットしていない変更がある（止める）"
    EXEC_BEHIND = "実行用の worktree が古い（S3 と origin/main は同じ）"
    STOP = "止める（人間に知らせる）"


@dataclass(frozen=True, slots=True)
class Comparison:
    verdict: Verdict
    messages: tuple[str, ...]


# --- 比べる（バイト列だけを見る） ---------------------------------------------------------


def relation(s3: bytes, other: bytes) -> Relation:
    """短い方が長い方の先頭と同じで、行の終わりで切れているときだけ「長い・短い」と読む。"""
    if s3 == other:
        return Relation.SAME
    shorter, longer = sorted((s3, other), key=len)
    if not longer.startswith(shorter) or (shorter and not shorter.endswith(b"\n")):
        return Relation.DIVERGED
    return Relation.S3_LONGER if longer is s3 else Relation.S3_SHORTER


def read_defect(data: bytes) -> str | None:
    """読込の検査（D09 §10.12.2）に当たった種類と行番号。通れば `None`。

    検査の `detail` は行の値を含みうるので出さない。
    """
    read = parse_trial_ledger_bytes(data)
    if isinstance(read, TrialLedgerReadFailure):
        line = "" if read.line_number is None else f"（行 {read.line_number}）"
        return f"{read.kind.value}{line}"
    return "末尾が行の終わりでない（書きかけか、下ろす途中で切れた）" if read.torn_tail else None


def _sizes(name: str, data: bytes) -> str:
    return (
        f"{name}: {data.count(b'\n')} 行、{len(data)} バイト、"
        f"SHA-256 {hashlib.sha256(data).hexdigest()}"
    )


def _describe(name: str, s3: bytes, other: bytes, found: Relation) -> str:
    if found is Relation.SAME:
        return f"{name}: S3 と同じ"
    if found is Relation.DIVERGED:
        limit = min(len(s3), len(other))
        index = next((i for i in range(limit) if s3[i] != other[i]), limit)
        return f"{name}: S3 と途中が違う（行 {s3.count(b'\n', 0, index) + 1} から）"
    lines = abs(s3.count(b"\n") - other.count(b"\n"))
    if found is Relation.S3_LONGER:
        return f"{name}: S3 より {lines} 行足りない"
    return f"{name}: S3 より {lines} 行多い"


def _uncommitted(s3: bytes, main: bytes, executing: bytes) -> str:
    """コミットしていない変更のある台帳が、ほかのどれと同じバイト列か。"""
    same = [name for name, data in (("S3", s3), ("origin/main", main)) if data == executing]
    found = f"{' と '.join(same)} と同じ" if same else "S3 とも origin/main とも違う"
    return _sizes(
        f"実行用の worktree にコミットしていない変更がある。今のファイルは {found}", executing
    )


def compare(s3: bytes, main: bytes, executing: bytes, exec_head: bytes) -> Comparison:
    """S3 の最新・`origin/main`・実行用の worktree の 3 つを比べる（D71 第3.2節の手順 2・3）。

    `exec_head` は実行用の worktree の `HEAD` の版。ファイルと違えば、コミットしていない変更がある。
    """
    defect = read_defect(s3)
    if defect is not None:
        return Comparison(Verdict.STOP, (f"S3: 読込の検査に通らない: {defect}",))
    to_main, to_exec = relation(s3, main), relation(s3, executing)
    messages: tuple[str, ...] = (
        _describe("origin/main", s3, main, to_main),
        _describe("実行用の worktree", s3, executing, to_exec),
    )
    if executing != exec_head:
        messages += (_uncommitted(s3, main, executing),)
    if {to_main, to_exec} & {Relation.S3_SHORTER, Relation.DIVERGED}:
        verdict = Verdict.STOP
    elif executing != exec_head:
        verdict = Verdict.UNCOMMITTED
    elif to_main is Relation.S3_LONGER:
        verdict = Verdict.S3_LONGER
    elif to_exec is Relation.S3_LONGER:
        verdict = Verdict.EXEC_BEHIND
    else:
        verdict = Verdict.SAME
    return Comparison(verdict, messages)


_NEXT: Final = {
    Verdict.SAME: "3 つは同じバイト列です。",
    Verdict.S3_LONGER: (
        "宣言を変えてはいけません。次は、patch で差分のファイルを作り、足りない行を足すだけの PR を"
        "main に入れてから、比べ直します。"
    ),
    Verdict.UNCOMMITTED: (
        "宣言を変えてはいけません。今のファイルが S3 か origin/main と同じと出たときだけ、人間の go"
        "の後に、司令塔がそのファイルを HEAD の版に戻し、足りない行の PR が main に入った後に早送り"
        "してから、比べ直します。どちらとも違うときは、戻さずに止めて、人間に知らせてください"
        "（このツールは worktree を変えません）。"
    ),
    Verdict.EXEC_BEHIND: (
        "宣言を変えてはいけません。次は、人間の go の後に、司令塔が実行用の worktree を"
        "origin/main まで早送りしてから、比べ直します（このツールは worktree を変えません）。"
    ),
    Verdict.STOP: "宣言を変えてはいけません。何も変えずに止めて、人間に知らせてください。",
}


# --- 読む ----------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> bytes:
    completed = subprocess.run(  # noqa: S603 - 決まった引数の git だけ
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        reason = completed.stderr.decode("utf-8", "replace").strip()
        raise InputError(f"git {args[0]} に失敗した: {reason}")
    return completed.stdout


def worktrees(repo: Path) -> tuple[Path, ...]:
    """このリポジトリの worktree の全部（先頭が、ふだん `git pull` を実行しているフォルダ）。"""
    listed = _git(repo, "worktree", "list", "--porcelain").decode("utf-8").splitlines()
    return tuple(
        Path(item.removeprefix("worktree ")).resolve()
        for item in listed
        if item.startswith("worktree ")
    )


def _outside(path: Path, roots: Sequence[Path]) -> Path:
    """リポジトリの外のパスであることを確かめる（台帳の行が、誤ってコミットに入るのを防ぐ）。"""
    resolved = path.expanduser().resolve()
    if any(resolved.is_relative_to(root) for root in roots):
        raise InputError(f"リポジトリの外のパスを指定する: {resolved}")
    return resolved


def _read(path: Path, name: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise InputError(f"{name}を読めない: {path}（{exc.strerror}）") from None


@dataclass(frozen=True, slots=True)
class Ledgers:
    """比べる 3 つのバイト列。"""

    s3: bytes
    main: bytes
    executing: bytes
    #: 実行用の worktree の `HEAD` の版。
    exec_head: bytes
    main_commit: str

    def compared(self) -> Comparison:
        return compare(self.s3, self.main, self.executing, self.exec_head)


def require_paused(root: Path) -> None:
    """Voyager Research Engine が人間の停止で止まっていて、1 歩が実行中でないことを確かめる。

    ほかの理由だけの停止（ディスクの空きの不足など）は、自動で解けて切り替えの途中に再開しうるので
    通さない。ほかの理由が一緒にあってもよい。
    状態が無い・読めないときも、確かめられないので止める。停止の理由や状態の中身は出さない。
    """
    paths = Paths(repo=root, exec_worktree=root / EXEC_WORKTREE, snapshots=root)
    try:
        state = StateStore(paths.state_dir).load_global()
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        state = None
    if state is None:
        raise InputError("Voyager Research Engine の状態を読めない（人間の停止か確かめられない）")
    if state.find_reason(HUMAN_PAUSE) is None:
        raise InputError(
            "Voyager Research Engine が人間の停止で止まっていない（人間が止めてから比べる）"
        )
    if os.path.lexists(paths.lock_path):
        raise InputError(
            "Voyager Research Engine の 1 歩が実行中（step.lock がある）。終わってから比べ直す"
        )


def read_ledgers(repo: Path, s3_file: Path) -> Ledgers:
    roots = worktrees(repo)
    require_paused(roots[0])
    s3 = _read(_outside(s3_file, roots), "下ろした S3 の台帳")
    executing_root = roots[0] / EXEC_WORKTREE
    if executing_root.resolve() not in roots:
        raise InputError(f"実行用の worktree が無い: {executing_root}")
    executing = _read(executing_root / LEDGER, "実行用の worktree の台帳")
    # 手元の origin/main の参照は古いことがあるので、取り直してから比べる。
    _git(repo, "fetch", "--quiet", "origin", "+refs/heads/main:refs/remotes/origin/main")
    commit = _git(repo, "rev-parse", "--verify", "refs/remotes/origin/main").decode().strip()
    return Ledgers(
        s3=s3,
        main=_git(repo, "cat-file", "blob", f"{commit}:{LEDGER}"),
        executing=executing,
        exec_head=_git(executing_root, "cat-file", "blob", f"HEAD:{LEDGER}"),
        main_commit=commit,
    )


def _report(ledgers: Ledgers, compared: Comparison) -> None:
    print(_sizes("S3 の最新（下ろしたファイル）", ledgers.s3))
    print(_sizes(f"origin/main（{ledgers.main_commit[:12]}）", ledgers.main))
    print(_sizes("実行用の worktree", ledgers.executing))
    print(_sizes("実行用の worktree の HEAD の版", ledgers.exec_head))
    for message in compared.messages:
        print(f"- {message}")
    print(f"結果: {compared.verdict.value}")


# --- 足りない行を足す差分のファイル ---------------------------------------------------------


def append_patch(main: bytes, s3: bytes) -> bytes:
    """`main` の台帳を `s3` にする、`git apply` 用の差分（当てた結果も確かめる）。"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for side, data in (("a", main), ("b", s3)):
            target = root / side / LEDGER
            target.parent.mkdir(parents=True)
            target.write_bytes(data)
        made = subprocess.run(  # noqa: S603 - 決まった引数の git だけ
            # フォルダの名前 a・b が、差分の頭の a/・b/ になる。
            ["git", "diff", "--no-index", "--no-prefix", "--no-ext-diff", "--no-textconv"]  # noqa: S607
            + ["--no-color", "--text", "--full-index", "-U3", f"a/{LEDGER}", f"b/{LEDGER}"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if made.returncode != 1:  # 1 = 違いがある
            raise InputError("差分を作れなかった（git diff の失敗）")
        applied = subprocess.run(
            ["git", "apply", "-"],  # noqa: S607
            cwd=root / "a",
            input=made.stdout,
            capture_output=True,
            check=False,
        )
        if applied.returncode != 0 or (root / "a" / LEDGER).read_bytes() != s3:
            raise InputError("作った差分を当てても、S3 の台帳と同じにならない（何も書いていない）")
    return made.stdout


# --- 人間が実行する AWS の命令 --------------------------------------------------------------


def _download(bucket: str, profile: str | None, target: Path) -> str:
    file, folder = shlex.quote(str(target)), shlex.quote(str(target.parent))
    named = "" if profile is None else f" --profile {shlex.quote(profile)}"
    return f"""( set -eu
  mkdir -p {folder}
  if [ -e {file} ]; then echo '止める: 同じ名前のファイルがもうある'; exit 1; fi
  size=$(aws s3api get-object --bucket {bucket} --key {KEY}{named} \\
    --query ContentLength --output text {file})
  if [ "$size" != "$(wc -c < {file} | tr -d ' ')" ]; then echo '止める: 大きさが違う'; exit 1; fi
  echo "下ろした: $size バイト" )"""


def block_statement(bucket: str) -> dict[str, str]:
    """台帳の保存先への書き込みを、管理者を含む全員に断る文。"""
    return {
        "Sid": BLOCK_SID,
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:PutObject",
        "Resource": f"arn:aws:s3:::{bucket}/*",
    }


def _change_policy(bucket: str, program: str, after: str, check: str) -> str:
    statement = shlex.quote(json.dumps(block_statement(bucket)))
    get = f"aws s3api get-bucket-policy --bucket {bucket} --query Policy --output text"
    return f"""( set -eu
  aws sts get-caller-identity --query Arn --output text
  {get} > {after}.before
  jq --argjson block {statement} '{program}' {after}.before > {after}
  aws s3api put-bucket-policy --bucket {bucket} --policy file://{after}
  {get} > {after}.now
  jq -e '{check}' {after}.now > /dev/null
  echo "変えた: $(TZ=Asia/Tokyo date '+%Y-%m-%d %H:%M:%S') JST" )"""


def aws_commands(bucket: str, profile: str | None, folder: Path) -> str:
    """人間が実行する命令の文。命令の中に `#` のコメントを書かない（zsh に貼ると落ちるため）。"""
    first, second = folder / "trial_ledger_1.jsonl", folder / "trial_ledger_2.jsonl"
    named = "" if profile is None else f" --profile {shlex.quote(profile)}"
    others = "[.Statement[] | select(.Sid != $block.Sid)]"
    tool = "uv run python -m tools.ops.ledger_return"
    block = _change_policy(
        bucket,
        f".Statement = {others} + [$block]",
        "ledger_policy_blocked.json",
        f'any(.Statement[]; .Sid == "{BLOCK_SID}")',
    )
    unblock = _change_policy(
        bucket,
        f".Statement = {others}",
        "ledger_policy_unblocked.json",
        f'all(.Statement[]; .Sid != "{BLOCK_SID}")',
    )
    return f"""試行台帳の正本を手元に戻す前に、人間が実行する命令（D71 第3.2節）。

前提（人間が確かめる）: Voyager Research Engine が人間の停止で止まっていて、1 歩が
実行中でない。探索の実行が Mac にも AWS にも 0 本。AWS の計算機が 0 台。実行記録の PR が
0 件。1 つでも違えば始めない。
このうちツールが比べる前に確かめるのは、人間の停止と、1 歩が実行中でないことだけ。
どの段でも、失敗したら先へ進まない。

■ 1. 台帳の最新を下ろす（この Mac のターミナル）

{_download(bucket, profile, first)}

続けて、3 つを比べる。「結果: 同じ」になるまで、2 へ進まない。
下ろし直すときは、commands の --folder で別のフォルダを指定し、命令を出し直す。

{tool} compare --s3-file {shlex.quote(str(first))}

■ 2. 台帳の保存先への書き込みを止める（管理者の AWS CloudShell）

今のバケットの決まりを残したまま、書き込みを断る文を 1 つ足す。管理者の書き込みも断る。最初の行に
管理者の ARN が、最後に「変えた」と時刻が出れば成功。時刻は、書き込みを止めた時刻として記録する。

{block}

■ 3. 書き込みが止まったことを確かめる（この Mac のターミナル）

aws s3api put-object --bucket {bucket} --key {KEY}{named} \\
  --body {shlex.quote(str(first))} --if-none-match '*'

AccessDenied と出れば、止まっている。PreconditionFailed なら、まだ止まっていない（少し待って、もう
一度実行する）。「物が無いときだけ書く」という条件つきなので、どちらのときも台帳は変わらない。
それ以外の結果（成功を含む）なら、止めて知らせる。

台帳のバケットの決まりを持つ CloudFormation のスタックを更新すると、2 で足した文が消えるおそれが
ある（未確認）。更新した後は、この 3 をやり直して、文が効いているかを確認する。

■ 4. 台帳の最新を下ろし直す（この Mac のターミナル。3 で AccessDenied を見た後）

{_download(bucket, profile, second)}

続けて、変わっていないことを確かめる。「結果: 同じ」なら、試行台帳の宣言の PR を merge してよい。

{tool} recheck --first {shlex.quote(str(first))} --s3-file {shlex.quote(str(second))}

この出力（行数・バイト数・SHA-256・結果）と、2 の時刻を、試行台帳の宣言の PR の本文に写す。

■ 元に戻すとき（管理者の AWS CloudShell）

2 で足した文だけを取り除く。使ってよいのは、手元の試行台帳に新しい行を書く前だけ（D71 第4節）。

{unblock}
"""


# --- 入口 ----------------------------------------------------------------------------------


def _commands(args: argparse.Namespace) -> int:
    declared = load_trial_ledger_store(args.repo).s3
    if declared is None:
        raise InputError("試行台帳の宣言が、もう手元のファイルになっている（S3 の命令は要らない）")
    folder = _outside(args.folder, worktrees(args.repo))
    print(aws_commands(declared.bucket, declared.profile, folder))
    return EXIT_OK


def _compare(args: argparse.Namespace) -> int:
    ledgers = read_ledgers(args.repo, args.s3_file)
    compared = ledgers.compared()
    _report(ledgers, compared)
    print(_NEXT[compared.verdict])
    return EXIT_OK if compared.verdict is Verdict.SAME else EXIT_NOT_SAME


def _patch(args: argparse.Namespace) -> int:
    out = _outside(args.out, worktrees(args.repo))
    ledgers = read_ledgers(args.repo, args.s3_file)
    compared = ledgers.compared()
    _report(ledgers, compared)
    if compared.verdict is Verdict.STOP:
        print(f"差分のファイルは書いていません。{_NEXT[Verdict.STOP]}")
        return EXIT_NOT_SAME
    # 実行用の worktree が古い・コミットしていない変更があるだけなら、差分は書く。
    if relation(ledgers.s3, ledgers.main) is not Relation.S3_LONGER:
        print(
            "差分のファイルは書いていません（書くのは、S3 が origin/main より長いときだけです）。"
        )
        return EXIT_NOT_SAME
    patch = append_patch(ledgers.main, ledgers.s3)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("xb") as stream:
            stream.write(patch)
    except FileExistsError:
        raise InputError(f"もうあるファイルには書かない: {out}") from None
    except OSError as exc:
        raise InputError(f"差分のファイルを書けない: {out}（{exc.strerror}）") from None
    print(f"差分のファイルを書いた: {out}（台帳の行が入っているので、中身を開かない）")
    print("次は、人間の go の後に、司令塔が足りない行を足すだけの PR を作る。")
    print(f"当て方: origin/main から作った worktree で git apply {shlex.quote(str(out))}")
    print(f"当てた後の {LEDGER} の SHA-256 は {hashlib.sha256(ledgers.s3).hexdigest()} になる。")
    print(
        "PR は、いつものレビューと CI の台帳の検査（追記だけ）を通し、人間の答えの後に merge する。"
    )
    return EXIT_OK


def _recheck(args: argparse.Namespace) -> int:
    first_file = _outside(args.first, worktrees(args.repo))
    ledgers = read_ledgers(args.repo, args.s3_file)
    first = _read(first_file, "前に下ろした S3 の台帳")
    if args.s3_file.expanduser().samefile(first_file):
        raise InputError("前のファイルと同じファイルを指している（下ろし直したファイルを指定する）")
    print(_sizes("S3（書き込みを止める前に下ろしたファイル）", first))
    compared = ledgers.compared()
    if ledgers.s3 != first:
        changed = "S3 の台帳が、書き込みを止める前に下ろしたファイルから変わっている"
        compared = Comparison(Verdict.STOP, (changed, *compared.messages))
    _report(ledgers, compared)
    if compared.verdict is Verdict.SAME:
        print("書き込みを止める前から変わっていません。試行台帳の宣言の PR を merge できます。")
        return EXIT_OK
    print(_NEXT[compared.verdict])
    return EXIT_NOT_SAME


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ops.ledger_return",
        description="試行台帳の正本を S3 から手元に戻す前の確認（AWS を呼ばない）",
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="リポジトリのフォルダ")
    commands = parser.add_subparsers(dest="command", required=True)

    shown = commands.add_parser("commands", help="人間が実行する AWS の命令を出す")
    shown.add_argument(
        "--folder",
        type=Path,
        default=Path.home() / DEFAULT_FOLDER,
        help="下ろす先（既定 %(default)s）",
    )
    shown.set_defaults(run=_commands)

    compared = commands.add_parser("compare", help="3 つの台帳が同じかを確かめる")
    compared.set_defaults(run=_compare)
    patched = commands.add_parser("patch", help="足りない行を足す差分のファイルを書く")
    patched.add_argument("--out", type=Path, required=True, help="差分のファイル（リポジトリの外）")
    patched.set_defaults(run=_patch)
    rechecked = commands.add_parser("recheck", help="書き込みを止めた後に、もう一度確かめる")
    rechecked.add_argument("--first", type=Path, required=True, help="止める前に下ろしたファイル")
    rechecked.set_defaults(run=_recheck)
    for command in (compared, patched, rechecked):
        command.add_argument("--s3-file", type=Path, required=True, help="下ろした S3 の台帳の最新")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        code: int = args.run(args)
    except (InputError, ConfigError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except Exception as exc:  # noqa: BLE001 - 例外の文は台帳の値を含みうるので、型の名前だけを出す
        print(f"エラー: 想定外の例外で止めた（{type(exc).__name__}）", file=sys.stderr)
        return EXIT_INPUT
    return code


if __name__ == "__main__":
    sys.exit(main())
