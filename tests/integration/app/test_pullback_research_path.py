"""押し目買いの戦略（D36 §8.1 の配線）のカードを、カードの機械の検査 → 事前登録 → `experiment run`
→ 記録 → 道具まで通す（D36 §6 の 1・7・8、§8.1・§8.3。実装 PR 4 の後半 4b）。

1. **カードの機械の検査**: D36 §8.1 の配線（`tests/fixtures/strategy/pullback_path.py`）と D36-11 の
   格子 6 通りのカードが、本物のリポジトリの設定（現行の研究ポリシー・型板・部品のカタログ）に
   当てた検査を通り、6 通りすべてがコンパイルできる。履歴窓の最大は 4 時間足 180 本 = 30 日
   （日足 60 本の決まりの内側。D36 §5.1）。複雑さは D36 §8.1 の手計算（部品の種類 13・使用箇所 16・
   パラメータ 22・判断を出す使用箇所 8）と同じで、上限（30・36・33・18）の内側。
   同じ配線の本物のカード（D36 §8）が登録された後も確かめられるように、既出の規則との重なりの
   照合からは、この配線と同じ規則の登録済みの出どころだけを隠す（`_WithoutSameRule`）。
2. **事前登録 → run**: 検査が作った事前登録の戦略の宣言（生成物のバイト列）を、人工の 1 分足
   （値動き A）から受け入れ・承認した MT5 経路の snapshot に対して、書式 v2 の単一実行の実験設定で
   `odyssey-fx experiment run` に通す（設定の読込 → コンパイル → 実行 → 記録）。記録の表
   （ファイル）に、入りと、4 時間足の終値が押し安値を割った確定での手仕舞いが残る。
3. **図と読み戻し**: 図の線の名前（D36 §4.11）と、読み戻しが同じ部品の別の出力（新しい買いを止める
   上昇の判定と、手仕舞いに使う押し安値を割っていないか）を読み分けること。

生成物の探索の実験設定（研究ポリシー・格子・fold）そのものは走らせない（PR 4a の仮置き 2 と同じ）。
値はすべて人工で、成績の値は確かめない（時刻・識別子・線の名前だけを見る）。
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.app.composition import complexity_profiles
from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import FileSystemResultRepository
from odyssey_fx.evaluation.application.ports import ColumnValueKind, TraceColumnSpec
from odyssey_fx.evaluation.domain.research_policy import ComplexityMeasures, measure_complexity
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from tests.fixtures.hypothesis_cards import REPO_ROOT, card_bytes
from tests.fixtures.mt5.workspace import Mt5Workspace, build_mt5_workspace
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.synthetic import market
from tools.cards.sentences import describe_strategy
from tools.ops.hypothesis_cards.card import parse_card
from tools.ops.hypothesis_cards.frozen import thaw
from tools.ops.hypothesis_cards.history import measure_history
from tools.ops.hypothesis_cards.normalize import rule_digest
from tools.ops.hypothesis_cards.repo import DirView
from tools.ops.hypothesis_cards.screening import (
    CARD_DUPLICATE_RULE,
    Screening,
    known_rule_digests,
    screen_card,
)
from tools.viewer import trade_charts as tc

CALENDAR = market.calendar()
STARTS = pp.hour_starts(CALENDAR)
A = pp.PATH_A
_S = ColumnValueKind.STRING


@dataclass(frozen=True, slots=True)
class _WithoutSameRule:
    """本物のリポジトリから、この配線と同じ規則の登録済みの出どころ（戦略の宣言・カード）だけを
    隠した時点。

    人工のカードは本物のカード（D36 §8 の USDJPY の配線）と同じ部品・接続・通貨なので、本物が
    登録される（実行器の事前登録で `configs/strategies/` と `research/hypotheses/taken/` に
    入る）と、既出の規則との重なりの検査（`CARD_DUPLICATE_RULE`）で落ちる。この試験が確かめるのは配線の
    カードが検査を通り格子が 6 通りになることなので、同じ規則の登録だけを隠す。ほかの既出の規則・
    研究ポリシー・型板はそのまま読み、重なりの検査そのものも当てる。
    """

    base: DirView
    hidden: frozenset[str]

    def read(self, path: str) -> bytes | None:
        return None if path in self.hidden else self.base.read(path)

    def list(self, prefix: str) -> tuple[str, ...]:
        return tuple(path for path in self.base.list(prefix) if path not in self.hidden)


def _view() -> _WithoutSameRule:
    base = DirView(REPO_ROOT)
    own = rule_digest(thaw(parse_card(card_bytes(pp.card_data())).strategy))
    same = known_rule_digests(base).digests.get(own, ())
    return _WithoutSameRule(base, frozenset(same))


def _screen() -> Screening:
    return screen_card(_view(), card_bytes(pp.card_data()))


# --- 1. カードの機械の検査（D36 §6 の 1、§8.1・§8.3） ------------------------------------------


def test_the_card_passes_the_check_with_the_six_trial_grid() -> None:
    result = _screen()
    assert result.passed, (result.reason, result.problems)
    assert result.verification is not None
    assert (result.verification.trial_count, result.verification.rejected_count) == (6, 0)


def test_only_registered_copies_of_this_wiring_are_hidden() -> None:
    """隠したのは同じ規則の登録だけで、本物のリポジトリのままなら重なりの検査がちょうどそれらを
    挙げる（隠す前の結果。同じ規則の登録が無い時点なら、隠すものも無く検査を通る）。
    """
    hidden = _view().hidden
    result = screen_card(DirView(REPO_ROOT), card_bytes(pp.card_data()))
    if not hidden:
        assert result.passed, (result.reason, result.problems)
        return
    assert result.reason == CARD_DUPLICATE_RULE
    assert set(result.problems) == {f"既出の規則と同じ（{path}）" for path in hidden}


def test_every_trial_keeps_the_history_window_within_60_daily_bars() -> None:
    """履歴窓の最大は 4 時間足の窓 180 本 = 720 時間（日足 30 本。D36 §5.1）。

    格子のどの N でも同じ。
    """
    result = _screen()
    assert result.verification is not None and result.verification.loaded is not None
    timeframes = {
        item.ref: item for item in result.verification.loaded.environment.timeframe_defs.values()
    }
    measures = {measure_history(item, timeframes) for item in result.verification.compiled}
    assert {item.longest for item in measures} == {timedelta(days=30)}
    assert all(item.within_limit for item in measures)


def test_the_complexity_matches_the_hand_count_of_d36() -> None:
    """D36 §8.1 の「複雑さ」の手計算と同じ。

    部品の種類 13・使用箇所 16・パラメータ 22・判断を出す使用箇所 8。
    """
    result = _screen()
    assert result.verification is not None
    for compiled in result.verification.compiled:
        profiles, unmeasured, _causes = complexity_profiles(compiled, INITIAL_CATALOG)
        measures = measure_complexity(profiles, unmeasured_outputs=unmeasured)
        assert measures == ComplexityMeasures(
            component_kinds=13, instances=16, parameters=22, decision_outputs=8
        )


# --- 2. 事前登録 → `experiment run` → 記録（D36 §6 の 7） --------------------------------------


@dataclass(frozen=True, slots=True)
class _Ran:
    workspace: Mt5Workspace
    artifacts: Path
    exit_code: int
    run_id: RunId


@pytest.fixture(scope="module")
def ran(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    result = _screen()
    assert result.prereg is not None
    strategy_path = result.prereg.strategy_path
    document = result.prereg.files[strategy_path]
    root = tmp_path_factory.mktemp("pullback_research_path")
    workspace = build_mt5_workspace(
        root,
        data=pp.DATA,
        run=pp.RUN_B,
        prices=pp.minute_prices(CALENDAR, A),
        months=((2025, 12), (2026, 1), (2026, 2)),
    )
    (workspace.repo / strategy_path).write_bytes(document)
    text = workspace.experiment.read_text(encoding="utf-8")
    for old, new in (
        ("configs/strategies/strategy_a_v1.yaml", strategy_path),
        ("id: strategy_a_mt5_synthetic", "id: pullback_check"),
        (
            "人工データの MT5 経路で検証戦略 A の run を通す（識別子の固定値の確認用）",
            "人工データで押し目買いのカードの戦略を通す（D36 §6）",
        ),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    experiment = workspace.repo / "configs/experiments/pullback_check.yaml"
    experiment.write_text(text, encoding="utf-8")
    artifacts = root / "artifacts"
    argv = workspace.run_argv(artifacts)
    argv[argv.index("--experiment") + 1] = str(experiment)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        code = main(argv)
    (run_dir,) = [path for path in (artifacts / "runs").iterdir() if path.name != "experiments"]
    return _Ran(
        workspace=workspace,
        artifacts=artifacts,
        exit_code=code,
        run_id=RunId(ContentDigest.sha256(run_dir.name)),
    )


def _rows(ran: _Ran, table: TraceTable, columns: list[str]) -> list[dict[str, str | None]]:
    specs = tuple(TraceColumnSpec(table=table, column=name, value_kind=_S) for name in columns)
    result = FileSystemResultRepository(root=ran.artifacts).read_table(ran.run_id, table, specs)
    assert result.table_present and not result.missing_columns, result
    return [dict(zip(columns, row, strict=True)) for row in result.rows]


def test_the_experiment_run_records_the_entry_and_the_exit_on_the_broken_low(ran: _Ran) -> None:
    """設定の読込 → コンパイル → 実行 → 記録が通り、入り（帯の中の戻り高値の上抜け）と、4 時間足の
    終値が守っている押し安値を割った確定での手仕舞い（`STRATEGY_EXIT`）が記録の表に残る。
    """
    assert ran.exit_code == 0
    requests = _rows(
        ran, TraceTable.ORDER_REQUESTS, ["payload_kind", "created_at_time", "payload_cause"]
    )
    entry_time = STARTS[A.marks["entry_bar"]] + timedelta(minutes=15)
    exit_time = STARTS[A.marks["break_key"]] + timedelta(hours=1)
    assert requests == [
        {
            "payload_kind": "ENTRY_REQUEST",
            "created_at_time": str(entry_time),
            "payload_cause": None,
        },
        {
            "payload_kind": "CLOSE_REQUEST",
            "created_at_time": str(exit_time),
            "payload_cause": "STRATEGY_EXIT",
        },
    ]
    assert _rows(ran, TraceTable.POSITIONS, ["status"]) == [{"status": "CLOSED"}]


def test_the_records_hold_the_new_parts_outputs(ran: _Ran) -> None:
    """記録の出力の表に、5 つの新しい部品の出力が残る（図の線と判断履歴の材料）。"""
    rows = _rows(ran, TraceTable.OUTPUTS, ["producer_instance_id", "producer_output_name"])
    names = {(row["producer_instance_id"], row["producer_output_name"]) for row in rows}
    for expected in (
        ("h4_trend", "condition"),
        ("h4_trend", "key_level_intact"),
        ("h4_trend", "key_level"),
        ("h1_wave", "valid"),
        ("h1_wave", "shallow_level"),
        ("h1_wave", "pullback_extreme"),
        ("m15_swing", "last_high"),
        ("h1_swing", "last_low"),
        ("initial_stop_level", "level"),
        ("trail_level", "level"),
        ("exit", "action"),
    ):
        assert expected in names, expected


# --- 3. 図と読み戻し（D36 §4.11、§6 の 8） -----------------------------------------------------


def test_the_chart_names_the_lines_of_the_new_parts() -> None:
    """図の線の名前（D36 §4.11 の例）。ATR バッファの線の名前は、配線（最初のストップロスか追従か）
    から決める。図の時間足（15 分足）より長い時間足の線は段の線。
    """
    strategy = pp.card_data()["strategy"]
    indicators = tc.indicator_lines(strategy, "15m", {})
    labels = {(line.instance_id, line.output_name): line for line in indicators.lines}
    expected = {
        ("h4_trend", "key_level"): "守っている押し安値（4時間足）",
        ("h1_wave", "shallow_level"): "フィボナッチ 38.2% の線（1時間足）",
        ("h1_wave", "deep_level"): "フィボナッチ 61.8% の線（1時間足）",
        ("h1_wave", "pullback_extreme"): "押しの最安値（1時間足）",
        ("m15_swing", "last_high"): "直近の山（15分足・左右 2 本）",
        ("h1_swing", "last_low"): "直近の谷（1時間足・左右 2 本）",
        ("initial_stop_level", "level"): "最初のストップロスの水準（ATR バッファ・1時間足）",
        ("trail_level", "level"): "引き上げる損切りの水準（ATR バッファ・1時間足）",
    }
    assert {key: labels[key].label for key in expected} == expected
    assert labels[("h4_trend", "key_level")].stepped
    assert not labels[("m15_swing", "last_high")].stepped
    assert indicators.not_drawn == ()
    # 格子の試行の値は名前にも出る（4 時間足の N は条件の線を作らないので名前に出ない）。
    sweep = tc.indicator_lines(strategy, "15m", {("m15_swing", "strength"): 3})
    (line,) = [
        item
        for item in sweep.lines
        if item.instance_id == "m15_swing" and item.output_name == "last_high"
    ]
    assert line.label == "直近の山（15分足・左右 3 本）"


def test_the_readback_tells_which_output_of_the_trend_each_role_reads() -> None:
    """読み戻しは、同じ「ダウ理論のトレンド」の別の出力を読み分ける（D36-13 の新しい買いを止める
    条件と、持っている買いを手仕舞う条件。D36 §4.11）。説明が無い部品は無い。
    """
    strategy = parse_card(card_bytes(pp.card_data())).strategy
    text = describe_strategy(strategy)
    assert not text.problems
    assert text.timeframes == ("15 分足", "1 時間足", "4 時間足")
    (market_state,) = [line for line in text.conditions.entry if line.key == "market_state"]
    (exit_line,) = [line for line in text.conditions.exit if line.key == "exit"]
    (protection,) = [line for line in text.conditions.exit if line.key == "protection"]
    assert "のうち「UP では上昇が成り立つか" in market_state.text
    assert "のうち「有効な波があるか」" in market_state.text
    assert "のうち「直近の確定した山の高値」" in market_state.text
    assert "のうち「守っている押し安値（DOWN では戻り高値）を終値で割って" in exit_line.text
    assert "のうち「直近の確定した谷の安値」" in exit_line.text
    assert "のうち「押しの最安値" in protection.text
    for line in (*text.conditions.entry, *text.conditions.exit):
        assert "〔" not in line.text, line
