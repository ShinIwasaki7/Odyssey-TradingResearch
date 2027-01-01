"""Mac の結果の写し（D40 §4、実装 PR 4）のテスト。AWS を呼ばない（保存先は偽物の S3 `MemoryS3`）。

- 設定: 写しの項目 `aws.mirror_mac_results` は無くてもよい（いまの形の設定を同じに読む）。
- 1 つの写しの仕組み（H15 (b)、D40 §4.2.1）: 層 1（束縛の記録）は、写しの項目が偽のとき、この
  PR の前の `mirror_bindings` と同じ物を写し・消し・記録し・止まる（テスト (i)）。
  印の無い・MX・M2 の
  カードがあっても同じ集合（(ii)）。いまの記録が残った状態から続く（(iii)）。層 1 と層 2 の
  食い違いの分かれ方（(iv)）。設定が読めない 1 歩でも層 1 は写す（(v)）。
- 層 2 の書く途中の記録（D40 §8.2 の PR 4 の「実装の注意」(1)）。
- D40 §4.5 の状態×出来事表の全マス（「—」の組を含む）。
- 正本の切り替え（片づけの対象のカードは片づけの後、対象外のカードは待たずに。§4.2）と、切り替えた
  後の片づけの共有の守り（手元と S3 の両方から読む。仮置き 17）・消してよい候補の一覧。
- 組み立ての配線（`cli.cloud_ports`・`cli.build_runner`）を通した流れ (5)・(6)・(7)（D40 §8.3）。

中身はすべて人工の値（成績・判定の値・市場の値は使わない）。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.assembled_runner import assembled_steps
from tests.fixtures.research_runner import Rig, make_rig, origin_outcome
from tests.fixtures.research_store import BUCKET, MemoryS3, memory_store
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner.cloud import LaunchRequest, Machine
from tools.ops.research_runner.compute import (
    COMPUTE_PATH,
    MIRROR_MARK,
    RESULTS_STORE,
    PlaceStore,
    parse_compute,
)
from tools.ops.research_runner.ports import RunIdsUnreadable
from tools.ops.research_runner.repro import OUTCOME_FILE
from tools.ops.research_runner.runner import _Context
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.ops.research_runner.store import LocalStore, VersionStores, sha256_hex
from tools.ops.research_runner.texts import MIRROR_TITLE, REPRO_NOTICE_TITLE
from tools.ops.research_runner.workcopy import (
    BINDING_MANIFEST,
    BindingConflict,
    MirrorCard,
    compare_results,
    is_result_object,
    mirror_bindings,
    mirror_mac_results,
    mirror_results,
    result_conflict,
    result_manifest,
)

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

SHIPPED_COMPUTE = Path(__file__).resolve().parents[3].joinpath(COMPUTE_PATH).read_bytes()
#: テストの中だけのカードと実験の名前（人工）。
MAC = "h-20261212-mirror-mac"
OTHER = "h-20261212-mirror-other"
EXP = "c_h20261212_mirror_mac_usdjpy"
EXP2 = "c_h20261212_mirror_other_usdjpy"
V1 = f"runs/experiments/{EXP}/v1"
RUN_A = "a" * 64
RUN_B = "b" * 64


# --- 設定と場所の記録 -------------------------------------------------------------------------


def _compute(*, mirror: bool | None, place: str = "mac", workcopy: str = "/unused") -> bytes:
    """出荷の設定の写しを、研究の保存先ありの形にした人工の設定（`mirror` が None は項目なし）。"""
    data = yaml.safe_load(SHIPPED_COMPUTE)
    data["place"] = place
    data["aws"]["research_bucket"] = BUCKET
    data["aws"]["workcopy_root"] = workcopy
    data["aws"].pop("mirror_mac_results", None)
    if mirror is not None:
        data["aws"]["mirror_mac_results"] = mirror
    return yaml.safe_dump(data).encode("utf-8")


def test_the_shipped_setting_turns_the_mirror_on_and_reads_without_the_new_item() -> None:
    """出荷の `compute.yaml` は写しの項目が真（D40 §8.2 の実装 PR 5）。項目の無い、いまの形の
    設定も読め、写しの項目は偽（D40 §8.2「新しい項目は無くてもよい形」）。"""
    shipped = yaml.safe_load(SHIPPED_COMPUTE)
    assert shipped["aws"]["mirror_mac_results"] is True
    settings = parse_compute(shipped)
    assert settings.aws is not None and settings.aws.mirror_mac_results is True
    assert settings.mirror_mac_results is True
    without = yaml.safe_load(_compute(mirror=None))
    assert "mirror_mac_results" not in without["aws"]
    settings = parse_compute(without)
    assert settings.aws is not None and settings.aws.mirror_mac_results is False
    assert settings.mirror_mac_results is False


def test_the_mirror_item_is_read_only_as_true_or_false() -> None:
    assert parse_compute(yaml.safe_load(_compute(mirror=True))).mirror_mac_results is True
    assert parse_compute(yaml.safe_load(_compute(mirror=False))).mirror_mac_results is False
    data = yaml.safe_load(_compute(mirror=True))
    data["aws"]["mirror_mac_results"] = "yes"
    with pytest.raises(ToolFailure, match="mirror_mac_results"):
        parse_compute(data)
    data["aws"]["mirror_mac_results"] = True
    data["aws"]["unknown"] = 1
    with pytest.raises(ToolFailure, match="aws の項目"):
        parse_compute(data)
    # 写しの項目は `aws` の中だけ（最上位の知らない項目は断る。いまと同じ）。
    top = yaml.safe_load(_compute(mirror=None))
    top["mirror_mac_results"] = True
    with pytest.raises(ToolFailure):
        parse_compute(top)


def test_the_place_record_carries_the_mark_and_the_switch(tmp_path: Path) -> None:
    places = PlaceStore(tmp_path)
    places.fix("plain", "mac", "2026-12-12T00:00:00Z")
    record = json.loads((tmp_path / "places" / "plain.json").read_text(encoding="utf-8"))
    assert record == {"card_id": "plain", "place": "mac", "fixed_at": "2026-12-12T00:00:00Z"}
    assert not places.mirror_target("plain") and not places.results_on_s3("plain")
    places.fix("marked", "mac", "2026-12-12T00:00:00Z", mirror=True)
    assert places.mirror_target("marked") and places.place_of("marked") == "mac"
    with pytest.raises(ValueError):
        places.fix("aws-card", "aws", "2026-12-12T00:00:00Z", mirror=True)
    with pytest.raises(ValueError):
        places.switch_results("plain", "2026-12-12T01:00:00Z")
    places.switch_results("marked", "2026-12-12T01:00:00Z")
    assert places.results_on_s3("marked") and places.place_of("marked") == "mac"
    data = json.loads((tmp_path / "places" / "marked.json").read_text(encoding="utf-8"))
    assert data[MIRROR_MARK] is True and data[RESULTS_STORE] == "s3"
    # 記録の無い古いカードは Mac・印なし（M0）。
    assert not places.mirror_target("old") and places.place_of("old") == "mac"


def test_the_version_stores_return_s3_for_a_switched_card(tmp_path: Path) -> None:
    places = PlaceStore(tmp_path / "cloud")
    places.fix("switched", "mac", "t", mirror=True)
    places.switch_results("switched", "t")
    places.fix("running", "mac", "t", mirror=True)
    remote = memory_store(MemoryS3())
    stores = VersionStores(
        local=LocalStore(tmp_path / "repo"),
        remote=remote,
        is_remote=lambda card_id: places.place_of(card_id) == "aws",
        results_remote=places.results_on_s3,
    )
    assert stores.for_card("switched") is remote
    assert stores.for_card("running") is stores.local
    assert stores.for_card(None) is stores.local
    # 研究の保存先が無ければ、切り替えたカードも手元（D40 §8.6 の 4 (b)）。
    bare = VersionStores(local=LocalStore(tmp_path / "repo"), results_remote=places.results_on_s3)
    assert bare.for_card("switched") is bare.local


# --- 層 1: いまの `mirror_bindings` と同じ（テスト (i)〜(iii)） ---------------------------------


def _binding(repo: Path, version: str, folder: str = "search", data: bytes = b"{}") -> None:
    path = repo / version / folder / "ledger_execution.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _old(local: LocalStore, client: MemoryS3, state: Path) -> tuple[int, int]:
    return mirror_bindings(local, memory_store(client), state / BINDING_MANIFEST)


def _new(local: LocalStore, client: MemoryS3, state: Path) -> tuple[int, int]:
    report = mirror_mac_results(local, memory_store(client), state, lambda: None)
    assert report.cards is None
    if report.binding_conflict is not None:
        raise report.binding_conflict
    return report.binding_written, report.binding_removed


def _scenario(root: Path, mirror: Any, extra: Any = None) -> list[Any]:
    """いまの `mirror_bindings` のテストの場面を順に当て、各場面の結果・S3・記録を並べて返す。"""
    repo = root / "repo"
    state = root / "state" / "cloud"
    client = MemoryS3(page_size=2)
    local = LocalStore(repo)
    seen: list[Any] = []

    def look(result: Any) -> None:
        manifest = state / BINDING_MANIFEST
        seen.append(
            (
                result,
                {key: value[0] for key, value in client.objects.items() if "ledger" in key},
                manifest.read_bytes() if manifest.exists() else None,
            )
        )

    _binding(repo, "runs/experiments/e/v1", data=b"one")
    _binding(repo, "runs/experiments/e/v2", data=b"two")
    if extra is not None:
        extra(repo, client)
    look(mirror(local, client, state))
    look(mirror(local, client, state))
    (repo / "runs/experiments/e/v1/search").rename(repo / "runs/experiments/e/v1/search.1")
    look(mirror(local, client, state))
    shutil.rmtree(repo / "runs/experiments/e/v2")
    look(mirror(local, client, state))
    memory_store(client).write("runs/experiments/aws/v1/search/ledger_execution.json", b"aws")
    look(mirror(local, client, state))
    # 自分が写していない別の中身の物: 何も書かずに止まる（D37 §5.3.6 の B）。
    _binding(repo, "runs/experiments/f/v1", data=b"mac")
    memory_store(client).write("runs/experiments/f/v1/search/ledger_execution.json", b"moved")
    try:
        mirror(local, client, state)
    except BindingConflict as exc:
        look(("conflict", exc.keys))
    # 直れば写す。
    del client.objects["runs/experiments/f/v1/search/ledger_execution.json"]
    look(mirror(local, client, state))
    return seen


def test_layer_one_with_the_item_false_matches_the_old_binding_mirror(tmp_path: Path) -> None:
    """(i): 写しの項目が偽のとき、層 1 が S3 に置く物・消す物・記録・止まる場面が、この PR の前の
    `mirror_bindings` と 1 バイトも違わない。"""
    old = _scenario(tmp_path / "old", _old)
    new = _scenario(tmp_path / "new", _new)
    assert new == old
    assert old[0][0] == (2, 0) and old[2][0] == (1, 1)
    assert old[5][0] == ("conflict", ("runs/experiments/f/v1/search/ledger_execution.json",))


def test_layer_one_copies_the_same_set_with_marked_switched_and_stopped_cards(
    tmp_path: Path,
) -> None:
    """(ii): 写しの項目が真で、印のあるカード・MX のカード・M2 のカード（層 2 に渡さない）が
    あっても、層 1 が写す束縛の記録の集合と記録は (i) と同じ。層 2 は束縛の記録を書きも消しも
    しない。"""

    def layer_two(repo: Path, client: MemoryS3) -> None:
        for name in ("m1", "mx", "m2"):
            path = repo / f"runs/experiments/{name}/v1/report.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
            _binding(repo, f"runs/experiments/{name}/v1", data=name.encode())
        memory_store(client).write("runs/experiments/mx/v1/report.md", b"foreign")

    def with_cards(local: LocalStore, client: MemoryS3, state: Path) -> tuple[int, int]:
        cards = [
            MirrorCard("m1", ("runs/experiments/m1/v1",)),
            MirrorCard("mx", ("runs/experiments/mx/v1",)),
        ]
        report = mirror_mac_results(local, memory_store(client), state, lambda: cards)
        assert report.cards is not None
        assert [bool(item.conflict) for item in report.cards] == [False, True]
        if report.binding_conflict is not None:
            raise report.binding_conflict
        return report.binding_written, report.binding_removed

    old = _scenario(tmp_path / "old", _old, layer_two)
    new = _scenario(tmp_path / "new", with_cards, layer_two)
    assert [item[1] for item in new] == [item[1] for item in old]
    assert [item[2] for item in new] == [item[2] for item in old]
    assert [item[0] for item in new] == [item[0] for item in old]


def test_the_first_step_after_the_switch_keeps_the_old_manifest(tmp_path: Path) -> None:
    """(iii): この PR の前の記録（`mirrored_bindings.json`）が残った状態の最初の 1 歩で、消すべき
    古い世代を消し、前の写しを「自分が写していない別の中身の物」と見て止まらない（仮置き 15）。"""
    repo = tmp_path / "repo"
    state = tmp_path / "state" / "cloud"
    client = MemoryS3()
    _binding(repo, "runs/experiments/e/v1", data=b"one")
    assert _old(LocalStore(repo), client, state) == (1, 0)
    (repo / "runs/experiments/e/v1/search").rename(repo / "runs/experiments/e/v1/search.1")
    _binding(repo, "runs/experiments/e/v1", data=b"rerun")
    assert _new(LocalStore(repo), client, state) == (2, 0)
    assert client.objects["runs/experiments/e/v1/search.1/ledger_execution.json"][0] == b"one"
    (repo / "runs/experiments/e/v1/search").rename(repo / "runs/experiments/e/v1/search.2")
    assert _new(LocalStore(repo), client, state) == (1, 1)
    assert "runs/experiments/e/v1/search/ledger_execution.json" not in client.objects


def test_a_binding_conflict_still_lets_layer_two_copy(tmp_path: Path) -> None:
    """(iv) と仮置き 16: 層 1 の食い違いは報告に入る（全体の停止は Voyager Research Engine）。
    層 2 はその間も写す。
    層 2 の食い違いはそのカードだけ（層 1 は写す）。"""
    repo = tmp_path / "repo"
    state = tmp_path / "state" / "cloud"
    client = MemoryS3()
    _binding(repo, "runs/experiments/f/v1", data=b"mac")
    memory_store(client).write("runs/experiments/f/v1/search/ledger_execution.json", b"moved")
    (repo / V1).mkdir(parents=True)
    (repo / V1 / "report.md").write_bytes(b"report")
    report = mirror_mac_results(
        LocalStore(repo), memory_store(client), state, lambda: [MirrorCard(MAC, (V1,))]
    )
    assert report.binding_conflict is not None
    assert report.cards is not None and report.cards[0].written == 1
    assert client.objects[f"{V1}/report.md"][0] == b"report"
    # 層 2 の食い違い: 層 1 はほかの束縛の記録を写す。
    del client.objects["runs/experiments/f/v1/search/ledger_execution.json"]
    _binding(repo, V1, data=b"binding")
    memory_store(client).write(f"{V1}/extra.md", b"someone else")
    report = mirror_mac_results(
        LocalStore(repo), memory_store(client), state, lambda: [MirrorCard(MAC, (V1,))]
    )
    assert report.binding_conflict is None
    assert report.cards is not None and report.cards[0].conflict == (f"{V1}/extra.md",)
    assert client.objects[f"{V1}/search/ledger_execution.json"][0] == b"binding"


# --- 層 2 の部品 -----------------------------------------------------------------------------


def test_layer_two_copies_the_version_dir_except_the_excluded_names(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    files = {
        "report.md": b"report",
        "console.log": b"never",
        "search/ledger_execution.json": b"layer one",
        "search/trial_units.parquet": b"units",
        "final/1/attempts/1/x.json": b"kept on the mac",
        "final/1/result.json": b"final",
        "runner_attempts/1/exit_code.txt": b"10\n",
        "review/n1/review.json": b"review",
    }
    for name, data in files.items():
        path = repo / V1 / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (repo / V1 / "linked.md").symlink_to(repo / V1 / "report.md")
    client = MemoryS3()
    manifest = tmp_path / "m.json"
    result = mirror_results(
        LocalStore(repo), memory_store(client), MirrorCard(MAC, (V1,)), manifest
    )
    assert result.conflict == () and result.written == 5
    assert sorted(client.objects) == sorted(
        f"{V1}/{name}"
        for name in (
            "report.md",
            "search/trial_units.parquet",
            "final/1/result.json",
            "runner_attempts/1/exit_code.txt",
            "review/n1/review.json",
        )
    )
    assert not is_result_object(f"{V1}/search.2/ledger_execution.json")
    assert is_result_object(f"{V1}/search/sub/ledger_execution.json")
    # 変わった物だけを書き、手元から消えた自分の写しを消す。
    puts = sum(1 for name, _ in client.calls if name == "put_object")
    same = mirror_results(LocalStore(repo), memory_store(client), MirrorCard(MAC, (V1,)), manifest)
    assert (same.written, same.removed, same.conflict) == (0, 0, ())
    assert sum(1 for name, _ in client.calls if name == "put_object") == puts
    (repo / V1 / "report.md").write_bytes(b"report 2")
    (repo / V1 / "review/n1/review.json").unlink()
    again = mirror_results(LocalStore(repo), memory_store(client), MirrorCard(MAC, (V1,)), manifest)
    assert (again.written, again.removed) == (1, 1)
    assert client.objects[f"{V1}/report.md"][0] == b"report 2"
    assert f"{V1}/review/n1/review.json" not in client.objects
    # 版のディレクトリごと手元から無くなった版の物は消さない。
    shutil.rmtree(repo / V1)
    gone = mirror_results(LocalStore(repo), memory_store(client), MirrorCard(MAC, (V1,)), manifest)
    assert (gone.written, gone.removed) == (0, 0)
    assert f"{V1}/report.md" in client.objects


def test_layer_two_adopts_an_identical_object_and_stops_on_a_different_one(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / V1).mkdir(parents=True)
    (repo / V1 / "same.md").write_bytes(b"same")
    (repo / V1 / "differ.md").write_bytes(b"mac")
    client = MemoryS3()
    client.objects[f"{V1}/same.md"] = (b"same", {})
    memory_store(client).write(f"{V1}/differ.md", b"migration tool")
    manifest = tmp_path / "m.json"
    card = MirrorCard(MAC, (V1,))
    client.calls.clear()
    result = mirror_results(LocalStore(repo), memory_store(client), card, manifest)
    assert result.conflict == (f"{V1}/differ.md",)
    assert not [name for name, _ in client.calls if name in {"put_object", "delete_object"}]
    assert result_conflict(tmp_path, MAC) == ()  # 別の保存先の記録は読まない
    assert json.loads(manifest.read_text(encoding="utf-8"))["conflict"] == [f"{V1}/differ.md"]
    # 直れば（人間が S3 の物を消せば）食い違いを外して写し、同じ中身の物は書かずに記録する。
    del client.objects[f"{V1}/differ.md"]
    result = mirror_results(LocalStore(repo), memory_store(client), card, manifest)
    assert result.conflict == () and result.written == 1
    assert client.objects[f"{V1}/same.md"] == (b"same", {})
    assert set(json.loads(manifest.read_text(encoding="utf-8"))["objects"]) == {
        f"{V1}/same.md",
        f"{V1}/differ.md",
    }


def test_an_object_written_before_a_stop_is_not_read_as_foreign(tmp_path: Path) -> None:
    """D40 §8.2 の PR 4 の「実装の注意」(1): S3 に書いた後・記録を書く前に止まり、その間に手元が
    変わっても、次の 1 歩で自分が書いた物を食い違いと見ない（書き直す）。"""
    repo = tmp_path / "repo"
    (repo / V1).mkdir(parents=True)
    (repo / V1 / "time.log").write_bytes(b"1")
    (repo / V1 / "report.md").write_bytes(b"r")
    client = MemoryS3()
    store = memory_store(client)
    manifest = tmp_path / "m.json"
    card = MirrorCard(MAC, (V1,))
    original = client.put_object
    calls = 0

    def stop_after_first(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        result = original(**kwargs)
        if calls == 1:
            raise KeyboardInterrupt  # Voyager Research Engine が止まった（記録を書き終える前）
        return result

    client.put_object = stop_after_first  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        mirror_results(LocalStore(repo), store, card, manifest)
    client.put_object = original  # type: ignore[method-assign]
    pending = json.loads(manifest.read_text(encoding="utf-8"))["pending"]
    assert set(pending) == {f"{V1}/report.md", f"{V1}/time.log"}
    (repo / V1 / "report.md").write_bytes(b"changed while stopped")
    result = mirror_results(LocalStore(repo), store, card, manifest)
    assert result.conflict == ()
    assert client.objects[f"{V1}/report.md"][0] == b"changed while stopped"
    assert json.loads(manifest.read_text(encoding="utf-8"))["pending"] == {}


def test_a_pending_object_is_rewritten_even_if_the_local_copy_went_back(tmp_path: Path) -> None:
    """書く途中の印のある物は、手元が記録の中身（前に写した中身）に戻っても書き直す（S3 が書く
    途中の新しい中身のまま残らない）。"""
    repo = tmp_path / "repo"
    (repo / V1).mkdir(parents=True)
    (repo / V1 / "report.md").write_bytes(b"d1")
    client = MemoryS3()
    store = memory_store(client)
    manifest = tmp_path / "m.json"
    card = MirrorCard(MAC, (V1,))
    mirror_results(LocalStore(repo), store, card, manifest)
    (repo / V1 / "report.md").write_bytes(b"d2")
    original = client.put_object

    def stop_after_write(**kwargs: Any) -> Any:
        original(**kwargs)
        raise KeyboardInterrupt  # S3 に書いた後、記録を書き終える前に止まった

    client.put_object = stop_after_write  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        mirror_results(LocalStore(repo), store, card, manifest)
    client.put_object = original  # type: ignore[method-assign]
    assert client.objects[f"{V1}/report.md"][0] == b"d2"
    (repo / V1 / "report.md").write_bytes(b"d1")  # 手元が前の中身に戻った
    result = mirror_results(LocalStore(repo), store, card, manifest)
    assert (result.written, result.conflict) == (1, ())
    assert client.objects[f"{V1}/report.md"][0] == b"d1"
    assert compare_results(LocalStore(repo), store, (V1,)).differ == ()


def test_the_comparison_includes_the_binding_record(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / V1).mkdir(parents=True)
    (repo / V1 / "report.md").write_bytes(b"r")
    _binding(repo, V1, data=b"b")
    client = MemoryS3()
    store = memory_store(client)
    store.write(f"{V1}/report.md", b"r")
    mismatch = compare_results(LocalStore(repo), store, (V1,))
    assert mismatch.missing == (f"{V1}/search/ledger_execution.json",)
    store.write(f"{V1}/search/ledger_execution.json", b"b")
    store.write(f"{V1}/console.log", b"not compared")
    assert compare_results(LocalStore(repo), store, (V1,)).matched


# --- Voyager Research Engine の 1 歩（組み立ての配線 `cli.cloud_ports` を通す） -------------------


class NoMachines:
    """計算機の口の偽物（Mac のカードだけのテストなので、目印の計算機は無い）。"""

    def launch(self, request: LaunchRequest) -> str:
        raise AssertionError("Mac のカードの試験で計算機を起こさない")

    def find(self, job_id: str) -> tuple[Machine, ...]:
        return ()

    def terminate(self, instance_ids: Iterable[str]) -> None:
        raise AssertionError("消す計算機は無い")

    def tagged(self) -> tuple[Machine, ...]:
        return ()


class _FakeEc2:
    @classmethod
    def for_profile(cls, profile: str | None) -> NoMachines:
        return NoMachines()


@dataclass
class World:
    rig: Rig
    client: MemoryS3
    tmp: Path

    @property
    def places(self) -> PlaceStore:
        return PlaceStore(self.rig.paths.cloud_dir)

    @property
    def repo(self) -> Path:
        return self.rig.world.repo

    def step(self) -> tuple[str, ...]:
        return self.rig.step()

    def setting(self, mirror: bool | None, *, broken: bool = False) -> None:
        raw = b"place: [broken" if broken else _compute(mirror=mirror)
        self.rig.world.put_on_main({COMPUTE_PATH: raw})

    def files(self, experiment: str, version: int, files: dict[str, bytes]) -> Path:
        base = self.repo / "runs" / "experiments" / experiment / f"v{version}"
        for name, data in files.items():
            path = base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return base

    def s3(self, key: str) -> bytes | None:
        found = self.client.objects.get(key)
        return None if found is None else found[0]

    def manifest(self, card_id: str) -> dict[str, Any]:
        path = result_manifest(self.rig.paths.cloud_dir, card_id)
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def mx(self, card_id: str) -> bool:
        return bool(result_conflict(self.rig.paths.cloud_dir, card_id))

    def mirror_issues(self) -> list[Any]:
        return [issue for issue in self.rig.world.issues.values() if issue.title == MIRROR_TITLE]

    def global_reasons(self) -> list[str]:
        return [item["reason"] for item in self.rig.state()["reasons"]]


def _world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mirror: bool | None = True) -> World:
    rig = make_rig(tmp_path / "world")
    client = MemoryS3(page_size=50)
    monkeypatch.setattr(cli, "research_store_client", lambda *, profile: client)
    monkeypatch.setattr(cli, "Ec2Machines", _FakeEc2)
    workcopy = tmp_path / "workcopy"
    settings = parse_compute(yaml.safe_load(_compute(mirror=mirror, workcopy=str(workcopy))))
    rig.stores, rig.cloud = cli.cloud_ports(settings, rig.paths)
    world = World(rig, client, tmp_path)
    world.setting(mirror)

    def run_ids(path: Path) -> tuple[str, ...]:
        units = path / "search" / "trial_units.parquet"
        if not units.is_file():
            return ()
        text = units.read_text(encoding="utf-8")
        if text == "broken":
            raise RunIdsUnreadable(str(units))
        return tuple(line for line in text.splitlines() if line)

    monkeypatch.setattr(rig.evaluation, "run_ids", run_ids)
    return world


def _card(
    world: World,
    card_id: str,
    experiment: str,
    *,
    phase: str,
    version: int = 1,
    mark: bool = True,
    **fields: Any,
) -> CardState:
    world.places.fix(card_id, "mac", "2026-12-12T00:00:00Z", mirror=mark)
    card = CardState(
        card_id=card_id,
        mouth="human",
        phase=phase,
        taken_at=format_time(world.rig.clock.now()),
        symbol="USDJPY",
        experiment=experiment,
        version=version,
    )
    for key, value in fields.items():
        setattr(card, key, value)
    if phase == "C13":
        issue = world.rig.github.create_issue(title="試験の止まり", body="", label="runner-stop")
        card.reasons.append(OpenReason("TOOL_FAILURE", issue, "試験", "2026-12-12T00:00:00Z"))
        card.return_phase = "C7"
    return card


def _save(world: World, *cards: CardState, recorded: bool = True) -> None:
    """状態を置く。終わって待つ PR の無いカードは、一巡の記録が main に入った形にする。"""
    store = StateStore(world.rig.paths.state_dir)
    if recorded:
        world.rig.world.record_finished(
            *(card.card_id for card in cards if card.phase == "C14" and card.pr is None)
        )
    for card in cards:
        store.save_card(card)
    store.save_global(
        GlobalState(
            boot_id="boot-1",
            cards=[card.card_id for card in cards],
            weekly_last_week="2026-11-16",
        )
    )


def _settled_places(world: World, card_id: str = MAC) -> set[str]:
    """片づけ済みの記録（消した・守りで残した）のある保存先。"""
    checks = world.rig.card(card_id)["checks"]
    return {
        *checks.get("deleted_places", []),
        *(item["place"] for item in checks.get("kept_places", [])),
    }


def _target(**fields: Any) -> dict[str, Any]:
    """片づけの対象のカード（C14・関門を通った・審査が「進めない」）の項目。"""
    return {"review": "NOT_ADVANCE", "checks": {"gate_passed": True}, **fields}


RUNNING = {"report.md": b"report", "search/ledger_execution.json": b"binding"}


# D40 §4.5 の表の行 1「1 歩（届く・食い違いなし）」


def test_row1_m0_unmarked_card_copies_only_the_binding_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13", mark=False))
    world.files(EXP, 1, RUNNING)
    world.step()
    assert world.s3(f"{V1}/search/ledger_execution.json") == b"binding"
    assert world.s3(f"{V1}/report.md") is None
    assert not result_manifest(world.rig.paths.cloud_dir, MAC).exists()


def test_row1_m0_marked_card_starts_copying_m1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, RUNNING)
    notes = world.step()
    assert world.s3(f"{V1}/report.md") == b"report"
    assert world.s3(f"{V1}/search/ledger_execution.json") == b"binding"
    assert any("Mac の結果の写しを S3 に置いた（書いた 1・消した 0）" in note for note in notes)
    assert not world.mx(MAC) and not world.places.results_on_s3(MAC)


def test_row1_m1_writes_changes_and_removes_gone_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13", version=2))
    base = world.files(EXP, 1, {**RUNNING, "old.md": b"old"})
    world.step()
    (base / "report.md").write_bytes(b"report 2")
    (base / "old.md").unlink()
    world.files(EXP, 2, {"report.md": b"v2"})
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report 2"
    assert world.s3(f"{V1}/old.md") is None
    assert world.s3(f"runs/experiments/{EXP}/v2/report.md") == b"v2"


def test_row1_m2_and_mx_copy_only_the_binding_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    m2 = _card(world, MAC, EXP, phase="C14", review="ADVANCE")
    mx = _card(world, OTHER, EXP2, phase="C13")
    _save(world, m2, mx)
    world.files(EXP, 1, RUNNING)
    world.files(EXP2, 1, {"report.md": b"mac"})
    memory_store(world.client).write(f"runs/experiments/{EXP2}/v1/report.md", b"foreign")
    world.step()  # M2 へ切り替え（対象外のカード）、MX に入る
    assert world.places.results_on_s3(MAC) and world.mx(OTHER)
    world.files(
        EXP, 1, {"report.md": b"changed after the switch", "search.1/ledger_execution.json": b"x"}
    )
    world.files(EXP2, 1, {"search/ledger_execution.json": b"mx binding", "more.md": b"m"})
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report"  # M2: 層 2 は何もしない
    assert world.s3(f"{V1}/search.1/ledger_execution.json") == b"x"  # 層 1 は写す
    assert world.s3(f"runs/experiments/{EXP2}/v1/search/ledger_execution.json") == b"mx binding"
    assert world.s3(f"runs/experiments/{EXP2}/v1/more.md") is None  # MX: 層 2 は何もしない


# 行 2「1 歩（届かない）」


@pytest.mark.parametrize("state", ["M0", "M1", "M2", "MX"])
def test_row2_an_unreachable_step_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    world = _world(tmp_path, monkeypatch)
    if state == "M2":
        card = _card(world, MAC, EXP, phase="C14", review="ADVANCE")
    else:
        card = _card(world, MAC, EXP, phase="C13", mark=state != "M0")
    _save(world, card)
    world.files(EXP, 1, RUNNING)
    if state == "MX":
        memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()
    before = (
        dict(world.client.objects),
        world.places.results_on_s3(MAC),
        world.mx(MAC),
        sorted(p.name for p in world.rig.paths.cloud_dir.rglob("*.json")),
    )
    world.files(EXP, 1, {"report.md": b"changed", "new.md": b"n"})
    world.client.fail("list_objects_v2")
    notes = world.step()
    world.client.faults.clear()
    assert any("研究の保存先に届かない" in note for note in notes)
    after = (
        dict(world.client.objects),
        world.places.results_on_s3(MAC),
        world.mx(MAC),
        sorted(p.name for p in world.rig.paths.cloud_dir.rglob("*.json")),
    )
    assert after == before
    world.step()  # 次の 1 歩でやり直す
    if state == "M1":
        assert world.s3(f"{V1}/new.md") == b"n"


# 行 3「S3 に自分が写していない別の中身の物（束縛の記録以外）」


def test_row3_m1_stops_only_this_card_and_notices_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"), _card(world, OTHER, EXP2, phase="C13"))
    world.files(EXP, 1, RUNNING)
    world.files(EXP2, 1, {"report.md": b"other"})
    world.step()
    memory_store(world.client).write(f"{V1}/extra.md", b"someone else")
    world.files(EXP, 1, {"report.md": b"report 2"})
    world.files(EXP2, 1, {"report.md": b"other 2"})
    world.step()
    assert world.mx(MAC) and not world.mx(OTHER)
    assert world.s3(f"{V1}/report.md") == b"report"  # 何も書かない
    assert world.s3(f"runs/experiments/{EXP2}/v1/report.md") == b"other 2"  # ほかのカードは写す
    assert world.global_reasons() == []  # 全体は止めない
    issues = world.mirror_issues()
    assert len(issues) == 1 and MAC in issues[0].body and issues[0].label == "runner-notice"
    assert "someone else" not in issues[0].body
    # 確認 5 の 1: 知らせの行と出来事はカードの名前と物の数だけ（物の名前は層 2 の記録に残る）。
    assert f"- カード {MAC}・食い違った物 1 個・" in issues[0].body
    assert "extra.md" not in issues[0].body
    assert world.manifest(MAC)["conflict"] == [f"{V1}/extra.md"]
    events = [
        json.loads(line)
        for line in world.rig.paths.events_path.read_text(encoding="utf-8").splitlines()
    ]
    stopped = [item for item in events if item["kind"] == "results_mirror_stopped"]
    assert [set(item) for item in stopped] == [{"at", "kind", "card", "objects"}]
    assert (stopped[0]["card"], stopped[0]["objects"]) == (MAC, 1)
    world.step()  # MX のまま: 知らせは 1 回
    assert len(world.mirror_issues()) == 1 and not issues[0].comments


def test_row3_m0_and_m2_do_not_look_at_foreign_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    m0 = _card(world, MAC, EXP, phase="C13", mark=False)
    m2 = _card(world, OTHER, EXP2, phase="C14", review="ADVANCE")
    _save(world, m0, m2)
    world.files(EXP, 1, RUNNING)
    world.files(EXP2, 1, {"report.md": b"other"})
    world.step()
    assert world.places.results_on_s3(OTHER)
    memory_store(world.client).write(f"{V1}/extra.md", b"someone else")
    memory_store(world.client).write(f"runs/experiments/{EXP2}/v1/extra.md", b"someone else")
    world.step()
    assert not world.mx(MAC) and not world.mx(OTHER) and world.mirror_issues() == []
    assert world.places.results_on_s3(OTHER)


# 行 4「同（束縛の記録）」


@pytest.mark.parametrize("state", ["M0", "M1", "M2", "MX"])
def test_row4_a_foreign_binding_record_stops_everything_and_keeps_layer_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    world = _world(tmp_path, monkeypatch)
    if state == "M2":
        card = _card(world, MAC, EXP, phase="C14", review="ADVANCE")
    else:
        card = _card(world, MAC, EXP, phase="C13", mark=state != "M0")
    _save(world, card)
    world.files(EXP, 1, {"report.md": b"report"})
    if state == "MX":
        memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()
    key = "runs/experiments/f/v1/search/ledger_execution.json"
    world.files("f", 1, {"search/ledger_execution.json": b"mac"})
    memory_store(world.client).write(key, b"moved")
    world.files(EXP, 1, {"later.md": b"later"})
    world.step()
    assert world.global_reasons() == ["BINDING_MIRROR_CONFLICT"]
    assert world.places.results_on_s3(MAC) is (state == "M2")
    assert world.mx(MAC) is (state == "MX")
    # M1 の層 2 は全体の停止の間も続く（仮置き 16）。
    assert (world.s3(f"{V1}/later.md") == b"later") is (state == "M1")
    del world.client.objects[key]
    world.step()
    assert world.global_reasons() == []


# 行 5〜7: 正本の切り替え


def test_row5_a_target_card_switches_after_its_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", **_target()))
    world.files(EXP, 1, RUNNING)
    world.step()  # 写しは一致したが、片づけの記録がまだ（同じ 1 歩の後の片づけで記録がそろう）
    assert not world.places.results_on_s3(MAC)
    assert _settled_places(world) == {"run:v1", "repro:v1"}
    world.step()
    assert world.places.results_on_s3(MAC)
    assert (world.repo / V1 / "report.md").is_file()  # 手元の写しは消さない（仮置き 10）
    assert any(
        json.loads(line)["kind"] == "results_switched"
        for line in world.rig.paths.events_path.read_text(encoding="utf-8").splitlines()
    )


def test_row6_a_target_card_with_an_open_report_pr_waits_for_the_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    rig = world.rig
    branch_head = rig.world.derive(rig.world.main, {"docs/x.md": b"x"})
    rig.world.branches["runner/report"] = branch_head
    number = rig.world.open_pr("runner/report", "report", "")
    rig.world.prs[number].merge_refusal = "試験: まだ merge しない"
    card = _card(world, MAC, EXP, phase="C14", **_target(pr={"number": number, "kind": "report"}))
    _save(world, card)
    world.files(EXP, 1, RUNNING)
    for _ in range(3):
        world.step()
    assert compare_results(
        LocalStore(world.repo), memory_store(world.client), (V1,)
    ).matched  # 一致している
    assert not world.places.results_on_s3(MAC)  # 片づけがまだなので切り替えない
    rig.world.prs[number].merge_refusal = None
    world.step()  # 報告の PR が merge され、片づけの記録がそろう
    world.step()
    assert world.places.results_on_s3(MAC)


@pytest.mark.parametrize(
    "fields",
    [
        {"review": "DEFERRED", "checks": {"gate_passed": True}, "outcome": "HUMAN_END"},
        {"review": None, "checks": {"gate_passed": True}},
        {"review": None, "checks": {}},
    ],
    ids=["deferred-ended", "no-review", "gate-not-passed"],
)
def test_row5_every_ending_that_is_not_a_candidate_switches_after_its_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    """D70-1 = A で片づけの対象に入ったカードも、片づけの後に切り替える（先に切り替えると、人間が
    手元の版のディレクトリを消した後に、消す run を見つけられない）。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", **fields))
    files = {**RUNNING, "search/trial_units.parquet": f"{RUN_A}\n".encode()}
    world.files(EXP, 1, files)
    detail = world.repo / "runs" / RUN_A / "trades.parquet"
    detail.parent.mkdir(parents=True)
    detail.write_bytes(b"t")
    world.step()
    assert not world.places.results_on_s3(MAC) and not detail.exists()
    world.step()
    assert world.places.results_on_s3(MAC)


def test_a_card_waiting_for_the_review_ledger_does_not_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """審査台帳が無くて片づけを待つカードは、切り替えも待つ（D70 の仮決定 22・23）。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", review=None, checks={}))
    world.files(EXP, 1, RUNNING)
    ledger = world.rig.world.exec_dir / "research/adoption_reviews.jsonl"
    ledger.unlink()
    runner = world.rig.runner()
    card = StateStore(world.rig.paths.state_dir).load_card(MAC)
    state = StateStore(world.rig.paths.state_dir).load_global()
    assert state is not None
    ctx = _Context(state, {MAC: card}, world.rig.clock.now(), world.rig.world.main)
    assert not runner._switch_ready(ctx, card)
    ledger.write_bytes(b"")
    runner._tidy(ctx)
    assert runner._switch_ready(ctx, card)


def test_a_switched_card_without_its_local_copy_is_kept_not_marked_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """この変更の前に正本を S3 に切り替え、人間が手元の版のディレクトリを消した終わったカード:
    使った run を見つけられないので、run の詳細を消さず、「残した」と記録する（D70 §3.1）。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", review=None, checks={}))
    world.places.switch_results(MAC, "2026-12-12T00:00:00Z")
    detail = world.repo / "runs" / RUN_A / "trades.parquet"
    detail.parent.mkdir(parents=True)
    detail.write_bytes(b"t")
    world.step()
    (kept,) = world.rig.card(MAC)["checks"]["kept_places"]
    assert (kept["place"], kept["reason"]) == ("run:v1", "NO_SEARCH_RECORD")
    assert detail.exists()


@pytest.mark.parametrize(
    "fields",
    [
        {"review": "ADVANCE", "checks": {"gate_passed": True}, "outcome": "FINAL_DONE"},
        {"review": "ADVANCE", "checks": {"gate_passed": True}, "outcome": "HUMAN_DECLINED"},
        {"review": None, "checks": {}},
    ],
    ids=["advance-final", "advance-declined", "not-recorded-on-main"],
)
def test_row7_a_card_outside_the_cleanup_switches_without_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    """片づけが起きないカード（候補のカードと、一巡の記録が main に無いまま待つ PR も無いカード）
    は、片づけを待たずに切り替わる（待つと永久に切り替わらない）。"""
    world = _world(tmp_path, monkeypatch)
    _save(
        world,
        _card(world, MAC, EXP, phase="C14", **fields),
        recorded=fields["review"] == "ADVANCE",
    )
    world.files(EXP, 1, RUNNING)
    world.step()
    assert world.places.results_on_s3(MAC)
    assert "deleted_places" not in world.rig.card(MAC)["checks"]


def test_rows5_to_7_mx_and_unmarked_cards_never_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    mx = _card(world, MAC, EXP, phase="C14", review="ADVANCE")
    m0 = _card(world, OTHER, EXP2, phase="C14", review="ADVANCE", mark=False)
    _save(world, mx, m0)
    world.files(EXP, 1, {"report.md": b"mac"})
    world.files(EXP2, 1, {"report.md": b"mac"})
    memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()
    world.step()
    assert world.mx(MAC) and not world.places.results_on_s3(MAC)
    assert not world.places.results_on_s3(OTHER)


def test_a_switch_finds_a_changed_copy_and_stops_instead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切り替えの前の突き合わせで、自分が写した物が S3 で書き換えられていたら切り替えずに MX。
    S3 から消えていたら次の 1 歩で書き直して切り替える。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, {**RUNNING, "gone.md": b"g"})
    world.step()
    memory_store(world.client).write(f"{V1}/report.md", b"rewritten on s3")
    del world.client.objects[f"{V1}/gone.md"]
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(MAC)
    card.phase, card.reasons, card.review = "C14", [], "ADVANCE"
    store.save_card(card)
    world.step()
    assert world.mx(MAC) and not world.places.results_on_s3(MAC)
    assert len(world.mirror_issues()) == 1
    memory_store(world.client).delete(f"{V1}/report.md")  # 人間が直した
    world.step()
    assert not world.mx(MAC)
    assert world.s3(f"{V1}/report.md") == b"report" and world.s3(f"{V1}/gone.md") == b"g"
    world.step()
    assert world.places.results_on_s3(MAC)


def test_a_local_change_after_this_steps_copy_does_not_stop_the_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D40 §8.2 の「実装の注意」(1): 同じ 1 歩の中で、層 2 が写した後・切り替えの突き合わせの前に
    手元が変わっても、S3 の中身が自分の書いた物のままなら写しを止めず（MX にせず）、次の 1 歩で
    書き直してから切り替える。"""
    from tools.ops.research_runner import runner as runner_module

    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", review="ADVANCE"))
    base = world.files(EXP, 1, {**RUNNING, "gone.md": b"g"})
    original = compare_results  # Voyager Research Engine が呼ぶのと同じ関数

    def change_then_compare(*args: Any, **kwargs: Any) -> Any:
        (base / "report.md").write_bytes(b"changed after the copy")
        (base / "gone.md").unlink(missing_ok=True)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runner_module, "compare_results", change_then_compare)
        notes = world.step()
    assert not world.mx(MAC) and not world.places.results_on_s3(MAC)
    assert world.mirror_issues() == []
    assert any("写した後に手元が変わった物 2" in note for note in notes)
    world.step()
    assert world.s3(f"{V1}/report.md") == b"changed after the copy"
    assert world.s3(f"{V1}/gone.md") is None
    assert world.places.results_on_s3(MAC) and not world.mx(MAC)


def test_a_binding_record_mismatch_before_the_switch_stops_this_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人間の決定 D1 a: 切り替えの直前に束縛の記録だけが S3 と合わない（S3 にだけある束縛の記録。
    層 1 の全体の停止にならない型）ときも、切り替えず、そのカードの写しを止めて知らせる。束縛の
    記録は層 1 が写し続け、合うようになれば写しが続いて切り替わる。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, RUNNING)
    world.step()
    extra = f"{V1}/search.3/ledger_execution.json"
    memory_store(world.client).write(extra, b"only on s3")
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(MAC)
    card.phase, card.reasons, card.review = "C14", [], "ADVANCE"
    store.save_card(card)
    world.step()
    assert world.mx(MAC) and not world.places.results_on_s3(MAC)
    assert world.global_reasons() == []  # 層 1 の全体の停止の条件は変えない
    issues = world.mirror_issues()
    assert len(issues) == 1 and MAC in issues[0].body
    # 止めている間: 層 2 は書かず、束縛の記録は層 1 が写し続ける。
    world.files(EXP, 1, {"report.md": b"later", "search.1/ledger_execution.json": b"x"})
    world.step()
    assert world.mx(MAC)
    assert world.s3(f"{V1}/report.md") == b"report"
    assert world.s3(f"{V1}/search.1/ledger_execution.json") == b"x"
    assert len(world.mirror_issues()) == 1 and not issues[0].comments
    del world.client.objects[extra]  # 人間が直した
    world.step()
    assert not world.mx(MAC)
    assert world.s3(f"{V1}/report.md") == b"later"
    world.step()
    assert world.places.results_on_s3(MAC)


def _with_origin(world: World) -> dict[str, bytes]:
    """計算中の版の中身に、再現の起動の前に読む元の計算の結末の記録を足した物（D56 §4.1）。"""
    return {**RUNNING, OUTCOME_FILE: origin_outcome(world.rig.world.main)}


def test_a_card_with_a_pending_reproduction_does_not_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人間の決定 D4 a: 棄却で終わったカードに再現の予約か実行中の再現があれば、正本を S3 に
    切り替えない（写しは続ける）。待つ理由の知らせの行は理由が出た 1 歩だけ。"""
    world = _world(tmp_path, monkeypatch)
    rejected = _card(
        world,
        MAC,
        EXP,
        phase="C14",
        outcome="GATE_FAILED",
        reservations=["reproduce"],
        checks={"repro_wanted": True},
    )
    _save(world, rejected)
    world.files(EXP, 1, _with_origin(world))
    notes = world.step()
    assert not world.places.results_on_s3(MAC)
    assert world.s3(f"{V1}/report.md") == b"report"  # 写しは続く
    assert sum("再現の計算の予約か実行中の再現" in note for note in notes) == 1
    world.files(EXP, 1, {"report.md": b"later"})
    notes = world.step()
    assert not world.places.results_on_s3(MAC)
    assert world.s3(f"{V1}/report.md") == b"later"
    assert not any("再現の計算の予約か実行中の再現" in note for note in notes)
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(MAC)
    assert "reproduce" in card.reservations or "reproduce" in card.procs
    card.reservations = [item for item in card.reservations if item != "reproduce"]
    card.procs.pop("reproduce", None)
    store.save_card(card)  # 再現が終わって拾われた後の形
    world.step()  # 片づけの記録がそろう（D70-1 = A で、棄却で終わったカードも片づけの対象）
    world.step()
    assert world.places.results_on_s3(MAC)


def _finished_with_reproduction(world: World) -> None:
    """棄却で終わったカード（C14）に再現の予約が残り、終わった後に再現が起動した形。"""
    rejected = _card(
        world,
        MAC,
        EXP,
        phase="C14",
        outcome="GATE_FAILED",
        reservations=["reproduce"],
        checks={"repro_wanted": True},
    )
    _save(world, rejected)
    world.files(EXP, 1, _with_origin(world))
    world.step()
    card = world.rig.card(MAC)
    assert "reproduce" in card["procs"] and not card["reservations"]  # 終わった後に起動した
    assert not world.places.results_on_s3(MAC)


def test_a_finished_cards_reproduction_end_is_picked_up_and_the_switch_follows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人間の決定 E1 a（D40 §8.7 の PR4-27）: 終わったカードの再現の終わり（一致）を拾い、
    「実行中」の印を消す。D4 a の待ちが外れて正本を S3 に切り替えられる。段・判定は変えない。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    prs = len(world.rig.world.routine())
    issues = len(world.rig.world.issues)
    world.rig.procs.finish("reproduce", 0)
    notes = world.step()
    assert any("終わったカードの再現の終わりを拾った（一致）" in note for note in notes)
    card = world.rig.card(MAC)
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]
    assert card["repro"] == "MATCH"
    assert card["phase"] == "C14" and card["outcome"] == "GATE_FAILED"
    assert not card["reasons"]
    assert len(world.rig.world.routine()) == prs  # 記録の PR（台帳）を作らない
    assert len(world.rig.world.issues) == issues  # 問いも知らせも作らない
    world.step()
    assert world.places.results_on_s3(MAC)
    assert world.rig.card(MAC)["phase"] == "C14"


def test_a_finished_cards_reproduction_refused_by_the_lock_is_relaunched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わったカードの再現がロックの拒否で終わった: 進行中のカードと同じく、不一致に数えず予約に
    戻して待つ（切り替えの待ちは続く）。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    first = world.rig.procs.by_kind("reproduce")
    world.rig.procs.finish("reproduce", world.rig.wrapper.locked_code)
    world.step()
    card = world.rig.card(MAC)
    assert "reproduce" not in card["procs"] and "reproduce" in card["reservations"]
    assert card["checks"]["repro_retry_after"]
    assert card["repro"] is None
    assert card["phase"] == "C14" and not card["reasons"]
    assert not world.places.results_on_s3(MAC)
    assert world.rig.procs.by_kind("reproduce") is first  # 15 分は待つ
    world.rig.step(20)  # 待ちが過ぎた: 実際に起動し直す
    again = world.rig.procs.by_kind("reproduce")
    assert again is not first
    card = world.rig.card(MAC)
    assert "reproduce" in card["procs"] and "reproduce" not in card["reservations"]
    assert "repro_retry_after" not in card["checks"]
    assert card["phase"] == "C14"
    assert not world.places.results_on_s3(MAC)
    world.rig.procs.finish("reproduce", 0)
    world.step()
    world.step()
    assert world.rig.card(MAC)["repro"] == "MATCH"
    assert world.places.results_on_s3(MAC)


def _repro_notices(world: World) -> list[Any]:
    return [issue for issue in world.rig.world.issues.values() if issue.title == REPRO_NOTICE_TITLE]


def _fail(world: World, vanish: bool) -> None:
    if vanish:
        world.rig.procs.alive_pids.discard(int(world.rig.procs.by_kind("reproduce")["pid"]))
    else:
        world.rig.procs.finish("reproduce", 6)


@pytest.mark.parametrize("vanish", [False, True])
def test_a_finished_cards_failed_reproduction_is_noticed_without_moving_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vanish: bool
) -> None:
    """人間の決定（D40 §0.5.12）「問い 2 は 1」「仮置き 1 は a」「仮置き 2 は a」: 終わったカードの
    再現が不一致の終了コードで終わったら「不一致」と記録し、終了コードを書かずに消えたら記録しない
    （未記録のまま）。どちらも印を消し、知らせの issue に 1 行書き、1 歩の知らせの行も出す。段・
    判定・台帳は動かさず、問わず、やり直さない。正本を S3 に切り替える待ちが外れる。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    _fail(world, vanish)
    prs = len(world.rig.world.routine())
    spawned = len(world.rig.procs.spawned)
    notes = world.step()
    reason = "終了コードを書かずに消えた" if vanish else "終了コード 6"
    recorded = "記録しなかった（未記録のまま）" if vanish else "「不一致」と記録した"
    lines = [note for note in notes if "終わったカードの再現が失敗で終わった" in note]
    assert len(lines) == 1 and reason in lines[0] and recorded in lines[0]
    card = world.rig.card(MAC)
    assert "reproduce" not in card["procs"] and "reproduce" not in card["reservations"]
    assert card["repro"] == (None if vanish else "MISMATCH")
    assert card["phase"] == "C14" and card["outcome"] == "GATE_FAILED"
    assert not card["reasons"] and card["return_phase"] is None
    assert len(world.rig.world.routine()) == prs  # 記録の PR（台帳）を作らない
    (issue,) = _repro_notices(world)
    assert issue.label == "runner-notice" and not issue.closed
    what = "途中で消えた（未記録のまま）" if vanish else "結果が一致しない（「不一致」と記録）"
    at = format_time(world.rig.clock.now())
    assert issue.body.endswith(f"\n\n- カード {MAC}・{what}・{at}\n")
    assert "終了コード" not in issue.body.split("\n\n")[-1]  # 行に終了コードの値を書かない
    assert [item.title for item in world.rig.world.open_issues()] == [REPRO_NOTICE_TITLE]
    notes = world.step()
    assert not any("終わったカードの再現が失敗で終わった" in note for note in notes)  # 1 回だけ
    assert len(world.rig.procs.spawned) == spawned  # やり直さない
    assert world.places.results_on_s3(MAC)
    assert len(_repro_notices(world)) == 1 and not issue.comments  # 二度書かない
    card = world.rig.card(MAC)
    assert card["phase"] == "C14" and card["repro"] == (None if vanish else "MISMATCH")


def test_the_failure_notice_appends_while_open_and_opens_a_new_issue_after_closing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """知らせの issue は Mac の結果の写しの知らせと同じ形: 開いていれば追記し、人間が閉じた後に
    新しく起きたら新しい issue を作る（`_notice_once`）。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    _fail(world, False)
    world.step()
    (first,) = _repro_notices(world)
    # 同じカードの次の再現（起動し直しの回が違う別の出来事）を、開いている issue に追記する。
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(MAC)
    card.repro = None
    card.reservations.append("reproduce")
    store.save_card(card)
    world.step()
    _fail(world, True)
    world.step()
    assert len(_repro_notices(world)) == 1
    assert [comment.body for comment in first.comments] == [
        f"- カード {MAC}・途中で消えた（未記録のまま）・{format_time(world.rig.clock.now())}"
    ]
    first.closed = True
    card = store.load_card(MAC)
    card.reservations.append("reproduce")
    store.save_card(card)
    world.step()
    _fail(world, False)
    world.step()
    issues = _repro_notices(world)
    assert len(issues) == 2 and not issues[1].closed and len(first.comments) == 1


def test_the_failure_is_picked_up_again_when_the_notice_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """知らせの issue に書けない 1 歩は、カードを変えずに（印を残して）次の 1 歩でやり直す。
    書いた後に状態を保存する前に止まっても、同じ出来事を二度書かない（記録の鍵）。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    _fail(world, False)

    original = world.rig.github.create_issue

    def refuse(**_: Any) -> int:
        raise ToolFailure("gh issue create: 502")

    monkeypatch.setattr(world.rig.github, "create_issue", refuse)
    notes = world.step()
    assert any("知らせの issue に書けない（次の 1 歩でやり直す）" in note for note in notes)
    card = world.rig.card(MAC)
    assert "reproduce" in card["procs"] and card["repro"] is None
    assert not world.places.results_on_s3(MAC)
    monkeypatch.setattr(world.rig.github, "create_issue", original)
    state_path = world.rig.paths.state_dir / "cards" / f"{MAC}.json"
    before = state_path.read_bytes()
    world.step()
    (issue,) = _repro_notices(world)
    assert world.rig.card(MAC)["repro"] == "MISMATCH"
    # 書いた後・状態を保存する前に止まった形: 記録には鍵があり、カードは前のまま（印が残る）。
    state_path.write_bytes(before)
    world.step()
    assert len(_repro_notices(world)) == 1 and not issue.comments
    card = world.rig.card(MAC)
    assert "reproduce" not in card["procs"] and card["repro"] == "MISMATCH"


def test_a_contract_that_cannot_be_read_leaves_the_finished_cards_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """包みの約束（ロックの拒否の終了コード）を読めない: 終わったカードの印を残して知らせの行だけ
    出し、次の 1 歩で読み直す（`_poll_finished_repro` の `ToolFailure` の枝）。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    world.rig.procs.finish("reproduce", 0)
    runner = world.rig.runner()
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(MAC)
    ctx = _Context(
        state=store.load_global() or GlobalState(),
        cards={MAC: card},
        now=world.rig.clock.now(),
        origin="",
    )

    original = world.rig.wrapper.contract

    def unreadable() -> Any:
        raise ToolFailure("包みの約束を読めない（試験）")

    monkeypatch.setattr(world.rig.wrapper, "contract", unreadable)
    runner._poll_finished_repro(ctx)
    assert ctx.notes == [
        f"{MAC}: 終わったカードの再現の終わりを読めない: 包みの約束を読めない（試験）"
    ]
    assert "reproduce" in card.procs and card.repro is None
    assert not _repro_notices(world)
    monkeypatch.setattr(world.rig.wrapper, "contract", original)
    world.step()
    assert world.rig.card(MAC)["repro"] == "MATCH"


def test_an_outside_job_of_a_finished_card_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """外の仕事の識別子（`job_id`）が付いた印（AWS の計算機の仕事）は、終わったカードでも読まない
    （AWS の動きは変えない）。終了コードがあっても印は残り、記録も変えない。"""
    world = _world(tmp_path, monkeypatch)
    state_dir = tmp_path / "outside-job"
    state_dir.mkdir()
    (state_dir / "exit_code.txt").write_text("6\n", encoding="utf-8")
    proc = {
        "attempt": 1,
        "started_at": "2026-12-12T00:00:00Z",
        "slots": 0,
        "state_dir": str(state_dir),
        "pid": None,
        "job_id": "job-outside-1",
    }
    card = _card(world, MAC, EXP, phase="C14", outcome="GATE_FAILED", procs={"reproduce": proc})
    _save(world, card)
    world.files(EXP, 1, RUNNING)
    notes = world.step()
    assert not any("終わったカードの再現" in note for note in notes)
    saved = world.rig.card(MAC)
    assert saved["procs"]["reproduce"]["job_id"] == "job-outside-1"
    assert saved["repro"] is None and saved["phase"] == "C14"
    assert not world.places.results_on_s3(MAC)


def test_a_finished_card_with_an_open_ending_pr_is_read_as_a_finished_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わりの PR が開いている終わったカードは 1 歩のカードの段を通るが、再現の終わりは終わった
    カードと同じに読む（D56 §5.7 の「終わった・Mac」の列。D40 の E1N3 を改めた）: 不一致と記録し、
    止めて問わず、段を動かさず、知らせる。"""
    world = _world(tmp_path, monkeypatch)
    _finished_with_reproduction(world)
    rig = world.rig
    branch = f"runner/done-{MAC}"
    rig.world.branches[branch] = rig.world.derive(rig.world.main, {"done.txt": b"done"})
    number = rig.world.open_pr(branch, f"[runner] {branch}", "本文")
    store = StateStore(rig.paths.state_dir)
    card = store.load_card(MAC)
    card.pr = {"kind": "done", "version": 1, "number": number}
    store.save_card(card)
    rig.procs.finish("reproduce", 6)
    notes = world.step()
    assert not any("終わったカードの再現の終わりを拾った" in note for note in notes)
    card = store.load_card(MAC)
    assert "reproduce" not in card.procs
    assert card.repro == "MISMATCH"
    assert card.phase == "C14" and not card.reasons and len(_repro_notices(world)) == 1


def test_rows5_and_6_a_target_card_in_mx_never_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """行 5・6 の MX のマス: 片づけの対象のカードが MX なら、片づけの前も後も切り替えない。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", **_target()))
    world.files(EXP, 1, RUNNING)
    memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()  # MX に入る。同じ 1 歩の片づけで記録がそろう
    assert world.mx(MAC) and not world.places.results_on_s3(MAC)
    assert _settled_places(world) == {"run:v1", "repro:v1"}
    world.step()
    world.step()
    assert world.mx(MAC) and not world.places.results_on_s3(MAC)


def test_row9_m0_stays_m0_and_keeps_layer_one_while_the_item_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """行 9 の M0 のマス: 項目が偽の間、印の無い終わったカードは写さず切り替えず、層 1 は続く。"""
    world = _world(tmp_path, monkeypatch, mirror=False)
    _save(world, _card(world, MAC, EXP, phase="C14", mark=False, review="ADVANCE"))
    world.files(EXP, 1, RUNNING)
    world.step()
    world.files(EXP, 1, {"search.1/ledger_execution.json": b"x"})
    world.step()
    assert world.s3(f"{V1}/search.1/ledger_execution.json") == b"x"
    assert world.s3(f"{V1}/report.md") is None
    assert not world.places.results_on_s3(MAC)
    assert not result_manifest(world.rig.paths.cloud_dir, MAC).exists()


# 切り替えのときの「消してよいものの一覧」（D40 §4.4・仮置き 10。人間の決定 2026-12-13 の Q1 (a)）


def _deletable(world: World, card_id: str) -> Path:
    return world.rig.paths.runner_dir / "switched" / f"{card_id}.json"


def test_the_switch_writes_the_list_of_local_version_dirs_matched_on_s3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C14", review="ADVANCE", version=3))
    world.files(EXP, 1, {**RUNNING, "console.log": b"log"})
    world.files(EXP, 2, {"report.md": b"v2", "final/1/attempts/1/a.json": b"a"})
    world.step()
    assert world.places.results_on_s3(MAC)
    data = json.loads(_deletable(world, MAC).read_text(encoding="utf-8"))
    assert data["card_id"] == MAC
    assert "束縛の記録" in data["note"] and "だけを消してはいけない" in data["note"]
    assert "最終検証" in data["note"] and "keep_version_dirs" in data["note"]
    # 手元に無い v3 は並べない。最終検証の前の試みの記録がある v2 は「消さない」の区分（D3 a）。
    assert [row["name"] for row in data["version_dirs"]] == [V1]
    v2 = f"runs/experiments/{EXP}/v2"
    assert [row["name"] for row in data["keep_version_dirs"]] == [v2]
    assert data["keep_version_dirs"][0]["final_attempts"] == 1
    row = data["version_dirs"][0]
    assert row["final_attempts"] == 0
    matched = {item["path"]: item for item in row["matched_on_s3"]}
    assert set(matched) == {f"{V1}/report.md", f"{V1}/search/ledger_execution.json"}
    assert matched[f"{V1}/report.md"]["sha256"] == sha256_hex(b"report")
    assert matched[f"{V1}/report.md"]["size"] == len(b"report")
    assert (row["files"], row["bytes"]) == (2, len(b"report") + len(b"binding"))
    # S3 に写さない決まりの物は一致した物に入れず、別に並べる（消すと失われる）。
    assert {item["path"] for item in row["not_on_s3"]} == {f"{V1}/console.log"}
    assert world.s3(f"{V1}/console.log") is None
    assert world.s3(f"{v2}/final/1/attempts/1/a.json") is None
    # 切り替えた後は書き直さない（その後に手元が変わっても）。
    before = _deletable(world, MAC).read_bytes()
    world.files(EXP, 1, {"report.md": b"changed later"})
    world.step()
    assert _deletable(world, MAC).read_bytes() == before


def test_the_list_is_not_written_without_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一致しない（写しを止めた）カード・切り替えていない実行中のカード・写しの項目が偽のときは、
    一覧を書かない。"""
    world = _world(tmp_path, monkeypatch)
    mx = _card(world, MAC, EXP, phase="C14", review="ADVANCE")
    running = _card(world, OTHER, EXP2, phase="C13")
    _save(world, mx, running)
    world.files(EXP, 1, RUNNING)
    world.files(EXP2, 1, {"report.md": b"r"})
    memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()
    world.step()
    assert world.mx(MAC) and not _deletable(world, MAC).exists()
    assert not _deletable(world, OTHER).exists()
    off = _world(tmp_path / "off", monkeypatch, mirror=False)
    _save(off, _card(off, MAC, EXP, phase="C14", review="ADVANCE"))
    off.files(EXP, 1, RUNNING)
    off.step()
    assert not off.places.results_on_s3(MAC) and not _deletable(off, MAC).exists()


def test_a_vanished_version_dir_of_a_copying_card_stops_and_notices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人間の決定 Q4 a（D40 §8.7 の PR4-11）: 写している（M1）カードの版のディレクトリが丸ごと手元
    から無くなったら、S3 の写しは残し、そのカードの写しを止めて知らせる。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, RUNNING)
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report"
    shutil.rmtree(world.repo / V1)
    world.step()  # 消さず、記録から外す
    assert world.s3(f"{V1}/report.md") == b"report"
    world.step()  # 自分が写した覚えの無い物になり、写しを止めて知らせる
    assert world.mx(MAC)
    assert world.s3(f"{V1}/report.md") == b"report"
    issues = world.mirror_issues()
    assert len(issues) == 1 and MAC in issues[0].body
    assert world.global_reasons() == []


def test_layer_one_results_are_applied_when_layer_two_becomes_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D40 §4.2.1: 層 2 の途中で研究の保存先に届かなくなっても、その 1 歩の層 1 の結果（全体の停止
    `BINDING_MIRROR_CONFLICT` の立て・外し）は当てる。"""
    from tests.fixtures.research_store import unreachable

    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, {"report.md": b"report"})
    key = "runs/experiments/f/v1/search/ledger_execution.json"
    world.files("f", 1, {"search/ledger_execution.json": b"mac"})
    memory_store(world.client).write(key, b"moved")
    original = world.client.list_objects_v2

    def layer_two_unreachable(**kwargs: Any) -> Any:
        if str(kwargs.get("Prefix", "")).startswith(f"{V1}/"):
            raise unreachable()
        return original(**kwargs)

    monkeypatch.setattr(world.client, "list_objects_v2", layer_two_unreachable)
    notes = world.step()
    assert world.global_reasons() == ["BINDING_MIRROR_CONFLICT"]
    assert any("研究の保存先に届かない" in note for note in notes)
    del world.client.objects[key]  # 人間が直した
    notes = world.step()
    assert world.global_reasons() == []
    assert any("束縛の記録の写しを S3 に置いた" in note for note in notes)
    assert world.s3(f"{V1}/report.md") is None  # 層 2 は届かないまま


def test_the_disk_list_does_not_fail_on_an_unreadable_place_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ディスク不足の止まりの一覧は、場所の記録を読めないカードがあっても失敗しない（止まりを
    立てる呼び出しの中なので）。その版は「共有を確かめられない」として出す。残す run を決める
    守りは消さない側（`None`）に倒れる。"""
    from tools.ops.research_runner.runner import _Context

    world = _world(tmp_path, monkeypatch)
    switched, _ = _shared_run(world)
    world.places.switch_results(MAC, "2026-12-12T00:00:00Z")
    broken = _card(world, OTHER, EXP2, phase="C13", mark=False)
    (world.rig.paths.cloud_dir / "places" / f"{OTHER}.json").write_text("{", encoding="utf-8")
    shutil.rmtree(world.repo / "runs" / "experiments" / EXP2)
    _save(world, switched, broken)
    memory_store(world.client).write(f"{V1}/search/trial_units.parquet", f"{RUN_A}\n".encode())
    runner = world.rig.runner()
    store = StateStore(world.rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    ctx = _Context(
        state=state,
        cards={card_id: store.load_card(card_id) for card_id in (MAC, OTHER)},
        now=world.rig.clock.now(),
        origin=world.rig.world.main,
    )
    lines = runner._disk_candidates(ctx, free=1, need=2)
    assert any("場所の記録" in line and "確かめられない" in line for line in lines)
    written = sorted((world.rig.paths.runner_dir / "disk").glob("*.json"))[-1]
    data = json.loads(written.read_text(encoding="utf-8"))
    assert f"runs/experiments/{EXP2}/v1" in data["unreadable_records"]
    states = {item["name"]: item["state"] for item in data["entries"] if item["category"] == "ii"}
    assert states[f"runs/{RUN_B}"] == "共有を確かめられない（場所の記録を読めない）"
    assert runner._protected_ids(ctx, set()) is None


# 行 8「人間が食い違いを直した後の 1 歩」


def test_row8_mx_returns_to_m1_after_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, RUNNING)
    memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()
    assert world.mx(MAC)
    world.client.objects[f"{V1}/report.md"] = (b"report", {})  # 手元と同じ中身にした
    world.step()
    assert not world.mx(MAC)
    world.files(EXP, 1, {"report.md": b"report 2"})
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report 2"
    # 知らせの記録から外れ、また止まれば新しく知らせる。
    memory_store(world.client).write(f"{V1}/extra.md", b"foreign again")
    world.step()
    assert world.mx(MAC)
    issue = world.mirror_issues()[0]
    assert len(issue.comments) == 1


# 行 9「写しの項目を偽に戻す PR」


def test_row9_turning_the_item_off_stops_layer_two_but_not_layer_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    m1 = _card(world, MAC, EXP, phase="C13")
    m2 = _card(world, OTHER, EXP2, phase="C14", review="ADVANCE")
    _save(world, m1, m2)
    world.files(EXP, 1, RUNNING)
    world.files(EXP2, 1, {"report.md": b"other"})
    world.step()
    assert world.places.results_on_s3(OTHER)
    world.setting(False)
    world.files(EXP, 1, {"report.md": b"report 2", "search.1/ledger_execution.json": b"x"})
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(MAC)
    card.phase, card.reasons, card.review = "C14", [], "ADVANCE"
    store.save_card(card)
    world.step()
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report"  # 層 2 は止まる（S3 の写しは残る）
    assert world.s3(f"{V1}/search.1/ledger_execution.json") == b"x"  # 層 1 は続く
    assert not world.places.results_on_s3(MAC)  # 偽の間は切り替えない
    assert world.places.results_on_s3(OTHER)  # M2 のまま
    assert world.rig.stores is not None
    assert world.rig.stores.for_card(OTHER) is world.rig.stores.remote
    # 真に戻すと、記録の続きで写して切り替える（本 PR の仮置き）。
    world.setting(True)
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report 2"
    assert world.places.results_on_s3(MAC)


def test_row9_mx_stays_mx_while_the_item_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, RUNNING)
    memory_store(world.client).write(f"{V1}/report.md", b"foreign")
    world.step()
    world.setting(False)
    del world.client.objects[f"{V1}/report.md"]
    world.step()
    assert world.mx(MAC)  # 層 2 が動かないので MX のまま
    assert world.s3(f"{V1}/search/ledger_execution.json") == b"binding"


def test_v_a_broken_setting_keeps_layer_one_and_skips_layer_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(v): `origin/main` の設定が壊れた 1 歩でも層 1 は写し、層 2 はその 1 歩だけ何もしない。"""
    world = _world(tmp_path, monkeypatch)
    _save(world, _card(world, MAC, EXP, phase="C13"))
    world.files(EXP, 1, RUNNING)
    world.setting(None, broken=True)
    notes = world.step()
    assert world.s3(f"{V1}/search/ledger_execution.json") == b"binding"
    assert world.s3(f"{V1}/report.md") is None
    assert any("計算の場所の設定を読めない" in note for note in notes)
    world.setting(True)
    world.step()
    assert world.s3(f"{V1}/report.md") == b"report"


# 行 10「人間が手元の版のディレクトリを一覧の名前どおり消した後の 1 歩」と、片づけの共有の守り


def _shared_run(world: World) -> tuple[CardState, CardState]:
    """切り替えた対象外のカード（MAC。手元の写しを消す）と、同じ run を使う片づけの対象のカード。"""
    switched = _card(world, MAC, EXP, phase="C14", review="ADVANCE", checks={"gate_passed": True})
    target = _card(world, OTHER, EXP2, phase="C14", mark=False, **_target())
    world.files(EXP, 1, {**RUNNING, "search/trial_units.parquet": f"{RUN_A}\n".encode()})
    world.files(EXP2, 1, {"search/trial_units.parquet": f"{RUN_A}\n{RUN_B}\n".encode()})
    for run in (RUN_A, RUN_B):
        (world.repo / "runs" / run).mkdir(parents=True)
        (world.repo / "runs" / run / "manifest.json").write_bytes(b"{}")
    return switched, target


def test_row10_the_cleanup_keeps_a_run_used_by_a_switched_card_after_its_copy_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(7) と仮置き 17: 切り替えた後に手元の版のディレクトリを消しても、同じ run を使うほかの
    カードの片づけはその run の詳細を消さない（S3 の探索の記録から守る）。S3 の写しも消さない
    （層 1）。"""
    world = _world(tmp_path, monkeypatch)
    switched, target = _shared_run(world)
    target.checks["deleted_places"] = []
    _save(world, switched, target)
    holder = {"pause": True}
    original = world.rig.runner

    def no_tidy_first() -> Any:
        runner = original()
        if holder["pause"]:
            monkeypatch.setattr(runner, "_tidy", lambda ctx: None)
        return runner

    monkeypatch.setattr(world.rig, "runner", no_tidy_first)
    world.step()
    assert world.places.results_on_s3(MAC)
    shutil.rmtree(world.repo / V1)  # 人間が一覧の名前どおり版のディレクトリごと消した
    holder["pause"] = False
    world.step()
    world.step()
    assert world.places.results_on_s3(MAC)
    assert world.s3(f"{V1}/search/ledger_execution.json") == b"binding"  # 層 1 は消さない
    assert (world.repo / "runs" / RUN_A).is_dir()  # 切り替えたカードが使う run は残る
    assert not (world.repo / "runs" / RUN_B).exists()  # 共有でない run は消える
    assert set(world.rig.card(OTHER)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}


def test_row10_without_s3_the_cleanup_waits_instead_of_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    switched, target = _shared_run(world)
    world.places.switch_results(MAC, "2026-12-12T00:00:00Z")
    _save(world, switched, target)
    shutil.rmtree(world.repo / V1)
    world.client.fail("list_objects_v2", times=20)
    notes = world.step()
    assert (world.repo / "runs" / RUN_A).is_dir() and (world.repo / "runs" / RUN_B).is_dir()
    assert "run:v1" not in world.rig.card(OTHER)["checks"].get("deleted_places", [])
    assert any("共有を確かめられない" in note for note in notes)


def test_the_disk_list_marks_runs_as_unconfirmed_while_s3_is_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D40 §4.4（v0.10）: 切り替えたカードがあり S3 に届かない 1 歩の消してよい候補の一覧は出し、
    run の詳細を「どの実験の版の探索の記録にも無い」とは書かない。届けば共有の守りを読む。"""
    world = _world(tmp_path, monkeypatch)
    switched, _ = _shared_run(world)
    world.places.switch_results(MAC, "2026-12-12T00:00:00Z")
    _save(world, switched)
    # 正本（S3）にだけ探索の記録が残り、手元の版のディレクトリは人間が消した。ほかの実験は無い。
    memory_store(world.client).write(f"{V1}/search/trial_units.parquet", f"{RUN_A}\n".encode())
    shutil.rmtree(world.repo / V1)
    shutil.rmtree(world.repo / "runs" / "experiments" / EXP2)
    from tools.ops.research_runner.runner import _Context

    def candidates(fail: bool) -> tuple[list[str], dict[str, Any]]:
        runner = world.rig.runner()
        store = StateStore(world.rig.paths.state_dir)
        state = store.load_global()
        assert state is not None
        ctx = _Context(
            state=state,
            cards={MAC: store.load_card(MAC)},
            now=world.rig.clock.now(),
            origin=world.rig.world.main,
        )
        if fail:
            world.client.fail("list_objects_v2", times=5)
        lines = runner._disk_candidates(ctx, free=1, need=2)
        world.client.faults.clear()
        written = sorted((world.rig.paths.runner_dir / "disk").glob("*.json"))[-1]
        data: dict[str, Any] = json.loads(written.read_text(encoding="utf-8"))
        written.unlink()
        return lines, data

    lines, data = candidates(fail=True)
    states = {item["name"]: item["state"] for item in data["entries"] if item["category"] == "ii"}
    assert states[f"runs/{RUN_A}"] == "共有を確かめられない（S3 に届かない）"
    assert V1 in data["unreadable_records"]
    assert any("S3 に届かない" in line for line in lines)
    lines, data = candidates(fail=False)
    assert data["unreadable_records"] == []
    card_entries = [item for item in data["entries"] if item["category"] == "i"]
    assert card_entries and card_entries[0]["paths"] == [f"runs/{RUN_A}"]
    states = {item["name"]: item["state"] for item in data["entries"] if item["category"] == "ii"}
    assert states[f"runs/{RUN_B}"] == "どの実験の版の探索の記録にも無い"


def test_without_switched_cards_the_cleanup_does_not_read_s3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch)
    _, target = _shared_run(world)
    _save(world, target)
    world.step()
    assert not (tmp_path / "workcopy" / "tidy-index").exists()
    assert set(world.rig.card(OTHER)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}


def test_with_a_switched_card_a_cleanup_without_candidates_does_not_read_s3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.6 の 1: 切り替えたカードがあっても、消す候補の run の詳細が手元に無い 1 歩の片づけは S3 の
    一覧を呼ばない（共有の検査が要る 1 歩だけ読む）。"""
    from tools.ops.research_runner.runner import _Context

    world = _world(tmp_path, monkeypatch)
    switched, target = _shared_run(world)
    world.places.switch_results(MAC, "2026-12-12T00:00:00Z")
    for run in (RUN_A, RUN_B):
        shutil.rmtree(world.repo / "runs" / run)  # 消す候補が無い
    _save(world, switched, target)
    runner = world.rig.runner()
    store = StateStore(world.rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    ctx = _Context(
        state=state,
        cards={card_id: store.load_card(card_id) for card_id in (MAC, OTHER)},
        now=world.rig.clock.now(),
        origin=world.rig.world.main,
    )
    world.client.calls.clear()
    runner._tidy(ctx)
    assert [name for name, _ in world.client.calls if name == "list_objects_v2"] == []
    assert not (tmp_path / "workcopy" / "tidy-index").exists()
    assert set(ctx.cards[OTHER].checks["deleted_places"]) == {"run:v1", "repro:v1"}


def test_an_unreadable_local_record_of_a_switched_card_keeps_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.6 の 3: 手元の探索の記録が壊れて読めず S3 は読めるときも、いまどおり消さずに待つ。"""
    world = _world(tmp_path, monkeypatch)
    switched, target = _shared_run(world)
    world.places.switch_results(MAC, "2026-12-12T00:00:00Z")
    _save(world, switched, target)
    world.files(EXP, 1, {"search/trial_units.parquet": b"broken"})
    memory_store(world.client).write(f"{V1}/search/trial_units.parquet", f"{RUN_A}\n".encode())
    world.step()
    assert (world.repo / "runs" / RUN_B).is_dir()
    assert "run:v1" not in world.rig.card(OTHER)["checks"].get("deleted_places", [])


# --- 取り出しの印（D40 §4.5 の注。`_intake` の 1 か所） -----------------------------------------


@pytest.mark.parametrize(("row", "place"), [(4, "mac"), (1, "aws")])
def test_auto_placement_marks_a_card_fixed_to_the_mac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: int, place: str
) -> None:
    """D40 §4.5 の注: `place: auto` の振り分けで Mac に固定したカードにも、写しの項目が真なら
    「写しの対象」の印を書く（`place` の設定の値に依らない）。AWS に固定したカードには書かない。
    振り分けの監査の項目（実装 PR 3）は同じ記録に残る。"""
    from tests.fixtures.research_runner import CARD_ID
    from tests.unit.tools.test_research_runner_intake_placement import (
        _auto_yaml,
        _record,
        _row_world,
        _set_row,
    )

    world, step = _row_world(tmp_path, monkeypatch, _auto_yaml(mirror_mac_results=True))
    _set_row(row, world.rig, world)
    step()
    record = _record(world.rig, CARD_ID)
    assert record["place"] == place and record["rule"]
    assert (record.get(MIRROR_MARK) is True) is (place == "mac")


@pytest.mark.parametrize("mirror", [True, False, None])
def test_intake_marks_a_mac_card_only_while_the_item_is_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: bool | None
) -> None:
    from tests.fixtures.research_runner import CARD_ID, QUEUE, RAW

    world = _world(tmp_path, monkeypatch, mirror=mirror)
    world.rig.world.put_on_main({QUEUE: RAW})
    world.step()
    record = json.loads(
        (world.rig.paths.cloud_dir / "places" / f"{CARD_ID}.json").read_text(encoding="utf-8")
    )
    assert record["place"] == "mac"
    if mirror:
        assert record[MIRROR_MARK] is True
    else:
        assert set(record) == {"card_id", "place", "fixed_at"}  # いまと同じ中身


# --- 組み立てた Voyager Research Engine（`cli.build_runner`）を通す流れ（D40 §8.3 の
# (5)・(6)・(7)） -------------
#
# 1 歩ごとに `cli.build_runner` で Voyager Research Engine を組み立て、
# git・GitHub・起動・エージェント・関門の口だけを偽物に
# 替える（`tests/fixtures/assembled_runner.py`）。組み立てがエージェントの口と関門の口に同じ保存先の
# 口を渡していることも 1 歩ごとに確かめる。


def _assembled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mirror: bool = True
) -> tuple[World, Callable[..., tuple[str, ...]]]:
    world = _world(tmp_path, monkeypatch, mirror=mirror)
    raw = _compute(mirror=mirror, workcopy=str(tmp_path / "workcopy"))
    step = assembled_steps(
        world.rig,
        monkeypatch,
        lambda: parse_compute(yaml.safe_load(raw)),
        client=world.client,
        machines=NoMachines(),
    )
    return world, step


def _built_stores(world: World) -> VersionStores:
    """いまの設定で組み立てた Voyager Research Engine の保存先の口（`assembled_steps`
    の差し替えのまま）。"""
    built = cli.build_runner(world.repo, world.rig.world.exec_dir, world.rig.paths.snapshots)
    assert built.ports.stores is not None
    return built.ports.stores


def test_flow5_a_mac_card_is_mirrored_and_switches_after_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(5): 写しの項目が真のとき、取り出した Mac のカードの版のディレクトリが偽の S3 に写り、C14 の
    後に正本が切り替わる（片づけの対象のカードは片づけの後）。"""
    from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW

    world, step = _assembled(tmp_path, monkeypatch)
    world.rig.world.put_on_main({QUEUE: RAW})
    step()
    step()
    assert world.rig.card(CARD_ID)["phase"] == "C4"
    assert world.places.mirror_target(CARD_ID)
    version_dir: Path = world.rig.wrapper.launched[0]["dir"]
    (version_dir / "search").mkdir(parents=True, exist_ok=True)
    (version_dir / "search" / "ledger_execution.json").write_bytes(b'{"execution": 1}')
    world.rig.wrapper.finish(0, 0, lines=2)
    step()
    key = f"runs/experiments/{EXPERIMENT}/v1"
    local = sorted(
        path.relative_to(world.repo).as_posix()
        for path in version_dir.rglob("*")
        if path.is_file() and path.name != "console.log"
    )
    assert local and all(world.s3(name) is not None for name in local)
    assert all(name.startswith(key) for name in local)
    stores = _built_stores(world)
    assert stores.for_card(CARD_ID) is stores.local
    store = StateStore(world.rig.paths.state_dir)
    card = store.load_card(CARD_ID)
    card.phase, card.review, card.reasons = "C14", "NOT_ADVANCE", []
    card.checks["gate_passed"] = True
    card.run, card.procs, card.pr, card.sending = None, {}, None, None
    store.save_card(card)
    world.rig.world.record_finished(CARD_ID)
    step()  # 片づけの記録がそろう
    assert not world.places.results_on_s3(CARD_ID)
    step()
    assert world.places.results_on_s3(CARD_ID)
    stores = _built_stores(world)
    assert stores.for_card(CARD_ID) is stores.remote


def test_flow6_layer_one_keeps_copying_with_the_item_false_or_unmarked_or_mx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(6): 写しの項目が偽のときと、項目が真で印の無い・MX の Mac のカードがあるときも、束縛の記録が
    偽の S3 に写り続ける（H15 (b) の層 1）。"""
    for mirror in (False, True):
        with monkeypatch.context() as patch:
            world, step = _assembled(tmp_path / f"m{mirror}", patch, mirror=mirror)
            unmarked = _card(world, MAC, EXP, phase="C13", mark=False)
            mx = _card(world, OTHER, EXP2, phase="C13")
            _save(world, unmarked, mx)
            world.files(EXP, 1, {"search/ledger_execution.json": b"unmarked"})
            world.files(EXP2, 1, {"search/ledger_execution.json": b"mx", "report.md": b"r"})
            memory_store(world.client).write(f"runs/experiments/{EXP2}/v1/report.md", b"foreign")
            step()
            assert world.mx(OTHER) is mirror
            world.files(EXP, 1, {"search.1/ledger_execution.json": b"unmarked 1"})
            world.files(EXP2, 1, {"search.1/ledger_execution.json": b"mx 1"})
            step()
            assert world.s3(f"{V1}/search.1/ledger_execution.json") == b"unmarked 1"
            assert world.s3(f"runs/experiments/{EXP2}/v1/search.1/ledger_execution.json") == b"mx 1"
            assert world.global_reasons() == []


def test_flow7_the_cleanup_keeps_a_run_of_a_switched_card_after_its_copy_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(7): 正本を切り替えたカードの手元の版のディレクトリを消した後、同じ run を使うほかの Mac の
    カードの片づけが、その run の詳細を残す（仮置き 17）。共有でない run の詳細は消える。"""
    world, step = _assembled(tmp_path, monkeypatch)
    switched = _card(world, MAC, EXP, phase="C14", review="ADVANCE", checks={"gate_passed": True})
    world.files(EXP, 1, {**RUNNING, "search/trial_units.parquet": f"{RUN_A}\n".encode()})
    _save(world, switched)
    step()
    assert world.places.results_on_s3(MAC)
    shutil.rmtree(world.repo / V1)  # 人間が一覧の名前どおり版のディレクトリごと消した
    target = _card(world, OTHER, EXP2, phase="C14", mark=False, **_target())
    world.files(EXP2, 1, {"search/trial_units.parquet": f"{RUN_A}\n{RUN_B}\n".encode()})
    for run in (RUN_A, RUN_B):
        (world.repo / "runs" / run).mkdir(parents=True)
        (world.repo / "runs" / run / "manifest.json").write_bytes(b"{}")
    _save(world, StateStore(world.rig.paths.state_dir).load_card(MAC), target)
    step()
    step()
    assert (world.repo / "runs" / RUN_A).is_dir()  # 切り替えたカードが使う run は残る
    assert not (world.repo / "runs" / RUN_B).exists()  # 共有でない run は消える
    assert set(world.rig.card(OTHER)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}
    assert world.s3(f"{V1}/search/ledger_execution.json") == b"binding"  # 層 1 は消さない
    stores = _built_stores(world)
    assert stores.for_card(MAC) is stores.remote
