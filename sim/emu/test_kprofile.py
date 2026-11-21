# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""kprofile's naming of PCs by a System.map and its shares, on a made-up map and samples (the
profile of a real kernel is test_linux.py's test_sysmon)."""

from collections import Counter

import kprofile

# The form of make linux's System.map: a section's marker at a function's address
# (__noinstr_text_start is arch_cpu_idle's in the real one), data among the code
SYSTEM_MAP = """\
00000000 T _start
00001000 T _stext
00001000 T __split_text_start
00001000 t do_idle
00001200 W arch_cpu_idle_enter
00002000 T __noinstr_text_start
00002000 T arch_cpu_idle
00002400 T tick_periodic
00003000 D jiffies
00003000 T _etext
"""


def symbols(tmp_path) -> kprofile.KernelSymbols:
    path = tmp_path / "System.map"
    path.write_text(SYSTEM_MAP)
    return kprofile.KernelSymbols(str(path))


def test_names_by_function(tmp_path):
    syms = symbols(tmp_path)
    base = kprofile.LOAD_ADDR
    assert syms.name(base + 0x10) == "_start"
    # A function's name, not the marker at its address, whichever comes first in the map
    assert syms.name(base + 0x1000) == "do_idle"
    assert syms.name(base + 0x11FC) == "do_idle"
    assert syms.name(base + 0x2000) == "arch_cpu_idle"
    assert syms.name(base + 0x2FFC) == "tick_periodic"
    # Past _etext, below the load address: a process's
    assert syms.name(base + 0x3000) == kprofile.USER
    assert syms.name(base - 4) == kprofile.USER
    assert syms.address("jiffies") == base + 0x3000


def test_marker():
    assert kprofile.is_marker("__noinstr_text_start")
    assert kprofile.is_marker("_stext")
    assert not kprofile.is_marker("arch_cpu_idle")
    assert not kprofile.is_marker("tick_periodic")


def test_shares():
    samples = Counter({"do_idle": 60, "arch_cpu_idle": 15, "tick_periodic": 20, kprofile.USER: 5})
    prof = kprofile.Profile(samples, 100, 10)
    assert prof.total == 100
    assert prof.busy == 0.25
    assert prof.top(2) == [("tick_periodic", 0.2), (kprofile.USER, 0.05)]
    assert prof.top(1, idle=True) == [("do_idle", 0.6)]
    assert "busy 25.0%" in prof.report()


class FakeSoc:
    """Runs to the cycle asked for; the PC walks a list."""

    def __init__(self, pcs: list[int]):
        self.cycle, self.instret, self.pcs, self.pc = 0, 0, pcs, 0

    def run(self, cycles: int) -> None:
        self.cycle += cycles
        self.instret += cycles // 2
        self.pc = self.pcs[(self.cycle // kprofile.EVERY - 1) % len(self.pcs)]


def test_profile_samples_every_cycles(tmp_path):
    syms = symbols(tmp_path)
    soc = FakeSoc([kprofile.LOAD_ADDR + 0x1000, kprofile.LOAD_ADDR + 0x2400])
    prof = kprofile.profile(soc, syms, 10 * kprofile.EVERY + 5)
    # 10 whole periods and a last short one
    assert prof.total == 11
    assert prof.cycles == 10 * kprofile.EVERY + 5
    assert prof.samples["do_idle"] + prof.samples["tick_periodic"] == 11
