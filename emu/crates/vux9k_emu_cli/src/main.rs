// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! `vux9k-emu`: run the VUX9K emulator.
//!
//! By default the SoC powers up like the board: the boot ROM preloaded from
//! build/firmware/firmware.hex (`--firmware DIR`), so the
//! first stage starts and boots the SD card from `--sd` (a FAT32 image, e.g. from
//! `vux_tool.py mkfat`). `--load`/`--hex` put a program at address 0 instead (over the
//! preload, or alone with `--no-firmware`); `--load FILE --mode riscv|hack` starts an
//! application image in its ISA from the first fetch, where the second stage's `run`
//! starts it (`--load-addr`: RV32 in the PSRAM at 0x8000_0000; Hack at an offset in its
//! instruction segment in the PSRAM, 0 by default).
//!
//! `--linux IMAGE --dtb DTB` starts a noMMU Linux kernel on the real profile: no firmware,
//! the kernel in the PSRAM at 0x8000_0000 and its device tree in the PSRAM's top 64 KB
//! (`Soc::load_linux`). The isa-test profile has no PSRAM, so it refuses `--linux`.
//!
//! The UART is connected to stdout (batch), the terminal (`--stdio`), or a TCP
//! client (`--tcp PORT`, e.g. `vux_tool.py --port socket://localhost:PORT`).
//! Interactive modes run at the board's speed (18 MHz, `--speed`), so the firmware's
//! timeouts behave as on hardware; batch mode runs as fast as it can.
//!
//! What the host sends goes on the RX line at the host's spacing: each read from the
//! socket or the terminal starts no earlier than the previous one's start plus the time
//! between the two reads (`rx_start`), so a run loop that was descheduled doesn't hand
//! the reads that queued up meanwhile to the UART back to back. The bytes of one read go
//! back to back, as from the board's USB bridge when the host is late.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::ExitCode;
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

use vux9k_emu::sdcard::SdCard;
use vux9k_emu::soc::default_load_addr;
use vux9k_emu::{hexfile, Isa, Profile, Soc, Stop};

const USAGE: &str = "\
usage: vux9k-emu [options]

  --profile NAME      memory profile: real (default, the board) or isa-test (riscv-tests)
  --firmware DIR      preload the ROM from DIR/firmware.hex (default build/firmware;
                      none with --linux)
  --no-firmware       start with empty memories
  --load FILE         raw binary into the ROM at address 0
  --mode riscv|hack   with --load: FILE is an application image (hack: big-endian
                      16-bit instructions, as hcc -r writes them), started in that ISA
                      at its load address
  --load-addr ADDR    with --mode: the image's load address, as in its v4 header.
                      riscv: 0 (the ROM; max 16 KB) or the PSRAM (0x80000000..), also
                      the entry; default 0x80000000 on real (where the vux9k Zephyr
                      board links), else 0. hack: the offset in Hack's 64 KB
                      instruction segment (word-aligned; default 0); it starts at 0
  --hex FILE          $readmemh words into the ROM from word 0 (RV32 code)
  --linux IMAGE       start a Linux kernel Image at 0x80000000 on the real profile (implies
                      --no-firmware; needs --dtb)
  --dtb DTB           with --linux: the flattened device tree, put at 0x807f0000 (a1)
  --sd IMAGE          raw SD image (sector n at byte 512 n; vux_tool.py mkfat makes FAT32
                      ones); changes are kept in memory
  --sd-write-back     write the SD image back to IMAGE on exit
  --sdsc              the card is SDSC (byte addressing) instead of SDHC
  --no-card           empty SD socket
  --stdio             UART <-> this terminal (input is sent line by line)
  --tcp PORT          UART <-> one TCP client on localhost:PORT
  --speed X           emulated/real time ratio in interactive modes (default 1, 0 = unlimited);
                      the host's input keeps the gaps between its reads on the RX line
                      (scaled by X, by 1 at 0), each read's bytes back to back
  --cycles N          stop after N clock cycles (default: unlimited, batch 100000000)
  --until TEXT        stop successfully once the UART output contains TEXT
  --trace FILE        write one line per executed instruction to FILE (- = stderr)
";

struct Opts {
    profile: Profile,
    /// --firmware or --no-firmware was given
    firmware_set: bool,
    linux: Option<String>,
    dtb: Option<String>,
    firmware: Option<String>,
    load: Option<String>,
    mode: Option<Isa>,
    load_addr: Option<u32>,
    hex: Option<String>,
    sd: Option<String>,
    sd_write_back: bool,
    sdsc: bool,
    card: bool,
    stdio: bool,
    tcp: Option<u16>,
    speed: f64,
    cycles: Option<u64>,
    until: Option<Vec<u8>>,
    trace: Option<String>,
}

fn parse_args() -> Result<Opts, String> {
    let mut o = Opts {
        profile: Profile::Real,
        firmware_set: false,
        linux: None,
        dtb: None,
        firmware: Some("build/firmware".into()),
        load: None,
        mode: None,
        load_addr: None,
        hex: None,
        sd: None,
        sd_write_back: false,
        sdsc: false,
        card: true,
        stdio: false,
        tcp: None,
        speed: 1.0,
        cycles: None,
        until: None,
        trace: None,
    };
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        let mut val = |name: &str| args.next().ok_or(format!("{name} needs a value"));
        match arg.as_str() {
            "--profile" => {
                o.profile = match val("--profile")?.as_str() {
                    "real" => Profile::Real,
                    "isa-test" => Profile::IsaTest,
                    p => return Err(format!("unknown profile {p:?}")),
                };
            }
            "--firmware" => {
                o.firmware = Some(val("--firmware")?);
                o.firmware_set = true;
            }
            "--no-firmware" => {
                o.firmware = None;
                o.firmware_set = true;
            }
            "--linux" => o.linux = Some(val("--linux")?),
            "--dtb" => o.dtb = Some(val("--dtb")?),
            "--load" => o.load = Some(val("--load")?),
            "--mode" => {
                o.mode = Some(match val("--mode")?.as_str() {
                    "riscv" => Isa::Rv32,
                    "hack" => Isa::Hack,
                    m => return Err(format!("unknown mode {m:?} (riscv or hack)")),
                })
            }
            "--load-addr" => o.load_addr = Some(parse_addr(&val("--load-addr")?)?),
            "--hex" => o.hex = Some(val("--hex")?),
            "--sd" => o.sd = Some(val("--sd")?),
            "--sd-write-back" => o.sd_write_back = true,
            "--sdsc" => o.sdsc = true,
            "--no-card" => o.card = false,
            "--stdio" => o.stdio = true,
            "--tcp" => o.tcp = Some(val("--tcp")?.parse().map_err(|e| format!("--tcp: {e}"))?),
            "--speed" => {
                o.speed = val("--speed")?
                    .parse()
                    .map_err(|e| format!("--speed: {e}"))?
            }
            "--cycles" => {
                o.cycles = Some(
                    val("--cycles")?
                        .parse()
                        .map_err(|e| format!("--cycles: {e}"))?,
                )
            }
            "--until" => {
                let t = val("--until")?;
                if t.is_empty() {
                    return Err("--until needs a non-empty text".into());
                }
                o.until = Some(t.into_bytes())
            }
            "--trace" => o.trace = Some(val("--trace")?),
            "-h" | "--help" => return Err(String::new()),
            a => return Err(format!("unknown argument {a:?}")),
        }
    }
    if o.stdio && o.tcp.is_some() {
        return Err("--stdio and --tcp are exclusive".into());
    }
    if o.mode.is_some() && o.load.is_none() {
        return Err("--mode needs --load".into());
    }
    if o.load_addr.is_some() && o.mode.is_none() {
        return Err("--load-addr needs --mode".into());
    }
    if o.sd_write_back && o.sd.is_none() {
        return Err("--sd-write-back needs --sd".into());
    }
    if o.dtb.is_some() && o.linux.is_none() {
        return Err("--dtb needs --linux".into());
    }
    if o.linux.is_some() {
        if o.dtb.is_none() {
            return Err("--linux needs --dtb".into());
        }
        if o.profile != Profile::Real {
            return Err("--linux runs on --profile real only (isa-test has no PSRAM)".into());
        }
        if o.firmware_set && o.firmware.is_some() {
            return Err("--linux runs without firmware (--firmware)".into());
        }
        if o.load.is_some() || o.hex.is_some() {
            return Err("--linux excludes --load and --hex".into());
        }
        o.firmware = None;
    }
    Ok(o)
}

/// A decimal or 0x-prefixed hexadecimal address.
fn parse_addr(text: &str) -> Result<u32, String> {
    let t = text.replace('_', "");
    match t.strip_prefix("0x").or_else(|| t.strip_prefix("0X")) {
        Some(hex) => u32::from_str_radix(hex, 16),
        None => t.parse(),
    }
    .map_err(|e| format!("--load-addr {text:?}: {e}"))
}

fn read_text(path: &str) -> Result<String, String> {
    std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))
}

fn setup(o: &Opts) -> Result<Soc, String> {
    let mut soc = Soc::new(o.profile);
    if let Some(dir) = &o.firmware {
        soc.load_readmemh(&read_text(&format!("{dir}/firmware.hex"))?)?;
    }
    if let Some(path) = &o.load {
        let bytes = std::fs::read(path).map_err(|e| format!("{path}: {e}"))?;
        match o.mode {
            Some(isa) => {
                let addr = o
                    .load_addr
                    .unwrap_or_else(|| default_load_addr(o.profile, isa));
                soc.load_app_at(&bytes, isa, addr)
                    .map_err(|e| format!("{path}: {e}"))?
            }
            None => soc.load_rom(0, &bytes),
        }
    }
    if let Some(path) = &o.hex {
        soc.load_rom_words(0, &hexfile::parse(&read_text(path)?)?);
    }
    if let (Some(image), Some(dtb)) = (&o.linux, &o.dtb) {
        let read = |p: &String| std::fs::read(p).map_err(|e| format!("{p}: {e}"));
        soc.load_linux(&read(image)?, &read(dtb)?)?;
    }
    if o.card {
        let image = match &o.sd {
            Some(path) => std::fs::read(path).map_err(|e| format!("{path}: {e}"))?,
            None => Vec::new(),
        };
        let mut card = SdCard::new(image);
        card.sdhc = !o.sdsc;
        soc.periph.sd.card = Some(card);
    }
    Ok(soc)
}

/// The SoC clock (soc_pkg::CLK_HZ): board time for the pacing and the host's input.
const CLK_HZ: f64 = 18_000_000.0;

/// Longest gap between two host reads that `rx_start` keeps on the RX line. A longer one
/// matters to no FIFO (32 bytes are 2.8 ms of the line).
const MAX_HOST_GAP: Duration = Duration::from_millis(250);

/// Furthest ahead of the current cycle that `rx_start` puts a read (board time, scaled by
/// `--speed`). Spacing only applies within one drain of the reader's channel, so the lead
/// is at most one drain's host span; this bounds that span after a long stall.
const MAX_LEAD: Duration = Duration::from_secs(1);

/// Bytes from the host side of the UART, with when the read returned them.
enum Input {
    Data(Vec<u8>, Instant),
    Closed,
}

/// Board cycles of `d` at `--speed` (0, unlimited, counts as 1), at most 2^40 (~17 h of
/// board time), so that a huge `--speed` keeps the RX line's cycles far from overflow.
fn cycles_of(d: Duration, speed: f64) -> u64 {
    let scale = if speed > 0.0 { speed } else { 1.0 };
    // `as` saturates (NaN -> 0)
    ((d.as_secs_f64() * CLK_HZ * scale).round() as u64).min(1 << 40)
}

/// The cycle a host read that returned at `at` starts on the RX line, given the previous
/// read of the same drain of the reader's channel (its `Instant` and start cycle; `None`
/// for a drain's first read), the current cycle `now` and `--speed`. The host's gap
/// between the two reads (at most `MAX_HOST_GAP`) is kept after the previous start: a run
/// loop that was late (descheduled while the reader went on reading) places the reads
/// that queued up meanwhile at their host spacing instead of at one cycle, which
/// overflowed the RX FIFO (2026-11-26: a 324 ms stall, 4-6 reads of 16 B at one cycle,
/// 2 B dropped). An emulator already past that point gets `now`. A drain's first read
/// starts at `now`, and no read starts more than `MAX_LEAD` ahead of it, so an emulator
/// slower than its `--speed` does not pile the host's gaps up into a growing lead.
fn rx_start(prev: Option<(Instant, u64)>, at: Instant, now: u64, speed: f64) -> u64 {
    let Some((prev_at, prev_start)) = prev else {
        return now;
    };
    let gap = at.saturating_duration_since(prev_at).min(MAX_HOST_GAP);
    let c = now.max(prev_start.saturating_add(cycles_of(gap, speed)));
    c.min(now.saturating_add(cycles_of(MAX_LEAD, speed)))
}

fn spawn_reader(mut r: impl Read + Send + 'static) -> Receiver<Input> {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let mut buf = [0u8; 4096];
        loop {
            match r.read(&mut buf) {
                Ok(0) | Err(_) => {
                    let _ = tx.send(Input::Closed);
                    return;
                }
                Ok(n) => {
                    let at = Instant::now();
                    if tx.send(Input::Data(buf[..n].to_vec(), at)).is_err() {
                        return;
                    }
                }
            }
        }
    });
    rx
}

fn trace_line(r: &vux9k_emu::Retire) -> String {
    let mut s = format!(
        "{:>10} {} {:08x} {:08x}",
        r.cycle,
        if r.riscv { "rv" } else { "hk" },
        r.pc,
        r.instr
    );
    if let Some(m) = r.trap {
        s += &format!(" trap={m:#x}");
    }
    for (i, v) in r.rd.iter().chain(r.rd2.iter()) {
        s += &format!(" x{i}={v:08x}");
    }
    if let Some((a, d, be)) = r.store {
        s += &format!(" [{a:08x}]={d:08x}/{be:x}");
    }
    if let Some(t) = r.branch_taken {
        s += if t { " taken" } else { " not-taken" };
    }
    s
}

fn main() -> ExitCode {
    let o = match parse_args() {
        Ok(o) => o,
        Err(e) => {
            if !e.is_empty() {
                eprintln!("vux9k-emu: {e}");
            }
            eprint!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    let mut soc = match setup(&o) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("vux9k-emu: {e}");
            return ExitCode::from(1);
        }
    };
    eprintln!("vux9k-emu: profile {}", o.profile.describe());

    // Host side of the UART
    let interactive = o.stdio || o.tcp.is_some();
    let (input, mut output): (Option<Receiver<Input>>, Box<dyn Write>) = if let Some(port) = o.tcp {
        let listener = match TcpListener::bind(("127.0.0.1", port)) {
            Ok(l) => l,
            Err(e) => {
                eprintln!("vux9k-emu: tcp port {port}: {e}");
                return ExitCode::from(1);
            }
        };
        eprintln!("vux9k-emu: waiting for a UART client on socket://localhost:{port}");
        let stream: TcpStream = match listener.accept() {
            Ok((s, _)) => s,
            Err(e) => {
                eprintln!("vux9k-emu: accept: {e}");
                return ExitCode::from(1);
            }
        };
        let _ = stream.set_nodelay(true);
        let reader = stream.try_clone().expect("clone TCP stream");
        (Some(spawn_reader(reader)), Box::new(stream))
    } else if o.stdio {
        (
            Some(spawn_reader(std::io::stdin())),
            Box::new(std::io::stdout()),
        )
    } else {
        (None, Box::new(std::io::stdout()))
    };
    let mut trace: Option<Box<dyn Write>> = match o.trace.as_deref() {
        None => None,
        Some("-") => Some(Box::new(std::io::stderr())),
        Some(p) => match std::fs::File::create(p) {
            Ok(f) => Some(Box::new(std::io::BufWriter::new(f))),
            Err(e) => {
                eprintln!("vux9k-emu: {p}: {e}");
                return ExitCode::from(1);
            }
        },
    };

    let budget = o
        .cycles
        .unwrap_or(if interactive { u64::MAX } else { 100_000_000 });
    let speed = if interactive { o.speed } else { 0.0 };
    // Slices of 1 ms of board time between host I/O and pacing
    const SLICE: u64 = CLK_HZ as u64 / 1000;
    let start = Instant::now();
    let mut sent = 0usize;
    let mut found = false;
    let mut stop = Stop::Budget;
    let mut host_closed = false;
    'run: while soc.cycle < budget {
        if let Some(rx) = &input {
            // This drain's last host read: when it returned, and the cycle it was put on
            // the RX line at
            let mut last_read: Option<(Instant, u64)> = None;
            loop {
                match rx.try_recv() {
                    Ok(Input::Data(d, at)) => {
                        let c = rx_start(last_read, at, soc.cycle, speed);
                        soc.uart_send_from(&d, c);
                        last_read = Some((at, c));
                    }
                    Ok(Input::Closed) | Err(TryRecvError::Disconnected) => {
                        host_closed = true;
                        break;
                    }
                    Err(TryRecvError::Empty) => break,
                }
            }
        }
        let end = soc.cycle.saturating_add(SLICE).min(budget);
        while soc.cycle < end {
            let r = soc.step();
            if let Some(t) = trace.as_mut() {
                let _ = writeln!(t, "{}", trace_line(&r));
            }
            if let Some(code) = soc.tohost {
                stop = Stop::ToHost(code);
                break 'run;
            }
        }
        let got = soc.uart_received();
        if got.len() > sent {
            let new = &got[sent..];
            if output.write_all(new).and_then(|_| output.flush()).is_err() {
                host_closed = true;
            }
            if let Some(needle) = &o.until {
                let from = sent.saturating_sub(needle.len());
                if got[from..].windows(needle.len()).any(|w| w == &needle[..]) {
                    found = true;
                    break;
                }
            }
            sent = got.len();
        }
        // Stop once the host is gone and everything it sent has been received
        if host_closed && soc.cycle >= soc.periph.uart.host_send_done() {
            break;
        }
        if speed > 0.0 {
            let due = Duration::from_secs_f64(soc.cycle as f64 / CLK_HZ / speed);
            if let Some(wait) = due.checked_sub(start.elapsed()) {
                std::thread::sleep(wait);
            }
        }
    }
    if let Some(t) = trace.as_mut() {
        let _ = t.flush();
    }
    let _ = output.flush();

    if o.sd_write_back {
        if let (Some(path), Some(card)) = (&o.sd, &soc.periph.sd.card) {
            if let Err(e) = std::fs::write(path, card.image()) {
                eprintln!("vux9k-emu: writing back {path}: {e}");
                return ExitCode::from(1);
            }
        }
    }
    if let Some(card) = &soc.periph.sd.card {
        for v in &card.violations {
            eprintln!("vux9k-emu: SD protocol violation: {v}");
        }
    }
    eprintln!(
        "vux9k-emu: stopped at cycle {} ({} instructions, pc={:#010x}): {}",
        soc.cycle,
        soc.steps,
        soc.pc,
        match stop {
            Stop::ToHost(v) => format!("tohost {v:#x}"),
            Stop::Budget if found => "--until text received".into(),
            Stop::Budget if host_closed => "host closed the UART".into(),
            Stop::Budget => "cycle budget".into(),
        }
    );
    match stop {
        Stop::ToHost(1) => ExitCode::SUCCESS,
        Stop::ToHost(_) => ExitCode::from(1),
        Stop::Budget if o.until.is_some() && !found => ExitCode::from(1),
        Stop::Budget => ExitCode::SUCCESS,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use vux9k_emu::periph::uart::FRAME;

    const MS: u64 = 18_000;

    fn ms(n: u64) -> Duration {
        Duration::from_millis(n)
    }

    #[test]
    fn first_read_starts_now() {
        assert_eq!(rx_start(None, Instant::now(), 1234, 1.0), 1234);
    }

    #[test]
    fn emulator_ahead_starts_now() {
        let t0 = Instant::now();
        assert_eq!(
            rx_start(Some((t0, 1000)), t0 + ms(80), 10_000_000, 1.0),
            10_000_000
        );
    }

    /// The run loop late by 324 ms, then four reads that returned 80 ms apart drained at
    /// one cycle: they keep their spacing.
    fn late_run_loop(speed: f64) -> Vec<u64> {
        let t0 = Instant::now();
        let now = 5_000_000;
        let mut prev = None;
        let mut starts = Vec::new();
        for i in 0..4 {
            let c = rx_start(prev, t0 + ms(80 * i), now, speed);
            prev = Some((t0 + ms(80 * i), c));
            starts.push(c);
        }
        starts
    }

    #[test]
    fn late_run_loop_keeps_the_host_spacing() {
        let s = late_run_loop(1.0);
        assert_eq!(
            s,
            [
                5_000_000,
                5_000_000 + 80 * MS,
                5_000_000 + 160 * MS,
                5_000_000 + 240 * MS
            ]
        );
    }

    #[test]
    fn speed_scales_the_gap() {
        assert_eq!(late_run_loop(2.0)[1], 5_000_000 + 160 * MS);
        // --speed 0 (unlimited) counts as 1
        assert_eq!(late_run_loop(0.0), late_run_loop(1.0));
    }

    #[test]
    fn a_huge_speed_does_not_overflow() {
        let t0 = Instant::now();
        let now = 100;
        let c = rx_start(Some((t0, now)), t0 + ms(80), now, f64::INFINITY);
        assert!(c >= now && c < u64::MAX / 2);
    }

    /// A drain of many reads 12 ms apart (vuxlink's put) after a long stall: the lead
    /// stops at `MAX_LEAD`.
    #[test]
    fn the_lead_is_bounded() {
        let t0 = Instant::now();
        let now = 1_000_000;
        let mut prev = None;
        let mut last = 0;
        for i in 0..1000u64 {
            let at = t0 + ms(12 * i);
            last = rx_start(prev, at, now, 1.0);
            prev = Some((at, last));
        }
        assert_eq!(last, now + 1000 * MS);
    }

    #[test]
    fn a_long_gap_is_capped() {
        let t0 = Instant::now();
        assert_eq!(rx_start(Some((t0, 0)), t0 + ms(10_000), 100, 1.0), 250 * MS);
    }

    /// The run loop's glue on the SoC's UART: four reads of 16 B drained at one cycle, a
    /// guest that empties the RX FIFO every 20 ms. Placed by `rx_start` nothing drops; at
    /// one cycle (as before) 64 B arrive within 6 ms and 32 drop. `host_send_done` follows
    /// the last start, so the CLI's end condition waits for it.
    fn drops(spaced: bool) -> (u64, u64) {
        let mut soc = Soc::new(Profile::Real);
        let t0 = Instant::now();
        let mut prev = None;
        let mut last = 0;
        for i in 0..4u64 {
            let at = t0 + ms(80 * i);
            let c = if spaced {
                rx_start(prev, at, soc.cycle, 1.0)
            } else {
                soc.cycle
            };
            soc.uart_send_from(&[b'a' + i as u8; 16], c);
            prev = Some((at, c));
            last = c;
        }
        let done = soc.periph.uart.host_send_done();
        assert!(done > last + 15 * FRAME);
        let uart = &mut soc.periph.uart;
        let mut c = 0;
        while c <= done + 20 * MS {
            c += 20 * MS;
            while uart.rx_level(c) > 0 {
                uart.read(0, c);
                c += 1;
            }
        }
        (uart.rx_dropped(c), done)
    }

    #[test]
    fn spaced_reads_fit_a_slow_guest() {
        let (dropped, done) = drops(true);
        assert_eq!(dropped, 0);
        assert!(done > 240 * MS);
        assert_eq!(drops(false).0, 32);
    }
}
