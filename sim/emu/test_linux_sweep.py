# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""scripts/linux_sweep.py (make linux-sweep): its reading of pytest's JUnit XML, and its loop
over the builds with the build and the tests stubbed out."""

import json
import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts")
)
import linux_sweep  # noqa: E402

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="4">
<testcase classname="sim.emu.test_linux" name="test_memory[stage2]" time="1.0"/>
<testcase classname="sim.emu.test_linux" name="test_pipe_command[stage2-a | b]" time="1.0">
<failure message="AssertionError">x</failure></testcase>
<testcase classname="sim.emu.test_linux" name="test_skipped[stage2]" time="0"><skipped message="s"/></testcase>
<testcase classname="sim.emu.test_linux" name="test_fixture[load_linux]" time="0">
<error message="e">y</error></testcase>
</testsuite></testsuites>
"""


def test_failures_are_failed_and_erred_tests(tmp_path):
    path = tmp_path / "junit.xml"
    path.write_text(JUNIT)
    assert linux_sweep.failures(str(path)) == ["test_pipe_command[stage2-a | b]", "test_fixture[load_linux]"]


def test_commit_time_is_heads():
    assert linux_sweep.commit_time() > 1_700_000_000


def sweep(tmp_path, monkeypatch, fails: dict[int, list[str]], broken: frozenset[int] = frozenset()):
    """main() over k = 1..4 with each build writing an Image of its epoch (none for the epochs
    in broken) and each run failing fails[k]; the builds' epochs and the summary."""
    image = tmp_path / "Image"
    epochs: list[int | None] = []
    monkeypatch.setattr(linux_sweep, "IMAGE", str(image))
    monkeypatch.setattr(linux_sweep, "commit_time", lambda: 1000)

    def build(make, epoch, log_path):
        epochs.append(epoch)
        if epoch is not None and epoch - 1000 in broken:
            return False
        image.write_bytes(str(epoch).encode())
        return True

    def run_tests(select, run_dir):
        k = int(os.path.basename(run_dir)[1:])
        failed = fails.get(k, [])
        return failed, "passed" if not failed else f"{len(failed)} failed"

    monkeypatch.setattr(linux_sweep, "build", build)
    monkeypatch.setattr(linux_sweep, "run_tests", run_tests)
    rc = linux_sweep.main(["--count", "4", "--out", str(tmp_path / "out")])
    with open(tmp_path / "out" / "summary.json") as f:
        return rc, epochs, json.load(f)


def test_every_build_passing_exits_0_and_rebuilds_the_commit(tmp_path, monkeypatch):
    rc, epochs, summary = sweep(tmp_path, monkeypatch, {})
    assert rc == 0
    # k = 1..4 at the commit's time + k, then the commit's own build (no epoch given)
    assert epochs == [1001, 1002, 1003, 1004, None]
    assert [b["result"] for b in summary["builds"]] == ["passed"] * 4
    assert summary["by_test"] == {}


def test_failures_are_listed_per_test_and_exit_1(tmp_path, monkeypatch):
    rc, _, summary = sweep(tmp_path, monkeypatch, {2: ["t_a", "t_b"], 4: ["t_a"]}, broken=frozenset({3}))
    assert rc == 1
    assert summary["by_test"] == {"t_a": [2, 4], "t_b": [2]}
    assert [b["result"] for b in summary["builds"]] == ["passed", "2 failed", "build failed", "1 failed"]
    assert summary["builds"][2]["image"] is None
