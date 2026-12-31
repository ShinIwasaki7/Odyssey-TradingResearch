"""幅の表を人間が見る HTML を作るツール（D50 第5.5節。`tools/survey/spread_table_view.py`）。

人工の表だけを使う（値・倍率・日数はすべて作り話。一時フォルダに書く）。本物の表の版と
`data/spread_tables` は開かない。確かめること: 値が HTML に出て、標準出力・標準エラー・ログ・例外の
文には出ないこと。識別子とハッシュが合わなければ、値を解釈する前に止まること。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import spread_sealed
from odyssey_fx.marketdata.adapters import spread_table_store as store
from odyssey_fx.marketdata.domain import spread_table as sp
from tools.survey import spread_table as st
from tools.survey import spread_table_view as view

REPO: Final = Path(__file__).resolve().parents[2]
#: 目印の値（あり得ない大きさの作り話）と、どの出力にも出てはいけない文字の並び。
BASE, SPIKE = "0.0765432", "98761.1111"
POOLED, OWN = "7654321/1000000", "9871234/1000000"
SENTINELS: Final = ("0.0765432", "98761", "7654321", "7.654321", "9871234", "9.871234")
SPIKE_CELL: Final = ("EURJPY", "tue", 7)

Change = Callable[[dict[str, Any]], None]


def _row(symbol: str, period: str, kind: str, slot: int) -> sp.TableRow:
    if (symbol, kind, slot) == SPIKE_CELL:
        return sp.TableRow(symbol, period, kind, slot, Decimal(SPIKE), 41, 42, 43)
    return sp.TableRow(symbol, period, kind, slot, Decimal(BASE), 0, 77, 0)


def _write(
    tables: Path,
    *,
    symbols: tuple[str, ...] = st.PAIRS,
    split: str = "all",
    periods: tuple[str, ...] = ("all",),
    skip: tuple[str, str, int] | None = None,
    approval: Any = None,
    correction: bytes | None = None,
) -> str:
    """表のツールと同じ形・同じ識別子の計算で、人工の表の版を書く。"""
    rows = [
        _row(symbol, period, kind, slot)
        for symbol in symbols
        for period in periods
        for kind in sp.KIND_SETS["5"]
        for slot in range(sp.SLOTS_PER_DAY)
        if (symbol, kind, slot) != skip
    ]
    partitions = {symbol: sp.SymbolPartition(split, "5") for symbol in symbols}
    params = {"correction_form": "ratio_global", "correction_pooling": "per_pair"}
    inputs: dict[str, Any] = {"tick_files": {symbol: [] for symbol in st.TICK_PAIRS}}
    identity = sp.identity_material(rows, partitions, params, inputs)
    version = sp.version_id(identity)
    scopes = {
        "pooled": [{"key": None, "value": POOLED}],
        **{symbol: [{"key": None, "value": OWN}] for symbol in st.TICK_PAIRS},
    }
    if correction is None:
        correction = json.dumps({"correction": {"5": scopes}}).encode()
    table = sp.table_csv_bytes(rows)
    directory = tables / version
    directory.mkdir(parents=True)
    (directory / sp.TABLE_FILE).write_bytes(table)
    (directory / st.CORRECTION_FILE).write_bytes(correction)
    manifest = {
        "schema": sp.MANIFEST_SCHEMA,
        "id": version,
        "research_part_digest": identity["research_part_digest"],
        "identity": identity,
        "table": {"file": sp.TABLE_FILE, "sha256": _sha(table), "rows": len(rows)},
        "correction": {"file": st.CORRECTION_FILE, "sha256": _sha(correction)},
        "approval": approval,
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return version


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _edit(directory: Path, change: Change) -> None:
    path = directory / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    change(manifest)
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _hashes(directory: Path) -> dict[str, str]:
    """今ある 3 ファイルのハッシュ（無いファイルは、形だけ合う作り話のハッシュ）。"""
    names = ("manifest.json", sp.TABLE_FILE, st.CORRECTION_FILE)
    return {
        name: _sha((directory / name).read_bytes()) if (directory / name).is_file() else "0" * 64
        for name in names
    }


def _args(tables: Path, version: str, out: Path, record: dict[str, str] | None = None) -> list[str]:
    """命令の引数。`record` は実行の記録のハッシュ（無ければ今あるファイルのハッシュ）。"""
    expected = record or _hashes(tables / version)
    return [
        *("--tables-root", str(tables), "--version", version, "--out-dir", str(out)),
        *("--manifest-sha256", expected["manifest.json"]),
        *("--table-sha256", expected[sp.TABLE_FILE]),
        *("--correction-sha256", expected[st.CORRECTION_FILE]),
    ]


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> Callable[..., tuple[int, str]]:
    """ツールを実行する。目印の値が出力に出ないことと、表の保存先が変わらないことを毎回確かめる。"""

    def call(
        version: str, out: Path | None = None, record: dict[str, str] | None = None
    ) -> tuple[int, str]:
        tables = tmp_path / "tables"
        before = _snapshot(tables)
        capfd.readouterr()
        code = view.main(_args(tables, version, out or tmp_path / "view", record))
        stdout, stderr = capfd.readouterr()
        for sentinel in SENTINELS:
            assert sentinel not in stdout + stderr + caplog.text
        assert stderr == ""
        assert _snapshot(tables) == before
        if code != 0:
            assert stdout.splitlines()[-1].startswith("結果: 不合格（")
            assert not list(tmp_path.rglob("*.html"))
        return code, stdout

    return call


Run = Callable[..., tuple[int, str]]


@pytest.mark.parametrize(
    ("approval", "state"),
    [(None, "承認の前"), ({"by": "人工", "at_utc": "2026-12-20T00:00:00Z"}, "承認済み")],
)
def test_values_go_to_the_html_and_only_facts_go_to_the_terminal(
    tmp_path: Path, run: Run, approval: Any, state: str
) -> None:
    version = _write(tmp_path / "tables", approval=approval)
    code, out = run(version)
    assert code == 0
    directory = tmp_path / "tables" / version
    path = tmp_path.resolve() / "view" / f"spread_table_{version}.html"
    lines = out.splitlines()
    assert lines[0] == f"ツールのコミット: {st.built_from(REPO)['git_commit']}"
    assert lines[1].startswith("未コミットの直し: ")
    assert lines[2:] == [
        f"表の版の識別子: {version}（{state}）",
        *(
            f"{name} の SHA-256: {_sha((directory / name).read_bytes())}"
            for name in ("correction.json", "manifest.json", "table.csv")
        ),
        "通貨の数: 8、行の数: 3840",
        f"HTML: {path}",
        "結果: 合格（ハッシュが記録とも実行のログとも同じ表から HTML を作った）",
    ]
    html = path.read_text(encoding="utf-8")
    assert path.stat().st_mode & 0o777 == 0o600
    assert version in html and state in html
    # 飛び出しのマスは、図の読み取りと一覧の両方に、時刻と 3 つの日数つきで出る。
    assert (
        "<title>火曜に始まる取引日 18:45〜19:00\n"
        f"幅 {SPIKE}\ntick だけ 41 日・列だけ 42 日・両方 43 日</title>" in html
    )
    assert (
        f'<tr><th scope="row">18:45〜19:00</th><td>{SPIKE}</td><td>41</td><td>42</td><td>43</td>'
        "</tr>" in html
    )
    assert html.count(f"<td>{BASE}</td>") == 3839
    # 補正の値は、tick のある通貨が自分の通貨の値、ほかはまとめた値。
    sections = {s[:6]: s for s in html.split('<section id="')[1:]}
    assert tuple(sorted(sections)) == tuple(sorted(st.PAIRS))
    for symbol, text in sections.items():
        own = symbol in st.TICK_PAIRS
        assert ("<strong>9.871234</strong>" in text) is own
        assert ("<strong>7.654321</strong>" in text) is not own
        assert text.count('<polyline class="line"') == 1


def test_the_html_loads_nothing_from_outside(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables")
    assert run(version)[0] == 0
    ((_name, body),) = _snapshot(tmp_path / "view").items()
    html = body.decode("utf-8")
    assert "default-src 'none'" in html
    assert not re.search(r"https?:|//[a-z]|<script|<link|<img|<iframe|url\(|@import| src=", html)


def test_the_points_run_in_time_order_and_a_missing_cell_breaks_the_line(
    tmp_path: Path, run: Run
) -> None:
    version = _write(tmp_path / "tables", skip=("USDJPY", "mon", 3))
    assert run(version)[0] == 0
    ((_name, body),) = _snapshot(tmp_path / "view").items()
    (section,) = [s for s in body.decode().split('<section id="') if s.startswith("USDJPY")]
    runs = re.findall(r'<polyline class="line" points="([^"]+)"', section)
    assert [len(points.split()) for points in runs] == [96 + 3, 480 - 96 - 4]
    xs = [float(p.split(",")[0]) for points in runs for p in points.split()]
    assert xs == sorted(set(xs))
    assert section.count("<td>値なし</td>") == 1
    # 一覧は日曜に始まる取引日から、ニューヨーク 17 時の区分で始まる。
    assert section.index("値の一覧: 日曜に始まる") < section.index("値の一覧: 月曜に始まる")
    first = re.search(r'<tbody><tr><th scope="row">([^<]+)<', section)
    assert first is not None and first.group(1) == "17:00〜17:15"


def test_a_table_split_by_year_has_one_chart_per_year(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables", split="year", periods=("2019", "2023"))
    assert run(version)[0] == 0
    ((_name, body),) = _snapshot(tmp_path / "view").items()
    html = body.decode()
    assert html.count("<h3>2019 年</h3>") == html.count("<h3>2023 年</h3>") == 8


def test_the_height_of_a_point_follows_its_value(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables")
    table = view.load_verified(
        tmp_path / "tables", version, _hashes(tmp_path / "tables" / version)
    ).table
    chart = view._chart(table, "EURJPY", "all", Decimal(SPIKE))
    found = re.search(r'points="([^"]+)"', chart)
    assert found is not None
    ys = [float(p.split(",")[1]) for p in found.group(1).split()]
    spike = 2 * sp.SLOTS_PER_DAY + 7  # 日・月・火の 7 番の区分
    assert ys.index(min(ys)) == spike
    base = view._TOP + view._PLOT_HEIGHT
    # 縦軸の上の端は 100000（目盛り 20000 × 5）。
    assert ys[spike] == pytest.approx(base - view._PLOT_HEIGHT * 0.987611111, abs=0.06)
    assert ys[0] == pytest.approx(base, abs=0.06)


@pytest.mark.parametrize(
    ("top", "limit", "count"),
    [("0", "1", 2), ("0.0137", "0.015", 4), ("98761.1", "100000", 6), ("0.02", "0.02", 5)],
)
def test_the_axis_starts_at_zero_and_covers_the_top(top: str, limit: str, count: int) -> None:
    end, ticks = view._axis(Decimal(top))
    assert (end, len(ticks)) == (Decimal(limit), count)
    assert ticks[0] == 0 and ticks[-1] == end


def test_a_verified_table_cannot_be_changed_after_the_check(tmp_path: Path) -> None:
    """照らした後に、元の辞書を変えても描く中身は変わらず、公開した写像は書き換えられない。"""
    version = _write(tmp_path / "tables")
    loaded = view.load_verified(
        tmp_path / "tables", version, _hashes(tmp_path / "tables" / version)
    )
    ratios, hashes = dict(loaded.ratios), dict(loaded.hashes)
    verified = view.VerifiedTable(loaded.table, ratios, loaded.own, hashes, loaded.approved)
    before = view.render(verified)
    ratios["USDJPY"] = Fraction(1)
    hashes["table.csv"] = "0" * 64
    assert view.render(verified) == before == view.render(loaded)
    for held in (loaded, verified):
        for mapping in (held.ratios, held.hashes, held.table.cells, held.table.partitions):
            changeable: Any = mapping
            with pytest.raises(TypeError):
                changeable[next(iter(mapping))] = None
        assert isinstance(held.own, frozenset)


# --- 照らしが外れた・読めない -----------------------------------------------------------------


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """値を解釈した回数（表を読む口と、補正の値を読む口）。"""
    calls: list[str] = []
    rows, ratios = sp.rows_from_csv, spread_sealed._ratios

    def spy_rows(text: str) -> Any:
        calls.append("table")
        return rows(text)

    def spy_ratios(*args: Any) -> Any:
        calls.append("correction")
        return ratios(*args)

    monkeypatch.setattr(store, "rows_from_csv", spy_rows)
    monkeypatch.setattr(spread_sealed, "_ratios", spy_ratios)
    return calls


def test_the_spy_sees_a_normal_run(tmp_path: Path, run: Run, parsed: list[str]) -> None:
    assert run(_write(tmp_path / "tables"))[0] == 0
    assert parsed == ["table", "correction"]


@pytest.mark.parametrize("name", ["table.csv", "correction.json"])
@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_a_file_that_differs_from_its_record_stops_before_any_value_is_read(
    tmp_path: Path, run: Run, parsed: list[str], name: str, damage: str
) -> None:
    version = _write(tmp_path / "tables")
    path = tmp_path / "tables" / version / name
    if damage == "changed":
        path.write_bytes(path.read_bytes() + b"\n")
    else:
        path.unlink()
    code, out = run(version)
    assert code == 1
    assert f"{name} が読めないか、ハッシュが記録と違う" in out
    assert parsed == []


@pytest.mark.parametrize("name", ["manifest.json", "table.csv", "correction.json"])
def test_a_file_that_differs_from_the_run_record_stops_before_any_value_is_read(
    tmp_path: Path, run: Run, parsed: list[str], name: str
) -> None:
    """版の中の記録とは合っていても、実行の記録のハッシュと違えば描かない。"""
    version = _write(tmp_path / "tables")
    record = {**_hashes(tmp_path / "tables" / version), name: "f" * 64}
    code, out = run(version, record=record)
    assert code == 1
    assert f"{name} のハッシュが、渡した実行のログのハッシュと違う" in out
    assert parsed == []


def test_a_correction_changed_together_with_its_record_stops(
    tmp_path: Path, run: Run, parsed: list[str]
) -> None:
    """補正の値と記録が一緒に書き換わると識別子では分からないが、実行の記録で止まる。"""
    version = _write(tmp_path / "tables")
    directory = tmp_path / "tables" / version
    record = _hashes(directory)
    body = (directory / "correction.json").read_bytes().replace(OWN.encode(), b"3/1")
    (directory / "correction.json").write_bytes(body)
    _edit(directory, lambda manifest: manifest["correction"].update(sha256=_sha(body)))
    code, out = run(version, record=record)
    assert code == 1
    assert "実行のログのハッシュと違う" in out
    assert parsed == []


def test_after_the_approval_the_hash_of_the_approved_record_is_passed(
    tmp_path: Path, run: Run
) -> None:
    """承認の欄を埋めると記録のハッシュだけが変わる。承認済みの記録のハッシュなら通る。"""
    version = _write(tmp_path / "tables")
    directory = tmp_path / "tables" / version
    before = _hashes(directory)
    approval = {"by": "人工", "at_utc": "2026-12-20T00:00:00Z"}
    _edit(directory, lambda manifest: manifest.update(approval=approval))
    code, out = run(version, record=before)
    assert code == 1
    assert "manifest.json のハッシュが、渡した実行のログのハッシュと違う" in out
    after = _hashes(directory)
    assert {name for name in before if before[name] != after[name]} == {"manifest.json"}
    assert run(version, record=after)[0] == 0


@pytest.mark.parametrize("name", ["manifest.json", "table.csv", "correction.json"])
def test_a_malformed_hash_of_the_run_record_stops(tmp_path: Path, run: Run, name: str) -> None:
    version = _write(tmp_path / "tables")
    record = {**_hashes(tmp_path / "tables" / version), name: "ABC"}
    code, out = run(version, record=record)
    assert code == 1
    assert f"{name} のハッシュ（実行のログの値）は、小文字の 16 進 64 文字で渡す" in out


@pytest.mark.parametrize("name", ["--manifest-sha256", "--table-sha256", "--correction-sha256"])
def test_the_hashes_of_the_run_record_cannot_be_left_out(tmp_path: Path, name: str) -> None:
    args = _args(tmp_path / "tables", "a" * 64, tmp_path / "view")
    at = args.index(name)
    with pytest.raises(SystemExit) as stopped:
        view.main(args[:at] + args[at + 2 :])
    assert stopped.value.code == 2


def _other_id(manifest: dict[str, Any]) -> None:
    manifest["id"] = "0" * 64


def _other_identity(manifest: dict[str, Any]) -> None:
    manifest["identity"]["rows"] = 1


@pytest.mark.parametrize("change", [_other_id, _other_identity])
def test_a_record_that_does_not_match_the_named_version_stops(
    tmp_path: Path, run: Run, parsed: list[str], change: Change
) -> None:
    version = _write(tmp_path / "tables")
    _edit(tmp_path / "tables" / version, change)
    code, out = run(version)
    assert code == 1
    assert "名指しの識別子と合わない" in out
    assert parsed == []


def test_another_version_under_the_named_folder_stops(
    tmp_path: Path, run: Run, parsed: list[str]
) -> None:
    """古い表と古い記録の組を、名指しの識別子の名前のフォルダに置いても通らない。"""
    version = _write(tmp_path / "tables")
    named = "a" * 64
    (tmp_path / "tables" / version).rename(tmp_path / "tables" / named)
    code, out = run(named)
    assert code == 1
    assert "名指しの識別子と合わない" in out
    assert parsed == []


@pytest.mark.parametrize("version", ["b" * 64, "../tables", "A" * 64, ""])
def test_an_absent_or_malformed_version_stops(tmp_path: Path, run: Run, version: str) -> None:
    _write(tmp_path / "tables")
    assert run(version)[0] == 1


def test_a_broken_record_stops_without_showing_its_text(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables")
    path = tmp_path / "tables" / version / "manifest.json"
    path.write_text(f"{{{SPIKE}", encoding="utf-8")
    code, out = run(version)
    assert code == 1
    assert "表の版の記録が読めない（JSONDecodeError）" in out


@pytest.mark.parametrize("where", ["identity", "folder"])
def test_a_version_with_the_sealed_part_is_refused_before_its_files_are_opened(
    tmp_path: Path,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    """2024 年以降の部分を足した後継の版は、識別子が合っていても、値のファイルを開かない。"""
    tables = tmp_path / "tables"
    version = _write(tables)
    if where == "folder":
        (tables / version / "sealed").mkdir()
    else:
        path = tables / version / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["identity"]["sealed_part"] = {"status": "INGESTED"}
        successor = sp.version_id(manifest["identity"])
        manifest["id"] = successor
        path.write_text(json.dumps(manifest), encoding="utf-8")
        (tables / version).rename(tables / successor)
        version = successor
    opened: list[object] = []
    monkeypatch.setattr(store, "read_recorded_file", lambda *args: opened.append(args))
    code, out = run(version)
    assert code == 1
    assert "開く前に止めた" in out
    assert opened == []


def test_rows_that_cannot_be_read_stop_even_when_the_hash_matches(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables")
    directory = tmp_path / "tables" / version
    body = (directory / "table.csv").read_bytes().replace(SPIKE.encode(), f"{SPIKE}x".encode())
    (directory / "table.csv").write_bytes(body)
    _edit(directory, lambda manifest: manifest["table"].update(sha256=_sha(body)))
    code, out = run(version)
    assert code == 1
    assert "表を読むコードが、記録か table.csv を断った" in out


@pytest.mark.parametrize(
    "body",
    [
        f"{{{OWN}".encode(),
        json.dumps({"correction": {"5": {"pooled": [{"key": None, "value": OWN + "x"}]}}}).encode(),
    ],
)
def test_a_correction_that_cannot_be_read_stops(tmp_path: Path, run: Run, body: bytes) -> None:
    version = _write(tmp_path / "tables", correction=body)
    code, out = run(version)
    assert code == 1
    assert "補正の値を読むコードが correction.json を断った" in out


@pytest.mark.parametrize("approval", [{}, {"by": SPIKE}, {"by": " ", "at_utc": "x"}, "", False])
def test_a_malformed_approval_is_refused_like_a_run_does(
    tmp_path: Path, run: Run, parsed: list[str], approval: Any
) -> None:
    """形の崩れた承認の欄を「承認済み」とは出さず、run が読む口と同じく断る。"""
    code, out = run(_write(tmp_path / "tables", approval=approval))
    assert code == 1
    assert "表を読むコードが、記録か table.csv を断った" in out
    assert "承認済み" not in out
    assert parsed == []


def test_a_table_without_all_eight_pairs_stops(tmp_path: Path, run: Run) -> None:
    code, out = run(_write(tmp_path / "tables", symbols=st.PAIRS[:7]))
    assert code == 1
    assert "8 通貨" in out


@pytest.mark.parametrize("where", ["_load", "_ratios", "render"])
def test_the_text_of_an_unexpected_error_is_never_shown(
    tmp_path: Path, run: Run, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """例外の文に値が入っていても、出るのは型の名前だけ。"""

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise ArithmeticError(f"value {SPIKE} {BASE}")

    owner = {"_load": store, "_ratios": spread_sealed, "render": view}[where]
    monkeypatch.setattr(owner, where, fail)
    code, out = run(_write(tmp_path / "tables"))
    assert code == 1
    assert "ArithmeticError" in out


# --- 書く場所 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_a_place_inside_a_git_work_tree_is_refused(tmp_path: Path, run: Run, kind: str) -> None:
    """`.git` がフォルダの作業フォルダも、ファイルの worktree も断る。"""
    version = _write(tmp_path / "tables")
    tree = tmp_path / "tree"
    tree.mkdir()
    if kind == "folder":
        (tree / ".git").mkdir()
    else:
        (tree / ".git").write_text("gitdir: 人工\n", encoding="utf-8")
    code, out = run(version, tree / "a" / "b")
    assert code == 1
    assert "git の worktree の中" in out
    assert not (tree / "a").exists()


def test_a_place_inside_the_tables_is_refused(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables")
    code, out = run(version, tmp_path / "tables" / version)
    assert code == 1
    assert "表の保存先の中" in out


def test_an_existing_html_is_not_overwritten(tmp_path: Path, run: Run) -> None:
    version = _write(tmp_path / "tables")
    assert run(version)[0] == 0
    before = _snapshot(tmp_path / "view")
    code = view.main(_args(tmp_path / "tables", version, tmp_path / "view"))
    assert code == 1
    assert _snapshot(tmp_path / "view") == before


def test_a_failed_write_leaves_no_partial_html(tmp_path: Path) -> None:
    path = tmp_path / "view" / "x.html"
    with pytest.raises(UnicodeEncodeError):
        view._write_new(path, "\ud800")
    assert not path.exists()
