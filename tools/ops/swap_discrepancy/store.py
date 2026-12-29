"""保存先のパス（D29 §6.3.3・§6.3.4、仮置き 63・64・65・69）。

書き込みの関数（一度書いたら変えない・途中で止まっても半端なファイルを残さない）は、取り込みのツールの
`tools.ops.swap_ingest.store` のものを使う（同じ守り）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = ["BIS_FILE_NAME", "SOURCES", "Layout"]

#: BIS の原ファイルの名前（要求 1 本。D29 仮置き 64）。
BIS_FILE_NAME: Final = "WS_CBPOL_D.csv"
#: 入力の出どころ（`check --source` の値）。
SOURCES: Final = ("bis", "tfx")


@dataclass(frozen=True, slots=True)
class Layout:
    """保存先。`repo` はリポジトリのルートディレクトリ、`data_root` は `data`。"""

    repo: Path
    data_root: Path

    # --- 原ファイル（版管理の外。今の `.gitignore` の `data/raw/*`） ---
    def bis_raw(self, fetch_date: str) -> Path:
        return self.data_root / "raw" / "bis_cbpol" / fetch_date / BIS_FILE_NAME

    def tfx_raw(self, fetch_date: str, year: int) -> Path:
        return self.data_root / "raw" / "tfx_click365" / fetch_date / f"{year}.csv"

    # --- 取得・受け取りの記録（版管理。値を含まない） ---
    def bis_record_dir(self, fetch_date: str) -> Path:
        return self.repo / "docs" / "data" / f"bis_cbpol_fetch_{fetch_date}"

    def tfx_record_dir(self, fetch_date: str) -> Path:
        return self.repo / "docs" / "data" / f"tfx_click365_fetch_{fetch_date}"

    def record_dir(self, source: str, fetch_date: str) -> Path:
        return (
            self.bis_record_dir(fetch_date) if source == "bis" else self.tfx_record_dir(fetch_date)
        )

    # --- 正規化した入力と測定（表と report.html は版管理の外。仮置き 65・69・72） ---
    def discrepancy(self) -> Path:
        return self.data_root / "swap_discrepancy"

    def input_dir(self, source: str, digest: str) -> Path:
        return self.discrepancy() / "inputs" / source / digest

    def measure_dir(self, measure_id: str) -> Path:
        return self.discrepancy() / "measure" / measure_id

    def staging(self) -> Path:
        """組み立ての途中の保存先。

        版管理の外（`.gitignore` の `data/swap_discrepancy/_staging/`）。
        """
        return self.discrepancy() / "_staging"

    def swap_tables(self) -> Path:
        return self.data_root / "swap_tables"

    def snapshots(self) -> Path:
        return self.data_root / "snapshots"

    def relative(self, path: Path) -> str:
        """リポジトリのルートディレクトリからの相対パス（記録に書く形）。ルートディレクトリの外なら絶対パス。"""
        try:
            return path.resolve().relative_to(self.repo.resolve()).as_posix()
        except ValueError:
            return path.resolve().as_posix()
