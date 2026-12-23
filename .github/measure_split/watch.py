"""計測だけの道具（main に入れない）: 実行器と同じ問い合わせで PR の検査の一覧を読み続ける。

変わったときだけ書く。この見張り自身の行は除く。引数: PR の番号、続ける秒、取り消すか（cancel）。
"""

import datetime
import json
import subprocess
import sys
import time

from tools.ops.research_runner.adapters import checks_from_rollup, required_checks_from_rollup

FIELDS = (
    "state,mergeCommit,closedAt,statusCheckRollup,headRefOid,headRefName,"
    "autoMergeRequest,mergeStateStatus"
)


def main() -> None:
    number, seconds, cancel = sys.argv[1], int(sys.argv[2]), sys.argv[3] == "cancel"
    began = time.monotonic()
    last: object = None
    running_since: float | None = None
    while time.monotonic() - began < seconds:
        done = subprocess.run(
            ["gh", "pr", "view", number, "--json", FIELDS], capture_output=True, text=True
        )
        now = datetime.datetime.now(datetime.UTC).strftime("%H:%M:%S")
        if done.returncode != 0:
            print("==", now, "読めない", done.stderr.strip()[:200], flush=True)
            time.sleep(4)
            continue
        view = json.loads(done.stdout)
        rows = [r for r in view["statusCheckRollup"] or [] if r.get("workflowName") != "Watch"]
        lines = sorted(
            "|".join(
                str(x)
                for x in (
                    r.get("workflowName"),
                    r.get("name"),
                    r.get("status"),
                    r.get("conclusion"),
                    str(r.get("detailsUrl")).split("/runs/")[-1].split("/")[0],
                    r.get("startedAt"),
                    r.get("completedAt"),
                )
            )
            for r in rows
        )
        key = (view["headRefOid"][:7], view["state"], lines)
        if key != last:
            last = key
            required = [value.name for _, value in required_checks_from_rollup(rows)]
            print(
                f"== {now} head={key[0]} {key[1]} merge={view['mergeStateStatus']}"
                f" 読み={checks_from_rollup(rows).name} 必須={required}",
                *("   " + line for line in lines),
                sep="\n",
                flush=True,
            )
        tests = [r for r in rows if str(r.get("name")).startswith("tests (")]
        if cancel and running_since is None and any(r["status"] == "IN_PROGRESS" for r in tests):
            running_since = time.monotonic()
        if cancel and running_since is not None and time.monotonic() - running_since > 30:
            cancel = False
            run = max(
                int(str(r["detailsUrl"]).split("/runs/")[-1].split("/")[0])
                for r in tests
                if r["status"] == "IN_PROGRESS"
            )
            print("== 取り消す", now, run, flush=True)
            subprocess.run(["gh", "run", "cancel", str(run)], check=False)
        time.sleep(4)


if __name__ == "__main__":
    main()
