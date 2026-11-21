# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""
Where the CPU spends its time while Linux runs on the emulator: the PC sampled every few
cycles and named by the kernel's System.map (make linux's build/linux/System.map; the kernel has
no kallsyms). The kernel is linked at 0 (RELOCATABLE) and runs where the PSRAM starts
(`Soc.load_linux`, the second stage's `linux`): a PC in its text is LOAD_ADDR + a symbol's value.
A PC outside the kernel's text is a process's, counted as USER.

The emulator's WFI does nothing (as the RTL's): an idle CPU runs the kernel's idle loop, whose
functions are IDLE. So a profile of an idle shell shows what the timer tick, the timers it runs
(mmc_spi's card poll; liteuart's poll before patch 0006) and sysmon cost: everything that is not IDLE.

Sampling every EVERY cycles, a prime, so that the samples don't fall into step with the tick
(HZ 100: 180,000 cycles at 18 MHz) or a loop. Each sample is one Soc.run call, so a profile of
N cycles is N / EVERY calls (10 s of guest time: ~180k).
"""

import bisect
from collections import Counter
from dataclasses import dataclass

# Where the kernel runs: the PSRAM's start (README's address map, linux_workspace/dts/vux9k.dts)
LOAD_ADDR = 0x8000_0000
EVERY = 997
# A sample outside the kernel's text
USER = "(user)"
# The kernel's idle loop (kernel/sched/idle.c, arch/riscv/kernel/process.c): what an idle CPU
# runs between interrupts, the WFI a no-op
IDLE = frozenset(
    {
        "do_idle",
        "default_idle_call",
        "arch_cpu_idle",
        "arch_cpu_idle_enter",
        "arch_cpu_idle_exit",
        "cpu_idle_poll",
        "cpu_startup_entry",
    }
)
# System.map's types of code symbols (global, local, weak)
TEXT_TYPES = frozenset("TtWw")


def is_marker(name: str) -> bool:
    """A linker script's section marker (_stext, __entry_text_end), not a function."""
    return name.startswith("_") and (name.endswith(("_start", "_end")) or name in ("_text", "_stext", "_etext"))


class KernelSymbols:
    """The kernel's code symbols from System.map, to name a PC by the function it is in."""

    def __init__(self, system_map: str, load_addr: int = LOAD_ADDR):
        starts: dict[int, str] = {}
        values: dict[str, int] = {}
        with open(system_map) as f:
            for line in f:
                parts = line.split()
                if len(parts) != 3:
                    continue
                value, kind, name = int(parts[0], 16), parts[1], parts[2]
                values[name] = value
                # A function's name over a section's marker at the same address
                # (__noinstr_text_start is arch_cpu_idle's), else the first name
                if kind in TEXT_TYPES and (value not in starts or is_marker(starts[value])):
                    starts[value] = name
        if "_etext" not in values:
            raise ValueError(f"{system_map}: no _etext")
        self.load_addr = load_addr
        self.text_end = load_addr + values["_etext"]
        self.addrs = sorted(starts)
        self.names = [starts[a] for a in self.addrs]
        self.values = values

    def name(self, pc: int) -> str:
        """The function pc is in, or USER outside the kernel's text."""
        offset = pc - self.load_addr
        if offset < 0 or pc >= self.text_end:
            return USER
        i = bisect.bisect_right(self.addrs, offset) - 1
        return self.names[i] if i >= 0 else USER

    def address(self, name: str) -> int:
        """Where a symbol (code or data) is at run time."""
        return self.load_addr + self.values[name]


@dataclass
class Profile:
    """Samples by function over a window of cycles."""

    samples: Counter[str]
    cycles: int
    instret: int

    @property
    def total(self) -> int:
        return sum(self.samples.values())

    def share(self, names) -> float:
        """The share of the samples in names (0-1)."""
        return sum(n for f, n in self.samples.items() if f in names) / max(self.total, 1)

    @property
    def busy(self) -> float:
        """The share outside the idle loop (0-1): the CPU that idle doesn't have."""
        return 1.0 - self.share(IDLE)

    def top(self, n: int = 20, idle: bool = False) -> list[tuple[str, float]]:
        """The n functions with the most samples and their shares, the idle loop's left out
        unless idle."""
        total = max(self.total, 1)
        return [(f, c / total) for f, c in self.samples.most_common() if idle or f not in IDLE][:n]

    def report(self, n: int = 20) -> str:
        idle, user = 100 * self.share(IDLE), 100 * self.share({USER})
        lines = [
            f"{self.cycles:,} cycles, {self.total:,} samples, CPI {self.cycles / max(self.instret, 1):.1f}, "
            f"busy {100 * self.busy:.1f}% (idle loop {idle:.1f}%, user {user:.1f}%)"
        ]
        lines += [f"  {100 * s:5.1f}%  {f}" for f, s in self.top(n)]
        return "\n".join(lines)


def profile(soc, symbols: KernelSymbols, cycles: int, every: int = EVERY) -> Profile:
    """Runs the SoC for cycles, the PC sampled every `every` cycles."""
    samples: Counter[str] = Counter()
    start, instret = soc.cycle, soc.instret
    end = start + cycles
    while soc.cycle < end:
        soc.run(min(every, end - soc.cycle))
        samples[symbols.name(soc.pc)] += 1
    return Profile(samples, soc.cycle - start, soc.instret - instret)
