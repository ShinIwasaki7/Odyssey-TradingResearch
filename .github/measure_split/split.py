"""計測だけの道具（main に入れない）: テストファイルを 3 台に配る・1 ファイルごとの時間を出す。"""

import sys
import xml.etree.ElementTree as ElementTree
from collections import defaultdict
from pathlib import Path

TIMES = Path(".github/measure_split/times.tsv")


def split(mode: str, count: int) -> list[list[str]]:
    files = sorted(
        {
            str(path)
            for root in ("tests", ".claude/skills")
            for pattern in ("test_*.py", "*_test.py")
            for path in Path(root).rglob(pattern)
        }
    )
    if mode == "alternate":
        shards = [files[start::count] for start in range(count)]
    else:
        rows = (line.split("\t") for line in TIMES.read_text(encoding="utf-8").splitlines())
        times = {name: float(seconds) for name, seconds, _ in rows}
        unknown = [name for name in files if name not in times]
        print(f"時間の表に無いファイル: {len(unknown)} 件 {unknown}", file=sys.stderr)
        average = sum(times.values()) / len(times)
        shards = [[] for _ in range(count)]
        load = [0.0] * count
        for name in sorted(files, key=lambda name: (-times.get(name, average), name)):
            lightest = load.index(min(load))
            shards[lightest].append(name)
            load[lightest] += times.get(name, average)
        print(f"台ごとの見込みの合計（秒）: {[round(x, 1) for x in load]}", file=sys.stderr)
    placed = sorted(name for shard in shards for name in shard)
    if placed != files:
        raise SystemExit("どの台にも入らない、または 2 度入るファイルがある")
    print(f"全部のファイル {len(files)}、台ごと {[len(s) for s in shards]}", file=sys.stderr)
    return shards


def report(path: str) -> None:
    seconds: dict[str, float] = defaultdict(float)
    tests: dict[str, int] = defaultdict(int)
    for case in ElementTree.parse(path).iter("testcase"):
        name = case.get("file") or "?"
        seconds[name] += float(case.get("time") or 0)
        tests[name] += 1
    for name in sorted(seconds, key=lambda name: -seconds[name]):
        print(f"FILETIME\t{name}\t{seconds[name]:.3f}\t{tests[name]}")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report(sys.argv[2])
    else:
        print("\n".join(split(sys.argv[1], 3)[int(sys.argv[2]) - 1]))
