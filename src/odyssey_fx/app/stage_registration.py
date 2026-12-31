"""段の比較の表を、事前登録の記録と照らす材料を読む（D45 §21、実装 B-3）。

カードの段の一覧（名前）と、事前登録の記録（番号・要約値・作れない理由・注意の印）を、リポジトリの
ルートディレクトリの下から読む。段の一覧の場所は 2 つ（決定 B1-1）:

- カードの項目 `stages`。記録は `research/loops/<カード>/prereg_v1.yaml` の `stages`。
- 固定済みのカードの別のファイル `research/hypotheses/stages/<カード>.yaml`。記録はその隣の
  `<カード>.digests.yaml`。

形と版の検査は、仮説カードのツールと CI が行う。ここは、表と記録が同じかを見るのに要る欄だけを読み、
読めなければ `KernelValueError` にする（レポートは表を出さず、理由を書く）。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.stage_table import (
    RegisteredStage,
    RegisteredStages,
    StageTableSources,
)
from odyssey_fx.evaluation.domain.experiment import ExperimentManifest
from odyssey_fx.evaluation.domain.stage_comparison import StageCaution

__all__ = ["registered_stages", "stage_table_sources"]

_CARD_ID: Final = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_CARDS: Final = "research/hypotheses"


def _document(repo_root: Path, path: str) -> tuple[dict[str, Any], bytes]:
    try:
        raw = (repo_root / path).read_bytes()
        return load_yaml_mapping(Path(path), text=raw.decode("utf-8")), raw
    except (ConfigError, OSError, UnicodeDecodeError) as exc:
        raise KernelValueError(f"事前登録の記録を読めない（{path}: {type(exc).__name__}）") from exc


def _listed_and_recorded(repo_root: Path, card_id: str) -> tuple[bool, object, object]:
    """段の一覧が別のファイルにあるか、段の一覧の本文、事前登録の記録の `stages`。"""
    listed_path = f"{_CARDS}/stages/{card_id}.yaml"
    if (repo_root / listed_path).is_file():
        listed, raw = _document(repo_root, listed_path)
        record, _ = _document(repo_root, f"{_CARDS}/stages/{card_id}.digests.yaml")
        if record.get("stages_sha256") != hashlib.sha256(raw).hexdigest():
            raise KernelValueError("段の一覧のファイルが、要約値の記録を作った時の物と違う")
        return True, listed.get("stages"), record.get("stages")
    for place in ("taken", "done"):
        path = f"{_CARDS}/{place}/{card_id}.yaml"
        if (repo_root / path).is_file():
            card, _ = _document(repo_root, path)
            record, _ = _document(repo_root, f"research/loops/{card_id}/prereg_v1.yaml")
            return False, card.get("stages"), record.get("stages")
    raise KernelValueError(f"固定済みのカード {card_id} が無い")


def registered_stages(repo_root: Path, card_id: str, experiment_name: str) -> RegisteredStages:
    """事前登録の記録にある段の全部（番号の順）と、カードの行も実行し直すカードか。

    記録の段の識別子は `<実験の名前>_stage<番号>` で、別の実験の記録なら `KernelValueError`。
    カードの行も実行し直すのは、段の一覧が別のファイルにあるカードだけ（決定 B1-1・B2-1）。
    """
    if _CARD_ID.fullmatch(card_id) is None:
        raise KernelValueError("カードの識別子の形が違う")
    separate, listed, record = _listed_and_recorded(Path(repo_root), card_id)
    items = record.get("items") if isinstance(record, Mapping) else None
    if not isinstance(listed, Sequence) or not isinstance(items, Sequence):
        raise KernelValueError("事前登録の記録に、段の一覧が無い")
    if len(listed) != len(items):
        raise KernelValueError("段の一覧と事前登録の記録で、段の数が違う")
    found = []
    for number, (stage, item) in enumerate(zip(listed, items, strict=True)):
        try:
            if (item["number"], item["strategy_id"]) != (
                number,
                f"{experiment_name}_stage{number}",
            ):
                raise KernelValueError("事前登録の記録が、この実験の段の物でない")
            marks = (
                (StageCaution.STALE_SOURCES, bool(item["stale_sources"])),
                (StageCaution.CONFIRMATION_CHANGED, bool(item["confirmation_changed"])),
            )
            found.append(
                RegisteredStage(
                    number=number,
                    name=stage["name"],
                    strategy_digest=item["digest"],
                    not_buildable=item["reason"],
                    cautions=tuple(caution for caution, marked in marks if marked),
                )
            )
        except (KeyError, TypeError) as exc:
            raise KernelValueError("段の一覧か事前登録の記録の形が違う") from exc
    return RegisteredStages(rerun=separate, stages=tuple(found))


def stage_table_sources(repo_root: Path, manifest: ExperimentManifest) -> StageTableSources:
    """レポートと、表を作るコマンドが使う照合の材料。"""
    try:
        strategy = load_yaml_mapping(Path("strategy"), text=manifest.file("strategy").text)
        protection = str(strategy["roles"]["protection"]).partition(".")[0]
    except (ConfigError, KeyError, TypeError) as exc:
        raise KernelValueError("最初の版の戦略の、ストップロスの部品を読めない") from exc
    return StageTableSources(
        protection=protection,
        registered=lambda card_id: registered_stages(repo_root, card_id, manifest.experiment_name),
    )
