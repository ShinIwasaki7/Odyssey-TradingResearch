"""要約の書き手の定義（`.claude/agents/knowledge-writer.md`）と起動の手順、発想役の指示文のテスト。

D47 §4.3・§4.5（決定 D47-3・D47-P7）、実装 PR 2。

- 前置き（名前・説明・モデル・ツール）が D47 §4.3 の 3 のとおり
  （ツールは Read・Glob・Grep・Write と、
  検査の 1 コマンドの Bash）。
- 本文に、成績を読まない・渡されたファイルだけ・ネットにつながない・2024 年以降を書かない・
  1 ファイルだけ・検査の 1 コマンドだけの文がある。
- 本文の検査のコマンドが要約集のツールの `check` の形と、Skill `write-knowledge` の起動のコマンドの
  Bash の許可と同じ。書き込みの許可が `research/knowledge/` だけ。
- 発想役の指示文に、エージェント入力用ディレクトリの `knowledge/`
  と、要約を使ったら `inspiration` と `read_scope` に挙げる
  方針がある。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

import yaml

from tools.ops.knowledge import cli
from tools.ops.knowledge.summary import KNOWLEDGE_DIR

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
AGENTS: Final = REPO_ROOT / ".claude" / "agents"
DEFINITION: Final = AGENTS / "knowledge-writer.md"
SKILLS: Final = REPO_ROOT / ".claude" / "skills"
LAUNCH_SKILL: Final = SKILLS / "write-knowledge" / "SKILL.md"

TOOLS: Final = {"Read", "Glob", "Grep", "Write", "Bash"}
CHECK: Final = "uv run python -m tools.ops.knowledge check"
CONSTRAINTS: Final = (
    "成績を読まない",
    "渡された資料のファイルだけから書く",
    "ネットにつながない",
    "2024 年以降の値を書かない・発行が 2023 年以前の資料だけ",
    "書いてよいのは 1 ファイルだけ",
    "コマンドは機械の検査の 1 つだけ",
    "自分の言葉で要約する",
    "勝手に決めない",
    "settings と CLAUDE.md を編集しない",
    "安全・権限の拒否を迂回しない",
)
FORBIDDEN_READS: Final = (
    "`runs/`",
    "`research/loops/`",
    "`research/hypotheses/`",
    "`docs/data/`",
    "`docs/status/`",
    "`data/`",
    "`*.jsonl`",
)
DENIED_READS: Final = {
    "Read(./runs/**)",
    "Read(./data/**)",
    "Read(./research/*.jsonl)",
    "Read(./research/loops/**)",
    "Read(./research/hypotheses/**)",
    "Read(./docs/data/**)",
    "Read(./docs/status/**)",
}
REPORT_LABELS: Final = ("結果:", "要約:", "検査:", "補ったこと:", "気づいたこと:")


def _definition(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    matched = re.match(r"\A---\n(?P<front>.*?)\n---\n(?P<body>.*)\Z", text, re.DOTALL)
    assert matched is not None, f"{path.name} に前置き（--- で囲んだ YAML）が無い"
    front = yaml.safe_load(matched["front"])
    assert isinstance(front, dict)
    return front, matched["body"]


def _launch_skill() -> str:
    return LAUNCH_SKILL.read_text(encoding="utf-8")


def test_front_matter_matches_the_design() -> None:
    front, _ = _definition(DEFINITION)
    assert set(front) == {"name", "description", "model", "tools"}
    assert front["name"] == "knowledge-writer"
    assert "成績を読まない" in str(front["description"])
    assert front["model"] == "opus"
    assert {item.strip() for item in str(front["tools"]).split(",")} == TOOLS


def test_the_definition_states_the_absolute_constraints() -> None:
    _, body = _definition(DEFINITION)
    assert [sentence for sentence in CONSTRAINTS if sentence not in body] == []
    assert [place for place in FORBIDDEN_READS if place not in body] == []


def test_the_definition_names_the_output_the_template_and_the_report() -> None:
    _, body = _definition(DEFINITION)
    assert f"`{KNOWLEDGE_DIR}/<識別子>.md`" in body
    assert f"`{KNOWLEDGE_DIR}/README.md`" in body  # 書式のテンプレート
    assert (
        "`UNCONFIRMED`" in body
    )  # 利用条件が分からなければ未確認と書く（推測で確かめ済みにしない）
    assert "drafted_by: SUMMARY_WRITER" in body
    for section in ("## 要点", "## 仕組み", "## 当てはまらない条件"):
        assert section in body
    assert "3 回まで" in body
    assert "既にあるファイルを上書きしない" in body
    assert [label for label in REPORT_LABELS if label not in body] == []


def test_the_check_command_is_the_knowledge_tool_check(tmp_path: Path) -> None:
    _, body = _definition(DEFINITION)
    assert f"`{CHECK}`" in body
    # `check` はツールの副命令で、要約が 0 本の保存先は合格（終了コード 0）。
    assert cli.main(["--repo", str(tmp_path), "check"]) == 0


def test_model_routing_points_to_the_launch_skill() -> None:
    text = (SKILLS / "model-routing" / "SKILL.md").read_text(encoding="utf-8")
    section = text[text.index("### 1.3 ") : text.index("\n## 2.")]
    assert "`knowledge-writer`" in section and "Skill `write-knowledge`" in section


def test_the_launch_skill_lists_the_writer_and_its_command() -> None:
    front, _ = _definition(DEFINITION)
    section = _launch_skill()
    row = next((line for line in section.splitlines() if "| `knowledge-writer` |" in line), None)
    assert row is not None, "Skill write-knowledge に knowledge-writer の行が無い"
    assert "| Opus |" in row
    assert "--agent knowledge-writer" in section
    assert "--permission-mode dontAsk" in section
    assert "CLAUDE_CODE_DISABLE_CLAUDE_MDS=1" in section
    tools = re.search(r'--tools "(?P<tools>[^"]+)"', section)
    assert tools is not None
    assert set(tools["tools"].split(",")) == {
        item.strip() for item in str(front["tools"]).split(",")
    }
    allowed = re.search(r'--allowedTools "(?P<rules>[^"]+)"', section)
    assert allowed is not None
    assert set(allowed["rules"].split(",")) == {
        "Read(./**)",
        f"Edit(./{KNOWLEDGE_DIR}/**)",
        f"Bash({CHECK})",
    }
    denied = re.search(r'--disallowedTools "(?P<rules>[^"]+)"', section)
    assert denied is not None
    assert set(denied["rules"].split(",")) == DENIED_READS
    assert f"git status --porcelain {KNOWLEDGE_DIR}" in section


def test_the_ideator_reads_the_summaries_and_cites_them() -> None:
    _, body = _definition(AGENTS / "ideator.md")
    assert "| `knowledge/` |" in body
    assert "`inspiration`" in body and "`read_scope`" in body
    assert "knowledge/<要約の識別子>.md" in body
    assert "当てはまらない条件" in body and "`falsification`" in body


def test_only_the_ideator_definition_names_the_knowledge_place() -> None:
    # 分析役・確かめ役・図の書き手のエージェント入力用ディレクトリには写さない（決定 D47-P7）。
    for name in ("analyst", "verifier", "figure-writer"):
        _, body = _definition(AGENTS / f"{name}.md")
        assert "`knowledge/`" not in body
