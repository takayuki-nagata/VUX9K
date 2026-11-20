// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! fw_common::download (feature `link`): what the device sends for the host's answers, and how
//! it ends. tools/vux_tool.py's receiver (`linux_get`) is tested against a Python model of
//! this side (sim/emu/test_linux_link.py) and against vuxlink itself on the emulator's Linux
//! (sim/emu/test_linux.py).

#![cfg(feature = "link")]

use std::collections::VecDeque;
use std::vec::Vec;

use fw_common::crc32_update;
use fw_common::download::{download, Source, RETRIES};
use fw_common::fmt::Sink;
use fw_common::upload::{Host, BLOCK};

struct FakeHost {
    input: VecDeque<u8>,
    output: Vec<u8>,
    drained: bool,
}

impl Sink for FakeHost {
    fn put(&mut self, b: u8) {
        self.output.push(b);
    }
}

impl Host for FakeHost {
    /// The queued answers, then silence (a timeout).
    fn recv(&mut self, timeout_ms: u32) -> Option<u8> {
        assert_eq!(timeout_ms, 5000);
        self.input.pop_front()
    }
    fn drain(&mut self) {
        assert!(self.output.is_empty(), "drained before anything is sent");
        self.drained = true;
    }
}

/// A file in memory; `fail` names the block whose read fails.
struct File {
    data: Vec<u8>,
    fail: Option<u32>,
    reads: Vec<u32>,
}

impl Source for File {
    fn read(&mut self, index: u32, buf: &mut [u8]) -> bool {
        self.reads.push(index);
        if self.fail == Some(index) {
            return false;
        }
        let at = index as usize * BLOCK;
        buf.copy_from_slice(&self.data[at..at + buf.len()]);
        true
    }
}

fn crc(data: &[u8]) -> u32 {
    crc32_update(data, 0xFFFF_FFFF) ^ 0xFFFF_FFFF
}

fn run(data: &[u8], answers: &[u8], fail: Option<u32>) -> (Option<u32>, Vec<u8>, Vec<u32>) {
    let mut host = FakeHost {
        input: answers.iter().copied().collect(),
        output: Vec::new(),
        drained: false,
    };
    let mut file = File {
        data: data.to_vec(),
        fail,
        reads: Vec::new(),
    };
    let got = download(&mut host, &mut file, data.len() as u32);
    assert!(host.drained);
    (got, host.output, file.reads)
}

/// What the device should send for block `index` of `data`.
fn block(data: &[u8], index: usize) -> Vec<u8> {
    let part = &data[index * BLOCK..data.len().min((index + 1) * BLOCK)];
    let mut out = std::format!("[BLK:{index}]\n").into_bytes();
    out.extend_from_slice(part);
    out.extend_from_slice(&crc(part).to_le_bytes());
    out
}

fn ok_line(data: &[u8]) -> Vec<u8> {
    std::format!("[OK] {} bytes CRC {:08X}\n", data.len(), crc(data)).into_bytes()
}

#[test]
fn crc_is_zlibs() {
    assert_eq!(crc(b"123456789"), 0xCBF4_3926);
}

#[test]
fn an_empty_file() {
    let (got, out, _) = run(b"", b"A", None);
    assert_eq!(got, Some(0));
    assert_eq!(out, b"[GET-LEN:0]\n[OK] 0 bytes CRC 00000000\n");
}

#[test]
fn blocks_of_512_and_a_shorter_last() {
    for len in [1usize, 511, 512, 513, 1536] {
        let data: Vec<u8> = (0..len).map(|i| (i * 7 + i / 512) as u8).collect();
        let blocks = len.div_ceil(BLOCK);
        let answers = std::vec![b'A'; 1 + blocks];
        let (got, out, reads) = run(&data, &answers, None);
        assert_eq!(got, Some(len as u32));
        let mut want = std::format!("[GET-LEN:{len}]\n").into_bytes();
        for i in 0..blocks {
            want.extend(block(&data, i));
        }
        want.extend(ok_line(&data));
        assert_eq!(out, want, "{len} bytes");
        assert_eq!(
            reads,
            (0..blocks as u32).collect::<Vec<_>>(),
            "each block read once"
        );
    }
}

#[test]
fn a_block_sent_again_for_each_r() {
    let data: Vec<u8> = (0..700).map(|i| i as u8).collect();
    let (got, out, reads) = run(&data, b"ARRAA", None);
    assert_eq!(got, Some(700));
    let mut want = b"[GET-LEN:700]\n".to_vec();
    for _ in 0..3 {
        want.extend(block(&data, 0));
    }
    want.extend(block(&data, 1));
    want.extend(ok_line(&data));
    assert_eq!(out, want);
    assert_eq!(reads, [0, 1], "a block again from what was read");
}

#[test]
fn too_many_retries() {
    let data = [5u8; 10];
    let mut answers = std::vec![b'A'];
    answers.extend(std::iter::repeat_n(b'R', RETRIES as usize + 1));
    let (got, out, _) = run(&data, &answers, None);
    assert_eq!(got, None);
    let mut want = b"[GET-LEN:10]\n".to_vec();
    for _ in 0..=RETRIES {
        want.extend(block(&data, 0));
    }
    want.extend(b"[ERR] Too many retries at block 0\n");
    assert_eq!(out, want);
}

#[test]
fn how_it_ends_early() {
    let data = [9u8; 600];
    let start = b"[GET-LEN:600]\n".to_vec();
    let cases: [(&[u8], Option<u32>, Vec<u8>); 5] = [
        (b"", None, b"[ERR] Start timeout\n".to_vec()),
        (b"Q", None, b"[ERR] Refused by the host\n".to_vec()),
        (
            b"A",
            None,
            [
                block(&data, 0),
                b"[ERR] Answer timeout at block 0\n".to_vec(),
            ]
            .concat(),
        ),
        (
            b"AAQ",
            None,
            [
                block(&data, 0),
                block(&data, 1),
                b"[ERR] Stopped by the host at block 1\n".to_vec(),
            ]
            .concat(),
        ),
        (
            b"AA",
            Some(1),
            [block(&data, 0), b"[ERR] Read failed at block 1\n".to_vec()].concat(),
        ),
    ];
    for (answers, fail, tail) in cases {
        let (got, out, _) = run(&data, answers, fail);
        assert_eq!(got, None, "{answers:?}");
        assert_eq!(out, [start.clone(), tail].concat(), "{answers:?}");
    }
}
