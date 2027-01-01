"""止まる理由の識別子・止める範囲・回復の型・関所 2 の問い（D25 §4.6・§4.6.1・§4.7）。

理由ごとに 1 行を持つ表 `REASONS` が正本で、Voyager Research Engine の本体（`runner`）はこの
表から問いの issue の本文を作り、答えの番号を「答えの後にすること」（`Action`）に直す。

- **範囲**（D25-8 (a)。決定 179）: 全体（新しい起動をすべて止める）か、カード（そのカードの
  一巡だけ）。
  `LEDGER_CHECK_FAILED` はカードと全体の両方に足す（D25 §4.6 の注記）。`MERGE_STALLED` は止めた
  PR の種類で決める（D33 の決定 4。カードの PR はカード、実行記録・発想役のカードの PR は全体）。
  `CLOUD_BUDGET` は「AWS の起動」（AWS の計算機を新しく起こすことだけを止め、ほかは進める。
  D40 §3.3、H4 (a)・H12 (a)）。理由は全体の並びに入れるが、全体の停止（G1）には数えない。
  `STAGE_FAILED_TWICE` は「段の起動」（段の比較の段を新しく起動することだけを止める。D45 §22）で、
  同じく数えない。
- **回復の型**（D25-16 (a)。決定 188、仮置き 32）: 再試行 1 回の後に停止・待つ・棄却・停止。
- **問い**（D25 §4.7 の表）: 【何を決めるか】・選択肢（推奨を先頭）・答えの後にすること。
- **自動で解ける理由**（D25 §4.7 の「自動」）: 答えが無くても毎回の「1 歩」で検査を当てる。

成績の数値・判定の値は問いに書かない（背景はカードの識別子・段・版・時刻・理由の識別子だけ）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Final

__all__ = [
    "BOUNDARY_QUESTION",
    "HELD_OUTPUT",
    "HELD_OUTPUT_QUESTION",
    "Action",
    "Option",
    "REPRO_CONFLICT",
    "REPRO_ENV",
    "Reason",
    "REASONS",
    "Recovery",
    "STALL_CLOSE_CARDS",
    "STALL_END_CARD",
    "STALL_HAND",
    "STALL_MIXED",
    "STALL_REDO_DONE",
    "STALL_TWO",
    "Scope",
    "options_for",
    "reason",
    "shown_identifier",
    "stall_variant",
]


class Scope(Enum):
    """止める範囲（D25 §4.6 の「範囲」の列）。"""

    GLOBAL = "全体"
    CARD = "カード"
    BOTH = "カードと全体"
    #: 止めた PR の種類で決める（`MERGE_STALLED`。D33 の決定 4「PR に合わせる（推奨）」）。
    PR = "PR に合わせる"
    #: AWS の計算機を新しく起こすことだけを止める（`CLOUD_BUDGET`。D40 §3.3.1、H12 (a) で `place`
    #: の値に依らない）。理由は全体の並び（`GlobalState.reasons`）に入れたまま、全体の停止の
    #: 判定（`GlobalState.stop_reasons`）からだけ除く。
    AWS_LAUNCH = "AWS の起動"
    #: Voyager Research Engine が定型 PR の merge を頼むことだけを止める（`MAIN_CI_FAILED`。
    #: D33 の決定 18）。「AWS の起動」と同じく、全体の並びに入れたまま、全体の停止の判定からだけ
    #: 除く。
    ROUTINE_MERGE = "定型 PR の merge"
    #: 段の比較の段を新しく起動することだけを止める（`STAGE_FAILED_TWICE`。D45 §22）。止めている間の
    #: 段は「出せない」にして、カードは分析へ進む。上の 2 つと同じく、全体の停止には数えない。
    STAGE_LAUNCH = "段の起動"


class Recovery(Enum):
    """回復の型（D25 §4.6.1）。"""

    STOP = "停止"
    RETRY_ONCE = "再試行 1 回 → 停止"
    WAIT = "待つ"
    REJECT = "棄却"


class Action(Enum):
    """答えの後に Voyager Research Engine がすること（D25 §4.7 の表の右端の列）。"""

    KEEP = "止めたまま"
    RESUME = "その理由を外す（G0 へ）"
    RESET_FAILURES = "失敗の連続の数を 0 に戻して外す"
    RESET_REJECTS = "棄却の連続の数を 0 に戻して外す"
    RESUME_RUN = "一時停止した run を再開する（T11）"
    END_RUN = "一時停止した run を終える（T12）"
    END_CARD_AND_RESUME = "当たったカードを終えて外す（T41 と G0）"
    RECHECK_DISK = "空きを測り直す"
    IDEATE_ONCE = "発想役を 1 回だけ起動する"
    OTHER_CHANGE = "範囲を変えずに別の変更を選ぶ（T40）"
    END_CARD = "このカードを終える（T41）"
    RERUN_SAME_VERSION = "同じ版を新しい実行番号で実行し直す（T39 → C3）"
    REDO_STAGE = "止まった段を最初からやり直す（T39）"
    LEDGER_REDO = "台帳の検査からやり直す（T39 → C6）"
    REWRITE_REPORT = "報告をもう一度書き直させる（T39 → C8）"
    REDO_REVIEW = "審査をやり直す（T39 → C10）"
    RECHECK = "検査をやり直す（T39）"
    FINAL_RECOVERED = "回復した後に続ける"
    FINAL_RESTART = "状態 A なので最終検証を起動し直す"
    RETRY_MERGE = "確かめ直して merge を頼み直す（時計を 0 から）"
    CLOSE_CARDS_PR = "発想役のカードの PR を閉じて手放す（失敗の数えに足さない）"
    RESUME_WAITING = "その理由を外して起動待ちに戻す（T39 → C3。D38）"
    REFLECT_HELD = (
        "残したエージェントの出力を、計画を作り直して反映し直す（エージェントは起動しない）"
    )
    TAKE_FIRST_REPRO = "反映を断った 1 回目の再現の結果を採って続ける（計算機は起こさない）"
    RESET_STAGE_FAILURES = "段の失敗の数を 0 に戻し、段の起動を再開する（D45 §22）"
    REDO_REPRO = "元の計算と同じ版のプログラムで、再現をもう一度実行する"


@dataclass(frozen=True, slots=True)
class Option:
    label: str
    impact: str
    action: Action


#: `MERGE_STALLED` の答えの組（D33 の決定 5・9。止めた PR の種類で答え 3 の出し方を決め、問いを
#: 作ったときに理由に残す）。事前登録・一巡の報告の PR: 3 つ目は「このカードを終える」。
STALL_END_CARD: Final = "end_card"
#: 終わり・棄却の PR: 3 つ目は「終わりの PR を閉じて作り直す」。
STALL_REDO_DONE: Final = "redo_done"
#: 全体の止まりの並びに発想役のカードの PR がある: 3 つ目は「発想役のカードの PR を閉じる」。
STALL_CLOSE_CARDS: Final = "close_cards"
#: 最終検証の台帳の PR・実行記録の PR だけ: 答えは 2 つ（3 つ目を出さない）。
STALL_TWO: Final = "two"
#: 答え 2 の文の出し分け（答えの組の後ろに `:` で付ける印。答えの数と動きは変えない。人間の決定
#: 「答えの文を直す（推奨）」。人間の答えの記録 4ck の問い 2）。
#: 原因の PR がすべて Voyager Research Engine が merge を頼まない PR（閉じられたことがある PR。
#: D33 の決定 12）なら `hand`、一部なら `mixed`、無ければ印なし。
STALL_HAND: Final = "hand"
STALL_MIXED: Final = "mixed"


@dataclass(frozen=True, slots=True)
class Reason:
    """理由 1 つの行。`options` の先頭が推奨。`auto` は答えが無くても検査を当てる理由。
    `options` が空の理由は、答えを求めない（知らせの issue だけを作り、コメントを読まない）。"""

    identifier: str
    scope: Scope
    recovery: Recovery
    question: str
    options: tuple[Option, ...]
    auto: bool = False


#: エージェントの境目の破れで全体を止めたとき（`TOOL_FAILURE_GLOBAL`。人間の決定 245、後追いの PR の
#: 仮置き H1）の問いの文。選択肢は `TOOL_FAILURE_GLOBAL` の行のまま。
BOUNDARY_QUESTION: Final = (
    "エージェントの後に、読むだけのはずのエージェント入力用ディレクトリの写しが変わっていた・"
    "増えていた・減っていた（エージェントの書き込みの絞りが効いていない形跡。エージェントの出力は"
    "使っていない）。止めたまま原因を調べるか"
)

_KEEP_INVESTIGATE: Final = Option(
    "止めたまま（推奨）", "司令塔・実装役が原因を調べるまで、このまま止まる", Action.KEEP
)
_END_CARD: Final = Option(
    "このカードを終える", "カードを done/ に移し、次のカードへ進む", Action.END_CARD
)
_STALL_KEEP: Final = Option(
    "止めたまま（推奨）",
    "人間が原因（GitHub の設定・必須の検査・衝突）を直す。原因の PR がすべて merge されたら"
    "（誰が merge しても）自動で外れて続ける",
    Action.KEEP,
)
_STALL_RETRY: Final = Option(
    "確かめ直して merge を頼み直す",
    "次の 1 歩で必須の検査を読み直し、merge できると読めたら頼み直す（管理者の迂回は使わない）。"
    "時計は 0 から。また入らなければ、この issue に追記する",
    Action.RETRY_MERGE,
)
#: 答え 2 の、Voyager Research Engine が merge を頼まない PR のときの文（動きは
#: 同じ: 時計を 0 から）。
_STALL_RETRY_BY_MARK: Final = {
    STALL_HAND: Option(
        "時計だけ戻す（この PR は実行器が merge しない。手で merge する）",
        "この PR は実行器が merge しません。手で merge してください（時計だけ戻します）。"
        "D25 第6.4節の手順で merge すれば止まりは自動で外れる。また入らなければ、この issue に"
        "追記する",
        Action.RETRY_MERGE,
    ),
    STALL_MIXED: Option(
        "確かめ直して merge を頼み直す（実行器が頼まない PR は時計だけ戻す）",
        "次の 1 歩で必須の検査を読み直し、merge できると読めた PR に頼み直す（管理者の迂回は"
        "使わない）。背景の行に「実行器は merge を頼まない」とある PR は実行器が merge しません。"
        "手で merge してください（時計だけ戻します）。また入らなければ、この issue に追記する",
        Action.RETRY_MERGE,
    ),
}
_STALL_THIRD: Final = {
    STALL_END_CARD: Option(
        "このカードを終える", "その PR を閉じ、カードを done/ に移す", Action.END_CARD
    ),
    STALL_REDO_DONE: Option(
        "終わりの PR を閉じて作り直す",
        "閉じて、同じ中身の終わりの PR を作り直す（新しい PR は時計を新しく始める）",
        Action.END_CARD,
    ),
    STALL_CLOSE_CARDS: Option(
        "発想役のカードの PR を閉じる",
        "閉じて手放す（カードは仮説カードキューに入らない。CI の落ちの数えに足さない）",
        Action.CLOSE_CARDS_PR,
    ),
}
_OTHER_CHANGE_FIRST: Final = Option(
    "範囲を変えずに別の変更を選ぶ（推奨）",
    "分析役を前の提案と理由の識別子つきでもう一度起動する（版は増えない）",
    Action.OTHER_CHANGE,
)

# --- 保存先の口（D37 §5.3.6、実装 PR 5。人間の決定 2026-12-07）の問い ---------------------------
#: `VERSION_DIR_CONFLICT` の答えの組の印: エージェントの出力を捨てずに残して止めた（決定 A）。答えに
#: 「残した出力で反映し直す」を 3 つ目に足す（1・2 の番号は印の無い組と同じ）。
HELD_OUTPUT: Final = "held_output"
#: エージェントの出力を残して止めたときの問いの文。
HELD_OUTPUT_QUESTION: Final = (
    "エージェントの出力を版のディレクトリの正本に反映する前に、正本が記録した内容から変わっていた"
    "（エージェントの出力は捨てずに残してある。正本は変えていない。D37 §5.3.3・§5.3.6）。"
    "止めたまま原因を調べるか"
)
_REFLECT_HELD: Final = Option(
    "残した出力で反映し直す",
    "原因を調べて正本を直した後に選ぶ。反映の計画を作り直し（いまの正本を記録し直す）、残した"
    "出力を反映する（エージェントは起動しない。使用量は増えない）。また食い違えば、また止まる",
    Action.REFLECT_HELD,
)

# --- 再現の仕事と分析メモの書き込みの競争（D37 §5.3.8、issue #386。人間の決定 2026-12-14）------
#: `VERSION_DIR_CONFLICT` の答えの組の印: 元の実験の再現の仕事（AWS の外の仕事）の食い違いで
#: 止めた（D37 §5.3.8 の確認 3。計算・審査・レポートの仕事の食い違いには付けない）。答えに
#: 「1 回目の再現の結果を採って続ける」を 3 つ目に足す（1・2 の番号は印の無い組と同じ。
#: 確認 2）。エージェントの出力を残した組（`HELD_OUTPUT`）とは別の組。
REPRO_CONFLICT: Final = "repro_conflict"
_TAKE_FIRST_REPRO: Final = Option(
    # 文は人間に示した文のまま（D37 §5.3.8 の確認 2）。
    "1 回目の再現の結果を採って続ける（食い違った物の名前を確かめた後に選ぶ。計算機は起こさない）",
    "1 回目の再現の仕事の記録を確かめ（正常に終わった・時間切れでない・食い違いが版の"
    "フォルダだけ・終了の値が元の版のロックの拒否でない）、ふつうの再現と同じ読み方で結果を"
    "記録する（不一致なら再現の不一致、環境の違いなら「再現を走らせられなかった」の止まりに"
    "なる）。待っている 2 回目の再現は起こさずに終える。確かめに合わないか、コマンドの失敗で"
    "結果が無ければ当てず、理由をこの issue に書く",
    Action.TAKE_FIRST_REPRO,
)

# --- 環境違いの再現のやり直し（D56 §5.5・§6.4） ----------------------------------------------
#: `REPRO_ENV_MISMATCH` の答えの組の印: 再現のコマンドが環境違いと判定した、答えが 2 つの古い
#: 止まり（D56 の 1 本目の実装の間に立った物）。Voyager Research Engine が答え 3 を書き足し、
#: 下の印に変える。
REPRO_ENV: Final = "repro_env"
#: 答え 3「元のプログラムで再現をやり直す」を出した止まりの印（D56 §6.4 の表）。付けるのは、再現の
#: コマンドが環境違いと判定した止まりだけ（`REPRO_ENV_MISMATCH` と、環境違いを不一致と分ける前に
#: 立った `REPRO_MISMATCH`）。起動の前の検査に落ちた止まり・本当の不一致・時間の上限には印を
#: 付けない（答えはずっと 2 つ。決定 4・8）。
REPRO_REDO: Final = "repro_redo"
#: 再現の止まりの理由。
REPRO_STOPS: Final = frozenset({"REPRO_MISMATCH", "REPRO_ENV_MISMATCH"})
_REDO_REPRO: Final = Option(
    "元のプログラムで再現をやり直す",
    "元の計算の記録と、価格データなどの入力があるかを名前で確かめてから、止まりを外し、元の計算と"
    "同じ版のプログラムで再現をもう一度走らせる（出力は新しいフォルダに書き、前の報告は残す。AWS の"
    "カードは計算機の費用がかかる）。足りない物があれば当てず、理由をこの issue に書く。回数の上限"
    "は無い。結果が元の計算と違えば、再現の不一致として止まる",
    Action.REDO_REPRO,
)

_ROWS: Final = (
    Reason(
        "SAME_FAILURE_TWICE",
        Scope.GLOBAL,
        Recovery.STOP,
        "同じ種類の失敗が続いた。止めたまま原因を調べるか",
        (
            _KEEP_INVESTIGATE,
            Option(
                "続ける", "失敗の連続の数を 0 に戻して新しい起動を再開する", Action.RESET_FAILURES
            ),
        ),
    ),
    Reason(
        "RUN_OVER_ESTIMATE",
        Scope.CARD,
        Recovery.STOP,
        "見積りの 2 倍を超えて一時停止した run を再開するか",
        (
            Option(
                "再開する（推奨）",
                "同じ実行として続け、上限を「止めた時点までの時間＋見積り 1 倍」に更新する",
                Action.RESUME_RUN,
            ),
            Option(
                "終える（このカードを終える）",
                "run を終わらせ、台帳は開始の行だけが残る",
                Action.END_RUN,
            ),
        ),
    ),
    Reason(
        "COST_RISK",
        Scope.GLOBAL,
        Recovery.STOP,
        "費用が発生しうる段に来た。止めたままにするか",
        (
            Option("止めたまま（推奨）", "設計役に差し戻す", Action.KEEP),
            Option(
                "そのカードを終えて続ける",
                "当たったカードを終え、新しい起動を再開する",
                Action.END_CARD_AND_RESUME,
            ),
        ),
    ),
    Reason(
        "SEALED_NEEDED",
        Scope.GLOBAL,
        Recovery.STOP,
        "封印・手元の旧データに触れる段に来た。止めたままにするか",
        (
            Option("止めたまま（推奨）", "設計役に差し戻す", Action.KEEP),
            Option(
                "そのカードを終えて続ける",
                "当たったカードを終え、新しい起動を再開する",
                Action.END_CARD_AND_RESUME,
            ),
        ),
    ),
    Reason(
        "DISK_LOW",
        Scope.GLOBAL,
        Recovery.STOP,
        "自動で消してもディスクの空きが足りない",
        (
            Option(
                "止めたまま（推奨）", "人間が消す対象を決める（空けば自動で再開する）", Action.KEEP
            ),
            Option("続ける（空けた後）", "空きを測り直し、足りれば再開する", Action.RECHECK_DISK),
        ),
        auto=True,
    ),
    Reason(
        "USAGE_LIMIT",
        Scope.GLOBAL,
        Recovery.STOP,
        "利用上限でエージェントが動けない",
        (
            Option(
                "回復を待って続ける（推奨）",
                "新しい起動を再開する（また上限なら新しく止まる）",
                Action.RESUME,
            ),
            Option("止めたまま", "このまま止まる", Action.KEEP),
        ),
    ),
    Reason(
        "REJECT_THREE_IN_A_ROW",
        Scope.GLOBAL,
        Recovery.STOP,
        "カードの棄却が 3 枚続いた",
        (
            Option("止めたまま（推奨）", "カードの書き方か検査を人間・設計役が見る", Action.KEEP),
            Option("続ける", "棄却の連続の数を 0 に戻して再開する", Action.RESET_REJECTS),
        ),
    ),
    Reason(
        "QUEUE_EMPTY",
        Scope.GLOBAL,
        Recovery.STOP,
        "仮説カードキューが空で、発想役もカードを書けなかった",
        (
            Option(
                "人間がカードを置くまで待つ（推奨）",
                "仮説カードキューにカードが入れば自動で再開する",
                Action.KEEP,
            ),
            Option("発想役をもう一度起動する", "発想役を 1 回だけ起動する", Action.IDEATE_ONCE),
        ),
        auto=True,
    ),
    Reason(
        "HUMAN_PAUSE",
        Scope.GLOBAL,
        Recovery.STOP,
        "人間が止めた",
        (
            Option("止めたまま（推奨）", "このまま止まる", Action.KEEP),
            Option("続ける", "新しい起動を再開する", Action.RESUME),
        ),
    ),
    Reason(
        # D38 の決定 1・2（週の要約の issue の「止めて <カードの識別子>」。起動待ちのカードと、
        # 事前スクリーニング待ちのカード（決定 D46-P16）、分析中のカード（D38 第13節））と仮置き 4。
        # 段の比較中のカード（D45 §22 の 51）も同じ。
        # 答え 1 は T41、3 は止める前の段（C3・CS1・C7・CT）へ戻す。自動では外れない。
        "HUMAN_CARD_STOP",
        Scope.CARD,
        Recovery.STOP,
        "人間がこのカードを止めた（週の要約の issue の「止めて <カード>」）。このカードを終えるか",
        (
            Option(
                "このカードを終える（推奨）",
                "カードを done/ に移す（事前登録の記録と台帳は残る）",
                Action.END_CARD,
            ),
            Option(
                "止めたまま",
                "このカードだけ止めておく（後で番号を書けば、その答えに従う）",
                Action.KEEP,
            ),
            Option(
                "続ける（起動待ちに戻す）",
                "止める前の段（C3。事前スクリーニング待ちで止めたなら CS1、分析中で止めたなら C7、"
                "段の比較中で止めたなら CT）に戻し、空きができたら起動する",
                Action.RESUME_WAITING,
            ),
        ),
    ),
    Reason(
        "TOOL_FAILURE_GLOBAL",
        Scope.GLOBAL,
        Recovery.STOP,
        "Voyager Research Engine の前提のツールがそろっていない（例: 実行の包みが D26 の PR-B の"
        "前）",
        (
            _KEEP_INVESTIGATE,
            Option("続ける", "前提を確かめ直し、そろっていれば再開する", Action.RESUME),
        ),
        auto=True,
    ),
    Reason(
        # D33 の決定 6（「全体を止めて知らせる（推奨）」）。入ったものは元に戻さない。止まっている
        # 間、Voyager Research Engine は新しい merge を頼まない（次の PR が入る前に人間が
        # 見られる）。
        "MERGE_BYPASSED",
        Scope.GLOBAL,
        Recovery.STOP,
        "Voyager Research Engine が頼んだ PR の merge が、規則の評価の記録で迂回（bypass）だった。"
        "止めたまま原因を調べるか",
        (
            Option(
                "止めたまま（推奨）",
                "人間が原因を調べる（入ったものは元に戻さない。Voyager Research Engine は"
                "新しい merge を頼まない）",
                Action.KEEP,
            ),
            Option(
                "続ける（記録を残して進める）",
                "この理由を外し、merge の頼みと新しい起動を再開する",
                Action.RESUME,
            ),
        ),
    ),
    Reason(
        # D33 の決定 3・4・5・9・10。範囲は止めた PR の種類で決める（カードの PR はカード、実行
        # 記録・発想役のカードの PR は全体）。答え 3 の出し方も PR の種類で決める（`options_for`）。
        # 原因の PR の並びがすべて merge された（閉じたものは並びから外れる）ら自動で外れる。
        "MERGE_STALLED",
        Scope.PR,
        Recovery.WAIT,
        "検査は終わって落ちと読めていないのに、PR が merge されていない。止めたまま原因を調べるか",
        (_STALL_KEEP, _STALL_RETRY, _STALL_THIRD[STALL_END_CARD]),
        auto=True,
    ),
    Reason(
        # D33 第14節（決定 14〜24）。番号の答えでは外れない。原因の実行か、それより新しい main の
        # 全部の実行が合格したら自動で外れる（`Runner._watch_main_ci`）。
        "MAIN_CI_FAILED",
        Scope.ROUTINE_MERGE,
        Recovery.STOP,
        "main の全部のテストの実行が落ちているので、定型 PR の merge を頼むのを止めている"
        "（答えは要らない）",
        (),
        auto=True,
    ),
    Reason(
        # D45 §22（仮決定 11）。段の失敗は全体の失敗の連続の数（`SAME_FAILURE_TWICE`）に入れない。
        "STAGE_FAILED_TWICE",
        Scope.STAGE_LAUNCH,
        Recovery.STOP,
        "段の比較の段（カードの戦略から入る条件だけを減らした戦略）が、続けて 2 枚のカードで同じ"
        "理由で失敗したので、段の起動だけを止めた（カードの計算・分析・取り出しは続いている。"
        "止めている間の段は、表に「出せない」と書く。実行中の段は止めていない）。止めたまま原因を"
        "調べるか",
        (
            Option(
                "止めたまま（推奨）",
                "原因を調べる間、新しいカードの段はすべて「出せない」になる。「出せない」に決まった段は、"
                "後で再開しても自動では実行しない",
                Action.KEEP,
            ),
            Option(
                "段の起動を再開する",
                "失敗の数を 0 に戻し、まだ決まっていない段から起動する",
                Action.RESET_STAGE_FAILURES,
            ),
        ),
    ),
    Reason(
        "CHANGE_OUT_OF_RULES",
        Scope.CARD,
        Recovery.STOP,
        "改善の変更が承認済みの規則で決められない",
        (_OTHER_CHANGE_FIRST, _END_CARD),
    ),
    Reason(
        "VALUE_MISSING",
        Scope.CARD,
        Recovery.STOP,
        "変更の具体の値が分析メモに無い",
        (_OTHER_CHANGE_FIRST, _END_CARD),
    ),
    Reason(
        "CHANGE_PREREG_REJECTED",
        Scope.CARD,
        Recovery.STOP,
        "改善後の事前登録が読込・コンパイル・照合を通らない",
        (_OTHER_CHANGE_FIRST, _END_CARD),
    ),
    Reason(
        "CONVERSION_STALE",
        Scope.CARD,
        Recovery.STOP,
        "換算の上限で run が止まった（止まった実行も試行に数える）",
        (
            Option("このカードを終える（推奨）", "カードを done/ に移す", Action.END_CARD),
            Option(
                "範囲を変えずに別の変更を選ぶ",
                "分析役をもう一度起動する（版 3 では選べない）",
                Action.OTHER_CHANGE,
            ),
        ),
    ),
    Reason(
        "RUN_FAILED",
        Scope.CARD,
        Recovery.STOP,
        "run が失敗した",
        (
            Option(
                "同じ版を新しい実行番号で実行し直す（推奨）",
                "包みのファイルを退避し、起動待ちに戻す",
                Action.RERUN_SAME_VERSION,
            ),
            _END_CARD,
        ),
    ),
    Reason(
        "VERSION_DIR_CONFLICT",
        Scope.CARD,
        Recovery.STOP,
        "版のディレクトリを正本に反映する前に、正本が取ってきた時点から変わっていた"
        "（書き手が 1 者の規則が崩れた疑い。正本は変えていない。D37 §5.3.3・§5.6）",
        (_KEEP_INVESTIGATE, _END_CARD),
    ),
    Reason(
        # Mac のカードの束縛の記録の写し（D37 仮置き 43）の書く側（D37 §5.3.6 の B）。食い違いが
        # 無くなれば（人間が S3 の物か記録を直せば）次の 1 歩の写しで自動で外れる。
        "BINDING_MIRROR_CONFLICT",
        Scope.GLOBAL,
        Recovery.STOP,
        "Mac のカードの束縛の記録の写しを S3 に置こうとしたら、自分が写していない別の中身の物が"
        "S3 にあった（何も書いていない。D37 §5.3.6）。止めたまま原因を調べるか",
        (
            Option(
                "止めたまま（推奨）",
                "人間が S3 の物と手元の記録を見比べて直す"
                "（食い違いが無くなれば自動で外れて続ける）",
                Action.KEEP,
            ),
            Option(
                "続ける（直した後）",
                "この理由を外す。次の 1 歩でもう一度写し、まだ食い違えば新しく止まる",
                Action.RESUME,
            ),
        ),
        auto=True,
    ),
    Reason(
        "RUN_ARTIFACT_CONFLICT",
        Scope.CARD,
        Recovery.STOP,
        "研究の保存先に同じ run の識別子の完成済みの run の詳細があり、結果のダイジェストが違う"
        "（同じ入力で結果が違う＝決定論の崩れの疑い。保存先の run の詳細は変えていない。D37 §5.6）",
        (_KEEP_INVESTIGATE, _END_CARD),
    ),
    Reason(
        # 範囲は「AWS の起動」（D40 §3.3。問いの形と答えは同じ。H4 (a)・H14 (a)）。問いには、
        # 起こせずに待っている AWS のカードの一覧を背景の後に足す（D40 の仮置き 7）。
        "CLOUD_BUDGET",
        Scope.AWS_LAUNCH,
        Recovery.STOP,
        "今月の AWS の費用の数え（使った分 ＋ 実行中の仕事の残りの予約 ＋ 起こす仕事の見込み）が"
        "上限を超える、または計算機を起こす権限が外されたので、AWS の計算機を新しく起こすこと"
        "だけを止めた（実行中の仕事は止めていない。Mac のカードの起動・エージェント・発想役は続いて"
        "いる。取り出しは、設定が place: aws の間は止まり、place: mac なら続き、place: auto なら"
        "Mac へは続く（AWS へは取り出さない）。D37 §4.6・§5.6、D40 §3.3・§3.1.3）",
        (
            Option(
                "止めたまま（推奨）",
                "実行中の仕事は最後まで実行される。翌月の 1 日（UTC）に自動で外れる",
                Action.KEEP,
            ),
            Option(
                "上限を上げた後に続ける（設定の PR の merge の後）",
                "configs/runner/compute.yaml の上限を上げる PR か、予算の動作の決まりを外した後に"
                "選ぶ。まだ超えていれば次の起動の前にまた止まる",
                Action.RESUME,
            ),
        ),
        auto=True,
    ),
    Reason(
        "TOOL_FAILURE",
        Scope.CARD,
        Recovery.RETRY_ONCE,
        "ツールが失敗した",
        (
            Option("止まった段を最初からやり直す（推奨）", "止まる前の段に戻す", Action.REDO_STAGE),
            _END_CARD,
        ),
    ),
    Reason(
        "AMBIGUOUS_RULE",
        Scope.CARD,
        Recovery.STOP,
        "承認済みの規則の当て方が一意に決まらない",
        (
            Option("止めたまま（推奨）", "設計役に差し戻す", Action.KEEP),
            Option(
                "範囲を変えずに別の変更を選ぶ",
                "分析・改善の段で止まったときだけ選べる（版は増えない）",
                Action.OTHER_CHANGE,
            ),
            _END_CARD,
        ),
    ),
    Reason(
        "WORKER_FAILED",
        Scope.CARD,
        Recovery.RETRY_ONCE,
        "エージェントが決まった出力を書かずに終わった（2 回目）",
        (
            Option(
                "止まった段を最初からやり直す（推奨）",
                "エージェントをもう一度起動する",
                Action.REDO_STAGE,
            ),
            _END_CARD,
        ),
    ),
    Reason(
        "CI_FAILED",
        Scope.CARD,
        Recovery.RETRY_ONCE,
        "定型 PR が CI に通らない",
        (
            Option(
                "止めたまま（推奨）",
                "司令塔・実装担当が原因を調べる（PR が直されて merge されれば自動で続ける）",
                Action.KEEP,
            ),
            Option("このカードを終える", "その PR を閉じ、カードを done/ に移す", Action.END_CARD),
        ),
        auto=True,
    ),
    Reason(
        "LEDGER_CHECK_FAILED",
        Scope.BOTH,
        Recovery.STOP,
        "コミットの前の台帳の検査か、実行記録の書式の検査に通らない",
        (
            _KEEP_INVESTIGATE,
            Option(
                "検査からやり直す",
                "台帳の検査 → コミット → 実行記録の PR をやり直す",
                Action.LEDGER_REDO,
            ),
            Option(
                "このカードを終える",
                "カードを終える（台帳の行は消さない。全体の理由は検査が通るまで残る）",
                Action.END_CARD,
            ),
        ),
        auto=True,
    ),
    Reason(
        "REPRO_MISMATCH",
        Scope.CARD,
        Recovery.STOP,
        "元の実験の再現が一致しない",
        (_KEEP_INVESTIGATE, _END_CARD),
    ),
    Reason(
        "REPRO_ENV_MISMATCH",
        Scope.CARD,
        Recovery.STOP,
        "再現を走らせられなかった（元の計算とプログラムか環境が違う）",
        (_KEEP_INVESTIGATE, _END_CARD),
    ),
    Reason(
        "GATE_FAILED",
        Scope.CARD,
        Recovery.REJECT,
        "一巡の検査（関門の機械の項目）に通らない",
        (
            Option(
                "このカードを終える（記録は残す。推奨）", "カードを done/ に移す", Action.END_CARD
            ),
            Option("報告をもう一度書き直させる", "報告の段に戻す", Action.REWRITE_REPORT),
        ),
    ),
    Reason(
        "VERIFIER_FAILED",
        Scope.CARD,
        Recovery.REJECT,
        "確かめ役の 2 回目の不合格",
        (
            Option(
                "このカードを終える（記録は残す。推奨）", "カードを done/ に移す", Action.END_CARD
            ),
            Option("報告をもう一度書き直させる", "報告の段に戻す", Action.REWRITE_REPORT),
        ),
    ),
    Reason(
        "REVIEW_FAILED",
        Scope.CARD,
        Recovery.RETRY_ONCE,
        "審査を終えられない（審査のツールの読込の誤り・途中で止まった）",
        (
            Option("止めたまま（推奨）", "ツール・入力を直すのを待つ", Action.KEEP),
            Option("審査をやり直す", "空きで審査を起動し直す", Action.REDO_REVIEW),
            Option("このカードを終える（候補を進めない）", "カードを終える", Action.END_CARD),
        ),
    ),
    Reason(
        "REVIEW_NEEDS_DECLARATION",
        Scope.CARD,
        Recovery.WAIT,
        "審査のツールが申告ファイルを求める（申告の撤去の PR 4b の前）",
        (
            Option(
                "止めたまま（推奨）", "申告の撤去が main に入れば自動で審査を起動する", Action.KEEP
            ),
            Option("審査をやり直す", "空きで審査を起動し直す", Action.REDO_REVIEW),
            Option("このカードを終える（候補を進めない）", "カードを終える", Action.END_CARD),
        ),
        auto=True,
    ),
    Reason(
        "REVIEW_DEFERRED",
        Scope.CARD,
        Recovery.STOP,
        "審査が保留になった",
        (
            Option("止めたまま（推奨）", "原因を直すのを待つ", Action.KEEP),
            Option("審査をやり直す", "同じ規則の版で審査を起動し直す", Action.REDO_REVIEW),
            Option("このカードを終える（候補を進めない）", "カードを終える", Action.END_CARD),
        ),
    ),
    Reason(
        "FIXATION_TOOL_MISSING",
        Scope.CARD,
        Recovery.WAIT,
        "審査が「進める」だが、固定の記録のツールがまだ無い",
        (
            Option(
                "固定のツールの実装を待つ（推奨）",
                "ツールが main に入れば自動で固定の手前に戻す",
                Action.KEEP,
            ),
            Option("このカードを終える（候補を進めない）", "カードを終える", Action.END_CARD),
        ),
        auto=True,
    ),
    Reason(
        "FIXATION_CHECK_FAILED",
        Scope.CARD,
        Recovery.STOP,
        "候補の固定の前の検査で止まった",
        (
            Option("止めたまま（推奨）", "人間が状態を確かめる", Action.KEEP),
            Option("検査をやり直す", "固定の前の検査からやり直す", Action.RECHECK),
            _END_CARD,
        ),
    ),
    Reason(
        "MAIN_CHECKOUT_NOT_READY",
        Scope.CARD,
        Recovery.WAIT,
        "最終検証の手前で、メインの worktree が汚れている・origin と食い違う（1 日待った）",
        (
            Option("止めたまま（推奨）", "人間がメインの worktree を確かめる", Action.KEEP),
            Option("検査をやり直す", "メインの worktree の検査からやり直す", Action.RECHECK),
            Option("このカードを終える", "最終検証の前だけ選べる。カードを終える", Action.END_CARD),
        ),
    ),
    Reason(
        "PENDING_JUDGMENT_NOT_CLEAR",
        Scope.CARD,
        Recovery.STOP,
        "最終検証を始める前に、封印したデータの閲覧の判定待ちの記録を確かめたら、判定の済んでいない"
        "行があるか、記録が無いか読めなかった。最終検証は始めていない。止めたままにするか",
        (
            Option(
                "止めたまま（推奨）",
                "閲覧の判定が済んで記録が「済み」になる（または記録を直す）まで、最終検証を"
                "始めない",
                Action.KEEP,
            ),
            Option(
                "検査をやり直す",
                "記録をもう一度確かめ、止まる物が無ければ最終検証を始める。あれば、"
                "また止まって問う",
                Action.RECHECK,
            ),
            Option("このカードを終える", "最終検証の前だけ選べる。カードを終える", Action.END_CARD),
        ),
    ),
    Reason(
        "FINAL_VALIDATION_FAILED",
        Scope.CARD,
        Recovery.STOP,
        "最終検証が終わらなかった",
        (
            Option(
                "止めたまま（推奨）",
                "人間が状態を確かめ、ロックや消費の後なら回復する",
                Action.KEEP,
            ),
            Option(
                "回復した後に続ける",
                "最終検証の台帳にこの実行の行があれば、その行の記録の PR を作る",
                Action.FINAL_RECOVERED,
            ),
            Option(
                "状態 A（消費の行が origin に無い）なので最終検証を起動し直す",
                "消費の行が無いことを確かめ直してから起動する",
                Action.FINAL_RESTART,
            ),
        ),
    ),
)

#: 理由の識別子 → 行。
REASONS: Final = {row.identifier: row for row in _ROWS}


def reason(identifier: str) -> Reason:
    """理由の行（表に無ければ `KeyError`）。"""
    return REASONS[identifier]


def options_for(
    identifier: str, *, version: int | None = None, variant: str | None = None
) -> tuple[Option, ...]:
    """問いに出す選択肢（推奨を先頭）。

    `CONVERSION_STALE` は版 3 なら「別の変更を選ぶ」を出さない（再評価は最大 2 回。決定 103）。
    `VERSION_DIR_CONFLICT` はエージェントの出力を残して止めた組（`HELD_OUTPUT`）なら 3 つ目に
    「残した出力で反映し直す」を足す（D37 §5.3.6 の A）。元の実験の再現の仕事の食い違いで止めた組
    （`REPRO_CONFLICT`）なら 3 つ目に「1 回目の再現の結果を採って続ける」を足す（D37 §5.3.8）。
    再現の止まり（`REPRO_ENV_MISMATCH`・`REPRO_MISMATCH`）は、印 `REPRO_REDO` のある物だけ 3 つ目に
    「元のプログラムで再現をやり直す」を足す（D56 §6.4）。
    `MERGE_STALLED` は答えの組（`variant`）で 3 つ目を決める（D33 の決定 9: 最終検証の台帳・
    実行記録の PR だけなら 2 つ）。組の後ろの印（`:hand`・`:mixed`）は答え 2 の文だけを変える
    （答えの数と動きは変えない。`stall_variant`）。
    """
    if identifier == "VERSION_DIR_CONFLICT" and variant == HELD_OUTPUT:
        return (*reason(identifier).options, _REFLECT_HELD)
    if identifier == "VERSION_DIR_CONFLICT" and variant == REPRO_CONFLICT:
        return (*reason(identifier).options, _TAKE_FIRST_REPRO)
    if identifier in REPRO_STOPS and variant == REPRO_REDO:
        return (*reason(identifier).options, _REDO_REPRO)
    if identifier == "MERGE_STALLED" and variant is not None:
        base, _, mark = variant.partition(":")
        retry = _STALL_RETRY_BY_MARK.get(mark, _STALL_RETRY)
        if base == STALL_TWO:
            return (_STALL_KEEP, retry)
        return (_STALL_KEEP, retry, _STALL_THIRD[base])
    options = reason(identifier).options
    if identifier == "CONVERSION_STALE" and version is not None and version >= 3:
        return tuple(option for option in options if option.action is not Action.OTHER_CHANGE)
    return options


def stall_variant(base: str, *, not_asked: int, total: int) -> str:
    """`MERGE_STALLED` の答えの組に、答え 2 の文の印を付ける（`total` 本の原因の PR のうち
    `not_asked` 本が、Voyager Research Engine が merge を頼まない PR）。"""
    if not_asked <= 0 or total <= 0:
        return base
    return f"{base}:{STALL_HAND if not_asked >= total else STALL_MIXED}"


def shown_identifier(identifier: str) -> str:
    """issue の題・本文に出す理由の識別子（全体のツールの失敗も D25 §4.6.1 の `TOOL_FAILURE`）。"""
    return "TOOL_FAILURE" if identifier == "TOOL_FAILURE_GLOBAL" else identifier
