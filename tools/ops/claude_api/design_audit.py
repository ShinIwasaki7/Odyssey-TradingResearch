"""設計文書とコードの食い違いを、Batch API（半額）で点検する（D69 第4節）。

点検は 1 回ごとに人間の go が要る。手順は Skill ``design-audit``。3 つの命令に分けてある::

    # 1. 送る中身を作り、入力トークンを無料の count_tokens で数えて、見積もりを出す
    uv run python -m tools.ops.claude_api.design_audit estimate --docs D65 D67 D68
    # 2. 人間が認めた額を渡して送る。見積もりがその額を超えたら送らない
    uv run python -m tools.ops.claude_api.design_audit send --run <フォルダ> --approved-usd <額>
    # 3. 結果を受け取る。終わっていなければ終了コード 3（最大 24 時間かかる。何回呼んでもよい）
    uv run python -m tools.ops.claude_api.design_audit collect --run <フォルダ>

1 回の点検のフォルダは ``~/odyssey_design_audit/<日付>/<点検の id>/``（リポジトリの外）:

- ``requests.jsonl``: 送る依頼の全文。``plan.json``: 依頼ごとの文書・コード・トークン数。
- ``state.json``: ``sending`` → ``sent`` → ``collected``。断られたら ``rejected``
  （もう一度送れる）。
- ``results.jsonl``: 受け取った結果そのまま。``findings.json``・``report.md``: 指摘と、
  点検できなかった依頼。

途中で落ちたときの守り:

- 予約してから送る。予約は、結果を全部受け取るまで全額を使用済みに数える。
- 断られたら、0 ドルへの置き換え（残高か支出上限のエラーなら停止も）を記録してから ``rejected`` と
  書く。間で落ちても、``sending`` で置き換え済みなら断られた物だと分かる。
- 送る直前に ``sending`` と書く。受け付けられたか分からないまま終わったら、``send`` は 2 回目を
  断り、``collect`` が API の一覧から同じ点検の id の送信を探す。SDK の自動のやり直しも使わない
  （Batch API には、同じ送信を 1 つにまとめる仕組みが書かれていないため）。
- 実額への置き換えは、まだ置き換えていないと確かめてから行う。1 つのフォルダの命令は、ロックを
  取って 1 つずつ動く。

終了コード: 0 = できた / 1 = できなかった / 2 = 引数が違う / 3 = まだ終わっていない。
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import ROUND_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, cast

import anthropic
import httpx2
from anthropic.types.messages.batch_create_params import Request

from tools.ops.claude_api.budget import DEFAULT_FOLDER, Budget, BudgetError, Price
from tools.ops.claude_api.evaluator import (
    REPO_ROOT,
    NoKeyError,
    is_billing,
    is_billing_error,
    make_client,
    read_api_key,
)

USE: Final = "design_audit"
KEYCHAIN_SERVICE: Final = "odyssey-claude-audit"
DEFAULT_OUT: Final = Path("~/odyssey_design_audit")
MODEL: Final = "claude-opus-5-6"
#: このモデルの既定の値。既定が変わっても同じ深さで点検するように、明示する。
EFFORT: Final = "medium"
#: 考える分も含む、1 件の出力の上限。見積もりは、全部の依頼がここまで使うとして計算する。
MAX_TOKENS: Final = 32_000
CONTEXT_TOKENS: Final = 1_000_000
#: Batch API の料金は、すべてのトークンで通常の半額（公式文書）。設定ファイルには通常の料金を書く。
BATCH_RATE: Final = Decimal("0.5")
#: ``count_tokens`` は見積もりで、実際と少し違うことがある（公式文書）ので、入力に足す余裕。
INPUT_MARGIN: Final = Decimal("1.05")
#: Batch は送ってから 24 時間で打ち切られる。その間に失効する付与を、使える額に数えない。
BATCH_LASTS: Final = timedelta(hours=25)
#: 送信の時刻と、API の側の作成の時刻のずれとして見込む幅。
CLOCK_SLACK: Final = timedelta(hours=1)

DOCS_DIR: Final = "docs/design"
CODE_DIRS: Final = ("src", "tools")
#: 送らない場所（D69 第4節）。
DENIED_DIRS: Final = ("runs", "data", "docs/data", "docs/status", "research")

#: 文書がこれより長ければ、節で分ける。
DOC_CHARS: Final = 100_000
#: 1 件の依頼に入れるコードの上限の既定。超えた分は送らず、送らなかった名前を残す。
CODE_CHARS: Final = 800_000
#: フォルダを指す名前は、直下のコードの合計がこれまでなら全部送る。
FOLDER_CHARS: Final = 200_000
#: ファイルの名前だけでは 1 つに決まらないとき、これまでなら全部送る。
MAX_SAME_NAMES: Final = 3
#: 送らなかった物の名前を並べる数の上限（依頼の文と報告）と、見積もりの出力での上限。
LISTED_NAMES: Final = 100
SHOWN_NAMES: Final = 20
#: 文書がファイルを指しているとみなす拡張子。
FILE_TYPES: Final = "py|yaml|yml|json|jsonl|md|txt|csv|tsv|sh|toml|lock|html|css|js|parquet|bi5"

SYSTEM: Final = """\
あなたは、ソフトウェアの設計文書とコードの食い違いを点検する担当です。渡された設計文書と、その文書が\
名前で指すコードを読み比べ、食い違いだけを報告します。

## 見つける物

1. 設計文書の決まりと、コードの振る舞いが違う所。
2. 設計文書の中で、今も有効な決まりどうしがぶつかる所。

## 数えない物

- **日付つきの注記で改められた古い文は数えない**。この文書群は、古い文を消さずに、日付つきの\
注記や追補を足して改める。同じ項目に複数の文があれば、新しい日付の注記を有効とし、それとコードを比べる。
- 採らなかった案、過去の経過や計測の記録、「後で決める」「扱わない」と書いてある物。
- まだ実装しないと書いてある物。
- 行の番号や行数のずれ、言い回し、書式、コードの良し悪し。
- 渡していないコードについての推測。文書が名前で指しているのに渡していない物は \
<not_included> に並ぶ。並んでいなくても、<code> に無い物は渡していない。\
そこにあるはずの振る舞いを、「無い」と報告しない。

## 報告のしかた

- 文書の文とコードの該当箇所の両方を、実際に読んで確かめた物だけを報告する。\
無ければ findings を空にする。
- section: 文書の節の番号と見出し。文書の中の決まりどうしなら、両方の節を書く。
- code: コードの場所。`<パス>::<関数かクラスの名前>` の形で、パスは <code> の path をそのまま写す。\
文書の中の決まりどうしなら null。
- difference: 文書が何と決めていて、コードがどう動くか。
- problem: それによって、どの場面で何が起きるか。
- confidence: 確信の度合い。high（両方の文を示せて、別の読み方が無い）、\
medium（別の読み方があり得る）、low（渡していない部分の中身しだいで変わる）。
- 日本語で書く。
"""

ANSWER_FIELDS: Final = ("section", "code", "difference", "problem", "confidence")
CONFIDENCE: Final = ("high", "medium", "low")
SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "section": {"type": "string"},
                    "code": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "difference": {"type": "string"},
                    "problem": {"type": "string"},
                    "confidence": {"type": "string", "enum": list(CONFIDENCE)},
                },
                "required": list(ANSWER_FIELDS),
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}


class AuditError(Exception):
    """点検を進められない。文は人間に見せる。"""


class NotYetError(AuditError):
    """Batch がまだ終わっていない。"""


# --- 送る中身を作る ----------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise AuditError(f"git {args[0]} が失敗した: {root}")
    return done.stdout


def _tracked(root: Path, *paths: str) -> list[str]:
    return [name for name in _git(root, "ls-files", "-z", "--", *paths).split("\0") if name]


def read_source(root: Path, name: str, tops: Iterable[str]) -> str:
    """``tops`` の下のファイルを読む。リンクをたどった先が、その外か送らない場所なら断る。

    パスの文字ではなく実際のフォルダで比べる（macOS は大文字と小文字を区別しないため）。
    """
    try:
        path = (root / name).resolve(strict=True)
        places = (path, *path.parents)

        def within(folders: Iterable[str]) -> bool:
            real = [root / folder for folder in folders if (root / folder).exists()]
            return any(place.samefile(folder) for place in places for folder in real)

        if within(DENIED_DIRS) or not within(tops):
            raise AuditError(f"送らない場所のファイル: {name}")
        return path.read_text(encoding="utf-8")
    except (OSError, RuntimeError, UnicodeDecodeError) as exc:
        raise AuditError(f"読めない: {name}（{type(exc).__name__}）") from None


def pick_docs(tracked: Iterable[str], wanted: list[str] | None) -> list[str]:
    """``D65`` のような番号か、ファイルの名前で文書を選ぶ。``None`` なら全部。"""
    docs = [name for name in tracked if re.fullmatch(rf"{DOCS_DIR}/[^/]+\.md", name)]
    if wanted is None:
        return docs
    picked: list[str] = []
    for word in wanted:
        hits = [
            name
            for name in docs
            if Path(name).name == word or Path(name).name.startswith(f"{word}_")
        ]
        if not hits:
            raise AuditError(f"{DOCS_DIR}/ に無い文書: {word}")
        picked += [name for name in hits if name not in picked]
    return picked


def require_outside_git(folder: Path) -> None:
    """``folder``（リンクをたどった先）が Git の作業場所の中なら断る。``.git`` の中も同じ。

    パスの文字を比べず、上の階層に ``.git`` があるかを見る。大文字と小文字の違い・別の worktree・
    別のリポジトリも、これで分かる。確かめられないときも断る。
    """
    for place in (folder, *folder.parents):
        try:
            (place / ".git").lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise AuditError(
                f"保存先がリポジトリの外か、確かめられない: {place}（{type(exc).__name__}）"
            ) from None
        raise AuditError(f"結果のフォルダは、リポジトリの外にする（中にある: {place}）")


def split_doc(text: str, limit: int = DOC_CHARS) -> list[str]:
    """見出し（``##``〜``####``）の前で分け、``limit`` 文字までまとめる。節の途中では切らない。"""
    if len(text) <= limit:
        return [text]
    blocks = [""]
    fenced = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and re.match(r"#{2,4} ", line):
            blocks.append("")
        blocks[-1] += line
    parts = [""]
    for block in blocks:
        if parts[-1] and len(parts[-1]) + len(block) > limit:
            parts.append("")
        parts[-1] += block
    return parts


WORD: Final = r"[A-Za-z0-9_]"
DOTTED: Final = re.compile(r"\b[a-z_]\w*(?:\.[A-Za-z_]\w*)+", re.ASCII)


def shorten(names: Iterable[str], limit: int) -> list[str]:
    """``limit`` 件まで並べる。切ったら、切った数を書く。"""
    listed = list(names)
    rest = len(listed) - limit
    return listed if rest <= 0 else [*listed[:limit], f"（長いので、ほか {rest} 件の名前を省いた）"]


class CodeIndex:
    """文書に書かれた名前から、``src/``・``tools/`` の Python のファイルを引く。"""

    def __init__(self, sizes: Mapping[str, int]) -> None:
        self.sizes = sizes
        self._by_suffix: dict[str, list[str]] = {}
        for name in sizes:
            parts = name.split("/")
            for start in range(len(parts)):
                self._by_suffix.setdefault("/".join(parts[start:]), []).append(name)
        self._folders: dict[str, set[str]] = {}
        for name in sizes:
            above = name.split("/")[:-1]
            for end in range(1, len(above) + 1):
                for start in range(end):
                    self._folders.setdefault("/".join(above[start:end]), set()).add(name)

    def _dotted(self, name: str) -> list[str]:
        """``backtest.engine.loop`` か、その中の名前（``….loop.run``）が指すファイル。"""
        parts = name.split(".")
        for end in (len(parts), len(parts) - 1):
            found = self._by_suffix.get("/".join(parts[:end]) + ".py", [])
            if end >= 2 and found:
                return found
        return []

    def _folder(self, name: str) -> list[str]:
        inside = [f for f in self.sizes if f.rpartition("/")[0] == name]
        return inside if sum(self.sizes[f] for f in inside) <= FOLDER_CHARS else []

    def named(self, part: str, whole: str) -> tuple[list[str], list[str]]:
        """``part`` が指すファイル（多く出る順）と、1 つに決められなかった名前。

        同じ名前のファイルがいくつもあるときは、文書（``whole``）のどこかで長いパスで書かれた物に
        決める。それも無ければ、少なければ全部、多ければ「決められなかった」とする。
        """
        pattern = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_/-]*\.py\b", re.ASCII)
        spelled = {
            hits[0]
            for name in set(re.findall(pattern, whole))
            if "/" in name and len(hits := self._by_suffix.get(name, [])) == 1
        }
        counts: Counter[str] = Counter()
        unclear: set[str] = set()
        for name, times in Counter(re.findall(pattern, part)).items():
            hits = self._by_suffix.get(name, [])
            if len(hits) > 1:
                hits = [hit for hit in hits if hit in spelled] or hits
            if len(hits) > MAX_SAME_NAMES:
                unclear.add(name)
                continue
            counts.update(dict.fromkeys(hits, times))
        for name in DOTTED.findall(part):
            hits = self._dotted(name)
            if len(hits) <= MAX_SAME_NAMES:
                counts.update(hits)
            else:
                unclear.add(name)
        for name in re.findall(r"\b(?:src|tools)/[\w/-]+(?![\w./-])", part, re.ASCII):
            counts.update(self._folder(name.rstrip("/")))
        return sorted(counts, key=lambda f: (-counts[f], self.sizes[f], f)), sorted(unclear)

    def not_sent(self, part: str, sent: Iterable[str], docs: Iterable[str]) -> list[str]:
        """``part`` が名前で指すのに、``sent`` に入っていないフォルダとファイルの名前。

        フォルダは、下のコードが 1 つでも入っていなければ並べる。ファイルは、Python でない物・
        テスト・見つからない ``.py``。文書に書かれた文字を並べるだけで、ファイルは開かない。
        ほかの設計文書（``docs``）は、どれも渡していないと依頼の文に書くので、並べない。
        """
        have = set(sent)
        text = re.sub(r"https?://\S+", "", part)
        paths = re.findall(r"(?<![A-Za-z0-9_./-])[A-Za-z0-9_][A-Za-z0-9_-]*/[A-Za-z0-9_/-]*", text)
        named = {path: path.rstrip("/") for path in paths}
        named |= {name: name.replace(".", "/") for name in DOTTED.findall(text)}
        folders = {n for n, folder in named.items() if self._folders.get(folder, set()) - have}
        others = Counter(
            name
            for name in re.findall(
                rf"\.?{WORD}[A-Za-z0-9_./-]*\.(?:{FILE_TYPES})\b", text, re.ASCII
            )
            if not self._by_suffix.get(name) and name.rpartition("/")[2] not in docs
        )
        return sorted(folders) + sorted(others, key=lambda name: (-others[name], name))


@dataclass(frozen=True)
class Item:
    """依頼 1 件（文書 1 本か、その一部分）。"""

    custom_id: str
    doc: str
    part: int
    parts: int
    code: tuple[str, ...]
    #: 文書が名前で指しているのに送らなかった物。上限を超えたコード、1 つに決まらない名前、
    #: フォルダ、ほかのファイル（``CodeIndex.not_sent``）の順。
    left_out: tuple[str, ...]
    input_tokens: int = 0


def _prompt(item: Item, text: str, outline: list[str], sources: Mapping[str, str]) -> str:
    blocks = [
        f'<design_document path="{item.doc}" part="{item.part}" parts="{item.parts}">\n'
        f"{text}\n</design_document>"
    ]
    if item.parts > 1:
        blocks.append(
            "<outline>\n" + "\n".join(outline) + "\n</outline>\n"
            "長い文書なので、節で分けて渡している。<outline> は文書の全部の見出し。渡していない節の"
            "注記がこの部分の決まりを改めている可能性があれば、confidence を low にする。"
        )
    blocks += [f'<code path="{name}">\n{sources[name]}\n</code>' for name in item.code]
    missing = "\n".join(["ほかの設計文書の全部", *shorten(item.left_out, LISTED_NAMES)])
    blocks.append(f"<not_included>\n{missing}\n</not_included>")
    blocks.append(
        "上の設計文書の部分と、コードの食い違いを点検する。"
        "日付つきの注記で改められた古い文は数えない。"
    )
    return "\n\n".join(blocks)


def build(
    root: Path, run_id: str, wanted: list[str] | None, code_chars: int = CODE_CHARS
) -> list[tuple[Item, str]]:
    """依頼 1 件ごとの内容の一覧と、送る文。"""
    tracked = _tracked(root, DOCS_DIR)
    docs = pick_docs(tracked, wanted)
    if not docs:
        raise AuditError(f"{DOCS_DIR}/ に文書が無い: {root}")
    doc_names = {Path(name).name for name in tracked}
    sources = {
        name: read_source(root, name, CODE_DIRS)
        for name in _tracked(root, *CODE_DIRS)
        if name.endswith(".py")
    }
    index = CodeIndex({name: len(text) for name, text in sources.items()})
    built: list[tuple[Item, str]] = []
    for doc in docs:
        whole = read_source(root, doc, (DOCS_DIR,))
        outline = re.findall(r"^#{2,4} .*$", whole, re.MULTILINE)
        parts = split_doc(whole)
        for number, text in enumerate(parts, 1):
            named, unclear = index.named(text, whole)
            code: list[str] = []
            over: list[str] = []
            size = 0
            for name in named:
                fits = size + index.sizes[name] <= code_chars
                (code if fits else over).append(name)
                size += index.sizes[name] if fits else 0
            item = Item(
                custom_id=f"{run_id}-{len(built) + 1:03d}",
                doc=doc,
                part=number,
                parts=len(parts),
                code=tuple(code),
                left_out=(*over, *unclear, *index.not_sent(text, code, doc_names)),
            )
            built.append((item, _prompt(item, text, outline, sources)))
    return built


def request_params(prompt: str) -> dict[str, Any]:
    """依頼 1 件の本文。Batch API では ``fallbacks`` を使えないので、拒否は結果に残すだけにする。"""
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": prompt}],
        "output_config": {
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": SCHEMA},
        },
    }


# --- 額 ---------------------------------------------------------------------------


def item_estimate(item: Item, price: Price) -> Decimal:
    tokens = int((item.input_tokens * INPUT_MARGIN).to_integral_value(ROUND_UP))
    full = price.cost(input_tokens=tokens, output_tokens=MAX_TOKENS, cache_write=0, cache_read=0)
    return full * BATCH_RATE


def total_estimate(items: Iterable[Item], price: Price) -> Decimal:
    total = sum((item_estimate(item, price) for item in items), Decimal(0))
    return total.quantize(Decimal("0.01"), ROUND_UP)


# --- 点検のフォルダ -----------------------------------------------------------------


def _write(path: Path, text: str) -> None:
    """途中で落ちても、半分だけ書いたファイルを残さない。"""
    part = path.with_name(f"{path.name}.part")
    with part.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    part.replace(path)


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


@dataclass(frozen=True)
class Plan:
    run_id: str
    commit: str
    requests_sha256: str
    items: tuple[Item, ...]


class Run:
    """1 回の点検のフォルダ。"""

    def __init__(self, folder: Path) -> None:
        self.folder = folder.expanduser().resolve()

    @contextmanager
    def locked(self) -> Iterator[None]:
        require_outside_git(self.folder)
        try:
            handle = (self.folder / "lock").open("a")
        except OSError:
            raise AuditError(f"点検のフォルダが無い: {self.folder}") from None
        with handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _read(self, name: str) -> str:
        try:
            return (self.folder / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise AuditError(f"{name} を読めない: {self.folder}") from None

    def plan(self) -> Plan:
        try:
            raw = json.loads(self._read("plan.json"))
            items = tuple(
                Item(**{**one, "code": tuple(one["code"]), "left_out": tuple(one["left_out"])})
                for one in raw["items"]
            )
            return Plan(raw["run_id"], raw["commit"], raw["requests_sha256"], items)
        except (ValueError, KeyError, TypeError):
            raise AuditError(f"plan.json の形が違う: {self.folder}") from None

    def requests(self, plan: Plan) -> list[dict[str, Any]]:
        """見積もったときの依頼。中身が変わっていたら送らない。"""
        text = self._read("requests.jsonl")
        if hashlib.sha256(text.encode()).hexdigest() != plan.requests_sha256:
            raise AuditError("requests.jsonl が、見積もりの後に変わっている。見積もりからやり直す")
        return [json.loads(line) for line in text.split("\n") if line]

    def state(self) -> dict[str, str]:
        """送っていなければ空。"""
        if not (self.folder / "state.json").exists():
            return {}
        try:
            raw = json.loads(self._read("state.json"))
            if raw["state"] not in ("sending", "sent", "rejected", "collected"):
                raise ValueError
            return dict(raw)
        except (ValueError, KeyError, TypeError):
            raise AuditError(f"state.json の形が違う: {self.folder}") from None

    def save_state(self, **state: str) -> None:
        _write(self.folder / "state.json", _dump(state))

    def results(self) -> list[dict[str, Any]] | None:
        if not (self.folder / "results.jsonl").exists():
            return None
        return [json.loads(line) for line in self._read("results.jsonl").split("\n") if line]


# --- 1. 見積もり --------------------------------------------------------------------


def estimate(
    root: Path,
    out: Path,
    wanted: list[str] | None,
    budget: Budget,
    client_for: Callable[[], anthropic.Anthropic],
    now: datetime,
    code_chars: int = CODE_CHARS,
) -> dict[str, object]:
    root, day = root.expanduser().resolve(), out.expanduser() / now.strftime("%Y-%m-%d")
    day = day.resolve()
    require_outside_git(day)
    if _git(root, "status", "--porcelain", "--", DOCS_DIR, *CODE_DIRS):
        raise AuditError(
            "設計文書かコードに、コミットしていない変更がある（指摘を後で確かめられない）"
        )
    price = budget.price(MODEL)
    run_id = uuid.uuid4().hex[:12]
    built = build(root, run_id, wanted, code_chars)
    client = client_for()
    items: list[Item] = []
    lines: list[str] = []
    for item, prompt in built:
        params = request_params(prompt)
        counted = {name: value for name, value in params.items() if name != "max_tokens"}
        tokens = client.messages.count_tokens(**counted).input_tokens
        if tokens * INPUT_MARGIN + MAX_TOKENS > CONTEXT_TOKENS:
            raise AuditError(f"1 件が長すぎる: {item.doc} の {item.part}/{item.parts}")
        items.append(Item(**{**vars(item), "input_tokens": tokens}))
        line = json.dumps({"custom_id": item.custom_id, "params": params}, ensure_ascii=False)
        lines.append(line + "\n")
    text = "".join(lines)
    plan = Plan(
        run_id=run_id,
        commit=_git(root, "rev-parse", "HEAD").strip(),
        requests_sha256=hashlib.sha256(text.encode()).hexdigest(),
        items=tuple(items),
    )
    folder = day / run_id
    folder.mkdir(parents=True)
    _write(folder / "requests.jsonl", text)
    _write(folder / "plan.json", _dump(asdict(plan)))
    return {
        "run": str(folder),
        "estimate_usd": str(total_estimate(items, price)),
        "docs": list(dict.fromkeys(item.doc for item in items)),
        "requests": len(items),
        "input_tokens": sum(item.input_tokens for item in items),
        "max_output_tokens": MAX_TOKENS * len(items),
        "standard_price_per_million": {"input": str(price.input), "output": str(price.output)},
        "batch_rate": str(BATCH_RATE),
        "left_out": {
            f"{item.doc} {item.part}/{item.parts}": shorten(item.left_out, SHOWN_NAMES)
            for item in items
            if item.left_out
        },
    }


# --- 2. 送信 ------------------------------------------------------------------------


def _describe(exc: BaseException) -> str:
    """文には口座の状態が入りうるので、種類と番号だけにする。"""
    if isinstance(exc, anthropic.APIStatusError):
        return f"{exc.status_code} {exc.type} {exc.error_code or ''}".strip()
    return type(exc).__name__


def _not_accepted(exc: Exception) -> bool:
    """受け付けられていないと言い切れる失敗か（言い切れなければ、送れたかもしれないとする）。"""
    if isinstance(exc, anthropic.APIStatusError):
        code = exc.status_code
        return (400 <= code < 500 and code not in (408, 409)) or code == 529
    return isinstance(exc.__cause__, httpx2.ConnectError | httpx2.ConnectTimeout)


def _settle(
    budget: Budget, ticket: str, usd: Decimal, detail: Mapping[str, object], *, stop: bool
) -> str:
    """実額に置き換える（置き換え済みなら何もしない）。できなければ、人間が記録を直すための文を返す。"""
    try:
        if not budget.is_settled(ticket):
            budget.settle(ticket, usd, detail, stop=stop)
    except (BudgetError, OSError) as exc:
        return (
            f"使用額の記録に書けなかった: {exc}（予約 {ticket}、実額 {usd} ドル、停止 {stop}）。"
            "記録を直してから、collect を呼ぶ"
        )
    return ""


def _state(run: Run, budget: Budget) -> dict[str, str]:
    """今の状態。``sending`` で置き換え済みなら、断られた直後に落ちた物（``rejected`` にする）。"""
    state = run.state()
    if state.get("state") == "sending":
        try:
            refused = budget.is_settled(state["ticket"])
        except BudgetError:
            refused = False
        if refused:
            state["state"] = "rejected"
            run.save_state(**state)
    return state


def send(
    run: Run,
    approved: Decimal,
    budget: Budget,
    client_for: Callable[[], anthropic.Anthropic],
    now: Callable[[], datetime],
) -> dict[str, object]:
    with run.locked():
        plan = run.plan()
        requests = run.requests(plan)
        if _state(run, budget).get("state", "rejected") != "rejected":
            raise AuditError("この点検はもう送ったか、送れたか分からない。collect で確かめる")
        total = total_estimate(plan.items, budget.price(MODEL))
        if total > approved:
            raise AuditError(f"見積もり {total} ドルが、認められた額 {approved} ドルを超えている")
        client = client_for().with_options(max_retries=0)
        ticket = budget.reserve(USE, total, BATCH_LASTS)
        sent_at = now().isoformat()
        run.save_state(state="sending", ticket=ticket, sent_at=sent_at)
        try:
            batch = client.messages.batches.create(requests=cast(list[Request], requests))
        except Exception as exc:  # noqa: BLE001 - どの失敗でも、送れたかを分けて残す
            if not _not_accepted(exc):
                raise AuditError(
                    f"送れたか分からない（{_describe(exc)}）。もう一度送らず、collect で確かめる。"
                    "予約は残してある"
                ) from None
            # 停止を先に記録する。書けなければ sending のまま残り、もう一度は送れない。
            billing = isinstance(exc, anthropic.APIStatusError) and is_billing_error(exc)
            problem = _settle(budget, ticket, Decimal(0), {"result": "rejected"}, stop=billing)
            if not problem:
                run.save_state(state="rejected", ticket=ticket, sent_at=sent_at)
            raise AuditError(f"断られた。送られていない（{_describe(exc)}）{problem}") from None
        run.save_state(state="sent", ticket=ticket, sent_at=sent_at, batch_id=batch.id)
        return {"run": str(run.folder), "batch_id": batch.id, "reserved_usd": str(total)}


# --- 3. 受け取り --------------------------------------------------------------------


def find_batch(client: anthropic.Anthropic, plan: Plan, sent_at: datetime) -> str:
    """送れたか分からない送信を、API の一覧（新しい順）から探す。点検の id で見分ける。"""
    running = False
    for batch in client.messages.batches.list(limit=100):
        if batch.created_at < sent_at - CLOCK_SLACK:
            break
        counts = batch.request_counts
        total = counts.processing + counts.succeeded + counts.errored
        if total + counts.canceled + counts.expired != len(plan.items) or batch.archived_at:
            continue
        if batch.processing_status != "ended":
            running = True  # 依頼の id は、終わるまで見られない
            continue
        first = next(iter(client.messages.batches.results(batch.id)), None)
        if first is not None and first.custom_id.startswith(f"{plan.run_id}-"):
            return batch.id
    if running:
        raise NotYetError("送れたか、まだ分からない（同じ件数の送信が実行中）。後でもう一度呼ぶ")
    raise AuditError(
        "API の一覧に、この点検の送信が見つからない。予約は、付与の期限まで使用済みに数える"
    )


def _download(run: Run, plan: Plan, client: anthropic.Anthropic) -> list[dict[str, Any]]:
    state = run.state()
    batch_id = state.get("batch_id")
    if batch_id is None:
        batch_id = find_batch(client, plan, datetime.fromisoformat(state["sent_at"]))
        run.save_state(**{**state, "state": "sent", "batch_id": batch_id})
    batch = client.messages.batches.retrieve(batch_id)
    if batch.processing_status != "ended":
        raise NotYetError(f"まだ終わっていない（期限 {batch.expires_at.isoformat()}）")
    rows = [
        row.to_dict(mode="json", warnings=False)
        for row in client.messages.batches.results(batch_id)
    ]
    if sorted(str(row["custom_id"]) for row in rows) != sorted(i.custom_id for i in plan.items):
        raise AuditError("結果が、送った依頼とそろわない。もう一度 collect を呼ぶ")
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    _write(run.folder / "results.jsonl", text)
    return rows


def answer_problems(raw: object) -> list[str]:
    """答えの形の検査。形が違う答えを、指摘 0 件と取り違えない。"""
    if (
        not isinstance(raw, dict)
        or set(raw) != {"findings"}
        or not isinstance(raw["findings"], list)
    ):
        return ["findings の一覧だけの JSON ではない"]
    problems: list[str] = []
    for number, one in enumerate(raw["findings"], 1):
        if not isinstance(one, dict) or set(one) != set(ANSWER_FIELDS):
            problems.append(f"{number} 件目: 欄が {'・'.join(ANSWER_FIELDS)} ではない")
            continue
        texts = [one[name] for name in ("section", "difference", "problem")]
        if one["code"] is not None:
            texts.append(one["code"])
        if not all(isinstance(text, str) and text.strip() for text in texts):
            problems.append(f"{number} 件目: 文が空か、文ではない")
        if one["confidence"] not in CONFIDENCE:
            problems.append(f"{number} 件目: confidence が違う")
    return problems


@dataclass(frozen=True)
class Outcome:
    """依頼 1 件の結果。``word`` が ``ok`` のときだけ ``findings`` がある（0 件なら空の一覧）。"""

    word: str
    usd: Decimal
    note: str = ""
    findings: list[dict[str, Any]] | None = None
    billing: bool = False


def _usage_cost(usage: object, price: Price) -> Decimal | None:
    """使用量からの額。一部でも欠けているか形が違えば ``None``（少なく数えないため）。"""
    if not isinstance(usage, dict):
        return None
    needed = [usage.get("input_tokens"), usage.get("output_tokens")]
    # キャッシュは頼んでいないので、欄が無いか null がふつう。
    cache = [usage.get("cache_creation_input_tokens"), usage.get("cache_read_input_tokens")]
    counts: list[Any] = [*needed, *(0 if count is None else count for count in cache)]
    if any(type(count) is not int or count < 0 for count in counts):
        return None
    by_ttl = usage.get("cache_creation") or {}
    if not counts[0] or not isinstance(by_ttl, dict):
        return None
    if by_ttl.get("ephemeral_1h_input_tokens"):
        return None  # 1 時間のキャッシュの料金は、設定に無い
    full = price.cost(
        input_tokens=counts[0],
        output_tokens=counts[1],
        cache_write=counts[2],
        cache_read=counts[3],
    )
    return full * BATCH_RATE


def judge(item: Item, result: Mapping[str, Any], price: Price) -> Outcome:
    """結果 1 件を読む。エラー・取り消し・期限切れは課金されない（公式文書）。

    課金されたか分からない形なら、見積もりの額を使ったと数える。
    """
    kind = result.get("type")
    if kind in ("canceled", "expired"):
        return Outcome(kind, Decimal(0))
    if kind == "errored":
        error = (result.get("error") or {}).get("error") or {}
        code = (error.get("details") or {}).get("error_code")
        billing = is_billing(error.get("type"), code, error.get("message"))
        note = f"{error.get('type')} {code or ''}".strip()
        return Outcome("errored", Decimal(0), note, billing=billing)
    message = result.get("message") if kind == "succeeded" else None
    if not isinstance(message, dict):
        return Outcome("unknown", item_estimate(item, price), f"type={kind}")
    usd = _usage_cost(message.get("usage"), price)
    if usd is None:
        usd = item_estimate(item, price)
    stop = message.get("stop_reason")
    if stop != "end_turn":
        # 途中で切れた・拒否された・形に合わなかった答えは、中身を読まない。
        details = message.get("stop_details") or {}
        return Outcome(str(stop), usd, str(details.get("category") or ""))
    texts = [b.get("text", "") for b in message.get("content", []) if b.get("type") == "text"]
    try:
        raw = json.loads(texts[-1]) if texts else None
    except (ValueError, RecursionError):
        raw = None
    problems = answer_problems(raw)
    if problems:
        return Outcome("bad_answer", usd, " / ".join(problems[:5]))
    findings = [
        {**one, "code_was_sent": one["code"] is None or one["code"].split(":")[0] in item.code}
        for one in cast(dict[str, Any], raw)["findings"]
    ]
    return Outcome("ok", usd, findings=findings)


def _report(plan: Plan, outcomes: Mapping[str, Outcome], spent: Decimal) -> str:
    done = [item for item in plan.items if outcomes[item.custom_id].word == "ok"]
    failed = [item for item in plan.items if outcomes[item.custom_id].word != "ok"]
    count = sum(len(outcomes[item.custom_id].findings or []) for item in done)
    lines = [
        "# 設計文書とコードの食い違いの点検",
        "",
        f"- 点検したコミット: `{plan.commit}`",
        f"- 点検できた依頼 {len(done)} 件に、指摘 {count} 件。実額 {spent} ドル。",
        f"- **点検できなかった依頼 {len(failed)} 件**（指摘 0 件とは違う）。",
        "- 指摘は、コードで 1 件ずつ確かめるまで、本当の食い違いとは限らない。",
        "- この点検は、別の設計文書とのぶつかりを見ていない。",
        "",
    ]

    def name(item: Item) -> str:
        return f"{item.doc}（{item.part}/{item.parts}）"

    if failed:
        lines += ["## 点検できなかった依頼", ""]
        for item in failed:
            outcome = outcomes[item.custom_id]
            lines.append(f"- {name(item)}: {outcome.word} {outcome.note}".rstrip())
        lines.append("")
    for item in done:
        findings = outcomes[item.custom_id].findings or []
        lines += [f"## {name(item)}: 指摘 {len(findings)} 件", ""]
        if item.left_out:
            names = "、".join(shorten(item.left_out, LISTED_NAMES))
            lines += [f"文書が名前で指しているのに送らなかった物: {names}", ""]
        for number, one in enumerate(findings, 1):
            code = one["code"] or "（文書の中の決まりどうし）"
            warning = "" if one["code_was_sent"] else "（**送っていない場所**）"
            lines += [
                f"### {number}. {one['section']}（確信 {one['confidence']}）",
                "",
                f"- コードの場所: {code}{warning}",
                f"- 違い: {one['difference']}",
                f"- 起きる問題: {one['problem']}",
                "",
            ]
    return "\n".join(lines)


def collect(
    run: Run, budget: Budget, client_for: Callable[[], anthropic.Anthropic]
) -> dict[str, object]:
    with run.locked():
        plan = run.plan()
        state = _state(run, budget)
        if state.get("state", "rejected") == "rejected":
            raise AuditError("この点検は送っていない")
        rows = run.results()
        if rows is None:
            rows = _download(run, plan, client_for())
            state = run.state()
        price = budget.price(MODEL)
        by_id = {row["custom_id"]: row["result"] for row in rows}
        outcomes = {i.custom_id: judge(i, by_id[i.custom_id], price) for i in plan.items}
        spent = sum((o.usd for o in outcomes.values()), Decimal(0))
        billing = any(o.billing for o in outcomes.values())
        words = dict(Counter(o.word for o in outcomes.values()))
        problem = ""
        if state["state"] != "collected":  # 受け取り済みなら、報告を作り直すだけ
            detail = {"result": words}
            problem = _settle(budget, state["ticket"], spent, detail, stop=billing)
        requests = [
            {**asdict(i), **asdict(outcomes[i.custom_id]), "usd": str(outcomes[i.custom_id].usd)}
            for i in plan.items
        ]
        _write(
            run.folder / "findings.json",
            _dump({"commit": plan.commit, "spent_usd": str(spent), "requests": requests}),
        )
        _write(run.folder / "report.md", _report(plan, outcomes, spent))
        if problem:
            raise AuditError(problem)
        run.save_state(**{**state, "state": "collected"})
        return {
            "report": str(run.folder / "report.md"),
            "spent_usd": str(spent),
            "outcomes": words,
            "findings": sum(len(o.findings or []) for o in outcomes.values()),
            "stopped": billing,
        }


# --- 命令 ---------------------------------------------------------------------------


def _usd(text: str) -> Decimal:
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("額は 2.50 のように書く") from None
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("額は 0 より大きくする")
    return amount


def _client() -> anthropic.Anthropic:
    return make_client(read_api_key(KEYCHAIN_SERVICE))


def _now() -> datetime:
    return datetime.now().astimezone()


def main(
    argv: list[str] | None = None, client_for: Callable[[], anthropic.Anthropic] = _client
) -> int:
    parser = argparse.ArgumentParser(prog="design_audit", description=__doc__.splitlines()[0])
    parser.add_argument("--budget-dir", type=Path, default=DEFAULT_FOLDER)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("estimate", help="送る中身を作り、見積もりを出す（送らない）")
    which = one.add_mutually_exclusive_group(required=True)
    which.add_argument("--docs", nargs="+", help="文書の番号（D65 など）かファイルの名前")
    which.add_argument("--all", action="store_true", help=f"{DOCS_DIR}/ の全部")
    one.add_argument("--root", type=Path, default=REPO_ROOT, help="点検する作業場所")
    one.add_argument("--out", type=Path, default=DEFAULT_OUT)
    one.add_argument(
        "--code-chars", type=int, default=CODE_CHARS, help="1 件に入れるコードの文字数の上限"
    )
    two = commands.add_parser("send", help="人間が認めた額の中で送る")
    two.add_argument("--run", type=Path, required=True)
    two.add_argument("--approved-usd", type=_usd, required=True, help="人間が認めた額")
    three = commands.add_parser("collect", help="結果を受け取る")
    three.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    budget = Budget(args.budget_dir)
    try:
        if args.command == "estimate":
            result = estimate(
                args.root, args.out, args.docs, budget, client_for, _now(), args.code_chars
            )
        elif args.command == "send":
            result = send(Run(args.run), args.approved_usd, budget, client_for, _now)
        else:
            result = collect(Run(args.run), budget, client_for)
    except NotYetError as exc:
        print(exc, file=sys.stderr)
        return 3
    except (AuditError, BudgetError, NoKeyError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except anthropic.APIError as exc:
        print(f"API のエラー: {_describe(exc)}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
