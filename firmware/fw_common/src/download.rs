// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! The way back (`download`): a file from the device to the host, for Linux's `vuxlink send`
//! (linux_workspace/userland/vuxlink/; feature `link`, which neither stage builds). Linux's
//! console is also the kernel's: a kernel message can land anywhere in what the device sends,
//! inside a block's bytes too. So every block carries its own CRC-32, and the host asks for a
//! block again until it comes whole:
//!
//! ```text
//! dev: [GET-LEN:n]                      host: A (go), anything else stops it
//! dev: [BLK:i]\n, the next min(512, rest) bytes, their CRC-32 (u32 little-endian)
//!                                       host: A (next) or R (again: at most RETRIES times)
//! dev: [OK] n bytes CRC xxxxxxxx        (the CRC-32 of all n bytes)
//! ```
//!
//! The host waits for the device to fall silent before its R, so that what came after a
//! broken block (the rest of it) is gone before it is sent again. Any failure ends the
//! exchange with an `[ERR] ...` line. The host side is tools/vux_tool.py's `linux_get`.

use crate::upload::{Host, BLOCK, BYTE_TIMEOUT_MS};

/// How often one block is sent again before the exchange ends.
pub const RETRIES: u32 = 8;

/// What is sent: a file.
pub trait Source {
    /// Block `index`'s bytes into `buf` (its length: `BLOCK`, the last one shorter); false
    /// stops the exchange.
    fn read(&mut self, index: u32, buf: &mut [u8]) -> bool;
}

fn err(host: &mut impl Host, what: &str, index: u32) {
    host.put_str("[ERR] ");
    host.put_str(what);
    host.put_dec(index);
    host.put_str("\n");
}

/// The host's answer: true for A, false for R; None (after the `[ERR]` line) for anything
/// else or none.
fn answer(host: &mut impl Host, index: u32) -> Option<bool> {
    match host.recv(BYTE_TIMEOUT_MS) {
        Some(b'A') => Some(true),
        Some(b'R') => Some(false),
        Some(_) => {
            err(host, "Stopped by the host at block ", index);
            None
        }
        None => {
            err(host, "Answer timeout at block ", index);
            None
        }
    }
}

/// Send `len` bytes from `src`. Returns the length on success; the reason has been reported
/// on failure.
pub fn download(host: &mut impl Host, src: &mut impl Source, len: u32) -> Option<u32> {
    host.drain();
    host.put_str("[GET-LEN:");
    host.put_dec(len);
    host.put_str("]\n");
    match host.recv(BYTE_TIMEOUT_MS) {
        Some(b'A') => {}
        Some(_) => {
            host.put_str("[ERR] Refused by the host\n");
            return None;
        }
        None => {
            host.put_str("[ERR] Start timeout\n");
            return None;
        }
    }
    let mut buf = [0u8; BLOCK];
    let mut crc = 0xFFFF_FFFF;
    let mut rest = len;
    let mut index = 0;
    while rest > 0 {
        let n = if rest < BLOCK as u32 {
            rest as usize
        } else {
            BLOCK
        };
        if !src.read(index, &mut buf[..n]) {
            err(host, "Read failed at block ", index);
            return None;
        }
        let block_crc = crate::crc32_update(&buf[..n], 0xFFFF_FFFF) ^ 0xFFFF_FFFF;
        let mut tries = 0;
        loop {
            host.put_str("[BLK:");
            host.put_dec(index);
            host.put_str("]\n");
            for &b in &buf[..n] {
                host.put(b);
            }
            for b in block_crc.to_le_bytes() {
                host.put(b);
            }
            match answer(host, index)? {
                true => break,
                false if tries < RETRIES => tries += 1,
                false => {
                    err(host, "Too many retries at block ", index);
                    return None;
                }
            }
        }
        crc = crate::crc32_update(&buf[..n], crc);
        rest -= n as u32;
        index += 1;
    }
    crc ^= 0xFFFF_FFFF;
    host.put_str("[OK] ");
    host.put_dec(len);
    host.put_str(" bytes CRC ");
    host.put_hex(crc);
    host.put_str("\n");
    Some(len)
}
