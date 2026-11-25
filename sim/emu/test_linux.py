# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""
noMMU Linux (make linux: linux_workspace/, the kernel with buildroot's busybox initramfs built
in) on the emulator's real profile, the SoC as synthesized (docs/agents/linux.md), booted two
ways: the kernel Image and the device tree loaded into the PSRAM (Soc.load_linux), and the
same files on a FAT32 card (vux_tool's mkfat, `\\VUX9K\\LINUX\\Image` and `vux9k.dtb`) that the
second stage, booted by the first from the card, loads and starts with `linux`, as on the
board. Each boots to busybox's shell on the console, then commands are typed at it
(sim/integration/linux_checks.py, which the board's scripts/hw_linux.py checks too).

On each boot, after the boot's commands: MicroPython from the card through its launcher
`python` (what it adds to MPY's run; linux_checks.MPY_COMMANDS: its modules, which the login
shell's profile extracted from the card's PYLIB.TAR, bc_clone_py's self-test, scripts on the
card, an LED, the heap's growth; then its REPL; then the launcher with no free block for MPY
but the one its own shell splits (MPY runs), and with none at all (MPY's exec fails, the shell
lives on)); after the other
commands: the card's sample scripts, vi driven by its keys
(linux_checks.VI_SESSIONS; the file then read from the card image), `reboot` back through the
first and second stage to a second boot from the card, on which the rest runs, and, last, a
paste at the shell, back to back (its dropped bytes recorded) and as vux_tool's monitor paces it (none).

A third boot (load_linux) has a card that waits before every block it reads, as a real card
does (test_card_with_read_waits). Another (load_linux) has a card of 32 KB clusters, as SD
cards are formatted (test_card_of_32_kb_clusters). Four more (load_linux) boot cards that were not cleanly
unmounted, which init has the card's fatcheck check first: one with only the dirty bit set, one
cut off in the middle of a write (taken from a running SoC), one with a cross-link
(test_card_check_*). Three more (load_linux) boot cards without PYLIB.TAR and
with it, twice: the profile extracts it at the first boot of a card and leaves it at the next
(test_pylib_extraction).

The cycles, retired instructions and the caches' hit rates to the prompt (for the card: the
second stage's load, `linux` typed to its [LINUX] line, and the kernel's boot from there) and
for each command are printed by test_record_measurements. The board's test is scripts/hw_linux.py
(make test-hw-linux), which test_board_script_on_the_emulator runs here against the CLI.
"""

import binascii
import datetime
import json
import math
import os
import random
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import NoReturn

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integration"))
import kprofile  # noqa: E402
import linux_checks  # noqa: E402
import s1_env  # noqa: E402
import test_fat_images  # noqa: E402
from vux9k import (  # noqa: E402
    CLK_HZ,
    REPO_ROOT,
    UART_BIT,
    EmuClock,
    EmuSerial,
    Meter,
    Soc,
    hit_rates,
    ms,
    new_soc,
    preload_firmware,
    press_button,
    send_paced,
    vux_tool,
    wait_for,
)

LINUX_DIR = os.path.join(REPO_ROOT, "build", "linux")
IMAGE = os.path.join(LINUX_DIR, "arch", "riscv", "boot", "Image")
# The same build's symbols, which name the PCs of test_sysmon's idle profile (kprofile)
SYSTEM_MAP = os.path.join(LINUX_DIR, "System.map")
DTB = os.path.join(LINUX_DIR, "vux9k.dtb")
# make linux-dist's tree of the same build, which scripts/hw_linux.py takes
LINUX_DIST = os.path.join(REPO_ROOT, "build", "linux-dist")
EMU = os.environ.get("VUX9K_EMU_BIN") or os.path.join(REPO_ROOT, "build", "emu", "target", "release", "vux9k-emu")
PROMPT = linux_checks.PROMPT.encode()
# The prompt once the shell has left its home on the card (cd /: before the card's umount)
PROMPT_AT_ROOT = linux_checks.PROMPT_AT_ROOT
# Upper bounds, not measurements (test_record_measurements prints those): the boot to the
# prompt took ~224M cycles and a command that executes busybox ~15M (2026-11-01); the second
# stage reads the 3.2 MB Image at ~70 cycles a byte, ~230M (2026-11-07)
BOOT_CYCLES = 10_000_000_000
COMMAND_CYCLES = 2_000_000_000
LOAD_CYCLES = 3_000_000_000
# The card: 8 MB, room for the Image, the device tree, the second stage and the programs for
# the card
CARD_SECTORS = 16384
# Wall-clock seconds for scripts/hw_linux.py on the emulator's CLI (with MicroPython's ~0.5 MB
# put and its commands)
BOARD_SCRIPT_TIMEOUT_S = 1800
# test_board_script_with_emulator_stalls: how long the emulator stays stopped at most on a
# write while hw_linux.py types a line (8 bytes every 20 ms: a line of up to ~80 bytes reaches
# the UART in one go), at most how many times, its own bound (the commands' and probes' ~3,300
# bytes, a stop on every chunk the line's end isn't in: ~350 x 0.2 s more), and the line of
# hw_linux.py's output at which the stops end (before vi: its keys and the paste go out by the
# host's clock, not by echo)
STALL_HOLD_S = 0.2
STALL_MAX = 5000
BOARD_SCRIPT_STALLED_TIMEOUT_S = BOARD_SCRIPT_TIMEOUT_S + 300
STALL_UNTIL = "[INFO] the emulator: vi's split steps"

MEASURED: dict[str, tuple[int, int, dict[str, int]]] = {}
# The memory table of each boot path (linux_checks.memory), read right after the boot
MEMORY: dict[str, dict[str, str]] = {}
# The CPU init's sysmon took over IDLE_S seconds of an idle shell, per boot path (%)
SYSMON_CPU: dict[str, float] = {}
IDLE_S = 10
# test_sysmon's profile of an idle shell (init's sysmon running), per boot path (IDLE_S seconds)
IDLE_PROFILE: dict[str, kprofile.Profile] = {}
# What test_page_cache_reclaim saw, per boot path
RECLAIM: dict[str, str] = {}
# What test_paste saw, per boot path and way of sending
PASTE: dict[str, str] = {}
# vuxlink's transfers (test_vuxlink): the speed, in emulated time
LINK: dict[str, str] = {}
# What test_pylib_extraction saw: each boot's cycles to the prompt, by its label
PYLIB_BOOTS: dict[str, int] = {}
# What the launcher python costs and what its tests saw (test_python,
# test_python_from_its_shells_block, test_python_without_a_block), per boot path
LAUNCHER: dict[str, str] = {}
# Per test: how many of its commands the kernel had to drop the page cache for (KERNEL_DROPPED)
KERNEL_DROPS: dict[str, int] = {}
# sysmon's reclaim (linux_workspace/userland/sysmon/src/lib.rs, BUSYBOX_ORDER, RECLAIM_EVERY):
# the order of the initramfs' busybox's exec (the board's test waits for it too), and every how
# many intervals it looks
BUSYBOX_ORDER = linux_checks.BUSYBOX_ORDER
RECLAIM_EVERY = linux_checks.SYSMON_RECLAIM_EVERY
# 2 x 1 MB from the card, other blocks than the commands' reads before (the spike, 2026-11-15:
# the largest free block order 5 after them, Cached ~1,100 kB)
# (as root: the block device is root's)
RECLAIM_READS = tuple(
    f"{linux_checks.ROOT} dd if=/dev/mmcblk0 of=/dev/null bs=4096 count=256 skip={s}" for s in (512, 768)
)
# The processes that hold the free blocks of BUSYBOX_ORDER and up that the reads left (each a
# copy of busybox, one such block), at most
RECLAIM_HOLDERS = 12
# What sysmon -v says of each drop
RECLAIM_DROPPED = "sysmon: dropped the page cache"
# The droppable page cache (kB) the reclaim's drop must find, at least: the reads' 2 MB leave
# far more on the LRU (inactive and active file pages ~1.7 MB in a dump of 2026-11-22: the
# block device's Buffers and the files' Cached), sysmon's own margin is 64 kB (-r)
RECLAIM_DROPPABLE_MIN = 128
# The rounds of reads and sleepers (test_page_cache_reclaim), at most: a round whose sleepers'
# execs got the reads' cache, down to less than RECLAIM_DROPPABLE_MIN, lets them go and reads
# again (the emulator, 2026-11-25, one build of 16: 7 sleepers, 40 kB of droppable cache left;
# the kernel's reclaim or patches/0008's drop, not told apart then: each round counts the latter)
RECLAIM_ROUNDS = 3
# The MPYs that hold free blocks of MPY_ORDER (test_python_from_its_shells_block: all but one;
# test_python_without_a_block: all), at most; MPY_HELD is what a holder prints once it runs,
# which its command line doesn't hold
MPY_HELD = "held"
MPY_HELD_HOLDER = "MPY -c \"import time; print('he' + 'ld'); time.sleep(600)\""
MPY_HOLDERS = 4
# The sleeping busyboxes that hold blocks, at most (test_python_from_its_shells_block: those that
# bring two order-7 units down to one and those started until one's exec splits the last;
# test_python_without_a_block: those in place of an MPY whose start took the last order-6
# block); then how long a killed holder's block takes to join its buddy again: at most
# MERGE_WAITS steps of MERGE_STEP_MS
SLEEP_HOLDER = "sleep 600"
SLEEP_HOLDERS = 12
MERGE_WAITS = 10
MERGE_STEP_MS = 200
# test_python's command, through the launcher and MPY itself
PYTHON_PROBE = 'python -c "print(1 + 1)"'
MPY_DIRECT_PROBE = 'MPY -c "print(1 + 1)"'
# The launcher's tests without a free block of MPY_ORDER: its look and choice on stderr, MPY's
# answer, the exit status (128 + SIGSEGV's 11 when the exec failed)
PYTHON_NO_LOOK = f'{linux_checks.PYTHON_DEBUG} python -c "print(6 * 7)"; echo status=$?'
STATUS_SEGV = "status=139"
# The launcher's own drop of the caches (through the setuid helper vuxctl, a small exec)
DROP_CACHES = "vuxctl drop 3"
# What MPY's exec without a block shows on the console (docs/agents/linux.md, "MicroPython"):
# the kernel's dumps, nommu's and binfmt_flat's lines, the shell's name of the signal
NO_BLOCK_SHOWN = ("page allocation failure", "Allocation of length", "Unable to allocate RAM", "SEGV")
# The kernel's line when an exec's (or a mmap's) private copy found no block and it dropped the
# page cache to try once more (patches/0008; docs/agents/linux.md, "MicroPython")
KERNEL_DROPPED = "dropped the page cache for a mapping of"
# The kernel's line for sysmon's write of 4 at its start, the one drop_caches line it prints
DROP_CACHES_QUIET = "): drop_caches: 4"
# What a sysmon that can't write drop_caches (the login user's) says, once
SYSMON_NO_DROP = "sysmon: cannot write /proc/sys/vm/drop_caches"
# How long a test waits for sysmon to give back a free block of BUSYBOX_ORDER (its interval is
# 1 s), in seconds
RECLAIM_WAIT_S = linux_checks.RECLAIM_WAIT_S
# The LEDs sysmon's bar has (led1-led4)
BAR = 0b011110
# The card of test_card_with_read_waits: FF bytes before each data block's token beyond the one
# the card always sends (sdcard::Faults::read_waits, one per block in turn), as a real card's
# N(AC). mmc_spi reads 16 bytes per SPI message while it looks for the token
# (linux_workspace/kernel/patches/0004-mmc-spi-token-search.patch). For a single block
# (CMD17) its first read starts at that one FF, so the token is that read's byte wait + 1;
# for a multiple block read (CMD18) mmc_spi's early_status byte has taken the FF, so it is
# byte wait, one byte earlier. As counted for CMD17: before its last (13), its last (14), the
# next read's first (15), the same at the second read's end (29-31) and the third's (46), and
# early in the first (0, 1, 7).
READ_WAITS = (13, 14, 15, 0, 1, 29, 30, 31, 46, 7)
# On that card, past the partition: REF_SECTORS of random data a dd copies through Linux to
# as many sectors after them, which the test compares with the original
REF_SECTORS = 512
# A card formatted as SD cards are, the board's too: 32 KB clusters (64 sectors), on 32 MB
LARGE_CLUSTER_SECTORS = 64
LARGE_CARD_SECTORS = 65536


@dataclass
class Booted:
    soc: Soc
    boot: str  # the console's output to the first prompt
    how: str  # the boot path, for the measurements' labels


def card_programs() -> dict[str, bytes]:
    """make linux-dist's programs for the card (VUX9K/LINUX/BIN/) and MicroPython's modules'
    archive (linux_checks.PYLIB_TAR) with its version (PYLIB_VER), as its MANIFEST.json lists
    them."""
    try:
        with open(os.path.join(LINUX_DIST, "MANIFEST.json")) as f:
            listed = json.load(f)["card_files"]
    except FileNotFoundError:
        return {}
    progs = {}
    for rel in listed:
        if rel.startswith("VUX9K/LINUX/BIN/") or rel in (linux_checks.PYLIB_TAR, linux_checks.PYLIB_VER):
            with open(os.path.join(LINUX_DIST, rel), "rb") as f:
                progs[rel] = f.read()
    return progs


def card(
    image: bytes, dtb: bytes, without: tuple[str, ...] = (), sectors: int = CARD_SECTORS, cluster_sectors: int = 1
) -> bytes:
    """The card both boot paths have in the socket (the kernel mounts it): the second stage,
    the Image and device tree where its `linux` looks for them, and the programs for the card
    (but those in without)."""
    files = {"VUX9K/STAGE2.BIN": s1_env.stage2(), "VUX9K/LINUX/Image": image, "VUX9K/LINUX/vux9k.dtb": dtb}
    progs = {k: v for k, v in card_programs().items() if k not in without}
    return vux_tool.build_fat32_image(files | progs, part_sectors=sectors, cluster_sectors=cluster_sectors)


def boot_direct(image: bytes, dtb: bytes, sd: bytes | None = None, how: str = "load_linux", **faults) -> Booted:
    """sd: the card (card()'s by default); faults: Soc.sd_insert's. The boot ROM holds the
    first stage, as on the board: reboot goes back to it (test_reboot)."""
    soc = new_soc()
    preload_firmware(soc)
    soc.sd_insert(card(image, dtb) if sd is None else sd, **faults)
    soc.load_linux(image, dtb)
    meter = Meter(soc, MEASURED)
    boot = wait_for(soc, PROMPT, timeout_cycles=BOOT_CYCLES)
    meter.done(f"{how}: start to the first prompt")
    return Booted(soc, boot, how)


def linux_at_s2(soc: Soc, image: bytes, dtb: bytes, how: str) -> str:
    """At the second stage's prompt: `linux` typed, the card's Image and device tree loaded
    and the kernel booted to the shell's prompt, both measured as how's; the console from the
    [LINUX] line's text on."""
    soc.run(50 * UART_BIT)
    mark = len(soc.uart_received())
    meter = Meter(soc, MEASURED)
    soc.uart_send(b"linux\r")
    out = wait_for(soc, b"[LINUX] ", timeout_cycles=LOAD_CYCLES, start=mark)
    meter.done(f"{how}: linux typed to [LINUX] (the load)")
    meter = Meter(soc, MEASURED)
    boot = wait_for(soc, PROMPT, timeout_cycles=BOOT_CYCLES, start=mark + len(out))
    meter.done(f"{how}: [LINUX] to the first prompt")
    line = boot.splitlines()[0]
    assert line == f"Image {len(image)} B, DTB {len(dtb)} B, starting at 0x80000000", line
    return boot


def boot_from_card(image: bytes, dtb: bytes) -> Booted:
    soc, _ = s1_env.boot_s2(image=card(image, dtb))
    return Booted(soc, linux_at_s2(soc, image, dtb, "stage2"), "stage2")


def linux_files() -> tuple[bytes, bytes]:
    """make linux's Image and device tree; skips without them or VUX9K_LINUX_TEST."""
    # Minutes of emulation: only make test-linux-emu runs it, not test-emu (pytest sim/emu)
    if not os.environ.get("VUX9K_LINUX_TEST"):
        pytest.skip("make test-linux-emu runs it (VUX9K_LINUX_TEST=1)")
    for path in (IMAGE, DTB):
        if not os.path.exists(path):
            pytest.skip(f"{path} missing (make linux)")
    with open(IMAGE, "rb") as image, open(DTB, "rb") as dtb:
        return image.read(), dtb.read()


@pytest.fixture(scope="module", params=[boot_direct, boot_from_card], ids=["load_linux", "stage2"])
def linux(request) -> Booted:
    return request.param(*linux_files())


def command(linux: Booted, line: str, prompt: str = linux_checks.PROMPT) -> str:
    """One command typed at the shell; what it prints up to the next prompt (prompt: it shows
    the working directory, so a cd changes it), from past the line's echo (the echo is not in
    it: a check of the echo reads soc.uart_received()). Measured from the first byte sent."""
    soc = linux.soc
    start = len(soc.uart_received())
    meter = Meter(soc, MEASURED)
    send_paced(soc, line.encode() + b"\n")
    out = wait_for(soc, prompt.encode(), timeout_cycles=COMMAND_CYCLES, start=start + len(line))
    meter.done(f"{linux.how}: command: {line}")
    return out


def test_boot_banner(linux):
    assert not linux_checks.missing(linux.boot, linux_checks.BOOT_LINES), linux.boot[-2000:]
    # A clean card: no check, nothing of it on the console (test_card_check_* for the others)
    assert not card_check_said(linux.boot), linux.boot[-2000:]


def build_sizes() -> dict[str, int]:
    """The Image's, the initramfs' and busybox's sizes in make linux-dist's MANIFEST.json."""
    try:
        with open(os.path.join(LINUX_DIST, "MANIFEST.json")) as f:
            return json.load(f).get("sizes", {})
    except FileNotFoundError:
        return {}


def test_memory(linux):
    """The memory the userland has after the boot, read with the shell's builtins (no exec):
    recorded for test_record_measurements, not held to a budget here."""
    meminfo, buddyinfo = (command(linux, line) for line in linux_checks.MEM_PROBES)
    MEMORY[linux.how] = linux_checks.memory(meminfo, buddyinfo, build_sizes())


@pytest.mark.parametrize("line", list(linux_checks.BASE_COMMANDS))
def test_command(linux, line):
    out = command(linux, line)
    assert not linux_checks.missing(out, linux_checks.BASE_COMMANDS[line]), out


def test_os_release_version(linux):
    """/etc/os-release's VERSION_ID and the motd's first line (board/post-build.sh) carry the
    version the build was made from: make linux-dist's git_describe, the same `git describe`
    the Makefile's linux-rootfs passes to buildroot."""
    try:
        with open(os.path.join(LINUX_DIST, "MANIFEST.json")) as f:
            describe = json.load(f)["git_describe"]
    except FileNotFoundError:
        # make test-linux-emu builds linux-dist first: there its absence is a failure
        if os.environ.get("VUX9K_LINUX_TEST"):
            pytest.fail(f"{LINUX_DIST}/MANIFEST.json missing (make test-linux-emu makes linux-dist first)")
        pytest.skip(f"{LINUX_DIST} missing (make linux-dist)")
    out = command(linux, linux_checks.OS_RELEASE)
    release = linux_checks.os_release(out)
    assert release.get("VERSION_ID") == describe, out
    assert release.get("PRETTY_NAME") == f"VUX9K Linux {describe}", out
    assert f"VUX9K Linux {describe} (" in linux.boot, linux.boot[-1000:]


# /proc/self/status read with the shell's builtins (echo collapses its tabs): the shell's own
# ids, without an exec
STATUS_PROBE = "exec 3</proc/self/status;while read l <&3;do echo $l;done;exec 3<&-"


def test_root_shell(linux):
    """root without a command (vuxctl, linux_workspace/userland/vuxctl/): a login shell as root
    in /root, its prompt linux_checks.ROOT_PROMPT (the profile's PS1 takes the user from USER,
    HOME /root shown as ~), whose /proc/self/status shows root in every id; exit gives the
    login user's shell back. The root shell is a second busybox beside the login shell: it
    waits for its block first."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for root's shell"
    try:
        out = command(linux, linux_checks.ROOT, linux_checks.ROOT_PROMPT)
        assert not any(e in out for e in EXEC_FAILED), out[-1500:]
        out = command(linux, STATUS_PROBE, linux_checks.ROOT_PROMPT)
        assert "Uid: 0 0 0 0" in out and "Gid: 0 0 0 0" in out, out
    finally:
        # Back to the login user's shell (were root's shell missing, this exit ends the login
        # shell, which init starts again: the same prompt)
        command(linux, "exit")
    out = command(linux, STATUS_PROBE)
    uid = linux_checks.USER_ID
    assert f"Uid: {uid} {uid} {uid} {uid}" in out, out


EXEC_FAILED = ("page allocation failure", "Unable to allocate RAM")


def count_kernel_drops(what: str, out: str) -> None:
    """Counts out's KERNEL_DROPPED lines under what (test_record_measurements prints them): an
    exec that passed only through patches/0008's drop is a pass, but one the history keeps."""
    KERNEL_DROPS[what] = KERNEL_DROPS.get(what, 0) + out.count(KERNEL_DROPPED)


# 1.5 MB read: more page cache than the free memory's largest blocks
READS = 6


def run_metered(linux: Booted, line: str) -> tuple[str, int]:
    """command(), and the cycles it took."""
    start = linux.soc.cycle
    out = command(linux, line)
    return out, linux.soc.cycle - start


def test_python(linux):
    """MicroPython's launcher python (linux_workspace/userland/scripts/python; docs/agents/
    linux.md, "MicroPython") right after the boot's commands: `python -c` prints MPY's answer,
    and what it adds to MPY's run, recorded for test_record_measurements: the launcher's run
    with MPY read from the card, then the next one, against MPY itself (when a
    free block of MPY_ORDER is left for it; without one the launcher's drop is what gives one
    back)."""
    order = linux_checks.MPY_ORDER
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for the launcher's shell"
    runs = {}
    for k in range(2):
        out, runs[k] = run_metered(linux, PYTHON_PROBE)
        assert not any(e in out for e in NO_BLOCK_SHOWN), out[-1500:]
        assert "2" in [o.strip() for o in out.splitlines()], out[-1500:]
    # The second from the page cache, unless the launcher found no block and dropped it
    seen = f"python {runs[0]:,} cycles (MPY's first exec, from the card), {runs[1]:,} (the next)"
    if free_large(linux, order):
        out, direct = run_metered(linux, MPY_DIRECT_PROBE)
        assert "2" in [o.strip() for o in out.splitlines()], out[-1500:]
        seen += f"; MPY itself {direct:,}: the launcher adds {runs[1] - direct:,} ({(runs[1] - direct) / CLK_HZ:.2f} s)"
    else:
        seen += f"; no free block of order {order} left for MPY itself"
    LAUNCHER[linux.how] = seen


@pytest.mark.parametrize("line", list(linux_checks.MPY_COMMANDS))
def test_mpy_command(linux, line):
    """MicroPython on the card (linux_checks.MPY_COMMANDS; docs/agents/linux.md,
    "MicroPython") through its launcher, right after the boot's commands: each command that runs
    it waits for a free block of BUSYBOX_ORDER first (wait_large), the launcher's shell's; the
    launcher finds MPY's. The LED script lights MPY_LED on the GPIO register."""
    if linux_checks.runs_mpy(line):
        assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for the launcher"
    out = command(linux, line)
    assert not any(e in out for e in EXEC_FAILED), out[:600]
    assert not linux_checks.missing(out, linux_checks.MPY_COMMANDS[line]), out[-1500:]
    assert not linux_checks.problems(line, out), out[-1500:]
    if line == f"{linux_checks.PYTHON} {linux_checks.MPY_LED_PY}":
        n = int(linux_checks.MPY_LED.removeprefix("led"))
        assert linux.soc.leds & (1 << n), hex(linux.soc.leds)


def test_mpy_repl(linux):
    """MicroPython's REPL: the launcher alone, MPY's banner and prompt, 1+1, and Ctrl-D back to
    the shell; on a failure Ctrl-C (and Ctrl-D once in the REPL) for the tests after this one."""
    soc = linux.soc
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for the launcher"
    repl_prompt = linux_checks.MPY_REPL_PROMPT.encode()
    in_repl = False
    try:
        start = len(soc.uart_received())
        meter = Meter(soc, MEASURED)
        send_paced(soc, f"{linux_checks.MPY_REPL}\n".encode())
        banner = wait_for(soc, repl_prompt, timeout_cycles=COMMAND_CYCLES, start=start)
        meter.done(f"{linux.how}: python to the REPL's prompt")
        in_repl = True
        assert linux_checks.MPY_VERSION in banner, banner[-1500:]
        start = len(soc.uart_received())
        send_paced(soc, f"{linux_checks.MPY_REPL_LINE}\r".encode())
        out = wait_for(soc, repl_prompt, timeout_cycles=COMMAND_CYCLES, start=start + len(linux_checks.MPY_REPL_LINE))
        assert linux_checks.MPY_REPL_OUT in [o.strip() for o in out.splitlines()], out
        start = len(soc.uart_received())
        send_paced(soc, linux_checks.MPY_REPL_EXIT.encode())
        wait_for(soc, PROMPT, timeout_cycles=COMMAND_CYCLES, start=start)
    except Exception:
        start = len(soc.uart_received())
        send_paced(soc, b"\x03" + (linux_checks.MPY_REPL_EXIT.encode() if in_repl else b""))
        wait_for(soc, PROMPT, timeout_cycles=COMMAND_CYCLES, start=start)
        raise


def kill_holders(linux: Booted, holders: list[int]) -> None:
    """Kills the background processes holding blocks; their exits free them."""
    if holders:
        command(linux, "kill " + " ".join(str(p) for p in holders))
        linux.soc.run(ms(1000))


def hold_mpy_block(linux: Booted, holders: list[int]) -> None:
    """One more MPY_HELD_HOLDER in the background, waited for until it runs (its exec reads MPY
    from the card when a drop has gone before it)."""
    mark = len(linux.soc.uart_received())
    holders.append(background(linux, MPY_HELD_HOLDER))
    wait_console(linux, MPY_HELD, mark)


def units(free: list[int], order: int = linux_checks.MPY_ORDER) -> int:
    """The free memory in blocks of order and above as blocks of order: an order-8 block is
    two."""
    return sum(n << (k - order) for k, n in enumerate(free) if k >= order)


class Holders:
    """The background processes a test starts to hold free blocks (MPYs and sleepers), with
    buddyinfo after each step for the failure's message (history). A holder's start that leaves
    more pages free than before (rises) is likely a drop of the page cache on the way (or
    kswapd's refill, or frees an RCU grace period held back): init's sysmon drops without a word
    (no -v, and its start's write of 4 quiets the kernel's drop_caches line). A lower bound: a
    drop smaller than the start's own allocations shows no rise."""

    def __init__(self, linux: Booted, key: str):
        self.linux = linux
        self.key = key
        self.mpys: list[int] = []
        self.sleepers: list[int] = []
        self.history: list[str] = []
        self.rises: list[str] = []
        self.started = 0
        self.pages = 0
        self.mark = len(linux.soc.uart_received())

    def look(self, label: str) -> list[int]:
        free = linux_checks.parse_buddyinfo(command(self.linux, linux_checks.MEM_PROBES[1]))
        self.history.append(f"{label}: {free}")
        self.pages = sum(n << k for k, n in enumerate(free))
        return free

    def look_after_start(self, label: str) -> list[int]:
        before = self.pages
        free = self.look(label)
        if self.pages > before:
            self.rises.append(f"{label}: {self.pages - before} pages")
        return free

    def types(self, label: str) -> dict[str, list[int]]:
        types = linux_checks.parse_pagetypeinfo(command(self.linux, linux_checks.PAGETYPEINFO_PROBE))
        self.history.append(f"{label}, pagetypeinfo: {types}")
        return types

    def fail(self, why: str) -> NoReturn:
        LAUNCHER[self.key] = why
        console = self.linux.soc.uart_received()[self.mark :].decode(errors="replace")
        kernel = [line.strip() for line in console.splitlines() if KERNEL_DROPPED in line]
        pytest.fail(
            f"{why}; buddyinfo after each step: " + "; ".join(self.history) + f"; free pages rose at a holder's"
            f" start (likely a drop): {self.rises}; the kernel's drops (patches/0008): {kernel}"
        )

    def mpy(self) -> list[int]:
        if len(self.mpys) == MPY_HOLDERS:
            self.fail(f"{MPY_HOLDERS} MPYs and another one wanted")
        hold_mpy_block(self.linux, self.mpys)
        return self.look_after_start(f"MPY {len(self.mpys)}")

    def sleeper(self) -> list[int]:
        if len(self.sleepers) == SLEEP_HOLDERS:
            self.fail(f"{SLEEP_HOLDERS} sleepers and another one wanted")
        self.sleepers.append(background(self.linux, SLEEP_HOLDER))
        self.started += 1
        return self.look_after_start(f"sleeper {self.started}")

    def kill(self, pid: int, label: str) -> list[int]:
        """Kills one holder and waits for its block to join a free block of MPY_ORDER again;
        buddyinfo then, the last look's if none came."""
        command(self.linux, f"kill {pid}")
        for holders in (self.mpys, self.sleepers):
            if pid in holders:
                holders.remove(pid)
        for k in range(1, MERGE_WAITS + 1):
            self.linux.soc.run(ms(MERGE_STEP_MS))
            free = self.look(f"{label} killed, {k * MERGE_STEP_MS} ms")
            if units(free):
                return free
        self.fail(f"{label}'s block never joined a free block of order {linux_checks.MPY_ORDER} again")

    def kill_all(self) -> None:
        kill_holders(self.linux, self.mpys + self.sleepers)


def test_python_from_its_shells_block(linux):
    """The launcher executes MPY when its look finds no free block of MPY_ORDER, and MPY gets
    the block the launcher's own shell split (docs/agents/linux.md, "MicroPython"): exec frees
    the shell's copy of busybox (setup_new_exec puts the old mm) before binfmt_flat allocates
    MPY's, and the copy joins its free buddy again. An exec's allocation is movable (patches/0007:
    noMMU's private copy with __GFP_MOVABLE), and the allocator takes the smallest free block on
    the movable lists before it falls back to another migratetype's (mm/page_alloc.c,
    `__rmqueue`; the fallback's claim then takes the largest such block first), so a busybox
    splits the order-7 block whenever no movable order-6 block is free, whatever buddyinfo shows
    of order 6 (an unmovable one left free is not taken while a larger block is).

    The state: one free block of MPY_ORDER, none above, and no movable one of BUSYBOX_ORDER.
    Counted in blocks of MPY_ORDER (units: an order-8 block is two), each holder's start splits
    at most one more block of MPY_ORDER and up than its exec takes: a pageblock is order 7
    (CONFIG_PAGE_BLOCK_MAX_ORDER), so an allocation that takes a block of order 7 and up leaves
    the rest on its own migratetype's lists, where the smallest that fits serves the start's
    next allocations, all of them smaller than order 7. An MPY (MPY_HELD_HOLDER, its exec a
    block of MPY_ORDER; its 64 KB heap, stack and libc's mmaps movable too, the same private
    copies) so takes one or two units, a sleeping busybox (SLEEP_HOLDER, its exec a block of
    BUSYBOX_ORDER) none or one. MPYs start while three units or more are free, so at least one
    is left; with two, sleepers, as an MPY's side allocations could split the second (the
    emulator, 2026-11-17: one MPY took both, no block of orders 4-6 was free for its heap); each
    sleeper takes a movable block of BUSYBOX_ORDER or splits one unit, whose other half is then
    such a block unless something else of its start takes it too (below). An MPY that leaves
    none all the same is killed, its blocks join again, and the rest of the way goes by sleepers
    alone, as it does past MPY_HOLDERS MPYs. Then, at one unit, sleepers start one at a time
    until one's exec takes that block (the movable lists had no block of BUSYBOX_ORDER left for
    it); that one is killed and its block joins its buddy again, so the movable lists have no
    free block of BUSYBOX_ORDER (checked in /proc/pagetypeinfo) and the next exec of busybox,
    the launcher's shell, splits the order-7 block the same way. Each kind of holder has its
    cap.

    With PYTHON_DEBUG=1 the launcher then shows a look without a free block of MPY_ORDER and
    its drop, and MPY still prints 42, with none of NO_BLOCK_SHOWN on the console and no
    KERNEL_DROPPED: the kernel's own drop and retry (patches/0008) would get MPY a block
    whether or not the shell's copy joined its buddy, which is what this test shows. A look that
    still finds the block (caches kept) means the state wasn't reached: a failure, not retried,
    as the state was checked just before. init's sysmon is left alone. Its reclaim drops when
    no free block of BUSYBOX_ORDER or above is left. The emulator, 2026-11-24: the free pages
    rose by ~220 during a sleeper's start, and after the last sleeper was killed a movable block
    of BUSYBOX_ORDER was free. That was a drop, presumably sysmon's (unconfirmed: it prints
    nothing; the test dropped nothing, and the kernel's KERNEL_DROPPED was not seen). What would
    have left no such block for it to trigger on is not seen either (perhaps the start's kernel
    stack or slab: with no free unmovable block, a fallback claims the largest movable one). So
    while a movable block of BUSYBOX_ORDER is free after the kill, one more sleeper holds it (the
    smallest movable fit) and the rounds go on; the sleepers' cap bounds them. A failure lists
    the starts at which the free pages rose, and the kernel's own drops. The holders are killed
    whatever happens, for the tests after this one."""
    soc = linux.soc
    order = linux_checks.MPY_ORDER
    h = Holders(linux, f"{linux.how}, shell's block")
    try:
        free = h.look("the start")
        h.types("the start")
        if units(free) == 0:
            command(linux, DROP_CACHES)
            # The dentries' and inodes' memory is freed after an RCU grace period
            soc.run(ms(100))
            free = h.look("the shell's drop")
        mpy_route = True
        # Down to one unit: each step starts a holder (or undoes an MPY, once)
        for _ in range(MPY_HOLDERS + SLEEP_HOLDERS + 2):
            left = units(free)
            if left == 1:
                break
            if left == 0:
                h.fail(f"no free block of order {order} left after {len(h.mpys)} MPYs and {len(h.sleepers)} sleepers")
            if left >= 3 and mpy_route and len(h.mpys) < MPY_HOLDERS:
                free = h.mpy()
                if units(free) == 0:
                    free = h.kill(h.mpys[-1], f"MPY {len(h.mpys)}, which left none,")
                    mpy_route = False
            else:
                free = h.sleeper()
        else:
            h.fail(
                f"still {units(free)} units of order {order} after {len(h.mpys)} MPYs and {len(h.sleepers)} sleepers"
            )
        held = len(h.sleepers)
        extra = 0
        for _ in range(SLEEP_HOLDERS):
            # Sleepers until one's exec splits it: the movable lists had no order-6 block for it
            while units(free):
                free = h.sleeper()
            free = h.kill(h.sleepers[-1], f"sleeper {h.started}")
            state = h.types("the state")
            movable = state.get("Movable", [])
            if len(movable) <= BUSYBOX_ORDER:
                h.fail("no Movable line in /proc/pagetypeinfo")
            if units(free) != 1:
                h.fail(f"not one free block of order {order} after sleeper {h.started} was killed")
            if not movable[BUSYBOX_ORDER]:
                break
            # A movable block of BUSYBOX_ORDER is free (after a drop on the way): a sleeper holds it
            extra += 1
            free = h.sleeper()
        else:
            h.fail(f"a movable block of order {BUSYBOX_ORDER} still free after {len(h.sleepers)} sleepers")
        mark = len(soc.uart_received())
        out = command(linux, PYTHON_NO_LOOK)
        console = soc.uart_received()[mark:].decode(errors="replace")
        saw = linux_checks.launcher_saw(out)
        LAUNCHER[h.key] = (
            f"{len(h.mpys)} MPYs and {held} + {len(h.sleepers) - held} sleepers holding blocks ({extra} of them"
            f" for a movable order-{BUSYBOX_ORDER} block left free, rises {h.rises}; sleeper {h.started}'s exec"
            f" split order {order}, killed), free before {free}, movable {movable},"
            f" reclaimable {state.get('Reclaimable', [])}, the launcher saw {saw}"
        )
        if linux_checks.PYTHON_KEPT in out:
            h.fail(
                f"the launcher's look still found a free block of order {order} (caches kept), saw {saw}: {out[-1500:]}"
            )
        ran = (
            saw
            and sum(saw[order:]) == 0
            and linux_checks.PYTHON_DROPPED in out
            and "42" in [o.strip() for o in out.splitlines()]
            and "status=0" in out
        )
        if not ran:
            # Where the free blocks are by migratetype now, for the history
            h.types("after the launcher")
            h.fail(f"MPY did not run from the shell's block, the launcher saw {saw}: {out[-1500:]}")
        assert not any(e in console for e in NO_BLOCK_SHOWN), console[-3000:]
        assert KERNEL_DROPPED not in console, f"MPY's block came from the kernel's drop: {console[-3000:]}"
    finally:
        h.kill_all()


def test_python_without_a_block(linux):
    """The launcher without a block for MPY anywhere (docs/agents/linux.md, "MicroPython"): it
    drops the caches and executes MPY all the same, and the exec fails past its point of no
    return, so the console shows the kernel's page allocation failure (once: patches/0008 drops
    the page cache and tries the mapping again first, and only the failed retry warns) and the
    shell MPY's process killed by SIGSEGV (STATUS_SEGV); the shell lives on. MPYs sleeping in the background
    (MPY_HELD_HOLDER, at most MPY_HOLDERS) hold the free blocks of MPY_ORDER and up, each its
    own; once none is left, the shell drops the caches as the launcher would (DROP_CACHES) and
    looks again, a holder more for a block that brings back. So the launcher's own drop finds
    only what was allocated after that, which can't make a block: every aligned block of
    MPY_ORDER pages held an allocated page at the last look (one with all of its pages free is
    a free block of its order), and those pages are the holders', the kernel's and the
    initramfs', none of them dropped; the launcher's own block of BUSYBOX_ORDER, freed by the
    exec, joins one only with free pages, so not into a free block of MPY_ORDER either.

    The launcher's shell needs a free block of BUSYBOX_ORDER, and the last MPY's side
    allocations (its heap, order 4, the smallest movable block that fits, or another type's
    largest) can take the last one, depending on the layout the tests before left
    (test_python_from_its_shells_block explains why a start splits at most one such block). If
    none is left, that MPY is killed (its blocks join again, the order-6 one included) and
    sleepers (SLEEP_HOLDER, at most SLEEP_HOLDERS) hold the rest instead: a busybox's exec
    takes a movable block of BUSYBOX_ORDER or splits a block of MPY_ORDER, whose other half
    is then a free block of BUSYBOX_ORDER, and its other allocations are smaller than that
    half. Each step is a holder or a drop, bounded. The holders are killed whatever happens,
    for the tests after this one."""
    soc = linux.soc
    order = linux_checks.MPY_ORDER
    h = Holders(linux, f"{linux.how}, no block")
    mpy_route = True
    try:
        free = h.look("the start")
        # A holder per free unit, a drop when none is left: at most a drop after each holder,
        # and the MPY a sleeper replaces once
        for _ in range(2 * (MPY_HOLDERS + SLEEP_HOLDERS) + 4):
            if units(free):
                free = h.mpy() if mpy_route else h.sleeper()
                continue
            command(linux, DROP_CACHES)
            # The dentries' and inodes' memory is freed after an RCU grace period
            soc.run(ms(100))
            free = h.look("drop")
            if units(free):
                continue
            if sum(free[BUSYBOX_ORDER:]):
                break
            if not mpy_route or not h.mpys:
                h.fail(f"no free block of order {BUSYBOX_ORDER} for the launcher")
            free = h.kill(h.mpys[-1], f"MPY {len(h.mpys)}, which took the last block of order {BUSYBOX_ORDER},")
            mpy_route = False
        else:
            h.fail(f"still free blocks of order {order} after {len(h.mpys)} MPYs and {len(h.sleepers)} sleepers")
        mark = len(soc.uart_received())
        out, cycles = run_metered(linux, PYTHON_NO_LOOK)
        console = soc.uart_received()[mark:].decode(errors="replace")
        assert linux_checks.PYTHON_DROPPED in out, out[-1500:]
        # The kernel dropped the page cache and tried once more first, and only the retry warned
        assert console.count("page allocation failure") == 1, console[-3000:]
        assert KERNEL_DROPPED in console.split("page allocation failure")[0], console[-3000:]
        assert STATUS_SEGV in out, out[-1500:]
        assert "42" not in [o.strip() for o in out.splitlines()], out[-1500:]
        # The shell lives on
        assert "alive" in [o.strip() for o in command(linux, "echo alive").splitlines()]
        LAUNCHER[h.key] = (
            f"{len(h.mpys)} MPYs and {len(h.sleepers)} sleepers holding the blocks; the launcher's run to MPY's"
            f" SIGSEGV {cycles:,} cycles ({cycles / CLK_HZ:.2f} s), {len(console):,} bytes on the console"
        )
    finally:
        h.kill_all()


def test_exec_after_card_reads(linux):
    """Busybox's exec after each of READS more 256 KB reads from the card (other blocks than
    BASE_COMMANDS' dd): the page cache they leave breaks the free memory's large blocks (noMMU
    has no compaction), and busybox must still find a block for its copy (docs/agents/linux.md,
    "Memory budget")."""
    for k in range(1, READS + 1):
        command(linux, f"{linux_checks.ROOT} dd if=/dev/mmcblk0 of=/dev/null bs=4096 count=64 skip={64 * k}")
        out = command(linux, "ls /")
        assert not any(e in out for e in EXEC_FAILED), f"after read {k}: {out[:300]}"
        count_kernel_drops(f"{linux.how}: exec after card reads", out)


@pytest.mark.parametrize("line", list(linux_checks.LED_COMMANDS))
def test_led_command(linux, line):
    out = command(linux, line)
    assert not linux_checks.missing(out, linux_checks.LED_COMMANDS[line]), out


def test_leds(linux):
    """The LEDs on the GPIO register (soc.leds: bit n = LED n) from the LED class: a value
    through brightness once the LED's trigger is gone, the timer trigger blinking it, the
    default triggers given back."""
    soc = linux.soc
    command(linux, "echo none > /sys/class/leds/led5/trigger")
    command(linux, "echo 1 > /sys/class/leds/led5/brightness")
    assert soc.leds & 0b100000, hex(soc.leds)
    command(linux, "echo 0 > /sys/class/leds/led5/brightness")
    assert soc.leds & 0b100000 == 0, hex(soc.leds)
    command(linux, "echo none > /sys/class/leds/led0/trigger")
    command(linux, "echo 0 > /sys/class/leds/led0/brightness")
    soc.run(ms(2000))
    assert soc.leds & 0b100001 == 0, "led0 or led5 changed without a trigger"
    # The timer trigger: 500 ms on, 500 ms off
    command(linux, "echo timer > /sys/class/leds/led0/trigger")
    seen = set()
    for _ in range(12):
        soc.run(ms(200))
        seen.add(soc.leds & 1)
    assert seen == {0, 1}, seen
    command(linux, "echo heartbeat > /sys/class/leds/led0/trigger")
    command(linux, "echo mmc0 > /sys/class/leds/led5/trigger")
    assert "[mmc0]" in command(linux, "cat /sys/class/leds/led5/trigger")


def free_large(linux: Booted, order: int = BUSYBOX_ORDER) -> int:
    """The free blocks of order (BUSYBOX_ORDER) and above, read with the shell's builtins."""
    orders = linux_checks.parse_buddyinfo(command(linux, linux_checks.MEM_PROBES[1]))
    assert orders, "no /proc/buddyinfo"
    return sum(orders[order:])


def wait_large(linux: Booted, order: int = BUSYBOX_ORDER) -> int:
    """Waits up to RECLAIM_WAIT_S of the guest's time for a free block of order (sysmon's
    reclaim gives one back): BUSYBOX_ORDER, which the next exec of busybox needs, or
    linux_checks.MPY_ORDER, MPY's; the count, 0 if none came."""
    for _ in range(RECLAIM_WAIT_S):
        n = free_large(linux, order)
        if n:
            return n
        linux.soc.run(ms(1000))
    return free_large(linux, order)


@pytest.mark.parametrize("line", list(linux_checks.TOOL_COMMANDS))
def test_tool_command(linux, line):
    """The text tools, the card's busyboxes (docs/agents/linux.md, "Text tools and vi"), after
    the card reads above: each exec finds its block, once sysmon has given back one of order 6
    (bbawk's and busybox's; wait_large)."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} before {line!r}"
    out = command(linux, line)
    assert not any(e in out for e in EXEC_FAILED), out[:600]
    count_kernel_drops(f"{linux.how}: text tools", out)
    assert not linux_checks.missing(out, linux_checks.TOOL_COMMANDS[line]), out


@pytest.mark.parametrize("line", list(linux_checks.PIPE_COMMANDS))
def test_pipe_command(linux, line):
    """The text tools' pipes (on test_tool_command's files), whose processes each hold a block
    at once, the { } one busybox's too (docs/agents/linux.md, "Text tools and vi")."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} before {line!r}"
    out = command(linux, line)
    assert not any(e in out for e in EXEC_FAILED), out[:600]
    count_kernel_drops(f"{linux.how}: pipes", out)
    # The lines without uniq -c's alignment
    got = [" ".join(o.split()) for o in out.splitlines()[1:]]
    assert all(w in got for w in linux_checks.PIPE_COMMANDS[line]), out


def wait_console(linux: Booted, token: str, start: int) -> str:
    """Runs until the console shows token after index start (a line init or a background
    process prints, not the shell's prompt)."""
    return wait_for(linux.soc, token.encode(), timeout_cycles=COMMAND_CYCLES, start=start)


def background(linux: Booted, line: str) -> int:
    """A command started in the background at the shell; its process id ($!)."""
    out = command(linux, f"{line} & echo bg=$!")
    m = re.search(r"bg=(\d+)", out)
    assert m, out
    return int(m.group(1))


def sysmon_pid(linux: Booted) -> int:
    out = command(linux, "ps")
    found = linux_checks.pids(out, linux_checks.SYSMON)
    assert len(found) == 1, (found, out)
    return found[0]


def test_sysmon(linux):
    """init's system monitor on the GPIO register's led1-led4 (soc.leds): its CPU over an idle
    shell, its bar under a busy loop of the shell's own (no exec), the button stepping its
    mode, started again after it is killed, then stopped (its LEDs dark) by SIGTERM and left
    so. Its lines are on the console. The idle window is also profiled (kprofile: the PC named
    by make linux's System.map) for test_record_measurements; the idle loop must be seen in it,
    or the map doesn't name this kernel's code."""
    soc = linux.soc
    pid = sysmon_pid(linux)
    symbols = kprofile.KernelSymbols(SYSTEM_MAP)
    ticks = linux_checks.cpu_ticks(command(linux, f"cat /proc/{pid}/stat"))
    prof = kprofile.profile(soc, symbols, IDLE_S * CLK_HZ)
    IDLE_PROFILE[linux.how] = prof
    assert prof.share(kprofile.IDLE) > 0.5, prof.report()
    ticks = linux_checks.cpu_ticks(command(linux, f"cat /proc/{pid}/stat")) - ticks
    SYSMON_CPU[linux.how] = ticks / IDLE_S  # 100 ticks a second (HZ 100): % of the CPU
    idle = soc.leds & BAR
    loop = background(linux, "while :; do :; done")
    soc.run(ms(3000))
    busy = soc.leds & BAR
    command(linux, f"kill {loop}")
    assert busy == BAR and idle != BAR, (hex(idle), hex(busy))

    # Held and released for longer than sysmon's 200 ms between reads of the button: a shorter
    # release between two presses is one press to it
    mark = len(soc.uart_received())
    press_button(soc, hold_ms=500, after_ms=500)
    wait_console(linux, "sysmon: mode mem", mark)
    press_button(soc, hold_ms=500, after_ms=500)
    wait_console(linux, "sysmon: mode load", mark)

    # Killed by a signal (as root: init's sysmon is root's): init starts it again, a new process
    mark = len(soc.uart_received())
    command(linux, f"{linux_checks.ROOT} kill -SEGV {pid}")
    wait_console(linux, f"init: {linux_checks.SYSMON_PATH} killed by signal 11", mark)
    wait_console(linux, "sysmon: mode cpu", mark)
    pid2 = sysmon_pid(linux)
    assert pid2 != pid
    # Stopped: its LEDs off, and init leaves it stopped
    mark = len(soc.uart_received())
    command(linux, f"{linux_checks.ROOT} kill {pid2}")
    wait_console(linux, f"init: {linux_checks.SYSMON_PATH} stopped", mark)
    assert soc.leds & BAR == 0, hex(soc.leds)
    soc.run(ms(6000))
    assert linux_checks.pids(command(linux, "ps"), linux_checks.SYSMON) == []
    # One again, as root (vuxctl), for the tests after this one: its reclaim of the page cache
    mark = len(soc.uart_received())
    command(linux, linux_checks.SYSMON_START)
    wait_console(linux, "sysmon: mode cpu", mark)
    sysmon_pid(linux)


def test_page_cache_reclaim(linux):
    """sysmon drops the page cache when the card's reads have left no free block of order 6
    (busybox's exec; noMMU has no compaction: docs/agents/linux.md, "Memory budget"), and gives
    one back. With no
    sysmon running (test_sysmon's last one stopped), 2 MB read from the card, and the free
    blocks of order 6 and up that are left taken by sleeping busyboxes (each dd and each sleep
    is an exec of busybox, which needs such a block itself: the reads can't leave none), none
    is free. A sysmon with -r 0 (no reclaim) drops nothing over two of its looks (its -v says
    every drop). A block may still come back meanwhile: the kernel reclaims page cache itself
    when the free pages fall below its watermarks (kswapd, and an allocation's direct reclaim;
    linux.md, "Memory budget"), so the blocks it frees are taken by more sleepers again before
    the next sysmon. The sleepers' execs can also get most of the reads' cache (the emulator,
    2026-11-25, one build of 16: 7 sleepers, 40 kB of droppable cache left; that reclaim or
    patches/0008's drop, not told apart then, the rounds count the latter): a round
    that leaves less than RECLAIM_DROPPABLE_MIN kills its sleepers and reads again, at most
    RECLAIM_ROUNDS rounds. Then the sysmon with the reclaim says it dropped the page cache,
    leaves at most a quarter of the droppable cache it found (what is left says the drop
    happened, as a block back alone can't), and a block is free again while the sleepers still
    hold theirs. The kernel printed one drop_caches line in
    all, init's sysmon's 4 at its start."""
    soc = linux.soc
    mark = len(soc.uart_received())
    command(linux, f"{linux_checks.ROOT} kill {sysmon_pid(linux)}")
    wait_console(linux, "sysmon: stopped", mark)
    holders: list[int] = []
    # From here on a failure still leaves the sleepers killed and a sysmon running, for the
    # tests after this one
    try:

        def take_large() -> None:
            while free_large(linux) and len(holders) < RECLAIM_HOLDERS:
                holders.append(background(linux, "sleep 600"))
            buddyinfo = command(linux, linux_checks.MEM_PROBES[1])
            left = sum(linux_checks.parse_buddyinfo(buddyinfo)[BUSYBOX_ORDER:])
            assert left == 0, f"{seen}, {len(holders)} sleepers (RECLAIM_HOLDERS {RECLAIM_HOLDERS}): {buddyinfo}"

        def droppable() -> tuple[int, str]:
            """The page cache a drop frees (kB), and its parts: the files' (Cached) and the block
            device's (Buffers: the reads' dd of /dev/mmcblk0), without the initramfs' ramfs
            pages (Unevictable) and the dirty ones (Dirty counts the device's too)."""
            m = linux_checks.parse_meminfo(command(linux, linux_checks.MEM_PROBES[0]))
            parts = ("Cached", "Buffers", "Unevictable", "Dirty", "Writeback")
            c, b, u, d, w = (m.get(k, 0) for k in parts)
            return c + b - u - d - w, " ".join(f"{k} {v}" for k, v in zip(parts, (c, b, u, d, w), strict=True))

        rounds: list[str] = []
        for n in range(1, RECLAIM_ROUNDS + 1):
            start = len(soc.uart_received())
            reads = 0
            for line in RECLAIM_READS:
                if not free_large(linux):
                    break
                assert "256+0 records in" in command(linux, line)
                reads += 1
            seen = f"{'; '.join(rounds + [''])}free blocks of order >= {BUSYBOX_ORDER}: {reads} reads"
            take_large()
            seen = RECLAIM[linux.how] = f"{seen}, {len(holders)} sleepers"
            # No reclaim: no drop
            mark = len(soc.uart_received())
            command(linux, f"{linux_checks.SYSMON_START} -r 0 -v -n {2 * RECLAIM_EVERY}")
            out = wait_console(linux, "sysmon: stopped", mark)
            assert RECLAIM_DROPPED not in out, out[-300:]
            # What the kernel's own reclaim brought back meanwhile, taken again
            before = len(holders)
            seen = RECLAIM[linux.how] = f"{seen}; free blocks after sysmon -r 0 {free_large(linux)}"
            take_large()
            seen = RECLAIM[linux.how] = f"{seen}, {len(holders) - before} more sleepers"
            # The reclaim needs page cache to drop: what is left after it says the drop happened,
            # as a block back alone can't
            cache, parts = droppable()
            if cache >= RECLAIM_DROPPABLE_MIN:
                break
            # The sleepers' execs got the reads' cache (the kernel's reclaim, or patches/0008's
            # drop: counted): let them go
            kernel = soc.uart_received()[start:].decode(errors="replace").count(KERNEL_DROPPED)
            rounds.append(
                f"{seen}: {cache} kB of droppable page cache ({parts}), {kernel} of the kernel's drops"
                f" (patches/0008), the sleepers killed"
            )
            if n == RECLAIM_ROUNDS:
                break
            if holders:
                command(linux, "kill " + " ".join(str(p) for p in holders))
            holders.clear()
            assert wait_large(linux), f"{seen}: no free block of order {BUSYBOX_ORDER} after the sleepers' kill"
        if cache < RECLAIM_DROPPABLE_MIN:
            raise AssertionError(
                f"{'; '.join(rounds)}: less than {RECLAIM_DROPPABLE_MIN} kB in each of {RECLAIM_ROUNDS}"
            )
        mark = len(soc.uart_received())
        command(linux, f"{linux_checks.SYSMON_START} -v -n {2 * RECLAIM_EVERY}")
        dropped = wait_console(linux, RECLAIM_DROPPED, mark)
        wait_console(linux, "sysmon: stopped", mark)
        after, (cache_after, parts_after) = free_large(linux), droppable()
        RECLAIM[linux.how] = seen = (
            f"{seen}, after sysmon's drop {after} (droppable {cache} kB: {parts} -> {cache_after} kB: {parts_after})"
        )
        assert cache_after * 4 <= cache, f"{seen}: {dropped[-300:]}"
        assert after > 0, f"{seen}: {dropped[-300:]}"
    finally:
        if holders:
            command(linux, "kill " + " ".join(str(p) for p in holders))
        # In place of init's, as root (vuxctl)
        command(linux, linux_checks.SYSMON_START)
    # Up to here every sysmon was root's (init's, vuxctl's): none could fail to write drop_caches.
    # test_user_sysmon_without_drop_caches, next, starts the login user's, which says it
    console = soc.uart_received().decode(errors="replace")
    lines = [ln for ln in console.splitlines() if "): drop_caches: " in ln]
    assert len(lines) == 1 and DROP_CACHES_QUIET in lines[0] and f"{linux_checks.SYSMON} (" in lines[0], lines
    assert SYSMON_NO_DROP not in console


def test_user_sysmon_without_drop_caches(linux):
    """A sysmon the login user starts with its reclaim on (no -r 0) can't write
    /proc/sys/vm/drop_caches (docs/agents/linux.md, "Users and root"): it says so once, at its
    start, and goes on with its bar past several of its looks, which try no more drops (no
    kernel drop_caches line). Stopped at the end (the user's own process); init's root sysmon,
    beside it all along, is the one left running."""
    soc = linux.soc
    root_pid = sysmon_pid(linux)
    mark = len(soc.uart_received())
    # -n: a cap, should the kill below not come
    pid = background(linux, f"sysmon -m mem -i 200 -v -n {20 * RECLAIM_EVERY}")
    try:
        wait_console(linux, SYSMON_NO_DROP, mark)
        # Intervals after the message, three looks' worth and more
        seen = mark
        for _ in range(4 * RECLAIM_EVERY):
            seen += len(wait_console(linux, "% bar ", seen))
        assert pid in linux_checks.pids(command(linux, "ps"), linux_checks.SYSMON)
    finally:
        stop = len(soc.uart_received())
        command(linux, f"kill {pid}")
    wait_console(linux, "sysmon: stopped", stop)
    after = soc.uart_received()[mark:].decode(errors="replace")
    assert after.count(SYSMON_NO_DROP) == 1, after[-1500:]
    assert "): drop_caches: " not in after, after[-1500:]
    assert linux_checks.pids(command(linux, "ps"), linux_checks.SYSMON) == [root_pid]


@pytest.mark.parametrize("line", list(linux_checks.SCRIPT_COMMANDS))
def test_script_command(linux, line):
    """The card's sample scripts (linux_checks.SCRIPT_COMMANDS): #!/bin/sh files on vfat,
    executable by the mode its mount gives every file, run by their names from the PATH."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} before {line!r}"
    out = command(linux, line)
    assert not any(e in out for e in EXEC_FAILED), out[:600]
    assert not linux_checks.missing(out, linux_checks.SCRIPT_COMMANDS[line]), out


def test_ledctl_modes(linux):
    """ledctl's sysmon modes: the running sysmon stopped (its line) before one starts in the
    mode, which then has the button (no `no button`; the button steps it on); `off` leaves
    none, its LEDs dark; `cpu` one again, for the tests after this one."""
    soc = linux.soc
    old = sysmon_pid(linux)
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for ledctl"
    mark = len(soc.uart_received())
    command(linux, "ledctl mem")
    console = wait_console(linux, "sysmon: mode mem", mark)
    assert "sysmon: stopped" in console and "sysmon: no button" not in console, console[-600:]
    assert sysmon_pid(linux) != old
    mark = len(soc.uart_received())
    press_button(soc, hold_ms=500, after_ms=500)
    wait_console(linux, "sysmon: mode load", mark)
    # Off: no sysmon to give back a large block, but each ledctl frees the one it took
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for ledctl"
    mark = len(soc.uart_received())
    command(linux, "ledctl off")
    wait_console(linux, "sysmon: stopped", mark)
    assert soc.leds & BAR == 0, hex(soc.leds)
    assert "sysmon: none" in command(linux, "ledctl")
    soc.run(ms(2000))
    assert soc.leds & BAR == 0, hex(soc.leds)
    mark = len(soc.uart_received())
    command(linux, "ledctl cpu")
    wait_console(linux, "sysmon: mode cpu", mark)
    sysmon_pid(linux)


def quiet(soc, seconds: float) -> None:
    """Runs until the console has printed nothing for `seconds` (vi idle, waiting for a key)."""
    need = int(seconds * CLK_HZ)
    end = soc.cycle + COMMAND_CYCLES
    n, since = len(soc.uart_received()), soc.cycle
    while soc.cycle - since < need:
        assert soc.cycle < end, "the console never went quiet"
        soc.run(ms(10))
        m = len(soc.uart_received())
        if m != n:
            n, since = m, soc.cycle


def vi_step(soc, step: str | tuple[str, ...]) -> None:
    """One of a ViSession's steps: its bytes back to back, a tuple's parts VI_SPLIT_S apart."""
    parts = (step,) if isinstance(step, str) else step
    t0 = soc.cycle
    for k, part in enumerate(parts):
        assert len(part) < 32, part  # the RX FIFO, which vi has emptied
        soc.uart_send(part.encode(), at=t0 + k * int(linux_checks.VI_SPLIT_S * CLK_HZ))
    soc.run(max(0, soc.uart_send_done - soc.cycle))


@pytest.mark.parametrize("session", linux_checks.VI_SESSIONS, ids=lambda s: s.name)
def test_vi(linux, session):
    """vi (the card's bbedit) on linux_checks.VI_FILE driven by a ViSession's keys (VI_CLEAR
    before the first): a new file typed and written, the file edited (search, dd, u), then
    the arrow key back to back and split VI_SPLIT_S apart against ESC alone before `[A`; cat
    shows the text each one leaves. test_card_after_linux reads the file from the card."""
    soc = linux.soc
    vi_file = linux_checks.VI_FILE
    if session is linux_checks.VI_SESSIONS[0]:
        assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for rm"
        command(linux, linux_checks.VI_CLEAR)
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for vi"
    dropped = soc.uart_rx_dropped
    start = len(soc.uart_received())
    meter = Meter(soc, MEASURED)
    send_paced(soc, f"vi {vi_file}\n".encode())
    wait_for(soc, session.ready.encode(), COMMAND_CYCLES, start)
    # The first one's exec reads bbedit from the card, the others' from the page cache
    meter.done(f"{linux.how}: vi {session.name}: to its screen")
    for step in session.steps:
        quiet(soc, linux_checks.VI_QUIET_S)
        mark = len(soc.uart_received())
        vi_step(soc, step)
    screen = wait_for(soc, PROMPT, COMMAND_CYCLES, mark)
    assert soc.uart_rx_dropped == dropped
    assert not any(e in screen for e in EXEC_FAILED), screen[:600]
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for cat"
    # command() starts past the echo, so the file's lines come first, then the prompt
    out = command(linux, f"cat {vi_file}")
    got = [ln.rstrip("\r") for ln in out.split("\n")]
    while got and not got[0]:
        got.pop(0)
    want = session.text.splitlines()
    assert got[: len(want)] == want and len(got) > len(want) and PROMPT.decode() in got[len(want)], out


def card_check_said(boot: str) -> bool:
    """Whether init's check of the card (or fatcheck) said anything during the boot."""
    return any(
        t in boot
        for t in (
            linux_checks.CARD_CHECKING,
            linux_checks.CARD_CHECK_RESULT,
            linux_checks.CARD_CHECK_NO_FATCHECK,
            linux_checks.FATCHECK_PREFIX,
        )
    )


def fat32_dirty(image: bytes) -> bool:
    """The dirty bit vfat sets in the boot sector of the card's first partition while it is
    mounted (FAT32's state byte at 0x41, FAT_STATE_DIRTY) and clears at the umount."""
    lba = int.from_bytes(image[0x1C6:0x1CA], "little")
    return bool(image[lba * 512 + 0x41] & 1)


def test_history(linux):
    """The shell's history (busybox's FEATURE_EDITING_HISTORY): the up arrow brings the last
    command back, and it is kept in the home on the card (~/.hush_history). Before test_paste,
    whose paste sent back to back overruns the RX FIFO on purpose (send_paced would see it)."""
    command(linux, "echo hist-one")
    out = command(linux, "\x1b[A")
    assert out.replace("\r\n", "\n").count("\nhist-one") == 1, out
    out = command(linux, f"cat {linux_checks.HOME}/.hush_history")
    assert "echo hist-one" in out, out


def test_vuxlink(linux, monkeypatch):
    """vux_tool's linux-put and linux-get with the card's vuxlink (docs/agents/linux.md,
    "vuxlink"), on the emulator's clock: files into the home and back, the same bytes (a block
    and a bit, exactly a block, one byte, none), one put over an existing file, none of the RX
    FIFO's bytes dropped at linux-put's pacing, a file that isn't there and a directory
    refused, a transfer whose CRC doesn't match leaving no file and no PATH.part, and the
    console the shell's again after each (its echo). Before test_paste, whose
    paste overruns the RX FIFO on purpose."""
    soc = linux.soc
    monkeypatch.setattr(vux_tool, "time", EmuClock(soc))
    ser = EmuSerial(soc, timeout=0.05)
    rng = random.Random(9)
    files = {
        "LINKA.BIN": rng.randbytes(1300),
        "LINKB.BIN": rng.randbytes(512),
        "LINKC.BIN": b"x",
        "LINKD.BIN": b"",
    }
    dropped = soc.uart_rx_dropped
    for name, data in files.items():
        t = soc.cycle
        ok = vux_tool.linux_put(ser, data, name)
        assert ok.endswith(f"{len(data)} bytes CRC {binascii.crc32(data) & 0xFFFFFFFF:08X}"), ok
        if len(data) > 1000:
            LINK[f"{linux.how}: linux-put"] = f"{len(data)} B in {(soc.cycle - t) / CLK_HZ:.1f} s"
    assert soc.uart_rx_dropped == dropped, "linux-put's pacing overran the RX FIFO"
    files["LINKA.BIN"] = rng.randbytes(700)
    vux_tool.linux_put(ser, files["LINKA.BIN"], "LINKA.BIN")
    for name, data in files.items():
        t = soc.cycle
        assert vux_tool.linux_get(ser, name) == data, name
        if len(data) > 600:
            LINK[f"{linux.how}: linux-get"] = f"{len(data)} B in {(soc.cycle - t) / CLK_HZ:.1f} s"
    with pytest.raises(vux_tool.LinkError, match="No such file"):
        vux_tool.linux_get(ser, "NOFILE.BIN")
    # A directory refused before the transfer; a transfer whose CRC doesn't match leaves
    # neither the file nor its .part
    with pytest.raises(vux_tool.LinkError, match="not a file"):
        vux_tool.linux_put(ser, b"abc", ".")
    vux_tool._vuxlink_start(ser, "recv", "LINKE.BIN")
    with pytest.raises(vux_tool.UploadError, match="CRC mismatch"):
        vux_tool.send_upload_v2(ser, b"abc" * 200, crc_override=1, pace=(16, 0.012))
    vux_tool._vuxlink_prompt(ser, 10.0)
    # The console the shell's again: its echo of the line (command() reads after it)
    mark = len(soc.uart_received())
    out = command(linux, "ls -a; echo link-echo")
    assert b"ls -a; echo link-echo" in soc.uart_received()[mark:], out
    assert "\nlink-echo" in out.replace("\r\n", "\n"), out
    assert ".part" not in out and "LINKE.BIN" not in out and all(name in out for name in files), out
    command(linux, "rm " + " ".join(files))


def test_linux_put_tree(linux, monkeypatch, tmp_path):
    """vux_tool's linux-put-tree with the card's vuxlink (list, sum): a small tree into the
    home, long names too; again with nothing sent; a file of the same size with other bytes
    and a new one sent, the rest not; the files read back with linux-get."""
    soc = linux.soc
    monkeypatch.setattr(vux_tool, "time", EmuClock(soc))
    ser = EmuSerial(soc, timeout=0.05)
    files = {"a.txt": b"aaa\n", "sub/Long Name.py": b"print(6 * 7)\n", "sub/deep/B.BIN": bytes(range(256))}
    # An empty file too: put-tree leaves those out on the card (S2's put can't make one), but
    # on Linux it is put (true >PATH) and its sum is that of nothing
    files["sub/EMPTY.TXT"] = b""
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    tree, empty = vux_tool.tree_files(str(tmp_path), "ptree", short_names=False)
    sent, same = vux_tool.put_tree(vux_tool.LinuxCard(ser, "ptree"), tree, empty)
    assert sorted(sent) == sorted(tree) and same == []
    sent, same = vux_tool.put_tree(vux_tool.LinuxCard(ser, "ptree"), tree, empty)
    assert sent == [] and sorted(same) == sorted(tree)
    tree["ptree/a.txt"] = b"AAA\n"
    tree["ptree/new.txt"] = b"new\n"
    sent, same = vux_tool.put_tree(vux_tool.LinuxCard(ser, "ptree"), tree, empty)
    assert sorted(sent) == ["ptree/a.txt", "ptree/new.txt"] and len(same) == 3
    for path, data in tree.items():
        if data:
            assert vux_tool.linux_get(ser, path) == data, path
    assert vux_tool.LinuxCard(ser, "ptree")._list()["ptree/sub"]["EMPTY.TXT"] == 0
    # A directory of more names than vuxlink's 1 KB of getdents64 holds, with a directory
    # among them: the walk reads it again after the one below used the buffer (its d_off)
    first, rest = " ".join(str(i) for i in range(1, 21)), " ".join(str(i) for i in range(21, 46))
    command(linux, f"mkdir ptree/many; for i in {first}; do true >ptree/many/file$i.txt; done")
    command(linux, "mkdir ptree/many/sub; true >ptree/many/sub/inner.txt")
    command(linux, f"for i in {rest}; do true >ptree/many/file$i.txt; done")
    listed = vux_tool.LinuxCard(ser, "ptree")._list()
    many = listed["ptree/many"]
    assert sorted(many) == sorted([f"file{i}.txt" for i in range(1, 46)] + ["sub"]), many
    assert listed["ptree/many/sub"] == {"inner.txt": 0} and many["sub"] is None
    out = command(linux, "vuxlink sum ptree/sub; vuxlink sum ptree/nofile; vuxlink list nodir")
    assert "[ERR]" in out and out.count("[NONE]") == 2, out
    command(linux, "rm -r ptree")


# The UART's RX takes a 32-byte FIFO, which liteuart drained on a poll timer: re-armed with
# jiffies + 1 from its callback, which the timer wheel rounds up a jiffy, so every 20 ms
# (HZ 100). A put at linux-put's pacing filled it in a normal window, and a late poll dropped
# a chunk's end (the board: 2 puts of 10 and 3 of 20 failed, 2026-11-21). 16 bytes every 6 ms is more than a 20 ms poll
# takes (three chunks a window) and far below what the interrupt does
FAST_PUT_PACE = (16, 6)


def test_uart_on_its_interrupt(linux, monkeypatch):
    """liteuart takes the RX FIFO on the UART's interrupt (MEIP, linux_workspace/kernel/patches'
    irqchip): its line in /proc/interrupts counts, and a linux-put paced faster than a poll
    every 20 ms could keep up with (FAST_PUT_PACE) arrives whole, none of the FIFO's bytes
    dropped."""
    soc = linux.soc
    monkeypatch.setattr(vux_tool, "time", EmuClock(soc))
    ser = EmuSerial(soc, timeout=0.05)
    # The interrupt first: on a polled UART the put would drop bytes, and send_paced refuses
    # a SoC that has dropped any, which would fail the tests after this one
    before = command(linux, "cat /proc/interrupts")
    first = linux_checks.interrupt_count(before, "liteuart")
    assert first is not None, before
    data = random.Random(10).randbytes(1300)
    dropped = soc.uart_rx_dropped
    chunk, gap_ms = FAST_PUT_PACE
    ok = vux_tool.linux_put(ser, data, "FAST.BIN", chunk=chunk, gap_ms=gap_ms)
    lost = soc.uart_rx_dropped - dropped
    after = command(linux, "cat /proc/interrupts")
    assert ok.endswith(f"{len(data)} bytes CRC {binascii.crc32(data) & 0xFFFFFFFF:08X}"), ok
    assert lost == 0, f"{lost} bytes dropped"
    count = linux_checks.interrupt_count(after, "liteuart")
    assert count is not None and count > first, (before, after)
    command(linux, "rm FAST.BIN")


def test_reboot(linux):
    """reboot at the shell: init stops every process, syncs and unmounts the card (vfat's
    dirty bit, set while it was mounted, clear again), and the kernel's syscon-reboot
    soft-resets the SoC (linux_workspace/dts/vux9k.dts): the first stage boots the card's
    second stage (linux_checks.REBOOT_LINES), whose `linux` boots the kernel again. Both boot
    paths come back through the stages (load_linux's ROM holds the first stage too). The
    tests after this one run on that second boot."""
    soc = linux.soc
    assert fat32_dirty(soc.sd_image()), "vfat's dirty bit is not set while the card is mounted"
    image, dtb = linux_files()
    start = len(soc.uart_received())
    meter = Meter(soc, MEASURED)
    send_paced(soc, f"{linux_checks.REBOOT_COMMAND}\n".encode())
    out = wait_for(soc, s1_env.S2_PROMPT, timeout_cycles=BOOT_CYCLES, start=start)
    meter.done(f"{linux.how}: reboot typed to the second stage's prompt")
    lost = linux_checks.missing(out, linux_checks.REBOOT_LINES)
    if lost:  # the whole console, not assert's shortened repr
        pytest.fail(f"missing {lost} after reboot:\n{out}")
    assert s1_env.BANNER in out and s1_env.S2_BANNER in out, out
    assert not fat32_dirty(soc.sd_image()), "the card's dirty bit is still set after init's umount"
    boot = linux_at_s2(soc, image, dtb, f"{linux.how}: after reboot")
    lost = linux_checks.missing(boot, linux_checks.BOOT_LINES)
    assert not lost, (lost, boot)
    # init unmounted the card: no check at the boot after it
    assert not card_check_said(boot), boot[-2000:]
    assert "hello-vux9k" in command(linux, "echo hello-vux9k")


def test_fatcheck_on_the_mounted_card(linux):
    """The card's fatcheck (linux_workspace/userland/fatcheck/) by its name on the PATH, as
    root (the block device is root's), with -n on the whole card while it is mounted: after a
    sync the card is what vfat has, so clean, with the dirty bit that the mount set; nothing
    written (-n opens the device read-only). Without -n it is refused (a repair opens the
    device O_EXCL, EBUSY while a partition is mounted): status 3, the dirty bit still set. Its
    exec is order 5 (the package's flthdr.sh)."""
    command(linux, "sync")
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for fatcheck's exec"
    out = command(linux, f"{linux_checks.ROOT} fatcheck -n /dev/mmcblk0; echo status=$?")
    assert not any(e in out for e in EXEC_FAILED), out
    assert "status=0" in out, out
    clean = [ln for ln in out.splitlines() if ln.startswith(linux_checks.FATCHECK_PREFIX + "clean")]
    assert clean and clean[0].rstrip().endswith(", dirty bit set"), out
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for fatcheck's exec"
    out = command(linux, f"{linux_checks.ROOT} fatcheck /dev/mmcblk0; echo status=$?")
    assert not any(e in out for e in EXEC_FAILED), out
    assert "status=3" in out and linux_checks.FATCHECK_BUSY in out, out
    # A repair would have cleared the dirty bit the mount set
    assert fat32_dirty(linux.soc.sd_image()), "fatcheck wrote the mounted card"


def umount_card(linux: Booted) -> None:
    """The card unmounted as CARD_CLEANUP does: the shell out of its home on the card (cd /,
    PROMPT_AT_ROOT after it), then root's umount, an exec of busybox after a wait for its
    block."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for umount's exec"
    command(linux, linux_checks.CARD_CD, PROMPT_AT_ROOT)
    out = command(linux, linux_checks.CARD_UMOUNT, PROMPT_AT_ROOT)
    assert not any(e in out for e in ("umount:", "vuxctl:", *EXEC_FAILED)), out


def test_card_after_linux(linux, tmp_path):
    """The card as Linux leaves it after the commands' write (linux_checks.SD_TEST_FILE), vi's
    (linux_checks.VI_FILE, its LF lines, read with mtools when the host has them) and an
    umount: fsck.fat finds nothing wrong (dosfstools, which CI's job has), and the first stage
    boots the second stage from it, which reads the file Linux wrote: the stages' FAT32 and
    Linux's vfat share the card. umount is an exec of busybox: it waits for its block (sysmon's
    reclaim) first (umount_card)."""
    umount_card(linux)
    # Unmounted indeed (linux_checks.MOUNTS_PROBE)
    mounts = command(linux, linux_checks.MOUNTS_PROBE, PROMPT_AT_ROOT)
    assert "/proc proc" in mounts and linux_checks.CARD_MOUNTED not in mounts, mounts
    image = linux.soc.sd_image()
    path = tmp_path / "card.img"
    path.write_bytes(image)
    if have_fsck():
        test_fat_images.fsck(str(path), str(tmp_path))
    # vi's file (test_vi) as its last session left it: LF lines, no CR
    vi_text = linux_checks.VI_SESSIONS[-1].text.encode()
    assert vi_text in image and vi_text.replace(b"\n", b"\r\n") not in image
    # mtools before FIXTURE_MTOOLS reads a FAT32 volume this small as FAT16
    if test_fat_images.MTOOLS_SMALL_FAT32:
        assert test_fat_images.mtype(str(path), linux_checks.VI_FILE.removeprefix("/mnt/sd/")) == vi_text
    soc, _ = s1_env.boot_s2(image=image)
    name = os.path.basename(linux_checks.SD_TEST_FILE)
    assert name in s1_env.s2_cmd(soc, "ls VUX9K")
    assert s1_env.s2_cmd(soc, f"cat VUX9K/{name}").strip() == "sd-write-ok"


def paste(linux: Booted, pacer: vux_tool.Pacer | None) -> tuple[int, int]:
    """linux_checks.PASTE_LINES at the shell, back to back at 115200 baud (pacer None) or as
    the monitor sends them (tools/vux_tool.py's Pacer, on the emulator's clock), then
    PASTE_DONE once they have reached the UART; the bytes the RX FIFO dropped meanwhile, and
    how many lines' output came through whole. The shell is in / (test_card_after_linux's
    umount before it): PROMPT_AT_ROOT."""
    soc = linux.soc
    data = "".join(f"{line}\n" for line in linux_checks.PASTE_LINES).encode()
    dropped = soc.uart_rx_dropped
    start = len(soc.uart_received())
    if pacer is None:
        soc.uart_send(data)
    else:
        pacer.push(data)
        for _ in range(4 * len(data)):  # a step cap: two turns a chunk
            wait = pacer.wait(soc.cycle / CLK_HZ)
            if wait is None:
                break
            if wait > 0:
                soc.run(max(1, math.ceil(wait * CLK_HZ)))
            else:
                soc.uart_send(pacer.pop(soc.cycle / CLK_HZ))
        assert pacer.wait(soc.cycle / CLK_HZ) is None, "the pacer kept bytes"
    soc.run(max(0, soc.uart_send_done - soc.cycle))
    soc.run(ms(20))  # the driver's next poll
    soc.uart_send(f"{linux_checks.PASTE_DONE}\n".encode())
    out = wait_for(soc, linux_checks.PASTE_DONE_OUT.encode(), COMMAND_CYCLES, start)
    wait_for(soc, PROMPT_AT_ROOT.encode(), COMMAND_CYCLES, start + len(out))
    return soc.uart_rx_dropped - dropped, sum(w in out for w in linux_checks.PASTE_WORDS)


def test_paste(linux):
    """A paste of 208 bytes at the shell (linux_checks.PASTE_LINES): back to back, the UART's
    32-byte RX FIFO fills while the kernel has interrupts off for longer than 32 bytes take
    (liteuart on its interrupt), so it may drop some: only recorded (test_record_measurements
    prints it; 0 and 1 of the 208 B on the two boot paths, 2026-11-21). Until patch 0006 the
    polled driver dropped 171-176, and the test wanted some dropped as its control; the
    emulator's count of dropped bytes is held by its own tests and the lockstep's uart_drop.
    As the monitor sends them (16 bytes, 20 ms apart), none, and every line's output. The last
    test on a boot: send_paced refuses a SoC that has dropped a byte."""
    n = len(linux_checks.PASTE_LINES)
    size = sum(len(line) + 1 for line in linux_checks.PASTE_LINES)
    dropped, whole = paste(linux, None)
    PASTE[f"{linux.how}: back to back"] = f"{dropped} of {size} B dropped, {whole} of {n} lines whole"
    dropped, whole = paste(linux, vux_tool.Pacer())
    PASTE[f"{linux.how}: monitor's pacing"] = f"{dropped} of {size} B dropped, {whole} of {n} lines whole"
    assert dropped == 0 and whole == n, PASTE


def test_card_of_32_kb_clusters():
    """A boot (load_linux) with a card of 32 KB clusters, as SD cards are formatted: vfat reads
    of a directory only the sectors a lookup or a listing scans
    (patches/0005-fat-no-dir-readahead.patch), so the boot's single-block reads (CMD17) are
    fewer than one cluster has sectors. Upstream's fat_dir_readahead read each directory's
    whole cluster when its first sector was read, one CMD17 a sector: 456 at the board's boot,
    ~10 s of it (docs/agents/linux.md, "The SD card"). The card's other tests use one-sector
    clusters, where that readahead never runs."""
    image, dtb = linux_files()
    sd = card(image, dtb, sectors=LARGE_CARD_SECTORS, cluster_sectors=LARGE_CLUSTER_SECTORS)
    # The partition's BPB (at LBA 2048) has the clusters asked for: with one sector the
    # readahead never ran, and the count below would pass without the patch
    assert sd[2048 * 512 + 13] == LARGE_CLUSTER_SECTORS, sd[2048 * 512 + 13]
    linux = boot_direct(image, dtb, sd=sd, how="32 KB clusters")
    assert not linux_checks.missing(linux.boot, linux_checks.BOOT_LINES), linux.boot[-2000:]
    reads = sum(1 for cmd, _ in linux.soc.sd_commands if cmd == 17)
    print(f"[INFO] 32 KB clusters: the boot's CMD17 reads {reads}")
    assert reads < LARGE_CLUSTER_SECTORS, reads
    out = command(linux, "ls /mnt/sd/VUX9K")
    assert not linux_checks.missing(out, linux_checks.BASE_COMMANDS["ls /mnt/sd/VUX9K"]), out


def test_card_with_read_waits():
    """A boot (load_linux) with a card that waits READ_WAITS before its blocks' tokens, and
    on it the first `ls` of a directory and exec of a program from the card (memprobe, then
    the card's bbawk), BASE_COMMANDS' 256 KB dd (their times are printed with the others), a
    write and sync, and a dd from REF_SECTORS of random data past the partition to the sectors
    after them, which then hold the same bytes: mmc_spi's token search finds every block's
    start, whatever the wait (its data CRC would refuse a block read from the wrong byte)."""
    image, dtb = linux_files()
    sd = card(image, dtb)
    src = len(sd) // 512
    assert src % 8 == 0, src  # dd's blocks of 4096 bytes
    ref = random.Random(0x5D).randbytes(REF_SECTORS * 512)
    # The destination's sectors too: the card's size (its CSD) holds them
    sd += ref + bytes(len(ref))
    linux = boot_direct(image, dtb, sd=sd, how="read waits", read_waits=list(READ_WAITS))
    assert not linux_checks.missing(linux.boot, linux_checks.BOOT_LINES), linux.boot[-2000:]
    for line in (
        "ls /mnt/sd/VUX9K",
        "/mnt/sd/VUX9K/LINUX/BIN/memprobe",
        f"{linux_checks.ROOT} dd if=/dev/mmcblk0 of=/dev/null bs=4096 count=64",
    ):
        out = command(linux, line)
        assert not linux_checks.missing(out, linux_checks.BASE_COMMANDS[line]), out

    def run(line: str) -> str:
        # An exec of busybox after the reads: it waits for its block first (sysmon's reclaim)
        assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} before {line!r}"
        out = command(linux, line)
        assert not any(e in out for e in EXEC_FAILED), out[:600]
        return out

    awk = "awk 'BEGIN{print 6*7, sqrt(2)}'"
    out = run(awk)
    assert not linux_checks.missing(out, linux_checks.TOOL_COMMANDS[awk]), out
    assert b"sd-write-ok\n" not in sd
    out = run(f"echo sd-write-ok > {linux_checks.SD_TEST_FILE}; sync")
    assert b"sd-write-ok\n" in linux.soc.sd_image(), out
    # A line shorter than the console's 80 columns with the prompt (linux_checks, TOOL_COMMANDS):
    # the device in a shell variable; as root, whose block device it is
    blocks = REF_SECTORS // 8
    command(linux, "d=/dev/mmcblk0")
    copy = f"{linux_checks.ROOT} dd if=$d of=$d bs=4096 count={blocks} skip={src // 8} seek={src // 8 + blocks}"
    assert len(copy) + len(linux_checks.PROMPT) < 80, copy
    out = run(copy)
    assert f"{blocks}+0 records out" in out, out
    run("sync")
    dst = (src + REF_SECTORS) * 512
    assert linux.soc.sd_image()[dst : dst + len(ref)] == ref, "the copy differs"


def pylib_version() -> str:
    """The version make linux-dist gave PYLIB.TAR (its MANIFEST.json)."""
    with open(os.path.join(LINUX_DIST, "MANIFEST.json")) as f:
        return json.load(f)["pylib_version"]


def test_pylib_extraction():
    """The login shell's profile and the card's pylib (docs/agents/linux.md, "MicroPython"),
    three boots (load_linux) to the prompt, each one's cycles recorded: a card without
    PYLIB.TAR and PYLIB.VER (pylib says nothing, the reference), a card with them (the first
    boot: extracted, the modules there with their long names) and that card again after an
    umount (the second: PYLIB.VER read and found the same as PYLIB/VERSION, nothing extracted,
    no exec). Then, at the second's shell, pylib sourced as the profile does: with the real
    PYLIB.TAR but another version in PYLIB.VER it extracts, finds the archive not of that
    version, says so and leaves no PYLIB/VERSION; with PYLIB.TAR no archive it says so and
    leaves none either; without PYLIB.VER it does nothing; the shell goes on. A linux-dist
    without PYLIB.TAR (a stale one) fails it: linux_files() has seen VUX9K_LINUX_TEST."""
    image, dtb = linux_files()
    assert linux_checks.PYLIB_TAR in card_programs(), (
        f"{linux_checks.PYLIB_TAR} not in make linux-dist's tree ({LINUX_DIST}): make linux-dist again"
    )
    version = pylib_version()
    modules = (*linux_checks.PYLIB_MODULES, "VERSION")
    labels = ("pylib: without PYLIB.TAR", "pylib: first boot, extracted", "pylib: second boot, left")

    def booted(sd: bytes, label: str) -> Booted:
        linux = boot_direct(image, dtb, sd=sd, how=label)
        PYLIB_BOOTS[label] = MEASURED[f"{label}: start to the first prompt"][0]
        assert not linux_checks.missing(linux.boot, linux_checks.BOOT_LINES), linux.boot[-2000:]
        return linux

    linux = booted(card(image, dtb, without=(linux_checks.PYLIB_TAR, linux_checks.PYLIB_VER)), labels[0])
    assert "pylib:" not in linux.boot, linux.boot[-1500:]
    assert "no-ver" in command(linux, "[ -e /run/pylib.ver ] || echo no-ver")

    linux = booted(card(image, dtb), labels[1])
    assert linux_checks.PYLIB_EXTRACTING in linux.boot, linux.boot[-1500:]
    assert linux_checks.PYLIB_EXTRACTED + version in linux.boot, linux.boot[-1500:]
    out = command(linux, f"ls {linux_checks.MPY_LIB}")
    assert not linux_checks.missing(out, modules), out
    umount_card(linux)

    linux = booted(linux.soc.sd_image(), labels[2])
    assert "pylib:" not in linux.boot, linux.boot[-1500:]
    # The profile's pylib ran: it read PYLIB.VER's version, the extracted one's
    out = command(linux, "read v </run/pylib.ver; echo v=$v")
    assert f"v={version}" in out, out
    out = command(linux, f"read v <{linux_checks.MPY_LIB}/VERSION; echo v=$v")
    assert f"v={version}" in out, out
    out = command(linux, f"ls {linux_checks.MPY_LIB}")
    assert not linux_checks.missing(out, modules), out

    pylib = ". /mnt/sd/VUX9K/LINUX/BIN/pylib; echo pylib-done"
    # The real archive, PYLIB.VER another version: extracted, its VERSION not PYLIB.VER's
    other = "0123456789abcdef"
    assert other != version
    command(linux, f"echo {other} > /mnt/sd/{linux_checks.PYLIB_VER}")
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for tar's exec"
    out = command(linux, pylib)
    assert linux_checks.PYLIB_EXTRACTING in out, out
    assert f"pylib: PYLIB.TAR is not version {other}" in out, out
    assert "pylib: PYLIB.TAR not extracted" in out and "pylib-done" in out, out
    out = command(linux, f"[ -e {linux_checks.MPY_LIB}/VERSION ] || echo no-version")
    assert "no-version" in out, out
    # No archive in PYLIB.TAR, PYLIB.VER the other version again (PYLIB/VERSION is gone, so
    # pylib extracts again whatever the step before left)
    command(linux, f"echo junk > /mnt/sd/{linux_checks.PYLIB_TAR}")
    command(linux, f"echo {other} > /mnt/sd/{linux_checks.PYLIB_VER}")
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for tar's exec"
    out = command(linux, pylib)
    assert linux_checks.PYLIB_EXTRACTING in out and "pylib: PYLIB.TAR not extracted" in out, out
    assert "pylib-done" in out, out
    out = command(linux, f"[ -e {linux_checks.MPY_LIB}/VERSION ] || echo no-version")
    assert "no-version" in out, out
    # Without PYLIB.VER: nothing, not even an exec
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for rm's exec"
    command(linux, f"rm /mnt/sd/{linux_checks.PYLIB_VER}")
    out = command(linux, pylib)
    assert "pylib:" not in out and "pylib-done" in out, out


def test_home_creation():
    """The login user's home on the card (linux_workspace/userland/init/init.c): two boots
    (load_linux). A card without it: init creates it with /etc/skel's files (linux_checks.
    HOME_CREATED), the shell starts there (PROMPT's ~), and the sample script runs from it. A
    line added to its .profile, the card unmounted (as CARD_CLEANUP does), the same card again:
    the home is kept (no HOME_CREATED) and the login shell reads its .profile."""
    image, dtb = linux_files()
    linux = boot_direct(image, dtb, how="home: created")
    assert linux_checks.HOME_CREATED in linux.boot, linux.boot[-1500:]
    assert not linux_checks.missing(linux.boot, linux_checks.BOOT_LINES), linux.boot[-2000:]
    out = command(linux, f"ls -a {linux_checks.HOME}")
    assert not linux_checks.missing(out, linux_checks.SKEL_FILES), out
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for the sample script"
    out = command(linux, linux_checks.HELLO)
    assert linux_checks.HELLO_OUT in out, out
    command(linux, f"echo 'echo {linux_checks.PROFILE_MARKER}' >>$HOME/.profile")
    umount_card(linux)

    linux = boot_direct(image, dtb, sd=linux.soc.sd_image(), how="home: kept")
    assert linux_checks.HOME_CREATED not in linux.boot, linux.boot[-1500:]
    # The marker's line itself, not the echo of the command that wrote it (another boot)
    assert f"\n{linux_checks.PROFILE_MARKER}" in linux.boot, linux.boot[-1500:]
    out = command(linux, "pwd")
    assert f"\n{linux_checks.HOME}" in out, out


# The host's clock in test_clock: a fixed date (2026-11-19 12:00:00 UTC) plus the emulated time
CLOCK_BASE = 1_763_553_600
# The time zone settime is given there (JST: vfat's time_offset=540, TZ=JST-9)
CLOCK_OFFSET_MIN = 540
CLOCK_ZONE = "JST"
# The one given before the power cut, without a name: init names it by its offset
CLOCK_UNNAMED_OFFSET_MIN = 330
CLOCK_UNNAMED_TZ = "<+0530>-5:30"
CLOCK_SLACK_S = linux_checks.CLOCK_SLACK_S


class HostClock(EmuClock):
    """vux_tool's clock for linux-time: CLOCK_BASE plus the emulated time."""

    def time(self) -> float:
        return CLOCK_BASE + super().time()


def board_time(linux: Booted) -> int:
    """The board's clock (UTC), by the card's date; waits for the block its exec needs."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for date's exec"
    out = command(linux, linux_checks.DATE_PROBE)
    when = linux_checks.parse_date(out)
    assert when is not None, out
    return when


def board_zone(linux: Booted) -> str:
    """The time zone's name the card's date shows (%Z: TZ's name, the board has no tzdata)."""
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for date's exec"
    out = command(linux, linux_checks.ZONE_PROBE)
    zone = linux_checks.parse_zone(out)
    assert zone, out
    return zone


def host_time(soc: Soc) -> int:
    return int(HostClock(soc).time())


def fat_entry_time(image: bytes, name83: bytes) -> datetime.datetime:
    """The write time FAT keeps in the 8.3 entry named name83 (11 bytes, as on disk): local
    time, in steps of 2 seconds."""
    at = image.find(name83)
    assert at >= 0 and at % 32 == 0, name83
    t = int.from_bytes(image[at + 22 : at + 24], "little")
    d = int.from_bytes(image[at + 24 : at + 26], "little")
    return datetime.datetime(1980 + (d >> 9), (d >> 5) & 15, d & 31, t >> 11, (t >> 5) & 63, (t & 31) * 2)


def test_clock(monkeypatch):
    """The clock kept on the card (docs/agents/linux.md, "Time"; three boots, load_linux). A
    card without VUX9K/LINUX/CLOCK: no line of it, the clock at 1970. vux_tool linux-time at
    the prompt (the host's clock HostClock, JST): settime sets the clock and writes the file
    with the zone's name, and says the offset applies from the next boot. A reboot (init saves
    the clock) and the second stage's linux: init sets the clock from the file plus mtime's
    count since the save (CLOCK_ADDED), mounts the card with time_offset, and the shell has TZ
    with the name (date's %Z); a file written then has the local time in its FAT entry. Then
    linux-time with an offset and no name, and a power cut (a new SoC, mtime from 0) with that
    card: the clock as settime last wrote it (CLOCK_AS_SAVED), the zone named by its offset."""
    image, dtb = linux_files()
    linux = boot_direct(image, dtb, how="clock: none")
    assert linux_checks.CLOCK_FROM_CARD not in linux.boot, linux.boot[-1500:]
    assert board_time(linux) < 86400 * 365
    soc = linux.soc
    monkeypatch.setattr(vux_tool, "time", HostClock(soc))
    out = vux_tool.linux_time(EmuSerial(soc, timeout=0.05), offset_min=CLOCK_OFFSET_MIN, zone=CLOCK_ZONE)
    assert out.startswith(linux_checks.SETTIME_OFFSET_NOTE + str(CLOCK_OFFSET_MIN)), out
    assert abs(board_time(linux) - host_time(soc)) <= CLOCK_SLACK_S
    saved = command(linux, f"cat {linux_checks.CLOCK_FILE}").replace("\r\n", "\n")
    m = re.search(rf"\n(\d+) {CLOCK_OFFSET_MIN} (\d+) {CLOCK_ZONE} *\n", saved)
    assert m and len(m.group(0)) == 1 + linux_checks.CLOCK_LEN, saved
    assert abs(int(m.group(1)) - host_time(soc)) <= CLOCK_SLACK_S + 5, saved
    assert "\nTZ=\n" in command(linux, "echo TZ=$TZ").replace("\r\n", "\n")

    # A reboot: the soft reset keeps mtime counting through the stages and the load; init
    # saves the clock on its way (after this)
    saved_at = host_time(soc)
    start = len(soc.uart_received())
    send_paced(soc, f"{linux_checks.REBOOT_COMMAND}\n".encode())
    wait_for(soc, s1_env.S2_PROMPT, timeout_cycles=BOOT_CYCLES, start=start)
    linux = Booted(soc, linux_at_s2(soc, image, dtb, "clock: after reboot"), "clock: after reboot")
    added = re.search(re.escape(linux_checks.CLOCK_ADDED) + r"(\d+)", linux.boot)
    assert added and int(added.group(1)) > 0, linux.boot[-1500:]
    assert abs(board_time(linux) - host_time(soc)) <= CLOCK_SLACK_S
    assert f"\nTZ={CLOCK_ZONE}-9\n" in command(linux, "echo TZ=$TZ").replace("\r\n", "\n")
    assert board_zone(linux) == linux_checks.zone_name(CLOCK_OFFSET_MIN, CLOCK_ZONE)
    # A name settime doesn't take (7 letters: uClibc would take the whole TZ as UTC; a digit):
    # the usage, and the file as it was
    before = command(linux, f"cat {linux_checks.CLOCK_FILE}")
    for bad in ("ABCDEFG", "J5T"):
        out = command(linux, f"settime {host_time(soc)} {CLOCK_OFFSET_MIN} {bad}")
        assert "usage:" in out, out
    assert command(linux, f"cat {linux_checks.CLOCK_FILE}") == before
    assert f",time_offset={CLOCK_OFFSET_MIN}," in command(linux, "cat /proc/mounts")
    command(linux, "echo t >/mnt/sd/VUX9K/TSTAMP.TXT; sync")
    written = host_time(soc)
    local = fat_entry_time(soc.sd_image(), b"TSTAMP  TXT")
    utc = local.replace(tzinfo=datetime.timezone(datetime.timedelta(minutes=CLOCK_OFFSET_MIN)))
    assert abs(utc.timestamp() - written) <= CLOCK_SLACK_S + 2, (local, written)
    # An offset without a name (vux_tool's --offset): the file's line has none
    out = vux_tool.linux_time(EmuSerial(soc, timeout=0.05), offset_min=CLOCK_UNNAMED_OFFSET_MIN)
    assert out.startswith(linux_checks.SETTIME_OFFSET_NOTE + str(CLOCK_UNNAMED_OFFSET_MIN)), out
    saved = command(linux, f"cat {linux_checks.CLOCK_FILE}").replace("\r\n", "\n")
    m = re.search(rf"\n\d+ {CLOCK_UNNAMED_OFFSET_MIN} \d+ *\n", saved)
    assert m and len(m.group(0)) == 1 + linux_checks.CLOCK_LEN, saved
    umount_card(linux)
    cut_at = host_time(soc)

    # A power cut: a new SoC, its mtime from 0, below the one saved. The clock comes back as
    # init saved it at the reboot (after saved_at, before the cut), and runs on from init's
    # restore, less than this SoC's time ago: the time from the save to the cut is lost
    linux = boot_direct(image, dtb, sd=soc.sd_image(), how="clock: power cut")
    assert linux_checks.CLOCK_AS_SAVED in linux.boot, linux.boot[-1500:]
    now = board_time(linux)
    since_start = linux.soc.cycle // CLK_HZ + 1
    assert saved_at - CLOCK_SLACK_S <= now <= cut_at + since_start, (saved_at, now, cut_at, since_start)
    assert f"\nTZ={CLOCK_UNNAMED_TZ}\n" in command(linux, "echo TZ=$TZ").replace("\r\n", "\n")
    assert f",time_offset={CLOCK_UNNAMED_OFFSET_MIN}," in command(linux, "cat /proc/mounts")
    assert board_zone(linux) == linux_checks.zone_name(CLOCK_UNNAMED_OFFSET_MIN) == "+0530"


def with_dirty_bit(image: bytes) -> bytes:
    """The card image with vfat's dirty bit set (fat32_dirty), as a card cut off while
    mounted has it."""
    at = int.from_bytes(image[0x1C6:0x1CA], "little") * 512 + 0x41
    return image[:at] + bytes([image[at] | 1]) + image[at + 1 :]


def card_check(boot: str) -> list[str]:
    """The boot's lines of init's check of the card: CARD_CHECKING, fatcheck's lines (the FAT's
    size first: FATCHECK_READING), the
    CARD_CHECK_RESULT line, in that order and before init's mount of the card (the check runs
    with the card unmounted, fatcheck from its copy in /run), the kernel's lines left out."""
    lines = [ln.rstrip("\r") for ln in linux_checks.without_kernel_lines(boot).split("\n")]
    assert linux_checks.CARD_CHECKING in lines, boot[-3000:]
    first = lines.index(linux_checks.CARD_CHECKING)
    last = next(k for k in range(first, len(lines)) if lines[k].startswith(linux_checks.CARD_CHECK_RESULT))
    mounted = lines.index(linux_checks.CARD_MOUNTED_LINE)
    assert first < last < mounted, boot[-3000:]
    checked = lines[first : last + 1]
    assert all(ln.startswith(linux_checks.FATCHECK_PREFIX) for ln in checked[1:-1]), checked
    assert len(checked) > 3, checked  # fatcheck's FAT size and outcome at least
    assert checked[1].startswith(linux_checks.FATCHECK_READING), checked
    assert checked[1].endswith(" KB of FAT"), checked
    return checked


def card_check_boot(sd: bytes, how: str) -> tuple[Booted, list[str]]:
    """A boot (load_linux) from card sd, its check's lines (card_check), and /run/fatcheck
    gone again."""
    image, dtb = linux_files()
    linux = boot_direct(image, dtb, sd=sd, how=how)
    assert not linux_checks.missing(linux.boot, linux_checks.BOOT_LINES), linux.boot[-2000:]
    checked = card_check(linux.boot)
    out = command(linux, f"[ -e {linux_checks.FATCHECK_PATH} ] || echo fatcheck-gone")
    assert "\nfatcheck-gone" in out.replace("\r\n", "\n"), out
    return linux, checked


def card_written_and_unmounted(linux: Booted) -> bytes:
    """A write to the card read back (it is mounted read-write), then the card unmounted
    (umount_card): the image after it."""
    name = "/mnt/sd/VUX9K/CHECKED.TXT"
    command(linux, f"echo card-rw-ok > {name}; sync")
    assert "\ncard-rw-ok" in command(linux, f"cat {name}").replace("\r\n", "\n")
    umount_card(linux)
    return linux.soc.sd_image()


def have_fsck() -> bool:
    """Whether the host has fsck.fat (dosfstools, which CI's linux job installs). Without it a
    run with VUX9K_REQUIRE_FAT_TOOLS=1 (make test-linux-emu, as test_fat_images' make test-fat)
    fails."""
    if shutil.which("fsck.fat"):
        return True
    if os.environ.get("VUX9K_REQUIRE_FAT_TOOLS") == "1":
        pytest.fail("VUX9K_REQUIRE_FAT_TOOLS=1 but fsck.fat not found (dosfstools)")
    return False


def fsck_clean(image: bytes, tmp_path, fsinfo_unknown: bool = False) -> None:
    """fsck.fat finds nothing wrong on the card image. Last in a test: without dosfstools the
    test is skipped here (have_fsck), after the rest of it ran, rather than passed without
    fsck.fat's verdict."""
    if not have_fsck():
        pytest.skip("fsck.fat not found (dosfstools): the card's state after the check unverified")
    path = tmp_path / "card.img"
    path.write_bytes(image)
    test_fat_images.fsck(str(path), str(tmp_path), fsinfo_unknown)


def test_card_check_of_a_dirty_bit(tmp_path):
    """A clean card with only vfat's dirty bit set, as a card cut off while mounted but with
    nothing in flight: init says it checks, fatcheck finds it clean and clears the bit, init
    says so, then mounts it read-write as usual and the shell starts. After a write and an
    umount the bit is clear: vfat clears it at the umount only where its mount found it clear
    (a mount of a dirty card leaves it set), so it was fatcheck's repair."""
    image, dtb = linux_files()
    linux, checked = card_check_boot(with_dirty_bit(card(image, dtb)), "card check: dirty bit")
    assert checked[-2].startswith(linux_checks.FATCHECK_PREFIX + "clean"), checked
    assert checked[-2].endswith(", dirty bit cleared"), checked
    assert checked[-1] == linux_checks.CARD_CHECK_CLEAN, checked
    sd = card_written_and_unmounted(linux)
    assert not fat32_dirty(sd), "the dirty bit is still set after the check and an umount"
    fsck_clean(sd, tmp_path)


# A write cut off on the card: the command, and when the cut comes (the first write command's
# (CMD24, CMD25) start after it, polled every CUT_STEP cycles, within COMMAND_CYCLES)
CUT_WRITE = "dd if=/dev/zero of=/mnt/sd/VUX9K/CUT.BIN bs=4096 count=64; sync"
CUT_STEP = 50_000
WRITE_CMDS = (24, 25)


def test_card_check_after_a_cut(tmp_path):
    """A card cut off at a write, as a bitstream load or a power cut does: Linux booted, a
    256 KB file written and synced, and the card's image taken as soon as the card has started
    on the sync's first write command, before that write is in the image. What vfat had written
    to the card before it is not pinned down here, so the image may well be a clean volume with
    the dirty bit set: fatcheck's outcome is printed and may be clean or repaired (a
    deterministic repair is test_card_check_of_lost_clusters'). A fresh SoC with that card:
    init checks it, the card is mounted read-write and written, and after an umount its dirty
    bit is clear and fsck.fat finds it clean."""
    image, dtb = linux_files()
    linux = boot_direct(image, dtb, how="card check: before the cut")
    soc = linux.soc
    assert wait_large(linux), f"no free block of order {BUSYBOX_ORDER} for dd's exec"
    writes = sum(c in WRITE_CMDS for c, _ in soc.sd_commands)
    send_paced(soc, CUT_WRITE.encode() + b"\n")
    end = soc.cycle + COMMAND_CYCLES
    while sum(c in WRITE_CMDS for c, _ in soc.sd_commands) == writes:
        assert soc.cycle < end, soc.uart_received()[-1500:]
        soc.run(CUT_STEP)
    cut = soc.sd_image()
    assert fat32_dirty(cut), "the card is mounted: its dirty bit must be set"
    linux, checked = card_check_boot(cut, "card check: after a cut")
    assert checked[-1] in (linux_checks.CARD_CHECK_CLEAN, linux_checks.CARD_CHECK_REPAIRED), checked
    print(f"card check after a cut: {checked[-2]}")
    sd = card_written_and_unmounted(linux)
    assert not fat32_dirty(sd), "the dirty bit is still set after the check and an umount"
    # fatcheck leaves FSInfo's next-free hint unknown; vfat's umount writes FSInfo again
    fsck_clean(sd, tmp_path, fsinfo_unknown=True)


# The lost chain's length in test_card_check_of_lost_clusters
LOST_CHAIN = 3


def test_card_check_of_lost_clusters(tmp_path):
    """A card with a chain of LOST_CHAIN clusters allocated in every FAT copy that no
    directory entry reaches (what a write cut off after its chain and before its entry leaves)
    and the dirty bit set: fatcheck names the lost clusters and frees them, init says
    repaired, the card is mounted read-write with the chain's entries free again on the card,
    the shell starts, a write works, and after an umount the dirty bit is clear and fsck.fat
    finds the card clean."""
    image, dtb = linux_files()
    v = test_fat_images.Volume(bytearray(with_dirty_bit(card(image, dtb))))
    # The volume's last clusters: the boot's own writes (init's home on this card) take free
    # clusters from the first on (fatcheck leaves FSInfo's next-free hint unknown), so these
    # stay as fatcheck left them
    boot = test_fat_images.PART_LBA * test_fat_images.SECTOR
    small, large = v.img[boot + 19 : boot + 21], v.img[boot + 32 : boot + 36]
    total = int.from_bytes(small, "little") or int.from_bytes(large, "little")
    clusters = (total - (v.data - boot) // test_fat_images.SECTOR) // v.img[boot + 13]
    lost = list(range(clusters + 2 - LOST_CHAIN, clusters + 2))
    assert [v.entry(c) for c in lost] == [0] * LOST_CHAIN, lost
    for c, after in zip(lost, [*lost[1:], 0x0FFFFFFF], strict=True):
        v.set(c, after)
    linux, checked = card_check_boot(bytes(v.img), "card check: lost clusters")
    for c in lost:
        assert f"{linux_checks.FATCHECK_PREFIX}lost cluster {c}" in checked, checked
    repaired = f"{linux_checks.FATCHECK_PREFIX}repaired, lost clusters freed: {LOST_CHAIN},"
    assert checked[-2].startswith(repaired), checked
    assert checked[-2].endswith(", dirty bit cleared"), checked
    assert checked[-1] == linux_checks.CARD_CHECK_REPAIRED, checked
    checked_card = test_fat_images.Volume(bytearray(linux.soc.sd_image()))
    assert [checked_card.entry(c) for c in lost] == [0] * LOST_CHAIN, lost
    sd = card_written_and_unmounted(linux)
    unmounted = test_fat_images.Volume(bytearray(sd))
    assert [unmounted.entry(c) for c in lost] == [0] * LOST_CHAIN, lost
    assert not fat32_dirty(sd), "the dirty bit is still set after the repair and an umount"
    fsck_clean(sd, tmp_path, fsinfo_unknown=True)


def test_card_check_of_a_cross_link():
    """A card whose STAGE2.BIN's chain runs into vux9k.dtb's last cluster (made here: the
    boot is load_linux's, which needs neither from the card) and with the dirty bit set:
    fatcheck reports the cross-link and repairs nothing, init says to run fsck.fat on a PC,
    and the boot goes on: the card is mounted read-write (vfat warns of the dirty bit), the
    shell starts, a write works, and after an umount the dirty bit is still set (vfat leaves
    it set on a card its mount found dirty), for the next boot to check again."""
    image, dtb = linux_files()
    sd = bytearray(with_dirty_bit(card(image, dtb)))
    v = test_fat_images.Volume(sd)
    v.set(v.chain(b"STAGE2  BIN")[0], v.chain(b"VUX9K   DTB")[-1])
    linux, checked = card_check_boot(bytes(v.img), "card check: cross-link")
    assert any("cross-linked cluster" in ln for ln in checked), checked
    assert checked[-2].startswith(linux_checks.FATCHECK_PREFIX + "problems: "), checked
    assert checked[-1] == linux_checks.CARD_CHECK_PROBLEMS, checked
    after = card_written_and_unmounted(linux)
    assert fat32_dirty(after), "the dirty bit of a card with problems was cleared"


def run_board_script(tmp_path, stall: bool = False) -> None:
    """scripts/hw_linux.py, the board's test, against the emulator's CLI at full speed
    (--speed 0; its times mean nothing then): a card with only the second stage, the
    kernel's files put on it in \\VUX9K\\LINUX\\, `reset` back to the first stage booting the
    second, `linux`, the boot lines and the commands. With stall, hw_linux.py talks to the CLI
    through stall_proxy, which stops the emulator while it types the commands."""
    if not os.environ.get("VUX9K_LINUX_TEST"):
        pytest.skip("make test-linux-emu runs it (VUX9K_LINUX_TEST=1)")
    if not os.path.exists(os.path.join(LINUX_DIST, "MANIFEST.json")):
        pytest.skip(f"{LINUX_DIST} missing (make linux-dist)")
    img = tmp_path / "sd.img"
    img.write_bytes(vux_tool.build_fat32_image({"VUX9K/STAGE2.BIN": s1_env.stage2()}, part_sectors=CARD_SECTORS))
    port = free_port()
    emu = subprocess.Popen(
        [EMU, "--tcp", str(port), "--sd", str(img), "--speed", "0"], cwd=REPO_ROOT, stderr=subprocess.PIPE, text=True
    )
    # The emulator's stderr read to its end in a thread (a full pipe would stop it)
    listening = threading.Event()
    log: list[str] = []

    def drain():
        assert emu.stderr
        for line in emu.stderr:
            log.append(line)
            if "waiting for a UART client" in line:
                listening.set()

    threading.Thread(target=drain, daemon=True).start()
    stalling = threading.Event()
    stalls = [0]
    timeout = BOARD_SCRIPT_STALLED_TIMEOUT_S if stall else BOARD_SCRIPT_TIMEOUT_S
    try:
        assert listening.wait(30), f"the emulator did not listen: {''.join(log)[-2000:]}"
        if stall:
            port = stall_proxy(port, emu.pid, stalling, stalls)
        script = subprocess.Popen(
            [
                sys.executable,
                "-u",  # its lines as it prints them: the stall's window follows them
                os.path.join(REPO_ROOT, "scripts", "hw_linux.py"),
                "--linux",
                LINUX_DIST,
                "--port",
                f"socket://127.0.0.1:{port}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out: list[str] = []
        err: list[str] = []

        def read_out():
            assert script.stdout
            for line in script.stdout:
                out.append(line)
                # From the boot's [LINUX] line to vi: the boot's commands and wait_large's probes
                if line.startswith("[LINUX] "):
                    stalling.set()
                elif line.startswith(STALL_UNTIL):
                    stalling.clear()

        def read_err():
            assert script.stderr
            err.extend(script.stderr)

        readers = [threading.Thread(target=f, daemon=True) for f in (read_out, read_err)]
        for t in readers:
            t.start()
        try:
            # The Image's put and boot, then the card's busyboxes (~0.7 MB more to put, and
            # each one's first exec from the card)
            script.wait(timeout=timeout)
        finally:
            script.kill()
            script.wait()
        for t in readers:
            t.join(10)
    finally:
        stalling.clear()
        try:
            os.kill(emu.pid, signal.SIGCONT)
        except ProcessLookupError:
            pass
        emu.kill()
        emu.wait()
    stdout = "".join(out)
    print(stdout[-3000:])
    if stall:
        print(f"[INFO] the emulator stopped {stalls[0]} times")
        assert stalls[0], f"the emulator was never stopped: {stdout[-3000:]}"
    assert script.returncode == 0, stdout[-3000:] + "".join(err)[-2000:]
    assert "[PUT] VUX9K/LINUX/Image: OK" in stdout and "Linux on the board: PASSED" in stdout


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stall_proxy(emu_port: int, pid: int, stalling: threading.Event, stalls: list[int]) -> int:
    """A TCP port between hw_linux.py and the CLI on emu_port, whose pid it stops: while
    stalling is set, the first write the host sends stops the emulator (SIGSTOP) until a line's
    end (LF) has passed on or STALL_HOLD_S have gone by (SIGCONT), as a busy host that
    deschedules the emulator would. What the host sent meanwhile waits in the socket, and the
    CLI then hands it to the UART back to back. stalls[0] counts the stops (at most
    STALL_MAX). Returns the port to connect to."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def serve():
        host, _ = listener.accept()
        listener.close()
        emu = socket.create_connection(("127.0.0.1", emu_port))

        def to_host():
            try:
                while data := emu.recv(4096):
                    host.sendall(data)
                host.shutdown(socket.SHUT_WR)
            except OSError:  # either side gone: the test's end
                pass

        threading.Thread(target=to_host, daemon=True).start()
        stopped = None  # when the emulator was stopped
        try:
            while True:
                wait = None if stopped is None else max(0.0, stopped + STALL_HOLD_S - time.monotonic())
                if not select.select([host], [], [], wait)[0]:
                    os.kill(pid, signal.SIGCONT)
                    stopped = None
                    continue
                data = host.recv(4096)
                if not data:
                    break
                if stopped is None and stalling.is_set() and stalls[0] < STALL_MAX:
                    os.kill(pid, signal.SIGSTOP)
                    stopped = time.monotonic()
                    stalls[0] += 1
                emu.sendall(data)
                if stopped is not None and b"\n" in data:
                    os.kill(pid, signal.SIGCONT)
                    stopped = None
            emu.shutdown(socket.SHUT_WR)
        except OSError:  # either side gone: the test's end, which sends SIGCONT itself
            pass
        finally:
            if stopped is not None:
                try:
                    os.kill(pid, signal.SIGCONT)
                except OSError:
                    pass

    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1]


def test_board_script_on_the_emulator(tmp_path):
    run_board_script(tmp_path)


def test_board_script_with_emulator_stalls(tmp_path):
    """The board's script as above, the emulator stopped while each command line is typed (up
    to its LF or STALL_HOLD_S), from the boot's commands to vi: what the host typed meanwhile
    then reaches the UART back to back, as on a busy CI host (a lost echo of a probe, CI run
    43701558484). The script must not depend on the emulator keeping up with its host's clock."""
    run_board_script(tmp_path, stall=True)


def printable(text: str) -> str:
    """text with its control characters as escapes, for a property's name and value
    (test_history's command is the up arrow, ESC [ A): a JUnit XML attribute can't hold them,
    and pytest writes them as they are."""
    return "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in text)


def test_record_measurements(record_property, capsys):
    """Asserts nothing about speed: prints what the tests above measured (run last)."""

    def record(name: str, value: str) -> None:
        record_property(printable(name), printable(value))

    measured = (MEASURED, MEMORY, SYSMON_CPU, IDLE_PROFILE, RECLAIM, PASTE, LINK, PYLIB_BOOTS, LAUNCHER, KERNEL_DROPS)
    if not any(measured):
        pytest.skip("nothing measured")
    with capsys.disabled():
        print(f"\nnoMMU Linux on the emulator (18 MHz: {CLK_HZ:,} cycles a second)")
        for label, (cycles, instret, stats) in MEASURED.items():
            cpi = cycles / max(instret, 1)
            secs = cycles / CLK_HZ
            print(
                f"  {label:<52} {cycles:>15,} cycles ({secs:6.1f} s) {instret:>13,} instret"
                f"  CPI {cpi:.1f}  {hit_rates(stats)}"
            )
            record(label, f"{cycles} cycles, {instret} instret, {hit_rates(stats)}")
        for how, pct in SYSMON_CPU.items():
            print(f"  {how}: sysmon's CPU over {IDLE_S} s of an idle shell: {pct:.1f}%")
            record(f"{how}: sysmon CPU", f"{pct:.1f}%")
        for how, prof in IDLE_PROFILE.items():
            print(f"  {how}: an idle shell over {IDLE_S} s: {prof.report(10)}")
            record(f"{how}: idle busy", f"{100 * prof.busy:.1f}%")
        for how, text in RECLAIM.items():
            print(f"  {how}: sysmon's reclaim: {text}")
            record(f"{how}: reclaim", text)
        for how, text in LAUNCHER.items():
            print(f"  {how}: the launcher python: {text}")
            record(f"{how}: python", text)
        for what, n in KERNEL_DROPS.items():
            print(f"  {what}: the kernel dropped the page cache for {n} mapping(s) (patches/0008)")
            record(f"{what}: kernel drops", str(n))
        for how, text in PASTE.items():
            print(f"  {how} paste: {text}")
            record(f"{how} paste", text)
        for how, text in LINK.items():
            print(f"  {how}: {text}")
            record(how, text)
        # What pylib adds to the boot: its extraction at a card's first boot, its look at
        # PYLIB.VER at the next ones, each against the boot without the archive
        ref = PYLIB_BOOTS.get("pylib: without PYLIB.TAR")
        for label, cycles in PYLIB_BOOTS.items():
            if ref is not None and cycles != ref:
                added = f"{(cycles - ref) / CLK_HZ:+.1f} s"
                print(f"  {label}: {added} to the prompt against the boot without PYLIB.TAR")
                record(f"{label}: added", added)
        for how, rows in MEMORY.items():
            print(f"\nnoMMU Linux memory after the boot ({how})")
            for name, value in rows.items():
                print(f"  {name:<28} {value}")
                record(f"{how}: memory: {name}", value)
