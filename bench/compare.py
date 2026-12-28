"""Time blood-pv -q against pv -q on one file, alternating runs.

Usage: python3 bench/compare.py [MIB] [ROUNDS]   (default 512 MiB, 15 rounds)
Next to the throughput: the tool's own CPU time, and its speed against the pv run of the same
round, which cancels out slow changes in machine load.
The input is random data in a temporary file, read once first so runs hit the page cache.
"""

import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BIN = os.environ.get("BLOOD_PV", str(Path(__file__).resolve().parents[1] / "blood-pv"))
COMMANDS = {
    "blood-pv -q": [BIN, "-q"],
    "pv -q": ["pv", "-q"],
    "pv -q -C (no splice)": ["pv", "-q", "-C"],
}
SHAPES = ("file to pipe", "pipe to pipe", "file to file")


def run(command, shape, source, target):
    """Seconds from the first spawn until every process has exited, and the command's CPU seconds."""
    children = []

    def spawn(args, stdin, stdout):
        child = subprocess.Popen(args, stdin=stdin, stdout=stdout)
        children.append(child)
        if stdin is not data:
            stdin.close()
        return child.stdout

    with open(source, "rb") as data, open(target, "wb") as out:
        start = time.perf_counter()
        if shape == "file to file":
            spawn(command, data, out)
        else:
            stdin = data
            if shape == "pipe to pipe":
                stdin = spawn(["cat"], data, subprocess.PIPE)
            piped = spawn(command, stdin, subprocess.PIPE)
            with open(os.devnull, "wb") as null:
                spawn(["cat"], piped, null)
        cpu = 0
        for child in children:
            _, status, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
            if child.args is command:
                cpu = usage.ru_utime + usage.ru_stime
        elapsed = time.perf_counter() - start
        codes = [child.returncode for child in children]
    if any(codes):
        sys.exit(f"{command} failed: {codes}")
    return elapsed, cpu


def main():
    mib = int(sys.argv[1]) if len(sys.argv) > 1 else 512
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    with tempfile.TemporaryDirectory() as folder:
        source, target = os.path.join(folder, "in"), os.path.join(folder, "out")
        with open(source, "wb") as f:
            for _ in range(mib):
                f.write(os.urandom(1 << 20))
        print(f"{mib} MiB, {rounds} rounds, GiB/s: median (min to max), CPU ms, speed against pv -q")
        for shape in SHAPES:
            times = {name: [] for name in COMMANDS}
            cpus = {name: [] for name in COMMANDS}
            for i in range(rounds + 1):
                names = list(COMMANDS)
                names = names[i % len(names):] + names[:i % len(names)]
                for name in names:
                    elapsed, cpu = run(COMMANDS[name], shape, source, target)
                    if i:  # round 0 warms the cache
                        times[name].append(mib / 1024 / elapsed)
                        cpus[name].append(cpu * 1000)
            print(shape)
            for name, rates in times.items():
                paired = statistics.median(a / b for a, b in zip(rates, times["pv -q"]))
                spread = f"({min(rates):.2f} to {max(rates):.2f})"
                print(f"  {name:22} {statistics.median(rates):5.2f} {spread:16} "
                      f"{statistics.median(cpus[name]):6.1f} ms  {paired:.2f}x")


if __name__ == "__main__":
    main()
