# VUX9K

[![CI](https://img.shields.io/github/actions/workflow/status/takayuki-nagata/VUX9K/ci.yml?branch=main&event=push&label=CI)](https://github.com/takayuki-nagata/VUX9K/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![nightly](https://img.shields.io/github/actions/workflow/status/takayuki-nagata/VUX9K/ci.yml?branch=main&event=schedule&label=nightly)](https://github.com/takayuki-nagata/VUX9K/actions/workflows/ci.yml?query=event%3Aschedule)
[![release](https://img.shields.io/github/v/release/takayuki-nagata/VUX9K)](https://github.com/takayuki-nagata/VUX9K/releases/latest)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue)](#license)
<br>
[![HDL: Veryl](https://img.shields.io/badge/HDL-Veryl-orange)](https://github.com/veryl-lang/veryl)
[![ISA: RISC-V RV32IMA](https://img.shields.io/badge/ISA-RISC--V%20RV32IMA-283272?logo=riscv)](https://riscv.org/)
[![ISA: Nand2Tetris Hack](https://img.shields.io/badge/ISA-Nand2Tetris%20Hack-555555)](https://www.nand2tetris.org/)
[![board: Tang Nano 9K](https://img.shields.io/badge/board-Tang%20Nano%209K%20%28GW1NR--9%29-blue)](https://wiki.sipeed.com/hardware/en/tang/Tang-Nano-9K/Nano-9K.html)
[![OS: Linux (noMMU)](https://img.shields.io/badge/OS-Linux%20%28noMMU%29-fcc624?logo=linux&logoColor=black)](#linux-on-the-board)
[![RTOS: Zephyr](https://img.shields.io/badge/RTOS-Zephyr-7929d2?logo=zephyrproject)](https://www.zephyrproject.org/)
[![firmware: Rust](https://img.shields.io/badge/firmware-Rust-b7410e?logo=rust)](https://www.rust-lang.org/)

**VUX9K** (Veryl Unified eXecution on Tang Nano 9K) is an open-source **Dual-ISA (RISC-V RV32IMA & Nand2Tetris Hack 16-bit) System-on-Chip (SoC)** written 100% in **[Veryl](https://github.com/veryl-lang/veryl)** targeting the **Sipeed Tang Nano 9K** FPGA board (Gowin GW1NR-9). On it runs **[VUX9K Linux](#linux-on-the-board)**, a noMMU Linux 7.3 distribution of its own that makes the board a small standalone computer: a user with its home on the microSD card, vi and the UNIX text tools, MicroPython, the LEDs as a system monitor, a check of a card that lost power, and files to and from the host over the serial port.

The SoC features a multi-cycle Unified CPU core capable of seamlessly executing both standard **32-bit RISC-V RV32IMA** instructions (machine and user modes) and **16-bit Nand2Tetris Hack** machine code, integrated with a hardware MicroSD SPI master (3 MHz after card init), full-duplex UART with LiteX liteuart's registers and its receive and transmit interrupts, a CLINT-compatible 64-bit timer with the software interrupt, GPIO, 8 MB of PSRAM, and a **two-stage boot**: a bare-metal Rust first stage in the bitstream loads the second stage, `\VUX9K\STAGE2.BIN`, from the MicroSD card's FAT32 partition into the PSRAM.

Around it: the Linux kernel and its card's programs in every release, **Zephyr RTOS** board support for the real board (C or Rust applications; the UART on Zephyr's own interrupt-driven liteuart driver), a **cycle-accurate Rust emulator** checked instruction by instruction, cycle counts included, against the RTL, and [releases](https://github.com/takayuki-nagata/VUX9K/releases) with everything needed to write applications without building the SoC ([`docs/APP_DEVELOPMENT.md`](docs/APP_DEVELOPMENT.md)).

---

## Linux on the board

The board runs **VUX9K Linux**, a small distribution of its own on a noMMU Linux 7.3: upstream's
kernel with eight small patches of this tree and a userland built with buildroot 2026.08.1
(`linux_workspace/`). It makes the Tang Nano 9K a standalone computer, used over its serial port
from a terminal (`vux_tool.py monitor`). The second stage boots it from the card (`linux` at
`s2> `), and the kernel then has all 8 MB of the PSRAM:

![VUX9K Linux on the board: the second stage's linux, the kernel's boot, then a Python script written in vi and run](docs/images/vux9k-linux.svg)

*Recorded on the board over its serial port (2026-11-28, b246769's kernel): the second stage's
`linux`, the kernel's boot to the shell, then a script written in vi on the board and run with
MicroPython. Pauses longer than 0.8 s are cut to 0.8 s (the load, the boot's waits, the first
runs of vi and MicroPython from the card), so the 29 s from `linux` to the prompt take ~12 s
here. The banner's version is the build's `git describe`, a commit for CI's kernels.*

- **A user and a home on the card**: the shell logs in by itself as `dev`, in `/mnt/sd/home/dev`,
  which Linux creates at the first boot; `root` runs a command as root. `reboot`, `halt` and
  `poweroff` work as they should. The clock and the time zone are kept on the card across boots.
- **Tools on the card**: vi and less, grep, sed, awk, sort, find, diff, tar and more, as small
  busyboxes in `\VUX9K\LINUX\BIN\` (the shell's busybox is in the kernel's initramfs).
- **MicroPython** 1.29.0 (the unix port) with its REPL, run as `python`, and the bc calculator in
  Python (bc_clone_py).
- **The LEDs**: the kernel's heartbeat, a system monitor in Rust showing the CPU, the memory or
  the load as a bar (button S2 switches between them), and the card's accesses.
- **The card checked**: one that was not cleanly unmounted (a power cut) is checked at the next
  boot, and lost clusters are freed.
- **Files from the host**: `vux_tool.py linux-put`, `linux-get` and `linux-put-tree` copy files
  through the console while the shell runs.

### Try it

With a [release](https://github.com/takayuki-nagata/VUX9K/releases)'s
`vux9k-<tag>-linux-x86_64.tar.gz` (the bitstream, the second stage, `vux_tool.py`) and
`vux9k-<tag>-kernel.tar.gz` (the kernel and the card's programs), a board with a FAT32 microSD
card in it, openFPGALoader and Python 3 with pyserial:

```sh
tar -xzf vux9k-<tag>-linux-x86_64.tar.gz && tar -xzf vux9k-<tag>-kernel.tar.gz
openFPGALoader -b tangnano9k -f vux9k-<tag>/bitstream/pack.fs     # the bitstream into the flash
python3 vux9k-<tag>/tools/vux_tool.py install-stage2 vux9k-<tag>/sd/VUX9K/STAGE2.BIN
python3 vux9k-<tag>/tools/vux_tool.py put-tree vux9k-<tag>-kernel/VUX9K VUX9K   # ~9 min the first time (the Image ~6.5 min)
python3 vux9k-<tag>/tools/vux_tool.py linux      # the second stage's linux
python3 vux9k-<tag>/tools/vux_tool.py monitor    # the console: Ctrl+] q leaves it
python3 vux9k-<tag>/tools/vux_tool.py linux-time # at the prompt: the host's clock and zone
```

`put-tree` skips the files the card already has the same, so a new kernel later puts only what
changed. The second stage reads the kernel in 14.3 s, and the kernel reaches the prompt 14.4 s
later (29.4 s from the bitstream's load; the first boot of a card also creates the home and
extracts MicroPython's modules). After a `reboot` at the shell, or Button S1 (the board's
reset), the stages boot again, and `linux` at `s2> ` (or `vux_tool.py linux`) starts the kernel
once more. From the source, `make linux-dist` builds the same tree into `build/linux-dist/`
(`VUX9K/LINUX/`: the card's table below), and the same `put-tree build/linux-dist/VUX9K VUX9K`
puts it on the card. If ModemManager runs on the host, install `tools/70-vux9k-board.rules`
first (docs/APP_DEVELOPMENT.md, section 1).

### The user and the shell

The shell runs as the user `dev` (uid 1000; no login, no password), in its home on the card,
`/mnt/sd/home/dev`, which Linux creates at the first boot from a card without it (with a
`.profile`, read at each start of the shell, and a sample `hello.sh`); the prompt is
`dev@vux9k:~$ `. Every file on the card is `dev`'s. Root is `root COMMAND` (a command as root,
e.g. `root umount /mnt/sd` after a `cd /`) or `root` alone (a root shell, prompt
`root@vux9k:~# `, `exit` back); `reboot`, `halt` and `poweroff` work as `dev`. `dev` is root in effect: `root`
asks for no password, and `root COMMAND` keeps `dev`'s environment and PATH, which includes the
card's writable `VUX9K/LINUX/BIN`. The split guards against mistakes (a stray write to a device
or the initramfs), not against an attacker.

The login shell has `HOME=/mnt/sd/home/dev`, `EDITOR=vi` and `TERM=vt100`; vi writes LF lines.
The shell keeps a history (up and down arrows, the last 32 lines, saved in `~/.hush_history`),
and `vuxhelp` prints a page on all this (`help` lists the shell's builtins). `/tmp` and `/run`
are RAM.

`reboot` at its shell stops every process, unmounts the card and soft-resets the SoC
(upstream's `syscon-reboot` on GPIO `0xC`): the first stage boots the second stage from the
card, and `linux` there boots the kernel again. `halt` and `poweroff` stop the CPU after the
same unmount; Button S1 (the board's reset) then starts the boot again.

### The card

The kernel drives the SD card itself (upstream `mmc_spi` on this tree's driver for the SPI
master, polled) and mounts its FAT32 partition on `/mnt/sd`, read and write; the stages read
what it writes. A card that was not cleanly unmounted (a power cut or a bitstream load while
Linux had it mounted: FAT32's dirty bit) is checked before that mount by the card's `fatcheck`,
which frees lost clusters and clears the bit when that is all it finds; anything else it
reports (`init: card check: problems, run fsck.fat on a PC`) and leaves the card as it is, and
Linux boots on. The card is mounted with `utf8`: long names a PC wrote in other scripts read as
UTF-8.

### The LEDs and the system monitor

The board's six LEDs are the kernel's LED class: `/sys/class/leds/led0` (the kernel's
`heartbeat` trigger, faster under load), `led1`-`led4`, the bar of `sysmon`, a system monitor
(Rust) that init starts at boot, and `led5` (`mmc0`: the card's accesses). The bar shows the
CPU's use in quarters, and with the button S2 the memory in use and then the 1-minute load
(`sysmon -m cpu|mem|load -i MS -v`; init's runs as root: `ledctl off` stops it and frees its
LEDs). Any LED takes another trigger (`echo timer > /sys/class/leds/led0/trigger`, `none`) or a
value (`echo 1 > .../brightness`).

### The tools and MicroPython

The text tools are small busyboxes in `\VUX9K\LINUX\BIN\` on the card, run by their applets'
names: `vi` and `less`, `grep`/`egrep`, `sed`, `sort`/`uniq`/`cut`/`tr`/`tail`, `awk`,
`expr`/`dc`, `find`/`xargs`/`diff`/`cmp`/`stty`, `date`, `tar`. A tool's first run reads it from the
card (seconds), later ones come from the page cache. Beside them are sample shell scripts,
among them `meminfo` (the free memory and its largest blocks) and `ledctl` (the LEDs' triggers,
`ledctl led0 timer`, and sysmon's mode, `ledctl cpu|mem|load|off`), and `python`, which runs
MicroPython (`MPY`), dropping the kernel's caches first when it sees no free 512 kB block of
RAM for it; if the kernel still finds none, the console shows its allocation failure and `MPY`
dies with SIGSEGV: reboot (run it as a command of its own: in a subshell `( ... )` or a
pipeline `... | python` the extra shells take that memory).

### The clock

The SoC has no real-time clock: Linux's clock starts at 1970 until `vux_tool.py linux-time`
sets it from the host (`settime EPOCH [OFFSET-MINUTES [ZONE-NAME]]` at the shell does the
same). The card keeps it in `\VUX9K\LINUX\CLOCK`: Linux saves the clock there at `reboot`,
`halt` and `poweroff` and sets it from there at boot, adding the time since the save across a
`reboot` (the SoC's timer keeps counting through the soft reset); after a power cut or a
bitstream load it starts at the time last saved. The offset east of UTC that `settime` keeps is
the shell's `TZ` and the card's FAT time stamps' zone (vfat's `time_offset`), so a PC shows the
files' times right; the host's abbreviation (JST) is the zone's name `date` shows, or the
offset (`+0530`) when the host has none of 3 to 6 letters. Linux takes both from the next boot.

### Typing and moving files

Type at the shell with `vux_tool.py monitor` ("Host Tooling" below): its pacing keeps a paste from overrunning
the UART's RX FIFO and leaves vi's arrow keys whole; without it (`--paste-gap-ms 0`, or a
terminal program sending at full speed) a paste of more than a few lines loses bytes.

`vux_tool.py linux-put` and `linux-get` (or the monitor's Ctrl+] p and g) move a file between
the host and the board while the shell runs: they type `vuxlink recv PATH` or `vuxlink send
PATH` at its prompt, which holds the console for the transfer. `vux_tool.py linux-put-tree SRC
DEST` puts a directory's files into the board's (made with `mkdir -p`; those the same there, by
vuxlink's list and sum, skipped). These are for small files: paced to at most ~1.3 KB/s to the
board (a 4 KB `linux-put` took 5.8 s on the board, 707 B/s, and a `linux-get` 1.6 s, ~2.5 KB/s),
while the kernel and MicroPython go with the second stage's `put` (`put-tree` above, ~9 KB/s).

### The kernel and its memory

The kernel is upstream's 7.3 with upstream's drivers where one fits (`liteuart` for the UART,
`mmc_spi` for the card, `gpio-mmio` and `gpio-leds`, `syscon-reboot`) and this tree's patches
(`linux_workspace/kernel/patches/`): the SD card's SPI controller (polled), smaller queues and
pools for the card and the block layer, mmc_spi's search for a block's token 16 bytes at a time,
no readahead of a directory's cluster in vfat (each one cost a card read per sector), the UART's
interrupt (the SoC's MEIP as an interrupt controller), and two to the noMMU memory: an exec's
copy allocated movable, and the page cache dropped once for an exec that finds no block. noMMU
copies a whole program into one contiguous block of RAM at each exec, so what can run is set by
the **largest free block**, not by the free total: after the boot MemFree is 3,240 kB (MemTotal
5,136 kB: the kernel's Image and what it reserves take the rest of the 8 MB), with free blocks
of 256 KB (order 6) and up `6:1 7:3 8:1` (one of order 6, three of 7, one of 8); busybox's exec
takes a 256 KB block, MicroPython's a 512 KB one. The kernel's Image is ~3.6 MB, its initramfs
(init, busybox, the system monitor) inside it. [`docs/agents/linux.md`](docs/agents/linux.md)
has the details: the memory budget, the patches, what was measured and why.

---

## Architecture Overview

```
+-----------------------------------------------------------------------------------+
|                                 Tang Nano 9K FPGA                                 |
|                                                                                   |
|  +-----------------------------------------------------------------------------+  |
|  |                     Unified Dual-ISA Core (unified_cpu)                     |  |
|  |                                                                             |  |
|  |   +-----------------------+     +-------------------+     +-------------+   |  |
|  |   |  ISA mode register    | --> |  Multi-Cycle FSM  | --> | Shared ALU  |   |  |
|  |   | (RV32IM / Hack 16-bit)|     | (FETCH->EXEC->MEM)|     | (32-bit ops)|   |  |
|  |   +-----------------------+     +-------------------+     +-------------+   |  |
|  |               |                                                  |          |  |
|  |   +-----------------------+                         +-------------------+   |  |
|  |   | Hack uOp Translator   |                         | 32 x 32b Regfile  |   |  |
|  |   | (A, D, M, JMP decode) |                         | (Distributed RAM) |   |  |
|  |   +-----------------------+                         +-------------------+   |  |
|  +-----------------------------------------------------------------------------+  |
|                                        |                                          |
|                       Address decoder (the bus waits for the PSRAM)               |
|      +---------------+-----------------+------------+------------+----------+     |
|      |               |                 |            |            |          |     |
|  +-------+   +--------------+     +--------+   +--------+    +-------+  +------+  |
|  |  16KB |   | I-cache 16KB |     |  UART  |   | Timer  |    |   SD  |  | GPIO |  |
|  |  ROM  |   | D-cache  2KB |     | 115200 |   | 64-bit |    |  SPI  |  | LEDs |  |
|  +-------+   +--------------+     +--------+   +--------+    +-------+  +------+  |
|      |               |                 |            |            |          |     |
|      |       soc_xmem_bridge           |            |            |          |     |
|      |       psram_controller          |            |            |          |     |
|      |               |                 |            |            |          |     |
|      |        +------------+           |            |            |          |     |
|      |        | 8MB PSRAM  |           |            |            |          |     |
|      |        +------------+           |            |            |          |     |
+-----------------------------------------------------------------------------------+
       |                                 |            |            |          |
 [Reset/Boot]                       [USB-UART]   [mtime/cmp]   [MicroSD]  [LEDs/S2]
```

### Clock

The SoC runs at **18 MHz** (`soc_pkg::CLK_HZ`): `board_top` feeds the board's 27 MHz
crystal through the GW1NR-9's rPLL (27 x 2 / 3) and holds the SoC in reset until the
PLL locks. Everything clock-derived follows from it: UART 156 clocks per bit, SD SPI
391 kHz during card init and 3 MHz after it, `mtime` 18 ticks per microsecond (the firmware's delays, the
Zephyr board's timebase), and the emulator's cycle timing. Simulations drive
`soc_top` at 18 MHz directly; only synthesis goes through `board_top`.

Why not 27 MHz: nextpnr's STA passed every placement tried at 27 MHz (post-route Fmax
33-39 MHz), yet all of them failed on the board: wrong `add`/`sub`/shift results, or
no output at all. Placed and routed once and then only the PLL divider changed (identical
placement and routing), the same five placements passed a CPU self-test at 24, 20.25 and
18 MHz and failed at 27 MHz. The open-source timing model is therefore optimistic
here by more than a third, so `make sta` checks the 18 MHz clock against a 27 MHz
target (`STA_FREQ` in the `Makefile`, 1.5x). A passing STA is still not proof that a
bitstream works; test it on the board.

---

## Lineage & Original Projects

The RTL modules in this repository were originally authored in VHDL-2008 and have been fully ported to modern Veryl:

- **CPU Core (`unified_cpu`)**: Ported from [`takayuki-nagata/hack_cpu`](https://github.com/takayuki-nagata/hack_cpu)
  - Unified datapath supporting both **RISC-V RV32IMA** with machine and user modes (32-bit) and **Nand2Tetris Hack** (16-bit) execution; the ISA is chosen at each soft reset (RV32 from power-on). Multiply and divide (`rv32m_muldiv`) take one bit per cycle: every M instruction takes 35 cycles, whatever its operands.
- **UART Controller (`uart_controller`)**: Ported from [`takayuki-nagata/uart_controller`](https://github.com/takayuki-nagata/uart_controller)
  - Parameterized baud rate clock timer (18.0 MHz -> 115200 bps), 8N1 serial framing, and dual 32-entry synchronous TX/RX FIFOs.
- **Arbitrary-Precision Math Engine & REPL (`vendor/bc_clone_rs`)**: Submodule from [`takayuki-nagata/bc_clone_rs`](https://github.com/takayuki-nagata/bc_clone_rs)
  - Embedded `bc_core` arbitrary-precision arithmetic engine with 10/10 math test suite running atop Zephyr RTOS. At about 260 KB it runs on the board from the PSRAM (`make build-zephyr`, `\VUX9K\APPS\BC.BIN` started by the second stage's `run`), through the caches in front of it: about 1 s from its start to the first `bc> ` (14.5M cycles on the emulator, which the RTL matches cycle for cycle).
- **MicroPython (`make build-micropython`)**: [MicroPython](https://micropython.org)'s Zephyr port, from its release tarball (fetched into `vendor/`, not part of this repository)
  - Its REPL on the board's UART, run from the PSRAM like bc (`\VUX9K\APPS\MPY.BIN`, ~351 KB): about 20 ms from its start to the first `>>> ` (0.32M cycles on the emulator, which the RTL matches cycle for cycle); Ctrl-C stops a running program. The port's full configuration less networking and sensors: arbitrary-precision integers, `time`, f-strings, a 256 KB heap.
  - [bc_clone_py](https://github.com/takayuki-nagata/bc_clone_py), the bc calculator in pure Python, frozen into the image (fetched like MicroPython, at a pinned commit): `import bc_clone; bc_clone.repl(mathlib=True)` (`quit` returns to `>>> `), `import bc_selftest; bc_selftest.run()` (16 cases, ~11 s on the board). A bc line takes about 0.2-0.5 s (4-9M cycles on the emulator; `4*a(1)` at scale 20 took 0.5 s on the board).
- **VUX9K Linux (`linux_workspace/`)**: [Linux](https://kernel.org) 7.3 and [buildroot](https://buildroot.org) 2026.08.1 from their release tarballs (fetched into `vendor/`, sha256-pinned)
  - The kernel as upstream's noMMU riscv32 with upstream's drivers (liteuart, mmc_spi, gpio-mmio, gpio-leds, syscon-reboot), a configuration fragment, a device tree and eight small patches; buildroot's uClibc-ng toolchain and [BusyBox](https://busybox.net) (the shell and, on the card, the text tools and vi), with this tree's own init, system monitor, card check and file link (C and Rust), and MicroPython's unix port with bc_clone_py's modules.
- **Hack Toolchain & C Firmware (`hack_demo`)**: Powered by [`takayuki-nagata/hack_tools`](https://github.com/takayuki-nagata/hack_tools) (`has` assembler & `m2h` transpiler)
  - 16-bit C and Hack assembly firmware testing recursive arithmetic, Fibonacci, array manipulations, and MMIO UART output.

---

## Memory & MMIO Register Map

### System Address Space
| Address Range | Size | Component | Description |
|:---|:---|:---|:---|
| `0x0000_0000` - `0x0000_3FFF` | 16 KB | **Boot ROM** | Hardware `RESET_VECTOR` (`0x0000_0000`); the first stage (see [Two-stage boot](#two-stage-boot-the-first-stage-and-the-sd-card)), from the bitstream, and power-on and every soft reset into RV32 start it. Read-only: stores to it are ignored, so only a new bitstream changes it. Eight of the GW1NR-9's 26 block RAMs (the SoC uses 18, the PSRAM's caches the other 10) |
| `0x2000_0000` - `0x2000_FFFF` | 64 KB | **CLINT** | SiFive's CLINT layout (`riscv,clint0`), one hart: `0x0000` `msip` (bit 0, the machine software interrupt `mip.MSIP`; the other bits read 0), `0x4000`/`0x4004` `mtimecmp` lo/hi, `0xBFF8`/`0xBFFC` `mtime` lo/hi (64-bit, counting every SoC clock, 18 MHz; writable). The timer interrupt (`mip.MTIP`) is pending while `mtime >= mtimecmp`; `mtimecmp` resets to all ones. 32-bit registers: a byte or halfword store writes its whole word with the store's replicated data. Every other offset reads 0 and ignores writes. Only power-on resets these registers, not a CPU soft reset |
| `0x4000_0000` - `0x4000_00FF` | 256 B | **UART Controller** | 115200 bps 8N1, 32-byte TX and RX FIFOs, LiteX liteuart's registers (`litex,uart0` / `litex,liteuart`), one 32-bit word each (byte enables are not looked at: a byte load reads, and a byte store writes, the register it falls in): `0x00` RXTX (read pops a received byte, or reads 0 when the RX FIFO is empty; write sends one; a write while the TX FIFO is full is dropped), `0x04` TXFULL, `0x08` RXEMPTY, `0x0C` EV_STATUS (bit 0 TX: the TX FIFO isn't full, bit 1 RX: the RX FIFO isn't empty; writes ignored), `0x10` EV_PENDING (EV_STATUS while EV_ENABLE is 0, EV_STATUS & EV_ENABLE otherwise; writes ignored: liteuart polling without an interrupt never writes EV_ENABLE and reads EV_PENDING from a timer, so it needs the levels there (this tree's Linux takes the interrupt); Zephyr's console ISR loops while `irq_is_pending` (EV_PENDING) shows an event, so once anything is enabled a disabled TX bit, nearly always 1, must not show), `0x14` EV_ENABLE (bits 1:0, read/write), `0x18` TXEMPTY (the TX FIFO is empty; the byte being sent isn't in it), `0x1C` RXFULL (bit 0 of each). `0x20`-`0xFC` read 0 and ignore writes. **The events are levels**, not LiteX's latched, write-1-to-clear events (its EventSourceProcess): they follow the FIFOs, so nothing needs clearing (the upstream Linux and Zephyr drivers' write of EV_RX to EV_PENDING after each byte does nothing). The machine external interrupt is pending while `EV_ENABLE & EV_STATUS` isn't 0 (never with EV_ENABLE 0, whatever EV_PENDING shows) (`mip.MEIP`; taken when `mie.MEIE` and `mstatus.MIE` are set): RX while bytes wait, TX while the TX FIFO has room, so a driver disables TX when it has nothing to send. EV_ENABLE is 0 after power-on and after every soft reset; the FIFOs keep their bytes across a soft reset. There are no error bits: a byte that arrives with the RX FIFO full is dropped and a frame with a low stop bit is received, neither shown anywhere. Up to v0.3.x the UART had other registers (`0x0` data, `0x4` status: bit 0 `rx_empty`, bit 1 `tx_full`, bits 2-3 sticky `overrun`/`frame_err`; the interrupt whenever the RX FIFO held data) |
| `0x4000_2000` - `0x4000_200F` | 16 B | **MicroSD SPI Master** | SPI TX/RX data (`0x0`), CS (`0x4`), busy (`0x8`), SCLK divider (`0xC`): half period in clocks, bits 7:0, resets to 23 (391 kHz, for card init); writes below 3 (3 MHz, the fastest the MISO synchronizer can read) set 3. The first stage initializes the card at 23 and switches to 3 when the card is ready. Writes while busy are ignored (all registers): wait for busy to clear first. Only power-on resets the registers, not a CPU soft reset |
| `0x4000_3000` - `0x4000_300F` | 16 B | **GPIO Controller** | `0x0`: the 6 onboard LEDs, bit n = LED n, 1 = on (the pins are active-low; the controller inverts), reads back; `0x4`: bit 0 = the user button S2 (pin 3), 1 while pressed; offset `0x8` is the ISA for the next soft reset (bit 8 valid, bit 0: 1 = RV32, 0 = Hack; valid clears once a soft reset has used it); offset `0xC` is a soft-reset trigger — writing `0x5A5A_A55A` (or its short form `0x0000_A55A`) pulses `cpu_soft_rst`, resetting the CPU FSM/PC/CSRs to `RESET_VECTOR` without a full FPGA reload |
| `0x8000_0000` - `0x807F_FFFF` | 8 MB | **PSRAM** | The on-package PSRAM (W955D8MBYA, two 4 MB dies) through `psram_controller` ([`vendor/psram_controller`](vendor/psram_controller)): code and data, for RV32 and for Hack (its segments: [Hack Mode Address Space](#hack-mode-address-space-16-bit-word-addresses)). Fetches go through a 16 KB instruction cache (direct-mapped, 512 lines of 8 words: the address bits `[13:5]` pick the line, so code 16 KB apart competes for it): a hit takes no more cycles than a fetch from the ROM, and a miss fills the line from the PSRAM in one burst, 49 cycles more. Loads and stores go through a 2 KB data cache (direct-mapped, write-back and write-allocate, 64 lines of 8 words: the address bits `[10:5]` pick the line, so data 2 KB apart competes for it): a hit takes no more cycles than a load from the ROM, and a store that hits stays in the cache, with no PSRAM access. A load or store that misses fills the line from the PSRAM in one burst: 49 cycles more, or 99 when the line it replaces holds stores, which are written back first. Every store to the PSRAM invalidates the whole instruction-cache line at its index, and a fetch that misses the instruction cache while the data cache holds its line with stores not yet written back writes that line back first (100 cycles more in place of 49); the CPU is the only writer, so code stored there is fetched as stored; `fence.i` is still what RISC-V requires before running it, but the hardware doesn't depend on it. The 8 MB repeat every 8 MB through `0x8FFF_FFFF`; the PSRAM's own registers (ID/configuration) are not reachable. Contents are undefined at power-up: write before reading. The board's reset (Button S1) drops the stores the data cache still holds, which then never reach the PSRAM: after it, as after power-on, write before reading; a soft reset keeps them. Its power-up sequence ends inside the power-on reset, so it is ready from the first instruction. Applications the second stage's `run` starts load from `0x8000_0000` (the Zephyr board `vux9k`: its image from `0x8000_0000`, its RAM `0x8040_0000`-`0x806F_FFFF`); the first stage's data is at `0x806F_0000`, the second stage at `0x8070_0000` ([Two-stage boot](#two-stage-boot-the-first-stage-and-the-sd-card)) |

**Address decoding and aliases.** This describes how the hardware behaves, not an interface: applications use only the documented addresses and registers (the tables in this README; [Hardware revisions and compatibility](docs/APP_DEVELOPMENT.md#6-hardware-revisions-and-compatibility)). Only the address bits needed to tell the regions apart are decoded, so every region repeats and nothing raises an access fault:
- Data reads of `0x0xxx_xxxx` return the boot ROM, repeating every 16 KB; writes there are ignored.
- `0x2xxx_xxxx` is the CLINT repeating every 64 KB (bits `[15:2]` pick the register).
- In `0x4xxx_xxxx`, bits `[15:12]` pick the peripheral and bits `[3:0]` the register (the UART's bits `[7:2]`, so it repeats every 256 bytes); the rest are ignored. Page 1 (`0x4000_1000`) is unassigned: it was the system timer's (`mtime` at `0x0`/`0x4`, `mtimecmp` at `0x8`/`0xC`) until the CLINT replaced it.
- `0x8xxx_xxxx` is the PSRAM repeating every 8 MB (`0x8080_0020` is the same word as `0x8000_0020`). Instructions are fetched from it too; a fetch from any other address outside the ROM returns the ROM word of its low address bits.
- Anything else reads as 0 and ignores writes. (`0x2xxx_xxxx`, the CLINT's region now, was an 8 KB data RAM until the hardware revision with the boot ROM; programs that used it, or wrote code into `0x0000_0000`, keep their data and code in the PSRAM.)

### RV32 CSRs
RV32A is word-sized and atomic against everything, as the CPU is the only bus master: an AMO takes 5 cycles plus the data cache's wait for its load (its store then hits), LR a load's cycles, SC a store's, or 2 when it fails. The reservation is one word, compared exactly, cleared by any SC or trap; a store doesn't clear it. On MMIO an AMO reads and writes like a load and a store (the UART's RXTX pops one byte and sends one).

The CPU has machine and user modes, and no PMP: U-mode reaches all memory and MMIO. In U-mode every CSR access is illegal (`mcounteren` is 0, so also `cycle`, `time` and `instret`), as are MRET and, under `mstatus.TW`, WFI; ECALL from U is `mcause` 8, and M-level interrupts are taken whatever `mstatus.MIE` says. In M-mode, accessing any CSR not listed here raises an illegal-instruction exception (`mcause` 2), as does writing a read-only one:

| CSRs | Notes |
|:---|:---|
| `mstatus` (`0x300`), `mie` (`0x304`), `mtvec` (`0x305`), `mscratch` (`0x340`), `mepc` (`0x341`), `mcause` (`0x342`), `mtval` (`0x343`) | `mstatus` keeps MIE, MPIE, MPP (WARL: writing 3 selects M, anything else U; M after reset, U after an MRET), TW, and MPRV (kept without an effect: no PMP, no MMU; an MRET into U clears it); `mie` only MSIE/MTIE/MEIE; `mtvec` is direct mode only |
| `mcounteren` (`0x306`), `menvcfg` (`0x30A`), `menvcfgh` (`0x31A`) | Read 0, writes ignored: the counters are M-only, and no `menvcfg` field applies |
| `misa` (`0x301`), `mip` (`0x344`) | Read-only in practice: writes are ignored. `misa` reads `0x4010_1101` (RV32, I, M, A and U; `0x4000_0100`, without M, A and U, before v0.4) |
| `mcycle`/`mcycleh`, `minstret`/`minstreth` (`0xB00`/`0xB80`/`0xB02`/`0xB82`) | 64-bit, writable; `minstret` counts RV32 instructions that complete without trapping |
| `cycle`, `time`, `instret` and their `h` halves (`0xC00`-`0xC02`, `0xC80`-`0xC82`) | Read-only; `time` is the timer's `mtime` |
| `mvendorid`, `marchid`, `mimpid`, `mhartid`, `mconfigptr` (`0xF11`-`0xF15`), `mstatush` (`0x310`), `tselect`/`tdata1`-`tdata3` (`0x7A0`-`0x7A3`) | Read 0 (no debug triggers); writes to `mstatush` and the trigger registers are ignored |
| `mcountinhibit` (`0x320`), `mhpmevent3`-`31` (`0x323`-`0x33F`), `mhpmcounter3`-`31` and their `h` halves (`0xB03`-`0xB1F`, `0xB83`-`0xB9F`) | Read 0, writes ignored: no performance-monitoring events (the spec requires these CSRs to exist) |

Interrupts: timer (`MTI`, cause 7) from `mtime >= mtimecmp`, software (`MSI`, cause 3) while the CLINT's `msip` is 1 (from the instruction after the store that sets it), external (`MEI`, cause 11) while one of the UART's events that EV_ENABLE enables is on (RX: the RX FIFO holds data; TX: the TX FIFO has room). When several are pending and enabled, `MEI` is taken first, then `MSI`, then `MTI`.

### Hack Mode Address Space (16-bit word addresses)
Hack's memory is in the PSRAM, in two segments, through the same caches and with the same
waits as RV32's PSRAM accesses (a fetch that misses 49 cycles more, a load or store that
misses the data cache 49 more, or 99 when its line is written back first; hits nothing
more):
- **Instructions**: the 64 KB at `0x8000_0000` (the I segment). The Hack PC is a byte address
  (an instruction is 2 bytes; a jump goes to `A * 2`) and its low 16 bits pick the byte, so
  the segment repeats every 64 KB of PC. Instructions are packed two per 32-bit word (first
  instruction in the low half, as `scripts/bin2hex.py` and `vux_tool.py mkv4 --mode hack` do).
  A Hack program starts at PC 0, the segment's first word.
- **Data**: Hack word `A` below `0x6000` is the 32-bit PSRAM word at `0x8002_0000 + 4 * A`
  (the D segment, 96 KB of its 128 KB), written whole (Hack's registers are 32 bits wide).

The data side:

| Address | Component | Notes |
|:---|:---|:---|
| `0x0000` - `0x5FFF` | **RAM** | The D segment in the PSRAM: 24K words, each its own (no alias) |
| `0x6000` | **UART RXTX** | Read: received byte (pops the RX FIFO; 0 when it is empty). Write: byte to send |
| `0x6001` - `0x6003` | **UART TXFULL, RXEMPTY, EV_STATUS** | The RV32 registers at `0x04`, `0x08`, `0x0C` (word `k` is offset `4k`); read-only. Hack has no interrupts, so EV_ENABLE isn't reachable (up to v0.3.x the three words were the status register) |
| `0x6004` - `0x600F` | **GPIO** | Register = address bits `[3:0]`: `0x6004` button (1 = pressed), `0x6008` ISA for the next soft reset, `0x600C` soft reset in progress (read) and trigger (write). The LED register (GPIO `0x0`) is unreachable from Hack mode. To soft-reset, store the short key `0x0000_A55A`: an `@n` holds at most `0x7FFF`, but Hack registers are 32 bits wide in this CPU, so `0x255A + 0x4000 + 0x4000` forms it (`!0x5AA5` gives `0xFFFF_A55A`, which is ignored) |
| other | unmapped | Reads 0, writes ignored |

**ISA selection.** Power-on starts RV32IM, at `0x0000_0000` (the first stage). The ISA changes only at a soft reset: a loader that soft-resets into a program gives its ISA in GPIO register `0x8` first (`0x100` = Hack, `0x101` = RV32IM), and the CPU starts in it at address 0; a soft reset without a mode starts RV32IM, so a Hack program that soft-resets (`0x0000_A55A` to `0x600C`) without writing `0x6008` goes back to the first stage. To start a Hack program, put it into the I segment (`0x8000_0000`), write `0x100` to `0x4000_3008` and the soft-reset key to `0x4000_300C`, as the second stage's `run` does.

### Two-stage boot: the first stage and the SD card

The **first stage** (`firmware/stage1`, at most 16 KB) is in the bitstream, the boot
ROM's contents; a board gets a new one only with a new bitstream. At power-on and at every soft
reset it prints its banner and then, unless Button S2 is held or a key arrives within
100 ms, loads `\VUX9K\STAGE2.BIN` from the card's first partition (FAT32; 8.3 names) into
the PSRAM, checks its header and CRC, and starts it with `a0` = 1 on an SDHC card (else 0),
`a1` = the FAT32 partition's first LBA (0 if none was mounted), `a2` = the first stage's
version. When `STAGE2.BIN` is missing, broken or too old it starts `STAGE2.OLD`, the previous one.
Too old is a v4 header version below 10 (`fw_common::boot::MIN_STAGE2_VERSION`): those second
stages read `mtime` at `0x4000_1000`, before the timer moved to the CLINT (that page is
unassigned now), or use the UART's registers before liteuart's. The first stage
refuses them with `[BOOT] STAGE2.BIN: too old, needs v10 (install-stage2): v<n>`, also for a
RAM boot, and stays at its prompt, from where `vux_tool.py install-stage2` works. The
second stage's `install` refuses them too.
Its data and stack are in the PSRAM below the second stage (`0x806F_0000`-`0x806F_FFFF`).

The **second stage** is a VUX9 v4 file of RV32 code that loads in the top 1 MB of the
PSRAM (`0x8070_0000`-`0x807F_FFFF`). `firmware/stage2` is the file manager and application
launcher at the `s2> ` prompt ("The second stage's prompt" below): it works on the card's
files, receives files and second stages over the UART, and starts applications and a Linux
kernel from the card. It installs a second stage with `fat::stage2::install`: the new file is written as
`STAGE2.NEW` and read back, the current `.BIN` becomes `.OLD`, then `.NEW` becomes `.BIN`, so
one of them stays bootable whenever power fails. The first stage writes nothing to the
card.

**The card**: FAT32 in the first partition of an MBR (type `0x0B` or `0x0C`; an SDXC card
formatted exFAT, or an SDSC card formatted FAT16, must be reformatted as FAT32; a GPT card or
one formatted without a partition table is refused). What VUX9K uses is in the directory `VUX9K` in its root, and Linux's user's home in `home`:

| Path | What |
|:---|:---|
| `\VUX9K\STAGE2.BIN` | The second stage the first stage boots (a release ships it as `sd/VUX9K/STAGE2.BIN`; a PC can copy it there, or `vux_tool.py install-stage2` installs it and makes `\VUX9K\` if it is missing) |
| `\VUX9K\STAGE2.OLD` | The previous one, booted when `STAGE2.BIN` is missing, broken or too old |
| `\VUX9K\APPS\` | Applications as VUX9 v4 files, started by the second stage's `run` (a release ships the demos as `sd/VUX9K/APPS/`) |
| `\VUX9K\LINUX\Image`, `\VUX9K\LINUX\vux9k.dtb` | A noMMU Linux kernel and its device tree as `make linux` builds them (`build/linux/arch/riscv/boot/Image`, `build/linux/vux9k.dtb`), copied unchanged; the second stage's `linux` boots them (a release ships them, with `BIN\` and `PYLIB.*` below, in `vux9k-<tag>-kernel.tar.gz`, whose `VUX9K/` `vux_tool.py put-tree` puts on the card: "Linux on the board") |
| `\VUX9K\LINUX\BIN\` | Programs for that Linux (`make linux-dist`'s `VUX9K/LINUX/BIN/`, e.g. `memprobe`, the text tools, MicroPython's `MPY`, `fatcheck`, the card's check that Linux runs at boot when the card was not cleanly unmounted): the kernel mounts the card's partition on `/mnt/sd` and has this directory on the shell's `PATH` |
| `\VUX9K\LINUX\BIN\python` | MicroPython's launcher for that Linux (a shell script): `python` (the REPL), `python FILE ARGS` or `python -c CODE` runs `MPY` with those arguments, dropping the kernel's caches first when it sees no free 512 kB block of RAM for it; if the kernel still finds none, the console shows its allocation failure and `MPY` dies with SIGSEGV: reboot. `PYTHON_DEBUG=1 python ...` shows what it saw and whether it dropped |
| `\VUX9K\LINUX\PYLIB.TAR`, `\VUX9K\LINUX\PYLIB.VER` | MicroPython's modules for that Linux as one tar archive and its version (`make linux-dist`'s; the modules' names are longer than 8.3); Linux extracts it into `\VUX9K\LINUX\PYLIB\` at the first boot after `PYLIB.VER` changed, where `MPY` imports them from |
| `\VUX9K\LINUX\CLOCK` | Linux's clock and time zone, which it saves at `reboot`, `halt` and `poweroff` and sets at boot (written by `vux_tool.py linux-time` first: "The clock" above) |
| `\home\dev\` | The Linux user's home (`/mnt/sd/home/dev`), which Linux creates at the first boot from a card without it, with a `.profile` and a sample `hello.sh` ("The user and the shell" above) |

The second stage reads FAT32 only, with 8.3 and long names (long names are read only, and
shown in ASCII with `?` for other characters); the files and directories it makes get 8.3
names.

#### VUX9 file header (64 bytes, v4)
A VUX9 file is a 64-byte header (`struct.pack("<IHHIIIIII32s", ...)`, little-endian)
followed by the payload, without padding:

| Offset | Field | Type | Value / Meaning |
|:---|:---|:---|:---|
| `0x00` - `0x03` | Magic Number | `u32` | `0x56555839` (`"VUX9"` ASCII) |
| `0x04` - `0x05` | Header Version | `u16` | `4`; any other value is rejected |
| `0x06` - `0x07` | Reserved | `u16` | `0`; any other value is rejected |
| `0x08` - `0x0B` | ISA Mode | `u32` | `0` = Nand2Tetris Hack 16-bit, `1` = RISC-V RV32IM (a second stage must be `1`) |
| `0x0C` - `0x0F` | Payload Length | `u32` | Bytes after the header; the file is exactly 64 + this |
| `0x10` - `0x13` | Load Address | `u32` | Where the payload goes; for a second stage inside `0x8070_0000`-`0x807F_FFFF` |
| `0x14` - `0x17` | Entry Point | `u32` | RV32: word-aligned, inside the loaded payload |
| `0x18` - `0x1B` | Payload CRC32 | `u32` | IEEE 802.3 CRC32 of the payload |
| `0x1C` - `0x1F` | Version | `u32` | The file's version (the first stage shows it) |
| `0x20` - `0x3F` | Name | `32 bytes` | NUL-padded ASCII |

`python3 tools/vux_tool.py mkv4 IN OUT --load-addr ADDR` wraps a binary in one.

---

## Host Tooling & the First Stage

**Host setup.** If ModemManager runs on the host (most desktop distributions start it),
install [`tools/70-vux9k-board.rules`](tools/70-vux9k-board.rules) as its comment shows:
otherwise ModemManager probes the board's JTAG port after every bitstream load, and the
board's USB bridge applies the probe's 57600 baud to the board's serial port too, so the
next session reads noise. Give the board its own USB port or hub: another full-speed device
busy on the same hub makes the bridge drop output. Both are described in
[`docs/APP_DEVELOPMENT.md`](docs/APP_DEVELOPMENT.md) (sections 1 and 5).

### 1. Host Utility: `vux_tool.py`

[`tools/vux_tool.py`](tools/vux_tool.py) provides host-side management over UART (supports `--port` e.g. `/dev/ttyUSB3`, `socket://localhost:4000` for the emulator, or `auto`, and `--baud`, default 115200; it warns when ModemManager can probe the board):

```bash
# 1. The card as the first stage sees it: SDHC/SDSC, the FAT32 volume, STAGE2.BIN/.OLD checked
python3 tools/vux_tool.py sd-info

# 2. Install a second stage as \VUX9K\STAGE2.BIN (it is RAM-booted first, then installs
#    itself; the previous one becomes STAGE2.OLD), and boot it
python3 tools/vux_tool.py install-stage2 build/firmware/stage2/STAGE2.BIN

# 3. RAM-boot a second stage without writing the card (development, recovery)
python3 tools/vux_tool.py run build/firmware/stage2/STAGE2.BIN

# 4. Wrap a binary in a VUX9 v4 header (an application: RV32 loads at 0x80000000 unless
#    --load-addr says otherwise, Hack at offset 0 of its segment)
python3 tools/vux_tool.py mkv4 build/firmware/stage2/stage2.bin STAGE2.BIN --load-addr 0x80700000
python3 tools/vux_tool.py mkv4 --mode hack --name "Hack demo" build/hack/firmware.bin HACK.BIN

# 4a. Through the second stage: list the card, make a directory, put a file on it, start an
#     application
python3 tools/vux_tool.py ls VUX9K
python3 tools/vux_tool.py mkdir VUX9K/APPS
python3 tools/vux_tool.py put HACK.BIN VUX9K/APPS/HACK.BIN
python3 tools/vux_tool.py run-app VUX9K/APPS/HACK.BIN
#     A directory's files at once (the directories made; the files the card already has the
#     same, by size and the second stage's crc, skipped; empty files left out): e.g. a
#     kernel's tree for Linux
python3 tools/vux_tool.py put-tree build/linux-dist/VUX9K VUX9K

# 5. Build a FAT32 card image, for the emulator (--sd), without a board
python3 tools/vux_tool.py mkfat sd.img --file VUX9K/STAGE2.BIN=build/firmware/stage2/STAGE2.BIN

# 6. Interactive Serial Monitor (115200 bps; Ctrl+C goes to the board). What you type or
#    paste goes to the board 16 bytes at a time, 20 ms apart (--paste-chunk, --paste-gap-ms;
#    0: no pacing): Linux takes the UART's 32-byte RX FIFO on its interrupt, and a paste sent
#    back to back can lose bytes. Ctrl+] then a key is the monitor's: q leaves it; at Linux's prompt,
#    t sets its clock (6a), p puts a file on it and g gets one (6b), asking for the names;
#    Ctrl+] twice sends one Ctrl+] to the board
python3 tools/vux_tool.py monitor

# 6a. At Linux's shell prompt: set its clock to the host's (it types `settime EPOCH OFFSET`;
#     the card keeps the clock across boots, and the time zone's offset, the host's unless
#     --offset MINUTES, applies from the next boot)
python3 tools/vux_tool.py linux-time

# 6b. At Linux's shell prompt: a file to it and one from it (vuxlink on the card; the board's
#     path relative to the shell's directory, the file's name by default). ~1.3 KB/s to the
#     board: for small files (the Image and MicroPython go with the second stage's put)
python3 tools/vux_tool.py linux-put notes.txt
python3 tools/vux_tool.py linux-get /mnt/sd/VUX9K/LOG.TXT
#     A directory's files into the board's (made with mkdir -p; those the same there, by
#     vuxlink's list and sum, skipped)
python3 tools/vux_tool.py linux-put-tree myproject myproject

# 7. Trigger a hardware FPGA reset (openFPGALoader --reset: the FPGA reloads the bitstream
#    from flash, so one loaded into SRAM with `make prog-sram` is gone)
python3 tools/vux_tool.py reset
```

### 2. The first stage's prompt

Hold Button S2 while the board starts (or resets), or press a key within 100 ms of the
banner (`vux_tool.py` sends keys until the prompt answers), and the first stage stays at
its `s1> ` prompt (115200 bps 8N1):

| Command | Key | Description |
|:---|:---|:---|
| Help | `h` or `?` | The command list |
| Boot | `b` | Load and start `\VUX9K\STAGE2.BIN` (`STAGE2.OLD` if it is broken or too old), as at power-on |
| RAM boot | `u` | Receive a second stage over the UART (transfer v2: `vux_tool.send_upload_v2`) into its window and start it, without writing the card |
| SD info | `i` | Initialize the card again; SDHC/SDSC, the FAT32 volume, and both files checked as a boot would (version, name, size, CRC; mode and too old) |
| Soft reset | `r` | Start over (and boot, unless a key or S2 stops it again) |

What keeps a second stage from starting is one `[BOOT] ...` line (e.g. `STAGE2.BIN: CRC
mismatch; STAGE2.OLD: not found`), and the prompt follows. An exception in the first stage
(it enables no interrupts) prints `[TRAP] mcause=0x… mepc=0x… mtval=0x…` and stops with
LEDs 1/3/5 and 0/2/4 blinking in turn; reset the board.

### 3. The second stage's prompt

The second stage prints its banner, `a0`-`a2` as the first stage handed them over, and the
`s2> ` prompt. It reads lines (echo; Backspace and DEL erase). Paths take `/` or `\`, `.`
and `..`, and 8.3 or long names, relative to the current directory:

| Command | Description |
|:---|:---|
| `help` | The command list |
| `ls [PATH]` | List a directory (8.3 name, size or `<DIR>`, long name), or show one file |
| `cd PATH`, `pwd` | Change, show the current directory |
| `cat FILE`, `hexdump FILE` | Print a file, as it is or in hex |
| `crc FILE` | Print `[CRC] XXXXXXXX SIZE`: the file's CRC-32 (as Python's `binascii.crc32`) in hex and its size in bytes |
| `rm FILE` | Remove a file |
| `mkdir DIR`, `rmdir DIR` | Make a directory (8.3 name), remove an empty one |
| `mv SRC DST` | Move or rename a file (`DST` may be a directory) |
| `put NAME` | Receive a file over the UART (transfer v2: `vux_tool.py put`) as `NAME` (8.3 names; an existing file is replaced once the new one is on the card, written as `~PUT.TMP` until then) |
| `run FILE` | Start a VUX9 v4 application (below) |
| `linux [IMAGE DTB]` | Boot a riscv Linux kernel `Image` with its device tree (both or neither; by default `\VUX9K\LINUX\Image` and `\VUX9K\LINUX\vux9k.dtb`; below) |
| `info` | The card, free space, versions |
| `install [-u]` | Receive a second stage and install it as `\VUX9K\STAGE2.BIN` (`-u`: unchecked, for tests) |
| `reset` | Soft reset: back to the first stage, which boots the card again |

An error is one `[ERR] ...` line, and the prompt follows. `run` checks the file's header
first, loads the payload into the PSRAM below the second stage while it computes the CRC,
and starts it where its header says only once the CRC matches and the load address suits
the file's ISA (`fw_common::launch`):

| Header | Where it runs | How it starts |
|:---|:---|:---|
| RV32, load address in `0x8000_0000`-`0x806F_FFFF` (the Zephyr board `vux9k`, the hello demo) | The PSRAM below the second stage | In place: a jump to the entry point with `a0`-`a2` as the first stage handed them over. The first stage stays in the ROM: a soft reset, or Button S1, goes back to it |
| Hack, a word-aligned load address `0`-`0xFFFF`: the offset in Hack's I segment (at most 64 KB) | Hack's segments in the PSRAM | In place (`0x8000_0000` + the offset), the D segment zeroed, `fence.i`, soft reset in Hack mode: it starts at 0. The first stage stays in the ROM: the program's soft reset without a mode (or Button S1) goes back to it |

RV32 runs from the PSRAM only: an RV32 file that loads at `0` (the boot ROM) is refused as
outside the window. A PSRAM application that never returns (the Zephyr demos) leaves the first stage
there, so Button S1 (the board's reset) starts the boot again. A file `run` refuses for its
magic, mode or size, or for a load address beyond `0x806F_FFFF`, leaves everything as it was;
one refused for its CRC, or for a load address that doesn't suit its ISA (RV32 at 0, a Hack
offset that isn't word-aligned), has overwritten only the PSRAM below the second stage, and
nothing starts. An exception in a PSRAM application that set no trap vector of its own
is reported by the second stage (`[TRAP] ...`).

`linux` takes the kernel's files as upstream writes them, with no VUX9 header: the `Image`
of `arch/riscv/boot/` and the device tree dtc made (`fw_common::linux`). It checks both
headers before it writes anything: the Image's (64 bytes, little-endian) needs magic2
`RSC\x05` at `0x38`, `text_offset` 0 (an M-mode kernel runs where it loads) and an
`image_size` (the file and its bss) that ends at `0x807F_0000` at most, and the file may be
7 MB at most (it must end below the second stage, which runs while it loads); the device
tree's needs the magic `0xD00DFEED`, a `totalsize` that is the file's size, and at most
56 KB (`0x807F_0000`-`0x807F_DFFF`, below the second stage's stack). A refusal or a card
error is one `[ERR] ...` line, and the prompt follows. Then it reads the device tree to
`0x807F_0000` and the Image to `0x8000_0000` (on the emulator ~70 cycles a byte: ~13 s at
18 MHz for a 3.2 MB Image), prints `[LINUX] Image <n> B, DTB <m> B, starting at 0x80000000` and a blank line, waits
until the UART has sent it, clears `mie` and `mstatus.MIE`, and jumps to `0x8000_0000` in
M-mode with `a0` = 0 (the hart), `a1` = `0x807F_0000` (the device tree), `a2` = 0, as the
emulator's `--linux` starts a kernel. The UART's `EV_ENABLE` stays 0, as neither stage
writes it: the kernel's liteuart driver enables its interrupt. The kernel then has all of the
PSRAM, the stages' memory included. What it runs, and its `reboot` back through the stages, are
in [Linux on the board](#linux-on-the-board) above.

---

## Emulator (`vux9k-emu`)

`emu/` is a cycle-accurate emulator of the SoC in Rust: both ISAs, the CSRs and traps,
the memories with the real address aliasing, and every peripheral down to the UART's
bit timing and the SD SPI master's transfer time, with a byte-level SD card. It is
checked instruction by instruction against the RTL (`make sim-lockstep`: every fetch
cycle, register write, bus write, trap and UART byte must match), and runs the
riscv-tests with the same results as the RTL (`make test-isa-emu`).

```bash
make emu                                   # build/emu/target/release/vux9k-emu
# Power on like the board (firmware.hex preload) with a FAT32 card image, UART on this terminal
python3 tools/vux_tool.py mkfat sd.img --file VUX9K/STAGE2.BIN=build/firmware/stage2/STAGE2.BIN
build/emu/target/release/vux9k-emu --sd sd.img --stdio
# ... or on TCP, for vux_tool.py (--port socket://localhost:4000) or a terminal program
build/emu/target/release/vux9k-emu --sd sd.img --sd-write-back --tcp 4000
# Start an application image in its ISA where the second stage's `run` would (Hack: its I
# segment in the PSRAM; RV32: the PSRAM at 0x80000000, or --load-addr), without the first
# stage; stop when it prints a text
build/emu/target/release/vux9k-emu --no-firmware --load build/hack/firmware.bin --mode hack --until "(100%)!"
build/emu/target/release/vux9k-emu --no-firmware --load build/zephyr-demo/zephyr/zephyr.bin --mode riscv --stdio
```

Interactive modes run at the SoC's 18 MHz, so the firmware's timeouts behave as on
hardware; `--trace FILE` logs every instruction. Profiles: `real` (default: the 16 KB
boot ROM and the 8 MB PSRAM, as the board), `isa-test` (the riscv-tests
harness' flat 256 KB RAM, `make test-isa-emu`). `--linux Image --dtb DTB` starts a noMMU
kernel on `real` without firmware, the device tree from
`linux_workspace/dts/vux9k.dts`; the second stage's `linux` boots the same two files from
the card with the same handoff (`make test-linux-emu` boots both ways). Python tests drive the emulator through
the `vux9k_emu` module (`make emu-py`; helpers in `sim/emu/vux9k.py`).

`make emu-bench` (`scripts/emu_bench.py`) measures how fast that runs (millions of
instructions per second, driven from Python as the tests do) on a fixed RV32I loop, bc,
the Zephyr and Hack demos and the first stage, and prints a digest of each final state.
`--compare` checks the digests against a saved run of another build: a change made for
speed must not change any. CI prints the numbers but never fails on them; compare them on
one machine.

### Zephyr board

`zephyr_workspace/boards/vux9k/` has one target, `vux9k`, the real board (18 MHz, the
CLINT as `sifive,clint0`, tickless at 1000 ticks/s, linked into the PSRAM: the
image runs in place from `0x8000_0000`, 4 MB, and its RAM is the 3 MB from `0x8040_0000`; the
second stage's `run` loads its applications there and jumps to them, the first stage staying
in the ROM). `make build-zephyr-demo` builds the Rust demo
(`zephyr_workspace/app/`, Zephyr + a Rust staticlib) for it; `make
build-zephyr` builds bc_clone_rs for it too (`make apps`' `BC.BIN`, ~260 KB: the second
stage's load takes about 2 s, and bc reaches its prompt about 1 s later on the board, as the emulator's cycles at 18 MHz say). `make build-micropython` builds MicroPython's port for it
(`make apps`' `MPY.BIN`, ~351 KB with bc_clone_py frozen in; `zephyr_workspace/micropython/`, the sources
downloaded by `make micropython-src`). `make build-zephyr-irq-echo` builds
`zephyr_workspace/irq_echo/`, an echo through the UART driver's interrupt-driven API
(RX and TX on the machine external interrupt; see `zephyr_workspace/README.md`, "UART").

## Application Development & Releases

To write applications for the board without building the SoC, use a
[release](https://github.com/takayuki-nagata/VUX9K/releases): the bitstream, the second
stage for the card, the demos, `vux_tool.py`, the Zephyr board support package and the
emulator, with [`docs/APP_DEVELOPMENT.md`](docs/APP_DEVELOPMENT.md) as the guide; beside them
the Linux kernel and the card's programs for it (`vux9k-<tag>-kernel.tar.gz`, "Linux on the
board"). `make dist` builds the same tree into `build/dist/` (`make check-dist` runs its demos
on its own emulator), and `make linux-dist` the kernel's into `build/linux-dist/`; CI uploads
both for every push to `main`, and a release publishes them after they have been tested on the
board ([`docs/RELEASING.md`](docs/RELEASING.md)).

## Quickstart & Build Guide

### Prerequisites
The install steps of [`.github/workflows/ci.yml`](.github/workflows/ci.yml) are the
reference: they pin every tool version CI builds and tests with (the Hack toolchain's
downloads in the Makefile, the Python packages in the hash lock `scripts/requirements-ci.txt`).

1. **Rust Toolchain**: [rustup](https://rustup.rs/); `firmware/rust-toolchain.toml` pins
   the firmware's toolchain with the `riscv32im-unknown-none-elf` target and `llvm-tools`
   (rustup installs it on first use).
   ```bash
   cargo install cargo-llvm-cov --version 0.9.1 --locked   # make coverage-rust
   ```
2. **OSS CAD Suite** (Yosys, nextpnr, Icarus Verilog, Verilator, eqy, mcy, openFPGALoader):
   [YosysHQ/oss-cad-suite-build](https://github.com/YosysHQ/oss-cad-suite-build). The
   `Makefile` looks for it in `~/.local/oss-cad-suite/bin` (`OSS_CAD_SUITE_BIN`).
3. **Veryl Compiler**:
   ```bash
   cargo install veryl --version 0.21.0 --locked
   ```
4. **Python Environment** ([uv](https://docs.astral.sh/uv/)): `make setup` creates `.venv`
   (Python 3.13), installs CI's packages from the hash lock `scripts/requirements-ci.txt`
   (the test and lint packages, `m2h`, Zephyr's `scripts/requirements-base.txt`), and
   points Git at `.githooks/` (the pre-commit hook runs `make check`).
5. **Hack Toolchain** (`has`, `m2h`, msp430-gcc): `make install-hack-tools` puts `has` and
   `msp430-gcc`, each checked against the Makefile's sha256, in `~/.local/bin`, which must be
   on your `PATH`; `m2h` comes with `make setup`.
6. **Zephyr** (`make build-zephyr-demo` and the Zephyr tests): Zephyr v3.7.2 and Zephyr
   SDK 0.16.8 with the `riscv64-zephyr-elf` toolchain, per Zephyr's Getting Started Guide
   (its Python packages come with `make setup`), and the host packages CI
   installs (`device-tree-compiler`, `ninja-build`, `gcc-riscv64-linux-gnu` on Debian/Ubuntu). The `Makefile` looks for them
   in `~/zephyrproject/zephyr` and `~/.local/zephyr-sdk-0.16.8`; set `ZEPHYR_BASE` and
   `ZEPHYR_SDK_INSTALL_DIR` for other places.

### Building & Flashing

```bash
# 1. Build the Rust boot firmware (first stage; second stage as build/firmware/stage2/STAGE2.BIN)
make firmware

# 1a. Build the demos as v4 files for the card (build/firmware/apps/*.BIN;
#     HACK.BIN needs the Hack toolchain; ZEPHYR.BIN, BC.BIN, IRQECHO.BIN and MPY.BIN need Zephyr)
make apps

# 2. Synthesize Veryl SoC RTL -> GW1NR-9 Bitstream (build/synth/pack.fs)
make build-hw

# 3. Flash Bitstream to Tang Nano 9K SRAM (fast volatile load)
make prog-sram

# 4. Flash Bitstream to Tang Nano 9K On-Board SPI Flash (persistent)
make prog-flash
```

The first stage is in the bitstream; the card gets the second stage and the demos over the
serial port (`vux_tool.py install-stage2 build/firmware/stage2/STAGE2.BIN`, then `put` each
`build/firmware/apps/*.BIN` to `VUX9K/APPS/`), or with a PC: copy them into `\VUX9K\` and
`\VUX9K\APPS\`, or write an image made by `vux_tool.py mkfat` ([Host Tooling](#host-tooling--the-first-stage)).

---

## Verification & Test Targets

The project provides a comprehensive, multi-tiered verification framework spanning RTL simulation, Gate-Level Simulation (GLS) with Gowin primitive cells (`cells_sim.v`), Static Timing Analysis (STA) with Nextpnr, and automated physical hardware testing:

```bash
# 1. Full CI Verification Suite (All Simulation Suites + Strict Static Timing Analysis STA)
make test-ci
# or make test

# 2. Simulation-Only Verification Suite (RTL, Arch Compliance & GLS Netlists)
make test-sim

# 3. Static Timing Analysis (STA): 27.0 MHz target for the 18 MHz SoC clock (1.5x, see "Clock"), strict check
make sta

# 4. End-to-End Virtual Hardware Simulation Flow (RTL & GLS on-demand)
make sim-hw-flow
make sim-gls-hw-flow

# 5. Hardware Target: Synthesize, Flash SRAM & Run Automated Real-Board Test Suite on Tang Nano 9K
make test-hw

# 6. Hardware Target: CPU self-test on every routed seed's placement (after `make timing`)
make hw-smoke

# 7. Static checks (seconds; the pre-commit hook runs `make check`)
make check check-rtl-syntax lint-rtl

# 8. Nightly tier: the long flows, new random seeds
make test-slow

# 9. Long runs, one at a time: RTL refactor proof, timing over several PnR seeds,
#    RTL/firmware coverage, mutation testing
make eqy
make timing
make coverage
make mutation
```

Which tier runs when, and what each needs, is in [`AGENTS.md`](AGENTS.md) ("Test tiers").

### Test Suite Architecture

Short tests run on Icarus, long SoC/GLS runs on Verilator (`SIM_UNIT` / `SIM_SOC` in the `Makefile`; Verilator needs `perl`). `make test-sim` (CI on every push/PR) runs the simulation rows below except those marked *slow*, which `make test-slow` (CI nightly / manual) adds; STA runs in CI after them (`make sta`), and the board rows need the board.

| Level | Command | Typical Time | Verification Scope |
|:---|:---|:---|:---|
| **RTL Unit Tests** | `make sim-unit` | ~1 min | 33 cocotb modules: CPU (ALU, decoder, regfile, CSRs, LSU, next-PC, trap unit, multiply/divide, Hack translator and ops, RV32I smoke, branches, trap path, CSRs and RV32M through the CPU, bus wait states), UART (and its registers), timer, GPIO, SD SPI master, address decoder, boot ROM, the PSRAM window's bus bridge and its instruction and data caches, and the SP/SDPB/DPX9B/SDPX9B block-RAM cell models. Each has boundary-value and random tests against a Python model (fixed seed; *slow*: `sim-unit-random`, a new seed each day) |
| **PSRAM Word Model** | `make sim-psram-contract` | ~1 min | `sim/psram_word_model.veryl` (the PSRAM controller without pins, for Verilator SoC runs) side by side with the real controller on the pin-level W955D8MBYA model (Icarus only): same power-up length (`soc_pkg::PSRAM_INIT_CYCLES`), same response cycle and read data for random requests, no protocol/timing error in the PSRAM model |
| **ISA Tests** | `make test-isa` | ~20 sec | riscv-tests `rv32ui`/`rv32um`/`rv32mi` on `tb_hex_runner`, whose RAM has the SoC's synchronous timing (64 pass; 2 known gaps, hardware misaligned access and PMP, tracked as expected failures in `scripts/run_riscv_tests.py`) |
| **GLS ISA Tests** | `make test-isa-gls` | ~1.5 min | The same riscv-tests on the gate-level `unified_cpu` netlist |
| **ACT4 Tests** | `make test-act4` (`-gls`, `-emu`) | ~2 min each | riscv-arch-test 4.1.0: self-checking tests whose expected values the Sail reference model computed for this CPU's configuration (`scripts/act4/`), on RTL, netlist and emulator (85 pass; 4 known differences from the Sail configuration, tracked in `scripts/run_riscv_tests.py`). `make act4-elfs` generates them with the upstream image (docker or podman) |
| **ISA Tests with Waits** | `make test-isa-waits` | ~4 min | riscv-tests and ACT4 on `tb_hex_runner` with pseudo-random wait cycles on the instruction and data buses (the CPU's stall logic) |
| **GLS Unit Tests** | `make sim-gls-unit` | ~20 sec | Gowin primitive netlists (`sim/gowin_cells_sim.veryl`) of the CPU, UART controller and registers and the PSRAM window's bus bridge and caches |
| **SoC Boot** | `make sim-soc-fast` / `sim-soc-fast-icarus` | ~10 sec / a few min | Power-on reset, the first stage booting `\VUX9K\STAGE2.BIN` from a FAT32 card into the PSRAM and running it there (Verilator / 4-state Icarus with the real PSRAM controller) |
| **SoC MMIO** | `make sim-soc-mmio` | ~5 sec | RV32I program from the ROM checking the memory map, the ROM's data port (stores ignored), an unassigned region, the CLINT (`mtime`, `mtimecmp`, `msip` raising the software interrupt; the old timer page `0x4000_1000` reading 0 and ignoring a store), the PSRAM window (both dies' byte lanes, its 8 MB aliases, the hidden register space, code run from it), timer, GPIO, the UART's registers (a byte dropped on a full RX FIFO), soft reset; timer and UART RX and TX interrupts. Verilator runs it on `sim/psram_word_model.veryl` in place of the PSRAM controller; 4-state Icarus SoC runs have the real controller on the IP's pin-level PSRAM model |
| **First Stage Prompt** | `make sim-boot` | ~40 sec | A key keeps the first stage at its prompt; its commands' output; a soft reset boots the card |
| **Hack Mode** | `make sim-hack-rtl` | ~5 sec | Hack C firmware from its PSRAM segments: its self-test report over the UART, then its soft reset back to RV32 |
| **SD Edge Cases** | `make sim-sd-quirks` | ~20 sec | Strict SD model: power-up preamble, an SDSC card booted twice across a soft reset |
| **End-to-End Flow** | `make sim-hw-flow` | ~1 min | RAM boot of the second stage over transfer v2, which installs a `STAGE2.BIN` on the FAT32 card; the first stage boots it after a soft reset |
| **Second Stage on the RTL** | `make sim-stage2` | a few min | The real second stage booted from a FAT32 card: `ls`, `run HELLO.BIN` (the PSRAM, `a0`-`a2`, `r` back to the first stage) and `run HACK.BIN` (its PSRAM segments in Hack mode, then its soft reset back to the first stage) |
| **GLS SoC Boot** | `make sim-soc-gls-fast` | ~1.5 min | Full Gowin netlist boots to the first stage's prompt (S2 held) |
| *slow* **GLS End-to-End** | `make sim-gls-hw-flow` | ~3-6 min | The end-to-end flow on the full Gowin netlist |
| *slow* **Icarus End-to-End** | `make sim-hw-flow-icarus` | ~30 min | The end-to-end flow on 4-state Icarus |
| *slow* **PSRAM on Icarus** | `make sim-psram-icarus` | a few min | The SoC MMIO program's PSRAM window checks with the real controller on the pin-level W955D8MBYA model (no protocol/timing error in it), and the PSRAM word model's contract test against the controller's Gowin netlist |
| *slow* **Zephyr Demo through the Second Stage, GLS** | `make sim-zephyr-demo-gls` | minutes | The second stage booted from the card on the full Gowin netlist, its `run VUX9K/APPS/ZEPHYR.BIN` loading the Zephyr demo into the PSRAM and starting it |
| *slow* **Board Suite on the Emulator** | `make sim-hw-suite-emu` | ~3 min | `scripts/test_hardware.py` against `vux9k-emu --tcp` at the board's speed, the two tests that need a bitstream load skipped (wall-clock timeouts, hence slow) |
| **Emulator** | `make emu-test` / `test-isa-emu` | ~10 sec | Rust unit tests of the emulator; riscv-tests on it (same results as `test-isa`) |
| **Emulator Speed** | `make emu-bench` | ~10 sec | MIPS from Python and final-state digests (`--compare` with a saved run); prints only |
| **Firmware on the Emulator** | `make test-emu` | ~30 sec | The first stage on FAT32 cards (boot, `.OLD`, what keeps a second stage from starting, card types, prompt, soft reset), RAM boot and install through `vux_tool.py`, Hack demo, Zephyr demo, interrupt-driven UART echo and bc from the PSRAM (loaded directly and through the second stage's `run`; bc's cycle counts are printed), SD transcripts, FAT32 images from mkfs.fat/mtools |
| **Firmware Host Tests** | `make test-fw-host` / `firmware-size` | ~5 sec | `firmware/fw_common` on the host (FAT32, v4 header, transfer v2, RAM boot); first stage ≤ 16 KB |
| **Firmware Coverage** | `make coverage-fw` | ~40 sec | Source-line coverage of the firmware and demos from the emulator tests, against `coverage/thresholds.toml` (report in `build/coverage/fw/`) |
| **Rust Coverage** | `make coverage-rust` | a few min | Line coverage of the emulator (its cargo tests and the Python-driven emulator runs) and `fw_common` (host tests) with cargo-llvm-cov, against `coverage/thresholds.toml` (report in `build/coverage/rust/`) |
| **RTL ↔ Emulator Lockstep** | `make sim-lockstep` | ~40 sec | Random RV32IM, traps/interrupts, the PSRAM window, the UART's registers and interrupts, Hack demo and the first stage booting a card on RTL and emulator, compared cycle by cycle (*slow*: `sim-lockstep-slow`, more programs) |
| **Zephyr Demo** | `make sim-zephyr-demo-rtl` | a few min | The Zephyr Rust demo preloaded into the PSRAM on the RTL, started by a jump from the ROM |
| **Zephyr UART Interrupts** | `make sim-zephyr-irq-echo-rtl` | a few min | The interrupt-driven UART echo preloaded into the PSRAM on the RTL: a 64-byte line, longer than both FIFOs, sent in paced chunks and back to back, comes back whole with no overrun; sent while the app starts, before it enables RX, it overflows the RX FIFO and comes back with its first 32 bytes |
| **Static Timing (STA)**| `make sta` | ~15 sec | Exhaustive post-PnR timing analysis, Fmax verification, and critical path breakdown (`build/synth/soc_sta.json`) |
| **Real Hardware** | `make test-hw` | ~10 min | The two-stage boot, the second stage's file commands and the demos it starts, on the Tang Nano 9K with a FAT32 card via `scripts/test_hardware.py` (16 tests; bc's put, load and start take most of the time) |
| **Real Hardware, Release Tree** | `make test-hw-dist DIST=<dir>` | ~10 min | The same 16 tests with a `make dist` tree's bitstream, second stage and demos, nothing rebuilt: how a release candidate is tested ([`docs/RELEASING.md`](docs/RELEASING.md)) |
| **Board UART Interrupts** | `make test-hw-irq-echo` | ~20 sec | The interrupt-driven UART echo on the board (`scripts/hw_irq_echo.py`): put on the card as `\VUX9K\APPS\IRQECHO.BIN` and started by the running second stage's `run`, five 256-byte lines sent in paced 16-byte chunks (`--chunk 0` sends them back to back), then the bitstream loaded into SRAM again from `build/synth/pack.fs`; `make test-hw-irq-echo-dist DIST=<dir>` takes both from a `make dist` tree |
| **Linux on the Emulator** | `make linux-dist test-linux-emu` | ~30-60 min (the first buildroot build ~40 min more) | The kernel and its card's tree built, then booted on the emulator to the shell from `load_linux` and through both stages from a FAT32 card: the boot's lines, the shell's commands, the card's programs, the text tools, vi, MicroPython, the memory's edge cases, the card's check, `reboot`, vuxlink; and the board's script, `scripts/hw_linux.py`, against the emulator's CLI. Not in `test-sim`: CI's job `linux` runs it beside it (`make linux-sweep` runs it on several builds of one commit) |
| **Linux on the Board** | `make test-hw-linux LINUX=<dir>` / `test-hw-linux-dist DIST=<dir> LINUX=<dir>` | ~17 min (~9 of them the put) | A `make linux-dist` tree put on the card, booted through both stages (`scripts/hw_linux.py`): the boot's times and memory, the shell's commands, the card's programs and MicroPython, vi, the clock, `linux-put`/`linux-get`/`linux-put-tree`, a paste, `reboot`, and the card's check after a bitstream load cut it off while mounted |

### Real Hardware Test Suite (16 Automated Checks)
`scripts/test_hardware.py` needs a FAT32 card in the board (it stays there: the suite sets
it up itself). It writes only in `\VUX9K\`, which the second stage's `install` makes if it
is missing: test versions of `STAGE2.BIN`, `\VUX9K\TEST\` (removed again), the demos in
`\VUX9K\APPS\` (left there, where the card's applications belong), and last the second
stage under test as `STAGE2.BIN` and `STAGE2.OLD`:
1. **First stage prompt and banner** (`vux_tool.enter_s1`, then a soft reset: the banner with the expected version)
2. **SD card and FAT32 volume** (`i`: card type and the partition's LBA)
3. **RAM boot of the second stage** (`u` / `vux_tool.ram_boot`: `a0`-`a2` as expected)
4. **RAM boot refusals** (bad magic, bad CRC, a load address outside the window, a version older than the first stage starts: refused, still at the prompt)
5. **Install STAGE2.BIN twice** (versions 9001 and 9002, through the second stage's `install`)
6. **Soft reset to the first stage**, which boots version 9002
7. **The card as the first stage sees it** (`i`: `.BIN` 9002 and `.OLD` 9001)
8. **A broken STAGE2.BIN** (written unchecked with the second stage's `install -u`): the first stage boots `STAGE2.OLD`
9. **Install the second stage under test** and boot it
10. **File commands** in `\VUX9K\TEST\`: `mkdir`, `put` of a two-sector file, `ls`, `cat` read back, `mv` into `TEST\SUB\` and back, `rm`, `rmdir` (a leftover `TEST` tree is removed first, and the tree also after a failure)
11. **`HELLO.BIN` in the PSRAM** (`put` into `\VUX9K\APPS\`, `run`): `a0`-`a2` as in test 3, then `r` soft-resets to the first stage, which is still in the ROM and boots the second stage again
12. **`HACK.BIN` in its PSRAM segment** (Hack mode): the Hack demo's report, all `[PASS]`; at its end it soft-resets without a mode back to the first stage, whose banner follows, and that boots the second stage under test from the card again
13. **`ZEPHYR.BIN` in the PSRAM**: the Zephyr demo's tasks finish and `k_msleep(100)` takes 100-102 ms (a tick and rounding; 100 ticks/s would take 110 or more); then the bitstream is loaded into SRAM again (openFPGALoader with the suite's `pack.fs`, as `make prog-sram`; not `--reset`, which loads the flash's bitstream) and the first stage's banner checked (the demo never returns, and only Button S1 would start the first stage again). Skipped, saying so, when the build has no `ZEPHYR.BIN` (no Zephyr)
14. **`BC.BIN` in the PSRAM**: bc_clone_rs on Zephyr (~260 KB; `put` and `run` with longer timeouts): its self-tests pass and it prompts `bc> `; then `2^32` and a `define` at that prompt, and the bitstream again. The wall-clock time of each step is printed (`[TIME]` lines). Skipped, saying so, when the build has no `BC.BIN` (no Zephyr)
15. **`MPY.BIN` in the PSRAM**: MicroPython's banner and `>>> `, then `1+2`, `2**100` and `1 // 0` (a `ZeroDivisionError`) at its REPL, bc_clone_py's self-test (all 16 cases pass) and `4*a(1)` at its REPL, `quit` back to `>>> `, and the bitstream again, with `[TIME]` lines. Skipped, saying so, when the build has no `MPY.BIN` (no Zephyr)
16. **Install the second stage under test again**, after the loads, and boot it: what the suite leaves on the card and in the FPGA

> [!NOTE]
> Before the tests, it warns when other full/low-speed USB devices share the board's USB hub, which makes the board's USB-UART bridge drop output, and it refuses to start while ModemManager could probe the board (see "Host setup" above and `docs/APP_DEVELOPMENT.md`). It runs against the emulator as well: `vux9k-emu --tcp PORT --sd <mkfat image>` and `--port socket://127.0.0.1:PORT` (~3 min; tests 13 to 15 are skipped there, since the emulator has no bitstream to load; `VUX9K_HW_SUITE_EMU=1 pytest sim/emu/test_hw_dist.py` does this run). `--no-reload` skips them on the board, `--loader` names the openFPGALoader (the Makefile passes `OPENFPGALOADER`).

### Board Smoke Test of Routed Seeds (`make hw-smoke`)

A passing STA does not prove a bitstream works (see "Clock"), so check the placement
itself on the board before adopting a seed. `make timing` routes every seed into
`build/synth/pnr/seed_<N>/`; `make hw-smoke` (`scripts/hw_smoke.py`) then, for each
seed, replaces only the boot ROM's block RAMs' initial contents with `firmware/hw_test`,
packs, loads the result into SRAM and reads the verdict. The placement and routing
stay exactly those of the seed; the SD card and the boot chain are not involved.

`hw_test` runs eleven instruction-pattern checksums (add, sub, logic, slt, shifts,
branches, dependent sub/branch loops, back-to-back dependencies, loads/stores of every
width, all registers) and four on the PSRAM (its 21 address lines walking one and zero,
the hidden register space, the first and last 2 KB written and read back twice, its 8 MB
aliases, byte/halfword lanes, code copied there and run, the cycles each access waits) and
one of RV32M's eight operations, RV32A's, U-mode's traps, and the CLINT's (mtime, mtimecmp
read back, the old timer page `0x4000_1000` reading 0 after a store, msip and mtimecmp each taken as their interrupt), and the UART's (its registers once the TX FIFO has drained, offset `0x20` and the 256-byte repeat, EV_ENABLE's TX event taken as the external interrupt), against the values the emulator computes, one line each, then
`RESULT PASS|FAIL <passed>/<total> <failure mask>`, repeated every 2 s: the host's
USB-UART bridge drops output when another full-speed device shares its USB hub
(see `docs/APP_DEVELOPMENT.md`), and the repeated line alone carries the verdict. Its LEDs: 0x01 from the first instruction, the test number while
it runs, 0x15/0x2A alternating on PASS, the first failing test number blinking on
FAIL, 0x2A steady on a trap. `sim/emu/test_hw_test.py` keeps it passing on the
emulator.

---

## Directory Structure

```
VUX9K/
├── Makefile                        # Unified build, test, synthesis, and flash automation
├── Veryl.toml                      # Veryl project configuration & dependencies
├── tangnano9k.cst                  # Physical pin constraints for Tang Nano 9K (GW1NR-9)
├── soc/                            # Veryl SoC Top Level & Interconnect
│   ├── cpu/                        # Unified CPU & Dual-ISA modules
│   │   ├── hack_translator.veryl       # Hack 16-bit instruction to uOp translator
│   │   ├── rv32i_alu.veryl             # Shared 32-bit ALU
│   │   ├── rv32i_csrs.veryl            # Machine-mode CSRs (mstatus, mie, mtvec, mepc, mcause, ...) and the cycle/time/instret counters
│   │   ├── rv32i_decode.veryl          # RV32I instruction decoder & immediate generator
│   │   ├── rv32i_pkg.veryl             # Common type definitions and opcodes
│   │   ├── rv32i_regfile.veryl         # Dual-port 32 x 32-bit register file (Distributed RAM)
│   │   ├── rv32i_lsu.veryl             # Load/store byte-lane alignment (sub-word loads/stores)
│   │   ├── rv32i_trap_unit.veryl       # Exception/interrupt decision (illegal, misaligned, ECALL/EBREAK, MRET)
│   │   ├── next_pc_unit.veryl          # Next-PC selection with the RV32I branch / Hack jump conditions
│   │   ├── rv32m_muldiv.veryl          # M extension: iterative multiply/divide (one bit per cycle, fixed latency)
│   │   ├── rv32a_unit.veryl            # A extension: funct5's decode, the LR/SC reservation, an AMO's new value
│   │   └── unified_cpu.veryl           # Multi-cycle Dual-ISA CPU Top Module (FETCH, EXECUTE, MEM_WAIT, HACK_WB)
│   ├── uart/                       # UART Controller & FIFOs
│   │   ├── clk_timer.veryl             # Parameterized baud rate clock timer
│   │   ├── fifo_sync.veryl             # 32-entry synchronous FIFO buffer
│   │   ├── shift_registers.veryl       # Parallel load shift register
│   │   ├── uart_tx.veryl               # 8N1 serial transmitter
│   │   ├── uart_rx.veryl               # 8N1 serial receiver
│   │   ├── uart_controller.veryl       # Integrated UART subsystem
│   │   └── uart_regs.veryl             # Its registers (LiteX liteuart's layout) and interrupt
│   ├── board_top.veryl             # Synthesis top: the rPLL (27 -> 18 MHz) and the reset until it locks
│   ├── gpio_controller.veryl       # LED & button GPIO controller, incl. CPU soft-reset trigger
│   ├── sdcard_spi.veryl            # MicroSD SPI Master controller
│   ├── timer_core.veryl            # 64-bit mtime/mtimecmp timer core
│   ├── soc_rom.veryl               # The 16 KB boot ROM (two read ports)
│   ├── soc_pkg.veryl               # SoC constants: clock-derived dividers, data-address map
│   ├── soc_addr_decoder.veryl      # Data-address decoder (one instance per read/write address)
│   ├── soc_xmem_bridge.veryl       # Caches' side of the PSRAM window: fetch misses, line transfers -> req/rsp, ready
│   ├── soc_icache.veryl            # PSRAM window instruction cache: 16 KB, direct-mapped, 512 lines of 8 words
│   ├── soc_dcache.veryl            # PSRAM window data cache: 2 KB, direct-mapped, write-back, 8-word lines
│   ├── soc_top.veryl               # Tang Nano 9K SoC top-level wrapper
│   └── verilator_lint.vlt          # Verilator lint waivers (make lint-rtl)
├── firmware/                       # Cargo workspace: bare-metal Rust boot firmware
│   ├── Cargo.toml                  # Workspace manifest (members: stage1, stage2, hello, fw_common, fw_drivers, hw_test)
│   ├── stage1/                         # The first stage: the boot ROM (bootstrap/: start.s, link.x)
│   ├── stage2/                         # The second stage: file manager and launcher (\VUX9K\STAGE2.BIN, runs in the PSRAM)
│   ├── hello/                          # The hello demo (\VUX9K\APPS\HELLO.BIN), an application in the PSRAM
│   ├── fw_common/                      # Firmware logic without MMIO (FAT32, v4 header, transfer v2), tested on the host
│   ├── fw_drivers/                     # MMIO drivers the stages share (UART, GPIO, mtime, MicroSD SPI)
│   └── hw_test/                        # Board self-test for make hw-smoke (replaces the first stage in BRAM)
├── hack_demo/                      # Hack 16-bit C/Assembly demo app (toolchain self-test)
├── zephyr_workspace/               # Zephyr module: the vux9k board, SoC, dts (Apache-2.0, own README)
│   ├── app/                        # Zephyr Rust demo for the real board (rust_demo staticlib)
│   └── irq_echo/                   # Zephyr interrupt-driven UART echo (C) for the real board
├── linux_workspace/                # VUX9K Linux: the kernel's fragment and patches, its device tree, buildroot's external tree
│   ├── kernel/, dts/               # vux9k_nommu.config and patches/; vux9k.dts
│   ├── buildroot/                  # vux9k_nommu_defconfig, board/ (busybox, profile, users), package/ (one per program)
│   └── userland/                   # init, sysmon, vuxctl, fatcheck, vuxlink, memprobe, the card's busyboxes, scripts, MicroPython's variant
├── docs/                           # APP_DEVELOPMENT.md (application developers), RELEASING.md, dist-README.md
│   └── agents/                     # Topic guides for AI agents (indexed by AGENTS.md)
├── emu/                            # Rust emulator: core, CLI (vux9k-emu), Python module (vux9k_emu)
├── sim/                            # cocotb & pytest testbenches (run via sim/runners/test_sim.py)
│   ├── unit/                       # cocotb unit tests, one RTL module each
│   ├── integration/                # SoC-level cocotb tests, SD card and serial models
│   ├── runners/                    # pytest entry point and the cocotb runner (sim_runner.py)
│   ├── emu/                        # pytest tests on the emulator (firmware, demos, lockstep compare)
│   └── sd_transcripts/             # SD card exchanges both card models must reproduce
├── coverage/                       # thresholds.toml: minimum coverage per image
├── scripts/                        # Build/CI plumbing (elf2bin.py, run_riscv_tests.py, test_hardware.py, run_pnr.py, report_sta.py, ...)
│   ├── riscv_tests/, act4/         # riscv-tests and riscv-arch-test (ACT4) configuration
│   └── mcy/                        # mutation testing (mcy) driver
├── tools/                          # End-user CLI: vux_tool.py (v4 files, FAT32 images, RAM boot, install, put-tree, monitor, Linux's linux-put/get/time); 70-vux9k-board.rules (udev, ModemManager)
├── vendor/                         # bc_clone_rs and psram_controller (git submodules); riscv-tests (fetched on demand by run_riscv_tests.py), MicroPython and bc_clone_py (by make micropython-src), Linux and buildroot (by make linux-src), gitignored
└── build/                          # Unified build output (gitignored) - every generated artifact lands here
    ├── veryl/                      # veryl build --out-dir output: generated .sv/.map for soc/, soc/cpu/, soc/uart/, sim/
    ├── firmware/                   # firmware.bin/.hex (the first stage), stage2/STAGE2.BIN, apps/ (make apps' v4 files), hw_test/
    ├── hack/                       # Hack 16-bit firmware.bin/.hex
    ├── riscv_tests/                # riscv-tests ELFs/hex images; runs/<test>/ (program.hex, verdict.txt, sim.log)
    ├── zephyr/, zephyr-demo/, zephyr-irq-echo/  # Zephyr `west build` output (bc, the Rust demo, irq_echo)
    ├── synth/                      # soc.json, soc_syn.v, soc_pnr.json, soc_sta.json, pack.fs, unit netlists
    ├── act4/, eqy/, mcy/           # ACT4 ELFs, make eqy and make mutation work directories
    ├── emu/                        # emulator build (cargo target) and the Python module
    ├── coverage/                   # coverage reports (fw/: firmware lines from the emulator; rust/: host Rust lines)
    ├── buildroot/, linux/          # make linux-rootfs (the toolchain, busybox, rootfs.cpio, the card's programs); make linux (Image, vux9k.dtb)
    ├── linux-dist/                 # make linux-dist: the kernel's tree for the card (VUX9K/LINUX/), a release's kernel archive
    ├── dist/                       # make dist: the release tree (docs/APP_DEVELOPMENT.md)
    └── sim/                        # cocotb builds (<sim>[-gls]/<toplevel>/) and per-test run dirs/results
```

---

## License

This project is licensed under the **[MIT License](LICENSE)**.
Zephyr RTOS Out-of-Tree components (`zephyr_workspace/`) are licensed under the **Apache License 2.0** ([`zephyr_workspace/LICENSE`](zephyr_workspace/LICENSE)).
`sim/gowin_cells_sim.veryl` (Gowin cell models for gate-level simulation) contains portions adapted from [Yosys](https://github.com/YosysHQ/yosys) and is licensed under **MIT AND ISC**; the Yosys notice is in the file header.
Most files include SPDX license headers.
