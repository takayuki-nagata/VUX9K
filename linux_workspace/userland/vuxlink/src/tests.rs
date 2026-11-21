// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! Host tests (make test-vuxlink-host): the arguments, the console's writes (a block of the way
//! back in one), both exchanges on fake files, and list's and sum's lines on a fake tree. The
//! exchanges themselves are fw_common's (tests/host.rs's transfer v2 transcripts,
//! tests/download.rs).

use super::*;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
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
    assert_eq!(
        p(&["list", "/mnt/sd/home"]),
        Some(Cmd::List(b"/mnt/sd/home"))
    );
    assert_eq!(p(&["sum", "a b"]), Some(Cmd::Sum(b"a b")));
    for bad in [
        &[][..],
        &["recv"],
        &["get", "a"],
        &["send", ""],
        &["recv", "a", "b"],
        &["list"],
        &["list", ""],
        &["sum", "a", "b"],
        &["sums", "a"],
    ] {
        assert_eq!(p(bad), None, "{bad:?}");
    }
    assert_eq!(
        text(USAGE),
        "usage: vuxlink recv PATH | vuxlink send PATH | vuxlink list DIR | vuxlink sum PATH\n"
    );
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

enum Node {
    File(Vec<u8>),
    /// Its names, in the order its reads give them
    Dir(Vec<&'static str>),
    Link,
}

/// A tree of full paths, with failures to inject: a path whose stat, open or read fails.
#[derive(Default)]
struct FakeTree {
    nodes: BTreeMap<Vec<u8>, Node>,
    fail: BTreeSet<Vec<u8>>,
    /// Each depth's open directory: its names and the next one's index
    open: BTreeMap<usize, (Vec<&'static str>, usize)>,
    deepest: usize,
    file: Option<(Vec<u8>, usize)>,
    /// sum's reads come in pieces of this (as a pipe's or a short read would)
    piece: usize,
}

fn tree(nodes: &[(&str, Node)]) -> FakeTree {
    let mut t = FakeTree {
        piece: SUM_CHUNK,
        ..Default::default()
    };
    for (path, _) in nodes {
        assert!(*path == "/" || !path.ends_with('/'));
    }
    for (path, node) in nodes {
        let node = match node {
            Node::File(d) => Node::File(d.clone()),
            Node::Dir(n) => Node::Dir(n.clone()),
            Node::Link => Node::Link,
        };
        t.nodes.insert(path.as_bytes().to_vec(), node);
    }
    t
}

/// The path main.c gets: with its NUL, which the tree has no use for.
fn c_path(path: &[u8]) -> Vec<u8> {
    let (nul, p) = path.split_last().unwrap();
    assert_eq!(*nul, 0);
    assert!(!p.contains(&0));
    assert!(path.len() <= PATH_BYTES);
    // Doubled or trailing slashes are the kernel's to take; the fake's names are without
    let mut s = std::string::String::from_utf8(p.to_vec()).unwrap();
    while s.contains("//") {
        s = s.replace("//", "/");
    }
    if s.len() > 1 && s.ends_with('/') {
        s.pop();
    }
    s.into_bytes()
}

impl Tree for FakeTree {
    fn stat(&mut self, path: &[u8], follow: bool) -> Option<Kind> {
        let p = c_path(path);
        if self.fail.contains(&p) {
            return None;
        }
        Some(match self.nodes.get(&p) {
            None => Kind::Missing,
            Some(Node::File(d)) => Kind::File(d.len() as u32),
            Some(Node::Dir(_)) => Kind::Dir,
            Some(Node::Link) => {
                assert!(!follow, "only the walk's entries are links here");
                Kind::Other
            }
        })
    }
    fn open_dir(&mut self, depth: usize, path: &[u8]) -> bool {
        assert!(depth < MAX_DEPTH);
        assert!(!self.open.contains_key(&depth), "depth {depth} open twice");
        let p = c_path(path);
        if self.fail.contains(&[b"open:", &p[..]].concat()) {
            return false;
        }
        let Some(Node::Dir(names)) = self.nodes.get(&p) else {
            panic!("{p:?} is no directory");
        };
        self.open.insert(depth, (names.clone(), 0));
        self.deepest = self.deepest.max(depth);
        true
    }
    fn next_name(&mut self, depth: usize, name: &mut [u8; NAME_BYTES]) -> Option<Option<usize>> {
        let (names, at) = self.open.get_mut(&depth).expect("open");
        let Some(n) = names.get(*at) else {
            return Some(None);
        };
        *at += 1;
        if *n == "<fail>" {
            return None;
        }
        name[..n.len()].copy_from_slice(n.as_bytes());
        Some(Some(n.len()))
    }
    fn close_dir(&mut self, depth: usize) {
        assert!(self.open.remove(&depth).is_some());
    }
    fn open_file(&mut self, path: &[u8]) -> bool {
        let p = c_path(path);
        if self.fail.contains(&[b"open:", &p[..]].concat()) {
            return false;
        }
        let Some(Node::File(d)) = self.nodes.get(&p) else {
            panic!("{p:?} is no file");
        };
        self.file = Some((d.clone(), 0));
        true
    }
    fn read_some(&mut self, buf: &mut [u8]) -> Option<usize> {
        let (data, at) = self.file.as_mut().expect("open");
        if *at == usize::MAX {
            return None;
        }
        let n = buf.len().min(self.piece).min(data.len() - *at);
        buf[..n].copy_from_slice(&data[*at..*at + n]);
        *at += n;
        Some(n)
    }
    fn why(&self) -> &[u8] {
        b"Input/output error"
    }
}

/// What a command wrote, as one text: its status and its lines.
fn run(f: impl FnOnce(&mut FakeSys) -> i32) -> (i32, std::string::String) {
    let mut s = sys(b"");
    let status = f(&mut s);
    (status, text(&s.writes.concat()).into())
}

fn tree_on_card() -> FakeTree {
    tree(&[
        (
            "/mnt/sd/tree",
            Node::Dir(vec!["a.txt", "sub", "link", "empty"]),
        ),
        ("/mnt/sd/tree/a.txt", Node::File(b"hello".to_vec())),
        ("/mnt/sd/tree/sub", Node::Dir(vec!["deep", "b.bin", "zero"])),
        ("/mnt/sd/tree/sub/deep", Node::Dir(vec!["c"])),
        ("/mnt/sd/tree/sub/deep/c", Node::File(vec![7; 1500])),
        ("/mnt/sd/tree/sub/b.bin", Node::File(vec![1, 2, 3])),
        ("/mnt/sd/tree/sub/zero", Node::File(vec![])),
        ("/mnt/sd/tree/link", Node::Link),
        ("/mnt/sd/tree/empty", Node::Dir(vec![])),
    ])
}

const HOME_LINES: &str = "[F] 5 a.txt\n[D] sub\n[D] sub/deep\n[F] 1500 sub/deep/c\n\
                          [F] 3 sub/b.bin\n[F] 0 sub/zero\n[D] empty\n[OK] 7\n";

#[test]
fn list_walks_parents_first_and_leaves_out_links() {
    for dir in ["/mnt/sd/tree", "/mnt/sd/tree/", "/mnt/sd/tree//"] {
        let mut t = tree_on_card();
        assert_eq!(
            run(|s| list(s, &mut t, dir.as_bytes())),
            (EXIT_OK, HOME_LINES.into()),
            "{dir}"
        );
        assert!(t.open.is_empty(), "every directory closed");
        assert_eq!(t.deepest, 2);
    }
}

#[test]
fn list_of_the_root_and_of_an_empty_directory() {
    let mut t = tree(&[("/", Node::Dir(vec!["x"])), ("/x", Node::File(vec![0; 9]))]);
    assert_eq!(
        run(|s| list(s, &mut t, b"/")),
        (EXIT_OK, "[F] 9 x\n[OK] 1\n".into())
    );
    let mut t = tree(&[("d", Node::Dir(vec![]))]);
    assert_eq!(run(|s| list(s, &mut t, b"d")), (EXIT_OK, "[OK] 0\n".into()));
}

#[test]
fn list_of_nothing_is_none_and_of_a_file_an_error() {
    let mut t = tree_on_card();
    assert_eq!(
        run(|s| list(s, &mut t, b"/nowhere")),
        (EXIT_OK, "[NONE]\n".into())
    );
    assert_eq!(
        run(|s| list(s, &mut t, b"/mnt/sd/tree/a.txt")),
        (
            EXIT_FAILED,
            "[ERR] /mnt/sd/tree/a.txt: not a directory\n".into()
        )
    );
    t.fail.insert(b"/mnt/sd/tree".to_vec());
    assert_eq!(
        run(|s| list(s, &mut t, b"/mnt/sd/tree")),
        (
            EXIT_FAILED,
            "[ERR] /mnt/sd/tree: Input/output error\n".into()
        )
    );
}

#[test]
fn list_stops_at_an_error_in_the_walk() {
    // A stat, an open and a read of the directory that fail: the lines before stay
    for (fail, names, last) in [
        (
            "/mnt/sd/tree/sub/b.bin",
            None,
            "[ERR] /mnt/sd/tree/sub/b.bin: Input/output error\n",
        ),
        (
            "open:/mnt/sd/tree/sub/deep",
            None,
            "[ERR] /mnt/sd/tree/sub/deep: Input/output error\n",
        ),
        (
            "",
            Some(vec!["deep", "<fail>"]),
            "[ERR] /mnt/sd/tree/sub: Input/output error\n",
        ),
        (
            "",
            Some(vec!["deep", "two\nlines"]),
            "[ERR] /mnt/sd/tree/sub: a name with a line break\n",
        ),
    ] {
        let mut t = tree_on_card();
        t.fail.insert(fail.as_bytes().to_vec());
        if let Some(names) = names {
            t.nodes
                .insert(b"/mnt/sd/tree/sub".to_vec(), Node::Dir(names));
        }
        let (status, out) = run(|s| list(s, &mut t, b"/mnt/sd/tree"));
        assert_eq!(status, EXIT_FAILED, "{fail}");
        assert!(out.ends_with(last), "{out}");
        assert!(out.starts_with("[F] 5 a.txt\n[D] sub\n"), "{out}");
        assert!(!out.contains("[OK]"));
        assert!(t.open.is_empty(), "every directory closed");
    }
}

#[test]
fn list_holds_to_the_path_buffer_and_the_depth() {
    // DIR/ plus a name filling the buffer to its NUL: listed; one byte more: [ERR]
    let fits: &'static str = "n".repeat(PATH_BYTES - 1 - 2).leak();
    let over: &'static str = "m".repeat(PATH_BYTES - 2).leak();
    let mut t = tree(&[("d", Node::Dir(vec![fits]))]);
    t.nodes
        .insert(format!("d/{fits}").into_bytes(), Node::File(vec![]));
    assert_eq!(
        run(|s| list(s, &mut t, b"d")),
        (EXIT_OK, format!("[F] 0 {fits}\n[OK] 1\n"))
    );
    let mut t = tree(&[("d", Node::Dir(vec![over]))]);
    assert_eq!(
        run(|s| list(s, &mut t, b"d")),
        (EXIT_FAILED, "[ERR] d: path too long\n".into())
    );
    let long = "x".repeat(PATH_BYTES);
    let mut t = FakeTree::default();
    assert_eq!(
        run(|s| list(s, &mut t, long.as_bytes())),
        (EXIT_FAILED, format!("[ERR] {long}: path too long\n"))
    );

    // A chain of directories: MAX_DEPTH open at once is the most
    let chain = |levels: usize| {
        let mut t = tree(&[]);
        let mut p = std::string::String::from("r");
        for _ in 0..levels {
            t.nodes.insert(p.clone().into_bytes(), Node::Dir(vec!["s"]));
            p.push_str("/s");
        }
        t.nodes.insert(p.into_bytes(), Node::Dir(vec![]));
        t
    };
    let mut t = chain(MAX_DEPTH - 1);
    let (status, out) = run(|s| list(s, &mut t, b"r"));
    assert_eq!(status, EXIT_OK, "{out}");
    assert!(out.ends_with(&format!("[OK] {}\n", MAX_DEPTH - 1)));
    assert_eq!(t.deepest, MAX_DEPTH - 1);
    let mut t = chain(MAX_DEPTH);
    let (status, out) = run(|s| list(s, &mut t, b"r"));
    assert_eq!(status, EXIT_FAILED);
    let deepest = format!("r{}", "/s".repeat(MAX_DEPTH));
    assert!(
        out.ends_with(&format!(
            "[D] {}\n[ERR] {deepest}: too deep\n",
            &deepest[2..]
        )),
        "{out}"
    );
    assert!(t.open.is_empty());
}

#[test]
fn sum_is_binascii_crc32() {
    // binascii.crc32's values: the check value of CRC-32/ISO-HDLC, and others
    let big: Vec<u8> = (0..5000u32).map(|i| (i * 7 + i / 300) as u8).collect();
    let mut t = tree(&[
        ("check", Node::File(b"123456789".to_vec())),
        ("empty", Node::File(vec![])),
        (
            "fox",
            Node::File(b"The quick brown fox jumps over the lazy dog".to_vec()),
        ),
        ("big", Node::File(big.clone())),
    ]);
    for (path, want) in [
        ("check", "[SUM] CBF43926 9\n"),
        ("empty", "[SUM] 00000000 0\n"),
        ("fox", "[SUM] 414FA339 43\n"),
    ] {
        assert_eq!(
            run(|s| sum(s, &mut t, path.as_bytes())),
            (EXIT_OK, want.into())
        );
    }
    // Over several reads, of a full chunk and of short ones
    for piece in [SUM_CHUNK, 7] {
        t.piece = piece;
        assert_eq!(
            run(|s| sum(s, &mut t, b"big")),
            (EXIT_OK, format!("[SUM] {:08X} 5000\n", crc(&big)))
        );
    }
}

#[test]
fn sum_of_nothing_is_none_and_of_a_directory_an_error() {
    let mut t = tree_on_card();
    assert_eq!(
        run(|s| sum(s, &mut t, b"/mnt/sd/tree/b")),
        (EXIT_OK, "[NONE]\n".into())
    );
    assert_eq!(
        run(|s| sum(s, &mut t, b"/mnt/sd/tree/sub")),
        (EXIT_FAILED, "[ERR] /mnt/sd/tree/sub: not a file\n".into())
    );
    let long = "x".repeat(PATH_BYTES);
    assert_eq!(
        run(|s| sum(s, &mut t, long.as_bytes())),
        (EXIT_FAILED, format!("[ERR] {long}: path too long\n"))
    );
    t.fail.insert(b"open:/mnt/sd/tree/a.txt".to_vec());
    assert_eq!(
        run(|s| sum(s, &mut t, b"/mnt/sd/tree/a.txt")),
        (
            EXIT_FAILED,
            "[ERR] /mnt/sd/tree/a.txt: Input/output error\n".into()
        )
    );
    t.fail.clear();
    t.fail.insert(b"/mnt/sd/tree/a.txt".to_vec());
    assert_eq!(
        run(|s| sum(s, &mut t, b"/mnt/sd/tree/a.txt")),
        (
            EXIT_FAILED,
            "[ERR] /mnt/sd/tree/a.txt: Input/output error\n".into()
        )
    );
}

#[test]
fn sum_stops_at_a_failed_read() {
    struct Broken(FakeTree);
    impl Tree for Broken {
        fn stat(&mut self, p: &[u8], f: bool) -> Option<Kind> {
            self.0.stat(p, f)
        }
        fn open_dir(&mut self, d: usize, p: &[u8]) -> bool {
            self.0.open_dir(d, p)
        }
        fn next_name(&mut self, d: usize, n: &mut [u8; NAME_BYTES]) -> Option<Option<usize>> {
            self.0.next_name(d, n)
        }
        fn close_dir(&mut self, d: usize) {
            self.0.close_dir(d)
        }
        fn open_file(&mut self, p: &[u8]) -> bool {
            self.0.open_file(p)
        }
        /// The first read, then a failure
        fn read_some(&mut self, buf: &mut [u8]) -> Option<usize> {
            let n = self.0.read_some(buf);
            self.0.file.as_mut().unwrap().1 = usize::MAX;
            n
        }
        fn why(&self) -> &[u8] {
            b"Input/output error"
        }
    }
    let mut t = Broken(tree(&[("f", Node::File(vec![5; 3000]))]));
    assert_eq!(
        run(|s| sum(s, &mut t, b"f")),
        (EXIT_FAILED, "[ERR] f: Input/output error\n".into())
    );
}
