# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""What make linux's kernel must print on the console, shared by its emulator test
(sim/emu/test_linux.py) and its board test (scripts/hw_linux.py): the lines of its boot to
busybox's shell, and commands typed at the shell with what each must answer (one of them a
builtin, the others busybox or this tree's programs executed: FLAT, copied into RAM at each
exec)."""

import calendar
import re
from dataclasses import dataclass

# The login user (linux_workspace/userland/init/init.c's USER_NAME, USER_UID and USER_HOME,
# linux_workspace/buildroot/board/users.txt), whose shell init starts in its home on the card
USER = "dev"
USER_ID = 1000
HOME = f"/mnt/sd/home/{USER}"
# init's line when it creates the home (a card without one) with /etc/skel's files in it
# (post-build.sh): the login shell's .profile, read after /etc/profile, and a sample script
# (HELLO, which prints HELLO_OUT); PROFILE_MARKER, a line sim/emu/test_linux.py adds to it
HOME_CREATED = f"init: created {HOME}"
SKEL_FILES = (".profile", "hello.sh")
HELLO = "./hello.sh"
HELLO_OUT = f"Hello, {USER}! Your home is {HOME}, on the card."
PROFILE_MARKER = "home-profile-read"
# The login shell's prompt (/etc/profile's PS1, linux_workspace/buildroot/board/post-build.sh:
# user@host:dir, the home shown as ~, and $, # for root): the login user in its home. After a
# `cd /` (CARD_CLEANUP: the shell's working directory on the card would keep it busy) the
# directory is /: PROMPT_AT_ROOT. ROOT and its shell's prompt: vuxctl's root
# (linux_workspace/userland/vuxctl/), a command as root, or without one a login shell in /root
PROMPT = f"{USER}@vux9k:~$ "
PROMPT_AT_ROOT = f"{USER}@vux9k:/$ "
ROOT = "root"
ROOT_PROMPT = "root@vux9k:~# "
# A kernel message on the console: printk's timestamp (`[%5lu.%06lu] `) to the end of its line,
# which can start anywhere in what the shell prints, in the middle of a command line's echo too
# (random's `crng init done` at ~255 s of guest time, where the board's test on the emulator
# types its commands), so the pattern isn't anchored to a line's start. Only that form, so a
# command's own output (none of COMMANDS' prints a timestamp) is left alone
KERNEL_LINE = re.compile(r"\[ *\d+\.\d{6}\] [^\r\n]*\r?\n")
# The system monitor init starts (linux_workspace/userland/init/), its name in ps
SYSMON = "sysmon"
SYSMON_PATH = "/usr/sbin/sysmon"
# A file the commands write on the card
SD_TEST_FILE = "/mnt/sd/VUX9K/SDTEST.TXT"
# init's line once it has mounted the card
CARD_MOUNTED_LINE = "init: /dev/mmcblk0p1 mounted on /mnt/sd"
BOOT_LINES = (
    "Linux version 7.3",
    "clint: clint@20000000: timer running at 18000000 Hz",
    "printk: legacy console [liteuart0] enabled",
    "Run /init as init process",
    # This tree's init (linux_workspace/userland/init/)
    CARD_MOUNTED_LINE,
    "hush - the humble shell",
    # The login shell's profile: the motd (its first line the name and version, OS_RELEASE's;
    # no Memory line: reading /proc/meminfo with hush's read cost ~4.5M cycles at each start of
    # the shell, and the motd's Try: line names meminfo, and vuxhelp first)
    "VUX9K Linux ",
    "Try: vuxhelp, python, ",
)
# init's check of a card that was not cleanly unmounted (linux_workspace/userland/init/init.c's
# check_card, which runs the card's fatcheck, linux_workspace/userland/fatcheck/): its first
# line, then fatcheck's (FATCHECK_PREFIX, FATCHECK_READING first, the outcome last), then one of init's CARD_CHECK_*
# with the outcome; none of them on a clean card's boot. CARD_CHECK_RESULT starts each
CARD_CHECKING = "init: card not cleanly unmounted, checking"
CARD_CHECK_RESULT = "init: card check: "
CARD_CHECK_CLEAN = CARD_CHECK_RESULT + "clean"
CARD_CHECK_REPAIRED = CARD_CHECK_RESULT + "repaired"
CARD_CHECK_PROBLEMS = CARD_CHECK_RESULT + "problems, run fsck.fat on a PC"
CARD_CHECK_FAILED = CARD_CHECK_RESULT + "failed"
CARD_CHECK_NO_FATCHECK = "init: fatcheck not on the card"
# The clock kept on the card (linux_workspace/userland/common/vuxclock.h; docs/agents/linux.md,
# "Time"): settime's file, init's line when it set the clock from it at boot (then "+N", the
# seconds mtime counted since the save, a soft reset between, or CLOCK_AS_SAVED after a power
# cut or a bitstream load), settime's note when the offset is new
CLOCK_FILE = "/mnt/sd/VUX9K/LINUX/CLOCK"
# Its every write's length, the line padded with spaces (vuxclock.h: written in place)
CLOCK_LEN = 48
CLOCK_FROM_CARD = "init: clock from the card, "
CLOCK_ADDED = CLOCK_FROM_CARD + "+"
CLOCK_AS_SAVED = CLOCK_FROM_CARD + "as last saved"
SETTIME_OFFSET_NOTE = "settime: time zone offset "
# The board's clock in UTC by the card's date (bbfiles), and its time read from the output
DATE_PROBE = "date -u '+T=%Y-%m-%d %H:%M:%S'"
# The time zone's name date shows (%Z: TZ's name, init's from the card's CLOCK; the board has no
# tzdata), and its name read from the output (parse_zone)
ZONE_PROBE = "date '+Z=%Z'"
# How far the board's clock may be from the host's after linux-time (its line takes a few polls
# of the console to arrive)
CLOCK_SLACK_S = 3
FATCHECK_PREFIX = "fatcheck: "
# fatcheck's first line when the card's volume mounts: "reading N KB of FAT" (every copy's)
FATCHECK_READING = FATCHECK_PREFIX + "reading "
# fatcheck's outcome without -n on a device in use (a mounted card: its exclusive open's EBUSY)
FATCHECK_BUSY = " is in use (mounted?), not checked"
FATCHECK_PATH = "/run/fatcheck"
# The system's name and version (post-build.sh: VERSION_ID is `git describe`, make linux-dist's
# MANIFEST.json git_describe), read with busybox's cat; os_release parses it
OS_RELEASE = "cat /etc/os-release"
HOSTNAME = "vux9k"
# The setuid helper (linux_workspace/userland/vuxctl/) and its usage's first words; SYSMON_START
# stops every sysmon and starts one as root, as init does (vuxctl sysmon [ARGS])
VUXCTL = "vuxctl"
VUXCTL_USAGE = "usage: vuxctl drop "
SYSMON_START = f"{VUXCTL} sysmon"
# command -> what its output must contain: the shell and the card (BASE_COMMANDS), then the
# LEDs and sysmon (LED_COMMANDS), which sim/emu/test_linux.py runs with its own tests between
BASE_COMMANDS = {
    "echo hello-vux9k": ("hello-vux9k",),
    # The kernel's host name (CONFIG_DEFAULT_HOSTNAME) and buildroot's /etc/hostname, the latter
    # read with a builtin
    "uname -a": (f"Linux {HOSTNAME} 7.3.0",),
    "uname -n": (f"\n{HOSTNAME}",),
    "read h </etc/hostname; echo host=$h": (f"host={HOSTNAME}",),
    OS_RELEASE: ('NAME="VUX9K Linux"', "ID=vux9k", "VERSION_ID="),
    "ls /": ("bin", "dev", "proc", "sbin"),
    # /tmp: the initramfs' ramfs (noMMU has no tmpfs), everyone's with the sticky bit, which dev
    # may write
    "ls -ld /tmp; [ -w /tmp ] && echo tmp-ok": ("drwxrwxrwt", "tmp-ok"),
    "cat /proc/cpuinfo": ("rv32ima",),
    # No trimming of a private mapping's block (the kernel fragment's
    # CONFIG_NOMMU_INITIAL_TRIM_EXCESS=0; docs/agents/linux.md, "MicroPython"), read with a builtin
    "read t </proc/sys/vm/nr_trim_pages; echo trim=$t": ("trim=0",),
    # The SD card (mmc_spi on spi-vux9k-sd) and its MBR's FAT32 partition, which init mounts
    # (linux_workspace/userland/init/)
    "cat /proc/partitions": ("mmcblk0", "mmcblk0p1"),
    # init's mount options: the card's files the login user's, every one executable (fmask
    # 0022: the card's scripts, docs/agents/linux.md, "Text tools and vi"), long names in UTF-8
    "cat /proc/mounts": (
        "/dev/mmcblk0p1 /mnt/sd vfat ",
        f",uid={USER_ID},gid={USER_ID},fmask=0022,dmask=0022,",
        ",utf8,",
    ),
    # The card's programs (make linux-dist's VUX9K/LINUX/BIN/) are on the login shell's PATH,
    # after the initramfs': this tree's own program memprobe (linux_workspace/userland/memprobe/:
    # the largest free block allocated, with a copy of itself in RAM), on the card only, by its
    # name and its path
    "echo $PATH": ("/mnt/sd/VUX9K/LINUX/BIN",),
    # The rest of /etc/profile (linux_workspace/buildroot/board/post-build.sh) and init's
    # environment for the login user: its home on the card, where its shell starts (PROMPT's
    # ~), with what init copied from /etc/skel when it created it
    "echo $HOME $EDITOR $TERM": (f"{HOME} vi vt100",),
    "echo $USER $LOGNAME; pwd": (f"{USER} {USER}", f"\n{HOME}"),
    "ls -a $HOME": SKEL_FILES,
    # The shell and what it executes run as the login user in all ids, without supplementary
    # groups (busybox has no setuid bit: docs/agents/linux.md, "Users and root"; the kernel
    # ends the Groups line with a space after its list, so an empty one is a tab and a space,
    # LF or CR LF alike to missing()); root's command as root
    "cat /proc/self/status": (
        f"Uid:\t{USER_ID}\t{USER_ID}\t{USER_ID}\t{USER_ID}",
        f"Gid:\t{USER_ID}\t{USER_ID}\t{USER_ID}\t{USER_ID}",
        "Groups:\t \n",
    ),
    f"{ROOT} cat /proc/self/status": ("Uid:\t0\t0\t0\t0", "Gid:\t0\t0\t0\t0"),
    # What the login user may not do: drop the caches (vuxctl drop) or signal init (reboot);
    # signal 0 checks the permission without sending one
    "echo 1 >/proc/sys/vm/drop_caches": ("Permission denied",),
    "kill -0 1": ("can't kill pid 1",),
    "memprobe": ("memprobe: MemFree ", "), allocated"),
    # The setuid helper (linux_workspace/userland/vuxctl/): its usage without arguments
    VUXCTL: (VUXCTL_USAGE,),
    "ls /mnt/sd/VUX9K": ("LINUX", "STAGE2.BIN"),
    "/mnt/sd/VUX9K/LINUX/BIN/memprobe": ("memprobe: MemFree ", "), allocated"),
    # A write to the card, read back by another command (the first's echo holds its text)
    f"echo sd-write-ok > {SD_TEST_FILE}; sync": (),
    f"cat {SD_TEST_FILE}": ("sd-write-ok",),
    # The card's read speed (the command's time): 256 KB from the start of the card, as root
    # (the block device is root's)
    f"{ROOT} dd if=/dev/mmcblk0 of=/dev/null bs=4096 count=64": ("64+0 records in",),
}
# MicroPython on the card (docs/agents/linux.md, "MicroPython"), run by its launcher PYTHON (the
# card's script python, which executes MPY with its arguments): its modules extracted from the
# card's PYLIB_TAR into MPY_LIB by the login shell's profile (pylib, when PYLIB_VER, the
# archive's version, is not the one there), which also sets MICROPYPATH; MPY's own path without
# it (the login shell's unset, the profile's value exported again after); bc_clone_py's
# self-test from the card's .mpy; Python scripts on the card that the shell's echo writes (one
# line each: hush's here-documents would show their own prompt), the first with arguments (one
# with a space and quotes, through the launcher's "$@"), one writing an LED through the LED
# class (MPY_LED, its trigger given back after), one growing the heap (MPY_HEAP_BYTES of
# bytearrays, micropython.mem_info's `GC: total` every 8: heap_problems). Each exec of MPY
# copies it into a free block of order MPY_ORDER (~512 KB); the launcher drops the caches when
# its look finds none free and executes MPY all the same (its own block, freed by the exec, may
# make one), so without a block the kernel's allocation failure is what shows (MPY_UNWANTED).
# The launcher is a #!/bin/sh script, an exec of busybox (BUSYBOX_ORDER) first, which the tests
# wait for (runs_mpy); never in a subshell or a pipeline, whose busyboxes make the failure more
# likely. PYTHON_DEBUG=1 before it prints its look (PYTHON_SAW lines) and its choice
# (PYTHON_KEPT or PYTHON_DROPPED) on stderr. MPY's first exec reads ~0.5 MB from the card:
# MPY_TIMEOUT_S on the board
MPY_LIB = "/mnt/sd/VUX9K/LINUX/PYLIB"
PYLIB_TAR = "VUX9K/LINUX/PYLIB.TAR"
PYLIB_VER = "VUX9K/LINUX/PYLIB.VER"
PYLIB_MODULES = tuple(f"{m}.mpy" for m in ("bc_clone", "bc_eval", "bc_math", "bc_parser", "bc_selftest"))
# What the profile's pylib prints when it extracts PYLIB_TAR (nothing when it skips it)
PYLIB_EXTRACTING = "pylib: extracting PYLIB.TAR"
PYLIB_EXTRACTED = "pylib: PYLIB.TAR extracted, version "
MPY_VERSION = "MicroPython v1.29.0"
PYTHON = "python"
# The launcher's ORDER, its debug lines (PYTHON_DEBUG=1): the look's buddyinfo, one line per
# zone (`python: buddyinfo Normal n0 n1 ...`), and its choice (sim/emu/test_linux_checks.py
# holds them to the script)
MPY_ORDER = 7
PAGE_KB = 4
PYTHON_DEBUG = "PYTHON_DEBUG=1"
PYTHON_SAW = "python: buddyinfo "
PYTHON_KEPT = f"python: a free order-{MPY_ORDER} block, caches kept"
PYTHON_DROPPED = f"python: no free order-{MPY_ORDER} block, caches dropped"
MPY_TIMEOUT_S = 180
MPY_ARGS_PY, MPY_LED_PY, MPY_HEAP_PY = (f"/mnt/sd/{n}.PY" for n in ("ARGS", "LED", "HEAP"))
MPY_LED = "led5"
MPY_HEAP_BYTES = 200 * 1024
# The most the heap may grow by at a time: an order-5 block (vux9k_heap.c's VUX9K_SPLIT_MAX is
# that less malloc's page), so that it leaves the larger blocks to the execs
HEAP_STEP_MAX = 128 * 1024
# What no MPY command may print: MPY's errors, the kernel's failure to allocate its block
MPY_UNWANTED = ("Traceback", "[FAIL]", "MemoryError", "page allocation failure")


def echo_lines(path: str, lines: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """Commands that write lines into path with the shell's echo: the first truncates."""
    return {f'echo "{line}" {">" if k == 0 else ">>"} {path}': () for k, line in enumerate(lines)}


MPY_COMMANDS = {
    'python -c "import sys; print(sys.version)"': (MPY_VERSION,),
    "echo $MICROPYPATH": (MPY_LIB,),
    # The modules' long names, which mkfat and the stages can't write
    f"ls {MPY_LIB}": (*PYLIB_MODULES, "VERSION"),
    # The login shell's, not a subshell's: a subshell holds a second busybox, which makes MPY's
    # exec more likely to fail (docs/agents/linux.md, "MicroPython"); the profile's value back
    # after
    'unset MICROPYPATH; python -c "import sys; print(sys.path)"': (f"'{MPY_LIB}'",),
    f"export MICROPYPATH={MPY_LIB}": (),
    'python -c "import bc_selftest; bc_selftest.run()"': ("ALL BC SELF-TESTS PASSED",),
    **echo_lines(MPY_ARGS_PY, ("import sys", "print('args', sys.argv[1:], 6 * 7)")),
    f"python {MPY_ARGS_PY} x 'y \"z\"'": ("args ['x', 'y \"z\"'] 42",),
    **echo_lines(
        MPY_LED_PY,
        (
            f"L = '/sys/class/leds/{MPY_LED}/'",
            "def w(f, v):",
            " with open(L + f, 'w') as o: o.write(v)",
            "w('trigger','none'); w('brightness','1')",
            "b = open(L + 'brightness').read()",
            f"print('{MPY_LED}', b.strip())",
        ),
    ),
    f"python {MPY_LED_PY}": (f"{MPY_LED} 1",),
    f"echo mmc0 > /sys/class/leds/{MPY_LED}/trigger": (),
    **echo_lines(
        MPY_HEAP_PY,
        (
            "import micropython as m",
            "l = []",
            f"for i in range({MPY_HEAP_BYTES // 1024}):",
            " l.append(bytearray(1024))",
            " if i % 8 == 0: m.mem_info()",
            "m.mem_info()",
            "print('heap', len(l))",
        ),
    ),
    f"python {MPY_HEAP_PY}": (f"heap {MPY_HEAP_BYTES // 1024}",),
}
# The REPL after MPY_COMMANDS (sim/emu/test_linux.py's test_mpy_repl, hw_linux.py's mpy_repl):
# the launcher alone, MPY's banner and prompt, a line and its value, Ctrl-D back to the shell
MPY_REPL = PYTHON
MPY_REPL_PROMPT = ">>> "
MPY_REPL_LINE = "1+1"
MPY_REPL_OUT = "2"
MPY_REPL_EXIT = "\x04"


def runs_mpy(cmd: str) -> bool:
    """Whether the command executes MPY, itself or by its launcher PYTHON."""
    return not {"MPY", PYTHON}.isdisjoint(cmd.replace("(", " ").split())


def launcher_saw(out: str) -> list[int]:
    """The free blocks per order the launcher's look saw (its PYTHON_SAW lines, summed over the
    zones as parse_buddyinfo does); [] without them."""
    lines = [ln.split(PYTHON_SAW, 1)[1] for ln in out.splitlines() if PYTHON_SAW in ln]
    return parse_buddyinfo("\n".join(f"Node 0, zone {ln}" for ln in lines))


def heap_totals(out: str) -> list[int]:
    """micropython.mem_info()'s `GC: total: N` values, in order."""
    return [int(n) for n in re.findall(r"GC: total: (\d+),", out)]


def heap_problems(out: str) -> list[str]:
    """What is wrong with MPY_HEAP_PY's output: the heap must have grown to hold MPY_HEAP_BYTES,
    each time by at most HEAP_STEP_MAX."""
    totals = heap_totals(out)
    if len(totals) < 2:
        return [f"no micropython.mem_info() lines: {out[-300:]!r}"]
    steps = [b - a for a, b in zip(totals, totals[1:], strict=False) if b != a]
    problems = []
    if not steps or totals[-1] < MPY_HEAP_BYTES:
        problems.append(f"the heap did not grow to {MPY_HEAP_BYTES:,} B: {totals}")
    big = [s for s in steps if abs(s) > HEAP_STEP_MAX]
    if big:
        problems.append(f"the heap grew by more than {HEAP_STEP_MAX:,} B at a time: {steps}")
    return problems


def problems(cmd: str, out: str) -> list[str]:
    """What a command's output shows wrong beyond what it must contain (COMMANDS): MPY's
    tracebacks and failures (MPY_UNWANTED), the heap's growth (heap_problems)."""
    found = []
    if runs_mpy(cmd):
        found += [f"{cmd}: {u!r} in its output" for u in MPY_UNWANTED if u in out]
    if cmd == f"{PYTHON} {MPY_HEAP_PY}":
        found += [f"{cmd}: {p}" for p in heap_problems(out)]
    return found


LED_COMMANDS = {
    # The board's LEDs in the LED class (the device tree's gpio-leds on upstream's gpio-mmio),
    # led0 and led5 with the kernel's triggers, led1-led4 sysmon's
    "ls /sys/class/leds": tuple(f"led{n}" for n in range(6)),
    "cat /sys/class/leds/led0/trigger": ("[heartbeat]",),
    "cat /sys/class/leds/led5/trigger": ("[mmc0]",),
    # The system monitor (linux_workspace/userland/sysmon/), which init started at boot, and a
    # second one for two intervals: the first holds the button's line, so this one has none.
    # The login user's, so without its reclaim (-r 0): it can't write drop_caches
    "ps": (SYSMON,),
    "sysmon -m mem -i 200 -n 2 -v -r 0": (
        "sysmon: no button",
        "sysmon: mode mem",
        "sysmon: mem ",
        "% bar ",
        "sysmon: stopped",
    ),
}
# The text tools (docs/agents/linux.md, "Text tools and vi"): the card's busyboxes, each run by
# the link in the initramfs' /usr/bin that names an applet of it, on two files the shell's
# builtins write into TOOLS_DIR. One command at a time, no pipe: hush re-executes busybox for a
# pipe's builtins, and a pipe's processes each need a block at once. Each line stays short of
# the console's 80 columns with the prompt: a longer one wraps in the shell's line editor,
# which then echoes more than was typed.
TOOLS_DIR = "/mnt/sd/TOOLS"
TOOLS_A, TOOLS_B, TOOLS_SORTED, TOOLS_COPY = (f"{TOOLS_DIR}/{n}" for n in "ABSC")
TOOLS_TAR = f"{TOOLS_DIR}/T.TAR"
TOOL_COMMANDS = {
    f"rm -rf {TOOLS_DIR}; mkdir {TOOLS_DIR}": (),
    f"for w in pear apple pear fig; do echo $w >>{TOOLS_A}; done": (),
    f"for w in pear apple plum fig; do echo $w >>{TOOLS_B}; done": (),
    # bbgrep
    f"grep -n apple {TOOLS_A}": ("2:apple",),
    f"egrep -v 'pear|fig' {TOOLS_B}": ("apple", "plum"),
    # bbsed
    f"sed -n 's/^p\\(.*\\)/P-\\1/p' {TOOLS_B}": ("P-ear", "P-lum"),
    # bbsort: uniq counts the two pears only once sort has put them together
    f"sort {TOOLS_A} >{TOOLS_SORTED}; uniq -c {TOOLS_SORTED}": ("2 pear",),
    f"cut -c2-3 {TOOLS_B}": ("pp", "lu"),
    f"tr a-z A-Z <{TOOLS_B}": ("APPLE", "PLUM"),
    # bbawk (its libm too), bbcalc
    "awk 'BEGIN{print 6*7, sqrt(2)}'": ("42 1.41421",),
    "expr 6 '*' 7": ("42",),
    # The small dc runs -e SCRIPT (its other arguments are files)
    "dc -e '1234 5 * p'": ("6170",),
    # bbfiles: the card's files, the two files' difference
    "find /mnt/sd/VUX9K -name '*.BIN'": ("/mnt/sd/VUX9K/STAGE2.BIN",),
    f"diff {TOOLS_A} {TOOLS_B}": ("@@ -1,4 +1,4 @@", "-pear", "+plum"),
    f"cmp {TOOLS_A} {TOOLS_B}": ("differ:", "line 3"),
    "stty -a": ("speed ", " baud;"),
    # bbsort's date: its line, which only the output starts with T= (DATE_PROBE)
    DATE_PROBE: ("\nT=",),
    # bbtar: an archive of the two files made and one of them read back out of it
    f"tar -cf {TOOLS_TAR} -C {TOOLS_DIR} A B": (),
    f"tar -xOf {TOOLS_TAR} B": ("plum",),
    # bbedit: less is cat when its output is not a terminal (vi needs keys: not here)
    f"less {TOOLS_B} >{TOOLS_COPY}": (),
    f"cmp {TOOLS_B} {TOOLS_COPY}; echo cmp-$?": ("cmp-0",),
    # The initramfs' busybox (order 6) after all of them
    "ls /mnt/sd": ("TOOLS", "VUX9K"),
}
# Pipes of the text tools on TOOL_COMMANDS' files: one with the shell's syntax, whose { } hush
# runs in busybox executed again (order 6; docs/agents/linux.md, "Text tools and vi"), and one
# of the tools only. Each process holds its block at once, so they need the large free blocks
# that sysmon's reclaim of the page cache gives back after the card's reads (docs/agents/
# linux.md, "Memory budget"). uniq -c's counts are right-aligned: the lines end with these.
PIPE_COMMANDS = {
    "{ echo b; echo a; echo b; } | grep . | sort | uniq -c": ("1 a", "2 b"),
    f"grep . {TOOLS_A} | sort | uniq -c": ("1 apple", "1 fig", "2 pear"),
}
# The card's sample scripts (linux_workspace/userland/scripts/, package vux9k-scripts: #!/bin/sh
# in VUX9K/LINUX/BIN/, on the PATH), by their names. Each is the initramfs' busybox executed
# (order 6), meminfo then awk in its place. ledctl's modes (sysmon stopped and started again)
# print sysmon's lines after the prompt: sim/emu/test_linux.py's test_ledctl_modes.
SCRIPT_COMMANDS = {
    "ls -l /mnt/sd/VUX9K/LINUX/BIN/meminfo": ("-rwxr-xr-x ",),
    "meminfo": ("MemTotal ", "MemFree ", "free blocks (order:count) 0:", "largest free block: ", " kB (order "),
    "ledctl": ("led0: heartbeat", "led1: none", "led5: mmc0", "sysmon: "),
    "ledctl led0 timer; ledctl": ("led0: timer",),
    "ledctl 0 heartbeat; ledctl": ("led0: heartbeat",),
    "ledctl led9 timer": ("usage: ledctl ",),
    # pylib by hand (the profile sources it at the boot: MPY_COMMANDS' modules), with nothing to
    # extract again
    "pylib; echo pylib-$?": ("pylib-0",),
    # The distribution's one page (vuxhelp, a script: "help" is hush's builtin)
    "vuxhelp": ("VUX9K Linux: a shell on the board's UART", "vux_tool linux-time", "~/.hush_history"),
}
# What the board's scripts/hw_linux.py types, in this order; sim/emu/test_linux.py runs each
# part with its own tests between. MicroPython's right after the boot's, where the boot's free
# blocks of MPY_ORDER are (the launcher's drop gives one back only if the page cache is what
# split it)
COMMANDS = BASE_COMMANDS | MPY_COMMANDS | LED_COMMANDS | TOOL_COMMANDS | PIPE_COMMANDS | SCRIPT_COMMANDS
# The card's busyboxes and their applets (linux_workspace/userland/bbtools/<name>.config; the
# table in docs/agents/linux.md, "Text tools and vi"): the board's test times each one's first
# exec, the first of TOOL_COMMANDS that runs one of its applets (first_execs)
TOOL_BUSYBOXES = {
    "bbgrep": ("grep", "egrep"),
    "bbsed": ("sed",),
    "bbsort": ("sort", "uniq", "cut", "tr", "tail", "date"),
    "bbawk": ("awk",),
    "bbcalc": ("expr", "dc"),
    "bbfiles": ("find", "xargs", "diff", "cmp", "stty"),
    "bbtar": ("tar",),
    "bbedit": ("vi", "less"),
}
# The order of the initramfs' busybox's exec (docs/agents/linux.md, "Memory budget"), which
# sysmon's reclaim of the page cache keeps (its BUSYBOX_ORDER and RECLAIM_ORDER, -o's default;
# not MPY_ORDER, which the launcher looks for itself)
BUSYBOX_ORDER = 6
# sysmon's interval (its -i default, seconds) and every how many intervals its reclaim looks
# (linux_workspace/userland/sysmon/src/lib.rs: RECLAIM_EVERY; sim/emu/test_linux_checks.py
# holds these and the orders to it)
SYSMON_INTERVAL_S = 1
SYSMON_RECLAIM_EVERY = 3
# How long a test waits before an exec for sysmon's reclaim to give a free block back, in the
# guest's seconds: two of its looks (the next one, and one more for intervals a busy CPU
# stretches: sysmon sleeps its interval, then works) and RECLAIM_DROP_S for the drop (~1.1 s
# for ~600 kB of cache at 18 MHz), the freed pages reaching the free lists and the wait's 1 s
# between probes. scripts/hw_linux.py counts the guest's seconds by its /proc/uptime
# (UPTIME_PROBE), as on the emulator with its stops the host's clock runs ahead of the guest's,
# and gives up after RECLAIM_WAIT_WALL_S of the host's in any case
RECLAIM_DROP_S = 4
RECLAIM_WAIT_S = 2 * SYSMON_RECLAIM_EVERY * SYSMON_INTERVAL_S + RECLAIM_DROP_S
RECLAIM_WAIT_WALL_S = 120
UPTIME_PROBE = "read u i </proc/uptime; echo up=$u"


def parse_uptime(out: str) -> float | None:
    """UPTIME_PROBE's answer, the guest's uptime in seconds (not its echo's `$u`)."""
    m = re.search(r"up=(\d+\.\d+)", out)
    return float(m.group(1)) if m else None


def first_execs(commands) -> dict[str, str]:
    """{busybox on the card: the first of commands whose program is one of its applets}."""
    found: dict[str, str] = {}
    for cmd in commands:
        prog = cmd.split()[0]
        for bb, applets in TOOL_BUSYBOXES.items():
            if prog in applets and bb not in found:
                found[bb] = cmd
    return found


# vi (the card's bbedit: docs/agents/linux.md, "Text tools and vi") driven by its keys, for the
# emulator's test (sim/emu/test_linux.py) and the board's: VI_CLEAR first, then for each session
# `vi VI_FILE` at the shell, its status line awaited (ViSession.ready: vi has asked the
# terminal for its size, which a serial console can't give, waited VI_ASK_S for an answer and
# read the file; a key before that is lost), then its steps one at a time, then the prompt
# after its :wq, then `cat VI_FILE`, which shows the session's text. A step's bytes go back to
# back; before each step the console has been quiet for VI_QUIET_S, longer than busybox's wait
# for an escape sequence's next byte (VI_ESC_WAIT_S, libbb/read_key.c's poll of 50 ms): so an
# ESC that ends a step is the key ESC, and ESC [ A in a step the arrow up. A step that is a
# tuple sends its parts VI_SPLIT_S apart, as the monitor's pacing may split a key's sequence
# (tools/vux_tool.py, PASTE_GAP_MS): still one key. Each step is shorter than the UART's RX
# FIFO (32 bytes), which vi, idle, has emptied. vi writes LF only: Enter is CR in its raw
# mode, and it stores CR as LF.
VI_FILE = "/mnt/sd/VUX9K/VITEST.TXT"
VI_CLEAR = f"rm -f {VI_FILE}"
VI_ESC_WAIT_S = 0.05
VI_ASK_S = 0.1
VI_QUIET_S = 0.3
VI_SPLIT_S = 0.02
ESC = "\x1b"
UP = ESC + "[A"


@dataclass(frozen=True)
class ViSession:
    name: str
    steps: tuple[str | tuple[str, ...], ...]
    text: str  # VI_FILE afterwards

    # vi's status line in command mode: "- FILE LINE/LINES PERCENT%"
    ready = f"- {VI_FILE} "


VI_SESSIONS = (
    # A new file: insert, ESC, write and quit. No CR after the last line: vi's buffer of a new
    # file is one empty line already
    ViSession("new", ("ione\rtwo\rthree\rfour" + ESC, ":wq\r"), "one\ntwo\nthree\nfour\n"),
    # The file again: two lines deleted, each found by a search, the second deletion undone
    ViSession("edit", ("/two\r", "dd", "/four\r", "dd", "u", ":wq\r"), "one\nthree\nfour\n"),
    # The keys: G to the last line, the arrow up back to back and split VI_SPLIT_S apart (two
    # lines up), dd; then ESC alone and `[AX` ESC: `[` is no command, A appends X to the line.
    # Had the ESC and `[A` been one key (the arrow up, at the top already), X would be the
    # command X (delete backwards) instead; had the split arrow been ESC alone, `[A` would have
    # appended the keys after it to "one"
    ViSession("keys", ("G", UP, (ESC, "[", "A"), "dd", ESC, "[AX" + ESC, ":wq\r"), "threeX\nfour\n"),
)

# A paste at the shell (sim/emu/test_linux.py's test_paste): PASTE_LINES each with its LF, 208
# bytes, then PASTE_DONE, whose output PASTE_DONE_OUT ends it. A line's output is PASTE_WORDS'
# word, which its echo doesn't hold (the backslash): the words in the output are the lines that
# came through whole. A byte lost leaves no quote open, at most a line joined to the next.
PASTE_WORDS = tuple(f"paste-{n:02d}-abcdefghij" for n in range(8))
PASTE_LINES = tuple("echo " + w.replace("-", "\\-", 1) for w in PASTE_WORDS)
PASTE_DONE = "echo paste\\done"
PASTE_DONE_OUT = "pastedone"
# What the board's test does to its card after COMMANDS and VI_SESSIONS: the files removed and
# the card unmounted, so the FAT's dirty bit is clear when the bitstream is loaded again (the
# emulator's card is thrown away: sim/emu/test_linux.py checks it with the first and second
# stage after an umount; the extracted PYLIB/ stays, as PYLIB.TAR does, and the login user's
# home). Three rm lines: one would reach the console's 80 columns with the prompt. The umount
# as root (the login user may not), after a cd out of the home on the card, whose working
# directory would keep it busy: the prompt is PROMPT_AT_ROOT from CARD_CD on (cleanup_prompts)
CARD_CD = "cd /"
CARD_UMOUNT = f"{ROOT} umount /mnt/sd"
CARD_CLEANUP = (
    f"rm -r {SD_TEST_FILE} {TOOLS_DIR}",
    f"rm {MPY_ARGS_PY} {MPY_LED_PY} {MPY_HEAP_PY}",
    f"rm {VI_FILE}; sync",
    CARD_CD,
    CARD_UMOUNT,
)


def cleanup_prompts() -> list[tuple[str, str]]:
    """CARD_CLEANUP's commands, each with the prompt after it."""
    cd = CARD_CLEANUP.index(CARD_CD)
    return [(cmd, PROMPT_AT_ROOT if k >= cd else PROMPT) for k, cmd in enumerate(CARD_CLEANUP)]


# The mount table, read with the shell's builtins (umount's own exec can fail with only the
# kernel's report on the console); the card is unmounted when its output lacks CARD_MOUNTED
MOUNTS_PROBE = "exec 3</proc/mounts;while read l <&3;do echo $l;done;exec 3<&-"
CARD_MOUNTED = " /mnt/sd "
# ... and mounted read-write (init's mount after its check of the card too)
CARD_MOUNTED_RW = "/dev/mmcblk0p1 /mnt/sd vfat rw,"
# reboot (vuxctl's link, linux_workspace/userland/vuxctl/, signals init,
# linux_workspace/userland/init/): init's lines as it stops every process, syncs and unmounts
# the card, the kernel's as upstream's syscon-reboot
# soft-resets the SoC (linux_workspace/dts/vux9k.dts), then the first stage's banner and the
# second stage's, which the first boots from the card (the stages' versions are the tests')
REBOOT_COMMAND = "reboot"
REBOOT_LINES = (
    "init: stopping every process",
    "init: syncing, unmounting /mnt/sd",
    "reboot: Restarting system",
    "VUX9K Stage 1 (v",
    "VUX9K Stage 2 (v",
)


def parse_date(out: str) -> int | None:
    """DATE_PROBE's time in out, seconds since 1970 (UTC), or None."""
    m = re.search(r"\nT=(\d+)-(\d+)-(\d+) (\d+):(\d+):(\d+)", out.replace("\r\n", "\n"))
    if not m:
        return None
    y, mo, d, h, mi, sec = (int(g) for g in m.groups())
    return calendar.timegm((y, mo, d, h, mi, sec, 0, 0, 0))


def parse_zone(out: str) -> str | None:
    """ZONE_PROBE's name in out, or None."""
    m = re.search(r"\nZ=(\S+)\n", out.replace("\r\n", "\n"))
    return m.group(1) if m else None


def zone_name(offset_min: int, name: str | None = None) -> str:
    """The zone's name date shows after a boot with the card's CLOCK at offset_min (east of
    UTC) and name (init.c's set_tz): the name, else the offset's as tzdata names a zone without
    an abbreviation (+09, -0330), UTC for 0."""
    if name:
        return name
    if not offset_min:
        return "UTC"
    h, m = divmod(abs(offset_min), 60)
    return ("+" if offset_min > 0 else "-") + f"{h:02d}" + (f"{m:02d}" if m else "")


def without_kernel_lines(text: str) -> str:
    """text without the kernel's lines (KERNEL_LINE) spliced into it."""
    return KERNEL_LINE.sub("", text)


def missing(out: str, wanted) -> list[str]:
    """What of wanted is not in out, a line end LF or CR LF in either (the tty's ONLCR makes
    the console's CR LF; a log or a reply read without it has LF)."""
    text = out.replace("\r\n", "\n")
    return [w for w in wanted if w.replace("\r\n", "\n") not in text]


def os_release(out: str) -> dict[str, str]:
    """/etc/os-release's `KEY=value` lines (OS_RELEASE's output) as {KEY: value}, a value's
    quotes removed; other lines (the command's echo) are skipped."""
    found = {}
    for line in out.splitlines():
        m = re.fullmatch(r"([A-Z_]+)=(.*)", line.strip())
        if m:
            found[m.group(1)] = m.group(2).strip('"')
    return found


def pids(ps_out: str, name: str) -> list[int]:
    """The processes busybox's ps lists with that command, its arguments aside. This busybox's
    ps prints `  PID USER       VSZ STAT COMMAND` lines without that header (2026-11)."""
    found = []
    for line in ps_out.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0].isdigit() and (f[4] == name or f[4].endswith("/" + name)):
            found.append(int(f[0]))
    return found


def interrupt_count(text: str, name: str) -> int | None:
    """/proc/interrupts' count of the interrupt whose line ends with name (its action, the
    driver's name), or None without one."""
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 3 and words[0].endswith(":") and words[-1] == name:
            return int(words[1])
    return None


def cpu_ticks(stat: str) -> int:
    """A process's CPU time so far in clock ticks (utime + stime) from its /proc/<pid>/stat."""
    # The command (field 2) is in parentheses and may hold spaces: count from its end
    f = stat[stat.rindex(")") + 2 :].split()
    return int(f[11]) + int(f[12])


# The memory the userland has, read at the shell with its builtins only (hush's `exec`, `read`
# and `echo`): no exec of a program, so no copy of busybox in RAM while it is measured (noMMU,
# FLAT: every exec copies the whole executable into contiguous pages, docs/agents/linux.md,
# "Memory budget"). The file is opened on fd 3 and each `read` redirected from it: this hush
# drops a `while ...; done < FILE` redirection after the loop's first pass, and the loop then
# reads the console. No space after a `;`: the lines stay short of the console's 80 columns with
# PROMPT (test_board_lines_fit_the_console)
MEM_PROBES = tuple(
    f"exec 3<{path};while read l <&3;do echo $l;done;exec 3<&-" for path in ("/proc/meminfo", "/proc/buddyinfo")
)
# The sizes' keys of the card's busyboxes (scripts/make_linux_dist.py's BBTOOLS_PREFIX: their
# names on the card)
BBTOOLS_PREFIX = "bb"
# What the table holds, in its order; the sizes come from make linux-dist's MANIFEST.json
TABLE_ROWS = (
    "Image",
    "initramfs (rootfs.cpio)",
    "busybox",
    "the card's busyboxes",
    "MicroPython (MPY)",
    "MemTotal",
    "MemFree",
    "largest free block",
    "free blocks of order >= 6",
)


def parse_meminfo(text: str) -> dict[str, int]:
    """/proc/meminfo's `Name: N kB` lines as {Name: N}; other lines (the command's echo) are
    skipped."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0].endswith(":") and parts[1].isdigit() and parts[2] == "kB":
            out[parts[0][:-1]] = int(parts[1])
    return out


# /proc/pagetypeinfo (mode 0400 from the kernel; init makes it 0444 for the login user) read
# the same way: the free blocks per order on each migratetype's free list (parse_pagetypeinfo).
# The allocator takes a block of the allocation's own migratetype first, the smallest that fits,
# and falls back to another type's only when its own lists have none (mm/page_alloc.c,
# `__rmqueue`), so buddyinfo's sum over the types doesn't say which block an exec of busybox
# will take. Only the emulator's test types it: with PROMPT it passes 80 columns, and hush's line
# editor wraps it (a CR LF in the echo)
PAGETYPEINFO_PROBE = "exec 3</proc/pagetypeinfo;while read l <&3;do echo $l;done;exec 3<&-"


def parse_pagetypeinfo(text: str) -> dict[str, list[int]]:
    """/proc/pagetypeinfo's free blocks per order (index = order) on each migratetype's free
    list, {"Unmovable": [n0, n1, ...], ...}, summed over its zones. Its lines are `Node 0, zone
    Normal, type Unmovable n0 n1 ...` (hush's echo collapses the kernel's padding), a count at
    the kernel's cap `>100000`; the table of pageblocks per type and other lines are skipped."""
    out: dict[str, list[int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 7 or parts[0] != "Node" or parts[2] != "zone" or parts[4] != "type":
            continue
        counts = [p.removeprefix(">") for p in parts[6:]]
        if not all(c.isdigit() for c in counts):
            continue
        acc = out.setdefault(parts[5], [])
        for order, n in enumerate(int(c) for c in counts):
            if order == len(acc):
                acc.append(0)
            acc[order] += n
    return out


def parse_buddyinfo(text: str) -> list[int]:
    """/proc/buddyinfo's free blocks per order (index = order), summed over its zones; its
    lines are `Node 0, zone Normal n0 n1 ...`."""
    counts: list[int] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0] != "Node" or parts[2] != "zone" or not all(p.isdigit() for p in parts[4:]):
            continue
        for order, n in enumerate(int(p) for p in parts[4:]):
            if order == len(counts):
                counts.append(0)
            counts[order] += n
    return counts


def memory(meminfo: str, buddyinfo: str, sizes: dict[str, int] | None = None) -> dict[str, str]:
    """TABLE_ROWS' values from the probes' output and the build's sizes (bytes), as text;
    raises ValueError when the probes' output lacks what the table needs."""
    info = parse_meminfo(meminfo)
    orders = parse_buddyinfo(buddyinfo)
    lacking = [k for k in ("MemTotal", "MemFree") if k not in info] or ([] if orders else ["buddyinfo"])
    if lacking:
        raise ValueError(f"the probes' output lacks {', '.join(lacking)}")
    largest = max((o for o, n in enumerate(orders) if n), default=None)
    rows = {}
    for name, key in (("Image", "image"), ("initramfs (rootfs.cpio)", "rootfs_cpio"), ("busybox", "busybox")):
        if sizes and key in sizes:
            rows[name] = f"{sizes[key]:,} B"
    # The text tools (make linux-dist's sizes of VUX9K/LINUX/BIN/bb*): on the card, copied into
    # RAM only while one runs, so the total and the largest
    tools = {k: v for k, v in (sizes or {}).items() if k.startswith(BBTOOLS_PREFIX)}
    if tools:
        big = max(tools, key=lambda k: tools[k])
        rows["the card's busyboxes"] = (
            f"{sum(tools.values()):,} B in {len(tools)} (the largest {big}, {tools[big]:,} B)"
        )
    # MPY and its modules' archive (make linux-dist's sizes mpy and pylib_tar): on the card, MPY
    # copied into RAM only while it runs
    if sizes and "mpy" in sizes:
        tar = f", its modules' {PYLIB_TAR} {sizes['pylib_tar']:,} B" if "pylib_tar" in sizes else ""
        rows["MicroPython (MPY)"] = f"{sizes['mpy']:,} B{tar}"
    rows["MemTotal"] = f"{info['MemTotal']:,} kB"
    rows["MemFree"] = f"{info['MemFree']:,} kB"
    rows["largest free block"] = "none" if largest is None else f"{PAGE_KB << largest:,} kB (order {largest})"
    rows["free blocks of order >= 6"] = " ".join(f"{o}:{n}" for o, n in enumerate(orders) if o >= 6)
    return rows
