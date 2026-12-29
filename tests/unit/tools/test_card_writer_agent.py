"""カードの書き手の定義（`.claude/agents/card-writer.md`）と起動の手順の形のテスト。

D30 の実装 PR 6。

- 前置き（名前・説明・モデル・ツール）が D30 §3.1 のとおり（ツールは Read・Glob・Grep・Write と
  Bash）。
- 本文に、成績を読まない・人間の文を一字も変えない・既存の部品だけ・書けないときと問いの
  返し方の文がある。
- 本文の機械の検査のコマンドが、カードのツールの `check` の形と、Skill `write-card` の起動の
  コマンドの Bash の許可と同じ。
- Skill `write-card` の行のモデルと起動のコマンドのツールが定義と同じ。
- 手順の `request` の照らし合わせの 1 行が、人工のカードで一致・不一致を見分ける。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import yaml

from tools.ops.hypothesis_cards import cli
from tools.ops.hypothesis_cards.card import LATEST_SCHEMA_VERSION

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
DEFINITION: Final = REPO_ROOT / ".claude" / "agents" / "card-writer.md"
SKILLS: Final = REPO_ROOT / ".claude" / "skills"
LAUNCH_SKILL: Final = SKILLS / "write-card" / "SKILL.md"

#: D30 §3.1 のツール（Read・Glob・Grep・Write と、`check` の 1 コマンドだけを許す Bash）。
TOOLS: Final = {"Read", "Glob", "Grep", "Write", "Bash"}
#: 書き手が当てる機械の検査（`tools/ops/hypothesis_cards/cli.py` の使い方の形）。
CHECK: Final = "uv run python -m tools.ops.hypothesis_cards check"

#: 絶対の制約（本文に必ず入れる文）。
CONSTRAINTS: Final = (
    "成績を読まない",
    "人間の文を一字も変えずに `request` に写す",
    "既存の部品だけで書く",
    "勝手に決めない",
    "書いてよいのは 1 ファイルだけ",
    "コマンドは機械の検査の 1 つだけ",
    "価格を作らない",
    "2024 年以降と封印データを開かない",
    "取得・AWS・費用・外部への問い合わせをしない",
    "settings と CLAUDE.md を編集しない",
    "安全・権限の拒否を迂回しない",
)
#: 読まない保存先（D30 §3.1 の「書き手が読まないもの」）。
FORBIDDEN_READS: Final = (
    "`runs/`",
    "`research/loops/`",
    "`docs/data/`",
    "`docs/status/progress.md`",
    "`data/`",
    "`*.jsonl`",
    "`configs/strategies/*_v2.yaml` 以降",
)
#: 起動のコマンドで拒否する読み取り（上の保存先のうち作業場所の中にあるもの）。
DENIED_READS: Final = (
    "Read(./runs/**)",
    "Read(./data/**)",
    "Read(./research/*.jsonl)",
    "Read(./research/loops/**)",
    "Read(./docs/data/**)",
    "Read(./docs/status/**)",
)
#: 最後のメッセージの欄（起動した側が読む）。
REPORT_LABELS: Final = ("結果:", "カード:", "検査:", "補ったこと:", "足りない部品:", "問い:")


def _definition() -> tuple[dict[str, Any], str]:
    text = DEFINITION.read_text(encoding="utf-8")
    matched = re.match(r"\A---\n(?P<front>.*?)\n---\n(?P<body>.*)\Z", text, re.DOTALL)
    assert matched is not None, "card-writer.md に前置き（--- で囲んだ YAML）が無い"
    front = yaml.safe_load(matched["front"])
    assert isinstance(front, dict)
    return front, matched["body"]


def _launch_skill() -> str:
    return LAUNCH_SKILL.read_text(encoding="utf-8")


def test_front_matter_matches_the_design() -> None:
    front, _ = _definition()
    assert set(front) == {"name", "description", "model", "tools"}
    assert front["name"] == "card-writer"
    assert isinstance(front["description"], str) and "成績を読まない" in front["description"]
    assert front["model"] == "opus"
    assert {item.strip() for item in str(front["tools"]).split(",")} == TOOLS


def test_the_definition_states_the_absolute_constraints() -> None:
    _, body = _definition()
    assert [sentence for sentence in CONSTRAINTS if sentence not in body] == []
    assert [place for place in FORBIDDEN_READS if place not in body] == []


def test_the_definition_names_the_output_and_the_report() -> None:
    _, body = _definition()
    assert "research/hypotheses/queue/<カードの識別子>.yaml" in body
    assert f"schema_version: {LATEST_SCHEMA_VERSION}" in body
    # 理由の欄と種類の札を書き、人間の文に無い理由は補ったことに挙げる（D47 §3.4、決定 D47-2）。
    assert "`rationale`" in body and "`idea_kind`" in body
    assert "補ったことの一覧に必ず挙げる" in body
    assert "mouth: human" in body
    assert "h-<YYYYMMDD>-<title>" in body
    assert [label for label in REPORT_LABELS if label not in body] == []
    # 書けないとき・あいまいなときはカードを書かない（D30 の書き手の節）。
    assert "## 書けないとき（カードを書かない）" in body
    assert "## あいまいなとき（カードを書かない）" in body
    # 検査は合わせて 3 回まで（D30 の仮置き 2）。補ったことは一覧で返す（仮置き 1）。
    assert "3 回まで" in body
    assert "補ったことの一覧" in body
    # 新しく書くときは既存のカードを上書きしない（Codex 1 巡目）。起動した側も git で確かめる。
    assert "既にあるファイルを上書きしない" in body
    assert "`research/hypotheses/*/<カードの識別子>.yaml`" in body
    assert "git status --porcelain research/hypotheses" in _launch_skill()


def test_the_check_command_is_the_cards_tool_check(tmp_path: Path) -> None:
    _, body = _definition()
    assert f"`{CHECK} research/hypotheses/queue/<カードの識別子>.yaml`" in body
    # `check` はツールの副命令で、カードが無ければ入力の誤り（終了コード 2）を返す。
    assert cli.main(["--repo", str(tmp_path), "check", "missing.yaml"]) == 2


def test_model_routing_points_to_the_launch_skill() -> None:
    text = (SKILLS / "model-routing" / "SKILL.md").read_text(encoding="utf-8")
    section = text[text.index("### 1.2 ") : text.index("### 1.3 ")]
    assert "`card-writer`" in section and "Skill `write-card`" in section


def test_the_launch_skill_lists_the_writer_and_its_command() -> None:
    front, _ = _definition()
    section = _launch_skill()
    row = next((line for line in section.splitlines() if "| `card-writer` |" in line), None)
    assert row is not None, "Skill write-card に card-writer の行が無い"
    assert "| Opus |" in row
    assert "--agent card-writer" in section
    assert "--permission-mode dontAsk" in section
    tools = re.search(r'--tools "(?P<tools>[^"]+)"', section)
    assert tools is not None
    assert set(tools["tools"].split(",")) == {
        item.strip() for item in str(front["tools"]).split(",")
    }
    allowed = re.search(r'--allowedTools "(?P<rules>[^"]+)"', section)
    assert allowed is not None
    assert set(allowed["rules"].split(",")) == {
        "Read(./**)",
        "Edit(./research/hypotheses/queue/**)",
        f"Bash({CHECK}:*)",
    }
    denied = re.search(r'--disallowedTools "(?P<rules>[^"]+)"', section)
    assert denied is not None
    assert set(denied["rules"].split(",")) == set(DENIED_READS)
    assert "CLAUDE_CODE_DISABLE_CLAUDE_MDS=1" in section


def _comparison_code() -> str:
    matched = re.search(r'uv run python -c "(?P<code>[^"]+)"', _launch_skill())
    assert matched is not None, "Skill write-card に request の照らし合わせの 1 行が無い"
    return matched["code"]


def test_the_request_comparison_tells_verbatim_from_edited(tmp_path: Path) -> None:
    # 人工の文と人工のカード（照らし合わせに要る項目だけ）。
    request = tmp_path / "request.txt"
    request.write_text("ポンドドルの1時間足で買う。\n損切りは直近の安値。\n", encoding="utf-8")
    same = tmp_path / "same.yaml"
    same.write_text(
        "request: |\n  ポンドドルの1時間足で買う。\n  損切りは直近の安値。\n", encoding="utf-8"
    )
    edited = tmp_path / "edited.yaml"
    edited.write_text(
        "request: |\n  ポンドドルの一時間足で買う。\n  損切りは直近の安値。\n", encoding="utf-8"
    )
    code = _comparison_code()

    def run(card: Path) -> int:
        return subprocess.run(  # noqa: S603 - テストが自分で組んだ引数だけを渡す
            [sys.executable, "-c", code, str(card), str(request)], check=False
        ).returncode

    assert run(same) == 0
    assert run(edited) == 1


def test_the_missing_parts_are_returned_in_three_lines_each() -> None:
    """足りない部品 1 つにつき「足りない部品」「何に使いたいか」「近い代わり」の 3 行
    （D49 の通知 10、実装 PR 2 の選択 13）。"""
    _, body = _definition()
    for label in ("足りない部品: <何が足りないか>", "何に使いたいか: <1 文>", "近い代わり: <"):
        assert label in body
