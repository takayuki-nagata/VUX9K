# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""scripts/linux_sweep.py's reading of pytest's JUnit XML (make linux-sweep)."""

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
