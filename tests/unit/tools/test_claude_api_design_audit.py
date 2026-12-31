"""設計文書とコードの食い違いの点検（D69 第4節・第11節）。

本物の API・キーチェーンは使わない。SDK には偽の通信路を渡し、Batch API の応答は人工のもの。
文書・コード・キー・額・期間・料金はすべて架空。
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from tools.ops.claude_api import budget as b
from tools.ops.claude_api import design_audit as da
from tools.ops.claude_api import evaluator as ev

FAKE_KEY = "fake-key-for-tests"
NOW = datetime.now(UTC)
TOKENS = 100_000
#: 1 件の見積もり: 入力 100,000 × 1.05 × 4 ドル + 出力 32,000 × 20 ドル（100 万あたり）の半額。
ONE = Decimal("0.53")
FILES = {
    "docs/design/D01_first.md": "# 一\n\n`src/app/core/loop.py` と `helper.py` の決まり。\n",
    "docs/design/D02_second.md": "# 二\n\n`tools.ops.job` の決まり。`many.py` もある。\n"
    "`configs/x.yaml`・`tests/test_job.py`・`D01_first.md`\n",
    "src/app/core/loop.py": "def loop() -> int:\n    return 1\n",
    "src/app/helper.py": "HELPER = 1\n",
    "tools/ops/job.py": "JOB = 1\n",
    **{f"src/app/p{n}/many.py": f"MANY = {n}\n" for n in range(4)},
    "runs/r1/secret.py": "SECRET = 1\n",
    "research/secret.py": "SECRET = 1\n",
}
FINDING: dict[str, Any] = {
    "section": "第1節",
    "code": "src/app/core/loop.py::loop",
    "difference": "文書は 2、コードは 1 を返す。",
    "problem": "架空の問題。",
    "confidence": "high",
}


def _git(root: Path, *args: str) -> None:
    identity = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def _commit(root: Path) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "x")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "init", "-q")
    _commit(root)
    return root


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "budget"
    b.init_folder(folder)
    settings = {
        "format_version": 1,
        "grants": [
            {
                "id": "a",
                "usd": "50",
                "starts_at": (NOW - timedelta(days=1)).isoformat(),
                "expires_at": (NOW + timedelta(days=20)).isoformat(),
                "allot": {da.USE: "50"},
            }
        ],
        "prices": {
            da.MODEL: {"input": "4", "output": "20", "cache_write_5m": "5", "cache_read": "0.2"}
        },
    }
    (folder / b.SETTINGS_NAME).write_text(json.dumps(settings), encoding="utf-8")
    return folder


def _records(folder: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (folder / b.USAGE_NAME).read_text("utf-8").splitlines()]


def _succeeded(answer: object, stop: str = "end_turn", **extra: object) -> dict[str, Any]:
    text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    message = {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": da.MODEL,
        "content": [
            {"type": "thinking", "thinking": "", "signature": "s"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 90_000, "output_tokens": 10_000, "service_tier": "batch"},
        **extra,
    }
    return {"type": "succeeded", "message": message}


#: 入力 90,000 × 4 ドル + 出力 10,000 × 20 ドル（100 万あたり）の半額。
ACTUAL = Decimal("0.28")


def _errored(kind: str, message: str = "x", code: str | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"type": kind, "message": message}
    if code:
        error["details"] = {"error_code": code}
    return {"type": "errored", "error": {"type": "error", "error": error, "request_id": None}}


class Server:
    """Batch API の偽物。受け付けた送信を覚え、``results`` の順に結果を返す。"""

    def __init__(self, *results: dict[str, Any]) -> None:
        self.results = list(results) or [_succeeded({"findings": []})]
        self.batches: list[dict[str, Any]] = []
        self.status = "ended"
        self.drop = 0
        #: 送信を受けたときに起こすこと。受け付けてから落ちるなら ``accept`` を真にする。
        self.on_create: Callable[[httpx2.Request], httpx2.Response] | None = None
        self.accept = True
        self.creates = 0
        self.counted: list[dict[str, Any]] = []

    def _batch(self, sent: dict[str, Any]) -> dict[str, Any]:
        ended = self.status == "ended"
        count = len(sent["requests"])
        return {
            "id": sent["id"],
            "type": "message_batch",
            "processing_status": self.status,
            "request_counts": {
                "processing": 0 if ended else count,
                "succeeded": count if ended else 0,
                "errored": 0,
                "canceled": 0,
                "expired": 0,
            },
            "created_at": NOW.isoformat(),
            "expires_at": (NOW + timedelta(days=1)).isoformat(),
            "ended_at": None,
            "archived_at": None,
            "cancel_initiated_at": None,
            "results_url": f"https://api.anthropic.com/v1/messages/batches/{sent['id']}/results",
        }

    def add(self, ids: list[str]) -> None:
        number = len(self.batches) + 1
        requests = [{"custom_id": one} for one in ids]
        self.batches.insert(0, {"id": f"msgbatch_{number}", "requests": requests})

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.endswith("/count_tokens"):
            self.counted.append(json.loads(request.content))
            return httpx2.Response(200, json={"input_tokens": TOKENS})
        if request.method == "POST":
            self.creates += 1
            if self.accept:
                body = json.loads(request.content)
                self.batches.insert(0, {"id": f"msgbatch_{len(self.batches) + 1}", **body})
            if self.on_create is not None:
                return self.on_create(request)
            return httpx2.Response(200, json=self._batch(self.batches[0]))
        if path.endswith("/batches"):
            data = [self._batch(sent) for sent in self.batches]
            page = {"data": data, "has_more": False, "first_id": None, "last_id": None}
            return httpx2.Response(200, json=page)
        sent = next(s for s in self.batches if s["id"] in path)
        if not path.endswith("/results"):
            return httpx2.Response(200, json=self._batch(sent))
        rows = [
            {"custom_id": one["custom_id"], "result": self.results[i % len(self.results)]}
            for i, one in enumerate(sent["requests"])
        ]
        rows = list(reversed(rows))[self.drop :]  # 順番は決まっていない
        return httpx2.Response(200, text="".join(json.dumps(row) + "\n" for row in rows))

    def client(self) -> anthropic.Anthropic:
        http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self))
        return ev.make_client(FAKE_KEY, http)


class Tool:
    """命令を、人間と同じ引数で呼ぶ。"""

    def __init__(
        self, root: Path, folder: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.root, self.folder, self.out, self.capsys = root, folder, tmp_path / "audit", capsys
        self.run = Path()
        self.stderr = ""

    def __call__(self, server: Server, *args: str) -> tuple[int, dict[str, Any]]:
        code = da.main(["--budget-dir", str(self.folder), *args], server.client)
        shown = self.capsys.readouterr()
        self.stderr = shown.err
        assert FAKE_KEY not in shown.out + shown.err
        return code, json.loads(shown.out) if code == 0 else {}

    def estimate(self, server: Server, *docs: str) -> dict[str, Any]:
        which = ["--docs", *docs] if docs else ["--all"]
        code, shown = self(
            server, "estimate", "--root", str(self.root), "--out", str(self.out), *which
        )
        assert code == 0, self.stderr
        self.run = Path(shown["run"])
        return shown

    def send(self, server: Server, usd: str = "10") -> int:
        return self(server, "send", "--run", str(self.run), "--approved-usd", usd)[0]

    def collect(self, server: Server) -> tuple[int, dict[str, Any]]:
        return self(server, "collect", "--run", str(self.run))

    @property
    def state(self) -> str:
        return str(json.loads((self.run / "state.json").read_text("utf-8"))["state"])

    @property
    def found(self) -> list[dict[str, Any]]:
        return list(json.loads((self.run / "findings.json").read_text("utf-8"))["requests"])


@pytest.fixture
def tool(root: Path, folder: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Tool:
    return Tool(root, folder, tmp_path, capsys)


# --- 通しの流れ --------------------------------------------------------------------


def test_estimate_send_collect(tool: Tool, folder: Path) -> None:
    server = Server(_succeeded({"findings": [FINDING]}), _succeeded({"findings": []}))
    shown = tool.estimate(server, "D01", "D02_second.md")
    assert Decimal(shown["estimate_usd"]) == ONE * 2
    assert shown["docs"] == ["docs/design/D01_first.md", "docs/design/D02_second.md"]
    assert shown["left_out"] == {
        "docs/design/D02_second.md 1/1": ["many.py", "configs/x.yaml", "tests/test_job.py"]
    }
    assert server.creates == 0 and _records(folder) == []

    assert tool.send(server, "1.06") == 0
    [reserve] = _records(folder)
    assert (reserve["kind"], reserve["use"], Decimal(reserve["usd"])) == (
        "reserve",
        "design_audit",
        ONE * 2,
    )

    code, done = tool.collect(server)
    assert code == 0
    assert (done["findings"], done["outcomes"], done["stopped"]) == (1, {"ok": 2}, False)
    settle = _records(folder)[1]
    assert (settle["kind"], Decimal(settle["usd"])) == ("settle", ACTUAL * 2)
    first, second = tool.found
    assert first["findings"] == [{**FINDING, "code_was_sent": True}]
    assert second["findings"] == []
    report = Path(done["report"]).read_text("utf-8")
    assert "指摘 1 件" in report and "点検できなかった依頼 0 件" in report
    assert "この点検は、別の設計文書とのぶつかりを見ていない" in report
    assert tool.run.parent.parent == tool.out.resolve()


def test_request_body(tool: Tool) -> None:
    server = Server()
    tool.estimate(server, "D01")
    tool.send(server)
    [request] = server.batches[0]["requests"]
    params = request["params"]
    assert params["model"] == "claude-opus-5-6"
    assert params["output_config"]["effort"] == "medium"
    assert set(params) == {"model", "max_tokens", "system", "messages", "output_config"}
    prompt = params["messages"][0]["content"]
    for text in (params["system"], prompt):
        assert "日付つきの注記で改められた古い文は数えない" in text
    assert '<code path="src/app/core/loop.py">\ndef loop()' in prompt
    assert '<code path="src/app/helper.py">' in prompt and "JOB" not in prompt
    # 数えた中身は、出力の上限を除いて、送る中身と同じ。
    [counted] = server.counted
    assert counted == {k: v for k, v in params.items() if k != "max_tokens"}


def test_schema_and_check_name_the_same_fields() -> None:
    findings: Any = da.SCHEMA["properties"]
    one = findings["findings"]["items"]
    assert set(one["properties"]) == set(one["required"]) == set(da.ANSWER_FIELDS)
    assert da.answer_problems({"findings": [FINDING, {**FINDING, "code": None}]}) == []


def test_key_comes_from_the_audit_item(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"{FAKE_KEY}\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "other")
    assert da._client().api_key == FAKE_KEY
    assert seen[0][-3:] == ["odyssey", "-s", "odyssey-claude-audit"]


# --- 送る前に止まる ----------------------------------------------------------------


def test_estimate_above_the_approved_amount_is_not_sent(tool: Tool, folder: Path) -> None:
    server = Server()
    tool.estimate(server, "D01")
    assert tool.send(server, "0.52") == 1
    assert server.creates == 0 and _records(folder) == []
    with pytest.raises(SystemExit):
        da.main(["send", "--run", str(tool.run)])
    for wrong in ("0", "NaN", "x"):
        with pytest.raises(SystemExit):
            tool.send(server, wrong)


def test_no_budget_is_not_sent(tool: Tool, folder: Path) -> None:
    path = folder / b.SETTINGS_NAME
    path.write_text(path.read_text("utf-8").replace('"50"', '"0.5"'), encoding="utf-8")
    server = Server()
    tool.estimate(server, "D01")
    assert tool.send(server) == 1
    assert server.creates == 0


def test_changed_requests_are_not_sent(tool: Tool, folder: Path) -> None:
    server = Server()
    tool.estimate(server, "D01")
    path = tool.run / "requests.jsonl"
    path.write_text(path.read_text("utf-8").replace("medium", "max"), encoding="utf-8")
    assert tool.send(server) == 1
    assert server.creates == 0 and _records(folder) == []


def test_estimate_refuses_uncommitted_changes_and_a_folder_inside_the_repository(
    tool: Tool, root: Path
) -> None:
    server = Server()
    for inside in (root, root / "x", root / ".git" / "x"):
        args = ["--root", str(root), "--out", str(inside), "--all"]
        assert tool(server, "estimate", *args)[0] == 1
        assert "リポジトリの外" in tool.stderr
    (root / "src/app/helper.py").write_text("HELPER = 2\n", encoding="utf-8")
    outside = ["--root", str(root), "--out", str(tool.out), "--all"]
    assert tool(server, "estimate", *outside)[0] == 1
    assert "コミットしていない" in tool.stderr and server.counted == []


def test_folder_inside_a_repository_is_refused_whatever_the_path_looks_like(
    tool: Tool, root: Path, tmp_path: Path
) -> None:
    worktree = tmp_path / "wt"
    _git(root, "worktree", "add", "-q", str(worktree), "-b", "other")
    link = tmp_path / "link"
    link.symlink_to(root / "runs", target_is_directory=True)
    outs = [worktree / "x", link / "x"]
    if (tmp_path / "REPO").exists():  # 大文字と小文字を区別しないファイルシステム
        outs.append(tmp_path / "REPO" / "x")
    for source, out in [*((root, out) for out in outs), (worktree, root / "x")]:
        args = ["--root", str(source), "--out", str(out), "--all"]
        assert tool(Server(), "estimate", *args)[0] == 1, out
        assert "リポジトリの外" in tool.stderr
    # 日付のフォルダが、リポジトリの中へのリンクでも断る。
    tool.out.mkdir()
    day = tool.out / datetime.now().astimezone().strftime("%Y-%m-%d")
    day.symlink_to(root / "runs", target_is_directory=True)
    args = ["--root", str(root), "--out", str(tool.out), "--all"]
    assert tool(Server(), "estimate", *args)[0] == 1


def test_folder_that_cannot_be_checked_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "lstat", refuse)
    with pytest.raises(da.AuditError, match="確かめられない"):
        da.require_outside_git(tmp_path)


def test_run_folder_moved_into_a_repository_is_refused(tool: Tool, root: Path) -> None:
    server = Server()
    tool.estimate(server, "D01")
    tool.run = tool.run.rename(root / "moved")
    assert tool.send(server) == 1 and server.creates == 0
    assert tool.collect(server)[0] == 1


def test_root_without_documents_is_an_error(tool: Tool, root: Path) -> None:
    args = ["--root", str(root / "src"), "--out", str(tool.out), "--all"]
    assert tool(Server(), "estimate", *args)[0] == 1


# --- 送信の途中で落ちたとき ----------------------------------------------------------


def _reply(status: int, kind: str, message: str = "x") -> Callable[..., httpx2.Response]:
    body = {"type": "error", "error": {"type": kind, "message": message}}
    return lambda request: httpx2.Response(status, json=body)


def _raise(error: type[httpx2.TransportError]) -> Callable[..., httpx2.Response]:
    def act(request: httpx2.Request) -> httpx2.Response:
        raise error("x", request=request)

    return act


@pytest.mark.parametrize(
    "act",
    [_raise(httpx2.ReadTimeout), _raise(httpx2.RemoteProtocolError), _reply(500, "api_error")],
)
def test_unknown_send_is_never_repeated_and_is_found_later(
    tool: Tool, folder: Path, act: Callable[..., httpx2.Response]
) -> None:
    server = Server()
    tool.estimate(server, "D01", "D02")
    server.on_create = act
    assert tool.send(server) == 1
    assert (server.creates, tool.state) == (1, "sending")
    assert tool.send(server) == 1
    assert server.creates == 1 and len(_records(folder)) == 1

    server.add(["other-001", "other-002"])  # 別の点検の送信
    server.status = "in_progress"
    assert tool.collect(server)[0] == 3
    server.status = "ended"
    code, done = tool.collect(server)
    assert code == 0 and Decimal(done["spent_usd"]) == ACTUAL * 2
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle"]


def test_unknown_send_that_never_arrived_keeps_the_reservation(tool: Tool, folder: Path) -> None:
    server = Server()
    tool.estimate(server, "D01")
    server.accept, server.on_create = False, _raise(httpx2.ReadTimeout)
    tool.send(server)
    assert tool.collect(server)[0] == 1
    assert "見つからない" in tool.stderr
    assert [r["kind"] for r in _records(folder)] == ["reserve"]


def test_crash_right_after_sending_is_recovered(
    tool: Tool, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server()
    tool.estimate(server, "D01")
    original = da.Run.save_state

    def crash(self: da.Run, **state: str) -> None:
        if state["state"] == "sent":
            raise KeyboardInterrupt
        original(self, **state)

    monkeypatch.setattr(da.Run, "save_state", crash)
    with pytest.raises(KeyboardInterrupt):
        tool.send(server)
    monkeypatch.undo()
    tool.capsys.readouterr()
    assert tool.send(server) == 1 and server.creates == 1
    assert tool.collect(server)[0] == 0


@pytest.mark.parametrize("act", [_reply(400, "invalid_request_error"), _raise(httpx2.ConnectError)])
def test_refused_send_costs_nothing_and_can_be_sent_again(
    tool: Tool, folder: Path, act: Callable[..., httpx2.Response]
) -> None:
    server = Server()
    tool.estimate(server, "D01")
    server.accept, server.on_create = False, act
    assert tool.send(server) == 1
    assert tool.state == "rejected" and tool.collect(server)[0] == 1
    assert Decimal(_records(folder)[1]["usd"]) == 0
    server.accept, server.on_create = True, None
    assert tool.send(server) == 0
    assert tool.collect(server)[0] == 0


@pytest.mark.parametrize(
    "act",
    [
        _reply(402, "billing_error"),
        _reply(400, "invalid_request_error", "Your credit balance is too low to x"),
    ],
)
def test_billing_error_on_sending_stops_the_use(
    tool: Tool, folder: Path, act: Callable[..., httpx2.Response]
) -> None:
    server = Server()
    tool.estimate(server, "D01")
    server.accept, server.on_create = False, act
    assert tool.send(server) == 1
    assert "credit" not in tool.stderr
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle", "stop"]
    server.accept, server.on_create = True, None
    assert tool.send(server) == 1 and server.creates == 1


def test_crash_after_a_billing_error_still_stops_the_use(
    tool: Tool, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server()
    tool.estimate(server, "D01")
    server.accept, server.on_create = False, _reply(402, "billing_error")
    original = da.Run.save_state

    def crash(self: da.Run, **state: str) -> None:
        if state["state"] == "rejected":
            raise KeyboardInterrupt
        original(self, **state)

    monkeypatch.setattr(da.Run, "save_state", crash)
    with pytest.raises(KeyboardInterrupt):
        tool.send(server)
    monkeypatch.undo()
    tool.capsys.readouterr()
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle", "stop"]
    server.accept, server.on_create = True, None
    assert tool.send(server) == 1 and server.creates == 1
    assert tool.state == "rejected"


def test_refusal_that_cannot_be_recorded_is_not_sent_again(tool: Tool, folder: Path) -> None:
    server = Server()
    tool.estimate(server, "D01")
    usage = folder / b.USAGE_NAME

    def act(request: httpx2.Request) -> httpx2.Response:
        usage.rename(folder / "away")
        return _reply(402, "billing_error")(request)

    server.accept, server.on_create = False, act
    assert tool.send(server) == 1
    assert "停止 True" in tool.stderr and tool.state == "sending"
    (folder / "away").rename(usage)
    server.accept, server.on_create = True, None
    assert tool.send(server) == 1 and server.creates == 1


# --- 結果の読み方 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "word", "usd"),
    [
        (_succeeded('{"findings": [', "max_tokens"), "max_tokens", ACTUAL),
        (_succeeded({"findings": []}, "max_tokens"), "max_tokens", ACTUAL),
        (_succeeded("", "refusal", content=[]), "refusal", ACTUAL),
        (_succeeded({"findings": []}, "schema_enforcement_failed"), None, ACTUAL),
        (_succeeded("指摘は無い"), "bad_answer", ACTUAL),
        (_succeeded({"findings": [{**FINDING, "problem": " "}]}), "bad_answer", ACTUAL),
        (_succeeded({"findings": [{**FINDING, "confidence": "x"}]}), "bad_answer", ACTUAL),
        (_succeeded({"findings": [{"section": "x"}]}), "bad_answer", ACTUAL),
        (_succeeded({"findings": []}, usage=None), "ok", Decimal("0.53")),
        (_errored("invalid_request_error"), "errored", Decimal(0)),
        ({"type": "canceled"}, "canceled", Decimal(0)),
        ({"type": "expired"}, "expired", Decimal(0)),
        ({"type": "brand_new"}, "unknown", Decimal("0.53")),
    ],
)
def test_unfinished_answers_are_not_zero_findings(
    tool: Tool, folder: Path, result: dict[str, Any], word: str | None, usd: Decimal
) -> None:
    server = Server(result)
    tool.estimate(server, "D01")
    tool.send(server)
    code, done = tool.collect(server)
    assert code == 0
    [one] = tool.found
    assert one["word"] == (word or "schema_enforcement_failed")
    assert one["findings"] == ([] if word == "ok" else None)
    assert Decimal(done["spent_usd"]) == Decimal(_records(folder)[1]["usd"]) == usd
    failed = "点検できなかった依頼 0 件" if word == "ok" else "点検できなかった依頼 1 件"
    assert failed in Path(done["report"]).read_text("utf-8")


@pytest.mark.parametrize(
    "broken",
    [
        {"output_tokens": None},
        {"input_tokens": None},
        {"output_tokens": True},
        {"output_tokens": -1},
        {"output_tokens": "10"},
        {"input_tokens": 0},
        {"cache_read_input_tokens": "10"},
        {"cache_creation_input_tokens": -1},
        {"cache_creation": {"ephemeral_1h_input_tokens": 5}},
    ],
)
def test_broken_usage_is_counted_as_the_estimate(broken: dict[str, Any]) -> None:
    item = da.Item("x-001", "d", 1, 1, (), (), TOKENS)
    price = b.Price(Decimal(4), Decimal(20), Decimal(5), Decimal("0.2"))
    usage: dict[str, Any] = {"input_tokens": 90_000, "output_tokens": 10_000}
    good = da.judge(item, _succeeded({"findings": []}, usage=usage), price)
    assert good.usd == ACTUAL
    bad = da.judge(item, _succeeded({"findings": []}, usage={**usage, **broken}), price)
    assert bad.usd == da.item_estimate(item, price) == ONE
    missing = {name: n for name, n in usage.items() if name not in broken}
    if len(missing) == 1:
        assert da.judge(item, _succeeded("x", usage=missing), price).usd == ONE


def test_finding_in_code_that_was_not_sent_is_marked(tool: Tool) -> None:
    server = Server(_succeeded({"findings": [{**FINDING, "code": "tools/ops/job.py::JOB"}]}))
    tool.estimate(server, "D01")
    tool.send(server)
    _, done = tool.collect(server)
    assert tool.found[0]["findings"][0]["code_was_sent"] is False
    assert "送っていない場所" in Path(done["report"]).read_text("utf-8")


@pytest.mark.parametrize(
    "error",
    [
        _errored("billing_error"),
        _errored("rate_limit_error", code="enforced_spend_limit_reached"),
        _errored("invalid_request_error", "You have reached your specified API usage limits. x"),
    ],
)
def test_billing_error_in_results_stops_the_use(
    tool: Tool, folder: Path, error: dict[str, Any]
) -> None:
    server = Server(_succeeded({"findings": []}), error)
    tool.estimate(server, "D01", "D02")
    tool.send(server)
    _, done = tool.collect(server)
    assert done["stopped"] is True and Decimal(done["spent_usd"]) == ACTUAL
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle", "stop"]


def test_batch_canceled_in_the_console(tool: Tool, folder: Path) -> None:
    """取り消しが終わるまで待ち、取り消しの前に答えが出ていた依頼だけを額に数える。"""
    server = Server(_succeeded({"findings": [FINDING]}), {"type": "canceled"})
    tool.estimate(server, "D01", "D02")
    tool.send(server)
    server.status = "canceling"
    assert tool.collect(server)[0] == 3
    server.status = "ended"
    code, done = tool.collect(server)
    assert code == 0 and done["outcomes"] == {"ok": 1, "canceled": 1}
    assert Decimal(done["spent_usd"]) == Decimal(_records(folder)[1]["usd"]) == ACTUAL
    assert [one["findings"] is None for one in tool.found] == [False, True]


# --- 受け取りの途中で落ちたとき --------------------------------------------------------


def test_collect_waits_and_never_settles_twice(tool: Tool, folder: Path) -> None:
    server = Server()
    tool.estimate(server, "D01")
    tool.send(server)
    server.status = "in_progress"
    assert tool.collect(server)[0] == 3
    server.status, server.drop = "ended", 1
    assert tool.collect(server)[0] == 1  # 結果が足りない
    assert [r["kind"] for r in _records(folder)] == ["reserve"]
    server.drop = 0
    assert tool.collect(server)[0] == 0
    assert tool.collect(Server())[0] == 0  # 受け取った結果から作り直すだけ
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle"]


def test_crash_after_settling_does_not_settle_again(
    tool: Tool, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server()
    tool.estimate(server, "D01")
    tool.send(server)

    def crash(*args: object) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(da, "_report", crash)
    with pytest.raises(KeyboardInterrupt):
        tool.collect(server)
    monkeypatch.undo()
    assert tool.state == "sent"
    assert tool.collect(server)[0] == 0
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle"]


def test_results_are_kept_when_the_cost_cannot_be_recorded(tool: Tool, folder: Path) -> None:
    server = Server(_succeeded({"findings": [FINDING]}))
    tool.estimate(server, "D01")
    tool.send(server)
    usage = folder / b.USAGE_NAME
    usage.rename(folder / "away")
    assert tool.collect(server)[0] == 1
    assert "実額 0.280 ドル" in tool.stderr
    assert len(tool.found[0]["findings"]) == 1
    (folder / "away").rename(usage)
    assert tool.collect(server)[0] == 0
    assert [r["kind"] for r in _records(folder)] == ["reserve", "settle"]


@pytest.mark.parametrize("collected", [True, False])
def test_missing_reservation_does_not_close_the_record(
    tool: Tool, folder: Path, collected: bool
) -> None:
    server = Server(_succeeded({"findings": [FINDING]}))
    tool.estimate(server, "D01")
    tool.send(server)
    if collected:
        tool.collect(server)
    (folder / b.USAGE_NAME).write_text("", encoding="utf-8")
    code, _ = tool.collect(server)
    assert code == (0 if collected else 1)
    assert len(tool.found[0]["findings"]) == 1
    assert _records(folder) == [] and not list(folder.glob(f"{b.UNSETTLED_PREFIX}*"))


# --- 送る中身の選び方 ----------------------------------------------------------------


@pytest.mark.parametrize("target", ["runs/r1/secret.py", "research/secret.py"])
def test_link_to_a_denied_place_stops_the_estimate(tool: Tool, root: Path, target: str) -> None:
    (root / "src/app/link.py").symlink_to(root / target)
    _commit(root)
    server = Server()
    args = ["--root", str(root), "--out", str(tool.out), "--all"]
    assert tool(server, "estimate", *args)[0] == 1
    assert "送らない場所" in tool.stderr and server.counted == []


@pytest.mark.parametrize(
    "name", ["runs/r1/secret.py", "Runs/r1/secret.py", "src/../runs/r1/secret.py", "../x.py"]
)
def test_read_source_refuses_by_the_real_folder(root: Path, name: str) -> None:
    (root.parent / "x.py").write_text("x", encoding="utf-8")
    with pytest.raises(da.AuditError):
        da.read_source(root, name, da.CODE_DIRS)


def test_read_source_refuses_a_linked_folder(root: Path) -> None:
    (root / "src/linked").symlink_to(root / "runs", target_is_directory=True)
    with pytest.raises(da.AuditError, match="送らない場所"):
        da.read_source(root, "src/linked/r1/secret.py", da.CODE_DIRS)


def test_denied_places_cover_the_design() -> None:
    assert set(da.DENIED_DIRS) == {"runs", "data", "docs/data", "docs/status", "research"}


def test_unknown_document_is_an_error() -> None:
    names = ["docs/design/D01_a.md", "docs/design/D01_appendix.md", "docs/design/sub/D03_x.md"]
    assert da.pick_docs(names, ["D01"]) == names[:2]
    assert da.pick_docs(names, None) == names[:2]
    for word in ("D0", "D03", "../D01_a.md"):
        with pytest.raises(da.AuditError):
            da.pick_docs(names, [word])


def test_long_document_is_split_at_headings() -> None:
    fence = "```\n## 見出しではない\n```\n"
    first = f"# 題\n前書き\n## 1\n{'あ' * 30}\n{fence}"
    text = f"{first}### 1.1\n{'い' * 30}\n## 2\nう\n"
    parts = da.split_doc(text, 70)
    assert "".join(parts) == text
    assert [part.splitlines()[0] for part in parts] == ["# 題", "### 1.1"]
    assert da.split_doc(text, 1000) == [text]


def test_code_is_found_by_the_ways_documents_name_it() -> None:
    sizes = {
        "src/pkg/a/run.py": 10,
        "src/pkg/b/run.py": 10,
        "src/pkg/a/loop.py": 10,
        "tools/ops/one/x.py": 10,
        "tools/ops/one/y.py": 10,
        "tools/ops/big/z.py": da.FOLDER_CHARS + 1,
        **{f"src/pkg/{n}/ports.py": 10 for n in "abcd"},
    }
    index = da.CodeIndex(sizes)

    def named(part: str, whole: str = "") -> tuple[set[str], list[str]]:
        found, unclear = index.named(part, whole or part)
        return set(found), unclear

    both = {"src/pkg/a/run.py", "src/pkg/b/run.py"}
    assert named("`run.py`") == (both, [])
    assert named("`run.py`", "別の節の `a/run.py`") == ({"src/pkg/a/run.py"}, [])
    assert named("`ports.py`") == (set(), ["ports.py"])
    assert named("`pkg.a.loop` と `a.loop.main`") == ({"src/pkg/a/loop.py"}, [])
    assert named("`tools/ops/one/` を足す")[0] == {"tools/ops/one/x.py", "tools/ops/one/y.py"}
    assert named("`tools/ops/big/`") == (set(), [])
    # 多く出る順に並べる。
    assert index.named("b/run.py a/run.py a/run.py", "")[0][0] == "src/pkg/a/run.py"


def test_everything_named_but_not_sent_is_listed() -> None:
    sizes = {
        "src/pkg/a/one.py": 10,
        "src/pkg/a/deep/two.py": 10,
        "tools/ops/large/z.py": da.FOLDER_CHARS + 1,
        **{f"src/pkg/{n}/ports.py": 10 for n in "abcd"},
    }
    index = da.CodeIndex(sizes)
    text = (
        "`one.py`、`gone.py`、`tests/unit/test_one.py`、`configs/a.yaml` と configs/a.yamlの値、"
        "`runs/r1/result.json`、`.claude/agents/x.md`、`D01_a.md`、`tools/ops/large/`、`pkg/a/`、`pkg/`、"
        "`pkg.a.deep`、https://example.com/page.html"
    )
    listed = index.not_sent(text, ["src/pkg/a/one.py", "src/pkg/a/ports.py"], ["D01_a.md"])
    assert listed[:4] == ["pkg.a.deep", "pkg/", "pkg/a/", "tools/ops/large/"]
    assert listed[4] == "configs/a.yaml"  # 多く出る順
    assert set(listed[5:]) == {
        "gone.py",
        "tests/unit/test_one.py",
        "runs/r1/result.json",
        ".claude/agents/x.md",
    }
    assert index.not_sent("`pkg/a/`", sizes, []) == []
    # 日本語の文字が続いても、名前として読む。
    assert index.named("one.pyの決まり", "")[0] == ["src/pkg/a/one.py"]
    assert index.named("`gone.ports` と `ports.py`", "")[1] == ["ports.py"]


def test_long_lists_say_how_many_names_were_cut() -> None:
    names = [f"n{i}.yaml" for i in range(5)]
    assert da.shorten(names, 5) == names
    assert da.shorten(names, 2) == ["n0.yaml", "n1.yaml", "（長いので、ほか 3 件の名前を省いた）"]


def test_denied_place_is_named_but_never_opened(root: Path) -> None:
    (root / "docs/design/D01_first.md").write_text("# 一\n`runs/r1/secret.py`\n", encoding="utf-8")
    [(item, prompt)] = da.build(root, "x", ["D01"])
    assert (item.code, item.left_out) == ((), ("runs/r1/secret.py",))
    assert "\nruns/r1/secret.py\n" in prompt and "SECRET" not in prompt
    assert "全部渡した" not in prompt


def test_code_over_the_limit_is_left_out_by_name(root: Path) -> None:
    size = len(FILES["src/app/helper.py"])
    [(item, prompt)] = da.build(root, "x", ["D01"], code_chars=size)
    assert item.code == ("src/app/helper.py",)
    assert item.left_out == ("src/app/core/loop.py",)
    assert "<not_included>\nほかの設計文書の全部\nsrc/app/core/loop.py\n</not_included>" in prompt
