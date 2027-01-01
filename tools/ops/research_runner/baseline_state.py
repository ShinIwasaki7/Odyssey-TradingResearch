"""比較の基準の状態（D45 §5.2 の表 2-B。実装 A-2）と、その保存先 `runs/runner/state/baselines/`。

基準の鍵 1 つにつき 1 つの記録を持つ（ファイルの名前は基準の実験の識別子）。表 2-B の行:

- B0 無い: 記録が無い（ファイルが無い）。
- B1 実行中: 事前登録の生成から、run の記録の PR が入るまで（試み 1 つ）。試みの段
  （登録 PR 待ち・起動待ち・実行中・記録 PR 待ち）は、カードと同じ形の状態（`CardState`。口は
  `baseline`）で持ち、Voyager Research Engine のカードと同じ段の道（事前登録の定型 PR・空きの
  渡し方・Mac と AWS の起動・実行記録の定型 PR）を通す。その状態のファイルは
  `runs/runner/state/baselines/cards/<識別子>.json`（`state.StateStore.card_path`。全体の状態の
  カードの並びには入れない。研究の画面はカードの並びだけを読む）。
- B2 ある: 記録の PR が入った（基準を使う）。
- B3 作れない（やり直し待ち）: 試みが 1 回失敗・中断した。次にその鍵のカードを取り出す番（F1）で
  1 回だけやり直す。
- B4 止まった: やり直しも失敗した。人間に問いの issue を出す。カードの取り出しは止めない。

カードの状態のファイルと全体の状態のファイルには項目を足さない（D37 の仮置き 62 と同じ。状態の
固定値のテストを変えない）。記録は成績を持たない（識別子・時刻・件数・理由の識別子だけ）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import Any, Final

from tools.ops.research_runner.state import write_json

__all__ = [
    "BASELINE_DONE",
    "BASELINE_MOUTH",
    "BASELINE_PREREG_REJECTED",
    "BaselinePhase",
    "BaselineRecord",
    "BaselineStore",
    "FAILURES_BEFORE_ASKING",
]

#: 基準の試みの状態（`CardState`）の口の値（カードの `human`・`ai` と分ける）。
BASELINE_MOUTH: Final = "baseline"
#: 基準の試みが記録の PR まで終わったときの終わり方（カードの `outcome` の欄に書く）。
BASELINE_DONE: Final = "BASELINE_DONE"
#: 生成した基準の実験設定が、読込・全試行のコンパイル・準備の検査に通らない。
BASELINE_PREREG_REJECTED: Final = "BASELINE_PREREG_REJECTED"
#: 続けて失敗したら人間に問う回数（仮置き A2-Q4: 最初の失敗は B3 で 1 回だけやり直し、
#: 2 回目で B4）。
FAILURES_BEFORE_ASKING: Final = 2


class BaselinePhase(Enum):
    """基準の状態（D45 §5.2 の表 2-B の行。B0 は記録が無いこと）。"""

    B1 = "B1 実行中"
    B2 = "B2 ある"
    B3 = "B3 作れない（やり直し待ち）"
    B4 = "B4 止まった"


@dataclass(slots=True)
class BaselineRecord:
    """基準の鍵 1 つの記録（表 2-B の行と、表 3 の値のうち Voyager Research Engine の状態に
    置くもの）。"""

    experiment_id: str
    #: 基準の鍵（`tools.ops.baselines.prereg.BaselineKey.as_mapping` の形）。
    key: dict[str, Any]
    phase: str = BaselinePhase.B1.name
    #: 始めた試みの数（1 から）。
    attempts: int = 0
    #: 続けて失敗した数（成功か人間の答え「もう一度作る」で戻す。仮置き A2-Q4）。
    streak: int = 0
    #: 失敗・中断した試み（`attempt`・`reason`（理由の識別子）・`detail`・`at`）。
    failures: list[dict[str, Any]] = field(default_factory=list)
    started_at: str = ""
    finished_at: str | None = None
    #: 実行した場所（`mac`・`aws`。最初の試みのときに固定し、やり直しでも変えない。ただし、研究の
    #: 保存先の設定が無くなった後に、手元に持ち帰った AWS の基準をやり直すときは `mac` になる。
    #: D71 §3.3 の 7）。
    place: str | None = None
    #: 事前登録を生成した時点の `origin/main`（基準を作ったコードの版。D45 §5.2）。
    code_commit: str | None = None
    #: 事前登録の定型 PR の merge のコミット。
    prereg_commit: str | None = None
    #: 行った実行（`experiment_id`（記録票の識別子）・`execution`（実行番号））。
    execution: dict[str, Any] | None = None
    #: B4 の問いの issue と、読み終えた最後のコメント・最後に受けた答え。
    issue: int | None = None
    seen_comment: str | None = None
    answer: int | None = None
    #: 人間が「作らずに置く」と答えた（B4 のまま。問いを閉じた）。
    declined: bool = False

    @property
    def phase_enum(self) -> BaselinePhase:
        return BaselinePhase[self.phase]

    @property
    def symbol(self) -> str:
        return str(self.key.get("symbol", ""))

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> BaselineRecord:
        return cls(**{item.name: data[item.name] for item in fields(cls) if item.name in data})


@dataclass(frozen=True, slots=True)
class BaselineStore:
    """`runs/runner/state/baselines/` の記録の読み書き（試みの状態は `StateStore` が書く）。"""

    root: Path

    def path(self, experiment_id: str) -> Path:
        return self.root / f"{experiment_id}.json"

    def load(self, experiment_id: str) -> BaselineRecord | None:
        path = self.path(experiment_id)
        if not path.is_file():
            return None
        return BaselineRecord.from_json(json.loads(path.read_text(encoding="utf-8")))

    def save(self, record: BaselineRecord) -> None:
        write_json(self.path(record.experiment_id), record.to_json())

    def all(self) -> list[BaselineRecord]:
        if not self.root.is_dir():
            return []
        return [
            BaselineRecord.from_json(json.loads(path.read_text(encoding="utf-8")))
            for path in sorted(self.root.glob("*.json"))
        ]
