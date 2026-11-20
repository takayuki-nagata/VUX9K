// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! vuxlink: a file between Linux on the board and the host, over the console the shell is on
//! (docs/agents/linux.md, "vuxlink"). The host types the command at the shell's prompt
//! (tools/vux_tool.py's `linux-put` and `linux-get`, the monitor's Ctrl+] p and g):
//!
//! ```text
//! vuxlink recv PATH    the host's file into PATH: transfer v2 (fw_common::upload::upload_v2),
//!                      written to PATH.part, which replaces PATH when the CRC matched
//! vuxlink send PATH    PATH to the host: fw_common::download, a CRC-32 per block
//! ```
//!
//! The console is raw while it runs (main.c: no echo, no line editing, no signals from keys,
//! no CR LF for LF), so that the bytes pass as they are; every wait has transfer v2's timeout,
//! after which it ends and the console is the shell's again. The exit status is
//! [`EXIT_OK`], [`EXIT_FAILED`] (the `[ERR]` line said why) or [`EXIT_USAGE`].
//!
//! This crate is the logic; the system calls (the console, the file) are main.c's (uClibc has
//! no Rust target), reached through [`Sys`] and [`Files`]; host tests drive them with fakes.
//! No `core::fmt`, as in sysmon and fatcheck.
#![cfg_attr(not(test), no_std)]

use fw_common::download::{download, Source};
use fw_common::fmt::Sink;
use fw_common::upload::{upload_v2, Host, UploadSink, BLOCK};

pub const EXIT_OK: i32 = 0;
pub const EXIT_FAILED: i32 = 1;
pub const EXIT_USAGE: i32 = 2;

pub const USAGE: &[u8] = b"usage: vuxlink recv PATH | vuxlink send PATH\n";

/// The largest file `recv` takes (the card has room; at ~1.5 KB/s this is hours).
pub const MAX_LEN: u32 = 64 << 20;

/// What a block of the way back and its line take in the console's buffer: written in one
/// system call. A kernel message can still land in its middle (printk writes the UART itself,
/// between the tty's chunks): fw_common::download's CRC per block is for that.
pub const OUT_BYTES: usize = BLOCK + 64;

#[derive(Debug, PartialEq, Eq)]
pub enum Cmd<'a> {
    Recv(&'a [u8]),
    Send(&'a [u8]),
}

/// `recv PATH` or `send PATH`, nothing more; None otherwise.
pub fn parse_args<'a>(mut args: impl Iterator<Item = &'a [u8]>) -> Option<Cmd<'a>> {
    let cmd = args.next()?;
    let path = args.next()?;
    if path.is_empty() || args.next().is_some() {
        return None;
    }
    match cmd {
        b"recv" => Some(Cmd::Recv(path)),
        b"send" => Some(Cmd::Send(path)),
        _ => None,
    }
}

/// The console: main.c's raw tty.
pub trait Sys {
    /// The next byte, or None once `timeout_ms` passes without one.
    fn recv(&mut self, timeout_ms: u32) -> Option<u8>;
    /// Drop what arrived before (the end of the typed command line).
    fn drain(&mut self);
    /// All of `data` to the host.
    fn out(&mut self, data: &[u8]);
}

/// The file: what is received (`begin`, `block`s, `finish`), or what is sent (`read`).
pub trait Files {
    fn begin(&mut self, len: u32) -> bool;
    fn block(&mut self, data: &[u8]) -> bool;
    /// After the last block: `ok` keeps the file, else it is removed. false: that failed.
    fn finish(&mut self, ok: bool) -> bool;
    /// The next `buf.len()` bytes of the file sent.
    fn read(&mut self, buf: &mut [u8]) -> bool;
}

/// The console as fw_common's `Host`: what is put waits in a buffer until the device waits
/// for the host (or the buffer is full, or the exchange ends), then goes in one write.
pub struct Console<'a, S: Sys> {
    sys: &'a mut S,
    buf: [u8; OUT_BYTES],
    n: usize,
}

impl<'a, S: Sys> Console<'a, S> {
    pub fn new(sys: &'a mut S) -> Self {
        Console {
            sys,
            buf: [0; OUT_BYTES],
            n: 0,
        }
    }

    pub fn flush(&mut self) {
        if self.n > 0 {
            self.sys.out(&self.buf[..self.n]);
            self.n = 0;
        }
    }
}

impl<S: Sys> Sink for Console<'_, S> {
    fn put(&mut self, b: u8) {
        if self.n == OUT_BYTES {
            self.flush();
        }
        self.buf[self.n] = b;
        self.n += 1;
    }
}

impl<S: Sys> Host for Console<'_, S> {
    fn recv(&mut self, timeout_ms: u32) -> Option<u8> {
        self.flush();
        self.sys.recv(timeout_ms)
    }

    fn drain(&mut self) {
        self.sys.drain();
    }
}

struct ToFile<'a, F: Files>(&'a mut F);

impl<F: Files> UploadSink for ToFile<'_, F> {
    fn begin(&mut self, len: u32) -> bool {
        self.0.begin(len)
    }
    fn block(&mut self, _index: u32, data: &[u8]) -> bool {
        self.0.block(data)
    }
    fn finish(&mut self, ok: bool) -> bool {
        self.0.finish(ok)
    }
}

struct FromFile<'a, F: Files>(&'a mut F);

impl<F: Files> Source for FromFile<'_, F> {
    /// Blocks in order, each once: download keeps a block for its retries
    fn read(&mut self, _index: u32, buf: &mut [u8]) -> bool {
        self.0.read(buf)
    }
}

fn status(done: Option<u32>) -> i32 {
    if done.is_some() {
        EXIT_OK
    } else {
        EXIT_FAILED
    }
}

/// `vuxlink recv`: the host's file into `files`.
pub fn recv(sys: &mut impl Sys, files: &mut impl Files) -> i32 {
    let mut console = Console::new(sys);
    let done = upload_v2(&mut console, &mut ToFile(files), MAX_LEN);
    console.flush();
    status(done)
}

/// `vuxlink send`: `len` bytes of `files` to the host.
pub fn send(sys: &mut impl Sys, files: &mut impl Files, len: u32) -> i32 {
    let mut console = Console::new(sys);
    let done = download(&mut console, &mut FromFile(files), len);
    console.flush();
    status(done)
}

#[cfg(not(test))]
mod board {
    use super::{parse_args, recv, send, Cmd, Files, Sys, EXIT_FAILED, EXIT_USAGE, USAGE};
    use core::ffi::c_char;

    extern "C" {
        fn vux9k_raw() -> i32;
        fn vux9k_restore();
        fn vux9k_recv(timeout_ms: u32) -> i32;
        fn vux9k_drain();
        fn vux9k_out(p: *const u8, len: usize);
        fn vux9k_err(p: *const u8, len: usize);
        fn vux9k_open_recv(path: *const c_char) -> i32;
        fn vux9k_open_send(path: *const c_char) -> i64;
        fn vux9k_begin(len: u32) -> i32;
        fn vux9k_block(p: *const u8, len: usize) -> i32;
        fn vux9k_finish(ok: i32) -> i32;
        fn vux9k_read(p: *mut u8, len: usize) -> i32;
        fn _exit(code: i32) -> !;
    }

    struct Tty;

    impl Sys for Tty {
        fn recv(&mut self, timeout_ms: u32) -> Option<u8> {
            let b = unsafe { vux9k_recv(timeout_ms) };
            (b >= 0).then_some(b as u8)
        }
        fn drain(&mut self) {
            unsafe { vux9k_drain() }
        }
        fn out(&mut self, data: &[u8]) {
            unsafe { vux9k_out(data.as_ptr(), data.len()) }
        }
    }

    struct File;

    impl Files for File {
        fn begin(&mut self, len: u32) -> bool {
            unsafe { vux9k_begin(len) == 0 }
        }
        fn block(&mut self, data: &[u8]) -> bool {
            unsafe { vux9k_block(data.as_ptr(), data.len()) == 0 }
        }
        fn finish(&mut self, ok: bool) -> bool {
            unsafe { vux9k_finish(ok as i32) == 0 }
        }
        fn read(&mut self, buf: &mut [u8]) -> bool {
            unsafe { vux9k_read(buf.as_mut_ptr(), buf.len()) == 0 }
        }
    }

    fn say(line: &[u8]) {
        unsafe { vux9k_err(line.as_ptr(), line.len()) }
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
    pub unsafe extern "C" fn vuxlink_main(argc: i32, argv: *const *const c_char) -> i32 {
        let args = (1..argc.max(1) as usize).map(|i| arg(*argv.add(i)));
        let Some(cmd) = parse_args(args) else {
            say(USAGE);
            return EXIT_USAGE;
        };
        // The paths end with their NULs, as argv gave them; main.c says why an open failed
        let len = match cmd {
            Cmd::Recv(path) => {
                if vux9k_open_recv(path.as_ptr().cast()) < 0 {
                    return EXIT_FAILED;
                }
                None
            }
            Cmd::Send(path) => {
                let len = vux9k_open_send(path.as_ptr().cast());
                if len < 0 {
                    return EXIT_FAILED;
                }
                Some(len as u32)
            }
        };
        if vux9k_raw() < 0 {
            return EXIT_FAILED;
        }
        let status = match len {
            None => recv(&mut Tty, &mut File),
            Some(len) => send(&mut Tty, &mut File, len),
        };
        vux9k_restore();
        status
    }

    #[panic_handler]
    fn panic(_: &core::panic::PanicInfo) -> ! {
        unsafe {
            vux9k_restore();
            vux9k_finish(0);
        }
        say(b"vuxlink: panic\n");
        unsafe { _exit(EXIT_FAILED) }
    }
}

#[cfg(test)]
mod tests;
