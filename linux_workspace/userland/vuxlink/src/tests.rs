// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! Host tests (make test-vuxlink-host): the arguments, the console's writes (a block of the way
//! back in one), and both exchanges on fake files. The exchanges themselves are fw_common's
//! (tests/host.rs's transfer v2 transcripts, tests/download.rs).

use super::*;
use std::collections::VecDeque;
use std::vec::Vec;

struct FakeSys {
    input: VecDeque<u8>,
    writes: Vec<Vec<u8>>,
    drained: u32,
}

fn sys(input: &[u8]) -> FakeSys {
    FakeSys {
        input: input.iter().copied().collect(),
        writes: Vec::new(),
        drained: 0,
    }
}

impl Sys for FakeSys {
    fn recv(&mut self, timeout_ms: u32) -> Option<u8> {
        assert_eq!(timeout_ms, 5000);
        self.input.pop_front()
    }
    fn drain(&mut self) {
        self.drained += 1;
    }
    fn out(&mut self, data: &[u8]) {
        self.writes.push(data.to_vec());
    }
}

#[derive(Default)]
struct FakeFiles {
    data: Vec<u8>,
    begun: Option<u32>,
    finished: Option<bool>,
    finish_ok: bool,
    at: usize,
}

impl Files for FakeFiles {
    fn begin(&mut self, len: u32) -> bool {
        self.begun = Some(len);
        true
    }
    fn block(&mut self, data: &[u8]) -> bool {
        self.data.extend_from_slice(data);
        true
    }
    fn finish(&mut self, ok: bool) -> bool {
        self.finished = Some(ok);
        self.finish_ok
    }
    fn read(&mut self, buf: &mut [u8]) -> bool {
        buf.copy_from_slice(&self.data[self.at..self.at + buf.len()]);
        self.at += buf.len();
        true
    }
}

fn crc(data: &[u8]) -> u32 {
    fw_common::crc32_update(data, 0xFFFF_FFFF) ^ 0xFFFF_FFFF
}

fn text(w: &[u8]) -> &str {
    core::str::from_utf8(w).unwrap()
}

#[test]
fn arguments() {
    let p = |args: &[&'static str]| parse_args(args.iter().map(|a| a.as_bytes()));
    assert_eq!(p(&["recv", "a.txt"]), Some(Cmd::Recv(b"a.txt")));
    assert_eq!(p(&["send", "/mnt/sd/x"]), Some(Cmd::Send(b"/mnt/sd/x")));
    for bad in [
        &[][..],
        &["recv"],
        &["get", "a"],
        &["send", ""],
        &["recv", "a", "b"],
    ] {
        assert_eq!(p(bad), None, "{bad:?}");
    }
    assert!(USAGE.ends_with(b"\n"));
}

#[test]
fn the_console_writes_when_it_waits_or_is_full() {
    let mut s = sys(b"x");
    let mut c = Console::new(&mut s);
    for i in 0..OUT_BYTES + 3 {
        c.put(i as u8);
    }
    assert_eq!(c.recv(5000), Some(b'x'));
    c.flush();
    c.drain();
    assert_eq!(s.drained, 1);
    assert_eq!(
        s.writes.iter().map(Vec::len).collect::<Vec<_>>(),
        [OUT_BYTES, 3]
    );
}

/// The host's side of transfer v2 for `data`, with `crc_sent` as its CRC.
fn upload(data: &[u8], crc_sent: u32) -> Vec<u8> {
    let mut v = (data.len() as u32).to_le_bytes().to_vec();
    v.extend_from_slice(data);
    v.extend_from_slice(&crc_sent.to_le_bytes());
    v
}

#[test]
fn recv_keeps_the_file_when_the_crc_matches() {
    let data: Vec<u8> = (0..700u32).map(|i| (i * 3) as u8).collect();
    let mut s = sys(&upload(&data, crc(&data)));
    let mut f = FakeFiles {
        finish_ok: true,
        ..Default::default()
    };
    assert_eq!(recv(&mut s, &mut f), EXIT_OK);
    assert_eq!((f.begun, f.finished), (Some(700), Some(true)));
    assert_eq!(f.data, data);
    let lines: Vec<&str> = s.writes.iter().map(|w| text(w)).collect();
    assert_eq!(
        lines,
        [
            "[READY-V2]\n",
            "[LEN:700]\n[READY-BLK:0]\n",
            "[READY-BLK:1]\n",
            "[READY-CRC]\n",
            &std::format!("[OK] 700 bytes CRC {:08X}\n", crc(&data)),
        ]
    );
}

#[test]
fn recv_fails_and_removes() {
    let data = [1u8; 20];
    for (crc_sent, finish_ok, last) in [
        (crc(&data) ^ 1, true, "[ERR] CRC mismatch"),
        (crc(&data), false, "[ERR] Commit failed"),
    ] {
        let mut s = sys(&upload(&data, crc_sent));
        let mut f = FakeFiles {
            finish_ok,
            ..Default::default()
        };
        assert_eq!(recv(&mut s, &mut f), EXIT_FAILED);
        assert_eq!(f.finished, Some(crc_sent == crc(&data)));
        assert!(text(s.writes.last().unwrap()).starts_with(last));
    }
}

#[test]
fn send_writes_each_block_in_one() {
    let data: Vec<u8> = (0..600u32).map(|i| (i * 5) as u8).collect();
    let mut s = sys(b"ARAA");
    let mut f = FakeFiles {
        data: data.clone(),
        ..Default::default()
    };
    assert_eq!(send(&mut s, &mut f, 600), EXIT_OK);
    assert_eq!(s.drained, 1);
    let block = |i: usize| {
        let part = &data[i * BLOCK..data.len().min((i + 1) * BLOCK)];
        let mut w = std::format!("[BLK:{i}]\n").into_bytes();
        w.extend_from_slice(part);
        w.extend_from_slice(&crc(part).to_le_bytes());
        w
    };
    let want = [
        b"[GET-LEN:600]\n".to_vec(),
        block(0),
        block(0),
        block(1),
        std::format!("[OK] 600 bytes CRC {:08X}\n", crc(&data)).into_bytes(),
    ];
    assert_eq!(s.writes, want);
    assert_eq!(f.at, 600, "each block read once");
}

#[test]
fn send_fails_without_an_answer() {
    let mut s = sys(b"");
    let mut f = FakeFiles::default();
    assert_eq!(send(&mut s, &mut f, 0), EXIT_FAILED);
    assert_eq!(text(s.writes.last().unwrap()), "[ERR] Start timeout\n");
}
