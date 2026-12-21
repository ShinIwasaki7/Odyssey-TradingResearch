"""作業役の起動の実物と出力の検査（D25 §5.1・§5.2・§5.6、決定 176・177・237）。

**起動**（`ClaudeWorkers.launch`）:

1. 役の定義（`origin/main` の `.claude/agents/<定義>.md`。PR #200）を読む。無ければ
   `WorkerUnavailable`（実行器は道具の失敗として 1 回やり直して止まる）。
2. 読む束の計画を作り、許可の一覧で確かめる（`bundle.check_plan`）。一覧の外が要れば、何も写さずに
   `BundleOutOfScope`（`SEALED_NEEDED`）。
3. 起動のコマンドを組み立て、許可の一覧（`commands.unlisted_command`。`Runner._spawn` と同じ確かめ）
   に当てる。無ければ起動せずに `CommandNotAllowed`（`COST_RISK`）。
4. 束を写し、束をカレントディレクトリにして、切り離した小さな包み（`Processes.spawn`）で
   `claude -p <起動の文> --agent <定義> --permission-mode dontAsk --output-format json …` を
   起動する。
   道具は `--tools Read,Glob,Grep,Write` に絞り、確認なしで許すのは束の中の読み取り
   `Read(./**)` と `out/` への書き込み `Edit(./out/**)` だけ（D25 §5.2、#200 の仮置き 8。
   書き込みの規則は Claude Code では `Edit(...)` が `Write` にも当たる）。コマンドの実行（Bash）・
   ネットワーク・ほかのエージェントの起動は道具の一覧に無い。MCP の道具も、利用者・手元の
   設定（束の外の読み取りの許可を含みうる）も読まない（`--strict-mcp-config`・
   `--setting-sources project`。本 PR の仮置き G2）。
5. 上限（後追いの PR）: やり取りの回数（`--max-turns`）と壁時計の時間（包みの
   `--timeout-seconds`）を `configs/runner/workers.yaml`（`origin/main` の時点）から読む。自動の
   記憶（MEMORY.md）を読ませない環境変数 `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` と、CLAUDE.md を
   読ませない環境変数 `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`（人間の決定 250）を作業役にだけ足す。
6. 束を写した直後に、束の `out/` の外の全部（`manifest.json`・定義を含む）の一覧とハッシュを束の
   **外**（`runs/runner/workers/<起動の識別子>/bundle_listing.json`）に控える。

**様子と出力の検査**（`poll`。D25 §5.6）: 終わったら、まず束を控えと比べ、次に結果の JSON の
終わり方（成功・誤り・利用上限・回数の上限・時間切れ）を読み、作業役の文の中身は `out/` の
ファイルとして形を検査する（中身の良し悪しは判断しない）。

- 束の `out/` の外が控えと違う（写しが変わった・消えた、ファイルやディレクトリが増えた・消えた。
  束の直下と `.claude/` も見る）→ 境目の破れ（`BOUNDARY_BROKEN`）。終わり方にかかわらず出力を
  使わず、実行器はやり直さずに全体を止める（人間の決定 245）。
- 控えが無い・読めない → 出力なし（`FAILED`。確かめられないので使わない）。
- 回数の上限・時間切れで終わった → 出力なし（`FAILED`。1 回やり直して止まる）。
- `out/` の中にリンク・普通でないファイルがある、大きさが上限を超える → 出力なし。
- 決まったファイルが無い・YAML として読めない・項目と型が合わない → 出力なし。
- 自由文に数字がある（仮置き 6）、変更の提案の静的な検査（D25 §3.9 の (1)〜(4)・(6)・(7)）に
  通らない → 規則の外（`REJECTED`）。
- 決まったファイルのほかのファイルが `out/` にある → 捨てて記録（失敗にしない）。

**分析メモのハッシュ**（決定 237）: 分析役は `memo_sha256` を書かない。実行器が受け取った
`out/analysis_memo.md` から SHA-256 を計算し、`change.yaml` の `memo_sha256` に入れてから
（分析役が書いた値があっても捨てる）変更の提案の検査（`changes.parse_change`。必須の項目）に当てる。

分析メモ・比較表・報告の文は、`runs/experiments/<実験>/v<版>/analysis/` に写す（D25 §2.3。版管理の
外）。実行器は中身を読まない（形と数字の有無だけ）。成績の数値を状態・issue・PR 本文に写さない。

**図の書き手**（D41 §4.5・§4.5.1。役 `figure_writer`、定義 `figure-writer`）: 束は
`bundle.plan_figure_bundle`。道具は上の 4 つに Bash を足し、確認なしで許す規則に束の中の検査の
起動口 `Bash(./bin/check)` の 1 つだけを足す（D41-6。ほかのコマンド・引数つき・つないだコマンドは
人の確認なしの動きなので拒まれる）。出力は `out/figure.yaml`（台本）か `out/question.md`（問い）。
受け取りは、束の境目の確かめ（いまのまま）→ 束の `card.yaml` から計算した `card_sha256` を入れて
（書き手の値は捨てる）機械の検査（`tools.cards.figure_script.check(..., fill_sha=True)`）→ 通れば
`card_sha256` を入れた台本を返す。検査に落ちた・問いを返したときは `REJECTED`（落ちた項目は
`FigureOutput.failures`）。検査が想定外の誤りを不合格の 1 件にまとめたときは、誤りの詳細
（traceback）を作業役の状態の置き場の `check_error.txt` にだけ残す（人に見せる文に入れない）。
台本と図の作成の記録を置くのは実行器（`runner.Runner`・`figure_store`）。
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import has_digit, parse_card
from tools.ops.hypothesis_cards.changes import (
    MISSING_COMPONENT_KEY,
    ChangeRejected,
    accepted_missing_component,
    missing_component_text,
    parse_change,
)
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.generate import select_policy
from tools.ops.hypothesis_cards.queue import card_path
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.bundle import (
    AGENT_OF_ROLE,
    ANALYSIS_DIR,
    FIGURE_CARD,
    FIGURE_CHECK,
    FIGURE_PREVIOUS,
    FIGURE_ROLE,
    MANIFEST,
    OUT_DIR,
    REPORT_TEXT,
    BundlePlan,
    BundleScope,
    bundle_listing,
    check_plan,
    listing_problem,
    plan_bundle,
    plan_figure_bundle,
    write_bundle,
)
from tools.ops.research_runner.commands import unlisted_command
from tools.ops.research_runner.detached import EXIT_TIMED_OUT, TIMED_OUT_FILE
from tools.ops.research_runner.ideas import UNWRITABLE_OUTPUT
from tools.ops.research_runner.ports import (
    ChangeOutput,
    Clock,
    CommandNotAllowed,
    FigureOutput,
    IdeatorOutput,
    Processes,
    ReportOutput,
    VerdictOutput,
    WorkerOutput,
    WorkerPoll,
    WorkerRequest,
    WorkerStatus,
    WorkerUnavailable,
)
from tools.ops.research_runner.reflect import reflect_files
from tools.ops.research_runner.state import format_time, parse_time
from tools.ops.research_runner.store import ObjectStore, VersionDir, VersionStores, version_prefix
from tools.ops.research_runner.workcopy import EXPERIMENTS_PREFIX, sync_tree

# バイト列のハッシュの補助は `tools/ops/runner_ci/model.py` の `sha256_hex` に寄せた
# （D35 の PR 3-4）。元の名前を別名で残す。
from tools.ops.runner_ci.model import sha256_hex as _sha

__all__ = [
    "ALLOWED_TOOLS",
    "AVAILABLE_TOOLS",
    "CHECK_ERROR_FILE",
    "FIGURE_ALLOWED_TOOLS",
    "FIGURE_BUNDLES",
    "FIGURE_DISALLOWED_TOOLS",
    "FIGURE_OUTPUT",
    "FIGURE_QUESTION",
    "FIGURE_TOOLS",
    "ClaudeWorkers",
    "LIMITS_PATH",
    "MAX_FILE_BYTES",
    "MAX_OUT_BYTES",
    "MAX_TURNS_SUBTYPE",
    "OPTIONAL_OUTPUTS",
    "REQUIRED_OUTPUTS",
    "VERDICT_CHECKS",
    "WORKER_ENV",
    "WorkerLimits",
    "ended_by_max_turns",
    "inside_git_worktree",
    "inspect_out",
    "worker_command",
    "worker_limits",
]

#: 作業役に見せる組み込みの道具（D25 §5.2。Bash・ネットワーク・エージェントの起動は無い）。
AVAILABLE_TOOLS: Final = "Read,Glob,Grep,Write"
#: 確認なしで許す道具の規則（束の中の読み取りと `out/` への書き込みだけ。#200 の仮置き 8）。
#: Read の規則は Glob・Grep にも当たり、Edit の規則は Write にも当たる（Claude Code の権限の規則）。
ALLOWED_TOOLS: Final = ("Read(./**)", f"Edit(./{OUT_DIR}/**)")
#: 図の書き手に見せる道具（D41-6: 上の 4 つと、検査の起動口だけを許した Bash）。
FIGURE_TOOLS: Final = f"{AVAILABLE_TOOLS},Bash"
#: 図の書き手に確認なしで許す規則（上の 2 つと、束の中の検査の起動口を引数なしで走らせる 1 つ。
#: D41 §4.5.1 の 2）。
FIGURE_ALLOWED_TOOLS: Final = (*ALLOWED_TOOLS, f"Bash(./{FIGURE_CHECK})")
#: 図の書き手に拒む Bash の規則（人間の決定 2026-12-14「束をリポジトリの外に＋git・gh を拒む」）。
#: 実機の確かめで、人の確認なしの動きでも読むだけの git（`git show HEAD:<パス>` など）が通り、
#: リポジトリの追跡のファイルを読めた。束をリポジトリの外に置いた上で、git と gh を名前でも
#: よくある絶対の場所でも拒み、ほかのプログラムを間に挟む形（`env`・`command`・`xcrun`・
#: シェル）も拒む。拒む規則は許す規則より先に当たる。どれも `./bin/check` の頭に当たらない。
FIGURE_DISALLOWED_TOOLS: Final = tuple(
    f"Bash({name})"
    for program in (
        "git",
        "gh",
        "/usr/bin/git",
        "/usr/local/bin/git",
        "/opt/homebrew/bin/git",
        "/usr/local/bin/gh",
        "/opt/homebrew/bin/gh",
        "env",
        "command",
        "exec",
        "xcrun",
        "sh",
        "bash",
        "zsh",
    )
    for name in (program, f"{program}:*")
)
#: 図の書き手の束の置き場の根（リポジトリの外。人間の決定 2026-12-14。実装 PR 3 の仮置き）。
#: 研究の置き場の作業用の写し（`~/.cache/odyssey-research-store`）とは別の場所。
FIGURE_BUNDLES: Final = Path.home() / ".cache" / "odyssey-runner-bundles"


def inside_git_worktree(path: Path) -> Path | None:
    """`path`（無ければ、ある所まで遡った場所）から上へ、`.git` を持つディレクトリがあればそれ。

    git は作業ディレクトリから上へ `.git` を探してリポジトリを見つけるので、束がその下にあれば、
    読むだけの git がリポジトリの追跡のファイルを読める。リンクも辿った場所で確かめる。
    """
    current = path.expanduser().absolute()
    while not current.exists() and current != current.parent:
        current = current.parent
    current = current.resolve()
    for place in (current, *current.parents):
        if os.path.lexists(place / ".git"):
            return place
    return None


#: 図の書き手の出力（台本・問い。D41 §4.2・§4.5）。
FIGURE_OUTPUT: Final = "figure.yaml"
FIGURE_QUESTION: Final = "question.md"
#: 検査が想定外の誤りを不合格の 1 件にまとめたときの誤りの詳細（作業役の状態の置き場。束の外）。
CHECK_ERROR_FILE: Final = "check_error.txt"
#: 役ごとの `out/` の決まったファイル（D25 §5.1 の表。発想役は `cards/` の下の 0〜3 枚。図の書き手は
#: 台本か問いのどちらか（`OPTIONAL_OUTPUTS`）で、`_output` が確かめる）。
REQUIRED_OUTPUTS: Final[Mapping[str, tuple[str, ...]]] = {
    "ideator": (),
    "analyst_change": ("analysis_memo.md", "change.yaml"),
    "analyst_report": ("comparison.md", REPORT_TEXT),
    "verifier": ("verdict.yaml",),
    FIGURE_ROLE: (),
}
#: 役ごとの、あれば受け取る `out/` のファイル（無くても検査の段では落とさない）。
OPTIONAL_OUTPUTS: Final[Mapping[str, tuple[str, ...]]] = {
    FIGURE_ROLE: (FIGURE_OUTPUT, FIGURE_QUESTION),
    # 発想役の書けない種類のファイル（D47 §5.4・§9 の出力の検査の行。形は実行器が受け取りで見る）。
    "ideator": (UNWRITABLE_OUTPUT,),
}
#: 大きさの上限（本 PR の仮置き G3）: 1 つのファイル・`out/` の合計・ファイルの数。
MAX_FILE_BYTES: Final = 1024 * 1024
MAX_OUT_BYTES: Final = 4 * 1024 * 1024
MAX_OUT_FILES: Final = 32
#: 確かめ役の 4 項目と、`FAIL` のときの理由の識別子（#200 の仮置き 6。決定 240 でこのまま）。
VERDICT_CHECKS: Final[Mapping[str, str]] = {
    "reason_from_memo": "REASON_NOT_FROM_MEMO",
    "content_matches_reason": "CONTENT_NOT_MATCHING_REASON",
    "prediction_before_change": "PREDICTION_OR_RESULT_PLACE_MISSING",
    "no_digits_in_report_text": "DIGITS_IN_REPORT_TEXT",
}
_CARD_FILE: Final = re.compile(r"cards/([a-z0-9][a-z0-9-]{0,63})\.yaml")
_DECISIONS: Final = frozenset({"CHANGE", "FINISH", "AMBIGUOUS"})
#: 起動の直後、包みが PID を書くまでの猶予（実行器の `LAUNCH_GRACE` と同じ長さ）。
LAUNCH_GRACE: Final = timedelta(minutes=10)
#: 利用上限の応答の見分け（結果の JSON が誤りで終わり、文にこの語があるとき。本 PR の仮置き G5）。
_USAGE_LIMIT: Final = re.compile(
    r"usage limit|rate limit|limit reached|limit will reset|out of extra usage|"
    r"5-hour limit|weekly limit|session limit",
    re.IGNORECASE,
)
_LOG_READ_BYTES: Final = 1024 * 1024
#: 束の外に控える束の一覧（作業役の状態の置き場の中）。
LISTING_FILE: Final = "bundle_listing.json"
#: 作業役の上限の設定（`origin/main` の時点。後追いの PR の仮置き H4・H5）。
LIMITS_PATH: Final = "configs/runner/workers.yaml"
#: 作業役にだけ足す環境変数（後追いの PR の仮置き H6）。
#:
#: - 自動の記憶（MEMORY.md）を読ませない。公式の文書（env-vars）: 「Set to `1` to disable auto
#:   memory ... When disabled, Claude does not create or load auto memory files」。sub-agents の
#:   文書: 自動の記憶を切っても定義の `memory` の項目が効かなくなるだけで、エージェントは起動する。
#: - CLAUDE.md を読ませない（人間の決定 250「読ませない設定を入れる（推奨）」）。公式の文書
#:   （env-vars）: 「prevent loading any CLAUDE.md memory files into context, including user,
#:   project, and auto memory files」。束の上のリポジトリの根の CLAUDE.md・利用者の CLAUDE.md が
#:   作業役の文脈に入らない。`--agent` の定義が読み込まれ続け、守りが効くことは実機の確かめ
#:   （人間の決定 249。実機の確かめの道具 `probe` の 2 回目）で確かめた。
WORKER_ENV: Final[Mapping[str, str]] = {
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
}
#: やり取りの回数の上限（`--max-turns`）で終わったときの結果の JSON の `subtype`（仮置き H7）。
MAX_TURNS_SUBTYPE: Final = "error_max_turns"
#: 上限の既定の値（設定のファイルが無いとき。仮置き H4・H5。根拠は設定のファイルの注記）。
DEFAULT_MAX_TURNS: Final = 100
DEFAULT_TIMEOUT_MINUTES: Final = 60


@dataclass(frozen=True, slots=True)
class WorkerLimits:
    """作業役 1 回の上限（やり取りの回数と壁時計の時間）。"""

    max_turns: int = DEFAULT_MAX_TURNS
    timeout_minutes: int = DEFAULT_TIMEOUT_MINUTES


_LIMIT_RANGES: Final = {"max_turns": (1, 500), "timeout_minutes": (1, 24 * 60)}


def worker_limits(view: RepoView) -> WorkerLimits:
    """`configs/runner/workers.yaml` の上限（無ければ既定の値）。形が違えば `ToolFailure`。"""
    raw = view.read(LIMITS_PATH)
    if raw is None:
        return WorkerLimits()
    try:
        data = load_yaml_mapping(Path(LIMITS_PATH), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{LIMITS_PATH} を読めない: {exc}") from exc
    if set(data) != {"schema_version", *_LIMIT_RANGES} or data["schema_version"] != 1:
        raise ToolFailure(f"{LIMITS_PATH} の項目が違う")
    values: dict[str, int] = {}
    for key, (low, high) in _LIMIT_RANGES.items():
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ToolFailure(f"{LIMITS_PATH} の {key} が {low}〜{high} の整数でない")
        values[key] = value
    return WorkerLimits(**values)


def ended_by_max_turns(envelope: object) -> bool:
    """結果の JSON が、やり取りの回数の上限（`--max-turns`）で終わったことを示すか。

    実行器の様子の検査（`ClaudeWorkers.poll`）と実機の確かめの道具（`probe`）が同じ見分けを使う。
    """
    return isinstance(envelope, dict) and envelope.get("subtype") == MAX_TURNS_SUBTYPE


def worker_command(
    program: str,
    agent: str,
    prompt: str,
    *,
    max_turns: int = DEFAULT_MAX_TURNS,
    tools: str = AVAILABLE_TOOLS,
    allowed: tuple[str, ...] = ALLOWED_TOOLS,
    disallowed: tuple[str, ...] = (),
) -> list[str]:
    """作業役の起動のコマンド（D25 §5.1 の形。`tools/ops/claude_review.py` の前例）。

    `--max-turns` は公式の文書（cli-reference）の「Limit the number of agentic turns (print mode
    only)」。`claude --help` の一覧には出ないが、実行ファイルに `--max-turns <turns>` がある。
    `tools`・`allowed`・`disallowed` を変えるのは図の書き手だけ（`FIGURE_TOOLS`・
    `FIGURE_ALLOWED_TOOLS`・`FIGURE_DISALLOWED_TOOLS`。D41-6、人間の決定 2026-12-14）。ほかの役の
    コマンドは変えない（`--disallowedTools` を付けない）。
    """
    deny = ["--disallowedTools", ",".join(disallowed)] if disallowed else []
    return [
        program,
        "-p",
        prompt,
        "--agent",
        agent,
        "--permission-mode",
        "dontAsk",
        "--output-format",
        "json",
        "--no-session-persistence",
        # 利用者・手元の設定（`~/.claude/settings.json` の束の外の読み取りの許可・追加の
        # ディレクトリなど）を読まない。束の中の `.claude/`（定義）だけを読む（仮置き G2）。
        "--setting-sources",
        "project",
        "--strict-mcp-config",
        "--tools",
        tools,
        "--allowedTools",
        ",".join(allowed),
        *deny,
        "--max-turns",
        str(int(max_turns)),
    ]


def worker_prompt(request: WorkerRequest, *, now: str) -> str:
    """起動の文（#200 の仮置き 3 の渡すもの。成績の数値を含まない）。"""
    extra = dict(request.extra)
    if request.role == "ideator":
        capacity = extra.get("capacity", "")
        # 種類ごとの数と直近の並び（D47 §5.3 の 3 の (a)。実行器が起動の前に main から作った文）。
        kinds = extra.get("kinds", "")
        return (
            f"発想役として、束の rules/ の書式でカードを out/cards/ に書く。"
            f"書けるカードの枚数の上限（capacity）: {capacity}。いまの UTC の時刻: {now}。"
            f"{kinds}"
            "終わったら最後のメッセージを DONE か NO_CARD の 1 語にする。"
        )
    card = request.card_id or ""
    version = request.version or 0
    if request.role == FIGURE_ROLE:
        text = (
            f"図の書き手として、束の {FIGURE_CARD} のカード {card} の規則の模式図の台本を "
            f"out/{FIGURE_OUTPUT} に 1 つ書く（書き方は rules/figure_script_guide.md）。"
            f"書いたら ./{FIGURE_CHECK} で検査し、落ちた項目を直してから終える（card_sha256 は"
            "書かない）。"
        )
        if extra.get("previous"):
            text += f"これは 2 回目の試み。1 回目の失敗の中身は {FIGURE_PREVIOUS} にある。"
        return text + (
            f"規則の読み方が割れるときは台本を書かずに out/{FIGURE_QUESTION} に問いを書く。"
            "終わったら最後のメッセージを DONE か QUESTION の 1 語にする。"
        )
    if request.role == "analyst_change":
        text = (
            f"段: analyst_change（段 5）。カード: {card}。結果を読んだ版: {version}。"
            "out/analysis_memo.md と out/change.yaml を書く（memo_sha256 は書かない）。"
        )
        note = extra.get("note")
        if note:
            text += f"止まった後の起動し直し: {note}（前の変更の提案は records/ にある）。"
        return text + "終わったら最後のメッセージを DONE の 1 語にする。"
    if request.role == "analyst_report":
        return (
            f"段: analyst_report（段 7）。カード: {card}。最後の版: {version}。"
            "out/comparison.md と out/report_text.yaml を書く。"
            "終わったら最後のメッセージを DONE の 1 語にする。"
        )
    return (
        f"確かめ役として、カード {card} の最後の版 {version} までの説明のつながりを確かめ、"
        "out/verdict.yaml を書く。終わったら最後のメッセージを DONE の 1 語にする。"
    )


# --- out/ の検査 ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Inspection:
    """`out/` の検査の結果（`problem` があれば出力なし）。"""

    files: Mapping[str, bytes]
    discarded: tuple[str, ...] = ()
    problem: str | None = None


def load_listing(state: Path) -> dict[str, Any] | None:
    """束の外に控えた束の一覧（無い・読めない・形が違えば `None`）。"""
    try:
        data = json.loads((state / LISTING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def inspect_out(bundle: Path, role: str) -> Inspection:
    """束の `out/` の形を検査する（D25 §5.6。中身の良し悪しは判断しない）。

    `out/` の外（写し・`manifest.json`・定義・束の直下と `.claude/`）は、この前に束の外の控えと
    比べてある（`bundle.listing_problem`。違えば境目の破れ）。
    """
    out = bundle / OUT_DIR
    try:
        if not stat.S_ISDIR(os.lstat(out).st_mode):
            return Inspection({}, problem="out/ がディレクトリでない")
    except OSError:
        return Inspection({}, problem="out/ が無い")
    found: dict[str, Path] = {}
    total = 0
    for root, dirs, names in os.walk(out, followlinks=False):
        for name in [*dirs, *names]:
            full = Path(root) / name
            relative = full.relative_to(out).as_posix()
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                return Inspection({}, problem=f"out/ の中にリンク: {relative}")
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                return Inspection({}, problem=f"out/ の中に普通でないファイル: {relative}")
            size = os.lstat(full).st_size
            total += size
            if size > MAX_FILE_BYTES:
                return Inspection({}, problem=f"大きすぎるファイル: {relative}")
            found[relative] = full
    if total > MAX_OUT_BYTES or len(found) > MAX_OUT_FILES:
        return Inspection({}, problem="out/ の合計が上限を超える")
    wanted = set(REQUIRED_OUTPUTS[role])
    optional = set(OPTIONAL_OUTPUTS.get(role, ()))
    kept: dict[str, bytes] = {}
    discarded: list[str] = []
    for relative, full in sorted(found.items()):
        if (
            relative in wanted
            or relative in optional
            or (role == "ideator" and _CARD_FILE.fullmatch(relative))
        ):
            kept[relative] = full.read_bytes()
        else:
            discarded.append(relative)
    missing = sorted(wanted - set(kept))
    if missing:
        return Inspection({}, tuple(discarded), problem=f"決まったファイルが無い: {missing}")
    return Inspection(kept, tuple(discarded))


def _yaml(raw: bytes, name: str) -> dict[str, Any] | None:
    try:
        return load_yaml_mapping(Path(name), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError):
        return None


def _text(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def with_memo_sha256(raw_change: bytes, memo: bytes) -> bytes | None:
    """変更の提案に、実行器が分析メモから計算した `memo_sha256` を入れる（決定 237）。

    分析役が書いた `memo_sha256` は捨てる（使わない）。読めない・mapping でないなら `None`。

    `AMBIGUOUS` の提案の足りない部品の文（`missing_component`）は、受け取れない値なら書き直す前に
    外し、受け取れる文は空白をまとめた文にする（`.nan`・日付など文字列でない値で書き直しが失敗し、
    提案全体が読めなくならないように。文だけを捨てて同じ止まりにする。D49 §5.5 の 3・PR2-P11、
    PR #525 の Codex 3 巡目）。`CHANGE`・`FINISH` の提案の同じ欄は触らない（書式に無い項目の扱いの
    まま）。
    """
    data = _yaml(raw_change, "change.yaml")
    if data is None:
        return None
    data.pop("memo_sha256", None)
    if data.get("decision") == "AMBIGUOUS" and MISSING_COMPONENT_KEY in data:
        text = missing_component_text(data.get("reason_id"), data[MISSING_COMPONENT_KEY])
        if text is None:
            del data[MISSING_COMPONENT_KEY]
        else:
            data[MISSING_COMPONENT_KEY] = text
    data["memo_sha256"] = _sha(memo)
    try:
        return dump_document(data)
    except ToolFailure:
        return None


#: 台本の最上位の項目の並び（書き直した台本で `card_sha256` を `card` の次に置く）。
_SCRIPT_ORDER: Final = ("schema_version", "card", "card_sha256", "figures")


def with_card_sha256(raw_script: bytes, sha: str) -> bytes | None:
    """台本に、実行器がカードから計算した `card_sha256` を入れる（D41 §4.2・§4.5）。

    図の書き手が書いた `card_sha256` は捨てる（分析メモの `memo_sha256` と同じ扱い）。読めない・
    mapping でない・書き直せないなら `None`。
    """
    data = _yaml(raw_script, FIGURE_OUTPUT)
    if data is None:
        return None
    data["card_sha256"] = sha
    ordered: dict[str, Any] = {key: data[key] for key in _SCRIPT_ORDER if key in data}
    ordered.update({key: value for key, value in data.items() if key not in ordered})
    try:
        return dump_document(ordered)
    except ToolFailure:
        return None


def _verdict_word(value: object) -> bool:
    return isinstance(value, str) and value in {"PASS", "FAIL"}


def verdict_of(raw: bytes, card_id: str) -> VerdictOutput | None:
    """確かめ役の判定ファイル（#200 の仮置き 6 の書式）。形が合わなければ `None`（出力なし）。"""
    data = _yaml(raw, "verdict.yaml")
    if data is None or set(data) != {"schema_version", "card", "result", "checks", "reasons"}:
        return None
    if data["schema_version"] != 1 or isinstance(data["schema_version"], bool):
        return None
    checks = data["checks"]
    reasons = data["reasons"]
    # 値の型を先に確かめる（リストなどを集合の判定に渡すと例外になる。Codex 1 巡目の指摘）。
    if data["card"] != card_id or not _verdict_word(data["result"]):
        return None
    if not isinstance(checks, dict) or set(checks) != set(VERDICT_CHECKS):
        return None
    if not all(_verdict_word(value) for value in checks.values()):
        return None
    if not isinstance(reasons, list) or not all(isinstance(item, str) for item in reasons):
        return None
    failed = {VERDICT_CHECKS[name] for name, value in checks.items() if value == "FAIL"}
    passed = not failed
    # 合否と理由がそろっている（全部 PASS なら PASS で理由は空、FAIL なら FAIL の項目の理由だけ）。
    if (
        (data["result"] == "PASS") != passed
        or set(reasons) != failed
        or len(set(reasons)) != len(reasons)
    ):
        return None
    return VerdictOutput(passed=passed, reasons=tuple(sorted(reasons)))


@dataclass(frozen=True, slots=True)
class _Report:
    prediction: str
    reasons: tuple[str, ...]
    contents: tuple[str, ...]


def _report_text(raw: bytes, card_id: str) -> _Report | None:
    data = _yaml(raw, REPORT_TEXT)
    keys = {"schema_version", "card", "prediction", "change_reasons", "change_contents"}
    if data is None or set(data) != keys:
        return None
    if data["schema_version"] != 1 or isinstance(data["schema_version"], bool):
        return None
    if data["card"] != card_id:
        return None
    prediction = data["prediction"]
    if not isinstance(prediction, str) or not prediction.strip():
        return None
    lists = []
    for key in ("change_reasons", "change_contents"):
        value = data[key]
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            return None
        lists.append(tuple(value))
    return _Report(prediction, lists[0], lists[1])


# --- 実物 ---------------------------------------------------------------------------------


@dataclass
class ClaudeWorkers:
    """作業役の口の実物。`repo` は人間の主の作業木（`runs/` の根）、`view` は `origin/main` の時点。

    束は `runs/runner/bundles/<起動の識別子>/`、包みの状態（PID・終了コード・結果の JSON）は束の
    外の `runs/runner/workers/<起動の識別子>/` に置く（作業役から見えない）。

    図の書き手の束だけは、リポジトリの外の `figure_bundles/<起動の識別子>/`（既定
    `~/.cache/odyssey-runner-bundles/`）に置く（人間の決定 2026-12-14。図の書き手は Bash を使え、
    束がリポジトリの中にあると読むだけの git で追跡のファイルを読めるため）。起動の前に、その
    場所が git の作業木の中でないことを確かめ、中なら起動しない（道具の失敗 `ToolFailure`）。
    ほかの役（Bash を持たない）の束は今のまま `runs/` の下に置く（実装 PR 3 の仮置き）。
    """

    repo: Path
    view: Callable[[], RepoView]
    procs: Processes
    clock: Clock
    odyssey: tuple[str, ...] = ("uv", "run", "--frozen", "odyssey-fx")
    program: str = "claude"
    #: 研究ポリシーの現行の版のファイル（登録簿の用途 `STANDARD` の最大の版。仮置き 10）。
    policy_path: Callable[[RepoView], str] = field(default=lambda view: select_policy(view).path)
    #: 版のディレクトリの置き場の選び方（`None` は `repo` の手元のディレクトリだけ。D37 §5.3）。
    stores: VersionStores | None = None
    #: 図の書き手の束の置き場の根（リポジトリの外。試験だけが変える）。
    figure_bundles: Path = FIGURE_BUNDLES

    @property
    def runs(self) -> Path:
        return self.repo / "runs"

    def _remote(self, card_id: str | None) -> ObjectStore | None:
        """カードの版のディレクトリの置き場が手元でなければ、その置き場（D37 §5.3.1）。"""
        if self.stores is None or self.stores.remote is None:
            return None
        store = self.stores.for_card(card_id)
        return None if store.local_root() is not None else store

    def _workcopy_runs(self, prefix: str) -> Path:
        """研究の置き場の作業用の写しを新しくして、その `runs/` の根を返す（D37 §5.3.4）。"""
        remote = None if self.stores is None else self.stores.remote
        root = None if self.stores is None else self.stores.workcopy_root
        if remote is None or root is None:
            raise ToolFailure("研究の置き場の作業用の写しの根が決まっていない")
        sync_tree(remote, prefix, root, now=self.clock.now)
        return root / "runs"

    def _bundle_runs(self, request: WorkerRequest, experiment: str | None) -> tuple[Path, ...]:
        """読む束の `runs/` の根（先頭が正）。手元だけならいまと同じ 1 つ。

        AWS のカードは、そのカードの版のディレクトリの作業用の写し。発想役（全部の実験）は、手元
        の根と研究の置き場の写しの根の 2 つ（同じ実験は先の根が正。読む束の中身・読める範囲・確かめ
        は変えない。D37 §5.3.4）。
        """
        if request.role == "ideator":
            if self.stores is None or self.stores.remote is None:
                return (self.runs,)
            return (self.runs, self._workcopy_runs(EXPERIMENTS_PREFIX))
        if self._remote(request.card_id) is None or not experiment:
            return (self.runs,)
        return (self._workcopy_runs(f"{EXPERIMENTS_PREFIX}/{experiment}"),)

    def _launch_id(self, request: WorkerRequest) -> str:
        return (
            f"{request.card_id or 'ideator'}--{request.role}"
            f"--v{request.version or 0}--a{request.attempt}"
        )

    def bundle_dir(self, request: WorkerRequest) -> Path:
        """束の置き場（起動・様子・境目の確かめ・受け取りのすべてがここを使う）。"""
        if request.role == FIGURE_ROLE:
            return self.figure_bundles / self._launch_id(request)
        return self.runs / "runner" / "bundles" / self._launch_id(request)

    def _check_outside_repo(self, bundle: Path) -> None:
        """図の書き手の束が git の作業木の外にあることを確かめる（中なら `ToolFailure`）。"""
        found = inside_git_worktree(bundle)
        if found is not None:
            raise ToolFailure(f"図の書き手の束の置き場が git の作業木の中にある: {found}")

    def state_dir(self, request: WorkerRequest) -> Path:
        return self.runs / "runner" / "workers" / self._launch_id(request)

    def _plan_path(self, request: WorkerRequest) -> Path:
        """出力を研究の置き場に反映する計画の置き場（`runs/runner/state/cloud/reflect/`）。"""
        reflect = self.runs / "runner" / "state" / "cloud" / "reflect"
        return reflect / f"{self._launch_id(request)}.json"

    def discard_reflect_plan(self, request: WorkerRequest) -> None:
        """反映の計画を捨てる（D37 §5.3.6 の A。束と出力は残す）。"""
        try:
            self._plan_path(request).unlink(missing_ok=True)
        except OSError as exc:
            raise ToolFailure(f"反映の計画を捨てられない: {exc}") from exc

    def _scope(self, view: RepoView, request: WorkerRequest) -> BundleScope:
        if request.role == "ideator":
            return BundleScope(role="ideator")
        if request.role == FIGURE_ROLE:
            # 図の書き手は版を持たない（カード 1 枚の台本。D41 §4.2）。
            if request.card_id is None:
                raise WorkerUnavailable("図の書き手にカードが無い")
            return BundleScope(role=FIGURE_ROLE, card_id=request.card_id)
        card_id = request.card_id
        if card_id is None or request.version is None or request.version < 1:
            raise WorkerUnavailable(f"作業役 {request.role} にカードと版が無い")
        raw = None
        for place in ("taken", "done", "queue"):
            try:
                raw = view.read(card_path(place, card_id))
            except ValueError:
                raw = None
            if raw is not None:
                break
        if raw is None:
            raise WorkerUnavailable(f"カード {card_id} が origin/main に無い")
        experiment = parse_card(raw).experiment_id
        return BundleScope(
            role=request.role,
            card_id=card_id,
            experiment=experiment,
            versions=tuple(range(1, request.version + 1)),
        )

    def _plan(self, view: RepoView, request: WorkerRequest, scope: BundleScope) -> BundlePlan:
        """役ごとの読む束の計画（図の書き手は `plan_figure_bundle`。D41 仮置き 22）。"""
        if request.role == FIGURE_ROLE:
            previous = dict(request.extra).get("previous") or None
            return plan_figure_bundle(scope, view=view, previous=previous)
        policy = self.policy_path(view)
        roots = self._bundle_runs(request, scope.experiment)
        return plan_bundle(scope, view=view, runs=roots[0], policy_path=policy, more_runs=roots[1:])

    def launch(self, request: WorkerRequest) -> None:
        agent = AGENT_OF_ROLE.get(request.role)
        if agent is None:
            raise WorkerUnavailable(f"役 {request.role} の定義が無い")
        try:
            view = self.view()
            definition = view.read(f".claude/agents/{agent}.md")
            if definition is None:
                raise WorkerUnavailable(f"定義 .claude/agents/{agent}.md が origin/main に無い")
            scope = self._scope(view, request)
            plan = self._plan(view, request, scope)
        except (ToolFailure, ValueError) as exc:
            raise WorkerUnavailable(f"束を作れない: {exc}") from exc
        check_plan(plan)  # 一覧の外が要れば、写す前に `BundleOutOfScope`
        try:
            limits = worker_limits(view)
        except ToolFailure as exc:
            raise WorkerUnavailable(f"作業役の上限を読めない: {exc}") from exc
        now = format_time(self.clock.now())
        figure = request.role == FIGURE_ROLE
        command = worker_command(
            self.program,
            agent,
            worker_prompt(request, now=now),
            max_turns=limits.max_turns,
            tools=FIGURE_TOOLS if figure else AVAILABLE_TOOLS,
            allowed=FIGURE_ALLOWED_TOOLS if figure else ALLOWED_TOOLS,
            disallowed=FIGURE_DISALLOWED_TOOLS if figure else (),
        )
        unlisted = unlisted_command(command, self.odyssey)
        if unlisted is not None:
            raise CommandNotAllowed(unlisted)
        bundle = self.bundle_dir(request)
        state = self.state_dir(request)
        if figure:
            # 何も写す前に確かめる（中なら道具の失敗。カードの図の作成の失敗には数えない）。
            self._check_outside_repo(bundle)
        try:
            write_bundle(plan, target=bundle, agent=agent, definition=definition)
            if os.path.lexists(state):
                if stat.S_ISLNK(os.lstat(state).st_mode):
                    raise ToolFailure("作業役の状態の置き場がリンク")
                for child in state.iterdir():
                    child.unlink()
            state.mkdir(parents=True, exist_ok=True)
            # 束の一覧とハッシュを束の外に控える（作業役は束の外に書けない。比べる元を作業役が
            # 書き換えられる束の中の `manifest.json` にしない）。
            (state / LISTING_FILE).write_text(
                json.dumps(bundle_listing(bundle), ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8",
            )
            (state / "request.json").write_text(
                json.dumps(
                    {
                        "role": request.role,
                        "attempt": request.attempt,
                        "card": request.card_id,
                        "version": request.version,
                        "experiment": scope.experiment,
                        "launched_at": now,
                        "max_turns": limits.max_turns,
                        "timeout_minutes": limits.timeout_minutes,
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
        except (OSError, ToolFailure) as exc:
            raise WorkerUnavailable(f"束を写せない: {exc}") from exc
        self.procs.spawn(
            command,
            cwd=bundle,
            state_dir=state,
            env=dict(WORKER_ENV),
            timeout_seconds=limits.timeout_minutes * 60,
        )

    # --- 様子 ---------------------------------------------------------------------------

    def _read(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None

    def poll(self, request: WorkerRequest) -> WorkerPoll:
        state = self.state_dir(request)
        meta_text = self._read(state / "request.json")
        if meta_text is None:
            return WorkerPoll(WorkerStatus.LOST)
        try:
            meta = json.loads(meta_text)
        except ValueError:
            return WorkerPoll(WorkerStatus.LOST)
        bundle = self.bundle_dir(request)
        code_text = self._read(state / "exit_code.txt")
        if code_text is None:
            pid_text = self._read(state / "pid.txt")
            if pid_text is not None and pid_text.isdigit():
                alive = self.procs.alive(int(pid_text))
            else:
                launched = parse_time(str(meta.get("launched_at")))
                alive = self.clock.now() - launched < LAUNCH_GRACE
            if alive:
                return WorkerPoll(WorkerStatus.RUNNING)
            # 結果なしで消えた作業役も、やり直す前に束を控えと比べる（やり直しで束を作り直すと、
            # 破れの形跡が消える）。
            return self._boundary(state, bundle) or WorkerPoll(WorkerStatus.LOST)
        broken = self._boundary(state, bundle)
        if broken is not None:
            return broken  # 終わり方（誤り・上限）にかかわらず、出力を使わずに全体の停止
        if load_listing(state) is None:
            return WorkerPoll(WorkerStatus.FAILED, reason="束の一覧の控えが無い（確かめられない）")
        try:
            code = int(code_text)
        except ValueError:
            return WorkerPoll(WorkerStatus.FAILED, reason="終了コードを読めない")
        if code == EXIT_TIMED_OUT and os.path.lexists(state / TIMED_OUT_FILE):
            minutes = meta.get("timeout_minutes")
            return WorkerPoll(WorkerStatus.FAILED, reason=f"時間切れ（上限 {minutes} 分）")
        ended = self._ending(state / "output.log", code)
        if ended is not None:
            return ended
        inspection = inspect_out(bundle, request.role)
        self._record(state, inspection)
        if inspection.problem is not None:
            return WorkerPoll(WorkerStatus.FAILED, reason=inspection.problem)
        try:
            return self._output(request, meta, inspection)
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            # 作業役の出力の形の想定外（型の違う値など）は、実行器を止めずに出力なしにする
            # （D25 §5.6。1 回やり直して止まる）。
            return WorkerPoll(
                WorkerStatus.FAILED, reason=f"出力の形が合わない: {type(exc).__name__}"
            )

    def _boundary(self, state: Path, bundle: Path) -> WorkerPoll | None:
        """束の `out/` の外が控えと違えば境目の破れ（控えが無ければ比べない）。"""
        listing = load_listing(state)
        if listing is None:
            return None
        problem = listing_problem(bundle, listing)
        if problem is None:
            return None
        self._record(state, Inspection({}, problem=f"境目の破れ: {problem}"))
        return WorkerPoll(WorkerStatus.BOUNDARY_BROKEN, reason=problem)

    def _ending(self, log: Path, code: int) -> WorkerPoll | None:
        """結果の JSON の終わり方（成功なら `None`）。作業役の文の中身は読まない（形だけ）。"""
        try:
            with log.open("rb") as handle:
                raw = handle.read(_LOG_READ_BYTES)
        except OSError:
            raw = b""
        text = raw.decode("utf-8", errors="replace")
        try:
            envelope = json.loads(text)
        except ValueError:
            envelope = None
        error = code != 0 or not isinstance(envelope, dict)
        if isinstance(envelope, dict):
            error = error or bool(envelope.get("is_error"))
            error = error or envelope.get("subtype") not in (None, "success")
        if not error:
            return None
        if isinstance(envelope, dict):
            said = " ".join(
                str(envelope.get(key) or "")
                for key in ("subtype", "result", "error", "api_error_status")
            )
        else:
            said = text
        if ended_by_max_turns(envelope):
            # やり取りの回数の上限（`--max-turns`）で終わった: 作業役の失敗（利用上限ではない）。
            return WorkerPoll(WorkerStatus.FAILED, reason="やり取りの回数の上限で終わった")
        if _USAGE_LIMIT.search(said):
            return WorkerPoll(WorkerStatus.USAGE_LIMIT)
        return WorkerPoll(
            WorkerStatus.FAILED, reason=f"作業役が誤りで終わった（終了コード {code}）"
        )

    def _record(self, state: Path, inspection: Inspection) -> None:
        """検査の結果（捨てたファイルの名前と問題の短い説明だけ）を状態の置き場に残す。"""
        try:
            (state / "inspection.json").write_text(
                json.dumps(
                    {"discarded": list(inspection.discarded), "problem": inspection.problem},
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            return

    def _analysis_dir(self, experiment: str, version: int) -> Path:
        """`runs/experiments/<実験>/v<版>/analysis/`（途中のリンクは道具の失敗。写さない）。"""
        base = self.runs / "experiments" / experiment / f"v{version}" / ANALYSIS_DIR
        current = self.repo
        for part in base.relative_to(self.repo).parts:
            current = current / part
            if os.path.lexists(current):
                mode = os.lstat(current).st_mode
                if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                    raise ToolFailure(f"分析の置き場の途中がディレクトリでない: {part}")
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _keep(
        self, request: WorkerRequest, experiment: str, version: int, files: Mapping[str, bytes]
    ) -> dict[str, str]:
        """分析役の出力を版のディレクトリの `analysis/` に写し、リポジトリの根からのパスを返す。

        AWS のカードは、置き場の口で研究の置き場の正本に反映の規則で書く（控え → 計画 → 反映。
        計画は `runs/runner/state/cloud/reflect/` に残す。D37 §5.3.3・§5.3.4）。食い違いは
        `reflect.VersionDirConflict`（実行器が `VERSION_DIR_CONFLICT` で止める）。
        """
        remote = self._remote(request.card_id)
        if remote is not None:
            stored = VersionDir(remote, version_prefix(experiment, version))
            named = {f"{ANALYSIS_DIR}/{name}": data for name, data in files.items()}
            reflect_files(stored, named, self._plan_path(request))
            return {name: stored.key(f"{ANALYSIS_DIR}/{name}") for name in files}
        base = self._analysis_dir(experiment, version)
        placed: dict[str, str] = {}
        for name, data in files.items():
            target = base / name
            if os.path.lexists(target) and stat.S_ISLNK(os.lstat(target).st_mode):
                raise ToolFailure(f"分析の置き場の {name} がリンク")
            tmp = base / f".{name}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, target)
            placed[name] = target.relative_to(self.repo).as_posix()
        return placed

    def _figure_output(self, request: WorkerRequest, files: Mapping[str, bytes]) -> WorkerPoll:
        """図の書き手の出力の受け取り（D41 §4.5 の実行器の受け取り・§4.4 の (2)）。

        カードは束の `card.yaml`（束の外の控えと同じことを `poll` が確かめた後）。検査は
        `fill_sha=True` で、書き手の `card_sha256` を捨ててカードから計算した値を入れてから当てる。
        """
        from tools.cards.figure_script import card_sha256, check

        try:
            card_raw = (self.bundle_dir(request) / FIGURE_CARD).read_bytes()
        except OSError:
            return WorkerPoll(WorkerStatus.FAILED, reason="束のカードを読めない")
        sha = card_sha256(card_raw)
        if FIGURE_QUESTION in files:
            # 規則の読み方が割れて問いを返した（台本も書いていても使わない）: 失敗として数える。
            return WorkerPoll(
                WorkerStatus.REJECTED, FigureOutput(sha, question=True), reason="問いを返した"
            )
        script_raw = files.get(FIGURE_OUTPUT)
        if script_raw is None:
            return WorkerPoll(
                WorkerStatus.FAILED, reason=f"決まったファイルが無い: {FIGURE_OUTPUT}"
            )
        result = check(script_raw, card_raw, fill_sha=True)
        if result.error is not None:
            self._keep_check_error(request, result.error)
        stored = None
        if result.ok:
            stored = with_card_sha256(script_raw, sha)
            # 書き直した台本を、読み戻しと同じ比べ方（`fill_sha=False`）で確かめ直す。
            if stored is None or not check(stored, card_raw, fill_sha=False).ok:
                return WorkerPoll(WorkerStatus.FAILED, reason="台本に card_sha256 を入れられない")
        if stored is None:
            failures = tuple((failure.item, str(failure)) for failure in result.failures)
            return WorkerPoll(
                WorkerStatus.REJECTED,
                FigureOutput(sha, failures=failures),
                reason="検査に落ちた",
            )
        return WorkerPoll(WorkerStatus.DONE, FigureOutput(sha, script=stored))

    def _keep_check_error(self, request: WorkerRequest, error: str) -> None:
        """検査の想定外の誤りの詳細を、作業役の状態の置き場（束の外）にだけ残す。"""
        try:
            (self.state_dir(request) / CHECK_ERROR_FILE).write_text(error, encoding="utf-8")
        except OSError:
            return

    def _output(
        self, request: WorkerRequest, meta: Mapping[str, Any], inspection: Inspection
    ) -> WorkerPoll:
        files = inspection.files
        card_id = request.card_id or ""
        if request.role == FIGURE_ROLE:
            return self._figure_output(request, files)
        experiment = str(meta.get("experiment") or "")
        version = int(request.version or 0)
        output: WorkerOutput
        if request.role == "ideator":
            manifest = json.loads((self.bundle_dir(request) / MANIFEST).read_text(encoding="utf-8"))
            read_paths = tuple(str(item["path"]) for item in manifest.get("files", []))
            cards = tuple(files[name] for name in sorted(files) if _CARD_FILE.fullmatch(name))
            output = IdeatorOutput(
                cards=cards, read_paths=read_paths, unwritable=files.get(UNWRITABLE_OUTPUT)
            )
            return WorkerPoll(WorkerStatus.DONE, output)
        if request.role == "verifier":
            verdict = verdict_of(files["verdict.yaml"], card_id)
            if verdict is None:
                return WorkerPoll(WorkerStatus.FAILED, reason="判定ファイルの形が合わない")
            return WorkerPoll(WorkerStatus.DONE, verdict)
        if request.role == "analyst_report":
            comparison = files["comparison.md"]
            report = _report_text(files[REPORT_TEXT], card_id)
            if _text(comparison) is None or report is None:
                return WorkerPoll(WorkerStatus.FAILED, reason="比較表・報告の文の形が合わない")
            texts = (report.prediction, *report.reasons, *report.contents)
            if any(has_digit(text) for text in texts):
                return WorkerPoll(WorkerStatus.REJECTED, reason="CHANGE_OUT_OF_RULES")
            placed = self._keep(
                request,
                experiment,
                version,
                {"comparison.md": comparison, REPORT_TEXT: files[REPORT_TEXT]},
            )
            output = ReportOutput(
                prediction=report.prediction,
                change_reasons=report.reasons,
                change_contents=report.contents,
                comparison_path=placed["comparison.md"],
                comparison_sha256=_sha(comparison),
            )
            return WorkerPoll(WorkerStatus.DONE, output)
        # analyst_change
        memo = files["analysis_memo.md"]
        data = _yaml(files["change.yaml"], "change.yaml")
        decision = None if data is None else data.get("decision")
        if _text(memo) is None or not isinstance(decision, str) or decision not in _DECISIONS:
            return WorkerPoll(WorkerStatus.FAILED, reason="分析メモ・変更の提案の形が合わない")
        raw = with_memo_sha256(files["change.yaml"], memo)
        if raw is None:
            return WorkerPoll(WorkerStatus.FAILED, reason="変更の提案を書き直せない")
        try:
            change = parse_change(raw, card_id=card_id, expected_from_version=version)
        except ChangeRejected as exc:
            return WorkerPoll(WorkerStatus.REJECTED, reason=exc.reason)
        placed = self._keep(request, experiment, version, {"analysis_memo.md": memo})
        output = ChangeOutput(
            decision=change.decision,
            raw=raw,
            memo_path=placed["analysis_memo.md"],
            memo_sha256=change.memo_sha256,
            reason=change.reason_id if change.decision == "AMBIGUOUS" else None,
            # 足りない部品の文（D49 §5.5 の 3、決定 D49-P9）。受け取れない文は捨てる（止まりの
            # 理由・問い・選択肢は同じで、issue に足すのは「分析役の理由」の行だけになる）。
            missing_component=accepted_missing_component(change),
        )
        return WorkerPoll(WorkerStatus.DONE, output)
