"""検査 4: 作り直しの一致（D25 §3.4 の 3、§6.3 の 4。D25-2 (a)、決定 172）。

事前登録の定型 PR で足された・変わった生成物（戦略の宣言・実験設定）を、カード（と変更の提案）から
生成のツールで作り直し、バイト単位で一致することを確かめる。

**生成のツールは順 11 の PR 7（#189）の `tools.ops.hypothesis_cards.generate.regenerate`**で、
`REGENERATOR` に差し込んで有効にした（D25 §8 の PR 6 の行の「PR 7 の後に有効にする」。PR 6 の
仮置き 11 の「未有効の間は通さない」を解いた）。`REGENERATOR` が `None` の間（テストで渡さない
とき）は、生成物を含む事前登録の定型 PR を通さない側に倒すのは変わらない。生成のツールが無くても
確かめられる部分（注記に書いたカード・変更の提案・生成物の SHA-256 と、生成物の先頭の生成の印）も
当てる。

生成のツールは PR の時点の main のツールを使う（D25 §3.4 の 3）。定型 PR は `tools/`・`src/` を
変えられない（検査 3）ので、CI が取り出した merge のコミットのツールは main のツールと同じである。

段の一覧を持つカード（書式の版 4）の版 1 は、段も作り直し、注記の `stages`（段ごとの要約値と検査の
結果）と一致することを確かめる（D45 §19）。段の一覧の無いカードの注記に `stages` があれば落とす。
固定済みの押し目の戦略の段の要約値の記録（`<カード>.digests.yaml`）を足す PR でも、段の一覧から
作り直して一致を確かめる（D45 §20.2。定型 PR ではない）。

比較の基準の事前登録（ブランチ `runner/baseline-<基準の実験>`。D45 実装 A-2）は、カードの代わりに
注記の鍵と基準の定義から `tools.ops.baselines.prereg.regenerate_from_note` で作り直して比べる（注記
の形・注記の SHA-256 の並び・先頭の生成の印も当てる）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Protocol

from tools.ops.baselines import prereg as baselines
from tools.ops.hypothesis_cards.card import CardFormatError
from tools.ops.hypothesis_cards.generate import regenerate
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.hypothesis_cards.screening import preregistered_stages, rebuild_frozen_stages
from tools.ops.hypothesis_cards.stage_format import STAGES_KEY
from tools.ops.hypothesis_cards.stages import StageFileError, stages_record
from tools.ops.runner_ci.model import (
    ChangeStatus,
    CheckInput,
    CheckResult,
    Snapshot,
    Status,
    result,
    sha256_hex,
)
from tools.ops.runner_ci.records import RecordKind, card_path, load, record_path
from tools.ops.runner_ci.routine import Form, Routine

NAME: Final = "作り直しの一致（カードから生成物を作り直してバイト単位で一致）"
GENERATED_PREFIXES: Final = ("configs/strategies/", "configs/experiments/")
NOT_ENABLED: Final = "生成のツールが渡されていない（未有効。生成物を含む事前登録の PR は通さない）"


class Regenerator(Protocol):
    """カード（と変更の提案）から生成物を作り直すツール（PR 7 が実装する）。"""

    def __call__(
        self, *, card: bytes, change: bytes | None, version: int, head: Snapshot
    ) -> Mapping[str, bytes]:
        """生成物のパス → バイト列。"""
        ...


#: 生成のツール（順 11 の PR 7。仮説カードから事前登録を作り直す）。
REGENERATOR: Final[Regenerator | None] = regenerate


def header_line(card: str, card_sha256: str, generator: str) -> str:
    """生成物の先頭の生成の印（D25 §3.8 の「先頭のコメント」）。"""
    return (
        f"# generated-by: research_runner card={card} card_sha256={card_sha256}"
        f" generator={generator}"
    )


def _check_baseline(given: CheckInput, baseline: str) -> CheckResult:
    """基準の実験の事前登録の作り直しの一致（D45 実装 A-2 の通知 A2-N2・A2-N4）。"""
    generated = {
        change.path
        for change in given.changes
        if change.status is not ChangeStatus.DELETED and change.path.startswith(GENERATED_PREFIXES)
    }
    path = baselines.note_path(baseline)
    raw = given.head.read(path)
    if raw is None:
        return result(4, NAME, [f"{path}: 基準の事前登録の注記が無いので確かめられない"])
    try:
        note = baselines.read_note(raw, path)
    except ToolFailure as exc:
        return result(4, NAME, [str(exc)])
    problems: list[str] = []
    if note["experiment_id"] != baseline:
        problems.append(f"{path}: `experiment_id` がブランチの基準の実験と違う")
    listed = note["generated"]
    recorded = {
        item.get("path"): item.get("sha256")
        for item in (listed if isinstance(listed, list) else [])
        if isinstance(item, dict)
    }
    if set(recorded) != generated:
        problems.append(f"{path}: `generated` の並びが、この PR で足した生成物と一致しない")
    definition = note["definition"]
    definition_sha = definition.get("sha256") if isinstance(definition, dict) else None
    for generated_path in sorted(generated):
        data = given.head.read(generated_path) or b""
        if recorded.get(generated_path) != sha256_hex(data):
            problems.append(f"{generated_path}: 注記の SHA-256 と違う")
        first = data.split(b"\n", 1)[0].decode("utf-8", errors="replace")
        expected = "# " + baselines.header_line(
            baseline, str(definition_sha), str(note["generator_digest"])
        )
        if first != expected:
            problems.append(f"{generated_path}: 先頭の行が生成の印でない")
    try:
        produced = baselines.regenerate_from_note(note, given.head)
    except ToolFailure as exc:
        problems.append(f"基準の定義から作り直せない: {exc}")
        return result(4, NAME, problems)
    if set(produced) != generated:
        problems.append("作り直した生成物のパスが、この PR の生成物と一致しない")
    for generated_path in sorted(generated & set(produced)):
        if produced[generated_path] != given.head.read(generated_path):
            problems.append(f"{generated_path}: 作り直した生成物とバイト単位で一致しない")
    return result(4, NAME, problems)


def _stage_problems(
    head: Snapshot, card: bytes, note: Mapping[str, object], note_path: str
) -> list[str]:
    """注記の段ごとの要約値と検査の結果が、カードから作り直した値と同じか（D45 §19）。"""
    data = load("card.yaml", card).data
    if data is None or STAGES_KEY not in data:
        return [f"{note_path}: 段の一覧の無いカードに `stages` がある"] if "stages" in note else []
    try:
        results = preregistered_stages(head, card)
    except (ToolFailure, CardFormatError) as exc:
        return [f"{note_path}: カードから段を作り直せない: {exc}"]
    if results is None or note.get("stages") != stages_record(results):
        return [f"{note_path}: `stages` が、カードから作り直した段の要約値・検査の結果と違う"]
    return []


def _check_stage_digests(given: CheckInput) -> CheckResult | None:
    """足された段の要約値の記録が、段の一覧から作り直した値と同じか（無ければ `None`）。

    形と、カード・段の一覧の SHA-256 との一致は検査 5 が見る。
    """
    paths = [
        (change.path, where.card)
        for change in given.changes
        if change.status is not ChangeStatus.DELETED
        and (where := record_path(change.path)) is not None
        and where.kind is RecordKind.STAGE_DIGESTS
    ]
    if not paths:
        return None
    problems: list[str] = []
    for path, card in paths:
        data = load(path, given.head.read(path) or b"").data
        try:
            rebuilt = rebuild_frozen_stages(given.head, card)
        except (ToolFailure, StageFileError, CardFormatError) as exc:
            problems.append(f"{path}: 段の一覧から作り直せない: {exc}")
            continue
        if data != rebuilt.record:
            problems.append(f"{path}: 段の一覧から作り直した要約値・検査の結果と違う")
    return result(4, NAME, problems)


def check_regeneration(
    given: CheckInput, routine: Routine | list[str] | None, regenerator: Regenerator | None
) -> CheckResult:
    if isinstance(routine, Routine) and routine.form is Form.BASELINE and routine.baseline:
        return _check_baseline(given, routine.baseline)
    if routine is None and (digests := _check_stage_digests(given)) is not None:
        return digests
    if not isinstance(routine, Routine) or routine.form is not Form.PREREG:
        return CheckResult(4, NAME, Status.NOT_APPLICABLE, ("事前登録の定型 PR だけに当てる",))
    card, version = routine.card, routine.version
    assert card is not None and version is not None  # noqa: S101 - 事前登録のブランチは両方を持つ
    generated = {
        change.path
        for change in given.changes
        if change.status is not ChangeStatus.DELETED and change.path.startswith(GENERATED_PREFIXES)
    }
    note_path = f"research/loops/{card}/prereg_v{version}.yaml"
    raw_note = given.head.read(note_path)
    note = None if raw_note is None else load(note_path, raw_note).data
    card_bytes = given.head.read(card_path("taken", card))
    if note is None or card_bytes is None:
        return result(
            4,
            NAME,
            ["事前登録の注記かカード（taken/）が読めないので確かめられない"],
        )
    problems: list[str] = []
    card_sha = sha256_hex(card_bytes)
    if note.get("card_sha256") != card_sha:
        problems.append(f"{note_path}: `card_sha256` がカードのバイト列の SHA-256 と違う")
    change_bytes = None
    if version >= 2:
        change_bytes = given.head.read(f"research/loops/{card}/change_v{version}.yaml")
        if change_bytes is None or note.get("change_sha256") != sha256_hex(change_bytes):
            problems.append(f"{note_path}: `change_sha256` が変更の提案の SHA-256 と違う")
    if version == 1:
        problems += _stage_problems(given.head, card_bytes, note, note_path)
    listed = note.get("generated")
    recorded = {
        item.get("path"): item.get("sha256")
        for item in (listed if isinstance(listed, list) else [])
        if isinstance(item, dict)
    }
    if set(recorded) != generated:
        problems.append(
            f"{note_path}: `generated` の並びが、この PR で足した・変えた生成物と一致しない"
        )
    generator = note.get("generator_digest")
    for path in sorted(generated):
        data = given.head.read(path) or b""
        if recorded.get(path) not in {None, sha256_hex(data)}:
            problems.append(f"{path}: 注記の SHA-256 と違う")
        first = data.split(b"\n", 1)[0].decode("utf-8", errors="replace")
        if not isinstance(generator, str) or first != header_line(card, card_sha, generator):
            problems.append(f"{path}: 先頭の行が生成の印（D25 §3.8）でない")
    if not generated:
        return result(4, NAME, problems, ("生成物が無い",))
    if regenerator is None:
        problems.append(f"{NOT_ENABLED}。それまで、生成物を含む事前登録の定型 PR は通さない")
        return result(4, NAME, problems)
    produced = regenerator(card=card_bytes, change=change_bytes, version=version, head=given.head)
    if set(produced) != generated:
        problems.append("作り直した生成物のパスが、この PR の生成物と一致しない")
    for path in sorted(generated & set(produced)):
        if produced[path] != given.head.read(path):
            problems.append(f"{path}: 作り直した生成物とバイト単位で一致しない")
    return result(4, NAME, problems)
