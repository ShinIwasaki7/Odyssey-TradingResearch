"""codex_review_poll の単体テスト（gh 呼び出しをモックする）。"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from tools.ops import codex_review_poll as poll

CODEX_USER = {"login": "chatgpt-codex-connector[bot]", "type": "Bot"}

REVIEWS_PAYLOAD = [
    [
        {
            "user": CODEX_USER,
            "submitted_at": "2026-09-18T12:05:00Z",
            "html_url": "https://github.com/o/r/pull/1#pullrequestreview-1",
            "body": "P1 lint-imports contract is missing a layer.\nAlso P2 naming nit.",
        },
        {
            "user": CODEX_USER,
            "submitted_at": "2026-09-18T11:00:00Z",
            "html_url": "https://github.com/o/r/pull/1#pullrequestreview-0",
            "body": "stale review posted before the request",
        },
        {
            "user": {"login": "some-human", "type": "User"},
            "submitted_at": "2026-09-18T12:10:00Z",
            "html_url": "https://github.com/o/r/pull/1#pullrequestreview-2",
            "body": "P0 human comment must be ignored",
        },
    ]
]

ISSUE_COMMENTS_PAYLOAD = [
    [
        {
            "user": CODEX_USER,
            "created_at": "2026-09-18T12:06:00Z",
            "html_url": "https://github.com/o/r/pull/1#issuecomment-9",
            "body": "Didn't find any major issues.",
        }
    ]
]

#: Codex の利用上限の知らせ（本物の 2 通りの書き出し）。
LIMIT_TEXTS = (
    "You have reached your Codex usage limits for code reviews. You can see your limits in the "
    "[Codex usage dashboard](https://example.invalid/usage).",
    "You have reached your Codex usage limits. You can see your limits in the "
    "[Codex usage dashboard](https://example.invalid/usage).",
)

#: Codex の環境の案内（本物の文）。レビューの依頼への返事ではない。
ENVIRONMENT_TEXT = (
    "To use Codex here, [create an environment for this repo]"
    "(https://chatgpt.com/codex/cloud/settings/environments)."
)

#: login に "codex" を含むだけの別アカウント。応答として数えてはならない。
IMPERSONATOR_PAYLOAD = [
    [
        {
            "user": {"login": "not-codex-really", "type": "User"},
            "created_at": "2026-09-18T12:07:00Z",
            "html_url": "https://github.com/o/r/pull/1#issuecomment-10",
            "body": "P0 looks fine to me, ship it",
        },
        {
            "user": {"login": "codex-fan", "type": "User"},
            "created_at": "2026-09-18T12:08:00Z",
            "html_url": "https://github.com/o/r/pull/1#issuecomment-11",
            "body": "drive-by comment",
        },
    ]
]


def _issue_comment(created_at: str, body: str) -> dict[str, Any]:
    return {
        "user": CODEX_USER,
        "created_at": created_at,
        "html_url": "https://github.com/o/r/pull/1#issuecomment-20",
        "body": body,
    }


def _summary(status: str) -> dict[str, Any]:
    """Codex が PR に 1 つ置く「まとめ」のコメント（本物の書き出しと同じ形）。"""
    return _issue_comment(
        "2026-09-18T12:00:20Z",
        "<!-- codex-pull-request-review-summary -->\n"
        f'<!-- codex-review-state:v1 {{"code_review":{{"status":"{status}"}}}} -->\n\n'
        "<details>\n<summary><strong>Codex Review Summary</strong></summary>\n",
    )


#: 指摘が無かったときの返事（まとめとは別の投稿で届く）。
RECEIPT = _issue_comment(
    "2026-09-18T12:09:00Z",
    "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues.\n\n"
    "**Reviewed commit:** `0123456789`\n",
)


def _install_fake_gh(
    monkeypatch: pytest.MonkeyPatch,
    payloads: dict[str, list[Any]],
) -> list[list[str]]:
    """`run_gh` を差し替え、呼ばれた引数を記録する。"""
    calls: list[list[str]] = []

    def fake_run_gh(args: list[str]) -> str:
        calls.append(args)
        if args[0] == "repo":
            return "owner/repo\n"
        path = args[-1]
        for key, payload in payloads.items():
            if path.endswith(key):
                return json.dumps(payload)
        return "[]"

    monkeypatch.setattr(poll, "run_gh", fake_run_gh)
    return calls


def test_collects_codex_items_after_since(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_fake_gh(
        monkeypatch,
        {"/reviews": REVIEWS_PAYLOAD, "/issues/1/comments": ISSUE_COMMENTS_PAYLOAD},
    )

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == 0

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "responded"
    # since より前の review と、codex 以外の author は除外される。
    assert len(result["items"]) == 2

    review, issue_comment = result["items"]
    assert review["channel"] == "review"
    # 同一本文に P1 と P2 があれば、重い方（P1）を採る。
    assert review["priority"] == "P1"
    assert issue_comment["channel"] == "issue_comment"
    assert issue_comment["priority"] is None


def test_accounts_merely_containing_codex_are_not_treated_as_responses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """login に codex を含むだけの別アカウントを応答と誤認しない。

    誤認すると、本物のレビューが届く前に exit 0 してレビュー必須のループが空振りする。
    """
    _install_fake_gh(monkeypatch, {"/issues/1/comments": IMPERSONATOR_PAYLOAD})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_TIMEOUT
    assert json.loads(capsys.readouterr().out)["status"] == "timeout"


def test_codex_login_with_non_bot_account_type_is_rejected() -> None:
    """allowlist の login でも、account type が bot でなければ拒否する。"""
    assert poll.is_codex_author({"user": {"login": "chatgpt-codex-connector[bot]", "type": "Bot"}})
    assert not poll.is_codex_author(
        {"user": {"login": "chatgpt-codex-connector[bot]", "type": "User"}}
    )
    assert not poll.is_codex_author({"user": {"login": "codex", "type": "Bot"}})


def test_times_out_when_codex_does_not_respond(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_fake_gh(monkeypatch, {})

    exit_code = poll.main(
        ["--pr", "7", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_TIMEOUT

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "timeout"
    assert result["pr"] == 7


def test_gh_failure_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing_run_gh(args: list[str]) -> str:
        raise poll.GhError("gh api failed (exit 1): not found")

    monkeypatch.setattr(poll, "run_gh", failing_run_gh)

    exit_code = poll.main(
        ["--pr", "7", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_GH_ERROR
    assert json.loads(capsys.readouterr().out)["status"] == "error"


@pytest.mark.parametrize("status", ["running", "completed", "failed"])
def test_the_summary_comment_alone_is_not_a_response(
    status: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Codex の「まとめ」のコメントだけでは、応答が届いたことにしない（どの状態でも）。

    1 巡目のレビューを始めた直後に「実行中」で投稿されるので、応答と数えると、レビューが届く前に
    exit 0 して待つのをやめてしまう。
    """
    _install_fake_gh(monkeypatch, {"/issues/1/comments": [[_summary(status)]]})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_TIMEOUT
    assert json.loads(capsys.readouterr().out)["status"] == "timeout"


def test_waits_through_the_running_summary_until_the_review_arrives(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """「実行中」のまとめが見えている間は待ち続け、返事が届いたら返事だけを返す。"""
    payloads: dict[str, list[Any]] = {"/issues/1/comments": [[_summary("running")]]}
    _install_fake_gh(monkeypatch, payloads)
    waits: list[float] = []

    def review_arrives(seconds: float) -> None:
        waits.append(seconds)
        assert len(waits) == 1, "返事が届いたのに待ち続けている"
        payloads["/issues/1/comments"] = [[_summary("completed"), RECEIPT]]

    monkeypatch.setattr(time, "sleep", review_arrives)

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--repo", "owner/repo"]
        + ["--interval", "240", "--timeout", "1200"]
    )
    assert exit_code == poll.EXIT_OK
    assert waits == [240]

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "responded"
    assert [item["body"] for item in result["items"]] == [RECEIPT["body"]]


def test_waits_through_the_environment_notice_until_the_review_arrives(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """依頼と返事の間に環境の案内が届いても待ち続け、返事だけを返す。"""
    notice = _issue_comment("2026-09-18T12:00:11Z", ENVIRONMENT_TEXT)
    payloads: dict[str, list[Any]] = {"/issues/1/comments": [[notice]]}
    _install_fake_gh(monkeypatch, payloads)
    waits: list[float] = []

    def review_arrives(seconds: float) -> None:
        waits.append(seconds)
        assert len(waits) == 1, "返事が届いたのに待ち続けている"
        payloads["/issues/1/comments"] = [[notice, RECEIPT]]

    monkeypatch.setattr(time, "sleep", review_arrives)

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--repo", "owner/repo"]
        + ["--interval", "240", "--timeout", "1200"]
    )
    assert exit_code == poll.EXIT_OK
    assert waits == [240]

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "responded"
    assert [item["body"] for item in result["items"]] == [RECEIPT["body"]]


def test_a_usage_limit_notice_next_to_the_environment_notice_is_rate_limited(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """環境の案内が一緒に届いても、レビューの応答と取り違えない。"""
    limited = _issue_comment("2026-09-18T12:00:31Z", LIMIT_TEXTS[0])
    notice = _issue_comment("2026-09-18T12:00:40Z", ENVIRONMENT_TEXT)
    _install_fake_gh(monkeypatch, {"/issues/1/comments": [[limited, notice]]})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_OK

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "rate_limited"
    assert [item["body"] for item in result["items"]] == [LIMIT_TEXTS[0]]


@pytest.mark.parametrize("text", LIMIT_TEXTS)
def test_a_usage_limit_notice_has_its_own_status(
    text: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """利用上限の知らせだけなら `rate_limited`（終了コードは応答ありと同じ 0）。

    知らせの時刻は、代わりのレビューも失敗したときの報告に要るので、`items` に残す。
    """
    limited = _issue_comment("2026-09-18T12:00:31Z", text)
    _install_fake_gh(monkeypatch, {"/issues/1/comments": [[_summary("failed"), limited]]})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_OK

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "rate_limited"
    assert [(item["created_at"], item["body"]) for item in result["items"]] == [
        ("2026-09-18T12:00:31Z", text)
    ]


def test_a_review_next_to_a_usage_limit_notice_is_a_response(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """レビューも届いていれば、読むべき応答がある（知らせも一緒に返す）。"""
    limited = _issue_comment("2026-09-18T12:00:31Z", LIMIT_TEXTS[0])
    _install_fake_gh(monkeypatch, {"/issues/1/comments": [[limited, RECEIPT]]})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_OK

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "responded"
    assert len(result["items"]) == 2


@pytest.mark.parametrize("body", [LIMIT_TEXTS[0], ENVIRONMENT_TEXT, _summary("running")["body"]])
def test_a_review_that_quotes_these_texts_is_still_a_response(
    body: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """まとめと 2 つの知らせは PR のコメントで届く。同じ字で始まるレビューは応答に数える。"""
    review = {**REVIEWS_PAYLOAD[0][0], "body": body}
    _install_fake_gh(monkeypatch, {"/reviews": [[review]]})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_OK
    assert json.loads(capsys.readouterr().out)["status"] == "responded"


#: Codex の失敗の知らせ（本物の書き出し）。レビューの結果ではない。
FAILURE = _issue_comment(
    "2026-09-18T12:00:34Z",
    "Codex Review: Something went wrong. Try again later by commenting “@codex review”.\n\n"
    "```\nFailed to set up container\n```\n",
)


@pytest.mark.parametrize("others", [[], [_summary("failed")]])
def test_a_failure_notice_ends_the_wait(
    others: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """失敗の知らせだけでも、20 分待たずに `responded` で返し、`items` に知らせだけを入れる。"""
    _install_fake_gh(monkeypatch, {"/issues/1/comments": [[*others, FAILURE]]})

    exit_code = poll.main(
        ["--pr", "1", "--since", "2026-09-18T12:00:00Z", "--once", "--repo", "owner/repo"]
    )
    assert exit_code == poll.EXIT_OK
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "responded"
    assert [item["body"] for item in result["items"]] == [FAILURE["body"]]
