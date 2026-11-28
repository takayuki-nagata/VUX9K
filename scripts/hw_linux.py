#!/usr/bin/env python3
# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""
The noMMU Linux kernel (make linux-dist, or CI's vux9k-linux-<sha>) booted on the board to
busybox's shell, timed from the bitstream's load: its Image and vux9k.dtb put on the card as
\\VUX9K\\LINUX\\Image and vux9k.dtb, its programs for the card in \\VUX9K\\LINUX\\BIN\\
and MicroPython's modules as PYLIB.TAR and PYLIB.VER (every card file of its MANIFEST.json),
through the second stage (`put`, the files left there; --keep-card uses those already there),
then pack.fs loaded into the FPGA's SRAM, the first stage booting the card's second stage by
itself, whose `linux` loads both files and starts the kernel. The console must show
sim/integration/linux_checks.py's boot lines and answer its commands, as on the emulator
(sim/emu/test_linux.py; the kernel mounts the card, runs programs and the sample scripts from
it and writes files, which linux_checks.CARD_CLEANUP removes again; MicroPython from the card,
its modules extracted at the boot, and its REPL); right after the boot the
shell's builtins read /proc/meminfo and /proc/buddyinfo, and [MEM] lines give linux_checks'
memory table. Then vi is driven by linux_checks.VI_SESSIONS' keys and cat shows what each
session left, on the board a file goes into the home and back with vux_tool's linux-put and
linux-get (vuxlink; [TIME] lines with their speed) and a small tree into it with
linux-put-tree, twice (the second time nothing is sent: vuxlink's sums match), the card is
cleaned up and unmounted (the shell in / then, the umount as root), then a paste at the shell
is sent in one write and as vux_tool.py's monitor paces it: [PASTE] lines give how many of its lines came
through (the paced one must pass them all). Last `reboot`: init's and the kernel's lines, the
soft reset's first stage booting the second, whose `linux` boots the kernel again to the
shell's prompt (linux_checks.REBOOT_LINES). The card is unmounted already then, so init's own
umount has nothing to do here: sim/emu/test_linux.py's test_reboot checks it (vfat's dirty
bit). Then the card is cut off while Linux has it mounted, as a power cut does: pack.fs loaded
again (on the emulator, which can't cut it, the mounted card's boot sector, its dirty bit set,
is saved, the card unmounted, the sector written back and `reboot` typed), and the boot after
it must show init's check of the card (linux_checks.CARD_CHECKING, fatcheck's lines) with a
clean or repaired outcome, then the shell's prompt with the card mounted read-write, which the
test unmounts again (a clean card for the next run). pack.fs is loaded once more at the end,
whatever
failed before (not openFPGALoader --reset, which loads the flash's bitstream). [TIME] lines
give the wall-clock seconds: the put, the load to the second stage's prompt, `linux` to its
[LINUX] line (reading the card), [LINUX] to the shell's prompt (the kernel's boot), the
bitstream's load to that prompt, each command, each of the card's busyboxes' first exec (its
first command), vi's sessions, the link's puts and gets, and the reboot to the second stage's
prompt and the second boot, and the cut's: the check (linux_checks.CARD_CHECKING to its outcome's line) and the boot.
With --dist the bitstream comes from a `make dist` tree. Against the emulator (--port
socket://...) there is no bitstream to load: the times start when the port opens. Needs a card
with the second stage on it (as make test-hw leaves it); the card stays in the board.
"""

import argparse
import json
import os
import random
import re
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
sys.path.insert(0, os.path.join(REPO_ROOT, "sim", "integration"))

import linux_checks  # noqa: E402
from test_hardware import (  # noqa: E402
    DIST_FILES,
    find_loader,
    load_bitstream,
    reopen_port,
    usb_hub_neighbours,
)

import tools.vux_tool as vux_tool  # noqa: E402 (needs REPO_ROOT on sys.path)

CARD_LINUX = "VUX9K/LINUX"
CARD_BIN = "VUX9K/LINUX/BIN"
# make linux-dist's tree: the kernel's files (as they go on the card); its manifest's
# card_files also lists the programs for the card in CARD_BIN
CARD_FILES = ("VUX9K/LINUX/Image", "VUX9K/LINUX/vux9k.dtb")
# Wall-clock bounds, not measurements: on the emulator the Image's load took ~13 s and the
# boot ~12.5 s at 18 MHz, a command ~1 s (docs/agents/linux.md, "Speed"); a put of the
# 3.2 MB Image ~6 min at ~9 KB/s. A command's first exec of a program on the card reads it
# from there, ~3 times as slowly as on the emulator: ~15 s for the card's largest busybox
# (docs/agents/linux.md, "Text tools and vi"), and a command may run two
S2_TIMEOUT = 30.0
# The first stage boots the second ~0.7 s after the load (the board, 2026-11-11)
S2_PROMPT_WAIT = 5.0
LOAD_TIMEOUT = 120.0
BOOT_TIMEOUT = 180.0
# reboot to the second stage's prompt: init's second before its SIGKILL, the sync, the first
# stage's boot of the second (~0.7 s)
REBOOT_TIMEOUT = 30.0
COMMAND_TIMEOUT = 60.0
# init's check of the card after the cut, from its first line to its outcome's. fatcheck's time
# is mostly its read of every FAT copy (FATSz32 x NumFATs x 512 B), then a walk of the tree
# (directories only) per 524,288 clusters (docs/agents/linux.md, "The SD card"). The board's
# card (FAT32 at LBA 63, 32 KB clusters) has its FAT at LBA 95..5029: 4,935 sectors, ~2.5 MB a
# copy, ~5 MB for two. At ~36 KB/s, the rate of Linux's reads of the card (fatcheck reads 4 KB a
# copy, likely faster), that is ~140 s: 900 s leaves a margin of 6. A full-size FAT (~16 MB a
# copy on a 128 GB card with 32 KB clusters) could take longer than this at that rate
CHECK_TIMEOUT = 900.0
# The emulator's cut (no power to cut, and no reset while Linux runs): the mounted card's boot
# sector (vfat's dirty bit set) saved to CUT_SECTOR in RAM, the card unmounted (vfat clears the
# bit), the saved sector written back as root, then a reboot: a card as a cut leaves it, with
# nothing in flight. Each command with the prompt after it and what its output must hold
CUT_SECTOR = "/run/bootsect"
EMULATOR_CUT = (
    ("d=/dev/mmcblk0p1", linux_checks.PROMPT, ()),
    (f"{linux_checks.ROOT} dd if=$d of={CUT_SECTOR} count=1", linux_checks.PROMPT, ("1+0 records out",)),
    (linux_checks.CARD_CD, linux_checks.PROMPT_AT_ROOT, ()),
    (linux_checks.CARD_UMOUNT, linux_checks.PROMPT_AT_ROOT, ()),
    (f"{linux_checks.ROOT} dd if={CUT_SECTOR} of=$d count=1", linux_checks.PROMPT_AT_ROOT, ("1+0 records out",)),
)
PUT_LINE_TIMEOUT = 30.0
# The commands before which the test waits for a free block of linux_checks.BUSYBOX_ORDER (an
# exec of busybox after the card's reads: sysmon's reclaim), as test_linux.py's tests of them do;
# so do the commands that run MicroPython's launcher (runs_mpy: a #!/bin/sh script, which drops
# the caches when its look finds no block, then execs MPY)
WAIT_LARGE = frozenset((*linux_checks.TOOL_COMMANDS, *linux_checks.PIPE_COMMANDS, *linux_checks.SCRIPT_COMMANDS))
# The command after which mpy_repl runs MicroPython's REPL (the last of MPY_COMMANDS)
MPY_REPL_AFTER = list(linux_checks.MPY_COMMANDS)[-1]
# send_line's chunk of a command line, sent once the one before has come back as echo, at most
# ECHO_TIMEOUT after it (the shell echoes each key as it reads it)
SEND_CHUNK = 8
ECHO_TIMEOUT = 10.0
# What run_command types when a chunk's echo is missing: ^C, on which busybox's line editing
# drops the line and the shell prints its prompt again
CANCEL_LINE = b"\x03"
# type_line's gap from one chunk to the next, for the line after a paste
SEND_GAP_S = 0.02
# Time for the driver to take a paste's last bytes before PASTE_DONE is typed
PASTE_SETTLE_S = 0.1


def read_until(ser, token: str, timeout: float, text: str = "") -> str:
    """The console's text up to and including token, which is looked for without the kernel's
    lines (linux_checks.KERNEL_LINE: a printk can split it); the text as it came, those lines
    kept. Raises TimeoutError with what came."""
    end = time.monotonic() + timeout
    while token not in linux_checks.without_kernel_lines(text):
        if time.monotonic() >= end:
            raise TimeoutError(f"{token!r} not received within {timeout} s; got {text[-600:]!r}")
        c = ser.read(256)
        if c:
            text += c.decode("utf-8", errors="replace")
    return text


def send_line(ser, line: str) -> str:
    """A command line at the shell's prompt in SEND_CHUNK-byte chunks, each sent once the
    console has echoed the line up to it (vux_tool.linux_send_line, which linux-time types
    with). Returns what the console sent meanwhile, for the caller's reads; raises
    TimeoutError without the echo."""
    return vux_tool.linux_send_line(ser, line, SEND_CHUNK, ECHO_TIMEOUT)


def type_line(ser, line: str) -> None:
    """A line in SEND_CHUNK-byte chunks SEND_GAP_S apart, no echo awaited: after a paste,
    whose lost bytes may have left a line open or its output still coming."""
    data = (line + "\n").encode()
    for i in range(0, len(data), SEND_CHUNK):
        ser.write(data[i : i + SEND_CHUNK])
        ser.flush()
        time.sleep(SEND_GAP_S)


def put_files(ser, files: dict[str, bytes], times: dict[str, float]) -> None:
    """At the second stage's prompt: the kernel's files onto the card in \\VUX9K\\LINUX\\, the
    programs in its BIN\\."""

    def timed(path, data, secs):
        times[f"put {os.path.basename(path)} ({len(data)} B)"] = secs

    # Every file, the same on the card or not: what the run boots is what it put
    vux_tool.put_files(vux_tool.S2Card(ser, put_timeout=PUT_LINE_TIMEOUT), files, force=True, on_put=timed)


def banner(image: bytes) -> str | None:
    """The kernel's `Linux version ...` line as the Image holds it: its build number and
    time tell this build from another of the same size, so the console must print it."""
    m = re.search(rb"Linux version [ -~]*#\d+ [ -~]*", image)
    return m.group().decode() if m else None


def run_command(ser, cmd: str, timeout: float = COMMAND_TIMEOUT, prompt: str = linux_checks.PROMPT) -> str | None:
    """One command typed at the shell: what follows its echo up to the next prompt (within
    timeout), None without the echo (a chunk's echo missing: the line is dropped with ^C, so
    the run goes on to its next command). The kernel's lines in it are printed and left out of
    both. prompt: the shell's prompt after the command (it shows the working directory, so a
    cd changes it)."""
    try:
        text = send_line(ser, cmd)
    except TimeoutError as e:
        print(f"[WARN] {e}")
        ser.write(CANCEL_LINE)
        ser.flush()
        read_until(ser, prompt, COMMAND_TIMEOUT)
        return None
    # The echo, the reply and the next prompt can come in one read: read to the prompt
    out = read_until(ser, prompt, timeout, text)
    for line in linux_checks.KERNEL_LINE.findall(out):
        print(line.rstrip())
    out = linux_checks.without_kernel_lines(out)
    at = out.find(cmd)
    return None if at < 0 else out[at + len(cmd) :]


def wait_large(ser, before: str, order: int = linux_checks.BUSYBOX_ORDER) -> str | None:
    """Waits for a free block of order (BUSYBOX_ORDER: the next exec of busybox's; sysmon gives
    one back after the card's reads; test_linux.py's wait_large), reading
    /proc/buddyinfo with the shell's builtins, up to RECLAIM_WAIT_S of the guest's time by its
    /proc/uptime (on the emulator the host's clock runs ahead of it while the emulator is
    stopped) and RECLAIM_WAIT_WALL_S of the host's: the failure, None once one is free."""
    wall_end = time.monotonic() + linux_checks.RECLAIM_WAIT_WALL_S
    start = None
    waited = 0.0
    while True:
        out = run_command(ser, linux_checks.MEM_PROBES[1])
        orders = linux_checks.parse_buddyinfo(out or "")
        if not orders:
            return f"{before}: no /proc/buddyinfo before it: {out!r}"[:600]
        if sum(orders[order:]):
            return None
        up = linux_checks.parse_uptime(run_command(ser, linux_checks.UPTIME_PROBE) or "")
        if up is not None:
            start = up if start is None else start
            waited = up - start
        if waited >= linux_checks.RECLAIM_WAIT_S or time.monotonic() >= wall_end:
            return (
                f"{before}: no free block of order {order} within {waited:.1f} s of the guest's "
                f"time (of {linux_checks.RECLAIM_WAIT_S} s) before it (free blocks per order {orders})"
            )
        time.sleep(1.0)


def boot(
    ser, t0: float, image: bytes, dtb: bytes, times: dict[str, float], sizes: dict[str, int], mem: dict[str, str]
) -> list[str]:
    """From the first stage's own boot of the second stage (started at t0) to the shell's
    prompt, then the memory table (into mem) and the commands, each of the card's busyboxes'
    first exec timed by its first command; returns the failures."""
    failures = []
    got, text = vux_tool.read_until(ser, (vux_tool.S2_PROMPT,), S2_PROMPT_WAIT)
    if not got:
        # The prompt went by before the port was open, or the first stage stayed at its own:
        # the time to the prompt then includes this wait
        print(f"[INFO] no second-stage prompt within {S2_PROMPT_WAIT} s of the load: typing for it")
        text += vux_tool.enter_s2(ser, timeout=S2_TIMEOUT)
    times["load to the second stage's prompt"] = time.monotonic() - t0
    t = time.monotonic()
    out = vux_tool.linux(ser, timeout=LOAD_TIMEOUT)
    times["linux to [LINUX] (reading the card)"] = time.monotonic() - t
    line = next(ln for ln in out.splitlines() if ln.startswith("[LINUX] "))
    print(line)
    want = f"[LINUX] Image {len(image)} B, DTB {len(dtb)} B, starting at 0x80000000"
    if line != want:
        failures.append(f"the card's files are not the tree's: {line!r}, expected {want!r}")
    t = time.monotonic()
    console = read_until(ser, linux_checks.PROMPT, BOOT_TIMEOUT, vux_tool.after_run(out, "[LINUX] "))
    times["[LINUX] to the shell's prompt (the boot)"] = time.monotonic() - t
    times["bitstream load to the shell's prompt"] = time.monotonic() - t0
    lost = linux_checks.missing(console, linux_checks.BOOT_LINES)
    if lost:
        failures.append(f"boot lines missing: {lost}")
    version = banner(image)
    if version is None or version not in console:
        failures.append(f"not the tree's kernel: the console lacks its {version or 'Linux version'!r} line")
    print(console.rstrip())
    probes = [run_command(ser, cmd) for cmd in linux_checks.MEM_PROBES]
    try:
        if None in probes:
            raise ValueError("no echo of a probe")
        mem.update(linux_checks.memory(probes[0] or "", probes[1] or "", sizes))
    except ValueError as e:
        failures.append(f"memory: {e}: {probes!r}"[:600])
    for cmd, wanted in linux_checks.COMMANDS.items():
        mpy = linux_checks.runs_mpy(cmd)
        if cmd in WAIT_LARGE or mpy:
            err = wait_large(ser, cmd)
            if err:
                failures.append(err)
        t = time.monotonic()
        reply = run_command(ser, cmd, linux_checks.MPY_TIMEOUT_S if mpy else COMMAND_TIMEOUT)
        times[f"command: {cmd}"] = time.monotonic() - t
        if reply is None:
            failures.append(f"{cmd}: no echo")
            continue
        print((cmd + reply).rstrip())
        lost = linux_checks.missing(reply, wanted)
        if lost:
            failures.append(f"{cmd}: missing {lost}")
        failures += [p[:600] for p in linux_checks.problems(cmd, reply)]
        if cmd == MPY_REPL_AFTER:
            failures += mpy_repl(ser, times)
    # The first exec reads the busybox from the card, the later ones from the page cache
    for bb, cmd in linux_checks.first_execs(linux_checks.COMMANDS).items():
        size = f" ({sizes[bb]:,} B)" if bb in sizes else ""
        times[f"first exec of {bb}{size}: {cmd}"] = times[f"command: {cmd}"]
    return failures


def mpy_repl(ser, times: dict[str, float]) -> list[str]:
    """MicroPython's REPL (linux_checks.MPY_REPL): its launcher alone, MPY's banner up to the
    REPL's prompt, a line and its value, Ctrl-D back to the shell's prompt; returns the
    failures."""
    err = wait_large(ser, linux_checks.MPY_REPL)
    failures = [err] if err else []
    in_repl = False
    try:
        t = time.monotonic()
        text = send_line(ser, linux_checks.MPY_REPL)
        banner = read_until(ser, linux_checks.MPY_REPL_PROMPT, linux_checks.MPY_TIMEOUT_S, text)
        in_repl = True
        times["python to the REPL's prompt"] = time.monotonic() - t
        if linux_checks.MPY_VERSION not in banner:
            failures.append(f"the REPL's banner lacks {linux_checks.MPY_VERSION!r}: {banner[-300:]!r}")
        ser.write((linux_checks.MPY_REPL_LINE + "\r").encode())
        ser.flush()
        out = read_until(ser, linux_checks.MPY_REPL_PROMPT, COMMAND_TIMEOUT)
        lines = [ln.strip() for ln in linux_checks.without_kernel_lines(out).splitlines()]
        print(f"MPY's REPL: {lines!r}")
        if linux_checks.MPY_REPL_OUT not in lines:
            failures.append(f"the REPL's {linux_checks.MPY_REPL_LINE}: {out[-300:]!r}")
    except TimeoutError as e:
        failures.append(f"the REPL: {e}")
    # Back to the shell whatever happened: in the REPL ^C stops a line that runs and ^D ends
    # it; before its prompt ^C alone (it stops MPY, or drops the shell's line; a ^D at the
    # shell's prompt would end the login shell)
    ser.write(CANCEL_LINE + (linux_checks.MPY_REPL_EXIT.encode() if in_repl else b""))
    ser.flush()
    try:
        read_until(ser, linux_checks.PROMPT, COMMAND_TIMEOUT)
    except TimeoutError as e:
        failures.append(f"the REPL's Ctrl-D: {e}")
    return failures


def quiet(ser, seconds: float) -> str:
    """Reads until the console has printed nothing for `seconds` (vi idle, waiting for a key);
    what it read. Raises TimeoutError when it never goes quiet."""
    text = ""
    end = time.monotonic() + COMMAND_TIMEOUT
    last = time.monotonic()
    while time.monotonic() - last < seconds:
        if time.monotonic() > end:
            raise TimeoutError(f"the console never went quiet for {seconds} s; got {text[-600:]!r}")
        c = ser.read(256)
        if c:
            text += c.decode("utf-8", errors="replace")
            last = time.monotonic()
        else:
            time.sleep(0.01)
    return text


def vi_step(ser, step: str | tuple[str, ...], split: bool) -> float:
    """One of a ViSession's steps: its bytes in one write, a tuple's parts VI_SPLIT_S apart (all
    in one write without split); the longest time between two parts' writes as the host saw
    it (0 for one part).

    The board's console is its USB bridge (clock-and-board.md, "Board UART output that stops"):
    a write of fewer bytes than the UART's 32-byte RX FIFO goes out back to back, but when the
    bridge passes on each of a split step's parts is its own, so the gap between them on the
    wire is not the host's VI_SPLIT_S. vi takes `ESC [ A` as the arrow up while no gap passes its
    50 ms escape wait (linux_checks.VI_ESC_WAIT_S); a bridge that held a part longer would make
    it ESC alone, and the "keys" session's text would show it."""
    parts = step if isinstance(step, tuple) else (step,)
    if not split:
        parts = ("".join(parts),)
    longest = 0.0
    last = None
    for part in parts:
        if not 0 < len(part) < 32:
            raise ValueError(f"a vi step's part must fit the RX FIFO: {part!r}")
        if last is not None:
            time.sleep(max(0.0, last + linux_checks.VI_SPLIT_S - time.monotonic()))
            longest = max(longest, time.monotonic() - last)
        ser.write(part.encode())
        ser.flush()
        last = time.monotonic()
    return longest


def vi(ser, times: dict[str, float], split: bool = True) -> list[str]:
    """vi on linux_checks.VI_FILE driven by VI_SESSIONS' keys (VI_CLEAR before the first), as
    test_linux.py's test_vi does: `vi FILE`, its status line, then each step once the console
    has been quiet for VI_QUIET_S, the prompt after its :wq, and cat, which must show the
    session's text. After a session that fails, vi is left with :q! and the rest are skipped
    (each edits the file the one before left). split False sends a split step's parts in one
    write; returns the failures."""
    failures = []
    path = linux_checks.VI_FILE
    for k, session in enumerate(linux_checks.VI_SESSIONS):
        # Each exec after its own wait for a large block: rm's, then vi's
        if k == 0:
            err = wait_large(ser, linux_checks.VI_CLEAR)
            if err:
                failures.append(err)
            if run_command(ser, linux_checks.VI_CLEAR) is None:
                failures.append(f"{linux_checks.VI_CLEAR}: no echo")
        err = wait_large(ser, f"vi {session.name}")
        if err:
            failures.append(err)
        gap = 0.0
        try:
            t = time.monotonic()
            read_until(ser, session.ready, COMMAND_TIMEOUT, send_line(ser, f"vi {path}"))
            times[f"vi {session.name}: to its screen"] = time.monotonic() - t
            t = time.monotonic()
            for step in session.steps:
                quiet(ser, linux_checks.VI_QUIET_S)
                gap = max(gap, vi_step(ser, step, split))
            read_until(ser, linux_checks.PROMPT, COMMAND_TIMEOUT)
            times[f"vi {session.name}: its keys to the prompt"] = time.monotonic() - t
        except TimeoutError as e:
            failures.append(f"vi {session.name}: {e}")
            # Out of vi whatever mode it is in, back to the shell for the cleanup
            for keys in (linux_checks.ESC, ":q!\r"):
                quiet(ser, linux_checks.VI_QUIET_S)
                ser.write(keys.encode())
                ser.flush()
            vux_tool.read_until(ser, (linux_checks.PROMPT,), COMMAND_TIMEOUT)
            break
        err = wait_large(ser, f"cat {path}")
        if err:
            failures.append(err)
        reply = run_command(ser, f"cat {path}")
        # The file's lines after the echo's line end, then the prompt
        got = [ln.rstrip("\r") for ln in (reply or "").split("\n")]
        while got and not got[0]:
            got.pop(0)
        want = session.text.splitlines()
        print(f"vi {session.name}: {got[: len(want)]!r}")
        if got[: len(want)] != want or len(got) != len(want) + 1:
            msg = f"vi {session.name}: {path} holds {got!r}, expected {want!r}"
            if gap:
                msg += (
                    f" (its split step's parts went {gap * 1000:.0f} ms apart at most from the host; "
                    f"the USB bridge passing one on more than {linux_checks.VI_ESC_WAIT_S * 1000:.0f} ms "
                    "after the other makes vi read ESC alone: the bridge's timing, not vi's, when the "
                    "back-to-back sessions passed)"
                )
            failures.append(msg[:900])
            break
    return failures


def cleanup(ser) -> list[str]:
    """linux_checks.CARD_CLEANUP, then the mount table read with the shell's builtins: the card
    must be unmounted. The shell is in / after it (PROMPT_AT_ROOT). Returns the failures."""
    failures = []
    for cmd, prompt in linux_checks.cleanup_prompts():
        if run_command(ser, cmd, prompt=prompt) is None:
            failures.append(f"{cmd}: no echo")
    mounts = run_command(ser, linux_checks.MOUNTS_PROBE, prompt=linux_checks.PROMPT_AT_ROOT)
    if mounts is None or linux_checks.CARD_MOUNTED in mounts:
        failures.append(f"the card is still mounted after {linux_checks.CARD_CLEANUP[-1]!r}: {mounts!r}"[:600])
    return failures


def check_clock(ser, when: str, emulator: bool) -> list[str]:
    """The board's clock (linux_checks.DATE_PROBE) against the host's: a [CLOCK] line with the
    difference, a failure beyond CLOCK_SLACK_S on the board (the emulator's CLI keeps its own
    time, --speed 0 faster than the host's: printed only)."""
    out = run_command(ser, linux_checks.DATE_PROBE)
    board = linux_checks.parse_date(out or "")
    if board is None:
        return [f"{when}: no date in {out!r}"]
    diff = board - time.time()
    print(f"[CLOCK] {when}: the board's clock {diff:+.1f} s from the host's")
    if not emulator and abs(diff) > linux_checks.CLOCK_SLACK_S:
        return [f"{when}: the board's clock is {diff:+.1f} s from the host's"]
    return []


def check_zone(ser) -> list[str]:
    """The zone's name date shows from the boot after linux-time (TZ's, from the card's
    CLOCK): the host's abbreviation, or the offset's (<+0530>) when settime doesn't take it.
    A [CLOCK] line with it; a failure when it isn't that."""
    epoch = time.time()
    name = linux_checks.zone_name(vux_tool.host_utc_offset_min(epoch), vux_tool.host_zone_name(epoch))
    shown = linux_checks.parse_zone(run_command(ser, linux_checks.ZONE_PROBE) or "")
    print(f"[CLOCK] after reboot: the zone {shown!r}, the host's {name!r}")
    return [] if shown == name else [f"after reboot: date's zone {shown!r}, not {name!r}"]


def set_clock(ser, times: dict[str, float], emulator: bool) -> list[str]:
    """vux_tool linux-time at the shell's prompt (settime with the host's clock and offset; the
    card's VUX9K/LINUX/CLOCK keeps it), then the clock read back. Returns the failures."""
    t = time.monotonic()
    try:
        note = vux_tool.linux_time(ser)
    except vux_tool.LinuxShellError as e:
        return [f"linux-time: {e}"]
    times["linux-time"] = time.monotonic() - t
    print(f"[CLOCK] linux-time: {note or 'clock set'}")
    return check_clock(ser, "after linux-time", emulator)


# vux_tool linux-put and linux-get's round trip (vuxlink): this many bytes into the home, back
LINK_BYTES = 4096
LINK_FILE = "LINKTEST.BIN"
# After a failure: vuxlink's own wait (fw_common::upload::BYTE_TIMEOUT_MS), and a second
LINK_GIVE_UP_S = 6.0


def link(ser, times: dict[str, float]) -> list[str]:
    """vux_tool linux-put of LINK_BYTES into the home (vuxlink recv), linux-get of it back
    (vuxlink send), the same bytes, then the file removed; [TIME] lines with their speed.
    Returns the failures."""
    data = random.Random(7).randbytes(LINK_BYTES)
    try:
        t = time.monotonic()
        vux_tool.linux_put(ser, data, LINK_FILE)
        secs = time.monotonic() - t
        times[f"linux-put ({LINK_BYTES:,} B, {LINK_BYTES / secs:,.0f} B/s)"] = secs
        t = time.monotonic()
        got = vux_tool.linux_get(ser, LINK_FILE)
        secs = time.monotonic() - t
        times[f"linux-get ({LINK_BYTES:,} B, {LINK_BYTES / secs:,.0f} B/s)"] = secs
    except (vux_tool.LinuxShellError, vux_tool.LinkError) as e:
        # vuxlink may hold the console raw until its 5 s wait ends: then the file removed, so
        # that the next steps start at the prompt and the card as it was
        time.sleep(LINK_GIVE_UP_S)
        run_command(ser, f"rm -f {LINK_FILE} {LINK_FILE}.part")
        return [f"vuxlink: {e}"]
    failures = [] if got == data else [f"linux-get: {len(got)} B back, not the {LINK_BYTES} B put"]
    run_command(ser, f"rm {LINK_FILE}")
    return failures + put_tree(ser, times)


# vux_tool linux-put-tree's small tree (vuxlink list and sum), put twice into the home
TREE_DIR = "ptree"
TREE_FILES = {"a.txt": b"aaa\n", "sub/Long Name.py": b"print(6 * 7)\n", "sub/B.BIN": bytes(range(256))}


def put_tree(ser, times: dict[str, float]) -> list[str]:
    """TREE_FILES into the home with linux-put-tree, then again (nothing sent: each the same by
    vuxlink's sum), then the tree removed; [TIME] lines for both. Returns the failures."""
    tree = {f"{TREE_DIR}/{rel}": data for rel, data in TREE_FILES.items()}
    failures = []
    try:
        for run, want in (("first", len(tree)), ("again", 0)):
            t = time.monotonic()
            sent, _ = vux_tool.put_tree(vux_tool.LinuxCard(ser, TREE_DIR), tree)
            times[f"linux-put-tree {run} ({len(tree)} files, {len(sent)} put)"] = time.monotonic() - t
            if len(sent) != want:
                failures.append(f"linux-put-tree {run}: {len(sent)} files put, not {want}")
    except (vux_tool.LinuxShellError, vux_tool.LinkError, vux_tool.S2Error) as e:
        time.sleep(LINK_GIVE_UP_S)
        failures.append(f"linux-put-tree: {e}")
    run_command(ser, f"rm -r {TREE_DIR}")
    return failures


def reboot(ser, image: bytes, times: dict[str, float], emulator: bool = False) -> list[str]:
    """reboot at the shell (linux_checks.REBOOT_COMMAND): init's and the kernel's lines and the
    stages' banners up to the second stage's prompt (linux_checks.REBOOT_LINES), then its
    `linux`, the kernel's boot lines (its own version line too) and a command. Returns the
    failures."""
    t = time.monotonic()
    text = send_line(ser, linux_checks.REBOOT_COMMAND)
    got, text = vux_tool.read_until(ser, (vux_tool.S2_PROMPT,), REBOOT_TIMEOUT, text)
    times["reboot to the second stage's prompt"] = time.monotonic() - t
    print(text.rstrip())
    if not got:
        return [f"reboot: no second-stage prompt within {REBOOT_TIMEOUT} s: {text[-600:]!r}"]
    failures = []
    lost = linux_checks.missing(text, linux_checks.REBOOT_LINES)
    if lost:
        failures.append(f"reboot: missing {lost}")
    t = time.monotonic()
    out = vux_tool.linux(ser, timeout=LOAD_TIMEOUT)
    times["after reboot: linux to [LINUX]"] = time.monotonic() - t
    t = time.monotonic()
    console = read_until(ser, linux_checks.PROMPT, BOOT_TIMEOUT, vux_tool.after_run(out, "[LINUX] "))
    times["after reboot: [LINUX] to the shell's prompt"] = time.monotonic() - t
    print(console.rstrip())
    lost = linux_checks.missing(console, linux_checks.BOOT_LINES)
    version = banner(image)
    if version is None or version not in console:
        lost.append(version or "Linux version")
    if lost:
        failures.append(f"the boot after reboot: missing {lost}")
    reply = run_command(ser, "echo hello-vux9k")
    if reply is None or "hello-vux9k" not in reply:
        failures.append(f"after reboot: echo hello-vux9k answered {reply!r}")
    # The clock set before the reboot: init saved it, and set it again from the card with
    # mtime's count since (a soft reset keeps the CLINT counting)
    if linux_checks.CLOCK_ADDED not in console:
        failures.append(f"the boot after reboot: no {linux_checks.CLOCK_ADDED!r}")
    failures += check_clock(ser, "after reboot", emulator)
    failures += check_zone(ser)
    return failures


def cut(ser, image: bytes, times: dict[str, float], emulator: bool, load) -> tuple[object, list[str]]:
    """The card cut off while Linux has it mounted: load (main's) loads pack.fs (the
    emulator: EMULATOR_CUT and a reboot), then the second stage's `linux` and the boot, whose
    console must show init's check of the card (CARD_CHECKING, then a CARD_CHECK_RESULT line,
    clean or repaired; its time recorded) and the boot lines, then the card mounted read-write
    (MOUNTS_PROBE: CARD_MOUNTED_RW); the card is unmounted at the end (CARD_CD, CARD_UMOUNT).
    Returns the port (a load opens it again) and the failures."""
    if emulator:
        err = wait_large(ser, "the cut's dd")
        failures = [err] if err else []
        for cmd, prompt, wanted in EMULATOR_CUT:
            reply = run_command(ser, cmd, prompt=prompt)
            if reply is None or linux_checks.missing(reply, wanted):
                return ser, failures + [f"cut: {cmd}: {reply!r}"[:600]]
        text = send_line(ser, linux_checks.REBOOT_COMMAND)
        got, text = vux_tool.read_until(ser, (vux_tool.S2_PROMPT,), REBOOT_TIMEOUT, text)
        if not got:
            return ser, failures + [f"cut: no second-stage prompt within {REBOOT_TIMEOUT} s: {text[-600:]!r}"]
    else:
        failures = []
        ser, _ = load(ser)
        got, _ = vux_tool.read_until(ser, (vux_tool.S2_PROMPT,), S2_PROMPT_WAIT)
        if not got:
            vux_tool.enter_s2(ser, timeout=S2_TIMEOUT)
    out = vux_tool.linux(ser, timeout=LOAD_TIMEOUT)
    console = vux_tool.after_run(out, "[LINUX] ")
    t = time.monotonic()
    try:
        console = read_until(ser, linux_checks.CARD_CHECKING, BOOT_TIMEOUT, console)
        t = time.monotonic()
        console = read_until(ser, linux_checks.CARD_CHECK_RESULT, CHECK_TIMEOUT, console)
        times["card check after the cut (its first line to its outcome)"] = time.monotonic() - t
        t = time.monotonic()
        console = read_until(ser, linux_checks.PROMPT, BOOT_TIMEOUT, console)
        times["after the cut: the check's outcome to the shell's prompt"] = time.monotonic() - t
    except TimeoutError as e:
        print(console.rstrip())
        return ser, failures + [f"after the cut: {e}"[:600]]
    print(console.rstrip())
    said = [ln.strip() for ln in linux_checks.without_kernel_lines(console).splitlines()]
    result = next((ln for ln in said if ln.startswith(linux_checks.CARD_CHECK_RESULT)), "")
    if result not in (linux_checks.CARD_CHECK_CLEAN, linux_checks.CARD_CHECK_REPAIRED):
        failures.append(f"after the cut: {result!r}, not {linux_checks.CARD_CHECK_CLEAN!r} or repaired")
    lost = linux_checks.missing(console, linux_checks.BOOT_LINES)
    if lost:
        failures.append(f"the boot after the cut: missing {lost}")
    mounts = run_command(ser, linux_checks.MOUNTS_PROBE)
    if mounts is None or linux_checks.CARD_MOUNTED_RW not in mounts:
        failures.append(f"after the cut: the card is not mounted read-write: {mounts!r}"[:600])
    for cmd, prompt in linux_checks.cleanup_prompts()[-2:]:
        if run_command(ser, cmd, prompt=prompt) is None:
            failures.append(f"after the cut: {cmd}: no echo")
    mounts = run_command(ser, linux_checks.MOUNTS_PROBE, prompt=linux_checks.PROMPT_AT_ROOT)
    if mounts is None or linux_checks.CARD_MOUNTED in mounts:
        failures.append(f"after the cut: the card is still mounted: {mounts!r}"[:600])
    return ser, failures


def paste(ser, pacer: vux_tool.Pacer | None) -> int:
    """linux_checks.PASTE_LINES at the shell in one write (pacer None: back to back at 115200
    baud from the bridge) or as vux_tool.py's monitor sends them (its Pacer on the host's
    clock), then PASTE_DONE once the driver has taken their last bytes: how many lines'
    output came through whole (the board counts no dropped bytes, as the emulator does). After
    cleanup: the shell is in / (PROMPT_AT_ROOT)."""
    data = "".join(f"{line}\n" for line in linux_checks.PASTE_LINES).encode()
    if pacer is None:
        ser.write(data)
        ser.flush()
    else:
        pacer.push(data)
        for _ in range(4 * len(data)):  # a step cap: two turns a chunk
            wait = pacer.wait(time.monotonic())
            if wait is None:
                break
            if wait > 0:
                time.sleep(wait)
            else:
                ser.write(pacer.pop(time.monotonic()))
                ser.flush()
    time.sleep(PASTE_SETTLE_S)
    # A line a lost LF left open runs first (an echo, or a command not found), so PASTE_DONE
    # is a line of its own
    type_line(ser, "")
    type_line(ser, linux_checks.PASTE_DONE)
    out = linux_checks.without_kernel_lines(read_until(ser, linux_checks.PASTE_DONE_OUT, COMMAND_TIMEOUT))
    read_until(ser, linux_checks.PROMPT_AT_ROOT, COMMAND_TIMEOUT, out[out.index(linux_checks.PASTE_DONE_OUT) :])
    return sum(w in out for w in linux_checks.PASTE_WORDS)


def pastes(ser, pasted: dict[str, str]) -> list[str]:
    """The paste back to back, recorded only (the UART's RX FIFO drops bytes then: that is the
    SoC; docs/agents/linux.md, "Text tools and vi"), then paced, which must pass every line."""
    n = len(linux_checks.PASTE_LINES)
    size = sum(len(line) + 1 for line in linux_checks.PASTE_LINES)
    whole = paste(ser, None)
    pasted[f"{size} B back to back"] = f"{whole} of {n} lines whole"
    pacer = vux_tool.Pacer()
    whole = paste(ser, pacer)
    pasted[f"{size} B, {pacer.chunk} B {pacer.gap * 1000:.0f} ms apart (the monitor's)"] = f"{whole} of {n} lines whole"
    return [] if whole == n else [f"the paced paste: {whole} of {n} lines whole"]


def card_files(linux_dir: str) -> tuple[dict[str, bytes], dict[str, int]]:
    """Every card file of a make linux-dist tree ({path on the card: data}, CARD_FILES first),
    checked against its MANIFEST.json, and the build's sizes it records (for the memory table)."""
    with open(os.path.join(linux_dir, "MANIFEST.json")) as f:
        manifest = json.load(f)
    files = {}
    for rel in (*CARD_FILES, *sorted(set(manifest["card_files"]) - set(CARD_FILES))):
        with open(os.path.join(linux_dir, rel), "rb") as f:
            data = f.read()
        if len(data) != manifest["card_files"][rel]["size"]:
            sys.exit(f"hw_linux: {rel} is not the size its MANIFEST.json gives")
        files[rel] = data
    print(f"[INFO] kernel: {manifest['git_describe']}, Linux {manifest['linux_version']}")
    return files, manifest.get("sizes", {})


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument(
        "--linux", metavar="DIR", default=os.path.join(REPO_ROOT, "build", "linux-dist"), help="make linux-dist's tree"
    )
    parser.add_argument("--dist", metavar="DIR", help="a `make dist` tree: its pack.fs")
    parser.add_argument("--pack-fs", help="the bitstream to load (default: --dist's, else build/synth/pack.fs)")
    parser.add_argument("--loader", default="openFPGALoader", help="openFPGALoader to load it with")
    parser.add_argument("--port", default="auto", help="serial port, or socket://HOST:PORT for the emulator")
    parser.add_argument("--keep-card", action="store_true", help="boot the files already on the card, no put")
    return parser.parse_args(argv)


def pack_fs_of(args) -> str:
    if args.pack_fs:
        return args.pack_fs
    if args.dist:
        return os.path.join(args.dist, DIST_FILES["pack_fs"])
    return os.path.join(REPO_ROOT, "build", "synth", "pack.fs")


def main(argv=None):
    args = parse_args(argv)
    files, sizes = card_files(args.linux)
    image, dtb = (files[rel] for rel in CARD_FILES)
    emulator = str(args.port).startswith("socket://")
    pack_fs = pack_fs_of(args)
    loader = None if emulator else find_loader(args.loader)

    def load(ser):
        """The bitstream into SRAM, the port opened again: (ser, the time the load ended)."""
        if emulator:
            return ser, time.monotonic()
        ser.close()
        err = load_bitstream(loader, pack_fs)
        if err:
            raise RuntimeError(err)
        t0 = time.monotonic()
        return reopen_port(args.port, 115200), t0

    ser = vux_tool.open_port(args.port, baudrate=115200, timeout=0.1)
    if not emulator:
        neighbours = usb_hub_neighbours(ser.port)
        if neighbours:
            print(f"[WARN] USB devices share the board's hub ({', '.join(neighbours)}); output can be lost")
        mm_hint = vux_tool.modemmanager_hint(ser.port)
        if mm_hint:
            ser.close()
            print(f"[FAIL] {mm_hint}")
            return 1
    times: dict[str, float] = {}
    mem: dict[str, str] = {}
    pasted: dict[str, str] = {}
    failures = []
    t0 = time.monotonic()
    try:
        if not args.keep_card:
            # Whatever runs (Linux from an earlier run too): the first stage back, then its
            # second stage's prompt
            ser, _ = load(ser)
            vux_tool.enter_s2(ser, timeout=S2_TIMEOUT)
            put_files(ser, files, times)
            if emulator:
                # No bitstream to load: back to the first stage, which boots the card's second
                ser.write(b"reset\r")
                ser.flush()
                t0 = time.monotonic()
        if not emulator:
            ser, t0 = load(ser)
        failures = boot(ser, t0, image, dtb, times, sizes, mem)
        if emulator:
            # The CLI's time is not the host's (--speed 0 runs faster): VI_SPLIT_S there is a
            # longer gap than vi's escape wait
            print("[INFO] the emulator: vi's split steps sent in one write")
        failures += set_clock(ser, times, emulator)
        failures += vi(ser, times, split=not emulator)
        if emulator:
            # The CLI hands what reached its socket while the host descheduled it to the UART
            # back to back, past the 32-byte RX FIFO, and transfer v2 has no retry: the
            # emulator's are test_linux.py's test_vuxlink, on its own clock
            print("[INFO] the emulator: linux-put and linux-get are test_linux.py's")
        else:
            failures += link(ser, times)
        failures += cleanup(ser)
        failures += pastes(ser, pasted)
        rebooted = reboot(ser, image, times, emulator)
        failures += rebooted
        if rebooted:
            print("[INFO] the cut: skipped, the reboot failed")
        else:
            if emulator:
                print("[INFO] the emulator: the cut is the dirty bit written back and a reboot")
            ser, cut_failures = cut(ser, image, times, emulator, load)
            failures += cut_failures
    except Exception as e:  # the port gone too: the bitstream is still loaded and the times printed
        hint = vux_tool.garbled_hint(str(e))
        failures.append(f"{type(e).__name__}: {e}" + (f"\n       -> {hint}" if hint else ""))
    finally:
        try:
            ser.close()
        except Exception:
            pass
        if emulator:
            print("[INFO] the emulator: no bitstream to load")
        else:
            err = load_bitstream(loader, pack_fs)
            if err:
                print(f"[WARN] {err}: the board stays in Linux until the bitstream is loaded")
    for label, secs in times.items():
        print(f"[TIME] {label}: {secs:.1f} s")
    for name, value in mem.items():
        print(f"[MEM] {name}: {value}")
    for label, value in pasted.items():
        print(f"[PASTE] {label}: {value}")
    for f in failures:
        print(f"[FAIL] {f}")
    print("Linux on the board: " + ("FAILED" if failures else "PASSED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
