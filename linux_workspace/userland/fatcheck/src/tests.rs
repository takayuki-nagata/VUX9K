// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! Host tests (make test-fatcheck-host): the arguments, the card's offsets and reads, and the
//! check's lines and statuses on fw_common's FAT fixtures (firmware/fw_common/tests/fat_images/)
//! and copies of them with the dirty bit set or a cluster lost or cross-linked. The check
//! itself is tested in fw_common (tests/fat.rs's check module).

use super::*;
use fw_common::fat::check::{DIRTY_AT, MAX_LINES};
use std::string::{String, ToString};
use std::vec::Vec;

/// A card image in memory. `fail_at`: a byte range whose reads fail; `reads`: each pread's
/// (offset, length); `writes` counted; `sync_ok`: what fsync returns.
struct MemDisk {
    img: Vec<u8>,
    fail_at: Option<(u64, u64)>,
    reads: Vec<(u64, usize)>,
    writes: u32,
    syncs: u32,
    sync_ok: bool,
}

fn disk(img: Vec<u8>) -> MemDisk {
    MemDisk {
        img,
        fail_at: None,
        reads: Vec::new(),
        writes: 0,
        syncs: 0,
        sync_ok: true,
    }
}

impl Disk for MemDisk {
    fn pread(&mut self, off: u64, buf: &mut [u8]) -> bool {
        self.reads.push((off, buf.len()));
        let end = off + buf.len() as u64;
        if self.fail_at.is_some_and(|(a, b)| off < b && a < end) || end > self.img.len() as u64 {
            return false;
        }
        buf.copy_from_slice(&self.img[off as usize..end as usize]);
        true
    }
    fn pwrite(&mut self, off: u64, buf: &[u8]) -> bool {
        self.writes += 1;
        let at = off as usize;
        self.img[at..at + buf.len()].copy_from_slice(buf);
        true
    }
    fn sync(&mut self) -> bool {
        self.syncs += 1;
        self.sync_ok
    }
}

fn le32(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap())
}

/// fw_common's tests/fat_images/<name>.sparse as a whole image.
fn image(name: &str) -> Vec<u8> {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../firmware/fw_common/tests/fat_images")
        .join(std::format!("{name}.sparse"));
    let raw = std::fs::read(&path).unwrap();
    assert_eq!(&raw[..8], b"VUXSPRS1", "{}", path.display());
    let mut img = std::vec![0u8; le32(&raw, 8) as usize * SECTOR];
    for rec in raw[12..].chunks(4 + SECTOR) {
        let at = le32(rec, 0) as usize * SECTOR;
        img[at..at + SECTOR].copy_from_slice(&rec[4..]);
    }
    img
}

const IMAGES: [&str; 5] = [
    "mkfs_s1",
    "mkfs_s8_1fat",
    "vuxtool_s1",
    "vuxtool_s8",
    "mkfs_lfn",
];

/// The volume's layout from its MBR and BPB.
struct Layout {
    boot: usize,
    fats: usize,
    fat_bytes: usize,
    fat: usize,
    data: usize,
}

fn layout(img: &[u8]) -> Layout {
    let boot = le32(img, 0x1C6) as usize * SECTOR;
    let reserved = u16::from_le_bytes([img[boot + 14], img[boot + 15]]) as usize;
    let fats = img[boot + 16] as usize;
    let fat_bytes = le32(img, boot + 36) as usize * SECTOR;
    let fat = boot + reserved * SECTOR;
    Layout {
        boot,
        fats,
        fat_bytes,
        fat,
        data: fat + fats * fat_bytes,
    }
}

impl Layout {
    fn entry(&self, img: &[u8], c: u32) -> u32 {
        le32(img, self.fat + 4 * c as usize) & 0x0FFF_FFFF
    }

    /// Cluster c's entry in every copy.
    fn set(&self, img: &mut [u8], c: u32, v: u32) {
        for copy in 0..self.fats {
            let at = self.fat + copy * self.fat_bytes + 4 * c as usize;
            img[at..at + 4].copy_from_slice(&v.to_le_bytes());
        }
    }

    /// The first n free clusters.
    fn free(&self, img: &[u8], n: usize) -> Vec<u32> {
        (2..(self.fat_bytes / 4) as u32)
            .filter(|&c| self.entry(img, c) == 0)
            .take(n)
            .collect()
    }

    /// The chain of the directory entry named name (8.3, 11 bytes) in the data area.
    fn chain(&self, img: &[u8], name: &[u8; 11]) -> Vec<u32> {
        let at = (self.data..img.len())
            .step_by(32)
            .find(|&at| &img[at..at + 11] == name && img[at + 11] & 0x08 == 0)
            .unwrap();
        let hi = u16::from_le_bytes([img[at + 20], img[at + 21]]) as u32;
        let lo = u16::from_le_bytes([img[at + 26], img[at + 27]]) as u32;
        let mut out = std::vec![hi << 16 | lo];
        while self.entry(img, *out.last().unwrap()) < 0x0FFF_FFF8 {
            out.push(self.entry(img, *out.last().unwrap()));
        }
        out
    }
}

/// fatcheck on d: the status, the lines after the FAT's size (the first when the image has
/// an MBR, held to the BPB here), the disk after it.
fn run(mut d: MemDisk, repair: bool) -> (i32, Vec<String>, MemDisk) {
    let mut lines = Vec::new();
    let mbr = d.img[510..512] == [0x55, 0xAA];
    let fat_kb = mbr.then(|| {
        let l = layout(&d.img);
        (l.fats * l.fat_bytes).div_ceil(1024)
    });
    let (mut chunk, mut bitmap) = (std::vec![0u8; CHUNK_BYTES], std::vec![0u8; BITMAP_BYTES]);
    let status = check(&mut d, repair, &mut chunk, &mut bitmap, &mut |l| {
        lines.push(String::from_utf8(l.to_vec()).unwrap())
    });
    if let Some(kb) = fat_kb {
        assert_eq!(
            lines.remove(0),
            std::format!("fatcheck: reading {kb} KB of FAT")
        );
    }
    (status, lines, d)
}

fn args(a: &[&str]) -> Option<(bool, String)> {
    parse_args(a.iter().map(|s| s.as_bytes()))
        .map(|a| (a.repair, String::from_utf8(a.device.to_vec()).unwrap()))
}

#[test]
fn arguments_are_an_optional_n_and_one_device() {
    assert_eq!(args(&["/dev/mmcblk0"]), Some((true, "/dev/mmcblk0".into())));
    assert_eq!(
        args(&["-n", "/dev/mmcblk0"]),
        Some((false, "/dev/mmcblk0".into()))
    );
    for bad in [
        &[][..],
        &["-n"],
        &["-x", "/dev/mmcblk0"],
        &["/dev/mmcblk0", "-n"],
        &["a", "b"],
        &["-n", "-n", "a"],
        &[""],
    ] {
        assert_eq!(args(bad), None, "{bad:?}");
    }
}

#[test]
fn sectors_are_byte_offsets_past_4_gb() {
    let mut d = disk(std::vec![0u8; 4 * SECTOR]);
    let mut buf = [0u8; SECTOR];
    // Past the image: the read fails, but its offset is the 64-bit one
    assert!(!Card(&mut d).read(0x0100_0000, &mut buf));
    assert_eq!(d.reads, [(0x2_0000_0000, SECTOR)]);
    assert!(Card(&mut d).write(3, &buf));
    assert_eq!(d.writes, 1);
}

#[test]
fn a_run_of_sectors_is_one_read_then_sector_by_sector_after_a_failure() {
    let img: Vec<u8> = (0..16 * SECTOR).map(|i| (i / SECTOR) as u8).collect();
    let mut d = disk(img.clone());
    let mut buf = std::vec![0u8; 8 * SECTOR + 100];
    assert_eq!(Card(&mut d).read_sectors(2, &mut buf), 8);
    assert_eq!(d.reads, [(2 * SECTOR as u64, 8 * SECTOR)]);
    assert_eq!(&buf[..8 * SECTOR], &img[2 * SECTOR..10 * SECTOR]);
    // Sector 5 fails: the whole read, then 2, 3, 4 and 5 one at a time
    d.reads.clear();
    d.fail_at = Some((5 * SECTOR as u64, 6 * SECTOR as u64));
    assert_eq!(Card(&mut d).read_sectors(2, &mut buf), 3);
    let offsets: Vec<u64> = d.reads.iter().map(|r| r.0 / SECTOR as u64).collect();
    assert_eq!(offsets, [2, 2, 3, 4, 5]);
}

#[test]
fn every_fixture_is_clean_and_left_alone() {
    for name in IMAGES {
        let img = image(name);
        for repair in [true, false] {
            let (status, lines, d) = run(disk(img.clone()), repair);
            assert_eq!(status, EXIT_CLEAN, "{name}: {lines:?}");
            assert_eq!(lines.len(), 1, "{name}: {lines:?}");
            assert!(
                lines[0].starts_with("fatcheck: clean, free clusters "),
                "{lines:?}"
            );
            assert!(!lines[0].contains("dirty"), "{lines:?}");
            // A repair may rewrite FSInfo's next-free hint (mkfs_s1's)
            if !repair {
                assert_eq!((d.writes, d.img == img), (0, true), "{name}");
            }
            assert_eq!(d.syncs, u32::from(repair), "{name}");
        }
    }
}

#[test]
fn the_dirty_bit_alone_is_cleared_unless_n() {
    let mut img = image("vuxtool_s8");
    let l = layout(&img);
    img[l.boot + DIRTY_AT] |= 1;
    let (status, lines, d) = run(disk(img.clone()), false);
    assert_eq!(status, EXIT_CLEAN);
    assert!(lines[0].ends_with(", dirty bit set"), "{lines:?}");
    assert_eq!((d.writes, d.img == img), (0, true));
    let (status, lines, d) = run(disk(img), true);
    assert_eq!(status, EXIT_CLEAN);
    assert!(lines[0].ends_with(", dirty bit cleared"), "{lines:?}");
    assert_eq!(d.img[l.boot + DIRTY_AT] & 1, 0);
    assert_eq!(d.syncs, 1);
    let (status, lines, _) = run(disk(d.img), true);
    assert_eq!((status, lines.len()), (EXIT_CLEAN, 1), "{lines:?}");
}

#[test]
fn lost_clusters_are_freed_and_said() {
    let mut img = image("mkfs_s1");
    let l = layout(&img);
    let lost = l.free(&img, 2);
    for &c in &lost {
        l.set(&mut img, c, 0x0FFF_FFFF);
    }
    img[l.boot + DIRTY_AT] |= 1;
    let (status, lines, _) = run(disk(img.clone()), false);
    assert_eq!(status, EXIT_PROBLEMS, "{lines:?}");
    assert_eq!(lines.last().unwrap(), "fatcheck: problems: 2 found");
    let (status, lines, d) = run(disk(img), true);
    assert_eq!(status, EXIT_REPAIRED, "{lines:?}");
    for c in &lost {
        assert!(
            lines.contains(&std::format!("fatcheck: lost cluster {c}")),
            "{lines:?}"
        );
        assert_eq!(l.entry(&d.img, *c), 0);
    }
    let last = lines.last().unwrap();
    assert!(
        last.starts_with("fatcheck: repaired, lost clusters freed: 2, free clusters "),
        "{last}"
    );
    assert!(last.ends_with(", dirty bit cleared"), "{last}");
    let (status, _, _) = run(disk(d.img), true);
    assert_eq!(status, EXIT_CLEAN);
}

#[test]
fn a_cross_link_is_a_problem_left_with_the_dirty_bit() {
    let mut img = image("mkfs_s1");
    let l = layout(&img);
    // B.BIN's second cluster becomes FRAG.BIN's last (sim/emu/test_fat_images.py's cross_link)
    let (b, frag) = (l.chain(&img, b"B       BIN"), l.chain(&img, b"FRAG    BIN"));
    l.set(&mut img, b[0], *frag.last().unwrap());
    img[l.boot + DIRTY_AT] |= 1;
    let (status, lines, d) = run(disk(img), true);
    assert_eq!(status, EXIT_PROBLEMS, "{lines:?}");
    assert!(
        lines.iter().any(|l| l.contains("cross-linked cluster")),
        "{lines:?}"
    );
    assert!(
        lines.last().unwrap().ends_with(" found, not repaired"),
        "{lines:?}"
    );
    assert_eq!(d.img[l.boot + DIRTY_AT] & 1, 1);
}

#[test]
fn findings_past_the_first_lines_are_counted() {
    let mut img = image("vuxtool_s8");
    let l = layout(&img);
    let n = MAX_LINES as usize + 5;
    for c in l.free(&img, n) {
        l.set(&mut img, c, 0x0FFF_FFFF);
    }
    let (status, lines, _) = run(disk(img), false);
    assert_eq!(status, EXIT_PROBLEMS);
    // MAX_LINES findings (FSInfo's stale free count one of them), then the count of the rest
    let shown = lines.len() - 2;
    assert_eq!(shown, MAX_LINES as usize, "{lines:?}");
    let more = (n + 1 - shown).to_string();
    assert_eq!(
        lines[shown],
        std::format!("fatcheck: {more} more not shown"),
        "{lines:?}"
    );
}

#[test]
fn errors_are_status_3() {
    // No MBR: nothing mounted, nothing synced
    let (status, lines, d) = run(disk(std::vec![0u8; 64 * SECTOR]), true);
    assert_eq!(status, EXIT_ERROR);
    assert_eq!(
        lines,
        ["fatcheck: error: no 55AA signature (MBR or boot sector)"]
    );
    assert_eq!(d.syncs, 0);
    // A read of the FAT fails
    let img = image("vuxtool_s8");
    let l = layout(&img);
    let mut d = disk(img);
    d.fail_at = Some((l.fat as u64, l.fat as u64 + 1));
    let (status, lines, _) = run(d, true);
    assert_eq!(status, EXIT_ERROR, "{lines:?}");
    let sector = l.fat / SECTOR;
    assert_eq!(
        lines.last().unwrap(),
        &std::format!("fatcheck: error: I/O error at sector {sector}")
    );
    // The repair's writes not on the card
    let mut img = image("vuxtool_s8");
    img[l.boot + DIRTY_AT] |= 1;
    let mut d = disk(img);
    d.sync_ok = false;
    let (status, lines, _) = run(d, true);
    assert_eq!(status, EXIT_ERROR);
    assert_eq!(
        lines,
        ["fatcheck: error: the writes did not reach the card (fsync)"]
    );
}

#[test]
fn a_device_that_does_not_open_is_an_error() {
    let line = |opened| {
        String::from_utf8(open_failed(b"/dev/mmcblk0", opened).as_bytes().to_vec()).unwrap()
    };
    assert_eq!(
        line(OPEN_BUSY),
        "fatcheck: error: /dev/mmcblk0 is in use (mounted?), not checked"
    );
    assert_eq!(line(-1), "fatcheck: error: /dev/mmcblk0: cannot open");
}

#[test]
fn a_line_is_cut_at_its_length() {
    let mut l = Line::new();
    for _ in 0..200 {
        l.put(b'x');
    }
    assert_eq!(l.as_bytes().len(), LINE_MAX);
    assert!(l.as_bytes().starts_with(b"fatcheck: x"));
}
