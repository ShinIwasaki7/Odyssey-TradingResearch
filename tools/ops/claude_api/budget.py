"""月間 API クレジットの、用途ごとの枠と使用額の記録（D69 第3.1節の段 3・第3.2節）。

設定と記録は、公開のリポジトリの外のフォルダに置く（既定は
``~/odyssey_decision_pages/api_budget/``）。

- ``settings.json``: 付与ごとの額・使える期間・用途ごとの枠と、モデルの料金（100 万トークンあたりの
  ドル）。人間が Console で見た値を書く。例（値は架空）::

    {
      "format_version": 1,
      "grants": [
        {"id": "example-1", "usd": "30",
         "starts_at": "2099-01-05T00:00:00+09:00", "expires_at": "2099-02-05T00:00:00+09:00",
         "allot": {"evaluator": "20", "design_audit": "10"}}
      ],
      "prices": {
        "claude-example": {"input": "1", "output": "2", "cache_write_5m": "3", "cache_read": "4"}
      }
    }

- ``usage.jsonl``: 予約（``reserve``）・実額への置き換え（``settle``）・停止（``stop``）を 1 行ずつ
  書き足す。``init`` で空のファイルを作る。無いときに黙って作り直すと使用済みの額を忘れるので、
  無ければ「読めない」として扱う。

守ること:

- 設定か記録が読めない・形が違うときは例外にする。呼び出し元は API を使わない。
- 実額に置き換わっていない予約は、全額を使用済みに数え続ける。プロセスが途中で落ちたときに、
  使ったかもしれない額を、使える額に戻さないため。
- 実額を書けなかったときは、記録を ``usage.unsettled_<予約の id>.jsonl`` に変えて閉じる。人間は、
  実行の出力の ``notes`` にある予約の id と実額で ``settle`` の行を（停止が真なら ``stop`` の行も）
  末尾に足し、名前を ``usage.jsonl`` に戻す。
- クレジットは、期限の早い付与から減る（D69 第1.4節）。使えなくなった付与から払ったと言える額は、
  残る付与の枠から引かない。言えない額は引く（使える額を多く見積もらない。D69 第13節）。

使い方::

    uv run python -m tools.ops.claude_api.budget init
    uv run python -m tools.ops.claude_api.budget status
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

DEFAULT_FOLDER: Final = Path("~/odyssey_decision_pages/api_budget")
SETTINGS_NAME: Final = "settings.json"
USAGE_NAME: Final = "usage.jsonl"
UNSETTLED_PREFIX: Final = "usage.unsettled_"
LOCK_NAME: Final = "lock"
FORMAT_VERSION: Final = 1
PER_TOKENS: Final = Decimal(1_000_000)
# 1 回の実行の一番長い時間（点検の Batch）。確定していない予約が、いつまでに終わったかに使う。
LONGEST_RUN: Final = timedelta(hours=25)
# 使ってから、付与の残高が減るまでの遅れとして見ておく時間（D69 第13節の 5）。
BILLING_DELAY: Final = timedelta(hours=24)


class BudgetError(Exception):
    """API を使ってよいと言えない。``word`` は使用量の記録に残す 1 語。"""

    word = "budget_error"


class RecordUnreadableError(BudgetError):
    """設定か記録が無い・読めない・形が違う。"""

    word = "record_unreadable"


class NoPriceError(BudgetError):
    """設定に、そのモデルの料金が無い。"""

    word = "no_price"


class NoBudgetError(BudgetError):
    """枠が足りない。"""

    word = "no_budget"


class StoppedError(BudgetError):
    """残高か支出上限のエラーを受けた後で、その請求サイクルが終わっていない。"""

    word = "stopped"


@dataclass(frozen=True)
class Grant:
    id: str
    usd: Decimal
    starts_at: datetime
    expires_at: datetime
    allot: Mapping[str, Decimal]

    def live(self, now: datetime) -> bool:
        return self.starts_at <= now < self.expires_at


@dataclass(frozen=True)
class Price:
    """100 万トークンあたりのドル。"""

    input: Decimal
    output: Decimal
    cache_write_5m: Decimal
    cache_read: Decimal

    def cost(
        self, *, input_tokens: int, output_tokens: int, cache_write: int, cache_read: int
    ) -> Decimal:
        total = (
            self.input * input_tokens
            + self.output * output_tokens
            + self.cache_write_5m * cache_write
            + self.cache_read * cache_read
        )
        return total / PER_TOKENS


@dataclass(frozen=True)
class Settings:
    grants: tuple[Grant, ...]
    prices: Mapping[str, Price]


@dataclass
class _Entry:
    """予約 1 件か、停止 1 件。"""

    use: str
    grants: Mapping[str, datetime]
    usd: Decimal = Decimal(0)
    settled_at: datetime | None = None
    reserved_at: datetime | None = None

    @property
    def settled(self) -> bool:
        return self.settled_at is not None


@dataclass
class _Usage:
    entries: dict[str, _Entry] = field(default_factory=dict)
    stops: list[_Entry] = field(default_factory=list)
    # 付与の期間と枠の、最後に書かれた写し。付与が設定から消えた後も使う。
    terms: dict[str, Grant] = field(default_factory=dict)


def _money(value: object, where: str, *, positive: bool = False) -> Decimal:
    """額は文字列で書く（浮動小数から作らない。ADR-0012）。"""
    if not isinstance(value, str):
        raise RecordUnreadableError(f"{where}: 額は文字列で書く")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise RecordUnreadableError(f"{where}: 額を読めない") from None
    if not amount.is_finite() or amount < 0 or (positive and amount == 0):
        raise RecordUnreadableError(f"{where}: 額の範囲が違う")
    return amount


def _time(value: object, where: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise RecordUnreadableError(f"{where}: 時刻は時差つきの ISO 8601 で書く")
    return moment


def _mapping(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RecordUnreadableError(f"{where}: {{...}} で書く")
    return value


def _fields(value: object, names: set[str], where: str) -> dict[str, Any]:
    raw = _mapping(value, where)
    if set(raw) != names:
        raise RecordUnreadableError(f"{where}: 欄は {'・'.join(sorted(names))}")
    return raw


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RecordUnreadableError(f"{path.name} を読めない（{type(exc).__name__}）") from None


def _read_json(text: str, where: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise RecordUnreadableError(f"{where}: JSON として読めない") from None


def parse_settings(text: str) -> Settings:
    raw = _fields(
        _read_json(text, SETTINGS_NAME), {"format_version", "grants", "prices"}, SETTINGS_NAME
    )
    if raw["format_version"] != FORMAT_VERSION or not isinstance(raw["grants"], list):
        raise RecordUnreadableError(f"{SETTINGS_NAME}: format_version か grants の形が違う")
    grants: list[Grant] = []
    for index, entry in enumerate(raw["grants"], 1):
        where = f"{SETTINGS_NAME} の付与 {index}"
        one = _fields(entry, {"id", "usd", "starts_at", "expires_at", "allot"}, where)
        grant = Grant(
            id=str(one["id"]),
            usd=_money(one["usd"], where),
            starts_at=_time(one["starts_at"], where),
            expires_at=_time(one["expires_at"], where),
            allot={u: _money(v, where) for u, v in _mapping(one["allot"], where).items()},
        )
        if sum(grant.allot.values(), Decimal(0)) > grant.usd:
            raise RecordUnreadableError(f"{where}: 用途ごとの枠の合計が、付与の額を超えている")
        if grant.id in {g.id for g in grants} or grant.starts_at >= grant.expires_at:
            raise RecordUnreadableError(f"{where}: id が重なるか、期間が逆")
        grants.append(grant)
    prices: dict[str, Price] = {}
    for model, entry in _mapping(raw["prices"], SETTINGS_NAME).items():
        where = f"{SETTINGS_NAME} の料金 {model}"
        one = _fields(entry, {"input", "output", "cache_write_5m", "cache_read"}, where)
        prices[model] = Price(**{k: _money(v, where, positive=True) for k, v in one.items()})
    return Settings(grants=tuple(grants), prices=prices)


def _parse_usage(text: str) -> _Usage:
    usage = _Usage()
    if text and not text.endswith("\n"):
        raise RecordUnreadableError(f"{USAGE_NAME}: 最後の行が途中で切れている")
    for number, line in enumerate(text.splitlines(), 1):
        where = f"{USAGE_NAME} の {number} 行目"
        raw = _mapping(_read_json(line, where), where)
        kind = raw.get("kind")
        if kind == "settle":
            entry = usage.entries.get(str(raw.get("id")))
            if entry is None or entry.settled:
                raise RecordUnreadableError(f"{where}: 対になる予約が無い")
            entry.usd = _money(raw.get("usd"), where)
            # 人間が足した行には時刻が無いことがある。いつ終わったか言えないので、一番遅くする。
            entry.settled_at = (
                _time(raw["at"], where) if "at" in raw else datetime.max.replace(tzinfo=UTC)
            )
            continue
        use = raw.get("use")
        if kind not in ("reserve", "stop") or not isinstance(use, str):
            raise RecordUnreadableError(f"{where}: kind か use が違う")
        grants = {
            str(name): _time(value, where)
            for name, value in _mapping(raw.get("grants"), where).items()
        }
        if not grants:
            raise RecordUnreadableError(f"{where}: 付与が書かれていない")
        if kind == "stop":
            usage.stops.append(_Entry(use=use, grants=grants))
            continue
        key = raw.get("id")
        if not isinstance(key, str) or key in usage.entries:
            raise RecordUnreadableError(f"{where}: 予約の id が無いか、重なっている")
        usage.entries[key] = _Entry(
            use=use,
            grants=grants,
            usd=_money(raw.get("usd"), where),
            reserved_at=_time(raw["at"], where) if "at" in raw else None,
        )
        # この欄の無い行は、欄を足す前に書かれた物。
        for name, term in _mapping(raw.get("terms", {}), where).items():
            one = _fields(term, {"starts_at", "allot"}, where)
            if name not in grants:
                raise RecordUnreadableError(f"{where}: 写しの付与が、使えた付与に無い")
            allot = {u: _money(v, where) for u, v in _mapping(one["allot"], where).items()}
            usage.terms[name] = Grant(
                id=name,
                usd=sum(allot.values(), Decimal(0)),
                starts_at=_time(one["starts_at"], where),
                expires_at=grants[name],
                allot=allot,
            )
    return usage


def _taken(usage: _Usage, usable: Mapping[str, Grant], until: datetime) -> dict[str, Decimal]:
    """用途ごとの、``usable`` の付与から減ったかもしれない額。

    ``until`` までに失効する付与へ、枠の写しの分まで使用額を割り当て、残りを返す。実際の
    クレジットは期限の早い付与から減る。だから、起きえた割り当てを 1 つ作れば、失効する付与から
    実際に減った額は、それより少なくならない。割り当てる順は次のとおり。

    1. 失効する付与からしか払えなかった行。用途の枠を超えた分は、同じ付与のほかの用途の枠から払う。
    2. ``usable`` の付与からも払えた行。残高が減る時まで確かに使えた付与に、その用途の枠の分まで。
    """
    room = {name: dict(grant.allot) for name, grant in usage.terms.items()}

    def pay(rest: Decimal, names: list[str], use: str | None) -> Decimal:
        """``names`` の付与の枠から払い、払えない額を返す。``use`` が無ければ全部の用途の枠から。"""
        for name in names:
            purse = room.get(name, {})
            for owner in [use] if use else list(purse):
                paid = min(rest, purse.get(owner, Decimal(0)))
                if paid:
                    purse[owner] -= paid
                    rest -= paid
        return rest

    never = datetime.max.replace(tzinfo=UTC) - BILLING_DELAY
    only_gone: list[tuple[datetime, _Entry, list[str], list[str]]] = []
    either: list[tuple[_Entry, list[str]]] = []
    for entry in usage.entries.values():
        settled = min(entry.settled_at or never, never)
        begun = entry.reserved_at or datetime.min.replace(tzinfo=UTC)
        ended = min(settled, begun + LONGEST_RUN) if entry.reserved_at else settled
        # 払えた付与: 記録にある物と、設定に足すのが遅れたか、途中で始まった物。
        ends = {
            g.id: g.expires_at
            for g in [*usage.terms.values(), *usable.values()]
            if g.starts_at <= ended + BILLING_DELAY and begun < g.expires_at
        } | dict(entry.grants)
        order = sorted(ends, key=lambda name: (ends[name], name))
        # 予約は、実行の終わりまで続く付与があるときだけ通る。だから期限が最後の付与だけは、
        # 確定していない行でも、実行の一番長い時間から終わりを言える。
        last = max(entry.grants.values())
        sure = [
            name
            for name in order
            if name in entry.grants
            and name not in usable
            and ends[name] <= until
            and (ended if ends[name] == last else settled) + BILLING_DELAY < ends[name]
        ]
        if any(name in usable or end > until for name, end in ends.items()):
            either.append((entry, sure))
        else:
            # どれから減ったか言えなければ、期限の遅い方から。後の行が払える枠を多く見ない。
            unsure = [name for name in reversed(order) if name not in sure]
            only_gone.append((ended, entry, sure, unsure))
    # この行は、``usable`` のどの付与が始まるより前に終わっている。割り当てきれない額が残るのは、
    # 払えた付与の枠が全部 0 になったときで、``either`` の行がそこへ割り当てられることは無い。
    # 先に終わった行から割り当てる（後で始まった付与から払えた行が、前の付与を先に埋めないように）。
    for _, entry, sure, unsure in sorted(only_gone, key=lambda one: one[0]):
        rest = pay(pay(entry.usd, sure, entry.use), sure, None)
        for name in unsure:  # 前の付与へ進むのは、後の付与の全部の用途の枠を使い切ってから
            rest = pay(pay(rest, [name], entry.use), [name], None)
    taken: defaultdict[str, Decimal] = defaultdict(Decimal)
    for entry, sure in either:
        taken[entry.use] += pay(entry.usd, sure, entry.use)
    return taken


def _now() -> datetime:
    return datetime.now(UTC)


class Budget:
    """枠の判定と使用額の記録。読んで書く間、フォルダのロックを持つ。"""

    def __init__(self, folder: Path, now: Callable[[], datetime] = _now) -> None:
        self._folder = folder.expanduser()
        self._now = now

    @contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            handle = (self._folder / LOCK_NAME).open("a")
        except OSError as exc:
            raise RecordUnreadableError(f"ロックを取れない（{type(exc).__name__}）") from None
        with handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _append(self, *rows: Mapping[str, object]) -> None:
        """1 回の書き込みで足す。途中で切れれば、次に読むときに「読めない」になる。"""
        line = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()
        try:
            fd = os.open(self._folder / USAGE_NAME, os.O_WRONLY | os.O_APPEND)
            try:
                written = os.write(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise RecordUnreadableError(
                f"{USAGE_NAME} に書けない（{type(exc).__name__}）"
            ) from None
        if written != len(line):
            raise RecordUnreadableError(f"{USAGE_NAME} に最後まで書けなかった")

    def _load(self, now: datetime) -> tuple[Settings, _Usage]:
        settings = parse_settings(_read_text(self._folder / SETTINGS_NAME))
        usage = _parse_usage(_read_text(self._folder / USAGE_NAME))
        known = {grant.id for grant in settings.grants}
        for entry in [*usage.entries.values(), *usage.stops]:
            # 期限の前の付与を設定から消したり id を変えたりすると、使用済みの額を忘れる。
            if any(end > now and name not in known for name, end in entry.grants.items()):
                raise RecordUnreadableError("期限の前の付与が、記録にあって設定に無い")
        return settings, usage

    def price(self, model: str) -> Price:
        settings = parse_settings(_read_text(self._folder / SETTINGS_NAME))
        if model not in settings.prices:
            raise NoPriceError(f"{SETTINGS_NAME} に {model} の料金が無い")
        return settings.prices[model]

    @staticmethod
    def _available(
        settings: Settings, usage: _Usage, use: str, now: datetime, lasts: timedelta
    ) -> Decimal:
        """``lasts`` の後まで使える付与の枠から、そこから減ったかもしれない額を引く。"""
        until = now + lasts
        usable = {g.id: g for g in settings.grants if g.live(now) and g.live(until)}
        left: defaultdict[str, Decimal] = defaultdict(Decimal)
        for grant in usable.values():
            for name, usd in grant.allot.items():
                left[name] += usd
        for name, usd in _taken(usage, usable, until).items():
            left[name] -= usd
        # 付与の残高は全部の用途で 1 つなので、ほかの用途が枠を超えた分も使えない。
        return left[use] + sum(
            (min(usd, Decimal(0)) for name, usd in left.items() if name != use), Decimal(0)
        )

    @staticmethod
    def _stopped(settings: Settings, usage: _Usage, use: str, now: datetime) -> bool:
        live = {grant.id for grant in settings.grants if grant.live(now)}
        return any(stop.use == use and live & stop.grants.keys() for stop in usage.stops)

    @staticmethod
    def _live_grants(settings: Settings, now: datetime) -> dict[str, str]:
        return {g.id: g.expires_at.isoformat() for g in settings.grants if g.live(now)}

    def reserve(self, use: str, usd: Decimal, lasts: timedelta) -> str:
        """``usd`` を予約して id を返す。``lasts`` の間に失効する付与は数えない。"""
        with self._locked():
            now = self._now()
            settings, usage = self._load(now)
            if self._stopped(settings, usage, use, now):
                raise StoppedError("残高か支出上限のエラーの後で、付与の期限がまだ来ていない")
            if usd > self._available(settings, usage, use, now, lasts):
                raise NoBudgetError(f"{use} の枠が、今回の予約に足りない")
            key = uuid.uuid4().hex
            self._append(
                {
                    "kind": "reserve",
                    "id": key,
                    "use": use,
                    "usd": str(usd),
                    "at": now.isoformat(),
                    "grants": self._live_grants(settings, now),
                    "terms": {
                        g.id: {
                            "starts_at": g.starts_at.isoformat(),
                            "allot": {name: str(value) for name, value in g.allot.items()},
                        }
                        for g in settings.grants
                        if g.live(now)
                    },
                }
            )
            return key

    def settle(
        self, key: str, usd: Decimal, detail: Mapping[str, object], *, stop: bool = False
    ) -> None:
        """予約を実額に置き換える。``stop`` なら、残高か支出上限のエラーの後の停止も書く。

        停止は、予約した時に使えた付与の期限が来るまで、その用途で API を使わせない。
        書けなければ記録を閉じる（``_close_record``）。実額は予約より大きいことがあり、停止も
        消えるので、そのまま続けると使える額を多く見積もるため。
        """
        try:
            with self._locked():
                now = self._now().isoformat()
                entry = _parse_usage(_read_text(self._folder / USAGE_NAME)).entries.get(key)
                if entry is None or entry.settled:
                    raise RecordUnreadableError("置き換える予約が記録に無い")
                rows: list[dict[str, object]] = [
                    {
                        "kind": "settle",
                        "id": key,
                        "usd": str(usd),
                        "at": now,
                        "detail": dict(detail),
                    }
                ]
                if stop:
                    grants = {name: end.isoformat() for name, end in entry.grants.items()}
                    rows.append({"kind": "stop", "use": entry.use, "at": now, "grants": grants})
                self._append(*rows)
        except BudgetError:
            self._close_record(key)
            raise

    def is_settled(self, key: str) -> bool:
        """実額に置き換え済みか。予約が記録に無ければ ``RecordUnreadableError``。

        ``settle`` は、置き換え済みの予約と、記録に無い予約に対して呼ぶと、記録を閉じて全部の用途を
        止める。前に確かめるために使う。
        """
        with self._locked():
            entry = _parse_usage(_read_text(self._folder / USAGE_NAME)).entries.get(key)
        if entry is None:
            raise RecordUnreadableError("置き換える予約が記録に無い")
        return entry.settled

    def _close_record(self, key: str) -> None:
        """記録の名前を変えて、人間が直すまで、どの用途でも API を使わせない。"""
        path = self._folder / USAGE_NAME
        if path.exists():
            path.rename(self._folder / f"{UNSETTLED_PREFIX}{key}.jsonl")

    def status(self) -> dict[str, object]:
        with self._locked():
            now = self._now()
            settings, usage = self._load(now)
            uses = sorted({use for grant in settings.grants for use in grant.allot})
            return {
                "live_grants": self._live_grants(settings, now),
                "uses": {
                    use: {
                        "available_usd": str(
                            self._available(settings, usage, use, now, timedelta(0))
                        ),
                        "open_reservations": sum(
                            1 for e in usage.entries.values() if e.use == use and not e.settled
                        ),
                        "stopped": self._stopped(settings, usage, use, now),
                    }
                    for use in uses
                },
            }


def init_folder(folder: Path) -> Path:
    """空の記録を作る。既にあるか、閉じた記録が残っていれば ``FileExistsError``。"""
    folder = folder.expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.glob(f"{UNSETTLED_PREFIX}*")):
        raise FileExistsError(folder)
    path = folder / USAGE_NAME
    path.open("x").close()
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="budget", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("init", "status"))
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            print(f"作った: {init_folder(args.folder)}")
        else:
            print(json.dumps(Budget(args.folder).status(), ensure_ascii=False, indent=2))
    except FileExistsError:
        print("既に記録があるか、閉じた記録が残っている。作り直さない", file=sys.stderr)
        return 1
    except BudgetError as exc:
        print(f"{exc.word}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
