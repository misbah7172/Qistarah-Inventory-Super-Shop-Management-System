"""Run the test suite in parallel groups, each pytest process on its own database.

    uv run python tests/run_parallel.py            # 4 groups (the maximum)
    uv run python tests/run_parallel.py --groups 2

Test files are never split. Databases ``qistarah_inventory_test_1..4`` are created when missing
and kept for the next run. Fails when any group fails or when the number of executed tests
differs from the number collected in one unsplit run.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
MAX_GROUPS = 4
OUTCOME_RE = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)")


def collect() -> Counter[str]:
    """Number of tests per file."""
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(result.stdout[-3000:] + result.stderr[-1000:])
    return Counter(
        line.split("::")[0] for line in result.stdout.splitlines() if "::" in line
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, default=MAX_GROUPS, choices=range(1, MAX_GROUPS + 1))
    group_count: int = parser.parse_args().groups

    per_file = collect()
    groups: list[list[str]] = [[] for _ in range(group_count)]
    for file, _count in per_file.most_common():  # biggest first, into the lightest group
        min(groups, key=lambda g: sum(per_file[f] for f in g)).append(file)

    log_dir = Path(tempfile.mkdtemp(prefix="qistarah-tests-"))
    running = []
    for number, files in enumerate((g for g in groups if g), start=1):
        log = log_dir / f"group{number}.log"
        with log.open("w", encoding="utf-8") as out:
            process = subprocess.Popen(
                [sys.executable, "-m", "pytest", "-q", "--tb=short", *files],
                cwd=BACKEND,
                env={**os.environ, "QISTARAH_TEST_DB": f"qistarah_inventory_test_{number}"},
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        running.append((number, log, process))

    totals: Counter[str] = Counter()
    failed = False
    for number, log, process in running:
        failed |= process.wait() != 0
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        summary = lines[-1] if lines else "no output"
        for count, outcome in OUTCOME_RE.findall(summary):
            totals[outcome] += int(count)
        print(f"group {number}: exit={process.returncode} {summary}")
        for line in lines:
            if line.startswith(("FAILED ", "ERROR ")):
                print(f"  {line}")

    expected, executed = sum(per_file.values()), sum(totals.values())
    print(f"collected={expected} executed={executed} {dict(totals)} logs={log_dir}")
    if executed != expected:
        print("Executed and collected test counts differ")
        failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
