#!/usr/bin/env python3
# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""
VUX9K Host Tooling (vux_tool.py)
For the two-stage boot on the Tang Nano 9K and its emulator:
- a serial terminal (monitor) and the FPGA reset,
- VUX9 v4 files (mkv4) and FAT32 card images (mkfat),
- the first stage's prompt: card report (sd-info), RAM boot of a second stage (run),
  and installing a second stage as \\VUX9K\\STAGE2.BIN (install-stage2),
- the second stage's prompt: files on the card (ls, mkdir, put, put-tree) and starting an application
  (run-app),
- Linux's shell on the board's console: its clock set from the host's (linux-time), files to
  and from it (linux-put, linux-put-tree, linux-get: vuxlink),
- transfer v2 (send_upload_v2) and the functions the tests use.
"""

import argparse
import binascii
import glob
import os
import re
import shlex
import struct
import sys
import time
from dataclasses import dataclass

try:
    import pyftdi.serialext
except ImportError:
    pyftdi = None

try:
    import serial
except ImportError:
    serial = None

# The VUX9 v4 file header, as firmware/fw_common/src/header.rs (the firmware's side)
# defines it; sim/emu/test_vux9_header.py keeps the two in step.
VUX_MAGIC = 0x56555839  # "VUX9"
HEADER_LEN = 64
SECTOR = 512
MODE_HACK = 0
MODE_RISCV = 1
# magic, header_version (u16), reserved (u16, 0), mode, size, load_addr, entry_point,
# crc32, version (the application's), name (32 bytes, NUL-padded); little-endian
HEADER_FORMAT = "<IHHIIIIII32s"
# The first stage's and the second stage's prompts
S1_PROMPT = "s1> "
S2_PROMPT = "s2> "


HEADER_VERSION_V4 = 4
XMEM_BASE = 0x80000000  # the PSRAM, where RV32 images load by default
# Hack's segments in the PSRAM (soc_pkg::HACK_I_BASE/HACK_D_BASE): a Hack image's load
# address is a byte offset in the 64 KB instruction segment (default 0; it starts at 0),
# its data word A is the 32-bit word at HACK_D_BASE + 4 * A
HACK_I_BASE = 0x80000000
HACK_I_BYTES = 0x10000
HACK_D_BASE = 0x80020000


@dataclass(frozen=True)
class ImageHeader:
    mode: int
    size: int
    crc32: int
    name: bytes = b""
    version: int = 1
    load_addr: int = 0
    entry_point: int = 0

    def pack(self, magic=VUX_MAGIC, header_version=HEADER_VERSION_V4, reserved=0):
        return struct.pack(
            HEADER_FORMAT,
            magic,
            header_version,
            reserved,
            self.mode,
            self.size,
            self.load_addr,
            self.entry_point,
            self.crc32,
            self.version,
            self.name[:32].ljust(32, b"\x00"),
        )

    @classmethod
    def parse(cls, data):
        """The v4 header at the start of data if the firmware accepts it (magic, version 4,
        reserved 0; fw_common's ImageHeader::parse), else None."""
        if len(data) < HEADER_LEN:
            return None
        magic, hver, reserved, mode, size, load, entry, crc, ver, name = struct.unpack_from(HEADER_FORMAT, data)
        if magic != VUX_MAGIC or hver != HEADER_VERSION_V4 or reserved != 0:
            return None
        return cls(mode, size, crc, name, ver, load, entry)


DEFAULT_FTDI_URL = "ftdi://ftdi:2232/2"


def find_tangnano_uart_port():
    by_id_dir = "/dev/serial/by-id"
    if os.path.exists(by_id_dir):
        try:
            entries = os.listdir(by_id_dir)
            # Priority 1: SIPEED / Debugger interface 01 (UART port)
            for entry in entries:
                entry_lower = entry.lower()
                if (
                    "sipeed" in entry_lower
                    or "debugger" in entry_lower
                    or "tang" in entry_lower
                    or "gowin" in entry_lower
                ) and ("if01" in entry_lower or "if1" in entry_lower):
                    return os.path.join(by_id_dir, entry)
            # Priority 2: Any interface 01 device that is NOT FT232R (excluding other host FT232R UARTs)
            for entry in entries:
                entry_lower = entry.lower()
                if "ft232r" not in entry_lower and ("if01" in entry_lower or "if1" in entry_lower):
                    return os.path.join(by_id_dir, entry)
        except Exception:
            pass

    # Priority 3: /dev/ttyUSB3 (standard for Tang Nano 9K when ttyUSB2 is JTAG and ttyUSB0/1 are other hosts)
    if os.path.exists("/dev/ttyUSB3"):
        return "/dev/ttyUSB3"
    return None


# The board's USB-UART bridge (a BL702 that emulates an FT2232) keeps one line setting for
# both of its interfaces: SET_BAUD, on either interface, only stores a rate, and SET_DATA, on
# either, restarts the UART at the stored rate. Linux's ftdi_sio sends SET_DATA before
# SET_BAUD when a port opens, so a freshly opened port runs at the rate stored last (57600
# after ModemManager probed the JTAG tty, see modemmanager_hint) until the next SET_DATA.
def apply_line_settings(ser):
    """Make the bridge apply this port's own rate: set the line format twice (two SET_DATA)."""
    if serial is None or not isinstance(ser, serial.Serial):
        return  # the emulator's socket, or pyftdi (no kernel driver in between)
    stopbits = ser.stopbits
    ser.stopbits = serial.STOPBITS_TWO if stopbits == serial.STOPBITS_ONE else serial.STOPBITS_ONE
    ser.stopbits = stopbits


def _read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def modemmanager_hint(tty, sysfs="/sys", run="/run", proc="/proc", settle=2.0):
    """Why ModemManager can garble the board's UART, or "" if it can't.

    ModemManager probes every new serial port. openFPGALoader hands the bridge's JTAG
    interface back as a new tty after each load; ModemManager opens it at 57600 baud and the
    bridge applies that rate to the board's UART too, now or at the next open (see
    apply_line_settings). Harmless when ModemManager isn't running or every tty of the
    board carries ID_MM_DEVICE_IGNORE=1 or ID_MM_PORT_IGNORE=1 (tools/70-vux9k-board.rules).
    Only usb-serial ttys (ttyUSBn, as the board's ftdi_sio ports) are looked at. A tty
    openFPGALoader has just handed back has no udev data for ~20 ms (measured 2026-10-15),
    until udev has run its rules: while udev's database exists, a tty without data is
    waited for up to settle seconds.
    """
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return ""
    if not any(_read_text(os.path.join(proc, p, "comm")).strip() == "ModemManager" for p in pids):
        return ""
    name = os.path.basename(os.path.realpath(tty))
    dev = os.path.realpath(os.path.join(sysfs, "class", "tty", name, "device"))
    while dev != os.path.dirname(dev) and not os.path.isfile(os.path.join(dev, "idVendor")):
        dev = os.path.dirname(dev)
    if not os.path.isfile(os.path.join(dev, "idVendor")):
        return ""  # not a USB tty (e.g. the emulator)
    # usb-serial: <device>/<interface>/ttyUSBn/tty/ttyUSBn (ftdi_sio, as on the board)
    ttys = sorted({os.path.basename(t) for t in glob.glob(os.path.join(dev, "*", "*", "tty", "*"))})
    deadline = time.monotonic() + settle if os.path.isdir(os.path.join(run, "udev", "data")) else 0.0
    while True:
        probed, unknown = [], []
        for t in ttys:
            devno = _read_text(os.path.join(sysfs, "class", "tty", t, "dev")).strip()
            props = _read_text(os.path.join(run, "udev", "data", "c" + devno)).splitlines() if devno else []
            if not props:
                unknown.append(t)  # udev not done with it yet, or its database not visible here
            elif not {"E:ID_MM_DEVICE_IGNORE=1", "E:ID_MM_PORT_IGNORE=1"} & set(props):
                probed.append(t)
        if not unknown or time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    if not probed and not unknown:
        return ""
    why = f"may probe the board's {', '.join(probed)}" if probed else ""
    if unknown:
        why += ("; " if why else "") + f"can't tell whether it ignores {', '.join(unknown)} (no udev data readable)"
    return (
        f"ModemManager is running and {why}: its probe sets 57600 baud, which the board's USB bridge "
        "applies to the board's UART and garbles its output. Install tools/70-vux9k-board.rules "
        "(instructions in the file) or stop ModemManager."
    )


def garbled(data):
    """True if data (bytes, or text decoded with errors="replace") holds what the firmware
    and the demos never send: non-ASCII or control bytes, i.e. the UART ran at another rate."""
    codes = data if isinstance(data, (bytes, bytearray)) else [ord(c) for c in data]
    return any(c >= 0x80 or (c < 0x20 and c not in (0x09, 0x0A, 0x0D, 0x1B)) for c in codes)


def garbled_hint(data):
    """A note for a failure message when the output is garbled, else ""."""
    if not garbled(data):
        return ""
    return (
        "the output is garbled: the board's USB bridge received it at another baud rate "
        "(ModemManager probing the board? see tools/70-vux9k-board.rules)"
    )


def open_port(port_name="auto", baudrate=115200, timeout=0.2):
    if port_name == "auto":
        port = find_tangnano_uart_port()
        if port is not None and serial is not None:
            try:
                ser = serial.Serial(port, baudrate=baudrate, timeout=timeout)
            except Exception:
                pass
            else:
                apply_line_settings(ser)
                return ser

        # If pyftdi is available and by-id did not work, try pyftdi URL
        if pyftdi is not None:
            try:
                ser = pyftdi.serialext.serial_for_url(DEFAULT_FTDI_URL, baudrate=baudrate, timeout=timeout)
                return ser
            except Exception:
                pass

        raise RuntimeError("Could not open Tang Nano 9K UART port automatically. Ensure Tang Nano 9K is connected.")
    elif port_name.startswith("ftdi://"):
        if pyftdi is None:
            raise RuntimeError("pyftdi is not installed for ftdi:// URLs!")
        ser = pyftdi.serialext.serial_for_url(port_name, baudrate=baudrate, timeout=timeout)
        return ser
    else:
        if serial is None:
            raise RuntimeError("pyserial is not installed!")
        # serial_for_url also takes URLs such as socket://localhost:PORT (the emulator)
        ser = serial.serial_for_url(port_name, baudrate=baudrate, timeout=timeout)
        apply_line_settings(ser)
        return ser


def drain_serial(ser, timeout=0.15):
    """Drain all pending bytes from UART input buffers"""
    try:
        ser.reset_input_buffer()
    except Exception:
        pass
    t0 = time.time()
    while time.time() - t0 < timeout:
        if getattr(ser, "in_waiting", 0) > 0:
            ser.read(ser.in_waiting)
            t0 = time.time()
        time.sleep(0.01)


def send_cmd_and_wait(ser, cmd_char, timeout=5.0, prompt=S1_PROMPT):
    """Send a one-key command and read until the prompt after its answer. The first stage
    answers a key with `[CMD:0xNN]` before anything else, so with its prompt the read ends at
    the prompt after that marker: earlier output still arriving after the drain (a command
    list and a prompt, which hold the key's letter too) doesn't end it early. With another
    prompt, after the key's echo."""
    drain_serial(ser, timeout=0.1)
    ser.write(cmd_char.encode("utf-8"))
    ser.flush()
    mark = f"[CMD:0x{ord(cmd_char):02X}]" if prompt == S1_PROMPT else cmd_char
    start = time.time()
    buf = ""
    while time.time() - start < timeout:
        c = ser.read(256)
        if c:
            buf += c.decode("utf-8", errors="replace")
            k = buf.find(mark)
            if k >= 0 and prompt in buf[k + len(mark) :]:
                break
    return buf


# The monitor's pacing of what it sends to the board (--paste-chunk, --paste-gap-ms): at
# 115200 bps a byte takes 87 us, and the board's UART holds 32 in its RX FIFO (2.8 ms), which
# Linux's liteuart driver empties on its interrupt. A paste sent back to back loses what comes
# while the kernel keeps interrupts off for longer than that: the SoC's, not a bug
# (sim/emu/test_linux.py's test_paste records how much). 16 bytes take 1.4 ms on the wire, half
# the FIFO, and 20 ms from one chunk's start to the next leaves the interrupt that long to come.
# 800 B/s, a 200-byte paste in 0.25 s. The gap stays
# below busybox's 50 ms wait for an escape sequence's next byte (libbb/read_key.c), so an
# arrow key's ESC [ A that a chunk's end splits is still one key to vi. The stages read
# their UART as they wait for a key, as fast as it comes.
PASTE_CHUNK = 16
PASTE_GAP_MS = 20


class Pacer:
    """What the host types or pastes, sent at most `chunk` bytes at a time and `gap` seconds
    from one chunk to the next; what fits in one chunk goes at once when the last one went
    long enough ago (a key, an arrow key's escape sequence). chunk 0 or gap 0: everything at
    once. The caller gives the time (time.monotonic(), the emulator's clock in the tests)."""

    def __init__(self, chunk=PASTE_CHUNK, gap=PASTE_GAP_MS / 1000):
        self.chunk = chunk
        self.gap = gap
        self.pending = bytearray()
        self.last = None  # when the last chunk went

    @property
    def paced(self):
        return self.chunk > 0 and self.gap > 0

    def push(self, data):
        self.pending += data

    def wait(self, now):
        """Seconds until the next chunk may go (0: now), None with nothing pending."""
        if not self.pending:
            return None
        if self.last is None or not self.paced:
            return 0.0
        return max(0.0, self.last + self.gap - now)

    def pop(self, now):
        """The next chunk if it may go now, else b""."""
        if self.wait(now) != 0.0:
            return b""
        n = self.chunk if self.paced else len(self.pending)
        out = bytes(self.pending[:n])
        del self.pending[:n]
        self.last = now
        return out


def monitor_output(data):
    """The board's output for the host's terminal: every bare LF as CR LF (the stages print
    LF alone; Linux's tty turns LF into CR LF itself, ONLCR). Only a bare LF changes: busybox's
    vi turns ONLCR off and moves its cursor with ESC [ row ; col H, never a bare LF, so its
    screen reaches the terminal as it was sent."""
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


# The monitor's own keys: Ctrl+] and then one of MONITOR_COMMANDS; Ctrl+] twice sends one to the
# board (telnet's escape character; Ctrl+C goes to the board, where it stops a program)
MONITOR_PREFIX = 0x1D
MONITOR_COMMANDS = {
    ord("t"): "set Linux's clock to the host's (linux-time)",
    ord("p"): "put a file on Linux (linux-put)",
    ord("g"): "get a file from Linux (linux-get)",
    ord("q"): "quit",
}
MONITOR_HELP = (
    "Ctrl+] then: "
    + ", ".join(f"{chr(k)} {v}" for k, v in MONITOR_COMMANDS.items())
    + "; Ctrl+] again: Ctrl+] to the board"
)


class MonitorKeys:
    """The keys typed into the monitor, split into what goes to the board and the monitor's
    commands: feed() returns a list of bytes (for the board) and str (a command's key, or "?"
    for a key after Ctrl+] that is none). A Ctrl+] at the end of what came waits for the next."""

    def __init__(self):
        self.prefixed = False

    def feed(self, data):
        out: list[bytes | str] = []
        board = bytearray()
        for b in data:
            if self.prefixed:
                self.prefixed = False
                if b == MONITOR_PREFIX:
                    board.append(b)
                    continue
                if board:
                    out.append(bytes(board))
                    board = bytearray()
                out.append(chr(b) if b in MONITOR_COMMANDS else "?")
            elif b == MONITOR_PREFIX:
                self.prefixed = True
            else:
                board.append(b)
        if board:
            out.append(bytes(board))
        return out


def _monitor_ask(question):
    """A line from the user (the terminal cooked meanwhile by the caller); "" on EOF."""
    try:
        return input(question).strip()
    except EOFError:
        return ""


def monitor_command(ser, key, ask=_monitor_ask, say=print):
    """One of MONITOR_COMMANDS but q, run on the port: the file names asked for with ask().
    Reports with say(); returns nothing (a failure is reported, the monitor goes on)."""

    def progress(i, n):
        say(f"\r  block {i + 1}/{n}", end="", flush=True)

    try:
        if key == "t":
            out = linux_time(ser)
            say("[vux_tool] the board's clock set to the host's" + (f": {out}" if out else ""))
        elif key == "p":
            local = _monitor_ask_path(ask, "put: the host's file? ")
            if not local:
                return
            remote = ask(f"put: the board's path? [{os.path.basename(local)}] ") or os.path.basename(local)
            with open(local, "rb") as f:
                data = f.read()
            t = time.monotonic()
            ok = linux_put(ser, data, remote, progress)
            say(f"\n[vux_tool] {remote}: {ok} ({time.monotonic() - t:.1f} s)")
        elif key == "g":
            remote = ask("get: the board's path? ")
            if not remote:
                return
            local = ask(f"get: the host's file? [{os.path.basename(remote)}] ") or os.path.basename(remote)
            t = time.monotonic()
            data = linux_get(ser, remote, progress)
            with open(local, "wb") as out:
                out.write(data)
            say(f"\n[vux_tool] {local}: {len(data)} bytes ({time.monotonic() - t:.1f} s)")
    except (LinuxShellError, LinkError, OSError) as e:
        say(f"\n[vux_tool] {e}")


def _monitor_ask_path(ask, question):
    path = ask(question)
    return os.path.expanduser(path) if path else ""


def cmd_monitor(args):
    """Interactive Full-Duplex Serial Terminal Monitor"""
    ser = open_port(args.port, baudrate=args.baud, timeout=0.05)
    # Drain any stale or truncated bytes from prior disconnects
    drain_serial(ser, timeout=0.1)

    print(f"=== Connected to VUX9K on {args.port} ({args.baud} bps) ===")
    print("Interactive mode active: type commands directly. Ctrl+C goes to the board.")
    print(MONITOR_HELP + ".\n")

    # Send return to trigger fresh prompt
    ser.write(b"\r")
    ser.flush()

    import select
    import termios
    import tty

    pacer = Pacer(args.paste_chunk, args.paste_gap_ms / 1000)
    keys = MonitorKeys()
    is_tty = sys.stdin.isatty()
    old_settings = None

    def raw():
        # Raw: every key as it is typed (Enter as CR, which Linux's tty turns into LF, ICRNL,
        # and vi takes as it is), Ctrl+C as 0x03 to the board (it stops a program there: Linux's
        # shell, MicroPython's REPL), only Ctrl+] below is the monitor's
        tty.setraw(sys.stdin.fileno())
        # Output post-processing on again, for this tool's own lines (monitor_output gives the
        # board's bytes CR LF already)
        try:
            mode = termios.tcgetattr(sys.stdin)
            mode[1] |= termios.OPOST | termios.ONLCR
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, mode)
        except Exception:
            pass

    if is_tty:
        old_settings = termios.tcgetattr(sys.stdin)
        raw()

    try:
        while True:
            rlist = []
            if ser.fileno() >= 0:
                rlist.append(ser.fileno())
            if is_tty:
                rlist.append(sys.stdin.fileno())

            # Wake for the next chunk of a paste too
            due = pacer.wait(time.monotonic())
            readable, _, _ = select.select(rlist, [], [], 0.05 if due is None else min(0.05, due))

            if is_tty and sys.stdin.fileno() in readable:
                typed = os.read(sys.stdin.fileno(), 1024)
                if not typed:
                    break
                quit_ = False
                for part in keys.feed(typed):
                    if isinstance(part, bytes):
                        pacer.push(part)
                    elif part == "q":
                        quit_ = True
                        break
                    elif part == "?":
                        print("\r\n[vux_tool] " + MONITOR_HELP)
                    else:
                        # A command takes the port: what was typed before it goes first, then
                        # the terminal is cooked for its questions
                        rest = bytes(pacer.pending)
                        pacer.pending.clear()
                        if rest:
                            ser.write(rest)
                            ser.flush()
                        if old_settings is not None:
                            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)
                        print()
                        monitor_command(ser, part)
                        if old_settings is not None:
                            raw()
                if quit_:
                    break

            chunk = pacer.pop(time.monotonic())
            if chunk:
                ser.write(chunk)
                ser.flush()

            if (ser.fileno() in readable) or (getattr(ser, "in_waiting", 0) > 0):
                data = ser.read(getattr(ser, "in_waiting", 0) or 256)
                if data:
                    formatted = monitor_output(data)
                    if is_tty:
                        os.write(sys.stdout.fileno(), formatted)
                    else:
                        sys.stdout.write(formatted.decode("utf-8", errors="replace"))
                        sys.stdout.flush()

    except KeyboardInterrupt:
        pass
    finally:
        if is_tty and old_settings is not None:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)
        print("\r\n=== Disconnected ===")
        ser.close()


# =====================================================================
# Core Reusable API Functions (Shared with test_hardware.py & tests)
# =====================================================================


def _read_payload(file_or_bytes):
    """(payload, default name): the bytes as given, or a file's contents and stem."""
    if isinstance(file_or_bytes, (bytes, bytearray)):
        return bytes(file_or_bytes), None
    if not os.path.exists(file_or_bytes):
        raise FileNotFoundError(f"File {file_or_bytes} not found!")
    with open(file_or_bytes, "rb") as f:
        return f.read(), os.path.splitext(os.path.basename(file_or_bytes))[0]


def pack_hack(payload):
    """A Hack binary (16-bit big-endian instructions) in the 32-bit little-endian words
    the Hack CPU fetches: two instructions per word, the first in the low half."""
    packed = bytearray()
    for i in range(0, len(payload), 4):
        chunk = payload[i : i + 4].ljust(4, b"\x00")
        instr0 = (chunk[0] << 8) | chunk[1]
        instr1 = (chunk[2] << 8) | chunk[3]
        packed.extend(struct.pack("<I", (instr1 << 16) | instr0))
    return bytes(packed)


def build_vux9_v4_image(
    file_or_bytes,
    name="",
    mode="riscv",
    version=1,
    load_addr=None,
    entry_point=None,
    crc_override=None,
    magic_override=None,
):
    """A VUX9 v4 file: the 64-byte header, then the payload (Hack binaries packed as
    pack_hack does). load_addr defaults to XMEM_BASE for RV32 and 0 for Hack (an offset in
    Hack's instruction segment, HACK_I_BASE), entry_point to load_addr. Returns (bytes,
    ImageHeader)."""
    payload, default_name = _read_payload(file_or_bytes)
    mode_val = MODE_HACK if mode == "hack" else MODE_RISCV
    if mode_val == MODE_HACK:
        payload = pack_hack(payload)
    if load_addr is None:
        load_addr = XMEM_BASE if mode_val == MODE_RISCV else 0
    header = ImageHeader(
        mode=mode_val,
        size=len(payload),
        crc32=crc_override if crc_override is not None else binascii.crc32(payload) & 0xFFFFFFFF,
        name=(name or default_name or "").encode("ascii", errors="replace"),
        version=version,
        load_addr=load_addr,
        entry_point=load_addr if entry_point is None else entry_point,
    )
    magic = magic_override if magic_override is not None else VUX_MAGIC
    return header.pack(magic) + payload, header


UPLOAD_V2_BLOCK = 512


class UploadError(Exception):
    """A transfer v2 that failed: the device's [ERR] line, or what the host saw."""


# A kernel line spliced into a transfer's line (Linux's console is also the kernel's: vuxlink)
_KERNEL_LINE_BYTES = re.compile(rb"\[ *\d+\.\d{6}\] [^\r\n]*\r?\n")


def _upload_line(ser, deadline, fail=None):
    """The device's next transfer line ([READY...], [LEN:...], [GET-LEN:...], [OK]...,
    [ERR]...), with any kernel line spliced into it taken out; other lines (echo, banners) are
    skipped. fail: a pattern for lines that end the exchange (a shell's "not found"), raised
    as UploadError."""
    buf = b""
    while time.monotonic() < deadline:
        buf += ser.read_until(b"\n")
        if buf.endswith(b"\n"):
            buf = _KERNEL_LINE_BYTES.sub(b"", buf)
            if not buf.endswith(b"\n"):
                continue
            line = buf.decode("ascii", errors="replace").strip()
            buf = b""
            if line.startswith(("[READY", "[LEN:", "[GET-LEN:", "[OK]", "[ERR]")):
                return line
            if fail is not None and fail.search(line):
                raise UploadError(line)
    raise UploadError(f"no answer from the device (received {buf!r})")


def _upload_expect(ser, want, deadline, fail=None):
    line = _upload_line(ser, deadline, fail)
    if line.startswith("[ERR]") or not line.startswith(want):
        raise UploadError(line)
    return line


def _write_paced(ser, data, pace):
    """data to the port: at once, or (chunk, gap) chunk bytes at a time, gap seconds apart."""
    if not pace:
        ser.write(data)
        ser.flush()
        return
    chunk, gap = pace
    for at in range(0, len(data), chunk):
        if at:
            time.sleep(gap)
        ser.write(data[at : at + chunk])
        ser.flush()


def send_upload_v2(ser, data, progress_cb=None, timeout=10.0, crc_override=None, pace=None, fail=None):
    """Send data with transfer v2 (fw_common::upload::upload_v2), once the device's command
    for it has been given: the length, 512-byte blocks each after the device's
    [READY-BLK:i], then the CRC-32. Returns the device's [OK] line; raises UploadError
    with its [ERR] line. timeout applies to each line. pace: (chunk, gap) for each block's
    bytes (_write_paced: Linux's console takes ~3 KB/s), none for the stages, which read as
    fast as the line; fail: _upload_line's."""

    def deadline():
        return time.monotonic() + timeout

    _upload_expect(ser, "[READY-V2]", deadline(), fail)
    ser.write(struct.pack("<I", len(data)))
    ser.flush()
    _upload_expect(ser, f"[LEN:{len(data)}]", deadline(), fail)
    blocks = range(0, len(data), UPLOAD_V2_BLOCK)
    for i, at in enumerate(blocks):
        _upload_expect(ser, f"[READY-BLK:{i}]", deadline(), fail)
        _write_paced(ser, data[at : at + UPLOAD_V2_BLOCK], pace)
        if progress_cb:
            progress_cb(i, len(blocks))
    _upload_expect(ser, "[READY-CRC]", deadline(), fail)
    crc = crc_override if crc_override is not None else binascii.crc32(data) & 0xFFFFFFFF
    ser.write(struct.pack("<I", crc))
    ser.flush()
    return _upload_expect(ser, "[OK]", deadline(), fail)


# ----- The two-stage boot: the first stage's prompt, RAM boot, second-stage install -----


def read_until(ser, tokens, timeout, text=""):
    """Read until one of tokens arrives: (token or None on a timeout, text read). text is
    output already read (e.g. `after_run`'s), searched first and returned in front."""
    for t in tokens:
        if t in text:
            return t, text
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        c = ser.read(256)
        if c:
            text += c.decode("utf-8", errors="replace")
            for t in tokens:
                if t in text:
                    return t, text
    return None, text


def enter_s1(ser, timeout=10.0, drain=True):
    """Get to the first stage's prompt: soft-reset a second stage found at its prompt,
    and send keys until the first stage answers (a key right after its banner keeps it
    there instead of booting). Returns the text read (without what arrived before, unless
    drain=False); raises TimeoutError."""
    if drain:
        drain_serial(ser, timeout=0.05)
    text = ""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ser.write(b"\r")
        ser.flush()
        got, t = read_until(ser, (S1_PROMPT, S2_PROMPT), 0.02)
        text += t
        if got == S1_PROMPT:
            return text
        if got == S2_PROMPT:
            ser.write(b"reset\r")
            ser.flush()
    raise TimeoutError(f"no first-stage prompt; got {text[-400:]!r}")


def enter_s2(ser, timeout=20.0):
    """Get to the second stage's prompt: Enter until a prompt answers, and from the first
    stage's, boot the card's second stage (`b`). Returns the text read; raises
    TimeoutError."""
    drain_serial(ser, timeout=0.05)
    text = ""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ser.write(b"\r")
        ser.flush()
        got, t = read_until(ser, (S1_PROMPT, S2_PROMPT), 0.05)
        text += t
        if got == S2_PROMPT:
            return text
        if got == S1_PROMPT:
            ser.write(b"b")
            ser.flush()
            got, t = read_until(ser, (S2_PROMPT,), max(0.0, end - time.monotonic()))
            text += t
            if got:
                return text
    raise TimeoutError(f"no second-stage prompt; got {text[-400:]!r}")


class S2Error(Exception):
    """A second-stage command that failed: its [ERR] line."""


def _s2_reply(text, line):
    """What a command printed: text without the echo of its line and the prompt."""
    echo = line + "\n"
    at = text.find(echo)
    text = text[at + len(echo) :] if at >= 0 else text
    return text[: text.rfind(S2_PROMPT)] if S2_PROMPT in text else text


def _s2_check(out):
    err = next((ln for ln in out.splitlines() if ln.startswith("[ERR]")), None)
    if err:
        raise S2Error(err)
    return out


def s2_cmd(ser, line, timeout=10.0, check=True):
    """At the second stage's prompt: run the command line and return what it printed
    (without its echo and the next prompt). With check, a reply with an [ERR] line raises
    S2Error; no prompt within timeout raises TimeoutError."""
    drain_serial(ser, timeout=0.05)
    ser.write(line.encode() + b"\r")
    ser.flush()
    got, text = read_until(ser, (line + "\n",), timeout)
    if got:
        # The reply and the prompt can come in the same read as the echo
        at = text.find(got) + len(got)
        got, rest = read_until(ser, (S2_PROMPT,), timeout, text[at:])
        text = text[:at] + rest
    if not got:
        raise TimeoutError(f"no prompt after {line!r}; got {text[-400:]!r}")
    out = _s2_reply(text, line)
    return _s2_check(out) if check else out


def put(ser, path, data, timeout=10.0):
    """At the second stage's prompt: write data to the card as path (8.3 names; an existing
    file is replaced) with `put` over transfer v2. Returns the [PUT] line; raises
    UploadError for the transfer, S2Error for the card."""
    drain_serial(ser, timeout=0.05)
    line = f"put {path}"
    ser.write(line.encode() + b"\r")
    ser.flush()
    try:
        send_upload_v2(ser, data, timeout=timeout)
    except UploadError:
        read_until(ser, (S2_PROMPT,), timeout)
        raise
    got, text = read_until(ser, (S2_PROMPT,), timeout + 0.002 * len(data))
    if not got:
        raise TimeoutError(f"no prompt after put; got {text[-400:]!r}")
    _s2_check(text)
    return next((ln for ln in text.splitlines() if ln.startswith("[PUT]")), text.strip())


def ls_entries(out):
    """{name: size, or None for a directory} of the second stage's `ls` lines."""
    entries = {}
    for line in out.splitlines():
        name, col = line[:13].strip(), line[13:23].strip()
        if name:
            entries[name] = None if col == "<DIR>" else int(col)
    return entries


def mkdir_p(ser, path):
    """At the second stage's prompt: mkdir path on the card, and each parent of it, unless
    it exists."""
    parts = [p for p in path.split("/") if p]
    for i in range(1, len(parts) + 1):
        try:
            s2_cmd(ser, "mkdir " + "/".join(parts[:i]), timeout=30.0)
        except S2Error as e:
            if "exists" not in str(e):
                raise


class S2Card:
    """put_files' view of the card through the second stage's prompt: card paths with /,
    8.3 names (the card's are upper case)."""

    def __init__(self, ser, put_timeout=30.0):
        self.ser = ser
        self.put_timeout = put_timeout
        self.no_crc = False

    @staticmethod
    def key(name):
        return name.upper()

    def listdir(self, path):
        """{NAME: size, or None for a directory} of the directory path ("" the root), None
        when there is none."""
        try:
            out = s2_cmd(self.ser, f"ls {path}" if path else "ls", timeout=30.0)
        except S2Error as e:
            if "not found" in str(e):
                return None
            raise
        # A file lists itself (as a directory holding one file of its name would): put then
        # refuses its path
        return ls_entries(out)

    def mkdir_p(self, path):
        mkdir_p(self.ser, path)

    def crc(self, path, size):
        """(CRC-32, size) of the card's file of size bytes (the second stage's crc, v14 on), None
        when the second stage has no crc."""
        if self.no_crc:
            return None
        try:
            # ~130 cycles a byte (the emulator; the second stage reads the card as for `linux`,
            # whose time the board matched): a 3.6 MB Image ~26 s at 18 MHz
            out = s2_cmd(self.ser, f"crc {path}", timeout=30.0 + size * 400 / 18e6)
        except S2Error as e:
            if "unknown command" not in str(e):
                raise
            print("[INFO] this second stage has no crc (before v14): files of the same size are sent again")
            self.no_crc = True
            return None
        m = re.search(r"\[CRC\] ([0-9A-F]{8}) (\d+)", out)
        if not m:
            raise S2Error(f"[ERR] crc {path}: {out.strip()!r}")
        return int(m.group(1), 16), int(m.group(2))

    def put(self, path, data):
        line = put(self.ser, path, data, timeout=self.put_timeout)
        return f"[PUT] {path}: {line.removeprefix('[PUT] ')}"


def put_files(card, files, force=False, on_put=None):
    """files ({path: data}, in the order given) onto card (S2Card, or LinuxCard on Linux's
    shell): each directory they go in made first, a file whose size and CRC-32 the card's
    already has skipped unless force, the others put. Prints a [PUT] or [SAME] line for each;
    on_put(path, data, secs) after each put. Returns ([paths put], [paths skipped])."""
    listed = {}
    sent, same = [], []
    for path, data in files.items():
        parent, _, name = path.rpartition("/")
        if parent not in listed:
            entries = card.listdir(parent)
            if entries is None:
                card.mkdir_p(parent)
                entries = {}
            listed[parent] = entries
        entries = listed[parent]
        key = card.key(name)
        if key in entries and entries[key] is None:
            raise S2Error(f"[ERR] {path}: a directory on the card")
        if not force and entries.get(key) == len(data):
            got = card.crc(path, len(data))
            if got == (binascii.crc32(data) & 0xFFFFFFFF, len(data)):
                print(f"[SAME] {path} ({len(data)} bytes)")
                same.append(path)
                continue
        t = time.monotonic()
        print(card.put(path, data))
        sent.append(path)
        if on_put:
            on_put(path, data, time.monotonic() - t)
    return sent, same


def _start(ser, line, tag, timeout):
    """At the second stage's prompt: a command that starts something (`run`, `linux`).
    Returns the text read up to and including the line starting with tag, and whatever
    followed in the same read; raises S2Error when the prompt comes back instead."""
    drain_serial(ser, timeout=0.05)
    ser.write(f"{line}\r".encode())
    ser.flush()
    text = ""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        _, t = read_until(ser, ("\n",), max(0.0, end - time.monotonic()))
        text += t
        at = text.find(tag)
        if at >= 0 and "\n" in text[at:]:
            return text
        if S2_PROMPT in text[text.find("\n") + 1 :]:
            _s2_check(text)
            raise S2Error(text.strip())
    raise TimeoutError(f"no {tag.strip()} line after {line}; got {text[-400:]!r}")


def run_app(ser, path, timeout=30.0):
    """At the second stage's prompt: start the v4 file path on the card with `run`.
    Returns the text read: up to and including the [RUN] line, and whatever of the
    application's output arrived in the same read (an application in the PSRAM prints at
    once; `after_run` gives that part, the rest follows on ser). Raises S2Error when the
    second stage refuses it."""
    return _start(ser, f"run {path}", "[RUN] ", timeout)


def after_run(text, tag="[RUN] "):
    """The application's output in `run_app`'s text (`linux`'s with tag "[LINUX] "): what
    follows the [RUN] line."""
    at = text.find(tag)
    return text[text.index("\n", at) + 1 :] if at >= 0 and "\n" in text[at:] else ""


def linux(ser, image=None, dtb=None, timeout=120.0):
    """At the second stage's prompt: boot a Linux kernel from the card with `linux` (the
    kernel's Image and its device tree, by default \\VUX9K\\LINUX\\Image and vux9k.dtb;
    both or neither). Returns the text read up to and including the [LINUX] line and
    whatever of the kernel's output came with it (`after_run(text, "[LINUX] ")`; the rest
    follows on ser). Raises S2Error when the second stage refuses the files. The second
    stage is gone once the kernel starts: a reset (the board's, `reset`) brings it back."""
    if (image is None) != (dtb is None):
        raise ValueError("linux takes both files or neither")
    line = "linux" if image is None else f"linux {image} {dtb}"
    return _start(ser, line, "[LINUX] ", timeout)


def ram_boot(ser, data, timeout=10.0):
    """At the first stage's prompt: send the v4 file data with `u` and wait for the
    second stage's prompt. Returns the text from the [OK] line on; raises UploadError with
    the first stage's reason when it refuses."""
    drain_serial(ser, timeout=0.05)
    ser.write(b"u")
    ser.flush()
    try:
        ok = send_upload_v2(ser, data, timeout=timeout)
    except UploadError as e:
        _, rest = read_until(ser, (S1_PROMPT,), timeout)
        raise UploadError(f"{e} {rest.strip()}") from None
    got, text = read_until(ser, (S2_PROMPT, S1_PROMPT), timeout)
    if got != S2_PROMPT:
        raise UploadError(f"{ok}: no second stage started; got {text!r}")
    return ok + "\n" + text


def install_stage2(ser, data, unchecked=False, timeout=30.0):
    """At the second stage's prompt: install the v4 file data as \\VUX9K\\STAGE2.BIN
    (`install`; the previous one becomes STAGE2.OLD, \\VUX9K\\ is made if missing), or write
    it there unchecked (`install -u`, tests). Returns the result line; raises UploadError
    unless it ends in OK."""
    drain_serial(ser, timeout=0.05)
    ser.write(b"install -u\r" if unchecked else b"install\r")
    ser.flush()
    send_upload_v2(ser, data, timeout=timeout)
    got, text = read_until(ser, (S2_PROMPT,), timeout)
    line = next((ln for ln in text.splitlines() if ln.startswith(("[INSTALL]", "[UNCHECKED]"))), "")
    if not line.endswith("OK"):
        raise UploadError(line or text)
    return line


# ----- Linux's shell on the console (docs/agents/linux.md) -----

# A kernel line spliced into the console's output (printk's timestamp; the test scripts'
# linux_checks.KERNEL_LINE, held to it by sim/emu/test_linux_checks.py)
LINUX_KERNEL_LINE = re.compile(r"\[ *\d+\.\d{6}\] [^\r\n]*\r?\n")
# The shell's prompt at the end of the output: user@vux9k:dir$ (root: #), the profile's PS1
# (linux_checks.PROMPT, PROMPT_AT_ROOT and ROOT_PROMPT match it)
LINUX_PROMPT = re.compile(r"[a-z_][a-z0-9_-]*@vux9k:[^\r\n]*[$#] $")
# A command line goes in chunks of this many bytes, each once the shell has echoed the line up
# to it: Linux's UART has a 32-byte RX FIFO, and the host's
# clock doesn't say when its bytes reach the UART (a busy host, the emulator's CLI)
LINUX_SEND_CHUNK = 8
LINUX_ECHO_TIMEOUT = 10.0
# Ctrl+U: busybox's line editing drops what the line holds before the cursor
LINUX_KILL_LINE = b"\x15"


class LinuxShellError(Exception):
    """No shell prompt on the console (a program running, the second stage, nothing), or a
    command's echo that didn't come."""


def linux_without_kernel_lines(text):
    return LINUX_KERNEL_LINE.sub("", text)


def linux_read_until(ser, token, timeout, text=""):
    """The console's text up to and including token (a str, or a compiled pattern that must
    match at the end), looked for without the kernel's lines; the text as it came. Raises
    TimeoutError with what came."""
    end = time.monotonic() + timeout

    def found():
        clean = linux_without_kernel_lines(text)
        return token.search(clean) if isinstance(token, re.Pattern) else token in clean

    while not found():
        if time.monotonic() >= end:
            what = getattr(token, "pattern", token)
            raise TimeoutError(f"{what!r} not received within {timeout} s; got {text[-600:]!r}")
        c = ser.read(256)
        if c:
            text += c.decode("utf-8", errors="replace")
    return text


def linux_send_line(ser, line, chunk=LINUX_SEND_CHUNK, echo_timeout=LINUX_ECHO_TIMEOUT):
    """A command line at the shell's prompt in chunk-byte chunks, each sent once the console
    has echoed the line up to it (the LF's echo isn't waited for). Returns what the console
    sent meanwhile; raises TimeoutError without the echo."""
    data = line + "\n"
    text = ""
    for i in range(0, len(data), chunk):
        ser.write(data[i : i + chunk].encode())
        ser.flush()
        if i + chunk < len(data):
            echo = data[: i + chunk]
            try:
                text = linux_read_until(ser, echo, echo_timeout, text)
            except TimeoutError as e:
                raise TimeoutError(f"no echo of {echo!r} within {echo_timeout} s; got {text[-600:]!r}") from e
    return text


def linux_prompt(ser, timeout=3.0):
    """Make sure the console is at the shell's prompt: what the line holds dropped (Ctrl+U),
    then an empty line, which the shell answers with a new prompt. Returns the text read;
    raises LinuxShellError when no prompt came (a program holds the console: vi, python, the
    second stage), so that nothing more than those two bytes is typed into it (in vi's insert
    mode they are a new line in the file)."""
    drain_serial(ser, timeout=0.05)
    ser.write(LINUX_KILL_LINE + b"\n")
    ser.flush()
    try:
        return linux_read_until(ser, LINUX_PROMPT, timeout)
    except TimeoutError as e:
        raise LinuxShellError(f"no Linux shell prompt on the console ({e})") from None


# A time zone's name settime takes (vuxclock.h's ZONE_NAME_MIN/MAX: POSIX TZ's unquoted name, up
# to uClibc's TZNAME_MAX)
LINUX_ZONE_NAME = re.compile(r"[A-Za-z]{3,6}")


def host_utc_offset_min(t=None):
    """The host's time zone's offset east of UTC at t (now by default), in minutes."""
    return (time.localtime(t).tm_gmtoff or 0) // 60


def host_zone_name(t=None):
    """The host's time zone's abbreviation at t (now by default), JST, when settime takes it
    (LINUX_ZONE_NAME); None for one it doesn't (Windows' "Tokyo Standard Time", tzdata's
    "+03" for a zone without an abbreviation): the board then names the zone by its offset."""
    name = time.localtime(t).tm_zone
    return name if name and LINUX_ZONE_NAME.fullmatch(name) else None


def linux_time(ser, offset_min=None, zone=None, timeout=10.0):
    """At Linux's shell prompt: the board's clock set to the host's, with `settime EPOCH
    OFFSET [ZONE]` (vuxctl: the clock, and the card's VUX9K/LINUX/CLOCK, from which init sets
    it at each boot; the offset, minutes east of UTC, is vfat's time_offset and with the zone's
    name the shell's TZ from the next boot, TZ=JST-9). Without offset_min, the host's offset
    and abbreviation (host_zone_name; a zone given goes with it); with one, only the zone given
    (none: the board names the zone by its offset). Returns settime's output (empty, or its
    note that the time zone changes at the next boot); raises LinuxShellError without a
    prompt, or when settime fails, ValueError for a zone settime doesn't take."""
    if zone is not None and not LINUX_ZONE_NAME.fullmatch(zone):
        raise ValueError(f"time zone name {zone!r}: 3 to 6 letters")
    linux_prompt(ser)
    # The second the line reaches the shell: it takes a few polls of the console's 10 ms
    epoch = int(time.time() + 0.5)
    if offset_min is None:
        offset_min = host_utc_offset_min(epoch)
        if zone is None:
            zone = host_zone_name(epoch)
    line = f"settime {epoch} {offset_min}" + (f" {zone}" if zone else "")
    try:
        text = linux_send_line(ser, line)
        text = linux_read_until(ser, LINUX_PROMPT, timeout, text)
    except TimeoutError as e:
        raise LinuxShellError(str(e)) from None
    out = linux_without_kernel_lines(text)
    at = out.find(line)
    out = out[at + len(line) :] if at >= 0 else out
    out = LINUX_PROMPT.sub("", out).strip()
    if "usage:" in out or "vuxctl:" in out or "not found" in out:
        raise LinuxShellError(f"settime failed: {out}")
    return out


# ----- vuxlink: files to and from Linux over its console (docs/agents/linux.md, "vuxlink") -----

# A block's bytes go this many at a time, this far apart: Linux's liteuart takes the 32-byte RX
# FIFO on its interrupt, and a chunk is half of it: an interrupt held off (the kernel's
# sections with interrupts off) past the next chunk still loses nothing (docs/agents/linux.md,
# "vuxlink"; as the monitor's
# paste, PASTE_CHUNK; faster than its 20 ms, as nothing else is typed meanwhile). ~1.3 KB/s
LINUX_PUT_CHUNK = 16
LINUX_PUT_GAP_MS = 12
# fw_common::download's: the host's answers, and how often a block is asked for again
LINUX_GET_GO = b"A"
LINUX_GET_AGAIN = b"R"
LINUX_GET_RETRIES = 8
# A block that came broken (a kernel line in it) is asked for again once the console has been
# quiet this long: what came after it is then gone
LINUX_GET_QUIET_S = 0.5
# The longest the host waits to answer: vuxlink waits 5 s (fw_common::upload::BYTE_TIMEOUT_MS)
LINUX_GET_ANSWER_S = 3.0
VUXLINK = "vuxlink"
# What the shell or vuxlink says when it doesn't start: its line ends the exchange
_VUXLINK_FAILED = re.compile(r"^(vuxlink: |.*: not found$|usage: vuxlink)")


class LinkError(Exception):
    """A linux-put or linux-get that failed: vuxlink's [ERR] line or the shell's, or what the
    host saw."""


def _vuxlink_start(ser, cmd, path):
    """vuxlink typed at the shell's prompt (raises LinuxShellError without one)."""
    linux_prompt(ser)
    try:
        linux_send_line(ser, f"{VUXLINK} {cmd} {shlex.quote(path)}")
    except TimeoutError as e:
        raise LinuxShellError(str(e)) from None


def _vuxlink_prompt(ser, timeout, text=""):
    """Back at the prompt after vuxlink (its console the shell's again)."""
    try:
        linux_read_until(ser, LINUX_PROMPT, timeout, text)
    except TimeoutError as e:
        raise LinkError(f"no prompt after vuxlink: {e}") from None


def linux_run(ser, line, timeout, what):
    """At Linux's shell prompt: the command line run, what it printed (without its echo, the
    kernel's lines and the next prompt, stripped). Raises LinuxShellError without a prompt,
    LinkError (what: ...) without one after it."""
    linux_prompt(ser)
    try:
        text = linux_send_line(ser, line)
        text = linux_read_until(ser, LINUX_PROMPT, timeout, text)
    except TimeoutError as e:
        raise LinkError(f"{what}: {e}") from None
    out = linux_without_kernel_lines(text)
    at = out.find(line)
    return LINUX_PROMPT.sub("", out[at + len(line) :] if at >= 0 else out).strip()


class LinuxCard:
    """put_files' view of Linux's files through its shell (linux-put-tree): paths as the
    shell takes them (relative to its directory, or absolute), any names vfat takes. The
    sizes come from one `vuxlink list` of root, the tree put_files writes into."""

    def __init__(self, ser, root, timeout=10.0):
        self.ser, self.timeout = ser, timeout
        self.root = tree_dest(root, short_names=False)
        if self.root in ("", "/"):
            # Not the shell's directory itself, nor everything (a relative path below it is fine)
            raise LinkError("linux-put-tree: DEST must be a directory below / (e.g. the home's project)")
        self.tree = None

    @staticmethod
    def key(name):
        return name

    def _vuxlink(self, cmd, path, timeout):
        out = linux_run(self.ser, f"{VUXLINK} {cmd} {shlex.quote(path)}", timeout, f"vuxlink {cmd} {path}")
        # vuxlink's lines come through the tty's ONLCR (CR LF); a name may end in spaces
        # (split at LF only: vuxlink refuses names with CR or LF, not other line breaks)
        lines = [ln.rstrip("\r") for ln in out.split("\n") if ln.strip()]
        bad = next((ln for ln in lines if ln.startswith("[ERR]") or _VUXLINK_FAILED.match(ln)), None)
        if bad:
            raise LinkError(f"vuxlink {cmd} {path}: {bad.strip()}")
        return lines

    def _list(self):
        """{directory: {name: size, or None for a directory}} below root, from vuxlink list."""
        tree: dict[str, dict[str, int | None]] = {}
        lines = self._vuxlink("list", self.root, 120.0)
        if lines == ["[NONE]"]:
            return tree
        if not lines or not re.fullmatch(r"\[OK\] \d+", lines[-1].strip()):
            raise LinkError(f"vuxlink list {self.root}: {lines[-1:]!r}")
        tree[self.root] = {}
        for ln in lines[:-1]:
            m = re.fullmatch(r"\[D\] (.+)|\[F\] (\d+) (.+)", ln)
            if not m:
                raise LinkError(f"vuxlink list: {ln!r}")
            rel = m.group(1) or m.group(3)
            path = f"{self.root}/{rel}"
            parent, _, name = path.rpartition("/")
            tree.setdefault(parent, {})[name] = None if m.group(1) else int(m.group(2))
            if m.group(1):
                tree.setdefault(path, {})
        return tree

    def listdir(self, path):
        if self.tree is None:
            self.tree = self._list()
        return self.tree.get(path)

    def mkdir_p(self, path):
        out = linux_run(self.ser, f"mkdir -p {shlex.quote(path)}", self.timeout, f"mkdir -p {path}")
        if out:
            raise LinkError(f"mkdir -p {path}: {out}")

    def crc(self, path, size):
        # Linux reads the card at ~36 KB/s ("Speed" in docs/agents/linux.md), the board slower
        lines = self._vuxlink("sum", path, 30.0 + size / 8000)
        m = re.fullmatch(r"\[SUM\] ([0-9A-F]{8}) (\d+)", lines[-1].strip()) if lines else None
        return (int(m.group(1), 16), int(m.group(2))) if m else None

    def put(self, path, data):
        return f"[PUT] {path}: " + linux_put(self.ser, data, path, timeout=self.timeout)


def linux_put(ser, data, remote, progress_cb=None, timeout=10.0, chunk=LINUX_PUT_CHUNK, gap_ms=LINUX_PUT_GAP_MS):
    """At Linux's shell prompt: data into the board's file `remote` (relative to the shell's
    directory), with `vuxlink recv` and transfer v2, each block's bytes paced (chunk bytes,
    gap_ms apart). Returns vuxlink's [OK] line; raises LinuxShellError without a prompt,
    LinkError when the transfer failed: the file is then as it was (vuxlink refuses a path
    that is a directory before the transfer), or, should the rename fail after the old file's
    removal, the new one is PATH.part. An empty file is the
    shell's (transfer v2 takes 1 byte or more): `true >PATH`, which says nothing unless it
    fails."""
    if not data:
        out = linux_run(ser, f"true >{shlex.quote(remote)}", timeout, f"linux-put {remote}")
        if out:
            raise LinkError(f"linux-put {remote}: {out}")
        return f"[OK] 0 bytes CRC {0:08X}"
    _vuxlink_start(ser, "recv", remote)
    try:
        ok = send_upload_v2(ser, data, progress_cb, timeout, pace=(chunk, gap_ms / 1000), fail=_VUXLINK_FAILED)
    except UploadError as e:
        try:
            _vuxlink_prompt(ser, timeout)
        except LinkError:
            pass
        raise LinkError(f"linux-put {remote}: {e}") from None
    _vuxlink_prompt(ser, timeout)
    return ok


class _Bytes:
    """The console's bytes as they come, kept until taken."""

    def __init__(self, ser):
        self.ser = ser
        self.buf = b""

    def more(self):
        """What has come since; b"" when nothing did within the port's timeout."""
        got = self.ser.read(max(1, getattr(self.ser, "in_waiting", 0) or 1))
        self.buf += got
        return got

    def error(self):
        """vuxlink's [ERR] line, once vuxlink has ended after it (the shell's prompt last);
        None otherwise. A file's bytes can hold that text: alone, it means nothing."""
        text = linux_without_kernel_lines(self.buf.decode("utf-8", errors="replace"))
        if not LINUX_PROMPT.search(text):
            return None
        errs = re.findall(r"\[ERR\] [^\r\n]*", text)
        return errs[-1].strip() if errs else None


def _get_block(rx, index, n, timeout, quiet):
    """Block index (n bytes) of `vuxlink send`: its bytes, or None when it came broken: a CRC
    that doesn't match, or a header a kernel line broke (a block's worth of bytes came without
    it), once the console has been quiet for `quiet`. Without its header and those bytes it is
    waited for (vuxlink may be reading the card). Raises LinkError on vuxlink's [ERR] line, or
    when nothing comes within timeout."""
    head = b"[BLK:%d]\n" % index
    end = time.monotonic() + timeout
    last = time.monotonic()
    while True:
        at = rx.buf.find(head)
        if at >= 0 and len(rx.buf) >= at + len(head) + n + 4:
            start = at + len(head)
            data = rx.buf[start : start + n]
            (crc,) = struct.unpack("<I", rx.buf[start + n : start + n + 4])
            rx.buf = rx.buf[start + n + 4 :]
            return data if binascii.crc32(data) & 0xFFFFFFFF == crc else None
        now = time.monotonic()
        if rx.more():
            last = now
            continue
        if now - last >= quiet:
            err = rx.error()
            if err:
                raise LinkError(err)
            if at >= 0 or len(rx.buf) >= n + 4:
                return None
        if now >= end:
            raise LinkError(f"block {index}: nothing within {timeout} s (received {rx.buf[-200:]!r})")


def _quiet(rx, quiet):
    """Wait until the console has sent nothing for `quiet` seconds (at most LINUX_GET_ANSWER_S:
    vuxlink waits 5 s for the answer), dropping what came. Raises LinkError when vuxlink ended
    meanwhile with its [ERR] line."""
    end = time.monotonic() + LINUX_GET_ANSWER_S
    last = time.monotonic()
    while time.monotonic() - last < quiet and time.monotonic() < end:
        if rx.more():
            last = time.monotonic()
    err = rx.error()
    if err:
        raise LinkError(err)
    rx.buf = b""


def linux_get(ser, remote, progress_cb=None, timeout=10.0, quiet=LINUX_GET_QUIET_S):
    """At Linux's shell prompt: the board's file `remote` with `vuxlink send`
    (fw_common::download: each 512-byte block with its CRC-32, asked for again when it came
    broken). Returns its bytes; raises LinuxShellError without a prompt, LinkError when the
    transfer failed."""
    _vuxlink_start(ser, "send", remote)
    try:
        line = _upload_expect(ser, "[GET-LEN:", time.monotonic() + timeout, _VUXLINK_FAILED)
    except UploadError as e:
        _vuxlink_prompt(ser, timeout)
        raise LinkError(f"linux-get {remote}: {e}") from None
    m = re.fullmatch(r"\[GET-LEN:(\d+)\]", line)
    if not m:
        raise LinkError(f"linux-get {remote}: {line!r}")
    length = int(m.group(1))
    ser.write(LINUX_GET_GO)
    ser.flush()
    rx = _Bytes(ser)
    data = bytearray()
    blocks = (length + UPLOAD_V2_BLOCK - 1) // UPLOAD_V2_BLOCK
    for i in range(blocks):
        n = min(UPLOAD_V2_BLOCK, length - len(data))
        for _ in range(LINUX_GET_RETRIES + 1):
            block = _get_block(rx, i, n, timeout, quiet)
            if block is not None:
                break
            _quiet(rx, quiet)
            ser.write(LINUX_GET_AGAIN)
            ser.flush()
        else:
            # vuxlink has given up too ([ERR] Too many retries)
            _vuxlink_prompt(ser, timeout)
            raise LinkError(f"linux-get {remote}: block {i} broken {LINUX_GET_RETRIES + 1} times")
        data += block
        ser.write(LINUX_GET_GO)
        ser.flush()
        if progress_cb:
            progress_cb(i, blocks)
    # vuxlink's [OK] line: the length and the CRC-32 of the whole
    want = b"[OK] %d bytes CRC %08X" % (length, binascii.crc32(bytes(data)) & 0xFFFFFFFF)
    end = time.monotonic() + timeout
    while want not in _KERNEL_LINE_BYTES.sub(b"", rx.buf):
        err = rx.error()
        if err or time.monotonic() >= end:
            raise LinkError(f"linux-get {remote}: {err or f'no {want!r}: {rx.buf[-200:]!r}'}")
        rx.more()
    _vuxlink_prompt(ser, timeout, rx.buf.decode("utf-8", errors="replace"))
    return bytes(data)


# =====================================================================
# CLI Command Wrappers
# =====================================================================


def cmd_reset(args):
    """Trigger FPGA hardware reset via openFPGALoader --reset"""
    import shutil
    import subprocess

    loader_bin = shutil.which("openFPGALoader")
    if not loader_bin:
        home_cad = os.path.expanduser("~/.local/oss-cad-suite/bin/openFPGALoader")
        if os.path.exists(home_cad):
            loader_bin = home_cad
        else:
            print("Error: openFPGALoader not found in PATH or ~/.local/oss-cad-suite/bin")
            sys.exit(1)

    print(f"Triggering Tang Nano 9K hardware reset via {loader_bin} -b tangnano9k --reset...")
    try:
        subprocess.run([loader_bin, "-b", "tangnano9k", "--reset"], check=True)
        print("Hardware reset completed successfully.")
    except subprocess.CalledProcessError as e:
        print(f"Failed to reset FPGA: {e}")
        sys.exit(1)


FAT_PART_LBA = 2048  # where SD cards start their first partition
FAT_RESERVED = 32
FAT_DATE_1980 = (1 << 5) | 1  # 1980-01-01 as a FAT date; images carry no time
FAT_EOC = 0x0FFFFFFF


def fat_short_name(name):
    """name as an 11-byte 8.3 directory name (upper case, space-padded); ValueError if it
    isn't one (fw_common::fat::to_short_name accepts the same)."""
    if not name.isascii():
        # str.upper() would turn some non-ASCII letters into ASCII ones ("ß" -> "SS")
        raise ValueError(f"{name!r} is not an 8.3 name")
    base, dot, ext = name.upper().rpartition(".")
    if not dot:
        base, ext = ext, ""
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")
    if not (1 <= len(base) <= 8 and len(ext) <= 3 and (ext or not dot)) or not set(base + ext) <= allowed:
        raise ValueError(f"{name!r} is not an 8.3 name")
    return base.ljust(8).encode() + ext.ljust(3).encode()


def _fat_entry(name11, attr, cluster, size):
    return struct.pack(
        "<11sBBBHHHHHHHI",
        name11,
        attr,
        0,  # NTRes
        0,  # creation time, tenths
        0,  # creation time
        FAT_DATE_1980,  # creation date
        FAT_DATE_1980,  # access date
        cluster >> 16,
        0,  # write time
        FAT_DATE_1980,  # write date
        cluster & 0xFFFF,
        size,
    )


def build_fat32_image(files, part_sectors=8192, cluster_sectors=1, label="VUX9K"):
    """A card image: an MBR with one FAT32 partition (type 0x0C) at LBA 2048 holding
    `files` ({"DIR/NAME.EXT": bytes}; 8.3 names, directories made as needed). FAT32 by its
    BPB (FATSz16 = 0, TotSec32) even when it has fewer clusters than FAT32 normally
    needs, as fw_common::fat accepts: small images for the emulator and the tests. Two
    FATs, FSInfo with the real free count, backup boot sector; reproducible byte for
    byte (fixed volume ID, 1980-01-01 dates)."""
    if cluster_sectors not in (1, 2, 4, 8, 16, 32, 64, 128):
        raise ValueError("cluster_sectors must be a power of two up to 128")
    # FAT size: enough entries for the clusters left after the FATs themselves
    fat_sectors = 1
    while True:
        clusters = (part_sectors - FAT_RESERVED - 2 * fat_sectors) // cluster_sectors
        if (clusters + 2) * 4 <= fat_sectors * SECTOR:
            break
        fat_sectors += 1
    cluster_bytes = cluster_sectors * SECTOR
    fat = [0x0FFFFFF8, FAT_EOC]
    data = {}  # cluster -> bytes

    def alloc(content):
        """Clusters for content (at least one); returns the first."""
        n = max(1, -(-len(content) // cluster_bytes))
        first = len(fat)
        if first + n > clusters + 2:
            raise ValueError("files don't fit the image")
        for i in range(n):
            fat.append(first + i + 1 if i < n - 1 else FAT_EOC)
            data[first + i] = content[i * cluster_bytes : (i + 1) * cluster_bytes]
        return first

    # The tree: {name11: bytes | dict}
    tree: dict[bytes, object] = {}
    for path, content in files.items():
        parts = [fat_short_name(p) for p in path.replace("\\", "/").split("/") if p]
        node = tree
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise ValueError(f"{path}: a file is in the way")
            node = child
        if parts[-1] in node:
            raise ValueError(f"{path} given twice")
        node[parts[-1]] = bytes(content)

    def write_dir(node, own, parent, root=False):
        """Directory `node` into cluster(s) from `own` (pre-allocated first cluster)."""
        entries = []
        if root:
            entries.append(_fat_entry(label.upper().ljust(11)[:11].encode(), 0x08, 0, 0))
        else:
            entries.append(_fat_entry(b".          ", 0x10, own, 0))
            entries.append(_fat_entry(b"..         ", 0x10, parent, 0))
        for name, child in node.items():
            if isinstance(child, dict):
                first = alloc(b"")
                entries.append(_fat_entry(name, 0x10, first, 0))
                write_dir(child, first, 0 if root else own)
            else:
                first = alloc(child) if child else 0
                entries.append(_fat_entry(name, 0x20, first, len(child)))
        raw = b"".join(entries)
        # The directory's own clusters: the first is `own`, more are chained on
        n = max(1, -(-len(raw) // cluster_bytes))
        chain = [own] + [alloc(b"") for _ in range(n - 1)]
        for a, b in zip(chain, chain[1:], strict=False):
            fat[a] = b
        for i, c in enumerate(chain):
            data[c] = raw[i * cluster_bytes : (i + 1) * cluster_bytes]

    root_cluster = alloc(b"")
    write_dir(tree, root_cluster, 0, root=True)
    used = len(fat) - 2

    boot = bytearray(SECTOR)
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"VUX9K   "
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR, cluster_sectors, FAT_RESERVED, 2, 0, 0, 0xF8, 0, 63, 255,
                     FAT_PART_LBA, part_sectors)  # fmt: skip
    struct.pack_into("<IHHIHH", boot, 36, fat_sectors, 0, 0, root_cluster, 1, 6)
    struct.pack_into(
        "<BBBI11s8s", boot, 64, 0x80, 0, 0x29, VUX_MAGIC, label.upper().ljust(11)[:11].encode(), b"FAT32   "
    )
    boot[510:512] = b"\x55\xaa"
    fsinfo = bytearray(SECTOR)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<IIII", fsinfo, 484, 0x61417272, clusters - used, len(fat), 0)
    struct.pack_into("<I", fsinfo, 508, 0xAA550000)

    part = bytearray(part_sectors * SECTOR)
    for lba, sector in ((0, boot), (1, fsinfo), (6, boot), (7, fsinfo)):
        part[lba * SECTOR : (lba + 1) * SECTOR] = sector
    fat_raw = struct.pack(f"<{len(fat)}I", *fat)
    for copy in range(2):
        at = (FAT_RESERVED + copy * fat_sectors) * SECTOR
        part[at : at + len(fat_raw)] = fat_raw
    data_at = (FAT_RESERVED + 2 * fat_sectors) * SECTOR
    for c, content in data.items():
        at = data_at + (c - 2) * cluster_bytes
        part[at : at + len(content)] = content

    mbr = bytearray(SECTOR)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, b"\xfe\xff\xff", 0x0C, b"\xfe\xff\xff", FAT_PART_LBA, part_sectors)
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr) + bytes((FAT_PART_LBA - 1) * SECTOR) + bytes(part)


def cmd_mkfat(args):
    files = {}
    for spec in args.file:
        dest, sep, src = spec.partition("=")
        if not sep:
            print(f"Invalid --file {spec!r}: expected PATH=FILE (e.g. VUX9K/STAGE2.BIN=stage2.bin)")
            sys.exit(2)
        with open(src, "rb") as f:
            files[dest] = f.read()
    try:
        img = build_fat32_image(files, part_sectors=args.size_mb * 2048, cluster_sectors=args.cluster_sectors)
    except ValueError as e:
        print(f"Cannot build the image: {e}")
        sys.exit(2)
    with open(args.output, "wb") as f:
        f.write(img)
    print(f"Wrote {args.output}: FAT32, {args.size_mb} MB partition, {len(files)} files")


def cmd_mkv4(args):
    load_addr = int(args.load_addr, 0) if args.load_addr else None
    entry = int(args.entry, 0) if args.entry else None
    data, _ = build_vux9_v4_image(
        args.input, name=args.name, mode=args.mode, version=args.version, load_addr=load_addr, entry_point=entry
    )
    with open(args.output, "wb") as f:
        f.write(data)
    print(f"Wrote {args.output}: VUX9 v4, {len(data) - HEADER_LEN} bytes payload")


def _read_file(path):
    with open(path, "rb") as f:
        return f.read()


def cmd_sd_info(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s1(ser)
        print(send_cmd_and_wait(ser, "i", timeout=30.0, prompt=S1_PROMPT))
    finally:
        ser.close()


def cmd_run(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s1(ser)
        print(ram_boot(ser, _read_file(args.file)))
    finally:
        ser.close()


def cmd_install_stage2(args):
    data = _read_file(args.file)
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s1(ser)
        ram_boot(ser, data)
        print(install_stage2(ser, data))
        ser.write(b"reset\r")
        ser.flush()
        _, text = read_until(ser, (S2_PROMPT, S1_PROMPT), 20.0)
        print(text)
    finally:
        ser.close()


def cmd_ls(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s2(ser)
        print(s2_cmd(ser, f"ls {args.path}" if args.path else "ls", timeout=30.0), end="")
    finally:
        ser.close()


def cmd_mkdir(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s2(ser)
        print(s2_cmd(ser, f"mkdir {args.path}", timeout=30.0), end="")
    finally:
        ser.close()


def cmd_put(args):
    data = _read_file(args.file)
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s2(ser)
        print(put(ser, args.path, data))
    finally:
        ser.close()


def _is_short_name(name):
    try:
        fat_short_name(name)
        return True
    except ValueError:
        return False


def tree_dest(dest, short_names=True):
    """dest as tree_files puts paths under it: / between the parts, none empty; on the card
    (short_names) also \\ as a separator and no leading /, on Linux a leading / kept."""
    lead = "/" if dest.startswith("/") and not short_names else ""
    return lead + "/".join(p for p in re.split(r"[/\\]" if short_names else "/", dest) if p)


def tree_files(src, dest="", short_names=True):
    """Every file below the host's directory src as ({path under dest, with /: data}, [its
    directories with no files]), in name order, parents first. With short_names, exits
    naming each path that has a part which isn't an 8.3 name (before anything is written)."""
    if not os.path.isdir(src):
        sys.exit(f"put-tree: {src} is not a directory")
    dest = tree_dest(dest, short_names)
    files, empty, bad = {}, [], []

    def check(path):
        if short_names and not all(_is_short_name(part) for part in path.split("/")):
            bad.append(path)

    for root, dirs, names in os.walk(src):
        dirs.sort()
        rel = os.path.relpath(root, src)
        parts = [] if rel == "." else rel.split(os.sep)
        here = "/".join([dest, *parts] if dest else parts)
        if not names and not dirs and here:
            check(here)
            empty.append(here)
        for name in sorted(names):
            path = f"{here}/{name}" if here else name
            check(path)
            with open(os.path.join(root, name), "rb") as f:
                files[path] = f.read()
    if bad:
        sys.exit("put-tree: not 8.3 names (nothing was written):\n  " + "\n  ".join(bad))
    return files, empty


def put_tree(card, files, empty=(), force=False):
    """put_files of tree_files' files onto card, its empty directories made, and a summary line."""
    t = time.monotonic()
    sent, same = put_files(card, files, force=force)
    for path in empty:
        card.mkdir_p(path)
    nbytes = sum(len(files[p]) for p in sent)
    print(f"[TREE] {len(sent)} put ({nbytes} bytes), {len(same)} the same, {time.monotonic() - t:.1f} s")
    return sent, same


# The second stage is installed (checked, through .NEW and .OLD), never put
PUT_TREE_INSTALLED = "VUX9K/STAGE2.BIN"


def cmd_put_tree(args):
    files, empty = tree_files(args.src, args.dest)
    for path in [p for p in files if p.upper() == PUT_TREE_INSTALLED]:
        del files[path]
        print(f"[SKIP] {path}: install-stage2 installs the second stage")
    for path in [p for p, data in files.items() if not data]:
        del files[path]
        print(f"[SKIP] {path}: empty (the second stage's put can't make an empty file)")
        parent = path.rpartition("/")[0]
        if parent and not any(p.startswith(parent + "/") for p in [*files, *empty]):
            empty.append(parent)  # its directory is still made
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s2(ser)
        put_tree(S2Card(ser), files, empty, force=args.force)
    finally:
        ser.close()


def cmd_run_app(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s2(ser)
        print(run_app(ser, args.path, timeout=args.timeout), end="")
    finally:
        ser.close()


def cmd_linux(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        enter_s2(ser)
        print(linux(ser, args.image, args.dtb, timeout=args.timeout), end="")
    finally:
        ser.close()


def cmd_linux_time(args):
    ser = open_port(args.port, baudrate=args.baud)
    try:
        out = linux_time(ser, offset_min=args.offset, zone=args.zone)
        print(out or "clock set")
    except (LinuxShellError, ValueError) as e:
        sys.exit(str(e))
    finally:
        ser.close()


def _progress(i, n):
    print(f"\r  block {i + 1}/{n}", end="", flush=True)


def cmd_linux_put(args):
    data = _read_file(args.local)
    remote = args.remote or os.path.basename(args.local)
    ser = open_port(args.port, baudrate=args.baud)
    try:
        t = time.monotonic()
        ok = linux_put(ser, data, remote, _progress, chunk=args.chunk, gap_ms=args.gap_ms)
        print(f"\n{remote}: {ok} ({time.monotonic() - t:.1f} s)")
    except (LinuxShellError, LinkError) as e:
        sys.exit(f"\n{e}")
    finally:
        ser.close()


def cmd_linux_put_tree(args):
    files, empty = tree_files(args.src, args.dest, short_names=False)
    ser = open_port(args.port, baudrate=args.baud)
    try:
        put_tree(LinuxCard(ser, args.dest), files, empty, force=args.force)
    except (LinuxShellError, LinkError) as e:
        sys.exit(str(e))
    finally:
        ser.close()


def cmd_linux_get(args):
    local = args.local or os.path.basename(args.remote)
    ser = open_port(args.port, baudrate=args.baud)
    try:
        t = time.monotonic()
        data = linux_get(ser, args.remote, _progress)
    except (LinuxShellError, LinkError) as e:
        sys.exit(f"\n{e}")
    finally:
        ser.close()
    with open(local, "wb") as f:
        f.write(data)
    print(f"\n{local}: {len(data)} bytes ({time.monotonic() - t:.1f} s)")


def main():
    parser = argparse.ArgumentParser(description="VUX9K Host Tooling")
    parser.add_argument("--port", default="auto", help="Serial/FTDI port URL (default: auto)")
    parser.add_argument("--baud", type=int, default=115200, help="UART baud rate (default: 115200)")

    subparsers = parser.add_subparsers(dest="command", required=True)

    # reset
    subparsers.add_parser("reset", help="Trigger FPGA hardware reset via openFPGALoader")

    # monitor
    sub_mon = subparsers.add_parser(
        "monitor",
        help="Open serial terminal monitor (Ctrl+] then t, p, g or q: linux-time, linux-put, linux-get, quit)",
    )
    sub_mon.add_argument(
        "--paste-chunk",
        type=int,
        default=PASTE_CHUNK,
        help=f"bytes sent to the board at a time (default: {PASTE_CHUNK}; 0: all at once)",
    )
    sub_mon.add_argument(
        "--paste-gap-ms",
        type=float,
        default=PASTE_GAP_MS,
        help=f"ms from one chunk to the next, so a paste doesn't overrun the board's 32-byte RX FIFO "
        f"(default: {PASTE_GAP_MS}; 0: no pacing)",
    )

    # mkfat
    sub_fat = subparsers.add_parser("mkfat", help="Build a FAT32 SD card image file (one partition, 8.3 names)")
    sub_fat.add_argument("output", help="Image file to write")
    sub_fat.add_argument(
        "--file",
        action="append",
        default=[],
        metavar="PATH=FILE",
        help="Put FILE at PATH (8.3 names, directories made as needed, e.g. VUX9K/APPS/HELLO.BIN); repeatable",
    )
    sub_fat.add_argument("--size-mb", type=int, default=4, help="Partition size in MB (default: 4)")
    sub_fat.add_argument("--cluster-sectors", type=int, default=1, help="Sectors per cluster (default: 1)")

    # mkv4
    sub_v4 = subparsers.add_parser("mkv4", help="Wrap a binary in a VUX9 v4 header (a file for the card)")
    sub_v4.add_argument("input", help="Binary to wrap")
    sub_v4.add_argument("output", help="v4 file to write")
    sub_v4.add_argument("--mode", choices=["hack", "riscv"], default="riscv", help="Target ISA mode")
    sub_v4.add_argument("--name", default="", help="Program name (max 32 characters)")
    sub_v4.add_argument("--version", type=int, default=1, help="Version number (default: 1)")
    sub_v4.add_argument(
        "--load-addr",
        help="Load address (default: 0x80000000 for RV32; for Hack an offset in its 64 KB "
        "instruction segment in the PSRAM, default 0)",
    )
    sub_v4.add_argument("--entry", help="Entry point (default: the load address)")

    # two-stage boot
    subparsers.add_parser("sd-info", help="SD card, FAT32 and STAGE2 files (first stage's i)")
    sub_run = subparsers.add_parser("run", help="RAM-boot a second stage (v4 file) through the first stage")
    sub_run.add_argument("file", help="v4 file")
    sub_inst = subparsers.add_parser(
        "install-stage2", help="Install a second stage (v4 file) as \\VUX9K\\STAGE2.BIN and boot it"
    )
    sub_inst.add_argument("file", help="v4 file (it is RAM-booted, then installs itself)")
    sub_ls = subparsers.add_parser("ls", help="List a directory on the card (second stage's ls)")
    sub_ls.add_argument("path", nargs="?", default="", help="Directory or file (default: the root)")
    sub_mkdir = subparsers.add_parser("mkdir", help="Make a directory on the card (second stage's mkdir)")
    sub_mkdir.add_argument("path", help="Directory (8.3 names, e.g. VUX9K/APPS)")
    sub_put = subparsers.add_parser("put", help="Write a file to the card (second stage's put)")
    sub_put.add_argument("file", help="File to send")
    sub_put.add_argument("path", help="Where on the card (8.3 names, e.g. VUX9K/APPS/HELLO.BIN)")
    sub_tree = subparsers.add_parser(
        "put-tree",
        help="Write a directory's files to the card (the second stage's put; those the same on the card are skipped)",
        description="Every file below SRC goes to DEST on the card (8.3 names), the directories made as "
        "needed. A file whose size and CRC-32 the card's already has is skipped (the second stage's crc, "
        "v14 on; an older one sends every file). Files only on the card are left as they are; "
        "\\VUX9K\\STAGE2.BIN is left to install-stage2, and empty files are left out (put can't make them).",
    )
    sub_tree.add_argument("src", help="the host's directory (e.g. a dist's sd, a kernel's VUX9K)")
    sub_tree.add_argument("dest", nargs="?", default="", help="directory on the card (default: the root)")
    sub_tree.add_argument("--force", action="store_true", help="put every file, also those the same on the card")
    sub_runapp = subparsers.add_parser("run-app", help="Start a v4 file on the card (second stage's run)")
    sub_runapp.add_argument("path", help="v4 file on the card (e.g. VUX9K/APPS/HELLO.BIN)")
    sub_runapp.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="seconds for the load, to the [RUN] line (default: 120; ~100 cycles a byte: BC.BIN takes ~1.5 s)",
    )
    sub_linux = subparsers.add_parser(
        "linux",
        help="Boot a Linux kernel from the card (second stage's linux; then `monitor` for its console)",
    )
    sub_linux.add_argument("image", nargs="?", help="Image on the card (default: \\VUX9K\\LINUX\\Image)")
    sub_linux.add_argument("dtb", nargs="?", help="Device tree on the card (default: \\VUX9K\\LINUX\\vux9k.dtb)")
    sub_linux.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="seconds for the load, to the [LINUX] line (default: 600; ~70 cycles a byte: a 3.2 MB Image takes ~13 s)",
    )

    sub_ltime = subparsers.add_parser(
        "linux-time",
        help="Set Linux's clock to the host's (types settime at the shell's prompt; the card keeps it)",
    )
    sub_ltime.add_argument(
        "--offset",
        type=int,
        help="time zone offset east of UTC in minutes (default: the host's; applied from the next boot)",
    )
    sub_ltime.add_argument(
        "--zone",
        help="time zone name, 3 to 6 letters (default: the host's abbreviation with the host's offset, "
        "none with --offset: the board names the zone by its offset, <+09>)",
    )

    sub_lput = subparsers.add_parser(
        "linux-put",
        help="Put a file on Linux over its console (types vuxlink recv at the shell's prompt; ~1.3 KB/s)",
    )
    sub_lput.add_argument("local", help="the host's file")
    sub_lput.add_argument(
        "remote", nargs="?", help="the board's path (default: the file's name, in the shell's directory)"
    )
    sub_lput.add_argument(
        "--chunk", type=int, default=LINUX_PUT_CHUNK, help=f"bytes at a time (default: {LINUX_PUT_CHUNK})"
    )
    sub_lput.add_argument(
        "--gap-ms",
        type=float,
        default=LINUX_PUT_GAP_MS,
        help=f"ms from one chunk to the next within a block (default: {LINUX_PUT_GAP_MS})",
    )

    sub_ltree = subparsers.add_parser(
        "linux-put-tree",
        help="Put a directory's files on Linux over its console (vuxlink; those the same there are skipped)",
        description="Every file below SRC goes to DEST on the board, the directories made with mkdir -p. "
        "A file whose size and CRC-32 the board's already has (vuxlink list of DEST, then sum) is "
        "skipped; names are compared as they are (vfat ignores case: a name in another case is sent "
        "again). Files only on the board are left as they are. At ~1.3 KB/s, for small files; the "
        "second stage's put-tree takes a kernel's tree.",
    )
    sub_ltree.add_argument("src", help="the host's directory")
    sub_ltree.add_argument(
        "dest", help="the board's directory, below / (relative to the shell's, e.g. a project in the home)"
    )
    sub_ltree.add_argument("--force", action="store_true", help="put every file, also those the same there")

    sub_lget = subparsers.add_parser(
        "linux-get", help="Get a file from Linux over its console (types vuxlink send at the shell's prompt)"
    )
    sub_lget.add_argument("remote", help="the board's path (relative to the shell's directory)")
    sub_lget.add_argument("local", nargs="?", help="the host's file (default: the remote file's name, here)")

    args = parser.parse_args()
    if args.command == "linux" and args.dtb is None and args.image is not None:
        parser.error("linux takes both files (IMAGE DTB) or neither")

    if args.command == "mkv4":
        cmd_mkv4(args)
        return
    if args.command == "mkfat":
        cmd_mkfat(args)
        return
    tty = find_tangnano_uart_port() if args.port == "auto" else args.port
    hint = modemmanager_hint(tty) if tty and "://" not in tty else ""
    if hint:
        print(f"Warning: {hint}", file=sys.stderr)
    try:
        _dispatch(args)
    except S2Error as e:
        # The second stage's [ERR] line (a directory that exists, a file it won't run)
        sys.exit(str(e))


def _dispatch(args):
    if args.command == "reset":
        cmd_reset(args)
    elif args.command == "monitor":
        cmd_monitor(args)
    elif args.command == "sd-info":
        cmd_sd_info(args)
    elif args.command == "run":
        cmd_run(args)
    elif args.command == "install-stage2":
        cmd_install_stage2(args)
    elif args.command == "ls":
        cmd_ls(args)
    elif args.command == "mkdir":
        cmd_mkdir(args)
    elif args.command == "put":
        cmd_put(args)
    elif args.command == "put-tree":
        cmd_put_tree(args)
    elif args.command == "run-app":
        cmd_run_app(args)
    elif args.command == "linux":
        cmd_linux(args)
    elif args.command == "linux-time":
        cmd_linux_time(args)
    elif args.command == "linux-put":
        cmd_linux_put(args)
    elif args.command == "linux-put-tree":
        cmd_linux_put_tree(args)
    elif args.command == "linux-get":
        cmd_linux_get(args)


if __name__ == "__main__":
    main()
