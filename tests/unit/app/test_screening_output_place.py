"""事前スクリーニングのコマンドの入口の守り（D46 実装 PR 2）: 版 1 だけを受ける・
空の保存先を残さない。

事前スクリーニングが構造エラー（期間の外を読もうとした）やエンジンの例外で止まると、成果物を書く前に抜ける。
このコマンドが作った保存先が空なら消し、前からあった保存先と中身のある保存先は消さない。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.screening import _output_place, require_first_version
from odyssey_fx.evaluation.domain.trade_excursions import MinuteWindowViolation


def test_a_stop_midway_removes_only_an_empty_place_it_created(tmp_path: Path) -> None:
    created = tmp_path / "v1/screening/attempts/1"
    with pytest.raises(MinuteWindowViolation), _output_place(created):
        assert created.is_dir()
        raise MinuteWindowViolation("outside the research period")
    assert not created.exists()
    # 前からあった保存先は、空でも消さない。
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(RuntimeError), _output_place(existing):
        raise RuntimeError("engine failure")
    assert existing.is_dir()
    # 中身があれば消さない（書きかけの成果物を調べられるように）。
    filled = tmp_path / "filled"
    with pytest.raises(RuntimeError), _output_place(filled):
        (filled / "note.txt").write_text("x", encoding="utf-8")
        raise RuntimeError("engine failure")
    assert (filled / "note.txt").is_file()


def test_only_the_first_version_is_screened() -> None:
    """改善の版（版 2・3）は事前スクリーニングに当てない（決定 D46-P10）。
    snapshot を開く前に拒否する。"""
    require_first_version(1)
    for version in (2, 3):
        with pytest.raises(ConfigError, match="版 1 の実験設定だけ"):
            require_first_version(version)
