# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""linux_checks' memory table (sim/integration/linux_checks.py) on the probes' output as the
console gives it: the command's echo first, then the lines hush's `echo` printed; the shape of
its vi sessions and paste. Needs no Linux build; make test-linux-emu and scripts/hw_linux.py
read the real output with it."""

import os
import re
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO_ROOT, "sim", "integration"))
import linux_checks  # noqa: E402

MEMINFO = (
    linux_checks.MEM_PROBES[0]
    + "\r\nMemTotal: 7960 kB\r\nMemFree: 3912 kB\r\nMemAvailable: 3700 kB\r\nBuffers: 0 kB\r\n"
    + "HugePages_Total: 0\r\nVmallocTotal: 0 kB\r\n"
    + linux_checks.PROMPT
)
BUDDYINFO = linux_checks.MEM_PROBES[1] + "\r\nNode 0, zone Normal 3 1 2 0 4 1 1 0 1 0 0\r\n" + linux_checks.PROMPT


def test_meminfo_skips_echo_and_lines_without_kb():
    info = linux_checks.parse_meminfo(MEMINFO)
    assert info == {"MemTotal": 7960, "MemFree": 3912, "MemAvailable": 3700, "Buffers": 0, "VmallocTotal": 0}


def test_buddyinfo_sums_zones():
    two = "Node 0, zone DMA 1 0 1\nNode 0, zone Normal 2 1 0 1\n"
    assert linux_checks.parse_buddyinfo(two) == [3, 1, 1, 1]
    assert linux_checks.parse_buddyinfo(BUDDYINFO) == [3, 1, 2, 0, 4, 1, 1, 0, 1, 0, 0]


def test_pagetypeinfo_per_migratetype():
    text = (
        linux_checks.PAGETYPEINFO_PROBE
        + "\r\nPage block order: 7\r\nPages per block: 128\r\n\r\n"
        + "Free pages count per migrate type at order 0 1 2 3 4 5 6 7 8 9 10\r\n"
        + "Node 0, zone Normal, type Unmovable 6 7 4 4 4 3 0 1 0 0 0\r\n"
        + "Node 0, zone Normal, type Movable 0 0 0 0 0 0 4 0 0 0 >100000\r\n"
        + "Node 0, zone DMA, type Movable 1 0 0 0 0 0 1 0 0 0 0\r\n"
        + "\r\nNumber of blocks type Unmovable Movable Reclaimable HighAtomic Isolate\r\n"
        + "Node 0, zone Normal 9 6 0 0 0\r\n"
        + linux_checks.PROMPT
    )
    assert linux_checks.parse_pagetypeinfo(text) == {
        "Unmovable": [6, 7, 4, 4, 4, 3, 0, 1, 0, 0, 0],
        "Movable": [1, 0, 0, 0, 0, 0, 5, 0, 0, 0, 100000],
    }


def test_table():
    sizes = {
        "image": 3244488,
        "rootfs_cpio": 1000,
        "busybox": 330000,
        "bbedit": 87144,
        "bbawk": 133172,
        "mpy": 492500,
        "pylib_tar": 40960,
    }
    rows = linux_checks.memory(MEMINFO, BUDDYINFO, sizes)
    assert list(rows) == list(linux_checks.TABLE_ROWS)
    assert rows["the card's busyboxes"] == "220,316 B in 2 (the largest bbawk, 133,172 B)"
    assert rows["MicroPython (MPY)"] == "492,500 B, its modules' VUX9K/LINUX/PYLIB.TAR 40,960 B"
    assert rows["MemFree"] == "3,912 kB"
    assert rows["largest free block"] == "1,024 kB (order 8)"
    assert rows["free blocks of order >= 6"] == "6:1 7:0 8:1 9:0 10:0"
    assert rows["Image"] == "3,244,488 B"


def test_table_without_sizes_or_free_blocks():
    rows = linux_checks.memory(MEMINFO, "Node 0, zone Normal 0 0 0 0 0")
    assert "Image" not in rows and "the card's busyboxes" not in rows and "MicroPython (MPY)" not in rows
    assert rows["largest free block"] == "none"


def test_commands_are_each_ones():
    """COMMANDS joins its parts' dicts: a command in two of them would run once, at the first's
    place, with the second's expectations."""
    parts = (
        linux_checks.BASE_COMMANDS,
        linux_checks.MPY_COMMANDS,
        linux_checks.LED_COMMANDS,
        linux_checks.TOOL_COMMANDS,
        linux_checks.PIPE_COMMANDS,
        linux_checks.SCRIPT_COMMANDS,
    )
    assert len(linux_checks.COMMANDS) == sum(len(p) for p in parts)


def test_board_lines_fit_the_console():
    """What the board's test types at the shell is shorter than the console's 80 columns with
    the prompt (a longer line wraps in hush's line editor, which then echoes more than was
    typed, and send_line waits for each chunk's echo)."""
    lines = (
        *linux_checks.COMMANDS,
        *linux_checks.CARD_CLEANUP,
        *linux_checks.MEM_PROBES,
        linux_checks.UPTIME_PROBE,
        linux_checks.MOUNTS_PROBE,
        linux_checks.VI_CLEAR,
        linux_checks.MPY_REPL,
        linux_checks.MPY_REPL_LINE,
    )
    for line in lines:
        assert len(line) + len(linux_checks.PROMPT) < 80, line


def test_tool_busyboxes_are_the_builds():
    """TOOL_BUSYBOXES is the card's busyboxes (the package's VUX9K_BBTOOLS_ORDERS), each applet
    in its fragment (CONFIG_<APPLET>=y), and TOOL_COMMANDS runs each of them, so the board's
    test times every one's first exec."""
    bbtools = os.path.join(REPO_ROOT, "linux_workspace", "userland", "bbtools")
    mk = os.path.join(REPO_ROOT, "linux_workspace", "buildroot", "package", "vux9k-bbtools", "vux9k-bbtools.mk")
    with open(mk) as f:
        orders = next(ln for ln in f if ln.startswith("VUX9K_BBTOOLS_ORDERS = "))
    names = {t.split(":")[0] for t in orders.split("=", 1)[1].split()}
    assert set(linux_checks.TOOL_BUSYBOXES) == names
    for bb, applets in linux_checks.TOOL_BUSYBOXES.items():
        with open(os.path.join(bbtools, f"{bb}.config")) as f:
            config = {ln.strip() for ln in f}
        for applet in applets:
            assert f"CONFIG_{applet.upper()}=y" in config, (bb, applet)
    assert set(linux_checks.first_execs(linux_checks.TOOL_COMMANDS)) == names
    # The first of a busybox's commands, not a later one
    assert linux_checks.first_execs(["ls x", "uniq b", "sort a", "grep c"]) == {"bbsort": "uniq b", "bbgrep": "grep c"}


def test_missing_output_raises():
    with pytest.raises(ValueError):
        linux_checks.memory("MemTotal: 1 kB", BUDDYINFO)
    with pytest.raises(ValueError):
        linux_checks.memory(MEMINFO, "nothing")


def test_missing_takes_lf_and_cr_lf_alike():
    """The status check's empty Groups line, with the console's CR LF or a plain LF; a group
    in it is still a miss."""
    wanted = linux_checks.BASE_COMMANDS["cat /proc/self/status"]
    ids = "\t".join([str(linux_checks.USER_ID)] * 4)
    for end in ("\r\n", "\n"):
        out = end.join(["cat /proc/self/status", f"Uid:\t{ids}", f"Gid:\t{ids}", "Groups:\t ", "Kthread:\t0", ""])
        assert linux_checks.missing(out, wanted) == [], repr(out)
        grouped = out.replace("Groups:\t " + end, "Groups:\t1000 " + end)
        assert linux_checks.missing(grouped, wanted) == ["Groups:\t \n"], repr(grouped)


def test_pids_from_busybox_ps():
    # As busybox's ps prints it, with no header (2026-11, the emulator)
    out = (
        "ps\r\n    1 root        24 S    /init\r\n    2 root         0 SW   [kthreadd]\r\n"
        "   21 root         0 IW<  [kworker/0:1H-kb]\r\n   22 root        24 S    sysmon\r\n"
        "   52 root        24 S    /usr/sbin/sysmon -v\r\n   23 root       316 S    -sh\r\n"
        "   33 root       312 R    ps\r\n" + linux_checks.PROMPT
    )
    assert linux_checks.pids(out, "sysmon") == [22, 52]
    assert linux_checks.pids(out, "init") == [1]
    assert linux_checks.pids(out, "sh") == []
    assert linux_checks.pids(out, "kthreadd") == []


def test_cpu_ticks_counts_user_and_system_time():
    assert linux_checks.cpu_ticks("47 (sysmon) S 1 47 47 0 -1 4194560 10 0 0 0 7 3 0 0 20 0 1 0 100") == 10
    # A command with spaces and parentheses in it
    assert linux_checks.cpu_ticks("9 (a (b) c) R 1 9 9 0 -1 0 0 0 0 0 1 2 0 0 20 0 1 0 5") == 3


def test_vi_sessions_fit_the_fifo_and_start_new():
    """Each vi step's part fits the UART's RX FIFO (32 bytes) and is a whole key sequence or
    text; the first session makes the file (VI_CLEAR before it) and the others edit it."""
    for session in linux_checks.VI_SESSIONS:
        for step in session.steps:
            for part in (step,) if isinstance(step, str) else step:
                assert 0 < len(part) < 32, (session.name, part)
        assert session.text.endswith("\n") and "\r" not in session.text
    first = linux_checks.VI_SESSIONS[0].steps[0]
    assert isinstance(first, str) and first.startswith("i")
    assert linux_checks.VI_SPLIT_S < linux_checks.VI_ESC_WAIT_S < linux_checks.VI_QUIET_S


def test_paste_lines_hide_their_output():
    """A paste line's echo doesn't hold its output (the word), so the words in the console are
    the lines that ran; ~200 bytes, each line shorter than the console's 80 columns with the
    prompt."""
    assert len(linux_checks.PASTE_LINES) == len(linux_checks.PASTE_WORDS)
    for line, word in zip(linux_checks.PASTE_LINES, linux_checks.PASTE_WORDS, strict=True):
        assert word not in line and "\\" in line
        assert len(line) + len(linux_checks.PROMPT) < 80
    assert linux_checks.PASTE_DONE_OUT not in linux_checks.PASTE_DONE
    assert 180 <= sum(len(line) + 1 for line in linux_checks.PASTE_LINES) <= 256
    for line in linux_checks.SCRIPT_COMMANDS:
        assert len(line) + len(linux_checks.PROMPT) < 80, line


def test_kernel_lines():
    """Only a line with printk's timestamp goes, wherever it splits the text; a command's own
    brackets and numbers stay."""
    kernel = "[  255.548990] random: crng init done\r\n"
    assert linux_checks.without_kernel_lines(f"exec 3</proc/b{kernel}uddyinfo") == "exec 3</proc/buddyinfo"
    assert linux_checks.without_kernel_lines(f"[    0.000000] Linux version 7.3\n{kernel}") == ""
    kept = "[1] 83\r\n[ 1.5] x\r\n[2.123456]x\r\n1.000000] y\r\n"
    assert linux_checks.without_kernel_lines(kept) == kept


def test_reclaim_constants_are_sysmons():
    """The order the tests wait for and sysmon's look are sysmon's own (its src/lib.rs): what it
    keeps by default (RECLAIM_ORDER) is the least it keeps (BUSYBOX_ORDER), busybox's exec, not
    MPY's (the launcher's: test_launcher_is_linux_checks); every how many intervals it looks and
    its default interval."""
    lib = os.path.join(REPO_ROOT, "linux_workspace", "userland", "sysmon", "src", "lib.rs")
    with open(lib) as f:
        text = f.read()

    def const(name: str) -> int:
        m = re.search(rf"^pub const {name}: \w+ = (\d+);", text, re.M)
        assert m, name
        return int(m.group(1))

    assert const("BUSYBOX_ORDER") == linux_checks.BUSYBOX_ORDER
    assert const("RECLAIM_ORDER") == linux_checks.BUSYBOX_ORDER < linux_checks.MPY_ORDER
    assert const("RECLAIM_EVERY") == linux_checks.SYSMON_RECLAIM_EVERY
    m = re.search(r"interval_ms: (\d+),", text)
    assert m and int(m.group(1)) == linux_checks.SYSMON_INTERVAL_S * 1000


def test_os_release():
    """OS_RELEASE's output (busybox's cat, the command's echo first) as {KEY: value}, quotes
    removed."""
    out = (
        f'{linux_checks.OS_RELEASE}\r\nNAME="VUX9K Linux"\r\nID=vux9k\r\nVERSION_ID=v0.4.0-3-gabc1234\r\n'
        f'PRETTY_NAME="VUX9K Linux v0.4.0-3-gabc1234"\r\n{linux_checks.PROMPT}'
    )
    assert linux_checks.os_release(out) == {
        "NAME": "VUX9K Linux",
        "ID": "vux9k",
        "VERSION_ID": "v0.4.0-3-gabc1234",
        "PRETTY_NAME": "VUX9K Linux v0.4.0-3-gabc1234",
    }


def test_uptime_probe():
    """UPTIME_PROBE's answer read, not its echo; RECLAIM_WAIT_S covers two of sysmon's looks."""
    probe = linux_checks.UPTIME_PROBE
    assert linux_checks.parse_uptime(f"{probe}\r\nup=1234.56\r\n{linux_checks.PROMPT}") == 1234.56
    assert linux_checks.parse_uptime(f"{probe}\r\n{linux_checks.PROMPT}") is None
    look = linux_checks.SYSMON_RECLAIM_EVERY * linux_checks.SYSMON_INTERVAL_S
    assert linux_checks.RECLAIM_WAIT_S >= 2 * look + linux_checks.RECLAIM_DROP_S
    assert linux_checks.RECLAIM_WAIT_WALL_S > linux_checks.RECLAIM_WAIT_S


def test_mpy_commands():
    """Which commands execute MPY, itself or by its launcher python (each waits for a block of
    BUSYBOX_ORDER first, the launcher's shell's): its name as a word, also after a subshell's
    parenthesis, not in a path or a script's text; every one of them is checked for
    MPY_UNWANTED (the kernel's failure to allocate MPY's block too); the scripts are written
    before they run. All of MPY_COMMANDS' run it by the launcher, the documented way, from the
    login shell: not in a subshell or a pipeline, whose busyboxes make MPY's exec more likely
    to fail."""
    assert linux_checks.runs_mpy('MPY -c "print(1)"')
    assert linux_checks.runs_mpy('python -c "print(1)"')
    assert linux_checks.runs_mpy('(unset MICROPYPATH; exec python -c "x")')
    assert linux_checks.runs_mpy('unset MICROPYPATH; python -c "x"')
    assert linux_checks.runs_mpy(f"python {linux_checks.MPY_HEAP_PY}")
    assert not linux_checks.runs_mpy(f'echo "import sys" > {linux_checks.MPY_ARGS_PY}')
    assert not linux_checks.runs_mpy("echo $MICROPYPATH")
    runs = [c for c in linux_checks.MPY_COMMANDS if linux_checks.runs_mpy(c)]
    assert len(runs) == 6 and runs[0].startswith("python -c ")
    assert all("MPY" not in c.replace("(", " ").split() for c in runs), runs
    assert not [c for c in runs if "(" in c.split(linux_checks.PYTHON, 1)[0] or "|" in c], runs
    assert linux_checks.MPY_REPL == linux_checks.PYTHON
    assert linux_checks.problems(runs[0], "MPY: page allocation failure: order:7") != []
    assert linux_checks.problems(runs[0], "Traceback (most recent call last):") != []
    assert linux_checks.problems("ls /", "Traceback") == []
    seen: set[str] = set()
    for cmd in linux_checks.MPY_COMMANDS:
        for path in (linux_checks.MPY_ARGS_PY, linux_checks.MPY_LED_PY, linux_checks.MPY_HEAP_PY):
            if cmd.startswith("echo ") and cmd.endswith(f"> {path}"):
                assert (path in seen) == cmd.endswith(f">> {path}"), cmd
                seen.add(path)
            elif path in cmd:
                assert path in seen, cmd
    # Every file the commands write on the card goes again
    cleanup = " ".join(linux_checks.CARD_CLEANUP)
    assert all(p in cleanup for p in seen)


def test_heap_problems():
    """The heap must grow to MPY_HEAP_BYTES in steps of at most HEAP_STEP_MAX."""
    heap = linux_checks.heap_problems

    def info(*totals):
        return "".join(f"GC: total: {t}, used: 1, free: 2, max new split: 126976\r\n" for t in totals)

    assert heap(info(63_936, 63_936, 128_000, 128_000, 250_368, 250_368)) == []
    assert heap("heap 200") != []
    # Never grown, or not enough
    assert heap(info(63_936, 63_936)) != []
    assert heap(info(63_936, 128_000)) != []
    # A step of more than an order-5 block (the cap's absence: the heap doubles)
    assert heap(info(63_936, 128_000, 260_000)) != []


LAUNCHER = os.path.join(REPO_ROOT, "linux_workspace", "userland", "scripts", "python")
SCRIPTS_MK = os.path.join(REPO_ROOT, "linux_workspace", "buildroot", "package", "vux9k-scripts", "vux9k-scripts.mk")


def test_launcher_is_linux_checks():
    """The card's python (package vux9k-scripts) has linux_checks' order and debug lines; it
    never exits on its own (every path ends in MPY's exec), uses no command substitution (this
    hush has none) and passes its arguments to MPY as they are."""
    with open(LAUNCHER) as f:
        text = f.read()
    with open(SCRIPTS_MK) as f:
        names = next(ln for ln in f if ln.startswith("VUX9K_SCRIPTS_NAMES = ")).split("=", 1)[1].split()
    assert linux_checks.PYTHON in names
    order = re.search(r"^ORDER=(\d+)$", text, re.M)
    assert order and int(order.group(1)) == linux_checks.MPY_ORDER
    said = re.findall(r'echo "(python: [^"]*)"', text)
    said = [s.replace("$ORDER", order.group(1)) for s in said]
    assert said == [f"{linux_checks.PYTHON_SAW}$name", linux_checks.PYTHON_KEPT, linux_checks.PYTHON_DROPPED], said
    assert linux_checks.PYTHON_DEBUG.split("=")[0] in text
    code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    assert not any("$(" in ln or "`" in ln for ln in code), code
    assert not any(re.match(r"\s*exit\b", ln) for ln in code), code
    assert code[-1] == 'exec $MPY "$@"', code[-1]


MPY_MK = os.path.join(REPO_ROOT, "linux_workspace", "buildroot", "package", "vux9k-micropython", "vux9k-micropython.mk")
MPY_VARIANT_H = os.path.join(REPO_ROOT, "linux_workspace", "userland", "micropython", "variant", "mpconfigvariant.h")
POST_BUILD = os.path.join(REPO_ROOT, "linux_workspace", "buildroot", "board", "post-build.sh")


def test_pylib_is_linux_checks():
    """The modules package vux9k-micropython compiles (its .mk's VUX9K_MICROPYTHON_BC_MODULES)
    are linux_checks.PYLIB_MODULES, and MPY's path, the variant's MICROPY_PY_SYS_PATH_DEFAULT
    and the profile's MICROPYPATH (post-build.sh), is linux_checks.MPY_LIB."""
    with open(MPY_MK) as f:
        line = next(ln for ln in f if ln.startswith("VUX9K_MICROPYTHON_BC_MODULES = "))
    assert tuple(f"{m}.mpy" for m in line.split("=", 1)[1].split()) == linux_checks.PYLIB_MODULES
    with open(MPY_VARIANT_H) as f:
        default = re.findall(r'^#define MICROPY_PY_SYS_PATH_DEFAULT "([^"]*)"$', f.read(), re.M)
    assert default == [linux_checks.MPY_LIB], default
    with open(POST_BUILD) as f:
        exported = re.findall(r"^\s*export MICROPYPATH=(\S+)$", f.read(), re.M)
    assert exported == [linux_checks.MPY_LIB], exported


def launcher_on_the_host(
    tmp_path, buddyinfo: str, *args: str, debug: bool = False
) -> tuple[subprocess.CompletedProcess, bool]:
    """The launcher's logic run by the host's sh (not this hush) on a buddyinfo file, with a
    fake MPY that prints its arguments and a fake vuxctl on the PATH whose `drop N` writes N to
    a file in drop_caches' place (PYTHON_DEBUG=1 in its environment with debug): the run, and
    whether it dropped 3."""
    with open(LAUNCHER) as f:
        text = f.read()
    paths = {
        "/proc/buddyinfo": tmp_path / "buddyinfo",
        "/mnt/sd/VUX9K/LINUX/BIN/MPY": tmp_path / "MPY",
    }
    for real, fake in paths.items():
        assert real in text, real
        text = text.replace(real, str(fake))
    (tmp_path / "buddyinfo").write_text(buddyinfo)
    (tmp_path / "MPY").write_text('#!/bin/sh\necho "MPY $#"\nfor a in "$@"; do echo "[$a]"; done\n')
    os.chmod(tmp_path / "MPY", 0o755)
    assert "vuxctl drop 3" in text
    (tmp_path / "vuxctl").write_text(f'#!/bin/sh\n[ "$1" = drop ] && echo "$2" >{tmp_path / "drop_caches"}\n')
    os.chmod(tmp_path / "vuxctl", 0o755)
    (tmp_path / "python").write_text(text)
    env = {k: v for k, v in os.environ.items() if k != "PYTHON_DEBUG"}
    env["PATH"] = f"{tmp_path}{os.pathsep}{env.get('PATH', '')}"
    if debug:
        name, value = linux_checks.PYTHON_DEBUG.split("=")
        env[name] = value
    r = subprocess.run(["sh", str(tmp_path / "python"), *args], capture_output=True, text=True, timeout=10, env=env)
    drop = tmp_path / "drop_caches"
    dropped = drop.exists() and drop.read_text() == "3\n"
    if drop.exists():
        drop.unlink()
    return r, dropped


@pytest.mark.skipif(shutil.which("sh") is None, reason="no sh")
def test_launcher_logic(tmp_path):
    """The launcher's look at buddyinfo and its exec, on the host's sh: a free block of order 7
    or above in any zone runs MPY with the arguments as they are (spaces, quotes; none for the
    REPL) and drops nothing; none drops the caches and runs MPY all the same. Quiet on stderr
    but with PYTHON_DEBUG=1: then the zones' lines it saw (launcher_saw) and its choice."""
    whole = "Node 0, zone   Normal      3     10      2      5      2      3      2      1      1      0      0 \n"
    order_6 = "Node 0, zone   Normal      3     10      2      5      2      3      4      0      0      0      0 \n"
    zones = "Node 0, zone      DMA 1 0 0 0 0 0 1 0 0 0 0\nNode 0, zone   Normal 0 0 0 0 0 0 0 0 0 0 1\n"
    r, dropped = launcher_on_the_host(tmp_path, whole, "-c", "print('a b', \"c\")", "x y")
    assert r.returncode == 0 and r.stdout == "MPY 3\n[-c]\n[print('a b', \"c\")]\n[x y]\n", r
    assert not dropped
    r, _ = launcher_on_the_host(tmp_path, whole)
    assert r.returncode == 0 and r.stdout == "MPY 0\n", r
    r, _ = launcher_on_the_host(tmp_path, zones, "s.py")
    assert r.returncode == 0 and r.stdout == "MPY 1\n[s.py]\n", r
    assert r.stderr == "", r
    r, dropped = launcher_on_the_host(tmp_path, order_6, "-c", "x")
    assert r.returncode == 0 and r.stdout == "MPY 2\n[-c]\n[x]\n" and r.stderr == "", r
    assert dropped
    r, dropped = launcher_on_the_host(tmp_path, order_6, "-c", "x", debug=True)
    assert r.returncode == 0 and r.stdout == "MPY 2\n[-c]\n[x]\n", r
    assert r.stderr == f"{linux_checks.PYTHON_SAW}Normal 3 10 2 5 2 3 4 0 0 0 0\n{linux_checks.PYTHON_DROPPED}\n", r
    assert linux_checks.launcher_saw(r.stderr) == [3, 10, 2, 5, 2, 3, 4, 0, 0, 0, 0]
    assert dropped
    r, dropped = launcher_on_the_host(tmp_path, zones, debug=True)
    assert r.returncode == 0 and r.stdout == "MPY 0\n", r
    assert r.stderr.splitlines()[-1] == linux_checks.PYTHON_KEPT, r
    assert linux_checks.launcher_saw(r.stderr) == [1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 1]
    assert not dropped


INIT_C = os.path.join(REPO_ROOT, "linux_workspace", "userland", "init", "init.c")
USERS_TXT = os.path.join(REPO_ROOT, "linux_workspace", "buildroot", "board", "users.txt")


def test_login_user_is_linux_checks():
    """The login user is one in init.c (its USER_* constants and the card's mount options),
    buildroot's users table and linux_checks (USER, USER_ID, HOME, the prompts); /etc/skel's
    files (post-build.sh) are SKEL_FILES, the sample script prints HELLO_OUT; CARD_CLEANUP's
    prompts change at its cd."""
    with open(INIT_C) as f:
        init = f.read()

    def define(name: str) -> str:
        m = re.search(rf"^#define {name} (.+)$", init, re.M)
        assert m, name
        return m.group(1)

    uid = linux_checks.USER_ID
    assert define("USER_NAME") == f'"{linux_checks.USER}"'
    assert define("USER_UID") == define("USER_GID") == str(uid)
    assert define("USER_HOME") == 'CARD_DIR "/home/" USER_NAME' and define("CARD_DIR") == '"/mnt/sd"'
    assert define("CARD_OPTIONS") == f'"uid={uid},gid={uid},fmask=0022,dmask=0022,utf8"'
    with open(USERS_TXT) as f:
        users = [ln.split() for ln in f if ln.strip() and not ln.startswith("#")]
    assert [u[:6] for u in users] == [
        [linux_checks.USER, str(uid), linux_checks.USER, str(uid), "*", linux_checks.HOME]
    ]
    assert linux_checks.HOME == f"/mnt/sd/home/{linux_checks.USER}"
    assert linux_checks.PROMPT == f"{linux_checks.USER}@{linux_checks.HOSTNAME}:~$ "
    assert linux_checks.PROMPT_AT_ROOT == f"{linux_checks.USER}@{linux_checks.HOSTNAME}:/$ "
    with open(POST_BUILD) as f:
        post = f.read()
    assert tuple(re.findall(r'^cat > "\$1/etc/skel/([^"]+)"', post, re.M)) == linux_checks.SKEL_FILES
    hello = re.search(r'^echo "(Hello, [^"]*)"$', post, re.M)
    assert hello, "no echo in the sample script"
    said = hello.group(1).replace("$USER", linux_checks.USER).replace("$HOME", linux_checks.HOME)
    assert said == linux_checks.HELLO_OUT and linux_checks.HELLO == f"./{linux_checks.SKEL_FILES[1]}"
    prompts = linux_checks.cleanup_prompts()
    cd = linux_checks.CARD_CLEANUP.index(linux_checks.CARD_CD)
    assert [p for _, p in prompts] == [linux_checks.PROMPT] * cd + [linux_checks.PROMPT_AT_ROOT] * (len(prompts) - cd)
    assert prompts[-1][0] == linux_checks.CARD_UMOUNT


FATCHECK_LIB = os.path.join(REPO_ROOT, "linux_workspace", "userland", "fatcheck", "src", "lib.rs")


def test_card_check_is_init_and_fatcheck():
    """init's lines about the card's check (init.c's check_card) are linux_checks' CARD_CHECK*,
    the copy it runs is FATCHECK_PATH, and its outcomes by exit status are fatcheck's
    (src/lib.rs's EXIT_*, its lines' prefix FATCHECK_PREFIX, its first line FATCHECK_READING)."""
    with open(INIT_C) as f:
        init = f.read()
    with open(FATCHECK_LIB) as f:
        lib = f.read()

    def said(line: str) -> bool:
        return f'say("{line.removeprefix("init: ")}"' in init

    for line in (
        linux_checks.CARD_CHECKING,
        linux_checks.CARD_CHECK_CLEAN,
        linux_checks.CARD_CHECK_REPAIRED,
        linux_checks.CARD_CHECK_PROBLEMS,
        linux_checks.CARD_CHECK_FAILED,
    ):
        assert line.startswith("init: ") and said(line), line
    assert said(linux_checks.CARD_CHECK_NO_FATCHECK + " (VUX9K/LINUX/BIN/fatcheck)")
    assert re.search(rf'^#define FATCHECK "{re.escape(linux_checks.FATCHECK_PATH)}"$', init, re.M)
    assert re.search(r'^#define FATCHECK_ON_CARD CARD_DIR "/VUX9K/LINUX/BIN/fatcheck"$', init, re.M)
    assert f'const PREFIX: &str = "{linux_checks.FATCHECK_PREFIX}";' in lib
    reading = linux_checks.FATCHECK_READING.removeprefix(linux_checks.FATCHECK_PREFIX)
    assert f'pub const READING: &str = "{reading}";' in lib
    assert f'"{linux_checks.FATCHECK_BUSY}"' in lib
    exits = dict(re.findall(r"^pub const EXIT_(\w+): i32 = (\d+);$", lib, re.M))
    for name in ("CLEAN", "REPAIRED", "PROBLEMS"):
        assert re.search(rf"^#define FATCHECK_{name} {exits[name]}$", init, re.M), name
    # Each outcome's line after the status it names
    for name, line in (
        ("CLEAN", linux_checks.CARD_CHECK_CLEAN),
        ("REPAIRED", linux_checks.CARD_CHECK_REPAIRED),
        ("PROBLEMS", linux_checks.CARD_CHECK_PROBLEMS),
    ):
        branch = re.search(rf'code == FATCHECK_{name}\) \{{\s*say\("([^"]*)"', init)
        assert branch and "init: " + branch.group(1) == line, name


VUXCTL_C = os.path.join(REPO_ROOT, "linux_workspace", "userland", "vuxctl", "vuxctl.c")
VUXCLOCK_H = os.path.join(REPO_ROOT, "linux_workspace", "userland", "common", "vuxclock.h")


def test_clock_is_init_vuxctl_and_vux_tool():
    """The clock's file and lines (init.c's restore_clock, vuxctl's settime, vuxclock.h) are
    linux_checks' CLOCK_*; vux_tool's patterns for the console (linux-time) match the prompts
    and kernel lines the tests know."""
    sys.path.insert(0, REPO_ROOT)
    import tools.vux_tool as vux_tool

    with open(INIT_C) as f:
        init = f.read()
    with open(VUXCTL_C) as f:
        vuxctl = f.read()
    with open(VUXCLOCK_H) as f:
        header = f.read()
    assert f'#define CLOCK_FILE "{linux_checks.CLOCK_FILE}"' in header
    assert f"#define CLOCK_LEN {linux_checks.CLOCK_LEN}\n" in header
    assert f'say("{linux_checks.CLOCK_ADDED.removeprefix("init: ")}", num)' in init
    assert f'say("{linux_checks.CLOCK_AS_SAVED.removeprefix("init: ")}", 0)' in init
    assert f'"{linux_checks.SETTIME_OFFSET_NOTE}"' in vuxctl
    # The zone names settime and init take are the ones vux_tool sends
    zmin = re.search(r"#define ZONE_NAME_MIN (\d+)\n", header)
    zmax = re.search(r"#define ZONE_NAME_MAX (\d+)\n", header)
    assert zmin and zmax, "vuxclock.h: ZONE_NAME_MIN/MAX"
    assert vux_tool.LINUX_ZONE_NAME.pattern == f"[A-Za-z]{{{zmin.group(1)},{zmax.group(1)}}}"
    assert vux_tool.LINUX_KERNEL_LINE.pattern == linux_checks.KERNEL_LINE.pattern
    for prompt in (linux_checks.PROMPT, linux_checks.PROMPT_AT_ROOT, linux_checks.ROOT_PROMPT):
        assert vux_tool.LINUX_PROMPT.search("out\r\n" + prompt), prompt
        assert not vux_tool.LINUX_PROMPT.search(prompt + "ls"), prompt
    assert not vux_tool.LINUX_PROMPT.search("s2> ")
