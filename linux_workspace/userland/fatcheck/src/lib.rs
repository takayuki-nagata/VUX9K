// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! fatcheck: the SD card's FAT32 check on Linux (docs/agents/linux.md, "The SD card"), which
//! init runs at boot when the card was not cleanly unmounted:
//!
//! ```text
//! fatcheck [-n] DEVICE
//! ```
//!
//! DEVICE is the whole card (`/dev/mmcblk0`: the check reads its MBR and checks the first
//! partition). The check is the firmware's, `fw_common::fat::check`: the FAT streamed in
//! [`CHUNK_BYTES`] reads, the clusters marked in a [`BITMAP_BYTES`] window, and its repairs
//! (lost clusters freed, FSInfo's free count, the dirty bit cleared) unless `-n`. The first line
//! is the FAT's size ([`READING`]: its reads take most of the time), then each finding is a
//! line (`fatcheck: ...`, the first `check::MAX_LINES`), the last line the outcome, and
//! the exit status [`EXIT_CLEAN`], [`EXIT_REPAIRED`], [`EXIT_PROBLEMS`] or [`EXIT_ERROR`].
//!
//! This crate is the logic; the system calls (open, pread, pwrite, fsync, write) are main.c's
//! (uClibc has no Rust target), reached through [`Disk`] and a line callback; host tests drive
//! it with an image in memory. No `core::fmt`, as in sysmon.
#![cfg_attr(not(test), no_std)]

use fw_common::fat::check::{self, Finding, Kind, Outcome, Report};
use fw_common::fat::{BlockDevice, FatError, Volume, SECTOR};
use fw_common::fmt::Sink;

/// The FAT's reads (half of it for each copy, as `check::run` splits it).
pub const CHUNK_BYTES: usize = 8192;
/// A window of clusters, a bit each: 524,288 clusters, a 16 GB card's with 32 KB clusters
/// in one pass. Static, like the chunk: FLAT's stack is fixed and small.
pub const BITMAP_BYTES: usize = 64 * 1024;

pub const EXIT_CLEAN: i32 = 0;
pub const EXIT_REPAIRED: i32 = 1;
pub const EXIT_PROBLEMS: i32 = 2;
pub const EXIT_ERROR: i32 = 3;

pub const USAGE: &[u8] = b"usage: fatcheck [-n] DEVICE";
/// main.c's vux9k_open for a device in use (EBUSY of a repair's exclusive open: mounted).
pub const OPEN_BUSY: i32 = -2;
const PREFIX: &str = "fatcheck: ";
/// The first line when the volume mounts: `fatcheck: reading N KB of FAT`, every copy's.
pub const READING: &str = "reading ";

/// The card's block device: whole reads and writes at a byte offset, and a flush.
pub trait Disk {
    /// buf.len() bytes from byte off on; false unless all of them came.
    fn pread(&mut self, off: u64, buf: &mut [u8]) -> bool;
    fn pwrite(&mut self, off: u64, buf: &[u8]) -> bool;
    /// What was written, on the card.
    fn sync(&mut self) -> bool;
}

/// The disk as fw_common's sectors.
pub struct Card<'a, D: Disk>(pub &'a mut D);

fn offset(lba: u32) -> u64 {
    lba as u64 * SECTOR as u64
}

impl<D: Disk> BlockDevice for Card<'_, D> {
    fn read(&mut self, lba: u32, buf: &mut [u8; SECTOR]) -> bool {
        self.0.pread(offset(lba), buf)
    }

    fn write(&mut self, lba: u32, buf: &[u8; SECTOR]) -> bool {
        self.0.pwrite(offset(lba), buf)
    }

    /// One read for all of them (the FAT's chunks: a system call and a request to the card
    /// instead of one per sector); after a failure, sector by sector to the one that fails.
    fn read_sectors(&mut self, lba: u32, dst: &mut [u8]) -> usize {
        let n = dst.len() / SECTOR;
        let dst = &mut dst[..n * SECTOR];
        if self.0.pread(offset(lba), dst) {
            return n;
        }
        let mut done = 0;
        for chunk in dst.chunks_exact_mut(SECTOR) {
            if !self.0.pread(offset(lba + done as u32), chunk) {
                break;
            }
            done += 1;
        }
        done
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Args<'a> {
    pub repair: bool,
    pub device: &'a [u8],
}

/// `[-n] DEVICE`, nothing else.
pub fn parse_args<'a>(mut args: impl Iterator<Item = &'a [u8]>) -> Option<Args<'a>> {
    let mut first = args.next()?;
    let repair = first != b"-n";
    if !repair {
        first = args.next()?;
    }
    if first.is_empty() || first[0] == b'-' || args.next().is_some() {
        return None;
    }
    Some(Args {
        repair,
        device: first,
    })
}

/// One line of output, `fatcheck: ` first, cut at LINE_MAX bytes.
pub const LINE_MAX: usize = 120;

pub struct Line {
    buf: [u8; LINE_MAX],
    len: usize,
}

impl Line {
    pub fn new() -> Line {
        let mut l = Line {
            buf: [0; LINE_MAX],
            len: 0,
        };
        l.put_str(PREFIX);
        l
    }

    pub fn as_bytes(&self) -> &[u8] {
        &self.buf[..self.len]
    }
}

impl Default for Line {
    fn default() -> Line {
        Line::new()
    }
}

impl Sink for Line {
    fn put(&mut self, b: u8) {
        if self.len < LINE_MAX {
            self.buf[self.len] = b;
            self.len += 1;
        }
    }
}

fn put_error(l: &mut Line, e: FatError) {
    match e {
        FatError::Io(sector) => {
            l.put_str("I/O error at sector ");
            l.put_dec(sector);
        }
        FatError::NoSignature => l.put_str("no 55AA signature (MBR or boot sector)"),
        FatError::NoPartition => l.put_str("no partition"),
        FatError::NotFat32 => l.put_str("not FAT32"),
        FatError::BadBpb => l.put_str("BPB out of range"),
        _ => l.put_str("FAT error"),
    }
}

/// `, free clusters F of C`, and the dirty bit as the check left it.
fn put_state(l: &mut Line, r: &Report, repair: bool) {
    l.put_str(", free clusters ");
    l.put_dec(r.free);
    l.put_str(" of ");
    l.put_dec(r.clusters);
    if r.dirty {
        l.put_str(if repair {
            ", dirty bit cleared"
        } else {
            ", dirty bit set"
        });
    }
}

/// The outcome's line when the device didn't open (`opened`: vux9k_open's negative result).
pub fn open_failed(device: &[u8], opened: i32) -> Line {
    let mut l = Line::new();
    l.put_str("error: ");
    device.iter().for_each(|&b| l.put(b));
    l.put_str(if opened == OPEN_BUSY {
        " is in use (mounted?), not checked"
    } else {
        ": cannot open"
    });
    l
}

/// The FAT's size, the first line: reading it is most of the check's time, minutes for a
/// large card's (docs/agents/linux.md, "The SD card"). Nothing for a volume that doesn't mount
/// (the outcome's error). Not inlined: its Volume (two sectors' buffers) leaves the fixed stack
/// before the check's own.
#[inline(never)]
fn say_fat_size<D: Disk>(disk: &mut D, say: &mut dyn FnMut(&[u8])) {
    if let Ok(vol) = Volume::mount(Card(disk)) {
        let mut l = Line::new();
        l.put_str(READING);
        l.put_dec(vol.fat_bytes().div_ceil(1024) as u32);
        l.put_str(" KB of FAT");
        say(l.as_bytes());
    }
}

/// The check of the card on disk (repair: unless `-n`), its lines through say; the exit
/// status. The repairs' writes are flushed (fsync) before the outcome's line: a status of
/// clean or repaired means they are on the card.
pub fn check<D: Disk>(
    disk: &mut D,
    repair: bool,
    chunk: &mut [u8],
    bitmap: &mut [u8],
    say: &mut dyn FnMut(&[u8]),
) -> i32 {
    say_fat_size(disk, say);
    let mut shown = 0u32;
    let (report, card) = check::run(Card(disk), repair, chunk, bitmap, &mut |f: &Finding| {
        let mut l = Line::new();
        f.put(&mut l);
        say(l.as_bytes());
        shown += 1;
    });
    // The card (Some unless the volume did not mount) borrows disk until here
    let mounted = card.is_some();
    let total: u32 = report.counts.iter().sum();
    if total > shown {
        let mut l = Line::new();
        l.put_dec(total - shown);
        l.put_str(" more not shown");
        say(l.as_bytes());
    }
    let mut l = Line::new();
    if repair && mounted && !disk.sync() {
        l.put_str("error: the writes did not reach the card (fsync)");
        say(l.as_bytes());
        return EXIT_ERROR;
    }
    let status = match report.outcome {
        Outcome::Clean => {
            l.put_str("clean");
            put_state(&mut l, &report, repair);
            EXIT_CLEAN
        }
        Outcome::Repaired => {
            l.put_str("repaired, lost clusters freed: ");
            l.put_dec(report.freed);
            put_state(&mut l, &report, repair);
            EXIT_REPAIRED
        }
        Outcome::Problems => {
            l.put_str("problems: ");
            l.put_dec(report.problems() + report.count(Kind::Lost));
            l.put_str(if repair {
                " found, not repaired"
            } else {
                " found"
            });
            EXIT_PROBLEMS
        }
        Outcome::Error(e) => {
            l.put_str("error: ");
            put_error(&mut l, e);
            EXIT_ERROR
        }
    };
    say(l.as_bytes());
    status
}

#[cfg(not(test))]
mod board {
    use super::{
        check, open_failed, parse_args, Disk, BITMAP_BYTES, CHUNK_BYTES, EXIT_ERROR, USAGE,
    };
    use core::ffi::c_char;
    use core::ptr::addr_of_mut;

    extern "C" {
        fn vux9k_open(path: *const c_char, write: i32) -> i32;
        fn vux9k_pread(buf: *mut u8, len: usize, off: u64) -> i32;
        fn vux9k_pwrite(buf: *const u8, len: usize, off: u64) -> i32;
        fn vux9k_sync() -> i32;
        fn vux9k_say(p: *const u8, len: usize);
        fn _exit(code: i32) -> !;
    }

    // In .bss: the exec's block holds them (binfmt_flat), not the fixed stack
    static mut CHUNK: [u8; CHUNK_BYTES] = [0; CHUNK_BYTES];
    static mut BITMAP: [u8; BITMAP_BYTES] = [0; BITMAP_BYTES];

    /// main.c's descriptor of the device.
    struct Fd;

    impl Disk for Fd {
        fn pread(&mut self, off: u64, buf: &mut [u8]) -> bool {
            unsafe { vux9k_pread(buf.as_mut_ptr(), buf.len(), off) == 0 }
        }
        fn pwrite(&mut self, off: u64, buf: &[u8]) -> bool {
            unsafe { vux9k_pwrite(buf.as_ptr(), buf.len(), off) == 0 }
        }
        fn sync(&mut self) -> bool {
            unsafe { vux9k_sync() == 0 }
        }
    }

    fn say(line: &[u8]) {
        unsafe { vux9k_say(line.as_ptr(), line.len()) }
    }

    /// The C string at p.
    unsafe fn arg<'a>(p: *const c_char) -> &'a [u8] {
        let mut n = 0;
        while *p.add(n) != 0 {
            n += 1;
        }
        core::slice::from_raw_parts(p.cast(), n)
    }

    /// main.c's main hands over to this.
    #[no_mangle]
    pub unsafe extern "C" fn fatcheck_main(argc: i32, argv: *const *const c_char) -> i32 {
        let args = (1..argc.max(1) as usize).map(|i| arg(*argv.add(i)));
        let Some(a) = parse_args(args) else {
            say(USAGE);
            return EXIT_ERROR;
        };
        // The device's argument ends with its NUL, as argv gave it
        let opened = vux9k_open(a.device.as_ptr().cast(), a.repair as i32);
        if opened < 0 {
            say(open_failed(a.device, opened).as_bytes());
            return EXIT_ERROR;
        }
        let (chunk, bitmap) = (&mut *addr_of_mut!(CHUNK), &mut *addr_of_mut!(BITMAP));
        check(&mut Fd, a.repair, chunk, bitmap, &mut |l| say(l))
    }

    #[panic_handler]
    fn panic(_: &core::panic::PanicInfo) -> ! {
        say(b"fatcheck: panic");
        unsafe { _exit(EXIT_ERROR) }
    }
}

#[cfg(test)]
mod tests;
