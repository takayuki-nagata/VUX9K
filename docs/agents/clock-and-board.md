---
paths:
  - "soc/board_top.veryl"
  - "soc/soc_pkg.veryl"
  - "scripts/hw_smoke.py"
  - "scripts/test_hardware.py"
  - "tools/vux_tool.py"
  - "tools/70-vux9k-board.rules"
  - "sim/emu/test_board_uart.py"
  - "sim/emu/test_hw_dist.py"
  - "firmware/hw_test/**"
  - "zephyr_workspace/boards/**"
---

# The SoC clock and the board

Read before changing the clock, the PLL, anything timed in ticks, or debugging the board. Index and the rules that apply everywhere: [`AGENTS.md`](../../AGENTS.md).

## The SoC clock: 18 MHz behind a PLL, and a passing STA is not proof

The board's crystal is 27 MHz; the SoC runs at 18 MHz (`soc_pkg::CLK_HZ`) from the rPLL in
`soc/board_top.veryl`, the synthesis top (README, "Clock"). Found 2026-09: the 27 MHz
bitstreams passed nextpnr's STA on every seed (post-route Fmax 33-39 MHz) and failed on
the board on every seed; with the placement and routing held fixed and only the PLL
divider changed, the same placements passed a CPU self-test at 24 MHz and below. GLS and
eqy can't see this (zero-delay models, and both sides of eqy come from Yosys). So:
- **Don't raise the clock on the strength of STA.** `STA_FREQ` (27 MHz, 1.5x) is a
  guard band, not a guarantee; a faster clock needs the same fixed-placement test on the
  board across several seeds. `make timing` then `make hw-smoke` is that test at the
  current clock: `hw_test` on each routed seed with only the block-RAM contents
  replaced (`scripts/hw_smoke.py`; it refuses to patch when the routed netlist doesn't
  hold `firmware.hex` under the known ROM mapping). Run it after RTL changes, before
  flashing a new bitstream. If you change `hw_test`'s tests, take the new checksums
  from the emulator (`sim/emu/test_hw_test.py` prints them on failure).
- **`CLK_HZ` has copies that must change with it**, all but one written out by hand: the emulator (`uart::BIT`, `sdspi::HALF_PERIOD`/`CLK_HZ`, the CLI's `CLK_HZ`: real-time
  pacing and the host's gaps on the RX line), `fw_common::map` (`TICKS_PER_*`, `SD_DIV_INIT`), `fw_drivers` (`timer.rs`: `ms_ticks`'s shifts, which a compile-time
  assert holds to `TICKS_PER_MS`; its delays and `fw_drivers::sdcard`'s 10 us CS delay follow
  `map::TICKS_PER_*`), the first stage's banner, Zephyr
  (`timebase-frequency`/`clock-frequency` in `vux9k-common.dtsi`,
  `SYS_CLOCK_HW_CYCLES_PER_SEC`), the Linux device tree (`linux_workspace/dts/vux9k.dts`:
  `timebase-frequency`, the SD port's `clock-frequency`) and `linux_checks.BOOT_LINES`' CLINT
  line, and the test constants (`tb_soc_top.sv`'s half period,
  `soc_env.py`, `virtual_serial.py`, `lockstep_programs.UART_BIT`, `sim/emu/vux9k.py`,
  `test_sdcard_spi.CLK_DIV_HALF`, `test_sd_transcripts.SLOW_HZ`/`FAST_HZ`, `test_psram_contract.CLK_HZ`,
  the tests' waits for `stage1`'s `AUTOBOOT_MS` window in cycles), and the docs' Python example
  (`check_dist.PY_EXAMPLE`'s `18e6`, docs/APP_DEVELOPMENT.md). The PSRAM controller takes `soc_pkg::CLK_HZ` as a parameter, so
  its cycle counts change with the clock too: `soc_pkg`'s `XMEM_READ_LATENCY`/
  `XMEM_WRITE_LATENCY` and `PSRAM_INIT_CYCLES` (and the assumption that the power-up ends
  inside the POR), with their copies in the wait-state window's row of sync-points.md (the
  emulator's `XMEM_*_LATENCY`, `lockstep_programs.XMEM_WAIT`, `hw_test`'s `xmem_time` and
  `xmem_time_line` checksums, which the line transfers' `XMEM_LINE_*` and `XMEM_FETCH_*` derive from);
  `make sim-psram-contract` fails until they match the controller. The one
  derived copy is the Makefile's `SOC_CLK_HZ` (read from `soc_pkg.veryl`, for the
  controller's unit netlist). `make sim-lockstep` catches an emulator that disagrees with
  the RTL; the rest only shows up as timeouts or wrong tick counts.
- **Simulations bypass the PLL.** RTL tests instantiate `soc_top` and drive it at 18 MHz.
  The GLS netlist is `board_top`'s: `tb_soc_top.sv` wraps it when `sim_runner.py`
  defines `VUX9K_GLS`, and `sim/gowin_cells_sim.veryl`'s `rPLL` passes CLKIN straight
  through with LOCK = 1, so the testbench clock is the SoC clock there too. That model
  declares only the parameters `board_top` sets; setting another one makes GLS fail to
  elaborate until the model declares it.

## Board UART output that stops: check the USB hub before the firmware

The board's USB-UART bridge (BL702, full speed) can lose output because of the host's
USB setup, typically another full-speed device busy on the same USB 2.0 hub (found
2026-10). The loss is deterministic, not random: after a short pass-through, the bridge
keeps the first 128 B, drops the rest, and delivers the 128 B seconds later. A timing
change in the firmware can therefore look exactly like a regression: the (since replaced)
Resident Loader's check pass (`c70d180`) only delayed the demo's output, and `make test-hw`
failed its demo tests until the board had a hub to itself.
- **Before suspecting the SoC or firmware for lost board output, check the USB topology**
  (`lsusb -t`): give the board its own port or hub.
- **Tell device from host with the LEDs**, not the UART: write progress to the GPIO LED
  register (`0x4000_3000`; software writes 1 = lit, the RTL inverts the pins). A
  `putc` that waits on TX-full can't finish with a stopped transmitter, so a program
  that reaches its last LED step has sent every byte.
- Numbered lines of one length, sent with known gaps and read with arrival timestamps,
  show in one run which output the host path drops or delays.

## Board UART output that is noise: ModemManager and the bridge's shared baud rate

The board's USB bridge (BL702 emulating an FT2232) keeps **one** line setting for both of
its interfaces (JTAG if00 and UART if01; measured with usbmon 2026-10): `SET_BAUD`, on
either interface, only stores a rate, and `SET_DATA`, on either, restarts the UART at the
stored rate. Linux's ftdi_sio sends `SET_DATA` before `SET_BAUD` when a port opens, so a
fresh open runs at the rate stored *last*. After each openFPGALoader load the JTAG
interface comes back as a new tty, ModemManager (when running and not told to ignore the
board) opens it at 57600, and the next session on the UART tty reads the board's 115200
output at 57600: about half as many bytes, all noise, reproducibly the same bytes. A second
session is clean, which made it look random. While its probe runs (up to ~20 s after a
load) ModemManager's reopens can switch the rate even in the middle of an open session.
- **`tools/70-vux9k-board.rules`** sets `ID_MM_DEVICE_IGNORE` on the board's ttys; the
  board-test scripts (`test_hardware.py`, `hw_smoke.py`) refuse to run while ModemManager
  could probe the board
  (`vux_tool.modemmanager_hint`), and `vux_tool` warns. The JTAG tty openFPGALoader hands
  back has no udev data for ~20 ms, so the check waits for udev (up to 2 s) before it calls a
  tty unknown: `make test-hw-dist` starts the suite right after its load, and lost that race
  once (2026-10-15).
- `vux_tool.open_port` sets the line format twice after opening
  (`apply_line_settings`), so a stale stored rate never survives into a session; changing
  only the baud rate would not help (`SET_BAUD` alone isn't applied).
- Output the board sent while no host had the port open is handed over at the next open.
  Anything that waits for a verdict must anchor it to the run it started: `hw_smoke.py`
  takes a `RESULT` line only after this boot's `hw_test` banner, and `test_hardware.py`
  checks the first stage's banner only after a soft reset it caused itself.
- Noise with non-ASCII bytes is a host-side rate problem until proven otherwise:
  `vux_tool.garbled_hint` adds that note to the test failures.
