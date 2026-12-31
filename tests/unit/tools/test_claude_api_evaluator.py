"""評価担当を API で実行し、使えなければ契約側に切り替えるツール（D69 第2節・第3.3節）。

本物の API・キーチェーン・``claude`` は使わない。SDK には偽の通信路を渡し、サーバーの応答
（イベントの列）は人工のもの。キー・額・期間・料金はすべて架空。
"""

from __future__ import annotations

import json
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from tools.ops.claude_api import budget as b
from tools.ops.claude_api import evaluator as ev

FAKE_KEY = "fake-key-for-tests"
NOW = datetime(2099, 1, 10, tzinfo=UTC)
ANSWER: dict[str, Any] = {
    "format_version": 3,
    "items": [],
    "light_review": [
        {"key": "a", "agree": True, "better": "", "why": "架空の理由。", "conditions": []}
    ],
    "missing": [],
    "facts": [],
    "opened": ["docs/design/example.md"],
}
GOOD = json.dumps(ANSWER, ensure_ascii=False)
Reply = httpx2.Response | Exception


@pytest.fixture(autouse=True)
def _no_real_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """本物の ``security`` と ``claude`` を起動させない。"""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"テストから外のコマンドを起動した: {args}")

    monkeypatch.setattr(subprocess, "run", refuse)


@pytest.fixture
def job(tmp_path: Path) -> ev.Job:
    home = tmp_path / "home"
    root = home / "repo"
    files = {
        ev.AGENT_FILE.as_posix(): "---\nname: x\nmodel: fable\n---\n\n# 架空の定義\n",
        "docs/design/example.md": "一行目\n目印 needle\n三行目\n",
        "src/app/main.py": "needle = 1\n",
        "research/notes.md": "needle\n",
        "runs/r1/result.md": "needle 秘密\n",
        "data/prices.csv": "needle 秘密\n",
        "research/ledger.jsonl": "needle 秘密\n",
        "research/loops/one.md": "needle 秘密\n",
        "docs/data/x.md": "needle 秘密\n",
        "docs/status/x.md": "needle 秘密\n",
        ".claude/worktrees/pr/x.md": "needle 秘密\n",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    eval_dir, pages = home / "evals" / "one", home / "pages" / "one"
    for folder in ("in", "out", "sent", "codex"):
        (eval_dir / folder).mkdir(parents=True)
    pages.mkdir(parents=True)
    (pages / "draft.json").write_text("秘密", encoding="utf-8")
    (eval_dir / "codex" / "x.md").write_text("秘密", encoding="utf-8")
    (eval_dir / "in" / "task.md").write_text("架空の依頼", encoding="utf-8")
    for place in ("in", "sent"):
        (eval_dir / place / "items.json").write_text('{"items": []}', encoding="utf-8")
        (eval_dir / place / "light_items.json").write_text(
            '{"items": [{"key": "a", "title": "t", "note": "n"}]}', encoding="utf-8"
        )
    return ev.make_job(root, eval_dir, pages, home)


@pytest.fixture
def budget(tmp_path: Path) -> b.Budget:
    folder = tmp_path / "budget"
    b.init_folder(folder)
    _allot(folder, "100")
    return b.Budget(folder, lambda: NOW)


def _allot(folder: Path, usd: str) -> None:
    settings = {
        "format_version": 1,
        "grants": [
            {
                "id": "a",
                "usd": usd,
                "starts_at": (NOW - timedelta(days=1)).isoformat(),
                "expires_at": (NOW + timedelta(days=20)).isoformat(),
                "allot": {"evaluator": usd},
            }
        ],
        "prices": {
            ev.MODEL: {"input": "8", "output": "40", "cache_write_5m": "10", "cache_read": "0.2"}
        },
    }
    (folder / b.SETTINGS_NAME).write_text(json.dumps(settings), encoding="utf-8")


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / "budget" / b.USAGE_NAME).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _message(
    *blocks: dict[str, Any], stop: str = "tool_use", output: int = 1000, read: int = 0
) -> httpx2.Response:
    """応答 1 回分を、本物と同じイベントの列にする。"""
    usage = {
        "input_tokens": 100,
        "cache_creation_input_tokens": 2000,
        "cache_read_input_tokens": read,
        "output_tokens": 1,
    }
    head: dict[str, Any] = {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": ev.MODEL,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    events: list[dict[str, Any]] = [{"type": "message_start", "message": head}]
    for index, block in enumerate(blocks):
        start, delta = dict(block), dict[str, Any]()
        if block["type"] == "tool_use":
            start["input"] = {}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        elif block["type"] == "thinking":
            start["signature"] = ""
            delta = {"type": "signature_delta", "signature": block["signature"]}
        else:
            start["text"] = ""
            delta = {"type": "text_delta", "text": block["text"]}
        events += [
            {"type": "content_block_start", "index": index, "content_block": start},
            {"type": "content_block_delta", "index": index, "delta": delta},
            {"type": "content_block_stop", "index": index},
        ]
    events += [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {**usage, "output_tokens": output},
        },
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=body)


def _tool(name: str, /, **args: object) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": args}


def _write(job: ev.Job, content: str = GOOD) -> dict[str, Any]:
    return _tool("Write", file_path=str(job.answer), content=content)


def _error(status: int, kind: str, message: str = "", code: str | None = None) -> httpx2.Response:
    error: dict[str, Any] = {"type": kind, "message": message}
    if code:
        error["details"] = {"error_code": code}
    return httpx2.Response(
        status,
        headers={"x-should-retry": "false"},
        json={"type": "error", "error": error, "request_id": "req_fake"},
    )


class Server:
    """決めた順に応答を返し、受け取った本文を残す。"""

    def __init__(self, *replies: Reply, retries: int = 1) -> None:
        self.retries = retries
        self.replies: Iterator[Reply] = iter(replies)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def client(self, key: str) -> anthropic.Anthropic:
        http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self))
        return ev.make_client(key, http).with_options(max_retries=self.retries)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


class Contract:
    def __init__(self, *results: str) -> None:
        self.results = list(results)
        self.calls = 0

    def __call__(self, job: ev.Job, check: ev.AnswerCheck) -> ev.Launch:
        self.calls += 1
        return ev.Launch(side="contract", result=self.results.pop(0))


def _run(
    job: ev.Job, budget: b.Budget, server: Server, contract: Contract | None = None
) -> dict[str, Any]:
    return ev.evaluate(
        job,
        budget,
        read_key=lambda: FAKE_KEY,
        client_for=server.client,
        contract=contract or Contract(),
    )


# --- 正しい評価が出たとき ----------------------------------------------------------


def test_success_writes_answer_and_records_exact_cost(
    job: ev.Job, budget: b.Budget, tmp_path: Path
) -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "sig-1"}
    server = Server(
        _message(thinking, _tool("Read", file_path="docs/design/example.md"), output=1000),
        _message(_write(job), output=3000, read=2100),
    )
    result = _run(job, budget, server)
    assert (result["status"], result["side"], result["reason"]) == ("ok", "api", "within_budget")
    assert json.loads(job.answer.read_text(encoding="utf-8")) == ANSWER

    # 入力 200 × 8 + 書き込み 4,000 × 10 + 読み出し 2,100 × 0.2 + 出力 4,000 × 40（100 万あたり）
    cost = Decimal("0.0016") + Decimal("0.04") + Decimal("0.00042") + Decimal("0.16")
    reserve, settle = _records(tmp_path)
    assert (reserve["kind"], reserve["usd"]) == ("reserve", "6")
    assert (settle["kind"], Decimal(settle["usd"])) == ("settle", cost)
    [launch] = result["launches"]
    assert Decimal(launch["total_cost_usd"]) == cost
    assert (launch["num_turns"], launch["output_tokens"]) == (2, 4000)
    assert launch["opened"] == ["docs/design/example.md"]

    first, second = server.bodies
    for body in (first, second):
        assert body["model"] == "claude-fable-5-2"
        assert body["output_config"] == {"effort": "medium"}
        assert body["cache_control"] == {"type": "ephemeral"}
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert [tool["name"] for tool in body["tools"]] == ["Read", "Glob", "Grep", "Write"]
        assert "fallbacks" not in body and "tool_choice" not in body
    # 履歴は書き足すだけ。思考のブロックも変えずに返す。
    assert (second["system"], second["tools"]) == (first["system"], first["tools"])
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["messages"][1]["content"][0] == thinking
    assert "目印 needle" in second["messages"][2]["content"][0]["content"]


def test_wrong_answer_is_returned_to_the_model_to_fix(job: ev.Job, budget: b.Budget) -> None:
    bad = json.dumps({**ANSWER, "light_review": []})
    server = Server(
        _message(_write(job, "{")),
        _message(_write(job, bad)),
        _message(_write(job, '{"format_version": 3, "items": [{"short": []}]}')),
        _message(_write(job)),
    )
    assert _run(job, budget, server)["side"] == "api"
    results = [body["messages"][-1]["content"][0] for body in server.bodies[1:]]
    assert all(r["is_error"] for r in results)
    assert "渡した仮決定の答えが無い: a" in results[1]["content"]


def test_previous_answer_is_kept_aside(job: ev.Job, budget: b.Budget) -> None:
    job.answer.write_text("前の答え", encoding="utf-8")
    _run(job, budget, Server(_message(_write(job))))
    assert job.answer.with_name("evaluation.previous_1.json").read_text("utf-8") == "前の答え"
    assert json.loads(job.answer.read_text(encoding="utf-8")) == ANSWER


# --- 起動の前に API を使えないとき --------------------------------------------------


def _no_price(folder: Path) -> None:
    path = folder / b.SETTINGS_NAME
    path.write_text(path.read_text(encoding="utf-8").replace(ev.MODEL, "other"), encoding="utf-8")


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda folder: _allot(folder, "5.99"), "no_budget"),
        (lambda folder: (folder / b.USAGE_NAME).unlink(), "record_unreadable"),
        (lambda folder: (folder / b.SETTINGS_NAME).unlink(), "record_unreadable"),
        (_no_price, "no_price"),
    ],
)
def test_goes_to_contract_without_calling_the_api(
    job: ev.Job, budget: b.Budget, tmp_path: Path, damage: Callable[[Path], None], reason: str
) -> None:
    damage(tmp_path / "budget")
    server, contract = Server(), Contract("ok")
    result = _run(job, budget, server, contract)
    assert (result["status"], result["side"], result["reason"]) == ("ok", "contract", reason)
    assert server.requests == [] and contract.calls == 1


def test_missing_key_leaves_no_reservation(
    job: ev.Job, budget: b.Budget, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = subprocess.CompletedProcess([], 44, stdout="", stderr="not found")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: done)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    result = ev.evaluate(job, budget, contract=Contract("ok"))
    assert (result["side"], result["reason"]) == ("contract", "no_key")
    assert _records(tmp_path) == []


# --- API で実行中の失敗 -------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        _error(402, "billing_error"),
        _error(400, "invalid_request_error", ev.BILLING_MESSAGES[0] + " to access"),
        _error(400, "invalid_request_error", ev.BILLING_MESSAGES[2] + ". You will"),
        _error(429, "rate_limit_error", code="enforced_spend_limit_reached"),
    ],
)
def test_billing_error_discards_the_run_and_stops_the_api(
    job: ev.Job, budget: b.Budget, tmp_path: Path, error: httpx2.Response
) -> None:
    server = Server(_message(_tool("Glob", pattern="*")), error)
    result = _run(job, budget, server, Contract("ok"))
    assert (result["side"], result["reason"]) == ("contract", "billing_error")
    assert not job.answer.exists()
    assert [row["kind"] for row in _records(tmp_path)] == ["reserve", "settle", "stop"]
    assert Decimal(_records(tmp_path)[1]["usd"]) < 1  # 使った分だけ

    again = Server()
    result = _run(job, budget, again, Contract("ok"))
    assert (result["side"], result["reason"]) == ("contract", "stopped")
    assert again.requests == []


def test_exceeding_the_reservation_switches_without_retry(
    job: ev.Job, budget: b.Budget, tmp_path: Path
) -> None:
    server = Server(_message(_tool("Glob", pattern="*"), output=200_000))
    result = _run(job, budget, server, Contract("ok"))
    assert (result["side"], result["reason"]) == ("contract", "over_reservation")
    assert Decimal(_records(tmp_path)[1]["usd"]) > 8


def test_exceeding_with_a_final_response_does_not_retry(job: ev.Job, budget: b.Budget) -> None:
    text = {"type": "text", "text": "書けない"}
    server, contract = Server(_message(text, stop="end_turn", output=200_000)), Contract("ok")
    result = _run(job, budget, server, contract)
    assert (result["side"], result["reason"]) == ("contract", "over_reservation")
    assert (len(server.requests), contract.calls) == (1, 1)


def test_correct_answer_is_kept_even_if_that_response_exceeds(
    job: ev.Job, budget: b.Budget, tmp_path: Path
) -> None:
    result = _run(job, budget, Server(_message(_write(job), output=200_000)))
    assert (result["status"], result["side"]) == ("ok", "api")
    assert Decimal(_records(tmp_path)[1]["usd"]) > 8


def test_run_is_cut_while_waiting_for_a_response(
    job: ev.Job, budget: b.Budget, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """応答待ちの途中でも打ち切る。遅れて届く正しい評価は使わず、SDK にもやり直させない。"""

    class Slow(Server):
        def __call__(self, request: httpx2.Request) -> httpx2.Response:
            reply = super().__call__(request)
            time.sleep(5)
            return reply

    monkeypatch.setattr(ev, "RUN_SECONDS", 1)
    server = Slow(_message(_write(job)), _message(_write(job)))
    result = _run(job, budget, server, Contract("ok"))
    assert (result["side"], result["reason"]) == ("contract", "api_error")
    assert [launch["note"] for launch in result["launches"][:2]] == ["timeout", "timeout"]
    assert len(server.requests) == 2 and not job.answer.exists()
    settled = [Decimal(r["usd"]) for r in _records(tmp_path) if r["kind"] == "settle"]
    assert settled == [6, 6]


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "end_turn", "a_new_reason"])
def test_other_failures_retry_once_on_the_api(job: ev.Job, budget: b.Budget, stop: str) -> None:
    text = {"type": "text", "text": "書けない"}
    result = _run(job, budget, Server(_message(text, stop=stop), _message(_write(job))))
    assert (result["side"], len(result["launches"])) == ("api", 2)

    contract = Contract("ok")
    server = Server(_message(text, stop=stop), _message(text, stop=stop))
    result = _run(job, budget, server, contract)
    assert (result["side"], result["reason"]) == ("contract", "api_error")
    assert len(server.requests) == 2 and contract.calls == 1


def test_tool_calls_of_a_refused_response_are_not_run(job: ev.Job, budget: b.Budget) -> None:
    server = Server(*(_message(_write(job), stop="refusal") for _ in range(2)))
    assert _run(job, budget, server, Contract("ok"))["side"] == "contract"
    assert not job.answer.exists()


def test_request_error_costs_only_what_was_used(
    job: ev.Job, budget: b.Budget, tmp_path: Path
) -> None:
    server = Server(*(_error(400, "invalid_request_error", "架空の誤り") for _ in range(2)))
    result = _run(job, budget, server, Contract("ok"))
    assert result["reason"] == "api_error"
    assert [row["usd"] for row in _records(tmp_path) if row["kind"] == "settle"] == ["0", "0"]


@pytest.mark.parametrize(
    "broken",
    [
        httpx2.ReadTimeout("架空"),
        _error(500, "api_error"),
        httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='event: error\ndata: {"type":"error","error":{"type":"api_error"}}\n\n',
        ),
    ],
)
def test_unknown_charge_keeps_the_whole_reservation(
    job: ev.Job, budget: b.Budget, tmp_path: Path, broken: Reply
) -> None:
    """使用量を受け取れない失敗は、課金されたか分からないので、1 回につき予約の全額を数える。"""
    retried = [broken] if isinstance(broken, Exception) else []  # SDK が中で 1 回やり直す分
    result = _run(job, budget, Server(broken, *retried, _message(_write(job))))
    assert (result["side"], len(result["launches"])) == ("api", 2)
    settled = [Decimal(r["usd"]) for r in _records(tmp_path) if r["kind"] == "settle"]
    assert settled[0] == 6 * (1 + len(retried)) and settled[1] < 1


@pytest.mark.parametrize("retries", [1, 2])
def test_timeouts_hidden_by_the_sdk_retry_are_added_to_the_known_cost(
    job: ev.Job, budget: b.Budget, tmp_path: Path, retries: int
) -> None:
    """課金の分からない送信 1 回につき、予約の全額を、分かっている額に足す。"""
    server = Server(
        _message(_tool("Glob", pattern="*"), output=100_000),  # 4 ドルを超える
        *(httpx2.ReadTimeout("架空") for _ in range(retries)),
        _message(_write(job)),
        retries=retries,
    )
    [launch] = _run(job, budget, server)["launches"]
    known = Decimal(launch["total_cost_usd"])
    assert 4 < known < 5
    assert Decimal(_records(tmp_path)[1]["usd"]) == known + 6 * retries


def test_response_cut_before_its_final_usage_is_not_recorded_as_exact(
    job: ev.Job, budget: b.Budget, tmp_path: Path
) -> None:
    """最後の使用量が届く前に終わった応答は、出力 1 トークンの実額として記録しない。"""
    whole = _message({"type": "text", "text": "途中"}, output=30_000).text
    cut = httpx2.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text=whole.split("event: message_delta")[0],
    )
    result = _run(job, budget, Server(cut, _message(_write(job))))
    assert (result["side"], len(result["launches"])) == ("api", 2)
    settled = [Decimal(r["usd"]) for r in _records(tmp_path) if r["kind"] == "settle"]
    assert settled[0] >= 6 and settled[1] < 1


@pytest.mark.parametrize("failure", [_error(529, "overloaded_error"), httpx2.ConnectError("架空")])
def test_failure_that_is_never_charged_costs_nothing(
    job: ev.Job, budget: b.Budget, tmp_path: Path, failure: Reply
) -> None:
    """混雑の断り（529）と、つながる前の失敗は、課金されないので数えない。"""
    server = Server(failure, failure, _message(_write(job)), retries=0)
    result = _run(job, budget, server, Contract("ok"))
    assert result["reason"] == "api_error"
    assert [r["usd"] for r in _records(tmp_path) if r["kind"] == "settle"] == ["0", "0"]


def test_accepted_answer_ends_the_run_before_the_remaining_tools(
    job: ev.Job, budget: b.Budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    (job.root / "docs/long.md").write_text("a" * 60 + "b", encoding="utf-8")
    monkeypatch.setattr(ev, "RUN_SECONDS", 1)
    slow = _tool("Grep", pattern="(a+)+$", path="docs/long.md")
    result = _run(job, budget, Server(_message(_write(job), slow)), Contract("ok"))
    assert (result["status"], result["side"]) == ("ok", "api")


def test_failed_settlement_blocks_the_api_until_repaired(
    job: ev.Job, budget: b.Budget, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実額か停止を記録に書けなかったら、次の起動で API を使わない（予約の 6 ドルでは足りない）。"""
    append = b.Budget._append

    def full_disk(self: b.Budget, *rows: Any) -> None:
        if rows[0]["kind"] == "reserve":
            append(self, *rows)
        else:
            raise b.RecordUnreadableError("架空の空き容量不足")

    monkeypatch.setattr(b.Budget, "_append", full_disk)
    result = _run(job, budget, Server(_error(402, "billing_error")), Contract("ok"))
    assert result["reason"] == "billing_error" and "書けなかった" in result["notes"][0]
    monkeypatch.undo()
    again = Server(_message(_write(job)))
    result = _run(job, budget, again, Contract("ok"))
    assert (result["side"], result["reason"]) == ("contract", "record_unreadable")
    assert again.requests == []
    assert b.main(["init", "--folder", str(tmp_path / "budget")]) == 1


def test_crash_keeps_the_reservation(job: ev.Job, budget: b.Budget, tmp_path: Path) -> None:
    class Interrupted(Server):
        def __call__(self, request: httpx2.Request) -> httpx2.Response:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run(job, budget, Interrupted())
    assert Decimal(_records(tmp_path)[-1]["usd"]) == 6


def test_unwritable_record_after_the_run_keeps_the_answer(
    job: ev.Job, budget: b.Budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise b.RecordUnreadableError("架空")

    monkeypatch.setattr(budget, "settle", fail)
    result = _run(job, budget, Server(_message(_write(job))))
    assert result["status"] == "ok" and "書けなかった" in result["notes"][0]


def test_contract_is_retried_once_and_never_returns_to_the_api(
    job: ev.Job, budget: b.Budget
) -> None:
    text = {"type": "text", "text": "x"}
    server = Server(*(_message(text, stop="end_turn") for _ in range(2)))
    contract = Contract("contract_error", "contract_error")
    result = _run(job, budget, server, contract)
    assert (result["status"], contract.calls, len(server.requests)) == ("failed", 2, 2)
    assert result["evaluation"] is None and "人間に" in result["notes"][-1]


# --- 契約側の起動 -------------------------------------------------------------------


def _envelope(**extra: object) -> str:
    raw = {"is_error": False, "subtype": "success", "num_turns": 7, "duration_ms": 5}
    usage = {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 3}
    return json.dumps({**raw, "total_cost_usd": 1.25, "usage": usage, **extra})


@pytest.mark.parametrize(
    ("stdout", "code", "answer", "expected"),
    [
        (_envelope(), 0, GOOD, "ok"),
        (_envelope(), 0, None, "contract_error"),
        (_envelope(), 0, "{}", "contract_error"),
        (_envelope(is_error=True), 0, GOOD, "contract_error"),
        (_envelope(), 1, GOOD, "contract_error"),
        ("壊れた出力", 0, GOOD, "contract_error"),
        ("[]", 0, GOOD, "contract_error"),
    ],
)
def test_contract_run(
    job: ev.Job,
    monkeypatch: pytest.MonkeyPatch,
    stdout: str,
    code: int,
    answer: str | None,
    expected: str,
) -> None:
    seen: dict[str, Any] = {}

    def fake(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.update(kwargs, command=command)
        assert not job.answer.exists()  # 前の起動の答えを、今回の答えと取り違えない
        if answer is not None:
            job.answer.write_text(answer, encoding="utf-8")
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr="")

    job.answer.write_text(GOOD, encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "xhigh")  # ``--effort`` より優先される
    monkeypatch.setattr(subprocess, "run", fake)
    launch = ev.run_contract(job, ev.AnswerCheck(job.eval_dir))
    assert launch.result == expected
    assert "ANTHROPIC_API_KEY" not in seen["env"]
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in seen["env"]
    assert seen["env"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert seen["cwd"] == job.root
    if expected == "ok":
        assert (launch.num_turns, launch.total_cost_usd) == (7, "1.25")


def test_contract_command_matches_the_skill(job: ev.Job) -> None:
    """Skill の起動の命令と、引数が一字も違わない。"""
    guide = ev.REPO_ROOT / ".claude/skills/decision-page/reference/evaluation.md"
    text = guide.read_text(encoding="utf-8")
    block = text.split("claude -p ", 1)[1].split("```", 1)[0]
    written = block.replace("\\\n", " ").replace("<EVAL>", "~/evals/one")
    written = written.replace("<保存先のフォルダ>", "~/pages/one")
    command = [
        "~/evals/one" if part == str(job.eval_dir) else part for part in ev.contract_command(job)
    ]
    quoted = {command[2], *(command[i + 1] for i, p in enumerate(command) if p in _QUOTED)}
    shown = " ".join(f'"{part}"' if part in quoted else part for part in command[2:])
    assert shown == " ".join(written.split())
    # API と同じ深さで起動する。
    assert command[command.index("--effort") + 1] == ev.EFFORT == "medium"


_QUOTED = {"--tools", "--allowedTools", "--disallowedTools"}


# --- 読まない場所 -------------------------------------------------------------------


@pytest.fixture
def files(job: ev.Job) -> ev.Workspace:
    return ev.Workspace(job.root, job.eval_dir, job.pages_dir)


DENIED = [
    "runs/r1/result.md",
    "RUNS/r1/result.md",
    "./docs/../runs/r1/result.md",
    "data/prices.csv",
    "research/ledger.jsonl",
    "Research/LEDGER.JSONL",
    "research/loops/one.md",
    "docs/data/x.md",
    "docs/status/x.md",
    ".claude/worktrees/pr/x.md",
    "../pages/one/draft.json",
    "../evals/one/codex/x.md",
    "../evals/one/sent/items.json",
    "../evals/one/out/evaluation.json",
    "runs/not_there.md",
    "/etc/hosts",
]


@pytest.mark.parametrize("path", DENIED)
def test_denied_paths(files: ev.Workspace, job: ev.Job, path: str) -> None:
    if path in ("RUNS/r1/result.md", "Research/LEDGER.JSONL") and not (job.root / path).exists():
        pytest.skip("大文字と小文字を区別するファイルシステムでは、このパスは無い")
    for text in (path, str(job.root / path)):
        with pytest.raises(ev.DeniedError):
            files.read({"file_path": text})
        with pytest.raises(ev.DeniedError):
            files.grep({"pattern": ".", "path": text})
    assert files.opened == []


def test_links_to_denied_places_are_denied(files: ev.Workspace, job: ev.Job) -> None:
    docs = job.root / "docs"
    (docs / "file.md").symlink_to(job.root / "runs/r1/result.md")
    (docs / "folder").symlink_to(job.root / "data")
    (docs / "outside.md").symlink_to(job.pages_dir / "draft.json")
    (docs / "fine.md").symlink_to(docs / "design/example.md")
    for name in ("file.md", "folder/prices.csv", "outside.md"):
        with pytest.raises(ev.DeniedError):
            files.read({"file_path": f"docs/{name}"})
    assert "needle" in files.read({"file_path": "docs/fine.md"})
    assert "秘密" not in files.grep({"pattern": "."})


def test_search_never_shows_denied_places(files: ev.Workspace) -> None:
    assert files.grep({"pattern": "needle", "files_only": True}).splitlines() == [
        "docs/design/example.md",
        "research/notes.md",
        "src/app/main.py",
    ]
    assert files.glob({"pattern": "**/*.md"}).splitlines() == [
        ".claude/agents/decision-evaluator.md",
        "docs/design/example.md",
        "research/notes.md",
    ]


def test_read_and_search_options(files: ev.Workspace, job: ev.Job) -> None:
    assert files.read({"file_path": "docs/design/example.md", "offset": 2, "limit": 1}) == (
        "2\t目印 needle\n[全部で 3 行。続きは offset=3 で読む]"
    )
    assert files.read({"file_path": str(job.eval_dir / "in/task.md")}) == "1\t架空の依頼"
    assert files.grep({"pattern": "NEEDLE", "ignore_case": True, "glob": "*.{py,txt}"}) == (
        "src/app/main.py:1:needle = 1"
    )
    assert files.grep({"pattern": "目印", "path": "docs/design/example.md", "context": 1}) == (
        "docs/design/example.md:1:一行目\n"
        "docs/design/example.md:2:目印 needle\n"
        "docs/design/example.md:3:三行目"
    )


def test_endless_regex_is_cut(
    files: ev.Workspace, job: ev.Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    (job.root / "docs/long.md").write_text("a" * 60 + "b", encoding="utf-8")
    monkeypatch.setattr(ev, "GREP_SECONDS", 1)
    with pytest.raises(ev.SlowSearchError):
        files.grep({"pattern": "(a+)+$", "path": "docs/long.md"})


def _wait(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(0.01)


def test_search_limit_does_not_cancel_or_extend_the_run_limit() -> None:
    with ev._time_limit(100, ev.RunTimeoutError()):
        with ev._time_limit(30, ev.SlowSearchError()):
            _wait(0.2)
        assert 99 < signal.getitimer(signal.ITIMER_REAL)[0] <= 99.8
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_run_limit_wins_when_it_comes_before_the_search_limit() -> None:
    """外側の期限が先なら、探索の失敗ではなく、実行の打ち切りになる。"""
    started = time.monotonic()
    with pytest.raises(ev.RunTimeoutError), ev._time_limit(1, ev.RunTimeoutError()):
        try:
            with ev._time_limit(30, ev.SlowSearchError()):
                _wait(5)
        except ev.SlowSearchError:
            pytest.fail("内側の失敗として続いた")
    assert time.monotonic() - started < 2


def test_run_cut_during_a_search_does_not_accept_a_later_answer(
    job: ev.Job, budget: b.Budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    (job.root / "docs/long.md").write_text("a" * 60 + "b", encoding="utf-8")
    monkeypatch.setattr(ev, "RUN_SECONDS", 1)
    slow = _tool("Grep", pattern="(a+)+$", path="docs/long.md")
    server = Server(*(_message(slow, _write(job)) for _ in range(2)))
    result = _run(job, budget, server, Contract("ok"))
    assert [launch["note"] for launch in result["launches"][:2]] == ["timeout", "timeout"]
    assert result["side"] == "contract" and not job.answer.exists()


def test_refused_calls_are_reported_and_only_the_answer_is_writable(
    job: ev.Job, budget: b.Budget
) -> None:
    server = Server(
        _message(
            _tool("Read", file_path="runs/r1/result.md"),
            _tool("Write", file_path="docs/design/example.md", content=GOOD),
            _tool("Write", file_path=str(job.eval_dir / "in/evaluation.json"), content=GOOD),
            _tool("Bash", command="ls"),
            _tool("Read", file_path=3),
            _tool("Grep", pattern="("),
        ),
        _message(_write(job)),
    )
    result = _run(job, budget, server)
    assert result["launches"][0]["permission_denials"] == [
        {"tool_name": "Read", "tool_input": {"file_path": "runs/r1/result.md"}},
        {"tool_name": "Write", "tool_input": {"file_path": "docs/design/example.md"}},
        {
            "tool_name": "Write",
            "tool_input": {"file_path": str(job.eval_dir / "in/evaluation.json")},
        },
    ]
    sent = json.dumps(server.bodies[1], ensure_ascii=False)
    assert "秘密" not in sent
    assert all(r["is_error"] for r in server.bodies[1]["messages"][-1]["content"])
    assert (job.root / "docs/design/example.md").read_text("utf-8").startswith("一行目")


# --- API キー -----------------------------------------------------------------------


def test_key_is_read_from_the_keychain_and_never_shown(
    job: ev.Job,
    budget: b.Budget,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commands: list[list[str]] = []

    def fake(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"{FAKE_KEY}\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "other-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.invalid")
    server = Server(
        _error(401, "authentication_error", f"invalid {FAKE_KEY}"), _message(_write(job))
    )
    result = ev.evaluate(job, budget, client_for=server.client, contract=Contract())
    assert result["side"] == "api"
    assert commands[0][:3] == ["/usr/bin/security", "find-generic-password", "-w"]
    assert commands[0][3:] == ["-a", "odyssey", "-s", "odyssey-claude-evaluator"]
    for request in server.requests:
        assert request.url.host == "api.anthropic.com"
        assert FAKE_KEY in "".join(request.headers.values())
        assert "other-key" not in "".join(request.headers.values())
    shown = json.dumps(result) + json.dumps(_records(tmp_path)) + "".join(capsys.readouterr())
    assert FAKE_KEY not in shown


# --- 引数 --------------------------------------------------------------------------


def test_job_refuses_worktrees_and_places_outside_home(job: ev.Job, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError, match="ホームのフォルダ"):
        ev.make_job(job.root, job.eval_dir, outside, job.home)
    (job.root / ".git").write_text("gitdir: x", encoding="utf-8")
    with pytest.raises(ValueError, match="worktree"):
        ev.make_job(job.root, job.eval_dir, job.pages_dir, job.home)
