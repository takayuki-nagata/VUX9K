# Developing applications for VUX9K

This guide is for writing applications that run on a Tang Nano 9K with the VUX9K
bitstream: RV32IM applications on Zephyr (in C or Rust) and Hack applications in C. It
follows the usual path: put the bitstream and a demo on the board, build your own
application, test it on the emulator, then run it on the board. The board also runs VUX9K
Linux, a noMMU Linux distribution of its own, whose kernel and card programs a release attaches
beside this archive (`vux9k-<tag>-kernel.tar.gz`; section 2, and the README's "Linux on the
board").

Everything referred to here is in the release archive (`vux9k-<version>-linux-x86_64.tar.gz`);
paths are relative to its top directory. `MANIFEST.json` there names the commit it was
built from, the first and second stages' versions and the tool versions it was built with.

Contents:
1. [Preparing the board](#1-preparing-the-board)
2. [The second stage and the demos](#2-the-second-stage-and-the-demos)
3. [Building an application](#3-building-an-application)
4. [Testing on the emulator](#4-testing-on-the-emulator)
5. [Running on the board](#5-running-on-the-board)
6. [Hardware revisions and compatibility](#6-hardware-revisions-and-compatibility)
7. [Reference](#7-reference)

## 1. Preparing the board

**Host requirements:** Linux on x86_64 (the emulator binary; glibc 2.35 or later),
Python 3.10 or later, and [openFPGALoader](https://github.com/trabucayre/openFPGALoader)
(packaged by most distributions, and part of the OSS CAD Suite). Your user needs access to
the board's USB device; openFPGALoader's documentation lists the udev rule.

**ModemManager.** If it runs on your host (most desktop distributions start it), install
`tools/70-vux9k-board.rules`, as its comment shows, so that it leaves the board alone.
ModemManager probes each new serial port, and openFPGALoader hands the board's JTAG port
back as a new one after every load. The probe sets 57600 baud, and the board's USB bridge
applies that rate to the board's serial port as well: the next session shows noise instead
of the board's output. `tools/vux_tool.py` warns when ModemManager can probe the board.

**Bitstream.** Load it into the FPGA's SRAM (lost at power-off, handy while trying a
release) or write it to the on-board flash (loaded at every power-on):

```sh
openFPGALoader -b tangnano9k bitstream/pack.fs      # SRAM
openFPGALoader -b tangnano9k -f bitstream/pack.fs   # flash
```

The bitstream contains the first stage of a two-stage boot in block RAM. At power-on (and
at every reset) it loads the second stage, `\VUX9K\STAGE2.BIN`, from the microSD card into
the PSRAM and starts it. A terminal on the board's serial port (115200 bps, 8N1) shows the
first stage's banner, then the second stage's `s2>` prompt; `help` lists its commands.
Holding button S2 while the board starts keeps the first stage at its own `s1>` prompt.

**microSD card.** The card needs a FAT32 partition as the first entry of an MBR partition
table (as most cards up to 32 GB come; an SDXC card formatted exFAT must be reformatted as
FAT32; GPT and cards without a partition table are refused), a directory `VUX9K` in its root,
and in it the second stage, `STAGE2.BIN`, with the applications in `VUX9K\APPS\`. Copy
`sd/VUX9K/` there with a PC, or leave the card in the board and install the second stage
over the serial port (section 2: `install-stage2` makes the directory), then `put` the
applications. Insert the card before power-on or reset. With no card, or no `STAGE2.BIN`,
the first stage says why and stays at its prompt.

## 2. The second stage and the demos

`tools/vux_tool.py` talks to the first and second stages over the serial port. It needs
pyserial (`pip install -r tools/requirements.txt`); `--port` defaults to finding the Tang
Nano 9K, or give it one, such as `--port /dev/ttyUSB1`.

```sh
python3 tools/vux_tool.py sd-info                                 # the card as the first stage sees it
python3 tools/vux_tool.py install-stage2 sd/VUX9K/STAGE2.BIN      # install it without a PC
python3 tools/vux_tool.py run sd/VUX9K/STAGE2.BIN                 # start it without writing the card
```

`install-stage2` starts the given second stage from the serial port (a RAM boot) and has
it write itself to the card as `STAGE2.BIN`, keeping the previous one as `STAGE2.OLD`: when
`STAGE2.BIN` is missing, broken or older than the first stage starts (v10, below), the first
stage starts `STAGE2.OLD`. `run` is the RAM boot
alone, for trying a second stage or recovering a card. `monitor` opens a plain terminal
(Ctrl+] q leaves it; Ctrl+] t, p and g are `linux-time`, `linux-put` and `linux-get` at
Linux's prompt); it sends what you type or paste 16 bytes at a time, 20 ms apart, as
Linux's UART has a 32-byte RX FIFO and a paste sent back to back can lose bytes
(`--paste-chunk`, `--paste-gap-ms`).

The second stage is a file manager and launcher (`help` lists its commands; the README's
"The second stage's prompt" describes them): `ls`, `cd`, `cat`, `hexdump`, `crc` (a file's
CRC-32 and size), `rm`, `mkdir`, `rmdir`, `mv`, `put` (a file over the serial port), `run`,
`linux`, `info`, `install`, `reset`. It reads FAT32 with 8.3 and long names (long names read only); what it writes gets
8.3 names. `linux [IMAGE DTB]` boots a noMMU Linux kernel as `make linux` builds it, the
upstream `Image` and its device tree unchanged (by default `\VUX9K\LINUX\Image` and
`\VUX9K\LINUX\vux9k.dtb`; `vux_tool.py linux`), in M-mode at `0x8000_0000` with `a1` =
`0x807F_0000`, the device tree (the README's "The second stage's prompt" has its checks);
a release attaches it as `vux9k-<tag>-kernel.tar.gz`: copy its `VUX9K/LINUX/` to the card (or
`vux_tool.py put-tree DIR/VUX9K VUX9K` from its directory DIR: the two, its programs in
`VUX9K/LINUX/BIN/`, skipping the files the card already has the same and any empty file). The kernel mounts the
card's partition on `/mnt/sd` (read and write; sync or umount before power goes) and runs
programs from `/mnt/sd/VUX9K/LINUX/BIN/`, which is on the shell's `PATH`. The SoC has no
real-time clock: `vux_tool.py linux-time`, at the shell's prompt, sets Linux's clock and time
zone from the host's, and the card keeps them across boots (README, "Linux on the board", which
describes the rest: the user `dev` and its home on the card, the tools, MicroPython, the card's
check). On the board the second stage reads the ~3.6 MB Image in 14.3 s and the kernel
reaches the shell's prompt 14.4 s later.
The board's six LEDs are the kernel's LED class: `/sys/class/leds/led0` (the kernel's
`heartbeat` trigger, faster under load), `led1`-`led4`, the bar of `sysmon`, a system monitor
(Rust) that init starts at boot, and `led5` (`mmc0`: the card's accesses). The bar shows the CPU's
use in quarters, and with the button S2 the memory in use and then the 1-minute load
(`sysmon -m cpu|mem|load -i MS -v`; init's runs as root: `ledctl off` stops it and frees its LEDs). Any LED takes another trigger
(`echo timer > /sys/class/leds/led0/trigger`, `none`) or a value (`echo 1 > .../brightness`).
`sd/VUX9K/APPS/` holds the demos as v4 files for the card; copy the directory to
`\VUX9K\APPS\` (or `put` them there; `put` needs the directory, which `mkdir` makes, at the
prompt or as `vux_tool.py mkdir VUX9K/APPS`) and start one with `run`:

```sh
python3 tools/vux_tool.py put sd/VUX9K/APPS/HELLO.BIN VUX9K/APPS/HELLO.BIN
python3 tools/vux_tool.py run-app VUX9K/APPS/HELLO.BIN
```

| File | What | Where it runs |
|---|---|---|
| `HELLO.BIN` | prints the first stage's a0-a2; `r` goes back to the first stage | the PSRAM at `0x8000_0000` |
| `ZEPHYR.BIN` | the Zephyr Rust demo | the PSRAM at `0x8000_0000` (it never returns: S1 goes back to the first stage) |
| `IRQECHO.BIN` | Zephyr's interrupt-driven UART echo | the PSRAM at `0x8000_0000` |
| `BC.BIN` | [bc_clone_rs](https://github.com/takayuki-nagata/bc_clone_rs), an arbitrary-precision calculator (`bc`) on Zephyr: self-tests, then its `bc> ` prompt. ~260 KB: on the board `put` takes ~29 s, `run`'s load ~2 s, and bc reaches its prompt ~1 s later | the PSRAM at `0x8000_0000` (it never returns, like `ZEPHYR.BIN`) |
| `MPY.BIN` | [MicroPython](https://micropython.org) 1.29.0's Zephyr port: its banner, then the `>>> ` prompt on the UART (Ctrl-C stops a running program; arbitrary-precision integers, `time`, f-strings, a 256 KB heap), with [bc_clone_py](https://github.com/takayuki-nagata/bc_clone_py) frozen in: `import bc_clone; bc_clone.repl(mathlib=True)` is bc (`quit` returns to `>>> `), `import bc_selftest; bc_selftest.run()` its self-test. ~351 KB: on the board `put` takes ~39 s, `run`'s load ~3 s, the self-test ~11 s, and a bc line a fraction of a second (`4*a(1)` at scale 20: ~0.5 s) | the PSRAM at `0x8000_0000` (it never returns, like `ZEPHYR.BIN`) |
| `HACK.BIN` | the Hack C demo | Hack's segments in the PSRAM, in Hack mode; at its end it soft-resets back to the first stage |

`demos/` holds the Zephyr and Hack demos' raw images for the emulator (section 4).

**Upgrading from v0.4.x.** The bitstream is v0.4.0's (the same `pack.fs`, the first stage v4
in it): leave the flash as it is. The card's format and the v4 files are unchanged, and
v0.4.x's applications run as they are. The second stage is v14 (v0.4.x
had v12): it adds `crc`, with which `put-tree` skips the files the card already has the same
(with an older one it sends every file). Linux is new in most of what it does: the kernel's
tree now brings the card's programs (`VUX9K/LINUX/BIN/`), MicroPython's modules (`PYLIB.TAR`)
and a user, `dev`, whose home Linux creates on the card at the first boot (`\home\dev\`).
v0.4.x's Linux had no card: its shell was root's, in the initramfs, so nothing on the card
comes from it but its `Image` and `vux9k.dtb`, which the new tree replaces. Install the second
stage, then unpack the kernel's archive beside this tree's directory and put its card tree:

```sh
python3 tools/vux_tool.py install-stage2 sd/VUX9K/STAGE2.BIN      # the old one becomes STAGE2.OLD
tar -xzf ../vux9k-<tag>-kernel.tar.gz -C ..
python3 tools/vux_tool.py put-tree ../vux9k-<tag>-kernel/VUX9K VUX9K # the Image, the device tree, BIN/, PYLIB.*
python3 tools/vux_tool.py linux                                   # then monitor for its console
```

**Upgrading from v0.3.x.** This release's CPU has the M extension (RV32IM), and its second
stage and applications use it; v0.3.x's CPU traps those instructions. Its timer moved too:
`mtime` and `mtimecmp` are the CLINT's (`0x2000_0000`), not at `0x4000_1000` any more, so
v0.3.x's second stage and its applications that use the timer don't run on this bitstream
(`0x4000_1000` is unassigned now: it reads 0 and ignores writes). The UART has LiteX
liteuart's registers now (README's map): v0.3.x's second stage and every v0.3.x application
that uses the UART (all the demos, any Zephyr application) don't work on this bitstream either
and must be rebuilt.
Write the new bitstream to the flash first, then the card: the new first stage doesn't start
a second stage older than v10 (`[BOOT] STAGE2.BIN: too old, needs v10 (install-stage2): v6`)
and stays at its `s1> ` prompt, from where `install-stage2` works; and v0.3.x's bitstream
can't run the new second stage, which then says "needs a CPU with RV32M: program the v0.4.0
bitstream or later" and stops (program the flash then; the card stays as it is). The card's
format and the v4 files are unchanged: install the second stage and put the new
applications over the old ones:

```sh
openFPGALoader -b tangnano9k -f bitstream/pack.fs                 # first
python3 tools/vux_tool.py install-stage2 sd/VUX9K/STAGE2.BIN      # the old one becomes STAGE2.OLD
python3 tools/vux_tool.py put sd/VUX9K/APPS/HELLO.BIN VUX9K/APPS/HELLO.BIN
python3 tools/vux_tool.py run-app VUX9K/APPS/HELLO.BIN
```

(or copy `sd/VUX9K/` to the card with a PC, after the flash). **From v0.2.x**, whose
applications and Boot Manager were in slots between the partition table and the first
partition: the same steps, with `python3 tools/vux_tool.py mkdir VUX9K/APPS` before the first
`put`. This release ignores the slots and leaves them as they are; the first partition must be
FAT32 (v0.2.x took exFAT and FAT16 too: format it as above). v0.2.x wrote its slots to fixed
sectors, LBA 64-703, whatever the partition table said: on a card whose first partition starts
below LBA 2048 (LBA 63, as some formatters make it) they overwrote the partition's FSInfo, its
backup boot sector and the start of its FAT (Linux then says `Invalid FSINFO signature:
0x56555839`, "VUX9"). Format such a card again before the upgrade. v0.2.x's applications
don't run: they ran from the block RAM, and their slot images are v3 files, which `run`
refuses ("not a VUX9 v4 file"). Rebuild them for the PSRAM (section 3).

## 3. Building an application

The CPU is RV32IMA with Zicsr and Zifencei, machine and user modes (applications run in
machine mode, Linux's processes in user mode), at 18 MHz, with a 16 KB boot
ROM (the first stage, read-only) and 8 MB of PSRAM, its only RAM. The Zephyr board `vux9k`
links applications into the PSRAM: the image runs in place from `0x8000_0000` (4 MB, where
the second stage's `run` loads it), its RAM is the 3 MB from `0x8040_0000`. In the PSRAM, a
fetch that misses the 16 KB instruction cache (8-word lines) waits ~49 cycles (~100 when the
data cache first writes that line back), and a load
or store that misses the 2 KB data cache (write-back, 8-word lines) ~49 (~99 when the line
it replaces holds stores, which are written back first); a hit takes no longer than a fetch
or load from the ROM, and a store that hits stays in the data cache without waiting. The
board's reset button (S1) drops the stores the data cache still holds: after it, as after
power-on, write before reading; a soft reset keeps them.
Misaligned loads and stores trap, and so does any CSR that isn't implemented
([RV32 CSRs](../README.md#rv32-csrs) in the repository's README lists them).

### Zephyr (C or Rust)

Install Zephyr and its SDK in the versions in `MANIFEST.json` (`pins.zephyr`,
`pins.zephyr_sdk`; the Zephyr SDK needs only the `riscv64-zephyr-elf` toolchain), as in
Zephyr's Getting Started Guide. Then unpack the board support package and build:

```sh
tar -xzf zephyr/vux9k-zephyr-bsp.tar.gz            # -> vux9k-zephyr-bsp/
west build -b vux9k $ZEPHYR_BASE/samples/hello_world -- \
    -DEXTRA_ZEPHYR_MODULES=$PWD/vux9k-zephyr-bsp
```

`build/zephyr/zephyr.bin` is the image for the emulator (`--mode riscv`).
Use it as `west build` writes it: it carries the initial values of `.data`, which the
image copies to its RAM at startup.

- **C:** any Zephyr application; start from `samples/hello_world`. Size still costs time:
  `run` loads a file at ~100 cycles a byte (on the emulator, which follows the RTL
  cycle for cycle: ~0.1 s for 13 KB, ~1.5 s for `BC.BIN`'s 260 KB), so Zephyr's size options
  still pay off.
- **Rust:** `vux9k-zephyr-bsp/app/` is a template: a Zephyr application whose logic is a
  Rust `no_std` staticlib (`app/rust_demo`), called from `app/src/main.c` through small
  C wrappers for Zephyr's API. It needs Rust (`pins.rust`) with the target
  `riscv32im-unknown-none-elf` (`rustup target add riscv32im-unknown-none-elf`). Its
  `prj.conf` keeps it small (minimal libc, `printk` without `printf`, small stacks; 13 KB).
- The board `vux9k` enforces its 4 MB / 3 MB at link time.
- The console is the SoC's UART, which has LiteX liteuart's registers, so the board uses
  Zephyr's own driver (`litex,uart0`). It also has the interrupt-driven API
  (`CONFIG_UART_INTERRUPT_DRIVEN`): RX and TX on the machine external interrupt
  (`vux9k-zephyr-bsp/README.md`, "UART"; `vux9k-zephyr-bsp/irq_echo/` is an example). The
  UART's TX event is a level (the TX FIFO has room), so a callback that has nothing more to
  send calls `uart_irq_tx_disable()`, or the interrupt comes back at once; EV_PENDING is
  EV_STATUS masked by EV_ENABLE once EV_ENABLE isn't 0, as the driver's
  `uart_irq_is_pending()` expects (with EV_ENABLE 0 it shows EV_STATUS, for Linux's polled
  driver);
  `uart_err_check()` returns `-ENOSYS` (the UART has no error flags). The system timer is the CLINT's
  `mtime` (`0x2000_0000`, SiFive's `riscv,clint0` layout: `mtimecmp` at `+0x4000`, `mtime`
  at `+0xBFF8`; 18 ticks per microsecond); the board runs the kernel tickless at 1000
  ticks/s, so timeouts have 1 ms resolution.

### Hack (C)

Hack applications are compiled with [hack_tools](https://github.com/takayuki-nagata/hack_tools)
(`pins.hack_tools`): `hcc` (from the `m2h` Python package) translates C through
msp430-gcc (`pins.msp430_gcc`, TI's MSP430 GCC) into Hack assembly and assembles it with
`has`. Install the three: `has` from the hack_tools release archive (on `PATH`),
`pip install https://github.com/takayuki-nagata/hack_tools/releases/download/<version>/m2h-<version without v>.tar.gz`,
and MSP430 GCC with `msp430-gcc` on `PATH`.

`hack/` holds the Hack demo's source as a template (`main.c` includes `uart.c`, which
writes to the UART at Hack address 24576):

```sh
hcc -r hack/main.c -o app.bin    # the image for the emulator (--mode hack)
```

Hack mode sees the UART at `0x6000`-`0x6003` (RXTX, TXFULL, RXEMPTY, EV_STATUS), the GPIO at
`0x6004`-`0x600F` and 24K words
of RAM (`0x0000`-`0x5FFF`); its code and data are in the PSRAM, in two segments, so a fetch that
misses the instruction cache waits ~49 cycles and a load or store that misses the data cache
~49 (~99 with a write-back); 8 consecutive RAM words share a data-cache line
([Hack Mode Address Space](../README.md#hack-mode-address-space-16-bit-word-addresses)).
The instruction segment holds at most 64 KB of code (32K instructions, two to a 32-bit word).
The data segment is 96 KB of the PSRAM: each of the 24K RAM words is a 32-bit word of its
own (Hack's registers are 32 bits wide in this CPU), and a store writes the whole word. `run`
zeroes the data segment before it starts the program. The instruction cache drops a line on
every store into the PSRAM by its index alone, and lines hold 8 words, so a store to RAM word
`A` also evicts the 16 instructions of the line holding instruction `2A` (`2A` with its low 4
bits cleared, and the 15 after it, modulo 8192); a loop that writes RAM words with the same
low bits as its own addresses fetches its code again. A Hack application starts at 0; to
give the board back to the first stage, it soft-resets without a mode (below).

### Packaging an application for the card

The second stage's `run` starts VUX9 v4 files (the README's "VUX9 file header"):
`tools/vux_tool.py mkv4` wraps an image in one. The header's ISA and load address decide
where it runs:

| Application | `mkv4` | Where it runs |
|---|---|---|
| Zephyr on the board `vux9k`, or RV32 linked into the PSRAM | the default (`0x8000_0000`) or `--load-addr` inside `0x8000_0000`-`0x806F_FFFF` | the PSRAM, in place |
| Hack | `--mode hack` (load address 0: an offset in Hack's instruction segment) | Hack's segments in the PSRAM, at most 64 KB of code, in Hack mode from 0 |

```sh
python3 tools/vux_tool.py mkv4 --name "my app" build/zephyr/zephyr.bin APP.BIN
python3 tools/vux_tool.py mkv4 --mode hack --name "my hack app" app.bin HACKAPP.BIN
```

The PSRAM window is `XMEM_BASE` (`0x8000_0000`) up to the second stage at `STAGE2_BASE`
(`0x8070_0000`); the entry point defaults to the load address. Code there can run slower: a
fetch that misses the 16 KB instruction cache waits ~49 cycles, a load or store that misses
the 2 KB data cache ~49 (~99 when it writes a line back first); stores that hit don't wait. A PSRAM application starts with `a0` = 1 on an SDHC card (else 0),
`a1` = the FAT32 partition's first LBA, `a2` = the first stage's version, and the first stage
in the ROM (a soft reset goes back to it); `sd/VUX9K/APPS/HELLO.BIN` and the Zephyr
demos are. `run` checks the file's magic, mode and size before it writes anything; it then
loads the payload into the PSRAM below the second stage while it computes the CRC, and starts
nothing if the CRC differs or the load address is outside its ISA's window (so such a file
has overwritten only the PSRAM below the second stage).
RV32 runs from the PSRAM only: an RV32 file at load address 0 (`mkv4 --load-addr 0`, the
read-only boot ROM) is refused; link it into the PSRAM and wrap it again.

## 4. Testing on the emulator

`emu/vux9k-emu` models the SoC cycle for cycle: both ISAs, the memories and every
peripheral, with the UART's and SD card's real timing. Start an application directly,
without the boot stages, from its image and ISA:

```sh
emu/vux9k-emu --no-firmware --load build/zephyr/zephyr.bin --mode riscv --stdio
emu/vux9k-emu --no-firmware --load app.bin --mode hack --stdio
```

`--mode` starts the CPU in that ISA with the image where the second stage's `run` would put
it: an RV32 image in the PSRAM at `0x8000_0000` (where the board `vux9k` links), a Hack image
at the start of Hack's instruction segment (also in the PSRAM, at `0x8000_0000`). `--load-addr ADDR` gives the load address of an image
linked elsewhere (as `mkv4 --load-addr`): an RV32 image at 0 goes into the boot ROM in place
of the first stage, at most 16 KB (the ROM's size). That is the emulator's own direct load (on the board it
would take a bitstream with it in the ROM): the second stage starts RV32 files only in the
PSRAM.

- `--stdio` connects the UART to the terminal (input goes line by line); `--tcp PORT`
  serves it on `localhost:PORT` instead, for a terminal program.
- `--until TEXT` stops with exit status 0 once the output contains `TEXT`, and
  `--cycles N` stops after N cycles (exit status 1 if `--until` hasn't matched): together a
  test for scripts. Interactive runs keep to 18 MHz; `--speed 0` runs as fast as possible.
  A run with neither `--stdio` nor `--tcp` stops after 100M cycles unless `--cycles` says
  otherwise.
- `--sd IMAGE` puts a card image in the socket (`--sd-write-back` writes the card's changes
  back to `IMAGE` on exit; `--sdsc` makes it an SDSC card; `--no-card` leaves the socket empty).
- `--trace FILE` logs every executed instruction; `vux9k-emu --help` lists the rest.

Started this way, an application finds its image at its load address, the CPU in the ISA
of `--mode` starting there, the other memories zeroed, and an empty SD card (a card image can be given with `--sd
IMAGE`; `vux_tool.py mkfat` makes one).

**From Python.** `emu/vux9k_emu.abi3.so` is the emulator as a Python module (CPython 3.10
or later, Linux x86_64). Put `emu/` on `sys.path`:

```python
import sys
sys.path.insert(0, "emu")
import vux9k_emu

soc = vux9k_emu.Soc("real")
with open("demos/zephyr-demo.bin", "rb") as f:
    soc.load_app(f.read(), "riscv", 0x8000_0000)
end = soc.run_until_tx(b"All Rust application tasks finished successfully!", 40_000_000)
assert end is not None, soc.uart_received()
print(f"demo finished after {soc.cycle} cycles ({soc.cycle / 18e6:.2f} s at 18 MHz)")
```

The board's way, from a card: `emu/firmware/` holds the first stage's ROM image (what
the bitstream's boot ROM holds), `--firmware emu/firmware` boots them, and the first stage
starts the second stage from a card image made with `vux_tool.py mkfat`:

```sh
python3 tools/vux_tool.py mkfat card.img --file VUX9K/STAGE2.BIN=sd/VUX9K/STAGE2.BIN \
    --file VUX9K/APPS/HELLO.BIN=sd/VUX9K/APPS/HELLO.BIN
emu/vux9k-emu --firmware emu/firmware --sd card.img --stdio
```

At the `s2>` prompt, `run VUX9K/APPS/HELLO.BIN` starts the demo (input before the prompt
is a key for the first stage, which then stays at its own). From Python:

```python
import sys
sys.path[:0] = ["emu", "tools"]
import vux9k_emu
import vux_tool

files = {}
for name in ("STAGE2.BIN", "APPS/HELLO.BIN"):
    with open(f"sd/VUX9K/{name}", "rb") as f:
        files[f"VUX9K/{name}"] = f.read()
soc = vux9k_emu.Soc("real")
soc.load_readmemh(open("emu/firmware/firmware.hex").read())
soc.sd_insert(vux_tool.build_fat32_image(files))
assert soc.run_until_tx(b"s2> ", 40_000_000) is not None, soc.uart_received()
soc.uart_send(b"run VUX9K/APPS/HELLO.BIN\r")
assert soc.run_until_tx(b"for the first stage.\n", 20_000_000) is not None, soc.uart_received()
print(soc.uart_received().decode().splitlines()[-2])
```

Useful methods of `Soc`: `load_app(image, mode, addr)` (`mode` `"riscv"` or `"hack"`,
as `--load --mode`; `addr` as `--load-addr`, with the same default), `load_readmemh(rom)` (the boot ROM's image, as `--firmware`),
`sd_insert(image)` (a card, as `--sd`), `reset()` (power-on reset; load the image again after it),
`run(max_cycles)`,
`run_until_tx(needle, max_cycles)` (returns the output position after `needle`, or
`None`), `uart_send(bytes)`, `uart_received()` (output so far),
`set_button(pressed)`, and the properties `leds`, `cycle`, `pc`, `regs`,
`mcause`/`mepc`/`mtval`.

## 5. Running on the board

Put the application on the card and start it from the second stage's prompt, with the card
in the board:

```sh
python3 tools/vux_tool.py put APP.BIN VUX9K/APPS/APP.BIN    # put, over the serial port
python3 tools/vux_tool.py run-app VUX9K/APPS/APP.BIN        # run; then `monitor` for its output
```

or copy it to `\VUX9K\APPS\` with a PC and type `run VUX9K/APPS/APP.BIN` at the `s2>`
prompt in a terminal (`monitor`). Every application (Zephyr, `HELLO.BIN`, Hack ones) leaves
the first stage in the ROM: button S1 or a soft reset starts the boot again, as below. What
applies to anything that runs there:

Writing `0x5A5A_A55A` to `0x4000_300C` resets the CPU only (S1, the board's reset, resets the
whole SoC) and starts the first stage again, which boots the card. A Hack program writes `0x0000_A55A` to `0x600C` instead,
formed by addition such as `0x255A + 0x4000 + 0x4000` (an `@n` holds at most `0x7FFF`), and
without writing `0x6008` first: a soft reset without a mode starts RV32, the first stage (the
Hack demo ends this way).
The UART (its FIFOs; its EV_ENABLE is cleared), timer, GPIO and SD SPI master keep their
state across it ([Memory & MMIO Register Map](../README.md#memory--mmio-register-map)); so
does the CLINT's `msip`: clear it before the soft reset if you set it, or the next program
takes a machine software interrupt as soon as it enables `mie.MSIE`.

**If output stops after ~128 bytes** or arrives seconds late: the Tang Nano 9K's on-board
USB-UART bridge (BL702) does this when another full-speed USB device is busy on the same
USB hub. It is on the host side, not in the SoC. Plug the board into its own USB port or
hub.

**If the output is noise** (about half the expected bytes, mostly non-ASCII), usually in
the first session after loading the bitstream: the bridge runs at a baud rate
ModemManager set. Install the udev rule (section 1).

## 6. Hardware revisions and compatibility

This guide and the README describe the hardware revision with the PSRAM and the two-stage
boot: the RV32 and Hack address spaces and their registers, the CSRs, the VUX9 v4 file
header, `\VUX9K\STAGE2.BIN` on a FAT32 card, and the state a program starts in. Within the
releases of one minor version, a patch release doesn't break applications or SD cards: an
application that uses only what is documented, and a card prepared for an earlier patch
release, keep working. (The v0.2.x releases, the previous revision, kept that promise for
their slots, which this revision no longer reads.) v0.4.0 added RV32M to this revision: v0.3.x's
applications and cards keep working on it, but software built for v0.4.0 or later needs its
bitstream ("Upgrading from v0.3.x", section 2). The same release moved the timer to the
CLINT (`0x2000_0000`) and broke that promise for the timer: v0.3.x's second stage doesn't
start on it (the first stage refuses second stages before v9, v10 since the UART's change
below), and v0.3.x's applications
that use the timer at `0x4000_1000` must be rebuilt: that page is gone (it reads 0 and
ignores writes, as an unassigned address does). The same release added U-mode, which changes
one thing for M-mode software: `mstatus.MPP` is real now, so an `mret` with MPP left at 0 (after
writing `mstatus` without it, or a second `mret` without a trap between) lands in U-mode. The same release
removed the UART's receive-error flags: status bits 2 and 3 (`overrun`, `frame_err`) read 0, and
reading the status register no longer clears anything. A byte that arrives with the RX FIFO full
is still dropped, and a frame with a low stop bit is still received; software that checked those
bits sees no errors. Then the same release replaced the UART's registers with LiteX liteuart's
(README's map: RXTX at `0x00`, TXFULL `0x04`, RXEMPTY `0x08`, the events and EV_ENABLE, a TX
interrupt) and broke the promise for the UART too: v0.3.x's data register is still at `0x00`,
but its status register at `0x04` is TXFULL now (bit 1, `tx_full`, reads 0: a program that waits
on it sends into a full FIFO and loses bytes) and `rx_empty` moved to `0x08`, so v0.3.x's second
stage and applications that use the UART must be rebuilt (the first stage refuses second stages
before v10). The receive interrupt needs EV_ENABLE's RX bit now. Hack's `0x6001`-`0x6003` are
TXFULL, RXEMPTY and EV_STATUS. v0.5.0 keeps v0.4.0's hardware (the same bitstream) and its
applications and cards working; it is a minor release for what it adds: Linux as a distribution
of its own ("Upgrading from v0.4.x", section 2).

A later hardware revision makes no such promise. Its memory map, registers, file format,
SD card layout and loaders may all change, and its release says how to rebuild and
rewrite applications for it. Applications that reach the hardware only through Zephyr's
APIs are the easiest to move: they may need no more than a rebuild for that revision's
board. Applications that use addresses or registers directly may need changes.

Even on this revision, only the documented addresses, registers and bits are an
interface. The address aliases, what an undocumented address or register offset reads,
and the absence of access faults are how the hardware happens to behave
([Memory & MMIO Register Map](../README.md#memory--mmio-register-map)); don't rely on
them.

## 7. Reference

In the repository's [README](../README.md):
[Memory & MMIO Register Map](../README.md#memory--mmio-register-map),
[RV32 CSRs](../README.md#rv32-csrs),
[Two-stage boot](../README.md#two-stage-boot-the-first-stage-and-the-sd-card),
[VUX9 file header](../README.md#vux9-file-header-64-bytes-v4) (`vux_tool.py mkv4` writes it),
[the first stage's prompt](../README.md#2-the-first-stages-prompt).

**Licenses:** the VUX9K SoC, firmware, tools and emulator are MIT (`LICENSE`); the Zephyr
board support package is Apache-2.0 (its `LICENSE`). `THIRD_PARTY_LICENSES.txt` covers the
third-party code in the binaries.
