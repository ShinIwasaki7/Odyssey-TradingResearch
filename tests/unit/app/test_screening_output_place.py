"""前さばきのコマンドが途中で止まったとき、空の置き場を残さない（D46 実装 PR 2）。

前さばきが構造エラー（期間の外を読もうとした）やエンジンの例外で止まると、成果物を書く前に抜ける。
このコマンドが作った置き場が空なら消し、前からあった置き場と中身のある置き場は消さない。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from odyssey_fx.app.screening import _output_place
from odyssey_fx.evaluation.domain.trade_excursions import MinuteWindowViolation


def test_a_stop_midway_removes_only_an_empty_place_it_created(tmp_path: Path) -> None:
    created = tmp_path / "v1/screening/attempts/1"
    with pytest.raises(MinuteWindowViolation), _output_place(created):
        assert created.is_dir()
        raise MinuteWindowViolation("outside the research period")
    assert not created.exists()
    # 前からあった置き場は、空でも消さない。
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
