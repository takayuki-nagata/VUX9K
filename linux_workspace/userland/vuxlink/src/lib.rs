// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! vuxlink: a file between Linux on the board and the host, over the console the shell is on
//! (docs/agents/linux.md, "vuxlink"). The host types the command at the shell's prompt
//! (tools/vux_tool.py's `linux-put`, `linux-get` and `linux-put-tree`, the monitor's Ctrl+] p
//! and g):
//!
//! ```text
//! vuxlink recv PATH    the host's file into PATH: transfer v2 (fw_common::upload::upload_v2),
//!                      written to PATH.part, which replaces PATH when the CRC matched
//! vuxlink send PATH    PATH to the host: fw_common::download, a CRC-32 per block
//! vuxlink list DIR     DIR's tree, one line an entry ([`list`]): what the host has to put
//! vuxlink sum PATH     PATH's CRC-32 and size ([`sum`]): whether the host's copy is the same
//! ```
//!
//! For recv and send the console is raw (main.c: no echo, no line editing, no signals from
//! keys, no CR LF for LF), so that the bytes pass as they are; every wait has transfer v2's
//! timeout, after which it ends and the console is the shell's again. list and sum leave the
//! console as it is and write plain lines (CR LF on the wire, the tty's) to stdout. The exit
//! status is [`EXIT_OK`], [`EXIT_FAILED`] (the `[ERR]` line said why) or [`EXIT_USAGE`].
//!
//! This crate is the logic; the system calls (the console, the file, the tree) are main.c's
//! (uClibc has no Rust target), reached through [`Sys`], [`Files`] and [`Tree`]; host tests
//! drive them with fakes.
//! No `core::fmt`, as in sysmon and fatcheck.
#![cfg_attr(not(test), no_std)]

use fw_common::crc32_update;
use fw_common::download::{download, Source};
use fw_common::fmt::Sink;
use fw_common::upload::{upload_v2, Host, UploadSink, BLOCK};

pub const EXIT_OK: i32 = 0;
pub const EXIT_FAILED: i32 = 1;
pub const EXIT_USAGE: i32 = 2;

pub const USAGE: &[u8] =
    b"usage: vuxlink recv PATH | vuxlink send PATH | vuxlink list DIR | vuxlink sum PATH\n";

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
    List(&'a [u8]),
    Sum(&'a [u8]),
}

/// `recv PATH`, `send PATH`, `list DIR` or `sum PATH`, nothing more; None otherwise.
pub fn parse_args<'a>(mut args: impl Iterator<Item = &'a [u8]>) -> Option<Cmd<'a>> {
    let cmd = args.next()?;
    let path = args.next()?;
    if path.is_empty() || args.next().is_some() {
        return None;
    }
    match cmd {
        b"recv" => Some(Cmd::Recv(path)),
        b"send" => Some(Cmd::Send(path)),
        b"list" => Some(Cmd::List(path)),
        b"sum" => Some(Cmd::Sum(path)),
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

/// What a path is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Missing,
    /// A regular file and its size.
    File(u32),
    Dir,
    /// A symlink (when not followed), a device, a FIFO: list skips it.
    Other,
}

/// The tree list walks and the file sum reads: main.c's system calls. Each path ends with its
/// NUL (main.c's C strings; fakes ignore it). A call that returns None or false failed, and
/// [`Tree::why`] says why.
pub trait Tree {
    /// What `path` is; `follow`: a symlink's target rather than the symlink.
    fn stat(&mut self, path: &[u8], follow: bool) -> Option<Kind>;
    /// The directory `path` opened at `depth` (below [`MAX_DEPTH`]) of the walk.
    fn open_dir(&mut self, depth: usize, path: &[u8]) -> bool;
    /// The next name in `depth`'s directory (without `.` and `..`) into `name`: its length,
    /// Some(None) at the directory's end.
    fn next_name(&mut self, depth: usize, name: &mut [u8; NAME_BYTES]) -> Option<Option<usize>>;
    fn close_dir(&mut self, depth: usize);
    /// The file `path` opened for [`Tree::read_some`].
    fn open_file(&mut self, path: &[u8]) -> bool;
    /// Up to `buf.len()` bytes of that file: how many, Some(0) at its end.
    fn read_some(&mut self, buf: &mut [u8]) -> Option<usize>;
    /// Why the last call failed (strerror's text).
    fn why(&self) -> &[u8];
}

/// main.c's path buffer: a path and its NUL. A longer one is an `[ERR]`.
pub const PATH_BYTES: usize = 256;
/// The longest name a directory gives (Linux's NAME_MAX).
pub const NAME_BYTES: usize = 255;
/// How many directories list holds open at once, DIR's included (main.c's `DIR_DEPTH`).
pub const MAX_DEPTH: usize = 16;
/// sum's reads (on the stack, which FLAT fixes at 8 KB: list's walk takes ~0.1 KB a depth).
pub const SUM_CHUNK: usize = 512;

/// A path being built in main.c's limit, NUL after it.
struct Path {
    buf: [u8; PATH_BYTES],
    len: usize,
}

impl Path {
    /// `p` as it is, or None when it doesn't fit.
    fn new(p: &[u8]) -> Option<Self> {
        let mut path = Path {
            buf: [0; PATH_BYTES],
            len: 0,
        };
        path.append(p).then_some(path)
    }

    fn append(&mut self, p: &[u8]) -> bool {
        if self.len + p.len() >= PATH_BYTES {
            return false;
        }
        self.buf[self.len..self.len + p.len()].copy_from_slice(p);
        self.len += p.len();
        self.buf[self.len] = 0;
        true
    }

    /// `name` below the path: `/` between them unless it ends with one (`/`, `dir/`).
    fn push(&mut self, name: &[u8]) -> bool {
        let at = self.len;
        let ok = ((self.len > 0 && self.buf[self.len - 1] == b'/') || self.append(b"/"))
            && self.append(name);
        if !ok {
            self.truncate(at);
        }
        ok
    }

    fn truncate(&mut self, len: usize) {
        self.len = len;
        self.buf[len] = 0;
    }

    /// With its NUL.
    fn c(&self) -> &[u8] {
        &self.buf[..=self.len]
    }

    fn bytes(&self) -> &[u8] {
        &self.buf[..self.len]
    }
}

fn put_bytes(out: &mut impl Sink, b: &[u8]) {
    for &c in b {
        out.put(c);
    }
}

/// `[ERR] PATH: WHY`
fn put_err(out: &mut impl Sink, path: &[u8], why: &[u8]) {
    out.put_str("[ERR] ");
    put_bytes(out, path);
    out.put_str(": ");
    put_bytes(out, why);
    out.put(b'\n');
}

/// A path too long for main.c's buffer
const TOO_LONG: &[u8] = b"path too long";

struct Walk<'t, T: Tree> {
    tree: &'t mut T,
    path: Path,
    /// Where the paths relative to DIR start in `path`
    rel: usize,
    count: u32,
    /// The name read last, until it is in `path`: one for every depth, rather than one on the
    /// stack for each
    name: [u8; NAME_BYTES],
}

impl<T: Tree> Walk<'_, T> {
    /// The entries of the directory at `path`, opened at `depth`, and those below; false after
    /// the `[ERR]` line.
    fn dir(&mut self, out: &mut impl Sink, depth: usize) -> bool {
        if depth == MAX_DEPTH {
            put_err(out, self.path.bytes(), b"too deep");
            return false;
        }
        if !self.tree.open_dir(depth, self.path.c()) {
            put_err(out, self.path.bytes(), self.tree.why());
            return false;
        }
        let ok = self.entries(out, depth);
        self.tree.close_dir(depth);
        ok
    }

    fn entries(&mut self, out: &mut impl Sink, depth: usize) -> bool {
        loop {
            let n = match self.tree.next_name(depth, &mut self.name) {
                Some(Some(n)) => n,
                Some(None) => return true,
                None => {
                    put_err(out, self.path.bytes(), self.tree.why());
                    return false;
                }
            };
            let name = &self.name[..n];
            // A line break in a name would break the host's lines (vfat refuses one; tmpfs not)
            if name.contains(&b'\n') || name.contains(&b'\r') {
                put_err(out, self.path.bytes(), b"a name with a line break");
                return false;
            }
            let at = self.path.len;
            if !self.path.push(name) {
                put_err(out, self.path.bytes(), TOO_LONG);
                return false;
            }
            match self.tree.stat(self.path.c(), false) {
                None => {
                    put_err(out, self.path.bytes(), self.tree.why());
                    return false;
                }
                // Gone since the directory was read, or a symlink, a device: not listed
                Some(Kind::Missing | Kind::Other) => {}
                Some(Kind::File(size)) => {
                    out.put_str("[F] ");
                    out.put_dec(size);
                    out.put(b' ');
                    put_bytes(out, &self.path.buf[self.rel..self.path.len]);
                    out.put(b'\n');
                    self.count += 1;
                }
                Some(Kind::Dir) => {
                    out.put_str("[D] ");
                    put_bytes(out, &self.path.buf[self.rel..self.path.len]);
                    out.put(b'\n');
                    self.count += 1;
                    if !self.dir(out, depth + 1) {
                        return false;
                    }
                }
            }
            self.path.truncate(at);
        }
    }
}

/// `vuxlink list DIR`: `[D] RELPATH` for each directory and `[F] SIZE RELPATH` for each
/// regular file below DIR (RELPATH relative to it, `/` between names; a directory's line before
/// its contents, in the order the directories give them; symlinks, devices left out), then
/// `[OK] N`, N the lines before it. DIR missing: `[NONE]` alone, which is no failure (the host
/// takes it as empty). DIR no directory, a path past [`PATH_BYTES`], a walk deeper than
/// [`MAX_DEPTH`] or a failed system call: `[ERR] PATH: WHY` and [`EXIT_FAILED`] (the lines
/// before it stay written).
pub fn list(sys: &mut impl Sys, tree: &mut impl Tree, dir: &[u8]) -> i32 {
    let mut out = Console::new(sys);
    let status = list_to(&mut out, tree, dir);
    out.flush();
    status
}

fn list_to(out: &mut impl Sink, tree: &mut impl Tree, dir: &[u8]) -> i32 {
    let Some(path) = Path::new(dir) else {
        put_err(out, dir, TOO_LONG);
        return EXIT_FAILED;
    };
    match tree.stat(path.c(), true) {
        None => {
            put_err(out, dir, tree.why());
            return EXIT_FAILED;
        }
        Some(Kind::Missing) => {
            out.put_str("[NONE]\n");
            return EXIT_OK;
        }
        Some(Kind::File(_) | Kind::Other) => {
            put_err(out, dir, b"not a directory");
            return EXIT_FAILED;
        }
        Some(Kind::Dir) => {}
    }
    let rel = path.len + usize::from(!dir.ends_with(b"/"));
    let mut walk = Walk {
        tree,
        path,
        rel,
        count: 0,
        name: [0; NAME_BYTES],
    };
    if !walk.dir(out, 0) {
        return EXIT_FAILED;
    }
    out.put_str("[OK] ");
    out.put_dec(walk.count);
    out.put(b'\n');
    EXIT_OK
}

/// `vuxlink sum PATH`: `[SUM] CRC SIZE`, the file's CRC-32 (binascii.crc32's) in 8 upper-case
/// hex digits and its size in decimal. PATH missing: `[NONE]`, no failure. PATH no file (a
/// directory), too long, or a failed read: `[ERR] PATH: WHY` and [`EXIT_FAILED`].
pub fn sum(sys: &mut impl Sys, tree: &mut impl Tree, path: &[u8]) -> i32 {
    let mut out = Console::new(sys);
    let status = sum_to(&mut out, tree, path);
    out.flush();
    status
}

fn sum_to(out: &mut impl Sink, tree: &mut impl Tree, p: &[u8]) -> i32 {
    let Some(path) = Path::new(p) else {
        put_err(out, p, TOO_LONG);
        return EXIT_FAILED;
    };
    match tree.stat(path.c(), true) {
        None => {
            put_err(out, p, tree.why());
            return EXIT_FAILED;
        }
        Some(Kind::Missing) => {
            out.put_str("[NONE]\n");
            return EXIT_OK;
        }
        Some(Kind::Dir | Kind::Other) => {
            put_err(out, p, b"not a file");
            return EXIT_FAILED;
        }
        Some(Kind::File(_)) => {}
    }
    if !tree.open_file(path.c()) {
        put_err(out, p, tree.why());
        return EXIT_FAILED;
    }
    let mut buf = [0u8; SUM_CHUNK];
    let mut crc = 0xFFFF_FFFF;
    let mut size = 0u32;
    loop {
        match tree.read_some(&mut buf) {
            Some(0) => break,
            Some(n) => {
                crc = crc32_update(&buf[..n], crc);
                size = size.wrapping_add(n as u32);
            }
            None => {
                put_err(out, p, tree.why());
                return EXIT_FAILED;
            }
        }
    }
    out.put_str("[SUM] ");
    out.put_hex(crc ^ 0xFFFF_FFFF);
    out.put(b' ');
    out.put_dec(size);
    out.put(b'\n');
    EXIT_OK
}

#[cfg(not(test))]
mod board {
    use super::{
        list, parse_args, recv, send, sum, Cmd, Files, Kind, Sys, Tree, EXIT_FAILED, EXIT_USAGE,
        NAME_BYTES, USAGE,
    };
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
        fn vux9k_stat(path: *const c_char, follow: i32, size: *mut u32) -> i32;
        fn vux9k_dir_open(depth: i32, path: *const c_char) -> i32;
        fn vux9k_dir_next(depth: i32, name: *mut u8, cap: usize) -> i32;
        fn vux9k_dir_close(depth: i32);
        fn vux9k_open_read(path: *const c_char) -> i32;
        fn vux9k_read_some(p: *mut u8, len: usize) -> isize;
        fn vux9k_why() -> *const c_char;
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

    struct Disk;

    impl Tree for Disk {
        fn stat(&mut self, path: &[u8], follow: bool) -> Option<Kind> {
            let mut size = 0;
            match unsafe { vux9k_stat(path.as_ptr().cast(), follow as i32, &mut size) } {
                0 => Some(Kind::Missing),
                1 => Some(Kind::File(size)),
                2 => Some(Kind::Dir),
                3 => Some(Kind::Other),
                _ => None,
            }
        }
        fn open_dir(&mut self, depth: usize, path: &[u8]) -> bool {
            unsafe { vux9k_dir_open(depth as i32, path.as_ptr().cast()) == 0 }
        }
        fn next_name(
            &mut self,
            depth: usize,
            name: &mut [u8; NAME_BYTES],
        ) -> Option<Option<usize>> {
            match unsafe { vux9k_dir_next(depth as i32, name.as_mut_ptr(), name.len()) } {
                n if n > 0 => Some(Some(n as usize)),
                0 => Some(None),
                _ => None,
            }
        }
        fn close_dir(&mut self, depth: usize) {
            unsafe { vux9k_dir_close(depth as i32) }
        }
        fn open_file(&mut self, path: &[u8]) -> bool {
            unsafe { vux9k_open_read(path.as_ptr().cast()) == 0 }
        }
        fn read_some(&mut self, buf: &mut [u8]) -> Option<usize> {
            let n = unsafe { vux9k_read_some(buf.as_mut_ptr(), buf.len()) };
            (n >= 0).then_some(n as usize)
        }
        fn why(&self) -> &[u8] {
            unsafe { arg(vux9k_why()) }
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
        // The paths end with their NULs, as argv gave them; main.c says why an open failed.
        // list and sum write their lines on the console as it is
        let len = match cmd {
            Cmd::List(dir) => return list(&mut Tty, &mut Disk, dir),
            Cmd::Sum(path) => return sum(&mut Tty, &mut Disk, path),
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
