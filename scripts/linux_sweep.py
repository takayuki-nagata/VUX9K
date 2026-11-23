#!/usr/bin/env python3
# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""Run the Linux tests on several builds of one commit that differ only in their date (make
linux-sweep; docs/agents/linux.md, "Reproducible builds").

The same commit builds the same Image, so one run of `make test-linux-emu` sees one layout of
the memory: the tests near the edge of it (a pipe's blocks, the page cache's reclaim) pass or
fail on that layout alone, and a commit that changes nothing in Linux can still move it. Here
each build k (1..--count) sets LINUX_SOURCE_DATE_EPOCH to the commit's time + k seconds: the
banner's date and every file's mtime change, and with them the kernel's timing, but no code.
Each build's tests run once (pytest, sim/emu/test_linux.py, -k as given); the summary lists the
failures per build and per test, and the exit status is 1 if any test failed. At the end the
commit's own build is made again (make linux-dist), so build/ holds it as before.

Each build's log, pytest's output and its JUnit XML are in --out/k<N>/; summary.json holds
the table.
"""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE = os.path.join(REPO_ROOT, "build", "linux", "arch", "riscv", "boot", "Image")
TESTS = "sim/emu/test_linux.py"
# A build takes minutes, the whole test file ~18 min (2 vCPUs)
BUILD_TIMEOUT_S = 3600
TEST_TIMEOUT_S = 3600


def commit_time() -> int:
    git = ["git", "log", "-1", "--format=%ct"]
    return int(subprocess.run(git, cwd=REPO_ROOT, check=True, capture_output=True, text=True).stdout.strip())


def run_group(cmd: list[str], log, timeout: float, env: dict[str, str] | None = None) -> int | None:
    """cmd in a process group of its own, its output to log; its exit status, or None after
    timeout seconds, when the whole group is killed (make's and pytest's children with it,
    which would otherwise go on writing build/ under the next build)."""
    # close_fds off: an outer make's jobserver descriptors reach the inner make (make linux-sweep)
    proc = subprocess.Popen(
        cmd, cwd=REPO_ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=False
    )
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return None
    except BaseException:
        # A Ctrl-C reaches this process only (the group is a session of its own): the group too
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        raise


def build(make: str, epoch: int | None, log_path: str) -> bool:
    cmd = [make, "--no-print-directory", "linux-dist"]
    if epoch is not None:
        cmd.append(f"LINUX_SOURCE_DATE_EPOCH={epoch}")
    with open(log_path, "w") as log:
        rc = run_group(cmd, log, BUILD_TIMEOUT_S)
        if rc is None:
            log.write(f"\nlinux_sweep: build timed out after {BUILD_TIMEOUT_S} s\n")
        return rc == 0


@dataclass
class Row:
    k: int
    epoch: int
    image: str | None = None
    result: str = "build failed"
    failed: list[str] = field(default_factory=list)


def failures(junit: str) -> list[str]:
    """The failed or erred tests of a JUnit XML file (an XPASS of a strict xfail is a failure)."""
    out = []
    try:
        root = ET.parse(junit).getroot()
    except ET.ParseError as e:
        return [f"(unreadable {os.path.basename(junit)}: {e})"]
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            out.append(case.get("name", "?"))
    return out


def run_tests(select: str | None, run_dir: str) -> tuple[list[str], str]:
    junit = os.path.join(run_dir, "junit.xml")
    cmd = [sys.executable, "-m", "pytest", "-s", "-p", "no:cacheprovider", f"--junitxml={junit}", TESTS]
    if select:
        cmd += ["-k", select]
    env = dict(os.environ, VUX9K_LINUX_TEST="1", VUX9K_REQUIRE_FAT_TOOLS="1")
    with open(os.path.join(run_dir, "test.log"), "w") as log:
        if run_group(cmd, log, TEST_TIMEOUT_S, env) is None:
            return ["(timed out)"], "timeout"
    if not os.path.exists(junit):
        return ["(no results)"], "no results"
    failed = failures(junit)
    return failed, "passed" if not failed else f"{len(failed)} failed"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=8, help="builds, k = 1..count (default 8)")
    ap.add_argument("--first", type=int, default=1, help="the first k (default 1)")
    ap.add_argument("-k", dest="select", default=None, help="pytest's -k for each run (default: every test)")
    ap.add_argument("--out", default=os.path.join(REPO_ROOT, "build", "linux-sweep"))
    ap.add_argument("--make", default=os.environ.get("MAKE", "make"))
    args = ap.parse_args(argv)
    if args.count < 1 or args.count > 64:
        ap.error("--count is 1..64")

    base = commit_time()
    os.makedirs(args.out, exist_ok=True)
    rows: list[Row] = []
    for k in range(args.first, args.first + args.count):
        run_dir = os.path.join(args.out, f"k{k}")
        os.makedirs(run_dir, exist_ok=True)
        row = Row(k, base + k)
        if build(args.make, row.epoch, os.path.join(run_dir, "build.log")):
            with open(IMAGE, "rb") as f:
                row.image = hashlib.sha256(f.read()).hexdigest()
            row.failed, row.result = run_tests(args.select, run_dir)
        rows.append(row)
        print(f"k={k} epoch={row.epoch} image={(row.image or '-')[:12]}: {row.result}", flush=True)
        for name in row.failed:
            print(f"    {name}", flush=True)

    by_test: dict[str, list[int]] = {}
    for row in rows:
        for name in row.failed:
            by_test.setdefault(name, []).append(row.k)
    print(f"\n{sum(1 for r in rows if r.result == 'passed')} of {len(rows)} builds passed")
    for name, ks in sorted(by_test.items()):
        print(f"  {name}: failed on k={','.join(map(str, ks))}")
    summary = {"commit_time": base, "select": args.select, "builds": [asdict(r) for r in rows], "by_test": by_test}
    with open(os.path.join(args.out, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)

    # build/ back to the commit's own build
    if not build(args.make, None, os.path.join(args.out, "rebuild.log")):
        print(f"linux_sweep: the commit's own build failed: {args.out}/rebuild.log", file=sys.stderr)
        return 2
    return 0 if all(r.result == "passed" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
