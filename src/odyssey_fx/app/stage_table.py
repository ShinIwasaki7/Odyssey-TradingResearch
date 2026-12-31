"""段の比較の表の成果物を作る結線（D45 §21、実装 B-3）。

カードの最初の版の記録（`runs/experiments/<実験>/v1/`）・段の結果・試行台帳を読み、組ごとの表を
`v1/stages/table/` に書く。**業務ロジックは持たない**（D01 §7）: 表の計算は
`evaluation.domain.stage_comparison`、成果物と照合は `evaluation.adapters.stage_table` が決める。

- 最初の版の記録・段の結果・試行台帳は 1 バイトも変えない。run も評価もしない。
- 試行台帳は、レポートと同じ `<リポジトリ>/research/trial_ledger.jsonl` を読む。段の行がまだそこに
  無ければ、表を作らない（`StagesNotSettled`）。
- 書いた表は、その場で読み直して、レポートと同じ照合を当てる。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from odyssey_fx.app.composition import _tampering, manifest_calendar
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.parallel_search import execution_lock
from odyssey_fx.app.stage_registration import stage_table_sources
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_PATH,
    experiment_directory,
    read_trial_ledger_file,
    require_plain_experiment_path,
)
from odyssey_fx.evaluation.adapters.stage_table import (
    assemble_stage_table,
    checked_stage_table,
    measure_card,
    read_stage_card,
    version_refusal,
    write_stage_table,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerReadFailure
from odyssey_fx.evaluation.domain.stage_comparison import StageListing, StageTableInputs
from odyssey_fx.evaluation.domain.stage_run import StageRefusal, StageRefusalReason

__all__ = ["StageTablesWritten", "write_stage_tables"]


@dataclass(frozen=True, slots=True)
class StageTablesWritten:
    """書いた表（コマンドが表示に使う。成績の値は表示しない）。

    `refusal` は、最初の版そのものが比べに使えず、行の無い表を書いた理由。
    """

    paths: tuple[Path, ...]
    refusal: StageRefusal | None


def write_stage_tables(
    experiment_name: str,
    listing: StageListing,
    declared: tuple[tuple[str, str], ...],
    *,
    artifacts_root: Path,
    repo_root: Path,
) -> StageTablesWritten | StageRefusal:
    """最初の版が実行した組ごとに、段の比較の表を書く。

    結末の記録に組の結果が無い版には表を書かず、理由を返す。結果も「出せない」理由（`declared`）も
    無い段があれば `StagesNotSettled`、記録を読めない・食い違うときは `ConfigError` か
    `KernelValueError`。
    """
    directory = experiment_directory(artifacts_root, experiment_name, 1)
    if not require_plain_experiment_path(artifacts_root, directory):
        raise ConfigError(f"最初の版の記録が無い: {directory}")
    with execution_lock(directory):
        card = read_stage_card(artifacts_root, directory)
        if card is None:
            return StageRefusal(
                StageRefusalReason.CARD_PATH_NOT_FINISHED, "最初の版の結末の記録に、組の結果が無い"
            )
        if (tampered := _tampering(card.manifest, card.outcome)) is not None:
            raise ConfigError(f"最初の版の記録が書き換わっている: {tampered}")
        contents = read_trial_ledger_file(Path(repo_root) / TRIAL_LEDGER_PATH)
        if isinstance(contents, TrialLedgerReadFailure):
            raise ConfigError(f"試行台帳を読めない（{contents.kind.value}: {contents.detail}）")
        calendar = manifest_calendar(card.manifest)
        sources = stage_table_sources(Path(repo_root), card.manifest)
        refusal = version_refusal(card)
        if card.outcome.search is None:  # pragma: no cover - `read_stage_card` が確かめた
            raise KernelValueError("最初の版の結末の記録に、組の結果が無い")
        # 全部の組の表を作れると分かってから書く。
        tables = [
            assemble_stage_table(
                card,
                variant,
                StageTableInputs(
                    listing=listing,
                    declared=() if refusal is not None else declared,
                    measured=None
                    if refusal is not None or listing.rerun
                    else measure_card(
                        card, variant, calendar=calendar, protection=sources.protection
                    ),
                ),
                contents.lines,
            )
            for variant, _ in card.outcome.search.variants.items()
        ]
        paths = tuple(write_stage_table(card, table) for table in tables)
        for table in tables:
            checked_stage_table(
                card, table.variant, lines=contents.lines, calendar=calendar, sources=sources
            )
    return StageTablesWritten(paths, refusal)
