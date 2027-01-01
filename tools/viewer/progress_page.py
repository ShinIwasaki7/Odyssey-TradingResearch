"""進行状況の画面と 5 分ごとの処理（D41 §3、実装 PR 1）。

「いま、どのカードのどの版が、どこ（Mac / AWS）で、どこまで進んでいるか。止まっているカードは
あるか。Voyager Research Engine は動いているか」に答える 1 枚の HTML を書く
（1 画面 1 問い。D30 §13.2）。

使い方（launchd が 5 分ごとに呼ぶ。仮置き 5）::

    uv run python -m tools.viewer.progress_page --repo <メインの worktree>
    uv run python -m tools.viewer.progress_page launchd-plist --repo <メインの worktree>

1 回の処理（D41 §3.4）:

1. 手元の画面の入力の指紋（仮置き 14・23）を計算する。前回の記録と違えば、読み戻し
   （`tools.cards.readback --all`）→ 研究の画面（`tools.viewer.research_viewer`）の順で作り直す。
   作り直しが全部成功したときだけ指紋を書く（表 2-3）。研究の画面は一覧のページを
   `index.next.html` に、戦略のページを `strategies.next/` に書かせ、戦略のページ → 一覧のページの
   順に置き換える（D43 §5.1、仮置き 24。実装 PR 2）。指紋には Voyager Research Engine の状態の
   カードの区分（進行中・待ち・それ以外）も入る（D43 §5.3）。
2. 写しの画面（D41 の仮置き 16・23、実装 PR 5）: 写しのルートディレクトリが設定に
   無ければ何もしない。あれば写しの画面の入力の指紋（取ってきた時刻を含む）を計算し、前回の記録と
   違えば、読み戻し（`--runs-root runs/viewer_store`）→ 研究の画面（`--runs-root
   <写しのルートディレクトリ> --readback-root runs/viewer_store --out
   runs/viewer_store/runs/viewer/index.html`）の順で作り直す。指紋の記録は
   `runs/viewer/progress_fingerprint_store.json`。手元の画面と写しの画面は別々に判断し、片方の
   失敗はもう片方を作り直させない。
3. Voyager Research Engine の状態を読み、段の記録（`runs/viewer/progress_seen.json`。表 2-1）を
   進め、進行状況の画面 `runs/viewer/progress.html` を書く（仮置き 9）。上の帯（D43 §3）の
   「戦略と結果」は 1 つの研究の画面を指す（写しの画面があれば写しの画面、無ければ手元の画面。
   手元の画面は上の帯に出さない。D41 §6、実装 PR 6）。

画面の言葉（D43 §9、実装 PR 1。プログラムの名前は人間の決定 2026-12-29）: 研究の一巡を進める
プログラムは「Voyager Research Engine」、その最後の 1 歩は「最後に動いた時刻」、「Mac の重い処理の
枠」→「Mac で計算中」、「AWS の計算機」→「AWS で稼働中の計算機」、仮説カードキューは
「待っているカード」、口 → 立案者（「岩﨑」「AI」）。カードは表示名
（`英字の名前（通貨ペア）`。`tools.viewer.names`）で出し、正式な識別子はマウスを重ねたときの文
（`title`）にだけ出す（D43 の仮置き 27）。取り出しの上限は値のある口だけ「始めたカード（岩﨑） 5 /
上限 5 枚」と出す（仮置き 30）。止まりの理由は、言葉を決めた理由だけを言葉で出す（全体の停止の
`HUMAN_PAUSE` →「人間が止めています」。2026-12-16 の人間の決定。ほかは識別子のまま）。言葉の
直しは画面だけ（ログ・issue は変えない。仮置き 18）。

計算の見込み（D43 §7.1・§7.2、仮置き 28・29、実装 PR 3）: 見出しの下に「今月（M 月）の AWS の
費用」の欄を置き、箱「Voyager Research Engine の計算（いま）」に今月（UTC）の数え（`month_spend`
の合計。月の上限の判定と同じ数え）と「/ 上限 $<月の上限>」と棒、内訳（使った分・実行中の仕事の
残り・保存先）を出す。研究の保存先が設定に無いときは欄を出さない。動いているカードの行と
最近終わったカードの表に、カードごとの計算費用（外の仕事の記録の使った分の合計。Mac で記録が
無ければ「$0（Mac）」）を出す。

実際の請求（D43 §7.1・§7.3、仮置き 33〜36、実装 PR 4）: 費用の欄の 3 つ目の箱の前に「実際の
請求（M/D まで）」「月末の請求見込み」の 2 つの箱を置く。材料は請求の記録
（`runs/viewer/aws_bill.json`）。
1 回の処理の中で、進行状況の画面を書く前に `tools.viewer.aws_bill` が 1 日 1 回だけ AWS の Cost
Explorer に問い合わせて記録を書き直す（研究の保存先が設定にあるときだけ。鍵は `compute.yaml` の
`aws.profile`）。取得の失敗は記録とログに残すだけで、ほかの欄と Voyager Research Engine には
何も起こさない。

- 失敗は Voyager Research Engine に何も起こさない。失敗は `runs/viewer/progress.log` に残し、
  次の 5 分でやり直す。画面は書きかけの名前に書いてから置き換える（前回の画面を壊さない）。
- 画面には成績・判定の値が入らない（材料のどれにも無い。D41 §8）。標準出力にも出さない。
- 画面は 5 分ごとに自分で読み直す（`<meta http-equiv="refresh" content="300">`）。
- `launchd-plist`: launchd の利用者のエージェントの定義の例を標準出力に書く（登録はしない。
  登録は人間が `launchctl bootstrap` で行う）。`PATH` はシステムの場所の後に `uv` の
  ディレクトリを置く。`uv` が見つからなければ定義を出さずに終了コード 2。
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from xml.sax.saxutils import escape

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.compute import PLACE_MAC, load_compute
from tools.ops.research_runner.intake import mouth_of_card
from tools.ops.research_runner.state import MAIN_CI_HALT, CardPhase, GlobalPhase
from tools.ops.research_runner.texts import merge_hold_text, place_label
from tools.viewer import aws_bill
from tools.viewer.aws_bill import BillBox, CostSource
from tools.viewer.names import StrategyName, card_strategy_name
from tools.viewer.progress_data import (
    BANDS,
    STALE_AFTER,
    CardRow,
    Costs,
    FingerprintError,
    Intake,
    Paths,
    Snapshot,
    band_of,
    collect,
    fingerprint_local,
    fingerprint_store,
    load_fingerprint,
    load_seen,
    save_fingerprint,
    save_seen,
    store_root,
)
from tools.viewer.research_viewer import (
    STRATEGIES_DIR,
    STRATEGIES_NEXT,
    publish_lock,
    replace_dir,
    sweep_leftovers,
)
from tools.viewer.style import (
    BASE_CSS,
    SCREEN_PAGE,
    TOKENS_CSS,
    TOP_BAR_CSS,
    results_href,
    top_bar,
)

__all__ = ["LABEL", "Git", "main", "plist_text", "render", "tick"]

LABEL: Final = "local.odyssey.research-progress"
#: 5 分ごと（仮置き 5。Voyager Research Engine の `StartInterval` と同じ値）。
INTERVAL_SECONDS: Final = 300
#: 作り直しのツール 1 つの時間の上限（次の 5 分の回より前に終える）。
REBUILD_TIMEOUT_SECONDS: Final = 240
SYSTEM_PATH: Final = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
#: 研究の一巡を進めるプログラムの、画面での名前（人間の決定 2026-12-29。D43 §9 で決めた画面の
#: 言葉を置き換えた）。文に入れるときは、後ろの日本語との間に半角の空白を 1 つ入れる。
RUNNER_NAME: Final = "Voyager Research Engine"
#: 止まりの理由の識別子を画面に出す言葉（D43 §9。`HUMAN_PAUSE` は 2026-12-16 の人間の決定 14、
#: ほかは決定 16・17）。Voyager Research Engine の理由の表（`tools/ops/research_runner/reasons.py`
#: の `REASONS`）の全部の識別子を持ち、言葉は各行の問いの文（D25 §4.7）と「起きたこと」（D25
#: §4.6）に合わせて、なぜ止まったかを 1 文で言う（識別子を添えない）。表に無い理由は
#: 識別子のまま出す（言葉を決めていない理由を推し量って言い換えない）。issue・ログの言葉は変えない
#: （仮置き 18）。
#: Voyager Research Engine の理由が増えたらテストが落ちる（`test_d43_screens.py`）。
_REASON_WORDS: Final = {
    # 範囲「全体」（「未解除の理由」に出る）。
    "SAME_FAILURE_TWICE": "同じ種類の失敗が 2 回続きました",
    "COST_RISK": "費用が発生しうる段に来ました",
    "SEALED_NEEDED": "封印したデータか手元の旧データに触れる段に来ました",
    "DISK_LOW": "自動で消しても Mac のディスクの空きが足りません",
    "USAGE_LIMIT": "Claude の利用上限で、AI のエージェントが動けません",
    "REJECT_THREE_IN_A_ROW": "カードの棄却が 3 枚続きました",
    "QUEUE_EMPTY": "待っているカードが無く、AI も新しいカードを書けませんでした",
    "HUMAN_PAUSE": "人間が止めています",
    "TOOL_FAILURE_GLOBAL": (
        "前提のツールがそろっていないか、AI のエージェントの後に読むだけのはずの材料の写しが"
        "変わっていました"
    ),
    "MERGE_BYPASSED": (
        "Voyager Research Engine が頼んだ PR の merge が、main の守りの規則を迂回しました"
    ),
    "BINDING_MIRROR_CONFLICT": (
        "Mac のカードの記録の写しを S3 に置こうとしたら、別の中身が既にありました"
    ),
    # 範囲「カードと全体」「PR に合わせる」（両方の欄に出うる）。
    "LEDGER_CHECK_FAILED": "試行の台帳か実行記録の、コミットの前の検査に通りません",
    "MERGE_STALLED": "Voyager Research Engine の PR が、時間内に merge されていません",
    # 範囲「AWS の起動」（「AWS の起動」の欄に出る）。
    "CLOUD_BUDGET": "今月の AWS の費用の見込みが上限を超えるか、計算機を起こす権限が外されました",
    # 範囲「定型 PR の merge」（「merge」の欄に出る言葉と同じ。D33 第14.9節）。
    "MAIN_CI_FAILED": "main のテストが落ちた",
    # 範囲「段の起動」（「段の比較の起動」の欄に出る。D45 §22）。
    "STAGE_FAILED_TWICE": "段の比較の段が、2 枚のカードで続けて同じ理由で失敗しました",
    # 範囲「カード」（止まっているカードの行に出る）。
    "RUN_OVER_ESTIMATE": "バックテストが見積もりの 2 倍の時間を超えたので、一時停止しています",
    "HUMAN_CARD_STOP": "人間がこのカードを止めています",
    "CHANGE_OUT_OF_RULES": "次の版の変更が、承認済みの規則では決められません",
    "VALUE_MISSING": "次の版の変更の具体的な値が、分析メモにありません",
    "CHANGE_PREREG_REJECTED": "次の版の事前登録が、読み込み・コンパイル・照合の検査を通りません",
    "CONVERSION_STALE": "円以外の通貨ペアのバックテストが、換算の上限で止まりました",
    "RUN_FAILED": "バックテストの実行が失敗しました",
    "VERSION_DIR_CONFLICT": "結果を正本に反映する前に、正本が取ってきた時点から変わっていました",
    "RUN_ARTIFACT_CONFLICT": (
        "同じバックテストの結果が研究の保存先に既にあり、中身が違いました"
        "（同じ入力で結果が違う疑い）"
    ),
    "TOOL_FAILURE": "ツールが失敗しました（1 回やり直しても失敗）",
    "AMBIGUOUS_RULE": "承認済みの規則の当て方が 1 つに決まりません",
    "WORKER_FAILED": "AI のエージェントが、決まった出力を書かずに 2 回終わりました",
    "CI_FAILED": "定型の PR が CI（GitHub の自動の検査）に通りません",
    "REPRO_MISMATCH": "元の実験の再現が一致しません",
    "REPRO_ENV_MISMATCH": (
        "元の実験の再現を実行できませんでした（元の計算とプログラムか環境が違います）"
    ),
    "GATE_FAILED": "一巡の検査（関門の機械の項目）に通りません",
    "VERIFIER_FAILED": "確かめ役が 2 回続けて不合格にしました",
    "REVIEW_FAILED": "審査を終えられません（審査のツールの読み込みの誤り、または途中で止まった）",
    "REVIEW_NEEDS_DECLARATION": "審査のツールが申告のファイルを求めています",
    "REVIEW_DEFERRED": "審査が保留になりました",
    "FIXATION_TOOL_MISSING": "審査は「進める」でしたが、候補を固定するツールがまだありません",
    "FIXATION_CHECK_FAILED": "候補を固定する前の検査で止まりました",
    "MAIN_CHECKOUT_NOT_READY": (
        "最終検証の手前で、メインの worktree に未コミットの変更があるか GitHub の main と"
        "食い違ったまま 1 日たちました"
    ),
    "PENDING_JUDGMENT_NOT_CLEAR": (
        "最終検証の手前で、封印したデータの閲覧の判定待ちの記録に判定の済んでいない行があるか、"
        "記録が無いか読めません"
    ),
    "FINAL_VALIDATION_FAILED": "最終検証が終わりませんでした",
}
#: 作り直しに失敗したときの注意の文の、2 つの研究の画面の名前（D43 §9 の「戦略と結果」。ログの
#: 言葉は変えない。仮置き 18）。
_LOCAL_SCREEN: Final = "戦略と結果（手元）"
_STORE_SCREEN: Final = "戦略と結果（研究の保存先の写し）"
_GITHUB: Final = re.compile(r"github\.com[:/](?P<slug>[^/\s]+/[^/\s]+?)(?:\.git)?/?$")


# --- 外の口（テストでは偽物に替える） ---------------------------------------------


@dataclass(frozen=True, slots=True)
class Git:
    """メインの worktree の HEAD と、issue のリンクのベース URL（GitHub の `owner/repo`）。"""

    run: Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

    def head(self, repo: Path) -> str:
        done = self.run(["git", "-C", str(repo), "rev-parse", "HEAD"])
        if done.returncode != 0:
            raise ToolFailure(f"メインの worktree の HEAD を読めない: {done.stderr.strip()}")
        return done.stdout.strip()

    def issue_base(self, repo: Path) -> str | None:
        done = self.run(["git", "-C", str(repo), "remote", "get-url", "origin"])
        matched = _GITHUB.search(done.stdout.strip()) if done.returncode == 0 else None
        return None if matched is None else f"https://github.com/{matched['slug']}/issues/"


def _run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603  決まったコマンドだけを呼ぶ
            list(command), capture_output=True, text=True, check=False, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(list(command), 124, "", str(exc))


#: 作り直しのツールを 1 つ実行する口（コマンド → 終了コードと出力）。
Rebuilder = Callable[[Sequence[str], Path], tuple[int, str]]


def _rebuild_run(command: Sequence[str], cwd: Path) -> tuple[int, str]:
    try:
        done = subprocess.run(  # noqa: S603  決まったコマンドだけを呼ぶ
            list(command),
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=REBUILD_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


# --- 作り直し（表 2-3） ----------------------------------------------------------


def rebuild_commands(repo: Path, out_next: Path) -> list[list[str]]:
    """手元の画面の作り直しのコマンド（読み戻し → 研究の画面。D41 §3.4）。研究の画面の戦略の
    ページは `strategies.next/` に書かせ、ここで置き換える（D43 の仮置き 24。`_rebuild`）。"""
    return [
        [
            sys.executable,
            "-m",
            "tools.cards.readback",
            "--all",
            "--runs-root",
            str(repo),
            "--repo-root",
            str(repo),
        ],
        [
            sys.executable,
            "-m",
            "tools.viewer.research_viewer",
            "--runs-root",
            str(repo),
            "--repo-root",
            str(repo),
            "--out",
            str(out_next),
            "--strategies-next",
            str(out_next.parent / STRATEGIES_NEXT),
        ],
    ]


def store_rebuild_commands(repo: Path, root: Path, out_next: Path) -> list[list[str]]:
    """写しの画面の作り直しのコマンド（読み戻し → 研究の画面。D41 §3.4、仮置き 16）。

    読み戻しは `runs/viewer_store` の下に書き（写しの中には書かない）、研究の画面は写しの
    ルートディレクトリの版のディレクトリを読み、読み戻しの有無を `runs/viewer_store` の下で見る。
    カードと台本はメインの worktree のもの（仮置き 21）。
    """
    out = Paths(repo).store_out
    return [
        [
            sys.executable,
            "-m",
            "tools.cards.readback",
            "--all",
            "--runs-root",
            str(out),
            "--repo-root",
            str(repo),
        ],
        [
            sys.executable,
            "-m",
            "tools.viewer.research_viewer",
            "--runs-root",
            str(root),
            "--readback-root",
            str(out),
            "--repo-root",
            str(repo),
            "--out",
            str(out_next),
            "--strategies-next",
            str(out_next.parent / STRATEGIES_NEXT),
        ],
    ]


#: 読み戻しの終了コードのうち、ページを書き終えたもの（1 = 説明が無い部品のあるカードがある、
#: 2 = 読めないカードがある。どちらも一覧のページに理由を出して書き終える）。
_READBACK_WROTE: Final = frozenset({0, 1, 2})


def _rebuild(
    paths: Paths,
    directory: Path,
    commands: Callable[[Path], list[list[str]]],
    rebuild: Rebuilder,
    log: Callable[[str], None],
    name: str,
) -> bool:
    """読み戻し → 研究の画面（`directory/index.html` と `directory/strategies/`）を作り直す。全部
    成功したら真。一覧のページは書きかけの名前に、戦略のページは `strategies.next/` に書いてから、
    戦略のページ → 一覧のページの順に置き換える（D43 の仮置き 24。消えた戦略のファイルを残さない）。
    失敗したら書きかけを消し、前の画面を残す。置き換える前に、錠の中で、強制終了された研究の画面の
    ツールの書きかけを消す（`sweep_leftovers`。D43 §5.1 の v0.13 の注記）。"""
    out = directory / SCREEN_PAGE
    out_next = directory / "index.next.html"
    strategies_next = directory / STRATEGIES_NEXT
    directory.mkdir(parents=True, exist_ok=True)
    readback, viewer = commands(out_next)
    code, output = rebuild(readback, paths.repo)
    if code not in _READBACK_WROTE:
        log(f"{name}の読み戻しの作り直しに失敗した（終了コード {code}）: {output[-500:]}")
        return False
    code, output = rebuild(viewer, paths.repo)
    if code != 0 or not out_next.is_file():
        log(f"{name}の作り直しに失敗した（終了コード {code}）: {output[-500:]}")
        out_next.unlink(missing_ok=True)
        shutil.rmtree(strategies_next, ignore_errors=True)
        return False
    # 戦略のページのフォルダと一覧のページを 1 組で、実行の包みと同じ錠の中で置き換える。
    with publish_lock(directory):
        sweep_leftovers(directory)
        if strategies_next.is_dir():
            replace_dir(strategies_next, directory / STRATEGIES_DIR)
        os.replace(out_next, out)
    return True


def rebuild_local(paths: Paths, rebuild: Rebuilder, log: Callable[[str], None]) -> bool:
    """手元の画面の読み戻し → 研究の画面を作り直す。全部成功したら真。"""
    return _rebuild(
        paths,
        paths.viewer,
        lambda out_next: rebuild_commands(paths.repo, out_next),
        rebuild,
        log,
        "研究の画面（手元）",
    )


def rebuild_store(paths: Paths, root: Path, rebuild: Rebuilder, log: Callable[[str], None]) -> bool:
    """写しの画面の読み戻し → 研究の画面を作り直す（D41 の仮置き 16）。全部成功したら真。"""
    return _rebuild(
        paths,
        paths.store_viewer,
        lambda out_next: store_rebuild_commands(paths.repo, root, out_next),
        rebuild,
        log,
        "研究の画面（研究の保存先）",
    )


# --- 画面 -----------------------------------------------------------------------


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _clock(moment: datetime, now: datetime) -> str:
    local, today = moment.astimezone(), now.astimezone()
    if local.date() == today.date():
        return local.strftime("%H:%M")
    return f"{local.month}/{local.day} {local:%H:%M}"


def _span(delta: timedelta) -> str:
    minutes = max(int(delta.total_seconds() // 60), 0)
    if minutes < 1:
        return "1 分未満"
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} 日 {hours} 時間"
    if hours:
        return f"{hours} 時間 {mins} 分"
    return f"{mins} 分"


def _phase_name(phase: CardPhase) -> str:
    """段の表示の名前（`C4 実行中` → `実行中`）。"""
    return phase.value.split(" ", 1)[1]


def _chip(place: str | None) -> str:
    cls = place if place in {"mac", "aws"} else "unknown"
    return f"<span class='chip {cls}'>{_e(place_label(place))}</span>"


def _name(card_id: str, symbol: str | None) -> StrategyName:
    return card_strategy_name(card_id, symbol or None)


def _who(row: CardRow, note: str = "", cost: str | None = None) -> str:
    """カードの行の左の欄: 表示名（正式な識別子はマウスを重ねたときだけ。D43 の仮置き 27）と、
    場所の印・版・立案者・計算費用（`cost`。D43 §7.2。`None` なら出さない）。"""
    name = _name(row.card_id, row.symbol)
    version = f"<span class='ver'>版 {row.version}</span>" if row.phase is not None else ""
    spent = f"<span class='cost'>計算費用 {_e(cost)}</span>" if cost is not None else ""
    extra = f"<span class='note'>{_e(note)}</span>" if note else ""
    return (
        f"<div class='who'><div class='name' title='{_e(row.card_id)}'>{_e(name.label)}</div>"
        f"<div class='meta'>{_chip(row.place)}{version}"
        f"<span>立案者 {_e(name.planner)}</span>{spent}{extra}</div></div>"
    )


# --- 計算の見込み（D43 §7.1 の 3 つ目の箱・§7.2、実装 PR 3） ----------------------------------


def _dollars(value: float) -> str:
    """ドルの額（小数 2 桁。`$1,234.50`）。"""
    return f"${value:,.2f}"


def _budget(value: float) -> str:
    """月の上限（整数なら小数を付けない。見本の「上限 $50」）。"""
    return f"${value:,.0f}" if value == int(value) else _dollars(value)


def _card_cost(
    costs: Costs | None, card_id: str, place: str | None, *, suffix: str = ""
) -> str | None:
    """カードごとの計算費用の文（仮置き 29）。

    外の仕事の記録の使った分の合計を「$x.xx」で出す（`suffix` はドルの額の後ろに添える文。
    動いているカードの行の「（見込み）」）。記録が 1 つも無く場所が Mac のカードは「$0（Mac）」。
    数えられないときは「—」。材料が無い（`costs` が `None`）ときは出さない。
    """
    if costs is None:
        return None
    if costs.by_card is None:
        return "—"
    if card_id in costs.by_card:
        return _dollars(costs.by_card[card_id]) + suffix
    if place == PLACE_MAC:
        return "$0（Mac）"
    return _dollars(0.0) + suffix


_TONE_CLASS: Final = {
    aws_bill.TONE_PLAIN: "s",
    aws_bill.TONE_RED: "s warn",
    aws_bill.TONE_ORANGE: "s stale",
}


def _bill_box(box: BillBox) -> str:
    """実際の請求の箱 1 つ（D43 §7.1 の表）。値が無ければ大きな数は「—」。"""
    value = "—" if box.value is None else _dollars(box.value)
    return (
        f"<div class='box'><div class='k'>{_e(box.label)}</div><div class='v'>{_e(value)}</div>"
        f"<div class='{_TONE_CLASS[box.tone]}'>{_e(box.note)}</div></div>"
    )


def _costs_html(costs: Costs | None, bill: aws_bill.BillView | None = None) -> str:
    """「今月（M 月）の AWS の費用」の欄（D43 §7.1）。

    箱の並びは見本どおり「実際の請求（M/D まで）」→「月末の請求見込み」→「Voyager
    Research Engine の計算（いま）」。`bill` が `None`（材料を手で作ったとき）は 3 つ目の箱だけを
    出す。研究の保存先が設定に無いとき（AWS を使わない設定）は欄ごと出さない（§7.2）。月は UTC の
    月（仮置き 28）。
    """
    if costs is None or not costs.shown:
        return ""
    month = int(costs.month[5:7])
    cap = (
        f" <span class='cap'>/ 上限 {_e(_budget(costs.budget))}</span>"
        if costs.budget is not None
        else ""
    )
    if costs.spend is None:
        reason = costs.problem or "記録を読めない"
        body = (
            f"<div class='v'>—{cap}</div><div class='s warn'>数えられません（{_e(reason)}）</div>"
        )
    else:
        spend = costs.spend
        bar = ""
        if costs.budget is not None:
            share = min(100, max(0, round(spend.total / costs.budget * 100)))
            bar = (
                f"<div class='bar' role='img' aria-label='上限の {share}%'>"
                f"<span style='width: {share}%'></span></div>"
            )
        body = (
            f"<div class='v'>{_e(_dollars(spend.total))}{cap}</div>{bar}"
            "<div class='s'>稼働時間 × 単価。5 分ごとに更新</div>"
            f"<div class='s parts'>使った分 {_e(_dollars(spend.used))}・"
            f"実行中の仕事の残り {_e(_dollars(spend.reserved))}・"
            f"保存先 {_e(_dollars(spend.storage))}</div>"
        )
    box = f"<div class='box'><div class='k'>{RUNNER_NAME} の計算（いま）</div>{body}</div>"
    billed = "" if bill is None else _bill_box(bill.actual) + _bill_box(bill.forecast)
    return (
        f"<section class='costs'><h2>今月（{month} 月）の AWS の費用</h2>"
        f"<div class='boxes'>{billed}{box}</div></section>"
    )


def _elapsed_text(row: CardRow) -> str:
    if row.elapsed is None:
        return "経過は次の更新から"
    return _span(row.elapsed) + ("（目安）" if row.rough else "")


def _line(row: CardRow) -> str:
    assert row.phase is not None  # noqa: S101  呼ぶ側が読めた行だけを渡す
    now_band = band_of(row.phase)
    cells = []
    for index, name in enumerate(BANDS):
        if now_band is None or index > now_band:
            cls = "next"
        elif index < now_band:
            cls = "past"
        else:
            cls = "now"
        at = ""
        if cls == "now":
            at = (
                f"<span class='at'>{_e(_phase_name(row.phase))}<br>"
                f"<b>{_e(_elapsed_text(row))}</b></span>"
            )
        cells.append(f"<li class='{cls}'><span class='st'>{_e(name)}</span>{at}</li>")
    place = row.place if row.place in {"mac", "aws"} else "unknown"
    label = f"段の進み: {BANDS[now_band]}" if now_band is not None else "段の進み"
    return f"<ol class='line {place}' aria-label='{_e(label)}'>{''.join(cells)}</ol>"


def _running(row: CardRow, costs: Costs | None) -> str:
    cost = _card_cost(costs, row.card_id, row.place, suffix="（見込み）")
    if row.phase is None:
        return (
            f"<article class='run'>{_who(row, cost=cost)}<div class='why'><b>状態を読めない</b>"
            "<span>次の 5 分で読み直す</span></div></article>"
        )
    note = ""
    if row.estimate_seconds:
        note = f"見積もり {_span(timedelta(seconds=row.estimate_seconds))}"
    return f"<article class='run'>{_who(row, note, cost)}{_line(row)}</article>"


def _reasons_text(reasons: Sequence[str]) -> str:
    """止まりの理由の並びを画面の言葉にする（`_REASON_WORDS` に無い理由は識別子のまま）。

    2 つ以上の理由は「／」で区切る（言葉の中に「、」があるので、「、」でつなぐと切れ目が読めない。
    D43 §9.1 の決定 16・17）。
    """
    return "／".join(_REASON_WORDS.get(reason, reason) for reason in reasons)


def _stopped(row: CardRow, issue_base: str | None) -> str:
    reasons = _reasons_text(row.reasons) or "理由の記録なし"
    issues = []
    for number in row.issues:
        if issue_base is None:
            issues.append(f"#{number}")
        else:
            issues.append(f"<a href='{_e(issue_base)}{number}'>#{number}</a>")
    issue_text = f"<span>問いの issue {' '.join(issues)}</span>" if issues else ""
    return (
        f"<article class='run stop'>{_who(row)}<div class='why'><b>{_e(reasons)}</b>"
        f"{issue_text}<span>止まってから {_e(_elapsed_text(row))}</span></div></article>"
    )


def _intake_facts(intake: Sequence[Intake]) -> list[tuple[str, str, bool]]:
    """上限のある口ごとの「始めたカード（岩﨑） 5 / 上限 5 枚」（D43 §8.3、仮置き 30）。

    上限に達した口は赤で理由の文を添える。「満杯」「取り出し」の言葉は使わない。上限の無い口
    （値が null）は行を作らない（`progress_data._settings`）。
    """
    facts = []
    for mouth in intake:
        text = f"{mouth.used} / 上限 {mouth.cap} 枚"
        if mouth.full:
            # 英字の名前（「AI」）の後には空白を入れる（「AI のカード」）。
            who = f"{mouth.label} " if mouth.label.isascii() else mouth.label
            text += f"。上限に達したため、{who}のカードは新しく始まりません（上限を上げると始まる）"
        facts.append((f"始めたカード（{mouth.label}）", text, mouth.full))
    return facts


def _used_fact(name: str, used: int | None, limit: int, unit: str = "") -> tuple[str, str, bool]:
    """「使っている数 / 上限」の事実の欄。記録を読めず数えられない（`None`）なら、数を出さず赤で
    そう出す（費用の箱と同じ言葉。D43 §7.2）。"""
    if used is None:
        return name, "数えられません（記録を読めない）", True
    return name, f"{used} / {limit}{unit}", False


def _header(snapshot: Snapshot, notes: Sequence[str]) -> str:
    """見出しと事実の欄（D43 §9 の言葉。画面の更新の時刻は上の帯の右端へ移した）。"""
    now = snapshot.now
    runner = snapshot.runner
    facts: list[tuple[str, str, bool]] = []
    alarm = True
    if snapshot.runner_unreadable:
        title = f"{RUNNER_NAME} の状態を読めません"
    elif runner is None:
        title, alarm = f"{RUNNER_NAME} の状態はまだありません", False
    elif snapshot.stale:
        minutes = int(STALE_AFTER.total_seconds() // 60)
        title = f"{RUNNER_NAME} が {minutes} 分動いていません"
    elif runner.phase is GlobalPhase.G1:
        title = f"{RUNNER_NAME} は全体の停止中です"
    else:
        title, alarm = f"{RUNNER_NAME} は動いています", False
    if runner is not None:
        facts.append(("最後に動いた時刻", _clock(runner.last_step, now), False))
        if runner.stop_reasons:
            facts.append(("未解除の理由", _reasons_text(runner.stop_reasons), True))
        if runner.aws_launch_reasons:
            launch = _reasons_text(runner.aws_launch_reasons)
            text = f"止まっている（{launch}）。Mac のカードは続く"
            facts.append(("AWS の起動", text, True))
        if runner.stage_launch_reasons:
            text = f"止まっている（{_reasons_text(runner.stage_launch_reasons)}）。カードは進む"
            facts.append(("段の比較の起動", text, True))
        if runner.merge_hold is not None:
            # 答えの要る止まりではないので「あなたの番」には数えない（D33 の仮置き 25）。待ちは
            # 普段の動きなので、赤くするのは落ちだけ。
            text = merge_hold_text(
                runner.merge_hold, launch_waits_record=runner.launch_waits_record
            )
            facts.append(("merge", text, runner.merge_hold == MAIN_CI_HALT))
        facts.append(_used_fact("Mac で計算中", runner.mac_slots_used, runner.mac_slots_max))
        if runner.aws_machines_max is not None:
            facts.append(
                _used_fact(
                    "AWS で稼働中の計算機",
                    runner.aws_machines,
                    runner.aws_machines_max,
                    " 台",
                )
            )
        facts.extend(_intake_facts(runner.intake))
        if runner.settings_problem:
            facts.append(("設定", runner.settings_problem, True))
    for note in notes:
        facts.append(("注意", note, True))
    items = "".join(
        f"<div><dt>{_e(name)}</dt><dd{' class=warn' if warn else ''}>{_e(value)}</dd></div>"
        for name, value, warn in facts
    )
    cls = "state alarm" if alarm else "state"
    return f"<header class='{cls}'><h1>{_e(title)}</h1><dl class='facts'>{items}</dl></header>"


def _queue_html(snapshot: Snapshot) -> str:
    """待っているカード（D43 §9・仮置き 27・30）。上限に達した口のカードに「上限で待っている」。"""
    intake = snapshot.runner.intake if snapshot.runner is not None else ()
    full = {mouth.mouth for mouth in intake if mouth.full}
    count = f"<span class='n'>{len(snapshot.queue)}</span>"
    if not snapshot.queue:
        text = "待っているカードはありません。"
        # 上限が無いと分かるとき（状態と設定が読めて、値のある口が無い）だけ後ろの文を出す
        # （D43 §9。状態が無い・読めない・設定が読めないときは上限の有無が分からない）。
        runner = snapshot.runner
        if runner is not None and not intake and runner.settings_problem is None:
            text += "新しいカードは置かれしだい自動で始まります。"
        return f"<section><h2>待っているカード{count}</h2><p class='empty'>{_e(text)}</p></section>"
    rows = []
    for item in snapshot.queue:
        name = _name(item.card_id, item.symbol)
        capped = (
            "<span class='capped'>上限で待っている</span>"
            if mouth_of_card(item.card_id) in full
            else ""
        )
        rows.append(
            f"<li><span class='name' title='{_e(item.card_id)}'>{_e(name.label)}</span>"
            f"<span class='meta'>立案者 {_e(name.planner)}</span>{capped}</li>"
        )
    return (
        f"<section><h2>待っているカード{count}</h2><ul class='queue'>{''.join(rows)}</ul></section>"
    )


def _finished_html(snapshot: Snapshot) -> str:
    """最近終わったカードの表（D43 §11.2 の P6）。計算費用（見込み）の列は計算の見込みの材料が
    あるときだけ（D43 §7.2、仮置き 29。実装 PR 3）。"""
    costs = snapshot.costs
    if not snapshot.finished:
        body = "<p class='empty'>まだありません。</p>"
    else:
        rows = []
        for item in snapshot.finished:
            name = _name(item.card_id, item.symbol)
            cost = _card_cost(costs, item.card_id, item.place)
            cell = f"<td class='num'>{_e(cost)}</td>" if cost is not None else ""
            ended = (
                "<br><span class='note'>事前スクリーニングで終えた</span>"
                if item.screened_out
                else ""
            )
            rows.append(
                f"<tr><th scope='row' title='{_e(item.card_id)}'>{_e(name.label)}{ended}</th>"
                f"<td>{_e(name.planner)}</td><td>{_e(place_label(item.place))}</td>"
                f"<td>{_e(_clock(item.at, snapshot.now))}</td>{cell}</tr>"
            )
        head = "<th scope='col' class='num'>計算費用（見込み）</th>" if costs is not None else ""
        body = (
            "<div class='table-wrap'><table class='t'><thead><tr>"
            "<th scope='col'>戦略</th><th scope='col'>立案者</th><th scope='col'>計算の場所</th>"
            f"<th scope='col'>終わった時刻</th>{head}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )
    return f"<section><h2>最近終わったカード</h2>{body}</section>"


def render(
    snapshot: Snapshot,
    *,
    results_href: str | None,
    issue_base: str | None,
    notes: Sequence[str] = (),
) -> str:
    """進行状況の画面の HTML（成績・判定の値を持たない材料だけから作る）。

    上の帯（D43 §3）の「戦略と結果」は `results_href`（1 つの研究の画面。無ければ `None`。`tick`
    が `style.results_href` で決める）。右端は「更新 HH:MM（5 分ごと）」。並びは見本
    （`docs/design/D43_mockup/Main.dc.html`）の順: 見出し → 今月の AWS の費用（D43 §7.1。実際の
    請求・月末の請求見込み・Voyager Research Engine の計算の 3 つの箱）→ いま動いているカード →
    止まっているカード → 待っているカード → 最近終わったカード。
    """
    bar = top_bar(
        current="progress",
        progress=None,
        results=results_href,
        right=f"更新 {_clock(snapshot.now, snapshot.now)}（5 分ごと）",
    )
    sections = [_header(snapshot, notes), _costs_html(snapshot.costs, snapshot.bill)]
    if snapshot.runner is not None or snapshot.running:
        body = "".join(_running(row, snapshot.costs) for row in snapshot.running) or (
            "<p class='empty'>いま動いているカードはありません。</p>"
        )
        sections.append(
            f"<section><h2>いま動いているカード<span class='n'>{len(snapshot.running)}</span>"
            f"</h2>{body}</section>"
        )
    if snapshot.stopped:
        body = "".join(_stopped(row, issue_base) for row in snapshot.stopped)
        sections.append(
            f"<section><h2>止まっているカード<span class='n'>{len(snapshot.stopped)}</span>"
            f"</h2>{body}</section>"
        )
    sections.append(_queue_html(snapshot))
    sections.append(_finished_html(snapshot))
    return (
        _PAGE.replace("__CSS__", TOKENS_CSS + BASE_CSS + TOP_BAR_CSS + _CSS)
        .replace("__NAV__", bar)
        .replace("__BODY__", "".join(sections))
    )


_CSS: Final = """
.w { max-width: 1240px; margin: 0 auto; padding: 0 32px 56px; }
header.state { padding-block: 26px; border-bottom: 1px solid var(--rail); }
header.state h1 { font-size: clamp(28px, 4.4vw, 40px); line-height: 1.1; margin: 0 0 12px;
  font-weight: 800; }
.facts { display: flex; flex-wrap: wrap; gap: 8px 32px; margin: 0; font-size: 15px; }
.facts div { display: flex; flex-wrap: wrap; gap: 0 8px; align-items: baseline; }
.facts dt { color: var(--sub); } .facts dd { margin: 0; font-weight: 700; }
.facts dd.warn { color: var(--red); }
header.state.alarm { background: var(--red); color: #fff; border: 0; padding-inline: 18px;
  margin-top: 16px; }
header.state.alarm .facts dt { color: #ffe3e0; } header.state.alarm .facts dd.warn { color: #fff; }
h2 { font-size: 20px; margin: 34px 0 8px; font-weight: 800; }
h2 .n { color: var(--sub); font-weight: 600; margin-inline-start: 8px; }
.run { display: flex; flex-wrap: wrap; gap: 12px 28px; padding-block: 20px;
  border-bottom: 1px solid var(--rail); align-items: flex-start; }
.who { flex: 1 1 300px; display: flex; flex-direction: column; gap: 6px; }
.who .name { font-size: 21px; font-weight: 800; line-height: 1.2; overflow-wrap: anywhere; }
.meta { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: center; font-size: 14px;
  color: var(--sub); }
.chip { font-size: 13px; font-weight: 700; color: #fff; padding: 2px 9px; border-radius: 3px;
  background: var(--sub); }
.chip.mac { background: var(--mac); } .chip.aws { background: var(--aws); color: var(--aws-ink); }
.note { font-size: 14px; color: var(--sub); }
ol.line { flex: 999 1 560px; list-style: none; margin: 6px 0 0; padding: 0; display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr)); --c: var(--sub); }
ol.line.mac { --c: var(--mac); } ol.line.aws { --c: var(--aws); }
ol.line li { position: relative; padding-top: 30px; font-size: 14px; color: var(--sub); }
ol.line li::before { content: ""; position: absolute; top: 8px; left: 0; right: 0; height: 6px;
  background: var(--rail); }
ol.line li:first-child::before { left: 9px; }
ol.line li:last-child::before { right: auto; width: 9px; }
ol.line li::after { content: ""; position: absolute; top: 2px; left: 0; width: 18px;
  height: 18px; border-radius: 50%; background: var(--bg); border: 4px solid var(--rail); }
ol.line li.past::before, ol.line li.now::before { background: var(--c); }
ol.line li.now::before { right: calc(100% - 9px); }
ol.line li:first-child.now::before { display: none; }
ol.line li.past::after { border-color: var(--c); background: var(--c); }
ol.line li.now::after { width: 26px; height: 26px; top: -2px; left: -4px;
  border: 7px solid var(--c); }
ol.line li.now { color: var(--ink); }
.st { display: block; padding-inline-end: 6px; } ol.line li.now .st { font-weight: 800; }
.at { display: block; margin-top: 2px; font-size: 14px; color: var(--ink); }
.at b { font-size: 17px; }
.run.stop { background: var(--red-soft); padding-inline: 14px; border-bottom: 0; margin-top: 10px;
  border-inline-start: 6px solid var(--red); }
.why { flex: 999 1 560px; display: flex; flex-wrap: wrap; gap: 4px 22px; align-items: baseline; }
.why b { color: var(--red); font-size: 18px; flex-basis: 100%; } .why a { color: var(--ink); }
ul.queue { list-style: none; margin: 0; padding: 0; }
ul.queue li { display: flex; flex-wrap: wrap; gap: 2px 12px; align-items: baseline;
  padding-block: 10px; border-bottom: 1px solid var(--rail); }
ul.queue .name { font-weight: 700; overflow-wrap: anywhere; }
.capped { color: var(--red); font-size: 14px; font-weight: 700; }
.table-wrap { overflow-x: auto; }
table.t { width: 100%; min-width: 600px; border-collapse: collapse; font-size: 15px; }
table.t th, table.t td { padding: 12px 14px; text-align: left;
  border-bottom: 1px solid var(--rail); }
table.t thead th { color: var(--sub); font-weight: 600; font-size: 13px; }
table.t tbody th { font-weight: 700; overflow-wrap: anywhere; }
table.t tbody tr:last-child th, table.t tbody tr:last-child td { border-bottom: 0; }
table.t th.num, table.t td.num { text-align: right; font-variant-numeric: tabular-nums; }
section.costs h2 { margin-bottom: 12px; }
.boxes { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
@media (max-width: 760px) { .boxes { grid-template-columns: minmax(0, 1fr); } }
.box { background: var(--soft); border-radius: 6px; padding: 18px 20px; }
.box .k { color: var(--sub); font-size: 14px; }
.box .v { font-size: 32px; font-weight: 800; line-height: 1.3;
  font-variant-numeric: tabular-nums; }
.box .cap { font-size: 15px; font-weight: 600; color: var(--sub); }
.box .bar { height: 6px; background: var(--rail); border-radius: 3px; margin-top: 6px; }
.box .bar span { display: block; height: 6px; background: var(--ink); border-radius: 3px; }
.box .s { color: var(--sub); font-size: 13px; margin-top: 6px; }
.box .s.parts { margin-top: 2px; }
.box .s.warn { color: var(--red); font-weight: 700; }
.box .s.stale { color: var(--aws); font-weight: 700; }
.empty { color: var(--sub); margin: 0; }
footer { padding-block: 28px 0; font-size: 13px; color: var(--sub); }
"""

_PAGE: Final = """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="300">
<title>進行状況</title>
<style>__CSS__</style>
</head>
<body>
__NAV__
<div class="w">
__BODY__
<footer>成績と判定の値はこの画面に出ません。開いたままにすると 5 分ごとに読み直します。</footer>
</div></body>
</html>
"""


# --- 1 回の処理 ------------------------------------------------------------------


def _write_page(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _logger(paths: Paths, now: datetime) -> Callable[[str], None]:
    def log(message: str) -> None:
        paths.log.parent.mkdir(parents=True, exist_ok=True)
        with paths.log.open("a", encoding="utf-8") as handle:
            handle.write(f"{now.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ} {message}\n")

    return log


#: 請求の口を作る関数（プロファイルの名前 → 口。テストでは偽物に替える。D43 §7.3.1）。
BillSourceFactory = Callable[[str | None], CostSource]


def tick(
    repo: Path,
    *,
    now: datetime,
    git: Git,
    rebuild: Rebuilder,
    bill: BillSourceFactory | None = None,
) -> int:
    """5 分ごとの 1 回。進行状況の画面を書けたら 0。

    手元の画面と写しの画面は、指紋の計算・作り直し・記録を別々に行う（仮置き 23）。片方が読めない・
    失敗しても、もう片方の判断に効かない。`bill` が `None` なら AWS の請求を取ってこない（記録に
    あるものだけを出す。テストの既定）。
    """
    paths = Paths(repo)
    log = _logger(paths, now)
    notes: list[str] = []
    try:
        current = fingerprint_local(repo, git.head)
    except FingerprintError as exc:
        log(f"入力の指紋を計算できない（作り直さない）: {exc}")
        notes.append(f"{_LOCAL_SCREEN}を作り直せない（入力を読めない）")
    else:
        if load_fingerprint(paths.fingerprint_local) != current:
            if rebuild_local(paths, rebuild, log):
                save_fingerprint(paths.fingerprint_local, current, now)
                log("研究の画面（手元）と読み戻しを作り直した")
            else:
                notes.append(f"{_LOCAL_SCREEN}の作り直しに失敗した（次の 5 分でやり直す）")
    notes.extend(_tick_store(paths, now, git, rebuild, log))
    if bill is not None:
        try:
            _tick_bill(paths, now, bill, log)
        except Exception as exc:  # noqa: BLE001  請求の失敗は進行状況の画面のほかの欄に効かせない
            log(f"AWS の請求の 1 回分が失敗した: {type(exc).__name__}: {exc}")
    snapshot, book = collect(paths, now, load_seen(paths.seen))
    if book is not None:
        save_seen(paths.seen, book)
    page = render(
        snapshot,
        results_href=results_href(paths.viewer, paths.viewer),
        issue_base=git.issue_base(repo),
        notes=notes,
    )
    _write_page(paths.page, page)
    return 0


def _tick_store(
    paths: Paths, now: datetime, git: Git, rebuild: Rebuilder, log: Callable[[str], None]
) -> list[str]:
    """写しの画面の 1 回分（表 2-3。写しの画面の指紋）。進行状況の画面に出す注意の文を返す。

    写しのルートディレクトリが設定に無ければ何もしない（記録にも触れない）。
    """
    try:
        root = store_root(paths.repo)
        if root is None:
            return []
        current = fingerprint_store(paths.repo, root, git.head)
    except FingerprintError as exc:
        log(f"写しの画面の入力の指紋を計算できない（作り直さない）: {exc}")
        return [f"{_STORE_SCREEN}を作り直せない（入力を読めない）"]
    if load_fingerprint(paths.fingerprint_store) == current:
        return []
    if not rebuild_store(paths, root, rebuild, log):
        return [f"{_STORE_SCREEN}の作り直しに失敗した（次の 5 分でやり直す）"]
    save_fingerprint(paths.fingerprint_store, current, now)
    log("研究の画面（研究の保存先）と読み戻しを作り直した")
    return []


def _tick_bill(
    paths: Paths, now: datetime, source: BillSourceFactory, log: Callable[[str], None]
) -> None:
    """実際の請求の 1 回分（D43 §7.3.1、表 2-3）。呼ぶ時機に当たったときだけ問い合わせる。

    研究の保存先が設定に無い（AWS を使わない）・設定が読めないときは問い合わせない（費用の欄も
    出ない・鍵が分からない）。失敗は記録とログに残し、ほかの欄に効かせない。
    """
    try:
        settings = load_compute(paths.compute)
    except ToolFailure:
        return
    if settings.aws is None or settings.aws.research_bucket is None:
        return
    record = aws_bill.load_record(paths.bill)
    if not aws_bill.due(record, now):
        return
    try:
        new = aws_bill.fetch(record, source(settings.aws.profile), now)
    except Exception as exc:  # noqa: BLE001  口を作れない誤りも「そのほか」として記録する
        log(f"AWS の請求の口を作れない: {type(exc).__name__}")
        new = aws_bill.fetch(record, _Broken(), now)
    try:
        aws_bill.save_record(paths.bill, new)
    except OSError as exc:
        log(f"AWS の請求の記録を書けない: {exc}")
        return
    if new.last_error is None:
        log("AWS の請求を取ってきた")
    else:
        log(f"AWS の請求を取ってこられなかった（{new.last_error}。1 時間後にやり直す）")


class _Broken:
    """作れなかった口の代わり（どの問い合わせも「そのほか」の誤り）。"""

    def actual(self, start: object, end: object) -> float:
        raise aws_bill.BillFailure(aws_bill.ERROR_OTHER, "口を作れない")

    def forecast(self, start: object, end: object) -> float | None:
        raise aws_bill.BillFailure(aws_bill.ERROR_OTHER, "口を作れない")


# --- launchd の定義 --------------------------------------------------------------


def plist_text(repo: Path, *, path: str, interval: int = INTERVAL_SECONDS) -> str:
    """5 分ごとに進行状況の画面を書く利用者のエージェントの定義の例（仮置き 5）。"""
    log = repo / "runs" / "viewer"
    arguments = "".join(
        f"\n    <string>{escape(part)}</string>"
        for part in (
            "/usr/bin/env",
            "uv",
            "run",
            "--frozen",
            "python",
            "-m",
            "tools.viewer.progress_page",
            "--repo",
            str(repo),
        )
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>{arguments}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{escape(path)}</string>
  </dict>
  <key>WorkingDirectory</key>
  <string>{escape(str(repo))}</string>
  <key>StartInterval</key>
  <integer>{interval}</integer>
  <key>StandardOutPath</key>
  <string>{escape(str(log / "progress.launchd.out.log"))}</string>
  <key>StandardErrorPath</key>
  <string>{escape(str(log / "progress.launchd.err.log"))}</string>
</dict>
</plist>
"""


def launchd_path(which: Callable[[str], str | None] | None = None) -> str | None:
    """定義の `PATH`（システムの場所の後に `uv` のディレクトリ）。`uv` が無ければ `None`。"""
    found = (which or shutil.which)("uv")
    if found is None or not os.path.isabs(found):
        return None
    parts = list(SYSTEM_PATH)
    directory = os.path.dirname(found)
    if directory not in parts:
        parts.append(directory)
    return ":".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.viewer.progress_page",
        description="進行状況の画面を書く（D41 §3）。launchd-plist は定義の例を出す",
    )
    parser.add_argument("command", nargs="?", choices=["launchd-plist"], default=None)
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path("."),
        help="人間のメインの worktree のルートディレクトリ",
    )
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    if args.command == "launchd-plist":
        path = launchd_path()
        if path is None:
            print("uv が絶対の場所で見つからないので定義を出さない", file=sys.stderr)
            return 2
        print(plist_text(repo, path=path), end="")
        return 0
    now = datetime.now(UTC)
    try:
        return tick(
            repo,
            now=now,
            git=Git(_run),
            rebuild=_rebuild_run,
            bill=aws_bill.CostExplorer.for_profile,
        )
    except Exception as exc:  # noqa: BLE001  失敗は記録に残して次の 5 分でやり直す
        # Voyager Research Engine には効かせない。
        _logger(Paths(repo), now)(f"進行状況の画面を書けなかった: {type(exc).__name__}: {exc}")
        print(f"進行状況の画面を書けなかった: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
