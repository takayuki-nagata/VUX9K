// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! Host tests of fw_common::fat on the card images in tests/fat_images/ (made by
//! mkfs.fat and mtools, and by vux_tool: sim/emu/test_fat_images.py), and on copies of
//! them with one field broken.

extern crate std;
use std::string::String;
use std::vec::Vec;

use fw_common::crc32_update;
use fw_common::fat::{to_short_name, BlockDevice, DirEntry, FatError, Volume, SECTOR};
use fw_common::header::{ImageHeader, HEADER_LEN};

/// A card image in memory. `fail_read`: the sector whose read fails. `far`: an LBA
/// past the image that reads as the image's boot sector (LBA 2048). `writes`: how many
/// writes reached the image; `write_limit`: how many may (power loss after that, every
/// later write fails). `corrupt`: a sector whose writes get one byte wrong.
pub struct MemDisk {
    pub img: Vec<u8>,
    pub fail_read: Option<u32>,
    pub far: Option<u32>,
    pub writes: u32,
    pub write_limit: Option<u32>,
    pub corrupt: Option<u32>,
}

fn disk(img: Vec<u8>) -> MemDisk {
    MemDisk {
        img,
        fail_read: None,
        far: None,
        writes: 0,
        write_limit: None,
        corrupt: None,
    }
}

impl BlockDevice for MemDisk {
    fn read(&mut self, lba: u32, buf: &mut [u8; SECTOR]) -> bool {
        let lba = if Some(lba) == self.far { 2048 } else { lba };
        let at = lba as usize * SECTOR;
        if Some(lba) == self.fail_read || at + SECTOR > self.img.len() {
            return false;
        }
        buf.copy_from_slice(&self.img[at..at + SECTOR]);
        true
    }
    fn write(&mut self, lba: u32, buf: &[u8; SECTOR]) -> bool {
        if self.write_limit.is_some_and(|n| self.writes >= n) {
            return false;
        }
        self.writes += 1;
        let at = lba as usize * SECTOR;
        self.img[at..at + SECTOR].copy_from_slice(buf);
        if Some(lba) == self.corrupt {
            self.img[at] ^= 1;
        }
        true
    }
}

fn le32(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap())
}

/// tests/fat_images/<name>.sparse as a whole image.
fn image(name: &str) -> Vec<u8> {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fat_images")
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

/// tests/fat_images/<name>.files: (path, size, crc32).
fn manifest(name: &str) -> Vec<(String, u32, u32)> {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fat_images")
        .join(std::format!("{name}.files"));
    std::fs::read_to_string(path)
        .unwrap()
        .lines()
        .map(|l| {
            let mut f = l.rsplitn(3, ' ');
            let crc = u32::from_str_radix(f.next().unwrap(), 16).unwrap();
            let size = f.next().unwrap().parse().unwrap();
            (f.next().unwrap().into(), size, crc)
        })
        .collect()
}

/// mkfs.fat/mtools images, and vux_tool's build_fat32_image ones.
const IMAGES: [&str; 4] = ["mkfs_s1", "mkfs_s8_1fat", "vuxtool_s1", "vuxtool_s8"];

fn mount(img: Vec<u8>) -> Result<Volume<MemDisk>, FatError> {
    Volume::mount(disk(img))
}

/// Read a file twice (sector by sector, and into a buffer), and with `fat-full` also
/// with `read_file_to`, which must give the same bytes or chain error (not an empty file's,
/// whose range reads no cluster; and not after a card error: it reads the FAT and the data
/// in another order, which leaves another FAT sector cached); its bytes.
fn read_file(vol: &mut Volume<MemDisk>, path: &str) -> Result<Vec<u8>, FatError> {
    let f = vol.open(path)?;
    let mut streamed = Vec::new();
    let r = vol.for_each_sector(&f, &mut |d| streamed.extend_from_slice(d));
    #[cfg(feature = "fat-full")]
    if f.size != 0 && !matches!(r, Err(FatError::Io(_))) {
        let mut direct = std::vec![0xAAu8; f.size as usize];
        assert_eq!(vol.read_file_to(&f, 0, &mut direct), r, "{path}");
        if r.is_ok() {
            assert_eq!(direct, streamed, "{path}");
        }
    }
    r?;
    let mut buf = std::vec![0xAAu8; f.size as usize + 3];
    assert_eq!(vol.read_to(&f, &mut buf)?, f.size as usize);
    assert_eq!(&buf[..f.size as usize], &streamed[..]);
    Ok(streamed)
}

#[test]
fn reads_every_file_the_tools_wrote() {
    for name in IMAGES {
        let mut vol = mount(image(name)).unwrap();
        let files = manifest(name);
        assert!(!files.is_empty());
        for (path, size, crc) in files {
            let data = read_file(&mut vol, &path).unwrap();
            assert_eq!(data.len() as u32, size, "{name} {path}");
            assert_eq!(
                crc32_update(&data, 0xFFFF_FFFF) ^ 0xFFFF_FFFF,
                crc,
                "{name} {path}"
            );
        }
    }
}

#[test]
fn second_stage_is_a_v4_image() {
    for name in IMAGES {
        let mut vol = mount(image(name)).unwrap();
        let data = read_file(&mut vol, "VUX9K/STAGE2.BIN").unwrap();
        let h = ImageHeader::parse(&data).unwrap();
        assert!(h.crc_matches(&data[HEADER_LEN..]), "{name}");
        assert_eq!(h.check(0x8000_0000, 0x80_0000), Ok(()));
    }
}

#[test]
fn geometry() {
    let vol = mount(image("mkfs_s1")).unwrap();
    assert_eq!((vol.partition_lba(), vol.cluster_bytes()), (2048, 512));
    let vol = mount(image("mkfs_s8_1fat")).unwrap();
    assert_eq!(vol.cluster_bytes(), 4096);
}

#[test]
fn paths_ignore_case_and_take_either_separator() {
    let mut vol = mount(image("mkfs_s1")).unwrap();
    let want = vol.open("VUX9K/SUB/X.TXT").unwrap();
    for p in [
        "/vux9k/sub/x.txt",
        "\\VUX9K\\Sub\\x.TXT",
        "VUX9K//SUB/X.TXT",
    ] {
        assert_eq!(vol.open(p).unwrap(), want, "{p}");
    }
    assert_eq!(vol.open("").unwrap(), vol.root());
    assert_eq!(read_file(&mut vol, "readme.txt").unwrap(), b"hello\n");
}

fn names(vol: &mut Volume<MemDisk>, dir: &DirEntry) -> Vec<String> {
    let mut out = Vec::new();
    let found = vol
        .find_entry(dir, &mut |e| {
            let mut buf = [0u8; 12];
            let n = e.display_name(&mut buf);
            out.push(String::from_utf8(buf[..n].to_vec()).unwrap());
            false
        })
        .unwrap();
    assert_eq!(found, None);
    out
}

#[test]
fn lists_directories_without_long_names_labels_or_deleted_entries() {
    let mut vol = mount(image("mkfs_s1")).unwrap();
    let root = vol.root();
    // The volume label and the deleted A.BIN aren't listed
    // FRAG.BIN took the deleted A.BIN's entry
    assert_eq!(
        names(&mut vol, &root),
        ["VUX9K", "FRAG.BIN", "B.BIN", "README.TXT"]
    );
    let dir = vol.open("VUX9K").unwrap();
    assert!(dir.is_dir());
    let listed = names(&mut vol, &dir);
    // More entries than one 512-byte cluster holds: the directory's chain was followed
    assert!(listed.len() > 16);
    assert_eq!(
        &listed[..5],
        [".", "..", "STAGE2.BIN", "STAGE2.OLD", "LONGFI~1.TXT"]
    );
    assert_eq!(&listed[listed.len() - 2..], ["SUB", "ARATHE~1.DAT"]);
    let stop = vol
        .find_entry(&dir, &mut |e| e.name == *b"F03     DAT")
        .unwrap();
    assert_eq!(stop.unwrap().size, 1);
}

#[test]
fn short_names() {
    assert_eq!(to_short_name("stage2.bin"), Some(*b"STAGE2  BIN"));
    assert_eq!(to_short_name("VUX9K"), Some(*b"VUX9K      "));
    assert_eq!(to_short_name("A~1.b"), Some(*b"A~1     B  "));
    assert_eq!(to_short_name("12345678.123"), Some(*b"12345678123"));
    for bad in [
        "",
        ".",
        "..",
        ".BIN",
        "A.",
        "123456789",
        "A.1234",
        "A.B.C",
        "A B",
        "A*",
        "Ä",
    ] {
        assert_eq!(to_short_name(bad), None, "{bad}");
    }
    let mut buf = [0u8; 12];
    let e = DirEntryName(*b"READ    ME ");
    let n = e.show(&mut buf);
    assert_eq!(&buf[..n], b"READ.ME");
    let e = DirEntryName(*b"NOEXT      ");
    let n = e.show(&mut buf);
    assert_eq!(&buf[..n], b"NOEXT");
}

/// display_name of an entry with this name (found on an image, renamed).
struct DirEntryName([u8; 11]);
impl DirEntryName {
    fn show(&self, out: &mut [u8; 12]) -> usize {
        let mut vol = mount(image("mkfs_s1")).unwrap();
        let mut e = vol.open("B.BIN").unwrap();
        e.name = self.0;
        e.display_name(out)
    }
}

#[test]
fn errors_on_paths_and_types() {
    let mut vol = mount(image("mkfs_s1")).unwrap();
    assert_eq!(vol.open("VUX9K/NOPE.BIN"), Err(FatError::NotFound));
    assert_eq!(vol.open("VUX9K/STAGE2.BIN/X"), Err(FatError::WrongType));
    assert_eq!(vol.open("VUX9K/Long File Name.txt"), Err(FatError::BadName));
    let dir = vol.open("VUX9K").unwrap();
    assert_eq!(
        vol.for_each_sector(&dir, &mut |_| ()),
        Err(FatError::WrongType)
    );
    let file = vol.open("B.BIN").unwrap();
    assert_eq!(
        vol.find_entry(&file, &mut |_| true),
        Err(FatError::WrongType)
    );
    let mut small = [0u8; 599];
    assert_eq!(vol.read_to(&file, &mut small), Err(FatError::TooBig));
}

// ----- Broken images -------------------------------------------------------------

const PART: usize = 2048 * SECTOR;

fn patch(img: &mut [u8], at: usize, bytes: &[u8]) {
    img[at..at + bytes.len()].copy_from_slice(bytes);
}

/// Byte offset of the directory entry named `name` (the first one in the data area that
/// is neither a long name nor the volume label, which share the volume's name).
fn entry_at(img: &[u8], name: &[u8; 11]) -> usize {
    (PART..img.len())
        .step_by(32)
        .find(|&at| &img[at..at + 11] == name && img[at + 11] & 0x08 == 0)
        .unwrap()
}

/// Byte offset of cluster `c`'s entry in the first FAT.
fn fat_at(img: &[u8], c: u32) -> usize {
    let reserved = u16::from_le_bytes([img[PART + 14], img[PART + 15]]) as usize;
    PART + reserved * SECTOR + 4 * c as usize
}

fn first_cluster(img: &[u8], name: &[u8; 11]) -> u32 {
    let e = entry_at(img, name);
    (u16::from_le_bytes([img[e + 20], img[e + 21]]) as u32) << 16
        | u16::from_le_bytes([img[e + 26], img[e + 27]]) as u32
}

#[test]
fn mount_rejects_what_is_not_fat32() {
    let cases: [(fn(&mut Vec<u8>), FatError); 14] = [
        (|i| patch(i, 510, &[0, 0]), FatError::NoSignature),
        (|i| patch(i, PART + 510, &[0, 0]), FatError::NoSignature),
        (|i| patch(i, 446 + 4, &[0]), FatError::NoPartition),
        (|i| patch(i, 446 + 4, &[0x07]), FatError::NotFat32),
        (|i| patch(i, 446 + 4, &[0x0E]), FatError::NotFat32),
        (|i| patch(i, PART + 22, &[1, 0]), FatError::NotFat32),
        (|i| patch(i, PART + 17, &[0, 2]), FatError::NotFat32),
        (|i| patch(i, PART + 11, &[0, 4]), FatError::BadBpb),
        (|i| patch(i, PART + 13, &[3]), FatError::BadBpb),
        (|i| patch(i, PART + 14, &[0, 0]), FatError::BadBpb),
        (|i| patch(i, PART + 16, &[3]), FatError::BadBpb),
        (|i| patch(i, PART + 36, &[0, 0, 0, 0]), FatError::BadBpb),
        // Total sectors below the FATs' end, and FATs too short for the clusters
        (|i| patch(i, PART + 19, &[16, 0]), FatError::BadBpb),
        (|i| patch(i, PART + 36, &[1, 0, 0, 0]), FatError::BadBpb),
    ];
    for (n, (break_it, want)) in cases.into_iter().enumerate() {
        let mut img = image("mkfs_s1");
        break_it(&mut img);
        assert_eq!(mount(img).err(), Some(want), "case {n}");
    }
    // Root cluster outside the volume, and a partition that ends past LBA 2^32
    for (at, bytes) in [(PART + 44, [1, 0, 0, 0]), (446 + 8, [0, 0xF0, 0xFF, 0xFF])] {
        let mut img = image("mkfs_s1");
        patch(&mut img, at, &bytes);
        if at == 446 + 8 {
            // The entry now points near the end of the 32-bit LBAs, where the disk shows
            // the boot sector again: the partition would end past LBA 2^32
            let d = MemDisk {
                far: Some(0xFFFF_F000),
                ..disk(img)
            };
            assert_eq!(Volume::mount(d).err(), Some(FatError::BadBpb), "past 2^32");
        } else {
            assert_eq!(mount(img).err(), Some(FatError::BadBpb), "root");
        }
    }
}

#[test]
fn mount_rejects_too_many_clusters_and_unmirrored_fats() {
    // 0x100F_BFE0 clusters (over FAT32's 0x0FFF_FFF5) with a FAT big enough for them, on a
    // partition that still ends below LBA 2^32: only the cluster cap refuses it
    let mut img = image("mkfs_s1");
    patch(&mut img, PART + 19, &[0, 0]);
    patch(&mut img, PART + 32, &0x1050_0000u32.to_le_bytes());
    patch(&mut img, PART + 36, &0x0020_2000u32.to_le_bytes());
    assert_eq!(mount(img).err(), Some(FatError::BadBpb));
    // ExtFlags bit 7: only one FAT copy is active
    let mut img = image("mkfs_s1");
    patch(&mut img, PART + 40, &[0x80, 0]);
    assert_eq!(mount(img).err(), Some(FatError::BadBpb));
}

#[test]
fn total_sectors_from_either_field() {
    // TotSec32 instead of TotSec16 (which mkfs.fat uses when the count fits)
    let mut img = image("mkfs_s1");
    let total = u16::from_le_bytes([img[PART + 19], img[PART + 20]]) as u32;
    patch(&mut img, PART + 19, &[0, 0]);
    patch(&mut img, PART + 32, &total.to_le_bytes());
    let mut vol = mount(img).unwrap();
    assert_eq!(read_file(&mut vol, "readme.txt").unwrap(), b"hello\n");
}

#[test]
fn card_errors_name_the_sector() {
    for lba in [0, 2048] {
        let d = MemDisk {
            fail_read: Some(lba),
            ..disk(image("mkfs_s1"))
        };
        assert_eq!(Volume::mount(d).err(), Some(FatError::Io(lba)));
    }
    let mut vol = mount(image("mkfs_s1")).unwrap();
    let f = vol.open("FRAG.BIN").unwrap();
    // The image's first data sector, then a FAT sector
    let data_lba = {
        let img = &vol.device().img;
        let reserved = u16::from_le_bytes([img[PART + 14], img[PART + 15]]) as u32;
        2048 + reserved + 2 * le32(img, PART + 36)
    };
    for lba in [data_lba + f.cluster - 2, 2048 + 32] {
        vol.device().fail_read = Some(lba);
        assert_eq!(read_file(&mut vol, "FRAG.BIN"), Err(FatError::Io(lba)));
    }
}

#[test]
fn broken_chains_are_reported() {
    let name = b"FRAG    BIN";
    let img = image("mkfs_s1");
    let c = first_cluster(&img, name);
    let fat = fat_at(&img, c);
    let cases: [(usize, u32, FatError); 4] = [
        // next cluster 1 (reserved), free, past the volume: the chain leaves it
        (fat, 1, FatError::BadChain(c)),
        (fat, 0, FatError::BadChain(c)),
        (fat, 0x0FFF_FFF0, FatError::BadChain(c)),
        // end of chain after the first cluster: too short for the size
        (fat, 0x0FFF_FFFF, FatError::BadChain(c)),
    ];
    for (at, value, want) in cases {
        let mut img = image("mkfs_s1");
        patch(&mut img, at, &value.to_le_bytes());
        let mut vol = mount(img).unwrap();
        assert_eq!(read_file(&mut vol, "FRAG.BIN"), Err(want), "{value:#x}");
    }

    // A size smaller than the chain: the chain runs on past it
    let mut img = image("mkfs_s1");
    let e = entry_at(&img, name);
    patch(&mut img, e + 28, &512u32.to_le_bytes());
    let mut vol = mount(img).unwrap();
    assert_eq!(read_file(&mut vol, "FRAG.BIN"), Err(FatError::BadChain(c)));

    // A loop: the last cluster points back to the first. The size runs out first.
    let mut img = image("mkfs_s1");
    let mut last = c;
    loop {
        let next = le32(&img, fat_at(&img, last)) & 0x0FFF_FFFF;
        if next >= 0x0FFF_FFF8 {
            break;
        }
        last = next;
    }
    let at = fat_at(&img, last);
    patch(&mut img, at, &c.to_le_bytes());
    let mut vol = mount(img).unwrap();
    assert_eq!(
        read_file(&mut vol, "FRAG.BIN"),
        Err(FatError::BadChain(last))
    );

    // Empty file with a cluster; file whose first cluster is outside the volume
    for (size, cluster, want) in [
        (0u32, c, FatError::BadChain(c)),
        (600, 1, FatError::BadChain(1)),
    ] {
        let mut img = image("mkfs_s1");
        let e = entry_at(&img, name);
        patch(&mut img, e + 28, &size.to_le_bytes());
        patch(&mut img, e + 20, &((cluster >> 16) as u16).to_le_bytes());
        patch(&mut img, e + 26, &(cluster as u16).to_le_bytes());
        let mut vol = mount(img).unwrap();
        assert_eq!(read_file(&mut vol, "FRAG.BIN"), Err(want));
    }
}

#[test]
fn broken_directory_chains_are_reported() {
    // VUX9K's chain loops back on itself: a lookup that finds nothing stops
    let mut img = image("mkfs_s1");
    let d = first_cluster(&img, b"VUX9K      ");
    let mut last = d;
    loop {
        let next = le32(&img, fat_at(&img, last)) & 0x0FFF_FFFF;
        if next >= 0x0FFF_FFF8 {
            break;
        }
        last = next;
    }
    // Make the directory's end marker unreachable (no free entry before the loop closes)
    let mut vol_img = img.clone();
    patch(&mut vol_img, fat_at(&img, last), &d.to_le_bytes());
    let data_start = {
        let reserved = u16::from_le_bytes([img[PART + 14], img[PART + 15]]) as usize;
        PART + (reserved + 2 * le32(&img, PART + 36) as usize) * SECTOR
    };
    let last_dir = data_start + (last as usize - 2) * SECTOR;
    for at in (last_dir..last_dir + SECTOR).step_by(32) {
        if vol_img[at] == 0 {
            vol_img[at] = 0xE5;
        }
    }
    let mut vol = mount(vol_img).unwrap();
    assert!(matches!(
        vol.open("VUX9K/NOPE.BIN"),
        Err(FatError::BadChain(_))
    ));

    // A directory chain that leaves the volume
    let at = fat_at(&img, d);
    patch(&mut img, at, &1u32.to_le_bytes());
    let mut vol = mount(img).unwrap();
    assert_eq!(vol.open("VUX9K/SUB"), Err(FatError::BadChain(d)));
}

#[test]
fn directories_without_clusters_or_end_marker() {
    // A directory entry whose first cluster is 0 (outside the volume)
    let mut img = image("mkfs_s1");
    let e = entry_at(&img, b"VUX9K      ");
    patch(&mut img, e + 20, &[0, 0]);
    patch(&mut img, e + 26, &[0, 0]);
    let mut vol = mount(img).unwrap();
    assert_eq!(vol.open("VUX9K/STAGE2.BIN"), Err(FatError::BadChain(0)));

    // Every entry of the root's only cluster in use: the chain's end ends the lookup
    let mut img = image("mkfs_s1");
    let root = data_start(&img);
    for at in (root..root + SECTOR).step_by(32) {
        if img[at] == 0 {
            img[at] = 0xE5;
        }
    }
    let mut vol = mount(img).unwrap();
    assert_eq!(vol.open("NOPE.BIN"), Err(FatError::NotFound));
}

/// Byte offset of the data area (cluster 2).
fn data_start(img: &[u8]) -> usize {
    let reserved = u16::from_le_bytes([img[PART + 14], img[PART + 15]]) as usize;
    PART + (reserved + 2 * le32(img, PART + 36) as usize) * SECTOR
}

#[test]
fn errors_at_a_chains_end_and_in_directories() {
    // The last cluster's FAT entry is free instead of end-of-chain
    let mut img = image("mkfs_s1");
    let c = first_cluster(&img, b"FRAG    BIN");
    let mut last = c;
    loop {
        let next = le32(&img, fat_at(&img, last)) & 0x0FFF_FFFF;
        if next >= 0x0FFF_FFF8 {
            break;
        }
        last = next;
    }
    let at = fat_at(&img, last);
    patch(&mut img, at, &0u32.to_le_bytes());
    let mut vol = mount(img).unwrap();
    assert_eq!(
        read_file(&mut vol, "FRAG.BIN"),
        Err(FatError::BadChain(last))
    );

    // A card error in a directory, and in read_to
    let mut vol = mount(image("mkfs_s1")).unwrap();
    let root_lba = (data_start(&vol.device().img) / SECTOR) as u32;
    let f = vol.open("B.BIN").unwrap();
    vol.device().fail_read = Some(root_lba);
    assert_eq!(vol.open("B.BIN"), Err(FatError::Io(root_lba)));
    let lba = root_lba + f.cluster - 2;
    vol.device().fail_read = Some(lba);
    let mut buf = [0u8; 600];
    assert_eq!(vol.read_to(&f, &mut buf), Err(FatError::Io(lba)));
}

// ----- Long reads (feature fat-full) ---------------------------------------------

#[cfg(feature = "fat-full")]
mod read_file_to {
    use super::*;

    /// A card that records each `read_sectors` (first LBA, sectors) and fails the reads of
    /// `fail` (both kinds).
    struct Runs {
        disk: MemDisk,
        runs: Vec<(u32, usize)>,
    }

    impl BlockDevice for Runs {
        fn read(&mut self, lba: u32, buf: &mut [u8; SECTOR]) -> bool {
            self.disk.read(lba, buf)
        }
        fn write(&mut self, lba: u32, buf: &[u8; SECTOR]) -> bool {
            self.disk.write(lba, buf)
        }
        fn read_sectors(&mut self, lba: u32, dst: &mut [u8]) -> usize {
            self.runs.push((lba, dst.len() / SECTOR));
            let mut n = 0;
            for chunk in dst.chunks_exact_mut(SECTOR) {
                if !self.disk.read(lba + n as u32, chunk.try_into().unwrap()) {
                    break;
                }
                n += 1;
            }
            n
        }
    }

    fn mount_runs(img: Vec<u8>) -> Volume<Runs> {
        Volume::mount(Runs {
            disk: disk(img),
            runs: Vec::new(),
        })
        .unwrap()
    }

    /// Bytes `from..from + len` of `f` by read_file_to, and the runs it read.
    fn range(
        vol: &mut Volume<Runs>,
        f: &DirEntry,
        from: u32,
        len: usize,
    ) -> Result<(Vec<u8>, Vec<(u32, usize)>), FatError> {
        vol.device().runs.clear();
        // One more byte: it must stay as it is
        let mut buf = std::vec![0xAAu8; len + 1];
        vol.read_file_to(f, from, &mut buf[..len])?;
        assert_eq!(buf[len], 0xAA);
        buf.truncate(len);
        Ok((buf, core::mem::take(&mut vol.device().runs)))
    }

    /// Every file of every image, whole and in ranges that start and end in the middle of
    /// sectors and clusters, at their edges, and at the file's ends.
    #[test]
    fn ranges_read_what_the_file_holds() {
        for name in IMAGES {
            let mut vol = mount_runs(image(name));
            for (path, size, _) in manifest(name) {
                let f = vol.open(&path).unwrap();
                let mut whole = Vec::new();
                vol.for_each_sector(&f, &mut |d| whole.extend_from_slice(d))
                    .unwrap();
                let mut cuts: Vec<u32> = [0, 1, 64, 511, 512, 513, 4095, 4096, 4097, 5000]
                    .into_iter()
                    .chain([size / 2, size.saturating_sub(1), size])
                    .filter(|&c| c <= size)
                    .collect();
                cuts.sort();
                cuts.dedup();
                for &from in &cuts {
                    for &to in cuts.iter().filter(|&&t| t >= from) {
                        let (got, _) = range(&mut vol, &f, from, (to - from) as usize).unwrap();
                        assert_eq!(
                            got,
                            whole[from as usize..to as usize],
                            "{name} {path} {from}..{to}"
                        );
                    }
                }
            }
        }
    }

    /// Whole sectors go in runs of consecutive clusters, the cut ones through the buffer.
    #[test]
    fn runs_follow_the_clusters() {
        // FRAG.BIN (5000 bytes, 1-sector clusters) is in pieces
        let img = image("mkfs_s1");
        let mut chain = Vec::new();
        let mut c = first_cluster(&img, b"FRAG    BIN");
        while c < 0x0FFF_FFF8 {
            chain.push(c);
            c = le32(&img, fat_at(&img, c)) & 0x0FFF_FFFF;
        }
        assert_eq!(chain.len(), 10);
        let mut vol = mount_runs(img);
        let data_lba = (data_start(&vol.device().disk.img) / SECTOR) as u32;
        let f = vol.open("FRAG.BIN").unwrap();
        // The runs the chain makes of its first 9 sectors (the 10th is cut)
        let mut want: Vec<(u32, usize)> = Vec::new();
        for (i, &c) in chain[..9].iter().enumerate() {
            match want.last_mut() {
                Some((_, n)) if i > 0 && c == chain[i - 1] + 1 => *n += 1,
                _ => want.push((data_lba + c - 2, 1)),
            }
        }
        assert!(want.len() > 1, "FRAG.BIN is not fragmented: {chain:?}");
        let (_, runs) = range(&mut vol, &f, 0, 5000).unwrap();
        let runs: Vec<_> = runs.into_iter().filter(|r| r.1 != 0).collect();
        assert_eq!(runs, want);
        // A range inside one sector reads no run
        let (_, runs) = range(&mut vol, &f, 600, 10).unwrap();
        assert!(runs.iter().all(|r| r.1 == 0), "{runs:?}");

        // A file of whole clusters in one piece: one run (8-sector clusters)
        let mut vol = mount_runs(image("vuxtool_s8"));
        let root = vol.root();
        let data: Vec<u8> = (0..3 * 4096u32).map(|i| (i % 253) as u8).collect();
        let f = vol.create(&root, b"WHOLE   BIN", &data).unwrap();
        let (got, runs) = range(&mut vol, &f, 0, data.len()).unwrap();
        assert_eq!(got, data);
        let runs: Vec<_> = runs.into_iter().filter(|r| r.1 != 0).collect();
        assert_eq!(runs.len(), 1);
        assert_eq!(runs[0].1, 24);
        // Made in two pieces: a file in the hole another one left (a new mount looks for
        // free clusters from the start), and past it
        let small = vol.create(&root, b"SMALL   BIN", &data[..4096]).unwrap();
        vol.create(&root, b"AFTER   BIN", &data[..10]).unwrap();
        vol.remove(&small).unwrap();
        let img = core::mem::take(&mut vol.device().disk.img);
        let mut vol = mount_runs(img);
        let split: Vec<u8> = (0..9000u32).map(|i| (i % 249) as u8).collect();
        let f = vol.create(&root, b"SPLIT   BIN", &split).unwrap();
        let (got, runs) = range(&mut vol, &f, 0, split.len()).unwrap();
        assert_eq!(got, split);
        let runs: Vec<_> = runs.into_iter().filter(|r| r.1 != 0).collect();
        // 8 sectors in the hole, then 9 more (the last one cut) after AFTER.BIN
        assert_eq!(runs.len(), 2, "{runs:?}");
        assert_eq!((runs[0].1, runs[1].1), (8, 9));
        // From the middle of the second piece
        let (got, _) = range(&mut vol, &f, 5000, 4000).unwrap();
        assert_eq!(got, split[5000..]);
    }

    #[test]
    fn ranges_past_the_file_and_empty_ones() {
        let mut vol = mount_runs(image("mkfs_s1"));
        let f = vol.open("B.BIN").unwrap();
        assert_eq!(range(&mut vol, &f, 0, 601), Err(FatError::TooBig));
        assert_eq!(range(&mut vol, &f, 601, 0), Err(FatError::TooBig));
        assert_eq!(range(&mut vol, &f, 1, 600), Err(FatError::TooBig));
        assert_eq!(range(&mut vol, &f, 600, 0), Ok((Vec::new(), Vec::new())));
        // A directory is an empty file here
        let d = vol.open("VUX9K").unwrap();
        assert_eq!(range(&mut vol, &d, 0, 1), Err(FatError::TooBig));
        // An empty range reads nothing, not even the chain
        let empty = vol.open("VUX9K/EMPTY.DAT").unwrap();
        assert_eq!(range(&mut vol, &empty, 0, 0), Ok((Vec::new(), Vec::new())));
    }

    #[test]
    fn chains_are_checked_as_far_as_the_range_reaches() {
        let name = b"FRAG    BIN";
        let img = image("mkfs_s1");
        let c = first_cluster(&img, name);
        let second = le32(&img, fat_at(&img, c)) & 0x0FFF_FFFF;
        // The chain ends after its second cluster: the first two read, more is too short
        let mut short = img.clone();
        patch(
            &mut short,
            fat_at(&img, second),
            &0x0FFF_FFFFu32.to_le_bytes(),
        );
        let mut vol = mount_runs(short);
        let f = vol.open("FRAG.BIN").unwrap();
        assert!(range(&mut vol, &f, 0, 1024).is_ok());
        assert!(range(&mut vol, &f, 100, 924).is_ok());
        assert_eq!(
            range(&mut vol, &f, 0, 1025),
            Err(FatError::BadChain(second))
        );
        assert_eq!(
            range(&mut vol, &f, 2000, 10),
            Err(FatError::BadChain(second))
        );
        // Too long: only a range to the file's end sees it
        let mut long = img.clone();
        let e = entry_at(&long, name);
        patch(&mut long, e + 28, &1000u32.to_le_bytes());
        let mut vol = mount_runs(long);
        let f = vol.open("FRAG.BIN").unwrap();
        assert!(range(&mut vol, &f, 0, 999).is_ok());
        assert_eq!(
            range(&mut vol, &f, 0, 1000),
            Err(FatError::BadChain(second))
        );
        assert_eq!(range(&mut vol, &f, 999, 1), Err(FatError::BadChain(second)));
        // A first cluster outside the volume
        let mut out = img.clone();
        let e = entry_at(&out, name);
        patch(&mut out, e + 26, &1u16.to_le_bytes());
        patch(&mut out, e + 20, &0u16.to_le_bytes());
        let mut vol = mount_runs(out);
        let f = vol.open("FRAG.BIN").unwrap();
        assert_eq!(range(&mut vol, &f, 0, 1), Err(FatError::BadChain(1)));
    }

    #[test]
    fn card_errors_name_the_sector() {
        let img = image("vuxtool_s8");
        let mut vol = mount_runs(img);
        let f = vol.open("APPS/BIG.BIN").unwrap();
        let first = (data_start(&vol.device().disk.img) / SECTOR) as u32 + ((f.cluster - 2) << 3);
        // In a run (its first sector and a later one), and a cut sector
        for (lba, from, len) in [
            (first, 0, 20000),
            (first + 13, 0, 20000),
            (first + 39, 0, 20000),
            (first, 3, 100),
        ] {
            vol.device().disk.fail_read = Some(lba);
            assert_eq!(
                range(&mut vol, &f, from, len),
                Err(FatError::Io(lba)),
                "{lba}"
            );
        }
        vol.device().disk.fail_read = None;
        assert!(range(&mut vol, &f, 0, 20000).is_ok());
    }
}

// ----- Writes (feature fat-write) ------------------------------------------------

#[cfg(feature = "fat-write")]
mod write {
    use super::*;
    use fw_common::boot::check_stage2;
    use fw_common::fat::stage2::{
        self, install, load_file, select_boot, BootError, Which, Window, BIN, NEW, OLD,
    };
    use fw_common::header::{ImageError, MODE_HACK, MODE_RISCV};
    use std::collections::BTreeSet;

    const PSRAM: Window = Window {
        base: 0x8000_0000,
        len: 0x80_0000,
    };
    const S2: u32 = 0x8070_0000;

    /// A VUX9 v4 file: `n` payload bytes from `seed`, loading at S2.
    fn v4_image(n: usize, seed: u8, version: u32) -> Vec<u8> {
        let payload: Vec<u8> = (0..n).map(|i| (i as u8).wrapping_mul(13) ^ seed).collect();
        let mut f = std::vec![0u8; HEADER_LEN];
        let mut put = |at: usize, v: u32| f[at..at + 4].copy_from_slice(&v.to_le_bytes());
        put(0, 0x5655_5839);
        put(4, 4);
        put(8, MODE_RISCV);
        put(12, n as u32);
        put(16, S2);
        put(20, S2);
        put(24, crc32_update(&payload, 0xFFFF_FFFF) ^ 0xFFFF_FFFF);
        put(28, version);
        f.extend_from_slice(&payload);
        f
    }

    /// What select_boot starts on this image: which file, its version and payload (any
    /// version: the fixtures' second stages are older than the first stage's gate).
    fn boot(img: Vec<u8>) -> Result<(Which, u32, Vec<u8>), (BootError, BootError)> {
        boot_accepting(img, |_| Ok(()))
    }

    fn boot_accepting(
        img: Vec<u8>,
        accept: fn(&ImageHeader) -> Result<(), BootError>,
    ) -> Result<(Which, u32, Vec<u8>), (BootError, BootError)> {
        let mut vol = mount(img).unwrap();
        let mut payload = Vec::new();
        let (which, h) = select_boot(
            &mut vol,
            PSRAM,
            &mut |addr, d| {
                if addr == S2 {
                    // .OLD after a .BIN that failed part way
                    payload.clear();
                }
                assert_eq!((addr - S2) as usize, payload.len());
                payload.extend_from_slice(d);
            },
            accept,
        )?;
        Ok((which, h.version, payload))
    }

    fn file(vol: &mut Volume<MemDisk>, name: &[u8; 11]) -> Option<DirEntry> {
        let dir = vol.open("VUX9K").unwrap();
        vol.find(&dir, name).unwrap()
    }

    // The volume's layout, read from the image itself (not through fw_common)
    struct Layout {
        fat: usize,
        fat_bytes: usize,
        fats: usize,
        data: usize,
        cluster: usize,
        clusters: u32,
        root: u32,
    }

    fn layout(img: &[u8]) -> Layout {
        let b = &img[PART..];
        let w = |at: usize| u16::from_le_bytes([b[at], b[at + 1]]) as usize;
        let total = if w(19) != 0 {
            w(19)
        } else {
            le32(b, 32) as usize
        };
        let fat_sectors = le32(b, 36) as usize;
        let meta = w(14) + b[16] as usize * fat_sectors;
        Layout {
            fat: PART + w(14) * SECTOR,
            fat_bytes: fat_sectors * SECTOR,
            fats: b[16] as usize,
            data: PART + meta * SECTOR,
            cluster: b[13] as usize * SECTOR,
            clusters: ((total - meta) / b[13] as usize) as u32,
            root: le32(b, 44),
        }
    }

    fn chain(img: &[u8], l: &Layout, first: u32) -> Vec<u32> {
        let mut out = Vec::new();
        let mut c = first;
        while (2..l.clusters + 2).contains(&c) {
            assert!(!out.contains(&c), "loop at {c}");
            out.push(c);
            c = le32(img, l.fat + 4 * c as usize) & 0x0FFF_FFFF;
        }
        assert!(
            first == 0 || c >= 0x0FFF_FFF8,
            "chain from {first} ends in {c:#x}"
        );
        out
    }

    /// Clusters the directory tree uses (raw directory walk). Every directory but the
    /// root starts with `.` (itself) and `..` (its parent, 0 for the root).
    fn reachable(img: &[u8], l: &Layout, dir: u32, out: &mut BTreeSet<u32>) {
        walk_tree(img, l, dir, 0, out)
    }

    fn walk_tree(img: &[u8], l: &Layout, dir: u32, parent: u32, out: &mut BTreeSet<u32>) {
        let clusters = chain(img, l, dir);
        out.extend(&clusters);
        if dir != l.root {
            let at = l.data + (clusters[0] as usize - 2) * l.cluster;
            let up = if parent == l.root { 0 } else { parent };
            for (slot, name, cluster) in [(0, b".          ", dir), (1, b"..         ", up)] {
                let e = &img[at + 32 * slot..at + 32 * slot + 32];
                let first = (u16::from_le_bytes([e[20], e[21]]) as u32) << 16
                    | u16::from_le_bytes([e[26], e[27]]) as u32;
                assert_eq!((&e[..11], e[11] & 0x10, first), (&name[..], 0x10, cluster));
            }
        }
        for c in clusters {
            let at = l.data + (c as usize - 2) * l.cluster;
            for e in img[at..at + l.cluster].chunks(32) {
                if e[0] == 0 {
                    return;
                }
                if e[0] == 0xE5 || e[11] == 0x0F || e[11] & 0x08 != 0 || e[0] == b'.' {
                    continue;
                }
                let first = (u16::from_le_bytes([e[20], e[21]]) as u32) << 16
                    | u16::from_le_bytes([e[26], e[27]]) as u32;
                if e[11] & 0x10 != 0 {
                    walk_tree(img, l, first, dir, out);
                } else {
                    let ch = chain(img, l, first);
                    let size = le32(e, 28) as usize;
                    assert_eq!(ch.len(), size.div_ceil(l.cluster), "{:?}", &e[..11]);
                    out.extend(ch);
                }
            }
        }
    }

    /// What fsck would check: equal FAT copies, every used cluster reachable exactly once
    /// (no lost clusters), FSInfo's counts unknown once anything changed.
    fn consistent(img: &[u8], changed: bool) {
        let l = layout(img);
        if l.fats == 2 {
            assert!(
                img[l.fat..l.fat + l.fat_bytes]
                    == img[l.fat + l.fat_bytes..l.fat + 2 * l.fat_bytes]
            );
        }
        let used: BTreeSet<u32> = (2..l.clusters + 2)
            .filter(|&c| le32(img, l.fat + 4 * c as usize) & 0x0FFF_FFFF != 0)
            .collect();
        let mut seen = BTreeSet::new();
        reachable(img, &l, l.root, &mut seen);
        assert_eq!(used, seen, "lost or doubly used clusters");
        let fsinfo = PART + u16::from_le_bytes([img[PART + 48], img[PART + 49]]) as usize * SECTOR;
        if changed {
            assert_eq!(&img[fsinfo + 488..fsinfo + 496], &[0xFF; 8]);
        }
    }

    #[test]
    fn install_keeps_the_previous_second_stage() {
        for name in IMAGES {
            let img = image(name);
            consistent(&img, false);
            let (which, first, old_payload) = boot(img.clone()).unwrap();
            assert_eq!(which, Which::Bin);
            // Over 128 clusters on mkfs_s1: the chain crosses FAT sectors
            let new = v4_image(70_000, 1, 17);
            let mut vol = mount(img).unwrap();
            install(&mut vol, PSRAM, &new).unwrap();
            assert_eq!(file(&mut vol, &NEW), None);
            let img = vol.device().img.clone();
            consistent(&img, true);
            assert_eq!(
                boot(img.clone()).unwrap(),
                (Which::Bin, 17, new[HEADER_LEN..].to_vec())
            );
            // The previous .BIN is .OLD now
            let mut vol = mount(img).unwrap();
            let old = file(&mut vol, &OLD).unwrap();
            let h = load_file(&mut vol, &old, PSRAM, &mut |_, _| ()).unwrap();
            assert_eq!(h.version, first, "{name}");
            assert_eq!(old.size as usize, old_payload.len() + HEADER_LEN);

            // Again: the first new one becomes .OLD, the previous .OLD's clusters are freed
            let newer = v4_image(600, 2, 18);
            install(&mut vol, PSRAM, &newer).unwrap();
            let img = vol.device().img.clone();
            consistent(&img, true);
            assert_eq!(boot(img.clone()).unwrap().1, 18);
            let mut vol = mount(img).unwrap();
            let old = file(&mut vol, &OLD).unwrap();
            assert_eq!(
                load_file(&mut vol, &old, PSRAM, &mut |_, _| ())
                    .unwrap()
                    .version,
                17
            );
        }
    }

    /// Install `new` on `img` with the card cut off after `limit` writes (None: never);
    /// the image as the cut left it, and whether the install finished.
    fn cut_install(img: Vec<u8>, new: &[u8], limit: Option<u32>) -> (Vec<u8>, bool) {
        let mut vol = Volume::mount(MemDisk {
            write_limit: limit,
            ..disk(img)
        })
        .unwrap();
        let done = install(&mut vol, PSRAM, new).is_ok();
        (std::mem::take(&mut vol.device().img), done)
    }

    /// The writes a whole install of `new` on `img` makes.
    fn install_writes(img: Vec<u8>, new: &[u8]) -> u32 {
        let mut vol = mount(img).unwrap();
        install(&mut vol, PSRAM, new).unwrap();
        vol.device().writes
    }

    /// After a cut: every file and directory a directory points to is a valid chain of
    /// allocated clusters of the right length (lost clusters are allowed, and FAT copies
    /// may differ if the cut fell between them).
    fn reachable_ok(img: &[u8]) {
        let l = layout(img);
        reachable(img, &l, l.root, &mut BTreeSet::new());
    }

    /// One version of `versions` boots, with its payload.
    fn boots_one_of(img: Vec<u8>, versions: &[(u32, &[u8])], what: &str) {
        let (_, version, payload) = boot(img).unwrap_or_else(|e| panic!("{what}: {e:?}"));
        assert!(
            versions
                .iter()
                .any(|&(v, p)| v == version && p[HEADER_LEN..] == payload[..]),
            "{what}: booted version {version}"
        );
    }

    #[test]
    fn power_loss_at_any_write_leaves_a_bootable_second_stage() {
        for name in IMAGES {
            let img = image(name);
            let (bin_version, _, bin) = boot(img.clone()).unwrap();
            let mut first = std::vec![0u8; HEADER_LEN];
            first.extend_from_slice(&bin);
            let _ = bin_version;
            let new = v4_image(3000, 3, 10);
            let total = install_writes(img.clone(), &new);
            assert!(total > 5 && total < 200, "{name}: {total} writes");
            for limit in 0..total {
                let (cut, done) = cut_install(img.clone(), &new, Some(limit));
                assert!(!done, "{name} {limit}");
                reachable_ok(&cut);
                let before = boot(img.clone()).unwrap().1;
                let (_, version, payload) = boot(cut.clone()).expect("bootable");
                assert!(version == before || (version == 10 && payload == new[HEADER_LEN..]));
                // A later install recovers (removing the stale .NEW)
                let (fixed, done) = cut_install(cut, &new, None);
                assert!(done);
                reachable_ok(&fixed);
                assert_eq!(boot(fixed).unwrap().1, 10, "{name} {limit}");
            }
        }
    }

    #[test]
    fn power_loss_during_the_recovery_install_too() {
        // A cut install, then a second install cut at each of its writes: a bootable
        // image (the old one, or one of the two new ones) survives every pair of cuts.
        // Small images and one card keep the pairs (at most 60 x 60) few.
        let img = image("mkfs_s1");
        let (_, old_version, _) = boot(img.clone()).unwrap();
        let a = v4_image(600, 6, 20);
        let b = v4_image(700, 7, 21);
        let total = install_writes(img.clone(), &a);
        assert!(total < 60, "{total} writes");
        let old = {
            let mut vol = mount(img.clone()).unwrap();
            let f = file(&mut vol, &BIN).unwrap();
            let mut data = std::vec![0u8; f.size as usize];
            vol.read_to(&f, &mut data).unwrap();
            data
        };
        let ok: [(u32, &[u8]); 3] = [(old_version, &old), (20, &a), (21, &b)];
        for first in 0..total {
            let (cut1, _) = cut_install(img.clone(), &a, Some(first));
            let total2 = install_writes(cut1.clone(), &b);
            assert!(total2 < 60, "{total2} writes");
            for second in 0..total2 {
                let (cut2, done) = cut_install(cut1.clone(), &b, Some(second));
                assert!(!done);
                reachable_ok(&cut2);
                boots_one_of(cut2, &ok, &std::format!("cuts {first}, {second}"));
            }
        }
    }

    #[test]
    fn power_loss_while_the_directory_grows() {
        // VUX9K's clusters full to the last slot: .NEW needs one more directory cluster.
        // Free clusters hold old bytes (as after earlier files were removed): a directory
        // cluster linked before it is zeroed reads as entries pointing nowhere.
        let mut img = full_dir_image("mkfs_s1");
        let l = layout(&img);
        for c in 2..l.clusters + 2 {
            if le32(&img, l.fat + 4 * c as usize) == 0 {
                let at = l.data + (c as usize - 2) * l.cluster;
                img[at..at + l.cluster].fill(0x41);
            }
        }
        let dir_len = |img: &[u8]| chain(img, &l, first_cluster(img, b"VUX9K      ")).len();
        let before = dir_len(&img);
        let new = v4_image(600, 8, 30);
        let total = install_writes(img.clone(), &new);
        let (grown, _) = cut_install(img.clone(), &new, None);
        assert_eq!(dir_len(&grown), before + 1);
        let old = boot(img.clone()).unwrap().1;
        for limit in 0..total {
            let (cut, _) = cut_install(img.clone(), &new, Some(limit));
            // A stale cluster linked in would show as garbage entries here
            reachable_ok(&cut);
            let v = boot(cut).unwrap().1;
            assert!(v == old || v == 30, "cut {limit}");
        }
    }

    /// `name` with VUX9K's directory clusters filled to their last slot (empty files).
    fn full_dir_image(name: &str) -> Vec<u8> {
        let fill = |n: u32| {
            let mut vol = mount(image(name)).unwrap();
            let dir = vol.open("VUX9K").unwrap();
            for i in 0..n {
                let f = std::format!("Z{i:03}    DAT");
                vol.create(&dir, f.as_bytes().try_into().unwrap(), b"")
                    .unwrap();
            }
            std::mem::take(&mut vol.device().img)
        };
        let img = image(name);
        let l = layout(&img);
        let dir_len = |img: &[u8]| chain(img, &l, first_cluster(img, b"VUX9K      ")).len();
        let before = dir_len(&img);
        // The first count of files that grows the directory, minus one
        let n = (1..1000).find(|&n| dir_len(&fill(n)) > before).unwrap();
        fill(n - 1)
    }

    #[test]
    fn install_over_a_broken_bin_keeps_old() {
        let mut img = image("mkfs_s1");
        let l = layout(&img);
        let c = first_cluster(&img, b"STAGE2  BIN") as usize;
        img[l.data + (c - 2) * l.cluster + HEADER_LEN] ^= 1;
        assert_eq!(boot(img.clone()).unwrap().0, Which::Old);
        let new = v4_image(500, 9, 40);
        let (img, done) = cut_install(img, &new, None);
        assert!(done);
        consistent(&img, true);
        assert_eq!(boot(img.clone()).unwrap().1, 40);
        let mut vol = mount(img).unwrap();
        let old = file(&mut vol, &OLD).unwrap();
        assert_eq!(
            load_file(&mut vol, &old, PSRAM, &mut |_, _| ())
                .unwrap()
                .version,
            1,
            "the good .OLD stays"
        );
    }

    #[test]
    fn data_given_back_when_the_directory_cannot_grow() {
        // A full directory and one free cluster: the file's data takes it, then the
        // directory can't grow
        let img = full_dir_image("mkfs_s8_1fat");
        let l = layout(&img);
        let free = |img: &[u8]| {
            (2..l.clusters + 2)
                .filter(|&c| le32(img, l.fat + 4 * c as usize) == 0)
                .count()
        };
        let mut vol = mount(img).unwrap();
        let root = vol.root();
        let hog = std::vec![0u8; (free(&vol.device().img) - 1) * l.cluster];
        vol.create(&root, b"HOG     DAT", &hog).unwrap();
        assert_eq!(free(&vol.device().img), 1);
        let dir = vol.open("VUX9K").unwrap();
        assert_eq!(
            vol.create(&dir, b"LAST    DAT", b"x"),
            Err(FatError::DiskFull)
        );
        assert_eq!(free(&vol.device().img), 1, "the data's cluster came back");
        consistent(&vol.device().img, true);
    }

    #[test]
    fn install_checks_the_image_before_writing() {
        let good = v4_image(100, 4, 11);
        let mut short = good.clone();
        short.pop();
        let mut bad_crc = good.clone();
        bad_crc[HEADER_LEN] ^= 1;
        let mut low = good.clone();
        low[16..20].copy_from_slice(&0x2000_0000u32.to_le_bytes());
        // The first stage wouldn't start it (boot::check_stage2): too old, or Hack
        let old = v4_image(100, 4, 9);
        let mut hack = good.clone();
        hack[8..12].copy_from_slice(&MODE_HACK.to_le_bytes());
        for (img, want) in [
            (&good[..10], BootError::NotV4),
            (&short[..], BootError::SizeMismatch),
            (&bad_crc[..], BootError::Crc),
            (&low[..], BootError::Image(ImageError::OutOfWindow)),
            (&old[..], BootError::TooOld(9)),
            (&hack[..], BootError::Image(ImageError::BadMode(MODE_HACK))),
        ] {
            let mut vol = mount(image("mkfs_s1")).unwrap();
            assert_eq!(install(&mut vol, PSRAM, img), Err(want));
            assert_eq!(vol.device().writes, 0);
        }
        // No VUX9K directory: fat-full makes one (full::install_makes_the_directory)
        #[cfg(not(feature = "fat-full"))]
        {
            let mut img = image("mkfs_s1");
            let e = entry_at(&img, b"VUX9K      ");
            img[e] = 0xE5;
            let mut vol = mount(img).unwrap();
            assert_eq!(
                install(&mut vol, PSRAM, &good),
                Err(BootError::Fat(FatError::NotFound))
            );
        }
    }

    #[test]
    fn install_reads_back_what_it_wrote() {
        // Find where .NEW's data will go: the first free cluster
        let img = image("mkfs_s1");
        let l = layout(&img);
        let free = (2..l.clusters + 2)
            .find(|&c| le32(&img, l.fat + 4 * c as usize) == 0)
            .unwrap();
        let lba = (l.data / SECTOR) as u32 + (free - 2) * (l.cluster / SECTOR) as u32;
        let mut vol = Volume::mount(MemDisk {
            corrupt: Some(lba),
            ..disk(img)
        })
        .unwrap();
        assert_eq!(
            install(&mut vol, PSRAM, &v4_image(100, 5, 13)),
            Err(BootError::Fat(FatError::Verify))
        );
        assert_eq!(
            boot(vol.device().img.clone()).unwrap().0,
            Which::Bin,
            "untouched"
        );
    }

    #[test]
    fn select_boot_falls_back_to_old() {
        // .BIN corrupt (payload), missing, not v4, size disagreeing, loading outside
        let name = b"STAGE2  BIN";
        let cases: [(fn(&mut Vec<u8>, usize), BootError); 5] = [
            (
                |i, e| {
                    let l = layout(i);
                    let c = first_cluster(i, b"STAGE2  BIN") as usize;
                    let at = l.data + (c - 2) * l.cluster + HEADER_LEN + 5;
                    i[at] ^= 1;
                    let _ = e;
                },
                BootError::Crc,
            ),
            (|i, e| i[e] = 0xE5, BootError::Fat(FatError::NotFound)),
            (
                |i, e| {
                    let l = layout(i);
                    let c = first_cluster(i, b"STAGE2  BIN") as usize;
                    i[l.data + (c - 2) * l.cluster] ^= 1;
                    let _ = e;
                },
                BootError::NotV4,
            ),
            (
                |i, e| {
                    let size = le32(i, e + 28) - 1;
                    i[e + 28..e + 32].copy_from_slice(&size.to_le_bytes());
                },
                BootError::SizeMismatch,
            ),
            (
                |i, e| {
                    let l = layout(i);
                    let c = first_cluster(i, b"STAGE2  BIN") as usize;
                    let at = l.data + (c - 2) * l.cluster + 16;
                    i[at..at + 4].copy_from_slice(&0u32.to_le_bytes());
                    let _ = e;
                },
                BootError::Image(ImageError::OutOfWindow),
            ),
        ];
        for (n, (break_it, want)) in cases.into_iter().enumerate() {
            let mut img = image("mkfs_s1");
            let e = entry_at(&img, name);
            break_it(&mut img, e);
            let (which, version, _) = boot(img.clone()).unwrap();
            assert_eq!((which, version), (Which::Old, 1), "case {n}");
            let mut vol = mount(img).unwrap();
            if let Some(f) = file(&mut vol, &BIN) {
                let got = load_file(&mut vol, &f, PSRAM, &mut |_, _| ());
                assert_eq!(got.err(), Some(want), "case {n}");
            }
        }
    }

    #[test]
    fn select_boot_skips_what_accept_refuses() {
        // mkfs_s1: .BIN v2, .OLD v1
        let img = image("mkfs_s1");
        assert_eq!(boot(img.clone()).unwrap().0, Which::Bin);
        let (which, version, _) = boot_accepting(img.clone(), |h| match h.version {
            1 => Ok(()),
            v => Err(BootError::TooOld(v)),
        })
        .unwrap();
        assert_eq!((which, version), (Which::Old, 1));
        // The first stage's gate takes neither
        assert_eq!(
            boot_accepting(img, check_stage2).err(),
            Some((BootError::TooOld(2), BootError::TooOld(1)))
        );
    }

    #[test]
    fn select_boot_reports_both_failures() {
        let mut img = image("mkfs_s1");
        for name in [b"STAGE2  BIN", b"STAGE2  OLD"] {
            let e = entry_at(&img, name);
            img[e] = 0xE5;
        }
        assert_eq!(
            boot(img).err(),
            Some((
                BootError::Fat(FatError::NotFound),
                BootError::Fat(FatError::NotFound)
            ))
        );
        // An empty file is not a v4 file
        let mut vol = mount(image("mkfs_s1")).unwrap();
        let empty = file(&mut vol, b"EMPTY   DAT").unwrap();
        assert_eq!(
            load_file(&mut vol, &empty, PSRAM, &mut |_, _| ()),
            Err(BootError::NotV4)
        );
    }

    #[test]
    fn stage2_dir_is_found_by_its_short_name() {
        let mut vol = mount(image("mkfs_s1")).unwrap();
        assert!(stage2::dir(&mut vol).unwrap().is_dir());
        let bin = stage2::find_file(&mut vol, &BIN).unwrap();
        assert_eq!(Some(bin), file(&mut vol, &BIN));
        // \VUX9K\ missing, or a file
        let mut img = image("mkfs_s1");
        let e = entry_at(&img, b"VUX9K      ");
        img[e] = 0xE5;
        let missing = BootError::Fat(FatError::NotFound);
        assert_eq!(boot(img).err(), Some((missing, missing)));
        let mut img = image("mkfs_s1");
        img[e + 11] &= !fw_common::fat::ATTR_DIR;
        let mut vol = mount(img.clone()).unwrap();
        assert_eq!(stage2::dir(&mut vol), Err(FatError::WrongType));
        let file = BootError::Fat(FatError::WrongType);
        assert_eq!(boot(img).err(), Some((file, file)));
    }

    #[test]
    fn create_rename_remove() {
        let mut vol = mount(image("mkfs_s1")).unwrap();
        let dir = vol.open("VUX9K").unwrap();
        let data = std::vec![7u8; 1300];
        let f = vol.create(&dir, b"NEWFILE DAT", &data).unwrap();
        assert_eq!(read_file(&mut vol, "VUX9K/NEWFILE.DAT").unwrap(), data);
        assert_eq!(
            vol.create(&dir, b"NEWFILE DAT", b"x"),
            Err(FatError::Exists)
        );
        assert_eq!(vol.rename(&dir, &f, b"STAGE2  BIN"), Err(FatError::Exists));
        let sub = vol.open("VUX9K/SUB").unwrap();
        assert_eq!(
            vol.rename(&dir, &sub, b"X       Y  "),
            Err(FatError::WrongType)
        );
        assert_eq!(vol.remove(&sub), Err(FatError::WrongType));
        vol.rename(&dir, &f, b"RENAMED DAT").unwrap();
        assert_eq!(read_file(&mut vol, "VUX9K/RENAMED.DAT").unwrap(), data);
        assert_eq!(vol.open("VUX9K/NEWFILE.DAT"), Err(FatError::NotFound));
        let f = vol.open("VUX9K/RENAMED.DAT").unwrap();
        vol.remove(&f).unwrap();
        // An empty file, and removing one (no clusters to free)
        let e = vol.create(&dir, b"ZERO    DAT", b"").unwrap();
        assert_eq!(
            (
                e.cluster,
                read_file(&mut vol, "VUX9K/ZERO.DAT").unwrap().len()
            ),
            (0, 0)
        );
        vol.remove(&e).unwrap();
        let empty = vol.open("VUX9K/EMPTY.DAT").unwrap();
        vol.remove(&empty).unwrap();
        consistent(&vol.device().img, true);
    }

    /// The live long-name entries of the directory at `path` (raw walk).
    fn long_name_entries(img: &[u8], path_cluster: u32) -> usize {
        let l = layout(img);
        chain(img, &l, path_cluster)
            .into_iter()
            .flat_map(|c| {
                let at = l.data + (c as usize - 2) * l.cluster;
                img[at..at + l.cluster]
                    .chunks(32)
                    .map(|e| (e[0], e[11]))
                    .collect::<Vec<_>>()
            })
            .filter(|&(first, attr)| first != 0 && first != 0xE5 && attr == 0x0F)
            .count()
    }

    #[test]
    fn long_names_go_with_their_entry() {
        // mkfs_s8_1fat: the run crosses a sector; mkfs_s1: ARATHE~1 crosses a cluster
        for (name, short) in [
            ("mkfs_s8_1fat", b"LONGFI~1TXT"),
            ("mkfs_s1", b"ARATHE~1DAT"),
            ("mkfs_s1", b"LONGFI~1TXT"),
        ] {
            for rename in [false, true] {
                let mut vol = mount(image(name)).unwrap();
                let dir = vol.open("VUX9K").unwrap();
                let before = long_name_entries(&vol.device().img, dir.cluster);
                let e = vol.find(&dir, short).unwrap().unwrap();
                if rename {
                    vol.rename(&dir, &e, b"SHORT   TXT").unwrap();
                    assert!(vol.find(&dir, b"SHORT   TXT").unwrap().is_some());
                } else {
                    vol.remove(&e).unwrap();
                }
                let after = long_name_entries(&vol.device().img, dir.cluster);
                assert!(after < before, "{name} {short:?}: {before} -> {after}");
                consistent(&vol.device().img, true);
            }
        }
        // A long-name run whose checksum doesn't match its entry belongs to nothing: the
        // entry is found without it, and removing the entry leaves it
        let mut img = image("mkfs_s8_1fat");
        let e = entry_at(&img, b"LONGFI~1TXT");
        img[e - 32 + 13] ^= 1;
        img[e - 64 + 13] ^= 1;
        let mut vol = mount(img).unwrap();
        let dir = vol.open("VUX9K").unwrap();
        let before = long_name_entries(&vol.device().img, dir.cluster);
        let f = vol.find(&dir, b"LONGFI~1TXT").unwrap().unwrap();
        vol.remove(&f).unwrap();
        assert_eq!(long_name_entries(&vol.device().img, dir.cluster), before);
    }

    #[test]
    fn directories_grow_and_reuse_slots() {
        let mut vol = mount(image("mkfs_s8_1fat")).unwrap();
        let dir = vol.open("VUX9K").unwrap();
        let l = layout(&vol.device().img);
        let before = chain(&vol.device().img, &l, dir.cluster).len();
        // 4 KB clusters hold 128 entries: 120 more files need a second cluster
        for i in 0..120u32 {
            let name = std::format!("N{i:03}    DAT");
            vol.create(&dir, name.as_bytes().try_into().unwrap(), &[i as u8])
                .unwrap();
        }
        let img = vol.device().img.clone();
        assert_eq!(chain(&img, &l, dir.cluster).len(), before + 1);
        consistent(&img, true);
        let mut vol = mount(img).unwrap();
        assert_eq!(read_file(&mut vol, "VUX9K/N119.DAT").unwrap(), [119]);
        // A removed file's slot is taken by the next new one
        let g = vol.open("VUX9K/G03.DAT").unwrap();
        vol.remove(&g).unwrap();
        let again = vol.create(&dir, b"REUSE   DAT", b"r").unwrap();
        assert_eq!(again.name, *b"REUSE   DAT");
        assert_eq!(names(&mut vol, &dir)[6], "REUSE.DAT");
    }

    #[test]
    fn full_volume() {
        let mut vol = mount(image("mkfs_s8_1fat")).unwrap();
        let dir = vol.open("VUX9K").unwrap();
        let used_before = {
            let img = &vol.device().img;
            let l = layout(img);
            (2..l.clusters + 2)
                .filter(|&c| le32(img, l.fat + 4 * c as usize) != 0)
                .count()
        };
        // A small file first moves the search past the start; the big one wraps around
        vol.create(&dir, b"SMALL   DAT", b"s").unwrap();
        let huge = std::vec![1u8; 5 * 1024 * 1024];
        assert_eq!(
            vol.create(&dir, b"HUGE    DAT", &huge),
            Err(FatError::DiskFull)
        );
        let img = vol.device().img.clone();
        let l = layout(&img);
        let used = (2..l.clusters + 2)
            .filter(|&c| le32(&img, l.fat + 4 * c as usize) != 0)
            .count();
        assert_eq!(
            used,
            used_before + 1,
            "the big file's clusters were given back"
        );
        consistent(&img, true);
    }

    #[test]
    fn card_errors_while_writing() {
        // A write that fails: create stops and reports it
        let mut vol = Volume::mount(MemDisk {
            write_limit: Some(0),
            ..disk(image("mkfs_s1"))
        })
        .unwrap();
        let dir = vol.open("VUX9K").unwrap();
        assert!(matches!(
            vol.create(&dir, b"X       Y  ", b"x"),
            Err(FatError::Io(_))
        ));
        // Removing a file whose chain is broken
        let mut img = image("mkfs_s1");
        let c = first_cluster(&img, b"FRAG    BIN");
        let at = fat_at(&img, c);
        patch(&mut img, at, &1u32.to_le_bytes());
        let mut vol = mount(img).unwrap();
        let f = vol.open("FRAG.BIN").unwrap();
        assert_eq!(vol.remove(&f), Err(FatError::BadChain(1)));
        // ... and one whose chain loops back to its start
        let mut img = image("mkfs_s1");
        let c = first_cluster(&img, b"B       BIN");
        let next = le32(&img, fat_at(&img, c)) & 0x0FFF_FFFF;
        let at = fat_at(&img, next);
        patch(&mut img, at, &c.to_le_bytes());
        let mut vol = mount(img).unwrap();
        let f = vol.open("B.BIN").unwrap();
        assert_eq!(vol.remove(&f), Err(FatError::BadChain(0)));
    }

    #[test]
    fn fsinfo_left_alone_when_missing_or_invalid() {
        for (at, bytes) in [(PART + 48, &[0u8, 0][..]), (PART + SECTOR, &[0u8; 4][..])] {
            let mut img = image("mkfs_s1");
            patch(&mut img, at, bytes);
            let fsinfo = img[PART + SECTOR..PART + 2 * SECTOR].to_vec();
            let mut vol = mount(img).unwrap();
            let dir = vol.open("VUX9K").unwrap();
            vol.create(&dir, b"X       Y  ", b"x").unwrap();
            assert_eq!(
                &vol.device().img[PART + SECTOR..PART + 2 * SECTOR],
                &fsinfo[..]
            );
        }
    }

    // ----- The file manager's reads and writes (feature fat-full) ---------------------

    #[cfg(feature = "fat-full")]
    mod full {
        use super::*;

        /// Each entry of `dir` as (8.3 name, long name), through `list`; each entry also
        /// as `find` gives it (the same slots for its long name).
        fn listing(vol: &mut Volume<MemDisk>, dir: &DirEntry) -> Vec<(String, Option<String>)> {
            let mut out = Vec::new();
            let mut entries = Vec::new();
            let found = vol
                .list(dir, &mut |e, long| {
                    let mut buf = [0u8; 12];
                    let n = e.display_name(&mut buf);
                    out.push((
                        String::from_utf8_lossy(&buf[..n]).into_owned(),
                        long.map(|l| String::from_utf8(l.to_vec()).unwrap()),
                    ));
                    entries.push(*e);
                    false
                })
                .unwrap();
            assert_eq!(found, None);
            for e in entries {
                assert_eq!(vol.find(dir, &e.name).unwrap(), Some(e));
            }
            out
        }

        fn longs(vol: &mut Volume<MemDisk>, path: &str) -> Vec<Option<String>> {
            let root = vol.root();
            let dir = vol.resolve(&root, path.as_bytes()).unwrap();
            listing(vol, &dir).into_iter().map(|(_, l)| l).collect()
        }

        fn resolve(vol: &mut Volume<MemDisk>, path: &str) -> Result<DirEntry, FatError> {
            let root = vol.root();
            vol.resolve(&root, path.as_bytes())
        }

        fn s(x: &str) -> Option<String> {
            Some(x.into())
        }

        const AVERY: &str = "A Very Long File Name That Needs Several Entries.txt";

        /// Its bytes (test_fat_images.py's data(700, 4)).
        fn avery_data() -> Vec<u8> {
            (0..700u32).map(|i| (i * 7 + 7) as u8).collect()
        }

        /// A file's bytes, by a path `resolve` takes.
        fn read_path(vol: &mut Volume<MemDisk>, path: &str) -> Result<Vec<u8>, FatError> {
            let f = resolve(vol, path)?;
            let mut out = Vec::new();
            vol.for_each_sector(&f, &mut |d| out.extend_from_slice(d))?;
            Ok(out)
        }

        #[test]
        fn reads_every_file_of_the_long_name_image() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            for (path, size, crc) in manifest("mkfs_lfn") {
                let f = resolve(&mut vol, &path).unwrap();
                let mut data = std::vec![0u8; f.size as usize];
                vol.read_to(&f, &mut data).unwrap();
                assert_eq!(data.len() as u32, size, "{path}");
                assert_eq!(
                    crc32_update(&data, 0xFFFF_FFFF) ^ 0xFFFF_FFFF,
                    crc,
                    "{path}"
                );
            }
        }

        #[test]
        fn lists_long_names() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            // The volume label and the removed long-named file aren't listed; a lowercase
            // 8.3 name has no long name; what isn't ASCII reads as ?; 13 characters fill
            // an entry without an end mark
            assert_eq!(
                longs(&mut vol, ""),
                [
                    s("Projects Folder"),
                    s("ABCDEFGHIJ.KL"),
                    None,
                    s("?n?c?d? file.txt"),
                    s("Mixed Case.Txt"),
                    None
                ]
            );
            let root = vol.root();
            let names: Vec<String> = listing(&mut vol, &root)
                .into_iter()
                .map(|(n, _)| n)
                .collect();
            assert_eq!(names[..3], ["PROJEC~1", "ABCDEF~1.KL", "LOWER.TXT"]);
            // Four entries, 52 characters (no end mark)
            assert_eq!(longs(&mut vol, "PROJEC~1"), [None, None, s(AVERY), None]);
            // On mkfs_s1: a run that crosses into the directory's second cluster
            let mut vol = mount(image("mkfs_s1")).unwrap();
            let l = longs(&mut vol, "VUX9K");
            assert_eq!(l[4], s("Long File Name.txt"));
            assert_eq!(l[l.len() - 1], s("A Rather Long File Name 01.dat"));
            // list stops where f says, and refuses a file
            let dir = resolve(&mut vol, "VUX9K").unwrap();
            let stop = vol
                .list(&dir, &mut |_, l| l == Some(b"Long File Name.txt"))
                .unwrap();
            assert_eq!(stop.unwrap().name, *b"LONGFI~1TXT");
            let file = resolve(&mut vol, "B.BIN").unwrap();
            assert_eq!(vol.list(&file, &mut |_, _| true), Err(FatError::WrongType));
        }

        #[test]
        fn long_name_runs_that_do_not_spell_a_name() {
            // PROJEC~1's run: slot e - 64 (part 2, the last, bit 6) and e - 32 (part 1)
            let img = image("mkfs_lfn");
            let e = entry_at(&img, b"PROJEC~1   ");
            let one = entry_at(&img, b"ABCDEF~1KL ");
            let cases: [(&str, fn(&mut Vec<u8>, usize, usize)); 8] = [
                // The checksum of one part, or of both
                ("one checksum", |i, e, _| i[e - 32 + 13] ^= 1),
                ("both checksums", |i, e, _| {
                    i[e - 32 + 13] ^= 1;
                    i[e - 64 + 13] ^= 1;
                }),
                // Parts out of order, a part number out of range, a run without its start
                ("order", |i, e, _| i[e - 32] = 0x02),
                ("part 21", |i, e, _| i[e - 64] = 0x40 | 21),
                ("part 0", |i, e, _| i[e - 64] = 0x40),
                ("part 0 inside", |i, e, _| i[e - 32] = 0x20),
                ("deleted start", |i, e, _| i[e - 64] = 0xE5),
                // A name of no characters
                ("empty", |i, _, one| {
                    i[one - 32 + 1] = 0;
                    i[one - 32 + 2] = 0;
                }),
            ];
            for (what, break_it) in cases {
                let mut img = image("mkfs_lfn");
                break_it(&mut img, e, one);
                let mut vol = mount(img).unwrap();
                let l = longs(&mut vol, "");
                let want = if what == "empty" {
                    [s("Projects Folder"), None]
                } else {
                    [None, s("ABCDEFGHIJ.KL")]
                };
                assert_eq!(l[..2], want, "{what}");
            }
        }

        #[test]
        fn paths_by_long_name_with_dot_and_dot_dot() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            let root = vol.root();
            let x = resolve(&mut vol, "PROJEC~1/SUB/X.TXT").unwrap();
            for p in [
                "Projects Folder/sub/x.txt",
                "/projects folder\\SUB/./x.txt",
                "\\PROJECTS FOLDER//sub/../sub/x.txt",
                "Projects Folder/sub/../../Projects Folder/sub/x.txt",
            ] {
                assert_eq!(resolve(&mut vol, p).unwrap(), x, "{p}");
            }
            let a = resolve(&mut vol, &std::format!("Projects Folder/{AVERY}")).unwrap();
            assert_eq!(a.name, *b"AVERYL~1TXT");
            assert_eq!(
                resolve(
                    &mut vol,
                    &AVERY.to_uppercase().replace("A VERY", "projec~1/a very")
                )
                .unwrap(),
                a
            );
            assert_eq!(resolve(&mut vol, "?N?C?D? FILE.TXT").unwrap().size, 8);
            // From a working directory: relative, `..` (the parent's own entry), absolute
            let projects = resolve(&mut vol, "PROJEC~1").unwrap();
            let sub = resolve(&mut vol, "PROJEC~1/SUB").unwrap();
            for (p, want) in [
                ("x.txt", x),
                ("./X.TXT", x),
                (".", sub),
                ("", sub),
                ("..", projects),
                ("../", projects),
                ("../..", root),
                ("../../../..", root),
                ("/", root),
            ] {
                assert_eq!(vol.resolve(&sub, p.as_bytes()).unwrap(), want, "{p}");
            }
            assert_eq!(
                vol.resolve(&sub, b"/readme.txt"),
                resolve(&mut vol, "README.TXT")
            );
            assert_eq!(vol.resolve(&sub, b"\\lower.txt").unwrap().size, 6);
            for (p, want) in [
                ("nope", FatError::NotFound),
                ("Projects Folderx", FatError::NotFound),
                ("README.TXT/x", FatError::WrongType),
                ("README.TXT/..", FatError::WrongType),
                ("README.TXT/.", FatError::WrongType),
            ] {
                assert_eq!(resolve(&mut vol, p), Err(want), "{p}");
            }
            // mkfs_s1: two levels down
            let mut vol = mount(image("mkfs_s1")).unwrap();
            let vux = resolve(&mut vol, "VUX9K").unwrap();
            assert_eq!(resolve(&mut vol, "VUX9K/SUB/..").unwrap(), vux);
            assert_eq!(resolve(&mut vol, "vux9k/sub/../sub/x.txt").unwrap().size, 7);
        }

        /// Offset of slot `n` of the directory whose first cluster is `c`.
        fn slot(img: &[u8], c: u32, n: usize) -> usize {
            let l = layout(img);
            l.data + (c as usize - 2) * l.cluster + 32 * n
        }

        fn set_cluster(img: &mut [u8], at: usize, c: u32) {
            img[at + 20..at + 22].copy_from_slice(&((c >> 16) as u16).to_le_bytes());
            img[at + 26..at + 28].copy_from_slice(&(c as u16).to_le_bytes());
        }

        #[test]
        fn dot_dot_as_other_tools_write_it_and_broken() {
            let img = image("mkfs_s1");
            let vux = first_cluster(&img, b"VUX9K      ");
            let sub = first_cluster(&img, b"SUB        ");
            let root_cluster = layout(&img).root;
            // `..` naming the root by its cluster instead of 0
            let mut i = img.clone();
            set_cluster(&mut i, slot(&img, vux, 1), root_cluster);
            let mut vol = mount(i).unwrap();
            let d = resolve(&mut vol, "VUX9K").unwrap();
            assert_eq!(vol.resolve(&d, b"..").unwrap(), vol.root());
            assert_eq!(resolve(&mut vol, "VUX9K/SUB/..").unwrap(), d);
            // VUX9K's `..` gone: SUB's parent can't be placed
            let mut i = img.clone();
            i[slot(&img, vux, 1)] = 0xE5;
            let mut vol = mount(i).unwrap();
            assert_eq!(resolve(&mut vol, "VUX9K/SUB/.."), Err(FatError::NotFound));
            // SUB's `..` names SUB: no directory holds an entry for it
            let mut i = img.clone();
            set_cluster(&mut i, slot(&img, sub, 1), sub);
            let mut vol = mount(i).unwrap();
            assert_eq!(resolve(&mut vol, "VUX9K/SUB/.."), Err(FatError::NotFound));
        }

        #[test]
        fn card_errors_in_long_name_lookups() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            let sub = resolve(&mut vol, "Projects Folder/sub").unwrap();
            let l = layout(&vol.device().img);
            let root_lba = ((l.data + (l.root as usize - 2) * l.cluster) / SECTOR) as u32;
            vol.device().fail_read = Some(root_lba);
            // A long name (looked up by list alone), and `..` placed in the root
            assert_eq!(
                resolve(&mut vol, "Projects Folder"),
                Err(FatError::Io(root_lba))
            );
            assert_eq!(vol.resolve(&sub, b".."), Err(FatError::Io(root_lba)));
        }

        #[test]
        fn paths_for_new_entries_and_for_changes() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            let root = vol.root();
            let projects = resolve(&mut vol, "Projects Folder").unwrap();
            let sub = resolve(&mut vol, "Projects Folder/sub").unwrap();
            for (p, want) in [
                ("Projects Folder/new.txt", (projects, *b"NEW     TXT")),
                ("NEWDIR/", (root, *b"NEWDIR     ")),
                ("/X", (root, *b"X          ")),
                ("projec~1/sub/..\\Y.Z", (projects, *b"Y       Z  ")),
            ] {
                assert_eq!(
                    vol.resolve_parent(&root, p.as_bytes()).unwrap(),
                    want,
                    "{p}"
                );
            }
            assert_eq!(
                vol.resolve_parent(&sub, b"../../T").unwrap(),
                (root, *b"T          ")
            );
            for (p, want) in [
                ("", FatError::BadName),
                ("/", FatError::BadName),
                ("..", FatError::BadName),
                ("Projects Folder/Long Name.txt", FatError::BadName),
                ("nope/X", FatError::NotFound),
                ("README.TXT/X", FatError::WrongType),
            ] {
                assert_eq!(vol.resolve_parent(&root, p.as_bytes()), Err(want), "{p}");
            }
            // locate: the entry and the directory it is in
            let x = resolve(&mut vol, "Projects Folder/sub/x.txt").unwrap();
            assert_eq!(
                vol.locate(&root, b"Projects Folder/sub/x.txt").unwrap(),
                (sub, x)
            );
            let a = resolve(&mut vol, &std::format!("PROJEC~1/{AVERY}")).unwrap();
            let p = std::format!("../{AVERY}");
            assert_eq!(vol.locate(&sub, p.as_bytes()).unwrap(), (projects, a));
            assert_eq!(vol.locate(&root, b"sub/").err(), Some(FatError::NotFound));
            for p in ["", "/", ".", "PROJEC~1/..", "PROJEC~1/./"] {
                assert_eq!(
                    vol.locate(&root, p.as_bytes()),
                    Err(FatError::BadName),
                    "{p}"
                );
            }
            assert_eq!(vol.locate(&root, b"README.TXT/X"), Err(FatError::WrongType));
        }

        fn free_in_fat(img: &[u8]) -> u32 {
            let l = layout(img);
            (2..l.clusters + 2)
                .filter(|&c| le32(img, l.fat + 4 * c as usize) & 0x0FFF_FFFF == 0)
                .count() as u32
        }

        #[test]
        fn free_clusters_counts_the_fat() {
            for name in IMAGES.iter().chain(&["mkfs_lfn"]) {
                let img = image(name);
                let want = free_in_fat(&img);
                let mut vol = mount(img).unwrap();
                assert_eq!(vol.free_clusters().unwrap(), want, "{name}");
                let root = vol.root();
                let n = vol.cluster_bytes() as usize * 3 - 1;
                vol.create(&root, b"THREE   BIN", &std::vec![1u8; n])
                    .unwrap();
                assert_eq!(vol.free_clusters().unwrap(), want - 3, "{name}");
            }
        }

        #[test]
        fn free_clusters_reads_28_bits_to_the_volumes_end() {
            let mut img = image("vuxtool_s1");
            let l = layout(&img);
            let last = l.clusters + 1;
            let want = free_in_fat(&img);
            assert_eq!(
                le32(&img, l.fat + 4 * last as usize),
                0,
                "the last cluster is free"
            );
            // The reserved top 4 bits don't make an entry used; any of the 28 others do
            patch(
                &mut img,
                l.fat + 4 * last as usize,
                &0xF000_0000u32.to_le_bytes(),
            );
            assert_eq!(mount(img.clone()).unwrap().free_clusters().unwrap(), want);
            for bit in [0, 8, 16, 27] {
                let mut used = img.clone();
                patch(
                    &mut used,
                    l.fat + 4 * last as usize,
                    &(1u32 << bit).to_le_bytes(),
                );
                assert_eq!(mount(used).unwrap().free_clusters().unwrap(), want - 1);
            }
            // Entries past the last cluster (the FAT's last sector's rest) don't count
            let past = l.fat + 4 * (last as usize + 1);
            if past % SECTOR != 0 {
                patch(&mut img, past, &[0; 4]);
                assert_eq!(mount(img.clone()).unwrap().free_clusters().unwrap(), want);
            }
            // A FAT sector that can't be read
            let mut d = disk(img);
            d.fail_read = Some(((l.fat + 4 * last as usize) / SECTOR) as u32);
            let mut vol = Volume::mount(d).unwrap();
            assert!(matches!(vol.free_clusters(), Err(FatError::Io(_))));
        }

        /// The raw entry at slot `n` of directory cluster `c`: (name, attr, cluster).
        fn raw_slot(img: &[u8], c: u32, n: usize) -> ([u8; 11], u8, u32) {
            let at = slot(img, c, n);
            let e = &img[at..at + 32];
            let first = (u16::from_le_bytes([e[20], e[21]]) as u32) << 16
                | u16::from_le_bytes([e[26], e[27]]) as u32;
            (e[..11].try_into().unwrap(), e[11], first)
        }

        /// The image with every free cluster full of 0x41 (old data).
        fn stale(mut img: Vec<u8>) -> Vec<u8> {
            let l = layout(&img);
            for c in 2..l.clusters + 2 {
                if le32(&img, l.fat + 4 * c as usize) == 0 {
                    let at = l.data + (c as usize - 2) * l.cluster;
                    img[at..at + l.cluster].fill(0x41);
                }
            }
            img
        }

        fn dots() -> Vec<(String, Option<String>)> {
            std::vec![(".".into(), None), ("..".into(), None)]
        }

        #[test]
        fn mkdir_makes_an_empty_directory() {
            for name in ["mkfs_lfn", "mkfs_s8_1fat"] {
                let mut vol = mount(stale(image(name))).unwrap();
                let free = vol.free_clusters().unwrap();
                let root = vol.root();
                let d = vol.mkdir(&root, b"NEWDIR     ").unwrap();
                assert_eq!(resolve(&mut vol, "newdir").unwrap(), d);
                assert_eq!(listing(&mut vol, &d), dots());
                let img = &vol.device().img;
                assert_eq!(
                    raw_slot(img, d.cluster, 0),
                    (*b".          ", 0x10, d.cluster)
                );
                assert_eq!(raw_slot(img, d.cluster, 1), (*b"..         ", 0x10, 0));
                // One level down: `..` names the parent
                let nest = vol.mkdir(&d, b"NEST       ").unwrap();
                let img = &vol.device().img;
                assert_eq!(
                    raw_slot(img, nest.cluster, 1),
                    (*b"..         ", 0x10, d.cluster)
                );
                assert_eq!(vol.resolve(&nest, b"..").unwrap(), d);
                vol.create(&nest, b"F       TXT", b"in nest").unwrap();
                assert_eq!(
                    read_file(&mut vol, "NEWDIR/NEST/F.TXT").unwrap(),
                    b"in nest"
                );
                assert_eq!(vol.free_clusters().unwrap(), free - 3);
                consistent(&vol.device().img, true);
                // Taken names, and a file for a parent
                assert_eq!(vol.mkdir(&root, b"NEWDIR     "), Err(FatError::Exists));
                assert_eq!(vol.mkdir(&nest, b"F       TXT"), Err(FatError::Exists));
                let f = vol.open("NEWDIR/NEST/F.TXT").unwrap();
                assert_eq!(vol.mkdir(&f, b"X          "), Err(FatError::WrongType));
            }
        }

        /// `name` with every free cluster taken by a file `HOG.DAT` in the root, but `keep`.
        fn hogged(img: Vec<u8>, keep: u32) -> Vec<u8> {
            let l = layout(&img);
            let free = free_in_fat(&img);
            let mut vol = mount(img).unwrap();
            let root = vol.root();
            let hog = std::vec![0u8; (free - keep) as usize * l.cluster];
            vol.create(&root, b"HOG     DAT", &hog).unwrap();
            assert_eq!(free_in_fat(&vol.device().img), keep);
            std::mem::take(&mut vol.device().img)
        }

        #[test]
        fn mkdir_on_a_full_card_or_card_errors() {
            // No free cluster
            let mut vol = mount(hogged(image("mkfs_s8_1fat"), 0)).unwrap();
            let root = vol.root();
            assert_eq!(vol.mkdir(&root, b"D          "), Err(FatError::DiskFull));
            consistent(&vol.device().img, true);
            // One: the new directory takes it, then VUX9K can't grow for its entry
            let mut vol = mount(hogged(full_dir_image("mkfs_s8_1fat"), 1)).unwrap();
            let dir = vol.open("VUX9K").unwrap();
            assert_eq!(vol.mkdir(&dir, b"D          "), Err(FatError::DiskFull));
            assert_eq!(vol.free_clusters().unwrap(), 1, "the cluster came back");
            consistent(&vol.device().img, true);
            // The card fails at its second write (the new directory's first cluster)
            let mut vol = Volume::mount(MemDisk {
                write_limit: Some(1),
                ..disk(image("mkfs_s8_1fat"))
            })
            .unwrap();
            let root = vol.root();
            assert!(matches!(
                vol.mkdir(&root, b"D          "),
                Err(FatError::Io(_))
            ));
        }

        #[test]
        fn rmdir_removes_empty_directories_only() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            let img0 = vol.device().img.clone();
            let free = vol.free_clusters().unwrap();
            let root = vol.root();
            // A directory over several clusters (16 entries each), emptied
            let d = vol.mkdir(&root, b"BIG        ").unwrap();
            for i in 0..40 {
                let n = std::format!("F{i:02}     DAT");
                vol.create(&d, n.as_bytes().try_into().unwrap(), b"x")
                    .unwrap();
            }
            assert_eq!(vol.rmdir(&d), Err(FatError::NotEmpty));
            let l = layout(&img0);
            assert!(chain(&vol.device().img, &l, d.cluster).len() >= 3);
            for i in 0..40 {
                let f = vol.open(&std::format!("BIG/F{i:02}.DAT")).unwrap();
                vol.remove(&f).unwrap();
            }
            vol.rmdir(&d).unwrap();
            assert_eq!(vol.free_clusters().unwrap(), free);
            assert_eq!(resolve(&mut vol, "BIG"), Err(FatError::NotFound));
            consistent(&vol.device().img, true);
            // A long-named directory goes with its long name, once emptied
            let projects = resolve(&mut vol, "Projects Folder").unwrap();
            assert_eq!(vol.rmdir(&projects), Err(FatError::NotEmpty));
            let sub = resolve(&mut vol, "Projects Folder/sub").unwrap();
            assert_eq!(vol.rmdir(&sub), Err(FatError::NotEmpty));
            let a = std::format!("Projects Folder/{AVERY}");
            for p in ["Projects Folder/sub/x.txt", a.as_str()] {
                let (_, f) = vol.locate(&root, p.as_bytes()).unwrap();
                vol.remove(&f).unwrap();
            }
            vol.rmdir(&sub).unwrap();
            let before = long_name_entries(&vol.device().img, l.root);
            vol.rmdir(&projects).unwrap();
            assert_eq!(long_name_entries(&vol.device().img, l.root), before - 2);
            consistent(&vol.device().img, true);
            // Not a directory, the root, `.` and `..`
            let f = resolve(&mut vol, "README.TXT").unwrap();
            assert_eq!(vol.rmdir(&f), Err(FatError::WrongType));
            assert_eq!(vol.rmdir(&root), Err(FatError::BadName));
            let d = vol.mkdir(&root, b"D          ").unwrap();
            let mut dot_entries = Vec::new();
            vol.list(&d, &mut |e, _| {
                dot_entries.push(*e);
                false
            })
            .unwrap();
            for e in dot_entries {
                assert_eq!(vol.rmdir(&e), Err(FatError::BadName));
            }
            vol.rmdir(&d).unwrap();
            consistent(&vol.device().img, true);
        }

        #[test]
        fn move_to_another_directory_keeps_the_chain() {
            let mut vol = mount(image("mkfs_lfn")).unwrap();
            let root = vol.root();
            let free = vol.free_clusters().unwrap();
            let sub = resolve(&mut vol, "Projects Folder/sub").unwrap();
            let readme = resolve(&mut vol, "README.TXT").unwrap();
            // An entry's bytes after its name, found by name (no long names here)
            let raw = |vol: &mut Volume<MemDisk>, e: &DirEntry| {
                let at = entry_at(&vol.device().img, &e.name);
                vol.device().img[at + 11..at + 32].to_vec()
            };
            let before = raw(&mut vol, &readme);
            let moved = vol.move_to(&root, &readme, &sub, b"MOVED   TXT").unwrap();
            assert_eq!(vol.find(&sub, b"MOVED   TXT").unwrap(), Some(moved));
            assert_eq!((moved.cluster, moved.size), (readme.cluster, readme.size));
            assert_eq!(
                raw(&mut vol, &moved),
                before,
                "attributes, times, chain, size"
            );
            assert_eq!(resolve(&mut vol, "README.TXT"), Err(FatError::NotFound));
            assert_eq!(
                read_file(&mut vol, "PROJEC~1/SUB/MOVED.TXT").unwrap(),
                b"hello\n"
            );
            assert_eq!(vol.free_clusters().unwrap(), free);
            consistent(&vol.device().img, true);
            // A long-named file: its long-name entries go with the old entry
            let projects = resolve(&mut vol, "Projects Folder").unwrap();
            let a = resolve(&mut vol, &std::format!("Projects Folder/{AVERY}")).unwrap();
            let lfn = long_name_entries(&vol.device().img, projects.cluster);
            let m = vol.move_to(&projects, &a, &root, b"AVERY   TXT").unwrap();
            assert_eq!(
                long_name_entries(&vol.device().img, projects.cluster),
                lfn - 4
            );
            assert_eq!(vol.locate(&root, b"avery.txt").unwrap(), (root, m));
            assert_eq!(read_file(&mut vol, "AVERY.TXT").unwrap(), avery_data());
            consistent(&vol.device().img, true);
            // Within one directory: a rename
            let n = vol.move_to(&root, &m, &root, b"RENAMED TXT").unwrap();
            assert_eq!(vol.find(&root, b"RENAMED TXT").unwrap(), Some(n));
            assert_eq!(vol.find(&root, b"AVERY   TXT").unwrap(), None);
            consistent(&vol.device().img, true);
            // Taken names (in another directory and in the same), directories, a file as
            // the destination
            let lower = resolve(&mut vol, "LOWER.TXT").unwrap();
            assert_eq!(
                vol.move_to(&root, &lower, &sub, b"MOVED   TXT"),
                Err(FatError::Exists)
            );
            assert_eq!(
                vol.move_to(&root, &lower, &root, b"RENAMED TXT"),
                Err(FatError::Exists)
            );
            assert_eq!(
                vol.move_to(&root, &projects, &sub, b"P          "),
                Err(FatError::WrongType)
            );
            assert_eq!(
                vol.move_to(&root, &lower, &n, b"P          "),
                Err(FatError::WrongType)
            );
        }

        #[test]
        fn move_into_a_full_directory() {
            // VUX9K full to its last slot: it grows by a cluster; with no cluster free the
            // move fails and the file stays
            let img = stale(full_dir_image("mkfs_s1"));
            let l = layout(&img);
            let vux = first_cluster(&img, b"VUX9K      ");
            let before = chain(&img, &l, vux).len();
            let mut vol = mount(img.clone()).unwrap();
            let (root, f) = vol.locate(&vol.root(), b"README.TXT").unwrap();
            let dir = vol.open("VUX9K").unwrap();
            vol.move_to(&root, &f, &dir, b"README  TXT").unwrap();
            assert_eq!(chain(&vol.device().img, &l, vux).len(), before + 1);
            assert_eq!(read_file(&mut vol, "VUX9K/README.TXT").unwrap(), b"hello\n");
            consistent(&vol.device().img, true);
            let mut vol = mount(hogged(img, 0)).unwrap();
            let (root, f) = vol.locate(&vol.root(), b"README.TXT").unwrap();
            let dir = vol.open("VUX9K").unwrap();
            assert_eq!(
                vol.move_to(&root, &f, &dir, b"README  TXT"),
                Err(FatError::DiskFull)
            );
            assert_eq!(read_file(&mut vol, "README.TXT").unwrap(), b"hello\n");
            consistent(&vol.device().img, true);
        }

        #[test]
        fn install_makes_the_directory() {
            let new = v4_image(3000, 3, 10);
            // mkfs_lfn has no \VUX9K\; on mkfs_s1 its entry is removed (its clusters are
            // then lost: no `consistent` there)
            let mut gone = image("mkfs_s1");
            let e = entry_at(&gone, b"VUX9K      ");
            gone[e] = 0xE5;
            for (what, img) in [("mkfs_lfn", image("mkfs_lfn")), ("no VUX9K", gone)] {
                let mut vol = mount(img).unwrap();
                install(&mut vol, PSRAM, &new).unwrap();
                let img = vol.device().img.clone();
                reachable_ok(&img);
                if what == "mkfs_lfn" {
                    consistent(&img, true);
                }
                assert_eq!(boot(img.clone()).unwrap().1, 10, "{what}");
                let mut vol = mount(img).unwrap();
                let names: Vec<String> = {
                    let d = vol.open("VUX9K").unwrap();
                    listing(&mut vol, &d).into_iter().map(|(n, _)| n).collect()
                };
                assert_eq!(names, [".", "..", "STAGE2.BIN"], "{what}");
            }
            // Cut at every write (the directory first): a later install still succeeds
            let img = image("mkfs_lfn");
            let total = install_writes(img.clone(), &new);
            for limit in 0..total {
                let (cut, done) = cut_install(img.clone(), &new, Some(limit));
                assert!(!done);
                reachable_ok(&cut);
                if let Some(l) = dir_listing(&cut, "VUX9K") {
                    assert!(l.len() <= 3, "cut {limit}");
                }
                let (fixed, done) = cut_install(cut, &new, None);
                assert!(done, "cut {limit}");
                reachable_ok(&fixed);
                assert_eq!(boot(fixed).unwrap().1, 10, "cut {limit}");
            }
            // \VUX9K\ a file: refused, as before
            let mut img = image("mkfs_s1");
            img[e + 11] &= !fw_common::fat::ATTR_DIR;
            let mut vol = mount(img).unwrap();
            assert_eq!(
                install(&mut vol, PSRAM, &new),
                Err(BootError::Fat(FatError::WrongType))
            );
        }

        // ----- Power loss ---------------------------------------------------------

        type Op = fn(&mut Volume<MemDisk>) -> Result<(), FatError>;

        /// Run `op` on `img` with the card cut off after each possible number of writes
        /// (and once without a cut); `check` gets each image left, and whether `op`
        /// finished. Every image keeps every chain a directory points to valid, and every
        /// directory its `.` and `..`.
        fn cut_everywhere(img: &[u8], op: Op, check: &dyn Fn(&[u8], bool)) {
            let total = {
                let mut vol = mount(img.to_vec()).unwrap();
                op(&mut vol).unwrap();
                vol.device().writes
            };
            assert!(total > 2 && total < 200, "{total} writes");
            for limit in (0..total).map(Some).chain([None]) {
                let mut vol = Volume::mount(MemDisk {
                    write_limit: limit,
                    ..disk(img.to_vec())
                })
                .unwrap();
                let done = op(&mut vol).is_ok();
                assert_eq!(done, limit.is_none(), "cut {limit:?}");
                let cut = std::mem::take(&mut vol.device().img);
                reachable_ok(&cut);
                check(&cut, done);
            }
        }

        #[test]
        fn replace_keeps_the_old_file_until_the_new_one_is_written() {
            use fw_common::fat::REPLACE_TMP;
            let mut vol = mount(stale(image("mkfs_lfn"))).unwrap();
            let root = vol.root();
            let free = vol.free_clusters().unwrap();
            // A new name, then the same name again: one file, the old clusters given back
            let e = vol.replace(&root, b"NEW     TXT", b"first").unwrap();
            assert_eq!(vol.find(&root, b"NEW     TXT").unwrap(), Some(e));
            let e = vol.replace(&root, b"NEW     TXT", b"second").unwrap();
            assert_eq!(vol.find(&root, b"NEW     TXT").unwrap(), Some(e));
            assert_eq!(read_file(&mut vol, "NEW.TXT").unwrap(), b"second");
            assert_eq!(vol.find(&root, &REPLACE_TMP).unwrap(), None);
            assert_eq!(vol.free_clusters().unwrap(), free - 1);
            consistent(&vol.device().img, true);
            // A stale ~PUT.TMP goes; replacing ~PUT.TMP itself writes it once
            vol.create(&root, &REPLACE_TMP, b"stale").unwrap();
            vol.replace(&root, b"NEW     TXT", b"third").unwrap();
            assert_eq!(vol.find(&root, &REPLACE_TMP).unwrap(), None);
            vol.replace(&root, &REPLACE_TMP, b"tmp").unwrap();
            vol.replace(&root, &REPLACE_TMP, b"tmp2").unwrap();
            assert_eq!(read_file(&mut vol, "~PUT.TMP").unwrap(), b"tmp2");
            consistent(&vol.device().img, true);
            // Not over a directory
            assert_eq!(
                vol.replace(&root, b"PROJEC~1   ", b"x"),
                Err(FatError::WrongType)
            );
            // A full card: the old file stays
            let mut vol = mount(hogged(image("mkfs_s1"), 0)).unwrap();
            let root = vol.root();
            assert_eq!(
                vol.replace(&root, b"README  TXT", b"new"),
                Err(FatError::DiskFull)
            );
            assert_eq!(read_file(&mut vol, "README.TXT").unwrap(), b"hello\n");
            assert_eq!(vol.find(&root, &REPLACE_TMP).unwrap(), None);
            consistent(&vol.device().img, true);
        }

        #[test]
        fn power_loss_during_replace() {
            fn op(vol: &mut Volume<MemDisk>) -> Result<(), FatError> {
                let root = vol.root();
                vol.replace(&root, b"README  TXT", b"replaced").map(|_| ())
            }
            // The old bytes under the name, or the new ones under it or as ~PUT.TMP; a
            // replace after the cut finishes the job
            cut_everywhere(&stale(image("mkfs_lfn")), op, &|img, done| {
                others_intact(img);
                let mut vol = mount(img.to_vec()).unwrap();
                let file = read_file(&mut vol, "README.TXT").ok();
                let tmp = read_file(&mut vol, "~PUT.TMP").ok();
                match &file {
                    Some(d) => assert!(d == b"hello\n" || d == b"replaced"),
                    None => assert_eq!(tmp.as_deref(), Some(&b"replaced"[..])),
                }
                if done {
                    assert_eq!((file.as_deref(), tmp), (Some(&b"replaced"[..]), None));
                    consistent(img, true);
                }
                op(&mut vol).unwrap();
                assert_eq!(read_file(&mut vol, "README.TXT").unwrap(), b"replaced");
                assert!(read_file(&mut vol, "~PUT.TMP").is_err());
                reachable_ok(&vol.device().img);
            });
        }

        /// The listing of `path` on `img`, or None if it doesn't resolve.
        fn dir_listing(img: &[u8], path: &str) -> Option<Vec<(String, Option<String>)>> {
            let mut vol = mount(img.to_vec()).unwrap();
            let d = resolve(&mut vol, path).ok()?;
            Some(listing(&mut vol, &d))
        }

        /// The files and directories of mkfs_lfn that no operation here touches.
        fn others_intact(img: &[u8]) {
            let mut vol = mount(img.to_vec()).unwrap();
            for (path, size, _) in manifest("mkfs_lfn") {
                if !path.contains("Several") && path != "README.TXT" {
                    assert_eq!(resolve(&mut vol, &path).unwrap().size, size, "{path}");
                }
            }
        }

        #[test]
        fn power_loss_in_mkdir() {
            fn op(vol: &mut Volume<MemDisk>) -> Result<(), FatError> {
                let root = vol.root();
                let (dir, name) = vol.resolve_parent(&root, b"Projects Folder/NEWDIR")?;
                vol.mkdir(&dir, &name).map(|_| ())
            }
            fn grow(vol: &mut Volume<MemDisk>) -> Result<(), FatError> {
                let dir = vol.open("VUX9K")?;
                vol.mkdir(&dir, b"NEWDIR     ").map(|_| ())
            }
            // There or not, and when there, empty
            cut_everywhere(&stale(image("mkfs_lfn")), op, &|img, done| {
                others_intact(img);
                match dir_listing(img, "Projects Folder/NEWDIR") {
                    Some(l) => assert_eq!(l, dots()),
                    None => assert!(!done),
                }
            });
            // Into a full directory, which grows first
            cut_everywhere(
                &stale(full_dir_image("mkfs_s1")),
                grow,
                &|img, done| match dir_listing(img, "VUX9K/NEWDIR") {
                    Some(l) => assert_eq!(l, dots()),
                    None => assert!(!done),
                },
            );
        }

        #[test]
        fn power_loss_in_rmdir() {
            // A directory of three clusters, emptied
            let img = {
                let mut vol = mount(stale(image("mkfs_lfn"))).unwrap();
                let root = vol.root();
                let d = vol.mkdir(&root, b"BIG        ").unwrap();
                for i in 0..40 {
                    let n = std::format!("F{i:02}     DAT");
                    vol.create(&d, n.as_bytes().try_into().unwrap(), b"x")
                        .unwrap();
                }
                for i in 0..40 {
                    let f = vol.open(&std::format!("BIG/F{i:02}.DAT")).unwrap();
                    vol.remove(&f).unwrap();
                }
                std::mem::take(&mut vol.device().img)
            };
            fn op(vol: &mut Volume<MemDisk>) -> Result<(), FatError> {
                let (_, d) = vol.locate(&vol.root(), b"BIG")?;
                vol.rmdir(&d)
            }
            cut_everywhere(&img, op, &|img, done| {
                others_intact(img);
                if let Some(l) = dir_listing(img, "BIG") {
                    assert_eq!(l, dots());
                }
                if done {
                    consistent(img, true);
                }
            });
        }

        #[test]
        fn power_loss_in_move_to() {
            fn op(vol: &mut Volume<MemDisk>) -> Result<(), FatError> {
                let root = vol.root();
                let src = std::format!("Projects Folder/{AVERY}");
                let (sdir, f) = vol.locate(&root, src.as_bytes())?;
                let (ddir, name) = vol.resolve_parent(&root, b"Projects Folder/sub/AVERY.TXT")?;
                vol.move_to(&sdir, &f, &ddir, &name).map(|_| ())
            }
            fn grow(vol: &mut Volume<MemDisk>) -> Result<(), FatError> {
                let (sdir, f) = vol.locate(&vol.root(), b"README.TXT")?;
                let dir = vol.open("VUX9K")?;
                vol.move_to(&sdir, &f, &dir, b"README  TXT").map(|_| ())
            }
            let src = std::format!("Projects Folder/{AVERY}");
            // Under one name at least, with its bytes; under the new one only when done
            cut_everywhere(&stale(image("mkfs_lfn")), op, &|img, done| {
                others_intact(img);
                let mut vol = mount(img.to_vec()).unwrap();
                let old = read_path(&mut vol, &src).ok();
                let new = read_path(&mut vol, "Projects Folder/sub/AVERY.TXT").ok();
                assert!(old.is_some() || new.is_some());
                for got in [&old, &new].into_iter().flatten() {
                    assert_eq!(*got, avery_data());
                }
                if done {
                    assert!(old.is_none());
                    consistent(img, true);
                }
            });
            cut_everywhere(&stale(full_dir_image("mkfs_s1")), grow, &|img, done| {
                let mut vol = mount(img.to_vec()).unwrap();
                let old = read_file(&mut vol, "README.TXT").ok();
                let new = read_file(&mut vol, "VUX9K/README.TXT").ok();
                assert!(old.is_some() || new.is_some());
                assert!(old.iter().chain(&new).all(|d| d == b"hello\n"));
                if done {
                    assert!(old.is_none());
                }
            });
        }
    }
}

// ----- The check (feature fat-check) ---------------------------------------------

#[cfg(feature = "fat-check")]
mod check {
    use super::*;
    use fw_common::fat::check::{run, Finding, Kind, Outcome, Report, DIRTY_AT, MAX_LINES};
    use fw_common::fmt::Sink;

    /// Every image in tests/fat_images/.
    const ALL: [&str; 5] = [
        "mkfs_s1",
        "mkfs_s8_1fat",
        "vuxtool_s1",
        "vuxtool_s8",
        "mkfs_lfn",
    ];

    struct Line(String);
    impl Sink for Line {
        fn put(&mut self, b: u8) {
            self.0.push(b as char);
        }
    }

    fn line(f: &Finding) -> String {
        let mut l = Line(String::new());
        f.put(&mut l);
        l.0
    }

    /// The check of `d` with a bitmap of `bitmap` bytes and a chunk of `chunk`: the
    /// report, the lines, the card.
    fn run_on(
        d: MemDisk,
        repair: bool,
        bitmap: usize,
        chunk: usize,
    ) -> (Report, Vec<String>, Option<MemDisk>) {
        let mut lines = Vec::new();
        let (mut bits, mut buf) = (std::vec![0xAAu8; bitmap], std::vec![0u8; chunk]);
        let (report, d) = run(d, repair, &mut buf, &mut bits, &mut |f| lines.push(line(f)));
        (report, lines, d)
    }

    /// The check with a 64-byte bitmap (512 clusters: one window) and 8 KB chunks; the
    /// report, the lines and the image after it.
    fn check(img: Vec<u8>, repair: bool) -> (Report, Vec<String>, Vec<u8>) {
        let (r, lines, d) = run_on(disk(img), repair, 64, 8192);
        (r, lines, d.unwrap().img)
    }

    /// The counts by kind that aren't 0.
    fn counts(r: &Report) -> Vec<(Kind, u32)> {
        ALL_KINDS
            .iter()
            .map(|&k| (k, r.count(k)))
            .filter(|&(_, n)| n != 0)
            .collect()
    }

    const ALL_KINDS: [Kind; 14] = [
        Kind::FatMismatch,
        Kind::BadValue,
        Kind::BadFsinfo,
        Kind::ShortChain,
        Kind::LongChain,
        Kind::BrokenChain,
        Kind::Loop,
        Kind::BadFirst,
        Kind::EmptyWithCluster,
        Kind::TooDeep,
        Kind::TreeTooBig,
        Kind::CrossLink,
        Kind::Lost,
        Kind::FsinfoFree,
    ];

    fn bpb16(img: &[u8], at: usize) -> usize {
        u16::from_le_bytes([img[PART + at], img[PART + at + 1]]) as usize
    }

    /// Clusters in the volume (from the BPB, not through fw_common).
    fn clusters(img: &[u8]) -> u32 {
        let total = match bpb16(img, 19) {
            0 => le32(img, PART + 32) as usize,
            n => n,
        };
        let meta = bpb16(img, 14) + img[PART + 16] as usize * le32(img, PART + 36) as usize;
        ((total - meta) / img[PART + 13] as usize) as u32
    }

    fn entry(img: &[u8], c: u32) -> u32 {
        le32(img, fat_at(img, c)) & 0x0FFF_FFFF
    }

    /// `set` in every FAT copy.
    fn set_all(img: &mut [u8], c: u32, v: u32) {
        for copy in 0..img[PART + 16] as usize {
            let at = fat_at(img, c) + copy * le32(img, PART + 36) as usize * SECTOR;
            patch(img, at, &v.to_le_bytes());
        }
    }

    /// Free entries of the first FAT.
    fn free_in_fat(img: &[u8]) -> u32 {
        (2..clusters(img) + 2)
            .filter(|&c| entry(img, c) == 0)
            .count() as u32
    }

    /// The `n`th free cluster from `from` on.
    fn free_cluster(img: &[u8], from: u32, n: usize) -> u32 {
        (from..clusters(img) + 2)
            .filter(|&c| entry(img, c) == 0)
            .nth(n)
            .unwrap()
    }

    fn fsinfo_at(img: &[u8]) -> usize {
        PART + bpb16(img, 48) * SECTOR
    }

    /// The chain from `first` (first FAT).
    fn chain_of(img: &[u8], first: u32) -> Vec<u32> {
        let mut out = std::vec![first];
        loop {
            let next = entry(img, *out.last().unwrap());
            if next >= 0x0FFF_FFF8 {
                return out;
            }
            out.push(next);
        }
    }

    /// Lost clusters: a chain of `n` free clusters (one from `from` on, the next ones
    /// after it), ended, in every copy; the clusters.
    fn add_lost(img: &mut [u8], from: u32, n: usize) -> Vec<u32> {
        let cs: Vec<u32> = (0..n).map(|i| free_cluster(img, from, i)).collect();
        for (i, &c) in cs.iter().enumerate() {
            set_all(img, c, cs.get(i + 1).copied().unwrap_or(0x0FFF_FFFF));
        }
        cs
    }

    fn set_dirty(img: &mut [u8]) {
        img[PART + DIRTY_AT] |= 1;
    }

    #[test]
    fn fat_bytes_is_every_copy() {
        for name in ALL {
            let img = image(name);
            let want = img[PART + 16] as u64 * le32(&img, PART + 36) as u64 * SECTOR as u64;
            let vol = Volume::mount(disk(img)).unwrap();
            assert_eq!(vol.fat_bytes(), want, "{name}");
        }
    }

    #[test]
    fn every_fixture_is_clean() {
        for name in ALL {
            let img = image(name);
            let (r, lines, after) = check(img.clone(), false);
            assert_eq!(r.outcome, Outcome::Clean, "{name}: {lines:?}");
            assert_eq!(counts(&r), [], "{name}");
            assert!(lines.is_empty(), "{name}: {lines:?}");
            assert_eq!(r.clusters, clusters(&img), "{name}");
            assert_eq!(r.free, free_in_fat(&img), "{name}");
            assert_eq!(r.fsinfo_free, Some(r.free), "{name}");
            assert!(!r.dirty);
            assert!(after == img, "{name}: written without repair");
            #[cfg(feature = "fat-full")]
            assert_eq!(mount(img.clone()).unwrap().free_clusters(), Ok(r.free));
            // A repair finds nothing to do but FSInfo's next-free hint (mkfs.fat's is set)
            let (r2, _, repaired) = check(img.clone(), true);
            assert_eq!((r2.outcome, r2.freed), (Outcome::Clean, 0), "{name}");
            let fsinfo = fsinfo_at(&img);
            assert_eq!(le32(&repaired, fsinfo + 488), r.free);
            assert_eq!(le32(&repaired, fsinfo + 492), u32::MAX);
            let d = disk(repaired.clone());
            let (r3, _, d) = run_on(d, true, 64, 8192);
            assert_eq!(r3.outcome, Outcome::Clean);
            assert_eq!(
                d.unwrap().writes,
                0,
                "{name}: a second repair writes nothing"
            );
        }
    }

    /// One field of mkfs_s1 broken per case: what the check counts.
    fn broken_cases() -> Vec<(&'static str, Vec<u8>, Vec<(Kind, u32)>)> {
        let mut out = Vec::new();
        let base = image("mkfs_s1");
        let frag = first_cluster(&base, b"FRAG    BIN");
        let frag_chain = chain_of(&base, frag);
        let b = first_cluster(&base, b"B       BIN");
        let b_chain = chain_of(&base, b);
        let fat_sectors = le32(&base, PART + 36) as usize;
        let mut case = |name: &'static str, f: &dyn Fn(&mut Vec<u8>), want: &[(Kind, u32)]| {
            let mut img = base.clone();
            f(&mut img);
            if !name.starts_with("FSInfo") {
                // FSInfo's free count unknown: a change of the free clusters is no note
                let at = fsinfo_at(&img) + 488;
                patch(&mut img, at, &[0xFF; 4]);
            }
            out.push((name, img, want.to_vec()));
        };
        case(
            "copies differ",
            &|i| {
                let at = fat_at(i, frag) + fat_sectors * SECTOR;
                patch(i, at, &0x0FFF_FFF0u32.to_le_bytes());
            },
            &[(Kind::FatMismatch, 1)],
        );
        case(
            "copies differ in the reserved entries",
            &|i| {
                let at = fat_at(i, 1) + fat_sectors * SECTOR;
                i[at] ^= 1;
            },
            &[(Kind::FatMismatch, 1)],
        );
        case(
            "copies differ in the top bits",
            &|i| {
                let at = fat_at(i, frag) + fat_sectors * SECTOR + 3;
                i[at] ^= 0x10;
            },
            &[(Kind::FatMismatch, 1)],
        );
        case(
            "used, and free in the second copy only",
            &|i| {
                let at = fat_at(i, frag) + fat_sectors * SECTOR;
                patch(i, at, &[0; 4]);
            },
            &[(Kind::FatMismatch, 1)],
        );
        case(
            "short chain",
            &|i| {
                let e = entry_at(i, b"FRAG    BIN");
                patch(i, e + 28, &(5000u32 + 1024).to_le_bytes());
            },
            &[(Kind::ShortChain, 1)],
        );
        case(
            "long chain",
            &|i| {
                let e = entry_at(i, b"FRAG    BIN");
                patch(i, e + 28, &512u32.to_le_bytes());
            },
            &[(Kind::LongChain, 1)],
        );
        case(
            "loop",
            &|i| set_all(i, *frag_chain.last().unwrap(), frag),
            &[(Kind::Loop, 1)],
        );
        case(
            "loop into the middle",
            &|i| set_all(i, *frag_chain.last().unwrap(), frag_chain[3]),
            &[(Kind::Loop, 1)],
        );
        case(
            "a cluster that is its own next",
            &|i| set_all(i, b_chain[1], b_chain[1]),
            &[(Kind::Loop, 1)],
        );
        case(
            "chain into a free cluster",
            &|i| {
                set_all(i, frag_chain[2], 0);
            },
            // the clusters after it are lost
            &[
                (Kind::BrokenChain, 1),
                (Kind::Lost, frag_chain.len() as u32 - 3),
            ],
        );
        case(
            "chain into a bad cluster",
            &|i| set_all(i, *frag_chain.last().unwrap(), 0x0FFF_FFF7),
            &[(Kind::BrokenChain, 1)],
        );
        case(
            "value outside the volume",
            &|i| {
                let c = free_cluster(i, 2, 0);
                set_all(i, c, 0x0FFF_FFF0);
                let c = free_cluster(i, 2, 0);
                set_all(i, c, 1);
            },
            // both are used and nothing reaches them
            &[(Kind::BadValue, 2), (Kind::Lost, 2)],
        );
        case(
            "bad cluster marks are neither used nor lost",
            &|i| {
                let c = free_cluster(i, 2, 0);
                set_all(i, c, 0x0FFF_FFF7);
            },
            &[],
        );
        case(
            "cross-link",
            &|i| set_all(i, b_chain[0], *frag_chain.last().unwrap()),
            // B.BIN's second cluster is no longer reached
            &[(Kind::CrossLink, 1), (Kind::Lost, 1)],
        );
        case(
            "directory cross-linked to a file",
            &|i| {
                let sub = first_cluster(i, b"SUB        ");
                let e = entry_at(i, b"B       BIN");
                patch(i, e + 20, &((sub >> 16) as u16).to_le_bytes());
                patch(i, e + 26, &(sub as u16).to_le_bytes());
                patch(i, e + 28, &512u32.to_le_bytes());
            },
            &[(Kind::CrossLink, 1), (Kind::Lost, b_chain.len() as u32)],
        );
        case(
            "lost cluster",
            &|i| {
                add_lost(i, 2, 1);
            },
            &[(Kind::Lost, 1)],
        );
        case(
            "lost chain",
            &|i| {
                add_lost(i, 600, 3);
            },
            &[(Kind::Lost, 3)],
        );
        case(
            "FSInfo's lead signature",
            &|i| {
                let at = fsinfo_at(i);
                i[at] ^= 1;
            },
            &[(Kind::BadFsinfo, 1)],
        );
        case(
            "FSInfo's struct signature",
            &|i| {
                let at = fsinfo_at(i) + 484;
                i[at] ^= 1;
            },
            &[(Kind::BadFsinfo, 1)],
        );
        case(
            "FSInfo's trail signature",
            &|i| {
                let at = fsinfo_at(i) + 508;
                i[at] ^= 1;
            },
            &[(Kind::BadFsinfo, 1)],
        );
        case(
            "FSInfo's free count",
            &|i| {
                let at = fsinfo_at(i) + 488;
                patch(i, at, &5u32.to_le_bytes());
            },
            &[(Kind::FsinfoFree, 1)],
        );
        case(
            "first cluster outside the volume",
            &|i| {
                let e = entry_at(i, b"B       BIN");
                patch(i, e + 26, &1u16.to_le_bytes());
            },
            &[(Kind::BadFirst, 1), (Kind::Lost, b_chain.len() as u32)],
        );
        case(
            "first cluster past the volume",
            &|i| {
                let e = entry_at(i, b"B       BIN");
                patch(i, e + 20, &0x0FF0u16.to_le_bytes());
            },
            &[(Kind::BadFirst, 1), (Kind::Lost, b_chain.len() as u32)],
        );
        case(
            "directory without a cluster",
            &|i| {
                let e = entry_at(i, b"SUB        ");
                patch(i, e + 26, &[0, 0]);
            },
            &[(Kind::BadFirst, 1), (Kind::Lost, 2)],
        );
        case(
            "file of a size without a cluster",
            &|i| {
                let e = entry_at(i, b"B       BIN");
                patch(i, e + 26, &[0, 0]);
            },
            &[(Kind::ShortChain, 1), (Kind::Lost, b_chain.len() as u32)],
        );
        case(
            "empty file with a cluster",
            &|i| {
                let e = entry_at(i, b"B       BIN");
                patch(i, e + 28, &[0; 4]);
            },
            &[(Kind::EmptyWithCluster, 1)],
        );
        case(
            "directory chain loops",
            &|i| {
                let d = first_cluster(i, b"VUX9K      ");
                let last = *chain_of(i, d).last().unwrap();
                set_all(i, last, d);
            },
            &[(Kind::Loop, 1)],
        );
        case(
            "directory chain broken",
            &|i| {
                let d = first_cluster(i, b"VUX9K      ");
                set_all(i, d, 0x0FFF_FFF0);
            },
            // its second cluster's entries, files and SUB, are no longer reached
            &[(Kind::BadValue, 1), (Kind::BrokenChain, 1), (Kind::Lost, 0)],
        );
        out
    }

    #[test]
    fn broken_images_are_found() {
        for (name, img, want) in broken_cases() {
            let (r, lines, after) = check(img.clone(), false);
            let mut got = counts(&r);
            let mut want: Vec<(Kind, u32)> = want.into_iter().collect();
            // Lost counts the case can't know in advance (0: some)
            if let Some(w) = want.iter_mut().find(|w| w.0 == Kind::Lost && w.1 == 0) {
                w.1 = r.count(Kind::Lost);
                assert_ne!(w.1, 0, "{name}");
            }
            got.sort_by_key(|g| g.0 as usize);
            want.sort_by_key(|w| w.0 as usize);
            assert_eq!(got, want, "{name}: {lines:?}");
            let problems = want.iter().any(|w| !matches!(w.0, Kind::FsinfoFree));
            let outcome = if problems {
                Outcome::Problems
            } else {
                Outcome::Clean
            };
            assert_eq!(r.outcome, outcome, "{name}");
            assert_eq!(lines.len() as u32, r.counts.iter().sum::<u32>(), "{name}");
            assert!(after == img, "{name}: written without repair");
        }
    }

    #[test]
    fn windows_add_up_to_one() {
        for (name, img, _) in broken_cases() {
            let (one, mut one_lines, _) = run_on(disk(img.clone()), false, 4096, 8192);
            // 8 clusters a window, and FAT reads of a sector per copy
            let (many, mut many_lines, _) = run_on(disk(img.clone()), false, 1, 1024);
            assert_eq!(one, many, "{name}");
            one_lines.sort();
            many_lines.sort();
            assert_eq!(one_lines, many_lines, "{name}");
        }
    }

    #[test]
    fn lines() {
        let cases = broken_cases();
        let lines_of = |name: &str| {
            let img = cases.iter().find(|c| c.0 == name).unwrap().1.clone();
            check(img, false).1
        };
        let img = image("mkfs_s1");
        let frag = first_cluster(&img, b"FRAG    BIN");
        let b = first_cluster(&img, b"B       BIN");
        let free = free_in_fat(&img);
        let lost = free_cluster(&img, 2, 0);
        assert_eq!(
            lines_of("copies differ"),
            [std::format!("FAT copies differ in sector {}", frag >> 7)]
        );
        assert_eq!(
            lines_of("long chain"),
            [std::format!(
                "FRAG.BIN: chain longer than the size from {frag}"
            )]
        );
        assert_eq!(
            lines_of("short chain"),
            [std::format!(
                "FRAG.BIN: chain shorter than the size from {frag}"
            )]
        );
        assert_eq!(
            lines_of("loop"),
            [std::format!("FRAG.BIN: chain loops from {frag}")]
        );
        let chain = chain_of(&img, frag);
        assert_eq!(
            lines_of("chain into a bad cluster"),
            [std::format!(
                "FRAG.BIN: chain broken from {frag} at {}",
                chain.last().unwrap()
            )]
        );
        assert_eq!(
            lines_of("value outside the volume"),
            [
                std::format!("FAT entry out of range at cluster {lost}: 0x0FFFFFF0"),
                std::format!(
                    "FAT entry out of range at cluster {}: 0x00000001",
                    free_cluster(&img, lost + 1, 0)
                ),
                std::format!("lost cluster {lost}"),
                std::format!("lost cluster {}", free_cluster(&img, lost + 1, 0)),
            ]
        );
        assert_eq!(
            lines_of("cross-link"),
            [
                std::format!("B.BIN: cross-linked cluster {}", chain.last().unwrap()),
                std::format!("lost cluster {}", chain_of(&img, b)[1]),
            ]
        );
        assert_eq!(
            lines_of("FSInfo's lead signature"),
            ["FSInfo signature wrong"]
        );
        assert_eq!(
            lines_of("FSInfo's free count"),
            [std::format!("free clusters {free}, FSInfo said 5")]
        );
        assert_eq!(
            lines_of("first cluster outside the volume")[0],
            "B.BIN: first cluster outside the volume: 1"
        );
        assert_eq!(
            lines_of("empty file with a cluster"),
            [std::format!("B.BIN: empty file with cluster {b}")]
        );
        // The ones the cases above don't show (after MAX_LINES others)
        for (kind, want) in [
            (Kind::TooDeep, "LOOP0: directory too deep at 9"),
            (
                Kind::TreeTooBig,
                "LOOP0: directory tree larger than the volume at 9",
            ),
        ] {
            let f = Finding {
                kind,
                name: *b"LOOP0      ",
                cluster: 9,
                value: 0,
            };
            assert_eq!(line(&f), want);
        }
        // The lines stop at MAX_LINES, the counts go on
        let mut img = image("mkfs_s1");
        add_lost(&mut img, 100, 30);
        let (r, lines, _) = check(img, false);
        assert_eq!(r.count(Kind::Lost), 30);
        assert_eq!(lines.len() as u32, MAX_LINES);
    }

    /// SUB with `n` entries for itself: a tree that never ends.
    fn self_nested(n: usize) -> Vec<u8> {
        let mut img = image("mkfs_s1");
        let sub = first_cluster(&img, b"SUB        ");
        let at = data_start(&img) + (sub as usize - 2) * SECTOR;
        let mut slot = (at..at + SECTOR)
            .step_by(32)
            .find(|&s| img[s] == 0)
            .unwrap();
        for k in 0..n {
            let mut e = [0u8; 32];
            e[..11].copy_from_slice(b"LOOP0      ");
            e[4] = b'0' + k as u8;
            e[11] = 0x10;
            e[26..28].copy_from_slice(&(sub as u16).to_le_bytes());
            patch(&mut img, slot, &e);
            slot += 32;
        }
        img
    }

    #[test]
    fn depth_and_size_of_the_tree() {
        // One entry for itself: 32 deep (the root, VUX9K, SUB and 29 times itself), then
        // TooDeep; each level claims SUB and its X.TXT again (the last one SUB only)
        let (r, lines, _) = check(self_nested(1), false);
        assert_eq!(r.outcome, Outcome::Problems);
        assert_eq!(r.count(Kind::TooDeep), 1, "{lines:?}");
        assert_eq!(r.count(Kind::TreeTooBig), 0);
        assert_eq!(r.count(Kind::CrossLink), 30 + 29);
        assert_eq!(r.count(Kind::Lost), 0);
        // (its line comes after MAX_LINES of cross-links)
        assert_eq!(lines.len() as u32, MAX_LINES);
        // Two: a tree of 2^31 directories, stopped after as many clusters as are used
        let (r, lines, _) = check(self_nested(2), false);
        assert_eq!(r.count(Kind::TreeTooBig), 1, "{lines:?}");
        assert!(r.count(Kind::CrossLink) > 0);
        let (one, many) = (
            run_on(disk(self_nested(2)), false, 4096, 8192).0,
            run_on(disk(self_nested(2)), false, 1, 1024).0,
        );
        assert_eq!(one, many);
        // A tree too big within one directory's chain: a budget of 0 more clusters is
        // reached at a cluster change too
        let mut img = self_nested(2);
        let sub = first_cluster(&img, b"SUB        ");
        let at = data_start(&img) + (sub as usize - 2) * SECTOR;
        // SUB gets a second cluster (full first one): the budget runs out at either
        for s in (at..at + SECTOR).step_by(32) {
            if img[s] == 0 {
                img[s] = 0xE5;
            }
        }
        let extra = free_cluster(&img, 2, 0);
        set_all(&mut img, sub, extra);
        set_all(&mut img, extra, 0x0FFF_FFFF);
        let (r, _, _) = check(img, false);
        assert_eq!(r.count(Kind::TreeTooBig), 1);
    }

    #[test]
    fn errors() {
        // A BPB the mount refuses: its error, no card back
        let mut img = image("mkfs_s1");
        patch(&mut img, PART + 16, &[3]);
        let (r, lines, d) = run_on(disk(img), true, 64, 8192);
        assert_eq!(r.outcome, Outcome::Error(FatError::BadBpb));
        assert!(lines.is_empty() && d.is_none());
        // A card error anywhere: the boot sector, each FAT copy, FSInfo, a directory
        let img = image("mkfs_s1");
        let fat = (fat_at(&img, 0) / SECTOR) as u32;
        let fat_sectors = le32(&img, PART + 36);
        let root = (data_start(&img) / SECTOR) as u32;
        let fsinfo = (fsinfo_at(&img) / SECTOR) as u32;
        let d = MemDisk {
            fail_read: Some(2048),
            ..disk(img.clone())
        };
        // the mount reads the boot sector first
        assert_eq!(
            run_on(d, false, 64, 8192).0.outcome,
            Outcome::Error(FatError::Io(2048))
        );
        for lba in [fat, fat + 1, fat + fat_sectors, fsinfo, root] {
            let d = MemDisk {
                fail_read: Some(lba),
                ..disk(img.clone())
            };
            let (r, _, d) = run_on(d, false, 64, 1024);
            assert_eq!(r.outcome, Outcome::Error(FatError::Io(lba)), "{lba}");
            assert_eq!(d.unwrap().writes, 0);
        }
        // The boot sector after the mount, which reads it through the cache-less path:
        // fail it only for the check's own read
        let d = Once {
            d: disk(img.clone()),
            lba: 2048,
            reads: 0,
        };
        let mut bits = [0u8; 64];
        let mut buf = [0u8; 8192];
        let (r, _) = run(d, false, &mut buf, &mut bits, &mut |_| ());
        assert_eq!(r.outcome, Outcome::Error(FatError::Io(2048)));
    }

    /// A card whose second read of `lba` fails (the mount reads it once).
    struct Once {
        d: MemDisk,
        lba: u32,
        reads: u32,
    }
    impl BlockDevice for Once {
        fn read(&mut self, lba: u32, buf: &mut [u8; SECTOR]) -> bool {
            if lba == self.lba {
                self.reads += 1;
                if self.reads == 2 {
                    return false;
                }
            }
            self.d.read(lba, buf)
        }
        fn write(&mut self, lba: u32, buf: &[u8; SECTOR]) -> bool {
            self.d.write(lba, buf)
        }
    }

    /// The sectors where two images differ.
    fn changed(a: &[u8], b: &[u8]) -> Vec<u32> {
        (0..a.len() / SECTOR)
            .filter(|&s| a[s * SECTOR..(s + 1) * SECTOR] != b[s * SECTOR..(s + 1) * SECTOR])
            .map(|s| s as u32)
            .collect()
    }

    /// mkfs_s1 (two FATs) or mkfs_s8_1fat with lost clusters in two FAT sectors, dirty.
    fn lost_only(name: &str) -> (Vec<u8>, Vec<u32>) {
        let mut img = image(name);
        let mut lost = add_lost(&mut img, 2, 2);
        lost.extend(add_lost(&mut img, 300, 1));
        set_dirty(&mut img);
        (img, lost)
    }

    #[test]
    fn repair_frees_lost_clusters() {
        for name in ["mkfs_s1", "mkfs_s8_1fat"] {
            let (img, lost) = lost_only(name);
            let free = free_in_fat(&img);
            let (r, _, fixed) = check(img.clone(), true);
            assert_eq!(r.outcome, Outcome::Repaired, "{name}");
            assert!(r.dirty);
            assert_eq!((r.freed, r.free), (3, free + 3), "{name}");
            for &c in &lost {
                assert_eq!(entry(&fixed, c), 0, "{name}");
            }
            // Every copy, FSInfo, the dirty bit
            let fats = img[PART + 16] as u32;
            let fat = (fat_at(&img, 0) / SECTOR) as u32;
            let fs = le32(&img, PART + 36);
            let mut want = std::vec![2048, (fsinfo_at(&img) / SECTOR) as u32];
            for copy in 0..fats {
                want.extend([fat + copy * fs, fat + copy * fs + 300 / 128]);
            }
            want.sort();
            assert_eq!(changed(&img, &fixed), want, "{name}");
            if fats == 2 {
                let fat_bytes = fs as usize * SECTOR;
                let at = fat_at(&img, 0);
                assert!(fixed[at..at + fat_bytes] == fixed[at + fat_bytes..at + 2 * fat_bytes]);
            }
            assert_eq!(fixed[PART + DIRTY_AT] & 1, 0);
            assert_eq!(le32(&fixed, fsinfo_at(&img) + 488), free + 3);
            // Clean now, and a repair writes nothing
            let (r, lines, d) = run_on(disk(fixed.clone()), true, 64, 8192);
            assert_eq!((r.outcome, r.dirty), (Outcome::Clean, false), "{lines:?}");
            assert_eq!(d.unwrap().writes, 0);
            // Many windows, small reads: the same image
            let (r, _, d) = run_on(disk(img.clone()), true, 1, 1024);
            assert_eq!(r.outcome, Outcome::Repaired);
            assert!(d.unwrap().img == fixed, "{name}");
        }
    }

    #[test]
    fn repair_without_problems_clears_the_dirty_bit() {
        let mut img = image("mkfs_s1");
        set_dirty(&mut img);
        // Without repair nothing changes
        let (r, _, same) = check(img.clone(), false);
        assert_eq!((r.outcome, r.dirty), (Outcome::Clean, true));
        assert!(same == img);
        let (r, _, fixed) = check(img.clone(), true);
        assert_eq!((r.outcome, r.freed), (Outcome::Clean, 0));
        assert_eq!(fixed[PART + DIRTY_AT] & 1, 0);
        // Without FSInfo (its sector number 0): only the dirty bit
        let mut img = image("mkfs_s1");
        set_dirty(&mut img);
        patch(&mut img, PART + 48, &[0, 0]);
        let (r, _, fixed) = check(img.clone(), true);
        assert_eq!((r.outcome, r.fsinfo_free), (Outcome::Clean, None));
        assert_eq!(changed(&img, &fixed), [2048]);
    }

    #[test]
    fn problems_leave_all_but_fsinfo_alone() {
        let mut img = image("mkfs_s1");
        let frag = first_cluster(&img, b"FRAG    BIN");
        let b = first_cluster(&img, b"B       BIN");
        add_lost(&mut img, 2, 2);
        let last = *chain_of(&img, frag).last().unwrap();
        set_all(&mut img, b, last);
        set_dirty(&mut img);
        let (r, _, after) = check(img.clone(), true);
        assert_eq!(r.outcome, Outcome::Problems);
        assert_eq!((r.count(Kind::CrossLink), r.count(Kind::Lost)), (1, 3));
        assert_eq!(r.freed, 0);
        let fsinfo = fsinfo_at(&img);
        assert_eq!(changed(&img, &after), [(fsinfo / SECTOR) as u32]);
        assert_eq!(&after[fsinfo + 488..fsinfo + 496], &[0xFF; 8]);
        assert_eq!(after[PART + DIRTY_AT] & 1, 1);
        // Once unknown, a second repair writes nothing; nor without FSInfo
        let (_, _, d) = run_on(disk(after), true, 64, 8192);
        assert_eq!(d.unwrap().writes, 0);
        patch(&mut img, fsinfo, &[0; 4]);
        let (r, _, d) = run_on(disk(img), true, 64, 8192);
        assert_eq!(r.count(Kind::BadFsinfo), 1);
        assert_eq!(d.unwrap().writes, 0);
    }

    #[test]
    fn power_loss_during_a_repair() {
        // One window (64 bytes: 512 clusters) and 8 KB reads; 8 clusters a window and a
        // sector per copy, where the repair walks the earlier windows again
        for (bitmap, chunk) in [(64, 8192), (1, 1024)] {
            for name in ["mkfs_s1", "mkfs_s8_1fat"] {
                let at = std::format!("{name} ({bitmap} B windows)");
                let (img, _) = lost_only(name);
                let (_, _, d) = run_on(disk(img.clone()), true, bitmap, chunk);
                let d = d.unwrap();
                let (writes, fixed) = (d.writes, d.img);
                assert!(writes >= 4, "{at}");
                for limit in 0..writes {
                    let d = MemDisk {
                        write_limit: Some(limit),
                        ..disk(img.clone())
                    };
                    let (r, _, d) = run_on(d, true, bitmap, chunk);
                    assert!(
                        matches!(r.outcome, Outcome::Error(FatError::Io(_))),
                        "{at} cut {limit}"
                    );
                    let cut = d.unwrap().img;
                    // What the cut left: lost clusters at most, no problem
                    let (r, lines, _) = run_on(disk(cut.clone()), false, bitmap, chunk);
                    assert_eq!(r.problems(), 0, "{at} cut {limit}: {lines:?}");
                    // The next repair finishes the job, to the same image
                    let (r, _, again) = run_on(disk(cut), true, bitmap, chunk);
                    assert!(
                        matches!(r.outcome, Outcome::Repaired | Outcome::Clean),
                        "{at} cut {limit}"
                    );
                    let again = again.unwrap().img;
                    assert!(again == fixed, "{at} cut {limit}");
                    let (r, _, _) = check(again, false);
                    assert_eq!(r.outcome, Outcome::Clean, "{at} cut {limit}");
                }
            }
        }
    }
}
