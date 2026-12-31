"""出来高を受け取る部品がまだ無いことを確かめる（D06 第3節の 2026-12-31 の注記）。

出来高を使う戦略は、出来高不明の足を 1 本でも読むなら実行前に拒否する決まりである（D06 §10.5 の
手順2b、D03 §14.20 の8）。その検査と、出所の内訳 `DataCapabilityReport.sources` は、別の PR で
作る（2026-12-31 の人間の決定）。入るまでは、このテストが守る。

**このテストが落ちたら**: 検査が入る前に、出来高を使う部品を足している。上の 2 つを先に入れ、この
テストをその検査のテストに替える。
"""

from __future__ import annotations

from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.declarations.datatypes import VOLUME_V1


def test_no_component_reads_the_volume() -> None:
    readers = [
        f"{key} の入力 {name}"
        for key, registration in INITIAL_CATALOG.registrations.items()
        for name, spec in registration.contract.inputs.items()
        if spec.data_type == VOLUME_V1
    ]
    assert readers == [], "D06 §10.5 の手順2b の検査を先に入れる"
