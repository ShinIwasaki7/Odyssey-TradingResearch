"""確認ページの評価担当を、Messages API で実行する。使えなければ ``claude -p`` で起動する（D69）。

使い方（main の作業場所のルートディレクトリから。評価のフォルダは ``--blind`` で作り、
``in/task.md`` を埋めた後）::

    uv run python -m tools.ops.claude_api.evaluator \\
        --eval-dir ~/odyssey_eval_inputs/<評価のフォルダ> \\
        --pages-dir ~/odyssey_decision_pages/<保存先のフォルダ>

流れ（D69 第3.3節の状態×出来事表）:

1. 枠が足りれば 6 ドルを予約し、API で実行する。終わったら実額に置き換える。
2. 残高か支出上限のエラーなら、途中の答えを捨てて契約側に切り替え、付与の期限まで API を使わない。
   1 回の額が予約を超えたときも契約側に切り替える。そのほかの失敗は、API で 1 回だけやり直す。
3. 契約側（``claude -p``）は、失敗したら 1 回だけやり直す。2 回とも失敗したら ``failed`` を返し、
   司令塔が人間に伺う（D51 第20.10節）。API には戻さない。

評価担当のツールは Read・Glob・Grep と、``out/evaluation.json`` への Write だけ。読まない場所
（D51 第20.13節）は、文字の比較ではなくファイルシステムの識別番号で断る（大文字と小文字を区別しない
ファイルシステムで、``Runs/`` のような書き方を通さないため）。

出力（stdout, JSON）: ``status``（``ok`` / ``failed``）、``side``（``api`` / ``contract``）、
``reason``（使用量の記録に残す 1 語）、``launches``（起動ごとの数。使用量の記録の列に写す）。
終了コード: 0 = 評価が書けた / 1 = 書けなかった / 2 = 引数が違う。

API キーは macOS のキーチェーンから読み、SDK にだけ渡す。出力・例外の文・記録には出さない。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any, Final

import anthropic
import httpx2
from anthropic.types import MessageParam, TextBlockParam, ToolParam, ToolResultBlockParam, Usage

from tools.ops.claude_api.budget import (
    DEFAULT_FOLDER,
    Budget,
    BudgetError,
    Price,
)

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
USE: Final = "evaluator"
#: 評価担当は Fable と決まっているので、応答の拒否のときに別のモデルで答えさせる ``fallbacks`` は
#: 使わない（D69 第2節）。
MODEL: Final = "claude-fable-5-2"
#: 考える深さ。API と契約側（``claude -p``）の両方に、同じ深さを渡す
#: （人間の決定 2026-12-31。D69 第10節の 8 の注記）。
EFFORT: Final = "medium"
API_BASE_URL: Final = "https://api.anthropic.com"
#: 1 回の予約（D69 第3.2節）。
RESERVE_USD: Final = Decimal(6)
#: 1 回の応答の出力の上限。予約を超える額は、多くてもこの分（と、その回の入力の分）になる。
MAX_TOKENS: Final = 32_000
#: 今の起動の ``--max-turns`` と同じ。
MAX_TURNS: Final = 80
API_LAUNCHES: Final = 2
CONTRACT_LAUNCHES: Final = 2
RUN_SECONDS: Final = 1800

KEYCHAIN_ACCOUNT: Final = "odyssey"
KEYCHAIN_SERVICE: Final = "odyssey-claude-evaluator"

AGENT_FILE: Final = Path(".claude/agents/decision-evaluator.md")
CHECKER_FILE: Final = Path(".claude/skills/decision-page/scripts/decision_page.py")
ANSWER_NAME: Final = "evaluation.json"
#: 読まない場所（D51 第20.13節）。作業場所のルートディレクトリからのパス。
#: ``research/*.jsonl`` は別に断る。
DENIED_DIRS: Final = (
    "runs",
    "data",
    "research/loops",
    "docs/data",
    "docs/status",
    ".claude/worktrees",
)
#: 探索で開かないフォルダ（Git の中身・仮想環境・キャッシュ）。
SKIPPED_DIRS: Final = re.compile(r"\.git|\.venv|node_modules|__pycache__|\..*_cache|\.hypothesis")

READ_LINES: Final = 2000
READ_CHARS: Final = 60_000
SEARCH_CHARS: Final = 30_000
LINE_CHARS: Final = 1000
GREP_SECONDS: Final = 30

#: 残高か支出上限のエラーを表す ``error.details.error_code``。
BILLING_CODES: Final = frozenset(
    {
        "enforced_spend_limit_reached",
        "contract_spend_limit_reached",
        "linked_organization_spend_limit_reached",
        "linked_billing_required",
        "linked_organization_billing_unavailable",
        "organization_on_hold",
    }
)
#: 自分で付けた支出上限と残高切れは、コードの無い 400 で返り、文でしか見分けられない（公式文書）。
#: 文が変わって当たらなくなっても、ふつうの失敗として契約側に切り替わるだけで、額は増えない。
BILLING_MESSAGES: Final = (
    "Your credit balance is too low",
    "You have reached your specified API usage limits",
    "You have reached your specified workspace API usage limits",
)


class DeniedError(Exception):
    """読まない場所か、書いてはいけない場所。"""


class SlowSearchError(ValueError):
    """探索が時間の上限までに終わらない。"""


class RunTimeoutError(BaseException):
    """1 回の実行が時間の上限を超えた。SDK が捕まえてやり直さないよう、``Exception`` にしない。"""


class NoKeyError(Exception):
    word = "no_key"


# --- ファイルのツール -------------------------------------------------------------


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except (OSError, ValueError):
        return None
    return stat.st_dev, stat.st_ino


def glob_regex(pattern: str) -> re.Pattern[str]:
    """``**``・``*``・``?``・``{a,b}`` の glob を、``/`` 区切りの相対パスに当てる正規表現にする。"""
    parts = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]", "{": "(?:", "}": ")"}
    out: list[str] = []
    depth = 0
    for token in re.findall(r"\*\*/|\*\*|.", pattern, re.DOTALL):
        depth += (token == "{") - (token == "}")
        if token == "," and depth > 0:
            out.append("|")
        else:
            out.append(parts.get(token) or re.escape(token))
    return re.compile("".join(out))


@contextmanager
def _time_limit(seconds: int, error: BaseException) -> Iterator[None]:
    """中の処理を ``seconds`` 秒で打ち切り、``error`` を投げる（主スレッドだけで使う）。

    入れ子にしてよい。外側の期限が先に来るなら、内側では何もせず、外側の例外に任せる。内側を
    抜けると、外側を元の期限のまま戻す（過ぎていれば、戻した直後に外側の例外が投げられる）。
    """

    def expired(signum: int, frame: FrameType | None) -> None:
        raise error

    outer, _ = signal.getitimer(signal.ITIMER_REAL)
    if 0 < outer <= seconds:
        yield
        return
    started = time.monotonic()
    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if outer:
            left = outer - (time.monotonic() - started)
            signal.setitimer(signal.ITIMER_REAL, max(left, 0.000_001))


def _text(args: Mapping[str, object], name: str, default: str | None = None) -> str:
    value = args.get(name, default)
    if not isinstance(value, str):
        raise ValueError(f"{name} は文で渡す")
    return value


def _count(args: Mapping[str, object], name: str, default: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} は 0 以上の整数で渡す")
    return value


def _clip(lines: list[str], limit: int) -> str:
    """文字数の上限まで並べる。切ったら、切ったことを書く。"""
    size = 0
    for index, line in enumerate(lines):
        size += len(line) + 1
        if size > limit:
            rest = len(lines) - index
            return "\n".join([*lines[:index], f"[長いので残り {rest} 行を省いた。範囲を絞る]"])
    return "\n".join(lines) or "見つからない"


class Workspace:
    """評価担当に見せるファイル。読めるのは作業場所と評価のフォルダの ``in/`` だけ。"""

    def __init__(self, root: Path, eval_dir: Path, pages_dir: Path) -> None:
        self.root = root.resolve()
        self.eval_dir = eval_dir.resolve()
        self._allowed = (self.root, self.eval_dir / "in")
        self._denied = (
            *(self.root / name for name in DENIED_DIRS),
            pages_dir.resolve(),
            self.eval_dir / "codex",
            self.eval_dir / "sent",
        )
        self.opened: list[str] = []

    def _is_ledger(self, path: Path) -> bool:
        return path.suffix.casefold() == ".jsonl" and _identity(path.parent) == _identity(
            self.root / "research"
        )

    def _denied_ids(self) -> set[tuple[int, int]]:
        return {found for path in self._denied if (found := _identity(path)) is not None}

    def resolve(self, text: str) -> Path:
        """リンクをたどった実際のパスを返す。読まない場所なら ``DeniedError``。"""
        path = (self.root / Path(text).expanduser()).resolve()
        ids = {_identity(part) for part in (path, *path.parents)}
        if not ids & {_identity(p) for p in self._allowed} - {None}:
            raise DeniedError("作業場所と評価のフォルダの in/ の外は読めない")
        if ids & self._denied_ids() or self._is_ledger(path):
            raise DeniedError("読まない場所として決められている")
        return path

    def _show(self, path: Path) -> str:
        return str(path.relative_to(self.root) if path.is_relative_to(self.root) else path)

    def _files(self, base: Path) -> Iterator[tuple[str, Path]]:
        """``base`` の下の読めるファイル（``base`` からの相対パスと、実際のパス）。"""
        if base.is_file():
            yield base.name, base
            return
        denied = self._denied_ids()
        for folder, names, files in os.walk(base):
            here = Path(folder)
            names[:] = sorted(
                name
                for name in names
                if not SKIPPED_DIRS.fullmatch(name) and _identity(here / name) not in denied
            )
            for name in sorted(files):
                path = here / name
                if path.is_symlink():
                    try:
                        path = self.resolve(str(path))
                    except (DeniedError, OSError, RuntimeError):
                        continue
                if path.is_file() and not self._is_ledger(path):
                    yield (here / name).relative_to(base).as_posix(), path

    def read(self, args: Mapping[str, object]) -> str:
        path = self.resolve(_text(args, "file_path"))
        start = max(_count(args, "offset", 1), 1)
        limit = _count(args, "limit", READ_LINES)
        data = path.read_bytes()
        if b"\0" in data:
            raise ValueError("文字のファイルではない")
        self.opened.append(self._show(path))
        lines = data.decode("utf-8", errors="replace").splitlines()
        size = 0
        shown: list[str] = []
        for number, line in enumerate(lines[start - 1 : start - 1 + limit], start):
            size += len(line) + 1
            if size > READ_CHARS and shown:
                break
            cut = "" if len(line) <= READ_CHARS else "[この行は長いので途中まで]"
            shown.append(f"{number}\t{line[:READ_CHARS]}{cut}")
        after = start + len(shown)
        if after <= len(lines):
            shown.append(f"[全部で {len(lines)} 行。続きは offset={after} で読む]")
        return "\n".join(shown) or "（空か、範囲の外）"

    def glob(self, args: Mapping[str, object]) -> str:
        base = self.resolve(_text(args, "path", "."))
        wanted = glob_regex(_text(args, "pattern"))
        found = [self._show(base / name) for name, _ in self._files(base) if wanted.fullmatch(name)]
        return _clip(found, SEARCH_CHARS)

    def grep(self, args: Mapping[str, object]) -> str:
        base = self.resolve(_text(args, "path", "."))
        flags = re.IGNORECASE if args.get("ignore_case") is True else 0
        pattern = re.compile(_text(args, "pattern"), flags)
        name_glob = _text(args, "glob", "**")
        wanted = glob_regex(name_glob if "/" in name_glob else f"**/{name_glob}")
        around = _count(args, "context", 0)
        names_only = args.get("files_only") is True
        out: list[str] = []
        slow = SlowSearchError(f"{GREP_SECONDS} 秒で終わらない。パターンか範囲を絞る")
        with _time_limit(GREP_SECONDS, slow):
            for name, path in self._files(base):
                if not wanted.fullmatch(name):
                    continue
                data = path.read_bytes()
                if b"\0" in data:
                    continue
                lines = data.decode("utf-8", errors="replace").splitlines()
                hits = [i for i, line in enumerate(lines) if pattern.search(line)]
                if not hits:
                    continue
                shown = self._show(path if base.is_file() else base / name)
                if names_only:
                    out.append(shown)
                    continue
                near = sorted(
                    {
                        i
                        for hit in hits
                        for i in range(max(hit - around, 0), min(hit + around + 1, len(lines)))
                    }
                )
                for i in near:
                    cut = "…（行の続きを省いた）" if len(lines[i]) > LINE_CHARS else ""
                    out.append(f"{shown}:{i + 1}:{lines[i][:LINE_CHARS]}{cut}")
        return _clip(out, SEARCH_CHARS)

    def check_write(self, text: str) -> None:
        path = (self.root / Path(text).expanduser()).resolve()
        out = _identity(self.eval_dir / "out")
        if path.name != ANSWER_NAME or out is None or _identity(path.parent) != out:
            raise DeniedError(f"書いてよいのは評価のフォルダの out/{ANSWER_NAME} だけ")


def _tool(name: str, description: str, required: str, **properties: object) -> ToolParam:
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required.split(),
            "additionalProperties": False,
        },
    }


_STRING: Final = {"type": "string"}
_INTEGER: Final = {"type": "integer", "minimum": 0}
_BOOLEAN: Final = {"type": "boolean"}
#: 会話の途中で変えない（変えると、キャッシュと思考のブロックが無効になる）。
TOOLS: Final[tuple[ToolParam, ...]] = (
    _tool(
        "Read",
        f"ファイルを行番号つきで読む。1 回に {READ_LINES} 行まで。"
        "続きは offset（始まりの行の番号）で読む。",
        "file_path",
        file_path=_STRING,
        offset=_INTEGER,
        limit=_INTEGER,
    ),
    _tool(
        "Glob",
        "名前の形（例: docs/design/*.md、**/*.py）に合うファイルを並べる。"
        "path は探し始めるフォルダ。",
        "pattern",
        pattern=_STRING,
        path=_STRING,
    ),
    _tool(
        "Grep",
        "正規表現（Python の re）に合う行を探す。path は探すフォルダかファイル、"
        "glob はファイルの名前の形、context は前後に見せる行の数、"
        "files_only が真ならファイルの名前だけを返す。",
        "pattern",
        pattern=_STRING,
        path=_STRING,
        glob=_STRING,
        context=_INTEGER,
        ignore_case=_BOOLEAN,
        files_only=_BOOLEAN,
    ),
    _tool(
        "Write",
        f"評価の答え（評価のフォルダの out/{ANSWER_NAME}）を書く。"
        "形の検査に通ると、作業はそこで終わる。"
        "通らなければ、違う点を返すので、直して全部を書き直す。",
        "file_path content",
        file_path=_STRING,
        content=_STRING,
    ),
)


# --- 答えの検査 -------------------------------------------------------------------


def _load_checker() -> ModuleType:
    """Skill ``decision-page`` のツールを読み込む（``--merge`` と同じ検査を当てるため）。"""
    spec = importlib.util.spec_from_file_location(
        "odyssey_decision_page_checker", REPO_ROOT / CHECKER_FILE
    )
    if spec is None or spec.loader is None:
        raise ImportError(str(CHECKER_FILE))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class AnswerCheck:
    """渡した材料の記録（``sent/`` と ``in/``）に照らして、答えの形を確かめる。"""

    def __init__(self, eval_dir: Path) -> None:
        def items(path: Path) -> list[dict[str, Any]]:
            return list(json.loads(path.read_text(encoding="utf-8"))["items"])

        self._checker = _load_checker()
        self._sent = {item["short"]: item for item in items(eval_dir / "sent/items.json")}
        v4 = (eval_dir / "in/light_items.json").exists()
        light = eval_dir / "in" / ("light_items.json" if v4 else "light_titles.json")
        self._light_keys = {item["key"] for item in items(light)}
        self._version = self._checker.EVAL_V3 if v4 else self._checker.EVAL_V2

    def problems(self, text: str) -> list[str]:
        try:
            raw = json.loads(text)
        except (ValueError, RecursionError) as exc:
            return [f"JSON として読めない: {exc}"]
        try:
            return list(
                self._checker._check_evaluation(raw, self._sent, self._light_keys, self._version)
            )
        except (TypeError, KeyError, AttributeError) as exc:
            return [f"欄の型が違う: {exc}"]


# --- 1 回の起動 -------------------------------------------------------------------


@dataclass
class Launch:
    """起動 1 回分の数。使用量の記録（``evaluator_usage.md``）の列に写す。"""

    side: str
    #: 終わり方。``ok`` / ``billing_error`` / ``over_reservation`` / ``api_error`` /
    #: ``contract_error``。
    result: str = ""
    note: str = ""
    duration_ms: int = 0
    num_turns: int = 0
    input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    output_tokens: int = 0
    total_cost_usd: str = "0"
    permission_denials: list[object] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Job:
    root: Path
    eval_dir: Path
    pages_dir: Path
    home: Path

    @property
    def answer(self) -> Path:
        return self.eval_dir / "out" / ANSWER_NAME

    def tilde(self, path: Path) -> str:
        return f"~/{path.relative_to(self.home).as_posix()}"

    @property
    def prompt(self) -> str:
        return f"確認ページの評価担当として、{self.tilde(self.eval_dir)}/in/task.md の依頼を行う。"


def set_aside(answer: Path) -> None:
    """前の起動が書いた答えを、別の名前で残す（新しい答えと取り違えないため）。"""
    if not answer.exists():
        return
    number = 1
    while (target := answer.with_name(f"evaluation.previous_{number}.json")).exists():
        number += 1
    answer.rename(target)


def read_api_key(service: str = KEYCHAIN_SERVICE) -> str:
    """キーチェーンからキーを読む。失敗の文に、コマンドの出力を入れない。"""
    command = ["/usr/bin/security", "find-generic-password", "-w"]
    command += ["-a", KEYCHAIN_ACCOUNT, "-s", service]
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        raise NoKeyError("キーチェーンを読めない") from None
    key = done.stdout.strip()
    if done.returncode != 0 or not key:
        raise NoKeyError("キーチェーンに API キーが無い")
    return key


def make_client(key: str, http_client: httpx2.Client | None = None) -> anthropic.Anthropic:
    """接続先とキーを明示する。環境変数の接続先に、キーを送らないため。"""
    return anthropic.Anthropic(api_key=key, base_url=API_BASE_URL, http_client=http_client)


def system_prompt(root: Path) -> str:
    """評価担当の定義の本文（今の起動と同じ文）に、パスの書き方だけを足す。"""
    text = (root / AGENT_FILE).read_text(encoding="utf-8")
    _, _, body = text.removeprefix("---\n").partition("\n---\n")
    if not body.strip():
        raise ValueError(f"{AGENT_FILE} の形が違う")
    return (
        f"{body.strip()}\n\n## 作業場所\n\n作業場所のルートディレクトリは `{root}`。"
        "相対パスは、ここからのパスとして読む。`~/` で始まるパスも使える。\n"
    )


def is_billing(kind: str | None, code: str | None, message: str | None) -> bool:
    """残高か支出上限のエラーか。Batch API の結果の中のエラーにも使う。"""
    if kind == "billing_error" or code in BILLING_CODES:
        return True
    return kind == "invalid_request_error" and (message or "").startswith(BILLING_MESSAGES)


def is_billing_error(error: anthropic.APIStatusError) -> bool:
    return error.status_code == 402 or is_billing(error.type, error.error_code, error.api_message)


class ApiRun:
    """API での実行 1 回。会話の履歴は書き足すだけで、受け取った応答を変えずに返す。"""

    def __init__(
        self, client: anthropic.Anthropic, job: Job, price: Price, check: AnswerCheck
    ) -> None:
        self._client = client.with_options(middleware=[self._watch])
        self._job = job
        self._price = price
        self._check = check
        self._system = system_prompt(job.root)
        self._files = Workspace(job.root, job.eval_dir, job.pages_dir)
        self.launch = Launch(side="api")
        self.spent = Decimal(0)
        #: 課金されたか分からない送信の回数と、結果がまだ分からない送信があるか。
        self.unsure_sends = 0
        self._pending = False
        self.answer: str | None = None

    def _watch(
        self, request: anthropic.APIRequest, call_next: anthropic.CallNext
    ) -> anthropic.APIResponse[Any]:
        """送信 1 回ごとに呼ばれる（SDK が中でやり直した分も含む）。

        送った時に「分からない」とし、課金されないと分かったときと、使用量を最後まで
        受け取ったとき（``_add``）だけ外す。外れないまま次を送るか終わるかしたら、1 回と数える。
        """
        self._close_send()
        self._pending = True
        try:
            response = call_next(request)
        except Exception as exc:
            if isinstance(exc.__cause__ or exc, httpx2.ConnectError | httpx2.ConnectTimeout):
                self._pending = False  # つながる前の失敗
            raise
        if 400 <= response.status_code < 500 or response.status_code == 529:
            self._pending = False  # 受け付けられていない
        return response

    def _close_send(self) -> None:
        self.unsure_sends += self._pending
        self._pending = False

    @property
    def charged(self) -> Decimal:
        """記録に書く額。分からない送信 1 回につき、予約の全額を足す。"""
        return self.spent + RESERVE_USD * self.unsure_sends

    def _add(self, usage: Usage, *, complete: bool) -> None:
        read = usage.cache_read_input_tokens or 0
        write = usage.cache_creation_input_tokens or 0
        self.launch.num_turns += 1
        self.launch.input_tokens += usage.input_tokens
        self.launch.output_tokens += usage.output_tokens
        self.launch.cache_read_input_tokens += read
        self.launch.cache_creation_input_tokens += write
        self.spent += self._price.cost(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_write=write,
            cache_read=read,
        )
        if usage.cache_creation is not None and usage.cache_creation.ephemeral_1h_input_tokens:
            complete = False  # 頼んでいない 1 時間のキャッシュ。料金が設定に無い。
        if complete:
            self._pending = False

    def _call_tool(self, name: str, args: Mapping[str, object]) -> str:
        if name == "Read":
            return self._files.read(args)
        if name == "Glob":
            return self._files.glob(args)
        if name == "Grep":
            return self._files.grep(args)
        if name != "Write":
            raise ValueError(f"{name} というツールは無い")
        self._files.check_write(_text(args, "file_path"))
        content = _text(args, "content")
        problems = self._check.problems(content)
        if problems:
            raise ValueError("答えの形が違う:\n" + "\n".join(f"- {p}" for p in problems))
        self.answer = content
        return "書いた"

    def _use(self, block: anthropic.types.ToolUseBlock) -> ToolResultBlockParam:
        failed = True
        try:
            text, failed = self._call_tool(block.name, block.input), False
        except DeniedError as exc:
            text = f"拒否した: {exc}"
            shown = {k: v for k, v in block.input.items() if k != "content"}
            self.launch.permission_denials.append({"tool_name": block.name, "tool_input": shown})
        except (OSError, ValueError, RuntimeError, re.error) as exc:
            text = f"失敗した: {exc}"
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": text,
            "is_error": failed,
        }

    def _turns(self) -> tuple[str, str]:
        """終わり方と短い説明を返す。"""
        system: list[TextBlockParam] = [
            {
                "type": "text",
                "text": self._system,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        messages: list[MessageParam] = [{"role": "user", "content": self._job.prompt}]
        for _ in range(MAX_TURNS):
            with self._client.messages.stream(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=system,
                tools=TOOLS,
                messages=messages,
                cache_control={"type": "ephemeral"},
                output_config={"effort": EFFORT},
            ) as stream:
                response = stream.get_final_message()
            # 使用量は、終わり方と一緒に届く。無ければ、途中で切れた応答。
            self._add(response.usage, complete=response.stop_reason is not None)
            over = self.spent > RESERVE_USD
            if response.stop_reason != "tool_use":
                result = "over_reservation" if over else "api_error"
                return result, f"stop_reason={response.stop_reason}"
            results: list[ToolResultBlockParam] = []
            for block in response.content:
                if block.type == "tool_use":
                    results.append(self._use(block))
                if self.answer is not None:
                    # 残りのツールは実行しない。超えていても、もう課金された正しい評価は捨てない。
                    return "ok", ""
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": results})
            if over:
                return "over_reservation", ""
        return "api_error", "max_turns"

    def run(self) -> None:
        started = time.monotonic()
        launch = self.launch
        try:
            with _time_limit(RUN_SECONDS, RunTimeoutError()):
                launch.result, launch.note = self._turns()
        except RunTimeoutError:
            launch.result, launch.note = "api_error", "timeout"
        except anthropic.APIStatusError as exc:
            # 文には口座の状態が入りうるので、種類と番号だけを残す。
            launch.note = f"{exc.status_code} {exc.type} {exc.error_code or ''}".strip()
            launch.result = "billing_error" if is_billing_error(exc) else "api_error"
        except Exception as exc:  # noqa: BLE001 - どの失敗でも、額を記録して契約側に切り替える
            launch.result, launch.note = "api_error", type(exc).__name__
        finally:
            self._close_send()
            launch.duration_ms = int((time.monotonic() - started) * 1000)
            launch.total_cost_usd = str(self.spent)
            launch.opened = sorted(set(self._files.opened))


def contract_command(job: Job) -> list[str]:
    """Skill ``decision-page`` の ``reference/evaluation.md`` 第1.2節の起動の形。"""
    evaluation = job.tilde(job.eval_dir)
    denied = [f"./{name}/**" for name in DENIED_DIRS]
    denied.insert(2, "./research/*.jsonl")  # Skill の命令と同じ並びにする
    denied.append(f"{job.tilde(job.pages_dir)}/**")
    denied += [f"{evaluation}/codex/**", f"{evaluation}/sent/**"]
    return [
        *("claude", "-p", job.prompt, "--agent", "decision-evaluator", "--effort", EFFORT),
        *("--permission-mode", "dontAsk", "--output-format", "json", "--no-session-persistence"),
        *("--setting-sources", "project", "--strict-mcp-config", "--add-dir", str(job.eval_dir)),
        *("--tools", "Read,Glob,Grep,Write"),
        "--allowedTools",
        f"Read(./**),Read({evaluation}/in/**),Edit({evaluation}/out/**)",
        "--disallowedTools",
        ",".join(f"Read({path})" for path in denied),
        *("--max-turns", str(MAX_TURNS)),
    ]


def contract_env(environ: Mapping[str, str]) -> dict[str, str]:
    # CLAUDE_CODE_EFFORT_LEVEL は ``--effort`` より優先されるので、渡さない。
    removed = {"ANTHROPIC_API_KEY", "CLAUDE_CODE_EFFORT_LEVEL"}
    env = {name: value for name, value in environ.items() if name not in removed}
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    return env


def run_contract(job: Job, check: AnswerCheck) -> Launch:
    launch = Launch(side="contract", result="contract_error")
    set_aside(job.answer)
    started = time.monotonic()
    try:
        done = subprocess.run(
            contract_command(job),
            cwd=job.root,
            env=contract_env(os.environ),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=RUN_SECONDS,
        )
        raw = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        launch.note = type(exc).__name__
        launch.duration_ms = int((time.monotonic() - started) * 1000)
        return launch
    if not isinstance(raw, dict):
        launch.note = "結果の JSON の形が違う"
        return launch
    usage = raw.get("usage") or {}
    launch.duration_ms = raw.get("duration_ms") or 0
    launch.num_turns = raw.get("num_turns") or 0
    launch.input_tokens = usage.get("input_tokens") or 0
    launch.output_tokens = usage.get("output_tokens") or 0
    launch.cache_read_input_tokens = usage.get("cache_read_input_tokens") or 0
    launch.cache_creation_input_tokens = usage.get("cache_creation_input_tokens") or 0
    launch.total_cost_usd = str(raw.get("total_cost_usd") or 0)
    launch.permission_denials = raw.get("permission_denials") or []
    if done.returncode != 0 or raw.get("is_error"):
        launch.note = f"exit={done.returncode} subtype={raw.get('subtype')}"
        return launch
    try:
        text = job.answer.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        launch.note = "答えが書かれていない"
        return launch
    problems = check.problems(text)
    if problems:
        launch.note = "答えの形が違う: " + " / ".join(problems[:5])
        return launch
    launch.result = "ok"
    launch.opened = json.loads(text)["opened"]
    return launch


# --- 切り替え ---------------------------------------------------------------------


def _write_answer(job: Job, content: str) -> None:
    set_aside(job.answer)
    part = job.answer.with_name("evaluation.part")
    part.write_text(content, encoding="utf-8")
    part.replace(job.answer)


def _launch_api(
    job: Job, budget: Budget, check: AnswerCheck, client: anthropic.Anthropic, notes: list[str]
) -> ApiRun:
    """予約して 1 回実行し、実額に置き換える。書けなければ、記録は閉じる。"""
    run = ApiRun(client, job, budget.price(MODEL), check)
    ticket = budget.reserve(USE, RESERVE_USD, timedelta(seconds=RUN_SECONDS))
    try:
        run.run()
    finally:
        billing = run.launch.result == "billing_error"
        detail = {"result": run.launch.result, "turns": run.launch.num_turns}
        try:
            budget.settle(ticket, run.charged, detail, stop=billing)
        except (BudgetError, OSError) as exc:
            notes.append(
                f"使用額の記録に書けなかった。人間が記録を直すまで、API を使わない: {exc}"
                f"（予約 {ticket}、実額 {run.charged} ドル、停止 {billing}）"
            )
    return run


def evaluate(
    job: Job,
    budget: Budget,
    *,
    read_key: Callable[[], str] = read_api_key,
    client_for: Callable[[str], anthropic.Anthropic] = make_client,
    contract: Callable[[Job, AnswerCheck], Launch] = run_contract,
) -> dict[str, object]:
    check = AnswerCheck(job.eval_dir)
    launches: list[Launch] = []
    notes: list[str] = []

    def outcome(status: str, side: str, reason: str) -> dict[str, object]:
        return {
            "status": status,
            "side": side,
            "reason": reason,
            "evaluation": str(job.answer) if status == "ok" else None,
            "launches": [vars(launch) for launch in launches],
            "notes": notes,
        }

    reason = ""
    for _ in range(API_LAUNCHES):
        try:
            run = _launch_api(job, budget, check, client_for(read_key()), notes)
        except (BudgetError, NoKeyError) as exc:
            reason = reason or exc.word
            notes.append(str(exc))
            break
        launches.append(run.launch)
        if run.launch.result == "ok" and run.answer is not None:
            _write_answer(job, run.answer)
            return outcome("ok", "api", "within_budget")
        reason = run.launch.result
        if reason != "api_error":
            break
    for _ in range(CONTRACT_LAUNCHES):
        launch = contract(job, check)
        launches.append(launch)
        if launch.result == "ok":
            return outcome("ok", "contract", reason)
    notes.append("契約側でも 2 回失敗した。人間に「待つ」か「書いた人の推奨のまま出す」かを伺う")
    return outcome("failed", "contract", reason)


def make_job(root: Path, eval_dir: Path, pages_dir: Path, home: Path) -> Job:
    """引数を確かめる。違えば ``ValueError``。"""
    root, home = root.expanduser().resolve(), home.resolve()
    eval_dir, pages_dir = eval_dir.expanduser().resolve(), pages_dir.expanduser().resolve()
    if (root / ".git").is_file():
        raise ValueError("PR の worktree ではなく、main の作業場所を --root に渡す")
    for path in (eval_dir, pages_dir):
        # 契約側の権限の指定は、`~/` で始まる形だけが効くことを確かめてある（D51 第20.13節）。
        if not path.is_dir() or not path.is_relative_to(home) or path == home:
            raise ValueError(f"ホームのフォルダの下の、あるフォルダを渡す: {path}")
    for name in ("in/task.md", "in/items.json", "sent/items.json"):
        if not (eval_dir / name).is_file():
            raise ValueError(f"評価のフォルダに {name} が無い")
    if not (root / AGENT_FILE).is_file() or not (eval_dir / "out").is_dir():
        raise ValueError(f"{AGENT_FILE} か、評価のフォルダの out/ が無い")
    return Job(root=root, eval_dir=eval_dir, pages_dir=pages_dir, home=home)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evaluator", description=__doc__.splitlines()[0])
    parser.add_argument("--eval-dir", type=Path, required=True, help="評価のフォルダ")
    parser.add_argument("--pages-dir", type=Path, required=True, help="確認ページの保存先")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="main の作業場所")
    parser.add_argument("--budget-dir", type=Path, default=DEFAULT_FOLDER)
    args = parser.parse_args(argv)
    try:
        job = make_job(args.root, args.eval_dir, args.pages_dir, Path.home())
    except ValueError as exc:
        parser.error(str(exc))
    result = evaluate(job, Budget(args.budget_dir))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
