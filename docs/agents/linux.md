---
paths:
  - "linux_workspace/**"
  - "sim/emu/test_linux.py"
  - "scripts/make_linux_dist.py"
  - "scripts/hw_linux.py"
  - "sim/integration/linux_checks.py"
  - "firmware/fw_common/src/linux.rs"
  - "sim/integration/linux_stub.py"
  - "emu/crates/vux9k_emu/src/profile.rs"
  - "sim/emu/kprofile.py"
  - "emu/crates/vux9k_emu/src/csr.rs"
  - "emu/crates/vux9k_emu/src/periph/clint.rs"
  - "emu/crates/vux9k_emu/src/periph/uart.rs"
  - "emu/crates/vux9k_emu/tests/linux.rs"
  - "emu/crates/vux9k_emu/src/sdcard.rs"
  - "emu/crates/vux9k_emu/src/periph/sdspi.rs"
  - "sim/integration/sdcard_protocol.py"
  - "sim/emu/test_sd_transcripts.py"
  - "soc/sdcard_spi.veryl"
---

# noMMU Linux (linux_workspace/, the kernel on the emulator)

Read before changing `linux_workspace/`, `make linux-src`, `linux-rootfs`, `linux`, how
the emulator starts a kernel (`Soc::load_linux`, `vux9k-emu --linux`) or how the second
stage's `linux` does (`fw_common::linux`). Index and the rules that apply everywhere: [`AGENTS.md`](../../AGENTS.md).

## What exists, and where it runs

- `make linux-src` unpacks the kernel's (`LINUX_VERSION`, 7.3) and buildroot's
  (`BUILDROOT_VERSION`) release tarballs into `vendor/` (sha256-pinned, `fetch_archive`).
- `make linux-rootfs` runs buildroot out of its tree into `build/buildroot/` with the external
  tree `linux_workspace/buildroot/` (`vux9k_nommu_defconfig`): an RV32IMA ilp32 uClibc-ng
  toolchain that writes FLAT executables, and busybox as `rootfs.cpio`. Buildroot builds no
  kernel.
- `make linux` builds `vendor/linux-*` with that toolchain into `build/linux/`:
  `rv32_nommu_virt_defconfig` with `linux_workspace/kernel/vux9k_nommu.config` merged over it,
  the cpio built in uncompressed (`Image`), and the device tree
  `linux_workspace/dts/vux9k.dts` (`vux9k.dtb`).
- `make test-linux-emu` (`sim/emu/test_linux.py`) boots it on the emulator's `real` profile to
  busybox's shell and runs a few commands, twice: from `load_linux`, and from a FAT32 card
  (vux_tool's mkfat) through the first stage, the second stage and its `linux`, and runs the
  board's test, `scripts/hw_linux.py` (`make test-hw-linux`, test-tiers.md), against the
  emulator's CLI with `make linux-dist`'s tree. It runs only with `VUX9K_LINUX_TEST=1`, which that
  target sets, so `test-emu` (`pytest sim/emu`, CI) skips it even where an Image exists. The
  target also sets `VUX9K_REQUIRE_FAT_TOOLS=1` (as `make test-fat`): without dosfstools and mtools
  it fails, where a plain pytest skips the fsck.fat checks visibly (`have_fsck`). None of
  these targets is in `test-sim` or `test-slow`. The first buildroot run takes ~40 min on a 2-vCPU
  machine, a kernel rebuild ~6 min.
- `make linux-dist` (`scripts/make_linux_dist.py`) puts the kernel as it goes on the card into
  `build/linux-dist/` (`VUX9K/LINUX/Image` and `vux9k.dtb`, this tree's programs for the card in
  `VUX9K/LINUX/BIN/` ("Userland packages"), MicroPython's modules as `VUX9K/LINUX/PYLIB.TAR`
  ("MicroPython") with its version as `VUX9K/LINUX/PYLIB.VER`, the kernel's `linux.config`, `MANIFEST.json` with
  each card file's size and sha256 and the build's sizes for the memory table, `SHA256SUMS`;
  `sim/emu/test_make_linux_dist.py`). It is not part of
  `make dist`, which needs no Linux build. CI's job `linux` (beside `test`, so the kernel adds
  nothing to that job's time) runs `make linux-dist test-linux-emu` and on pushes uploads the
  tree as `vux9k-linux-<sha>`. It caches `build/buildroot` under an exact key (the source pins
  and `linux_workspace/buildroot/`), never a partial match: buildroot would keep the packages
  an older configuration built (below). Its size counts against the repository's 10 GB of
  Actions cache that `test`'s caches share (evicted least recently used); the unpacked kernel
  tree is fetched each run rather than cached.
- **The kernel runs on the real SoC (`Profile::Real`).** Its UART's liteuart registers
  (`periph/uart.rs`) are the RTL's (`uart_regs`), held to the RTL by the lockstep program
  `liteuart`, as its CLINT at `0x2000_0000` (`periph/clint.rs`, `timer_core`) is by `clint`.
  There is no Linux profile any more: the emulator-only one that had both ahead of the RTL
  was removed once the RTL had them. `load_linux` (`--linux`) only puts the kernel and the DTB
  into the PSRAM and starts it without firmware; `isa-test` refuses it (no PSRAM). The board
  boots the same kernel through both stages (`make test-hw-linux`, first on 2026-11-11, below).
- **The second stage boots the same files from the card** (`linux [IMAGE DTB]`, both or
  neither; `\VUX9K\LINUX\Image` and `\VUX9K\LINUX\vux9k.dtb` by default: upstream's
  `arch/riscv/boot/Image` and dtc's output, unchanged, no VUX9 header). `fw_common::linux`
  checks both headers before anything is written (the Image's magic2 `RSC\x05`,
  `text_offset` 0, an `image_size` that ends at `map::LINUX_DTB_ADDR`, a file of at most
  `map::LINUX_IMAGE_MAX`, 7 MB, below the second stage, which runs while it loads; the device
  tree's magic, `totalsize` equal to the file's size, at most `map::LINUX_DTB_MAX`, 56 KB,
  below the second stage's stack: `stage2/bootstrap/link.x` asserts its image ends below the
  slot), then reads the device tree and the Image into place and jumps with `load_linux`'s
  handoff (a0 = 0, a1 = the device tree, mie and mstatus.MIE cleared, EV_ENABLE left 0).
  `map::LINUX_DTB_ADDR` is a copy of `soc::LINUX_DTB_ADDR`: change both. Names: a PC's copy
  may give the files long names; `resolve` finds them by their 8.3 alias or long name, case
  ignored, and mkfat's upper-case 8.3 names too. The emulator tests use a stand-in kernel
  (`sim/integration/linux_stub.py`: the 64-byte header, then code that prints a0-a2, mie,
  mstatus and word sums of both files), the RTL one too (`test_soc_stage2.py`); the load of
  the real 3.2 MB Image is ~230M cycles (~70 a byte), ~13 s at 18 MHz.

## Things that are not obvious

- **Every exec copies the whole executable into contiguous RAM.** Buildroot links riscv FLAT
  with `elf2flt -r`, and the kernel's binfmt_flat then loads text and data together. Without
  `-r` the text would be mapped straight from the ramfs. That doesn't work on riscv: its PIC
  code reaches its data PC-relatively, so the two must stay at their linked distance (a
  try ended in SIGILL at an unrelocated text address). FDPIC is in the kernel but not in
  buildroot's riscv toolchain. So busybox is kept small (`board/busybox.config`: allnoconfig
  plus hush and core applets, ~207 KB; "Memory budget"), and init is this tree's own small program ("Init"),
  not busybox's. Buildroot's `busybox-minimal.config` (780 KB) needed order-8 allocations that 8 MB
  could not keep.
- **All 8 MB of the PSRAM go to the kernel.** The stages' memory (from `0x806F_0000`) is free
  once the kernel runs. The DTB sits in the top 64 KB (`soc::LINUX_DTB_ADDR`, `0x807F_0000`,
  and `fw_common::map::LINUX_DTB_ADDR` for the second stage), and the kernel reserves its pages.
- **buildroot sets `BR2_SOFT_FLOAT` for no RISC-V target.** A riscv32 without F would get
  uClibc's FPU configuration, whose riscv32 fenv needs F (`frrm`). `external.mk` replaces
  `UCLIBC_FLOAT_CONFIG` with the soft-float one. This works because uClibc's configuration
  fixups expand it only when they run, after `external.mk` is read.
- **buildroot does not rebuild a package when its configuration changes.** After editing the
  defconfig or `board/`, remove `build/buildroot/target`, the package's `build/buildroot/build/<pkg>-*`
  and every `.stamp_target_installed` before `make linux-rootfs`. A toolchain option needs
  `rm -rf build/buildroot`.
- `FORCE_UNSAFE_CONFIGURE=1` is set because host-tar's configure refuses to run as root, which
  a CI container is.
- **The kernel fragment check.** `make linux` stops if a fragment's `CONFIG_X=` value is not in
  the final `.config`. For `# CONFIG_X is not set` it stops only if X ended up set: an option
  whose dependencies are off is dropped from `.config`. In 7.3, `PREEMPT_NONE` exists only
  where `ARCH_NO_PREEMPT` is set, and riscv has lazy preemption.
- **The console's name is `liteuart`, and its tty is `ttyLXU`.** `console=ttyLXU0` matches no
  console, `/dev/console` has no driver behind it, and init prints nothing.
- **liteuart runs on the UART's interrupt** (patches/0006-irqchip-vux9k-meip.patch, since
  2026-11-21). The UART drives the hart's MEIP while `EV_ENABLE & EV_STATUS` isn't 0 (README's
  address map), and it is MEIP's one source: there is no PLIC. riscv-intc gives MEIP only as a
  per-CPU interrupt, which liteuart's `request_irq` can't take, so the driver once fell back to
  its poll timer. 0006 (`VUX9K_MEIP_INTC`, DT `vux9k,meip-intc` at the root, `interrupts-extended
  = <&cpu0_intc 11>`) chains MEIP off riscv-intc as one ordinary level interrupt, masked by
  clearing `mie.MEIE`; the UART's node names it (`interrupt-parent`, `interrupts = <0>`), and
  liteuart, unchanged, enables RX in EV_ENABLE and TX while it has something to send. Its line
  in `/proc/interrupts` is `vux9k-meip 0 ... liteuart` (`test_linux.py`'s
  `test_uart_on_its_interrupt`, `linux_checks.interrupt_count`). The node also names
  `interrupt-parent`: `of_irq_init` orders the controllers by it, not by
  `interrupts-extended`. Zephyr's board has a node of the same compatible with two cells (a
  priority, zephyr.md), a binding of its own: the two device trees are separate. A MEIP
  with no handler mapped masks `mie.MEIE` and warns, rather than coming back at once.
  - **The poll it replaced ran every 20 ms, not every jiffy**: `liteuart_timer` re-arms with
    `jiffies + uart_poll_timeout` (1) from its callback, when the timer wheel's clock has
    already passed the jiffy, and the wheel rounds a level-0 expiry up a jiffy so that no timer
    fires early (`calc_index`, kernel/time/timer.c): 2 jiffies at HZ 100. A linux-put's 16
    bytes every ~13.4 ms then filled the 32-byte FIFO in an ordinary window, and a poll 22 ms
    or more late dropped the end of the third chunk: 1-16 bytes of a block, the put's
    `Timeout at block N, byte 496-511` (the board: 2 of 10 puts, 3 of 20; the bytes liteuart
    read fell short by exactly those lost, so they never left the FIFO; 2026-11-21, a
    temporary statistics patch). With the poll re-armed a jiffy earlier the board passed 20 of
    20, but an idle shell was ~4 points busier (the emulator); with the interrupt it is ~4
    points less busy ("The timer tick").
- M-mode Linux still runs processes in U-mode: `mret` with MPP = U, system calls as ecalls
  from U (cause 8), and `user_mode()` reads MPP. That is why the CPU has U-mode.
- mcounteren is 0, so `cycle`/`time`/`instret` trap in U-mode. The DT leaves out `zicntr`, but
  the kernel assumes it for any DT `i` anyway: a program that reads them gets SIGILL.
- Misaligned accesses trap, as in the RTL, and the kernel emulates them
  (`RISCV_PROBE_UNALIGNED_ACCESS`). head.S writes the PMP CSRs behind a temporary trap vector
  that skips them.

## Kernel patches

The kernel is upstream's tarball plus this tree's patches, `linux_workspace/kernel/patches/*.patch`
(the first: `0001-spi-vux9k-sd.patch`, the SD card's SPI controller, below; `0006` the UART's
interrupt, above). Keep them few and
small, and prefer an upstream driver and binding where one fits (the UART is upstream's liteuart).
- `make linux` applies them in name order with `patch -p1` onto a fresh unpack, once, behind the
  stamp `vendor/linux-*/.vux9k-patched-<hash of the set>`. A tree that holds another set (a patch
  changed, was added or removed) is deleted and unpacked again first: patches are never applied
  over each other. So edit a patch, not the files in `vendor/linux-*`: an edit there is lost at
  the next unpack, and CI unpacks every run.
- **`build/linux/` is emptied whenever the tree is patched again** (its stamp
  `.vux9k-tree-<version>-.vux9k-patched-<hash>`, older than the tree's or missing). An unpacked
  tarball's sources keep their release mtimes, older than any object built since, and Kbuild
  rebuilds by mtime: a build directory reused across patch sets kept the first set's objects,
  among them a reference to a function only a dropped patch defined. The PIE link (the kernel is
  RELOCATABLE) makes such an undefined reference a PLT entry, and `relocate_kernel` applies
  `R_RISCV_RELATIVE` only, so the call jumped outside the kernel. CI builds fresh.
- Write a patch with `git diff --no-index` between a copy of the upstream files and the changed
  ones (`a/` and `b/` paths, `-p1`); `scripts/checkpatch.pl --no-tree` on it finds the kernel's
  style problems (its "Missing Signed-off-by" doesn't apply here).
- `patch` is a host tool buildroot already requires, so any machine that builds the userland has it.
- 0002 and 0004 both change `drivers/mmc/host/mmc_spi.c` (0002 the request size near the top,
  0004 the read path): 0004 is made against the file with 0002 applied.
- **0007 and 0008 are mm patches**, for the large contiguous blocks every exec needs ("An
  exec's block is a movable allocation", in "MicroPython" below): 0007 allocates a private
  mapping's copy (an exec's, a malloc's mmap) movable, 0008 drops the page cache and tries a
  mapping that failed once more (`vm.nommu_drop_cache`, default 1). Both change `mm/nommu.c`:
  0008 is made against the file with 0007 applied. What was tried and not taken:
  `movablecore=` (in the same place).

## Reproducible builds

The same commit builds the same `Image`, byte for byte, however often `make linux` runs and
whatever was built before (2026-11-22), with the same `build/buildroot` (its toolchain's
version is in the banner: below). Before, each build differed, and a memory test that failed on
one build passed on the next build of that commit:
- Kbuild's banner (`uname -v`) held a count of the links in `build/linux/` (`#12`, `#13`, ...),
  the builder's user@host (in CI's container, its random name) and the time of the link. The
  banner is in `.data`: one more digit moved what follows it, and with it every pc-relative
  (`auipc`) reference from `.text`. The Makefile now sets `KBUILD_BUILD_VERSION=1`,
  `KBUILD_BUILD_USER`/`HOST=vux9k` and `KBUILD_BUILD_TIMESTAMP` to the commit's time
  (`git log -1 --format=%ct`, as `SOURCE_DATE_EPOCH`).
- The initramfs' cpio held each file's mtime and inode number. buildroot's `BR2_REPRODUCIBLE`
  (the defconfig) touches every target file to `SOURCE_DATE_EPOCH` (the same commit time,
  exported by `linux-rootfs`) and writes the cpio with `--reproducible`.
- A FLAT program's header holds its build date (bFLT `build_date`), which elf2flt takes from
  `SOURCE_DATE_EPOCH` when it links the program. buildroot doesn't link every package again
  (its own busybox, and a program whose make sees nothing new), so a program kept the date of
  whichever earlier build linked it: the same commit and epoch gave another `init`, `vuxctl`,
  busybox or bbedit after other builds (one Image in the date sweep below, 2026-11-22). And CI
  caches `build/buildroot`. `board/post-build.sh` sets every FLAT file's `build_date`, in the
  initramfs and in `images/sd/`, to the build's `SOURCE_DATE_EPOCH`.
- The card's busyboxes (package `vux9k-bbtools`) showed in their banner the time kconfig last
  wrote each one's configuration, the `SOURCE_DATE_EPOCH` of the build where its fragment
  last changed. They are built with `KCONFIG_NOTIMESTAMP=1`, as buildroot builds its own
  busybox under `BR2_REPRODUCIBLE` (`BusyBox v1.38.0 ()`).
- What still follows the commit, as it should: `/etc/os-release`'s version (`git describe
  --dirty`) and the banner's date. The toolchain's own version in the banner (`Buildroot <git
  describe>`) is the commit `build/buildroot` was first built at (CI caches it).
- `make linux` still links the kernel every time (the userland's `-rebuild` writes the cpio
  again, newer than vmlinux), to the same bytes.

A memory test that fails at a commit is therefore that commit's layout, and fails again on
every build of it: a green rerun is no longer evidence. Compare two builds with `sha256sum` of
`Image` and `rootfs.cpio`; if they differ, `cmp -l` and System.map find where.

The emulator is deterministic too: the same Image gives the same cycle counts, memory table and
outcome on every run (the measurement table of two whole runs of `test_linux.py` the same, and
of six runs with `PYTHONHASHSEED` 0 to 4). But one layout says little about the margin: the
tests near the memory's edge (a pipe's blocks, the reclaim; "Memory budget") pass or fail on
how a build's timing falls, and any change to the initramfs or the kernel (a commit's
`git describe` in `/etc/os-release` among them) moves it. **`make linux-sweep`**
(`scripts/linux_sweep.py`) builds the commit `SWEEP_COUNT` times (8) with
`LINUX_SOURCE_DATE_EPOCH` = its time + k, which changes the banner's date and every file's
mtime and no code, runs the tests on each (`SWEEP_K`: pytest's `-k`, e.g. `stage2`) and lists
the failures per build and per test (`build/linux-sweep/summary.json`); then it builds the
commit's own Image again. On 2026-11-22, 2 of 8 such builds failed a test at
`[stage2]`: a pipe's exec that found no block of order 5, and the reclaim test's premise
(since fixed). A build that fails, fails on each of its runs.

## The SD card

- The SoC's SD port (`0x4000_2000`: data, CS, busy, divider; README's address map) is driven by
  `spi-vux9k-sd` (`CONFIG_SPI_VUX9K_SD`, the patch above, DT `vux9k,sd-spi` with
  `clock-frequency`), polled: no interrupt, every register write waits for busy to clear (the
  port ignores writes while busy, CS and divider ones too). The card on it is upstream's
  `mmc_spi` (`mmc-spi-slot`), with its data CRC on (`mmc_core.use_spi_crc`'s default).
- With no card-detect line, mmc_spi polls the card every second (CMD13, `MMC_CAP_NEEDS_POLL`).
- Both card models (sim/integration/sdcard_protocol.py and the emulator's sdcard.rs) answer
  what mmc_spi sends: CMD59, CMD9/CMD10, CMD13, ACMD51/ACMD13, CMD18 + CMD12, CMD25 with
  tokens FC/FD, real CRC16s. Their CSD leaves out the switch (CMD6) and erase classes, so Linux
  sends neither; it prints "card lacks mandatory switch function, performance might suffer".
- **CS goes high after every block mmc_spi reads**: the block's SPI message has no
  `cs_change` on its last transfer, so the SPI core deselects the card, and selects it again
  for the next block of the same CMD18 (mmc_spi's header says "many cards seem OK with
  chipselect flapping"). A card that ends a CMD18 at CS high gets one block per request: the
  models did at first, and mmc_blk retried every request a block at a time, with a CMD13
  each, so a 256 KB `dd` didn't finish in minutes. The transcript `multi_block_read` reads as
  mmc_spi does.
- **mmc's queue is small** (patches/0002-mmc-small-queue.patch): `MMC_QUEUE_DEPTH` 4 instead
  of 64, and mmc_spi's requests at most 16 blocks instead of 128. The queue allocates every
  request with its scatterlist when the card is found, unmovable slab spread over the RAM:
  with upstream's values Slab was 920 kB after the boot and the largest free block fell to
  order 6-7, so busybox's exec (order 7) failed.
- **mmc_spi looks for a block's data token 16 bytes per SPI message**
  (patches/0004-mmc-spi-token-search.patch; upstream reads one byte per message). A real card
  sends FF for a while before the token (N(AC)), and here a message costs as much as tens of
  bytes. The bytes read after the token go to the start of the block's buffer (or of its
  CRC), and the data message reads only the rest. A read never goes past the block's CRC: the
  chunk is cut to the block's length + 3. So a short block (CSD 16, SCR 8 bytes) ends where it
  did, and the next block of a CMD18 and CMD12 see the same bytes as before. 16 because the
  search's cost is per message, and 16 still fits the CSD's and CID's block; mmc_spi's
  scratch buffer would allow up to 29. Upstream's handling of the leading 00 (N(CX)), the
  timeout, a bit-shifted token and the error tokens is unchanged.
- **The emulator's card answers a read at once** unless it is told to wait:
  `sdcard::Faults::read_waits` (Python `sd_insert(read_waits=[...])`) sends that many more FF
  before each data block's token or error token, one entry per block in turn (the registers'
  blocks too). It exists in the Rust card only, like `fail_after`; the default (none) keeps
  `sim/sd_transcripts/` as they are. `test_linux.py`'s `test_card_with_read_waits` boots with
  waits that put the token before, on and after the end of mmc_spi's 16-byte reads. It checks
  an exec from the card, a write, and a dd of random sectors through Linux to the sectors after
  them, byte for byte. On that card (the emulator, 2026-11-15), with patch 0004 and without it:
  the 256 KB `dd` 15.1 s and 34.8 s, bbawk's first exec (`awk`) 5.2 s and 12.0 s, a write's
  `sync` 2.8 s and 6.6 s, the boot to the prompt 12.7 s and 15.3 s.
- **Reading the card from Linux is ~500 cycles a byte** (~36 KB/s at 18 MHz, the emulator,
  2026-11; the second stage reads at ~100): a profile of a `dd` from the card put ~27% in the
  driver's byte loop (48 cycles a byte are the wire at 3 MHz), ~16% in the SPI core (mmc_spi
  sent several one-byte messages per block, e.g. its token search, before patch 0004), ~6% in
  the CRC16 and ~32% in the timer tick and the scheduler, which take ~22% of the CPU (~18% since patch 0006: "The timer tick") even when
  it is idle (one HZ 100 tick is ~40k cycles here; "The timer tick"). The block device's readahead (128 KB) also reads past what a
  short sequential read asks for: a 256 KB `dd` read 496 KB.
- **vfat reads no directory ahead** (patches/0005-fat-no-dir-readahead.patch): upstream's
  `fat_dir_readahead` (fs/fat/dir.c) read a directory's whole cluster when its first sector was
  read, one buffer head, so one single-block request (CMD17), a sector. An SD card is formatted
  with 32 KB clusters (the board's 128 GB card: 64 sectors), so each directory a path went
  through cost 64 requests of ~14 ms each on the board (~11 ms of it the CPU: the polled
  driver), even when the entry was in its first sector: the boot's lookups (the clock's file,
  the home) made 456 CMD17s, ~10 s, and an `ls` of a directory after a drop of the caches took
  6 s (2026-11-21, the board's card with its clock file and home, b42e459's kernel with a
  timing patch in mmc_spi and init's step times added; the card's own wait was ~2.5 ms of each
  request). Without it a lookup reads the sectors it scans: 17 CMD17s at the boot, `[LINUX]`
  to the prompt 28.6 s -> 14.4 s (b42e459's plain kernel: 28.1 s), that `ls` 1.6-2.1 s; `dd`
  and fatcheck, which read the block device, are unchanged. A readahead in a plug (one CMD18
  per 16 blocks) was tried too: it still reads the whole cluster (init from the mount to the
  shell 5.2 s, against 1.1 s without readahead and 10.7 s with upstream's: the emulator on such
  a card). The tests' cards have one-sector clusters, where the readahead never ran (`sec_per_clus == 1`), which is why the emulator didn't show it;
  `test_linux.py`'s `test_card_of_32_kb_clusters` boots a card of 32 KB clusters and wants
  fewer CMD17s than a cluster has sectors (10 on the emulator). The memory table ("Memory
  budget") is unchanged: the Image 3,562,700 B (the kernel's padding took the smaller code),
  MemFree after the boot 3,104 kB on both boot paths, `6:2 7:2 8:1` (2026-11-21, the emulator).
- **What the block layer costs in RAM** (2026-11, the emulator; SLUB_TINY has no slabinfo, so
  the slab pages were counted per cache by reading `mem_map` and `slab_caches` from the
  emulator's PSRAM with `Soc.xmem_word`): kernel code 1,770K → 2,191K, Slab 368 →
  792 kB. The largest part of the slab was iomap's two ioend biosets (`BLOCK` selects
  `FS_IOMAP`), 32 `biovec-max` entries each reserved at boot, ~256 kB that vfat never uses:
  patches/0003-iomap-small-ioend-pools.patch makes them 2. The printk buffer went from 64 KB
  (264 KB with its metadata) to 16 KB (`LOG_BUF_SHIFT=14`).
- Small allocations made after the boot (an inode, a page of a FAT) land in the middle of
  free space and split the largest blocks: with ~2.4 MB free, a single page in a 512 kB block
  is enough to make busybox's exec fail. Keep the free total high, not only the largest block.
- The card is found after the driver probes, in the background (mmc's rescan work), so it can
  appear after init has started: whatever uses it at boot waits for `/dev/mmcblk0p1`.
- **Init mounts it on `/mnt/sd`** ("Init": it waits up to 5 s for `/dev/mmcblk0p1`, then mounts
  it vfat, the files the login user's, and prints `init: /dev/mmcblk0p1 mounted on /mnt/sd`, or
  `init: no card`; "Users and root").
- **A card that was not cleanly unmounted is checked before that mount** (init.c's
  `check_card`). vfat sets FAT32's dirty bit (the boot sector's byte 0x41, bit 0) when it
  mounts the card and clears it at the umount, but only where its mount found it clear: a card
  cut off once (a power cut, a bitstream load while Linux had it mounted) stays dirty until
  something clears it. Init reads the partition's boot sector after its wait (one sector: a
  clean card's boot prints nothing more); with the bit set (and a FAT32 BPB) it says `init:
  card not cleanly unmounted, checking`, mounts the card read-only, copies the card's
  `VUX9K/LINUX/BIN/fatcheck` to `/run/fatcheck` (0700), unmounts the card, runs the copy on the
  whole card (`/dev/mmcblk0`: it reads the MBR) with the console as its output, removes it and
  says `init: card check: clean`, `repaired`, `problems, run fsck.fat on a PC` or `failed`
  (by its exit status), then mounts the card read-write as always. The card is not mounted
  while fatcheck writes the device, so no mount caches what it changes: the last close of a
  block device drops its page cache (`blkdev_flush_mapping`), the partition's when the
  read-only mount ends, the whole card's when fatcheck exits. A card without fatcheck (an
  older card tree): `init: fatcheck not on the card (VUX9K/LINUX/BIN/fatcheck)`, then the
  mount. The check runs before init blocks any signal; fatcheck starts with SIGINT and SIGHUP
  ignored (init's, kept by execve), so a ^C can't cut a repair short. A reboot, halt or
  poweroff signal to init during the check is only noted (`on_stop`): init, pid 1 and waiting
  for fatcheck, acts on it after the check, the mount and the shell's start, so a long check
  can't be cut short that way either. Should the umount after the copy fail (`init: card check
  skipped, /mnt/sd not unmounted`; nothing holds the card then, so it isn't expected), the card
  stays mounted read-only, the read-write mount fails on it (`init: /dev/mmcblk0p1 not
  mounted: ...`), and the boot goes on with the card read-only, unchecked and without the home;
  the next clean reboot unmounts it, and the boot after that checks it. The lines are
  `linux_checks.CARD_CHECK*` (`test_linux_checks.py` holds them to init.c and fatcheck's exit
  statuses); `test_linux.py`'s `test_card_check_of_a_dirty_bit` (only the bit set: clean, the
  bit cleared), `test_card_check_after_a_cut` (the image of a running SoC's card taken at the
  first write command of a `dd; sync`: clean or repaired, whichever that image is, printed),
  `test_card_check_of_lost_clusters` (a chain of the volume's last clusters in every FAT copy
  that no entry reaches: repaired, the entries free, fsck.fat clean after an umount) and
  `test_card_check_of_a_cross_link`
  (problems, the boot goes on, the card read-write, the bit still set after an umount, for the
  next boot to check again); `hw_linux.py`'s cut step on the board (a bitstream load with the
  card mounted; `[TIME] card check ...` is the check's time) and on the emulator (the mounted
  card's boot sector, its bit set, written back after an umount).
- **fatcheck** (`linux_workspace/userland/fatcheck/`, package `vux9k-fatcheck`, on the card
  only) is `fw_common::fat::check` (firmware.md, "Firmware rules (the stages, `fw_common`,
  `fw_drivers`)", `fat-check`) with sysmon's Rust-and-C shape ("LEDs and the system monitor"):
  `fatcheck [-n] DEVICE`, first the FAT's size (`fatcheck: reading N KB of FAT`, every copy's:
  its reads are most of the check's time, so a long check shows it is reading;
  `linux_checks.FATCHECK_READING`), one line per finding (`fatcheck: ...`, the first
  `check::MAX_LINES`, then how many more), the outcome last (`fatcheck: clean, free clusters F
  of C[, dirty bit cleared]`, `repaired, lost clusters freed: N, ...`, `problems: N found, not
  repaired`, `error: ...`), exit 0 clean, 1 repaired, 2 problems, 3 error (a usage too). Its
  repairs are the check's: lost clusters freed, FSInfo's free count, the dirty bit cleared,
  and only when lost clusters are all it found; anything else (a cross-link, a chain shorter
  or longer than its file, a loop) is left for fsck.fat on a PC, and the bit stays set. It
  reads the FAT in 8 KB `pread`s (`read_sectors` overridden: a system call per sector was the
  default) through the whole card's page cache, which is clean and reclaimable; its cluster
  bitmap (64 KB: 524,288 clusters, a 16 GB card with 32 KB clusters, in one window; a larger
  card takes a walk of the tree per window) and its chunk are static, so its exec's block
  holds them: order 5 with them (the package checks it with bbtools' `flthdr.sh`), from a boot
  that has hardly started. The writes are flushed (`fsync`) before its outcome's line. **A
  dirty boot's check takes as long as reading the FAT**: every copy whole (FATSz32 x NumFATs x
  512 B; at the ~36 KB/s of Linux's reads of the card above, though fatcheck's 4 KB a copy may be
  faster), then a walk of the directories per window of 524,288 clusters. The board's card has
  ~2.5 MB a copy, ~5 MB in all: ~2-3 min; a full-size FAT32 of a 128 GB card with 32 KB
  clusters has ~16 MB a copy, ~32 MB in all: ~15 min at that rate (a card formatted with a
  smaller partition or larger clusters checks faster). Its time on the board's card is
  `hw_linux.py`'s `[TIME]` line (`CHECK_TIMEOUT`, 900 s, sized for that card). `root
  fatcheck -n /dev/mmcblk0` checks the mounted card after a `sync` without writing
  (`test_fatcheck_on_the_mounted_card`). Without `-n` it opens the device `O_RDWR | O_EXCL`,
  which a block device refuses with EBUSY while it or a partition of it is mounted: on a
  mounted card it says `fatcheck: error: DEVICE is in use (mounted?), not checked`
  (`linux_checks.FATCHECK_BUSY`) and exits 3, writing nothing (the same test); init runs it
  on the unmounted card. `-n` opens it read-only, not exclusively.
- **Writes**: busybox has `sync` and `dd`. The stages read what vfat writes (long names
  beside the 8.3 ones, lowercase flags, deleted entries, fragmented files), but only a
  clean card: a file whose chain doesn't match its size (a write cut off) is a `BadChain` to
  `fw_common::fat`, which refuses it where fsck would mend it. Sync before power goes, and
  umount where possible; `test_linux.py`'s `test_card_after_linux` writes, umounts, runs
  `fsck.fat -n` on the card and boots the first and second stage from it.

## Init

The initramfs' `/init` is this tree's own program (`linux_workspace/userland/init/`, package
`vux9k-init`), not busybox init: on noMMU every process holds a whole copy of its executable
(FLAT, above), so busybox init kept ~370 KB of busybox in RAM for good, one of the two
order-7 blocks a boot left busy, and with the SD card's kernel that was the margin busybox's
exec needed. Init does without exec what the inittab and buildroot's `/init` script did:
- devtmpfs on `/dev` (the kernel mounts it only for a root that is not an initramfs; buildroot
  installs its `/init` script only where there is none), the console on fds 0-2, proc, sysfs
  (the LED class; nothing mounted it once busybox init and its inittab were gone);
- the SD card on `/mnt/sd` ("The SD card"), its files the login user's (`uid=1000,gid=1000,
  fmask=0022,dmask=0022`), long names as UTF-8 (`utf8`, which needs no NLS table: vfat's own
  conversion; `iocharset=utf8` is the one its documentation advises against; `shortname=mixed`
  and `errors=remount-ro` are vfat's defaults), the clock set from the card ("Time"), and the
  user's home on it, created when missing ("Users and root");
  before that, a card that was not cleanly unmounted checked by the card's fatcheck ("The SD
  card"; ~1.2 KB of init's code and strings, a host compile's estimate);
- what the login user needs of root's files: the console's tty, the LEDs, `/proc/pagetypeinfo`
  ("Users and root");
- the login shell `-/bin/sh` (it reads `/etc/profile`) in its own session with the console as
  controlling tty, as the login user `dev` (every id, no supplementary groups) in its home on
  the card (in `/` without the card), started again when it exits, after a second if it lived
  less (a failing exec would loop); every orphan reaped;
- SIGTERM, SIGUSR1 and SIGUSR2 (what `reboot`, `halt` and `poweroff` send to process 1: vuxctl's
  names, as busybox's applets did when it isn't busybox init; "Users and root"): every process sent SIGTERM, then SIGKILL, and their ends waited for
  (2 s at most) before init writes again: the login shell, a session leader with the console as
  its controlling tty, hangs the tty up as it ends, which flushes what the tty holds (the
  emulator lost init's `syncing, unmounting` line so); then sync, umount the card, `tcdrain` on
  the console (liteuart sends what the tty holds on its TX interrupt, a FIFO at a time, which
  the soft reset would cut short), `reboot(2)`. The kernel restarts through
  upstream's `syscon-reboot` (`POWER_RESET_SYSCON`; the device tree's `syscon@40003008` over the
  GPIO block's `0x8`/`0xC`, its `reboot` node writing `0xA55A` to `0xC`): the soft reset, which
  starts the first stage in RV32 (`0x8` is never written), and it boots the card's second stage
  (`test_reboot` in `sim/emu/test_linux.py`, `hw_linux.py`'s last step). The soft reset keeps the
  caches, the PSRAM, the CLINT and the SD port's divider: the first stage sets what it uses
  (firmware.md, "Firmware rules (the stages, `fw_common`, `fw_drivers`)"). `halt` and `poweroff`
  end in upstream's `default_power_off` (the hart in a `wfi` loop): nothing on the board cuts
  its power, and Button S1 starts the boot again.
- the system monitor `/usr/sbin/sysmon` ("LEDs and the system monitor") beside the shell, as
  root (its reclaim writes `drop_caches`), in its own session, stdin `/dev/null`, its output on the console: when it dies (a signal other
  than SIGTERM/SIGINT, or a status other than 0: `init: /usr/sbin/sysmon killed by signal 11`)
  init starts it again 5 s later (`alarm`), twice as late after each end within a minute of
  its start (an exec that fails, up to 320 s); when it was stopped (`kill <pid>`, it ends with
  status 0: `init: /usr/sbin/sysmon stopped`) init leaves it so. init keeps the signals it
  waits for blocked but in `sigsuspend`: a signal between its check of their flags and its
  sleep would otherwise wait for the next child's end (an idle shell: never).
No inittab any more (`board/post-build.sh` removes it): a process that should run beside the
shell (a daemon) is started, and restarted, by init; what it does stays out of process 1.

## Time

The SoC has no real-time clock, so Linux's clock starts at 1970 at every boot. The card keeps
the time instead (`linux_workspace/userland/common/vuxclock.h`, shared by init and vuxctl,
whose packages put that directory on the include path): `VUX9K/LINUX/CLOCK`, one line `EPOCH
OFFSET MTIME [NAME]` (seconds since 1970 UTC, the time zone's offset east of UTC in minutes, the
CLINT's mtime at EPOCH, the zone's name; `linux_checks.CLOCK_FILE`).
- **settime** (vuxctl's name, `/usr/bin/settime`): `settime EPOCH [OFFSET [NAME]]` sets the
  clock and writes the file (`fsync`), and says `settime: time zone offset N minutes from the
  next boot` when the offset or the name is new (`linux_checks.SETTIME_OFFSET_NOTE`). Without
  the card it only sets the clock. NAME is 3 to 6 ASCII letters (`ZONE_NAME_MIN`/`MAX`, the
  name POSIX's TZ takes unquoted, up to uClibc's `TZNAME_MAX`: a longer one makes uClibc take
  the whole TZ as UTC; `vux_tool.LINUX_ZONE_NAME` is the same). `vux_tool.py linux-time` types
  it at the shell's prompt with the host's clock, offset and abbreviation (`host_zone_name`:
  `tm_zone`, none when settime wouldn't take it, Windows' long names, tzdata's `+03`; with
  `--offset` only a `--zone` given) (`vux_tool.linux_time`: Ctrl+U and an empty line first, and nothing more typed unless a
  prompt answers, `LINUX_PROMPT`: in vi's insert mode those two bytes are a new line; the line in 8-byte chunks, each after the echo of the ones
  before: `linux_send_line`, which `hw_linux.send_line` is).
- **A write goes over the file in place**, always `CLOCK_LEN` bytes (the line padded with
  spaces) and synced: after the first, no cluster changes and the size stays, so a cut leaves
  the old sector or the new one. Not a new file renamed over it: vfat's rename writes the old
  entry's slot and removes the new one's in two writes, and a cut between them leaves two files
  on one cluster, which fatcheck reports and can't repair. A file that can't be read anyway (`init:
  clock not set, ... unreadable: run settime`) stays so until settime writes it: init's save
  writes only over a readable one.
- **riscv32 has only the 64-bit time system calls** (no `settimeofday`; uClibc's `time_t` is 32
  bits here): vuxclock.h calls `clock_settime64`/`clock_gettime64` itself.
- **init** sets the clock from the file after the card's mount (`restore_clock`): EPOCH, plus
  the seconds mtime counted since MTIME when mtime is at or past it (only a soft reset came
  between: `reboot` keeps the CLINT counting through the stages and `linux`'s load; `init: clock
  from the card, +N`, `linux_checks.CLOCK_ADDED`), to the tick (init's save back-dates MTIME to the start of EPOCH's second,
  so reboots don't lose a fraction each), else EPOCH alone (a power cut or a bitstream
  load restarted mtime: `init: clock from the card, as last saved`, `CLOCK_AS_SAVED`; a cut
  before the save loses the time since the last one). mtime is read at its physical address,
  `0x2000_BFF8` (the CPU has no PMP: U-mode reaches the CLINT; a copy of `fw_common::map`'s, in
  sync-points.md's CLINT row), its rate from the device tree's `timebase-frequency` in sysfs.
  With a non-zero offset init unmounts the card and mounts it again with `time_offset=OFFSET`
  (a remount doesn't change it: `fat_reconfigure` handles only read-only; should that mount
  and the plain one both fail, init goes on as without the card: no home). **init holds the
  partition open across the two**: the umount is otherwise the partition's last close, which
  drops its page cache (`blkdev_flush_mapping` in `block/bdev.c`), and the directory and FAT
  sectors read so far came from the card again: +7 s from `[LINUX]` to the prompt on the board
  (36.9 s against 29.9 s with offset 0, 2026-11-20). The login
  shell gets `TZ=NAME-H[:MM]` (POSIX names the offset west), NAME the file's or, without one,
  the offset's as tzdata names a zone without an abbreviation (`<+0530>-5:30`; uClibc's tzset
  takes the quoted form) or `UTC` for 0. **The board has no tzdata**: TZ's POSIX string is
  the whole zone, and date's `%Z` is its name. It once was `UTC-9` for JST, local time
  right but shown as `UTC` (2026-11-21). A fixed offset: no daylight-saving rules, linux-time
  again after the host's switch. A card without the file (no
  settime yet) keeps 1970 and the plain mount. At a reboot, halt or poweroff init writes the
  file again, after the processes are gone and before the umount (`save_clock`), only where
  it exists. Nothing writes it periodically: a power cut loses the time since the last save
  (each write is a card write, and a window for a cut).
- `date` is bbsort's (the card; ~20 KB of strftime, mktime and the TZ rules took bbfiles past
  order 5): no applet that reads the clock is in the initramfs' busybox.
  `test_linux.py`'s `test_clock` boots a card without the file, runs linux-time (a host clock
  in emulated time, JST), reboots (the clock + N, `TZ`, `%Z`, `time_offset`, a file's FAT time
  in local time), runs linux-time with an offset and no name, and boots the card on a new SoC
  (as last saved, the zone named `+0530`); `hw_linux.py` runs linux-time after
  the boot and reads the clock again after its reboot (`[CLOCK]` lines; on the emulator's CLI
  only printed, its time isn't the host's).

## vuxlink

A file between Linux and the host over the console the shell is on, on demand: the host types
the command at the prompt, as rz is used (`linux_workspace/userland/vuxlink/`, package
`vux9k-vuxlink`, on the card's `VUX9K/LINUX/BIN/`). `vux_tool.py linux-put LOCAL [REMOTE]` types
`vuxlink recv REMOTE` and sends the file with transfer v2 (`fw_common::upload::upload_v2`, as the
second stage's `put`); `linux-get REMOTE [LOCAL]` types `vuxlink send REMOTE`, whose way back is
`fw_common::download` (feature `link`, which neither stage builds; firmware.md, "Firmware rules
(the stages, `fw_common`, `fw_drivers`)"). The monitor runs them, and `linux-time`, from its
prefix key: Ctrl+] then `p`, `g` or `t` (`q` quits, Ctrl+] twice sends one to the board;
`vux_tool.MonitorKeys`).
- **`list DIR` and `sum PATH` are for `vux_tool.py linux-put-tree SRC DEST`** (a host
  directory into Linux's filesystem, the files whose size and CRC-32 already match skipped):
  one listing of DEST's tree, then the CRC of a file the sizes don't tell apart. They leave the
  console as it is (no raw mode: plain lines, CR LF on the wire) and write every line, `[ERR]`
  too, to stdout, in order. `list` walks DIR depth first, a directory's line before its
  contents, in the order getdents64 gives them (not sorted): `[D] RELPATH`, `[F] SIZE RELPATH`
  (RELPATH below DIR, `/` between names; symlinks and devices left out), then `[OK] N` (N the
  lines before it). `sum` writes `[SUM] CRC SIZE` (binascii.crc32's, 8 upper-case hex digits,
  from fw_common's table: feature `crc-table`). A DIR or PATH that is missing is `[NONE]`,
  exit 0; one that is not a directory (list) or not a file (sum), a path past main.c's 256-byte
  buffer, a walk below 16 open directories (`MAX_DEPTH`, main.c's `DIR_DEPTH`), a name with a
  line break or a failed system call is `[ERR] PATH: WHY`, exit 1, after the lines written
  before it. main.c reads the directories with getdents64 into one 1 KB buffer (uClibc's
  opendir mallocs): a directory that reads again after a deeper one had the buffer seeks back
  to its last entry's `d_off`, as seekdir does.
- **The console is raw while recv and send run** (main.c's `cfmakeraw`: no echo, no line editing, no
  signals from keys, LF out as it is), and the shell's again when it ends; every wait has
  transfer v2's 5 s (`BYTE_TIMEOUT_MS`), so a host that goes away leaves the shell after that.
  Ctrl+C can't stop it: keys are bytes of the transfer then.
- **The way in is paced**: liteuart takes the 32-byte RX FIFO on its interrupt ("Things that
  are not obvious"), and `linux_put` sends each block's bytes `LINUX_PUT_CHUNK` (16) at a time,
  `LINUX_PUT_GAP_MS` (12) apart, ~1.3 KB/s: a chunk is half the FIFO, so an interrupt held off
  past the next chunk still loses nothing ("Text tools and vi" has the monitor's paste, paced at
  20 ms). Transfer v2 has one CRC at the end and no retry: a byte the FIFO drops fails the whole
  file after the device's 5 s wait (`Timeout at block N, byte M`, M bytes of the block
  received). On liteuart's poll timer, which ran every 20 ms, that was 2 to 3 puts of 20 on the
  board (2026-11-21); on its interrupt none of 20, and the emulator's FIFO was never full when
  a poll or an interrupt came (`test_uart_on_its_interrupt` puts at 16 bytes every 6 ms, which
  the poll could not keep up with). The way back got faster too: liteuart sends on its TX
  interrupt, not 32 bytes a poll, and a 4 KB linux-get took 1.7 s on the board instead of
  3.8 s (`hw_linux.py`, 2026-11-21). The Image and MicroPython stay the second stage's `put`
  (~9 KB/s).
- **The way back has a CRC per block and asks again**: the console is also the kernel's, and a
  kernel line (sysmon's `drop_caches` printk) can land inside what vuxlink writes. Each block
  is one `write` (`OUT_BYTES`, `vuxlink::Console`), `[BLK:i]`, its bytes and their CRC-32; the
  host answers `A` or, for a block that came broken, waits for the console to go quiet
  (`LINUX_GET_QUIET_S`, at most `LINUX_GET_ANSWER_S`, within vuxlink's 5 s) and answers `R`, at
  most `RETRIES` (8) times. A block's bytes can hold any text, `[ERR] ` too: the host takes
  vuxlink's `[ERR]` line only once vuxlink has ended (the shell's prompt after it), and gives up
  on a block only after a quiet console with its header or a block's worth of bytes come (a
  card read after sysmon dropped the page cache can be slow). The host's line reader
  for both ways takes kernel lines out of the protocol's lines (`vux_tool._KERNEL_LINE_BYTES`).
- **A received file replaces the old one by removal and rename**, not by a rename over it
  (vfat's rename over an existing file is two writes, and a cut between them leaves both names
  on one chain of clusters, "Time"): `PATH.part` written and synced, `PATH` removed,
  `PATH.part` renamed, `sync`. A cut leaves the old file, or the new one as `PATH.part` (as does
  a removal or rename that fails). A transfer that fails removes `PATH.part`; a `PATH` that is a
  directory is refused before the transfer; an existing `PATH.part` is written over. An empty file is the shell's (`true >PATH`):
  transfer v2 takes 1 byte or more.
- Tests: `fw_common`'s `tests/download.rs` (the device's bytes for the host's answers),
  `make test-vuxlink-host` (vuxlink's glue: the console's writes, both ways on fake files,
  list's and sum's lines on a fake tree),
  `sim/emu/test_linux_link.py` (vux_tool's side on a model of the shell and vuxlink, with
  kernel lines spliced into lines, headers and blocks), `test_linux.py`'s `test_vuxlink` (both
  ways with the card's vuxlink, the RX FIFO's dropped count unchanged), the board's
  `hw_linux.py` (`link`: a 4 KB round trip with `[TIME]` lines; not on the emulator's CLI,
  whose reader still hands what reached the socket before it read it, one read, to the UART
  back to back, as a whole stopped CLI does: "Typing at the shell").

## Users and root

The login shell runs as **`dev`** (uid and gid 1000, home `/mnt/sd/home/dev`), not root; root
is one small setuid program away. **`dev` is equivalent to root**: `root` asks for no password,
and `root CMD` keeps the caller's environment and PATH, which includes the card's
`VUX9K/LINUX/BIN`, writable by `dev` (a program `dev` puts there under a command's name runs as
root). The split guards against mistakes (a stray write to a block device, `/proc/sys` or the
initramfs), not against an attacker: don't describe it, or harden around it, as a security
boundary. The name, ids and home are in `init.c` (`USER_*`),
`board/users.txt` (buildroot's users table: `/etc/passwd`, `/etc/group`, the password locked)
and `linux_checks` (`USER`, `USER_ID`, `HOME`, the prompts): `test_linux_checks.py` holds them
together (sync-points.md).
- **vuxctl** (`linux_workspace/userland/vuxctl/`, package `vux9k-vuxctl`, in the initramfs,
  `/usr/sbin/vuxctl` mode **4750 root:dev**: only root and the group `dev` run it) does what
  the user may do as root, by the name it was run by: `reboot`, `halt`, `poweroff` (`/sbin/`)
  signal init; `root [COMMAND...]` (`/usr/bin/root`) runs a command as root by the PATH, or
  without one a login shell as root in `/root` (`HOME=/root`, prompt `root@vux9k:~# `; `exit`
  returns to dev's shell); `vuxctl drop N` writes `drop_caches` (MicroPython's launcher);
  `vuxctl sysmon [off | ARGS]` stops every sysmon, waits for its end, and starts one as root as
  init does (ledctl's modes, the tests). No password: busybox's `su`, `login` and `passwd` would
  bring `getpwnam` and `crypt` into busybox, whose exec must stay order 6 ("Memory budget").
  Its other names are **hard links**, not symbolic ones: in ramfs a symbolic link's target
  takes a page of its own (`page_symlink`), 4 KB of RAM for good per link (busybox's applet
  links each cost one); the cpio keeps hard links (rsync `-H`, newc) and the kernel's
  unpacking links them (`init/initramfs.c`, `maybe_link`). No stdio, no `opendir`/`readdir`
  (malloc), no `execvp`, no libc `setgroups` and no `strerror` (its ~3 KB of messages: a few
  common errors in its words, others by number). **uClibc's `setgroups` costs ~14 KB** on
  riscv32: without `setgroups32` its 32-bit path checks the size against
  `sysconf(_SC_NGROUPS_MAX)` and copies the list into a malloc'd array, and `sysconf`'s object
  counts processors with `opendir` and `config_read` (fopen, fgets: stdio and its 8 KB of
  buffers, `_fixed_buffers`), so all of that is linked. `setgroups(0, 0)` alone kept vuxctl at
  23.5 KB and grew init from ~13 KB to 27.7 KB; vuxctl and init call the system call
  (`syscall(SYS_setgroups, 0, 0)`), which takes an empty list as it is. Before using a libc
  function in them, check what its object pulls in (`nm` of the ELF, `.gdb`, for
  `_stdio_*`/`malloc`/`sysconf`): each KB of the initramfs costs ~0.16M cycles of the kernel's
  unpacking at every boot (the emulator).
- **buildroot installs busybox setuid root** (`busybox.mk`'s `BUSYBOX_PERMISSIONS`, 4755)
  while busybox's `FEATURE_SUID` is off, so every applet ran with the effective id root, dev's
  shell included: a user that is root in all but name. The tree's device table
  (`board/device_table.txt`, in `BR2_ROOTFS_DEVICE_TABLE` after buildroot's
  `system/device_table.txt`) sets `/bin/busybox` back to 755. That works by **order**:
  `fs/common.mk` writes every package's PERMISSIONS into the full table first and the device
  tables after them, and makedevs applies the table's lines in order, so the later line wins,
  whatever packages are enabled (the override once lived in `vux9k-vuxctl`'s PERMISSIONS: with
  that package disabled, busybox was setuid root again).
  `linux_checks.BASE_COMMANDS` checks it: `cat /proc/self/status` shows `Uid: 1000` in all four
  ids and no groups, `root cat /proc/self/status` 0.
- **What init gives the user** (`user_files`): `/dev/console` and `/dev/ttyLXU0` (chown, as
  login gives a user its terminal: the shell's descriptors are open already, a program that
  opens the tty again needs it), `/sys/class/leds/led0`-`led5`'s `brightness` and `trigger`
  (the device tree's LEDs only, each directory opened once and its files chowned through it
  with `fchownat`, no walks of LEDs that don't exist; ledctl, LED.PY, a user's sysmon's bar), `/proc/pagetypeinfo` 0444 (0400 from the kernel; procfs keeps
  a chmod, `proc_setattr`; the tests' builtin probe). The block devices stay root's (`root dd`).
  **`/proc/sys` can't be given**: `proc_sys_setattr` refuses chown and chmod, so
  `drop_caches` goes through `vuxctl drop`, and init's sysmon stays root (a user's sysmon says
  `sysmon: cannot write /proc/sys/vm/drop_caches` once and runs on without reclaiming:
  `test_linux.py`'s `test_user_sysmon_without_drop_caches`, after `test_page_cache_reclaim`,
  whose check that init's sysmon never says it covers the console up to its own end;
  `LED_COMMANDS` runs one with `-r 0`). dev can't signal init (`kill -0 1` is refused:
  `BASE_COMMANDS`), nor root's processes: tests that stop init's sysmon use `root kill` or `vuxctl sysmon`.
- **The home is on the card** (vfat keeps no owners: the mount's `uid`/`gid` make every file
  dev's, `fmask`/`dmask` 0022 keep them executable and writable by dev only). When the mounted
  card has no `home/dev`, init creates `/mnt/sd/home` and it, copies `/etc/skel`'s regular files
  into it (`post-build.sh`: a commented `.profile` and `hello.sh`, a page of RAM each: keep them
  few) and says `init: created /mnt/sd/home/dev` (`linux_checks.HOME_CREATED`), or, when
  `/etc/skel` couldn't be read or a copy failed, one line that says so without `created`
  (`init: /mnt/sd/home/dev made, ...`); an existing home is left alone. The shell
  starts in the home when that is on the card (another device than `/`'s), otherwise in `/`:
  buildroot's mkusers also makes an empty `/mnt/sd/home/dev` in the initramfs, under the mount
  point, which the card hides, and without the card that RAM directory is all there is (HOME
  still names it). `/etc/profile` sources a readable `$HOME/.profile` last. `/run` is 1777
  (the card's `pylib` writes `/run/pylib.ver` as dev). `test_linux.py`'s `test_home_creation`
  boots a card without the home, then the same card with a line added to `.profile`.
- **The prompt** is `dev@vux9k:~$ ` (`linux_checks.PROMPT`): `\w` shows the home as `~`. The
  shell's working directory on the card keeps `umount /mnt/sd` busy, so `CARD_CLEANUP` does `cd
  /` first, and the prompt is `dev@vux9k:/$ ` from there on (`PROMPT_AT_ROOT`, `cleanup_prompts`:
  hw_linux's cleanup and paste, `test_linux.py`'s `umount_card` and `test_paste`), then `root
  umount /mnt/sd`. A reboot starts in the home again.
- **What it costs at boot** (2026-11-18, the emulator, a second boot from `load_linux` with
  the home and PYLIB on the card, against the root shell before it): the prompt at 264.3M
  cycles instead of 251.0M (+0.74 s). +5.5M before `Run /init`: the initramfs is 22 KB larger
  (busybox's fancy prompt, init's and vuxctl's code, `/etc/skel`), and the kernel unpacks it at
  ~0.16M cycles a KB. +8M from the card's mount to hush's banner: init's `user_files` and the
  shell's start in its home, the home's `.profile`, the larger busybox. Measured on the way
  there, one thing removed at a time: libc's `setgroups` pulled `sysconf`, stdio and malloc into
  init and vuxctl (riscv32 has no `setgroups32`, so uClibc checks the list against
  `sysconf(_SC_NGROUPS_MAX)` and copies it; both now make the system call itself: vuxctl 23.5
  KB -> 8.3 KB, init 27.7 KB -> 16.7 KB), and a Memory line in the motd read from
  `/proc/meminfo` cost ~4.5M at every start of the shell (hush's `read` takes a byte per system
  call) and was dropped. The first boot creates the home: ~3.3M more.

## LEDs and the system monitor

- **The GPIO block is upstream's `gpio-mmio`** (`GPIO_GENERIC_PLATFORM`, compatible
  `wd,mbl-gpio`), twice, one 4-byte `dat` register each: the LEDs' at `0x4000_3000`
  (`ngpios = <6>`; with no direction register gpio-mmio makes every line an output, and reads
  the register back) and the button S2's at `0x4000_3004` (`ngpios = <1>`, `no-output`, label
  `button`). Never a `reg` over `0x8`/`0xC`: the soft reset's registers. The block ignores byte
  strobes, which gpio-mmio's 32-bit accesses of a 4-byte register never need.
- **The LEDs are `gpio-leds`**: `/sys/class/leds/led0`-`led5` (the DT's `label`), active high
  (the RTL inverts the pins). `led0` has the `heartbeat` trigger (faster under load), `led1`-`led4`
  none (sysmon's bar, `led1` its first), `led5` `mmc0` (the card's accesses; mmc's host
  registers that trigger itself once `LEDS_TRIGGERS` is set): the card's LED at the end of the
  row, apart from the bar, where its blinks show. `timer`, `default-on` and `panic` are built in too:
  `echo timer > /sys/class/leds/led0/trigger`. A trigger's LED changes behind `brightness`'s
  back: `brightness` reads the LED class's value, not the register; only the emulator
  (`soc.leds`) sees the register.
- **They cost ~1.7 s of the boot** (2026-11, the emulator, an A/B with and without the GPIO and
  LED options: the prompt at 12.0 s and 10.6 s): `initcall_debug` put 0.7 s into
  `gpio_mmio_driver_init` (two chips) and 1.0 s into `gpio_led_driver_init` (six LED class
  devices). Nothing waits there: every device the driver model registers costs ~0.1-0.3 s at
  18 MHz (sysfs, devtmpfs, the bus's matching; `liteuart_init` took 0.7 s,
  `param_sysfs_builtin_init` 1.3 s), and `fw_devlink=off` saved little. Count devices when
  adding any.
- **No interrupt, no input layer**: the button is a GPIO line read through the GPIO character
  device (`/dev/gpiochipN`, the chip labelled `button`, `GPIO_V2_GET_LINE_IOCTL` then
  `GPIO_V2_LINE_GET_VALUES_IOCTL`), polled. `gpio-keys` would need `INPUT` (left out for size)
  and, for edges, an interrupt the SoC doesn't route; GPIO sysfs is off (deprecated). One
  process at a time holds the line: a second sysmon says `sysmon: no button` and runs without.
- **sysmon** (`linux_workspace/userland/sysmon/`, package `vux9k-sysmon`, in the initramfs:
  init starts it at boot): every interval (`-i`, 1000 ms) one of `/proc/uptime` (the CPU's use
  since the last sample), `/proc/meminfo` (MemTotal - MemFree over MemTotal) or
  `/proc/loadavg` (1 minute) as a bar of 0-4 LEDs on led1-led4 (a percentage in quarters,
  any use lighting the first; a load at 0.25, 0.5, 1, 2); the button, read every `-b` (200 ms),
  steps cpu -> mem -> load; `-m` the first mode, `-n` a number of intervals, `-v` a line per
  interval (`sysmon: cpu 37% bar 2`) and one per drop of the page cache (`sysmon: dropped the
  page cache (no free block of order 6, Cached 1112 kB)`, the order it looked for), `-r KB` the
  Cached above its floor that drop needs (64; `-r 0` no reclaim at all: "Memory budget"), `-o
  ORDER` the free block it keeps (6, busybox's exec; 1 to 10); it looks every 3 intervals. Without `-v` a drop says nothing (init's sysmon has no
  `-v`: a line every few seconds would land in the shell's or vi's screen); a
  `/proc/sys/vm/drop_caches` it can't write it says once (`sysmon: cannot write
  /proc/sys/vm/drop_caches`) and reclaims no more. It writes an LED's `brightness` when it changes, and all
  four every 10 intervals (`REFRESH_INTERVALS`): another process (a second sysmon ending, the
  shell's `echo`) may have changed one.
  SIGTERM/SIGINT: its LEDs off, `sysmon: stopped`, status 0.
- **Rust in the FLAT userland.** uClibc has no Rust target, so sysmon is a `no_std` staticlib
  (`src/lib.rs`: the parsing, the bar, the loop behind a `Sys` trait) for the bare
  `riscv32im-unknown-none-elf` (CI's one Rust target; RV32IM code runs on RV32IMA, and the
  ilp32 soft-float ABI is the same) linked by buildroot's gcc with a C `main.c` (the system
  calls). It must be built as buildroot builds C for FLAT, **`-C relocation-model=pic -C
  code-model=medium`** (`.cargo/config.toml`): PC-relative code and pointers in data as
  `R_RISCV_32` relocations, which `elf2flt -r` turns into the file's relocations (`flthdr -p`:
  `Has-PIC-GOT`; the default code model's absolute `lui` addresses have no FLAT relocation). No
  `core::fmt` (numbers are written by hand: `Line`), no allocator, `panic = "abort"` with a
  handler that prints and `_exit`s. `make test-sysmon-host` (a dependency of
  `test-linux-emu`) runs its tests on the host with a fake `Sys`; `cargo test` there needs
  `--lib`, since the staticlib has no panic runtime on the host. fatcheck ("The SD card") is
  built the same way, with `fw_common` in it ("Userland packages"), and `make
  test-fatcheck-host` (also before `test-linux-emu`) runs its tests on fw_common's FAT
  fixtures with an image in memory as its `Disk`. Its C side keeps to `open`, `pread`,
  `pwrite`, `fsync` and `write` (no stdio, no malloc; check `nm` of `fatcheck.gdb` as for init,
  "Users and root"); the Rust side links `memcpy`, `memset`, `memcmp` and `strlen` from libc
  and nothing else (`nm` of its staticlib, ~14 KB of code and constants). vuxlink ("vuxlink")
  is built the same way, its tests `make test-vuxlink-host` (also before `test-linux-emu`).

## Memory budget

What the userland can run is bounded by the **largest free block** of contiguous pages, not by
MemFree: an exec copies the whole FLAT executable into one block (above). So every stage that
changes the kernel or the initramfs records this table, from `sim/integration/linux_checks.py`
(`memory`): the Image's, the initramfs' (`rootfs.cpio`), busybox's and the card's busyboxes'
sizes ("Text tools and vi"; make linux-dist's `MANIFEST.json`, `sizes`), MemTotal and MemFree, the largest free block with its order, and the
free blocks of order 6 and up (`/proc/buddyinfo`). `make test-linux-emu` prints it for both boot
paths (`test_linux.py`'s `test_record_measurements`), the board's `hw_linux.py` as `[MEM]` lines.
- It is read right after the boot with the shell's builtins only (`MEM_PROBES`: hush's `exec`,
  `read` and `echo` over `/proc/meminfo` and `/proc/buddyinfo`). `cat` would exec busybox and
  measure memory with a copy of it in RAM. busybox has no `free`.
- **This hush drops a loop's redirection after the first pass**: `while read l; do echo $l;
  done < FILE` prints the file's first line, then its `read` waits on the console (a regular
  file in the initramfs as much as `/proc`; the lines typed next come out twice, echoed and
  then by the loop). Open the file on a descriptor and redirect each `read` instead:
  `exec 3<FILE; while read l <&3; ...; done; exec 3<&-`.
- **Reading the card leaves the free memory in pieces.** noMMU has no compaction (it needs
  an MMU), so a high-order block that page cache or a small allocation lands in stays broken
  until every page in it is freed. A 256 KB `dd` from the card (with readahead ~500 KB of page
  cache) broke the one free order-8 block after the boot (`6:4 7:1 8:1` -> `6:5 7:2 8:0`,
  MemFree 3,372 -> 2,772 kB, 2026-11); a second one and a few commands later no order-7 block
  was left, and busybox's exec, then an order-7 block, failed. So **keep busybox's exec at
  order 6**: binfmt_flat allocates text + data + max(bss + stack, relocations) in one block
  of a power of two pages, and busybox's is ~232 KB of 256 KB (`flthdr -p`: Data End, BSS End
  and its stack, 16,000 B, fixed by busybox's Makefile); `test_linux.py`'s
  `test_exec_after_card_reads` reads 1.5 MB more from the card, an exec after each.
- **sysmon drops the page cache when no free block of order 6 is left** (`Reclaim` in its
  `src/lib.rs`; `-o`, `RECLAIM_ORDER`: busybox's exec, `BUSYBOX_ORDER`). An allocation above
  order 3 (`PAGE_ALLOC_COSTLY_ORDER`) tries reclaim once and
  then gives up without compaction (mm/page_alloc.c: `if (costly_order && (!can_compact ||
  ...)) goto nopage;`, and noMMU can't compact), so the card's page cache, clean and
  droppable, keeps the blocks it lies in split. In a spike (2026-11-15, the emulator), 2 MB
  read from the card left `5:3 6:0` (Cached 1,116 kB, MemFree 640 kB), and then busybox's
  exec failed; `echo 1 > /proc/sys/vm/drop_caches` (~20M cycles, ~1.1 s) brought back `6:2
  8:1` (Cached 520 kB, MemFree 3,352 kB). So every 3 intervals (`RECLAIM_EVERY`) sysmon reads
  `/proc/buddyinfo` and, with no block of order 6 or above, `/proc/meminfo`'s Cached; at `-r`
  kB (64) above the Cached its last drop left, or at any Cached before its first drop, it
  writes `1` to `/proc/sys/vm/drop_caches`. The file takes 1 to 4 only (`extra1`/`extra2`
  of its sysctl; a `5` is refused with EINVAL): at its start sysmon writes `4`, which drops
  nothing and leaves the kernel's `sysmon (N): drop_caches: 4` the only such line on the
  console (the later drops', the shell's writes' and MicroPython's launcher's too, say
  nothing).
  - **The threshold is above a floor**: Cached is not what a drop frees, since the initramfs
    is ramfs, whose ~520 kB of pages count in it and stay. An absolute threshold under that
    is always met; one above it would also need the droppable part to pass it. So the floor
    is the Cached sysmon reads right after a drop (what that drop could not free: the write
    returns once it has dropped), and a drop needs `-r` kB of cache above it. Not at the look
    after it: by then the exec that waited for the block the drop gave back has read its
    program into the cache (bbawk ~130 KB from the card, MPY ~460 KB with `-o 7`), and a floor
    with that in it would keep off the drop the next exec needs (the host tests'
    `the_floor_is_what_the_drop_left_not_what_was_read_since`, at order 6 and 7). Before any
    drop there is no floor, so the first drop needs no margin. The floor is set anew after
    each drop, not kept at the lowest Cached seen: files written to the initramfs (ramfs) since
    raise what can't be dropped, and a floor that only went down would then be passed all the
    time, with a drop that frees nothing every 33 s (each one costing the card's busybox its
    cache). 64 kB, not more: the spike's pieces came with 100 to 600 kB above the floor. A
    drop that brought back no block of order 6 (the pieces are someone else's) is followed by
    30 intervals (`RECLAIM_HOLDOFF`) without one.
  - **Not order 7, MPY's exec, by default** ("MicroPython"). It was for a while (`-o`, and the
    floor read right after the drop, came with it): what splits the last order-7 block is
    mostly not the page cache, but slab and kernel stacks in the pageblocks exec's blocks
    leave (before patches/0007: "MicroPython"), so drops for it cost the card's programs their cache at every look the floor let
    through, MPY's own ~460 KB among it, and brought none back. MicroPython's launcher `python`
    drops the caches itself, once, when its look finds no order-7 block. `-o 7` keeps order 7
    all the same: a drop that brings back order 6 but not order 7 (the pieces another process's: a
    running MPY holds one itself) is then bounded by the floor alone, not the holdoff, as the
    exec that waited for the order-7 block a drop brought back holds it by the next look; so
    with order 7 gone for good and Cached flat there is one drop, and with Cached growing one
    per `-r` kB of growth, at most one a look, and order 6 is kept as by default (the host
    tests in `src/tests.rs`).
  - **Every 3 intervals, the files kept open**: a read of `/proc/buddyinfo` every interval
    took sysmon's CPU over an idle shell from 3.5-3.7% to 5.0-5.1% (2026-11-15, the
    emulator: ~0.15% a read). It looks every 3 s instead, and main.c keeps each `/proc` file
    it reads open and reads it again from offset 0 (seq_file writes it anew), without the
    path walk of an open. A card read that breaks the blocks takes seconds; a person typing
    the next command leaves sysmon those 3 s (the tests wait for it: `wait_large`).
  - The kernel reclaims page cache too, but only to its watermarks: when the free pages fall
    below `low` (83 pages here; `min` 67, `high` 99, from `min_free_kbytes`), kswapd frees the
    LRU's clean pages back to `high`, and an allocation that finds none free first reclaims
    some itself (direct reclaim; an order above 3 tries once). That keeps ~400 kB free, not a
    block of order 6: which pages it frees, and so whether two of them make a larger block, is
    up to the LRU's order (2026-11-22: `pgsteal_kswapd` ~500 and `pgsteal_direct` ~100
    pages by `test_page_cache_reclaim`, and in one build in four a block of order 6 came back
    that way while a `sysmon -r 0` ran). sysmon's drop takes the whole clean cache; the price is
    that the next exec of a program on the card reads it from the card again. With sysmon
    stopped only the kernel's reclaim runs: `test_linux.py`'s `test_sysmon` starts one again from
    the shell at its end. `test_page_cache_reclaim` stops it, reads 2 MB from the card, has
    sleeping busyboxes take the free blocks of order 6 and up that are left (every dd or sleep
    is an exec of busybox, which needs such a block: reads alone can't leave none), wants no
    drop from a `sysmon -r 0`, takes what the kernel's reclaim gave back meanwhile with more
    sleepers, then wants one back with sysmon's `dropped the page cache` line. The sleepers'
    execs can also get nearly all of the reads' cache (2026-11-25, one build in 16 with
    patches/0007 and 0008: 7 sleepers, 40 kB of droppable cache left before sysmon's turn;
    the kernel's reclaim or 0008's drop, not told apart then). So a round that leaves less than
    `RECLAIM_DROPPABLE_MIN` kills its sleepers and reads again, at most `RECLAIM_ROUNDS` rounds,
    and says how many of the kernel's drops (`KERNEL_DROPPED`) it saw.
- **The card's busyboxes stay at order 5** (bbawk at 6; "Text tools and vi"), and their build
  stops above it: the processes of a pipe (`grep x F | sort | uniq -c`) each hold their block
  at once, and after the card's reads the free memory is in pieces, many of order 5 and below
  and one or none of order 6 (2 MB read in the spike: `5:3 6:0`), until sysmon's drop above
  (the spike's two pipes of `PIPE_COMMANDS` both failed then, with `Unable to allocate RAM`,
  and passed after the drop). A pipe whose processes are each order 5 fits where one more
  order-6 exec would not. Since patches/0008 the kernel drops the cache itself when an exec's
  block isn't there ("MicroPython": one pipe in 16 builds still failed before it, 2026-11-24).
- **What every program carries from libc** (each is linked statically and copied whole): the
  toolchain is uClibc built without a thread library (`BR2_PTHREADS_NONE`: with linuxthreads
  its start-up pulled `__pthread_handles`, 16 KB of data, `pthread_keys`, 8 KB, and through
  `sysconf`'s `fopen` stdio with 8 KB of buffers into every program: memprobe was ~70 KB, init
  75 KB), without unwind tables (`external.mk`'s `UCLIBC_EXTRA_CFLAGS`: libc.a's `.eh_frame`
  was ~19 KB of busybox) and with a double, not long double, for printf's and strtod's
  arithmetic (`board/patches/uclibc/` with `UCLIBC_HAS_LONG_DOUBLE_MATH` off: riscv32's
  128-bit soft-float long double pulled ~22 KB of libgcc into busybox). busybox has no `mount`
  (`board/busybox.config`): init mounts what it needs and `/proc/mounts` lists it, and the
  applet linked in libc's resolver and `getaddrinfo` (~36 KB). Measured 2026-11: busybox
  327 KB -> 207 KB, init 75 KB -> 13 KB, memprobe 71 KB -> 4 KB.
- A failed allocation of a high order is not a quiet probe: the kernel prints a page allocation
  failure, a stack trace and a dump of its memory to the console (`warn_alloc`). Don't measure the
  largest block by allocating until it fails; read buddyinfo.

## Userland packages

This repository's own programs are buildroot packages of the external tree, one per program
(the first: `vux9k-memprobe`, which `linux_checks.COMMANDS` runs; on the card too
`vux9k-fatcheck`, "The SD card", and `vux9k-vuxlink`, "vuxlink"; in the initramfs `vux9k-init`, `vux9k-sysmon` and the setuid
`vux9k-vuxctl`, "Users and root"):
- The source is in `linux_workspace/userland/<name>/` (with a `Makefile` that builds from
  buildroot's `CC`/`CFLAGS`/`LDFLAGS`); the package in
  `linux_workspace/buildroot/package/<pkg>/` (`Config.in` and `<pkg>.mk`: `generic-package`,
  `SITE_METHOD = local`, `SITE` the userland directory). A new one is also `source`d by the
  tree's `Config.in`, enabled in `configs/vux9k_nommu_defconfig`, and listed in the Makefile's
  `VUX9K_BR_PACKAGES` (`external.mk` includes every `package/*/*.mk`).
- **`make linux-rootfs` runs `<pkg>-rebuild` for each of `VUX9K_BR_PACKAGES`** before the build
  that writes `rootfs.cpio`: buildroot never rebuilds a package it has built (above), and for a
  local site `-rebuild` rsyncs the source again. The sources stay outside
  `linux_workspace/buildroot/`, so changing one leaves CI's exact cache key for
  `build/buildroot` alone (ci.yml) and costs a rebuild of the package, not of buildroot.
  `vux9k-micropython` is not a local site but MicroPython's release tarball: its `-rebuild`
  re-runs the build only, on the tree extracted and patched before, so a changed `000x.patch`
  needs buildroot's `vux9k-micropython-dirclean` (through the Makefile's `BUILDROOT_MAKE`
  command line), then `make linux-rootfs`. Its variant is read in place, and a variant newer than the port's
  stamp (`.vux9k-variant`) rebuilds the port from scratch: CI restores `build/buildroot` from
  its cache under a fresh checkout's mtimes, so the port rebuilds on every CI run. That is
  safe; it costs only time.
- **A crate that depends on `firmware/fw_common` is built where it is** (`vux9k-fatcheck`,
  `vux9k-vuxlink`):
  buildroot rsyncs a local site into `build/buildroot/build/<pkg>-*/`, where the crate's
  relative path to `fw_common` leads nowhere, so the package passes the source directory as
  the userland Makefile's `CRATE_DIR`, cargo runs there (`--locked`; its `.cargo/config.toml`
  and `rust-toolchain.toml` are found from there) and writes into the build directory's
  `target/` (`--target-dir`), and `main.c` is compiled from the rsynced copy. A change to
  `fw_common` is built at the next `make linux-rootfs` (every run rebuilds the package), and
  CI's cache key (`linux_workspace/buildroot/`) needs no `firmware/` path.
- **A FLAT executable's stack is fixed at link time** (elf2flt `-s`; nothing grows it). Give
  each package `<PKG>_FLAT_STACKSIZE` (buildroot passes it to elf2flt, `package/Makefile.in`);
  `riscv32-buildroot-linux-uclibc-flthdr -p` on the built file shows it.
- **Mind each program's size**: it is linked statically, copied whole at each exec, and in the
  initramfs it is RAM for good. uClibc's stdio pulled in by `printf`/`sscanf` made memprobe
  120 KB; with `read`/`write` and its own number parsing it is 4 KB ("Memory budget": the
  libc this toolchain has).
- **Install into the initramfs, the card, or both.** `INSTALL_TARGET_CMDS` puts the program in
  the initramfs (every byte there is RAM for good: the memory table shows it; every file and
  every symbolic link takes at least a page, so a program's other names are hard links,
  "Users and root"). For the card,
  `INSTALL_IMAGES_CMDS` installs it into buildroot's `images/sd/VUX9K/LINUX/BIN/`, which `make
  linux-dist` copies as it is into its tree (with each file's size and sha256 in
  `MANIFEST.json`'s `card_files`, and `SHA256SUMS`): the card's programs go with the kernel
  (`vux9k-linux-<sha>`, a release's kernel archive), not in `make dist`, which builds no Linux.
  `make_linux_dist.py` refuses anything in `images/sd/` outside `VUX9K/LINUX/BIN/`; the one
  card file elsewhere, `VUX9K/LINUX/PYLIB.TAR`, it makes itself from `images/pylib/`
  ("MicroPython"). That
  directory is on the login shell's PATH (`/etc/profile`, after the initramfs' directories), as
  `/mnt/sd/VUX9K/LINUX/BIN` once init has mounted the card ("The SD card"); `hw_linux.py` puts
  it on the board's card with the Image and the device tree, `test_linux.py` builds it into the
  emulator's card, and `linux_checks.COMMANDS` runs memprobe from there by its name and path.
  **Prefer the card** for anything not needed before init has mounted it (memprobe is there
  only), but mind that a program's first exec from the card reads it at ~36 KB/s ("The SD
  card"); busybox stays in the initramfs for that reason (its 327 KB took ~9 s at each
  boot and after the page cache drops it). Artifacts lose the
  files' modes (`upload-artifact` zips), which a FAT card doesn't keep anyway. Removing a
  package does not remove what it installed there or in `target/`: clean `build/buildroot` then.
- **A package can build busybox again from buildroot's tarball** (`vux9k-bbtools`, "Text tools
  and vi"): no `SITE_METHOD = local`, but `<PKG>_SOURCE`/`_SITE` busybox's (`BUSYBOX_VERSION`,
  `BUSYBOX_SITE`), `_DL_SUBDIR = busybox` (the download busybox has already), the tarball's
  sha256 in its own `.hash` (`BR2_DOWNLOAD_FORCE_CHECK_HASHES` refuses a file without one), and
  buildroot's `package/busybox/*.patch` applied by a post-patch hook. Its configurations and
  their Makefile stay in `linux_workspace/userland/bbtools/` (CI's cache key, above), read
  where they are; `-rebuild` builds the extracted tree again, and each run writes the
  `.config`s again, so a changed fragment is built.

## Text tools and vi

The initramfs' busybox has only what a boot and a shell need ("Memory budget": its exec's block
is order 6 with 24 KB to spare), so the text tools are **small busyboxes on the card, one for
each use** (package `vux9k-bbtools`, `linux_workspace/userland/bbtools/`), in
`VUX9K/LINUX/BIN/` with the other programs for the card ("Userland packages"):

| On the card | Applets |
|---|---|
| `bbedit` | vi, less |
| `bbgrep` | grep, egrep |
| `bbsed` | sed |
| `bbsort` | sort, uniq, cut, tr, tail, date |
| `bbawk` | awk |
| `bbcalc` | expr, dc |
| `bbfiles` | find, xargs, diff, cmp, stty |
| `bbtar` | tar (no compression; "MicroPython") |

- **Each is built from `common.config` and its own fragment over allnoconfig**
  (`bbconfig.sh`): busybox's kconfig resets every bool in allnoconfig, `KCONFIG_ALLCONFIG`'s
  too, and oldconfig alone takes the defaults (mostly y) of what an applet brings in, so the
  script puts the fragment's lines over allnoconfig and turns off again what each oldconfig
  pass adds that no fragment names. It stops when a fragment's line is not in the result (a
  misspelt option, or its dependencies off). head, wc and test stay the initramfs' (busybox
  and hush); an applet the initramfs has stops the install.
- **The applets' names are links in the initramfs, to the card**: vfat holds no symbolic
  links, so `/usr/bin/vi` is a link in the initramfs to `/mnt/sd/VUX9K/LINUX/BIN/bbedit`
  (from each build's `busybox.links`; the host can't run the riscv busybox to ask it). The
  exec follows it, argv[0] stays `vi`, and busybox picks the applet by it. Without the card
  they are dangling links: `not found`. The names on the card are 8.3 (the Makefile refuses a
  longer one).
- **Each exec's block has an order it may not pass**: order 5 (128 KB), bbawk's order 6
  (`VUX9K_BBTOOLS_ORDERS` in the `.mk`). `flthdr.sh` computes the block from `flthdr -p`
  (Data End + max(BSS End - Data End + the stack, 4 x the relocations) + 1 KB for the
  arguments and the environment) and stops the build when one passes its order; its table
  is `build/buildroot/images/bbtools-flthdr.txt`. Why order 5: a pipe's processes each need
  their block at the same time, from free memory the card's page cache has left in pieces
  ("Memory budget"). awk alone is above order 5 (and is rarely more than one stage of a
  pipe). grep with sed was order 6 too (the spike's `bbgrep`, 135,440 B): they are two.
- **noMMU's hush executes busybox again for a pipe's builtins, `{ }` and `$( )`**: without fork
  a subshell is a new exec of `/proc/self/exe`, the initramfs' busybox, order 6. So `{ echo b;
  echo a; } | sort` needs busybox's block beside sort's, and `grep x F | sort` only the tools'.
- **The spike's numbers** (2026-11-15, the emulator at 18 MHz; each a command that runs the
  tool once, its first run reading it from the card at ~36 KB/s, the second from the page
  cache; the board's first is ~3 times as slow, "Speed"):

  | Busybox | Size | Exec's block (BSS End + stack) | First | Second |
  |---|---|---|---|---|
  | bbedit | 87,144 B | 112,544 B, order 5 | 4.6 s | 1.7 s |
  | bbgrep with sed | 110,096 B | 135,440 B, order 6 | 4.4 s | 1.4 s |
  | bbsort | 58,360 B | 83,696 B, order 5 | 2.8 s | 1.2 s |
  | bbawk | 133,172 B | 157,664 B, order 6 | 5.0 s | 1.4 s |
  | bbcalc | 102,884 B | 128,176 B, order 5 | 3.4 s | 0.5 s |
  | bbfiles | 91,520 B | 116,880 B, order 5 | 3.5 s | 0.8 s |
  | all in one | 232,980 B | order 6 | 8.1 s | 2.0 s |

  Split (2026-11-15's build): bbgrep 96,332 B (block 122,704 B), bbsed 102,788 B (129,168 B);
  bbsort, without regex, is ~60 KB smaller than either, which is uClibc's regex (~40 KB) and
  the applet. One busybox with all of them would be order 6 for every stage of a pipe, and
  slower to start.
- **A fragment names every feature it wants**: bbconfig.sh turns off what no fragment names,
  default y or not (the first build's awk had no math functions: `Math support is not compiled
  in`). The fragments have their applets' useful defaults back, except regex where it isn't
  already linked (vi's and less's search: ~40 KB, order 6 for bbedit) and anything in bbsed
  and bbcalc, whose blocks are ~2 KB short of order 6 (expr's 64-bit numbers, dc's power and
  exp). Each fragment says what it leaves out.
- `linux_checks.TOOL_COMMANDS` (in `COMMANDS`: the emulator's `test_linux.py` and the board's
  `hw_linux.py`) runs each one on two files the shell writes into `/mnt/sd/TOOLS` (which
  `CARD_CLEANUP` removes), one command at a time; `PIPE_COMMANDS` then two pipes, one with
  `{ }`, which need sysmon's reclaim of the page cache after the card's reads ("Memory
  budget"; `test_linux.py`'s `test_pipe_command`). Each test there waits first (`wait_large`,
  up to `RECLAIM_WAIT_S`, 10 s of the guest's time: "MicroPython") for a free block of order
  6, which sysmon gives back within 3 intervals of a read: a person typing leaves it that time. `hw_linux.py` waits
  the same way (`linux_checks.BUSYBOX_ORDER`, `RECLAIM_WAIT_S`) before these, the scripts'
  commands, and vi's and cat's execs. It times each busybox's first exec (from the card) by
  the first of `TOOL_COMMANDS` that runs one of its applets (`linux_checks.TOOL_BUSYBOXES`, the
  table above, which `test_linux_checks.py` holds to the fragments and the `.mk`): `[TIME]
  first exec of ...` lines.
- The memory table has a row for them (`sizes` in make linux-dist's `MANIFEST.json`, each by
  its name): they are RAM only while one runs.
- **The terminal**: `/etc/profile` (`board/post-build.sh`) exports `EDITOR=vi`, `TERM=vt100`
  and `MICROPYPATH` ("MicroPython"); HOME, USER and LOGNAME are init's (dev's home on the card,
  where files stay: the initramfs is RAM, lost at a reset) or vuxctl root's (`/root`). It sets
  PS1 to user@host:dir (busybox's `FEATURE_EDITING_FANCY_PROMPT`; hush ignores PS1 without it;
  the user from `$USER` as the profile runs, not `\u`, whose getpwuid reads `/etc/passwd` at
  every prompt), shows the motd (an `echo` in the profile, not a file read with `read`: hush's
  `read` takes a system call a byte, with a ppoll and two sigprocmasks around each, and the
  motd's ~180 bytes read so were ~700 system calls at every start of the shell, the likely
  bulk of the ~23M cycles, ~1.3 s, the boot to the prompt took more with them), and no
  memory line: `/proc/meminfo`'s first two lines read so still cost ~4.5M cycles (~0.25 s) at
  every start of the shell (the emulator, measured by removing it), so the motd's `Try:` line
  names `meminfo` instead. It sources the card's `pylib` once a boot,
  then a readable `$HOME/.profile`. The shell starts in the home: the prompt is
  `dev@vux9k:~$ `, `dev@vux9k:/$ ` after a `cd /` ("Users and root"), which
  `linux_checks.PROMPT`/`PROMPT_AT_ROOT` and `hw_linux.py` wait for (`linux_checks.BASE_COMMANDS` checks the
  values). The console has no size (TIOCGWINSZ is 0x0
  on a serial port), so vi asks the terminal (`ESC [ 6 n`, `FEATURE_VI_ASK_TERMINAL`) and waits
  100 ms for its answer; a key typed before its screen is drawn is lost, and with no answer
  (the emulator) it is 80x24. vi turns ONLCR off and addresses its cursor (`ESC [ row ; col
  H`), never a bare LF, so `vux_tool.py monitor`'s LF to CR LF leaves its screen alone; Enter
  is CR in its raw mode, which it stores as LF: its files have LF lines.
- **ESC and the arrow keys**: busybox's `read_key` (libbb/read_key.c) takes an ESC alone when
  the next byte doesn't come within 50 ms (one poll per byte). The driver delivers bytes as
  they come (liteuart on its interrupt), so `ESC [ A` sent back to back, or split 20 ms apart (the
  monitor's pacing at a chunk's end), is the arrow, and an ESC with nothing after it for longer
  is ESC. `linux_checks.VI_SESSIONS` (keys and what the file holds after them; `test_linux.py`'s
  `test_vi`, then `test_card_after_linux` reads the file from the card image: LF, fsck) sends
  each step back to back after the console has been quiet for 300 ms: a new file, an edit
  (`/` search, `dd`, `u`), and the arrow back to back, split, and ESC alone before `[A`.
  `hw_linux.py` runs the same sessions on the board (its `vi`, before `CARD_CLEANUP`, which
  removes the file), each step one write. Through the board's USB bridge only the host's gap
  between a split step's parts is known, not the gap on the wire: a part the bridge held past
  50 ms makes vi read ESC alone, and the `keys` session's text shows it (the failure says so
  when the back-to-back sessions passed). Against the emulator's CLI (`--speed 0`, faster than
  the board) the host's 20 ms is longer than the escape wait, so there it sends a split step
  in one write.
- **Sample scripts** (`linux_workspace/userland/scripts/`, package `vux9k-scripts`, in
  `VUX9K/LINUX/BIN/`): `meminfo` (`/proc/meminfo`'s main lines, `/proc/buddyinfo`'s free blocks
  and the largest, with awk), `pylib` (MicroPython's modules extracted from the card's
  `PYLIB.TAR`: "MicroPython"), `python` (MicroPython's launcher: "MicroPython"; its commands
  are `MPY_COMMANDS`, not `SCRIPT_COMMANDS`) and `ledctl` (each LED's trigger, `ledctl LED TRIGGER`, `ledctl
  cpu|mem|load` stops the running sysmon, waits for it to exit, which frees the button's line,
  and starts one in that mode; `ledctl off`), `vuxhelp` (the distribution's page, one echo; not `help`,
  which is hush's builtin, and a builtin comes before the PATH: busybox's final `.config` has
  `HUSH_HELP=y` although `board/busybox.config` says it is not set, because buildroot's fixup
  for noMMU, `BUSYBOX_SET_MMU` in `package/busybox/busybox.mk`, enables a list of hush's
  options over the fragment: also `HUSH_TICK`, `HUSH_FUNCTIONS`, `HUSH_LOCAL` and
  `HUSH_BASH_COMPAT`; read the final `.config` in `build/buildroot/build/busybox-*/`, not the
  fragment). `#!/bin/sh`: the kernel's `BINFMT_SCRIPT`
  executes the initramfs' busybox (order 6) for them. meminfo `exec`s awk, which frees the
  shell's block before bbawk's (binfmt_flat's `begin_new_exec` comes before its allocation): a
  shell and awk at once would need two order-6 blocks. This hush has functions and `$( )` but
  no `$(( ))` (`FEATURE_SH_MATH`, which the fixup leaves off) and no sleep, so ledctl is
  builtins and `${var#pattern}`: a `$( )`, `ps` or `sleep` would be a second busybox beside the
  script's ("Text tools and vi"). vfat keeps no modes or owners: init mounts the card
  with `uid=1000,gid=1000,fmask=0022,dmask=0022,utf8`, so every file is dev's and 0755, executable
  (`cat /proc/mounts` shows them; "Users and root"). The names are 8.3 without an extension (the `.mk` stops at
  another); `make_linux_dist.py` refuses a script with CR LF lines (its `#!` line would name
  `/bin/sh` and a CR). `linux_checks.SCRIPT_COMMANDS` runs them (`test_script_command`;
  in `COMMANDS`, so `hw_linux.py` too; `test_ledctl_modes` the modes, whose sysmon lines come
  after the prompt: the emulator's only).
- **Typing at the shell**: `hw_linux.py`'s command lines go 8 bytes at a time, each chunk once
  the shell has echoed the line up to it (`send_line`): the host's clock doesn't say when its
  bytes reach the UART. The emulator's CLI, descheduled on a busy CI host, once handed a
  probe's queued chunks to the UART at once and lost its echo (`test_linux.py`'s
  `test_board_script_with_emulator_stalls` stops the emulator while a line is typed: the
  whole process, reader too, so what the host wrote meanwhile is one read and goes back to
  back by design). The CLI's reader thread stamps each read with its `Instant`, and the run
  loop puts a read on the RX line no earlier than the previous read's start plus the host's
  gap between them (`rx_start` in `vux9k_emu_cli`, the gap at most 250 ms, scaled by
  `--speed`, by 1 at `--speed 0`; normally the emulator is past that point and it starts at
  once). The spacing holds only among the reads one drain of the reader's channel finds (a
  drain's first read starts at once), and no read starts more than 1 s ahead, so an
  emulator slower than its `--speed` doesn't pile the host's gaps of a long stream (vuxlink's
  put) up into a growing lead. Before that the run loop handed every read it found at a slice's start to the UART
  at one cycle: 2026-11-26, a host load of 3-4 stalled the run loop thread ~324 ms while the
  reader went on taking the paced paste's 16 B reads ~80 ms apart (the loaded host's sender
  was late too, its 20 ms gaps stretched), and on resume 4-6 of them went out at one cycle
  and 2 B dropped (counted by a throwaway probe of the UART model's drops; the guest was
  never late to read). Bytes that reach the socket before the reader reads them (one read holding several
  host writes, also seen once with 32 B) still go back to back, as from the board's USB
  bridge when the host is late. vi's
  keys, the paste and the lines after it go by the host's clock. A kernel message can land in
  the middle of an echo or a reply (random's `crng init done` at ~255 s of guest time, where the
  emulator's run of the script is at its commands), so the script looks for echoes, prompts and
  replies without lines of printk's `[ seconds.micro] ` form (`linux_checks.KERNEL_LINE`) and
  prints those lines apart. A chunk whose echo doesn't come within `ECHO_TIMEOUT` fails that
  command alone: `run_command` drops the line with ^C and the run goes on to the next.
- **Pasting**: the UART's RX FIFO holds 32 bytes, 2.8 ms at 115200 bps, and liteuart empties
  it on its interrupt: a paste sent back to back loses bytes when the kernel keeps interrupts
  off for longer than that. That is the SoC, not a bug, so nothing to pin as xfail:
  `test_paste` sends 208 bytes (`linux_checks.PASTE_LINES`) back to back and only records how
  many were dropped (`Soc.uart_rx_dropped`) and how many lines ran, printed by
  `test_record_measurements` (0 and 1 of the 208 B on the two boot paths, 2026-11-21, and on
  the board 8 of 8 lines whole; on the
  poll timer before patch 0006 it was 171-176, and the test wanted some dropped as its
  control: the emulator's count is held by its own tests and the lockstep program
  `uart_drop`), and asserts none lost as `vux_tool.py monitor` sends them (its `Pacer`: 16 bytes, 20 ms apart,
  `--paste-chunk`, `--paste-gap-ms`). It is the last test on a boot: `send_paced` refuses a
  SoC that has dropped a byte. `hw_linux.py` does the same after the card is unmounted, then
  ends with `reboot` and a second boot (`[PASTE]` lines: the lines that came through, as the board has no counter of dropped bytes;
  the paced paste must pass all of them, the one back to back is only recorded). A lost LF can
  leave a line open, so it types an empty line before `PASTE_DONE`. On the emulator's CLI the
  paced paste keeps its 20 ms gaps on the RX line also when the run loop was descheduled (its
  chunks went out at one cycle before, and a 324 ms stall dropped 2 B of them: "Typing at the
  shell"); chunks the reader takes in one read still go back to back.
  Measured (2026-11-15, 63cd76b, on the poll timer): back to back, the emulator dropped 171-176
  of the 208 bytes and 1 of 8 lines came through, the board 2 of 8; paced, 8 of 8 on both, and on the board the
  `keys` session's arrow split 20 ms apart still read as one key through the USB bridge.

## MicroPython

- **`MPY` on the card** (package `vux9k-micropython`, `VUX9K/LINUX/BIN/MPY`): MicroPython 1.29.0's
  unix port (the Makefile's `MICROPY_*` tarball, as the Zephyr build's) as a FLAT program, with
  a variant of its own (`linux_workspace/userland/micropython/variant/`, read where it is, as
  bbtools' fragments are: "Userland packages"): the extra features, as the Zephyr build has
  them (bc_clone_py needs f-strings, `re`, `math.factorial`), the unix port's (arbitrary-precision
  integers, `os`, the posix VFS), MicroPython's own readline for the REPL; no threads, ffi,
  sockets, ssl, btree or `termios` module (the toolchain has no thread library, no libffi, and
  there is no network). **No native code**: the port's `mpconfigport.h` turns the RV32 emitter
  on for any riscv32, and its code then needs an executable mmap, which a FLAT process doesn't
  get. The package's patches: 0001 the C stack's limit (a FLAT stack is fixed at link time:
  `VUX9K_MICROPYTHON_FLAT_STACKSIZE` 24 KB, the limit 20,000 B under it; bc_clone_py's parser
  recurses), 0002 the heap's first size.
- **Not buildroot's `micropython` package**: it needs threads (`BR2_PTHREADS_NONE` here) and
  takes the port's default variant, which freezes the standard manifest. **Nothing is frozen**:
  every exec copies the whole program into one block of contiguous RAM ("Memory budget"), so
  frozen bytecode is RAM at each run and a larger block, while a module on the card costs only
  when it is imported. The port's Makefile would freeze `variants/manifest.py` (asyncio, mip,
  ssl, unix-ffi) unless the variant names another: `mpconfigvariant.mk` sets `FROZEN_MANIFEST`
  empty. With bc_clone_py frozen in (the spike, 2026-11-15) MPY was 492,500 B, its exec's block
  512,448 B.
- **Each exec of MPY takes an order-7 block** (~512 KB: 119 pages, `flthdr -p`'s text, data,
  bss and 24 KB stack, round up to 128). After the boot one or two are free ("Memory budget":
  `6:4 7:1 8:1`; on the board with patches/0007 and 0008 three, `6:1 7:3 8:1`, 2026-11-25 and
  2026-11-28), and the card's reads break them. An exec's block is a private mmap, which
  noMMU allocates as a power of two and by default trims (mm/nommu.c, `vm.nr_trim_pages` 1):
  MPY's 119 pages freed the block's other 9 at once, the next allocations (MPY's own file into
  the page cache first) took them, and the block didn't join again when MPY ended (a run of the
  board's script with the emulator stopped while it typed found none left by the sixth exec,
  `HEAP.PY`: `[4, 3, 2, 3, 3, 4, 5, 0, ...]`). **The kernel trims nothing**
  (`CONFIG_NOMMU_INITIAL_TRIM_EXCESS=0` in the fragment, since 2026-11-20;
  `linux_checks.BASE_COMMANDS` reads `vm.nr_trim_pages`): a mapping keeps its whole block and
  the block joins its buddy whole when the mapping goes. The launcher depends on it (below).
  The price is the unused rest of each block while the mapping lives, up to just under half of
  it: busybox's exec ~24 KB of 256 KB, MPY's 9 pages of 128, but a malloc that is a page past a
  power of two (likely MPY's first heap area: 64 KB and malloc's header) holds a block twice its size.
  After the boot the emulator showed `6:4 7:1 8:1` through the second stage and `6:5 7:1
  8:1` from `load_linux`, MemFree 3,044 and 3,068 kB (4ac3b64; 3,060 kB before); with the kernel
  without stack protector ("The timer tick") `6:2 7:2 8:1` on both, MemFree 3,128 and 3,104 kB
  (2026-11-21).
- **An exec's block is a movable allocation (patches/0007), so slab and kernel stacks don't
  split the pageblocks exec's blocks leave.** Upstream allocates noMMU's private copy
  (`do_mmap_private`, an exec's and a malloc's mmap) with `GFP_KERNEL`, unmovable. Walks of
  `mem_map` on the emulator (2026-11-16) found an order-7 block free right after the boot; after
  a long session every pageblock not reserved (512 KB: `pageblock_order` is 7 here, so a
  pageblock is exactly MPY's block) had become Unmovable, the nearly free ones pinned by 1 to 9
  pages of slab and kernel stacks: an unmovable allocation of pageblock order claims the
  pageblock (`try_to_claim_block`), and the slab and kernel stacks allocated next landed in it
  and stayed. A drop of the page cache brought no order-7 block back. 0007 adds
  `__GFP_MOVABLE`: noMMU has neither migration nor compaction (they move pages a process maps,
  which needs an MMU), so nothing moves either way, and the flag only decides which pageblocks
  the copy comes from: the page cache's (movable too), not the kernel's. Upstream's grouping by
  mobility then keeps slab and kernel stacks in their own pageblocks.
  - **What still splits the blocks is the page cache**, in the same pageblocks: the card's reads
    leave it in pieces, and an exec of a costly order (above 3) gets one pass of direct reclaim,
    which frees pages in the LRU's order and seldom a whole block. With 0007 alone a pipe of the
    card's busyboxes (`{ } | grep | sort | uniq -c`: order 6 and three of order 5 at once) still
    failed in one build of 16 (`make linux-sweep`, 2026-11-24). **patches/0008**:
    `vm_mmap_pgoff()`'s first try of `do_mmap()` is quiet (mm flag `MMF_NOMMU_MMAP_QUIET`, set
    under `mmap_lock`: `__GFP_NOWARN`, no `Allocation of length` line or `show_mem`), and when
    the private copy's own allocation failed in it (`MMF_NOMMU_COPY_ENOMEM`, set by
    `do_mmap_private()` only: no other -ENOMEM of `do_mmap()`, a full map count or a failed
    slab allocation, drops anything), it drops the clean page cache (drop_caches'
    `drop_pagecache()`, factored out) and tries once more, after `mmap_write_unlock()` with
    neither `mmap_lock` nor `nommu_region_sem` held (`iterate_supers()` sleeps on each
    `s_umount`, the last `iput()` can evict an inode). The kernel logs `nommu: dropped the page
    cache for a mapping of N pages`. The retry warns as upstream does, so a console with the
    allocator's `page allocation failure` and `Allocation of length` still means an exec
    failed, and shows them once. Callers of `do_mmap()` other than `vm_mmap_pgoff()` (shmat,
    aio) keep upstream's behaviour, and so does `vm.nommu_drop_cache` 0. An exec that passed
    only through the drop passes the tests, but `test_linux.py` counts the drop line per test
    (`KERNEL_DROPS`, in `test_record_measurements`), and `test_python_from_its_shells_block`,
    whose point is that MPY needs no drop, fails on it. With both patches the sweep's 16 builds
    passed every memory test (2026-11-24).
  - **`movablecore=` doesn't fit 8 MB**: a ZONE_MOVABLE (only movable allocations) would keep
    the kernel's allocations out by zone, but its size and start are rounded to
    `MAX_ORDER_NR_PAGES` (order 10, 4 MB; `mm/mm_init.c`, `find_zone_movable_pfns_for_nodes`),
    and riscv has no `ARCH_FORCE_MAX_ORDER` to lower it. `movablecore=4M` left the lower zone,
    which holds the Image (3,652 kB reserved), 564 kB managed, and the boot ended in an OOM
    panic (2026-11-24).
  - A reboot still gives everything back; when no block is left after the drop, the exec fails
    (below).
- **`python`, MicroPython's launcher, is how to run it** (`linux_workspace/userland/scripts/python`,
  package `vux9k-scripts`, `VUX9K/LINUX/BIN/python`; "Text tools and vi"): `python` (the REPL),
  `python FILE ARGS`, `python -c CODE`, the arguments passed to MPY as they are (`"$@"`, spaces
  and quotes too; `exec $MPY "$@"` with none is MPY alone). A `#!/bin/sh` script, with hush's
  builtins only: it reads `/proc/buddyinfo` on a descriptor (`exec 3<`, `read ... <&3`: "Memory
  budget"), each line's counts after `Node 0, zone Normal` into one variable and then
  word by word, a string one `x` longer per order as the counter (no arithmetic), and finds
  whether a block of `ORDER` (7, 512 kB, noted with MPY's `flthdr` numbers) or above is free in
  any zone. With one it `exec`s MPY at once. Without one it writes `3` to
  `/proc/sys/vm/drop_caches` (the page cache and the slab's dentries and inodes, the strongest
  reclaim noMMU has) and `exec`s MPY all the same. **It never refuses**: if the kernel then
  finds no block, MPY's exec fails as below (the allocation failure on the console, the
  process killed by SIGSEGV, the shell's prompt back), and **a reboot is the remedy** (or end
  what holds a block, another MPY). The look only decides whether to drop, so that MPY's
  cached file is not thrown away when a block is free.
  - **Why it can't refuse on its look** (the board, 2026-11-17: `python` refused right after
    another `python`, and the next one ran): the look sees the memory while the launcher's own
    busybox holds its block. Its exec takes a free order-6 block when there is one; when there
    is none it splits a free order-7 block, and the look then sees none. MPY would have had it:
    exec frees the launcher's copy before MPY's block is allocated. binfmt_flat's
    `load_flat_file` calls `begin_new_exec` (fs/exec.c: `exec_mmap` installs the new mm and
    keeps the old one in `bprm->old_mm`) and then `setup_new_exec`, which `mmput`s the old mm
    (`exec_mm_put_old`; nommu's `__put_nommu_region` frees a `VM_MAPPED_COPY` region's pages,
    `free_page_series`) before `load_flat_file`'s `vm_mmap` of the text and data; the freed
    order-6 half joins its free buddy into the order-7 block again. Only, it seems, with the shell's
    block untrimmed: with `nr_trim_pages` 1 its tail (~6 pages) went back when busybox started,
    and MPY's exec failed with the buddy free (presumably a page of that tail allocated in
    between and still held; that page was not seen)
    (the emulator, 2026-11-20, `test_python_from_its_shells_block` through the second stage,
    after a change of the card's files moved the layout: `/proc/pagetypeinfo` after the
    launcher's look and after its drop showed the unmovable order-6 buddy free both times; with
    `nr_trim_pages` 0 the same run passed). Hence the fragment's
    `CONFIG_NOMMU_INITIAL_TRIM_EXCESS=0`. That holds for the
    launcher's own copy only: its `/bin/sh` was a vfork child of the login shell, whose exec
    put the parent's mm and freed nothing, while the launcher's `exec $MPY` puts its own.
    `test_linux.py`'s `test_python_from_its_shells_block` makes that state and shows it
    (`PYTHON_DEBUG=1`, below). Per-cpu page lists holding the freed pages were ruled out:
    noMMU's `zone_batchsize` is 1 and `zone_highsize` 0, and the board's `pcp` count stayed 0
    over ~70 probes.
  - **`PYTHON_DEBUG=1 python ...`** prints on stderr what the look saw, one line per zone,
    `python: buddyinfo Normal n0 n1 ... n10` (`linux_checks.PYTHON_SAW`, `launcher_saw`), then
    its choice, `python: a free order-7 block, caches kept` (`PYTHON_KEPT`) or `python: no free
    order-7 block, caches dropped` (`PYTHON_DROPPED`). Quiet without it.
  - **What it costs**: an exec of the initramfs' busybox (order 6, from RAM) and the look, at
    every run; `test_linux.py`'s `test_python` measures it against MPY run by itself
    (`test_record_measurements`' `the launcher python` lines). The drop only when the look finds
    no block, as a drop at every run would read MPY (~460 KB) from the card again at every run.
    A drop costs every program on the card its cache, so the next run of each reads it from the
    card again: MPY ~13 s on the board (~36 KB/s; the emulator's first exec took 14.9 s), each
    of the card's busyboxes 3-5 s ("Speed"), and with the dentries and inodes gone the next
    path on the card reads its directories again. No second look after the drop: the launcher
    executes MPY whatever it would see.
  - **The tests**: `linux_checks.MPY_COMMANDS` and the REPL run MicroPython by the launcher,
    right after the boot's commands (`linux_checks.COMMANDS` puts `MPY_COMMANDS` after
    `BASE_COMMANDS`; `test_linux.py`'s `test_python`, `test_mpy_command`, `test_mpy_repl`,
    `test_python_from_its_shells_block` and `test_python_without_a_block` before
    `test_exec_after_card_reads`), where the boot's free blocks of order 7 are. Each command
    that runs it waits first for a free block of order 6 for the launcher's shell (`runs_mpy`;
    `wait_large` in `test_linux.py` and `hw_linux.py`). That wait, `linux_checks.RECLAIM_WAIT_S`,
    is two of sysmon's looks (`SYSMON_RECLAIM_EVERY` x `SYSMON_INTERVAL_S`: the next one, and
    one for intervals a busy CPU stretches) and 4 s for the drop and the probes
    (`RECLAIM_DROP_S`): 10 s of the guest's time. `hw_linux.py` counts them by the guest's
    `/proc/uptime` (`UPTIME_PROBE`, after a probe that found no block), with
    `RECLAIM_WAIT_WALL_S` of the host's clock as the bound: with the emulator stopped while the
    probes are typed (~1.6 s of stops for each ~70-byte probe), 10 s of the host's clock held
    less than half of that of the guest's (an estimate from the stops), about a look and a drop.
    `test_python_from_its_shells_block` makes the launcher's own shell split the order-7
    block. An exec's allocation is movable (patches/0007), and `__rmqueue` (mm/page_alloc.c)
    tries `__rmqueue_smallest` on the allocation's own migratetype first, the smallest free
    block of order 6 and up on the movable lists, before `__rmqueue_claim`/`__rmqueue_steal`
    fall back to another type's (`fallbacks[MIGRATE_MOVABLE]`: reclaimable, then unmovable;
    the claim takes the largest such block first). So a busybox splits a free order-7 block
    whenever no *movable* order-6 block is free, whatever buddyinfo shows of order 6 (before
    0007 it was the unmovable lists: the emulator, 2026-11-17, a `sleep 600` split it with four
    order-6 blocks free, on the movable lists; with 0007 a free unmovable order-6 block was
    left alone, one build of a linux-sweep, 2026-11-24); the launcher's shell on the board very likely
    does the same. The test reaches one free order-7 block, none above and no movable order-6
    block from whatever layout the tests before left, counting free memory in order-7 units (an
    order-8 block is two). A pageblock is order 7 (`CONFIG_PAGE_BLOCK_MAX_ORDER`), so an
    allocation that takes a block of order 7 or more leaves the rest on its own migratetype's
    lists, where the smallest that fits serves the holder's further (smaller) allocations: a
    holder's start splits at most one unit beyond what its exec takes. An MPY takes one or two
    units (its exec, and its 64 KB heap, stack and libc's mmaps, movable copies too, when no
    block of orders 4-6 is free: on the emulator, 2026-11-17, one MPY with two units free took
    both), a `sleep 600` none or one (a movable order-6 block, or a split unit whose other half
    becomes one). So MPYs (at most 4) start only while three units
    or more are free, sleepers take two down to one; an MPY that leaves none all the same is
    killed, its blocks join again (bounded waits), and sleepers go the rest of the way. Then
    sleepers start one at a time, buddyinfo read after each, until one's exec takes the last
    unit (at most 12 sleepers in all); that one is killed and its block joins its buddy again;
    `/proc/pagetypeinfo` (`linux_checks.PAGETYPEINFO_PROBE`, `parse_pagetypeinfo`: free blocks
    per order and migratetype) must then show one order-7 block free and no movable order-6 block.
    A page-cache drop on the way can free one (the emulator, 2026-11-24: the free pages rose by
    ~220 during a sleeper's start, presumably sysmon's reclaim, which prints nothing; not seen
    what left it without a free block of order 6 or more). Then one more sleeper holds that block
    and the rounds go on, bounded by the sleepers' cap. Then `PYTHON_DEBUG=1 python -c "print(6 * 7)"` must show a look without an order-7
    block, the drop, and 42, with no allocation failure on the console; a look that still finds
    the block (`caches kept`) fails as the state not reached, not retried; a failure gives
    buddyinfo after each step, the holder starts at which the free pages rose (a drop),
    and the kernel's own drop lines (patches/0008). `test_python_without_a_block` holds every order-7 block with
    MPYs and drops the caches until none comes back; when the last MPY's heap took the last
    free order-6 block, which the launcher's shell needs, that MPY is killed and sleepers hold
    the rest (a sleeper's split leaves an order-6 half free). It then wants the drop, the
    kernel's `page allocation failure` on the console, the shell's `$?` 139 (SIGSEGV) and the
    shell answering after, with the kernel's drop line before the one `page allocation
    failure` (patches/0008: only the retry warns); the dump (two of them, below) fits
    `COMMAND_CYCLES` easily. Both kill their holders
    at the end and leave init's sysmon alone, so the tests after them find it init's child
    (its reclaim drops only when no free block of order 6 or above is left; the first keeps
    one free throughout, the second wants one for the launcher). The launcher's logic also
    runs on the host's `sh` with a buddyinfo file and a fake MPY (`test_linux_checks.py`'s
    `test_launcher_logic`, which can't catch what differs in hush). The spike's numbers (the
    emulator): MPY's first exec 14.9 s (~0.5 MB from the card), the REPL's prompt 1.16 s,
    bc_clone_py's self-test passed with the heap at 35.6 KB at most.
- **`MPY` without a block for it** (from the kernel's code, and the emulator's output with MPYs
  holding the blocks, 2026-11-16; `test_python_without_a_block`):
  the kernel first drops the page cache and tries once more (patches/0008, `nommu: dropped the
  page cache for a mapping of N pages`, quiet until then), and when that fails too, the
  allocation fails past exec's point of no return (binfmt_flat allocates after
  `begin_new_exec`), so the console shows the kernel's page allocation failure for order 7 (a
  stack trace and a dump of the memory, "Memory budget"), nommu's `Allocation of length ...
  failed` with a second dump, binfmt_flat's `Unable to allocate RAM for process text/data,
  errno 12`, and then the shell reports the process killed by SIGSEGV, not an error of exec.
  The shell lives on; reboot to get the blocks back. Quieting the dump would take a console
  log level that also hides the boot's lines the tests read. The launcher's drop of the
  caches before the exec (dentries and inodes too) and the kernel's (the page cache) make it
  rarer, not impossible: neither frees what the holders, the kernel and the initramfs hold.
- **The heap grows by at most an order-5 block.** It starts at 64 KB (`MICROPY_UNIX_HEAP_SIZE`,
  patch 0002; a malloc on noMMU is one block of a power of two pages, so the port's 1 MB would
  take the largest one there is) and is split (`MICROPY_GC_SPLIT_HEAP_AUTO`): when a collection
  leaves no room, py/gc.c adds an area as large as the heap so far, up to what
  `gc_get_max_new_split` allows. `variant/vux9k_heap.c` allows the largest free block in
  `/proc/buddyinfo`, never more than 128 KB less malloc's page (124 KB): uncapped, the third
  area would take an order-7 block, the one MPY's next exec needs. So the heap goes 64 KB ->
  ~130 KB -> ~254 KB ..., and no single object can be larger than an area (~124 KB: a
  `bytearray(200_000)` is a MemoryError, 200 bytearrays of 1 KB are not). `gc.mem_free()`
  counts the area the heap could still add; `micropython.mem_info()`'s `GC: total` is the
  heap. `linux_checks.MPY_HEAP_PY` holds 200 KB in 1 KB pieces and `heap_problems` wants
  every step of `GC: total` at most `HEAP_STEP_MAX`.
- **The modules are `.mpy` files on the card, sent as one archive.** The package builds the
  host's mpy-cross from the same tree and compiles bc_clone_py's five modules (its
  `BC_PY_COMMIT`'s archive) to plain bytecode (no `-march`: there is no native code to load)
  into buildroot's `images/pylib/`; `make_linux_dist.py` makes them into
  `VUX9K/LINUX/PYLIB.TAR`: uncompressed ustar, the members `PYLIB/`, the modules, then
  `PYLIB/VERSION` last (16 hex digits of a sha256 over the modules' names and contents,
  `MANIFEST.json`'s `pylib_version`), deterministic (names sorted, owner 0, no user or group
  names, one time, 1980-01-02, on every member; `test_make_linux_dist.py`), and the same
  version beside it as `VUX9K/LINUX/PYLIB.VER` (`linux_checks.PYLIB_VER`). An archive because
  **the card's files are written with 8.3 names only**: by `vux_tool.py mkfat` and by the second
  stage's `put`, which `hw_linux.py` uses, and both refuse other names, while an import needs the
  module's own (`bc_selftest.mpy`). Linux's vfat writes long names, so Linux extracts it. In
  `VUX9K/LINUX/`, not `BIN/`, which is on the PATH. `MANIFEST.json`'s `sizes` has `mpy` and
  `pylib_tar` (the memory table's row). A slow first import from the card is accepted.
- **The extraction runs at the boot, from the login shell's profile.** `/etc/profile`
  (`board/post-build.sh`) sources the card's `pylib` (package `vux9k-scripts`) at the shell's
  first start in a boot (`/run/pylib.ver`, which pylib writes, marks it: init starts the shell
  again whenever it exits). Not init: process 1 stays without helpers to run and wait for, as
  it was kept small on purpose ("Init"), and the profile runs after init has mounted the card,
  with its output on the console. Sourced, not executed, which saves an exec of busybox (order
  6). pylib reads `PYLIB.VER` with hush's `read` (into `/run/pylib.ver` too, the profile's
  mark) and compares it with `PYLIB/VERSION` on the card, **never the files' times**, which a
  put leaves meaningless; when they differ it removes `PYLIB/`, extracts the archive with the
  card's `tar`, checks that the extracted `PYLIB/VERSION` is `PYLIB.VER`'s and syncs: `pylib:
  extracting PYLIB.TAR`, `pylib: PYLIB.TAR extracted, version V`
  (`linux_checks.PYLIB_EXTRACTED`). A failure (tar's, or an archive of another version: `pylib:
  PYLIB.TAR is not version V`) says `pylib: PYLIB.TAR not extracted` and leaves no
  `PYLIB/VERSION` (an extraction cut short neither: it is the last member), so the next boot
  extracts again; the boot goes on. No card, no archive, no `PYLIB.VER` or no pylib: nothing
  happens. `pylib` by hand looks again. **The version is a card file of its own so that a boot
  executes nothing**: reading it out of the archive (`tar -xOf`, as the first version did) ran
  bbtar from the card at every boot, +3.4 s to the prompt (2026-11-16, the emulator: 13.3 s
  without the archive, 16.7 s with it extracted already, 20.0 s at the first boot, which
  extracts). `test_linux.py`'s `test_pylib_extraction` boots a card without the archive, with it
  (the first boot extracts) and the same card again (the second leaves it), then sources pylib
  there with `PYLIB.VER` of another version, with a junk archive and without `PYLIB.VER`; and
  `test_record_measurements` prints what each adds to the boot (`pylib: ... to the prompt`). The
  emulator's other boots and `hw_linux.py`'s are first boots of their card: their time to the
  prompt includes the extraction, and the memory table ("Memory budget") is read after it,
  with its page cache: bbtar's (~76 kB), the archive's (~32 kB) and the modules' written (~32
  kB) by their sizes, with the FAT's blocks those reads and writes touched (`Buffers`) and the
  slab of the new files (inodes, dentries, the vfat pages' buffer heads), not measured apart.
  That accounts for much of MemFree's fall from 3,400 kB to 3,144 kB when MicroPython came (an
  estimate); all of it but `/run/pylib.ver`'s page and the slab is clean cache that sysmon's
  drop frees.
- **tar is `bbtar`, a busybox of its own on the card** ("Text tools and vi"), not in the
  initramfs (RAM for good) and not in `bbfiles`: busybox counts tar at ~39 KB with every
  feature (the host's build of `bbtar.config`: ~17 KB of text over an empty busybox), and
  `bbfiles`' block had ~14 KB left below order 5; and each boot executes it, which a small
  busybox reads from the card sooner. Uncompressed (no gzip or bzip2), with `-c`.
- **`MICROPYPATH`**: the profile exports `/mnt/sd/VUX9K/LINUX/PYLIB` (`linux_checks.MPY_LIB`),
  and MPY's own default path (`MICROPY_PY_SYS_PATH_DEFAULT` in the variant) is the same, for a
  program not started from the login shell: `MPY_COMMANDS` unsets it in the login shell, runs
  the launcher and exports the profile's value again. Change them together.
- **Run `python` from the prompt, not from a subshell or a pipeline**: each shell that started
  it holds its busybox while MPY's exec looks for its block. The login hush holds one (order 6)
  and the launcher's `/bin/sh` another, which its exec frees before MPY's allocation; noMMU's
  hush executes busybox again for a subshell or a pipe's builtins ("Text tools and vi"), so
  `( unset X; exec python ... )`, `{ ...; python ...; }`, `echo ... | python` and `python ... |
  grep ...` (the pipe's other stage needs its block beside MPY's) hold blocks MPY could have
  had, and make its exec more likely to fail where the same `python` typed alone runs. In a
  script, run it as a command of its own; to change its environment, `unset`/`export` around
  it (or `VAR=value python ...`), not a subshell. The first form was `MPY_COMMANDS`'
  default-path check until it failed on the emulator (2026-11-16, `test_mpy_command` after the
  second stage and the plain board-script run, the same command passing after `load_linux`).
- **The tests**: `linux_checks.MPY_COMMANDS` (the emulator's `test_mpy_command`, the board's
  `hw_linux.py`), each through the launcher: the version, `MICROPYPATH` and the default path,
  the modules' long names, bc_clone_py's self-test (`ALL BC SELF-TESTS PASSED`, no `[FAIL]` and
  no allocation failure of MPY's exec: `problems`, `MPY_UNWANTED`), scripts the shell's `echo` writes on the card (one
  with arguments, one of them with a space and quotes, one that writes `led5` through the LED
  class, one that grows the heap), then the REPL (`MPY_REPL*`: `python` alone, `1+1`, Ctrl-D
  back to the shell).

## The timer tick

- **An idle shell is ~18% busy** (2026-11-21, the emulator, `load_linux`, sysmon stopped; ~22%
  with liteuart's poll timer, before patch 0006, and ~26% then with init's sysmon): the HZ 100
  tick and what runs on it, ~40k cycles every 10 ms. A PC
  profile shows no hot spot: dozens of functions of 0.3-1.3% each (timekeeping's
  `__timekeeping_advance` and the shadow's `__memcpy`, the timer softirq (liteuart's poll, until
  0006), the hrtimer queues, posix CPU timers, the scheduler's tick and load averages, the interrupt's
  randomness), at a CPI of ~3 in the idle window.
- **The tick stays periodic at HZ 100, and no setting makes it cheap** (the A/B of 2026-11-21 on the
  emulator, one kernel per setting, the same boot and commands each time; the emulator is
  deterministic, two runs gave the same cycles):
  - HZ 100 is the lowest the kernel offers (100/250/300/1000).
  - `NO_HZ_IDLE` made everything slower (the boot +4.9%, a `dd` from the card +5.8%): liteuart
    then polled on a timer (every 2 jiffies: "Things that are not obvious"), so the tick never
    stopped, and nohz's entries and exits came on top. With liteuart on its interrupt (0006) it
    still did: the boot from `load_linux` 345.5M -> 361.0M cycles (+4.5%), a linux-put the same
    (2026-11-21). Other timers stay (sysmon's button every 200 ms, mmc_spi's CMD13 every
    second, led0's heartbeat), and the idle time it might save can't be measured here: the
    emulator's WFI does nothing, so nohz's idle path runs outside kprofile's `IDLE` (below;
    `test_sysmon`'s idle check fails on such a kernel: the idle loop re-enters
    `tick_nohz_idle_stop_tick` and `__get_next_timer_interrupt` at once, 3.7% left in `IDLE`).
    **On the board it stopped the tick and was still slower** (2026-11-22, v0.4.0's bitstream,
    3 boots of each kernel, the same card): the timer's interrupts in an idle shell 100/s ->
    22/s with sysmon, 12/s without, but `[LINUX]` to the prompt 14.4 -> 14.9 s, hw_linux's 88
    boot commands 188.9 -> 202.6 s (+7.3%; the short ones most, `cat`/`ls` +14-24%, the bc self-test
    +5.5%), a 256 KB `dd` +4%, MemFree -48 kB; linux-put/get, the pastes and the reboot the same.
    /proc/stat's idle can't decide it: the periodic tick samples it at the tick (its own time
    counted as idle: ~5% busy on the board against kprofile's ~18% on the emulator), nohz
    measures it. Not taken (the user's decision, 2026-11-22). Not measured but what the numbers
    point to: every wakeup from idle pays nohz's exit (jiffies, the tick restarted, mtimecmp)
    and the next entry its search for the next timer, in 64-bit arithmetic, and a command typed
    with its echo awaited sleeps and wakes dozens of times; the busy tick goes through
    tick_sched's one-shot handler on top. Idle CPU buys nothing here.
  - `HIGH_RES_TIMERS` made the boot 3.3 times as long (the tick through hrtimer emulation).
  - `-O2` instead of `-Os` (`CC_OPTIMIZE_FOR_SIZE`, upstream's nommu defconfig) took the
    idle shell to 19.3% and the boot -21%, commands -11 to -22%, but the kernel's text grew by
    527 KB and MemFree after the boot fell by 504 kB (no order-8 block left): not taken (the
    user's decision, 2026-11-21).
  - `POSIX_TIMERS` off (no `run_posix_cpu_timers` on the tick) would take `setitimer`, which
    init's `alarm` needs; `RANDOMIZE_KSTACK_OFFSET` and `DEBUG_MISC` off changed nothing beyond
    noise. A cheaper tick would need patches to the timekeeping or scheduler core, which this
    tree doesn't carry (its patches are drivers, small changes to the block and file system
    layers, and two to noMMU's mm for exec's blocks: "Kernel patches").
- **No stack protector, no zeroing of local variables** (`# CONFIG_STACKPROTECTOR is not set`,
  `CONFIG_INIT_STACK_NONE=y` in the fragment, since 2026-11-21): every function of the kernel
  paid for them, the tick's too. The boot -8.5%, an exec of busybox -3.4%, a `dd` -2.6%,
  bc_clone_py's self-test -4.5%; the Image 107 KB smaller (3,562,700 B) and MemFree after the
  boot from `load_linux` 2,996 -> 3,104 kB (`6:4 7:1 8:1` -> `6:2 7:2 8:1`; through the second
  stage 3,128 kB, the same blocks: `make test-linux-emu`'s memory table, "Memory budget"). They guard against stack overflows an attacker drives, which this system's one user,
  equivalent to root ("Users and root"), with no network, doesn't have.
- **`sim/emu/kprofile.py` profiles the kernel on the emulator**: the PC sampled every 997 cycles
  (`Soc.run` and `Soc.pc`), named by make linux's `build/linux/System.map` (the kernel has no
  kallsyms; it is linked at 0 and runs at `kprofile.LOAD_ADDR`, the PSRAM's start); a PC outside
  the kernel's text is a process's (`USER`), and the emulator's WFI does nothing, so idle time is
  the idle loop's functions (`IDLE`). `test_linux.py`'s `test_sysmon` profiles its idle window (init's sysmon
  running) on each boot path and `test_record_measurements` prints its busy share and top functions. To
  profile a command: `kprofile.profile(soc, symbols, cycles)` after typing it, or sample with
  `soc.run_until_tx(prompt, kprofile.EVERY, start)` until its prompt. `NO_HZ_IDLE` runs idle
  functions outside `IDLE`, so its busy share reads high: compare such kernels by a workload's
  cycles.

## Speed (2026-11-01, emulator; 2026-11-11, 2026-11-14, 2026-11-15, 2026-11-21 and 2026-11-28, the board)

v0.5.0's candidate (2026-11-28, the board, b246769's CI tree and v0.4.0's `pack.fs`, one run of
`make test-hw-linux-dist`, ~17 min in all): the put of the card's files 535 s (the 3,563,056 B
Image 384 s, ~9.3 KB/s; MPY 50 s), `linux` to `[LINUX]` 14.3 s, `[LINUX]` to the prompt 14.4 s
(the same after the reboot), the bitstream's load to the prompt 29.4 s; MemFree 3,240 kB of
MemTotal 5,136 kB, `6:1 7:3 8:1` (the largest block order 8); the 256 KB `dd` 13.4 s,
bc_clone_py's self-test 25.4 s, MicroPython's first `python -c` 13.5 s; linux-put 707 B/s,
linux-get 2,485 B/s, linux-put-tree of 3 files 9.3 s and again (nothing sent) 3.8 s; the
card's check after the cut 86.4 s; both pastes 8 of 8 lines.

Since patch 0005 (2026-11-21, "The SD card"): `[LINUX]` to the prompt 14.4-14.5 s after a
reboot (28.1 s before, on a card with the clock file, the home and the extracted PYLIB), the
first `ls /mnt/sd/VUX9K` 1.1-1.2 s (3.3 s), memprobe's first exec 1.7-1.8 s, the 256 KB `dd`
14.3-14.6 s (unchanged), `fatcheck -n` of the whole card 117 s (unchanged).

With the SD card (2026-11-14, the board, 1bc6b3b's kernel, a 128 GB SDXC card): `linux` to
`[LINUX]` (the 3.7 MB Image) 14.9 s, `[LINUX]` to the prompt 12.7 s (the emulator: 10.6 s; init
waits for the real card's partition longer), the bitstream's load to the prompt 28.6 s. On the
card: a 256 KB `dd` 15.1 s (the emulator 14.0 s), a write and `sync` 1.4 s, but the first exec
of memprobe from it 9.6 s and the first `ls /mnt/sd/VUX9K` 3.2 s (the emulator 3.3 s and 0.9 s).
patches/0004-mmc-spi-token-search.patch (16 bytes per message while it searches for the data
token, "The SD card") halves a read-heavy command on the emulator's card with read waits, but
on the board it changed little (2026-11-15, 63cd76b, the same card): memprobe's first exec
8.4 s, the first `ls /mnt/sd/VUX9K` 3.4 s, the 256 KB `dd` 14.1 s. That said nothing about
the card's waits, which 0004 can't shorten (it makes each polled byte cheaper; a real card
waits a time, not a number of bytes): the small reads were slow because of their number, vfat
reading each directory's 32 KB cluster ahead, one request a sector (2026-11-21, patch 0005,
"The SD card"). With 0004, the bitstream's load to the prompt 30.3 s (`linux` to `[LINUX]` 14.6 s,
`[LINUX]` to the prompt 14.8 s); each card busybox's first exec 3.1-5.0 s (bbcalc 3.1, bbsort
3.4, bbsed 3.6, bbedit 3.8, bbfiles 4.4, bbawk 4.7, bbgrep 5.0); the two pipes 2.6 s (with `{ }`)
and 1.8 s; vi's screen 1.0 s. `hw_linux.py`'s `[TIME]` lines give these: each command, each of
the card's busyboxes' first exec, vi's sessions.

Older baselines, superseded by the lines above: on the board (`make test-hw-linux-dist`,
1c8d685, three runs): the second stage's `linux` to its `[LINUX]` line (reading the 3.2 MB Image) 13.1 s, `[LINUX]` to busybox's prompt
11.9-12.5 s, the bitstream's load to that prompt 25.7-26.3 s; `uname -a` 0.7 s, `cat
/proc/cpuinfo` 0.9 s. The emulator's cycles predict these within a few percent (12.8 s and
12.0 s). A `put` of the Image takes ~350 s (~9.3 KB/s).


The boot to the prompt is ~224M cycles (12.5 s at 18 MHz; from the second stage's `[LINUX]`
line ~214M, after its ~230M-cycle load), with CPI 9.7, the I cache hitting
92.8% and the D cache 88.4%. A command that executes busybox is 13-15M cycles (~0.8 s). The
measurements are in `test_linux.py`'s output (`make test-linux-emu`). Before the 8-word lines and
the write-back data cache the same boot was ~3.1G cycles (173 s, CPI 25): its lines were one word,
so straight-line code missed every word at 35 cycles, stores each waited 34, and the timer tick's
work took most of the CPU.
