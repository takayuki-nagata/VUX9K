// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! The SoC: CPU (RV32IM + Hack), memories and the data-address decode.
//!
//! Every rule here mirrors a line of the RTL, which is the specification:
//! - CPU FSM, cycle costs, writeback: soc/cpu/unified_cpu.veryl
//! - trap priority and legality: soc/cpu/rv32i_trap_unit.veryl
//! - CSRs: soc/cpu/rv32i_csrs.veryl (crate::csr)
//! - Hack decode: soc/cpu/hack_translator.veryl, next PC: soc/cpu/next_pc_unit.veryl
//! - the ISA: unified_cpu's is_riscv_mode, RV32 from a power-on reset, a soft reset's GPIO
//!   boot mode (else RV32)
//! - address decode and memories: soc/soc_addr_decoder.veryl, soc/soc_rom.veryl,
//!   soc/soc_top.veryl (with Hack's segments in the window); the IsaTest profile follows
//!   sim/tb_hex_runner.veryl.
//! - the wait-state window: soc/soc_xmem_bridge.veryl, the PSRAM controller behind it in
//!   soc/soc_top.veryl (vendor/psram_controller), and the caches in front of it
//!   (soc/soc_icache.veryl, soc/soc_dcache.veryl; crate::cache).
//!
//! - the CLINT at region 2 (crate::periph::clint): soc/timer_core.veryl; MMIO page 1 is
//!   unassigned, as in soc_addr_decoder. Its msip is mip.MSIP (Real; the IsaTest profile, like tb_hex_runner, has none)
//! - the UART's registers (liteuart's layout, crate::periph::uart): soc/uart/uart_regs.veryl,
//!   the same in every profile
//!
//! Except `v03_mmio`, which models the older bitstreams' MMIO for their first stage: with it
//! off (the default) every path below is the RTL's.
//!
//! Timing: `cycle` counts SoC clocks (18 MHz) since reset release. An instruction starts
//! with its FETCH cycle; `Soc::step` executes one instruction and advances `cycle` by
//! its cost (RV: 2, +1 MEM_WAIT for loads/stores, +`MULDIV_WAIT_CYCLES` for RV32M; Hack: 2, +2 (MEM_WAIT, HACK_WB) when the
//! comp reads M, +1 (HACK_WR_D) when it writes both A and D). A trap costs 2 (it is taken
//! in EXECUTE).
//! Window accesses wait on top of that, by the caches' rules (crate::cache): a fetch from
//! the window that misses the instruction cache stays in FETCH `XMEM_FETCH_FILL` cycles
//! more, or `XMEM_FETCH_PROBE` when the data cache first writes back a dirty line holding
//! its word (a hit, none); a window load or store that misses the data cache waits
//! `XMEM_LINE_FILL` cycles more, or `XMEM_LINE_DIRTY` when the victim line is dirty (a
//! hit, none: a store hit makes no bus access), where it is made (RV32: MEM_WAIT; Hack: a
//! load in MEM_WAIT, `M=` in EXECUTE with a comp that doesn't read M, else in HACK_WB after
//! the load, on the line the load just made present: a hit).
//! Every Hack fetch is from the window (its I segment, `HACK_I_BASE`), and Hack's data
//! below 0x6000 is too (its D segment, `HACK_D_BASE`). Nothing in the CPU moves while a
//! fetch waits (it samples the interrupt in its last FETCH cycle), so an instruction
//! fetched with a wait `w` runs exactly like one fetched `w` cycles later: its interrupt
//! sampling, counter reads and MMIO access times all shift by `w`. Its `Retire::cycle`
//! is still the first FETCH cycle, and `Retire::cycles` includes the wait.

use std::collections::HashSet;

use crate::cache::Caches;
use crate::csr::{self, Csrs};
use crate::periph::{self, Periph, SoftReset};
use crate::profile::Profile;

/// riscv-tests' `tohost` (scripts/riscv_tests/link.ld), IsaTest profile only.
pub const TOHOST: u32 = 0xF000_0000;

// The wait-state window, copied from soc/soc_pkg.veryl (keep in sync, see
// docs/agents/sync-points.md): RV32 region XMEM_REGION, the 8 MB PSRAM (XMEM_WORDS words)
// repeating every 8 MB across it (soc_top hides the controller's register space); a
// request accepted in the first FETCH/MEM_WAIT cycle is answered XMEM_*_LATENCY cycles
// later. Neither cache uses a single word: both move whole lines (XMEM_LINE_*,
// XMEM_FETCH_*), which derive from these. The controller's power-up (about 3,610
// cycles after reset) is not modeled: it ends inside soc_top's 32,768-cycle power-on reset,
// before the CPU's first cycle, so no program can see it.
/// RV32 region (`addr[31:28]`) of the window: soc_pkg::RV_REGION_XMEM.
pub const XMEM_REGION: u32 = 0x8;
/// Words in the window: soc_pkg::XMEM_WORDS (8 MB).
pub const XMEM_WORDS: usize = 1 << 21;
/// Cycles of a single read accepted by the controller until its response:
/// soc_pkg::XMEM_READ_LATENCY.
pub const XMEM_READ_LATENCY: u32 = 35;
/// Cycles of a write accepted by the controller until its response:
/// soc_pkg::XMEM_WRITE_LATENCY.
pub const XMEM_WRITE_LATENCY: u32 = 34;
// The caches' line transfers (their headers): one burst of LINE_WORDS words, taken in
// the cycle it is raised; each later word takes 2 cycles more than a single one, a burst
// read's last word comes 3 cycles before R + 2(N-1), and a burst write answers once, in
// W + 2(N-1); sim/unit/test_soc_dcache.py and test_soc_icache.py measure them. The controller
// is ready again R + 2(N-1) after accepting a read: the cycle after the access's replay
// hit, and every next request rises at least a cycle later (a fill's FSM leaves IDLE the
// cycle after its miss), so no request ever waits for it and nothing here models that wait.
const BURST_EXTRA: u32 = 2 * (crate::cache::LINE_WORDS as u32 - 1);
/// Extra cycles of a window load or store that misses the data cache, its victim line
/// invalid or clean: the line's fill, R+14 = 49 (accepted the cycle after the miss, the last
/// word 46 later, a stale cycle, the hit).
pub const XMEM_LINE_FILL: u32 = XMEM_READ_LATENCY + BURST_EXTRA;
/// Extra cycles of a data-cache miss whose victim line is dirty: its write-back (word 0 read
/// the cycle after the miss, accepted the next, its response W+14 later), then the fill,
/// accepted the cycle after that: (W+14)+2+(R+14) = 99.
pub const XMEM_LINE_DIRTY: u32 = XMEM_WRITE_LATENCY + BURST_EXTRA + 2 + XMEM_LINE_FILL;
/// Extra cycles of a window fetch that misses the instruction cache: its line's fill, the
/// same FSM and the same cycles as the data cache's, R+14 = 49.
pub const XMEM_FETCH_FILL: u32 = XMEM_LINE_FILL;
/// Extra cycles of a window fetch that misses the instruction cache while the data cache
/// holds its line dirty: the probe's write-back of the line (the miss's cycle, a cycle
/// reading word 0, accepted the next, its response W+14 later, the hold falling a cycle
/// after), then the fill: (W+14)+3+(R+14) = 100.
pub const XMEM_FETCH_PROBE: u32 = XMEM_WRITE_LATENCY + BURST_EXTRA + 3 + XMEM_FETCH_FILL;
/// The window's first address, where the board's RV32 applications are linked
/// (fw_common::map::XMEM_BASE; the `vux9k` Zephyr board's flash).
pub const XMEM_BASE: u32 = XMEM_REGION << 28;
/// Bytes in the window (8 MB).
pub const XMEM_BYTES: usize = XMEM_WORDS * 4;

// Hack's segments in the window, copied from soc/soc_pkg.veryl (keep in sync, see
// docs/agents/sync-points.md). soc_top joins bits: a Hack fetch of byte address pc reads
// `HACK_I_BASE | pc[15:0]` (two 16-bit instructions a word, the first in the low half), Hack
// data word A (A < 0x6000) is the 32-bit word at `HACK_D_BASE | A[14:0] << 2`.
/// Hack's instruction segment (64 KB): soc_pkg::HACK_I_BASE.
pub const HACK_I_BASE: u32 = 0x8000_0000;
/// Bytes in Hack's instruction segment.
pub const HACK_I_BYTES: usize = 0x1_0000;
/// Hack's data segment (0x6000 words of 32 bits used of its 128 KB): soc_pkg::HACK_D_BASE.
pub const HACK_D_BASE: u32 = 0x8002_0000;

/// The ISA of an application image (a VUX9 header's mode).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Isa {
    Rv32,
    Hack,
}

/// Where `load_linux` puts the device tree: the top 64 KB of the PSRAM, all of which the
/// Linux device tree gives the kernel (linux_workspace/dts/vux9k.dts:
/// the stages' memory is free once the kernel runs; the kernel keeps the device tree's own
/// pages). The second stage's `linux` puts it there too: `fw_common::map::LINUX_DTB_ADDR`
/// is a copy (firmware/fw_common/src/map.rs).
pub const LINUX_DTB_ADDR: u32 = 0x807F_0000;
/// The largest device tree `load_linux` takes.
pub const LINUX_DTB_MAX: usize = 64 * 1024;

/// Cycles an RV32M instruction spends in MULDIV_WAIT after its EXECUTE: rv32m_muldiv's 32
/// steps and its done cycle, the same for every operation and operand.
pub const MULDIV_WAIT_CYCLES: u32 = 33;

/// Where the board starts an application image when no load address is given (the CLI's
/// `--load-addr`, the Python `load_app`): RV32 applications are linked at the PSRAM's
/// start; a Hack image goes to the start of its segment (offset 0). The isa-test profile,
/// which has no PSRAM, loads RV32 at 0.
pub fn default_load_addr(profile: Profile, isa: Isa) -> u32 {
    if profile != Profile::IsaTest && isa == Isa::Rv32 {
        XMEM_BASE
    } else {
        0
    }
}

/// Why `Soc::run` returned.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stop {
    /// The cycle budget ran out.
    Budget,
    /// IsaTest profile: the program stored this value to `TOHOST`.
    ToHost(u32),
}

/// What one executed instruction did (for tracing, lockstep and coverage).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Retire {
    /// Cycle of the instruction's FETCH.
    pub cycle: u64,
    /// True: RV32, false: Hack.
    pub riscv: bool,
    pub pc: u32,
    pub instr: u32,
    /// Register write (index, value); Hack writes A as x1 and D as x2.
    pub rd: Option<(u8, u32)>,
    /// Second register write (Hack AD=/AMD= write D after A).
    pub rd2: Option<(u8, u32)>,
    /// Data store (address, data as driven on the bus, byte enables).
    pub store: Option<(u32, u32, u8)>,
    /// Trap taken instead of executing (mcause).
    pub trap: Option<u32>,
    /// Conditional branch outcome (RV BRANCH, Hack jump with a condition).
    pub branch_taken: Option<bool>,
    /// Clock cycles the instruction took.
    pub cycles: u32,
}

pub struct Soc {
    pub profile: Profile,
    /// Clock cycles since reset release (the FETCH cycle of the next instruction).
    pub cycle: u64,
    /// Register file: RV x0-x31; in Hack mode A is x1 and D is x2 (unified_cpu).
    pub regs: [u32; 32],
    pub pc: u32,
    pub csr: Csrs,
    pub periph: Periph,
    /// true: RV32, false: Hack (unified_cpu's is_riscv_mode).
    pub riscv_mode: bool,
    /// The CPU has RV32M (true, the default). false models the CPU before it (the v0.3.x
    /// bitstreams): misa without M, and the M instructions illegal. Kept across resets.
    pub m_ext: bool,
    /// The v0.3.x bitstreams' MMIO: the TIMER page at MMIO page 1 (mtime +0/+4, mtimecmp
    /// +8/+C: the CLINT's timer at other addresses) in place of the CLINT, region 2 then
    /// unassigned, and the UART's register view before liteuart's (data +0, status +4: bit 0
    /// rx_empty, bit 1 tx_full; MEIP while the RX FIFO holds data; `Uart::legacy_read`).
    /// false, the default, is the RTL; true models those bitstreams (with `m_ext` false,
    /// their CPU), for their first stage and for a newer second stage meeting them
    /// (sim/emu/test_upgrade.py). Kept across resets.
    pub v03_mmio: bool,
    /// The A extension's reservation: the address of the last LR.W, until an SC.W or a trap.
    reservation: Option<u32>,
    /// Instructions executed (retired or trapped), for statistics.
    pub steps: u64,
    /// The boot ROM at 0 (Real: 16 KB, the CPU can't write it); IsaTest: the flat RAM.
    rom: Vec<u32>,
    /// The wait-state window (empty in the IsaTest profile). The RTL's has no initial
    /// contents; here it starts zeroed.
    xmem: Vec<u32>,
    /// The window's caches (which words they hold; window accesses' waits).
    pub caches: Caches,
    rom_mask: u32,
    /// The IsaTest profile: one flat RAM, `TOHOST` (see `rv_read_word`/`rv_write`).
    isa_test: bool,
    /// IsaTest profile: the first value stored to `TOHOST`.
    pub tohost: Option<u32>,
    /// mcycle value set by a CSR write in the current instruction (replaces the count)
    mcycle_written: Option<u64>,
    /// Executed instructions for coverage (`cov_key`), when enabled.
    pub cov: Option<HashSet<u64>>,
}

// ----- RV32I field helpers --------------------------------------------------------
#[inline]
fn rd(i: u32) -> usize {
    ((i >> 7) & 31) as usize
}
#[inline]
fn rs1(i: u32) -> usize {
    ((i >> 15) & 31) as usize
}
#[inline]
fn rs2(i: u32) -> usize {
    ((i >> 20) & 31) as usize
}
#[inline]
fn funct3(i: u32) -> u32 {
    (i >> 12) & 7
}
#[inline]
fn funct7(i: u32) -> u32 {
    i >> 25
}
#[inline]
fn imm_i(i: u32) -> u32 {
    ((i as i32) >> 20) as u32
}
#[inline]
fn imm_s(i: u32) -> u32 {
    ((((i as i32) >> 25) << 5) as u32) | ((i >> 7) & 0x1F)
}
#[inline]
fn imm_b(i: u32) -> u32 {
    (((i as i32) >> 31) << 12) as u32 | ((i << 4) & 0x800) | ((i >> 20) & 0x7E0) | ((i >> 7) & 0x1E)
}
#[inline]
fn imm_u(i: u32) -> u32 {
    i & 0xFFFF_F000
}
#[inline]
fn imm_j(i: u32) -> u32 {
    (((i as i32) >> 31) << 20) as u32 | (i & 0xF_F000) | ((i >> 9) & 0x800) | ((i >> 20) & 0x7FE)
}

const OP_LUI: u32 = 0x37;
const OP_AUIPC: u32 = 0x17;
const OP_JAL: u32 = 0x6F;
const OP_JALR: u32 = 0x67;
const OP_BRANCH: u32 = 0x63;
const OP_LOAD: u32 = 0x03;
const OP_STORE: u32 = 0x23;
const OP_IMM: u32 = 0x13;
const OP_REG: u32 = 0x33;
const OP_FENCE: u32 = 0x0F;
const OP_SYSTEM: u32 = 0x73;
const OP_AMO: u32 = 0x2F;

// The A extension's funct5 (instruction bits 31:27)
const AMO_ADD: u32 = 0x00;
const AMO_SWAP: u32 = 0x01;
const AMO_LR: u32 = 0x02;
const AMO_SC: u32 = 0x03;
const AMO_XOR: u32 = 0x04;
const AMO_OR: u32 = 0x08;
const AMO_AND: u32 = 0x0C;
const AMO_MIN: u32 = 0x10;
const AMO_MAX: u32 = 0x14;
const AMO_MINU: u32 = 0x18;
const AMO_MAXU: u32 = 0x1C;

/// What the CPU implements beyond RV32I and where it runs, for `rv_illegal`.
#[derive(Clone, Copy)]
struct Legal {
    /// RV32M
    m_ext: bool,
    /// The hart is in U-mode now
    user: bool,
    /// mstatus.TW
    tw: bool,
}

/// rv32i_trap_unit's `is_illegal` for an RV32 instruction word (`m_ext`: RV32M is legal),
/// plus, ahead of the RTL, the A extension and U-mode's rules (`Legal`).
fn rv_illegal(i: u32, x: Legal) -> bool {
    let f3 = funct3(i);
    let f7 = funct7(i);
    match i & 0x7F {
        OP_LUI | OP_AUIPC | OP_JAL => false,
        OP_JALR => f3 != 0,
        OP_BRANCH => f3 >> 1 == 1,
        OP_LOAD => f3 == 3 || f3 >> 1 == 3,
        OP_STORE => f3 & 4 != 0 || f3 & 3 == 3,
        OP_IMM => match f3 {
            1 => f7 != 0,
            5 => f7 != 0 && f7 != 0x20,
            _ => false,
        },
        OP_REG => !(f7 == 0 || (x.m_ext && f7 == 1) || (f7 == 0x20 && (f3 == 0 || f3 == 5))),
        OP_AMO => {
            let f5 = i >> 27;
            let known = matches!(
                f5,
                AMO_ADD
                    | AMO_SWAP
                    | AMO_LR
                    | AMO_SC
                    | AMO_XOR
                    | AMO_OR
                    | AMO_AND
                    | AMO_MIN
                    | AMO_MAX
                    | AMO_MINU
                    | AMO_MAXU
            );
            f3 != 2 || !known || (f5 == AMO_LR && rs2(i) != 0)
        }
        OP_FENCE => f3 >> 1 != 0,
        OP_SYSTEM => {
            if f3 == 0 {
                !matches!(i, 0x0000_0073 | 0x0010_0073 | 0x3020_0073 | 0x1050_0073)
                    || (x.user && i == 0x3020_0073) // MRET in U
                    || (x.user && i == 0x1050_0073 && x.tw) // WFI in U under TW
            } else {
                let addr = (i >> 20) as u16;
                let writes = f3 & 3 == 1 || rs1(i) != 0;
                let exists = csr::exists(addr);
                // In U: the M-level CSRs, and the user counters, which mcounteren (0) denies
                let denied =
                    x.user && ((addr >> 8) & 3 == 3 || matches!(addr & 0xF7F, 0xC00..=0xC02));
                f3 == 4 || (csr::read_only(addr) && writes) || !exists || denied
            }
        }
        _ => true,
    }
}

/// An RV32M instruction's rd (funct3: MUL, MULH, MULHSU, MULHU, DIV, DIVU, REM, REMU), the
/// spec's results for division by zero and the signed overflow included.
fn muldiv(f3: u32, a: u32, b: u32) -> u32 {
    let (sa, sb) = (a as i32 as i64, b as i32 as i64);
    match f3 {
        0 => a.wrapping_mul(b),
        1 => ((sa * sb) >> 32) as u32,
        2 => ((sa * b as i64) >> 32) as u32,
        3 => ((a as u64 * b as u64) >> 32) as u32,
        4 | 5 if b == 0 => u32::MAX,
        4 => (a as i32).wrapping_div(b as i32) as u32,
        5 => a / b,
        _ if b == 0 => a,
        6 => (a as i32).wrapping_rem(b as i32) as u32,
        _ => a % b,
    }
}

impl Soc {
    pub fn new(profile: Profile) -> Soc {
        let rom_words = profile.rom_bytes() / 4;
        let mut soc = Soc {
            profile,
            cycle: 0,
            regs: [0; 32],
            pc: 0,
            csr: Csrs::default(),
            periph: Periph::default(),
            riscv_mode: true,
            m_ext: true,
            v03_mmio: false,
            reservation: None,
            steps: 0,
            rom: vec![0; rom_words],
            xmem: vec![0; profile.xmem_bytes() / 4],
            caches: Caches::default(),
            rom_mask: (rom_words - 1) as u32,
            isa_test: profile == Profile::IsaTest,
            tohost: None,
            mcycle_written: None,
            cov: None,
        };
        soc.reset();
        soc
    }

    /// Power-on reset: CPU, peripherals and the window's caches (memories keep their
    /// contents, except the stores the data cache still held in dirty lines, which never
    /// reach the PSRAM; an SD card stays in its socket as it is).
    pub fn reset(&mut self) {
        self.regs = [0; 32];
        self.caches.power_on(&mut self.xmem);
        self.pc = 0;
        self.csr = Csrs::default();
        let card = self.periph.sd.card.take();
        self.periph = Periph::default();
        self.periph.sd.card = card;
        self.riscv_mode = true;
        self.reservation = None;
        self.cycle = 0;
        self.tohost = None;
    }

    /// cpu_soft_rst (GPIO 0xC): the FSM, PC and CSRs reset, the register file and
    /// everything outside the CPU don't; the CPU fetches from 0 once the pulse ends, in the
    /// ISA given in GPIO 0x8, else RV32. (soc_top gives the instruction cache no fetch
    /// during the pulse, so the first one after it hits or misses by its line alone.) The
    /// pulse also clears the UART's EV_ENABLE (uart_regs).
    fn soft_reset(&mut self, sr: SoftReset) {
        self.periph.uart.soft_reset(sr.release - 1);
        self.pc = 0;
        self.csr = Csrs::default();
        self.mcycle_written = None;
        self.reservation = None;
        self.cycle = sr.release;
        self.riscv_mode = sr.mode.unwrap_or(true);
    }

    // ----- memory loading (preload, like $readmemh / the loaders) ------------------

    /// Write `bytes` into the ROM at byte offset `addr` (little-endian words): its contents
    /// as a bitstream would hold them (the CPU can't write it).
    pub fn load_rom(&mut self, addr: u32, bytes: &[u8]) {
        for (n, chunk) in bytes.chunks(4).enumerate() {
            let mut w = [0u8; 4];
            w[..chunk.len()].copy_from_slice(chunk);
            let idx = ((addr / 4) + n as u32) & self.rom_mask;
            self.rom[idx as usize] = u32::from_le_bytes(w);
        }
    }

    /// Start an application image the way a loader that soft-resets into it does, the
    /// CPU in `isa` from the first fetch (the loader's GPIO 0x8 write before its soft
    /// reset). RV32: little-endian words at address 0 (the ROM, in place of the first stage,
    /// up to the ROM's size; on the board that takes a bitstream with it as firmware.hex). Hack: big-endian 16-bit
    /// instructions, two per word with the first in the low half (as vux_tool.py packs
    /// them), at the start of Hack's instruction segment (`load_app_at` with offset 0).
    /// Call it after `reset`, which starts RV32 again.
    pub fn load_app(&mut self, bytes: &[u8], isa: Isa) -> Result<(), String> {
        if isa == Isa::Hack {
            return self.load_hack(bytes, 0);
        }
        let max = self.profile.rom_bytes();
        if bytes.is_empty() || bytes.len() > max {
            return Err(format!(
                "application image of {} bytes: must be 1 to {max} bytes (what fits in the boot ROM)",
                bytes.len()
            ));
        }
        self.load_rom(0, bytes);
        self.riscv_mode = true;
        Ok(())
    }

    /// A Hack image into Hack's instruction segment at byte `offset` (word-aligned, the
    /// image within the segment's 64 KB), the CPU in Hack at 0, as after the second stage's
    /// soft reset into it (a Hack program always starts at 0).
    fn load_hack(&mut self, bytes: &[u8], offset: u32) -> Result<(), String> {
        let offset = offset as usize;
        if bytes.is_empty() || !offset.is_multiple_of(4) || offset + bytes.len() > HACK_I_BYTES {
            return Err(format!(
                "Hack image of {} bytes at offset {offset:#x}: must be 1 byte or more, at a word, within the {HACK_I_BYTES:#x} bytes of the Hack instruction segment",
                bytes.len()
            ));
        }
        if !bytes.len().is_multiple_of(2) {
            return Err(format!(
                "Hack image of {} bytes: 16-bit instructions need an even length",
                bytes.len()
            ));
        }
        if self.xmem.is_empty() {
            return Err("a Hack image needs the PSRAM (profile real)".into());
        }
        let instrs: Vec<u32> = bytes
            .chunks(2)
            .map(|c| u16::from_be_bytes([c[0], c[1]]) as u32)
            .collect();
        let words: Vec<u8> = instrs
            .chunks(2)
            .flat_map(|p| (p[0] | p.get(1).map_or(0, |i| i << 16)).to_le_bytes())
            .collect();
        self.load_xmem(HACK_I_BASE + offset as u32, &words)?;
        self.pc = 0;
        self.riscv_mode = false;
        Ok(())
    }

    /// `load_app` at `addr`: RV32 at 0 is the ROM (`load_app`); an RV32 address in the
    /// wait-state window puts the image there (`load_xmem`) and starts the CPU in RV32 at
    /// `addr`, the way the second stage's `run` jumps to an application in the PSRAM. Hack:
    /// `addr` is the byte offset in Hack's instruction segment (the v4 header's load address
    /// for Hack), and the CPU starts in Hack at 0.
    pub fn load_app_at(&mut self, bytes: &[u8], isa: Isa, addr: u32) -> Result<(), String> {
        if isa == Isa::Hack {
            return self.load_hack(bytes, addr);
        }
        if addr == 0 {
            return self.load_app(bytes, isa);
        }
        if !self.in_xmem(addr) {
            return Err(format!(
                "load address {addr:#010x}: an RV32 application loads at 0, or into the PSRAM at {XMEM_BASE:#010x}"
            ));
        }
        if bytes.is_empty() {
            return Err("application image of 0 bytes".into());
        }
        self.load_xmem(addr, bytes)?;
        self.pc = addr;
        self.riscv_mode = true;
        Ok(())
    }

    /// Write `bytes` into the wait-state window at RV32 address `addr` (word-aligned; little-
    /// endian words, the last one's bytes past the end 0), within its 8 MB. It writes the
    /// PSRAM past the caches (crate::cache): call it before the CPU runs, or the words of
    /// lines the data cache holds differ from the RTL's.
    pub fn load_xmem(&mut self, addr: u32, bytes: &[u8]) -> Result<(), String> {
        let offset = addr.wrapping_sub(XMEM_BASE) as usize;
        if !self.in_xmem(addr) || !addr.is_multiple_of(4) || offset + bytes.len() > XMEM_BYTES {
            return Err(format!(
                "{} bytes at {addr:#010x}: the PSRAM takes word-aligned data within {XMEM_BASE:#010x}..{:#010x}",
                bytes.len(),
                XMEM_BASE as usize + XMEM_BYTES
            ));
        }
        for (n, chunk) in bytes.chunks(4).enumerate() {
            let mut w = [0u8; 4];
            w[..chunk.len()].copy_from_slice(chunk);
            let v = u32::from_le_bytes(w);
            self.xmem[offset / 4 + n] = v;
            self.caches.psram_written(offset / 4 + n, v);
        }
        Ok(())
    }

    /// Start a Linux kernel (the Real profile, no firmware): the kernel's `Image` at
    /// 0x8000_0000 and the flattened device tree `dtb` at `LINUX_DTB_ADDR`, written into the
    /// PSRAM directly; the caches start cold. The CPU starts in RV32 M-mode at 0x8000_0000
    /// with a0 = 0 (the hart id) and a1 = the device tree, as RISC-V boot loaders hand over.
    /// Call it after `reset` (or on a new `Soc`).
    pub fn load_linux(&mut self, image: &[u8], dtb: &[u8]) -> Result<(), String> {
        if self.isa_test {
            return Err("a Linux kernel needs the PSRAM (profile real)".into());
        }
        if dtb.is_empty() || dtb.len() > LINUX_DTB_MAX {
            return Err(format!(
                "device tree of {} bytes: must be 1 to {LINUX_DTB_MAX} bytes",
                dtb.len()
            ));
        }
        let room = (LINUX_DTB_ADDR - XMEM_BASE) as usize;
        if image.is_empty() || image.len() > room {
            return Err(format!(
                "kernel image of {} bytes: must be 1 to {room} bytes (below the device tree at {LINUX_DTB_ADDR:#010x})",
                image.len()
            ));
        }
        self.load_xmem(XMEM_BASE, image)?;
        self.load_xmem(LINUX_DTB_ADDR, dtb)?;
        self.caches = Caches::default();
        self.pc = XMEM_BASE;
        self.riscv_mode = true;
        self.csr.user = false;
        self.regs[10] = 0;
        self.regs[11] = LINUX_DTB_ADDR;
        Ok(())
    }

    /// soc_rom's preload: the ROM from firmware.hex (`$readmemh` text).
    pub fn load_readmemh(&mut self, rom: &str) -> Result<(), String> {
        let words = crate::hexfile::parse(rom)?;
        self.load_rom_words(0, &words);
        Ok(())
    }

    /// Write 32-bit words into the ROM from word index `start`.
    pub fn load_rom_words(&mut self, start: u32, words: &[u32]) {
        for (n, w) in words.iter().enumerate() {
            let idx = (start + n as u32) & self.rom_mask;
            self.rom[idx as usize] = *w;
        }
    }

    /// The ROM word at byte address `addr` (it repeats every 16 KB).
    pub fn rom_word(&self, addr: u32) -> u32 {
        self.rom[((addr >> 2) & self.rom_mask) as usize]
    }

    /// The window word at RV32 address `addr` (it repeats every `XMEM_WORDS` words, 8 MB).
    pub fn xmem_word(&self, addr: u32) -> u32 {
        self.xmem[Self::xmem_index(addr)]
    }

    // ----- fetch and data bus -------------------------------------------------------

    /// The instruction word at `pc` and the cycles its FETCH waits. soc_top fetches
    /// from the window through the instruction cache in RV32 mode at region 8, and in Hack
    /// mode always (its instruction segment); every other fetch reads the ROM, also for
    /// addresses outside it.
    #[inline]
    fn fetch(&mut self, pc: u32) -> (u32, u32) {
        let win = if self.riscv_mode {
            self.in_xmem(pc).then_some(pc)
        } else {
            (!self.xmem.is_empty()).then_some(HACK_I_BASE | (pc & 0xFFFF))
        };
        match win {
            Some(addr) => {
                let idx = Self::xmem_index(addr);
                (self.xmem[idx], self.caches.fetch(idx))
            }
            None => (self.rom[((pc >> 2) & self.rom_mask) as usize], 0),
        }
    }

    /// RV32 addresses served by the wait-state window (soc_addr_decoder's `xmem`).
    #[inline]
    fn in_xmem(&self, addr: u32) -> bool {
        addr >> 28 == XMEM_REGION && !self.xmem.is_empty()
    }

    #[inline]
    fn xmem_index(addr: u32) -> usize {
        (addr >> 2) as usize & (XMEM_WORDS - 1)
    }

    /// The cycles an RV32 load of `addr` waits in MEM_WAIT: a window load's data-cache
    /// access.
    #[inline]
    fn rv_load_wait(&mut self, addr: u32) -> u32 {
        if self.in_xmem(addr) {
            self.caches
                .access(Self::xmem_index(addr), false, &self.xmem)
        } else {
            0
        }
    }

    /// RV32 data read of the 32-bit word containing `addr` (soc_addr_decoder + soc_rom),
    /// by the instruction fetched in cycle `t`.
    fn rv_read_word(&mut self, addr: u32, t: u64) -> u32 {
        if self.isa_test {
            return self.rom[((addr >> 2) & self.rom_mask) as usize];
        }
        match addr >> 28 {
            // The ROM, repeating every 16 KB across region 0
            0 => self.rom[((addr >> 2) & self.rom_mask) as usize],
            // The CLINT (timer_core), sampled in EXECUTE like the registered MMIO pages
            2 if !self.v03_mmio => self.periph.clint.read(addr, &self.periph.timer, t + 1),
            4 => self.mmio_read(addr, t),
            _ if self.in_xmem(addr) => self.xmem[Self::xmem_index(addr)],
            _ => 0,
        }
    }

    /// RV32 data store (in MEM_WAIT, from the third cycle of the instruction fetched in `t`):
    /// `data` is the lane-replicated store data, `be` the byte enables. Returns the cycles
    /// MEM_WAIT waits (a window store's data-cache access).
    fn rv_write(&mut self, addr: u32, data: u32, be: u8, t: u64) -> u32 {
        if self.isa_test {
            if addr == TOHOST && self.tohost.is_none() {
                self.tohost = Some(data);
            }
            if addr >> 18 == 0 {
                let idx = ((addr >> 2) & self.rom_mask) as usize;
                self.rom[idx] = merge_bytes(self.rom[idx], data, be);
            }
            return 0;
        }
        match addr >> 28 {
            2 if !self.v03_mmio => {
                self.periph
                    .clint
                    .write(addr, data, &mut self.periph.timer, t + 2);
                0
            }
            4 => {
                self.mmio_write(addr, data, t + 2);
                0
            }
            _ if self.in_xmem(addr) => {
                let idx = Self::xmem_index(addr);
                let wait = self.caches.access(idx, true, &self.xmem);
                self.xmem[idx] = merge_bytes(self.xmem[idx], data, be);
                wait
            }
            // Region 0 (the ROM) and the unassigned regions take no stores
            _ => 0,
        }
    }

    /// MMIO read by the instruction fetched in cycle `t`. The registered peripherals
    /// (SD, GPIO, `v03_mmio`'s TIMER page) sample in its EXECUTE cycle, t + 1; the UART is
    /// read combinationally in MEM_WAIT, t + 2.
    fn mmio_read(&mut self, addr: u32, t: u64) -> u32 {
        match (addr >> 12) & 0xF {
            periph::PAGE_UART if self.v03_mmio => self.periph.uart.legacy_read(addr, t + 2),
            periph::PAGE_UART => self.periph.uart.read(addr, t + 2),
            periph::PAGE_TIMER if self.v03_mmio => match periph::timer_page_reg(addr) {
                Some(reg) => self.periph.timer.read(reg, t + 1),
                None => 0,
            },
            periph::PAGE_SD => self.periph.sd.read(addr, t + 1),
            periph::PAGE_GPIO => self.periph.gpio.read(addr, t + 1),
            _ => 0,
        }
    }

    /// MMIO write taking effect at the end of cycle `edge`.
    fn mmio_write(&mut self, addr: u32, data: u32, edge: u64) {
        match (addr >> 12) & 0xF {
            periph::PAGE_UART if self.v03_mmio => self.periph.uart.legacy_write(addr, data, edge),
            periph::PAGE_UART => self.periph.uart.write(addr, data, edge),
            periph::PAGE_TIMER if self.v03_mmio => {
                if let Some(reg) = periph::timer_page_reg(addr) {
                    self.periph.timer.write(reg, data, edge)
                }
            }
            periph::PAGE_SD => self.periph.sd.write(addr, data, edge),
            periph::PAGE_GPIO => self.periph.gpio.write(addr, data, edge),
            _ => {}
        }
    }

    /// Hack MMIO addresses (0x6000-0x600F) as RV32 addresses: the UART in the first four
    /// words, word k its register at offset 4k (RXTX, TXFULL, RXEMPTY, EV_STATUS; uart_regs);
    /// GPIO above, its register addr[3:0]. (`v03_mmio`'s UART view takes offset 0 as data and
    /// any other as status, as 0x6000 and 0x6001-0x6003 were.)
    fn hack_mmio(a16: u32) -> u32 {
        if a16 & 0xC == 0 {
            0x4000_0000 | (a16 & 3) << 2
        } else {
            0x4000_3000 | (a16 & 0xF)
        }
    }

    /// The window word of Hack data address `a` (below 0x6000): its D segment.
    #[inline]
    fn hack_data_index(a: u32) -> usize {
        Self::xmem_index(HACK_D_BASE | (a & 0x7FFF) << 2)
    }

    /// Hack data read of the word at address `a` (Hack decode: the D segment below 0x6000,
    /// MMIO at 0x6000-0x600F, nothing above), for the instruction fetched in cycle `t`, and
    /// the cycles its MEM_WAIT waits (its data-cache access).
    fn hack_read(&mut self, a: u32, t: u64) -> (u32, u32) {
        let a16 = a & 0xFFFF;
        if (0x6000..0x6010).contains(&a16) {
            (self.mmio_read(Self::hack_mmio(a16), t), 0)
        } else if a16 < 0x6000 && !self.xmem.is_empty() {
            let idx = Self::hack_data_index(a16);
            (self.xmem[idx], self.caches.access(idx, false, &self.xmem))
        } else {
            (0, 0)
        }
    }

    /// Hack data write, at the end of cycle `edge` for MMIO, and the cycles it waits (a
    /// store to the D segment: the whole word, all byte enables, its data-cache access).
    fn hack_write(&mut self, a: u32, v: u32, edge: u64) -> u32 {
        let a16 = a & 0xFFFF;
        if (0x6000..0x6010).contains(&a16) {
            self.mmio_write(Self::hack_mmio(a16), v, edge);
            0
        } else if a16 < 0x6000 && !self.xmem.is_empty() {
            let idx = Self::hack_data_index(a16);
            let wait = self.caches.access(idx, true, &self.xmem);
            self.xmem[idx] = v;
            wait
        } else {
            0
        }
    }

    // ----- interrupts -----------------------------------------------------------------

    /// The machine external interrupt during cycle `c`: the UART's EV_STATUS & EV_ENABLE
    /// (`v03_mmio`: the RX FIFO holds data).
    #[inline]
    fn meip(&mut self, c: u64) -> bool {
        if self.v03_mmio {
            self.periph.uart.rx_pending(c)
        } else {
            self.periph.uart.irq(c)
        }
    }

    /// Pending interrupt lines (mip) during cycle `c`.
    fn mip_at(&mut self, c: u64) -> u32 {
        let mut mip = 0;
        if self.periph.timer.irq(c) {
            mip |= csr::MIP_MTIP;
        }
        if self.meip(c) {
            mip |= csr::MIP_MEIP;
        }
        if self.periph.clint.msip(c) {
            mip |= csr::MIP_MSIP;
        }
        mip
    }

    fn mip(&mut self) -> u32 {
        self.mip_at(self.cycle)
    }

    /// The interrupt the CPU takes in this FETCH cycle, if any. Only the enabled lines
    /// are looked at: the others can't make one pending.
    #[inline]
    fn sample_interrupt(&mut self) -> Option<u32> {
        let enabled = self.csr.mie;
        if !self.csr.interrupts_on() || enabled == 0 {
            return None;
        }
        let c = self.cycle;
        let mut mip = 0;
        if enabled & csr::MIP_MEIP != 0 && self.meip(c) {
            mip |= csr::MIP_MEIP;
        }
        if enabled & csr::MIP_MSIP != 0 && self.periph.clint.msip(c) {
            mip |= csr::MIP_MSIP;
        }
        if enabled & csr::MIP_MTIP != 0 && self.periph.timer.irq(c) {
            mip |= csr::MIP_MTIP;
        }
        self.csr.pending_interrupt(mip)
    }

    fn mtime(&self) -> u64 {
        self.periph.timer.mtime(self.cycle)
    }

    // ----- execution ------------------------------------------------------------------

    /// Execute one instruction (or take a trap) and return what it did.
    pub fn step(&mut self) -> Retire {
        let pc = self.pc;
        let start = self.cycle;
        let (word, wait) = self.fetch(pc);
        // A waiting FETCH changes nothing until its last cycle: run the instruction as one
        // fetched then (mcycle counts the wait); its cost and Retire::cycle are fixed below
        self.cycle += wait as u64;
        self.csr.mcycle = self.csr.mcycle.wrapping_add(wait as u64);
        let mut r = Retire {
            cycle: start,
            riscv: self.riscv_mode,
            pc,
            ..Retire::default()
        };
        if self.riscv_mode {
            // The interrupt is sampled in FETCH (unified_cpu r_irq)
            let irq = self.sample_interrupt();
            self.step_rv(word, irq, &mut r);
        } else {
            self.step_hack(word, &mut r);
        }
        // mcycle counts every clock; a CSR write to it sets the value the next
        // instruction sees instead (rv32i_csrs suppresses that cycle's increment)
        match self.mcycle_written.take() {
            Some(v) => self.csr.mcycle = v,
            None => self.csr.mcycle = self.csr.mcycle.wrapping_add(r.cycles as u64),
        }
        self.cycle += r.cycles as u64;
        r.cycles += wait;
        self.steps += 1;
        if let Some(cov) = self.cov.as_mut() {
            cov.insert(cov_key(r.riscv, r.pc, r.instr));
        }
        if let Some(sr) = self.periph.gpio.take_soft_reset() {
            self.soft_reset(sr);
        }
        r
    }

    fn write_rd(&mut self, rd: usize, v: u32, r: &mut Retire) {
        if rd != 0 {
            self.regs[rd] = v;
            r.rd = Some((rd as u8, v));
        }
    }

    fn take_trap(&mut self, cause: u32, tval: u32, r: &mut Retire) {
        self.csr.enter_trap(self.pc, cause, tval);
        self.reservation = None;
        self.pc = self.csr.mtvec;
        r.trap = Some(cause);
        r.cycles = 2;
    }

    fn step_rv(&mut self, i: u32, irq: Option<u32>, r: &mut Retire) {
        r.instr = i;
        let pc = self.pc;
        let op = i & 0x7F;
        let f3 = funct3(i);

        // Exceptions in rv32i_trap_unit's priority order: interrupt, illegal instruction,
        // then per opcode a misaligned target, ECALL/EBREAK, a misaligned load/store
        if let Some(cause) = irq {
            return self.take_trap(cause, 0, r);
        }
        let legal = Legal {
            m_ext: self.m_ext,
            tw: self.csr.mstatus & csr::MSTATUS_TW != 0,
            user: self.csr.user,
        };
        if rv_illegal(i, legal) {
            return self.take_trap(2, i, r);
        }
        let x1 = self.regs[rs1(i)];
        let mut next = pc.wrapping_add(4);
        r.cycles = 2;
        let mut retired = true;
        match op {
            OP_REG if funct7(i) == 1 => {
                // RV32M (rv32m_muldiv): rd is written in MULDIV_WAIT's last cycle
                r.cycles = 2 + MULDIV_WAIT_CYCLES;
                let v = muldiv(f3, x1, self.regs[rs2(i)]);
                self.write_rd(rd(i), v, r);
            }
            OP_IMM | OP_REG => {
                let b = if op == OP_IMM {
                    imm_i(i)
                } else {
                    self.regs[rs2(i)]
                };
                let sub = op == OP_REG && funct7(i) == 0x20;
                let sh = b & 31;
                let v = match f3 {
                    0 => {
                        if sub {
                            x1.wrapping_sub(b)
                        } else {
                            x1.wrapping_add(b)
                        }
                    }
                    1 => x1 << sh,
                    2 => ((x1 as i32) < (b as i32)) as u32,
                    3 => (x1 < b) as u32,
                    4 => x1 ^ b,
                    5 => {
                        if funct7(i) & 0x20 != 0 {
                            ((x1 as i32) >> sh) as u32
                        } else {
                            x1 >> sh
                        }
                    }
                    6 => x1 | b,
                    _ => x1 & b,
                };
                self.write_rd(rd(i), v, r);
            }
            OP_LUI => self.write_rd(rd(i), imm_u(i), r),
            OP_AUIPC => self.write_rd(rd(i), pc.wrapping_add(imm_u(i)), r),
            OP_JAL => {
                let target = pc.wrapping_add(imm_j(i));
                if target & 2 != 0 {
                    return self.take_trap(0, target, r);
                }
                self.write_rd(rd(i), pc.wrapping_add(4), r);
                next = target;
            }
            OP_JALR => {
                let target = x1.wrapping_add(imm_i(i)) & !1;
                if target & 2 != 0 {
                    return self.take_trap(0, target, r);
                }
                self.write_rd(rd(i), pc.wrapping_add(4), r);
                next = target;
            }
            OP_BRANCH => {
                let x2 = self.regs[rs2(i)];
                let take = match f3 {
                    0 => x1 == x2,
                    1 => x1 != x2,
                    4 => (x1 as i32) < (x2 as i32),
                    5 => (x1 as i32) >= (x2 as i32),
                    6 => x1 < x2,
                    _ => x1 >= x2, // 7; 2 and 3 are illegal
                };
                if take {
                    let target = pc.wrapping_add(imm_b(i));
                    if target & 2 != 0 {
                        return self.take_trap(0, target, r);
                    }
                    next = target;
                }
                r.branch_taken = Some(take);
            }
            OP_LOAD => {
                let addr = x1.wrapping_add(imm_i(i));
                if misaligned(addr, f3) {
                    return self.take_trap(4, addr, r);
                }
                r.cycles = 3 + self.rv_load_wait(addr);
                let word = self.rv_read_word(addr, self.cycle);
                let sh = (addr & 3) * 8;
                let v = match f3 {
                    0 => ((word >> sh) as u8 as i8) as i32 as u32,
                    4 => (word >> sh) & 0xFF,
                    1 => ((word >> (sh & 16)) as u16 as i16) as i32 as u32,
                    5 => (word >> (sh & 16)) & 0xFFFF,
                    _ => word,
                };
                self.write_rd(rd(i), v, r);
            }
            OP_STORE => {
                let addr = x1.wrapping_add(imm_s(i));
                if misaligned(addr, f3) {
                    return self.take_trap(6, addr, r);
                }
                let x2 = self.regs[rs2(i)];
                let lane = addr & 3;
                let (data, be) = match f3 {
                    0 => ((x2 & 0xFF) * 0x0101_0101, 1u8 << lane),
                    1 => (
                        (x2 & 0xFFFF) * 0x0001_0001,
                        if lane & 2 == 0 { 0b0011 } else { 0b1100 },
                    ),
                    _ => (x2, 0b1111),
                };
                r.cycles = 3 + self.rv_write(addr, data, be, self.cycle);
                r.store = Some((addr, data, be));
            }
            OP_AMO => {
                if let Some(cause) = self.exec_amo(i, r) {
                    return self.take_trap(cause, x1, r);
                }
            }
            OP_FENCE => {} // FENCE / FENCE.I: no-ops
            OP_SYSTEM => {
                if f3 == 0 {
                    match i {
                        // ECALL: from M 11, from U 8
                        0x0000_0073 => {
                            return self.take_trap(if self.csr.user { 8 } else { 11 }, 0, r)
                        }
                        0x0010_0073 => return self.take_trap(3, pc, r), // EBREAK
                        0x3020_0073 => {
                            self.csr.mret();
                            next = self.csr.mepc;
                        }
                        _ => {} // WFI: no-op
                    }
                } else {
                    retired = self.exec_csr(i, r);
                }
            }
            _ => unreachable!("rv_illegal() rejects every other opcode"),
        }
        if retired {
            self.csr.minstret = self.csr.minstret.wrapping_add(1);
        }
        self.pc = next;
    }

    /// CSRRW/S/C[I]. Returns false when the instruction wrote minstret (the write
    /// replaces its own increment); an mcycle write sets `mcycle_written`.
    fn exec_csr(&mut self, i: u32, r: &mut Retire) -> bool {
        let addr = (i >> 20) as u16;
        let f3 = funct3(i);
        // The instruction reads the counters in its EXECUTE cycle, one after FETCH
        let mut at_execute = self.csr.clone();
        at_execute.mcycle = at_execute.mcycle.wrapping_add(1);
        let mut old = at_execute.read(addr, self.mip(), self.mtime().wrapping_add(1));
        if addr == csr::MISA && !self.m_ext {
            old &= !csr::MISA_M;
        }
        let src = if f3 & 4 != 0 {
            rs1(i) as u32
        } else {
            self.regs[rs1(i)]
        };
        let writes = f3 & 3 == 1 || rs1(i) != 0;
        let mut counts = true;
        if writes {
            let value = match f3 & 3 {
                1 => src,
                2 => old | src,
                _ => old & !src,
            };
            match addr {
                csr::MCYCLE | csr::MCYCLEH => {
                    // The other half keeps its EXECUTE-cycle value
                    at_execute.write(addr, value);
                    self.mcycle_written = Some(at_execute.mcycle);
                }
                csr::MINSTRET | csr::MINSTRETH => {
                    self.csr.write(addr, value);
                    counts = false;
                }
                csr::MSTATUS => {
                    self.csr.write(addr, value);
                    self.csr.write_mpp(value);
                }
                _ => self.csr.write(addr, value),
            }
        }
        self.write_rd(rd(i), old, r);
        counts
    }

    /// An A-extension instruction (rs1 is the address): LR.W, SC.W or an AMO*.W.
    /// Returns the cause of the trap a misaligned address takes instead (LR: 4, SC/AMO: 6;
    /// mtval is the address). The memory goes through the data path of LW/SW (the ROM, the
    /// window with its caches, MMIO, the IsaTest RAM), so its waits and the caches' state
    /// are as for a load followed by a store. aq/rl are ignored (one hart, in order).
    ///
    /// Cycle cost (unified_cpu): LR a load's (3 + its data-cache wait), SC a store's (3 + its
    /// wait), or 2 when it fails (it ends in EXECUTE), an AMO 5 + both waits (FETCH, EXECUTE,
    /// the load, AMO_CALC, the store, which hits the line the load made present).
    fn exec_amo(&mut self, i: u32, r: &mut Retire) -> Option<u32> {
        let f5 = i >> 27;
        let addr = self.regs[rs1(i)];
        if addr & 3 != 0 {
            return Some(if f5 == AMO_LR { 4 } else { 6 });
        }
        let src = self.regs[rs2(i)];
        let t = self.cycle;
        if f5 == AMO_SC {
            let ok = self.reservation.take() == Some(addr);
            r.cycles = 2;
            if ok {
                r.cycles = 3 + self.rv_write(addr, src, 0b1111, t);
                r.store = Some((addr, src, 0b1111));
            }
            self.write_rd(rd(i), !ok as u32, r);
            return None;
        }
        let read_wait = self.rv_load_wait(addr);
        let old = self.rv_read_word(addr, t);
        r.cycles = 3 + read_wait;
        if f5 == AMO_LR {
            self.reservation = Some(addr);
            self.write_rd(rd(i), old, r);
            return None;
        }
        let new = match f5 {
            AMO_SWAP => src,
            AMO_ADD => old.wrapping_add(src),
            AMO_XOR => old ^ src,
            AMO_AND => old & src,
            AMO_OR => old | src,
            AMO_MIN => (old as i32).min(src as i32) as u32,
            AMO_MAX => (old as i32).max(src as i32) as u32,
            AMO_MINU => old.min(src),
            _ => old.max(src), // AMO_MAXU; rv_illegal rejects the other funct5
        };
        // The store's cycle, after AMO_CALC
        let write_wait = self.rv_write(addr, new, 0b1111, t + r.cycles as u64);
        r.cycles += 2 + write_wait;
        r.store = Some((addr, new, 0b1111));
        self.write_rd(rd(i), old, r);
        None
    }

    fn step_hack(&mut self, word: u32, r: &mut Retire) {
        let pc = self.pc;
        let ins = if pc & 2 != 0 {
            word >> 16
        } else {
            word & 0xFFFF
        };
        r.instr = ins;
        let a = self.regs[1];
        let d = self.regs[2];
        let mut next = pc.wrapping_add(2);
        if ins & 0x8000 == 0 {
            // A-instruction
            self.regs[1] = ins & 0x7FFF;
            r.rd = Some((1, ins & 0x7FFF));
            r.cycles = 2;
        } else {
            let a_bit = ins & 0x1000 != 0;
            let comp = (ins >> 6) & 0x3F;
            let dest = (ins >> 3) & 7;
            let jump = ins & 7;
            // comps that never read M (hack_translator forces use_mem = 0)
            let uses_y = !matches!(comp, 0b001101 | 0b001111 | 0b011111 | 0b001110);
            let use_mem = a_bit && uses_y;
            let t = self.cycle;
            // FETCH t, EXECUTE t + 1; a comp reading M: MEM_WAIT from t + 2 (+ its wait),
            // then HACK_WB
            let (y, read_wait) = if use_mem {
                self.hack_read(a, t)
            } else {
                (a, 0)
            };
            let out = match comp {
                0b101010 => 0,
                0b111111 => 1,
                0b111010 => 0xFFFF_FFFF,
                0b001100 => d,
                0b110000 => y,
                0b001101 => !d,
                0b110001 => !y,
                0b001111 => 0u32.wrapping_sub(d),
                0b110011 => 0u32.wrapping_sub(y),
                0b011111 => d.wrapping_add(1),
                0b110111 => y.wrapping_add(1),
                0b001110 => d.wrapping_sub(1),
                0b110010 => y.wrapping_sub(1),
                0b000010 => d.wrapping_add(y),
                0b010011 => d.wrapping_sub(y),
                0b000111 => y.wrapping_sub(d),
                0b000000 => d & y,
                0b010101 => d | y,
                0b000101 => d ^ y,
                _ => d.wrapping_add(y), // hack_translator default: ADD D, Y
            };
            let mut write_wait = 0;
            if dest & 1 != 0 {
                // M is written in EXECUTE, or in HACK_WB when the comp read M; the CPU's bus
                // shows A (soc_top maps it into the D segment)
                let edge = if use_mem {
                    t + 3 + read_wait as u64
                } else {
                    t + 1
                };
                write_wait = self.hack_write(a, out, edge);
                r.store = Some((a, out, 0b1111));
            }
            if dest & 4 != 0 {
                self.regs[1] = out;
                r.rd = Some((1, out));
            }
            if dest & 2 != 0 {
                self.regs[2] = out;
                if dest & 4 != 0 {
                    r.rd2 = Some((2, out));
                } else {
                    r.rd = Some((2, out));
                }
            }
            let c16 = out & 0xFFFF;
            let zero = c16 == 0;
            let neg = c16 & 0x8000 != 0;
            let take = match jump {
                1 => !zero && !neg,
                2 => zero,
                3 => !neg,
                4 => neg,
                5 => !zero,
                6 => neg || zero,
                7 => true,
                _ => false,
            };
            if jump != 0 {
                if jump != 7 {
                    r.branch_taken = Some(take);
                }
                if take {
                    next = a << 1;
                }
            }
            r.cycles = 2
                + if use_mem { 2 + read_wait } else { 0 }
                + write_wait
                + if dest & 6 == 6 { 1 } else { 0 };
        }
        self.pc = next;
    }

    /// Run until `max_cycles` more clock cycles have elapsed or the program stops.
    /// The host sends `bytes` to the UART, starting now (back to back after anything
    /// still being sent).
    pub fn uart_send(&mut self, bytes: &[u8]) {
        self.uart_send_from(bytes, self.cycle);
    }

    /// The host sends `bytes` to the UART, starting no earlier than cycle `c` (now, if `c`
    /// has passed; back to back after anything still being sent). The CLI's run loop puts
    /// a read from its socket on the line at the host's spacing this way.
    pub fn uart_send_from(&mut self, bytes: &[u8], c: u64) {
        self.periph.uart.host_send(bytes, c.max(self.cycle), false);
    }

    /// UART output the host has completely received so far.
    pub fn uart_received(&mut self) -> &[u8] {
        let uart = &mut self.periph.uart;
        uart.advance(self.cycle);
        let n = uart.tx_complete_by(self.cycle);
        &uart.tx_bytes()[..n]
    }

    /// Run until the host has received `needle` in the UART output at or after byte
    /// `from`, for at most `max_cycles`. Returns the output index just past it.
    pub fn run_until_tx(&mut self, needle: &[u8], from: usize, max_cycles: u64) -> Option<usize> {
        let end = self.cycle.saturating_add(max_cycles);
        let mut searched = from;
        // The received output can't grow before this cycle, so it isn't looked at
        let mut next_check = 0;
        loop {
            if self.cycle >= next_check {
                let c = self.cycle;
                let got = self.uart_received();
                let n = got.len();
                if n > searched {
                    let start = searched.saturating_sub(needle.len()).max(from);
                    if let Some(p) = got[start..]
                        .windows(needle.len().max(1))
                        .position(|w| w == needle)
                    {
                        return Some(start + p + needle.len());
                    }
                    searched = n;
                }
                next_check = self.periph.uart.next_tx_complete(n, c);
            }
            if self.cycle >= end {
                return None;
            }
            self.step();
        }
    }

    pub fn run(&mut self, max_cycles: u64) -> Stop {
        let end = self.cycle.saturating_add(max_cycles);
        let mut stop = Stop::Budget;
        while self.cycle < end {
            self.step();
            if let Some(code) = self.tohost {
                stop = Stop::ToHost(code);
                break;
            }
        }
        // The UART catches up lazily (only the CPU's accesses and the interrupt check move
        // it); bring it up to now so that its log is current when this returns
        self.periph.uart.advance(self.cycle);
        stop
    }
}

/// A load/store address that isn't aligned to its size (funct3[1:0]: byte, half, word).
#[inline]
fn misaligned(addr: u32, f3: u32) -> bool {
    match f3 & 3 {
        1 => addr & 1 != 0,
        2 => addr & 3 != 0,
        _ => false,
    }
}

#[inline]
fn merge_bytes(old: u32, data: u32, be: u8) -> u32 {
    let mut mask = 0u32;
    for b in 0..4 {
        if be & (1 << b) != 0 {
            mask |= 0xFF << (8 * b);
        }
    }
    (old & !mask) | (data & mask)
}

/// Coverage key of an executed instruction: bits 63-33 the PC, bit 32 the ISA
/// (1 = RV32), bits 31-0 the instruction word (Hack: 16 bits). The word is part of
/// the key so that code later loaded over the same addresses stays apart.
pub fn cov_key(riscv: bool, pc: u32, instr: u32) -> u64 {
    ((pc as u64) << 33) | ((riscv as u64) << 32) | instr as u64
}
