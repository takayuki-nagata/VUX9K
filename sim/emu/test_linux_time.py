# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""tools/vux_tool.py's linux-time on a fake shell (no board, no emulator): the line it types at
the prompt (settime with the host's clock and offset), in echoed chunks, and that it types
nothing where no prompt answers (a program holding the console). sim/emu/test_linux.py runs it
on the emulator's Linux, where settime sets the clock."""

import os
import sys
import time

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import tools.vux_tool as vux_tool  # noqa: E402

PROMPT = "dev@vux9k:~$ "


class FakeShell:
    """A serial port to a line-editing shell: every byte echoed, Ctrl+U drops the line, a line
    ended by LF is run (lines[]) and answered with output and PROMPT. answer=False: nothing
    answers (vi, python, a dead console). A kernel line can be spliced into the echo."""

    def __init__(self, answer=True, output=b"", kernel_line=b""):
        self.answer = answer
        self.output = output
        self.kernel_line = kernel_line
        self.line = b""
        self.lines: list[str] = []
        self.written = b""
        self.pending = b""

    def write(self, data: bytes) -> int:
        self.written += data
        if not self.answer:
            return len(data)
        for b in data:
            c = bytes([b])
            if c == vux_tool.LINUX_KILL_LINE:
                self.line = b""
            elif c == b"\n":
                self.lines.append(self.line.decode())
                out = self.output if self.line else b""
                self.pending += b"\r\n" + out + PROMPT.encode()
                self.line = b""
            else:
                self.line += c
                self.pending += c
                if self.kernel_line and len(self.line) == 4:
                    self.pending += self.kernel_line
        return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.pending = b""

    @property
    def in_waiting(self):
        return len(self.pending)

    def read(self, n=1):
        out, self.pending = self.pending[:n], self.pending[n:]
        if not out:
            time.sleep(0.001)
        return out


def test_types_settime_with_the_hosts_clock_and_offset():
    shell = FakeShell()
    before = int(time.time())
    assert vux_tool.linux_time(shell) == ""
    after = int(time.time()) + 1
    assert shell.lines[0] == ""  # the empty line that showed the prompt
    cmd, epoch, offset = shell.lines[1].split()
    assert cmd == "settime" and before <= int(epoch) <= after
    assert int(offset) == vux_tool.host_utc_offset_min(int(epoch))
    # In chunks of LINUX_SEND_CHUNK, each after the echo of what came before
    assert shell.written.startswith(vux_tool.LINUX_KILL_LINE + b"\n")


def test_offset_given_and_settimes_note():
    shell = FakeShell(output=b"settime: time zone offset 330 minutes from the next boot\r\n")
    out = vux_tool.linux_time(shell, offset_min=330)
    assert shell.lines[1].endswith(" 330")
    assert out == "settime: time zone offset 330 minutes from the next boot"


def test_a_kernel_line_in_the_echo():
    shell = FakeShell(kernel_line=b"[  12.345678] mmc0: card removed\r\n")
    vux_tool.linux_time(shell, offset_min=0)
    assert shell.lines[1].startswith("settime ")


def test_settime_failing_raises():
    shell = FakeShell(output=b"-sh: settime: not found\r\n")
    with pytest.raises(vux_tool.LinuxShellError, match="not found"):
        vux_tool.linux_time(shell, offset_min=0)


def test_nothing_typed_without_a_prompt():
    shell = FakeShell(answer=False)
    with pytest.raises(vux_tool.LinuxShellError, match="no Linux shell prompt"):
        vux_tool.linux_time(shell)
    assert shell.written == vux_tool.LINUX_KILL_LINE + b"\n"
