# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""tools/vux_tool.py's linux-put and linux-get on a model of the board's shell and vuxlink (no
board, no emulator): what they type, transfer v2's bytes paced within a block, and the way
back (fw_common::download's protocol, which firmware/fw_common/tests/download.rs holds the
device to) with kernel lines spliced into its lines, headers and blocks, which come again until
they are whole. sim/emu/test_linux.py runs them on the emulator's Linux with the real vuxlink."""

import binascii
import os
import shlex
import struct
import sys
import time

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import tools.vux_tool as vux_tool  # noqa: E402

PROMPT = b"dev@vux9k:~$ "
KERNEL = b"[  123.456789] sysmon (25): drop_caches: 4\r\n"
BLOCK = vux_tool.UPLOAD_V2_BLOCK
QUIET = 0.05


def crc(data: bytes) -> int:
    return binascii.crc32(data) & 0xFFFFFFFF


class Board:
    """A serial port to the board's shell (each typed byte echoed, Ctrl+U drops the line, a line
    ended by LF run) with a model of vuxlink: `vuxlink recv PATH` takes transfer v2 into
    files[PATH], `vuxlink send PATH` sends files[PATH] as fw_common::download does. splice:
    {(where, n): bytes} put into the n-th output of that kind ("line", "head", "data") at its
    middle; missing: vuxlink isn't on the card."""

    def __init__(self, files=None, splice=None, missing=False, bad_crc=False, drip=0):
        self.bad_crc = bad_crc
        self.drip = drip  # read() hands out at most this many bytes (0: all it is asked for)
        self.files: dict[str, bytes] = dict(files or {})
        self.splice = dict(splice or {})
        self.missing = missing
        self.count: dict[str, int] = {}
        self.line = b""
        self.lines: list[str] = []
        self.pending = b""
        self.writes: list[tuple[float, bytes]] = []
        self.mode: str | None = None
        self.answers = b""
        self.sent: list[int] = []  # blocks sent, in order (retries again)

    def emit(self, kind, data):
        n = self.count.get(kind, 0)
        self.count[kind] = n + 1
        extra = self.splice.get((kind, n))
        if extra:
            data = data[: len(data) // 2] + extra + data[len(data) // 2 :]
        self.pending += data

    # The shell
    def run(self, line: str):
        self.lines.append(line)
        words = shlex.split(line)
        if words[:1] != ["vuxlink"]:
            self.pending += b"\r\n" + PROMPT
            return
        self.pending += b"\r\n"
        if self.missing:
            self.pending += b"-sh: vuxlink: not found\r\n" + PROMPT
            return
        self.mode, self.path = words[1], words[2]
        if self.mode == "recv":
            self.rx = b""
            self.emit("line", b"[READY-V2]\n")
        else:
            data = self.files.get(self.path)
            if data is None:
                self.pending += f"vuxlink: {self.path}: No such file or directory\r\n".encode() + PROMPT
                self.mode = None
                return
            self.out = data
            self.index = 0
            self.tries = 0
            self.emit("line", b"[GET-LEN:%d]\n" % len(data))

    def done(self, line: bytes):
        self.emit("line", line)
        self.pending += PROMPT
        self.mode = None

    # vuxlink recv: transfer v2's device
    def recv(self, b: int):
        self.rx += bytes([b])
        if len(self.rx) < 4:
            return
        if len(self.rx) == 4:
            self.len = struct.unpack("<I", self.rx)[0]
            self.emit("line", b"[LEN:%d]\n[READY-BLK:0]\n" % self.len)
            return
        got = len(self.rx) - 4
        if got <= self.len:
            if got == self.len:
                self.emit("line", b"[READY-CRC]\n")
            elif got % BLOCK == 0:
                self.emit("line", b"[READY-BLK:%d]\n" % (got // BLOCK))
            return
        if got == self.len + 4:
            data = self.rx[4 : 4 + self.len]
            sent = struct.unpack("<I", self.rx[-4:])[0] ^ self.bad_crc
            if sent != crc(data):
                self.done(b"[ERR] CRC mismatch: sent %08X, received %08X\n" % (sent, crc(data)))
            else:
                self.files[self.path] = data
                self.done(b"[OK] %d bytes CRC %08X\n" % (len(data), crc(data)))

    # vuxlink send: fw_common::download
    def block(self):
        part = self.out[self.index * BLOCK : (self.index + 1) * BLOCK]
        self.sent.append(self.index)
        self.emit("head", b"[BLK:%d]\n" % self.index)
        self.emit("data", part + struct.pack("<I", crc(part)))

    def send(self, b: int):
        blocks = (len(self.out) + BLOCK - 1) // BLOCK
        if b == ord("R"):
            self.tries += 1
            if self.tries > 8:
                self.done(b"[ERR] Too many retries at block %d\n" % self.index)
            else:
                self.block()
            return
        assert b == ord("A"), b
        if self.sent:
            self.index += 1
            self.tries = 0
        if self.index < blocks:
            self.block()
        else:
            self.done(b"[OK] %d bytes CRC %08X\n" % (len(self.out), crc(self.out)))

    # The port
    def write(self, data: bytes) -> int:
        self.writes.append((time.monotonic(), bytes(data)))
        for b in data:
            if self.mode == "recv":
                self.recv(b)
            elif self.mode == "send":
                self.send(b)
            elif b == 0x15:
                self.line = b""
            elif b == 0x0A:
                self.run(self.line.decode())
                self.line = b""
            else:
                self.line += bytes([b])
                self.pending += bytes([b])
        return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.pending = b""

    @property
    def in_waiting(self):
        return len(self.pending)

    def read(self, n=1):
        n = min(n, self.drip) if self.drip else n
        out, self.pending = self.pending[:n], self.pending[n:]
        if not out:
            time.sleep(0.001)
        return out

    def read_until(self, expected=b"\n", size=None):
        out = b""
        end = time.monotonic() + 0.1
        while not out.endswith(expected) and time.monotonic() < end:
            out += self.read(1)
        return out


DATA = bytes((i * 7 + i // 300) & 0xFF for i in range(1300))


def test_put_types_vuxlink_recv_and_paces_each_block():
    board = Board()
    assert vux_tool.linux_put(board, DATA, "my file.txt", chunk=16, gap_ms=2) == (
        f"[OK] {len(DATA)} bytes CRC {crc(DATA):08X}"
    )
    assert board.lines[-1] == "vuxlink recv 'my file.txt'"
    assert board.files["my file.txt"] == DATA
    # After the length (4 bytes): the blocks in chunks of 16, each at least 2 ms after the one
    # before within a block, and last the CRC
    at = next(i for i, (_, d) in enumerate(board.writes) if d == struct.pack("<I", len(DATA)))
    body = board.writes[at + 1 : -1]
    assert b"".join(d for _, d in body) == DATA
    assert board.writes[-1][1] == struct.pack("<I", crc(DATA))
    assert all(len(d) == 16 for _, d in body[:-1]), [len(d) for _, d in body]
    per_block = BLOCK // 16
    gaps = [b[0] - a[0] for i, (a, b) in enumerate(zip(body, body[1:], strict=False)) if (i + 1) % per_block]
    assert min(gaps) >= 0.002, min(gaps)


def test_put_with_kernel_lines_in_its_lines():
    board = Board(splice={("line", 1): KERNEL, ("line", 3): KERNEL})
    vux_tool.linux_put(board, DATA, "a", gap_ms=0)
    assert board.files["a"] == DATA


def test_put_failures():
    with pytest.raises(vux_tool.LinkError, match="not found"):
        vux_tool.linux_put(Board(missing=True), DATA, "a", gap_ms=0)
    board = Board(bad_crc=True)
    with pytest.raises(vux_tool.LinkError, match="CRC mismatch"):
        vux_tool.linux_put(board, DATA, "a", gap_ms=0)
    assert "a" not in board.files
    assert board.mode is None


def test_put_an_empty_file():
    board = Board()
    vux_tool.linux_put(board, b"", "empty")
    assert board.lines[-1] == "true >empty"
    assert board.mode is None


@pytest.mark.parametrize("length", [0, 1, 511, 512, 513, 1300])
def test_get(length):
    data = DATA[:length]
    board = Board(files={"f": data})
    assert vux_tool.linux_get(board, "f", quiet=QUIET) == data
    assert board.lines[-1] == "vuxlink send f"
    assert board.sent == list(range((length + BLOCK - 1) // BLOCK))


@pytest.mark.parametrize(
    "splice",
    [
        {("data", 0): KERNEL},  # inside a block's bytes: its CRC fails, it comes again
        {("data", 1): KERNEL, ("data", 2): KERNEL},  # twice in a row
        {("head", 1): KERNEL},  # inside a header: the console goes quiet, it comes again
        {("line", 0): KERNEL},  # inside [GET-LEN:n]
        {("line", 1): KERNEL},  # inside [OK]
    ],
)
def test_get_with_a_kernel_line(splice):
    board = Board(files={"f": DATA}, splice=splice)
    assert vux_tool.linux_get(board, "f", quiet=QUIET) == DATA
    broken = sum(1 for kind, _ in splice if kind in ("data", "head"))
    assert len(board.sent) == 3 + broken


def test_get_a_file_that_holds_err_lines():
    """A file's bytes with vuxlink's own [ERR] text and a prompt in them (a program, a log of a
    session), a few bytes at a time: they are a block's bytes, not vuxlink's error."""
    data = DATA[:300] + b"\n[ERR] Answer timeout at block 0\n" + PROMPT + DATA[:900]
    board = Board(files={"f": data}, drip=7)
    assert vux_tool.linux_get(board, "f", quiet=QUIET) == data
    board = Board(files={"f": data}, drip=7, splice={("data", 1): KERNEL})
    assert vux_tool.linux_get(board, "f", quiet=QUIET) == data


def test_get_failures():
    with pytest.raises(vux_tool.LinkError, match="not found"):
        vux_tool.linux_get(Board(missing=True), "f", quiet=QUIET)
    with pytest.raises(vux_tool.LinkError, match="No such file"):
        vux_tool.linux_get(Board(), "f", quiet=QUIET)
    # Every try of block 0 broken: both sides give up
    board = Board(files={"f": DATA}, splice={("data", n): KERNEL for n in range(9)})
    with pytest.raises(vux_tool.LinkError, match="block 0 broken 9 times"):
        vux_tool.linux_get(board, "f", quiet=QUIET)
    assert board.mode is None, "vuxlink ended too"


def test_nothing_typed_without_a_prompt():
    class Silent(Board):
        def write(self, data):
            self.writes.append((time.monotonic(), bytes(data)))
            return len(data)

    for call in (lambda b: vux_tool.linux_put(b, DATA, "a"), lambda b: vux_tool.linux_get(b, "a")):
        board = Silent()
        with pytest.raises(vux_tool.LinuxShellError, match="no Linux shell prompt"):
            call(board)
        assert b"".join(d for _, d in board.writes) == vux_tool.LINUX_KILL_LINE + b"\n"
